# Challenge 4: Run and host the Agent Framework workflow

The [Agent Framework graph](../prototype/workflow.py) runs Change Classification, validates the handoff, runs Risk Review, and calls the Python policy. Both the CLI and the Foundry-hosted agent run the same graph. The hosted agent is a code deployment, not a workflow in the retired Foundry visual designer.

## Run from the CLI

With the environment from [Challenge 0](../challenge-0-setup/README.md) active, run from `pr-auto-merge`:

```powershell
python -m prototype.workflow --case minor-pass --simulate-merge
python -m prototype.workflow --case minor-contract-fail --simulate-merge
```

The first returns `merged` / `policy_passed`; the second returns `blocked` / `contract_fail`. Add `--agent-mode foundry` to use your model-backed agents on the same fixtures, or omit `--simulate-merge` for recommendation-only mode. `--assessment-only` still runs just the reviewer.

The fixture path rechecks the assessed SHA and current evidence before calling the in-memory merge stub. It upserts one simulated summary per PR. The hosted graph never writes to GitHub; separate Actions jobs handle live comments and opt-in merging.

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

1. A maintainer publishes the trusted implementation on `demo/pr-intake-base` in `voodoo-patch/FrontierWeekHack`, without modifying `main`. Add a `.github/CODEOWNERS` rule of the form `/pr-auto-merge/demo/npm/ @reviewer` for a consenting reviewer with write access who will not author the demo PRs. Keep the demo base under trusted maintainer control. Pin the caller to the reviewed reusable workflow's full commit SHA.
2. Run the [OIDC setup script](#configure-and-troubleshoot-azure-authentication) to provision the Actions identity and grant access to the dedicated hosted agent. The standard demo credential stays valid when the caller is repinned.
3. With the lab's Python environment active, Git configured to push to the repository, and `gh` signed in with write access, run [`create-demo-prs.ps1`](create-demo-prs.ps1) from the repository root. It creates three separate head branches targeting `demo/pr-intake-base`, opens the PRs, then pushes one empty commit per PR to trigger `synchronize`. It doesn't switch your current checkout, update `main`, or overwrite existing demo branches. If a previous attempt published some branches or PRs, inspect and finish those manually. Get real code-owner approval on the final heads, then rerun **all jobs** for each synchronization run so the attempt has both check results and updated review evidence.
4. Inspect the PR timeline for the recommendation comment and the `Recommend only` job summary for the exact assessed SHA, `policy_outcome`, `policy_reason`, and `trace_id`. Expect `eligible/policy_passed`, `blocked/contract_fail`, and `blocked/version_out_of_scope`, respectively, once evidence is complete. The major case also has a failed contract check, reported separately. The reporter updates the same bot comment on subsequent assessments. Live merging is off by default.

```powershell
.\pr-auto-merge\challenge-4-deploy\create-demo-prs.ps1 -WhatIf
```

Remove `-WhatIf` to publish. The `pull_request.branches` filter matches the **target branch**, not the three head branches (`demo/pr-intake-minor-pass`, `demo/pr-intake-minor-contract-fail`, and `demo/pr-intake-major-contract-fail`). All three PRs can run against the same isolated base; there's no need to widen the filter to `demo/*`. Runs are grouped by PR number, so different PRs don't cancel each other.

The test jobs read the actual PR changes but run only the vetted serializer and logger versions from the trusted demo base. Keep demo heads up to date with the base so the tested catalog matches their merge base. CI and contract jobs bind their output to the head and base they assessed. The recommendation job checks their exact names and run/attempt, then re-reads GitHub evidence before reporting. A missing check, renamed job, unavailable permission proof, or stale approval cannot grant eligibility. The Azure-authenticated job keeps a read-only GitHub token. The reporter can write comments but cannot merge.

### Enable live merging for the demo

1. On `demo/pr-intake-base`, commit the reviewed `pr-intake-reusable.yml` and its Python changes first. Use `git rev-parse HEAD` to get that commit's full SHA. In a second commit, update the `uses:` pin in `pr-intake-demo.yml` to that SHA and publish both commits. Update Entra only if still using the optional SHA-bound credential. Refresh any demo heads created before the base changed and get approval on their final revisions.
2. Protect `demo/pr-intake-base` with required CI/contract checks, approvals (including code owners), conversation resolution, and the requirement for heads to be up to date. Don't give GitHub Actions bypass access. These protections also cover changes to the base or review state between the workflow's final read and GitHub's merge.
3. Check the blocked cases before merging the happy path, since a merge advances the demo base. When ready, set the **repository** Actions variable `PR_DEMO_AUTO_MERGE` to exactly `true` under **Settings → Secrets and variables → Actions → Variables**. Rerun **all jobs** for the eligible PR after reviews are in. The merge job uses the same run attempt to re-read the evidence, skips any non-eligible decision, and sends the assessed head SHA to GitHub's normal merge API. The comment reports the actual result. GitHub's **Allow auto-merge** setting isn't needed.

To return to comment-only mode, delete `PR_DEMO_AUTO_MERGE` or set it to `false`, and cancel any in-flight runs before they reach the merge step.

### Configure and troubleshoot Azure authentication

After deploying `pr-auto-merge-workflow-v2` and publishing the caller with the reviewed reusable workflow SHA, run [`setup-github-oidc.ps1`](setup-github-oidc.ps1) from the repository root in PowerShell. Sign in with `az login` and `gh auth login`, and select the project's subscription with `az account set --subscription <subscription-id>`. The Azure account needs permission to create the Entra app and service principal, configure its federation, and assign the agent-scoped role. Writing repository variables also requires the corresponding GitHub permission.

The script verifies the SHA pin in the **published** `pr-intake-demo.yml`. No `-WorkflowSha` argument is needed for the standard demo credential.

```powershell
.\pr-auto-merge\challenge-4-deploy\setup-github-oidc.ps1 `
  -ProjectResourceId '<Foundry project ARM resource ID>' `
  -SetGitHubVariables -WhatIf
```

Remove `-WhatIf` to provision. The script creates or reuses a dedicated single-tenant app and service principal, creates a [standard federated credential](https://learn.microsoft.com/entra/workload-id/workload-identities-github-immutable-subjects#create-a-federated-identity-credential-for-the-immutable-subject), and grants **Foundry Agent Consumer** only on `pr-auto-merge-workflow-v2`. It creates no client secret and doesn't modify the caller workflow or any repository OIDC settings. Rerunning with the same inputs reuses the identity and grant; it refuses to replace different trust or variable values.

New apps use a short tag derived from the repository ID and full agent scope. The script still recognizes apps tagged by the previous version and always grants access at the full agent scope.

If a maintainer will set the GitHub variables separately, omit `-SetGitHubVariables`. The script prints `PR_DEMO_AZURE_CLIENT_ID`, `PR_DEMO_AZURE_TENANT_ID`, and `PR_DEMO_FOUNDRY_PROJECT_ENDPOINT` for use in **Settings → Secrets and variables → Actions → Variables**. These are configuration identifiers, not credentials.

The standard credential matches GitHub's issuer, the `api://AzureADTokenExchange` audience, and the exact [immutable PR subject](https://docs.github.com/actions/reference/security/oidc#immutable-subject-claims): `repo:voodoo-patch@24210115/FrontierWeekHack@1478003248:pull_request`. It does not verify which workflow requested the token, so any job that can obtain that subject can invoke the dedicated agent. GitHub still uses the caller's SHA pin, and GitHub write permissions remain separate. For stricter Entra trust, pass `-WorkflowSha` with the same full SHA as the published caller. This opts into a [flexible credential](https://learn.microsoft.com/entra/workload-id/workload-identities-set-up-flexible-federated-identity-credential) bound to the exact `job_workflow_ref`; repinning then requires an Entra update. Use `-GitHubSubject` only if the actual subject shown by `azure/login` differs. Never print the token itself.

To switch an existing demo from SHA-bound to standard trust, remove only the old `trusted-pr-intake` federated credential from the app identified by `PR_DEMO_AZURE_CLIENT_ID`. Keep the app, role assignment, and Actions variables. Rerun setup without `-WorkflowSha`. After the new credential propagates, rerun **all jobs** of the PR workflow so the recommendation job can use checks from the same attempt. Future workflow versions require only a new caller pin, not another Entra change.

The login action exchanges GitHub's OIDC token for an Azure CLI session. `AzureCliCredential` then uses that session to obtain a Foundry token; `GH_TOKEN` is only for GitHub API reads. If `azure/login` reports no matching federated identity, check the issuer, audience, subject, and workflow ref. If the **Verify Foundry token acquisition** step fails, Azure CLI couldn't obtain a token for `https://ai.azure.com`. If token acquisition succeeds but the invocation returns HTTP 403, check the caller's agent-scoped role and allow time for the grant to propagate.

To disable the demo, disable its caller workflow or remove its federated credential and agent-scoped grant. To roll back a subsequent hosted change, [route only the dedicated endpoint](https://learn.microsoft.com/azure/foundry/agents/how-to/manage-hosted-agent) to a known-good version and restore its prompt selectors if needed. Remove only the new demo resources when no longer used; leave the earlier hosted workflow, shared project, and model intact.
