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

This creates versions under the existing names `pr-auto-merge-v2-change-classifier`, `pr-auto-merge-v2-risk-reviewer`, and `pr-auto-merge-workflow-v2`. It pins the prompt versions, uploads an allowlisted source ZIP via the [Azure AI Projects SDK](https://learn.microsoft.com/azure/foundry/agents/how-to/deploy-hosted-agent-code), and waits for the hosted version to become active. It prints the returned versions and selectors. Record the previous hosted selector and prompt versions before an update so you can restore the matching set. The endpoint, identities, grants, and model deployment remain in place.

Keep all three hosted demo agents. The separately named `pr-v2-change-classifier` and `pr-v2-risk-reviewer` are used by CLI Foundry mode and evaluations, not by GitHub Actions. Delete those two only if no saved evaluation or other caller needs them; CLI Foundry mode can recreate them. Deployment does not delete any agents or versions.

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

The smoke command calls the authenticated Invocations endpoint with bundled dependency fixtures and live-shaped npm and Markdown snapshots. The compatibility-risk fixture must return `needs human review / assessment_uncertain` with its contract passing. The Markdown snapshot must be `docs_only` and `eligible`, with `contract_check: not_applicable`. Use the `trace_id` to inspect [Application Insights](../challenge-2-monitor/README.md) when configured. If model rate limits temporarily reject requests, allow the limit window to reset before running the smoke command again.

## Run the GitHub Actions demo

1. Keep `PR_DEMO_AUTO_MERGE` unset or `false` during rollout. Publish the reviewed `pr-intake-demo.yml`, `pr-intake-approval.yml`, and their Python and fixture code on `main`. Retire the old `pull_request` caller and `pr-intake-reusable.yml` on `demo/pr-intake-base` as well so they cannot start a second run. There is no reusable workflow SHA to repin. The demo base's harness, vendored catalog, and baseline manifest must match those on `main`.
2. Deploy the updated code to the existing hosted agent (`python -m prototype.deploy_hosted --deploy` from `pr-auto-merge`) and run the [OIDC setup script](#configure-and-troubleshoot-azure-authentication). The trusted workflow rejects results from older live policy versions. No new model, GitHub App, or GitHub secret is needed.
3. For `demo/pr-intake-base`, require one ordinary approval and the two exact-head checks, **Trusted demo CI** and **Trusted demo contract**, published by GitHub Actions. Replace the old `pilot / PR Demo CI` and `pilot / PR Demo Contract` requirements once the new names are visible. Require conversation resolution and an up-to-date branch; don't grant bypass. In **Settings → Actions → General → Workflow permissions**, enable **Allow GitHub Actions to create and approve pull requests** if allowed by repository policy. This setting applies to the entire repository, not just this workflow. An ordinary bot approval doesn't meet a CODEOWNERS requirement.
4. From the repository root with `gh` signed in as an allowed trigger actor with write access, run [`create-demo-prs.ps1`](create-demo-prs.ps1). It creates three separate heads targeting the same demo base and pushes an empty follow-up commit to each to trigger `synchronize`. For an existing demo, sync the logger and contract-failure PRs to the updated demo base without changing their fixture diffs, and run the script with `-Case minor-compat-risk` to create only the replacement. That PR runs checks on `opened`, without an empty follow-up. After verifying it, close the old major-upgrade PR without merging it. The Actions bot cannot approve its own PR.
5. Inspect **Trusted PR demo approval** in Actions and the PR timeline. Expect one approval on the eligible logger PR's exact head, a contract failure on the first serializer upgrade, and both checks green but human review required on the optional-null serializer upgrade. Neither serializer PR should receive an approval. Confirm the approval satisfies GitHub's ordinary review requirement before enabling merge. If GitHub rejects or doesn't count the bot approval, leave the PR open; don't weaken protections to make the demo pass.

```powershell
.\pr-auto-merge\challenge-4-deploy\create-demo-prs.ps1 -WhatIf
```

Remove `-WhatIf` to publish. The `pull_request_target.branches` filter matches the **target branch**; each scenario has its own allowlisted head and runs against the same isolated base. CI runs are grouped by PR number, so different PRs don't cancel each other.

The two workflows invoke separate Python modules. Updating the GitHub-side commands alone does not require redeploying a hosted agent that already runs the current policy.

| Stage | Responsibility |
|---|---|
| `prototype.github_ci ci` / `contract` | Run the vetted npm harness from `main` for dependency changes, or verify Markdown-only scope without npm. The jobs never execute PR code. |
| `prototype.github_evidence publish-ci` / `verify-source` / `resolve` | Publish both results on the exact PR head, then verify the source run, attempt, jobs, producer, published checks, check kind, and head/base. The CI artifact is a **receipt** with only run, check, check-kind, and revision metadata. |
| `prototype.github_recommend` | Re-verify the receipt and build a bounded live **snapshot** with the verified diff, check signals, and current PR/review state. Send the snapshot to Foundry, not to CI artifact storage. Reject drift during assessment and emit a **recommendation** bound to the assessed head/base and snapshot digest, with a trace ID. |
| `prototype.github_approve` / `prototype.github_merge` / `prototype.github_report` | Revalidate current eligibility before approval or merge. Merge also requires explicit opt-in, confirmed bot approval, and GitHub readiness. Only the reporter upserts the bot comment with the observed outcomes and evidence references. |

Verified failures still reach the Risk Reviewer for explanation, but block approval and merge. Foundry's classifier, risk reviewer, and Python policy cannot write to GitHub. Neither a PR-supplied artifact nor a green check name alone is accepted as evidence. If `main` changes between the two workflows, trigger a fresh CI run so both use the same workflow revision.

**Production extension point (not implemented):** Replace the synthetic check runner and publisher with an evidence adapter that reads results from configured existing CI producers. Verify each required context by its trusted workflow/job or GitHub App identity and current completed run/attempt, and bind the result to the exact PR head and applicable base. If a producer tests a synthetic merge commit, verify that it represents the same head and base. Reject stale, missing, ambiguous, or producer-mismatched results instead of trusting labels or rerunning the checks. Feed the verified signals into the live snapshot before assessing and use the same evidence revalidation before any write-back.

### Add the Markdown-only demo

With the matching Foundry version and `main` workflow published, leave auto-merge off and create just the docs PR:

```powershell
.\pr-auto-merge\challenge-4-deploy\create-demo-prs.ps1 -Case docs-only -WhatIf
```

Remove `-WhatIf` to create `demo/pr-intake-docs-only`. It makes one prose edit to `pr-auto-merge/README.md` on the existing demo base and triggers on `opened`. It does not update the base or the other demo PRs.

Both existing check names verify the Markdown scope. The jobs compare the exact Git trees and inspect bounded UTF-8 Markdown additions or edits; they do not check out, render, or execute PR files. Protected paths, tool instructions, renames, deletions, copies, mode changes, and incomplete evidence do not qualify. The passing contract context means **the npm contract was not applicable and was not run**. A low-risk recommendation should produce one bot approval on the exact head and the merge job should be skipped. The recommendation shows policy eligibility, not proof that GitHub would allow a merge.

After publishing a workflow fix to `main`, trigger a fresh CI run by reopening the demo PR. Rerunning an old approval run uses its original workflow revision.

### Enable live merging for the demo

Check the blocked cases before merging the happy path: a merge advances the demo base and changes the baseline manifest. Set the **repository** Actions variable `PR_DEMO_AUTO_MERGE` to exactly `true` under **Settings → Secrets and variables → Actions → Variables**. Start a fresh PR check run or rerun **all jobs** of the eligible PR's current source run. The trusted workflow reuses a valid bot approval on that exact head. It calls GitHub's normal merge API only when the current head/base and evidence still match and GitHub reports the PR ready. Missing reviews, checks, or an out-of-date branch leave the PR open. GitHub's **Allow auto-merge** setting isn't needed.

To stop merging while keeping approval active, unset `PR_DEMO_AUTO_MERGE` or set it to `false` and cancel in-flight trusted runs. To stop approvals too, disable **Trusted PR demo approval**; the read-only PR checks can stay enabled.

### Configure and troubleshoot Azure authentication

After deploying the updated code to `pr-auto-merge-workflow-v2` and publishing the trusted workflow on `main`, run [`setup-github-oidc.ps1`](setup-github-oidc.ps1) from the repository root in PowerShell. Sign in with `az login` and `gh auth login`, and select the project's subscription with `az account set --subscription <subscription-id>`. The Azure account needs permission to create the Entra app and service principal, configure its federation, and assign the agent-scoped role. Writing repository variables also requires the corresponding GitHub permission.

```powershell
.\pr-auto-merge\challenge-4-deploy\setup-github-oidc.ps1 `
  -ProjectResourceId '<Foundry project ARM resource ID>' `
  -SetGitHubVariables -WhatIf
```

Remove `-WhatIf` to provision. The script creates or reuses a dedicated single-tenant app and service principal, creates a [standard federated credential](https://learn.microsoft.com/entra/workload-id/workload-identities-github-immutable-subjects#create-a-federated-identity-credential-for-the-immutable-subject), and grants **Foundry Agent Consumer** only on `pr-auto-merge-workflow-v2`. It creates no client secret and doesn't modify the caller workflow or any repository OIDC settings. Rerunning with the same inputs reuses the identity and grant; it refuses to replace different trust or variable values.

New apps use a short tag derived from the repository ID and full agent scope. The script still recognizes apps tagged by the previous version and always grants access at the full agent scope.

If a maintainer will set the GitHub variables separately, omit `-SetGitHubVariables`. The script prints `PR_DEMO_AZURE_CLIENT_ID`, `PR_DEMO_AZURE_TENANT_ID`, and `PR_DEMO_FOUNDRY_PROJECT_ENDPOINT` for use in **Settings → Secrets and variables → Actions → Variables**. These are configuration identifiers, not credentials.

The standard credential matches GitHub's issuer, the `api://AzureADTokenExchange` audience, and the [immutable `main` subject](https://docs.github.com/actions/reference/security/oidc#immutable-subject-claims): `repo:voodoo-patch@24210115/FrontierWeekHack@1478003248:ref:refs/heads/main`. It binds to the branch, not an individual workflow or commit. Workflow updates don't change Entra trust. Never print the token itself.

For an existing demo, setup adds `trusted-pr-intake-main` alongside the legacy `trusted-pr-intake` credential. After retiring the legacy PR caller and verifying Azure login from the approval workflow, remove **only** `trusted-pr-intake` from the app identified by `PR_DEMO_AZURE_CLIENT_ID`. Keep the app, role assignment, and variables.

The login action exchanges GitHub's OIDC token for an Azure CLI session. `AzureCliCredential` uses that session to obtain a Foundry token; the assessment job's `GH_TOKEN` can only read GitHub. If `azure/login` reports no matching federated identity, check the issuer, audience, and subject. If the hosted invocation returns HTTP 403, check the agent-scoped role and allow time for it to propagate.

When upgrading an existing demo, pause the approval workflow and cancel in-flight approval runs before changing prompt selectors. Keep auto-merge off. Smoke-test the updated host, then publish the matching GitHub code before resuming the workflow. Update and resync the demo base and affected heads only if the npm harness or baseline changed. A mixed rollout fails closed on the live policy version.

To disable the demo, disable its caller workflow or remove its federated credential and agent-scoped grant. To roll back a subsequent hosted change, [route only the dedicated endpoint](https://learn.microsoft.com/azure/foundry/agents/how-to/manage-hosted-agent) to a known-good version and restore its prompt selectors if needed. Remove only the new demo resources when no longer used; leave the earlier hosted workflow, shared project, and model intact.
