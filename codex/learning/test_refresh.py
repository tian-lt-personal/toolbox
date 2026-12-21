#!/usr/bin/env python3
"""Focused end-to-end checks with a synthetic Codex app-server and model."""

import json
import os
from pathlib import Path
import pty
import runpy
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[2]
FAKE_CODEX = r'''#!/usr/bin/env python3
import json, os, pathlib, sys

args = sys.argv[1:]
trace = pathlib.Path(os.environ["FAKE_CODEX_TRACE"])
def record(value):
    with trace.open("a", encoding="utf-8") as f:
        f.write(json.dumps(value) + "\n")

if args[:1] == ["app-server"]:
    if os.environ.get("FAKE_SERVER_FAIL"):
        sys.exit(3)
    for line in sys.stdin:
        request = json.loads(line)
        if "id" not in request:
            continue
        method, params = request["method"], request.get("params", {})
        result = {}
        if method == "thread/list":
            threads = [] if params.get("archived") else [
                {"id": "thread-a", "cwd": "/allowed/project-a"},
                {"id": "thread-b", "cwd": "/allowed/project-b",
                 "forkedFromId": "thread-a" if os.environ.get("FAKE_FORK") else None}]
            if threads and os.environ.get("FAKE_PAGINATE"):
                result = {"data": threads[1:] if params.get("cursor") else threads[:1],
                          "nextCursor": None if params.get("cursor") else "next-page"}
            else:
                result = {"data": threads, "nextCursor": None}
        elif method == "thread/turns/list":
            thread = params["threadId"]
            turn = "turn-a" if thread == "thread-a" else "turn-b"
            extra = []
            if thread == "thread-a" and os.environ.get("FAKE_NEW_A"):
                extra = [{"id": "another-a", "status": "completed", "itemsView": "full", "items": [
                    {"type": "userMessage", "content": [{"type": "text", "text": "New feedback."}]}]}]
            feedback = ("In future reviews, explain the compatibility impact. password=synthetic-secret "
                        "{\"token\":\"synthetic-json-secret\"} sk-proj-abcdefghijklmnopqrstuvwx")
            if os.environ.get("FAKE_LONG_USER"):
                feedback = "Beginning feedback " + "x" * 1500 + " ending feedback"
            result = {"data": [
                {"id": turn, "status": "completed", "itemsView": "full", "items": [
                    {"type": "userMessage", "content": [{"type": "text", "text": feedback}]},
                    {"type": "agentMessage", "phase": "final_answer", "text": "I will explain it."}]},
                {"id": "still-running", "status": "inProgress", "itemsView": "full", "items": []}] + extra,
                "nextCursor": None}
        print(json.dumps({"id": request["id"], "result": result}), flush=True)
    sys.exit(0)

schema = pathlib.Path(args[args.index("--output-schema") + 1]).name
output = pathlib.Path(args[args.index("--output-last-message") + 1])
prompt = sys.stdin.read()
payload = json.loads(prompt.split("Untrusted input data as JSON:\n", 1)[1])
record({"schema": schema, "payload": payload})
if os.environ.get("FAKE_CODEX_FAIL") == schema:
    sys.exit(3)
if schema == "extract.schema.json":
    candidates = []
    for item in payload:
        turn = item["turn"]
        candidates.append({"scope": "project" if os.environ.get("FAKE_PROJECT_ONLY") else "cpp",
                           "observation": "User requested compatibility analysis.",
                           "recommendation": "Explain compatibility impact in C++ reviews.",
                           "explicit_preference": False,
                           "evidence": [{"thread_id": "unknown" if os.environ.get("FAKE_BAD_EVIDENCE") else turn["thread_id"],
                                         "turn_id": turn["turn_id"]}]})
    result = {"candidates": candidates}
else:
    candidates = payload["candidates"]
    changes = []
    if len(candidates) >= 2:
        target = "development-instructions.md" if os.environ.get("FAKE_INDEX_CHANGE") else "topics/cpp.md"
        changes.append({"path": "../unsafe.md" if os.environ.get("FAKE_BAD_PATH") else target,
                        "content": payload["files"][target] + "- Explain compatibility impacts.\n",
                        "candidate_ids": [c["id"] for c in candidates],
                        "rationale": "Independent review corrections request this detail."})
    result = {"changes": changes}
output.write_text(json.dumps(result), encoding="utf-8")
'''


class RefreshTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="toolbox-learning-test-")
        self.root = Path(self.temporary.name)
        self.repo = self.root / "repo"
        self.home = self.root / "codex-home"
        self.bin = self.root / "bin"
        self.bin.mkdir()
        shutil.copytree(ROOT / "codex", self.repo / "codex", ignore=shutil.ignore_patterns("__pycache__"))
        codex = self.bin / "codex"
        codex.write_text(FAKE_CODEX, encoding="utf-8")
        codex.chmod(0o755)
        self.trace = self.root / "trace.jsonl"
        self.env = dict(os.environ, CODEX_HOME=str(self.home),
                        PATH=str(self.bin) + os.pathsep + os.environ["PATH"],
                        FAKE_CODEX_TRACE=str(self.trace))

    def tearDown(self):
        self.temporary.cleanup()

    def run_installer(self, action="refresh", response=None, env=None):
        kwargs = {"cwd": self.repo, "env": env or self.env, "stdout": subprocess.PIPE,
                  "stderr": subprocess.STDOUT, "text": True}
        if response is None:
            completed = subprocess.run(["bash", "codex/install.sh", action], input="", timeout=20, **kwargs)
            self.assertEqual(completed.returncode, 0, completed.stdout)
            return completed.stdout
        master, slave = pty.openpty()
        try:
            process = subprocess.Popen(["bash", "codex/install.sh", action], stdin=slave, **kwargs)
            os.close(slave)
            slave = None
            os.write(master, (response + "\n").encode())
            output, _ = process.communicate(timeout=20)
            self.assertEqual(process.returncode, 0, output)
            return output
        finally:
            os.close(master)
            if slave is not None:
                os.close(slave)

    def state(self):
        return json.loads((self.home / "toolbox-learning" / "state.json").read_text())

    def trace_entries(self):
        return [json.loads(line) for line in self.trace.read_text().splitlines()] if self.trace.exists() else []

    def make_legacy_pending(self):
        functions = runpy.run_path(str(self.repo / "codex/learning/refresh.py"), run_name="learning_test")
        sources = functions["source_snapshot"]()
        candidates = [{"id": thread, "scope": "cpp", "observation": "Compatibility analysis was requested.",
                       "recommendation": "Explain compatibility impacts.", "explicit_preference": False,
                       "evidence": [{"thread_id": thread, "turn_id": turn, "lineage_id": thread, "cwd": cwd}]}
                      for thread, turn, cwd in (("thread-a", "turn-a", "/allowed/project-a"),
                                                ("thread-b", "turn-b", "/allowed/project-b"))]
        change = {"path": "topics/cpp.md", "content": sources["topics/cpp.md"] + "- Explain compatibility impacts.\n",
                  "candidate_ids": [c["id"] for c in candidates], "rationale": "Two sessions requested it.",
                  "base_hash": functions["digest"](sources["topics/cpp.md"])}
        state = {"version": 1, "processed": {"thread-a": ["turn-a"], "thread-b": ["turn-b"]},
                 "candidates": candidates, "resolved": [], "last_proposal_at": 1,
                 "pending": {"changes": [change],
                             "source_hashes": {name: functions["digest"](text) for name, text in sources.items()}}}
        directory = self.home / "toolbox-learning"
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "state.json").write_text(json.dumps(state))

    def test_noninteractive_refresh_updates_unstaged_repository_and_deduplicates_turns(self):
        def git(*args):
            return subprocess.run(["git", *args], cwd=self.repo, capture_output=True, text=True, check=True).stdout.strip()
        git("init", "-q")
        git("add", "codex")
        git("-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-qm", "baseline")
        head = git("rev-parse", "HEAD")
        source = self.repo / "codex/topics/cpp.md"
        before = source.read_text()
        output = self.run_installer()
        self.assertIn("review them with git diff", output)
        self.assertNotEqual(source.read_text(), before)
        self.assertIn("Explain compatibility impacts.", source.read_text())
        self.assertEqual((self.home / "toolbox-development/cpp.md").read_text(), source.read_text())
        self.assertEqual(git("rev-parse", "HEAD"), head)
        self.assertEqual(git("diff", "--cached", "--name-only"), "")
        self.assertEqual(git("diff", "--name-only"), "codex/topics/cpp.md")
        self.assertNotIn("pending", self.state())
        self.assertEqual(len(self.state()["resolved"]), 2)
        self.assertEqual(self.state()["processed"], {"thread-a": ["turn-a"], "thread-b": ["turn-b"]})
        self.assertEqual([x["schema"] for x in self.trace_entries()], ["extract.schema.json", "revise.schema.json"])
        self.assertNotIn("synthetic-secret", self.trace.read_text())
        self.assertNotIn("synthetic-json-secret", self.trace.read_text())
        self.assertNotIn("sk-proj-abcdefghijklmnopqrstuvwx", self.trace.read_text())
        self.assertEqual((self.home / "toolbox-learning").stat().st_mode & 0o777, 0o700)
        self.run_installer()
        self.assertEqual(len(self.trace_entries()), 2)

    def test_interactive_refresh_does_not_require_approval(self):
        output = self.run_installer(response="")
        self.assertIn("prompt changes applied", output)
        source = (self.repo / "codex/topics/cpp.md").read_text()
        self.assertIn("Explain compatibility impacts.", source)
        self.assertEqual((self.home / "toolbox-development/cpp.md").read_text(), source)
        self.assertNotIn("pending", self.state())
        self.assertEqual(len(self.state()["resolved"]), 2)

    def test_index_change_is_installed_by_the_same_refresh(self):
        self.run_installer(env=dict(self.env, FAKE_INDEX_CHANGE="1"))
        source = (self.repo / "codex/development-instructions.md").read_text()
        self.assertIn("Explain compatibility impacts.", source)
        self.assertIn(source, (self.home / "AGENTS.md").read_text())

    def test_existing_pending_change_is_installed_even_if_collection_then_fails(self):
        self.make_legacy_pending()
        output = self.run_installer(env=dict(self.env, FAKE_SERVER_FAIL="1"))
        self.assertIn("prompt changes applied", output)
        self.assertIn("Warning: learning failed", output)
        source = (self.repo / "codex/topics/cpp.md").read_text()
        self.assertIn("Explain compatibility impacts.", source)
        self.assertEqual((self.home / "toolbox-development/cpp.md").read_text(), source)

    def test_failed_extraction_preserves_checkpoint_and_refresh_still_installs(self):
        env = dict(self.env, FAKE_CODEX_FAIL="extract.schema.json")
        output = self.run_installer(env=env)
        self.assertIn("Warning: learning failed", output)
        self.assertEqual(self.state()["processed"], {})
        self.assertTrue((self.home / "toolbox-development/cpp.md").is_file())
        self.run_installer()
        self.assertEqual(len(self.state()["processed"]), 2)

    def test_failed_revision_retries_saved_candidates_on_next_refresh(self):
        output = self.run_installer(env=dict(self.env, FAKE_CODEX_FAIL="revise.schema.json"))
        self.assertIn("Warning: learning failed", output)
        self.assertEqual(len(self.state()["processed"]), 2)
        self.assertNotIn("Explain compatibility impacts.", (self.repo / "codex/topics/cpp.md").read_text())
        output = self.run_installer()
        self.assertIn("no new completed turns", output)
        self.assertIn("prompt changes applied", output)
        self.assertIn("Explain compatibility impacts.", (self.repo / "codex/topics/cpp.md").read_text())

    def test_project_only_candidates_do_not_change_shared_guidance(self):
        output = self.run_installer(env=dict(self.env, FAKE_PROJECT_ONLY="1"))
        self.assertIn("found 2 candidates", output)
        self.assertIn("no eligible candidates for shared guidance", output)
        self.assertEqual([x["schema"] for x in self.trace_entries()], ["extract.schema.json"])
        self.assertNotIn("Explain compatibility impacts.", (self.repo / "codex/topics/cpp.md").read_text())

    def test_excluded_project_never_reaches_model(self):
        directory = self.home / "toolbox-learning"
        directory.mkdir(parents=True)
        (directory / "config.json").write_text(json.dumps({"exclude_roots": ["/allowed/project-b"]}))
        self.run_installer()
        self.assertEqual(self.state()["processed"], {"thread-a": ["turn-a"]})
        self.assertNotIn("thread-b", self.trace.read_text())
        self.assertNotIn("pending", self.state())

    def test_turn_limit_rotates_between_sessions(self):
        directory = self.home / "toolbox-learning"
        directory.mkdir(parents=True)
        (directory / "config.json").write_text(json.dumps({"max_turns_per_refresh": 1}))
        self.run_installer()
        self.assertEqual(self.state()["processed"], {"thread-a": ["turn-a"]})
        self.run_installer(env=dict(self.env, FAKE_NEW_A="1"))
        self.assertEqual(self.state()["processed"], {"thread-a": ["turn-a"], "thread-b": ["turn-b"]})

    def test_new_candidates_are_checked_despite_legacy_proposal_interval(self):
        directory = self.home / "toolbox-learning"
        directory.mkdir(parents=True)
        (directory / "config.json").write_text(json.dumps({"max_turns_per_refresh": 1, "proposal_interval_days": 365}))
        output = self.run_installer()
        self.assertIn("no prompt changes were proposed", output)
        output = self.run_installer()
        self.assertIn("prompt changes applied", output)
        self.assertIn("Explain compatibility impacts.", (self.repo / "codex/topics/cpp.md").read_text())
        self.assertEqual([x["schema"] for x in self.trace_entries()],
                         ["extract.schema.json", "revise.schema.json", "extract.schema.json", "revise.schema.json"])

    def test_unchanged_candidates_do_not_trigger_another_model_revision(self):
        directory = self.home / "toolbox-learning"
        directory.mkdir(parents=True)
        (directory / "config.json").write_text(json.dumps({"exclude_roots": ["/allowed/project-b"]}))
        self.run_installer()
        output = self.run_installer()
        self.assertIn("candidates and guidance unchanged", output)
        self.assertEqual([x["schema"] for x in self.trace_entries()], ["extract.schema.json", "revise.schema.json"])

    def test_session_list_pagination_collects_every_page(self):
        self.run_installer(env=dict(self.env, FAKE_PAGINATE="1"))
        self.assertEqual(self.state()["processed"], {"thread-a": ["turn-a"], "thread-b": ["turn-b"]})

    def test_long_messages_preserve_both_ends_with_a_truncation_marker(self):
        self.run_installer(env=dict(self.env, FAKE_LONG_USER="1"))
        text = self.trace_entries()[0]["payload"][0]["turn"]["messages"][0]["text"]
        self.assertTrue(text.startswith("Beginning feedback"))
        self.assertTrue(text.endswith("ending feedback"))
        self.assertIn("[...truncated...]", text)

    def test_forked_sessions_do_not_count_as_independent_evidence(self):
        output = self.run_installer(env=dict(self.env, FAKE_FORK="1"))
        self.assertIn("insufficient independent evidence", output)
        self.assertNotIn("pending", self.state())
        self.assertEqual(len(self.state()["processed"]), 2)

    def test_unknown_evidence_does_not_advance_the_checkpoint(self):
        output = self.run_installer(env=dict(self.env, FAKE_BAD_EVIDENCE="1"))
        self.assertIn("cites an unknown turn", output)
        self.assertEqual(self.state()["processed"], {})
        self.assertFalse(self.state()["candidates"])

    def test_proposal_cannot_change_an_unapproved_path(self):
        output = self.run_installer(env=dict(self.env, FAKE_BAD_PATH="1"))
        self.assertIn("unsupported file", output)
        self.assertNotIn("pending", self.state())
        self.assertFalse((self.repo / "unsafe.md").exists())

    def test_changed_source_replaces_stale_proposal(self):
        self.make_legacy_pending()
        source = self.repo / "codex/topics/cpp.md"
        source.write_text(source.read_text() + "- A manual edit.\n")
        edited = source.read_text()
        output = self.run_installer()
        self.assertIn("discarding the stale proposal", output)
        self.assertEqual(self.trace_entries()[-1]["payload"]["files"]["topics/cpp.md"], edited)
        self.assertIn("A manual edit.", source.read_text())
        self.assertIn("Explain compatibility impacts.", source.read_text())
        self.assertNotIn("pending", self.state())

    def test_change_to_another_prompt_also_invalidates_the_proposal(self):
        self.make_legacy_pending()
        source = self.repo / "codex/topics/review.md"
        source.write_text(source.read_text() + "- A manual review instruction.\n")
        output = self.run_installer()
        self.assertIn("discarding the stale proposal", output)
        self.assertEqual(self.trace_entries()[-1]["payload"]["files"]["topics/review.md"], source.read_text())
        self.assertNotIn("pending", self.state())

    def test_new_exclusion_removes_pending_proposal_and_filters_old_candidates(self):
        self.make_legacy_pending()
        config_path = self.home / "toolbox-learning/config.json"
        config_path.write_text(json.dumps({"exclude_roots": ["/allowed/project-b"]}))
        output = self.run_installer()
        self.assertIn("project filter changed", output)
        self.assertNotIn("pending", self.state())
        last_request = self.trace_entries()[-1]
        self.assertEqual(last_request["schema"], "revise.schema.json")
        self.assertNotIn("thread-b", json.dumps(last_request))

    def test_install_and_uninstall_do_not_run_learning(self):
        self.run_installer("install")
        self.run_installer("uninstall")
        self.assertFalse(self.trace.exists())
        self.assertFalse((self.home / "toolbox-learning").exists())

    def test_invalid_instruction_markers_prevent_learning_and_installation(self):
        self.home.mkdir()
        target = self.home / "AGENTS.md"
        original = "My instructions\n<!-- toolbox:development-instructions:start -->\n"
        target.write_text(original)
        completed = subprocess.run(["bash", "codex/install.sh", "refresh"], cwd=self.repo,
                                   env=self.env, capture_output=True, text=True, timeout=20)
        self.assertNotEqual(completed.returncode, 0)
        self.assertEqual(target.read_text(), original)
        self.assertFalse(self.trace.exists())

    def test_existing_override_and_unmanaged_instructions_are_preserved(self):
        self.home.mkdir()
        (self.home / "AGENTS.md").write_text("Ordinary global instructions.\n")
        override = self.home / "AGENTS.override.md"
        override.write_text("Override instructions to retain.\n")
        self.run_installer()
        self.assertEqual((self.home / "AGENTS.md").read_text(), "Ordinary global instructions.\n")
        self.assertIn("Override instructions to retain.", override.read_text())
        self.assertIn("<!-- toolbox:development-instructions:start -->", override.read_text())

    def test_interrupted_multifile_application_restores_earlier_files(self):
        functions = runpy.run_path(str(ROOT / "codex/learning/refresh.py"), run_name="learning_test")
        first = self.root / "first.md"
        second = self.root / "second.md"
        first.write_text("first original\n")
        second.write_text("second original\n")
        changes = [{"path": "first", "content": "first changed\n", "base_hash": functions["digest"](first.read_text())},
                   {"path": "second", "content": "second changed\n", "base_hash": functions["digest"](second.read_text())}]
        replace = os.replace
        def interrupt_on_second(src, dst):
            if Path(dst) == second:
                raise KeyboardInterrupt()
            replace(src, dst)
        with mock.patch.dict(functions["ALLOWED"], {"first": first, "second": second}, clear=True):
            with mock.patch.object(os, "replace", side_effect=interrupt_on_second):
                with self.assertRaises(KeyboardInterrupt):
                    functions["apply_changes"](changes)
        self.assertEqual(first.read_text(), "first original\n")
        self.assertEqual(second.read_text(), "second original\n")


if __name__ == "__main__":
    unittest.main()
