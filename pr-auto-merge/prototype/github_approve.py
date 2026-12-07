from urllib.error import HTTPError
from urllib.parse import quote

from .github_api import TrustedJob, pr_graphql, run_command, write_outputs
from .github_evidence import receipt_from_output, verified_snapshot
from .github_writeback import approval_id, assessed_pr, bot_review, recommendation_from_output, verify_eligibility
from .snapshot import DEMO_BASE


REQUIRED_CHECKS = """
query($owner:String!, $repo:String!, $number:Int!) {
  repository(owner:$owner, name:$repo) {
    pullRequest(number:$number) {
      headRefOid baseRefOid
      baseRef { refUpdateRule { requiredStatusCheckContexts } }
      commits(last:1) { nodes { commit { oid statusCheckRollup { ...RequiredContexts } } } }
      potentialMergeCommit { statusCheckRollup { ...RequiredContexts } }
    }
  }
}
fragment RequiredContexts on StatusCheckRollup {
  contexts(first:100) {
    pageInfo { hasNextPage }
    nodes {
      ... on CheckRun { name status conclusion isRequired(pullRequestNumber:$number) }
      ... on StatusContext { context state isRequired(pullRequestNumber:$number) }
    }
  }
}
"""


def verify_required_checks(github, number, head, base):
    state = pr_graphql(github, number, REQUIRED_CHECKS)
    if (state["headRefOid"], state["baseRefOid"]) != (head, base):
        raise ValueError("PR head or base changed while reading required checks")
    commits = state["commits"]["nodes"]
    if len(commits) != 1 or commits[0]["commit"]["oid"] != head or not state["baseRef"]:
        raise ValueError("Cannot verify the PR's required checks")
    rule = state["baseRef"]["refUpdateRule"]
    required_names = set(rule["requiredStatusCheckContexts"]) if rule else set()
    rules = github.repo(f"rules/branches/{quote(DEMO_BASE, safe='')}")
    for rule in rules:
        if rule["type"] == "required_status_checks":
            required_names.update(item["context"] for item in rule["parameters"]["required_status_checks"])
    passed = set()
    for commit in (commits[0]["commit"], state["potentialMergeCommit"]):
        if not commit or not commit["statusCheckRollup"]:
            continue
        contexts = commit["statusCheckRollup"]["contexts"]
        if contexts["pageInfo"]["hasNextPage"]:
            raise ValueError("Cannot verify all required check contexts")
        for node in contexts["nodes"]:
            if not node or type(node.get("isRequired")) is not bool:
                raise ValueError("Cannot verify a PR check context")
            name = node["name"] if "name" in node else node["context"]
            if not node["isRequired"] and name not in required_names:
                continue
            if "state" in node:
                success = node["state"] == "SUCCESS"
            else:
                success = node["status"] == "COMPLETED" and node["conclusion"] == "SUCCESS"
            if not success:
                raise ValueError("At least one required GitHub check is not passing")
            passed.add(name)
    if not required_names <= passed:
        raise ValueError("At least one required GitHub check has not reported a result")


def approve_pr(github, event, recommendation, *, refresh):
    pr = verify_eligibility(github, event, recommendation, refresh)
    head = recommendation.assessed_sha
    verify_required_checks(github, pr["number"], head, recommendation.assessed_base)
    existing = bot_review(github, pr, head)
    if existing:
        approved = approval_id(existing, head)
        if approved is None:
            raise ValueError("The Actions bot's review was dismissed or is not an active approval")
        return approved
    assessed_pr(github, event, recommendation)
    try:
        review = github.repo(f"pulls/{pr['number']}/reviews", method="POST", data={
            "event": "APPROVE", "commit_id": head,
        })
    except HTTPError as exc:
        if exc.code == 403:
            raise ValueError("GitHub rejected the approval (403); verify the repository Actions approval setting "
                             "and the job's pull-requests permission") from exc
        raise
    approved = approval_id(review, head)
    if approved is None:
        raise ValueError("GitHub did not confirm an approval by the Actions bot on the assessed head")
    return approved


def approve(job: TrustedJob):
    receipt = receipt_from_output()
    decision = recommendation_from_output()
    review_id = approve_pr(job.github, receipt.pr_context(), decision,
                           refresh=lambda: verified_snapshot(job, receipt))
    write_outputs(review_id=review_id)
    return 0


def main():
    return run_command("approve", "Approve an eligible PR at the assessed head.", approve)


if __name__ == "__main__":
    raise SystemExit(main())
