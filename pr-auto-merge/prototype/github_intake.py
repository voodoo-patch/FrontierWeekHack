import argparse
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from difflib import unified_diff
from io import StringIO
from pathlib import Path
from typing import Annotated, Literal
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from pydantic import Field

from .policy import ALLOWED_DEPENDENCIES, LIVE_POLICY_VERSION, SEMVER, check_merge_evidence, ordinary_markdown
from .snapshot import (
    DEMO_BASE, DEMO_DIR, DEMO_HEADS, DEMO_PATHS, DEMO_REPO, DOCS_HEAD, SHA, ChangedFile, CheckKind,
    DemoSnapshot, Dependency, Signal, WireModel, demo_release_note,
)


ROOT = Path(__file__).resolve().parents[2]
MANIFEST = f"{DEMO_DIR}/package.json"
LOCK = f"{DEMO_DIR}/package-lock.json"
CHECK_NAMES = {"ci": "Trusted demo CI", "contract": "Trusted demo contract"}
CI_JOB_NAMES = {"ci": "Run demo CI", "contract": "Run demo contract"}
CI_MODES = ("ci", "contract")
DOCS_CHECK_SUMMARY = "Verified Markdown-only changes; the npm runtime contract is not applicable and was not run."
MAX_MARKDOWN_BYTES = 60_000
MAX_MARKDOWN_PATCH = 4_000
MAX_CHANGED_FILES = 40
SOURCE_WORKFLOW = "pr-intake-demo.yml"
SOURCE_PATH = f".github/workflows/{SOURCE_WORKFLOW}"
DEMO_REPO_ID = 1478003248
CHECKS_APP_ID = 15368
BOT_LOGIN = "github-actions[bot]"
BOT_ID = 41898282
SHA_PATTERN = re.compile(r"[0-9a-f]{40}")
COMMENT_MARKER = "<!-- frontierweek-pr-intake:v1 -->"
REVIEW_THREADS = """
query($owner:String!, $repo:String!, $number:Int!) {
  repository(owner:$owner, name:$repo) {
    pullRequest(number:$number) {
      headRefOid baseRefOid
      reviewThreads(first:100) {
        nodes { id isResolved }
        pageInfo { hasNextPage }
      }
    }
  }
}
"""
MERGE_READINESS = """
query($owner:String!, $repo:String!, $number:Int!) {
  repository(owner:$owner, name:$repo) {
    pullRequest(number:$number) {
      headRefOid baseRefOid mergeable mergeStateStatus reviewDecision
    }
  }
}
"""
REQUIRED_CHECKS = """
query($owner:String!, $repo:String!, $number:Int!) {
  repository(owner:$owner, name:$repo) {
    pullRequest(number:$number) {
      headRefOid baseRefOid
      baseRef { refUpdateRule { requiredStatusCheckContexts } }
      commits(last:1) { nodes { commit { oid statusCheckRollup { ...RequiredContexts } } } }
      potentialMergeCommit { statusCheckRollup { ...RequiredContexts } }
    }
  }
}
fragment RequiredContexts on StatusCheckRollup {
  contexts(first:100) {
    pageInfo { hasNextPage }
    nodes {
      ... on CheckRun { name status conclusion isRequired(pullRequestNumber:$number) }
      ... on StatusContext { context state isRequired(pullRequestNumber:$number) }
    }
  }
}
"""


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


def verify_source_run(github, event):
    if (event["action"] != "completed" or event["repository"]["id"] != DEMO_REPO_ID
            or event["repository"]["full_name"] != DEMO_REPO):
        raise ValueError("Unexpected source event")
    trigger = event["workflow_run"]
    run_id, attempt = trigger["id"], trigger["run_attempt"]
    if any(type(value) is not int or value < 1 for value in (run_id, attempt)):
        raise ValueError("Invalid source run or attempt")
    workflow = github.repo(f"actions/workflows/{SOURCE_WORKFLOW}")
    run = github.repo(f"actions/runs/{run_id}")
    if (workflow["path"] != SOURCE_PATH or run["path"] != SOURCE_PATH or run["id"] != run_id
            or run["workflow_id"] != workflow["id"] or run["workflow_id"] != trigger["workflow_id"]
            or run["run_attempt"] != attempt or run["event"] != "pull_request_target"
            or run["status"] != "completed" or run["conclusion"] not in {"success", "failure"}
            or run["repository"]["id"] != DEMO_REPO_ID):
        raise ValueError("Cannot verify a completed trusted demo CI run")
    return run_id, attempt


PositiveId = Annotated[int, Field(gt=0)]


class PublishedCheck(WireModel):
    id: PositiveId
    conclusion: Literal["success", "failure"]


class CiReceipt(WireModel):
    version: Literal[1]
    run_id: PositiveId
    attempt: PositiveId
    workflow_sha: SHA
    number: PositiveId
    head_ref: Annotated[str, Field(max_length=80)]
    head: SHA
    base: SHA
    ci: PublishedCheck
    contract: PublishedCheck
    check_kind: CheckKind = "npm"

    def pr_context(self):
        repository = {"full_name": DEMO_REPO}
        return {"action": "workflow_run", "repository": repository, "pull_request": {
            "number": self.number,
            "head": {"sha": self.head, "ref": self.head_ref, "repo": repository},
            "base": {"sha": self.base, "ref": DEMO_BASE, "repo": repository},
        }}


def check_kind(head_ref: str) -> CheckKind:
    return "markdown" if head_ref == DOCS_HEAD else "npm"


def tested_revision(head, base, kind: CheckKind):
    return f"{head}:{base}:markdown" if kind == "markdown" else f"{head}:{base}"


def check_metadata(mode, run_id, attempt, base, kind: CheckKind = "npm"):
    suffix = ":markdown" if kind == "markdown" else ""
    return {
        "name": CHECK_NAMES[mode],
        "external_id": f"frontierweek:{run_id}:{attempt}:{base}:{mode}{suffix}",
    }


def publish_ci(github, event, *, run_id, attempt, workflow_sha, outcomes):
    expected = event_pr(event)
    pr = current_pr(github, expected)
    head, base = exact_sha(pr["head"]["sha"]), exact_sha(pr["base"]["sha"])
    kind = check_kind(pr["head"]["ref"])
    if base != expected["base"]["sha"]:
        raise ValueError("PR base changed before publishing the demo checks")
    if set(outcomes) != set(CI_MODES) or any(
           conclusion not in {"success", "failure"} or tested != tested_revision(head, base, kind)
           for conclusion, tested in outcomes.values()):
        raise ValueError("Cannot publish incomplete or revision-mismatched CI results")
    checks = {}
    for mode in CI_MODES:
        conclusion, _ = outcomes[mode]
        data = {
            **check_metadata(mode, run_id, attempt, base, kind), "head_sha": head,
            "details_url": f"https://github.com/{DEMO_REPO}/actions/runs/{run_id}/attempts/{attempt}",
            "status": "completed", "conclusion": conclusion,
        }
        if kind == "markdown":
            data["output"] = {"title": "Markdown-only scope", "summary": (
                DOCS_CHECK_SUMMARY if conclusion == "success" else "Markdown-only scope verification failed."
            )}
        response = github.repo("check-runs", method="POST", data=data)
        checks[mode] = PublishedCheck(id=response["id"], conclusion=conclusion)
    return CiReceipt(version=1, run_id=run_id, attempt=attempt, workflow_sha=workflow_sha,
                     number=pr["number"], head_ref=pr["head"]["ref"], head=head, base=base,
                     check_kind=kind, **checks)


def resolve_source(github, event, receipt, trusted_sha):
    run_id, attempt = verify_source_run(github, event)
    if (receipt.run_id, receipt.attempt, receipt.workflow_sha) != (run_id, attempt, trusted_sha):
        raise ValueError("The CI receipt does not match the source attempt and trusted main revision")
    context = receipt.pr_context()
    if receipt.check_kind != check_kind(receipt.head_ref):
        raise ValueError("CI receipt check type does not match the demo head")
    pr = current_pr(github, event_pr(context))
    if pr["base"]["sha"] != receipt.base:
        raise ValueError("PR base changed since the source run")
    jobs, complete = github.list(f"actions/runs/{run_id}/attempts/{attempt}/jobs", "jobs")
    if not complete or any(job["run_id"] != run_id for job in jobs):
        raise ValueError("Cannot verify trusted CI jobs")
    signals = {}
    for mode in CI_MODES:
        published = getattr(receipt, mode)
        matches = [job for job in jobs if job["name"] == CI_JOB_NAMES[mode]]
        if len(matches) != 1 or (matches[0]["status"], matches[0]["conclusion"]) != (
            "completed", published.conclusion,
        ):
            raise ValueError(f"The receipt disagrees with the trusted {mode} job")
        checks = github.repo(f"commits/{receipt.head}/check-runs", query={
            "check_name": CHECK_NAMES[mode], "app_id": CHECKS_APP_ID, "filter": "latest",
        })
        if checks["total_count"] != 1 or len(checks["check_runs"]) != 1:
            raise ValueError(f"Cannot identify the latest published {mode} check on the PR head")
        row = checks["check_runs"][0]
        expected = {
            **check_metadata(mode, run_id, attempt, receipt.base, receipt.check_kind),
            "id": published.id, "head_sha": receipt.head, "status": "completed",
            "conclusion": published.conclusion,
        }
        mismatches = [field for field, value in expected.items() if row.get(field) != value]
        if (row.get("app") or {}).get("id") != CHECKS_APP_ID:
            mismatches.append("app.id")
        if mismatches:
            raise ValueError(
                f"Cannot verify the published {mode} check on the PR head: "
                f"mismatched {', '.join(mismatches)}"
            )
        signals[mode] = Signal(id=str(published.id), source=f"actions:{run_id}:{attempt}:{mode}",
                               sha=receipt.head, status="pass" if published.conclusion == "success" else "fail",
                               check_kind=receipt.check_kind)
    return context, signals


def demo_version(manifest, lock, name, declared):
    prefix = f"file:vendor/{name}-"
    if not isinstance(declared, str) or not declared.startswith(prefix):
        raise ValueError("Expected a dependency from the trusted demo catalog")
    version = declared[len(prefix):]
    if not SEMVER.fullmatch(version):
        raise ValueError("Expected an exact demo version")
    resolved = declared.removeprefix("file:")
    packages = lock["packages"]
    if (lock["lockfileVersion"] != 3 or packages[""]["dependencies"] != manifest["dependencies"]
            or packages[f"node_modules/{name}"] != {"resolved": resolved, "link": True}
            or packages[resolved] != {"name": name, "version": version}):
        raise ValueError("Dependency resolution or lockfile provenance is inconsistent")
    return version, resolved


def changed_dependency(old_manifest, new_manifest, old_lock, new_lock):
    old_deps, new_deps = old_manifest["dependencies"], new_manifest["dependencies"]
    if (not isinstance(old_deps, dict) or not isinstance(new_deps, dict) or old_deps.keys() != new_deps.keys()
            or {k: v for k, v in old_manifest.items() if k != "dependencies"}
            != {k: v for k, v in new_manifest.items() if k != "dependencies"}):
        raise ValueError("Manifest contains non-update changes")
    changed = [name for name in old_deps if old_deps[name] != new_deps[name]]
    if len(changed) != 1 or changed[0] not in ALLOWED_DEPENDENCIES:
        raise ValueError("Expected one allowlisted dependency upgrade")
    name = changed[0]
    before, old_resolved = demo_version(old_manifest, old_lock, name, old_deps[name])
    after, new_resolved = demo_version(new_manifest, new_lock, name, new_deps[name])
    expected = json.loads(json.dumps(old_lock))
    expected["packages"][""]["dependencies"] = new_deps
    expected["packages"][f"node_modules/{name}"]["resolved"] = new_resolved
    expected["packages"].pop(old_resolved)
    expected["packages"][new_resolved] = {"name": name, "version": after}
    if new_lock != expected:
        raise ValueError("Lockfile contains unrelated or unverified resolution changes")
    return Dependency(ecosystem="npm", name=name, declared_before=old_deps[name],
                      declared_after=new_deps[name], before=before, after=after, source="demo_manifest_lockfile")


def compare_dependency_graph(github, merge_base, head, dependency):
    try:
        rows = github.repo(f"dependency-graph/compare/{merge_base}...{head}")
    except HTTPError as exc:
        if exc.code not in (403, 404):
            raise
        return "not_available"
    versions = {"removed": [], "added": []}
    for row in rows:
        if (row["name"] == dependency.name and row["ecosystem"] == "npm"
                and row["manifest"] in DEMO_PATHS and row["change_type"] in versions):
            versions[row["change_type"]].append(row["version"])
    if any(len(values) != 1 or not SEMVER.fullmatch(values[0] or "") for values in versions.values()):
        return "not_comparable"
    return "matched" if (versions["removed"][0], versions["added"][0]) == (
        dependency.before, dependency.after,
    ) else "conflict"


def revision_tree(github, sha):
    commit = github.repo(f"git/commits/{sha}")
    root = exact_sha(commit["tree"]["sha"])
    tree = github.repo(f"git/trees/{root}", query={"recursive": 1})
    if commit["sha"] != sha or tree["sha"] != root or tree.get("truncated") is not False:
        raise ValueError("Cannot verify the complete Git tree for the demo revision")
    entries = {entry["path"]: entry for entry in tree["tree"] if entry["type"] != "tree"}
    if len(entries) != sum(entry["type"] != "tree" for entry in tree["tree"]):
        raise ValueError("Git tree contains duplicate paths")
    return entries


def markdown_blob(github, entry):
    if entry["type"] != "blob" or entry["mode"] not in {"100644", "100755"}:
        raise ValueError("Markdown must be a regular file")
    sha = exact_sha(entry["sha"])
    size = entry["size"]
    if type(size) is not int or not 0 <= size <= MAX_MARKDOWN_BYTES:
        raise ValueError("Markdown file exceeds the demo text limit")
    blob = github.repo(f"git/blobs/{sha}")
    if blob["sha"] != sha or blob["size"] != size or blob["encoding"] != "base64":
        raise ValueError("Cannot verify Markdown blob metadata")
    raw = base64.b64decode("".join(blob["content"].split()), validate=True)
    if len(raw) != size or re.search(rb"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", raw):
        raise ValueError("Markdown must be complete UTF-8 text")
    return raw.decode("utf-8")


def markdown_changes(github, base, head, rows):
    paths = {row["filename"] for row in rows}
    if (not paths or len(paths) != len(rows)
            or any(not ordinary_markdown(row["filename"]) or row["status"] not in {"added", "modified"}
                   or row.get("previous_filename") is not None for row in rows)):
        raise ValueError("Expected only ordinary Markdown additions or edits")
    before, after = revision_tree(github, base), revision_tree(github, head)
    def git_objects(tree):
        return {path: (entry["type"], entry["mode"], entry["sha"]) for path, entry in tree.items()}

    old_objects, new_objects = git_objects(before), git_objects(after)
    if paths != {path for path in old_objects.keys() | new_objects.keys()
                 if old_objects.get(path) != new_objects.get(path)}:
        raise ValueError("The PR file list does not cover the exact Git tree changes")
    old_blobs = {entry["sha"] for entry in before.values() if entry["type"] == "blob"}
    files = []
    for row in sorted(rows, key=lambda item: item["filename"]):
        path, status = row["filename"], row["status"]
        old, new = before.get(path), after.get(path)
        if (not new or (old is None) != (status == "added")
                or (old and old["mode"] != new["mode"]) or (not old and new["sha"] in old_blobs)):
            raise ValueError("Markdown scope excludes copies, deletions, and mode changes")
        old_text = markdown_blob(github, old) if old else ""
        new_text = markdown_blob(github, new)
        # Compute a complete text diff from verified objects; compare API patches can be truncated.
        lines = unified_diff(StringIO(old_text, newline="\n").readlines(),
                             StringIO(new_text, newline="\n").readlines())
        patch = "".join(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n" for line in lines)
        if not patch or len(patch) > MAX_MARKDOWN_PATCH:
            raise ValueError("Markdown change is empty or exceeds the demo patch limit")
        files.append(ChangedFile(path=path, status=status, previous_path=None, excerpt=patch, incomplete=False))
    return files


def changes(github, pr):
    head, base = exact_sha(pr["head"]["sha"]), exact_sha(pr["base"]["sha"])
    comparison = github.repo(f"compare/{base}...{head}")
    merge_base = exact_sha(comparison["merge_base_commit"]["sha"])
    raw_files = comparison["files"]
    complete = len(raw_files) == pr["changed_files"] and len(raw_files) <= MAX_CHANGED_FILES
    dep, coverage = None, "incomplete"
    if complete and merge_base == base:
        coverage = "unsupported"
        if check_kind(pr["head"]["ref"]) == "markdown":
            try:
                files = markdown_changes(github, base, head, raw_files)
            except (KeyError, TypeError, ValueError) as exc:
                print(f"Markdown scope verification failed: {exc}", file=sys.stderr)
            else:
                return merge_base, files, complete, None, "verified_docs"
        elif {f["filename"] for f in raw_files} == DEMO_PATHS and all(f["status"] == "modified" for f in raw_files):
            try:
                dep = changed_dependency(github.file(MANIFEST, merge_base), github.file(MANIFEST, head),
                                         github.file(LOCK, merge_base), github.file(LOCK, head))
                coverage = "verified"
            except (KeyError, TypeError, ValueError):
                coverage = "not_dependency_only"
            except HTTPError as exc:
                if exc.code != 404:
                    raise
                coverage = "incomplete"
    files = []
    for row in raw_files[:MAX_CHANGED_FILES]:
        # Send excerpts only after proving the content consists of the vetted demo edit.
        patch = row.get("patch") if dep is not None else None
        files.append(ChangedFile(path=row["filename"], status=row["status"], previous_path=row.get("previous_filename"),
                                 excerpt=patch[:4000] if patch else None,
                                 incomplete=not patch or len(patch) > 4000))
    return merge_base, files, complete, dep, coverage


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


def snapshot(github, event, *, signals):
    expected = event_pr(event)
    pr = current_pr(github, expected)
    head, base = exact_sha(pr["head"]["sha"]), exact_sha(pr["base"]["sha"])
    if expected["base"].get("sha", base) != base:
        raise ValueError("PR base changed since the source event")
    merge_base, files, complete, dep, coverage = changes(github, pr)
    graph = compare_dependency_graph(github, merge_base, head, dep) if dep else "not_comparable"
    if graph == "conflict":
        dep, coverage = None, "incomplete"
    number = pr["number"]
    reviews, all_reviews = github.list(f"pulls/{number}/reviews")
    effective = active_reviews(reviews)
    objections = any(row["state"] == "CHANGES_REQUESTED" for row in effective.values())
    review_state = pr_graphql(github, number, REVIEW_THREADS)
    threads = review_state["reviewThreads"]
    if (review_state["headRefOid"], review_state["baseRefOid"]) != (head, base):
        raise ValueError("PR revision changed while reading review evidence")
    if current_pr(github, expected)["base"]["sha"] != base:
        raise ValueError("PR base changed while reading evidence")
    return DemoSnapshot(
        version=1, repository=DEMO_REPO, base_ref=DEMO_BASE, number=number, event=event["action"],
        head=head, base=base, merge_base=merge_base, author=pr["user"]["login"], files=files,
        files_complete=complete, dependency=dep, coverage=coverage, dependency_graph=graph,
        check_kind=check_kind(pr["head"]["ref"]),
        release_note=demo_release_note(dep.name, dep.before, dep.after) if dep else None,
        ci=signals["ci"], contract=signals["contract"],
        approval=None, code_owner=None, draft=pr["draft"], mergeable=pr["mergeable"],
        changes_requested=objections, blocking_thread=any(not t["isResolved"] for t in threads["nodes"]),
        reviews_complete=all_reviews and not threads["pageInfo"]["hasNextPage"],
        # The bot approval is checked separately; it must not invalidate this evidence after submission.
        review_digest=digest({
            "reviews": sorted((row["id"], row["state"], row.get("commit_id")) for row in effective.values()
                              if not is_actions_bot(row.get("user"))),
            "threads": sorted((t["id"], t["isResolved"]) for t in threads["nodes"]),
        }),
    )


def invoke(snapshot: DemoSnapshot):
    from azure.identity import AzureCliCredential

    from .deploy_hosted import NAME

    endpoint = os.environ.get("PROJECT_CONNECTION_STRING", "").rstrip("/")
    if not re.fullmatch(r"https://[a-z0-9-]+\.services\.ai\.azure\.com/api/projects/[a-zA-Z0-9_.-]+", endpoint):
        raise ValueError("Set PROJECT_CONNECTION_STRING to the configured demo project HTTPS endpoint")
    with AzureCliCredential() as credential:
        request = Request(f"{endpoint}/agents/{NAME}/endpoint/protocols/invocations?api-version=v1",
                          data=json.dumps({"demo_snapshot": snapshot.model_dump()}).encode(),
                          headers={"Authorization": f"Bearer {credential.get_token('https://ai.azure.com/.default').token}",
                                   "Content-Type": "application/json"})
        try:
            with urlopen(request, timeout=180) as result:
                data = json.load(result)
        except HTTPError as exc:
            if exc.code != 502:
                raise
            with exc:
                raw = exc.read(16_384)
            try:
                data = json.loads(raw)
            except ValueError:
                raise ValueError("Hosted agent returned an unstructured upstream failure") from None
    if (not isinstance(data, dict) or data["assessed_sha"] != snapshot.head
            or data.get("recommendation_only") is not True
            or data["outcome"] not in {"eligible", "blocked", "needs human review"}
            or data["outcome"] != data["policy_outcome"]
            or (data["agent_error"] and data["outcome"] == "eligible")):
        raise ValueError("Hosted response is not a recommendation for the requested revision")
    if data["policy_version"] != LIVE_POLICY_VERSION:
        raise ValueError("The hosted agent must run the current live approval policy before write-back")
    return data


DecisionCode = Annotated[str, Field(pattern=r"^[a-z0-9_-]{1,80}$")]


class Recommendation(WireModel):
    assessed_sha: SHA
    assessed_base: SHA
    evidence_digest: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    policy_outcome: Literal["eligible", "blocked", "needs human review"]
    policy_reason: DecisionCode
    policy_version: DecisionCode
    contract_check: DecisionCode
    check_kind: CheckKind = "npm"
    trace_id: Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
    agent_error: DecisionCode | None
    review_topic: Literal["optional_null_compatibility"] | None = None


def digest(data):
    payload = json.dumps(data, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


def evidence_digest(snap: DemoSnapshot):
    return digest(snap.model_dump(mode="json"))


def assessed_pr(github, event, recommendation, *, merged_sha=None):
    expected = event_pr(event)
    if (recommendation.assessed_sha, recommendation.assessed_base) != (
        expected["head"]["sha"], expected["base"]["sha"],
    ):
        raise ValueError("Recommendation does not match the source head and base")
    pr = current_pr(github, expected, merged_sha=merged_sha)
    if merged_sha is None and pr["base"]["sha"] != recommendation.assessed_base:
        raise ValueError("PR base changed since assessment")
    return pr


def verify_eligibility(github, event, recommendation, refresh):
    expected_kind = check_kind(event_pr(event)["head"]["ref"])
    if (recommendation.policy_outcome != "eligible" or recommendation.policy_reason != "policy_passed"
            or recommendation.agent_error is not None or recommendation.check_kind != expected_kind
            or recommendation.contract_check != ("not_applicable" if expected_kind == "markdown" else "pass")
            or recommendation.policy_version != LIVE_POLICY_VERSION):
        raise ValueError("GitHub automation requires a successful current-policy recommendation")
    assessed_pr(github, event, recommendation)
    latest = refresh()
    if (latest.number != event_pr(event)["number"] or latest.check_kind != expected_kind or not latest.review_digest
            or evidence_digest(latest) != recommendation.evidence_digest):
        raise ValueError("PR evidence changed since assessment; reassess before write-back")
    fresh = latest.to_snapshot()
    blocker = check_merge_evidence(fresh.pr, recommendation.assessed_sha, allowed_paths=DEMO_PATHS,
                                   scope_reason=fresh.scope_reason, evidence_gap=fresh.evidence_gap,
                                   require_reviews=False, docs_only=fresh.docs_only)
    if blocker is not None:
        raise ValueError(f"Current PR evidence failed policy: {blocker.reason}")
    return assessed_pr(github, event, recommendation)


def bot_review(github, pr, head):
    if pr["user"]["login"].lower() == BOT_LOGIN or is_actions_bot(pr["user"]):
        raise ValueError("The Actions bot cannot approve its own PR")
    reviews, complete = github.list(f"pulls/{pr['number']}/reviews")
    if not complete:
        raise ValueError("Cannot verify complete PR reviews")
    exact = [row for row in reviews if row.get("commit_id") == head and is_actions_bot(row.get("user"))]
    return active_reviews(exact).get(BOT_LOGIN)


def approval_id(review, head):
    if (review and is_actions_bot(review.get("user")) and review.get("commit_id") == head
            and review["state"] == "APPROVED" and type(review["id"]) is int and review["id"] > 0):
        return review["id"]
    return None


def verify_required_checks(github, number, head, base):
    state = pr_graphql(github, number, REQUIRED_CHECKS)
    if (state["headRefOid"], state["baseRefOid"]) != (head, base):
        raise ValueError("PR head or base changed while reading required checks")
    commits = state["commits"]["nodes"]
    if len(commits) != 1 or commits[0]["commit"]["oid"] != head or not state["baseRef"]:
        raise ValueError("Cannot verify the PR's required checks")
    rule = state["baseRef"]["refUpdateRule"]
    required_names = set(rule["requiredStatusCheckContexts"]) if rule else set()
    rules = github.repo(f"rules/branches/{quote(DEMO_BASE, safe='')}")
    for rule in rules:
        if rule["type"] == "required_status_checks":
            required_names.update(item["context"] for item in rule["parameters"]["required_status_checks"])
    passed = set()
    for commit in (commits[0]["commit"], state["potentialMergeCommit"]):
        if not commit or not commit["statusCheckRollup"]:
            continue
        contexts = commit["statusCheckRollup"]["contexts"]
        if contexts["pageInfo"]["hasNextPage"]:
            raise ValueError("Cannot verify all required check contexts")
        for node in contexts["nodes"]:
            if not node or type(node.get("isRequired")) is not bool:
                raise ValueError("Cannot verify a PR check context")
            name = node["name"] if "name" in node else node["context"]
            if not node["isRequired"] and name not in required_names:
                continue
            if "state" in node:
                success = node["state"] == "SUCCESS"
            else:
                success = node["status"] == "COMPLETED" and node["conclusion"] == "SUCCESS"
            if not success:
                raise ValueError("At least one required GitHub check is not passing")
            passed.add(name)
    if not required_names <= passed:
        raise ValueError("At least one required GitHub check has not reported a result")


def approve_pr(github, event, recommendation, *, refresh):
    pr = verify_eligibility(github, event, recommendation, refresh)
    head = recommendation.assessed_sha
    verify_required_checks(github, pr["number"], head, recommendation.assessed_base)
    existing = bot_review(github, pr, head)
    if existing:
        approved = approval_id(existing, head)
        if approved is None:
            raise ValueError("The Actions bot's review was dismissed or is not an active approval")
        return approved
    assessed_pr(github, event, recommendation)
    try:
        review = github.repo(f"pulls/{pr['number']}/reviews", method="POST", data={
            "event": "APPROVE", "commit_id": head,
        })
    except HTTPError as exc:
        if exc.code == 403:
            raise ValueError("GitHub rejected the approval (403); verify the repository Actions approval setting "
                             "and the job's pull-requests permission") from exc
        raise
    approved = approval_id(review, head)
    if approved is None:
        raise ValueError("GitHub did not confirm an approval by the Actions bot on the assessed head")
    return approved


WAITING = {
    "review_required": "GitHub still requires review (for example, a code owner or another approver).",
    "out_of_date": "GitHub requires the PR branch to be up to date.",
    "checks_or_rules": "GitHub has not cleared required checks or other merge rules.",
    "readiness_unknown": "GitHub did not confirm that the PR is ready to merge.",
}


def merge_wait_reason(github, number, recommendation):
    for attempt in range(3):
        state = pr_graphql(github, number, MERGE_READINESS)
        if (state["headRefOid"], state["baseRefOid"]) != (recommendation.assessed_sha, recommendation.assessed_base):
            raise ValueError("PR head or base changed during merge preflight")
        if state["mergeStateStatus"] == "BEHIND":
            return "out_of_date"
        if state["reviewDecision"] in {"REVIEW_REQUIRED", "CHANGES_REQUESTED"}:
            reason = "review_required"
        elif state["mergeStateStatus"] in {"BLOCKED", "UNSTABLE"}:
            reason = "checks_or_rules"
        elif (state["mergeable"], state["mergeStateStatus"], state["reviewDecision"]) == (
            "MERGEABLE", "CLEAN", "APPROVED",
        ):
            return None
        else:
            reason = "readiness_unknown"
        if attempt < 2:
            time.sleep(2)
    return reason


def merge_pr(github, event, recommendation, *, enabled, review_id, refresh):
    if enabled != "true":
        return None, None
    pr = verify_eligibility(github, event, recommendation, refresh)
    head = recommendation.assessed_sha
    if not review_id or approval_id(bot_review(github, pr, head), head) != review_id:
        raise ValueError("The assessed head no longer has the confirmed Actions bot approval")
    waiting = merge_wait_reason(github, pr["number"], recommendation)
    if waiting:
        return None, waiting
    pr = verify_eligibility(github, event, recommendation, refresh)
    if approval_id(bot_review(github, pr, head), head) != review_id:
        raise ValueError("The Actions bot approval changed during merge preflight")
    assessed_pr(github, event, recommendation)
    # GitHub atomically checks the head SHA and applies its normal merge rules.
    result = github.repo(f"pulls/{pr['number']}/merge", method="PUT", data={"sha": head})
    if result.get("merged") is not True:
        raise ValueError("GitHub did not merge the assessed revision")
    return exact_sha(result["sha"]), None


def report_pr(github, event, recommendation, *, run_url, review_id, merge_result, merged_sha, waiting=None):
    if (recommendation.check_kind != check_kind(event_pr(event)["head"]["ref"])
            or merge_result not in {"success", "failure", "skipped"}
            or (merge_result == "success" and (not review_id or bool(merged_sha) == bool(waiting)))
            or (merge_result != "success" and (merged_sha or waiting))
            or (waiting and waiting not in WAITING)
            or (review_id and recommendation.policy_outcome != "eligible")):
        raise ValueError("Cannot verify the merge job result")
    if merged_sha:
        exact_sha(merged_sha)
    pr = assessed_pr(github, event, recommendation, merged_sha=merged_sha)
    active = (not review_id or bool(merged_sha)
              or approval_id(bot_review(github, pr, recommendation.assessed_sha), recommendation.assessed_sha)
              == review_id)
    if merged_sha:
        title = ":white_check_mark: Merged"
        next_step = f"Merged into `{DEMO_BASE}` as `{merged_sha}`."
    elif not active:
        title = ":warning: Approval no longer active"
        next_step = "GitHub no longer shows the bot's approval on the assessed head. Review the PR before merging."
    elif merge_result == "failure":
        title = ":warning: Merge did not complete"
        next_step = "Auto-merge did not complete. Inspect the run and reassess before retrying."
    elif waiting:
        title = ":hourglass_flowing_sand: Approved by automation - waiting on GitHub"
        next_step = WAITING[waiting]
    elif review_id:
        title = ":white_check_mark: Approved by automation"
        next_step = ("Policy marks this PR eligible for merge; GitHub readiness was not verified. "
                     "Auto-merge is disabled, so the PR stays open."
                     if recommendation.check_kind == "markdown" else "Auto-merge is disabled. The PR stays open.")
    elif recommendation.policy_outcome == "eligible":
        title = ":warning: Approval not confirmed"
        next_step = "Inspect the approval job. No automated merge was attempted."
    else:
        title = (":no_entry: Blocked" if recommendation.policy_outcome == "blocked"
                 else ":warning: Needs human review")
        next_step = ("The Markdown scope check failed; the npm contract was not run."
                     if recommendation.policy_reason == "contract_fail" and recommendation.check_kind == "markdown"
                     else "Fix the failing `customerId` contract check before retrying."
                     if recommendation.policy_reason == "contract_fail"
                     else "A maintainer should review the evidence and resolve the stated blocker.")
        if (recommendation.review_topic == "optional_null_compatibility"
                and recommendation.policy_outcome == "needs human review"
                and recommendation.policy_reason == "assessment_uncertain"):
            next_step = ("CI and the `customerId` contract passed. The release note says the serializer now "
                         "omits `displayName` when it is explicitly `null`. Check whether downstream "
                         "consumers distinguish a missing field from an explicit `null`.")
    contract = f"`{recommendation.contract_check}`"
    if recommendation.check_kind == "markdown":
        contract = (DOCS_CHECK_SUMMARY if recommendation.contract_check == "not_applicable"
                    else f"Markdown scope check: {contract}; the npm runtime contract was not run.")
    body = (
        f"{COMMENT_MARKER}\n### PR recommendation: {title}\n\n"
        f"- Reason: `{recommendation.policy_reason}` (`{recommendation.policy_version}`)\n"
        f"- Assessed head: `{recommendation.assessed_sha}`\n"
        f"- Contract check: {contract}\n"
        f"- Evidence: [Actions run]({run_url}), trace `{recommendation.trace_id}`\n"
        f"\n**Next step:** {next_step}"
    )
    path = f"issues/{pr['number']}/comments"
    comments, complete = github.list(path)
    if not complete:
        raise ValueError("Cannot verify existing recommendation comments")
    existing = [c for c in comments if is_actions_bot(c.get("user"))
                and (c.get("body") or "").startswith(COMMENT_MARKER + "\n")]
    if len(existing) > 1:
        raise ValueError("Multiple bot recommendation comments found; resolve before retrying")
    assessed_pr(github, event, recommendation, merged_sha=merged_sha)
    if not existing:
        github.repo(path, method="POST", data={"body": body})
    elif existing[0]["body"] != body:
        github.repo(f"issues/comments/{existing[0]['id']}", method="PATCH", data={"body": body})


def write_outputs(**values):
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
        for key, value in values.items():
            print(f"{key}={value}", file=output)


def local_oid(revision):
    return exact_sha(subprocess.check_output(
        ["git", "-C", str(ROOT), "rev-parse", "--verify", revision], text=True,
    ).strip())


def verify_catalog(github, base):
    entries = github.repo(f"contents/{DEMO_DIR}", query={"ref": base})
    for name, kind in (("test.cjs", "file"), ("package.json", "file"), ("vendor", "dir")):
        matches = [entry for entry in entries if entry["name"] == name and entry["type"] == kind]
        if len(matches) != 1 or matches[0]["sha"] != local_oid(f"HEAD:{DEMO_DIR}/{name}"):
            raise ValueError(f"The PR base and trusted fixture catalog differ at {name}")


def receipt_from_file():
    path = Path(os.environ["RUNNER_TEMP"]) / "pr-demo-ci" / "receipt.json"
    with path.open("rb") as source:
        raw = source.read(4097)
    if len(raw) > 4096:
        raise ValueError("CI receipt exceeds its size limit")
    return CiReceipt.model_validate(json.loads(raw, object_pairs_hook=unique_object))


def main():
    parser = argparse.ArgumentParser(description="Run the scoped GitHub PR demo.")
    parser.add_argument("mode", choices=(*CI_MODES, "publish-ci", "verify-source", "resolve",
                                         "recommend", "approve", "merge", "report"))
    args = parser.parse_args()
    try:
        raw_event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
        ci_mode = args.mode in (*CI_MODES, "publish-ci")
        event_name = "pull_request_target" if ci_mode else "workflow_run"
        workflow = SOURCE_WORKFLOW if ci_mode else "pr-intake-approval.yml"
        workflow_sha = exact_sha(os.environ["GITHUB_WORKFLOW_SHA"])
        github = GitHub(os.environ["GH_TOKEN"])
        if (os.environ["GITHUB_EVENT_NAME"] != event_name
                or os.environ["GITHUB_WORKFLOW_REF"] != f"{DEMO_REPO}/.github/workflows/{workflow}@refs/heads/main"
                or local_oid("HEAD") != workflow_sha):
            raise ValueError("Trusted jobs must run code from their default-branch workflow revision")
        if args.mode == "verify-source":
            run_id, attempt = verify_source_run(github, raw_event)
            write_outputs(run_id=run_id, attempt=attempt)
            return 0
        if args.mode == "resolve":
            receipt = receipt_from_file()
            resolve_source(github, raw_event, receipt, workflow_sha)
            write_outputs(receipt=receipt.model_dump_json(), number=receipt.number)
            return 0
        run_id, attempt = int(os.environ["GITHUB_RUN_ID"]), int(os.environ["GITHUB_RUN_ATTEMPT"])
        if args.mode == "publish-ci":
            receipt = publish_ci(github, raw_event, run_id=run_id, attempt=attempt, workflow_sha=workflow_sha,
                                 outcomes={mode: (os.environ[f"{mode.upper()}_RESULT"],
                                                  os.environ[f"{mode.upper()}_HEAD"]) for mode in CI_MODES})
            destination = Path(os.environ["RUNNER_TEMP"]) / "pr-demo-ci"
            destination.mkdir()
            (destination / "receipt.json").write_text(receipt.model_dump_json(), encoding="utf-8")
            return 0
        if not ci_mode:
            receipt = CiReceipt.model_validate_json(os.environ["CI_RECEIPT"])
            event = receipt.pr_context()

            def refresh():
                context, signals = resolve_source(github, raw_event, receipt, workflow_sha)
                return snapshot(github, context, signals=signals)

            if args.mode != "recommend":
                decision = Recommendation.model_validate_json(os.environ["PR_RECOMMENDATION"])
                review_id = int(os.environ["PR_REVIEW_ID"]) if os.environ.get("PR_REVIEW_ID") else None
                if args.mode == "approve":
                    write_outputs(review_id=approve_pr(github, event, decision, refresh=refresh))
                elif args.mode == "merge":
                    merged, waiting = merge_pr(github, event, decision, enabled=os.environ.get("PR_DEMO_AUTO_MERGE"),
                                               review_id=review_id, refresh=refresh)
                    if not merged and not waiting:
                        raise ValueError("The merge job ran without explicit opt-in")
                    write_outputs(merged_sha=merged or "", waiting=waiting or "")
                    print(f"Merged the assessed head into {DEMO_BASE} as {merged}" if merged else WAITING[waiting])
                else:
                    if verify_source_run(github, raw_event) != (receipt.run_id, receipt.attempt):
                        raise ValueError("The CI receipt does not identify the current source attempt")
                    report_pr(github, event, decision, review_id=review_id,
                              run_url=f"https://github.com/{DEMO_REPO}/actions/runs/{run_id}/attempts/{attempt}",
                              merge_result=os.environ["PR_MERGE_RESULT"], merged_sha=os.environ["PR_MERGE_SHA"] or None,
                              waiting=os.environ["PR_MERGE_WAITING"] or None)
                return 0
            snap = refresh()
            data = invoke(snap)
            if snap != refresh():
                raise ValueError("PR evidence changed during assessment; reassess")
            summary = {key: data[key] for key in ("assessed_sha", "policy_outcome", "policy_reason",
                                                  "policy_version", "contract_check", "trace_id", "agent_error")}
            review_topic = (
                "optional_null_compatibility"
                if (snap.release_note and snap.ci and snap.ci.status == "pass" and snap.contract
                    and snap.contract.status == "pass" and summary["policy_reason"] == "assessment_uncertain")
                else None
            )
            recommendation = Recommendation(**summary, assessed_base=snap.base, evidence_digest=evidence_digest(snap),
                                            check_kind=snap.check_kind,
                                            review_topic=review_topic)
            with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as output:
                print("### PR recommendation\n\n```json", file=output)
                print(json.dumps({**summary, "check_kind": snap.check_kind}, indent=2), "\n```", file=output)
                if summary["contract_check"] == "not_applicable" and snap.check_kind == "markdown":
                    print(DOCS_CHECK_SUMMARY, file=output)
            write_outputs(decision=recommendation.model_dump_json(), policy_outcome=recommendation.policy_outcome,
                          merge_enabled=str(os.environ.get("PR_DEMO_AUTO_MERGE") == "true").lower())
            return int(recommendation.agent_error is not None)
        expected = event_pr(raw_event)
        pr = current_pr(github, expected)
        base = exact_sha(pr["base"]["sha"])
        if expected["base"]["sha"] != base:
            raise ValueError("PR base changed before testing")
        kind = check_kind(pr["head"]["ref"])
        if kind == "npm":
            verify_catalog(github, base)
        _, _, _, dep, coverage = changes(github, pr)
        latest = current_pr(github, expected)
        if latest["base"]["sha"] != pr["base"]["sha"]:
            raise ValueError("PR base changed before the demo test")
        if kind == "markdown":
            result = int(coverage != "verified_docs")
            print(DOCS_CHECK_SUMMARY if not result else "Markdown-only scope verification failed; npm not run.")
        else:
            if dep is None:
                raise ValueError("No verified synthetic dependency to test")
            result = subprocess.run(
                ["node", str(ROOT / DEMO_DIR / "test.cjs"), args.mode, dep.name, dep.after], check=False,
            ).returncode
        if result not in (0, 1):
            raise ValueError(f"The demo harness did not complete normally (exit {result})")
        write_outputs(tested_head=tested_revision(exact_sha(pr["head"]["sha"]), base, kind))
        return result
    except (OSError, KeyError, ValueError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"PR demo {args.mode} failed: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
