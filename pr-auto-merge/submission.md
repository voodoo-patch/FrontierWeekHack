# Low-risk pull request recommendations

**Agent Architect submission | Microsoft Agent Framework on Foundry**

## Business problem and users

Dependency upgrades can wait for manual review even after all required checks pass. This workflow helps repository maintainers and code owners tell routine upgrades from changes that need attention. A minor or patch version bump makes a PR a candidate, not a safe change.

The pilot uses synthetic changes. GitHub Actions records the decision in the job summary and maintains one recommendation comment per demo PR. Real merging is off by default and can be opted in only for the isolated demo base. Bundled fixtures use a separate in-memory merge simulation.

## Design and handoff

```text
GitHub PR event or bundled fixture
                 |
       Deterministic intake
                 |
       Revision-bound PR snapshot
                 |
        Change Classifier
                 |
      Python validates the handoff
                 |
        Risk Reviewer <--- Original PR snapshot
                 |
       Deterministic policy decision
                 |
    Actions summary and PR comment / fixture simulation
```

| Agent | Evidence it uses | Distinct responsibility |
|---|---|---|
| **Change Classifier** | Changed paths, bounded diff excerpts, and verified change facts | Identifies what changed: dependency update, documentation, pipeline, mixed, or unknown. Returns the subtype, exact SHA, and evidence references. |
| **Risk Reviewer** | Validated classification and the original snapshot, including revision-bound contract checks, CI, and reviews | Assesses impact, risk, confidence, and what the evidence does not establish. It can flag a disagreement with the classification. |

**Why two agents?** The tasks are distinct, and the risk judgment depends on what changed. Two calls let Python validate the classification *before* risk review: the SHA and cited evidence must match, and observable contradictions stop the handoff. For example, a CI workflow edit cannot pass as `docs_only`. The reviewer still sees the original evidence rather than treating the classifier's label as fact. Separate evaluations help distinguish a classification error from poor risk judgment; a deliberately incorrect handoff tests whether the reviewer challenges it. The tradeoff is an extra call, with more cost and latency, not a guarantee of higher accuracy.

**Why not a Merge Decision Agent?** The earlier agent called `check_merge_policy` and could veto eligibility, but it added no verified evidence. Python now implements that decision directly. A material unknown or disagreement can route to human review without giving a model a discretionary merge decision. Both agents return structured findings, not instructions to execute.

## Intake, eligibility, and safety

An open PR event identifies the PR and expected head; it doesn't contain the full evidence. Intake compares the merge base to the exact head, not the event's previous head. It records file changes, dependency facts, check names and sources, tested revisions, and review state. It rechecks the head, base, and evidence before presenting an Actions recommendation as current. PR content is input data, not instructions.

Authorship does not determine eligibility. The pilot requires one verified, allowlisted minor or patch upgrade under the trusted npm demo verifier; the classifier can recognize other ecosystems and change types, but that recognition cannot grant eligibility. Each required CI, contract, and reviewer result must be attributable to the assessed revision. Missing, stale, or ambiguous evidence cannot pass. Drafts, conflicts, protected paths, and blocking reviews remain disqualifiers. A passing contract test means only that the tested behavior did not regress; it does not prove that the entire API is unchanged.

An `eligible` verdict does not by itself cause a merge. Only the GitHub merge job gets a GitHub token with contents write access. When `PR_DEMO_AUTO_MERGE=true`, it rechecks the assessed head, base, checks, and review evidence and asks GitHub to merge that exact head under the repository's rules. The hosted agent and its Azure-authenticated caller have no GitHub write access. The demo's Azure credential binds to the repository's immutable PR subject, not a particular workflow revision, and grants access only to the dedicated hosted agent. GitHub still pins the reusable workflow to a reviewed commit. The fixture simulator separately rechecks the exact assessed SHA and current evidence under a lock before recording a simulated merge.

## Demo evidence and evaluation

The demo contract decodes JSON and asserts the exact `customerId` field. The vetted logger upgrade preserves it. Both serializer upgrades change it to `CustomerId`, even though the ordinary test accepts the value.

| Scenario | Contract check in local JavaScript harness | Policy outcome in local and Foundry-hosted replay |
|---|---|---|
| Minor logger upgrade, `1.2.0` to `1.3.0` | Pass | `eligible` / `policy_passed` |
| Minor serializer upgrade, `1.2.0` to `1.3.0` | Fail | `blocked` / `contract_fail` |
| Major serializer upgrade, `1.2.0` to `2.0.0` | Fail | `blocked` / `version_out_of_scope` |

The three synthetic snapshots ran through the two model-backed prompt agents on `pr-auto-merge-workflow-v2` (version 1) in the existing Foundry project. All returned recommendation-only results. A separate opted-in fixture run confirmed the in-memory simulation. A maintainer also observed a real GitHub Actions run invoke Foundry and return a low-risk, `no_impact_detected` assessment for the minor logger PR. That observation confirms the live integration, not a final policy verdict or merge. Live comment and merge behavior have been exercised against mocked GitHub API responses, not observed in a deployed run.

Application Insights showed classification, handoff validation, risk review, and policy spans for all three hosted replays. Only the opted-in fixture had a simulation span.

In direct Foundry prompt-agent probes, the classifier identified the docs, pipeline, and mixed examples correctly. The reviewer flagged a deliberately wrong docs-only handoff and still identified the serializer's contract failure. The standalone Foundry Evaluation UI was not run. The deterministic suite separately checks revision and evidence binding, policy blockers, and fixture/live isolation. Synthetic examples do not establish production accuracy or predict incident rates.

## Rollout and rollback

Start in shadow mode. Compare recommendations with maintainer decisions on the exact revision and investigate unsupported classifications, unsafe recommendations, and unnecessary escalations. Expand eligibility one category at a time only after defining verifiable evidence for that category. Pipeline edits stay out of scope because even a small change can alter credentials or deployment behavior.

Track false eligibility, unnecessary escalations, latency, and time to decision; require passing blocker tests before widening the pilot. To stop live merges, unset `PR_DEMO_AUTO_MERGE` and cancel in-flight runs. If the workflow reports eligibility despite a hard blocker, disable the Actions caller or revoke its hosted-agent invocation grant. The existing Foundry project and model deployment do not need to be removed.
