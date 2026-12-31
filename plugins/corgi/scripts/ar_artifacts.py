"""Index existing HF/MS references and optionally inspect pinned Git trees, without downloads."""

from pathlib import Path

from ar_store import git, require


def inventory(project, rows, mappings):
    """An operator supplies trusted Git clones as platform://org/repo=relative/path."""
    roots = {}
    for spec in mappings:
        name, separator, checkout = spec.partition("=")
        require(
            separator and checkout and name not in roots, "Expected unique PLATFORM://ORG/REPO=PATH"
        )
        root = project.path(checkout)
        require(
            root.is_dir() and Path(git(root, "rev-parse", "--show-toplevel")).resolve() == root,
            "Artifact path must name the root of a project-local Git checkout",
        )
        roots[name] = root
    entries = {}
    for row in rows:
        for kind, ref in [
            ("input:model", row["model"]),
            ("input:data", row["data"]),
            *((f"output:{k}", v) for k, v in row.get("artifacts", {}).items()),
        ]:
            address, revision = ref.rsplit("@", 1)
            platform, value = address.split("://", 1)
            org, repo, *parts = value.split("/")
            name = f"{platform}://{org}/{repo}"
            item = entries.setdefault(
                ref,
                {
                    "ref": ref,
                    "repository": name,
                    "path": "/".join(parts),
                    "revision": revision,
                    "uses": [],
                    "git_tree": "uninspected",
                },
            )
            item["uses"].append({"role": kind, "issue": row["issue"], "run_id": row["run_id"]})
    require(
        set(roots) <= {v["repository"] for v in entries.values()},
        "Checkout has no matching references",
    )
    for row in entries.values():
        root = roots.get(row["repository"])
        if root:
            rev = row["revision"]
            try:
                require(git(root, "cat-file", "-t", rev) == "commit", "Expected a commit")
                if row["path"]:
                    git(root, "cat-file", "-e", f"{rev}:{row['path']}")
                row["git_tree"] = "present"
            except ValueError:
                row["git_tree"] = "unavailable"
    unchecked = sum(v["git_tree"] == "uninspected" for v in entries.values())
    missing = sum(v["git_tree"] == "unavailable" for v in entries.values())
    return {
        "artifacts": list(entries.values()),
        "uninspected": unchecked,
        "unavailable": missing,
        "ok": False if missing else None if unchecked or not entries else True,
        "scope": "Caller-supplied local Git trees only. Confirm origin, access policy and large-file bytes independently.",
    }
