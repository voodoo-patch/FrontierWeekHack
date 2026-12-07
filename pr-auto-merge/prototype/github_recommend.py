import json
import os
import re
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from .github_api import TrustedJob, run_command, write_outputs
from .github_decision import Recommendation, evidence_digest
from .github_evidence import receipt_from_output, verified_snapshot
from .github_scope import DOCS_CHECK_SUMMARY
from .policy import LIVE_POLICY_VERSION
from .snapshot import DemoSnapshot


def invoke(snapshot: DemoSnapshot):
    from azure.identity import AzureCliCredential

    from .deploy_hosted import NAME

    endpoint = os.environ.get("PROJECT_CONNECTION_STRING", "").rstrip("/")
    if not re.fullmatch(r"https://[a-z0-9-]+\.services\.ai\.azure\.com/api/projects/[a-zA-Z0-9_.-]+", endpoint):
        raise ValueError("Set PROJECT_CONNECTION_STRING to the configured demo project HTTPS endpoint")
    with AzureCliCredential() as credential:
        request = Request(f"{endpoint}/agents/{NAME}/endpoint/protocols/invocations?api-version=v1",
                          data=json.dumps({"demo_snapshot": snapshot.model_dump()}).encode(),
                          headers={"Authorization": f"Bearer {credential.get_token('https://ai.azure.com/.default').token}",
                                   "Content-Type": "application/json"})
        try:
            with urlopen(request, timeout=180) as result:
                data = json.load(result)
        except HTTPError as exc:
            if exc.code != 502:
                raise
            with exc:
                raw = exc.read(16_384)
            try:
                data = json.loads(raw)
            except ValueError:
                raise ValueError("Hosted agent returned an unstructured upstream failure") from None
    if (not isinstance(data, dict) or data["assessed_sha"] != snapshot.head
            or data.get("recommendation_only") is not True
            or data["outcome"] not in {"eligible", "blocked", "needs human review"}
            or data["outcome"] != data["policy_outcome"]
            or (data["agent_error"] and data["outcome"] == "eligible")):
        raise ValueError("Hosted response is not a recommendation for the requested revision")
    if data["policy_version"] != LIVE_POLICY_VERSION:
        raise ValueError("The hosted agent must run the current live approval policy before write-back")
    return data


def recommend(job: TrustedJob):
    receipt = receipt_from_output()
    snap = verified_snapshot(job, receipt)
    data = invoke(snap)
    if snap != verified_snapshot(job, receipt):
        raise ValueError("PR evidence changed during assessment; reassess")
    summary = {key: data[key] for key in ("assessed_sha", "policy_outcome", "policy_reason",
                                          "policy_version", "contract_check", "trace_id", "agent_error")}
    review_topic = (
        "optional_null_compatibility"
        if (snap.release_note and snap.ci and snap.ci.status == "pass" and snap.contract
            and snap.contract.status == "pass" and summary["policy_reason"] == "assessment_uncertain")
        else None
    )
    recommendation = Recommendation(**summary, assessed_base=snap.base, evidence_digest=evidence_digest(snap),
                                    check_kind=snap.check_kind, review_topic=review_topic)
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as output:
        print("### PR recommendation\n\n```json", file=output)
        print(json.dumps({**summary, "check_kind": snap.check_kind}, indent=2), "\n```", file=output)
        if summary["contract_check"] == "not_applicable" and snap.check_kind == "markdown":
            print(DOCS_CHECK_SUMMARY, file=output)
    write_outputs(decision=recommendation.model_dump_json(), policy_outcome=recommendation.policy_outcome,
                  merge_enabled=str(os.environ.get("PR_DEMO_AUTO_MERGE") == "true").lower())
    return int(recommendation.agent_error is not None)


def main():
    return run_command("recommend", "Assess verified demo evidence in Foundry.", recommend)


if __name__ == "__main__":
    raise SystemExit(main())
