import argparse
import hashlib
import io
import json
import os
import re
import time
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from .agents import ROLES, foundry_agents
from .fixtures import live_smoke_snapshot
from .policy import LIVE_POLICY_VERSION


ROOT = Path(__file__).resolve().parents[1]
NAME = "pr-auto-merge-workflow-v2"
SOURCE_FILES = (
    "main.py", "requirements.txt", "challenge-1-build/pr_cases.json",
    "prototype/__init__.py", "prototype/agents.py", "prototype/fixtures.py",
    "prototype/hosting.py", "prototype/policy.py", "prototype/snapshot.py", "prototype/telemetry.py",
    "prototype/workflow.py",
)


def source_package() -> bytes:
    buf = io.BytesIO()
    with ZipFile(buf, "w", compression=ZIP_DEFLATED) as archive:
        for path in SOURCE_FILES:
            archive.writestr(path, (ROOT / path).read_bytes())
    return buf.getvalue()


def deploy(endpoint: str, model: str) -> None:
    from azure.ai.projects import AIProjectClient
    from azure.ai.projects.models import (
        CodeConfiguration, FixedRatioVersionSelectionRule, HostedAgentDefinition, ProtocolVersionRecord,
        VersionSelector,
    )
    from azure.core.exceptions import ResourceNotFoundError
    from azure.identity import DefaultAzureCredential

    with foundry_agents(endpoint, model, hosted_names=True) as agents:
        try:
            hosted = agents.client.agents.get(NAME)
        except ResourceNotFoundError:
            print(f"{NAME} does not exist yet.", flush=True)
        else:
            versions = agents.client.agents.list_versions(NAME, limit=1, order="desc")
            latest = next(iter(versions), None)
            print(f"{NAME} previous selector: {hosted.agent_endpoint.version_selector}; "
                  f"latest version: {latest.version if latest else None}.", flush=True)
        for role in ROLES:
            ref = agents.register(role)
            config = agents.client.agents.get(ref["name"]).agent_endpoint
            previous = config.version_selector
            config.version_selector = VersionSelector(version_selection_rules=[
                FixedRatioVersionSelectionRule(agent_version=ref["version"], traffic_percentage=100),
            ])
            updated = agents.client.agents.update_details(ref["name"], agent_endpoint=config)
            rules = updated.agent_endpoint.version_selector.version_selection_rules
            if len(rules) != 1 or (rules[0].agent_version, rules[0].traffic_percentage) != (ref["version"], 100):
                raise RuntimeError(f"Foundry did not pin {ref['name']} to version {ref['version']}")
            print(f"{ref['name']} routes to version {ref['version']} (previous selector: {previous}).", flush=True)

    package = source_package()
    with DefaultAzureCredential() as credential, AIProjectClient(endpoint, credential, retry_total=0) as project:
        version = project.agents.create_version_from_code(
            agent_name=NAME,
            definition=HostedAgentDefinition(
                cpu="1", memory="2Gi",
                code_configuration=CodeConfiguration(
                    runtime="python_3_14", entry_point=["python", "main.py"], dependency_resolution="remote_build",
                ),
                protocol_versions=[ProtocolVersionRecord(protocol="invocations", version="2.0.0")],
                environment_variables={
                    "FOUNDRY_PROJECT_ENDPOINT": endpoint,
                    "AZURE_AI_MODEL_DEPLOYMENT_NAME": model,
                    "PR_AUTO_MERGE_HOSTED": "1",
                    "PYTHONNOUSERSITE": "1",
                    "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT": "false",
                    "ENABLE_INSTRUMENTATION_GENAI_CONTENT_CAPTURE": "false",
                },
            ),
            code=(f"{NAME}.zip", package, "application/zip"),
            code_zip_sha256=hashlib.sha256(package).hexdigest(),
            description="Two-agent PR recommendation demo with opt-in, fixture-only simulation.",
        )
        print(f"Created {NAME} version {version.version}.", flush=True)
        deadline = time.monotonic() + 900
        last_status = None
        while time.monotonic() < deadline:
            current = project.agents.get_version(agent_name=NAME, agent_version=version.version)
            status = current.get("status")
            if status != last_status:
                print(f"Hosted version status: {status}", flush=True)
                last_status = status
            if status == "active":
                selected = project.agents.get(NAME).agent_endpoint.version_selector
                rules = selected.version_selection_rules
                if (len(rules) != 1 or rules[0].traffic_percentage != 100
                        or rules[0].agent_version not in (version.version, "@latest")):
                    raise RuntimeError(f"{NAME} version {version.version} is active but not selected for all traffic")
                if rules[0].agent_version == "@latest":
                    versions = project.agents.list_versions(NAME, limit=1, order="desc")
                    latest = next(iter(versions), None)
                    if latest is None or latest.version != version.version:
                        raise RuntimeError(f"{NAME} latest version is not the newly deployed version {version.version}")
                print(f"{NAME} endpoint selector: {selected}", flush=True)
                return
            if status == "failed":
                raise RuntimeError(f"Hosted version provisioning failed: {current.get('error')}")
            time.sleep(5)
        raise TimeoutError(f"{NAME} version {version.version} did not become active before the poll timed out")


def smoke(endpoint: str) -> None:
    from urllib.error import HTTPError
    from urllib.request import Request, urlopen

    from azure.identity import DefaultAzureCredential

    url = f"{endpoint}/agents/{NAME}/endpoint/protocols/invocations?api-version=v1"
    examples = [
        ({"case": "minor-pass", "simulate_merge": True}, ("merged", "policy_passed")),
        ({"case": "minor-contract-fail", "simulate_merge": True}, ("blocked", "contract_fail")),
        ({"case": "minor-compat-risk", "simulate_merge": True}, ("needs human review", "assessment_uncertain")),
        ({"case": "minor-pass"}, ("needs human review", "recommendation_only")),
        *[({"demo_snapshot": live_smoke_snapshot(markdown=markdown).model_dump()}, ("eligible", "policy_passed"))
          for markdown in (False, True)],
    ]
    with DefaultAzureCredential() as credential:
        for payload, expected in examples:
            token = credential.get_token("https://ai.azure.com/.default").token
            req = Request(
                url, data=json.dumps(payload).encode(),
                headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            )
            try:
                with urlopen(req, timeout=180) as response:
                    result = json.load(response)
            except HTTPError as exc:
                with exc:
                    diagnostic = exc.read(2048).decode(errors="replace")
                raise RuntimeError(f"Hosted invocation returned HTTP {exc.code}: {diagnostic}") from None
            live = payload.get("demo_snapshot")
            mode = "recommendation_only" if live else "simulation_only"
            if ((result.get("outcome"), result.get("reason")) != expected
                    or result.get(mode) is not True or result.get("agent_error")):
                raise RuntimeError(f"Unexpected result for {payload}: {result}")
            if payload.get("case") == "minor-compat-risk" and result.get("contract_check") != "pass":
                raise RuntimeError("The compatibility-risk fixture did not report a passing contract")
            if live:
                expected_contract, category = (("not_applicable", "docs_only") if live["check_kind"] == "markdown"
                                               else ("pass", "dependency_update"))
                if (result.get("policy_version"), result.get("assessed_sha"), result.get("classification"),
                        result.get("contract_check")) != (LIVE_POLICY_VERSION, live["head"], category, expected_contract):
                    raise RuntimeError(f"Live-shaped smoke request returned mismatched evidence: {result}")
            print(json.dumps(result), flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Package or deploy the dedicated PR demo hosted workflow.")
    actions = parser.add_mutually_exclusive_group(required=True)
    actions.add_argument("--package", type=Path, help="Write an allowlisted source ZIP without contacting Azure.")
    actions.add_argument("--deploy", action="store_true", help=f"Deploy {NAME} to the configured existing project.")
    actions.add_argument("--smoke", action="store_true", help="Invoke the deployed endpoint with the demo cases.")
    args = parser.parse_args()
    if args.package:
        with args.package.open("xb") as file:
            file.write(source_package())
        return

    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")
    endpoint = os.environ.get("PROJECT_CONNECTION_STRING", "").rstrip("/")
    model = os.environ.get("MODEL_DEPLOYMENT_NAME", "")
    if not re.fullmatch(r"https://[a-z0-9-]+\.services\.ai\.azure\.com/api/projects/[a-zA-Z0-9_.-]+", endpoint):
        parser.error("set PROJECT_CONNECTION_STRING to the existing Foundry project HTTPS endpoint")
    if args.deploy:
        if not model:
            parser.error("set MODEL_DEPLOYMENT_NAME to an existing deployment")
        deploy(endpoint, model)
    else:
        smoke(endpoint)


if __name__ == "__main__":
    main()
