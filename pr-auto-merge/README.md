# Scenario: Low-risk PR auto-merge

Routine dependency updates often wait for manual review even when they satisfy the team's merge policy. Build a Microsoft Foundry workflow that assesses an update, recommends the next step, and demonstrates when a deterministic tool would allow or stop a merge.

The lab uses only synthetic PRs. Neither agent can merge or comment on GitHub. The same Microsoft Agent Framework graph runs in the CLI and as a Foundry-hosted agent. Both use an in-memory merge stub, and both default to recommendation-only. Start with the local stand-ins to run without Azure credentials; use Foundry to run the model-backed agents.

| Challenge | What you'll do |
|---|---|
| [0. Setup](challenge-0-setup/README.md) | Configure Python and provision or connect a Foundry project. |
| [1. Build Agents](challenge-1-build/README.md) | Build and inspect the Risk Reviewer and Merge Decision agents. |
| [2. Monitor](challenge-2-monitor/README.md) | Trace evidence, recommendations, and the final outcome in Application Insights. |
| [3. Evaluate](challenge-3-evaluate/README.md) | Test deterministic blockers and compare reviewer output to labeled examples. |
| [4. Workflow](challenge-4-deploy/README.md) | Run the Agent Framework graph, then deploy and invoke it as a Foundry-hosted agent. |

The [submission](submission.md) is a self-contained Markdown document ready to export to PDF.
