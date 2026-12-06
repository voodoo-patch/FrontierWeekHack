import argparse
import base64
import json
import os
import re
import subprocess
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from .policy import ALLOWED_DEPENDENCIES, SEMVER
from .snapshot import (
    DEMO_BASE, DEMO_DIR, DEMO_HEADS, DEMO_PATHS, DEMO_REPO, ChangedFile,
    DemoSnapshot, Dependency, Signal,
)


ROOT = Path(__file__).resolve().parents[2]
MANIFEST = f"{DEMO_DIR}/package.json"
LOCK = f"{DEMO_DIR}/package-lock.json"
CHECK_NAMES = {"ci": "pilot / PR Demo CI", "contract": "pilot / PR Demo Contract"}
SHA_PATTERN = re.compile(r"[0-9a-f]{40}")
LOGIN = re.compile(r"[a-zA-Z0-9-]{1,39}")
REVIEW_THREADS = """
query($owner:String!, $repo:String!, $number:Int!) {
  repository(owner:$owner, name:$repo) {
    pullRequest(number:$number) {
      headRefOid baseRefOid
      reviewThreads(first:100) {
        nodes { isResolved }
        pageInfo { hasNextPage }
      }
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
            raise ValueError("A read-only GitHub token is required")
        self.token = token

    def request(self, path, *, query=None, data=None):
        suffix = "?" + urlencode(query) if query else ""
        request = Request("https://api.github.com" + path + suffix, headers={
            "Authorization": f"Bearer {self.token}", "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28", "Content-Type": "application/json",
        }, data=json.dumps(data).encode() if data is not None else None)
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
    if event.get("action") not in {"opened", "reopened", "synchronize"}:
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


def current_pr(github, expected):
    pr = github.repo(f"pulls/{expected['number']}")
    if (pr["state"] != "open" or pr["head"]["sha"] != expected["head"]["sha"]
            or pr["head"]["ref"] != expected["head"]["ref"]
            or pr["head"]["repo"]["full_name"] != DEMO_REPO
            or pr["base"]["ref"] != DEMO_BASE or pr["base"]["repo"]["full_name"] != DEMO_REPO):
        raise ValueError("PR head changed or is no longer an open demo PR")
    return pr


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


def changes(github, pr):
    head, base = exact_sha(pr["head"]["sha"]), exact_sha(pr["base"]["sha"])
    comparison = github.repo(f"compare/{base}...{head}")
    merge_base = exact_sha(comparison["merge_base_commit"]["sha"])
    raw_files = comparison["files"]
    complete = len(raw_files) == pr["changed_files"] and len(raw_files) <= 40
    dep, coverage = None, "incomplete"
    if complete and merge_base == base:
        coverage = "unsupported"
        if {f["filename"] for f in raw_files} == DEMO_PATHS and all(f["status"] == "modified" for f in raw_files):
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
    for row in raw_files[:40]:
        # Send excerpts only after proving the content consists of the vetted demo edit.
        patch = row.get("patch") if dep is not None else None
        files.append(ChangedFile(path=row["filename"], status=row["status"], previous_path=row.get("previous_filename"),
                                 excerpt=patch[:4000] if patch else None,
                                 incomplete=not patch or len(patch) > 4000))
    return merge_base, files, complete, dep, coverage


def check_signal(jobs, name, tested_revision, head, base):
    if tested_revision != f"{head}:{base}":
        return None
    matches = [job for job in jobs if job["name"] == name]
    if len(matches) != 1:
        return None
    job = matches[0]
    outcome = {"success": "pass", "failure": "fail"}.get(job["conclusion"], "pending")
    return Signal(id=str(job["id"]), source=f"actions:{job['run_id']}:{name}", sha=head, status=outcome)


def demo_owners():
    path = ROOT / ".github" / "CODEOWNERS"
    if not path.is_file():
        return set()
    pattern = f"/{DEMO_DIR}/"
    for line in reversed(path.read_text(encoding="utf-8").splitlines()):
        fields = line.split("#", 1)[0].split()
        if fields and fields[0] == pattern:
            return {field[1:].lower() for field in fields[1:] if field.startswith("@") and LOGIN.fullmatch(field[1:])}
    return set()


def review_signals(rows, head, *, author, owners, can_approve):
    latest = {}
    for review in sorted(rows, key=lambda row: (row.get("submitted_at") or "", row["id"])):
        user = (review.get("user") or {}).get("login", "").lower()
        if user and user != author.lower() and review["state"] in {"APPROVED", "CHANGES_REQUESTED", "DISMISSED"}:
            latest[user] = review
    changes_requested = any(row["state"] == "CHANGES_REQUESTED" for row in latest.values())
    eligible = [
        (user, row) for user, row in latest.items()
        if row["state"] == "APPROVED" and row.get("commit_id") == head
        and can_approve(user)
    ]

    def signal(row):
        return Signal(id=str(row["id"]), source="github:pull-request-review", sha=head, status="pass")

    approval = signal(eligible[0][1]) if eligible else None
    code_owner = next((signal(row) for user, row in eligible if user in owners), None)
    return approval, code_owner, changes_requested


def can_approve(github, user):
    if not LOGIN.fullmatch(user):
        return False
    try:
        result = github.repo(f"collaborators/{user}/permission")
    except HTTPError as exc:
        if exc.code not in (403, 404):
            raise
        return False
    return result.get("permission") in {"admin", "write", "maintain"}


def snapshot(github, event, *, jobs=(), tested_heads=None):
    expected = event_pr(event)
    pr = current_pr(github, expected)
    head, base = exact_sha(pr["head"]["sha"]), exact_sha(pr["base"]["sha"])
    merge_base, files, complete, dep, coverage = changes(github, pr)
    graph = compare_dependency_graph(github, merge_base, head, dep) if dep else "not_comparable"
    if graph == "conflict":
        dep, coverage = None, "incomplete"
    number = pr["number"]
    reviews, all_reviews = github.list(f"pulls/{number}/reviews")
    approval, code_owner, objections = review_signals(
        reviews, head, author=pr["user"]["login"], owners=demo_owners(),
        can_approve=lambda user: can_approve(github, user),
    )
    owner, repo = DEMO_REPO.split("/")
    graphql = github.request("/graphql", data={
        "query": REVIEW_THREADS, "variables": {"owner": owner, "repo": repo, "number": number},
    })
    if graphql.get("errors"):
        raise ValueError("GitHub review threads could not be verified")
    review_state = graphql["data"]["repository"]["pullRequest"]
    threads = review_state["reviewThreads"]
    if (review_state["headRefOid"], review_state["baseRefOid"]) != (head, base):
        raise ValueError("PR revision changed while reading review evidence")
    if current_pr(github, expected)["base"]["sha"] != base:
        raise ValueError("PR base changed while reading evidence")
    tested_heads = tested_heads or {}
    return DemoSnapshot(
        version=1, repository=DEMO_REPO, base_ref=DEMO_BASE, number=number, event=event["action"],
        head=head, base=base, merge_base=merge_base, author=pr["user"]["login"], files=files,
        files_complete=complete, dependency=dep, coverage=coverage, dependency_graph=graph,
        ci=check_signal(jobs, CHECK_NAMES["ci"], tested_heads.get("ci"), head, base),
        contract=check_signal(jobs, CHECK_NAMES["contract"], tested_heads.get("contract"), head, base),
        approval=approval, code_owner=code_owner, draft=pr["draft"], mergeable=pr["mergeable"],
        changes_requested=objections, blocking_thread=any(not t["isResolved"] for t in threads["nodes"]),
        reviews_complete=all_reviews and not threads["pageInfo"]["hasNextPage"],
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
    return data


def main():
    parser = argparse.ArgumentParser(description="Run the read-only, scoped GitHub PR demo.")
    parser.add_argument("mode", choices=("ci", "contract", "recommend"))
    args = parser.parse_args()
    try:
        event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
        github = GitHub(os.environ["GH_TOKEN"])
        expected = event_pr(event)
        trusted_base = subprocess.check_output(
            ["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True,
        ).strip()
        if current_pr(github, expected)["base"]["sha"] != exact_sha(trusted_base):
            raise ValueError("Trusted demo checkout does not match the current PR base")
        if args.mode == "recommend":
            run_id, attempt = int(os.environ["GITHUB_RUN_ID"]), int(os.environ["GITHUB_RUN_ATTEMPT"])
            jobs, complete = github.list(f"actions/runs/{run_id}/attempts/{attempt}/jobs", "jobs")
            if not complete or any(job["run_id"] != run_id for job in jobs):
                raise ValueError("Cannot verify current Actions jobs")
            snap = snapshot(github, event, jobs=jobs, tested_heads={
                "ci": os.environ.get("CI_HEAD"), "contract": os.environ.get("CONTRACT_HEAD"),
            })
            if snap.base != trusted_base:
                raise ValueError("PR base changed before assessment")
            data = invoke(snap)
            latest = snapshot(github, event, jobs=jobs, tested_heads={
                "ci": os.environ.get("CI_HEAD"), "contract": os.environ.get("CONTRACT_HEAD"),
            })
            if snap != latest:
                raise ValueError("PR evidence changed during assessment; reassess")
            with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as output:
                print("### PR recommendation (no merge)\n\n```json", file=output)
                print(json.dumps({key: data[key] for key in ("assessed_sha", "policy_outcome", "policy_reason",
                                                            "policy_version", "contract_check", "trace_id", "agent_error")}, indent=2),
                      "\n```", file=output)
            return int(data["agent_error"] is not None)
        pr = current_pr(github, expected)
        if pr["base"]["sha"] != trusted_base:
            raise ValueError("PR base changed before checks")
        _, _, _, dep, _ = changes(github, pr)
        if dep is None:
            raise ValueError("No verified synthetic dependency to test")
        latest = current_pr(github, expected)
        if latest["base"]["sha"] != pr["base"]["sha"]:
            raise ValueError("PR base changed before the demo test")
        with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
            print(f"tested_head={exact_sha(pr['head']['sha'])}:{trusted_base}", file=output)
        return subprocess.run(
            ["node", str(ROOT / DEMO_DIR / "test.cjs"), args.mode, dep.name, dep.after], check=False,
        ).returncode
    except (HTTPError, KeyError, ValueError) as exc:
        parser.exit(1, f"Demo evidence unavailable: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
