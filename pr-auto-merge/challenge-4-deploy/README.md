# Challenge 4: Run and host the Agent Framework workflow

The [Agent Framework graph](../prototype/workflow.py) connects three typed executors: Risk Review, Merge Recommendation, and Finalize Simulation. Both the CLI and the Foundry-hosted agent run the same graph. The hosted agent is a code deployment, not a workflow in the retired Foundry visual designer.

## Run from the CLI

With the environment from [Challenge 0](../challenge-0-setup/README.md) active, run from `pr-auto-merge`:

```powershell
python -m prototype.workflow --case minor-pass --simulate-merge
python -m prototype.workflow --case minor-contract-fail --simulate-merge
```

The first returns `merged` / `policy_passed`; the second returns `blocked` / `contract_fail`. Add `--agent-mode foundry` to use your model-backed agents on the same fixtures, or omit `--simulate-merge` for recommendation-only mode. `--assessment-only` still runs just the reviewer.

The Finalize Simulation executor rechecks the assessed SHA and current evidence before calling the in-memory merge stub. It upserts one simulated summary per PR. No agent can call the merge stub directly, and there are no GitHub credentials or writes.

## Test the host locally

Start the host with deterministic agents on loopback:

```powershell
python main.py --local-fakes
```

In another PowerShell terminal:

```powershell
Invoke-RestMethod -Uri http://127.0.0.1:8088/invocations -Method Post `
  -ContentType application/json -Body '{"case":"minor-pass","simulate_merge":true}'
```

Repeat with `minor-contract-fail`. Without `simulate_merge`, the host only makes a recommendation. Requests may supply only a bundled fixture ID as `case` and an optional Boolean `simulate_merge`; raw PRs or evidence overrides are rejected. Each invocation gets a fresh in-memory repository. `simulation_only: true` in the response means no real repository was modified.

## Deploy to an existing Foundry project

Sign in with `az login` and configure `PROJECT_CONNECTION_STRING` and `MODEL_DEPLOYMENT_NAME` in `pr-auto-merge/.env`. Use a project with an existing model deployment (such as `gpt-5-mini`) and a role that can [deploy hosted agents](https://learn.microsoft.com/azure/foundry/agents/concepts/hosted-agent-permissions). Check hosted-agent [region availability and limits](https://learn.microsoft.com/azure/foundry/agents/concepts/limits-quotas-regions). Hosting is separate from model quota, and requests share the existing model's rate limits.

```powershell
python -m prototype.deploy_hosted --deploy
```

This registers and pins two dedicated prompt agent endpoints, uploads an allowlisted source ZIP via the [Azure AI Projects SDK](https://learn.microsoft.com/azure/foundry/agents/how-to/deploy-hosted-agent-code), and waits for `pr-auto-merge-workflow` to become active. It doesn't create a Foundry project or model deployment.

On the first deployment, grant the hosted agent's Entra identity **Foundry Agent Consumer** on the two dedicated prompt agents only. Use the project endpoint (no trailing slash) and the project ARM resource ID from Foundry:

```powershell
$projectEndpoint = '<project endpoint>'
$projectId = '<project ARM resource ID>'
$principalId = az rest --method get --resource https://ai.azure.com `
  --url "$projectEndpoint/agents/pr-auto-merge-workflow?api-version=v1" `
  --query instance_identity.principal_id --output tsv
if ($LASTEXITCODE -ne 0 -or -not $principalId) { throw 'Cannot resolve the hosted agent identity' }
foreach ($agent in 'pr-auto-merge-risk-reviewer', 'pr-auto-merge-merge-decision') {
  az role assignment create --role 'Foundry Agent Consumer' `
    --assignee-object-id $principalId --assignee-principal-type ServicePrincipal `
    --scope "$projectId/agents/$agent"
  if ($LASTEXITCODE -ne 0) { throw "Cannot assign invocation access on $agent" }
}
```

Role assignments can take time to propagate. The hosted code uses agent-scoped Responses endpoints with storage disabled; it doesn't need project-wide conversation access, a developer credential, or permission to create prompt agents.

```powershell
python -m prototype.deploy_hosted --smoke
```

The smoke command calls the authenticated Invocations endpoint with both fixtures and a recommendation-only request. It checks the structured outcome and simulation marker. Use the `trace_id` to inspect [Application Insights](../challenge-2-monitor/README.md) when configured. If model rate limits temporarily reject requests, allow the limit window to reset before running the smoke command again.

To roll back, [route only the dedicated hosted endpoint to a prior known-good version](https://learn.microsoft.com/azure/foundry/agents/how-to/manage-hosted-agent) and restore the dedicated prompt endpoint selectors if they changed. To remove the demo, delete `pr-auto-merge-workflow` and, if unused, the dedicated `pr-auto-merge-risk-reviewer` and `pr-auto-merge-merge-decision` prompt agents. Leave the shared project and existing model deployment intact.
