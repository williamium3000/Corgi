"""Local acceptance test. Files live in a fresh ignored directory inside the repo."""

import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "examples"))
from demo import TOOL, runs, snapshot  # noqa: E402


def run():
    local = ROOT / ".research-local"
    local.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=local) as tmp:

        def tool(*args, payload=None):
            raw = subprocess.check_output(
                [sys.executable, str(TOOL), "--root", tmp, *args],
                input=json.dumps(payload) if payload is not None else None,
                text=True,
            )
            return json.loads(raw)

        subprocess.run(["git", "init", "-q", "-b", "main", tmp], check=True)
        tool("init", "--apply")
        start = time.monotonic()
        sha = "a" * 40
        data = snapshot(sha)
        info = data["threads"][0]["issue"]
        data["threads"] = [
            {"issue": dict(info, id=i, number=i, title=f"Experiment {i}")} for i in range(1, 1633)
        ]
        data["threads"][-1]["comments"] = [
            {"id": 19, "body": "Abandoned due to sentinel-instability"}
        ]
        data["branches"] = [{"name": f"exp/{i}", "commit": {"sha": sha}} for i in range(2589)]
        example = runs(sha)[0]
        rows = [
            dict(
                example,
                seed=i,
                job_id=f"job-{i}",
                run_id=f"sample-{i:06d}",
                issue=i % 1632 + 1,
                branch=f"exp/{i % 2589}",
            )
            for i in range(10000)
        ]
        tool("record", "-", payload=rows)
        tool("sync", "--snapshot", "-", payload=data)
        built = time.monotonic()
        hits = tool("search", "sample-009999")["matches"]
        assert len(hits) == 1 and hits[0]["seed"] == 9999
        found = time.monotonic()
        assert tool("search", "--full", "sentinel-instability")["matches"][0]["number"] == 1632
        full = time.monotonic()
        assert tool("check")["ok"]
        assert tool("sync", "--offline")["updated"] == 0
        path = Path(tmp, "research/archive/index.jsonl")
        count = len(path.read_text().splitlines())
        assert count == 10000 + 2589 + 1632
        print(
            json.dumps(
                {
                    "index_entries": count,
                    "index_bytes": path.stat().st_size,
                    "build_seconds": round(built - start, 3),
                    "lookup_seconds": round(found - built, 3),
                    "full_text_seconds": round(full - found, 3),
                    "offline_rebuild_changes": 0,
                },
                indent=2,
            )
        )


if __name__ == "__main__":
    run()
