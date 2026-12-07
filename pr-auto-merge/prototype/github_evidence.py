import argparse
import json
import os
from pathlib import Path
from typing import Annotated, Literal
from urllib.error import HTTPError

from pydantic import Field

from .github_api import (
    SOURCE_PATH, SOURCE_WORKFLOW, TrustedJob, actions_attempt, active_reviews, current_pr, event_pr, exact_sha,
    is_actions_bot, pr_graphql, run_job, unique_object, write_outputs,
)
from .github_decision import digest
from .github_scope import CI_MODES, DOCS_CHECK_SUMMARY, changes, check_kind, tested_revision
from .policy import SEMVER
from .snapshot import DEMO_BASE, DEMO_PATHS, DEMO_REPO, SHA, CheckKind, DemoSnapshot, Signal, WireModel, demo_release_note


CHECK_NAMES = {"ci": "Trusted demo CI", "contract": "Trusted demo contract"}
CI_JOB_NAMES = {"ci": "Run demo CI", "contract": "Run demo contract"}
DEMO_REPO_ID = 1478003248
CHECKS_APP_ID = 15368
REVIEW_THREADS = """
query($owner:String!, $repo:String!, $number:Int!) {
  repository(owner:$owner, name:$repo) {
    pullRequest(number:$number) {
      headRefOid baseRefOid
      reviewThreads(first:100) {
        nodes { id isResolved }
        pageInfo { hasNextPage }
      }
    }
  }
}
"""


def verify_source_run(github, event):
    if (event["action"] != "completed" or event["repository"]["id"] != DEMO_REPO_ID
            or event["repository"]["full_name"] != DEMO_REPO):
        raise ValueError("Unexpected source event")
    trigger = event["workflow_run"]
    run_id, attempt = trigger["id"], trigger["run_attempt"]
    if any(type(value) is not int or value < 1 for value in (run_id, attempt)):
        raise ValueError("Invalid source run or attempt")
    workflow = github.repo(f"actions/workflows/{SOURCE_WORKFLOW}")
    run = github.repo(f"actions/runs/{run_id}")
    if (workflow["path"] != SOURCE_PATH or run["path"] != SOURCE_PATH or run["id"] != run_id
            or run["workflow_id"] != workflow["id"] or run["workflow_id"] != trigger["workflow_id"]
            or run["run_attempt"] != attempt or run["event"] != "pull_request_target"
            or run["status"] != "completed" or run["conclusion"] not in {"success", "failure"}
            or run["repository"]["id"] != DEMO_REPO_ID):
        raise ValueError("Cannot verify a completed trusted demo CI run")
    return run_id, attempt


PositiveId = Annotated[int, Field(gt=0)]


class PublishedCheck(WireModel):
    id: PositiveId
    conclusion: Literal["success", "failure"]


class CiReceipt(WireModel):
    version: Literal[1]
    run_id: PositiveId
    attempt: PositiveId
    workflow_sha: SHA
    number: PositiveId
    head_ref: Annotated[str, Field(max_length=80)]
    head: SHA
    base: SHA
    ci: PublishedCheck
    contract: PublishedCheck
    check_kind: CheckKind = "npm"

    def pr_context(self):
        repository = {"full_name": DEMO_REPO}
        return {"action": "workflow_run", "repository": repository, "pull_request": {
            "number": self.number,
            "head": {"sha": self.head, "ref": self.head_ref, "repo": repository},
            "base": {"sha": self.base, "ref": DEMO_BASE, "repo": repository},
        }}


def check_metadata(mode, run_id, attempt, base, kind: CheckKind = "npm"):
    suffix = ":markdown" if kind == "markdown" else ""
    return {
        "name": CHECK_NAMES[mode],
        "external_id": f"frontierweek:{run_id}:{attempt}:{base}:{mode}{suffix}",
    }


def publish_ci(github, event, *, run_id, attempt, workflow_sha, outcomes):
    expected = event_pr(event)
    pr = current_pr(github, expected)
    head, base = exact_sha(pr["head"]["sha"]), exact_sha(pr["base"]["sha"])
    kind = check_kind(pr["head"]["ref"])
    if base != expected["base"]["sha"]:
        raise ValueError("PR base changed before publishing the demo checks")
    if set(outcomes) != set(CI_MODES) or any(
           conclusion not in {"success", "failure"} or tested != tested_revision(head, base, kind)
           for conclusion, tested in outcomes.values()):
        raise ValueError("Cannot publish incomplete or revision-mismatched CI results")
    checks = {}
    for mode in CI_MODES:
        conclusion, _ = outcomes[mode]
        data = {
            **check_metadata(mode, run_id, attempt, base, kind), "head_sha": head,
            "details_url": f"https://github.com/{DEMO_REPO}/actions/runs/{run_id}/attempts/{attempt}",
            "status": "completed", "conclusion": conclusion,
        }
        if kind == "markdown":
            data["output"] = {"title": "Markdown-only scope", "summary": (
                DOCS_CHECK_SUMMARY if conclusion == "success" else "Markdown-only scope verification failed."
            )}
        response = github.repo("check-runs", method="POST", data=data)
        checks[mode] = PublishedCheck(id=response["id"], conclusion=conclusion)
    return CiReceipt(version=1, run_id=run_id, attempt=attempt, workflow_sha=workflow_sha,
                     number=pr["number"], head_ref=pr["head"]["ref"], head=head, base=base,
                     check_kind=kind, **checks)


def resolve_source(github, event, receipt, trusted_sha):
    run_id, attempt = verify_source_run(github, event)
    if (receipt.run_id, receipt.attempt, receipt.workflow_sha) != (run_id, attempt, trusted_sha):
        raise ValueError("The CI receipt does not match the source attempt and trusted main revision")
    context = receipt.pr_context()
    if receipt.check_kind != check_kind(receipt.head_ref):
        raise ValueError("CI receipt check type does not match the demo head")
    pr = current_pr(github, event_pr(context))
    if pr["base"]["sha"] != receipt.base:
        raise ValueError("PR base changed since the source run")
    jobs, complete = github.list(f"actions/runs/{run_id}/attempts/{attempt}/jobs", "jobs")
    if not complete or any(job["run_id"] != run_id for job in jobs):
        raise ValueError("Cannot verify trusted CI jobs")
    signals = {}
    for mode in CI_MODES:
        published = getattr(receipt, mode)
        matches = [job for job in jobs if job["name"] == CI_JOB_NAMES[mode]]
        if len(matches) != 1 or (matches[0]["status"], matches[0]["conclusion"]) != (
            "completed", published.conclusion,
        ):
            raise ValueError(f"The receipt disagrees with the trusted {mode} job")
        checks = github.repo(f"commits/{receipt.head}/check-runs", query={
            "check_name": CHECK_NAMES[mode], "app_id": CHECKS_APP_ID, "filter": "latest",
        })
        if checks["total_count"] != 1 or len(checks["check_runs"]) != 1:
            raise ValueError(f"Cannot identify the latest published {mode} check on the PR head")
        row = checks["check_runs"][0]
        expected = {
            **check_metadata(mode, run_id, attempt, receipt.base, receipt.check_kind),
            "id": published.id, "head_sha": receipt.head, "status": "completed",
            "conclusion": published.conclusion,
        }
        mismatches = [field for field, value in expected.items() if row.get(field) != value]
        if (row.get("app") or {}).get("id") != CHECKS_APP_ID:
            mismatches.append("app.id")
        if mismatches:
            raise ValueError(
                f"Cannot verify the published {mode} check on the PR head: "
                f"mismatched {', '.join(mismatches)}"
            )
        signals[mode] = Signal(id=str(published.id), source=f"actions:{run_id}:{attempt}:{mode}",
                               sha=receipt.head, status="pass" if published.conclusion == "success" else "fail",
                               check_kind=receipt.check_kind)
    return context, signals


def compare_dependency_graph(github, merge_base, head, dependency):
    try:
        rows = github.repo(f"dependency-graph/compare/{merge_base}...{head}")
    except HTTPError as exc:
        if exc.code not in (403, 404):
            raise
        return "not_available"
    versions = {"removed": [], "added": []}
    for row in rows:
        if (row["name"] == dependency.name and row["ecosystem"] == "npm"
                and row["manifest"] in DEMO_PATHS and row["change_type"] in versions):
            versions[row["change_type"]].append(row["version"])
    if any(len(values) != 1 or not SEMVER.fullmatch(values[0] or "") for values in versions.values()):
        return "not_comparable"
    return "matched" if (versions["removed"][0], versions["added"][0]) == (
        dependency.before, dependency.after,
    ) else "conflict"


def snapshot(github, event, *, signals):
    expected = event_pr(event)
    pr = current_pr(github, expected)
    head, base = exact_sha(pr["head"]["sha"]), exact_sha(pr["base"]["sha"])
    if expected["base"].get("sha", base) != base:
        raise ValueError("PR base changed since the source event")
    merge_base, files, complete, dep, coverage = changes(github, pr)
    graph = compare_dependency_graph(github, merge_base, head, dep) if dep else "not_comparable"
    if graph == "conflict":
        dep, coverage = None, "incomplete"
    number = pr["number"]
    reviews, all_reviews = github.list(f"pulls/{number}/reviews")
    effective = active_reviews(reviews)
    objections = any(row["state"] == "CHANGES_REQUESTED" for row in effective.values())
    review_state = pr_graphql(github, number, REVIEW_THREADS)
    threads = review_state["reviewThreads"]
    if (review_state["headRefOid"], review_state["baseRefOid"]) != (head, base):
        raise ValueError("PR revision changed while reading review evidence")
    if current_pr(github, expected)["base"]["sha"] != base:
        raise ValueError("PR base changed while reading evidence")
    return DemoSnapshot(
        version=1, repository=DEMO_REPO, base_ref=DEMO_BASE, number=number, event=event["action"],
        head=head, base=base, merge_base=merge_base, author=pr["user"]["login"], files=files,
        files_complete=complete, dependency=dep, coverage=coverage, dependency_graph=graph,
        check_kind=check_kind(pr["head"]["ref"]),
        release_note=demo_release_note(dep.name, dep.before, dep.after) if dep else None,
        ci=signals["ci"], contract=signals["contract"],
        approval=None, code_owner=None, draft=pr["draft"], mergeable=pr["mergeable"],
        changes_requested=objections, blocking_thread=any(not t["isResolved"] for t in threads["nodes"]),
        reviews_complete=all_reviews and not threads["pageInfo"]["hasNextPage"],
        # The bot approval is checked separately; it must not invalidate this evidence after submission.
        review_digest=digest({
            "reviews": sorted((row["id"], row["state"], row.get("commit_id")) for row in effective.values()
                              if not is_actions_bot(row.get("user"))),
            "threads": sorted((t["id"], t["isResolved"]) for t in threads["nodes"]),
        }),
    )


def receipt_from_file():
    path = Path(os.environ["RUNNER_TEMP"]) / "pr-demo-ci" / "receipt.json"
    with path.open("rb") as source:
        raw = source.read(4097)
    if len(raw) > 4096:
        raise ValueError("CI receipt exceeds its size limit")
    return CiReceipt.model_validate(json.loads(raw, object_pairs_hook=unique_object))


def receipt_from_output() -> CiReceipt:
    return CiReceipt.model_validate_json(os.environ["CI_RECEIPT"])


def verified_snapshot(job: TrustedJob, receipt: CiReceipt) -> DemoSnapshot:
    context, signals = resolve_source(job.github, job.event, receipt, job.workflow_sha)
    return snapshot(job.github, context, signals=signals)


def publish(job: TrustedJob):
    run_id, attempt = actions_attempt()
    outcomes = {mode: (os.environ[f"{mode.upper()}_RESULT"], os.environ[f"{mode.upper()}_HEAD"]) for mode in CI_MODES}
    receipt = publish_ci(job.github, job.event, run_id=run_id, attempt=attempt, workflow_sha=job.workflow_sha,
                         outcomes=outcomes)
    destination = Path(os.environ["RUNNER_TEMP"]) / "pr-demo-ci"
    destination.mkdir()
    (destination / "receipt.json").write_text(receipt.model_dump_json(), encoding="utf-8")
    return 0


def verify(job: TrustedJob):
    run_id, attempt = verify_source_run(job.github, job.event)
    write_outputs(run_id=run_id, attempt=attempt)
    return 0


def resolve(job: TrustedJob):
    receipt = receipt_from_file()
    resolve_source(job.github, job.event, receipt, job.workflow_sha)
    write_outputs(receipt=receipt.model_dump_json(), number=receipt.number)
    return 0


def main():
    commands = {"publish-ci": publish, "verify-source": verify, "resolve": resolve}
    parser = argparse.ArgumentParser(description="Publish or verify the demo CI receipt.")
    parser.add_argument("mode", choices=commands)
    mode = parser.parse_args().mode
    return run_job(parser, mode, commands[mode], source=mode == "publish-ci")


if __name__ == "__main__":
    raise SystemExit(main())
