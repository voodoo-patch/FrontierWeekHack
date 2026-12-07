import argparse
import json
from pathlib import Path

from .demo_dependency import LOCK, MANIFEST, ROOT, changed_dependency
from .fixtures import DOCS_PATH, DOCS_PROSE, load_cases


def update(case, manifest, lock):
    name = case.dependency
    old_dir = f"vendor/{name}-{case.before}"
    new_dir = f"vendor/{name}-{case.after}"
    new_manifest, new_lock = json.loads(json.dumps([manifest, lock]))
    if manifest["dependencies"][name] != f"file:{old_dir}":
        raise ValueError("Start from the isolated demo base manifest")
    new_manifest["dependencies"][name] = f"file:{new_dir}"
    packages = new_lock["packages"]
    packages[""]["dependencies"][name] = f"file:{new_dir}"
    packages[f"node_modules/{name}"]["resolved"] = new_dir
    packages[new_dir] = {**packages.pop(old_dir), "version": case.after}
    changed_dependency(manifest, new_manifest, lock, new_lock)
    return new_manifest, new_lock


def main():
    cases = load_cases()
    parser = argparse.ArgumentParser(description="Prepare one synthetic change on its demo head branch.")
    parser.add_argument("case", choices=(*cases, "docs-only"))
    parser.add_argument("--files-root", type=Path, default=ROOT)
    args = parser.parse_args()
    try:
        if args.case == "docs-only":
            path = args.files_root / DOCS_PATH
            original = path.read_bytes()
            text = original.decode("utf-8")
            if DOCS_PROSE in text:
                raise ValueError("The demo prose already exists in the base file")
            newline = b"\r\n" if b"\r\n" in original else b"\n"
            tail = newline if original.endswith(newline) else newline * 2
            path.write_bytes(original + tail + DOCS_PROSE.encode("utf-8") + newline)
            return
        paths = [args.files_root / name for name in (MANIFEST, LOCK)]
        docs = [json.loads(path.read_text(encoding="utf-8")) for path in paths]
        updated = update(cases[args.case], *docs)
        for path, doc in zip(paths, updated):
            path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    except (OSError, ValueError, KeyError) as exc:
        parser.exit(1, f"Could not prepare case: {exc}\n")


if __name__ == "__main__":
    main()
