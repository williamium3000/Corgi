#!/usr/bin/env python3
"""Optional evaluator-side example. Run an audited copy outside the candidate environment.

Inputs are a trusted operator's fixed evaluation manifest, the operator's private
reference file, and an untrusted JSON object of predictions from a frozen run.
Only the aggregate result and identifiers already public in the plan are released.
This program executes no candidate code and has no signing key.
"""

import argparse
import hashlib
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE / "plugins/autoresearch/scripts"))
from ar_runs import evidence_gaps, validate  # noqa: E402
from ar_store import dump, require, strict_json  # noqa: E402


def checked_bytes(path):
    require(path.is_file() and not path.is_symlink(), "Expected a regular fixture")
    with path.open("rb") as handle:
        data = handle.read(16 * 1024 * 1024 + 1)
    require(len(data) <= 16 * 1024 * 1024, "Input too large")
    return data


def score(plan, labels, predictions):
    # The operator provides the independently reviewed plan, never the candidate.
    row = validate(dict(plan))
    require(
        row["status"] == "planned"
        and row.get("task") == "evaluation"
        and row["metric"] == "accuracy_pct"
        and row["direction"] == "max",
        "Invalid fixed protocol",
    )
    require(
        hashlib.sha256(labels).hexdigest() == row.pop("private_labels_sha256"),
        "Wrong fixed reference",
    )
    require(
        hashlib.sha256(predictions).hexdigest() == row["predictions_sha256"],
        "Predictions do not match approved inference output",
    )
    truth = strict_json(labels.decode("utf-8"))
    answers = strict_json(predictions.decode("utf-8"))
    require(
        isinstance(truth, dict)
        and truth
        and isinstance(answers, dict)
        and truth.keys() == answers.keys(),
        "Invalid sample set",
    )
    require(
        all(type(a) is str for group in (truth, answers) for a in group.values()),
        "String labels only",
    )
    correct = sum(answers[k] == v for k, v in truth.items())
    row.update(status="succeeded", value=100 * correct / len(truth))
    require(not evidence_gaps(row), "Provide fixed output references")
    return validate(row)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("plan", "labels", "predictions", "output"):
        parser.add_argument(key, type=Path)
    args = parser.parse_args()
    try:
        result = score(
            strict_json(checked_bytes(args.plan).decode("utf-8")),
            checked_bytes(args.labels),
            checked_bytes(args.predictions),
        )
        with args.output.open("x", encoding="utf-8", newline="\n") as out:
            out.write(dump(result) + "\n")
    except (
        ValueError,
        KeyError,
        AttributeError,
        OSError,
        TypeError,
        RecursionError,
        OverflowError,
    ):
        print(
            "Evaluation refused. Check the approved inputs and destination privately.",
            file=sys.stderr,
        )
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
