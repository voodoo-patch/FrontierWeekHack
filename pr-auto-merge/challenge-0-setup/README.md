# Challenge 0: Setup and authentication

Use Python 3.14 to match the Foundry hosted runtime. In PowerShell, from the repository root, create and activate a virtual environment and install this lab's packages. If you already have `.venv`, skip its creation:

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r .\pr-auto-merge\requirements.txt
Set-Location .\pr-auto-merge
python -m prototype.workflow --case minor-pass
```

The local run needs no Azure account. Expect a `recommend_merge` recommendation with outcome `needs human review` and reason `recommendation_only`. Nothing is merged, even in simulation, unless you explicitly enable it.

## Foundry setup

For real agent calls, install [Azure CLI](https://learn.microsoft.com/cli/azure/install-azure-cli) and run `az login`. Use an Entra identity that can create and invoke prompt agents in the target Foundry project. Deploying a hosted agent requires [additional permissions](https://learn.microsoft.com/azure/foundry/agents/concepts/hosted-agent-permissions); see [Challenge 4](../challenge-4-deploy/README.md) before provisioning anything.

- **Existing project (no new model quota):** Skip `deploy.sh`. In Foundry, open the project that can already use the model deployment. Copy `.env.template` to `pr-auto-merge/.env`, then set `PROJECT_CONNECTION_STRING` to the **project endpoint** from the project overview (`https://<resource>.services.ai.azure.com/api/projects/<project>`), not the deployment's `/openai/v1/responses` URL. Set `MODEL_DEPLOYMENT_NAME` to the deployment name as shown in Foundry (for example, `gpt-5-mini`). Add `APPLICATIONINSIGHTS_CONNECTION_STRING` for Challenge 2. The lab authenticates with Microsoft Entra ID; don't paste a model API key into the file.
- **New project:** Run `bash deploy.sh` from `challenge-0-setup` in a shell with Azure CLI and OpenSSL. It creates a dedicated resource group, Foundry account and project, model deployment, Log Analytics workspace, and Application Insights. The script writes the scenario's `.env`, refusing to overwrite an existing one. If you choose a different `MODEL_NAME`, set its matching `MODEL_VERSION` too. `MODEL_DEPLOYMENT_NAME` defaults to the model name; `LOCATION` can be overridden separately.

If Azure reports `InsufficientQuota`, check the available quota for the model and deployment type in the target subscription. When Azure reports **zero available units**, reducing capacity cannot create a new deployment: reuse an existing deployment, choose an Agent Service-compatible model with available quota, or [request more quota](https://learn.microsoft.com/en-us/azure/foundry/openai/how-to/quota). If Azure shows some quota but less than the default 10 units, set `MODEL_SKU_CAPACITY` to a supported positive capacity within the available quota before deploying. A failed deployment can leave a newly created lab resource group; review the reported group before retrying and only clean up that dedicated group if you no longer need it.

Verify the endpoint, classifier handoff, and reviewer:

```text
python -m prototype.workflow --agent-mode foundry --assessment-only --case minor-pass
```

The response must include the fixture's exact SHA, category `minor`, and contract status `no_impact_detected`. If you provisioned a dedicated group, run `bash cleanup.sh <subscription-id> <resource-group>` from `pr-auto-merge` when you finish. The script verifies the lab tag and asks you to type the exact group name before deleting anything. Never use it to clean up an existing shared project.

For the optional live GitHub demo, a repository maintainer also needs to publish the isolated demo base and configure a narrowly scoped Entra federated identity. These are separate from the local setup; see [Challenge 4](../challenge-4-deploy/README.md).
