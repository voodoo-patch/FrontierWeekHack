import os

from .github_api import BOT_LOGIN, active_reviews, current_pr, event_pr, is_actions_bot
from .github_decision import Recommendation, evidence_digest
from .github_scope import check_kind
from .policy import LIVE_POLICY_VERSION, check_merge_evidence
from .snapshot import DEMO_PATHS


WAITING = {
    "review_required": "GitHub still requires review (for example, a code owner or another approver).",
    "out_of_date": "GitHub requires the PR branch to be up to date.",
    "checks_or_rules": "GitHub has not cleared required checks or other merge rules.",
    "readiness_unknown": "GitHub did not confirm that the PR is ready to merge.",
}


def assessed_pr(github, event, recommendation, *, merged_sha=None):
    expected = event_pr(event)
    if (recommendation.assessed_sha, recommendation.assessed_base) != (
        expected["head"]["sha"], expected["base"]["sha"],
    ):
        raise ValueError("Recommendation does not match the source head and base")
    pr = current_pr(github, expected, merged_sha=merged_sha)
    if merged_sha is None and pr["base"]["sha"] != recommendation.assessed_base:
        raise ValueError("PR base changed since assessment")
    return pr


def verify_eligibility(github, event, recommendation, refresh):
    expected_kind = check_kind(event_pr(event)["head"]["ref"])
    if (recommendation.policy_outcome != "eligible" or recommendation.policy_reason != "policy_passed"
            or recommendation.agent_error is not None or recommendation.check_kind != expected_kind
            or recommendation.contract_check != ("not_applicable" if expected_kind == "markdown" else "pass")
            or recommendation.policy_version != LIVE_POLICY_VERSION):
        raise ValueError("GitHub automation requires a successful current-policy recommendation")
    assessed_pr(github, event, recommendation)
    latest = refresh()
    if (latest.number != event_pr(event)["number"] or latest.check_kind != expected_kind or not latest.review_digest
            or evidence_digest(latest) != recommendation.evidence_digest):
        raise ValueError("PR evidence changed since assessment; reassess before write-back")
    fresh = latest.to_snapshot()
    blocker = check_merge_evidence(fresh.pr, recommendation.assessed_sha, allowed_paths=DEMO_PATHS,
                                   scope_reason=fresh.scope_reason, evidence_gap=fresh.evidence_gap,
                                   require_reviews=False, docs_only=fresh.docs_only)
    if blocker is not None:
        raise ValueError(f"Current PR evidence failed policy: {blocker.reason}")
    return assessed_pr(github, event, recommendation)


def bot_review(github, pr, head):
    if pr["user"]["login"].lower() == BOT_LOGIN or is_actions_bot(pr["user"]):
        raise ValueError("The Actions bot cannot approve its own PR")
    reviews, complete = github.list(f"pulls/{pr['number']}/reviews")
    if not complete:
        raise ValueError("Cannot verify complete PR reviews")
    exact = [row for row in reviews if row.get("commit_id") == head and is_actions_bot(row.get("user"))]
    return active_reviews(exact).get(BOT_LOGIN)


def approval_id(review, head):
    if (review and is_actions_bot(review.get("user")) and review.get("commit_id") == head
            and review["state"] == "APPROVED" and type(review["id"]) is int and review["id"] > 0):
        return review["id"]
    return None


def recommendation_from_output() -> Recommendation:
    return Recommendation.model_validate_json(os.environ["PR_RECOMMENDATION"])


def review_id_from_output():
    return int(os.environ["PR_REVIEW_ID"]) if os.environ.get("PR_REVIEW_ID") else None
