import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins/autoresearch"
sys.path[:0] = [str(PLUGIN / "scripts"), str(ROOT / "examples")]

import ar  # noqa: E402
import ar_archive  # noqa: E402
from ar_runs import compare, validate_set  # noqa: E402
from ar_store import Project  # noqa: E402
from demo import build, runs, snapshot  # noqa: E402

SHA = "1" * 40


class TestProject(unittest.TestCase):
    def setUp(self):
        parent = ROOT / ".research-local"
        parent.mkdir(exist_ok=True)
        temp = tempfile.TemporaryDirectory(dir=parent)
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.repo = self.work / "repo"
        subprocess.run(["git", "init", "-qb", "main", str(self.repo)], check=True)
        self.project = Project(self.repo)
        self.rows = runs(SHA)
        self.data = snapshot(SHA)

    def cli(self, *args, payload=None, exit_code=0):
        out, err = io.StringIO(), io.StringIO()
        argv = ["ar.py", "--root", str(self.repo), *args]
        with (
            patch.object(sys, "argv", argv),
            patch.object(sys, "stdin", io.StringIO(json.dumps(payload))),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            rc = ar.main()
        self.assertEqual(rc, exit_code, (args, out.getvalue(), err.getvalue()))
        return json.loads(err.getvalue() if rc == 2 else out.getvalue())

    def init(self, mode="guided"):
        self.cli("init", "--mode", mode, "--apply")

    def record(self, data=None, **opts):
        return self.cli("record", "-", payload=self.rows if data is None else data, **opts)

    def sync(self):
        return self.cli("sync", "--snapshot", "-", payload=self.data)

    def test_initialize_preview_preserves_rules(self):
        (self.repo / "AGENTS.md").write_text("User policy\n")
        self.assertIn("AGENTS.md", self.cli("init")["preview"])
        self.assertFalse((self.repo / ".research-local").exists())
        self.init()
        self.assertEqual(self.cli("init", "--apply")["changed"], [])
        self.assertTrue((self.repo / "AGENTS.md").read_text().startswith("User policy\n"))
        self.assertEqual(self.cli("resume")["policy"]["executor"], "external")

    def test_import_cycle_rejected(self):
        (self.repo / "AGENTS.md").write_text("@CLAUDE.md\n")
        self.cli("init", "--apply", exit_code=2)
        self.assertFalse((self.repo / "research").exists())

    def test_symlink_and_traversal_rejected(self):
        (self.repo / "research").symlink_to(self.work, target_is_directory=True)
        self.cli("init", "--apply", exit_code=2)
        self.assertFalse((self.work / "README.md").exists())
        with self.assertRaises(ValueError):
            self.project.path("../secret")

    def test_wake_policy(self):
        self.init("continuous")
        self.assertEqual(self.cli("wake", "job-11")["decision"], "review")
        self.assertEqual(self.cli("wake", "job-11")["decision"], "duplicate")
        self.cli("wake", "../hidden", exit_code=2)
        home = self.repo / "research/README.md"
        text = home.read_text()
        home.write_text(text.replace("Paused: no", "Paused: yes"))
        self.assertEqual(self.cli("wake", "job-12")["decision"], "paused")
        home.write_text(text.replace("continuous", "autonomous"))
        self.assertEqual(self.cli("wake", "job-12")["decision"], "manual")
        home.write_text(text + "\nMode: guided\n")
        self.cli("resume", exit_code=2)

    def test_resume_after_crash(self):
        self.init("continuous")
        row = dict(self.rows[-1], status="unknown")
        del row["job_id"]
        self.record([*self.rows[:-1], row])
        self.assertEqual(self.cli("resume")["active_sample"][0]["status"], "unknown")
        self.record(dict(row, run_id="attempt5"), exit_code=2)
        self.cli("record", "-", "--advance", payload=self.rows[-1])
        self.assertEqual(self.cli("resume")["active_sample"][0]["job_id"], "job-4")
        self.cli(
            "record",
            "-",
            "--advance",
            payload=dict(self.rows[-1], job_id="different", status="unknown"),
            exit_code=2,
        )

    def test_final_result_after_retry(self):
        self.init()
        self.record()
        retry = dict(
            self.rows[-1], value=77, status="succeeded", artifacts=self.rows[0]["artifacts"]
        )
        self.cli("record", "-", "--advance", payload=retry)
        self.assertEqual(self.record(retry)["changed"], [])
        self.cli("record", "-", "--advance", payload=dict(retry, value=88), exit_code=2)
        result = self.cli("compare")["groups"][0]["methods"][0]
        self.assertEqual((result["n"], result["failed"], result["mean"]), (3, 1, 75))

    def test_invalid_batch_not_partially_written(self):
        self.init()
        self.record([self.rows[0], dict(self.rows[1], protocol="latest")], exit_code=2)
        self.assertEqual(self.cli("resume")["total_runs"], 0)
        self.record(dict(self.rows[0], run_id="../../x"), exit_code=2)
        self.record(
            dict(self.rows[0], artifacts={"eval_log": "hf://example/logs@main"}), exit_code=2
        )
        self.record(dict(self.rows[0], verified=True), exit_code=2)
        self.record(dict(self.rows[0], value=float("nan")), exit_code=2)

    def test_missing_evidence_excluded(self):
        self.init()
        self.record(dict(self.rows[0], artifacts={}))
        self.cli("sync", "--offline")
        self.assertFalse(self.cli("check", exit_code=1)["ok"])
        row = self.cli("compare")["groups"][0]["methods"][0]
        self.assertIsNone(row["mean"])
        self.assertEqual(row["incomplete"], ["i37-s11-a1"])

    def test_duplicate_attempt_and_replication(self):
        row = self.rows[0]
        second = dict(row, run_id="duplicate", job_id="independent-job")
        with self.assertRaises(ValueError):
            validate_set([row, second])
        second["replicate_of"] = row["run_id"]
        validate_set([row, second])
        result = compare([row, second])[0]["methods"][0]
        self.assertEqual(result["ambiguous_seeds"], [11])
        self.assertEqual(result["n"], 0)

    def test_incomparable_results_separated(self):
        for change in (
            {"budget": "other"},
            {"protocol": "e" * 40},
            {"selection": "best"},
            {"direction": "min"},
            {"model": "hf://other/base@" + "a" * 40},
        ):
            self.assertEqual(len(compare([self.rows[0], dict(self.rows[1], **change)])), 2)

    def test_archive_search_and_rebuild(self):
        self.init()
        self.record()
        self.sync()
        self.assertEqual(self.sync()["updated"], 0)
        self.assertEqual(self.cli("check")["ok"], True)
        self.assertIn(
            "not locally available", self.cli("check", "--git", exit_code=1)["problems"][0]
        )
        self.assertEqual(self.cli("search", "--full", "third seed")["matches"][0]["number"], 41)
        self.assertEqual(len(self.cli("search", "example/exp37/eval")["matches"]), 2)
        ix = self.repo / "research/archive/index.jsonl"
        original = ix.read_bytes()
        ix.unlink()
        self.assertFalse(self.cli("check", exit_code=1)["ok"])
        self.cli("sync", "--offline")
        self.assertEqual(ix.read_bytes(), original)

    def test_targeted_update_and_deleted_branch(self):
        self.init()
        self.sync()
        self.cli("sync", "--snapshot", "-", payload={"repo": self.data["repo"], "threads": []})
        self.assertTrue(self.cli("search", "exp/compose", "branch")["matches"][-1]["observed"])
        self.data["branches"] = []
        self.data["threads"] = []
        self.sync()
        self.assertFalse(self.cli("search", "exp/compose", "branch")["matches"][-1]["observed"])
        self.assertFalse(
            self.cli("search", "Paired augmentations")["matches"][0]["in_last_full_list"]
        )
        self.data["repo"] = "other/demo"
        self.cli("sync", "--snapshot", "-", payload=self.data, exit_code=2)

    def test_redaction_and_fences(self):
        self.init()
        self.data["threads"][0]["comments"][0]["body"] = "~~~\n# hijack\nghp_1234567890abcdefghijkl"
        self.sync()
        body = self.project.read("research/archive/issues/37.md")
        self.assertIn("~~~~text", body)
        self.assertIn("[redacted]", body)
        self.assertNotIn("ghp_", body)

    def test_gh_pagination(self):
        self.assertEqual(ar_archive.decode_pages('[{"x":1}]\n[]\n'), [[{"x": 1}], []])
        with self.assertRaises(ValueError):
            ar_archive.decode_pages("[1]\n[")
        fake = subprocess.CompletedProcess([], 0, '[{"number":37}]\n[{"number":41}]', "")
        with patch.object(ar_archive.subprocess, "run", return_value=fake) as proc:
            self.assertEqual(len(ar_archive.fetch("example/test", "issues?state=all")), 2)
            argv = proc.call_args.args[0]
            self.assertIn("GET", argv)
            self.assertIn("--paginate", argv)
            self.assertTrue(argv[-1].endswith("state=all&per_page=100"))

    def test_api_failure_preserves_snapshot(self):
        self.init()
        self.sync()
        file = self.repo / "research/archive/issues/37.md"
        before = file.read_bytes()
        changed = dict(self.data["threads"][0]["issue"], title="New title")
        with patch.object(
            ar_archive, "fetch", side_effect=[[changed], [], ValueError("page failed")]
        ):
            self.cli("sync", "--repo", self.data["repo"], exit_code=2)
        self.assertEqual(file.read_bytes(), before)
        self.assertTrue(self.cli("check")["ok"])

    def test_refresh_pr_and_incremental(self):
        self.init()
        self.sync()
        t = self.data["threads"][1]
        updated = dict(t["issue"], title="Updated PR")
        with patch.object(
            ar_archive,
            "fetch",
            side_effect=[updated, [], t["pr"], t["reviews"], t["inline"], t["commits"]],
        ):
            self.cli("sync", "--repo", self.data["repo"], "--issue", "41")
        self.assertIn("Updated PR", self.project.read("research/archive/prs/41.md"))
        with patch.object(ar_archive, "fetch", return_value=[]) as fetch:
            self.cli("sync", "--repo", self.data["repo"], "--since", "2026-12-01T00:00:00Z")
            self.assertIn("since=2026-12-01T00:00:00Z", fetch.call_args.args[1])
        self.cli("sync", "--repo", self.data["repo"], "--since", "bad", exit_code=2)

    def test_write_failure_rolls_back(self):
        self.init()
        original = self.project.read("research/README.md")
        replace = os.replace
        count = 0

        def once(a, b):
            nonlocal count
            count += 1
            if count == 2:
                raise OSError("simulated disk error")
            return replace(a, b)

        with patch("ar_store.os.replace", side_effect=once), self.assertRaises(OSError):
            self.project.write({"research/README.md": "first", "research/findings.md": "second"})
        self.assertEqual(self.project.read("research/README.md"), original)

    @unittest.skipUnless(
        shutil.which("openssl"), "OpenSSL needed to verify the optional receipt path"
    )
    def test_receipt_pinned_key_and_tampered_record(self):
        self.init()
        self.record()
        key, pub = self.work / "test.key", self.work / "test.pub"
        record = self.repo / "research/runs/i37-s11-a1.json"
        sig = self.repo / "research/receipts/i37-s11-a1.sig"
        sig.parent.mkdir()

        def openssl(*args):
            subprocess.run(["openssl", *args], check=True, capture_output=True)

        openssl("genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256", "-out", key)
        openssl("pkey", "-in", key, "-pubout", "-out", pub)
        self.cli("verify", record.stem, exit_code=1)
        openssl("dgst", "-sha256", "-sign", key, "-out", sig, record)
        self.assertEqual(self.cli("verify", record.stem, exit_code=1)["receipt"], "unchecked")
        fake = self.repo / "fake.pem"
        shutil.copyfile(pub, fake)
        self.cli("verify", record.stem, "--trusted-key", str(fake), exit_code=2)
        self.assertEqual(
            self.cli("verify", record.stem, "--trusted-key", str(pub))["receipt"], "signature-valid"
        )
        self.assertEqual(
            self.cli("compare", "--trusted-key", str(pub))["excluded_by_receipt"], ["i37-s12-a1"]
        )
        record.write_text(record.read_text().replace("73.0", "99.0"))
        self.cli("verify", record.stem, "--trusted-key", str(pub), exit_code=2)

    def test_handoff_fresh_clone(self):
        fresh = build(self.work / "demo")
        self.assertFalse((fresh / ".research-local").exists())
        self.assertTrue((fresh / "research/archive/prs/41.md").exists())

    def test_handoff_draft(self):
        self.init()
        self.record()
        body = ar.handoff(self.rows, self.project.policy(), 37)
        for field in ("job-4", "OOM", SHA, "results", "external"):
            self.assertIn(field, body)
        self.assertTrue((self.repo / "research/runs/i37-s11-a1.json").exists())
        self.assertEqual(json.loads((PLUGIN / "templates/run.json").read_text()), self.rows[0])

    def test_host_files(self):
        for path in ("plugin.json", ".claude-plugin/plugin.json"):
            self.assertEqual(json.loads((PLUGIN / path).read_text())["name"], "autoresearch")
        for name in ("research", "experiment", "memory", "verify"):
            skill = PLUGIN / "skills" / name / "SKILL.md"
            self.assertIn(f"name: {name}\n", skill.read_text())


if __name__ == "__main__":
    unittest.main()
