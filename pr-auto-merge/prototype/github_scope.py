import base64
import re
import sys
from difflib import unified_diff
from io import StringIO
from urllib.error import HTTPError

from .demo_dependency import LOCK, MANIFEST, changed_dependency
from .github_api import exact_sha
from .policy import ordinary_markdown
from .snapshot import DEMO_PATHS, DOCS_HEAD, ChangedFile, CheckKind


CI_MODES = ("ci", "contract")
DOCS_CHECK_SUMMARY = "Verified Markdown-only changes; the npm runtime contract is not applicable and was not run."
MAX_MARKDOWN_BYTES = 60_000
MAX_MARKDOWN_PATCH = 4_000
MAX_CHANGED_FILES = 40


def check_kind(head_ref: str) -> CheckKind:
    return "markdown" if head_ref == DOCS_HEAD else "npm"


def tested_revision(head, base, kind: CheckKind):
    return f"{head}:{base}:markdown" if kind == "markdown" else f"{head}:{base}"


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
