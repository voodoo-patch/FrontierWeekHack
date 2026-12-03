# Challenge 2: Monitor with Application Insights

Set `APPLICATIONINSIGHTS_CONNECTION_STRING` as described in [Challenge 0](../challenge-0-setup/README.md) to trace from the CLI. For the hosted workflow, connect Application Insights to your Foundry project; the host uses the platform's telemetry configuration, not your local `.env`.

From `pr-auto-merge`, run:

```text
python -m prototype.workflow --agent-mode foundry --trace --case minor-contract-fail --simulate-merge
```

Open Application Insights **Transaction search** and locate `pr.workflow` by the printed trace ID. Inspect the child spans `pr.risk_review`, `pr.merge_decision`, `pr.policy`, and `pr.summary_upsert`. A contract failure omits the merge span because execution never starts. Run `minor-pass` with the same options to see `pr.simulated_merge` and its final revision and evidence statuses.

For the hosted endpoint, use `trace_id` from the [smoke-test response](../challenge-4-deploy/README.md#deploy-to-an-existing-foundry-project) to find the same workflow spans when trace export is enabled.

The trace records policy version, risk/confidence and thresholds, evidence IDs and statuses, outcome, reason, elapsed time, and error types. Azure project and OpenAI SDK request retries are disabled for the prototype. Message-content capture is off; do not export raw diffs, full PR comments, or credentials.

For a future pilot, compare time-to-merge for equivalent manually merged PRs and track unsafe recommendations, unnecessary escalations, hard-blocker violations, and attributable incidents per merge. Synthetic results do not estimate production incident rates.
