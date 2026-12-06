# Scenario: Low-risk PR auto-merge

Routine dependency updates often wait for manual review even when they satisfy the team's merge policy. Build a Microsoft Foundry workflow that assesses an update, recommends the next step, and demonstrates when a deterministic tool would allow or stop a merge.

The lab uses only synthetic changes, either as bundled fixtures or in scoped demo PRs on GitHub. The same Microsoft Agent Framework graph runs in the CLI and as a Foundry-hosted agent. The fixture path can opt in to an in-memory simulated merge. GitHub Actions publishes one recommendation comment per demo PR and can [opt in to an exact-head merge](challenge-4-deploy/README.md#enable-live-merging-for-the-demo), which is off by default. Start with local stand-ins to run without Azure credentials; use Foundry for model-backed calls.

| Challenge | What you'll do |
|---|---|
| [0. Setup](challenge-0-setup/README.md) | Configure Python and provision or connect a Foundry project. |
| [1. Build Agents](challenge-1-build/README.md) | Build the Change Classifier and Risk Reviewer and validate their handoff. |
| [2. Monitor](challenge-2-monitor/README.md) | Trace evidence, recommendations, and the final outcome in Application Insights. |
| [3. Evaluate](challenge-3-evaluate/README.md) | Evaluate both agents independently and test deterministic blockers. |
| [4. Workflow](challenge-4-deploy/README.md) | Run the graph, deploy it to Foundry, and connect the scoped GitHub Actions demo. |

The [submission](submission.md) is a self-contained Markdown document ready to export to PDF.

For the workshop, start with the local prototype before connecting to the hosted workflow.
