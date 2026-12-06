import json
from pathlib import Path

from .policy import CONTRACT_CHECK_ID, Evidence, PullRequest


CASES = Path(__file__).resolve().parents[1] / "challenge-1-build" / "pr_cases.json"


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
