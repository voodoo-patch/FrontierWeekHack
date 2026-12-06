import io
import unittest
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from zipfile import ZipFile

from starlette.testclient import TestClient

from prototype.agents import FoundryAgents, LocalAgents
from prototype.deploy_hosted import deploy, source_package
from prototype.fixtures import live_smoke_snapshot
from prototype.hosting import create_host
from prototype.policy import LIVE_POLICY_VERSION


class HostedWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(create_host(lambda: nullcontext(LocalAgents())))
        self.addCleanup(self.client.close)

    def invoke(self, **payload):
        response = self.client.post("/invocations", json=payload)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_simulation_is_opt_in_and_isolated_between_invocations(self):
        first = self.invoke(case="minor-pass", simulate_merge=True)
        second = self.invoke(case="minor-pass", simulate_merge=True)
        blocked = self.invoke(case="minor-contract-fail", simulate_merge=True)
        default = self.invoke(case="minor-pass")
        for result in (first, second, blocked, default):
            self.assertIs(result["simulation_only"], True)
            self.assertEqual(len(result["trace_id"]), 32)
        self.assertEqual(len({result["trace_id"] for result in (first, second, blocked, default)}), 4)
        self.assertEqual((first["outcome"], first["reason"]), ("merged", "policy_passed"))
        self.assertEqual((second["outcome"], second["reason"]), ("merged", "policy_passed"))
        self.assertEqual((blocked["outcome"], blocked["reason"]), ("blocked", "contract_fail"))
        self.assertEqual((default["outcome"], default["reason"]), ("needs human review", "recommendation_only"))

    def test_host_rejects_malformed_requests_before_calling_agents(self):
        for payload in [
            [], {}, {"case": "real-pr"}, {"case": "minor-pass", "simulate_merge": "true"},
            {"case": "minor-pass", "assessment": {"sha": "caller-supplied"}},
        ]:
            with self.subTest(payload=payload):
                response = self.client.post("/invocations", json=payload)
                self.assertEqual(response.status_code, 400, response.text)
        self.assertEqual(self.client.post("/invocations", content="{").status_code, 400)

    def test_live_smoke_examples_cannot_simulate_merging(self):
        for markdown, classification, contract in [
            (False, "dependency_update", "pass"), (True, "docs_only", "not_applicable"),
        ]:
            with self.subTest(markdown=markdown):
                payload = live_smoke_snapshot(markdown=markdown).model_dump()
                result = self.invoke(demo_snapshot=payload)
                self.assertEqual(
                    (result["policy_version"], result["assessed_sha"], result["classification"],
                     result["outcome"], result["contract_check"]),
                    (LIVE_POLICY_VERSION, payload["head"], classification, "eligible", contract),
                )
                self.assertIs(result["recommendation_only"], True)
                self.assertNotIn("simulation_only", result)

    def test_runtime_uses_agent_endpoint_without_registering_or_creating_conversation(self):
        project = MagicMock()
        client = project.get_openai_client.return_value.__enter__.return_value
        result = client.responses.create.return_value
        result.output, result.status, result.output_text = [], "completed", "{}"
        agents = FoundryAgents(project, None, "gpt-5-mini", invoke_only=True)
        self.assertEqual(agents._invoke("risk-reviewer", {"test": True}), {})
        project.get_openai_client.assert_called_once_with(agent_name="pr-auto-merge-v2-risk-reviewer", max_retries=0)
        self.assertIs(client.responses.create.call_args.kwargs["store"], False)
        project.agents.create_version.assert_not_called()
        client.conversations.create.assert_not_called()

    def test_deploy_updates_versions_under_the_existing_agent_names(self):
        endpoint = "https://demo.services.ai.azure.com/api/projects/demo"
        with (
            patch("azure.identity.DefaultAzureCredential"),
            patch("azure.ai.projects.AIProjectClient") as client_type,
            patch("prototype.deploy_hosted.foundry_agents") as registration,
        ):
            agents = registration.return_value.__enter__.return_value
            prompt_api = agents.client.agents
            names = ["pr-auto-merge-v2-change-classifier", "pr-auto-merge-v2-risk-reviewer"]
            agents.register.side_effect = [{"name": name, "version": "2"} for name in names]
            hosted_name = "pr-auto-merge-workflow-v2"
            prompt_api.list_versions.return_value = [SimpleNamespace(version="2")]
            prompt_api.get.side_effect = lambda name: SimpleNamespace(
                agent_endpoint=SimpleNamespace(version_selector=None),
            )
            prompt_api.update_details.side_effect = lambda name, agent_endpoint: SimpleNamespace(
                agent_endpoint=agent_endpoint,
            )
            hosted_api = client_type.return_value.__enter__.return_value.agents
            hosted_api.create_version_from_code.return_value = SimpleNamespace(version="3")
            hosted_api.get_version.return_value = {"status": "active"}
            hosted_api.get.return_value.agent_endpoint.version_selector.version_selection_rules = [
                SimpleNamespace(agent_version="@latest", traffic_percentage=100),
            ]
            hosted_api.list_versions.return_value = [SimpleNamespace(version="3")]
            deploy(endpoint, "gpt-5-mini")
            updates = prompt_api.update_details.call_args_list
            self.assertEqual([call.args[0] for call in updates], names)
            self.assertEqual([
                call.kwargs["agent_endpoint"].version_selector.version_selection_rules[0].agent_version
                for call in updates
            ], ["2", "2"])
            self.assertEqual(hosted_api.create_version_from_code.call_args.kwargs["agent_name"], hosted_name)
            hosted_api.update_details.assert_not_called()

    def test_source_bundle_contains_only_host_runtime_files(self):
        with ZipFile(io.BytesIO(source_package())) as bundle:
            self.assertEqual(set(bundle.namelist()), {
                "main.py", "requirements.txt", "challenge-1-build/pr_cases.json",
                "prototype/__init__.py", "prototype/agents.py", "prototype/fixtures.py",
                "prototype/hosting.py", "prototype/policy.py", "prototype/snapshot.py", "prototype/telemetry.py",
                "prototype/workflow.py",
            })
