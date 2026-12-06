# Challenge 4: Run and host the Agent Framework workflow

The [Agent Framework graph](../prototype/workflow.py) runs Change Classification, validates the handoff, runs Risk Review, and calls the Python policy. Both the CLI and the Foundry-hosted agent run the same graph. The hosted agent is a code deployment, not a workflow in the retired Foundry visual designer.

## Run from the CLI

With the environment from [Challenge 0](../challenge-0-setup/README.md) active, run from `pr-auto-merge`:

```powershell
python -m prototype.workflow --case minor-pass --simulate-merge
python -m prototype.workflow --case minor-contract-fail --simulate-merge
```

The first returns `merged` / `policy_passed`; the second returns `blocked` / `contract_fail`. Add `--agent-mode foundry` to use your model-backed agents on the same fixtures, or omit `--simulate-merge` for recommendation-only mode. `--assessment-only` still runs just the reviewer.

The fixture path rechecks the assessed SHA and current evidence before calling the in-memory merge stub. It upserts one simulated summary per PR. The live path never calls this stub or writes a GitHub comment.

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

Repeat with `minor-contract-fail`. Without `simulate_merge`, the host only makes a recommendation. Fixture requests accept `case` and an optional Boolean `simulate_merge`. Each gets a fresh in-memory repository. The separate `demo_snapshot` input accepts a versioned, bounded snapshot from the GitHub runner, never a simulation flag.

## Deploy to an existing Foundry project

Sign in with `az login` and configure `PROJECT_CONNECTION_STRING` and `MODEL_DEPLOYMENT_NAME` in `pr-auto-merge/.env`. Use a project with an existing model deployment (such as `gpt-5-mini`) and a role that can [deploy hosted agents](https://learn.microsoft.com/azure/foundry/agents/concepts/hosted-agent-permissions). Check hosted-agent [region availability and limits](https://learn.microsoft.com/azure/foundry/agents/concepts/limits-quotas-regions). Hosting is separate from model quota, and requests share the existing model's rate limits.

```powershell
python -m prototype.deploy_hosted --deploy
```

This registers and pins `pr-auto-merge-v2-change-classifier` and `pr-auto-merge-v2-risk-reviewer`, uploads an allowlisted source ZIP via the [Azure AI Projects SDK](https://learn.microsoft.com/azure/foundry/agents/how-to/deploy-hosted-agent-code), and waits for `pr-auto-merge-workflow-v2` to become active. It leaves the original hosted workflow and model deployment in place.

On the first deployment, grant the hosted agent's Entra identity **Foundry Agent Consumer** on the two dedicated prompt agents only. Use the project endpoint (no trailing slash) and the project ARM resource ID from Foundry:

```powershell
$projectEndpoint = '<project endpoint>'
$projectId = '<project ARM resource ID>'
$principalId = az rest --method get --resource https://ai.azure.com `
  --url "$projectEndpoint/agents/pr-auto-merge-workflow-v2?api-version=v1" `
  --query instance_identity.principal_id --output tsv
if ($LASTEXITCODE -ne 0 -or -not $principalId) { throw 'Cannot resolve the hosted agent identity' }
foreach ($agent in 'pr-auto-merge-v2-change-classifier', 'pr-auto-merge-v2-risk-reviewer') {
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

The smoke command calls the authenticated Invocations endpoint with the passing and failing minor fixtures and a recommendation-only request. It checks the structured outcome and simulation marker. Use the `trace_id` to inspect [Application Insights](../challenge-2-monitor/README.md) when configured. If model rate limits temporarily reject requests, allow the limit window to reset before running the smoke command again.

## Run the GitHub Actions demo

1. A maintainer publishes the trusted implementation on `demo/pr-intake-base` in `voodoo-patch/FrontierWeekHack`, without modifying `main`. Add a `.github/CODEOWNERS` rule of the form `/pr-auto-merge/demo/npm/ @reviewer` for a consenting reviewer with write access who will not author the demo PRs. Keep the demo base under trusted maintainer control. Pin the caller workflow to the reviewed reusable workflow SHA when publishing and match the credential to that exact ref.
2. Run the [OIDC setup script](#configure-and-troubleshoot-azure-authentication) to provision the Actions identity and grant access to the dedicated hosted agent. If exact workflow binding isn't available in the tenant, don't enable the integration.
3. From the trusted demo base, prepare one branch per case: `demo/pr-intake-minor-pass`, `demo/pr-intake-minor-contract-fail`, and `demo/pr-intake-major-contract-fail`. On each branch, run `python -m prototype.demo_case <case>` from `pr-auto-merge`; commit only the two demo npm files. For an explicit `synchronize` event, open the PR against `demo/pr-intake-base` and push a follow-up commit (an empty commit suffices). Get real code-owner approval on the final head. Once reviews are in, rerun **all jobs** for that synchronization run so the attempt has both check results and updated review evidence.
4. Inspect the `Recommend only` job summary for the exact assessed SHA, `policy_outcome`, `policy_reason`, and `trace_id`. Expect `eligible/policy_passed`, `blocked/contract_fail`, and `blocked/version_out_of_scope`, respectively, once evidence is complete. An eligible result does not merge. The major case also has a failed contract check, reported separately.

The test jobs read the actual PR changes but run only the vetted serializer and logger versions from the trusted demo base. Keep demo heads up to date with the base so the tested catalog matches their merge base. CI and contract jobs bind their output to the head and base they assessed. The recommendation job checks their exact names and run/attempt, then re-reads GitHub evidence before reporting. A missing check, renamed job, unavailable permission proof, or stale approval cannot grant eligibility. No job writes GitHub PRs or checks through the API.

### Configure and troubleshoot Azure authentication

After deploying `pr-auto-merge-workflow-v2` and publishing the caller with the reviewed reusable workflow SHA, run [`setup-github-oidc.ps1`](setup-github-oidc.ps1) from the repository root in PowerShell. Sign in with `az login` and `gh auth login`, and select the project's subscription with `az account set --subscription <subscription-id>`. The Azure account needs permission to create the Entra app and service principal, configure its federation, and assign the agent-scoped role. Writing repository variables also requires the corresponding GitHub permission.

```powershell
.\pr-auto-merge\challenge-4-deploy\setup-github-oidc.ps1 `
  -ProjectResourceId '<Foundry project ARM resource ID>' `
  -WorkflowSha '<40-character SHA pinned in pr-intake-demo.yml>' `
  -SetGitHubVariables -WhatIf
```

Remove `-WhatIf` to provision. The script creates a dedicated single-tenant app and service principal, adds a [flexible federated credential](https://learn.microsoft.com/entra/workload-id/workload-identities-set-up-flexible-federated-identity-credential) through Microsoft Graph (preview), and grants **Foundry Agent Consumer** only on `pr-auto-merge-workflow-v2`. It creates no client secret and doesn't modify the caller workflow or any repository OIDC settings. Rerunning with the same inputs reuses the identity and grant; it refuses to replace different trust or variable values.

If a maintainer will set the GitHub variables separately, omit `-SetGitHubVariables`. The script prints `PR_DEMO_AZURE_CLIENT_ID`, `PR_DEMO_AZURE_TENANT_ID`, and `PR_DEMO_FOUNDRY_PROJECT_ENDPOINT` for use in **Settings → Secrets and variables → Actions → Variables**. These are configuration identifiers, not credentials.

The trust checks GitHub's issuer, the `api://AzureADTokenExchange` audience, the exact `sub`, the numeric repository and owner IDs, and the **called** workflow's `job_workflow_ref` at the reviewed SHA. If the actual PR subject differs from `repo:voodoo-patch/FrontierWeekHack:pull_request`, pass it with `-GitHubSubject`. Use the claim values shown by `azure/login`; never print the token itself. When changing the workflow SHA or subject, review and explicitly remove the old federated credential before rerunning setup rather than adding broader trust.

The login action exchanges GitHub's OIDC token for an Azure CLI session. `AzureCliCredential` then uses that session to obtain a Foundry token; `GH_TOKEN` is only for GitHub API reads. If `azure/login` reports no matching federated identity, check the issuer, audience, subject, and workflow ref. If the **Verify Foundry token acquisition** step fails, Azure CLI couldn't obtain a token for `https://ai.azure.com`. If token acquisition succeeds but the invocation returns HTTP 403, check the caller's agent-scoped role and allow time for the grant to propagate.

To disable the demo, disable its caller workflow or remove its federated credential and agent-scoped grant. To roll back a subsequent hosted change, [route only the dedicated endpoint](https://learn.microsoft.com/azure/foundry/agents/how-to/manage-hosted-agent) to a known-good version and restore its prompt selectors if needed. Remove only the new demo resources when no longer used; leave the earlier hosted workflow, shared project, and model intact.
