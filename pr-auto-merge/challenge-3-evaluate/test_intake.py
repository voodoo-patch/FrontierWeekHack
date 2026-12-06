import asyncio
import json
import unittest
from contextlib import nullcontext
from unittest.mock import patch

from starlette.testclient import TestClient

from prototype.agents import LocalAgents
from prototype.demo_case import update
from prototype.fixtures import load_cases
from prototype.github_intake import (
    CHECK_NAMES, LOCK, MANIFEST, ROOT, changed_dependency, check_signal, review_signals, snapshot,
)
from prototype.hosting import create_host
from prototype.snapshot import DEMO_BASE, DEMO_REPO, DemoSnapshot
from prototype.workflow import assess_snapshot


HEAD, BASE, OLD_BASE, PREVIOUS = (digit * 40 for digit in "1234")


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
            {"id": 5, "run_id": 11, "name": CHECK_NAMES["ci"], "conclusion": "success"},
            {"id": 6, "run_id": 11, "name": CHECK_NAMES["contract"],
             "conclusion": "success" if case == "minor-pass" else "failure"},
        ]
        self.read_refs = set()
        self.merge_base = BASE

    def file(self, path, sha):
        self.read_refs.add(sha)
        return {BASE: self.original, HEAD: self.updated}[sha][(MANIFEST, LOCK).index(path)]

    def repo(self, path):
        if path == "pulls/7":
            return self.pr
        if path == f"compare/{BASE}...{HEAD}":
            return {"merge_base_commit": {"sha": self.merge_base}, "files": [
                {"filename": path, "status": "modified", "patch": "verified demo excerpt"}
                for path in (MANIFEST, LOCK)
            ]}
        if path == f"dependency-graph/compare/{BASE}...{HEAD}":
            return []
        if path == "collaborators/reviewer/permission":
            return {"permission": "write"}
        raise AssertionError(path)

    def list(self, path):
        assert path == "pulls/7/reviews"
        return [{"id": 3, "user": {"login": "reviewer"}, "state": "APPROVED", "commit_id": HEAD}], True

    def request(self, path, **_):
        assert path == "/graphql"
        return {"data": {"repository": {"pullRequest": {
            "headRefOid": self.pr["head"]["sha"], "baseRefOid": self.pr["base"]["sha"],
            "reviewThreads": {"nodes": [], "pageInfo": {"hasNextPage": False}},
        }}}}

    def collect(self):
        with patch("prototype.github_intake.demo_owners", return_value={"reviewer"}):
            return snapshot(self, self.event, jobs=self.jobs,
                            tested_heads={name: f"{HEAD}:{BASE}" for name in CHECK_NAMES})


class IntakeTests(unittest.TestCase):
    def test_synchronize_uses_merge_base_and_applies_policy_for_each_case(self):
        for case, expected in {
            "minor-pass": ("eligible", "policy_passed"),
            "minor-contract-fail": ("blocked", "contract_fail"),
            "major-contract-fail": ("blocked", "version_out_of_scope"),
        }.items():
            with self.subTest(case=case):
                github = MockGitHub(case)
                collected = github.collect()
                self.assertEqual(github.read_refs, {BASE, HEAD})
                self.assertEqual((collected.dependency.before, collected.dependency.after),
                                 (load_cases()[case].before, load_cases()[case].after))
                result = asyncio.run(assess_snapshot(collected.to_snapshot(), LocalAgents()))
                self.assertEqual((result["policy_outcome"], result["policy_reason"]), expected)
                self.assertEqual(result["assessed_sha"], HEAD)

    def test_scripts_and_lockfile_changes_are_not_dependency_only(self):
        github = MockGitHub("minor-pass")
        for patch_doc, index in [({"scripts": {"test": "changed"}}, 0), ({"requires": False}, 1)]:
            updated = [doc.copy() for doc in github.updated]
            updated[index].update(patch_doc)
            old_package, old_lock = github.original
            with self.assertRaises(ValueError):
                changed_dependency(old_package, updated[0], old_lock, updated[1])

    def test_checks_need_exact_name_unique_run_evidence_and_tested_revisions(self):
        gh = MockGitHub("minor-pass")
        job = gh.jobs[0]
        name, tested = CHECK_NAMES["ci"], f"{HEAD}:{BASE}"
        self.assertEqual(check_signal([job], name, tested, HEAD, BASE).status, "pass")
        for jobs, bound in [
            ([job, job], tested), ([{**job, "name": name + " (node)"}], tested),
            ([job], f"{PREVIOUS}:{BASE}"), ([job], f"{HEAD}:{OLD_BASE}"),
        ]:
            self.assertIsNone(check_signal(jobs, name, bound, HEAD, BASE))

    def test_approval_is_not_inferred_from_author_or_previous_revision(self):
        rows = [{"id": 1, "user": {"login": "owner"}, "state": "APPROVED", "commit_id": PREVIOUS}]
        options = {"author": "contributor", "owners": {"owner"}, "can_approve": lambda user: user == "owner"}
        self.assertEqual(review_signals(rows, HEAD, **options), (None, None, False))
        rows[0]["commit_id"] = HEAD
        self.assertEqual(review_signals(rows, HEAD, **{**options, "author": "owner"}), (None, None, False))
        rows.append({"id": 2, "user": {"login": "owner"}, "state": "DISMISSED", "commit_id": HEAD})
        self.assertEqual(review_signals(rows, HEAD, **options), (None, None, False))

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
