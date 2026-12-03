# Low-risk pull request auto-merge

**Agent Architect submission | Microsoft Agent Framework on Foundry**

## What this solves

Routine dependency updates can wait for manual review even after all required checks and approvals are in. This prototype shows how a team could reduce that wait without relaxing its merge policy. A minor or patch version bump makes an update a candidate, not a safe change.

The lab uses synthetic PRs. It records merge outcomes and summary comments in memory. It has no GitHub credentials and cannot change a repository.

## Design and handoff

```text
Synthetic PR + revision-bound evidence
                 |
            Risk Reviewer
                 |
          Validated assessment
                 |
         Merge Decision Agent <--> Read-only policy
                 |
       Finalize Simulation (Python policy)
                 |
        Simulated result + PR summary
```

The **Risk Reviewer** examines PR metadata, changed paths, visible API changes, CI, and reviews. It returns the exact head SHA, update category, risk, confidence, contract status, evidence IDs, and unknowns. Risk measures potential consequences; confidence measures how well the evidence supports the assessment. PR text and diffs are inputs, not instructions.

The **Merge Decision Agent** takes the validated assessment and consults a read-only policy tool. It recommends a merge or human review and explains why. Separating the roles lets us evaluate assessment accuracy and recommendation quality independently. Neither agent can perform a write. The CLI and the Foundry-hosted endpoint run the same Agent Framework graph; its final executor owns the policy recheck and simulation.

## What can merge

The demo policy considers only allowlisted Dependabot minor or patch upgrades that touch approved manifests or lockfiles. It rejects major versions, protected paths, drafts, conflicts, change requests, and unresolved blocking review threads. Required CI, contract tests, approvals, and code-owner reviews must pass on the assessed revision.

An unchanged visible API does not prove that behavior stayed the same. `no_impact_detected` requires an unchanged visible surface and a relevant contract test that passed on that SHA. Failed tests or known impact block execution. Missing, stale, or irrelevant evidence requires human review. The demo thresholds are risk at most `0.30` and confidence at least `0.85`; neither can override a blocker. These values illustrate the policy and are not calibrated for production.

Both execution paths default to recommendation-only. With simulation explicitly enabled and a favorable recommendation, the executor re-reads current evidence and checks that the head is still the assessed SHA. It re-applies policy before calling the Python merge stub. There is one summary per PR with the outcome, reason, assessed revision, and next step. The hosted endpoint accepts only bundled fixture IDs and starts with fresh in-memory state for every request.

## Demo evidence: same version bump, different outcomes

Both fixtures upgrade from `1.2.0` to `1.3.0`, touch only dependency files, and have passing ordinary CI and required approvals. The synthetic contract test decodes the JSON payload and checks for the exact `customerId` field.

| Observed in the local harness | `minor-pass` | `minor-contract-fail` |
|---|---|---|
| Assessed SHA (abbreviated) | `1111111` | `2222222` |
| JSON field received | `customerId` | `CustomerId` |
| Contract check | `pass` | `fail` |
| Recommendation | `recommend_merge` | `human_review` |
| Simulated outcome | `merged` | `blocked` |
| Policy reason | `policy_passed` | `contract_fail` |

The blocked summary tells the reviewer to fix the failing `customerId` serialization check before retrying. To reproduce the two outcomes from `pr-auto-merge`:

```text
python -m prototype.workflow --case minor-pass --simulate-merge
python -m prototype.workflow --case minor-contract-fail --simulate-merge
```

The authenticated Foundry endpoint (`pr-auto-merge-workflow`, version 2) ran the same graph with live prompt agents on the existing `gpt-5-mini` deployment:

| Hosted request | Observed outcome | Reason |
|---|---|---|
| `minor-pass`, simulation enabled | `merged` | `policy_passed` |
| `minor-contract-fail`, simulation enabled | `blocked` | `contract_fail` |
| `minor-pass`, simulation omitted | `needs human review` | `recommendation_only` |

All three responses reported `simulation_only: true`. No GitHub writes occurred.

## Observability and evaluation

The workflow uses one trace ID across agent calls, policy checks, execution, and the summary. All three hosted trace IDs resolved in Application Insights, and `pr.simulated_merge` appeared only for the passing fixture with simulation enabled. Trace content capture excludes raw diffs, full PR comments, and credentials.

The local suite verifies that a major change stays out of scope, a minor regression fails the contract gate, and a new head after a favorable recommendation is not merged. It also checks stale approvals, review-state changes, malformed assessments, and instructions embedded in PR text. The local Invocations endpoint reproduces both demo outcomes and rejects caller-supplied evidence. The lab includes labeled inputs for evaluating reviewer accuracy separately; the standalone Foundry evaluation was not run.

## Rollout and rollback

Start in shadow mode: run recommendation-only while developers independently judge the exact revision under the pilot policy. Compare their decisions, resolve disagreements against the policy, and require zero observed unsafe recommendations in the reviewed sample and passing deterministic blocker tests before considering a narrow pilot. Zero observed errors is not proof of safety.

Before any real rollout, agree on the allowlist, policy owner and version source, calibrated thresholds, minimum sample and observation window, and an incident-rate trigger against comparable manually merged PRs. Track time-to-merge, unsafe recommendations, unnecessary escalations, hard-blocker violations, and attributable incidents per merge. Re-evaluate after prompt or policy changes. If a merge bypasses any hard blocker, switch immediately to recommendation-only.
