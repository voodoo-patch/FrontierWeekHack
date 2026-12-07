import json
from pathlib import Path

from .policy import ALLOWED_DEPENDENCIES, SEMVER
from .snapshot import DEMO_DIR, Dependency


ROOT = Path(__file__).resolve().parents[2]
MANIFEST = f"{DEMO_DIR}/package.json"
LOCK = f"{DEMO_DIR}/package-lock.json"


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
