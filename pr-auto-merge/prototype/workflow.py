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

from .agents import Agents, AgentUnavailable, LocalAgents, Recommendation, foundry_agents
from .fixtures import load_cases
from .policy import (
    MAX_RISK, MIN_CONFIDENCE, POLICY_VERSION, Assessment, Decision, PullRequest,
    check_policy, evidence_items, evidence_statuses,
)
from .telemetry import Trace, azure_trace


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


@dataclass(frozen=True)
class Reviewed:
    pr: PullRequest
    assessment: Assessment | None
    error: str | None


@dataclass(frozen=True)
class Recommended:
    reviewed: Reviewed
    policy: Decision
    recommendation: Recommendation | None
    error: str | None


async def run_workflow(
    repo: SimulatedRepository, pr_id: str, agents: Agents, *, simulate_merge: bool = False,
    trace: Trace | None = None,
) -> WorkflowResult:
    trace = trace if trace is not None else Trace()

    @executor(id="risk-review")
    async def review(pr: PullRequest, ctx: WorkflowContext[Reviewed]) -> None:
        assessment, error = None, None
        try:
            with trace.span("pr.risk_review") as annotate:
                assessment = await asyncio.to_thread(agents.assess, pr)
                annotate(risk=assessment.risk, confidence=assessment.confidence, contract=assessment.contract)
        except ValueError:
            error = "invalid_assessment"
        except AgentUnavailable:
            error = "risk_reviewer_unavailable"
        await ctx.send_message(Reviewed(pr, assessment, error))

    @executor(id="merge-recommendation")
    async def recommend(reviewed: Reviewed, ctx: WorkflowContext[Recommended]) -> None:
        pr, assessment, error = reviewed.pr, reviewed.assessment, reviewed.error
        recommendation = None
        evaluated = None

        def consult_policy() -> Decision:
            nonlocal evaluated
            with trace.span("pr.policy") as annotate:
                evaluated = check_policy(pr, assessment, pr.sha)
                annotate(outcome=evaluated.outcome, reason=evaluated.reason)
                return evaluated

        if assessment is not None:
            try:
                with trace.span("pr.merge_decision") as annotate:
                    recommendation = await asyncio.to_thread(agents.recommend, assessment, consult_policy)
                    if evaluated is None:
                        raise ValueError("merge decision bypassed policy")
                    annotate(action=recommendation.action)
            except ValueError:
                recommendation, error = None, "invalid_recommendation"
            except AgentUnavailable:
                recommendation, error = None, "merge_decision_unavailable"

        policy = evaluated if evaluated is not None else consult_policy()
        await ctx.send_message(Recommended(reviewed, policy, recommendation, error))

    @executor(id="finalize-simulation")
    async def finalize(decided: Recommended, ctx: WorkflowContext[None, dict]) -> None:
        pr, assessment = decided.reviewed.pr, decided.reviewed.assessment
        recommendation, error, outcome = decided.recommendation, decided.error, decided.policy
        if outcome.reason == "assessment_invalid" and error is not None:
            outcome = Decision("needs human review", error)
        if outcome.outcome == "eligible":
            if error is not None:
                outcome = Decision("needs human review", error)
            elif recommendation is None or recommendation.action != "recommend_merge":
                outcome = Decision("needs human review", "agent_escalated")
            elif not simulate_merge:
                outcome = Decision("needs human review", "recommendation_only")
            elif assessment is not None:
                with trace.span("pr.simulated_merge") as annotate:
                    outcome, current = repo.merge(pr.id, assessment, pr.sha)
                    annotate(
                        outcome=outcome.outcome, reason=outcome.reason, current_sha=current.sha,
                        **{f"{key}.status": status for key, status in evidence_statuses(current).items()},
                    )

        next_steps = {
            "contract_fail": "Fix the failing customerId serialization check before retrying.",
            "revision_changed": "Reassess the current head.",
            "recommendation_only": "Use the recommendation for manual review; simulation is disabled.",
        }
        next_step = "None; no real repository was changed." if outcome.outcome == "merged" else next_steps.get(
            outcome.reason, "Review the evidence and resolve the stated blocker.",
        )
        summary = Summary(pr.id, pr.sha, outcome.outcome, outcome.reason, next_step)
        with trace.span("pr.summary_upsert"):
            repo.comment(summary)
        result: WorkflowResult = {
            "pr_id": summary.pr_id, "assessed_sha": summary.assessed_sha, "outcome": summary.outcome,
            "reason": summary.reason, "next_step": summary.next_step, "trace_id": trace.id,
            "policy_version": POLICY_VERSION, "contract_check": statuses["contract"],
            "recommendation": recommendation.action if recommendation else None, "agent_error": error,
        }
        await ctx.yield_output(result)

    graph = (
        WorkflowBuilder(start_executor=review, output_from=[finalize], name="pr-auto-merge")
        .add_edge(review, recommend)
        .add_edge(recommend, finalize)
        .build()
    )
    pr = repo.snapshot(pr_id)
    statuses = evidence_statuses(pr)
    with trace.span(
        "pr.workflow", pr_id=pr_id, assessed_sha=pr.sha, policy_version=POLICY_VERSION,
        max_risk=MAX_RISK, min_confidence=MIN_CONFIDENCE, simulate_merge=simulate_merge, sdk_retries=0,
    ) as record:
        for key, evidence in evidence_items(pr).items():
            record(**{f"{key}.status": statuses[key]})
            if evidence is not None:
                record(**{f"{key}.evidence_id": evidence.id})
        record(changes_requested=pr.changes_requested, blocking_thread=pr.blocking_thread)
        events = await graph.run(pr)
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
    if args.fixture_input:
        print(json.dumps(asdict(cases[args.case]), indent=2))
        return 0

    def execute(agents: Agents, trace: Trace) -> dict:
        if args.assessment_only:
            return asdict(agents.assess(cases[args.case]))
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
                output = {"agents": [
                    agents.register("risk-reviewer"), agents.register("merge-decision"),
                ]}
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
