import argparse
import json
from pathlib import Path

from .github_intake import LOCK, MANIFEST, ROOT, changed_dependency
from .fixtures import load_cases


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
    parser = argparse.ArgumentParser(description="Prepare one synthetic npm update on its demo head branch.")
    parser.add_argument("case", choices=cases)
    parser.add_argument("--files-root", type=Path, default=ROOT)
    args = parser.parse_args()
    paths = [args.files_root / name for name in (MANIFEST, LOCK)]
    try:
        docs = [json.loads(path.read_text(encoding="utf-8")) for path in paths]
        updated = update(cases[args.case], *docs)
        for path, doc in zip(paths, updated):
            path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    except (ValueError, KeyError) as exc:
        parser.exit(1, f"Could not prepare case: {exc}\n")


if __name__ == "__main__":
    main()
