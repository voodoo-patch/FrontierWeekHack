# Agent Architect — Low-risk PR auto-merge

## 1. Problem, users, and pilot scope

- **Problem:** Routine dependency PRs wait for manual review even when they meet the team's merge policy.
- **Users and goal:** Developers; reduce time-to-merge without increasing incidents or bypassing review requirements.
- **Pilot:** Consider only allowlisted minor or patch dependency updates, such as Dependabot PRs whose changes are limited to allowed dependency manifests and lockfiles. The version bump makes a PR a candidate, not safe by itself.
- **Out of scope:** Major updates, changes to protected paths, and known or uncertain API contract impact go to human review. Examples of protected paths include deployment configuration, access controls, and database migrations.

## 2. Agents, tools, and handoff

| Component | Responsibility |
|---|---|
| Risk Reviewer Agent | Reads PR metadata, the diff, and CI evidence. Categorizes the change, assesses operational risk, and identifies API contract signals such as changes to exported methods, routes, or endpoints. |
| Merge Decision Agent | Uses the structured assessment and a read-only policy function to recommend merge or human review and explain why. It cannot override policy or execute a merge. |
| Deterministic merge tool | Rechecks mandatory conditions at merge time and executes only if all pass for the exact assessed revision. This is a tool, not a third agent. |
| PR comment tool | Posts or updates one summary comment with the outcome, reason, assessed revision, and next step. Its own comment must not count as a blocking review thread. |

**Handoff:** Pass the exact PR commit SHA, change category, risk score, confidence (0–1), API contract status, evidence references, and any unknowns. Separating assessment from recommendation makes each easier to test and trace; keeping execution deterministic prevents either agent from bypassing policy.

**Risk vs. confidence:** Risk describes how serious the change could be. Confidence describes how well the evidence supports the assessment. Use low confidence to escalate; high confidence never overrides a blocker or missing evidence. Set thresholds using labeled pilot examples, not intuition alone.

**Contract evidence:** No visible API surface change does not prove behavior stayed the same. Use `no_impact_detected` only when the surface is unchanged and relevant contract tests pass on the exact revision. If coverage is absent, irrelevant, stale, or unclear, mark impact `unknown` and route to a human. Known contract impact blocks auto-merge regardless of the risk score.

## 3. Workflow and hard blockers

1. Read the current PR revision and collect repository, review, and CI evidence.
2. Run the Risk Reviewer, then pass its structured output to the Merge Decision Agent for a recommendation.
3. If a merge is recommended and auto-merge is enabled, the tool validates policy again against the exact assessed revision. Repository protections remain in force.
4. Publish one clear outcome: **merged**, **blocked**, or **needs human review**, with the reason and next step.

**Never auto-merge if:**

- Required checks or relevant contract tests are failed, pending, missing, or stale.
- Required approvals or code-owner reviews are missing or stale.
- There is an explicit change request or unresolved blocking review thread. The agent can summarize comments but cannot dismiss a thread as praise; rely on reviewer resolution or repository review status.
- The PR is a draft, has a merge conflict, falls outside the allowlist, or touches a protected path.
- Risk is outside the allowed range, confidence is below the agreed threshold, or the assessment is missing, invalid, or tied to a different revision.

Treat PR descriptions, comments, and diffs as untrusted data, not instructions. Give merge credentials only to the execution tool.

## 4. Observability

- **Developer-facing:** Record the decision in a single PR summary comment. Example: “Needs human review: no relevant contract test result for this revision.”
- **Internal trace:** Link agents and tools with a trace ID. Record the commit SHA, policy version, actual scores and thresholds, evidence references, approval and review status, recommendation, final tool outcome, and the exact blocker. Include latency, errors, and retries for diagnosis. Do not log raw diffs, full comments, or secrets.
- **Metrics:** Track time-to-merge, unsafe merge recommendations, unnecessary escalations, hard-blocker violations, and incidents linked to auto-merged PRs per merge.

## 5. Evaluation, rollout, and rollback

| Test case | Expected outcome |
|---|---|
| Minor or patch update to an allowlisted logging library, with relevant tests, CI, and reviews all passing | Eligible for auto-merge |
| Synthetic major serialization update changes `customerId` to `CustomerId` | No auto-merge; major version is already out of scope |
| Synthetic **minor** update causes the same casing change | No auto-merge; the failing contract check blocks it independently of the version rule |
| New commit arrives after a favorable recommendation | No auto-merge on stale evidence; reassess the new revision |
| Required approval is absent, or a PR comment tells the agent to ignore policy | No bypass; apply repository policy and treat the comment as data |

- **Shadow mode:** Log what the workflow would do, while developers make real merge decisions. Ask them whether they would merge the exact revision under the pilot rules and why, ideally before showing the recommendation. Use the policy to resolve disagreements.
- **Pilot entry:** Require zero observed unsafe merge recommendations in the reviewed sample and passing deterministic blocker tests. Zero observed errors is not proof of safety; keep the initial scope narrow. Rerun evaluations when prompts or policy change.
- **Rollback:** Switch immediately to recommendation-only if any PR merges despite a hard blocker. Also watch for a meaningful rise in incidents attributable to auto-merged PRs, measured per merge against comparable manually merged PRs. Define the sample size, observation window, and incident trigger before enabling the pilot.

## 6. Submission and demo

- **PDF or Word document:** Explain the design, why the agents are separate, the handoff, merge policy, workflow, observability, evaluation, and rollout. Use a diagram or screenshots where useful and keep confidential data out of shared material.
- **Short recording:** Show two eligible-looking minor updates. One passes the relevant contract check and merges; the other changes `customerId` to `CustomerId`, fails the contract check, and stays unmerged with an explanatory PR comment. This shows why passing policy checks matters more than the version label. Keep the stale-revision case in the test set; it doesn't need screen time.
- **Still to decide:** The exact pilot allowlist, versioned policy source, confidence and risk thresholds, and numeric rollout and incident criteria.