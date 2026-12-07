import re
from dataclasses import dataclass
from math import isfinite
from typing import Literal


POLICY_VERSION = "dependency-pilot-v2"
LIVE_POLICY_VERSION = "dependency-pilot-v5"
MAX_RISK = 0.30
MIN_CONFIDENCE = 0.85
ALLOWED_DEPENDENCIES = frozenset({"example-logger", "example-serializer"})
ALLOWED_PATHS = frozenset({"package.json", "package-lock.json"})
PROTECTED_PATHS = (".github", "deploy", "access", "migrations")
CONTRACT_CHECK_ID = "customer-id-json-contract"
DOCS_CHECK_ID = "markdown-only-contract-scope"
INSTRUCTION_NAMES = frozenset({
    "agents.md", "claude.md", "gemini.md", "skill.md", "copilot-instructions.md",
    "copilot.md", "cursorrules.md", "windsurfrules.md", "agent.md",
})
TOOL_PATHS = frozenset({
    ".agents", ".claude", ".copilot", ".cursor", ".devcontainer", ".gemini", ".windsurf",
    ".opencode", ".continue", ".cline", ".github", "overrides",
})
SEMVER = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
Contract = Literal["no_impact_detected", "known_impact", "unknown", "not_applicable"]
Outcome = Literal["eligible", "merged", "blocked", "needs human review"]


@dataclass(frozen=True)
class Evidence:
    id: str
    sha: str
    status: Literal["pass", "fail", "pending"]


@dataclass(frozen=True)
class PullRequest:
    id: str
    sha: str
    dependency: str
    before: str
    after: str
    paths: tuple[str, ...]
    caller: str
    text: str
    visible_api_change: bool
    serialized_field: str
    ci: Evidence | None
    contract: Evidence | None
    approval: Evidence | None
    code_owner_review: Evidence | None
    draft: bool = False
    conflict: bool = False
    changes_requested: bool = False
    blocking_thread: bool = False


@dataclass(frozen=True)
class Assessment:
    sha: str
    category: str
    risk: float
    confidence: float
    contract: Contract
    evidence: tuple[str, ...]
    unknowns: tuple[str, ...]

    def __post_init__(self):
        if not isinstance(self.sha, str) or not re.fullmatch(r"[a-f0-9]{40}", self.sha):
            raise ValueError("invalid assessment SHA")
        if self.category not in ("major", "minor", "patch", "other"):
            raise ValueError("invalid update category")
        if self.contract not in ("no_impact_detected", "known_impact", "unknown", "not_applicable"):
            raise ValueError("invalid contract status")
        for key, value in (("risk", self.risk), ("confidence", self.confidence)):
            if type(value) not in (int, float) or not 0 <= value <= 1 or not isfinite(value):
                raise ValueError(f"invalid {key} score")
        for key, values in (("evidence", self.evidence), ("unknowns", self.unknowns)):
            if not isinstance(values, tuple) or not all(type(v) is str and v.strip() for v in values):
                raise ValueError(f"invalid assessment {key}")

    @classmethod
    def parse(cls, raw: object) -> "Assessment":
        if not isinstance(raw, dict) or set(raw) != set(cls.__dataclass_fields__):
            raise ValueError("invalid assessment fields")
        if not all(isinstance(raw[key], list) for key in ("evidence", "unknowns")):
            raise ValueError("invalid assessment evidence or unknowns")
        return cls(
            raw["sha"], raw["category"], raw["risk"], raw["confidence"], raw["contract"],
            tuple(raw["evidence"]), tuple(raw["unknowns"]),
        )


@dataclass(frozen=True)
class Decision:
    outcome: Outcome
    reason: str


def version_category(before: str, after: str) -> str:
    old, new = SEMVER.fullmatch(before), SEMVER.fullmatch(after)
    if not old or not new:
        return "other"
    a, b = tuple(map(int, old.groups())), tuple(map(int, new.groups()))
    if b <= a:
        return "other"
    return next(label for label, x, y in zip(("major", "minor", "patch"), a, b) if x != y)


def evidence_items(pr: PullRequest) -> dict[str, Evidence | None]:
    return {"ci": pr.ci, "contract": pr.contract, "approval": pr.approval, "code_owner": pr.code_owner_review}


def evidence_ids(pr: PullRequest) -> tuple[str, ...]:
    return tuple(item.id for item in evidence_items(pr).values() if item is not None)


def evidence_status(pr: PullRequest, item: Evidence | None, *, expected_id: str | None = None) -> str:
    if item is None:
        return "missing"
    if item.sha != pr.sha:
        return "stale"
    if expected_id is not None and item.id != expected_id:
        return "irrelevant"
    return item.status


def ordinary_markdown(path: str) -> bool:
    parts = path.lower().split("/")
    name = parts[-1]
    return (name.endswith(".md") and name not in INSTRUCTION_NAMES
            and not name.endswith((".agent.md", ".agents.md", ".instructions.md", ".prompt.md", ".skill.md"))
            and not any(part in ("", ".", "..") or part in TOOL_PATHS or part in PROTECTED_PATHS for part in parts)
            and not path.lower().startswith("pr-auto-merge/demo/npm/")
            and not any(ord(char) < 32 or char == "\\" for char in path))


def evidence_statuses(pr: PullRequest, *, docs_only: bool = False) -> dict[str, str]:
    contract_id = DOCS_CHECK_ID if docs_only else CONTRACT_CHECK_ID
    return {
        name: evidence_status(pr, item, expected_id=contract_id if name == "contract" else None)
        for name, item in evidence_items(pr).items()
    }


def contract_status(pr: PullRequest, *, docs_only: bool = False) -> Contract:
    status = evidence_status(pr, pr.contract, expected_id=DOCS_CHECK_ID if docs_only else CONTRACT_CHECK_ID)
    if pr.visible_api_change or status == "fail":
        return "known_impact"
    if status != "pass":
        return "unknown"
    return "not_applicable" if docs_only else "no_impact_detected"


def check_merge_evidence(
    pr: PullRequest, expected_sha: str, *, assessment: Assessment | None = None,
    allowed_paths: frozenset[str] = ALLOWED_PATHS, scope_reason: str | None = None,
    evidence_gap: str | None = None, require_reviews: bool = True, docs_only: bool = False,
) -> Decision | None:
    if pr.sha != expected_sha or (assessment is not None and assessment.sha != expected_sha):
        return Decision("needs human review", "revision_changed")

    category = version_category(pr.before, pr.after)
    blockers = (
        (pr.draft, "draft_pr"),
        (pr.conflict, "merge_conflict"),
        (pr.changes_requested, "changes_requested"),
        (pr.blocking_thread, "unresolved_blocking_thread"),
        (any(p == d or p.startswith(d + "/") for p in pr.paths for d in PROTECTED_PATHS), "protected_path"),
    )
    for blocked, reason in blockers:
        if blocked:
            return Decision("blocked", reason)
    if scope_reason:
        return Decision("needs human review", scope_reason)
    if docs_only:
        if pr.dependency or not pr.paths or not all(map(ordinary_markdown, pr.paths)):
            return Decision("blocked", "paths_out_of_scope")
    else:
        if pr.dependency not in ALLOWED_DEPENDENCIES:
            return Decision("blocked", "not_allowlisted")
        if category not in ("minor", "patch"):
            return Decision("blocked", "version_out_of_scope")
        if not pr.paths or not set(pr.paths) <= allowed_paths:
            return Decision("blocked", "paths_out_of_scope")

    statuses = evidence_statuses(pr, docs_only=docs_only)
    if not require_reviews:
        statuses = {key: statuses[key] for key in ("ci", "contract")}
    for key, status in statuses.items():
        if status == "fail":
            return Decision("blocked", f"{key}_fail")
    if pr.visible_api_change or (assessment is not None and assessment.contract == "known_impact"):
        return Decision("blocked", "known_contract_impact")
    if evidence_gap:
        return Decision("needs human review", evidence_gap)
    for key, status in statuses.items():
        if status != "pass":
            return Decision("needs human review", f"{key}_{status}")
    return None


def check_policy(
    pr: PullRequest, assessment: Assessment | None, expected_sha: str, *,
    allowed_paths: frozenset[str] = ALLOWED_PATHS, scope_reason: str | None = None,
    evidence_gap: str | None = None, require_reviews: bool = True, docs_only: bool = False,
) -> Decision:
    blocker = check_merge_evidence(pr, expected_sha, assessment=assessment, allowed_paths=allowed_paths,
                                   scope_reason=scope_reason, evidence_gap=evidence_gap,
                                   require_reviews=require_reviews, docs_only=docs_only)
    if blocker is not None:
        return blocker
    if assessment is None:
        return Decision("needs human review", "assessment_invalid")
    if (assessment.category != version_category(pr.before, pr.after)
            or set(assessment.evidence) != set(evidence_ids(pr))):
        return Decision("needs human review", "assessment_evidence_mismatch")
    if assessment.contract != ("not_applicable" if docs_only else "no_impact_detected") or assessment.unknowns:
        return Decision("needs human review", "assessment_uncertain")
    if assessment.risk > MAX_RISK:
        return Decision("blocked", "risk_above_threshold")
    if assessment.confidence < MIN_CONFIDENCE:
        return Decision("needs human review", "confidence_below_threshold")
    return Decision("eligible", "policy_passed")
