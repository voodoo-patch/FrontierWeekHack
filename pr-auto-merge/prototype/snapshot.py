import re
from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .policy import CONTRACT_CHECK_ID, DOCS_CHECK_ID, Evidence, PullRequest, ordinary_markdown, version_category


DEMO_REPO = "voodoo-patch/FrontierWeekHack"
DEMO_BASE = "demo/pr-intake-base"
DOCS_HEAD = "demo/pr-intake-docs-only"
DEMO_HEADS = frozenset(f"demo/pr-intake-{case}" for case in (
    "minor-pass", "minor-contract-fail", "minor-compat-risk", "docs-only",
))
DEMO_DIR = "pr-auto-merge/demo/npm"
DEMO_PATHS = frozenset(f"{DEMO_DIR}/{name}" for name in ("package.json", "package-lock.json"))
SHA = Annotated[str, Field(pattern=r"^[a-f0-9]{40}$")]
PathText = Annotated[str, Field(min_length=1, max_length=500)]
Category = Literal["dependency_update", "docs_only", "pipeline", "mixed", "unknown"]
CATEGORIES = ("dependency_update", "docs_only", "pipeline", "mixed", "unknown")
CheckKind = Literal["npm", "markdown"]
OPTIONAL_NULL_RELEASE_NOTE = (
    "The serializer now omits `displayName` when explicitly set to `null`. The previous version emitted "
    "`\"displayName\": null`. The `customerId` contract check does not exercise this optional field. "
    "Downstream handling of the difference has not been verified."
)


def demo_release_note(name: str, before: str, after: str) -> str | None:
    if (name, before, after) == ("example-serializer", "1.2.0", "1.4.0"):
        return OPTIONAL_NULL_RELEASE_NOTE
    return None


class WireModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class ChangedFile(WireModel):
    path: PathText
    status: Literal["added", "modified", "removed", "renamed", "copied", "changed", "unchanged"]
    previous_path: PathText | None
    excerpt: Annotated[str, Field(max_length=4000)] | None
    incomplete: bool


class Dependency(WireModel):
    ecosystem: Literal["npm"]
    name: Annotated[str, Field(min_length=1, max_length=100)]
    declared_before: Annotated[str, Field(max_length=300)]
    declared_after: Annotated[str, Field(max_length=300)]
    before: Annotated[str, Field(max_length=100)]
    after: Annotated[str, Field(max_length=100)]
    source: Literal["demo_manifest_lockfile"]


class Signal(WireModel):
    id: Annotated[str, Field(min_length=1, max_length=120)]
    source: Annotated[str, Field(min_length=1, max_length=160)]
    sha: SHA
    status: Literal["pass", "fail", "pending"]
    check_kind: CheckKind = "npm"

    def evidence(self, logical_id: str) -> Evidence:
        return Evidence(logical_id, self.sha, self.status)


class DemoSnapshot(WireModel):
    version: Literal[1]
    repository: Literal["voodoo-patch/FrontierWeekHack"]
    base_ref: Literal["demo/pr-intake-base"]
    number: Annotated[int, Field(gt=0)]
    event: Literal["opened", "reopened", "synchronize", "workflow_run"]
    head: SHA
    base: SHA
    merge_base: SHA
    author: Annotated[str, Field(min_length=1, max_length=100)]
    files: Annotated[list[ChangedFile], Field(max_length=40)]
    files_complete: bool
    dependency: Dependency | None
    release_note: Annotated[str, Field(max_length=500)] | None = None
    coverage: Literal["verified", "verified_docs", "unsupported", "incomplete", "not_dependency_only"]
    check_kind: CheckKind = "npm"
    dependency_graph: Literal["matched", "not_available", "not_comparable", "conflict"]
    ci: Signal | None
    contract: Signal | None
    approval: Signal | None
    code_owner: Signal | None
    draft: bool
    mergeable: bool | None
    changes_requested: bool
    blocking_thread: bool
    reviews_complete: bool
    review_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")] | None = None

    @model_validator(mode="after")
    def consistent(self):
        if type(self.version) is not int or (self.coverage == "verified") != (self.dependency is not None):
            raise ValueError("inconsistent evidence coverage")
        paths = {f.path for f in self.files}
        if len(paths) != len(self.files):
            raise ValueError("duplicate paths")
        if self.dependency and (
            not self.files_complete or paths != DEMO_PATHS
            or any(f.status != "modified" or f.previous_path for f in self.files)
        ):
            raise ValueError("verified dependency changes require both demo files only")
        dep = self.dependency
        expected_note = demo_release_note(dep.name, dep.before, dep.after) if dep else None
        if self.release_note != expected_note:
            raise ValueError("release evidence does not match the verified demo dependency transition")
        if any(s and s.sha != self.head for s in (self.ci, self.contract, self.approval, self.code_owner)):
            raise ValueError("live evidence must refer to the exact head")
        if self.coverage == "verified_docs" and (
            self.check_kind != "markdown" or not self.files_complete or self.merge_base != self.base or not paths
            or any(not ordinary_markdown(f.path) or f.status not in {"added", "modified"}
                   or f.previous_path is not None or f.incomplete or not f.excerpt for f in self.files)
        ):
            raise ValueError("docs scope requires complete ordinary Markdown additions or edits")
        if self.dependency and self.check_kind != "npm":
            raise ValueError("dependency scope requires npm checks")
        if any(s and s.check_kind != self.check_kind for s in (self.ci, self.contract)):
            raise ValueError("check evidence type does not match the verified change scope")
        return self

    def to_snapshot(self) -> "PrSnapshot":
        dep = self.dependency
        pr = PullRequest(
            id=f"{self.repository}#{self.number}", sha=self.head,
            dependency=dep.name if dep else "", before=dep.before if dep else "", after=dep.after if dep else "",
            paths=tuple(dict.fromkeys(p for f in self.files for p in (f.path, f.previous_path) if p)),
            caller=self.author, text="", visible_api_change=False, serialized_field="",
            ci=self.ci.evidence("ci") if self.ci else None,
            contract=self.contract.evidence(DOCS_CHECK_ID if self.check_kind == "markdown" else CONTRACT_CHECK_ID)
            if self.contract else None,
            approval=self.approval.evidence("approval") if self.approval else None,
            code_owner_review=self.code_owner.evidence("code-owner") if self.code_owner else None,
            draft=self.draft, conflict=self.mergeable is False, changes_requested=self.changes_requested,
            blocking_thread=self.blocking_thread,
        )
        return PrSnapshot(pr, self)


@dataclass(frozen=True)
class PrSnapshot:
    pr: PullRequest
    live: DemoSnapshot | None = None

    @property
    def docs_only(self) -> bool:
        return self.live is not None and self.live.coverage == "verified_docs"

    @property
    def category(self) -> Category:
        if self.live is None or self.live.coverage == "verified":
            return "dependency_update"
        paths = self.pr.paths
        if self.docs_only or (paths and all(map(ordinary_markdown, paths))):
            return "docs_only"
        if paths and all(p.startswith(".github/workflows/") for p in paths):
            return "pipeline"
        return "unknown"

    @property
    def scope_reason(self) -> str | None:
        if self.live is None:
            return None
        if not self.live.files_complete:
            return "pr_files_incomplete"
        if self.live.check_kind == "markdown" and not self.docs_only:
            return "markdown_scope_unverified"
        if self.live.coverage not in {"verified", "verified_docs"}:
            return "dependency_unverified"
        return None

    @property
    def evidence_gap(self) -> str | None:
        if self.live is None:
            return None
        if self.live.mergeable is None:
            return "mergeability_unknown"
        if not self.live.reviews_complete:
            return "review_state_incomplete"
        return None

    def classifier_input(self) -> dict:
        payload = {
            "sha": self.pr.sha, "files": [
                {"id": f"file:{i}", **f.model_dump()} for i, f in enumerate(
                    self.live.files if self.live else [
                        ChangedFile(path=p, status="modified", previous_path=None, excerpt=None, incomplete=False)
                        for p in self.pr.paths
                    ], 1,
                )
            ],
        }
        if self.live:
            payload.update(coverage=self.live.coverage, files_complete=self.live.files_complete,
                           verified_dependency=self.live.dependency.model_dump() if self.live.dependency else None)
        else:
            payload["verified_dependency"] = {
                "name": self.pr.dependency, "before": self.pr.before, "after": self.pr.after,
            }
        return payload


class Classification(WireModel):
    sha: SHA
    category: Category
    subtype: Literal["major", "minor", "patch", "other"] | None
    evidence: list[Annotated[str, Field(pattern=r"^file:[1-9][0-9]*$")]]
    unknowns: list[Annotated[str, Field(min_length=1, max_length=250)]]

    def verify(self, snapshot: PrSnapshot) -> None:
        pr = snapshot.pr
        refs = {f"file:{i}" for i in range(1, 1 + (len(snapshot.live.files) if snapshot.live else len(pr.paths)))}
        if (self.sha != pr.sha or not set(self.evidence) <= refs
                or (self.category != "unknown" and not self.evidence)
                or (self.category != "dependency_update" and self.subtype is not None)):
            raise ValueError("classification is not bound to the snapshot")
        if (snapshot.category == "dependency_update"
                and (self.category != snapshot.category or self.subtype != version_category(pr.before, pr.after))):
            raise ValueError("classification contradicts verified dependency facts")
        if snapshot.docs_only and (self.category != "docs_only" or set(self.evidence) != refs):
            raise ValueError("classification contradicts verified Markdown scope")
        if self.category == "docs_only" and any(
            p.startswith((".github/", "deploy/", "access/", "migrations/"))
            or re.search(r"(^|/)(?:package(?:-lock)?\.json|go\.(?:mod|sum)|pom\.xml|[^/]+\.csproj)$", p)
            for p in pr.paths
        ):
            raise ValueError("docs-only classification contradicts changed paths")
