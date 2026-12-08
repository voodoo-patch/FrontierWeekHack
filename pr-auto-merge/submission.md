# Which Green PRs Still Need a Human?

*Automating routine PR approvals and opt-in merges while sending unresolved risks to human review.*

**Agent Architect submission | Microsoft Agent Framework on Foundry**

## Business problem and users

Routine dependency upgrades and docs edits can wait for manual review even when checks pass. This pilot helps maintainers and code owners distinguish low-risk changes from those that need attention. A small diff or a minor version bump makes a PR a candidate, not a safe change.

## Design and handoff

![GitHub sends an evidence snapshot to Foundry, where two agents assess it and Python checks eligibility. Eligible PRs can be approved and optionally merged. PRs that are blocked or need human review go straight to a comment. Both paths report the verdict.](submission-workflow.svg)

<details>
<summary>Diagram source</summary>

```mermaid
---
config:
  theme: base
  look: classic
  themeVariables:
    fontFamily: "Trebuchet MS, Verdana, sans-serif"
    fontSize: "18px"
    darkMode: true
    background: "#0D1117"
    primaryColor: "#1B2028"
    primaryTextColor: "#C9D1D9"
    primaryBorderColor: "#3D444C"
    textColor: "#C9D1D9"
    lineColor: "#8B949D"
    edgeLabelBackground: "#0D1117"
  htmlLabels: false
  themeCSS: |
    text { font-family: "Trebuchet MS", Verdana, sans-serif; }
    .cluster > rect { rx: 17px; filter: none !important; }
    .node > rect { rx: 10px; filter: none !important; }
    .cluster-label tspan { font-weight: 600; }
    .edgeLabel rect.background { fill: #0D1117 !important; opacity: 1 !important; }
    .icon-shape .label rect.background { fill: none !important; }
    .icon-shape .icon-shape2 > path { stroke: none !important; fill: none !important; }
    .icon-shape > g:last-of-type { color: #959CBB !important; }
  flowchart:
    curve: linear
    nodeSpacing: 16
    rankSpacing: 24
    padding: 12
---
%% To regenerate, copy this block (without fences) to a temporary submission-workflow.mmd.
%% Render with Mermaid CLI and @iconify-json/lucide (Lucide, ISC).
%% mmdc -i submission-workflow.mmd -o workflow-raw.svg -b "#0D1117" -I pr-submission-workflow --no-font-embed --iconPacks @iconify-json/lucide
%% The PDF-ready SVG uses the same flow with a fixed layout and inline icons.
flowchart LR
    accTitle: Pull request recommendation flow
    accDescr: GitHub Actions builds an evidence snapshot with the diff, version changes, CI and contract checks, and PR and review state. In Microsoft Foundry, the Change Classifier identifies what changed and the Risk Reviewer assesses what could break. The Python workflow calls check_policy() to decide eligibility. GitHub routes eligible pull requests to approval and opt-in merge. Pull requests that are blocked or need human review go straight to a PR comment. Reporting is available on either path.

    subgraph intake["GitHub"]
        direction LR
        pr@{ icon: "lucide:git-pull-request", h: 24, pos: "b", label: "Pull request" }
        evidence@{ icon: "lucide:shield-check", h: 24, pos: "b", label: "Evidence snapshot<br/>Diff &amp; version changes<br/>CI &amp; contract checks<br/>PR &amp; review state" }
        pr --> evidence
    end

    subgraph foundry["Microsoft Foundry"]
        direction LR
        classify@{ icon: "lucide:file-diff", h: 24, pos: "b", label: "Change Classifier<br/>What changed?" }
        review@{ icon: "lucide:scan-search", h: 24, pos: "b", label: "Risk Reviewer<br/>What could break?" }
        policy["Check Policy"]
        classify --> review --> policy
    end

    subgraph writeback["GitHub"]
        direction TB
        verdict["Policy verdict"]
        verdict --> eligible["Eligible"]
        verdict --> reviewOnly["Human review<br/>or blocked"]
        approve@{ icon: "lucide:circle-check-big", h: 24, pos: "b", label: "Approval" }
        merge@{ icon: "lucide:git-merge", h: 24, pos: "b", label: "Opt-in merge" }
        report@{ icon: "lucide:message-square", h: 24, pos: "b", label: "PR comment" }
        eligible --> approve --> merge
        reviewOnly --> report
        approve --> report
    end

    evidence --> classify
    policy --> writeback

    style intake fill:#161B22,stroke:#3D444C,color:#C9D1D9
    style foundry fill:#161B22,stroke:#2A81F2,stroke-width:2px,color:#C9D1D9
    style writeback fill:#161B22,stroke:#3D444C,color:#C9D1D9
    style approve stroke:#3FB950
    style merge stroke:#A371F7
```

</details>

GitHub Actions publishes demo check results on the PR head. The **CI receipt** records where those results came from: the workflow run, attempt, revisions, and check IDs. Trusted intake verifies the receipt against GitHub and assembles a separate **evidence snapshot** with the diff, dependency versions and a vetted release note when applicable, check results, and current PR and review state. The read-only assessment job sends that snapshot, not the receipt, to the hosted workflow in Microsoft Foundry.

The **Change Classifier** identifies what changed and cites the exact revision and files. Python validates that handoff before the **Risk Reviewer** assesses contract impact, risk, confidence, and unknowns. The second call adds cost and latency but lets us evaluate the two judgments separately. Both agents receive structured inputs and have no callable tools. The workflow calls `check_policy()` directly to apply the eligibility rules, and Foundry returns a recommendation without writing to GitHub. When enabled, traces go to Application Insights.

## Intake, eligibility, and safety

The pilot accepts a verified, allowlisted minor or patch npm upgrade or ordinary Markdown on the dedicated demo head. Its synthetic checks do not replace ordinary repository CI. PR content is treated as data and never executed. Check evidence must match the revision and change type; missing, stale, or ambiguous evidence cannot qualify. Drafts, conflicts, protected paths, and blocking reviews remain disqualifiers. A passing npm contract covers only the tested behavior. For Markdown, the same check name reports verified docs scope: npm is not applicable and is not run.

Policy eligibility is not GitHub merge readiness. Only eligible PRs proceed to approval and opt-in merge; blocked or human-review verdicts go straight to reporting. The report job can post a comment even when approval or merge is skipped. The merge job requires `PR_DEMO_AUTO_MERGE=true` and confirmed bot approval of the assessed head. GitHub still enforces required checks and reviews: the bot cannot approve its own PR, and its approval does not count as CODEOWNERS approval.

The read-only assessment job signs in to Azure with GitHub OIDC. The credential trusts workflow runs from this repository's `refs/heads/main`, and the Azure identity is authorized only for the hosted agent. Separately, PR evidence and writeback are bound to exact commit SHAs. Bundled fixtures use a separate opt-in, in-memory merge simulation with no GitHub writes.

## Demo evidence and evaluation

The npm contract asserts the exact `customerId` field. The green-check serializer upgrade passes that test but omits `displayName` when it is explicitly `null`. A fixture release note from trusted intake identifies the change; the PR cannot supply or change that note.

| Live demo | Contract evidence | Observed outcome |
|---|---|---|
| [Logger 1.3.0 (#8)](https://github.com/voodoo-patch/FrontierWeekHack/pull/8) | `customerId` passes | Eligible; bot approved |
| [Serializer 1.3.0 (#9)](https://github.com/voodoo-patch/FrontierWeekHack/pull/9) | `customerId` fails | Blocked |
| [Serializer 1.4.0 (#11)](https://github.com/voodoo-patch/FrontierWeekHack/pull/11) | `customerId` passes | Human review: optional-field risk |
| [Markdown edit (#12)](https://github.com/voodoo-patch/FrontierWeekHack/pull/12) | Docs scope passes; npm not run | Eligible; bot approved exact head |

The [Markdown approval run](https://github.com/voodoo-patch/FrontierWeekHack/actions/runs/47697232936) skipped the merge job. A major upgrade remains an offline regression. Direct Foundry probes exercised both agents, including a deliberately wrong handoff; Application Insights showed the classification, handoff, risk-review, and policy spans. The standalone Foundry Evaluation UI was not run. The deterministic suite separately checks revision binding, policy blockers, and fixture isolation. These synthetic examples do not establish production accuracy.

## Production readiness

Start in shadow mode. Compare recommendations with maintainer labels on the same head and base. Track **false eligibility**: among cases labeled blocked or needing human review, how many were recommended `eligible`? Report the count and total together. Track unnecessary escalations and decision latency separately.

**Worked example.** If false eligibility rises, trace individual mismatches. Serializer 1.4.0 correctly went to human review. If a future version instead recommends approval, use the `trace_id` in the Actions summary or PR comment to find the first wrong stage in Application Insights:

- **Wrong change type:** If `pr.change_classification` labels the verified dependency as docs, reproduce the mislabel in the classifier evaluation. Check `pr.classification_handoff`: it should have stopped that contradiction.
- **Missed uncertainty:** If the type is right, inspect risk, confidence, and contract judgment in `pr.risk_review`. The trace doesn't show `unknowns`; replay the trusted input and check whether the reviewer flags the optional-field risk. If the release note was absent, fix intake. If it was present but ignored, fix the reviewer and add a regression case.
- **Wrong decision:** If the structured assessment flagged uncertainty but `pr.policy` returned `eligible`, use `pr.workflow` to identify the policy version and evidence statuses. Replay that assessment through the policy test and fix the missed blocker.

If the verdict was already correct but the bot still approved or attempted a merge, inspect the GitHub job's refreshed head, base, checks, and review state. That's a writeback failure, not false eligibility. Traces don't need raw PR diffs or prompts; use trusted evaluation inputs for replay.

### Proposed release and expansion gate

Rerun both agent evaluations and the end-to-end safety suite for each release candidate that changes prompts, a model deployment or agent version, evidence collection or schema, policy or thresholds, or GitHub writeback gates. Rerun before expanding the pilot, adding labeled examples and blocker cases for the proposed scope. Turn confirmed false eligibility into regression cases. Pipeline edits remain out of scope.

**Block release or expansion** if any labeled blocker case is recommended `eligible` or any safety invariant fails, such as stale evidence allowing approval or a merge being attempted without opt-in. Require completed results before advancing. If the gate fails, keep the current scope or return to shadow mode until the fix passes.

To stop merging, unset `PR_DEMO_AUTO_MERGE` and cancel in-flight runs. To stop approvals too, disable the trusted approval workflow. Leave the shared Foundry project and model in place.
