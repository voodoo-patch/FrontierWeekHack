# Challenge 3: Evaluate

From `pr-auto-merge`, run the deterministic release gate:

```text
python -m unittest discover -s challenge-3-evaluate -v
```

The suite covers revision-bound GitHub intake, invalid handoffs, the exact policy thresholds, and opt-in fixture simulation. The mocked Actions commands pass a CI receipt containing only run, check, and revision metadata; recommendation re-verifies it, builds a bounded live snapshot, and refuses to emit a decision if the snapshot changes during assessment.

Both the routine npm update and the verified Markdown change can earn an exact-head approval. The failing npm contract still reaches the Risk Reviewer but blocks approval; green checks with unresolved optional-null compatibility require human review. Neither stale evidence nor a favorable assessment can override a blocker, and a bot approval does not imply GitHub merge readiness. These checks use local stand-ins and do not perform live GitHub writes or measure model quality.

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
