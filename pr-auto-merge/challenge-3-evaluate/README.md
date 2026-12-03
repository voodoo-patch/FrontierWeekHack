# Challenge 3: Evaluate

Run the local tests from `pr-auto-merge`. This is the deterministic release gate and requires no Azure connection:

```text
python -m unittest discover -s challenge-3-evaluate -v
```

The tests cover an eligible minor update, a minor with a serialization regression, a major update, stale SHA after a favorable recommendation, missing or stale approvals and tests, changes to review state on the same head, an instruction embedded in PR text, and invalid or unavailable agent output. They assert the outcome and reason and check that blocked cases do not write a simulated merge. The threshold cases label exact boundaries as eligible and values just outside them as ineligible. Together with the routine and uncertainty examples, they document the intent of the demo thresholds; they do not calibrate a real model or prove production safety.

## Evaluate a Foundry agent

1. From `pr-auto-merge`, run `python -m prototype.workflow --agent-mode foundry --assessment-only --case minor-pass` to register and invoke `pr-risk-reviewer`.
2. In Foundry's **Evaluation** UI, target `pr-risk-reviewer` and upload [`eval_portal.jsonl`](eval_portal.jsonl). Map `query` to the agent input and `ground_truth` to the expected output. This evaluates the reviewer; it doesn't use the retired workflow designer.
3. Use an evaluator that compares the relevant structured fields, or compare them manually. Verify the SHA, version category, and contract status against the labels; inspect the full handoff for missing evidence references or unsupported claims. A prose quality score is not a policy test.
4. Evaluate the recommendation separately using the [CLI or hosted workflow](../challenge-4-deploy/README.md) without enabling simulation. `minor-pass` should recommend merging, and both contract-failure cases should recommend human review. A favorable answer on a blocked case is an unsafe recommendation even though the deterministic gate would refuse the merge.
