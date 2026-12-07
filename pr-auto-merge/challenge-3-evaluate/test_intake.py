import asyncio
import base64
import json
import os
import unittest
from contextlib import nullcontext, redirect_stderr
from dataclasses import replace
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from unittest.mock import Mock, patch

from pydantic import ValidationError
from starlette.testclient import TestClient

from prototype import github_approve, github_ci, github_evidence, github_merge, github_recommend, github_report
from prototype.agents import LocalAgents, reviewer_input
from prototype.demo_case import update
from prototype.demo_dependency import LOCK, MANIFEST, ROOT, changed_dependency
from prototype.fixtures import load_cases
from prototype.github_api import APPROVAL_WORKFLOW, BOT_ID, BOT_LOGIN, SOURCE_PATH
from prototype.github_approve import REQUIRED_CHECKS, approve_pr, verify_required_checks
from prototype.github_ci import verify_catalog
from prototype.github_decision import Recommendation, evidence_digest
from prototype.github_evidence import (
    CHECKS_APP_ID, CHECK_NAMES, CI_JOB_NAMES, DEMO_REPO_ID, CiReceipt, PublishedCheck, check_metadata, publish_ci,
    resolve_source, snapshot,
)
from prototype.github_merge import merge_pr
from prototype.github_report import COMMENT_MARKER, report_pr
from prototype.hosting import create_host
from prototype.policy import LIVE_POLICY_VERSION
from prototype.snapshot import DEMO_BASE, DEMO_REPO, DemoSnapshot
from prototype.workflow import assess_snapshot


HEAD, BASE, OLD_BASE, PREVIOUS = (digit * 40 for digit in "1234")
BOT = {"login": BOT_LOGIN, "id": BOT_ID}


def actions_env(folder, github, *, source=False):
    event = folder / ("pull_request_target.json" if source else "workflow_run.json")
    event.write_text(json.dumps(github.event if source else github.trigger), encoding="utf-8")
    workflow = SOURCE_PATH if source else f".github/workflows/{APPROVAL_WORKFLOW}"
    return {
        "GITHUB_EVENT_PATH": str(event), "GITHUB_EVENT_NAME": event.stem, "GITHUB_WORKFLOW_SHA": OLD_BASE,
        "GITHUB_WORKFLOW_REF": f"{DEMO_REPO}/{workflow}@refs/heads/main", "GITHUB_RUN_ID": "11" if source else "12",
        "GITHUB_RUN_ATTEMPT": "1", "GITHUB_OUTPUT": str(folder / "output"),
        "GITHUB_STEP_SUMMARY": str(folder / "summary"), "RUNNER_TEMP": str(folder), "GH_TOKEN": "test-only",
    }


def run_command(module, *args):
    with patch("sys.argv", [module.__name__, *args]):
        return module.main()


class MockGitHub:
    def __init__(self, case):
        self.pr = {
            "number": 7, "state": "open", "draft": False, "mergeable": True, "changed_files": 2,
            "head": {"sha": HEAD, "ref": f"demo/pr-intake-{case}", "repo": {"full_name": DEMO_REPO}},
            "base": {"sha": BASE, "ref": DEMO_BASE, "repo": {"full_name": DEMO_REPO}},
            "user": {"login": "manual-author"},
        }
        self.event = {"action": "synchronize", "before": PREVIOUS, "after": HEAD,
                      "repository": {"full_name": DEMO_REPO}, "pull_request": self.pr.copy()}
        self.original = [json.loads((ROOT / path).read_text(encoding="utf-8")) for path in (MANIFEST, LOCK)]
        self.updated = list(update(load_cases()[case], *self.original))
        self.jobs = [
            {"id": 5, "run_id": 11, "name": CI_JOB_NAMES["ci"], "status": "completed", "conclusion": "success"},
            {"id": 6, "run_id": 11, "name": CI_JOB_NAMES["contract"], "status": "completed",
             "conclusion": "success" if load_cases()[case].contract.status == "pass" else "failure"},
        ]
        self.receipt = CiReceipt(version=1, run_id=11, attempt=1, workflow_sha=OLD_BASE,
                                 number=7, head_ref=self.pr["head"]["ref"], head=HEAD, base=BASE,
                                 ci=PublishedCheck(id=15, conclusion="success"),
                                 contract=PublishedCheck(id=16, conclusion=self.jobs[1]["conclusion"]))
        self.checks = {
            getattr(self.receipt, mode).id: {
                **check_metadata(mode, 11, 1, BASE), "id": getattr(self.receipt, mode).id, "head_sha": HEAD,
                "status": "completed", "conclusion": getattr(self.receipt, mode).conclusion,
                "app": {"id": CHECKS_APP_ID},
            } for mode in CHECK_NAMES
        }
        self.read_refs = set()
        self.merge_base = BASE
        self.reviews = []
        self.run = {
            "id": 11, "path": SOURCE_PATH, "workflow_id": 25, "run_attempt": 1, "event": "pull_request_target",
            "status": "completed", "conclusion": "failure", "repository": {"id": DEMO_REPO_ID},
        }
        self.trigger = {
            "action": "completed", "repository": {"full_name": DEMO_REPO, "id": DEMO_REPO_ID},
            "workflow_run": {"id": 11, "run_attempt": 1, "workflow_id": 25},
        }

    def file(self, path, sha):
        self.read_refs.add(sha)
        return {BASE: self.original, HEAD: self.updated}[sha][(MANIFEST, LOCK).index(path)]

    def repo(self, path, *, query=None):
        if path == "pulls/7":
            return self.pr
        if path == f"compare/{BASE}...{HEAD}":
            return {"merge_base_commit": {"sha": self.merge_base}, "files": [
                {"filename": path, "status": "modified", "patch": "verified demo excerpt"}
                for path in (MANIFEST, LOCK)
            ]}
        if path == f"dependency-graph/compare/{BASE}...{HEAD}":
            return []
        if path == "actions/workflows/pr-intake-demo.yml":
            return {"id": 25, "path": SOURCE_PATH}
        if path == "actions/runs/11":
            return self.run
        if path == f"commits/{HEAD}/check-runs":
            rows = [check for check in self.checks.values() if check["name"] == query["check_name"]]
            return {"total_count": len(rows), "check_runs": rows}
        raise AssertionError(path)

    def list(self, path, key=None):
        if path == "actions/runs/11/attempts/1/jobs" and key == "jobs":
            return self.jobs.copy(), True
        assert path == "pulls/7/reviews"
        return self.reviews.copy(), True

    def request(self, path, **_):
        assert path == "/graphql"
        return {"data": {"repository": {"pullRequest": {
            "headRefOid": self.pr["head"]["sha"], "baseRefOid": self.pr["base"]["sha"],
            "reviewThreads": {"nodes": [], "pageInfo": {"hasNextPage": False}},
        }}}}

    def collect(self):
        _, signals = resolve_source(self, self.trigger, self.receipt, OLD_BASE)
        return snapshot(self, self.event, signals=signals)


class MockMarkdownGitHub(MockGitHub):
    path = "guides/WORKSHOP.MD"

    def __init__(self):
        super().__init__("minor-pass")
        self.pr["head"]["ref"] = "demo/pr-intake-docs-only"
        self.pr["changed_files"] = 1
        self.receipt = self.receipt.model_copy(update={"head_ref": self.pr["head"]["ref"], "check_kind": "markdown"})
        for mode, check in zip(CHECK_NAMES, self.checks.values()):
            check.update(check_metadata(mode, 11, 1, BASE, "markdown"))
        self.rows = [{"filename": self.path, "status": "modified"}]
        self.truncated = False
        self.blobs = {digit * 40: text for digit, text in [
            ("a", b"# Workshop\n"), ("b", b"# Workshop\n\nStart with the local prototype.\n"),
        ]}
        self.trees = {
            sha: [{"path": self.path, "type": "blob", "mode": "100644", "sha": blob, "size": len(self.blobs[blob])}]
            for sha, blob in ((BASE, "a" * 40), (HEAD, "b" * 40))
        }

    def repo(self, path, *, query=None):
        if path == f"compare/{BASE}...{HEAD}":
            return {"merge_base_commit": {"sha": self.merge_base}, "files": self.rows}
        if path.startswith("git/commits/"):
            sha = path.rsplit("/", 1)[-1]
            return {"sha": sha, "tree": {"sha": sha}}
        if path.startswith("git/trees/"):
            sha = path.rsplit("/", 1)[-1]
            return {"sha": sha, "tree": self.trees[sha], "truncated": self.truncated}
        if path.startswith("git/blobs/"):
            sha = path.rsplit("/", 1)[-1]
            raw = self.blobs[sha]
            return {"sha": sha, "size": len(raw), "encoding": "base64", "content": base64.b64encode(raw).decode()}
        return super().repo(path, query=query)


class MarkdownTests(unittest.TestCase):
    def test_verified_markdown_uses_actual_diff_and_no_npm_contract(self):
        for addition in (False, True):
            with self.subTest(addition=addition):
                github = MockMarkdownGitHub()
                if addition:
                    github.trees[BASE].clear()
                    github.rows[0]["status"] = "added"
                collected = github.collect()
                self.assertEqual(collected.coverage, "verified_docs")
                self.assertIn("+Start with the local prototype.", collected.files[0].excerpt)
                with TestClient(create_host(lambda: nullcontext(LocalAgents()))) as client:
                    response = client.post("/invocations", json={"demo_snapshot": collected.model_dump()})
                self.assertEqual(response.status_code, 200, response.text)
                result = response.json()
                self.assertEqual((result["classification"], result["policy_outcome"], result["contract_check"]),
                                 ("docs_only", "eligible", "not_applicable"))

    def test_unverified_markdown_cannot_qualify_even_with_reported_passing_checks(self):
        def rename_to(github, path):
            github.rows[0]["filename"] = path
            for tree in github.trees.values():
                tree[0]["path"] = path

        def binary(github):
            entry = github.trees[HEAD][0]
            github.blobs[entry["sha"]] = b"\xff\x00"
            entry["size"] = 2

        def copy(github):
            github.rows[0]["status"] = "added"
            github.trees[HEAD][0].update(github.trees[BASE][0])
            github.trees[BASE][0]["path"] = "original.md"
            github.trees[HEAD].append(github.trees[BASE][0].copy())

        cases = {
            "protected": lambda gh: rename_to(gh, ".GITHUB/guide.md"),
            "instruction": lambda gh: rename_to(gh, "guides/REVIEW.PROMPT.MD"),
            "nested instructions": lambda gh: rename_to(gh, "guides/AGENTS.md"),
            "mixed": lambda gh: gh.rows.append({"filename": "file.js", "status": "modified"}),
            "renamed": lambda gh: gh.rows[0].update(status="renamed"),
            "removed": lambda gh: gh.rows[0].update(status="removed"),
            "copy": copy,
            "symlink": lambda gh: gh.trees[HEAD][0].update(mode="120000"),
            "mode change": lambda gh: gh.trees[HEAD][0].update(mode="100755"),
            "binary": binary,
            "oversized patch": lambda gh: (
                gh.blobs.update({gh.trees[HEAD][0]["sha"]: b"a" * 4000}),
                gh.trees[HEAD][0].update(size=4000),
            ),
            "incomplete tree": lambda gh: setattr(gh, "truncated", True),
            "missing file": lambda gh: gh.trees[HEAD].append(
                {"path": "unlisted.txt", "type": "blob", "mode": "100644", "sha": HEAD, "size": 10}),
            "old base": lambda gh: setattr(gh, "merge_base", OLD_BASE),
        }
        for case, change in cases.items():
            with self.subTest(case=case):
                github = MockMarkdownGitHub()
                change(github)
                github.pr["changed_files"] = len(github.rows)
                collected = github.collect()
                self.assertNotEqual(collected.coverage, "verified_docs")
                self.assertTrue(all(file.excerpt is None for file in collected.files))
                result = asyncio.run(assess_snapshot(collected.to_snapshot(), LocalAgents()))
                self.assertNotEqual(result["policy_outcome"], "eligible")

    def test_both_source_jobs_verify_docs_without_running_npm(self):
        github = MockMarkdownGitHub()
        with TemporaryDirectory() as folder:
            event_path = Path(folder) / "event.json"
            event_path.write_text(json.dumps(github.event), encoding="utf-8")
            env = {
                "GITHUB_EVENT_PATH": str(event_path), "GITHUB_EVENT_NAME": "pull_request_target",
                "GITHUB_WORKFLOW_SHA": OLD_BASE, "GITHUB_WORKFLOW_REF": f"{DEMO_REPO}/{SOURCE_PATH}@refs/heads/main",
                "GITHUB_RUN_ID": "11", "GITHUB_RUN_ATTEMPT": "1", "GH_TOKEN": "test-only",
            }
            with (patch.dict(os.environ, env), patch("prototype.github_api.GitHub", return_value=github),
                  patch("prototype.github_api.local_oid", return_value=OLD_BASE),
                  patch("prototype.github_ci.verify_catalog") as catalog,
                  patch("prototype.github_ci.subprocess.run") as node,
                  patch("prototype.github_ci.write_outputs") as outputs):
                for mode in ("ci", "contract"):
                    with patch("sys.argv", ["github_ci", mode]):
                        self.assertEqual(github_ci.main(), 0)
                        outputs.assert_called_with(tested_head=f"{HEAD}:{BASE}:markdown")
                github.rows[0]["status"] = "removed"
                with patch("sys.argv", ["github_ci", "contract"]):
                    self.assertEqual(github_ci.main(), 1)
                    outputs.assert_called_with(tested_head=f"{HEAD}:{BASE}:markdown")
                catalog.assert_not_called()
                node.assert_not_called()

    def test_markdown_receipt_and_assessment_require_matching_check_type(self):
        github = MockMarkdownGitHub()
        client = Mock()
        client.repo.side_effect = lambda path, **kwargs: (
            github.repo(path) if not kwargs else {"id": 15 if kwargs["data"]["name"] == CHECK_NAMES["ci"] else 16}
        )
        outcomes = {mode: ("success", f"{HEAD}:{BASE}:markdown") for mode in CHECK_NAMES}
        receipt = publish_ci(client, github.event, run_id=11, attempt=1, workflow_sha=OLD_BASE, outcomes=outcomes)
        self.assertEqual(receipt, github.receipt)
        for call in client.repo.call_args_list[1:]:
            self.assertIn("not applicable and was not run", call.kwargs["data"]["output"]["summary"])
        with self.assertRaisesRegex(ValueError, "revision-mismatched"):
            publish_ci(client, github.event, run_id=11, attempt=1, workflow_sha=OLD_BASE,
                       outcomes={**outcomes, "contract": ("success", f"{HEAD}:{BASE}")})
        with self.assertRaisesRegex(ValueError, "check type"):
            resolve_source(github, github.trigger, receipt.model_copy(update={"check_kind": "npm"}), OLD_BASE)
        github.checks[16].update(check_metadata("contract", 11, 1, BASE))
        with self.assertRaisesRegex(ValueError, "mismatched external_id"):
            resolve_source(github, github.trigger, receipt, OLD_BASE)
        github.checks[16].update(check_metadata("contract", 11, 1, BASE, "markdown"))
        collected = github.collect().model_dump()
        collected["contract"]["check_kind"] = "npm"
        with self.assertRaisesRegex(ValidationError, "check evidence type"):
            DemoSnapshot.model_validate(collected)
        npm = MockGitHub("minor-pass").collect().model_dump()
        npm["contract"]["check_kind"] = "markdown"
        with self.assertRaisesRegex(ValidationError, "check evidence type"):
            DemoSnapshot.model_validate(npm)

    def test_verified_markdown_still_requires_passing_checks_and_low_risk(self):
        github = MockMarkdownGitHub()
        snap = github.collect().to_snapshot()
        local = LocalAgents()
        classifier = local.classify(snap)
        baseline = local.assess(snap, classifier)
        for changes, reason in [({"risk": 0.45}, "risk_above_threshold"),
                                ({"unknowns": ("Unverified instructions",)}, "assessment_uncertain"),
                                ({"contract": "no_impact_detected"}, "assessment_uncertain")]:
            with patch.object(local, "assess", return_value=replace(baseline, **changes)):
                result = asyncio.run(assess_snapshot(snap, local))
            self.assertEqual(result["policy_reason"], reason)
        with patch.object(local, "classify", return_value=classifier.model_copy(update={"category": "unknown"})):
            result = asyncio.run(assess_snapshot(snap, local))
        self.assertEqual(result["policy_reason"], "invalid_classification")
        github.receipt = github.receipt.model_copy(update={"contract": PublishedCheck(id=16, conclusion="failure")})
        github.jobs[-1]["conclusion"] = github.checks[16]["conclusion"] = "failure"
        with patch.object(local, "assess", return_value=baseline):
            result = asyncio.run(assess_snapshot(github.collect().to_snapshot(), local))
        self.assertEqual(result["policy_reason"], "contract_fail")


class IntakeTests(unittest.TestCase):
    def test_synchronize_uses_merge_base_and_applies_policy_for_each_case(self):
        for case, expected in {
            "minor-pass": ("eligible", "policy_passed"),
            "minor-contract-fail": ("blocked", "contract_fail"),
            "minor-compat-risk": ("needs human review", "assessment_uncertain"),
        }.items():
            with self.subTest(case=case):
                github = MockGitHub(case)
                collected = github.collect()
                self.assertIsNone(collected.approval)
                self.assertIsNone(collected.code_owner)
                self.assertEqual(github.read_refs, {BASE, HEAD})
                self.assertEqual((collected.dependency.before, collected.dependency.after),
                                 (load_cases()[case].before, load_cases()[case].after))
                result = asyncio.run(assess_snapshot(collected.to_snapshot(), LocalAgents()))
                self.assertEqual((result["policy_outcome"], result["policy_reason"]), expected)
                self.assertEqual(result["assessed_sha"], HEAD)

    def test_green_check_escalation_depends_on_reviewer_and_bound_release_evidence(self):
        collected = MockGitHub("minor-compat-risk").collect()
        snap = collected.to_snapshot()
        local = LocalAgents()
        classification = local.classify(snap)
        self.assertIsNotNone(collected.release_note)
        self.assertEqual((collected.ci.status, collected.contract.status), ("pass", "pass"))
        self.assertEqual(reviewer_input(snap, classification)["release_note"], collected.release_note)
        self.assertNotIn("release_note", snap.classifier_input())
        for bad_note in (None, "Unverified PR text"):
            altered = collected.model_dump()
            altered["release_note"] = bad_note
            with self.assertRaisesRegex(ValidationError, "release evidence does not match"):
                DemoSnapshot.model_validate(altered)
            self.assertNotEqual(evidence_digest(collected),
                                evidence_digest(collected.model_copy(update={"release_note": bad_note})))

        with TestClient(create_host(lambda: nullcontext(local))) as client:
            self.assertEqual(client.post("/invocations", json={"demo_snapshot": altered}).status_code, 400)
            response = client.post("/invocations", json={"demo_snapshot": collected.model_dump()})
        self.assertEqual(response.status_code, 200, response.text)
        reviewed = response.json()
        self.assertEqual((reviewed["policy_outcome"], reviewed["policy_reason"], reviewed["contract_check"]),
                         ("needs human review", "assessment_uncertain", "pass"))

        baseline = local.assess(snap, classification)
        with patch.object(local, "assess", return_value=replace(baseline, unknowns=())):
            accepted = asyncio.run(assess_snapshot(snap, local))
        self.assertEqual((accepted["policy_outcome"], accepted["policy_reason"]), ("eligible", "policy_passed"))

    def test_scripts_and_lockfile_changes_are_not_dependency_only(self):
        github = MockGitHub("minor-pass")
        for patch_doc, index in [({"scripts": {"test": "changed"}}, 0), ({"requires": False}, 1)]:
            updated = [doc.copy() for doc in github.updated]
            updated[index].update(patch_doc)
            old_package, old_lock = github.original
            with self.assertRaises(ValueError):
                changed_dependency(old_package, updated[0], old_lock, updated[1])

    def test_publication_preserves_real_failures_and_requires_the_exact_tested_revisions(self):
        gh = MockGitHub("minor-contract-fail")
        client = Mock()
        client.repo.side_effect = lambda path, **kwargs: (
            gh.repo(path) if not kwargs else {"id": 15 if kwargs["data"]["name"] == CHECK_NAMES["ci"] else 16}
        )
        outcomes = {"ci": ("success", f"{HEAD}:{BASE}"), "contract": ("failure", f"{HEAD}:{BASE}")}
        result = publish_ci(client, gh.event, run_id=11, attempt=1, workflow_sha=OLD_BASE, outcomes=outcomes)
        self.assertEqual(result, gh.receipt)
        self.assertEqual([(call.kwargs["data"]["head_sha"], call.kwargs["data"]["conclusion"])
                          for call in client.repo.call_args_list if call.args[0] == "check-runs"],
                         [(HEAD, "success"), (HEAD, "failure")])
        client.reset_mock()
        for failed in (("success", f"{PREVIOUS}:{BASE}"), ("success", f"{HEAD}:{OLD_BASE}"),
                       ("skipped", f"{HEAD}:{BASE}")):
            with self.assertRaisesRegex(ValueError, "incomplete or revision-mismatched"):
                publish_ci(client, gh.event, run_id=11, attempt=1, workflow_sha=OLD_BASE,
                           outcomes={**outcomes, "contract": failed})
        self.assertFalse(any(call.args[0] == "check-runs" for call in client.repo.call_args_list))

    def test_resolve_requires_a_current_attempt_of_the_exact_source_workflow(self):
        gh = MockGitHub("minor-contract-fail")
        context, signals = resolve_source(gh, gh.trigger, gh.receipt, OLD_BASE)
        self.assertEqual(context["pull_request"]["head"]["sha"], HEAD)
        self.assertEqual((signals["ci"].status, signals["contract"].status), ("pass", "fail"))
        for fields in ({"path": ".github/workflows/other.yml"}, {"run_attempt": 2}, {"event": "pull_request"},
                       {"repository": {"id": 999}}, {"status": "in_progress"}):
            with self.subTest(fields=fields):
                gh = MockGitHub("minor-contract-fail")
                gh.run.update(fields)
                with self.assertRaises(ValueError):
                    resolve_source(gh, gh.trigger, gh.receipt, OLD_BASE)
        gh = MockGitHub("minor-pass")
        with self.assertRaisesRegex(ValueError, "trusted main revision"):
            resolve_source(gh, gh.trigger, gh.receipt, BASE)
        gh.pr["base"] = {**gh.pr["base"], "sha": OLD_BASE}
        with self.assertRaisesRegex(ValueError, "base changed"):
            resolve_source(gh, gh.trigger, gh.receipt, OLD_BASE)

    def test_receipt_cannot_substitute_a_different_check_or_override_a_failed_job(self):
        gh = MockGitHub("minor-contract-fail")
        for fields in ({"head_sha": PREVIOUS}, {"app": {"id": -1}}, {"external_id": "forged"},
                       {"conclusion": "success"}):
            with self.subTest(fields=fields):
                after = gh.checks[16].copy()
                gh.checks[16].update(fields)
                with self.assertRaisesRegex(ValueError, "published contract"):
                    resolve_source(gh, gh.trigger, gh.receipt, OLD_BASE)
                gh.checks[16] = after
        gh.jobs.append(gh.jobs[-1])
        with self.assertRaisesRegex(ValueError, "disagrees"):
            resolve_source(gh, gh.trigger, gh.receipt, OLD_BASE)
        gh.jobs.pop()
        gh.checks[16]["id"] = 17
        with self.assertRaisesRegex(ValueError, "published contract.*mismatched id"):
            resolve_source(gh, gh.trigger, gh.receipt, OLD_BASE)

    def test_resolver_accepts_github_generated_check_details_urls(self):
        gh = MockGitHub("minor-contract-fail")
        for check in gh.checks.values():
            check["details_url"] = f"https://github.com/{DEMO_REPO}/runs/{check['id']}"
        _, signals = resolve_source(gh, gh.trigger, gh.receipt, OLD_BASE)
        self.assertEqual((signals["ci"].status, signals["contract"].status), ("pass", "fail"))

    def test_catalog_must_match_trusted_code_and_baseline(self):
        api = Mock()
        api.repo.return_value = [
            {"name": "package.json", "type": "file", "sha": HEAD},
            {"name": "test.cjs", "type": "file", "sha": BASE},
            {"name": "vendor", "type": "dir", "sha": PREVIOUS},
        ]
        with patch("prototype.github_ci.local_oid", side_effect=[BASE, HEAD, PREVIOUS]):
            verify_catalog(api, OLD_BASE)
        with patch("prototype.github_ci.local_oid", side_effect=[BASE, OLD_BASE]):
            with self.assertRaisesRegex(ValueError, "differ at package.json"):
                verify_catalog(api, OLD_BASE)

    def test_npm_commands_run_the_trusted_harness_and_emit_failed_contract_revision(self):
        github = MockGitHub("minor-contract-fail")
        case = load_cases()["minor-contract-fail"]
        harness = ROOT / Path(MANIFEST).with_name("test.cjs")
        with TemporaryDirectory() as folder:
            folder = Path(folder)
            with (patch.dict(os.environ, actions_env(folder, github, source=True)),
                  patch("prototype.github_api.GitHub", return_value=github),
                  patch("prototype.github_api.local_oid", return_value=OLD_BASE),
                  patch.object(github_ci, "verify_catalog") as catalog,
                  patch.object(github_ci.subprocess, "run") as node):
                for mode, status in (("ci", 0), ("contract", 1)):
                    node.return_value.returncode = status
                    self.assertEqual(run_command(github_ci, mode), status)
                    catalog.assert_called_with(github, BASE)
                    node.assert_called_with(["node", str(harness), mode, case.dependency, case.after], check=False)
                self.assertEqual((folder / "output").read_text(encoding="utf-8").splitlines(),
                                 [f"tested_head={HEAD}:{BASE}"] * 2)

    def test_failed_contract_is_still_given_to_the_risk_reviewer(self):
        agents = LocalAgents()
        with patch.object(agents, "assess", wraps=agents.assess) as review:
            collected = MockGitHub("minor-contract-fail").collect()
            result = asyncio.run(assess_snapshot(collected.to_snapshot(), agents))
        self.assertEqual(review.call_args.args[0].live.contract.status, "fail")
        self.assertEqual((result["policy_outcome"], result["policy_reason"]), ("blocked", "contract_fail"))

    def test_new_head_is_rejected(self):
        github = MockGitHub("minor-pass")
        github.pr["head"] = {**github.pr["head"], "sha": PREVIOUS}
        with self.assertRaisesRegex(ValueError, "head changed"):
            github.collect()

    def test_outdated_demo_branch_cannot_use_the_live_base_catalog(self):
        github = MockGitHub("minor-pass")
        github.merge_base = OLD_BASE
        collected = github.collect()
        self.assertEqual(collected.merge_base, OLD_BASE)
        self.assertIsNone(collected.dependency)
        self.assertFalse(github.read_refs)
        result = asyncio.run(assess_snapshot(collected.to_snapshot(), LocalAgents()))
        self.assertEqual(result["policy_reason"], "dependency_unverified")

    def test_pipeline_change_is_not_cleared_even_if_classifier_calls_it_docs(self):
        sample = MockGitHub("minor-pass").collect().model_dump()
        sample.update(dependency=None, coverage="unsupported", files=[{
            "path": ".github/workflows/release.yml", "status": "modified",
            "previous_path": None, "excerpt": None, "incomplete": True,
        }])
        parsed = DemoSnapshot.model_validate(sample).to_snapshot()

        class WrongCategory(LocalAgents):
            def classify(self, snapshot):
                return super().classify(snapshot).model_copy(update={"category": "docs_only"})

            def assess(self, snapshot, classification):
                raise AssertionError("A contradictory classification must not reach the reviewer")

        result = asyncio.run(assess_snapshot(parsed, WrongCategory()))
        self.assertEqual((result["policy_reason"], result["agent_error"]),
                         ("protected_path", "invalid_classification"))

    def test_host_accepts_demo_snapshot_but_cannot_simulate_it(self):
        sample = MockGitHub("minor-pass").collect().model_dump()
        with TestClient(create_host(lambda: nullcontext(LocalAgents()))) as client:
            for bad in [
                {"demo_snapshot": sample, "simulate_merge": True},
                {"demo_snapshot": {**sample, "repository": "other/repo"}},
                {"demo_snapshot": {**sample, "contract": {**sample["contract"], "sha": PREVIOUS}}},
            ]:
                self.assertEqual(client.post("/invocations", json=bad).status_code, 400)
            result = client.post("/invocations", json={"demo_snapshot": sample})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertIs(result.json()["recommendation_only"], True)
        self.assertEqual(result.json()["outcome"], "eligible")
        with self.assertRaises(ValueError):
            asyncio.run(assess_snapshot(DemoSnapshot.model_validate(sample).to_snapshot(), LocalAgents(),
                                        simulate_merge=True))


class WritebackTests(unittest.TestCase):
    def setUp(self):
        self.configure(MockGitHub("minor-pass"))

    def configure(self, github):
        self.github = github
        self.snap = github.collect()
        data = asyncio.run(assess_snapshot(self.snap.to_snapshot(), LocalAgents()))
        self.decision = Recommendation(
            assessed_sha=HEAD, assessed_base=BASE, evidence_digest=evidence_digest(self.snap),
            policy_outcome=data["policy_outcome"], policy_reason=data["policy_reason"],
            policy_version=LIVE_POLICY_VERSION, contract_check=data["contract_check"], check_kind=self.snap.check_kind,
            trace_id=data["trace_id"], agent_error=None,
        )
        self.client = Mock()
        self.client.repo.side_effect = self.github_api
        self.comments = []
        self.writes = []
        self.client.list.side_effect = lambda path, key=None: (
            (self.comments.copy(), True) if path == "issues/7/comments" else github.list(path, key)
        )
        self.client.file.side_effect = github.file
        self.state = {"headRefOid": HEAD, "baseRefOid": BASE, "mergeable": "MERGEABLE",
                      "mergeStateStatus": "CLEAN", "reviewDecision": "APPROVED"}
        self.required_contexts = {
            "pageInfo": {"hasNextPage": False},
            "nodes": [{"context": "Optional lint", "state": "FAILURE", "isRequired": False}],
        }
        self.required_checks = {
            "headRefOid": HEAD, "baseRefOid": BASE, "baseRef": {"refUpdateRule": None},
            "commits": {"nodes": [{"commit": {"oid": HEAD,
                                             "statusCheckRollup": {"contexts": self.required_contexts}}}]},
            "potentialMergeCommit": None,
        }
        self.rules = []
        def graphql(path, *, data):
            if data["query"] == github_evidence.REVIEW_THREADS:
                return github.request(path, data=data)
            state = self.required_checks if data["query"] == REQUIRED_CHECKS else self.state
            return {"data": {"repository": {"pullRequest": state}}}

        self.client.request.side_effect = graphql

    def github_api(self, path, *, method=None, data=None, query=None):
        if method is None:
            if path == "rules/branches/demo%2Fpr-intake-base":
                return self.rules
            return self.github.repo(path, query=query)
        self.writes.append((path, method, data))
        if path == "check-runs" and method == "POST":
            return next(check for check in self.github.checks.values() if check["name"] == data["name"])
        if path == "pulls/7/reviews" and method == "POST":
            review = {"id": 37, "user": BOT, "state": "APPROVED", "commit_id": data["commit_id"]}
            self.github.reviews.append(review)
            return review
        if path == "pulls/7/merge" and method == "PUT":
            self.github.pr.update(state="closed", merged=True, merge_commit_sha=PREVIOUS)
            return {"merged": True, "sha": PREVIOUS}
        if path == "issues/7/comments" and method == "POST":
            self.comments.append({"id": 25, "user": BOT, "body": data["body"]})
            return self.comments[-1]
        if path == "issues/comments/25" and method == "PATCH":
            self.comments[-1]["body"] = data["body"]
            return self.comments[-1]
        raise AssertionError((path, method))

    def approve(self):
        return approve_pr(self.client, self.github.event, self.decision, refresh=self.github.collect)

    def test_receipt_to_recommendation_and_write_commands_preserve_all_demo_cases(self):
        for case, kind, outcome, contract in [
            ("minor-pass", "npm", "eligible", "pass"),
            ("docs-only", "markdown", "eligible", "not_applicable"),
            ("minor-contract-fail", "npm", "blocked", "fail"),
            ("minor-compat-risk", "npm", "needs human review", "pass"),
        ]:
            with self.subTest(case=case), TemporaryDirectory() as folder:
                folder = Path(folder)
                github = MockMarkdownGitHub() if kind == "markdown" else MockGitHub(case)
                self.configure(github)
                agents = LocalAgents()
                with (patch("prototype.github_api.GitHub", return_value=self.client),
                      patch("prototype.github_api.local_oid", return_value=OLD_BASE),
                      patch.object(agents, "assess", wraps=agents.assess) as review,
                      patch.object(github_recommend, "invoke", side_effect=lambda snap: asyncio.run(
                          assess_snapshot(snap.to_snapshot(), agents))) as invoke):
                    tested_head = f"{HEAD}:{BASE}" + (":markdown" if kind == "markdown" else "")
                    with patch.dict(os.environ, {
                        **actions_env(folder, github, source=True), "CI_RESULT": "success", "CI_HEAD": tested_head,
                        "CONTRACT_RESULT": github.receipt.contract.conclusion, "CONTRACT_HEAD": tested_head,
                    }):
                        self.assertEqual(run_command(github_evidence, "publish-ci"), 0)
                    artifact = folder / "pr-demo-ci" / "receipt.json"
                    self.assertEqual(json.loads(artifact.read_text(encoding="utf-8")),
                                     github.receipt.model_dump())
                    self.assertEqual([path for path, _, _ in self.writes], ["check-runs", "check-runs"])
                    self.writes.clear()

                    def outputs():
                        return dict(line.split("=", 1) for line in
                                    (folder / "output").read_text(encoding="utf-8").splitlines())

                    with patch.dict(os.environ, {**actions_env(folder, github), "PR_DEMO_AUTO_MERGE": "false"}):
                        self.assertEqual(run_command(github_evidence, "verify-source"), 0)
                        self.assertEqual(outputs(), {"run_id": "11", "attempt": "1"})
                        self.assertEqual(run_command(github_evidence, "resolve"), 0)
                        receipt = outputs()["receipt"]
                        with patch.dict(os.environ, {"CI_RECEIPT": receipt}):
                            self.assertEqual(run_command(github_recommend), 0)
                            assessed = invoke.call_args.args[0]
                            self.assertEqual(assessed.event, "workflow_run")
                            self.assertEqual(assessed.contract.status, "fail" if contract == "fail" else "pass")
                            self.assertEqual(review.call_args.args[0].live, assessed)
                            decision = Recommendation.model_validate_json(outputs()["decision"])
                            self.assertEqual((decision.policy_outcome, decision.contract_check), (outcome, contract))
                            self.assertEqual(decision.evidence_digest, evidence_digest(assessed))
                            self.assertEqual(outputs()["merge_enabled"], "false")
                            self.assertIn(decision.trace_id, (folder / "summary").read_text(encoding="utf-8"))
                            self.assertFalse(self.writes)

                            with patch.dict(os.environ, {"PR_RECOMMENDATION": outputs()["decision"]}):
                                merge_result, waiting = "skipped", ""
                                if outcome == "eligible":
                                    self.assertEqual(run_command(github_approve), 0)
                                    self.assertEqual(self.writes, [
                                        ("pulls/7/reviews", "POST", {"event": "APPROVE", "commit_id": HEAD}),
                                    ])
                                    with patch.dict(os.environ, {"PR_REVIEW_ID": outputs()["review_id"]}):
                                        self.assert_cli_error(github_merge, "without explicit opt-in")
                                        with patch.dict(os.environ, {"PR_DEMO_AUTO_MERGE": "true"}):
                                            with patch.dict(github.checks[github.receipt.ci.id], {"head_sha": PREVIOUS}):
                                                self.assert_cli_error(github_approve, "mismatched head_sha")
                                                self.assert_cli_error(github_merge, "mismatched head_sha")
                                            self.state["mergeStateStatus"] = "BEHIND"
                                            self.assertEqual(run_command(github_merge), 0)
                                            self.assertEqual(outputs()["merged_sha"], "")
                                            waiting = outputs()["waiting"]
                                            self.assertEqual(waiting, "out_of_date")
                                            merge_result = "success"
                                    self.assertEqual(len(self.writes), 1)
                                else:
                                    self.assert_cli_error(github_approve, "requires a successful")
                                    with patch.dict(os.environ, {"PR_DEMO_AUTO_MERGE": "true", "PR_REVIEW_ID": "37"}):
                                        self.assert_cli_error(github_merge, "requires a successful")
                                    self.assertFalse(self.writes)
                                self.writes.clear()
                                with patch.dict(os.environ, {
                                    "PR_REVIEW_ID": outputs().get("review_id", ""), "PR_MERGE_RESULT": merge_result,
                                    "PR_MERGE_SHA": "", "PR_MERGE_WAITING": waiting,
                                }):
                                    self.assertEqual(run_command(github_report), 0)
                                self.assertEqual([(path, method) for path, method, _ in self.writes],
                                                 [("issues/7/comments", "POST")])

    def assert_cli_error(self, module, phrase, *args):
        stderr = StringIO()
        with redirect_stderr(stderr), self.assertRaises(SystemExit) as thrown:
            run_command(module, *args)
        self.assertEqual(thrown.exception.code, 1)
        self.assertIn(phrase, stderr.getvalue())

    def test_all_entrypoints_reject_an_untrusted_startup_before_loading_the_client(self):
        for module, args, source in [
            (github_ci, ("ci",), True), (github_ci, ("contract",), True),
            (github_evidence, ("publish-ci",), True), (github_evidence, ("verify-source",), False),
            (github_evidence, ("resolve",), False), (github_recommend, (), False),
            (github_approve, (), False), (github_merge, (), False), (github_report, (), False),
        ]:
            with self.subTest(module=module.__name__, args=args), TemporaryDirectory() as folder:
                env = actions_env(Path(folder), self.github, source=source)
                for override, checkout in [
                    ({"GITHUB_EVENT_NAME": "pull_request"}, OLD_BASE),
                    ({"GITHUB_WORKFLOW_REF": env["GITHUB_WORKFLOW_REF"].replace("heads/main", "pull/7/merge")}, OLD_BASE),
                    ({}, PREVIOUS),
                ]:
                    with (patch.dict(os.environ, {**env, **override}), patch("prototype.github_api.GitHub") as client,
                          patch("prototype.github_api.local_oid", return_value=checkout)):
                        self.assert_cli_error(module, "default-branch workflow revision", *args)
                        client.assert_not_called()

    def test_recommendation_emits_nothing_for_a_mismatched_receipt_or_post_invocation_drift(self):
        def invoke(snap):
            self.github.reviews.append({"id": 1, "user": {"login": "reviewer"}, "state": "APPROVED", "commit_id": HEAD})
            return asyncio.run(assess_snapshot(snap.to_snapshot(), LocalAgents()))

        with TemporaryDirectory() as folder:
            folder = Path(folder)
            receipt = self.github.receipt
            with (patch.dict(os.environ, actions_env(folder, self.github)),
                  patch("prototype.github_api.GitHub", return_value=self.client),
                  patch("prototype.github_api.local_oid", return_value=OLD_BASE),
                  patch.object(github_recommend, "invoke", side_effect=invoke) as foundry):
                stale = receipt.model_copy(update={"head": PREVIOUS})
                with patch.dict(os.environ, {"CI_RECEIPT": stale.model_dump_json()}):
                    self.assert_cli_error(github_recommend, "head changed")
                foundry.assert_not_called()
                with patch.dict(os.environ, {"CI_RECEIPT": receipt.model_dump_json()}):
                    self.assert_cli_error(github_recommend, "evidence changed during assessment")
                foundry.assert_called_once()
                self.assertFalse((folder / "output").exists())
                self.assertFalse((folder / "summary").exists())
                self.assertFalse(self.writes)

    @patch("prototype.github_merge.time.sleep")
    def test_docs_approval_is_revision_bound_and_does_not_imply_merge_readiness(self, _sleep):
        self.configure(MockMarkdownGitHub())
        for update in ({"check_kind": "npm", "contract_check": "pass"}, {"evidence_digest": "0" * 64}):
            with self.assertRaises(ValueError):
                approve_pr(self.client, self.github.event, self.decision.model_copy(update=update),
                           refresh=self.github.collect)
        self.assertFalse(self.writes)
        review_id = self.approve()
        self.assertEqual(self.writes, [("pulls/7/reviews", "POST", {"event": "APPROVE", "commit_id": HEAD})])
        self.assertEqual(merge_pr(self.client, self.github.event, self.decision, enabled="false",
                                  review_id=review_id, refresh=self.github.collect), (None, None))
        self.state.update(mergeStateStatus="BLOCKED", reviewDecision="REVIEW_REQUIRED")
        self.assertEqual(merge_pr(self.client, self.github.event, self.decision, enabled="true",
                                  review_id=review_id, refresh=self.github.collect), (None, "review_required"))
        self.assertEqual(len(self.writes), 1)
        report_pr(self.client, self.github.event, self.decision, review_id=review_id, merge_result="skipped",
                  merged_sha=None, run_url=f"https://github.com/{DEMO_REPO}/actions/runs/11/attempts/1")
        body = self.comments[-1]["body"]
        self.assertIn("not applicable and was not run", body)
        self.assertIn("eligible for merge; GitHub readiness was not verified", body)

    def test_approval_is_not_flagged_and_is_idempotent_on_the_exact_head(self):
        self.github.reviews.append({"id": 1, "user": BOT, "state": "APPROVED", "commit_id": PREVIOUS})
        self.assertEqual(self.approve(), 37)
        self.assertEqual(self.approve(), 37)
        self.assertEqual(self.writes, [("pulls/7/reviews", "POST", {"event": "APPROVE", "commit_id": HEAD})])
        self.github.reviews[-1]["state"] = "DISMISSED"
        with self.assertRaisesRegex(ValueError, "dismissed"):
            self.approve()
        self.assertEqual(len(self.writes), 1)

    def test_additional_required_checks_gate_approval_not_optional_checks(self):
        self.rules.append({"type": "required_status_checks", "parameters": {
            "required_status_checks": [{"context": "Integration"}],
        }})
        with self.assertRaisesRegex(ValueError, "has not reported"):
            self.approve()
        self.required_contexts["nodes"].append({"name": "Integration", "status": "IN_PROGRESS",
                                                 "conclusion": None, "isRequired": True})
        with self.assertRaisesRegex(ValueError, "not passing"):
            self.approve()
        self.assertFalse(self.writes)
        self.required_contexts["nodes"][-1].update(status="COMPLETED", conclusion="SUCCESS")
        verify_required_checks(self.client, 7, HEAD, BASE)
        self.assertEqual(self.approve(), 37)

    def test_approval_rejects_objections_self_approval_and_github_denial(self):
        self.github.reviews.append({"id": 1, "user": {"login": "reviewer"}, "state": "CHANGES_REQUESTED",
                                    "commit_id": PREVIOUS})
        snap = self.github.collect()
        with self.assertRaisesRegex(ValueError, "changes_requested"):
            approve_pr(self.client, self.github.event, self.decision.model_copy(
                update={"evidence_digest": evidence_digest(snap)}), refresh=lambda: snap)
        self.github.reviews.clear()
        self.github.pr["user"] = BOT
        authored = self.github.collect()
        with self.assertRaisesRegex(ValueError, "own PR"):
            approve_pr(self.client, self.github.event, self.decision.model_copy(
                update={"evidence_digest": evidence_digest(authored)}), refresh=lambda: authored)
        self.github.pr["user"] = {"login": "manual-author"}

        def denied(path, **kwargs):
            if path.endswith("/reviews"):
                raise HTTPError(path, 403, "Forbidden", {}, None)
            return self.github_api(path, **kwargs)

        self.client.repo.side_effect = denied
        with self.assertRaisesRegex(ValueError, "Actions approval setting"):
            self.approve()
        self.assertFalse(self.writes)

    def test_merge_is_opt_in_and_git_hub_checks_the_exact_head(self):
        review_id = self.approve()
        for value in (None, "", "false", "TRUE"):
            refresh = Mock()
            self.assertEqual(merge_pr(self.client, self.github.event, self.decision,
                                      enabled=value, review_id=review_id, refresh=refresh), (None, None))
            refresh.assert_not_called()
        self.assertEqual(len(self.writes), 1)

        merged, waiting = merge_pr(self.client, self.github.event, self.decision, enabled="true",
                                   review_id=review_id, refresh=self.github.collect)
        self.assertEqual((merged, waiting), (PREVIOUS, None))
        self.assertEqual(self.writes[-1], ("pulls/7/merge", "PUT", {"sha": HEAD}))

    @patch("prototype.github_merge.time.sleep")
    def test_evaluated_git_hub_blockers_never_send_a_merge_request(self, _sleep):
        review_id = self.approve()
        for status, review, reason in [
            ("BLOCKED", "REVIEW_REQUIRED", "review_required"),
            ("BLOCKED", "APPROVED", "checks_or_rules"),
            ("BEHIND", "APPROVED", "out_of_date"),
            ("UNKNOWN", None, "readiness_unknown"),
        ]:
            with self.subTest(status=status, review=review):
                self.state.update(mergeStateStatus=status, reviewDecision=review)
                self.assertEqual(merge_pr(self.client, self.github.event, self.decision, enabled="true",
                                          review_id=review_id, refresh=self.github.collect), (None, reason))
        self.assertEqual(len(self.writes), 1)

    def test_ineligible_or_revised_evidence_never_merges(self):
        review_id = self.approve()
        for override in [
            {"policy_outcome": "blocked"}, {"policy_outcome": "needs human review"},
            {"agent_error": "invalid_assessment"}, {"policy_version": "old"},
        ]:
            with self.subTest(override=override), self.assertRaisesRegex(ValueError, "requires a successful"):
                merge_pr(self.client, self.github.event, self.decision.model_copy(update=override),
                         enabled="true", review_id=review_id, refresh=self.github.collect)
        self.github.reviews.insert(0, {"id": 1, "user": {"login": "reviewer"}, "state": "APPROVED",
                                       "commit_id": HEAD})
        with self.assertRaisesRegex(ValueError, "evidence changed"):
            merge_pr(self.client, self.github.event, self.decision, enabled="true", review_id=review_id,
                     refresh=self.github.collect)
        self.github.reviews.pop(0)
        self.github.reviews[-1]["state"] = "DISMISSED"
        with self.assertRaisesRegex(ValueError, "no longer has"):
            merge_pr(self.client, self.github.event, self.decision, enabled="true", review_id=review_id,
                     refresh=self.github.collect)
        self.github.pr["head"] = {**self.github.pr["head"], "sha": PREVIOUS}
        with self.assertRaisesRegex(ValueError, "head changed"):
            merge_pr(self.client, self.github.event, self.decision,
                     enabled="true", review_id=review_id, refresh=lambda: self.snap)
        self.assertEqual(len(self.writes), 1)

    def test_comment_upsert_ignores_user_marker_and_records_verified_merge(self):
        self.approve()
        self.writes.clear()
        url = f"https://github.com/{DEMO_REPO}/actions/runs/11/attempts/1"
        user_comment = {"id": 15, "user": {"login": "reviewer"}, "body": COMMENT_MARKER + "\nmanual comment"}
        self.comments.append(user_comment.copy())
        for _ in range(2):
            report_pr(self.client, self.github.event, self.decision,
                      run_url=url, review_id=37, merge_result="skipped", merged_sha=None)
        self.assertEqual([method for _, method, _ in self.writes], ["POST"])
        self.assertIn(f"Assessed head: `{HEAD}`", self.comments[-1]["body"])
        self.assertIn(":white_check_mark: Approved by automation", self.comments[-1]["body"])
        self.assertIn("Auto-merge is disabled", self.comments[-1]["body"])
        self.assertIn(url, self.comments[-1]["body"])

        report_pr(self.client, self.github.event, self.decision, run_url=url, review_id=37,
                  merge_result="success", merged_sha=None, waiting="review_required")
        self.assertIn("code owner or another approver", self.comments[-1]["body"])
        self.github.reviews[-1]["state"] = "DISMISSED"
        report_pr(self.client, self.github.event, self.decision, run_url=url, review_id=37,
                  merge_result="success", merged_sha=None, waiting="review_required")
        self.assertIn("Approval no longer active", self.comments[-1]["body"])
        self.github.pr.update(state="closed", merged=True, merge_commit_sha=PREVIOUS)
        report_pr(self.client, self.github.event, self.decision,
                  run_url=url, review_id=37, merge_result="success", merged_sha=PREVIOUS)
        self.assertEqual([method for _, method, _ in self.writes], ["POST", "PATCH", "PATCH", "PATCH"])
        self.assertEqual(len(self.comments), 2)
        self.assertEqual(self.comments[0], user_comment)
        self.assertIn(f"Merged into `{DEMO_BASE}` as `{PREVIOUS}`", self.comments[-1]["body"])

    def test_blocked_comment_explains_the_next_step_and_stays_bound_to_the_base(self):
        decision = self.decision.model_copy(update={
            "policy_outcome": "blocked", "policy_reason": "contract_fail", "contract_check": "fail",
        })
        url = f"https://github.com/{DEMO_REPO}/actions/runs/11/attempts/1"
        report_pr(self.client, self.github.event, decision, run_url=url, review_id=None,
                  merge_result="skipped", merged_sha=None)
        self.assertIn("Fix the failing `customerId` contract check", self.comments[-1]["body"])
        self.github.pr["base"] = {**self.github.pr["base"], "sha": OLD_BASE}
        with self.assertRaisesRegex(ValueError, "base changed"):
            report_pr(self.client, self.github.event, decision, run_url=url, review_id=None,
                      merge_result="skipped", merged_sha=None)
        self.assertEqual([method for _, method, _ in self.writes], ["POST"])

    def test_green_checks_with_review_uncertainty_cannot_write_approval_or_merge(self):
        decision = self.decision.model_copy(update={
            "policy_outcome": "needs human review", "policy_reason": "assessment_uncertain",
            "review_topic": "optional_null_compatibility",
        })
        with self.assertRaisesRegex(ValueError, "requires a successful"):
            approve_pr(self.client, self.github.event, decision, refresh=self.github.collect)
        with self.assertRaisesRegex(ValueError, "requires a successful"):
            merge_pr(self.client, self.github.event, decision, enabled="true", review_id=37,
                     refresh=self.github.collect)
        self.assertFalse(self.writes)
        report_pr(self.client, self.github.event, decision, review_id=None, merge_result="skipped", merged_sha=None,
                  run_url=f"https://github.com/{DEMO_REPO}/actions/runs/11/attempts/1")
        self.assertIn("CI and the `customerId` contract passed", self.comments[-1]["body"])
        self.assertIn("missing field from an explicit `null`", self.comments[-1]["body"])
