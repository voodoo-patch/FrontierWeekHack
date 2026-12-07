# Challenge 1: Build the agents

The Python implementation is in [`prototype/agents.py`](../prototype/agents.py). The shared policy is in [`prototype/policy.py`](../prototype/policy.py). This challenge's [`pr_cases.json`](pr_cases.json) contains synthetic candidate updates, and the fixture loader runs a contract assertion against the serialized `customerId` field. The `minor-compat-risk` fixture passes that assertion. Its trusted release note tells the Risk Reviewer that `displayName: null` becomes an omitted field, a behavior the contract does not exercise.

1. The **Change Classifier** receives changed paths, bounded excerpts and verified change facts. It returns a change category, dependency version subtype where known, exact SHA, file evidence IDs, and unknowns.
2. Python validates the classifier's SHA, evidence references, and agreement with verified facts before handing the result to the **Risk Reviewer**. The reviewer sees the original snapshot, classification, and revision-bound checks and reviews. It returns risk, confidence, contract status, check/review evidence IDs, and uncertainty. It can flag disagreement instead of trusting the classifier's label.

Both prompt agents use strict structured responses, validated again in Python. `check_policy()` produces the outcome and reason directly; it is no longer an agent tool. Neither model receives write credentials or makes the policy decision.

Run these commands from `pr-auto-merge`:

```text
python -m prototype.workflow --case minor-contract-fail --fixture-input
python -m prototype.workflow --case minor-contract-fail --assessment-only
python -m prototype.workflow --case minor-contract-fail --agent-mode foundry --assessment-only
```

Compare the assessment with the fixture. The version is minor and the visible API is unchanged, but the contract evidence is `fail` at this SHA, so the reviewer must return `known_impact`. Missing, stale, or irrelevant contract evidence must instead yield `unknown` unless there is a known visible API change. Run the full workflow without `--assessment-only` to see the recommendation and the authoritative outcome separately.

To register separate Foundry agents for evaluation, use the Foundry CLI mode; it registers `pr-v2-change-classifier` and `pr-v2-risk-reviewer` when needed. The hosted deployment registers separate, version-pinned endpoints.
