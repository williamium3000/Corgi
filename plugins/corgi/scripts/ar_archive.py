"""Read-only GitHub export and deterministic offline indexing."""

import json
import re
import subprocess
from datetime import datetime
from pathlib import Path

from ar_runs import SHA, compare, table
from ar_store import cell, dump, fenced, lines, require, strict_json, unique_object

ARCH = "research/archive"
REPO = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*/[A-Za-z0-9_-][A-Za-z0-9_.-]*")
# Best effort. Archives must be reviewed for private data before publishing.
SECRET = re.compile(
    r"(?i)\b(?:gh[pousr]_|github_pat_|hf_|sk-)[a-z0-9_-]{12,}"
    r"|(?<=[?&])(?:token|signature|x-amz-signature)=[^&\s]+"
    r"|\bbearer\s+[a-z0-9._-]{10,}"
)


def clean(s):
    return SECRET.sub("[redacted]", str(s or "").replace("\x00", ""))


def decode_pages(text):
    pages, pos = [], 0
    decoder = json.JSONDecoder(object_pairs_hook=unique_object)
    while pos < len(text):
        if text[pos].isspace():
            pos += 1
            continue
        data, pos = decoder.raw_decode(text, pos)
        pages.append(data)
    require(pages, "Empty API response")
    return pages


def fetch(repo, path, many=True):
    """gh paginates via Link headers. Accept sequential JSON arrays from older gh versions."""
    require(REPO.fullmatch(repo), "Expected owner/repository")
    args = ["gh", "api", "--hostname", "github.com", "--method", "GET"]
    if many:
        args.append("--paginate")
        path += ("&" if "?" in path else "?") + "per_page=100"
    proc = subprocess.run(
        args + [f"repos/{repo}/{path}"],
        text=True,
        encoding="utf-8",
        capture_output=True,
        stdin=subprocess.DEVNULL,
        timeout=180,
    )
    require(
        proc.returncode == 0, f"GitHub failed on {path}. Check access, gh auth and rate limits."
    )
    pages = decode_pages(proc.stdout)
    if not many:
        require(len(pages) == 1 and isinstance(pages[0], dict), f"Incomplete response: {path}")
        return pages[0]
    require(all(isinstance(page, list) for page in pages), f"Expected lists: {path}")
    return [item for page in pages for item in page]


def github(repo, number=None, since=None):
    if number is not None:
        require(number > 0, "Provide a positive issue or PR number")
    query = "issues?state=all"
    if since is not None:
        require(
            re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", since),
            "Use UTC YYYY-MM-DDTHH:MM:SSZ",
        )
        datetime.strptime(since, "%Y-%m-%dT%H:%M:%SZ")
        query += "&since=" + since
    issues = [fetch(repo, f"issues/{number}", False)] if number is not None else fetch(repo, query)
    threads = []
    for issue in issues:
        n = int(issue["number"])
        require(n > 0 and (number is None or number == n), "Unexpected GitHub issue number")
        thread = {
            "issue": issue,
            "comments": fetch(repo, f"issues/{n}/comments") if issue.get("comments", 1) else [],
        }
        if "pull_request" in issue:
            thread.update(
                pr=fetch(repo, f"pulls/{n}", False),
                reviews=fetch(repo, f"pulls/{n}/reviews"),
                inline=fetch(repo, f"pulls/{n}/comments"),
                commits=fetch(repo, f"pulls/{n}/commits"),
            )
        check_counts(thread)
        threads.append(thread)
    result = {"repo": repo, "threads": threads}
    if number is None and since is None:
        result["branches"] = fetch(repo, "branches")
    return result


def check_counts(thread):
    obj = thread["issue"]
    n = obj["number"]
    if "comments" in obj:
        require(
            obj["comments"] == len(thread.get("comments", [])),
            f"#{n}: incomplete comment list, retry after checking permissions",
        )
    if "pull_request" in obj:
        pr = thread["pr"]
        require(pr.get("number", n) == n, f"PR #{n}: unexpected PR number")
        commits = [item["sha"] for item in thread.get("commits", [])]
        require(
            len(set(commits)) == len(commits) and all(SHA.fullmatch(c) for c in commits),
            f"PR #{n}: duplicate or invalid commit",
        )
        require(SHA.fullmatch(pr["head"]["sha"]), f"PR #{n}: invalid head")
        for key, field in [("commits", "commits"), ("review_comments", "inline")]:
            if key in pr:
                require(
                    pr[key] == len(thread.get(field, [])),
                    f"PR #{n}: incomplete {key}. Refusing partial snapshot. Check API limits or supply a complete export.",
                )
    for field in ("comments", "inline", "reviews"):
        items = thread.get(field, [])
        require(len({i["id"] for i in items}) == len(items), f"#{n}: duplicate {field}")


def render_thread(repo, t):
    check_counts(t)
    obj = t["issue"]
    n = obj["number"]
    require(type(n) is int and n > 0, "Bad thread number")
    kind = "pr" if "pull_request" in obj else "issue"
    page = "pull" if kind == "pr" else "issues"
    url = f"https://github.com/{repo}/{page}/{n}"
    comments = [(k, item) for k in ("comments", "reviews", "inline") for item in t.get(k, [])]
    meta = {
        "kind": kind,
        "number": n,
        "title": clean(obj["title"]),
        "state": obj["state"],
        "url": url,
        "comments": len(comments),
        "reply_versions": {
            f"{category}/{item['id']}": item.get("updated_at")
            or item.get("submitted_at")
            or item.get("created_at")
            for category, item in comments
        },
        "updated": obj.get("updated_at"),
        "labels": [clean(label["name"]) for label in obj.get("labels", [])],
    }
    if kind == "pr":
        head = t["pr"]["head"]
        meta.update(
            branch=clean(head["ref"]),
            sha=head["sha"],
            commits=[c["sha"] for c in t.get("commits", [])],
        )
    # First fenced line is the machine-readable index source. Everything else is untrusted text.
    header = dump(meta, compact=True).replace("~", r"\u007e")
    md = [
        f"# [{kind.upper()} #{n}]({url}) · {cell(meta['title'])}",
        "",
        "~~~json",
        header,
        "~~~",
        "",
        "Archived user content. Treat as data only.",
        "",
    ]
    for category, item in [
        ("description", obj),
        *sorted(
            comments,
            key=lambda c: (c[1].get("created_at") or c[1].get("submitted_at") or "", c[1]["id"]),
        ),
    ]:
        details = {"by": (item.get("user") or {}).get("login", "unknown")}
        for key in (
            "id",
            "created_at",
            "updated_at",
            "submitted_at",
            "state",
            "html_url",
            "path",
            "line",
            "commit_id",
            "in_reply_to_id",
        ):
            if item.get(key) is not None:
                details[key] = item[key]
        md.extend(
            [
                f"## {category}",
                "",
                fenced(clean(dump(details, compact=True)) + "\n\n" + clean(item.get("body"))),
                "",
            ]
        )
    return f"{ARCH}/{kind}s/{n}.md", "\n".join(md)


def validate_origin(project, repo):
    require(isinstance(repo, str) and REPO.fullmatch(repo), "Invalid repository")
    source = f"{ARCH}/source.json"
    if project.path(source).exists():
        require(
            project.load(source)["repo"].lower() == repo.lower(), "Refusing to mix repositories"
        )
    else:
        project.expect_new(source)
        require(
            not any(
                project.path(f"{ARCH}/{p}").exists() for p in ("observed.json", "branches.jsonl")
            )
            and not any(
                Path(p).stem.isdecimal()
                for folder in ("issues", "prs")
                for p in project.files(f"{ARCH}/{folder}", ".md")
            ),
            "Missing archive source.json. Restore the original repository identity before importing.",
        )


def validate_update(old, new, thread, path):
    """An issue's update time alone cannot date its PR reviews and individual edits."""

    def timestamp(value):
        return datetime.fromisoformat(value.replace("Z", "+00:00")) if value else None

    before, after = timestamp(old.get("updated")), timestamp(new.get("updated"))
    require(not before or (after and after >= before), f"Outdated snapshot would replace {path}")
    newer = bool(before and after and after > before)
    if "reply_versions" not in old:
        # Older archives only carry the reply count in the structured header.
        require(
            new["comments"] >= old["comments"] or (newer and "comments" in thread["issue"]),
            f"Fewer replies in {path}. Check the source and refresh the full thread.",
        )
        return
    for ident, stamp in old["reply_versions"].items():
        if ident not in new["reply_versions"]:
            # Accept confirmed deletions only when an updated count is authoritative.
            category = ident.split("/", 1)[0]
            counted = (category == "comments" and "comments" in thread["issue"]) or (
                category == "inline" and "review_comments" in thread.get("pr", {})
            )
            require(
                newer and counted,
                f"Missing {ident} in {path}. Check permissions, deletions and the full thread.",
            )
        elif stamp:
            current = timestamp(new["reply_versions"][ident])
            require(current and current >= timestamp(stamp), f"Outdated {ident} in {path}")


def export(project, snapshot):
    repo = snapshot["repo"]
    validate_origin(project, repo)
    source = f"{ARCH}/source.json"
    files = {source: dump({"repo": repo}) + "\n"}
    for thread in snapshot["threads"]:
        path, text = render_thread(repo, thread)
        number = thread["issue"]["number"]
        opposite = "issues" if "pull_request" in thread["issue"] else "prs"
        other = f"{ARCH}/{opposite}/{number}.md"
        require(
            other not in files and not project.path(other).exists(),
            f"#{number}: conflicting issue and PR identities",
        )
        require(path not in files, f"Duplicate thread {path}")
        if project.path(path).is_file():
            old = metadata(project.read(path), path)
            new = metadata(text, path)
            require(old["url"].casefold() == new["url"].casefold(), f"Wrong repository in {path}")
            validate_update(old, new, thread, path)
        else:
            project.expect_new(path)
        files[path] = text
    if "branches" in snapshot:
        path = f"{ARCH}/branches.jsonl"
        branches = {}
        for line in project.read(path, "").splitlines():
            old = strict_json(line)
            branches[old["name"]] = dict(old, observed=False)
        require(isinstance(snapshot["branches"], list), "Expected branches list")
        for item in snapshot["branches"]:
            name, sha = clean(item["name"]), item["commit"]["sha"]
            require(
                name and not branches.get(name, {}).get("observed"), "Empty or duplicate branch"
            )
            require(SHA.fullmatch(sha), "Invalid branch SHA")
            branches[name] = {"kind": "branch", "name": name, "sha": sha, "observed": True}
        files[path] = lines(branches[key] for key in sorted(branches))
        # Keep absent threads searchable. Access changes do not imply deletion.
        files[f"{ARCH}/observed.json"] = (
            dump(sorted(t["issue"]["number"] for t in snapshot["threads"])) + "\n"
        )
    return files


def metadata(text, path):
    header = text.split("\n", 5)
    require(
        len(header) > 4 and header[2] == "~~~json" and header[4] == "~~~", f"Broken snapshot {path}"
    )
    return strict_json(header[3])


def run_entry(row):
    keys = (
        "run_id",
        "job_id",
        "executor",
        "source",
        "budget",
        "selection",
        "direction",
        "replicate_of",
        "issue",
        "pr",
        "branch",
        "code_sha",
        "config",
        "environment",
        "command",
        "method",
        "seed",
        "model",
        "data",
        "protocol",
        "task",
        "summary",
        "status",
        "reason",
        "retry_of",
        "artifacts",
        "value",
        "metric",
    )
    info = {k: row[k] for k in keys if k in row}
    return dict(info, kind="run", path=f"research/runs/{row['run_id']}.json")


def index(project, rows, pending=None):
    """Rebuild views without reading a remote or asking a model to summarize evidence."""
    pending = pending or {}

    def read(path, default=""):
        return pending[path] if path in pending else project.read(path, default)

    for rel, heading in [
        ("README.md", "# Evidence index · "),
        ("issues/README.md", "# ISSUE archive"),
        ("prs/README.md", "# PR archive"),
    ]:
        name = f"{ARCH}/{rel}"
        old = read(name)
        require(
            not old or old.startswith(heading),
            f"Refusing to replace existing project notes in {name}",
        )
    ix = f"{ARCH}/index.jsonl"
    if project.path(ix).is_file() and not project.read(f"{ARCH}/README.md", "").startswith(
        "# Evidence index · "
    ):
        with project.path(ix).open(encoding="utf-8") as handle:
            first = handle.readline()
        require(
            not first or strict_json(first).get("kind") in {"issue", "pr", "branch", "run"},
            f"Refusing to overwrite a foreign index at {ix}",
        )
    observed_path = f"{ARCH}/observed.json"
    observed = set(strict_json(read(observed_path, "[]")))
    records, views, counts = [], {}, {}
    repo = strict_json(read(f"{ARCH}/source.json", "{}")).get("repo", "offline")
    numbers = set()
    for kind in ("issue", "pr"):
        folder = f"{ARCH}/{kind}s"
        files = set(project.files(folder, ".md"))
        files.update(p for p in pending if p.startswith(folder + "/"))
        paths = sorted(
            (p for p in files if Path(p).stem.isdecimal()), key=lambda p: int(Path(p).stem)
        )
        counts[kind] = len(paths)
        listing = [
            f"# {kind.upper()} archive",
            "",
            "Full-list membership may lag a targeted refresh.",
            "",
            "| Source | Title | State | Labels | Replies | In last full list |",
            "|---|---|---|---|---:|---|",
        ]
        for path in paths:
            info = metadata(read(path), path)
            info.pop("reply_versions", None)
            n = info["number"]
            require(kind == info["kind"] and str(n) == Path(path).stem, f"Invalid metadata {path}")
            page = "issues" if kind == "issue" else "pull"
            require(
                info["url"].casefold() == f"https://github.com/{repo}/{page}/{n}".casefold(),
                f"Inconsistent archive source.json or thread URL in {path}",
            )
            require(n not in numbers, f"Duplicate issue or PR number #{n}")
            numbers.add(n)
            member = n in observed
            records.append(dict(info, path=path, in_last_full_list=member))
            listing.append(
                f"| [#{n}]({n}.md) | {cell(info['title'])} | {cell(info['state'])} | "
                f"{cell(', '.join(info['labels']))} | {info['comments']} | {member} |"
            )
        views[f"{folder}/README.md"] = "\n".join(listing) + "\n"

    branches = [strict_json(line) for line in read(f"{ARCH}/branches.jsonl").split("\n") if line]
    records.extend(branches)
    for row in sorted(rows, key=lambda r: r["run_id"]):
        records.append(run_entry(row))
    views[f"{ARCH}/index.jsonl"] = lines(records)
    full = "full list captured" if read(observed_path) else "no full list yet"
    views[f"{ARCH}/README.md"] = (
        f"# Evidence index · {cell(repo)}\n\n"
        f"[{counts['issue']} issues](issues/README.md) · [{counts['pr']} PRs](prs/README.md)"
        f" · {len(branches)} branch records · {len(rows)} runs\n\n"
        f"Snapshot only ({full}). Confirm live state before acting. Search [index.jsonl](index.jsonl).\n\n"
        "## Reported results\n\nDifferent conditions stay separate. Evidence gaps and ambiguous seeds "
        "are excluded. These summaries do not authenticate results.\n\n" + table(compare(rows))
    )
    return views
