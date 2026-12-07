import os
import time

from .github_api import TrustedJob, exact_sha, pr_graphql, run_command, write_outputs
from .github_evidence import receipt_from_output, verified_snapshot
from .github_writeback import (
    WAITING, approval_id, assessed_pr, bot_review, recommendation_from_output, review_id_from_output, verify_eligibility,
)
from .snapshot import DEMO_BASE


MERGE_READINESS = """
query($owner:String!, $repo:String!, $number:Int!) {
  repository(owner:$owner, name:$repo) {
    pullRequest(number:$number) {
      headRefOid baseRefOid mergeable mergeStateStatus reviewDecision
    }
  }
}
"""


def merge_wait_reason(github, number, recommendation):
    for attempt in range(3):
        state = pr_graphql(github, number, MERGE_READINESS)
        if (state["headRefOid"], state["baseRefOid"]) != (recommendation.assessed_sha, recommendation.assessed_base):
            raise ValueError("PR head or base changed during merge preflight")
        if state["mergeStateStatus"] == "BEHIND":
            return "out_of_date"
        if state["reviewDecision"] in {"REVIEW_REQUIRED", "CHANGES_REQUESTED"}:
            reason = "review_required"
        elif state["mergeStateStatus"] in {"BLOCKED", "UNSTABLE"}:
            reason = "checks_or_rules"
        elif (state["mergeable"], state["mergeStateStatus"], state["reviewDecision"]) == (
            "MERGEABLE", "CLEAN", "APPROVED",
        ):
            return None
        else:
            reason = "readiness_unknown"
        if attempt < 2:
            time.sleep(2)
    return reason


def merge_pr(github, event, recommendation, *, enabled, review_id, refresh):
    if enabled != "true":
        return None, None
    pr = verify_eligibility(github, event, recommendation, refresh)
    head = recommendation.assessed_sha
    if not review_id or approval_id(bot_review(github, pr, head), head) != review_id:
        raise ValueError("The assessed head no longer has the confirmed Actions bot approval")
    waiting = merge_wait_reason(github, pr["number"], recommendation)
    if waiting:
        return None, waiting
    pr = verify_eligibility(github, event, recommendation, refresh)
    if approval_id(bot_review(github, pr, head), head) != review_id:
        raise ValueError("The Actions bot approval changed during merge preflight")
    assessed_pr(github, event, recommendation)
    # GitHub atomically checks the head SHA and applies its normal merge rules.
    result = github.repo(f"pulls/{pr['number']}/merge", method="PUT", data={"sha": head})
    if result.get("merged") is not True:
        raise ValueError("GitHub did not merge the assessed revision")
    return exact_sha(result["sha"]), None


def merge(job: TrustedJob):
    receipt = receipt_from_output()
    decision = recommendation_from_output()
    merged, waiting = merge_pr(job.github, receipt.pr_context(), decision,
                               enabled=os.environ.get("PR_DEMO_AUTO_MERGE"), review_id=review_id_from_output(),
                               refresh=lambda: verified_snapshot(job, receipt))
    if not merged and not waiting:
        raise ValueError("The merge job ran without explicit opt-in")
    write_outputs(merged_sha=merged or "", waiting=waiting or "")
    print(f"Merged the assessed head into {DEMO_BASE} as {merged}" if merged else WAITING[waiting])
    return 0


def main():
    return run_command("merge", "Merge the assessed, approved PR head if GitHub is ready.", merge)


if __name__ == "__main__":
    raise SystemExit(main())
