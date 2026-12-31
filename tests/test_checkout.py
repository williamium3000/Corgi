"""Regression tests using the real Git index, separate branches and partial checkouts."""

import json
import subprocess
import unittest
from unittest.mock import patch

import test_research as fixtures


class Checkout(unittest.TestCase):
    setUp = fixtures.TestProject.setUp
    init = fixtures.TestProject.init
    cli = fixtures.TestProject.cli
    record = fixtures.TestProject.record
    sync = fixtures.TestProject.sync

    def git(self, *args, conflict=False):
        proc = subprocess.run(
            [
                "git",
                "-C",
                self.repo,
                "-c",
                "user.name=QA",
                "-c",
                "user.email=qa@example.invalid",
                "-c",
                "commit.gpgsign=false",
                "-c",
                "core.hooksPath=/dev/null",
                *args,
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, int(conflict), (args, proc.stdout, proc.stderr))
        return proc.stdout.strip()

    def commit(self, name):
        self.git("add", "-A")
        self.git("commit", "-qm", name)
        return self.git("rev-parse", "HEAD")

    def setup_evidence(self):
        self.init("continuous")
        config = self.repo / "configs/b.json"
        config.parent.mkdir()
        config.write_text("{}")
        sha = self.commit("baseline")
        for row in self.rows:
            row["code_sha"] = sha
        self.sync()
        self.record()
        self.commit("experiment handoff")
        self.assertTrue(self.cli("check", "--git")["ok"])

    def test_sparse_clone_cannot_erase_live_jobs(self):
        self.setup_evidence()
        ix = self.repo / "research/archive/index.jsonl"
        original = ix.read_bytes()
        self.git("sparse-checkout", "set", "research/archive", "configs")
        self.assertFalse((self.repo / "research/runs").exists())
        self.cli("sync", "--offline", exit_code=2)
        self.assertEqual(ix.read_bytes(), original)
        self.assertIn("research/runs", self.cli("resume", exit_code=2)["error"])
        self.cli("wake", "fresh", exit_code=2)
        self.cli("compare", exit_code=2)
        self.assertFalse(self.cli("check", "--git", exit_code=1)["ok"])
        self.git("sparse-checkout", "disable")
        self.assertEqual(self.cli("resume")["active_count"], 1)
        self.assertEqual(self.cli("wake", "fresh")["decision"], "review")

    def test_local_missing_attempt_cannot_be_mistaken_for_new_work(self):
        self.setup_evidence()
        path = "research/runs/i37-s13-a2.json"
        (self.repo / path).unlink()
        self.record(dict(self.rows[-1], run_id="new-job", job_id="job-5"), exit_code=2)
        self.assertFalse((self.repo / "research/runs/new-job.json").exists())
        self.git("restore", "--", path)
        self.assertTrue(self.cli("check", "--git")["ok"])

    def test_missing_snapshot_source_cannot_retarget_archive(self):
        self.setup_evidence()
        (self.repo / "research/archive/source.json").unlink()
        self.cli(
            "sync", "--snapshot", "-", payload={"repo": "other/owner", "threads": []}, exit_code=2
        )
        self.assertFalse((self.repo / "research/archive/source.json").exists())

    def test_generated_index_merge_and_fresh_clone(self):
        self.setup_evidence()
        for branch, seed in [("collaborator", 25), ("main", 26)]:
            if branch == "main":
                self.git("switch", "-q", "main")
            else:
                self.git("switch", "-qc", branch)
            self.record(
                {
                    k: v
                    for k, v in dict(
                        self.rows[-1], run_id=f"new{seed}", seed=seed, job_id=f"job-{seed}"
                    ).items()
                    if k != "retry_of"
                }
            )
            self.commit(branch)
        self.git("merge", "--no-edit", "collaborator", conflict=True)
        self.assertIn("index.jsonl", self.git("ls-files", "-u"))
        self.cli("sync", "--offline")
        self.assertIn("index.jsonl", self.git("ls-files", "-u"))
        self.assertIn("index.jsonl", str(self.cli("check", "--git", exit_code=1)["problems"]))
        self.commit("merge collaborators")
        target = self.work / "review copy"
        self.git("clone", "--no-local", "-q", str(self.repo), str(target))
        self.repo = target
        self.assertTrue(self.cli("check", "--git")["ok"])
        self.assertEqual(
            {r["job_id"] for r in self.cli("resume")["active_sample"]},
            {"job-4", "job-25", "job-26"},
        )

    def test_conflicting_project_goals_do_not_authorize_continuation(self):
        self.setup_evidence()
        note = self.repo / "research/README.md"
        for branch in ["colleague", "main"]:
            if branch == "main":
                self.git("switch", "-q", branch)
            else:
                self.git("switch", "-qc", branch)
            note.write_text(note.read_text() + f"\nGoal from {branch}\n")
            self.commit(branch)
        self.git("merge", "--no-edit", "colleague", conflict=True)
        self.cli("wake", "goal-event", exit_code=2)
        self.cli("sync", "--offline", exit_code=2)
        self.assertIn("<<<<<<<", note.read_text())

    def test_rebuild_deleted_derived_file_is_still_allowed(self):
        self.setup_evidence()
        ix = self.repo / "research/archive/index.jsonl"
        before = ix.read_bytes()
        ix.unlink()
        self.cli("sync", "--offline")
        self.assertEqual(ix.read_bytes(), before)
        self.assertTrue(self.cli("check", "--git")["ok"])

    def test_check_requires_config_file_not_symlink(self):
        self.init()
        config = self.repo / "configs/b.json"
        config.parent.mkdir()
        config.symlink_to("unavailable.json")
        self.record(dict(self.rows[0], code_sha=self.commit("dangling symlink")))
        self.assertIn("config", str(self.cli("check", "--git", exit_code=1)["problems"]))

    def test_invalid_config_cannot_become_shared_metadata(self):
        self.init()
        for config in [
            "../my-project/params.yaml",
            "/home/user/params.yaml",
            "configs/../../params.yaml",
        ]:
            with self.subTest(config=config):
                self.record(dict(self.rows[0], config=config), exit_code=2)

    def test_secret_like_input_rejected_before_writing_any_record(self):
        self.init()
        secret = "hf_" + "A" * 32
        for extra in [
            {"command": "train --access-token " + secret},
            {"source": "https://example.invalid/results?X-Amz-Signature=simulated"},
            {"notes": "Bearer " + "a" * 24},
        ]:
            with self.subTest(field=next(iter(extra))):
                failure = self.record([self.rows[0], dict(self.rows[1], **extra)], exit_code=2)
                self.assertNotIn(secret, json.dumps(failure))
                self.assertEqual(self.cli("resume")["total_runs"], 0)

    def test_missing_archive_source_detected_even_before_a_commit(self):
        self.init()
        self.sync()
        p = self.repo / "research/archive/source.json"
        p.unlink()
        self.cli(
            "sync",
            "--snapshot",
            "-",
            payload={"repo": "different/archive", "threads": []},
            exit_code=2,
        )
        self.assertFalse(p.exists())

    def test_inconsistent_issue_type_does_not_make_duplicate_id(self):
        self.init()
        self.sync()
        self.data["threads"][1]["issue"]["number"] = 37
        self.cli("sync", "--snapshot", "-", payload=self.data, exit_code=2)
        self.assertFalse((self.repo / "research/archive/prs/37.md").exists())

    def test_same_id_batch_cannot_drop_an_intermediate_update(self):
        self.init()
        row = dict(self.rows[-1], status="planned")
        del row["retry_of"], row["job_id"]
        self.record(row)
        running = dict(row, status="running", job_id="job-4")
        failed = dict(running, status="failed", reason="OOM")
        self.cli("record", "--advance", "-", payload=[running, failed], exit_code=2)
        self.assertEqual(self.cli("resume")["active_sample"][0]["status"], "planned")

    def test_init_keeps_edits_made_during_index_preparation(self):
        entry = self.repo / "AGENTS.md"
        entry.write_text("Original note\n")
        real = fixtures.ar.index

        def editing(*args):
            entry.write_text("Original note\nNew human instruction\n")
            return real(*args)

        with patch.object(fixtures.ar, "index", side_effect=editing):
            self.cli("init", "--apply", exit_code=2)
        self.assertEqual(entry.read_text(), "Original note\nNew human instruction\n")
        self.assertFalse((self.repo / "research/README.md").exists())

    def test_concurrent_manual_run_correction_survives_advance(self):
        self.init()
        self.record()
        active = self.rows[-1]
        path = self.repo / "research/runs" / (active["run_id"] + ".json")
        real = fixtures.ar.index

        def editing(*args):
            path.write_text(json.dumps(dict(active, summary="Job suspended by operator")))
            return real(*args)

        with patch.object(fixtures.ar, "index", side_effect=editing):
            self.cli(
                "record",
                "--advance",
                "-",
                payload=dict(active, status="failed", reason="OOM"),
                exit_code=2,
            )
        self.assertEqual(json.loads(path.read_text())["summary"], "Job suspended by operator")

    def test_new_attempt_cannot_overwrite_concurrent_creation(self):
        self.init()
        row = self.rows[0]
        path = self.repo / "research/runs" / (row["run_id"] + ".json")
        real = fixtures.ar.index

        def editing(*args):
            path.parent.mkdir(exist_ok=True)
            path.write_text(json.dumps(dict(row, value=51.0)))
            return real(*args)

        with patch.object(fixtures.ar, "index", side_effect=editing):
            self.record(row, exit_code=2)
        self.assertEqual(json.loads(path.read_text())["value"], 51.0)

    def test_ordinary_chinese_paths_and_commands_round_trip(self):
        self.init()
        conf = self.repo / "配置/方案 A.json"
        conf.parent.mkdir()
        conf.write_text("{}")
        row = dict(
            self.rows[0],
            config="./配置/方案 A.json",
            code_sha=self.commit("配置"),
            summary="保留原始试验",
        )
        self.record(row)
        self.assertTrue(self.cli("check", "--git")["ok"])
        self.assertEqual(self.cli("search", "保留原始试验")["matches"][0]["config"], row["config"])
