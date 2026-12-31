"""Project-scoped I/O. No global state, remote writes or shell evaluation."""

import contextlib
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

POLICY = {
    "Mode": ("guided", "autonomous", "continuous"),
    "Executor": ("external", "local"),
    "Paused": ("yes", "no"),
}


def unique_object(items):
    result = {}
    for k, v in items:
        require(k not in result, f"Duplicate JSON key: {k!r}")
        result[k] = v
    return result


def strict_json(text):
    return json.loads(text, object_pairs_hook=unique_object)


def policy_fields(body, *, partial=False):
    require(
        not re.search(r"^<{7,} ", body, re.MULTILINE),
        "Resolve the research homepage merge conflict before resuming",
    )
    result = {}
    for key, options in POLICY.items():
        values = re.findall(rf"^[ \t]*{key}:[ \t]*([^\n]*)$", body, re.MULTILINE)
        if partial and not values:
            continue
        require(
            len(values) == 1 and values[0].strip() in options,
            f"Expected one {key}: line in research/README.md from {sorted(options)}",
        )
        result[key.lower()] = values[0].strip()
    return result


def dump(value, *, compact=False):
    return json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        allow_nan=False,
        indent=None if compact else 2,
        separators=(",", ":") if compact else None,
    )


def lines(rows):
    return "".join(dump(row, compact=True) + "\n" for row in rows)


def require(ok, message):
    if not ok:
        raise ValueError(message)


def git(root, *args):
    # Git's own hook environment can point -C at a different checkout.
    env = {
        k: v
        for k, v in os.environ.items()
        if k
        not in {
            "GIT_DIR",
            "GIT_WORK_TREE",
            "GIT_COMMON_DIR",
            "GIT_INDEX_FILE",
            "GIT_OBJECT_DIRECTORY",
            "GIT_ALTERNATE_OBJECT_DIRECTORIES",
            "GIT_PREFIX",
        }
    }
    env["GIT_OPTIONAL_LOCKS"] = "0"
    env["GIT_NO_LAZY_FETCH"] = "1"
    env["GIT_NO_REPLACE_OBJECTS"] = "1"
    for key in (
        "GIT_LITERAL_PATHSPECS",
        "GIT_GLOB_PATHSPECS",
        "GIT_NOGLOB_PATHSPECS",
        "GIT_ICASE_PATHSPECS",
    ):
        env.pop(key, None)
    proc = subprocess.run(
        ["git", "-C", str(root), "-c", "core.fsmonitor=false", *args],
        env=env,
        text=True,
        capture_output=True,
        timeout=30,
        stdin=subprocess.DEVNULL,
    )
    require(proc.returncode == 0, "Git failed: " + proc.stderr.strip()[:300])
    return proc.stdout.rstrip("\n")


def cell(value):
    """An untrusted string in a generated Markdown table cell."""
    text = " ".join(str(value).split())
    return re.sub(r"([\\|*_\x60\[\]<>&~])", r"\\\1", text)


def fenced(value):
    text = str(value)
    fence = "~" * max(3, 1 + max(map(len, re.findall("~+", text)), default=0))
    return f"{fence}text\n{text}\n{fence}"


class Project:
    def __init__(self, where):
        self.root = Path(git(Path(where).resolve(), "rev-parse", "--show-toplevel")).resolve()
        self._versions = None
        self._checkout = None

    def path(self, rel):
        p = self.root
        require(
            not Path(rel).is_absolute() and ".." not in Path(rel).parts,
            f"Not a project-relative path: {rel}",
        )
        for part in Path(rel).parts:
            p = p / part
            require(not p.is_symlink(), f"Refuse symlink in managed path {rel}")
        return p

    def expect_new(self, rel):
        if self._versions is not None:
            self._versions.setdefault(str(rel), None)

    def read(self, rel, default=None):
        path = self.path(rel)
        if not path.exists() and default is not None:
            self.expect_new(rel)
            return default
        require(path.is_file(), f"Missing file: {rel}")
        raw = path.read_bytes()
        if self._versions is not None and str(rel) not in self._versions:
            self._versions[str(rel)] = hashlib.sha256(raw).hexdigest()
        return raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")

    def load(self, rel):
        return strict_json(self.read(rel))

    def files(self, directory, suffix):
        for file in sorted(self.path(directory).glob("*" + suffix)):
            yield str(file.relative_to(self.root))

    @contextlib.contextmanager
    def lock(self, *, shared=False, repair=False):
        # A directory lock covers new clones too, without creating files on read.
        fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_SH if shared else fcntl.LOCK_EX)
            if not repair:
                require(
                    not self.pending(),
                    "Interrupted local write. Inspect 'repair' before continuing.",
                )
            if not shared and not repair:
                # Editors and other Git clients do not honor the helper's advisory lock.
                self._versions = {}
                self._checkout = self.checkout()
            yield
        finally:
            self._versions = self._checkout = None
            os.close(fd)

    def pending(self):
        return list(self.path(".research-local").glob("ar-stage-*/pending.json"))

    def checkout(self):
        """Include unborn and detached HEADs as well as a normal checked-out branch."""
        try:
            ref = git(self.root, "symbolic-ref", "-q", "HEAD")
        except ValueError:
            ref = None
        commit = git(self.root, "rev-parse", "--revs-only", "HEAD")
        require(ref or commit, "Cannot identify the checkout")
        return {"ref": ref, "commit": commit}

    def changes(self, files):
        return [r for r, data in files.items() if not self.path(r).exists() or self.read(r) != data]

    @staticmethod
    def digest(path):
        if not path.exists():
            return None
        require(path.is_file(), "Expected a regular project file")
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def repair(self, apply=False):
        """Finish an interrupted batch only when each version is exactly as expected."""
        pending = self.pending()
        if not pending:
            return {"interrupted": False}
        require(
            len(pending) == 1, "Multiple interrupted batches. Inspect .research-local manually."
        )
        manifest = self.path(pending[0].relative_to(self.root))
        batch = strict_json(manifest.read_text(encoding="utf-8"))
        # A v0.2.0 batch has no checkout identity, keep its recovery path available.
        legacy = isinstance(batch, list)
        plan = batch if legacy else batch["files"]
        if not legacy:
            require(
                batch["checkout"] == self.checkout(),
                "Checkout changed. Return to the original branch and commit before repair.",
            )
        require(isinstance(plan, list) and plan, "Empty or invalid repair manifest")
        todo = []
        for i, item in enumerate(plan):
            rel = item["path"]
            require(
                re.fullmatch(
                    r"AGENTS\.md|CLAUDE\.md|\.gitignore|research/(?:README\.md|findings\.md|"
                    r"runs/[A-Za-z0-9][A-Za-z0-9_.-]*\.json|archive/(?:(?:issues|prs)/(?:README|\d+)\.md|"
                    r"README\.md|index\.jsonl|branches\.jsonl|source\.json|observed\.json))|"
                    r"\.research-local/wakes/[A-Za-z0-9][A-Za-z0-9_.-]*\.json",
                    rel,
                ),
                f"Unexpected pending file {rel}",
            )
            dest = self.path(rel)
            current = self.digest(dest)
            if current == item["new"]:
                continue
            src = self.path((manifest.parent / str(i)).relative_to(self.root))
            require(
                current == item["old"] and src.is_file() and self.digest(src) == item["new"],
                f"Conflict in {rel}. Keep local edits and inspect {manifest.parent}.",
            )
            todo.append((src, dest, item))
        summary = {
            "interrupted": True,
            "applied": apply,
            "total": len(plan),
            "checkout_checked": not legacy,
            "remaining": len(todo),
            "directory": str(manifest.parent.relative_to(self.root)),
            "sample": [item["path"] for _, _, item in todo[:20]],
        }
        if apply:
            require(
                not git(self.root, "ls-files", "--", str(manifest.parent.relative_to(self.root))),
                "Refusing repair from tracked files",
            )
            for src, dest, item in todo:
                require(
                    self.digest(self.path(item["path"])) == item["old"]
                    and self.digest(src) == item["new"],
                    f"Concurrent change while repairing {dest.name}. Inspect the pending batch.",
                )
                os.replace(src, dest)
            manifest.unlink()
            shutil.rmtree(manifest.parent)
        return summary

    def write(self, files):
        """Stage a batch locally. Keep a recovery marker only while installing files."""
        changed = self.changes(files)
        if not changed:
            return []
        checkout = self._checkout or self.checkout()
        local = self.path(".research-local")
        local.mkdir(exist_ok=True)
        temp = Path(tempfile.mkdtemp(dir=local, prefix="ar-stage-"))
        marker = temp / "pending.json"
        staged, previous, installed, plan = {}, {}, [], []
        try:
            for i, rel in enumerate(changed):
                path = self.path(rel)
                path.parent.mkdir(parents=True, exist_ok=True)
                staged[rel] = temp / str(i)
                data = files[rel].encode("utf-8")
                staged[rel].write_bytes(data)
                before = None
                if path.exists():
                    previous[rel] = temp / f"old-{i}"
                    prior = path.read_bytes()
                    previous[rel].write_bytes(prior)
                    os.chmod(staged[rel], path.stat().st_mode & 0o777)
                    os.chmod(previous[rel], path.stat().st_mode & 0o777)
                    before = hashlib.sha256(prior).hexdigest()
                if self._versions is not None:
                    require(
                        self._versions.get(rel, before) == before,
                        f"Concurrent edit before staging {rel}. Review and retry.",
                    )
                plan.append({"path": rel, "old": before, "new": hashlib.sha256(data).hexdigest()})
            # Publish the marker atomically before the first replacement.
            batch = {"checkout": checkout, "files": plan}
            (temp / "ready").write_text(dump(batch, compact=True), encoding="utf-8")
            require(self.checkout() == checkout, "Checkout changed while preparing the write")
            (temp / "ready").rename(marker)
            try:
                for change in plan:
                    rel = change["path"]
                    path = self.path(rel)
                    require(self.digest(path) == change["old"], f"Concurrent edit in {rel}")
                    os.replace(staged[rel], path)
                    installed.append(change)
            except (OSError, ValueError):
                for change in reversed(installed):
                    rel = change["path"]
                    path = self.path(rel)
                    require(
                        self.digest(path) == change["new"],
                        f"Concurrent edit in {rel}. Review the staged batch.",
                    )
                    if rel in previous:
                        os.replace(previous[rel], path)
                    else:
                        path.unlink()
                marker.unlink()
                raise
            marker.unlink()
        finally:
            if not marker.exists():
                shutil.rmtree(temp)
        return changed

    def policy(self):
        return policy_fields(self.read("research/README.md"))

    def initialize(self, mode, executor):
        templates = Path(__file__).resolve().parents[1] / "templates"
        files = {}
        for name in ("README.md", "findings.md"):
            rel = f"research/{name}"
            if not self.path(rel).exists():
                self.expect_new(rel)
                raw = (templates / name).read_text(encoding="utf-8")
                files[rel] = raw.replace("{{mode}}", mode).replace("{{executor}}", executor)
            elif name == "README.md":
                existing = self.read(rel)
                known = policy_fields(existing, partial=True)
                defaults = {"Mode": mode, "Executor": executor, "Paused": "no"}
                missing = [f"{k}: {v}" for k, v in defaults.items() if k.lower() not in known]
                if missing:
                    files[rel] = existing + "\n\n## AutoResearch\n\n" + "\n".join(missing) + "\n"
        # Append only. Never replace existing project instructions.
        for rel, snippet in [
            (".gitignore", "/.research-local/"),
            ("AGENTS.md", (templates / "entry.md").read_text(encoding="utf-8").strip()),
            ("CLAUDE.md", "@AGENTS.md"),
        ]:
            old = self.read(rel, "")
            marker = "<!-- autoresearch:entry -->" if rel == "AGENTS.md" else snippet
            if marker in [line.strip() for line in old.splitlines()]:
                continue
            if rel == "CLAUDE.md":
                require(
                    "@CLAUDE.md" not in self.read("AGENTS.md", ""),
                    "Resolve the CLAUDE.md import cycle before initialization",
                )
            files[rel] = (
                old + ("\n" if old.endswith("\n") else "\n\n" if old else "") + snippet + "\n"
            )
        return files
