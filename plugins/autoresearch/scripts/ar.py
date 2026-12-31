#!/usr/bin/env python3
"""AutoResearch local utilities. Never launch jobs, publish, commit or push."""

import argparse
import subprocess
import sys

from ar_archive import ARCH, export, github, index, run_entry, validate_origin
from ar_artifacts import inventory
from ar_runs import ACTIVE, ID, compare, evidence_gaps, ingest, read_runs, table, verify
from ar_store import Project, cell, dump, fenced, git, require, strict_json


def parse():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", default=".", help="Directory inside the research Git checkout")
    cmd = p.add_subparsers(dest="action", required=True)
    repair = cmd.add_parser("repair", help="Inspect an interrupted local installation batch")
    repair.add_argument(
        "--apply", action="store_true", help="Complete the prechecked pending writes"
    )
    start = cmd.add_parser("init", help="Preview missing project files and entry points")
    start.add_argument("--mode", default="guided", choices=["guided", "autonomous", "continuous"])
    start.add_argument("--executor", default="external", choices=["external", "local"])
    start.add_argument("--apply", action="store_true", help="Write after reviewing the preview")
    resume = cmd.add_parser("resume", help="Read project instructions and list unresolved attempts")
    resume.add_argument("--offset", type=int, default=0, help="Skip this many active attempts")
    wake = cmd.add_parser(
        "wake", help="Deduplicate an advisory scheduler notification in this checkout"
    )
    wake.add_argument("event_id", help="Stable ID supplied by a trusted event source")
    record = cmd.add_parser("record", help="Import run objects from JSON. Read stdin with -")
    record.add_argument("file", type=str)
    update = record.add_mutually_exclusive_group()
    update.add_argument(
        "--advance", action="store_true", help="Transition an existing active record"
    )
    update.add_argument(
        "--complete",
        action="store_true",
        help="Supply missing artifacts without editing a final score",
    )
    sync = cmd.add_parser("sync", help="Read GitHub or rebuild indexes offline")
    group = sync.add_mutually_exclusive_group(required=True)
    group.add_argument("--repo", help="owner/repository on GitHub.com")
    group.add_argument("--snapshot", help="Project-relative GitHub fixture, see examples")
    group.add_argument("--offline", action="store_true")
    scope = sync.add_mutually_exclusive_group()
    scope.add_argument(
        "--since", help="Issue activity since UTC time. Periodically reconcile with a full sync"
    )
    scope.add_argument("--issue", type=int, help="Refresh one issue or PR only with --repo")
    search = cmd.add_parser("search", help="Search local index, topics and optionally discussions")
    search.add_argument("terms", nargs="+")
    search.add_argument("--full", action="store_true", help="Include conversation bodies")
    search.add_argument("--limit", type=int, default=12)
    search.add_argument("--offset", type=int, default=0)
    stats = cmd.add_parser("compare", help="Summarize comparable groups of reported runs")
    stats.add_argument("--issue", type=int)
    stats.add_argument("--markdown", action="store_true")
    stats.add_argument(
        "--trusted-key", help="Only include receipts passing this external public key"
    )
    assets = cmd.add_parser(
        "artifacts", help="Trace HF/MS data, logs and checkpoints back to attempts"
    )
    assets.add_argument("--issue", type=int)
    assets.add_argument(
        "--checkout",
        action="append",
        default=[],
        help="Inspect a local pinned Git tree with platform://org/repo=relative-path",
    )
    draft = cmd.add_parser("handoff", help="Draft a reviewable issue update with setup and status")
    draft.add_argument("issue", type=int)
    inspect = cmd.add_parser(
        "check", help="Check records and derived views, optionally Git objects"
    )
    inspect.add_argument("--git", action="store_true")
    receipt = cmd.add_parser("verify", help="Inspect one independent evaluator receipt")
    receipt.add_argument("run_id")
    receipt.add_argument(
        "--trusted-key", help="Evaluator public PEM, independently pinned outside repo"
    )
    return p.parse_args()


def source(project, name):
    return strict_json(sys.stdin.read()) if name == "-" else project.load(name)


def changes(project, options, snapshot=None):
    require_complete_checkout(project, rebuild=options.action == "sync" and options.offline)
    if options.action == "init":
        files = project.initialize(options.mode, options.executor)
        for name, data in index(project, read_runs(project)).items():
            if not project.path(name).exists():
                files[name] = data
        if not options.apply:
            return {"preview": files, "note": "Nothing written. Review before --apply."}
        return {"changed": project.write(files)}
    project.policy()
    if options.action == "record":
        data = source(project, options.file)
        files, rows = ingest(
            project, data if isinstance(data, list) else [data], options.advance, options.complete
        )
        files.update(index(project, rows))
        changed = project.write(files)
        return {"changed": changed[:25], "changed_count": len(changed)}
    require(
        (options.issue is None and options.since is None) or options.repo, "Scope requires --repo"
    )
    files = {}
    if not options.offline:
        if options.snapshot:
            snapshot = source(project, options.snapshot)
        files = export(project, snapshot)
    files.update(index(project, read_runs(project), files))
    changed = project.write(files)
    return {
        "updated": len(changed),
        "sample": changed[:8],
        "scope": (
            "local views only"
            if options.offline
            else f"thread {options.issue}"
            if options.issue
            else "snapshot"
            if options.snapshot
            else f"issue changes since {options.since}"
            if options.since
            else "full GitHub read"
        ),
    }


HANDOFF_DOCS = ("AGENTS.md", "CLAUDE.md", "research/README.md", "research/findings.md")
VIEWS = {
    f"{ARCH}/{path}" for path in ("index.jsonl", "README.md", "issues/README.md", "prs/README.md")
}


def checkout_problems(project, *, rebuild=False):
    """A directory walk alone cannot distinguish an empty study from a partial checkout."""
    listing = git(
        project.root,
        "ls-files",
        "-t",
        "-z",
        "--cached",
        "--deleted",
        "--",
        *HANDOFF_DOCS,
        "research/runs/*.json",
        "research/receipts/*.sig",
        f"{ARCH}/*.json",
        f"{ARCH}/*.jsonl",
        f"{ARCH}/*.md",
    )
    problems = set()
    for record in listing.split("\0"):
        if not record or record[0] not in {"S", "M", "R"}:
            continue
        flag, path = record[0], record[2:]
        if flag == "S":
            problems.add(f"Not checked out: {path}. Include the research files in this checkout.")
        elif flag == "M":
            if not (rebuild and path in VIEWS):
                problems.add(
                    f"Unmerged: {path}. Resolve original records, rebuild derived views with sync --offline and review Git staging."
                )
        elif path not in VIEWS:
            problems.add(f"Missing tracked file: {path}. Inspect the deletion before rebuilding.")
    return sorted(problems)


def require_complete_checkout(project, *, rebuild=False):
    problems = checkout_problems(project, rebuild=rebuild)
    if problems:
        raise ValueError(f"Incomplete checkout ({len(problems)} files). " + " ".join(problems[:4]))


def ignored_records(project):
    ignored = git(
        project.root,
        "ls-files",
        "--others",
        "--ignored",
        "--exclude-standard",
        "-z",
        "--",
        *HANDOFF_DOCS,
        ARCH,
        "research/runs/*.json",
        "research/receipts/*.sig",
    )
    return [name for name in ignored.split("\0") if name]


def current_runs(project, rows):
    """Check the run projection, including same-ID changes introduced by a merge."""
    expected = {r["run_id"]: r for r in rows}
    try:
        with project.path(f"{ARCH}/index.jsonl").open(encoding="utf-8") as handle:
            for entry in map(strict_json, handle):
                if entry.get("kind") == "run":
                    row = expected.pop(entry["run_id"])
                    if run_entry(row) != entry:
                        return False
    except (OSError, ValueError, TypeError, AttributeError, KeyError, RecursionError):
        return False
    return not expected


def resume(project, policy, rows, offset=0):
    require(offset >= 0, "Use a nonnegative offset")
    active = [
        {
            k: row[k]
            for k in ("issue", "run_id", "job_id", "executor", "status", "source")
            if k in row
        }
        for row in rows
        if row["status"] in ACTIVE
    ]
    if policy["paused"] == "yes":
        next_step = "PAUSED. No new actions. Confirm active jobs separately."
    elif policy["executor"] == "external":
        next_step = "External execution only. Prepare, hand off or analyze. Do not launch or retry."
    else:
        next_step = "Check authorization, latest job state and budget before any local work."
    missing = [row["run_id"] for row in rows if evidence_gaps(row)]
    status = git(project.root, "status", "--short", "--", "research", "AGENTS.md", "CLAUDE.md")
    home = project.read("research/README.md")
    current = current_runs(project, rows)
    ignored = ignored_records(project)
    if not current:
        next_step = (
            "Run index out of date. Inspect changes and run sync --offline before relying on search. "
            + next_step
        )
    return {
        "policy": policy,
        "project": home[:3600],
        "project_truncated": len(home) > 3600,
        "run_index_current": current,
        "ignored_count": len(ignored),
        "ignored_sample": ignored[:10],
        "next": next_step,
        "active_count": len(active),
        "active_sample": active[offset : offset + 15],
        "next_offset": offset + 15 if offset + 15 < len(active) else None,
        "total_runs": len(rows),
        "evidence_gap_count": len(missing),
        "evidence_gaps_sample": missing[:12],
        "uncommitted_sample": status.splitlines()[:10],
        "warning": "Local snapshot only. Reconcile live issues, PRs and jobs. Unknown is not idle.",
    }


def search(project, args):
    require(0 < args.limit <= 100, "Use a limit from 1 to 100")
    require(args.offset >= 0, "Use a nonnegative offset")
    skip = args.offset
    terms = [x.casefold() for x in args.terms]
    hits = []
    # Read the committed index in a stream. Search selected source files on demand.
    path = project.path(f"{ARCH}/index.jsonl")
    require(path.is_file(), "Run sync --offline first")
    with path.open(encoding="utf-8") as f:
        for raw in f:
            info = strict_json(raw)
            text = raw
            if args.full and info["kind"] in ("issue", "pr"):
                ref = f"{ARCH}/{info['kind']}s/{int(info['number'])}.md"
                require(info["path"] == ref, "Rebuild damaged archive index")
                text += project.read(ref)
            folded = text.casefold()
            if all(t in folded for t in terms):
                if skip:
                    skip -= 1
                else:
                    if info["kind"] == "run":
                        rid = info["run_id"]
                        require(
                            ID.fullmatch(rid)
                            and run_entry(project.load(f"research/runs/{rid}.json")) == info,
                            "Stale run index. Inspect the run and rebuild with sync --offline",
                        )
                    hits.append(info)
            if len(hits) > args.limit:
                break
    if len(hits) <= args.limit:
        for line in project.read("research/findings.md", "").splitlines():
            if all(t in line.casefold() for t in terms):
                if skip:
                    skip -= 1
                else:
                    hits.append({"kind": "finding", "text": line[:500]})
            if len(hits) > args.limit:
                break
    return {
        "matches": hits[: args.limit],
        "next_offset": args.offset + args.limit if len(hits) > args.limit else None,
        "limit": args.limit,
        "source": "local snapshot, refresh after new records",
    }


def handoff(rows, policy, number):
    selected = [r for r in rows if r["issue"] == number]
    require(selected, "No records for this Issue. Start from templates/issue.md")
    out = [
        f"## Experiment update · #{number}",
        "",
        f"Executor policy **{policy['executor']}** · Mode **{policy['mode']}** · Paused **{policy['paused']}**",
        "",
        "Reconcile open job IDs with the executor. Do not retry unknown submissions.",
        "",
        "| Attempt | Owner | Job | Seed | State | Result or reason |",
        "|---|---|---|---:|---|---|",
    ]
    for r in selected:
        vals = [
            r["run_id"],
            r["executor"],
            r.get("job_id", "unconfirmed"),
            r["seed"],
            r["status"],
            r.get("value", r.get("reason", "pending")),
        ]
        out.append("| " + " | ".join(map(cell, vals)) + " |")
    out.extend(["", "### Setup and traceability", ""])
    for r in selected:
        fields = (
            "run_id",
            "code_sha",
            "pr",
            "environment",
            "config",
            "command",
            "model",
            "data",
            "protocol",
            "budget",
            "selection",
            "metric",
            "direction",
            "method",
            "task",
            "summary",
            "seed",
            "retry_of",
            "replicate_of",
            "artifacts",
            "source",
        )
        out.extend([fenced(dump({k: r[k] for k in fields if k in r})), ""])
    out.extend(
        ["### Decision", "", "Add interpretation, limits and the next owner before sharing."]
    )
    return "\n".join(out)


def wake(project, event):
    """One local notification per trusted event ID. This never authorizes work."""
    require(ID.fullmatch(event), "Invalid event ID")
    with project.lock():
        require_complete_checkout(project)
        policy = project.policy()
        path = f".research-local/wakes/{event}.json"
        if policy["paused"] == "yes":
            decision = "paused"
        elif policy["mode"] != "continuous":
            decision = "manual"
        elif project.path(path).exists():
            decision = "duplicate"
        else:
            decision = "review"
            project.write({path: dump({"event": event, "policy": policy}) + "\n"})
        return {
            "event": event,
            "decision": decision,
            "policy": policy,
            "note": "Local notification only. Confirm live instructions, ownership, budget and jobs.",
        }


def run(project, args):
    if args.action == "repair":
        with project.lock(repair=True):
            return project.repair(args.apply)
    if args.action == "wake":
        return wake(project, args.event_id)
    if args.action == "init" and not args.apply:
        with project.lock(shared=True):
            return changes(project, args)
    if args.action == "sync" and args.repo:
        # A full GitHub read can take many minutes. Let other agents resume or
        # record jobs meanwhile, then rebuild the index from the latest local runs.
        def target():
            require_complete_checkout(project)
            project.policy()
            validate_origin(project, args.repo)
            return (
                project.checkout(),
                project.digest(project.path(f"{ARCH}/branches.jsonl")),
                project.digest(project.path(f"{ARCH}/observed.json")),
            )

        with project.lock(shared=True):
            before = target()
        snapshot = github(args.repo, args.issue, args.since)
        with project.lock():
            require(
                before == target(),
                "Checkout or full listing changed during sync. Refresh before importing.",
            )
            return changes(project, args, snapshot)
    if args.action in ("init", "record", "sync"):
        with project.lock():
            return changes(project, args)
    with project.lock(shared=True):
        return inspect_project(project, args)


def inspect_project(project, args):
    if args.action == "check":
        problems = checkout_problems(project)
        if problems:
            return {
                "ok": False,
                "problems": problems[:25],
                "problem_count": len(problems),
                "runs": None,
                "scope": "Incomplete Git checkout",
            }
    else:
        require_complete_checkout(project)
    policy = project.policy()
    if args.action == "search":
        return search(project, args)
    rows = read_runs(project)
    if args.action == "resume":
        return resume(project, policy, rows, args.offset)
    if args.action == "handoff":
        return handoff(rows, policy, args.issue)
    if args.action == "artifacts":
        return inventory(
            project,
            [r for r in rows if args.issue is None or r["issue"] == args.issue],
            args.checkout,
        )
    if args.action == "verify":
        row = next((r for r in rows if r["run_id"] == args.run_id), None)
        require(row, "Unknown run")
        state = verify(project, row, args.trusted_key)
        return {
            "run_id": args.run_id,
            "receipt": state,
            "source": row["source"],
            "note": "Valid means that the supplied key attests these bytes. Review trust and protocol.",
        }
    if args.action == "compare":
        rows = [r for r in rows if args.issue is None or r["issue"] == args.issue]
        label = "reported"
        excluded = []
        if args.trusted_key:
            for row in rows:
                if row["status"] == "succeeded" and (
                    evidence_gaps(row)
                    or verify(project, row, args.trusted_key) != "signature-valid"
                ):
                    excluded.append(row["run_id"])
            label = "signed successes. Operational counts remain self-reported"
        data = compare(rows, excluded)
        if args.markdown:
            return f"## {label}\n\nExcluded by receipt filter: {len(excluded)}\n\n" + table(data)
        return {"source": label, "excluded_by_receipt": excluded, "groups": data}
    issues = []
    for path in HANDOFF_DOCS:
        if not project.path(path).is_file():
            issues.append(f"Missing handoff document {path}. Inspect init preview.")
    for row in rows:
        for artifact in evidence_gaps(row):
            issues.append(f"{row['run_id']}: missing {artifact}")
    if args.git:
        configs = {}
        for r in rows:
            configs.setdefault(r["code_sha"], set()).add(r["config"])
        for sha in sorted(configs):
            try:
                require(
                    git(project.root, "cat-file", "-t", sha) == "commit",
                    "Code revision is not a commit",
                )
                refs = git(
                    project.root,
                    "for-each-ref",
                    "--count=1",
                    f"--contains={sha}",
                    "--format=%(refname)",
                    "refs/remotes",
                    "refs/tags",
                    "refs/heads",
                )
                if not refs:
                    issues.append(f"{sha}: no local retention reference")
            except ValueError:
                issues.append(f"{sha}: not locally available")
                continue
            for path in sorted(configs[sha]):
                entry = git(project.root, "--literal-pathspecs", "ls-tree", "-z", sha, "--", path)
                if not entry:
                    issues.append(f"{sha}: missing config {path}")
                elif not entry.startswith(("100644 blob ", "100755 blob ")):
                    issues.append(f"{sha}: config is not a regular file: {path}")
        ignored = ignored_records(project)
        if ignored:
            issues.append(
                f"Git ignores {len(ignored)} handoff files. Check before sharing: "
                + ", ".join(ignored[:10])
            )
        if git(project.root, "ls-files", "--", ".research-local"):
            issues.append("Git tracks project-local working files. Review before sharing.")
    stale = project.changes(index(project, rows))
    if stale:
        issues.append("Rebuild stale views with sync --offline: " + ", ".join(stale))
    return {
        "ok": not issues,
        "problems": issues,
        "runs": len(rows),
        "scope": "Local consistency only. Confirm remote retention and evaluator evidence separately.",
    }


def main():
    args = parse()
    try:
        result = run(Project(args.root), args)
        print(result if isinstance(result, str) else dump(result))
        if isinstance(result, dict) and (
            result.get("ok") is False or result.get("receipt") in ("reported", "unchecked")
        ):
            return 1
        return 0
    except (
        OSError,
        ValueError,
        KeyError,
        IndexError,
        TypeError,
        OverflowError,
        AttributeError,
        RecursionError,
        subprocess.TimeoutExpired,
    ) as exc:
        print(dump({"error": str(exc)}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
