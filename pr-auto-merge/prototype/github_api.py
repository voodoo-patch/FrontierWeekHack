import argparse
import base64
import json
import os
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from .demo_dependency import ROOT
from .snapshot import DEMO_BASE, DEMO_HEADS, DEMO_REPO


SOURCE_WORKFLOW = "pr-intake-demo.yml"
SOURCE_PATH = f".github/workflows/{SOURCE_WORKFLOW}"
APPROVAL_WORKFLOW = "pr-intake-approval.yml"
BOT_LOGIN = "github-actions[bot]"
BOT_ID = 41898282
SHA_PATTERN = re.compile(r"[0-9a-f]{40}")


def exact_sha(value):
    if not isinstance(value, str) or not SHA_PATTERN.fullmatch(value):
        raise ValueError("Invalid Git revision")
    return value


class GitHub:
    def __init__(self, token: str):
        if not token:
            raise ValueError("A GitHub token scoped to this job is required")
        self.token = token

    def request(self, path, *, query=None, data=None, method=None):
        suffix = "?" + urlencode(query) if query else ""
        request = Request("https://api.github.com" + path + suffix, headers={
            "Authorization": f"Bearer {self.token}", "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28", "Content-Type": "application/json",
        }, data=json.dumps(data).encode() if data is not None else None, method=method)
        with urlopen(request, timeout=30) as response:
            return json.load(response)

    def repo(self, path, **kwargs):
        return self.request(f"/repos/{DEMO_REPO}/{path}", **kwargs)

    def list(self, path, key=None, *, limit=1000):
        rows = []
        for page in range(1, (limit + 99) // 100 + 1):
            batch = self.repo(path, query={"per_page": 100, "page": page})
            batch = batch[key] if key else batch
            rows.extend(batch)
            if len(batch) < 100:
                return rows, True
        return rows, False

    def file(self, path, sha):
        result = self.repo(f"contents/{quote(path)}", query={"ref": exact_sha(sha)})
        if result.get("encoding") != "base64" or not 0 <= result["size"] <= 60_000:
            raise ValueError("Unsupported demo manifest contents")
        return json.loads(base64.b64decode(result["content"]), object_pairs_hook=unique_object)


def unique_object(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("Duplicate key in manifest")
        result[key] = value
    return result


def event_pr(event):
    if event.get("action") not in {"opened", "reopened", "synchronize", "ready_for_review", "workflow_run"}:
        raise ValueError("Unsupported demo PR action")
    pr = event["pull_request"]
    number = pr["number"]
    if (event["repository"]["full_name"] != DEMO_REPO or type(number) is not int or number < 1
            or pr["head"]["repo"]["full_name"] != DEMO_REPO or pr["head"]["ref"] not in DEMO_HEADS
            or pr["base"]["repo"]["full_name"] != DEMO_REPO or pr["base"]["ref"] != DEMO_BASE):
        raise ValueError("PR is outside the configured public demo")
    exact_sha(pr["head"]["sha"])
    if event["action"] == "synchronize" and event.get("after", pr["head"]["sha"]) != pr["head"]["sha"]:
        raise ValueError("Event head is inconsistent")
    return pr


def current_pr(github, expected, *, merged_sha=None):
    pr = github.repo(f"pulls/{expected['number']}")
    matches_state = (pr["state"] == "open" if merged_sha is None else
                     pr["state"] == "closed" and pr.get("merged") is True and pr.get("merge_commit_sha") == merged_sha)
    if (not matches_state or pr["head"]["sha"] != expected["head"]["sha"]
            or pr["head"]["ref"] != expected["head"]["ref"]
            or pr["head"]["repo"]["full_name"] != DEMO_REPO
            or pr["base"]["ref"] != DEMO_BASE or pr["base"]["repo"]["full_name"] != DEMO_REPO):
        raise ValueError("PR head changed or the PR is no longer in the expected demo state")
    return pr


def active_reviews(rows):
    latest = {}
    for review in sorted(rows, key=lambda row: (row.get("submitted_at") or "", row["id"])):
        if review["state"] in {"APPROVED", "CHANGES_REQUESTED", "DISMISSED"}:
            user = (review.get("user") or {}).get("login", "").lower()
            if not user:
                raise ValueError("Cannot verify the author of a decisive PR review")
            latest[user] = review
    return latest


def is_actions_bot(user):
    return bool(user and user.get("login") == BOT_LOGIN and user.get("id") == BOT_ID)


def pr_graphql(github, number, query):
    owner, repo = DEMO_REPO.split("/")
    result = github.request("/graphql", data={
        "query": query, "variables": {"owner": owner, "repo": repo, "number": number},
    })
    if result.get("errors") or not result["data"]["repository"]["pullRequest"]:
        raise ValueError("GitHub could not verify the PR state")
    return result["data"]["repository"]["pullRequest"]


def write_outputs(**values):
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
        for key, value in values.items():
            print(f"{key}={value}", file=output)


def local_oid(revision):
    return exact_sha(subprocess.check_output(
        ["git", "-C", str(ROOT), "rev-parse", "--verify", revision], text=True,
    ).strip())


@dataclass(frozen=True)
class TrustedJob:
    github: GitHub
    event: dict
    workflow_sha: str


def trusted_job(*, source: bool) -> TrustedJob:
    event_name = "pull_request_target" if source else "workflow_run"
    workflow = SOURCE_WORKFLOW if source else APPROVAL_WORKFLOW
    workflow_sha = exact_sha(os.environ["GITHUB_WORKFLOW_SHA"])
    if (os.environ["GITHUB_EVENT_NAME"] != event_name
            or os.environ["GITHUB_WORKFLOW_REF"] != f"{DEMO_REPO}/.github/workflows/{workflow}@refs/heads/main"
            or local_oid("HEAD") != workflow_sha):
        raise ValueError("Trusted jobs must run code from their default-branch workflow revision")
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
    return TrustedJob(GitHub(os.environ["GH_TOKEN"]), event, workflow_sha)


def run_job(parser: argparse.ArgumentParser, name: str, action: Callable[[TrustedJob], int], *,
            source: bool = False) -> int:
    try:
        return action(trusted_job(source=source))
    except (OSError, KeyError, ValueError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"PR demo {name} failed: {exc}\n")


def run_command(name: str, description: str, action: Callable[[TrustedJob], int]) -> int:
    parser = argparse.ArgumentParser(description=description)
    parser.parse_args()
    return run_job(parser, name, action)


def actions_attempt():
    return int(os.environ["GITHUB_RUN_ID"]), int(os.environ["GITHUB_RUN_ATTEMPT"])
