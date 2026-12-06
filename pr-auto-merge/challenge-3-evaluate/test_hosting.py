import io
import unittest
from contextlib import nullcontext
from unittest.mock import MagicMock
from zipfile import ZipFile

from starlette.testclient import TestClient

from prototype.agents import FoundryAgents, LocalAgents
from prototype.deploy_hosted import source_package
from prototype.hosting import create_host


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

    def test_source_bundle_contains_only_host_runtime_files(self):
        with ZipFile(io.BytesIO(source_package())) as bundle:
            self.assertEqual(set(bundle.namelist()), {
                "main.py", "requirements.txt", "challenge-1-build/pr_cases.json",
                "prototype/__init__.py", "prototype/agents.py", "prototype/fixtures.py",
                "prototype/hosting.py", "prototype/policy.py", "prototype/snapshot.py", "prototype/telemetry.py",
                "prototype/workflow.py",
            })
