import json
from pathlib import Path

from .policy import CONTRACT_CHECK_ID, Evidence, PullRequest
from .snapshot import DEMO_BASE, DEMO_DIR, DEMO_REPO, ChangedFile, CheckKind, DemoSnapshot, Dependency, Signal


CASES = Path(__file__).resolve().parents[1] / "challenge-1-build" / "pr_cases.json"
DOCS_PATH = "pr-auto-merge/README.md"
DOCS_PROSE = "For the workshop, start with the local prototype before connecting to the hosted workflow."


def contract_check(sha: str, serialized_field: str) -> Evidence:
    payload = json.loads(json.dumps({serialized_field: 123}))
    status = "pass" if payload == {"customerId": 123} else "fail"
    return Evidence(CONTRACT_CHECK_ID, sha, status)


def load_cases() -> dict[str, PullRequest]:
    cases = {}
    for row in json.loads(CASES.read_text(encoding="utf-8")):
        sha = row["sha"]
        pr = PullRequest(
            **row, paths=("package.json", "package-lock.json"), caller="dependabot[bot]", text="",
            visible_api_change=False, ci=Evidence("ci", sha, "pass"),
            contract=contract_check(sha, row["serialized_field"]), approval=Evidence("approval", sha, "pass"),
            code_owner_review=Evidence("code-owner", sha, "pass"),
        )
        cases[pr.id] = pr
    return cases


def live_smoke_snapshot(*, markdown: bool) -> DemoSnapshot:
    pr = load_cases()["minor-pass"]
    kind: CheckKind = "markdown" if markdown else "npm"
    before, after = (f"file:vendor/{pr.dependency}-{version}" for version in (pr.before, pr.after))
    dependency = None if markdown else Dependency(
        ecosystem="npm", name=pr.dependency, before=pr.before, after=pr.after, declared_before=before,
        declared_after=after, source="demo_manifest_lockfile",
    )
    edits = [(DOCS_PATH, f"@@ -1,0 +2,2 @@\n+\n+{DOCS_PROSE}")] if markdown else [
        (f"{DEMO_DIR}/{path}", f"@@ -1 +1 @@\n-{before}\n+{after}") for path in pr.paths
    ]
    return DemoSnapshot(
        version=1, number=1, repository=DEMO_REPO, base_ref=DEMO_BASE, event="opened",
        head=pr.sha, base="0" * 40, merge_base="0" * 40, author="demo-fixture", files=[
            ChangedFile(path=path, status="modified", previous_path=None, excerpt=diff, incomplete=False)
            for path, diff in edits
        ], files_complete=True, dependency=dependency, check_kind=kind,
        coverage="verified_docs" if markdown else "verified", dependency_graph="not_comparable",
        ci=Signal(id="1", source="smoke:ci", sha=pr.sha, status="pass", check_kind=kind),
        contract=Signal(id="2", source="smoke:contract", sha=pr.sha, status="pass", check_kind=kind),
        approval=None, code_owner=None, draft=False, mergeable=True,
        changes_requested=False, blocking_thread=False, reviews_complete=True,
    )
