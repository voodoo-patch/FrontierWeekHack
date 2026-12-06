import argparse
import asyncio
import json
import os
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from threading import Lock
from typing import TypedDict

from agent_framework import WorkflowBuilder, WorkflowContext, executor

from .agents import ROLES, Agents, AgentUnavailable, LocalAgents, foundry_agents, reviewer_input
from .fixtures import load_cases
from .policy import (
    LIVE_POLICY_VERSION, MAX_RISK, MIN_CONFIDENCE, POLICY_VERSION, Assessment, Decision, PullRequest,
    check_policy, evidence_items, evidence_statuses,
)
from .telemetry import Trace, azure_trace
from .snapshot import DEMO_PATHS, Classification, PrSnapshot


@dataclass(frozen=True)
class Summary:
    pr_id: str
    assessed_sha: str
    outcome: str
    reason: str
    next_step: str


class SimulatedRepository:
    def __init__(self, cases: dict[str, PullRequest]):
        self._lock = Lock()
        self._cases = cases.copy()
        self.merged: dict[str, str] = {}
        self.comments: dict[str, Summary] = {}

    def snapshot(self, pr_id: str) -> PullRequest:
        with self._lock:
            return self._cases[pr_id]

    def update(self, pr: PullRequest) -> None:
        with self._lock:
            self._cases[pr.id] = pr

    def merge(self, pr_id: str, assessment: Assessment, expected_sha: str) -> tuple[Decision, PullRequest]:
        with self._lock:
            current = self._cases[pr_id]
            policy = check_policy(current, assessment, expected_sha)
            if policy.outcome != "eligible":
                return policy, current
            previous = self.merged.get(pr_id)
            if previous is not None and previous != expected_sha:
                return Decision("blocked", "pr_already_merged"), current
            self.merged[pr_id] = expected_sha
            return Decision("merged", "policy_passed" if previous is None else "already_merged"), current

    def comment(self, summary: Summary) -> None:
        with self._lock:
            self.comments[summary.pr_id] = summary


class WorkflowResult(TypedDict):
    pr_id: str
    assessed_sha: str
    outcome: str
    reason: str
    next_step: str
    trace_id: str
    policy_version: str
    contract_check: str
    recommendation: str | None
    agent_error: str | None
    policy_outcome: str
    policy_reason: str
    classification: str | None


@dataclass(frozen=True)
class Classified:
    snapshot: PrSnapshot
    classification: Classification | None
    error: str | None


@dataclass(frozen=True)
class Reviewed:
    classified: Classified
    assessment: Assessment | None
    error: str | None


async def run_workflow(
    repo: SimulatedRepository, pr_id: str, agents: Agents, *, simulate_merge: bool = False,
    trace: Trace | None = None,
) -> WorkflowResult:
    return await assess_snapshot(PrSnapshot(repo.snapshot(pr_id)), agents, repo=repo,
                                 simulate_merge=simulate_merge, trace=trace)


async def assess_snapshot(
    snapshot: PrSnapshot, agents: Agents, *, repo: SimulatedRepository | None = None,
    simulate_merge: bool = False, trace: Trace | None = None,
) -> WorkflowResult:
    if (snapshot.live and repo is not None) or (simulate_merge and repo is None):
        raise ValueError("simulation requires a fixture repository")
    trace = trace if trace is not None else Trace()

    @executor(id="change-classification")
    async def classify(snapshot: PrSnapshot, ctx: WorkflowContext[Classified]) -> None:
        try:
            with trace.span("pr.change_classification") as annotate:
                classification = await asyncio.to_thread(agents.classify, snapshot)
                annotate(category=classification.category)
            with trace.span("pr.classification_handoff"):
                classification.verify(snapshot)
            message = Classified(snapshot, classification, None)
        except ValueError:
            message = Classified(snapshot, None, "invalid_classification")
        except AgentUnavailable:
            message = Classified(snapshot, None, "change_classifier_unavailable")
        await ctx.send_message(message)

    @executor(id="risk-review")
    async def review(classified: Classified, ctx: WorkflowContext[Reviewed]) -> None:
        assessment, error = None, classified.error
        try:
            if classified.classification is not None:
                with trace.span("pr.risk_review") as annotate:
                    assessment = await asyncio.to_thread(agents.assess, classified.snapshot, classified.classification)
                    annotate(risk=assessment.risk, confidence=assessment.confidence, contract=assessment.contract)
        except ValueError:
            error = "invalid_assessment"
        except AgentUnavailable:
            error = "risk_reviewer_unavailable"
        await ctx.send_message(Reviewed(classified, assessment, error))

    @executor(id="policy-decision")
    async def decide(reviewed: Reviewed, ctx: WorkflowContext[None, dict]) -> None:
        classified, assessment, error = reviewed.classified, reviewed.assessment, reviewed.error
        pr, live, classification = classified.snapshot.pr, classified.snapshot.live, classified.classification
        with trace.span("pr.policy") as annotate:
            options = {"allowed_paths": DEMO_PATHS} if live else {}
            policy = check_policy(pr, assessment, pr.sha, scope_reason=classified.snapshot.scope_reason,
                                  evidence_gap=classified.snapshot.evidence_gap,
                                  require_reviews=live is None, docs_only=classified.snapshot.docs_only, **options)
            if policy.reason == "assessment_invalid" and error is not None:
                policy = Decision("needs human review", error)
            if policy.outcome == "eligible" and classification and classification.unknowns:
                policy = Decision("needs human review", "classification_uncertain")
            annotate(outcome=policy.outcome, reason=policy.reason)
        outcome = policy
        if policy.outcome == "eligible" and repo is not None:
            if not simulate_merge:
                outcome = Decision("needs human review", "recommendation_only")
            elif assessment is not None:
                with trace.span("pr.simulated_merge") as annotate:
                    outcome, current = repo.merge(pr.id, assessment, pr.sha)
                    annotate(
                        outcome=outcome.outcome, reason=outcome.reason, current_sha=current.sha,
                        **{f"{key}.status": status for key, status in evidence_statuses(current).items()},
                    )

        next_steps = {
            "contract_fail": ("Fix the failing Markdown scope check; the npm contract was not run."
                              if live and live.check_kind == "markdown"
                              else "Fix the failing customerId serialization check before retrying."),
            "revision_changed": "Reassess the current head.",
            "recommendation_only": "Use the recommendation for manual review; simulation is disabled.",
        }
        next_steps["policy_passed"] = (
            "Eligible for an automated GitHub review; no GitHub write was performed." if live
            else "Review the recommendation in GitHub; no merge was performed."
        )
        next_step = ("None; no real repository was changed." if outcome.outcome == "merged" else
                     next_steps.get(outcome.reason, "Review the evidence and resolve the stated blocker."))
        summary = Summary(pr.id, pr.sha, outcome.outcome, outcome.reason, next_step)
        if repo is not None:
            with trace.span("pr.summary_upsert"):
                repo.comment(summary)
        result: WorkflowResult = {
            "pr_id": summary.pr_id, "assessed_sha": summary.assessed_sha, "outcome": summary.outcome,
            "reason": summary.reason, "next_step": summary.next_step, "trace_id": trace.id,
            "policy_version": policy_version,
            "contract_check": ("not_applicable" if classified.snapshot.docs_only and statuses["contract"] == "pass"
                               else statuses["contract"]),
            "recommendation": "recommend_merge" if policy.outcome == "eligible" else "human_review",
            "agent_error": error, "policy_outcome": policy.outcome, "policy_reason": policy.reason,
            "classification": classification.category if classification else None,
        }
        await ctx.yield_output(result)

    graph = (
        WorkflowBuilder(start_executor=classify, output_from=[decide], name="pr-auto-merge")
        .add_edge(classify, review)
        .add_edge(review, decide)
        .build()
    )
    pr = snapshot.pr
    policy_version = LIVE_POLICY_VERSION if snapshot.live else POLICY_VERSION
    statuses = evidence_statuses(pr, docs_only=snapshot.live is not None and snapshot.live.check_kind == "markdown")
    with trace.span(
        "pr.workflow", pr_id=pr.id, assessed_sha=pr.sha, policy_version=policy_version,
        max_risk=MAX_RISK, min_confidence=MIN_CONFIDENCE, simulate_merge=simulate_merge, sdk_retries=0,
    ) as record:
        for key, evidence in evidence_items(pr).items():
            record(**{f"{key}.status": statuses[key]})
            if evidence is not None:
                record(**{f"{key}.evidence_id": evidence.id})
        record(changes_requested=pr.changes_requested, blocking_thread=pr.blocking_thread)
        events = await graph.run(snapshot)
        outputs = events.get_outputs()
        if len(outputs) != 1:
            raise RuntimeError("The workflow did not produce exactly one result")
        result = outputs[0]
        record(
            recommendation=result["recommendation"] or "unavailable",
            outcome=result["outcome"], reason=result["reason"],
        )
        if result["agent_error"] is not None:
            record(agent_error=result["agent_error"])
        return result


def run(
    repo: SimulatedRepository, pr_id: str, agents: Agents, *, simulate_merge: bool = False,
    trace: Trace | None = None,
) -> WorkflowResult:
    return asyncio.run(run_workflow(repo, pr_id, agents, simulate_merge=simulate_merge, trace=trace))


def main(argv: list[str] | None = None) -> int:
    cases = load_cases()
    parser = argparse.ArgumentParser(description="Run the synthetic PR prototype. Never writes to GitHub.")
    parser.add_argument("--case", choices=cases, default="minor-pass")
    parser.add_argument("--agent-mode", choices=("local", "foundry"), default="local")
    parser.add_argument("--simulate-merge", action="store_true")
    parser.add_argument("--trace", action="store_true", help="Export spans to configured Application Insights.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--fixture-input", action="store_true", help="Print the synthetic evidence used by the reviewer.")
    mode.add_argument("--assessment-only", action="store_true")
    mode.add_argument("--register-hosted-agents", action="store_true")
    args = parser.parse_args(argv)
    if args.register_hosted_agents and args.agent_mode != "foundry":
        parser.error("--register-hosted-agents requires --agent-mode foundry")
    if args.simulate_merge and (args.fixture_input or args.assessment_only or args.register_hosted_agents):
        parser.error("--simulate-merge requires a full workflow run")
    snapshot = PrSnapshot(cases[args.case])
    if args.fixture_input:
        print(json.dumps(reviewer_input(snapshot, LocalAgents().classify(snapshot)), indent=2))
        return 0

    def execute(agents: Agents, trace: Trace) -> dict:
        if args.assessment_only:
            classification = agents.classify(snapshot)
            classification.verify(snapshot)
            return asdict(agents.assess(snapshot, classification))
        return run(
            SimulatedRepository(cases), args.case, agents, simulate_merge=args.simulate_merge, trace=trace,
        )

    env_file = Path(__file__).resolve().parents[1] / ".env"
    if (args.agent_mode == "foundry" or args.trace) and env_file.exists():
        from dotenv import load_dotenv

        load_dotenv(env_file)
    endpoint = os.environ.get("PROJECT_CONNECTION_STRING", "")
    if args.agent_mode == "foundry" and not endpoint:
        parser.error("set PROJECT_CONNECTION_STRING in the environment or pr-auto-merge/.env")
    insight = os.environ.get("APPLICATIONINSIGHTS_CONNECTION_STRING", "")
    if args.trace and not insight:
        parser.error("set APPLICATIONINSIGHTS_CONNECTION_STRING to use --trace")

    trace = azure_trace(insight) if args.trace else Trace()
    if args.agent_mode == "foundry":
        # Also disable content capture when Foundry runs without the local exporter.
        os.environ["OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"] = "false"
        with foundry_agents(
            endpoint, os.environ.get("MODEL_DEPLOYMENT_NAME", "gpt-5.4"), hosted_names=args.register_hosted_agents,
        ) as agents:
            if args.register_hosted_agents:
                output = {"agents": [agents.register(role) for role in ROLES]}
            else:
                output = execute(agents, trace)
    else:
        output = execute(LocalAgents(), trace)
    print(json.dumps(output, indent=2))
    if output.get("agent_error"):
        print(f"Agent output rejected: {output['agent_error']}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
