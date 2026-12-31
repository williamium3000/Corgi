"""Regression tests for collaboration, interrupted writes and misleading evidence."""

import fcntl
import json
import os
import subprocess
import sys
import unittest
from unittest.mock import patch

import test_research as fixtures
from claude_hook import reply


class Handoff(unittest.TestCase):
    setUp = fixtures.TestProject.setUp
    init = fixtures.TestProject.init
    cli = fixtures.TestProject.cli
    record = fixtures.TestProject.record
    sync = fixtures.TestProject.sync

    def test_live_sync_does_not_block_local_handoff_while_awaiting_network(self):
        self.init()

        def fetch(*args):
            # A second process must be able to record an external job while gh waits.
            fd = os.open(self.repo, os.O_RDONLY)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                os.close(fd)
            return self.data

        with patch.object(fixtures.ar, "github", side_effect=fetch):
            self.cli("sync", "--repo", self.data["repo"])
        self.assertTrue(self.cli("check")["ok"])

    def test_sync_aborts_if_checkout_changes_during_network_read(self):
        self.init()

        def fetch(*args):
            subprocess.run(
                ["git", "-C", self.repo, "symbolic-ref", "HEAD", "refs/heads/elsewhere"], check=True
            )
            return self.data

        with patch.object(fixtures.ar, "github", side_effect=fetch):
            self.cli("sync", "--repo", self.data["repo"], exit_code=2)
        self.assertFalse((self.repo / "research/archive/issues/37.md").exists())

    def test_authoritative_newer_comment_deletion_is_applied(self):
        self.init()
        self.sync()
        thread = self.data["threads"][0]
        thread["comments"].pop()
        thread["issue"].update(comments=1, updated_at="2026-01-05T01:02:03Z")
        self.sync()
        self.assertNotIn("OOM", self.project.read("research/archive/issues/37.md"))

    def test_uncommitted_new_record_during_network_is_preserved(self):
        self.init()

        def fetch(*args):
            subprocess.run(
                [
                    sys.executable,
                    fixtures.PLUGIN / "scripts/ar.py",
                    "--root",
                    self.repo,
                    "record",
                    "-",
                ],
                text=True,
                input=json.dumps(self.rows),
                stdout=subprocess.DEVNULL,
                timeout=5,
                check=True,
            )
            return self.data

        with patch.object(fixtures.ar, "github", side_effect=fetch):
            self.cli("sync", "--repo", self.data["repo"])
        self.assertTrue(self.cli("resume")["run_index_current"])
        self.assertEqual(self.cli("search", "job-4")["matches"][0]["run_id"], "i37-s13-a2")

    def test_same_second_snapshot_cannot_drop_a_review(self):
        self.init()
        self.sync()
        self.data["threads"][1]["reviews"] = []
        self.cli("sync", "--snapshot", "-", payload=self.data, exit_code=2)
        self.assertIn("missing third seed", self.project.read("research/archive/prs/41.md"))

    def test_updated_thread_with_stale_comment_preserves_newer_text(self):
        self.init()
        c = self.data["threads"][0]["comments"][0]
        c.update(updated_at="2026-01-02T00:00:00Z", body="Please wait, training is active.")
        self.sync()
        c.update(updated_at="2026-01-01T00:00:00Z", body="Earlier message")
        self.data["threads"][0]["issue"]["updated_at"] = "2026-01-03T00:00:00Z"
        self.cli("sync", "--snapshot", "-", payload=self.data, exit_code=2)
        self.assertIn("Please wait", self.project.read("research/archive/issues/37.md"))

    def test_pr_commit_count_cannot_mask_duplicate_page(self):
        self.init()
        thread = self.data["threads"][1]
        thread["pr"]["commits"] = 2
        thread["commits"] *= 2
        self.cli("sync", "--snapshot", "-", payload=self.data, exit_code=2)
        self.assertFalse((self.repo / "research/archive/prs/41.md").exists())

    def test_inconsistent_seed_does_not_enter_statistics(self):
        self.init()
        self.record(dict(self.rows[0], command="python train.py --seed 12"), exit_code=2)
        self.assertEqual(self.cli("resume")["total_runs"], 0)

    def test_alias_seed_flag_does_not_duplicate_an_active_job(self):
        self.init()
        row = dict(self.rows[0], status="running", command="train --seed 11")
        del row["value"]
        self.record(row)
        self.record(
            dict(row, run_id="alias", job_id="job-51", command="train --seed=11"), exit_code=2
        )
        self.assertEqual(self.cli("resume")["active_count"], 1)

    def test_ambiguous_seed_not_resurrected_by_receipt_filter(self):
        self.init()
        a = self.rows[0]
        b = dict(a, run_id="copy", job_id="rerun", value=57, replicate_of=a["run_id"])
        self.record([a, b])
        with patch.object(
            fixtures.ar,
            "verify",
            side_effect=lambda p, r, k: (
                "signature-valid" if r["run_id"] == a["run_id"] else "reported"
            ),
        ):
            result = self.cli("compare", "--trusted-key", "test-key")
        self.assertEqual(result["excluded_by_receipt"], ["copy"])
        method = result["groups"][0]["methods"][0]
        self.assertEqual(method["ambiguous_seeds"], [11])
        self.assertEqual(method["n"], 0)

    def test_same_id_status_change_is_visible_after_git_merge(self):
        self.init()
        self.record()
        pending = self.rows[-1]
        path = self.repo / "research/runs" / (pending["run_id"] + ".json")
        path.write_text(json.dumps(dict(pending, status="failed", reason="OOM")))
        state = self.cli("resume")
        self.assertFalse(state["run_index_current"])
        self.assertEqual(state["active_count"], 0)
        self.cli("search", "job-4", exit_code=2)
        self.cli("sync", "--offline")
        self.assertTrue(self.cli("resume")["run_index_current"])
        self.assertEqual(self.cli("search", "job-4")["matches"][0]["status"], "failed")

    def test_git_ignored_research_files_are_visible_to_the_agent(self):
        self.init()
        (self.repo / ".gitignore").write_text("/.research-local/\nresearch/\n")
        result = self.cli("check", "--git", exit_code=1)
        self.assertIn("research/README.md", str(result["problems"]))
        self.assertIn("research/README.md", self.cli("resume")["ignored_sample"])

    def test_check_reports_missing_handoff_documents(self):
        self.init()
        (self.repo / "research/findings.md").unlink()
        result = self.cli("check", exit_code=1)
        self.assertIn("findings.md", str(result["problems"]))

    def test_pending_write_is_bound_to_the_initial_branch(self):
        self.init()
        with (
            patch("ar_store.os.replace", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.project.write({"research/findings.md": "Notes on main"})

        def switch(name):
            subprocess.run(
                ["git", "-C", str(self.repo), "symbolic-ref", "HEAD", "refs/heads/" + name],
                check=True,
            )

        switch("collaborator")
        self.cli("repair", "--apply", exit_code=2)
        self.assertNotEqual(self.project.read("research/findings.md"), "Notes on main")
        switch("main")
        self.cli("repair", "--apply")
        self.assertEqual(self.project.read("research/findings.md"), "Notes on main")

    def test_repair_rechecks_late_edits_before_each_installation(self):
        self.init()
        with (
            patch("ar_store.os.replace", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.project.write(
                {"research/findings.md": "First change", "AGENTS.md": "Second change"}
            )
        replace = os.replace

        def concurrent_edit(src, dest):
            replace(src, dest)
            if dest.name == "findings.md":
                (self.repo / "AGENTS.md").write_text("New collaborator notes")

        with patch("ar_store.os.replace", side_effect=concurrent_edit):
            self.cli("repair", "--apply", exit_code=2)
        self.assertEqual(self.project.read("AGENTS.md"), "New collaborator notes")

    def test_session_start_warns_the_model_of_incomplete_write(self):
        self.init()
        with (
            patch("ar_store.os.replace", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.project.write({"research/findings.md": "Interrupted"})
        event = reply({"cwd": str(self.repo), "hook_event_name": "SessionStart"})
        self.assertIn("repair", event["hookSpecificOutput"]["additionalContext"])
        self.assertIn("systemMessage", event)

    def test_unmapped_artifacts_have_no_positive_verification(self):
        self.init()
        self.record(self.rows[0])
        report = self.cli("artifacts", "--issue", "37")
        self.assertIsNone(report["ok"])
        self.assertEqual(report["uninspected"], len(report["artifacts"]))

    def test_paused_policy_with_indented_lines_cannot_be_silently_overridden(self):
        self.init()
        home = self.repo / "research/README.md"
        home.write_text(home.read_text().replace("Paused: no", "  Paused: yes"))
        self.init()
        self.assertEqual(self.cli("resume")["policy"]["paused"], "yes")
        self.assertNotIn("Paused: no", home.read_text())

    def test_no_evaluator_label_digest_in_a_shared_run(self):
        self.init()
        self.record(dict(self.rows[0], private_labels_sha256="e" * 64), exit_code=2)
        self.assertFalse((self.repo / "research/runs").exists())
