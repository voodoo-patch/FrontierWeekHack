import os

from .github_api import TrustedJob, actions_attempt, event_pr, exact_sha, is_actions_bot, run_command
from .github_evidence import receipt_from_output, verify_source_run
from .github_scope import DOCS_CHECK_SUMMARY, check_kind
from .github_writeback import WAITING, approval_id, assessed_pr, bot_review, recommendation_from_output, review_id_from_output
from .snapshot import DEMO_BASE, DEMO_REPO


COMMENT_MARKER = "<!-- frontierweek-pr-intake:v1 -->"


def report_pr(github, event, recommendation, *, run_url, review_id, merge_result, merged_sha, waiting=None):
    if (recommendation.check_kind != check_kind(event_pr(event)["head"]["ref"])
            or merge_result not in {"success", "failure", "skipped"}
            or (merge_result == "success" and (not review_id or bool(merged_sha) == bool(waiting)))
            or (merge_result != "success" and (merged_sha or waiting))
            or (waiting and waiting not in WAITING)
            or (review_id and recommendation.policy_outcome != "eligible")):
        raise ValueError("Cannot verify the merge job result")
    if merged_sha:
        exact_sha(merged_sha)
    pr = assessed_pr(github, event, recommendation, merged_sha=merged_sha)
    active = (not review_id or bool(merged_sha)
              or approval_id(bot_review(github, pr, recommendation.assessed_sha), recommendation.assessed_sha)
              == review_id)
    if merged_sha:
        title = ":white_check_mark: Merged"
        next_step = f"Merged into `{DEMO_BASE}` as `{merged_sha}`."
    elif not active:
        title = ":warning: Approval no longer active"
        next_step = "GitHub no longer shows the bot's approval on the assessed head. Review the PR before merging."
    elif merge_result == "failure":
        title = ":warning: Merge did not complete"
        next_step = "Auto-merge did not complete. Inspect the run and reassess before retrying."
    elif waiting:
        title = ":hourglass_flowing_sand: Approved by automation - waiting on GitHub"
        next_step = WAITING[waiting]
    elif review_id:
        title = ":white_check_mark: Approved by automation"
        next_step = ("Policy marks this PR eligible for merge; GitHub readiness was not verified. "
                     "Auto-merge is disabled, so the PR stays open."
                     if recommendation.check_kind == "markdown" else "Auto-merge is disabled. The PR stays open.")
    elif recommendation.policy_outcome == "eligible":
        title = ":warning: Approval not confirmed"
        next_step = "Inspect the approval job. No automated merge was attempted."
    else:
        title = (":no_entry: Blocked" if recommendation.policy_outcome == "blocked"
                 else ":warning: Needs human review")
        next_step = ("The Markdown scope check failed; the npm contract was not run."
                     if recommendation.policy_reason == "contract_fail" and recommendation.check_kind == "markdown"
                     else "Fix the failing `customerId` contract check before retrying."
                     if recommendation.policy_reason == "contract_fail"
                     else "A maintainer should review the evidence and resolve the stated blocker.")
        if (recommendation.review_topic == "optional_null_compatibility"
                and recommendation.policy_outcome == "needs human review"
                and recommendation.policy_reason == "assessment_uncertain"):
            next_step = ("CI and the `customerId` contract passed. The release note says the serializer now "
                         "omits `displayName` when it is explicitly `null`. Check whether downstream "
                         "consumers distinguish a missing field from an explicit `null`.")
    contract = f"`{recommendation.contract_check}`"
    if recommendation.check_kind == "markdown":
        contract = (DOCS_CHECK_SUMMARY if recommendation.contract_check == "not_applicable"
                    else f"Markdown scope check: {contract}; the npm runtime contract was not run.")
    body = (
        f"{COMMENT_MARKER}\n### PR recommendation: {title}\n\n"
        f"- Reason: `{recommendation.policy_reason}` (`{recommendation.policy_version}`)\n"
        f"- Assessed head: `{recommendation.assessed_sha}`\n"
        f"- Contract check: {contract}\n"
        f"- Evidence: [Actions run]({run_url}), trace `{recommendation.trace_id}`\n"
        f"\n**Next step:** {next_step}"
    )
    path = f"issues/{pr['number']}/comments"
    comments, complete = github.list(path)
    if not complete:
        raise ValueError("Cannot verify existing recommendation comments")
    existing = [c for c in comments if is_actions_bot(c.get("user"))
                and (c.get("body") or "").startswith(COMMENT_MARKER + "\n")]
    if len(existing) > 1:
        raise ValueError("Multiple bot recommendation comments found; resolve before retrying")
    assessed_pr(github, event, recommendation, merged_sha=merged_sha)
    if not existing:
        github.repo(path, method="POST", data={"body": body})
    elif existing[0]["body"] != body:
        github.repo(f"issues/comments/{existing[0]['id']}", method="PATCH", data={"body": body})


def report(job: TrustedJob):
    receipt = receipt_from_output()
    decision = recommendation_from_output()
    review_id = review_id_from_output()
    if verify_source_run(job.github, job.event) != (receipt.run_id, receipt.attempt):
        raise ValueError("The CI receipt does not identify the current source attempt")
    run_id, attempt = actions_attempt()
    report_pr(job.github, receipt.pr_context(), decision, review_id=review_id,
              run_url=f"https://github.com/{DEMO_REPO}/actions/runs/{run_id}/attempts/{attempt}",
              merge_result=os.environ["PR_MERGE_RESULT"], merged_sha=os.environ["PR_MERGE_SHA"] or None,
              waiting=os.environ["PR_MERGE_WAITING"] or None)
    return 0


def main():
    return run_command("report", "Publish verified demo PR outcomes in the bot comment.", report)


if __name__ == "__main__":
    raise SystemExit(main())
