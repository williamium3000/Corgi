"""Run facts, retry semantics, comparisons and independent receipt checks."""

import math
import re
import statistics
import subprocess
from collections import defaultdict
from pathlib import Path

from ar_store import cell, dump, require, strict_json

ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,119}")
SHA = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
ACTIVE = {"planned", "submitted", "running", "unknown"}
ENDED = {"succeeded", "failed", "cancelled"}
NEXT = {
    "planned": (ACTIVE - {"planned"}) | ENDED,
    "submitted": {"running", "unknown"} | ENDED,
    "running": {"unknown"} | ENDED,
    "unknown": {"submitted", "running"} | ENDED,
}
GROUP = ("model", "data", "protocol", "budget", "selection", "metric", "direction")
DESIGN = GROUP + ("method", "code_sha", "config", "seed", "command", "environment")
EXECUTION = (
    "model",
    "data",
    "protocol",
    "budget",
    "code_sha",
    "config",
    "seed",
    "command",
    "environment",
)
IMMUTABLE = DESIGN + ("issue", "run_id", "retry_of", "executor", "replicate_of")
TRUST_FIELDS = {"verified", "evidence", "trusted", "verification"}
# Versioned dataset/model references include their path or split before the @.
PART = r"(?!\.{1,2}(?:/|@))[A-Za-z0-9_.-]+"
REF = re.compile(rf"(?:hf|ms)://{PART}(?:/{PART})+@{SHA.pattern}")
SEED_ARG = re.compile(r"(?<!\S)--seed(?:=| +)([+-]?[0-9]+)(?=\s|$)")
# Refuse recognizable credentials instead of silently editing the recorded command.
PRIVATE_INPUT = re.compile(
    r"\b(?:hf_[a-zA-Z0-9]{26,}|gh[pousr]_[a-zA-Z0-9]{20,}|github_pat_[a-zA-Z0-9_]{20,}|sk-[a-zA-Z0-9_-]{24,})"
    r"|(?i:\bbearer\s+[a-z0-9._-]{10,}|[?&](?:token|signature|x-amz-signature|x-goog-signature|access_token)=[a-z0-9%._-]+)"
)


def normalized_command(r):
    # Only plain integer arguments are understood. Never evaluate a shell expression.
    return SEED_ARG.sub("--seed <seed>", r["command"])


def validate(r):
    require(isinstance(r, dict), "Expected one JSON object per run")
    require(
        not PRIVATE_INPUT.search(dump(r, compact=True)),
        "Possible credential or signed URL in record. Use an immutable reference and credentials outside Git.",
    )
    rid = r.get("run_id")
    require(isinstance(rid, str) and ID.fullmatch(rid), "Invalid run_id")
    require(not TRUST_FIELDS.intersection(r), f"{rid}: trust must come from an independent receipt")
    for field in ("executor", "status", "source", *DESIGN):
        if field == "seed":
            continue
        v = r.get(field)
        require(
            isinstance(v, str) and v and v == v.strip() and v.isprintable(),
            f"{rid}: missing or invalid {field}",
        )
    for k in ("issue", "pr"):
        if k == "issue" or k in r:
            require(type(r[k]) is int and r[k] > 0, f"{rid}: invalid {k}")
    require(type(r.get("seed")) is int, f"{rid}: missing seed")
    path = Path(r["config"])
    require(
        path.name
        and not path.is_absolute()
        and ".." not in path.parts
        and not r["config"].endswith("/"),
        f"{rid}: use a repository-relative config file",
    )
    require(
        all(int(value) == r["seed"] for value in SEED_ARG.findall(r["command"])),
        f"{rid}: explicit --seed differs from the recorded seed",
    )
    require(SHA.fullmatch(r["code_sha"]), f"{rid}: code_sha must be a full Git SHA")
    require(SHA.fullmatch(r["protocol"]), f"{rid}: pin the evaluation protocol commit or digest")
    for k in ("model", "data"):
        require(
            REF.fullmatch(r[k]),
            f"{rid}: pin {k} as hf://org/name@revision or ms://org/name@revision",
        )
    require(r["direction"] in ("min", "max"), f"{rid}: invalid direction")
    require(r.get("task", "training") in ("training", "evaluation"), f"{rid}: invalid task")
    require(r["status"] in ACTIVE | ENDED, f"{rid}: invalid status")
    for k in ("retry_of", "replicate_of", "job_id", "branch", "summary"):
        if k in r:
            require(
                isinstance(r[k], str) and r[k] and r[k] == r[k].strip() and r[k].isprintable(),
                f"{rid}: invalid {k}",
            )
    require(not ("retry_of" in r and "replicate_of" in r), f"{rid}: conflicting ancestry")
    if r["status"] in ("submitted", "running"):
        require(r.get("job_id"), f"{rid}: use unknown for unconfirmed submissions")
    if r["status"] in {"failed", "cancelled"}:
        require(isinstance(r.get("reason"), str) and r["reason"].strip(), f"{rid}: record a reason")
    if r["status"] == "succeeded":
        require(
            type(r.get("value")) in (int, float) and math.isfinite(r["value"]),
            f"{rid}: missing finite result",
        )
    else:
        require("value" not in r, f"{rid}: only successful runs enter comparisons")
    require(isinstance(r.get("artifacts", {}), dict), f"{rid}: expected artifact mapping")
    for kind, ref in r.get("artifacts", {}).items():
        require(isinstance(ref, str) and REF.fullmatch(ref), f"{rid}: unpinned artifact {kind}")
    return r


def fingerprint(r, fields):
    return (
        r.get("task", "training"),
        *(normalized_command(r) if k == "command" else r[k] for k in fields),
    )


def validate_set(runs):
    seen, live, jobs, groups = {}, {}, {}, defaultdict(list)
    folded = set()
    for r in runs:
        rid = validate(r)["run_id"]
        require(
            "private_labels_sha256" not in r, f"{rid}: keep the private plan with the evaluator"
        )
        require(rid.casefold() not in folded, f"Duplicate run_id: {rid}")
        folded.add(rid.casefold())
        seen[rid] = r
        if r.get("job_id"):
            job = (r["executor"], r["job_id"])
            require(job not in jobs, f"{rid}: duplicate executor/job pair with {jobs.get(job)}")
            jobs[job] = rid
        groups[fingerprint(r, DESIGN)].append(r)
        if r["status"] in ACTIVE:
            key = fingerprint(r, EXECUTION)
            require(key not in live, f"{rid}: attempt already active: {live.get(key)}")
            live[key] = rid
    for group in groups.values():
        roots = [r for r in group if not r.get("retry_of") and not r.get("replicate_of")]
        require(
            len(roots) == 1, f"{group[0]['run_id']}: duplicate design or missing original attempt"
        )
        for r in group:
            node, ancestors = r, set()
            while "retry_of" in node or "replicate_of" in node:
                key = "retry_of" if "retry_of" in node else "replicate_of"
                parent = seen.get(node[key])
                require(
                    parent and fingerprint(parent, DESIGN) == fingerprint(node, DESIGN),
                    f"{r['run_id']}: missing or incompatible {key}",
                )
                require(parent["run_id"] not in ancestors, "Cyclic run ancestry")
                ancestors.add(parent["run_id"])
                expected = {"failed", "cancelled"} if key == "retry_of" else {"succeeded"}
                require(parent["status"] in expected, f"{r['run_id']}: invalid parent state")
                node = parent
    return seen


def read_runs(project):
    rows = []
    for path in project.files("research/runs", ".json"):
        row = validate(project.load(path))
        require(row["run_id"] == Path(path).stem, f"{path}: ID mismatch")
        rows.append(row)
    validate_set(rows)
    return rows


def ingest(project, incoming, advance, complete=False):
    rows = {r["run_id"]: r for r in read_runs(project)}
    files = {}
    require(isinstance(incoming, list) and incoming, "No records")
    for r in incoming:
        rid = validate(r)["run_id"]
        old = rows.get(rid)
        if old and dump(old) == dump(r):
            continue
        require(
            f"research/runs/{rid}.json" not in files,
            f"{rid}: multiple changes in one batch. Record each transition separately.",
        )
        require(old or not (advance or complete), f"{rid}: cannot update an unknown run")
        if not old:
            project.expect_new(f"research/runs/{rid}.json")
        if complete:
            require(
                old["status"] == "succeeded" and evidence_gaps(old),
                f"{rid}: only missing evidence on a successful run can be completed",
            )
            require(
                not project.path(f"research/receipts/{rid}.sig").exists(),
                f"{rid}: cannot modify an attested run",
            )
            prior = old.get("artifacts", {})
            replacement = r.get("artifacts", {})
            require(
                prior.items() < replacement.items()
                and dump(dict(old, artifacts=replacement)) == dump(r),
                f"{rid}: --complete can only add missing artifact references",
            )
        elif old:
            require(
                advance and r["status"] in NEXT.get(old["status"], set()),
                f"{rid}: conflict with {old['status']}. Only use --advance for confirmed progress",
            )
            for field in IMMUTABLE + (("job_id",) if "job_id" in old else ()):
                require(old.get(field) == r.get(field), f"{rid}: changed {field}")
            require(
                old.get("task", "training") == r.get("task", "training"), f"{rid}: changed task"
            )
            require(
                old.get("artifacts", {}).items() <= r.get("artifacts", {}).items(),
                f"{rid}: previously recorded artifacts cannot be replaced",
            )
        rows[rid] = r
        files[f"research/runs/{rid}.json"] = dump(r) + "\n"
    validate_set(rows.values())
    return files, sorted(rows.values(), key=lambda item: item["run_id"])


def evidence_gaps(r):
    if r["status"] != "succeeded":
        return []
    keys = ["eval_log", "results"]
    if r.get("task", "training") == "training":
        keys.extend(["checkpoint", "train_log"])
    return [x for x in keys if not r.get("artifacts", {}).get(x)]


def verify(project, row, key):
    """OpenSSL detached signature over the exact run file. Never trust a key in the candidate tree."""
    rid = row["run_id"]
    require(
        row["status"] == "succeeded" and not evidence_gaps(row),
        f"{rid}: missing result or artifact evidence",
    )
    sig = project.path(f"research/receipts/{rid}.sig")
    if not sig.is_file():
        return "reported"
    if not key:
        return "unchecked"
    pub = Path(key).resolve()
    require(
        pub.is_file() and not pub.is_relative_to(project.root),
        "Supply an evaluator public key pinned outside the candidate repository",
    )
    # Compare and authenticate the very same bytes, even if the file is replaced concurrently.
    payload = project.path(f"research/runs/{rid}.json").read_bytes()
    require(
        dump(strict_json(payload.decode("utf-8"))) == dump(row),
        f"{rid}: record changed during verification",
    )
    proc = subprocess.run(
        [
            "openssl",
            "dgst",
            "-sha256",
            "-verify",
            str(pub),
            "-signature",
            str(sig),
        ],
        capture_output=True,
        input=payload,
        timeout=10,
    )
    require(proc.returncode == 0, f"{rid}: invalid signature or evaluator key")
    return "signature-valid"


def compare(rows, excluded_by_receipt=()):
    """One score per method/seed. Exclude ambiguous seeds instead of picking the best."""
    excluded = set(excluded_by_receipt)
    groups = defaultdict(lambda: defaultdict(list))
    for row in rows:
        # Never pool different implementations simply because the display labels match.
        cmd = normalized_command(row)
        arm = (row["method"], row["code_sha"], row["config"], row["environment"], cmd)
        groups[fingerprint(row, GROUP)][arm].append(row)
    result = []
    for key, methods in sorted(groups.items()):
        table = []
        for (method, sha, config, env, command), attempts in sorted(methods.items()):
            scores = defaultdict(list)
            gaps = []
            for row in attempts:
                if row["status"] == "succeeded":
                    scores[row["seed"]].append(row)
                    if evidence_gaps(row):
                        gaps.append(row["run_id"])
            # Count every claimed success before filtering receipts. A missing receipt
            # cannot turn two successful measurements into a unique seed.
            usable = [
                v[0]
                for v in scores.values()
                if len(v) == 1 and not evidence_gaps(v[0]) and v[0]["run_id"] not in excluded
            ]
            numbers = [r["value"] for r in usable]
            table.append(
                {
                    "method": method,
                    "code_sha": sha,
                    "config": config,
                    "environment": env,
                    "command": command,
                    "n": len(numbers),
                    "mean": statistics.mean(numbers) if numbers else None,
                    "sd": statistics.stdev(numbers) if len(numbers) > 1 else None,
                    "seeds": sorted(r["seed"] for r in usable),
                    "ambiguous_seeds": sorted(s for s, v in scores.items() if len(v) > 1),
                    "incomplete": sorted(gaps),
                    "excluded_by_receipt": sorted(
                        r["run_id"] for r in attempts if r["run_id"] in excluded
                    ),
                    "failed": sum(r["status"] == "failed" for r in attempts),
                    "cancelled": sum(r["status"] == "cancelled" for r in attempts),
                    "active": sum(r["status"] in ACTIVE for r in attempts),
                    "runs": sorted(r["run_id"] for r in attempts),
                }
            )
        result.append(
            {"conditions": dict(zip(("task", *GROUP), key, strict=True)), "methods": table}
        )
    return result


def table(groups):
    output = []
    for no, group in enumerate(groups, 1):
        c = group["conditions"]
        output.extend(
            [
                f"### Group {no} · {cell(c['metric'])} ({c['direction']})",
                "",
                *[f"- **{k}** {cell(v)}" for k, v in c.items() if k not in ("metric", "direction")],
                "",
                "| Method / implementation | Seeds | Mean | Sample SD | Failed | Cancelled | Active | Excluded |",
                "|---|---:|---:|---:|---:|---:|---:|---|",
            ]
        )
        for j, m in enumerate(group["methods"], 1):
            exclusions = [
                *sorted(set(m["incomplete"] + m["excluded_by_receipt"])),
                *(f"seed {s}" for s in m["ambiguous_seeds"]),
            ]
            values = [
                f"{j}. {m['method']} ({m['code_sha'][:10]}, {m['config']})",
                m["n"],
                m["mean"],
                m["sd"],
                m["failed"],
                m["cancelled"],
                m["active"],
                ", ".join(exclusions) or "—",
            ]
            output.append(
                "| "
                + " | ".join(
                    "—" if v is None else f"{v:.6g}" if isinstance(v, float) else cell(v)
                    for v in values
                )
                + " |"
            )
        output.append("")
        for j, m in enumerate(group["methods"], 1):
            output.append(
                f"- {j}. {cell(m['environment'])} · {cell(m['command'])} · sample run {cell(m['runs'][0])}"
            )
        output.append("")
    return "\n".join(output)
