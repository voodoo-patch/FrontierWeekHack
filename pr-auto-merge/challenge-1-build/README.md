# Challenge 1: Build the agents

The Python implementation is in [`prototype/agents.py`](../prototype/agents.py). The shared policy is in [`prototype/policy.py`](../prototype/policy.py). This challenge's [`pr_cases.json`](pr_cases.json) contains synthetic candidate updates, and the fixture loader runs a contract assertion against the serialized `customerId` field.

1. The **Risk Reviewer** receives the PR snapshot, including revision-bound CI, contract evidence, and review state. It returns an assessment with SHA, update category, risk, confidence, contract status, evidence IDs, and unknowns. Risk describes potential consequences; confidence describes how well the evidence supports the assessment.
2. The **Merge Decision Agent** receives the validated assessment. It calls `check_merge_policy`, a read-only function bound by the Python host to that assessment and PR snapshot. The tool takes no model-supplied arguments. The agent may recommend a merge or escalate; it cannot change the gate or write to a repository.

Run these commands from `pr-auto-merge`:

```text
python -m prototype.workflow --case minor-contract-fail --fixture-input
python -m prototype.workflow --case minor-contract-fail --assessment-only
python -m prototype.workflow --case minor-contract-fail --agent-mode foundry --assessment-only
```

Compare the assessment with the fixture. The version is minor and the visible API is unchanged, but the contract evidence is `fail` at this SHA, so the reviewer must return `known_impact`. Missing, stale, or irrelevant contract evidence must instead yield `unknown` unless there is a known visible API change. Run the full workflow without `--assessment-only` to see the recommendation and the authoritative outcome separately.
