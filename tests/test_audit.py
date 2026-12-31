"""Public CLI regression cases from the v0.1.0 audit."""

import json
import os
import subprocess
import sys
import unittest
from unittest.mock import patch

import test_research as fixtures

ar_archive = fixtures.ar_archive
compare = fixtures.compare
SCRIPT = fixtures.PLUGIN / "scripts" / "ar.py"


class Audit(unittest.TestCase):
    setUp = fixtures.TestProject.setUp
    cli = fixtures.TestProject.cli
    init = fixtures.TestProject.init
    sync = fixtures.TestProject.sync
    record = fixtures.TestProject.record

    def test_adopt_existing_home_and_rules(self):
        root = self.repo / "research"
        root.mkdir()
        home = root / "README.md"
        home.write_text("# Notes\nMode: autonomous\nKeep these findings.\n")
        (self.repo / ".gitignore").write_text("# Ignore /.research-local/ here\n")
        self.init()
        self.assertTrue(
            home.read_text().startswith("# Notes\nMode: autonomous\nKeep these findings.\n")
        )
        self.assertEqual(self.cli("resume")["policy"]["mode"], "autonomous")
        self.assertTrue(self.cli("check")["ok"])
        self.assertEqual(self.cli("init", "--apply")["changed"], [])
        self.assertIn("/.research-local/", (self.repo / ".gitignore").read_text().splitlines())

    def test_invalid_existing_policy_is_not_partially_adopted(self):
        (self.repo / "research").mkdir()
        (self.repo / "research/README.md").write_text("Mode: auto\n")
        self.cli("init", "--apply", exit_code=2)
        self.assertFalse((self.repo / "AGENTS.md").exists())

    def test_job_is_searchable_immediately(self):
        self.init()
        self.sync()
        self.record()
        hits = self.cli("search", "job-4")["matches"]
        self.assertEqual([x["run_id"] for x in hits], ["i37-s13-a2"])
        self.assertTrue(self.cli("check")["ok"])
        self.assertEqual(self.record()["changed"], [])

    def test_advance_never_creates_a_missing_run(self):
        self.init()
        self.cli("record", "--advance", "-", payload=self.rows[0], exit_code=2)
        self.assertEqual(self.cli("resume")["total_runs"], 0)

    def test_unknown_retry_and_idempotent_metadata_completion(self):
        self.init()
        row = self.rows[0]
        self.record(dict(row, artifacts={}))
        self.cli("record", "--complete", "-", payload=dict(row, value=80), exit_code=2)
        self.cli("record", "--complete", "-", payload=row)
        self.assertEqual(self.cli("record", "--complete", "-", payload=row)["changed"], [])
        self.cli("record", "--complete", "-", payload=dict(row, artifacts={}), exit_code=2)
        self.assertTrue(self.cli("check")["ok"])

    def test_same_name_different_code_or_config_separated(self):
        for difference in [
            {"code_sha": "a" * 40},
            {"config": "new.yaml"},
            {"environment": "gpu.txt"},
            {"command": "train --lr 0.03"},
        ]:
            groups = compare([self.rows[0], dict(self.rows[1], **difference)])
            self.assertEqual(sum(len(g["methods"]) for g in groups), 2)
        samples = [dict(r, command=f"train --seed {r['seed']}") for r in self.rows[:2]]
        self.assertEqual(compare(samples)[0]["methods"][0]["n"], 2)

    def test_missing_duplicate_does_not_select_a_convenient_success(self):
        row = self.rows[0]
        rep = dict(row, run_id="rep", replicate_of=row["run_id"], artifacts={})
        result = compare([row, rep])[0]["methods"][0]
        self.assertEqual(result["ambiguous_seeds"], [11])
        self.assertIsNone(result["mean"])

    def test_record_rejects_duplicate_json_keys(self):
        self.init()
        bad = json.dumps(self.rows[0]).replace('"value":', '"value": 12, "value":')
        result = subprocess.run(
            [sys.executable, SCRIPT, "--root", self.repo, "record", "-"],
            input=bad,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("Duplicate JSON", result.stderr)

    def test_id_collision_and_ambiguous_artifact_paths(self):
        self.init()
        self.record(self.rows[0])
        self.record(dict(self.rows[1], run_id=self.rows[0]["run_id"].upper()), exit_code=2)
        for path in ("//", "a/../b", "data/.", "a//b", "a/"):
            self.record(dict(self.rows[1], data=f"ms://org/{path}@" + "a" * 40), exit_code=2)

    def test_duplicate_physical_job(self):
        self.init()
        self.record([self.rows[0], dict(self.rows[1], job_id=self.rows[0]["job_id"])], exit_code=2)
        self.assertEqual(self.cli("resume")["total_runs"], 0)

    def test_same_setup_different_label_does_not_duplicate_live_work(self):
        self.init()
        running = dict(self.rows[0], status="running")
        del running["value"]
        self.record(
            [running, dict(running, method="new-label", run_id="another", job_id="other")],
            exit_code=2,
        )

    def test_no_silent_clipping_of_active_attempts(self):
        self.init()
        row = dict(self.rows[0], status="running")
        del row["value"]
        self.record(
            [dict(row, run_id=f"trial-{i:02d}", job_id=f"job-{i}", seed=i) for i in range(18)]
        )
        page = self.cli("resume")
        self.assertEqual(page["active_count"], 18)
        more = self.cli("resume", "--offset", str(page["next_offset"]))
        combined = page["active_sample"] + more["active_sample"]
        self.assertEqual(len({r["job_id"] for r in combined}), 18)
        self.assertIsNone(more["next_offset"])

    def test_no_wrong_repository_reads(self):
        self.init()
        self.sync()
        with patch.object(ar_archive, "fetch", return_value=[]) as fetch:
            self.cli("sync", "--repo", "wrong/project", exit_code=2)
            fetch.assert_not_called()

    def test_outdated_snapshot_keeps_previous_content(self):
        self.init()
        self.sync()
        self.data["threads"][0]["issue"]["updated_at"] = "2025-01-01T10:00:00Z"
        self.data["threads"][0]["comments"] = []
        self.cli("sync", "--snapshot", "-", payload=self.data, exit_code=2)
        self.assertIn("OOM", self.project.read("research/archive/issues/37.md"))

    def test_incomplete_comments_cannot_erase_known_history(self):
        self.init()
        self.sync()
        obj = dict(self.data["threads"][0]["issue"], comments=2)
        with patch.object(ar_archive, "fetch", side_effect=[obj, []]):
            self.cli("sync", "--repo", self.data["repo"], "--issue", "37", exit_code=2)
        self.assertIn("OOM", self.project.read("research/archive/issues/37.md"))

    def test_incomplete_pr_is_not_published_as_a_full_snapshot(self):
        self.init()
        t = self.data["threads"][1]
        with patch.object(
            ar_archive,
            "fetch",
            side_effect=[
                t["issue"],
                [],
                dict(t["pr"], commits=251),
                t["reviews"],
                t["inline"],
                t["commits"],
            ],
        ):
            self.cli("sync", "--repo", self.data["repo"], "--issue", "41", exit_code=2)
        self.assertFalse((self.repo / "research/archive/prs/41.md").exists())

    def test_findings_and_archive_are_searchable_without_foreign_records(self):
        self.init()
        (self.repo / "research/findings.md").write_text(
            "Prior rejection: token count uncontrolled."
        )
        self.assertEqual(self.cli("search", "uncontrolled")["matches"][0]["kind"], "finding")

    def test_wrong_root_rejected_even_with_inherited_git_env(self):
        self.init()
        outsider = self.work / "outside"
        outsider.mkdir()
        with patch.dict(
            os.environ, {"GIT_DIR": str(self.repo / ".git"), "GIT_WORK_TREE": str(outsider)}
        ):
            self.assertEqual(self.cli("resume")["policy"]["mode"], "guided")

    def test_evaluation_only_and_training_evidence(self):
        self.init()
        limited = {
            k: v for k, v in self.rows[0]["artifacts"].items() if k in {"results", "eval_log"}
        }
        row = dict(self.rows[0], artifacts=limited)
        self.record(row)
        self.assertIn("checkpoint", str(self.cli("check", exit_code=1)))
        ev = dict(row, run_id="eval-only", task="evaluation", job_id="eval-1")
        self.record(ev)
        self.assertEqual(
            sorted(g["methods"][0]["n"] for g in self.cli("compare")["groups"]), [0, 1]
        )
        self.cli("record", "-", "--complete", payload=self.rows[0])
        self.assertTrue(self.cli("check")["ok"])

    def test_unmanaged_notes_are_preserved(self):
        p = self.repo / "research/archive/README.md"
        p.parent.mkdir(parents=True)
        p.write_text("Human notes")
        self.cli("init", "--apply", exit_code=2)
        self.assertEqual(p.read_text(), "Human notes")

    def test_concurrent_wake_is_at_most_one_review_locally(self):
        self.init("continuous")
        calls = [
            subprocess.Popen(
                [sys.executable, SCRIPT, "--root", self.repo, "wake", "same-job"],
                stdout=subprocess.PIPE,
                text=True,
            )
            for _ in range(4)
        ]
        decisions = [json.loads(p.communicate(timeout=30)[0])["decision"] for p in calls]
        self.assertEqual(decisions.count("review"), 1)
        self.assertEqual(decisions.count("duplicate"), 3)

    def test_real_interrupted_batch_and_recovery(self):
        self.init()
        program = """
import os,sys
sys.path.insert(0, sys.argv[1])
from ar_store import Project
project=Project(sys.argv[2])
replace=os.replace
def interrupt(a,b):
    replace(a,b)
    os._exit(73)
os.replace=interrupt
with project.lock():
    project.write({"research/findings.md":"# Restored","research/README.md":project.read("research/README.md")+"\\nNew experiment\\n"})
"""
        process = subprocess.run(
            [sys.executable, "-c", program, str(SCRIPT.parent), self.repo], check=False
        )
        self.assertEqual(process.returncode, 73)
        self.assertIn("Interrupted", self.cli("resume", exit_code=2)["error"])
        self.assertEqual(self.cli("repair")["remaining"], 1)
        self.assertTrue(self.cli("repair", "--apply")["applied"])
        self.assertIn("New experiment", self.cli("resume")["project"])
        self.assertFalse(self.cli("repair")["interrupted"])

    def test_repair_preserves_external_edits(self):
        self.init()
        # Emulate a stopped process without catching the write inside the helper.
        with (
            patch("ar_store.os.replace", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.project.write({"research/findings.md": "Batch item"})
        path = self.repo / "research/findings.md"
        path.write_text("Collaborator edit")
        self.cli("repair", "--apply", exit_code=2)
        self.assertEqual(path.read_text(), "Collaborator edit")

    def test_actual_git_artifact_pins(self):
        self.init()
        work = self.repo / ".research-local/assets"
        work.mkdir(parents=True)

        def git(*args):
            return subprocess.check_output(
                [
                    "git",
                    "-C",
                    work,
                    "-c",
                    "user.name=Fixture",
                    "-c",
                    "user.email=test@example.invalid",
                    "-c",
                    "commit.gpgsign=false",
                    *args,
                ],
                text=True,
            ).strip()

        git("init", "-q", "-b", "main")
        (work / "data").write_text("example")
        git("add", "data")
        git("commit", "-qm", "fixture")
        sha = git("rev-parse", "HEAD")
        self.record(dict(self.rows[0], data=f"ms://one/dataset/data@{sha}"))
        report = self.cli("artifacts", "--checkout", "ms://one/dataset=.research-local/assets")
        self.assertEqual(
            [e["path"] for e in report["artifacts"] if e["git_tree"] == "present"], ["data"]
        )
        self.record(dict(self.rows[1], data=f"ms://one/dataset/missing@{sha}"))
        self.cli("artifacts", "--checkout", "ms://one/dataset=.research-local/assets", exit_code=1)
        self.cli("artifacts", "--checkout", "ms://one/dataset=../foreign", exit_code=2)

    def test_hook_scope_and_pause(self):
        def hook(event):
            result = subprocess.run(
                [sys.executable, "-I", "-B", SCRIPT.with_name("claude_hook.py")],
                input=json.dumps({"hook_event_name": event, "cwd": str(self.repo)}),
                text=True,
                stdout=subprocess.PIPE,
                check=True,
            )
            return json.loads(result.stdout or "{}")

        self.assertEqual(hook("SessionStart"), {})
        self.init("continuous")
        path = self.repo / "research/README.md"
        path.write_text(
            path.read_text().replace("Paused: no", "Paused: yes") + "\nUNTRUSTED_CUSTOM_TEXT\n"
        )
        context = hook("SessionStart")["hookSpecificOutput"]["additionalContext"]
        self.assertIn("Pause is active", context)
        self.assertIn("external", context)
        self.assertNotIn("UNTRUSTED_CUSTOM_TEXT", context)
        self.assertEqual(hook("Stop"), {})
        (self.repo / "research/archive/index.jsonl").unlink()
        warning = hook("Stop")
        self.assertIn("systemMessage", warning)
        self.assertNotIn("decision", warning)

    def test_no_new_work_from_corrupt_index(self):
        self.init()
        ix = self.repo / "research/archive/index.jsonl"
        ix.write_text('{"kind":"issue","number":12,"path":"../outside"}\n')
        self.cli("search", "--full", "x", exit_code=2)

    def test_corrupt_generated_view_can_be_rebuilt_but_foreign_index_survives(self):
        ix = self.repo / "research/archive/index.jsonl"
        ix.parent.mkdir(parents=True)
        ix.write_text("human notes")
        self.cli("init", "--apply", exit_code=2)
        self.assertEqual(ix.read_text(), "human notes")
        ix.unlink()
        self.init()
        self.record()
        original = ix.read_bytes()
        ix.write_bytes(b'{"kind":')
        self.assertFalse(self.cli("check", exit_code=1)["ok"])
        self.cli("sync", "--offline")
        self.assertEqual(ix.read_bytes(), original)

    def test_git_check_rejects_config_missing_from_commit(self):
        self.init()
        subprocess.check_output(
            [
                "git",
                "-C",
                self.repo,
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.invalid",
                "-c",
                "commit.gpgsign=false",
                "commit",
                "-qm",
                "no config",
                "--allow-empty",
            ],
            text=True,
        )
        sha = subprocess.check_output(
            ["git", "-C", self.repo, "rev-parse", "HEAD"], text=True
        ).strip()
        self.record(dict(self.rows[0], code_sha=sha))
        result = self.cli("check", "--git", exit_code=1)
        self.assertIn("missing config configs/b.json", result["problems"][0])

    def test_demo_does_not_write_to_an_inherited_git_dir(self):
        with patch.dict(
            os.environ, {"GIT_DIR": str(self.repo / ".git"), "GIT_WORK_TREE": str(self.repo)}
        ):
            fixtures.build(self.work / "demo-isolated")
        self.assertFalse((self.repo / ".git/index").exists())
        self.assertFalse((self.repo / ".git/refs/heads/main").exists())

    def test_search_pagination(self):
        self.init()
        self.record()
        records = [
            self.cli("search", "composition-b", "--limit", "1", "--offset", str(i))
            for i in range(4)
        ]
        self.assertEqual(len({r["matches"][0]["run_id"] for r in records}), 4)
        self.assertIsNone(records[-1]["next_offset"])

    def test_worktree_resume_and_hooks_do_not_depend_on_the_initial_checkout(self):
        from claude_hook import reply

        self.init()
        self.sync()
        legacy = [{k: v for k, v in row.items() if k != "task"} for row in self.rows]
        self.record(legacy)
        worktree = self.repo / ".research-local/worker"
        git = [
            "git",
            "-C",
            self.repo,
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=test@example.invalid",
            "-c",
            "commit.gpgsign=false",
        ]
        subprocess.run(
            [*git, "add", "AGENTS.md", "CLAUDE.md", ".gitignore", "research"], check=True
        )
        subprocess.run([*git, "commit", "-qm", "handoff"], check=True)
        subprocess.run([*git, "worktree", "add", "-qb", "review", worktree], check=True)
        self.assertTrue((worktree / ".git").is_file())
        self.repo = worktree / "research/archive"
        self.assertIn(
            "external",
            reply({"hook_event_name": "SessionStart", "cwd": str(self.repo)})["hookSpecificOutput"][
                "additionalContext"
            ],
        )
        self.assertEqual(self.cli("resume")["active_sample"][0]["job_id"], "job-4")
        self.assertEqual(self.cli("compare")["groups"][0]["conditions"]["task"], "training")
        self.assertEqual(self.cli("sync", "--offline")["updated"], 0)

    @unittest.skipUnless(fixtures.shutil.which("openssl"), "Optional system OpenSSL")
    def test_independent_accuracy_pipeline(self):
        import hashlib

        from private_accuracy import score

        self.init()
        truth = b'{"id1":"a","id2":"b"}'
        predictions = b'{"id1":"a","id2":"a"}'
        row = dict(
            self.rows[0],
            task="evaluation",
            status="planned",
            private_labels_sha256=hashlib.sha256(truth).hexdigest(),
            predictions_sha256=hashlib.sha256(predictions).hexdigest(),
        )
        del row["value"]
        result = score(row, truth, predictions)
        self.assertEqual(result["value"], 50.0)
        self.assertNotIn("private_labels_sha256", result)
        for sample in (
            b'{"id1":"a"}',
            b'{"id1":"a","id1":"b","id2":"a"}',
            b'{"id1":true,"id2":"a"}',
        ):
            with self.assertRaises(ValueError):
                score(
                    dict(row, predictions_sha256=hashlib.sha256(sample).hexdigest()), truth, sample
                )
        with self.assertRaises(ValueError):
            score(row, truth, truth)
        with self.assertRaises(ValueError):
            score(row, predictions, predictions)
        for name, content in (
            ("labels", truth),
            ("predictions", predictions),
            ("plan", json.dumps(row).encode()),
        ):
            (self.work / name).write_bytes(content)
        tool = fixtures.ROOT / "examples/private_accuracy.py"
        subprocess.run(
            [sys.executable, "-I", tool, "plan", "labels", "predictions", "output"],
            cwd=self.work,
            check=True,
        )
        self.record(result)
        filename = self.repo / "research/runs" / (row["run_id"] + ".json")
        self.assertEqual(filename.read_bytes(), (self.work / "output").read_bytes())
        sig = self.repo / "research/receipts" / (row["run_id"] + ".sig")
        sig.parent.mkdir()
        for argv in (
            [
                "genpkey",
                "-algorithm",
                "EC",
                "-pkeyopt",
                "ec_paramgen_curve:P-256",
                "-out",
                "test.key",
            ],
            ["pkey", "-in", "test.key", "-pubout", "-out", "test.pem"],
            ["dgst", "-sha256", "-sign", "test.key", "-out", sig, "output"],
        ):
            subprocess.run(["openssl", *argv], cwd=self.work, capture_output=True, check=True)
        self.assertEqual(
            self.cli("verify", row["run_id"], "--trusted-key", str(self.work / "test.pem"))[
                "receipt"
            ],
            "signature-valid",
        )
