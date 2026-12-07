import argparse
import subprocess

from .demo_dependency import ROOT
from .github_api import TrustedJob, current_pr, event_pr, exact_sha, local_oid, run_job, write_outputs
from .github_scope import CI_MODES, DOCS_CHECK_SUMMARY, changes, check_kind, tested_revision
from .snapshot import DEMO_DIR


def verify_catalog(github, base):
    entries = github.repo(f"contents/{DEMO_DIR}", query={"ref": base})
    for name, kind in (("test.cjs", "file"), ("package.json", "file"), ("vendor", "dir")):
        matches = [entry for entry in entries if entry["name"] == name and entry["type"] == kind]
        if len(matches) != 1 or matches[0]["sha"] != local_oid(f"HEAD:{DEMO_DIR}/{name}"):
            raise ValueError(f"The PR base and trusted fixture catalog differ at {name}")


def run_check(job: TrustedJob, mode: str) -> int:
    github = job.github
    expected = event_pr(job.event)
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
            ["node", str(ROOT / DEMO_DIR / "test.cjs"), mode, dep.name, dep.after], check=False,
        ).returncode
    if result not in (0, 1):
        raise ValueError(f"The demo harness did not complete normally (exit {result})")
    write_outputs(tested_head=tested_revision(exact_sha(pr["head"]["sha"]), base, kind))
    return result


def main():
    parser = argparse.ArgumentParser(description="Run a trusted synthetic GitHub demo check.")
    parser.add_argument("mode", choices=CI_MODES)
    mode = parser.parse_args().mode
    return run_job(parser, mode, lambda job: run_check(job, mode), source=True)


if __name__ == "__main__":
    raise SystemExit(main())
