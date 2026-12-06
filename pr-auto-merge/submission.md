# Low-risk pull request recommendations

**Agent Architect submission | Microsoft Agent Framework on Foundry**

## Business problem and users

Dependency upgrades can wait for manual review even after all required checks pass. This workflow helps repository maintainers and code owners tell routine upgrades from changes that need attention. A minor or patch version bump makes a PR a candidate, not a safe change.

The pilot uses synthetic changes. GitHub Actions records the decision in the job summary and maintains one recommendation comment per demo PR. Eligible live PRs can receive an ordinary Actions bot approval without waiting for a human. Real merging is off by default and can be opted in only for the isolated demo base. Bundled fixtures use a separate in-memory merge simulation.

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
   Actions review, comment, optional merge / fixture simulation
```

| Agent | Evidence it uses | Distinct responsibility |
|---|---|---|
| **Change Classifier** | Changed paths, bounded diff excerpts, and verified change facts | Identifies what changed: dependency update, documentation, pipeline, mixed, or unknown. Returns the subtype, exact SHA, and evidence references. |
| **Risk Reviewer** | Validated classification and the original snapshot, including revision-bound contract checks, CI, and reviews | Assesses impact, risk, confidence, and what the evidence does not establish. It can flag a disagreement with the classification. |

**Why two agents?** The tasks are distinct, and the risk judgment depends on what changed. Two calls let Python validate the classification *before* risk review: the SHA and cited evidence must match, and observable contradictions stop the handoff. For example, a CI workflow edit cannot pass as `docs_only`. The reviewer still sees the original evidence rather than treating the classifier's label as fact. Separate evaluations help distinguish a classification error from poor risk judgment; a deliberately incorrect handoff tests whether the reviewer challenges it. The tradeoff is an extra call, with more cost and latency, not a guarantee of higher accuracy.

**Why not a Merge Decision Agent?** The earlier agent called `check_merge_policy` and could veto eligibility, but it added no verified evidence. Python now implements that decision directly. A material unknown or disagreement can route to human review without giving a model a discretionary merge decision. Both agents return structured findings, not instructions to execute.

## Intake, eligibility, and safety

The CI workflow on `main` compares the merge base to the exact PR head and runs the reviewed fixture code once. It publishes CI and contract results on that head. A separate workflow on `main` verifies the source run, both results, and the tested revisions before calling Foundry; it doesn't rerun the checks. The Risk Reviewer sees verified failures as well as passes. The workflow rechecks fresh evidence before acting, and PR content is data, not instructions.

The pilot requires one verified, allowlisted minor or patch upgrade under the trusted npm demo verifier; recognizing another change type cannot grant eligibility. CI and contract evidence must match the assessed revision. Missing, stale, or ambiguous evidence cannot pass. Drafts, conflicts, protected paths, and blocking reviews remain disqualifiers. The bot cannot approve a PR it authored. A passing contract test means only that the tested behavior did not regress; it does not prove that the entire API is unchanged.

An `eligible` verdict permits an ordinary Actions bot approval on the exact head, with no approval flag. Only the merge job has contents write access. When `PR_DEMO_AUTO_MERGE=true`, it rechecks the revisions and evidence and proceeds only if GitHub confirms the PR is ready. The bot does not bypass required checks, code owners, or other reviewers. No GitHub App or signing key is used. The Azure-authenticated job has GitHub read access only; its Azure credential binds to the immutable `main` ref and grants access only to the dedicated hosted agent. Fixture simulation remains separate and rechecks the exact SHA and evidence under a lock.

## Demo evidence and evaluation

The demo contract decodes JSON and asserts the exact `customerId` field. The vetted logger upgrade preserves it. Both serializer upgrades change it to `CustomerId`, even though the ordinary test accepts the value.

| Scenario | Contract check in local JavaScript harness | Policy outcome in local and Foundry-hosted replay |
|---|---|---|
| Minor logger upgrade, `1.2.0` to `1.3.0` | Pass | `eligible` / `policy_passed` |
| Minor serializer upgrade, `1.2.0` to `1.3.0` | Fail | `blocked` / `contract_fail` |
| Major serializer upgrade, `1.2.0` to `2.0.0` | Fail | `blocked` / `version_out_of_scope` |

The three synthetic snapshots ran through the two model-backed prompt agents on `pr-auto-merge-workflow-v2` (version 1) in the existing Foundry project. All returned recommendation-only results. A separate opted-in fixture run confirmed the in-memory simulation. A maintainer observed an earlier live Actions run invoke Foundry, return a low-risk `no_impact_detected` assessment, and publish a comment asking for review on the minor logger PR. The new automated approval and merge gates were exercised against mocked GitHub responses; the trusted workflow has not yet posted a live approval or merged a PR.

Application Insights showed classification, handoff validation, risk review, and policy spans for all three hosted replays. Only the opted-in fixture had a simulation span.

In direct Foundry prompt-agent probes, the classifier identified the docs, pipeline, and mixed examples correctly. The reviewer flagged a deliberately wrong docs-only handoff and still identified the serializer's contract failure. The standalone Foundry Evaluation UI was not run. The deterministic suite separately checks revision and evidence binding, policy blockers, and fixture/live isolation. Synthetic examples do not establish production accuracy or predict incident rates.

## Rollout and rollback

Start in shadow mode. Compare recommendations with maintainer decisions on the exact revision and investigate unsupported classifications, unsafe recommendations, and unnecessary escalations. Expand eligibility one category at a time only after defining verifiable evidence for that category. Pipeline edits stay out of scope because even a small change can alter credentials or deployment behavior.

Track false eligibility, unnecessary escalations, latency, and time to decision; require passing blocker tests before widening the pilot. Verify that GitHub counts the bot's ordinary approval with merging off before enabling it. To stop merging, unset `PR_DEMO_AUTO_MERGE` and cancel in-flight runs. To stop approvals too, disable the trusted workflow. The existing Foundry project and model deployment do not need to be removed.
