#!/usr/bin/env python3
"""Create a clean, fully offline two-checkout research handoff with synthetic evidence."""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
TOOL = BASE / "plugins/autoresearch/scripts/ar.py"


def snapshot(sha):
    author = {"login": "demo-collaborator"}
    date = "2026-01-01T16:00:00Z"
    common = {
        "state": "open",
        "user": author,
        "created_at": date,
        "updated_at": date,
        "labels": [{"name": "ablation"}],
    }
    return {
        "repo": "example/research-demo",
        "threads": [
            {
                "issue": dict(
                    common,
                    id=10037,
                    number=37,
                    title="Does composition help at equal tokens?",
                    body=f"Synthetic handoff. See README at {sha}, PR #41. External execution only.",
                ),
                "comments": [
                    {
                        "id": 100,
                        "user": author,
                        "body": "Seeds 11 and 12 complete. Review the logs.",
                    },
                    {
                        "id": 101,
                        "user": author,
                        "body": "Seed 13 failed due to OOM. Retry job-4 running.",
                    },
                ],
            },
            {
                "issue": dict(
                    common,
                    id=10041,
                    number=41,
                    title="Paired augmentations",
                    body="Fix token budget for #37.",
                    pull_request={},
                ),
                "pr": {"head": {"ref": "exp/compose", "sha": sha}},
                "commits": [{"sha": sha}],
                "reviews": [
                    {
                        "id": 102,
                        "user": author,
                        "body": "Check the missing third seed.",
                        "state": "COMMENTED",
                    }
                ],
                "inline": [
                    {
                        "id": 103,
                        "user": author,
                        "path": "configs/b.json",
                        "line": 1,
                        "body": "Use equal tokens for the control.",
                    }
                ],
            },
        ],
        "branches": [{"name": "exp/compose", "commit": {"sha": sha}}],
    }


def runs(sha):
    base = {
        "issue": 37,
        "task": "training",
        "pr": 41,
        "branch": "exp/compose",
        "code_sha": sha,
        "environment": "README.md",
        "config": "configs/b.json",
        "command": "illustrative-only",
        "executor": "external-team",
        "model": "hf://example/base@" + "2" * 40,
        "data": "ms://example-data/train@" + "3" * 40,
        "protocol": "4" * 40,
        "budget": "6000000 visual tokens",
        "selection": "final",
        "metric": "accuracy_pct",
        "direction": "max",
        "method": "composition-b",
        "source": "https://github.com/example/research-demo/issues/37#issuecomment-100",
    }
    outputs = {
        "checkpoint": "hf://example/exp37/model",
        "train_log": "hf://example/exp37/train",
        "eval_log": "hf://example/exp37/eval",
        "results": "hf://example/exp37/results",
    }
    records = [
        dict(
            base,
            run_id=f"i37-s{s}-a1",
            job_id=f"job-{idx}",
            seed=s,
            status="succeeded",
            value=score,
            artifacts={k: f"{v}/{s}@" + "5" * 40 for k, v in outputs.items()},
        )
        for idx, (s, score) in enumerate([(11, 73.0), (12, 75.0)], start=1)
    ]
    base["source"] = base["source"].replace("comment-100", "comment-101")
    records.extend(
        [
            dict(base, run_id="i37-s13-a1", job_id="job-3", seed=13, status="failed", reason="OOM"),
            dict(
                base,
                run_id="i37-s13-a2",
                job_id="job-4",
                seed=13,
                status="running",
                retry_of="i37-s13-a1",
            ),
        ]
    )
    return records


def build(dst, creator=TOOL, reader=TOOL):
    dst = Path(dst).resolve()
    dst.mkdir(parents=True, exist_ok=False)
    src, clone = dst / "first", dst / "fresh"
    src.mkdir()

    # A Git hook may point subprocesses at a different repository or index.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}

    def git(*args):
        return subprocess.check_output(["git", "-C", str(src), *args], env=env, text=True).strip()

    def call(tool, root, *args, data=None):
        return subprocess.check_output(
            [sys.executable, str(tool), "--root", str(root), *args],
            env=env,
            text=True,
            input=json.dumps(data) if data is not None else None,
        )

    git("init", "-q", "-b", "main")
    git("config", "user.name", "Research Demo")
    git("config", "user.email", "demo@example.invalid")
    git("config", "commit.gpgsign", "false")
    (src / "README.md").write_text(
        "# Offline example\n\nSynthetic data only. No remote jobs or assets.\n"
    )
    (src / "configs").mkdir()
    (src / "configs/b.json").write_text('{"example":true}\n')
    git("add", "README.md", "configs")
    git("commit", "-qm", "Example baseline")
    sha = git("rev-parse", "HEAD")
    call(creator, src, "init", "--mode", "continuous", "--executor", "external", "--apply")
    status = src / "research/README.md"
    status.write_text(
        status.read_text() + "\n## Demo #37\n\nExternal team owns job-4. Wait for seed 13.\n"
    )
    call(creator, src, "record", "-", data=runs(sha))
    call(creator, src, "sync", "--snapshot", "-", data=snapshot(sha))
    call(creator, src, "check", "--git")
    git("add", ".gitignore", "AGENTS.md", "CLAUDE.md", "research")
    git("commit", "-qm", "Record the external handoff and pending retry")
    git("clone", "--quiet", "--no-local", str(src), str(clone))
    call(reader, clone, "check", "--git")
    result = json.loads(call(reader, clone, "resume"))
    stats = json.loads(call(reader, clone, "compare"))["groups"][0]["methods"][0]
    assert result["active_count"] == 1 and result["active_sample"][0]["job_id"] == "job-4"
    assert (stats["n"], stats["failed"], stats["mean"]) == (2, 1, 74)
    print(f"Offline demo passed. Inspect {clone / 'research/archive/README.md'}")
    print("Two successes, one failure, one external retry in progress. No resubmission.")
    return clone


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "destination", type=Path, nargs="?", default=BASE / ".research-local" / "demo"
    )
    parser.add_argument("--creator", type=Path, default=TOOL)
    parser.add_argument("--reader", type=Path, default=TOOL)
    opts = parser.parse_args()
    if opts.destination.exists():
        raise SystemExit("Choose a fresh destination. Existing data will not be replaced.")
    build(opts.destination, opts.creator.resolve(), opts.reader.resolve())
