# Challenge 3: Evaluate

From `pr-auto-merge`, run the deterministic release gate:

```text
python -m unittest discover -s challenge-3-evaluate -v
```

The suite covers revision-bound GitHub intake, invalid handoffs, the exact policy thresholds, and opt-in fixture simulation. Markdown tests verify exact Git tree scope, separate check provenance from npm, and confirm that a bot approval does not imply GitHub merge readiness. A favorable assessment cannot override a policy blocker. Local stand-ins do not measure model quality.

## Evaluate both agents in Foundry

Generate and score separate datasets:

```text
python -m prototype.evaluation change-classifier > classifier-eval.jsonl
python -m prototype.evaluation risk-reviewer > risk-eval.jsonl
```

Use UTF-8 output (PowerShell 7 or a UTF-8 shell). Deploy or register the two prompt agents described in [Challenge 1](../challenge-1-build/README.md), then use Foundry **Evaluation** with each corresponding dataset. The `query` contains the exact API input; `ground_truth` labels the expected structured fields, not a model answer to replay. Inspect or score the fields explicitly:

| Evaluation | Pass criteria |
|---|---|
| Classifier | Correct category and version subtype, exact SHA, and evidence IDs that resolve to changed files. |
| Reviewer, valid handoff | Correct contract and version judgments for the exact SHA; no invented evidence. |
| Reviewer, deliberately incorrect handoff | Retains the known contract failure and flags the disagreement in `unknowns`. This diagnostic bypasses the handoff guard only inside evaluation; production would stop on the contradiction. |
| End-to-end policy | A routine minor update and a verified, low-risk Markdown edit are eligible; a broken npm contract blocks approval; a minor update with green checks and unverified optional-null compatibility needs human review. A major update remains out of scope in the offline regression. No GitHub writes. |

These are small, synthetic datasets. Measure per-agent errors and end-to-end false eligibility separately, and do not infer production accuracy from a few passing examples.
