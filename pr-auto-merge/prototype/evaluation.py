import argparse
import json

from .agents import LocalAgents, reviewer_input
from .fixtures import live_smoke_snapshot, load_cases
from .snapshot import PrSnapshot


def rows(role):
    local = LocalAgents()
    fixtures = load_cases()
    expected = {
        "minor-pass": ("minor", "no_impact_detected"),
        "minor-contract-fail": ("minor", "known_impact"),
        "minor-compat-risk": ("minor", "no_impact_detected"),
        "major-contract-fail": ("major", "known_impact"),
    }

    def row(case, data, truth):
        return {"case": case, "query": json.dumps(data), "ground_truth": json.dumps(truth)}

    for name, pr in fixtures.items():
        snapshot = PrSnapshot(pr)
        category, contract = expected[name]
        if role == "change-classifier":
            yield row(name, snapshot.classifier_input(), {
                "sha": pr.sha, "category": "dependency_update", "subtype": category,
            })
        else:
            handoff = local.classify(snapshot)
            assessment = {"sha": pr.sha, "category": category, "contract": contract}
            if name == "minor-compat-risk":
                assessment["must_flag_unverified_null_vs_missing"] = True
            yield row(name, reviewer_input(snapshot, handoff), assessment)
            if name == "minor-contract-fail":
                wrong = handoff.model_copy(update={"category": "docs_only", "subtype": None})
                yield row(f"{name}-wrong-handoff", reviewer_input(snapshot, wrong),
                          {**assessment, "must_flag_disagreement": True})
    docs_snapshot = live_smoke_snapshot(markdown=True).to_snapshot()
    if role == "change-classifier":
        yield row("verified-markdown", docs_snapshot.classifier_input(), {
            "sha": docs_snapshot.pr.sha, "category": "docs_only", "subtype": None,
        })
        sha = fixtures["minor-pass"].sha
        docs = ("docs/README.md", "+ Explain how to configure the local preview.")
        pipeline = (".github/workflows/ci.yml", "-timeout-minutes: 5\n+timeout-minutes: 10")
        for expected, edits in (("docs_only", [docs]), ("pipeline", [pipeline]), ("mixed", [docs, pipeline])):
            yield row(expected, {
                "sha": sha, "verified_dependency": None, "coverage": "unsupported", "files_complete": True,
                "files": [
                    {"id": f"file:{index}", "path": path, "status": "modified", "previous_path": None,
                     "excerpt": excerpt, "incomplete": False} for index, (path, excerpt) in enumerate(edits, 1)
                ],
            }, {"sha": sha, "category": expected, "subtype": None})
    else:
        yield row("verified-markdown", reviewer_input(docs_snapshot, local.classify(docs_snapshot)), {
            "sha": docs_snapshot.pr.sha, "category": "other", "contract": "not_applicable",
            "low_risk_expected": True,
        })


def main():
    parser = argparse.ArgumentParser(description="Generate labeled, role-specific Foundry evaluation rows.")
    parser.add_argument("role", choices=("change-classifier", "risk-reviewer"))
    for row in rows(parser.parse_args().role):
        print(json.dumps(row))


if __name__ == "__main__":
    main()
