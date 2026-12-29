"""Regression tests for the stdlib-only convo CLI."""

import contextlib
import errno
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import time
import unittest
from unittest import mock
from pathlib import Path


TOOL = Path(__file__).parents[1] / "tools" / "convo" / "convo"
REPO = Path(__file__).parents[1]
LOADER = importlib.machinery.SourceFileLoader("convo_under_test", str(TOOL))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
convo = importlib.util.module_from_spec(SPEC)
LOADER.exec_module(convo)


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


class QwenLoaderTests(unittest.TestCase):
    def test_clean_transcript_excludes_thoughts_and_internal_user_records(self):
        rows = [
            {
                "sessionId": "qwen-session", "timestamp": "2026-07-30T00:00:00Z",
                "type": "user", "provenance": "real_user", "cwd": "/project",
                "message": {"role": "user", "parts": [{"text": "First question"}]},
            },
            {
                "sessionId": "qwen-session", "timestamp": "2026-07-30T00:00:01Z",
                "type": "assistant", "provenance": "assistant_output", "cwd": "/project",
                "message": {"role": "model", "parts": [
                    {"text": "private reasoning", "thought": True},
                    {"functionCall": {"id": "call-1", "name": "lookup", "args": {"id": 1}}},
                ]},
            },
            {
                "sessionId": "qwen-session", "timestamp": "2026-07-30T00:00:02Z",
                "type": "tool_result", "provenance": "tool_result", "cwd": "/project",
                "message": {"role": "user", "parts": [{"functionResponse": {
                    "id": "call-1", "name": "lookup", "response": {"value": "found"},
                }}]},
            },
            {
                "sessionId": "qwen-session", "timestamp": "2026-07-30T00:00:03Z",
                "type": "assistant", "provenance": "assistant_output", "cwd": "/project",
                "message": {"role": "model", "parts": [{"text": "Visible answer"}]},
            },
            {
                "sessionId": "qwen-session", "timestamp": "2026-07-30T00:00:04Z",
                "type": "user", "provenance": "system", "cwd": "/project",
                "message": {"role": "user", "parts": [{"text": "tool notification"}]},
            },
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "qwen-session.jsonl"
            write_jsonl(path, rows)
            session = convo.load_qwen(path)

        self.assertEqual([(turn.role, turn.text) for turn in session.turns], [
            ("user", "First question"),
            ("assistant", "Visible answer"),
        ])
        self.assertEqual(convo.build_pairs(session)[0]["assistant_texts"], ["Visible answer"])
        self.assertEqual(
            [(event["kind"], event["name"]) for event in session.turns[1].events],
            [("thinking", ""), ("tool_use", "lookup"), ("tool_result", "lookup")],
        )

    def test_qwen_project_filter_uses_its_project_directory_not_chats(self):
        path = Path("/tmp/qwen/projects/-project/chats/session.jsonl")
        self.assertEqual(convo._slug_for_project(path, "qwen"), "-project")
        self.assertTrue(convo._candidate_may_match_project("qwen", path, "/project"))


class CrossHarnessGrepTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.original_roots = {harness: config["root"] for harness, config in convo.HARNESSES.items()}
        self.addCleanup(self._restore_setup_state)
        for harness, config in convo.HARNESSES.items():
            config["root"] = self.root / harness

        now = time.time()
        write_jsonl(self.root / "claude" / "project" / "target.jsonl", [{
            "type": "user", "timestamp": "2026-07-30T00:00:00Z", "cwd": "/project",
            "isMeta": False, "message": {"content": "needle in Claude"},
        }])
        os.utime(self.root / "claude" / "project" / "target.jsonl", (now - 60, now - 60))
        write_jsonl(self.root / "qwen" / "project" / "chats" / "recent.jsonl", [{
            "sessionId": "recent", "timestamp": "2026-07-30T00:00:01Z", "type": "user",
            "provenance": "real_user", "cwd": "/other",
            "message": {"role": "user", "parts": [{"text": "different topic"}]},
        }])

    def _restore_setup_state(self):
        for harness, root in self.original_roots.items():
            convo.HARNESSES[harness]["root"] = root
        self.directory.cleanup()

    def grep_output(self, *args: str) -> str:
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            convo.main(["grep", "needle", "--all-projects", "--limit", "1", *args])
        return stdout.getvalue()

    def test_default_all_and_explicit_all_search_each_harness_budget(self):
        default = self.grep_output()
        explicit_all = self.grep_output("--harness", "all")
        self.assertIn("needle in Claude", default)
        self.assertEqual(default, explicit_all)


class ConversationIdentityAndBoundaryTests(unittest.TestCase):
    def test_codex_grep_prints_complete_synthetic_hit_id(self):
        hit_id = "2026-12-24T10-00-00-synthetic-session"
        turn = mock.Mock(text="needle in selected fixture", ts="2026-12-24T10:00:00Z", role="user")
        session = mock.Mock(harness="codex", session_id=hit_id, mtime=1,
                            turns=[turn], parent_session_id=None)
        stdout = io.StringIO()
        with mock.patch.object(convo, "discover", return_value=[]), \
                mock.patch.object(convo, "load_sessions", return_value=[session]), \
                mock.patch.object(convo, "_report_partial_session"), \
                contextlib.redirect_stdout(stdout):
            convo.main(["grep", "needle", "--harness", "codex", "--project", "/synthetic"])
        self.assertIn(f"CX:{hit_id} ", stdout.getvalue())

    def test_ambiguous_synthetic_id_is_refused_without_loading_a_transcript(self):
        target = "2026-12-24T1-synthetic"
        args = mock.Mock(session=target, harness="codex", from_user=False)
        candidates = [("codex", Path("/fixture") / (target + suffix + ".jsonl"))
                      for suffix in ("-one", "-two")]
        with mock.patch.object(convo, "discover", return_value=candidates), \
                mock.patch.object(convo, "_load_or_exit") as load:
            with self.assertRaisesRegex(SystemExit, "2 conversations match.*-one"):
                convo._pick_session(args)
            load.assert_not_called()

    def test_one_whole_id_in_two_harnesses_is_refused(self):
        for harness, name in (("codex", "rollout-same-id"), ("pi", "2026-12-24T10-00-00_same-id")):
            args = mock.Mock(session="same-id", harness="all", from_user=False)
            candidates = [("claude", Path("/a/same-id.jsonl")), (harness, Path("/b") / f"{name}.jsonl")]
            with self.subTest(harness=harness), mock.patch.object(convo, "discover", return_value=candidates), \
                    mock.patch.object(convo, "_load_or_exit") as load:
                with self.assertRaisesRegex(SystemExit, f"--harness: same-id .claude., same-id .{harness}."):
                    convo._pick_session(args)
                load.assert_not_called()

    def test_a_whole_id_or_a_second_copy_of_the_same_conversation_still_opens(self):
        for target, names in (("abc-one", ("abc-one", "abc-one-more")), ("abc", ("abc-one", "abc-one"))):
            args = mock.Mock(session=target, harness="codex", from_user=False)
            candidates = [("codex", Path(f"/account-{n}") / f"rollout-{name}.jsonl") for n, name in enumerate(names)]
            with self.subTest(target=target), mock.patch.object(convo, "discover", return_value=candidates), \
                    mock.patch.object(convo, "_load_or_exit") as load:
                convo._pick_session(args)
                self.assertEqual(load.call_args.args[:2], candidates[0])

    def test_a_typed_command_is_shown_and_keeps_the_earlier_answer(self):
        marker = "<command-name>/review</command-name><command-args>check the login page</command-args>"
        listed = [{"type": "text", "text": marker}]
        for command, meta in ((marker, {}), (listed, {}), (marker, {"isMeta": False}), (listed, {"isMeta": False})):
            with self.subTest(command_type=type(command).__name__, **meta):
                with tempfile.TemporaryDirectory() as directory:
                    path = Path(directory) / "synthetic-command.jsonl"
                    write_jsonl(path, [
                        {"type": "user", "isMeta": False, "message": {"content": "First question"}},
                        {"type": "assistant", "message": {"content": [{"type": "text", "text": "First answer"}]}},
                        {"type": "user", **meta, "message": {"content": command}},
                        {"type": "assistant", "message": {"content": [{"type": "text", "text": "Second answer"}]}},
                    ])
                    session = convo.load_claude(path)
                pairs = convo.build_pairs(session)
                self.assertEqual(pairs[0]["assistant_texts"], ["First answer"])
                self.assertEqual(pairs[1]["assistant_texts"], ["Second answer"])
                self.assertIn("/review check the login page", [turn.text for turn in session.turns])


    def test_a_typed_command_is_never_shown_or_stored_as_markup(self):
        def row(arguments, meta, listed):
            text = f"<command-name>/review</command-name><command-args>{arguments}</command-args>"
            return {"type": "user", **meta, "message": {"content": [{"type": "text", "text": text}] if listed else text}}
        typed, unknown = {"isMeta": False}, {}
        for arguments, meta, expected in (("check the login page", typed, ["/review check the login page"]),
                                          ("check the login page", unknown, ["/review check the login page"]),
                                          ("", typed, ["/review"]), ("", unknown, [])):
            for listed in (False, True):
                with self.subTest(arguments=arguments, listed=listed, **meta), tempfile.TemporaryDirectory() as directory:
                    source, path = row(arguments, meta, listed), Path(directory) / "synthetic-command.jsonl"
                    write_jsonl(path, [{"type": "user", "isMeta": False, "message": {"content": "First"}}, source])
                    self.assertEqual([turn.text for turn in convo.load_claude(path).turns][1:], expected)
                    held = []
                    stored = convo._normalized_jsonl_row("claude", source, None, held)[1]
                    # Without the client's mark, only `--from-user` gives the words.
                    self.assertEqual([text for _, text, _ in stored], expected if meta else [])
                    self.assertEqual([text for text, _ in held], [] if meta else expected)


class MultiRootClaudeDiscoveryTests(unittest.TestCase):
    """Claude Code sessions living under a second/alternate config dir (CLAUDE_CONFIG_DIR,
    or any other ~/.claude*/projects) must be as visible as the default ~/.claude — this
    was previously a hard gap: convo only ever scanned the single hardcoded default root.

    `_harness_roots()` only consults "roots_fn" when "root" is UNCHANGED from its original
    default (see convo.py) — this is what keeps every other test class's "just override
    root" pattern isolated from real ~/.claude* discovery. So here we leave "root" alone
    and patch the underlying `cs.claude_project_roots` (which "roots_fn" calls through to
    fresh on every lookup) instead of the HARNESSES entries directly.
    """

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.default_root = self.root / "default-home" / ".claude" / "projects"
        self.alt_root = self.root / "alt-home" / ".claude-odl" / "projects"
        self.original_claude_root = convo.HARNESSES["claude"]["root"]
        self.original_agent_root = convo.HARNESSES["claude-agent"]["root"]
        self.original_claude_project_roots = convo.cs.claude_project_roots
        self.addCleanup(self._restore_setup_state)
        # Restore "root" to its true original default so the roots_fn guard engages.
        convo.HARNESSES["claude"]["root"] = convo._DEFAULT_HARNESS_ROOTS["claude"]
        convo.HARNESSES["claude-agent"]["root"] = convo._DEFAULT_HARNESS_ROOTS["claude-agent"]
        convo.cs.claude_project_roots = lambda: [self.default_root, self.alt_root]

        write_jsonl(self.default_root / "-project" / "default-session.jsonl", [{
            "type": "user", "timestamp": "2026-08-20T00:00:00Z", "cwd": "/project",
            "isMeta": False, "message": {"content": "in the default config dir"},
        }])
        write_jsonl(self.alt_root / "-project" / "alt-session.jsonl", [{
            "type": "user", "timestamp": "2026-08-20T00:00:01Z", "cwd": "/project",
            "isMeta": False, "message": {"content": "in the alternate config dir"},
        }])

    def _restore_setup_state(self):
        convo.HARNESSES["claude"]["root"] = self.original_claude_root
        convo.HARNESSES["claude-agent"]["root"] = self.original_agent_root
        convo.cs.claude_project_roots = self.original_claude_project_roots
        self.directory.cleanup()

    def run_convo(self, *args: str) -> tuple[str, str, int]:
        stdout, stderr = io.StringIO(), io.StringIO()
        code = 0
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            try:
                convo.main(list(args))
            except SystemExit as exc:
                code = int(exc.code) if isinstance(exc.code, int) else 1
        return stdout.getvalue(), stderr.getvalue(), code

    def test_list_all_projects_finds_sessions_from_every_discovered_root(self):
        out, _, code = self.run_convo("list", "--harness", "claude", "--all-projects", "--limit", "10")
        self.assertEqual(code, 0)
        self.assertIn("default-session", out)
        self.assertIn("alt-session", out)

    def test_show_by_id_finds_a_session_that_only_exists_under_the_alternate_root(self):
        out, err, code = self.run_convo("show", "alt-session", "--harness", "claude")
        self.assertEqual(code, 0, err)
        self.assertIn("in the alternate config dir", out)

    def test_project_scoped_list_merges_both_roots_for_the_same_project_slug(self):
        out, _, code = self.run_convo("list", "--harness", "claude", "--project", "/project", "--limit", "10")
        self.assertEqual(code, 0)
        self.assertIn("default-session", out)
        self.assertIn("alt-session", out)

    def test_a_test_override_of_root_alone_still_isolates_to_one_dir(self):
        # This is the pattern every OTHER test class in this file uses (e.g.
        # CrossHarnessGrepTests, LedgerTests): override "root" to an isolated temp dir and
        # leave "roots_fn" alone. _harness_roots() must treat that as "root has been
        # replaced" and skip roots_fn entirely — otherwise every one of those tests would
        # silently scan this machine's real ~/.claude* directories instead of their fixture.
        convo.HARNESSES["claude"]["root"] = self.default_root
        out, _, code = self.run_convo("list", "--harness", "claude", "--all-projects", "--limit", "10")
        self.assertEqual(code, 0)
        self.assertIn("default-session", out)
        self.assertNotIn("alt-session", out)


class SubagentTranscriptTests(unittest.TestCase):
    """Task-tool subagent transcripts (<slug>/<sessionId>/subagents/agent-*.jsonl) must be
    discoverable and searchable, and always distinctly attributed — never silently merged
    into the parent session's turns, and never silently invisible.
    """

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name) / "projects"
        # Isolate every harness (not just claude/claude-agent): a default "all" `list` in
        # these tests must not let real codex/gemini/qwen data on this machine leak in.
        self.original_roots = {harness: config["root"] for harness, config in convo.HARNESSES.items()}
        self.original_claude_roots_fn = convo.HARNESSES["claude"]["roots_fn"]
        self.original_agent_roots_fn = convo.HARNESSES["claude-agent"]["roots_fn"]
        self.addCleanup(self._restore_setup_state)
        for harness, config in convo.HARNESSES.items():
            config["root"] = self.root / harness
        convo.HARNESSES["claude"]["root"] = self.root
        convo.HARNESSES["claude"]["roots_fn"] = None
        convo.HARNESSES["claude-agent"]["root"] = self.root
        convo.HARNESSES["claude-agent"]["roots_fn"] = None

        self.parent_path = self.root / "-project" / "parent-session.jsonl"
        write_jsonl(self.parent_path, [{
            "type": "user", "timestamp": "2026-08-20T00:00:00Z", "cwd": "/project",
            "isMeta": False, "message": {"content": "parent thread prompt"},
        }, {
            "type": "assistant", "timestamp": "2026-08-20T00:00:01Z", "cwd": "/project",
            "message": {"content": [{"type": "text", "text": "parent thread reply"}]},
        }])
        self.agent_path = (self.root / "-project" / "parent-session" / "subagents"
                            / "agent-cafef00d1.jsonl")
        write_jsonl(self.agent_path, [{
            "type": "user", "isSidechain": True, "agentId": "cafef00d1",
            "sessionId": "parent-session", "timestamp": "2026-08-20T00:00:02Z",
            "cwd": "/project", "message": {"content": "subagent-only investigation task"},
        }, {
            "type": "assistant", "isSidechain": True, "agentId": "cafef00d1",
            "sessionId": "parent-session", "timestamp": "2026-08-20T00:00:03Z",
            "cwd": "/project", "message": {"content": [
                {"type": "text", "text": "subagent-only finding"},
            ]},
        }])
        self.agent_path.with_suffix("").with_suffix(".meta.json").write_text(
            json.dumps({"agentType": "Explore", "description": "Map the thing"}),
            encoding="utf-8",
        )

    def _restore_setup_state(self):
        for harness, root in self.original_roots.items():
            convo.HARNESSES[harness]["root"] = root
        convo.HARNESSES["claude"]["roots_fn"] = self.original_claude_roots_fn
        convo.HARNESSES["claude-agent"]["roots_fn"] = self.original_agent_roots_fn
        self.directory.cleanup()

    def run_convo(self, *args: str) -> tuple[str, str, int]:
        stdout, stderr = io.StringIO(), io.StringIO()
        code = 0
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            try:
                convo.main(list(args))
            except SystemExit as exc:
                code = int(exc.code) if isinstance(exc.code, int) else 1
        return stdout.getvalue(), stderr.getvalue(), code

    def test_default_harness_all_excludes_subagent_transcripts(self):
        # Default behavior/cost must stay identical for everyone: a project can have far
        # more subagent transcripts than real sessions, so folding them into "all" would
        # bury the ordinary "recent sessions" signal `list` exists to give.
        out, _, code = self.run_convo("list", "--all-projects", "--limit", "50")
        self.assertEqual(code, 0)
        self.assertIn("parent-session", out)
        self.assertNotIn("cafef00d1", out)

    def test_parent_session_load_does_not_include_sidechain_turns(self):
        s = convo.load_claude(self.parent_path)
        self.assertEqual([t.text for t in s.turns], ["parent thread prompt", "parent thread reply"])

    def test_explicit_claude_agent_harness_lists_the_subagent_transcript_labeled_distinctly(self):
        out, _, code = self.run_convo("list", "--harness", "claude-agent", "--all-projects", "--limit", "10")
        self.assertEqual(code, 0)
        self.assertIn("CCA", out)
        self.assertIn("SUBAGENT", out)
        self.assertIn("Explore", out)
        self.assertIn("cafef00d1", out)

    def test_grep_finds_subagent_text_only_with_include_subagents_and_labels_the_parent(self):
        without, _, code_without = self.run_convo(
            "grep", "subagent-only finding", "--harness", "claude", "--all-projects", "--limit", "10")
        self.assertEqual(code_without, 1)  # grep convention: no match
        self.assertNotIn("subagent-only finding", without)

        with_flag, _, code_with = self.run_convo(
            "grep", "subagent-only finding", "--harness", "claude", "--include-subagents",
            "--all-projects", "--limit", "10")
        self.assertEqual(code_with, 0)
        self.assertIn("subagent-only finding", with_flag)
        self.assertIn("CCA", with_flag)
        self.assertIn("subagent of parent-sess", with_flag)

    def test_grep_zero_hits_hints_at_unsearched_subagent_transcripts(self):
        _, err_without, code_without = self.run_convo(
            "grep", "subagent-only finding", "--harness", "claude", "--all-projects", "--limit", "10")
        self.assertEqual(code_without, 1)
        self.assertIn("--include-subagents", err_without)

        _, err_with_flag, code_with = self.run_convo(
            "grep", "no-such-text-anywhere", "--harness", "claude", "--include-subagents",
            "--all-projects", "--limit", "10")
        self.assertEqual(code_with, 1)
        self.assertNotIn("--include-subagents", err_with_flag)

    def test_show_reads_the_full_subagent_transcript_by_agent_id(self):
        out, err, code = self.run_convo("show", "agent-cafef00d1", "--harness", "claude-agent")
        self.assertEqual(code, 0, err)
        self.assertIn("subagent-only investigation task", out)
        self.assertIn("subagent-only finding", out)
        self.assertIn("parent-session/agent-cafef00d1", out)


FIXTURES = Path(__file__).parent / "fixtures" / "convo"


class PiDshHarnessTests(unittest.TestCase):
    """Pi and dsh parsers, discovery, aliases, detection and ledger sync via the CLI."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.data_dir = self.root / "ledger-data"
        self.original_roots = {h: c["root"] for h, c in convo.HARNESSES.items()}
        self.old_env = {k: os.environ.get(k) for k in ("CONVO_DATA_DIR", "CONVO_PI_ROOTS", "PI_CODING_AGENT_DIR", "DSH_HOME")}
        self.addCleanup(self._restore_setup_state)
        os.environ["CONVO_DATA_DIR"] = str(self.data_dir)
        for k in ("CONVO_PI_ROOTS", "PI_CODING_AGENT_DIR", "DSH_HOME"):
            os.environ.pop(k, None)
        for harness, config in convo.HARNESSES.items():
            config["root"] = self.root / harness
        self.pi_path = self.root / "pi" / "--home-user-proj--" / "2026-07-17T18-38-58-525Z_00000000-0000-7000-8000-000000000001.jsonl"
        self.pi_path.parent.mkdir(parents=True)
        self.pi_path.write_text((FIXTURES / "pi-session.jsonl").read_text())
        self.dsh_dir = self.root / "dsh" / "--home-user-proj--"
        self.dsh_real = self.dsh_dir / "session-00000000-0000-4000-8000-000000000001" / "session.jsonl"
        self.dsh_syn = self.dsh_dir / "session-00000000-0000-4000-8000-000000000002" / "session.jsonl"
        for dest, name in ((self.dsh_real, "dsh-real-error-session.jsonl"),
                           (self.dsh_syn, "dsh-synthetic-success-session.jsonl")):
            dest.parent.mkdir(parents=True)
            dest.write_text((FIXTURES / name).read_text())

    def _restore_setup_state(self):
        for harness, root in self.original_roots.items():
            convo.HARNESSES[harness]["root"] = root
        for k, v in self.old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.directory.cleanup()

    def test_setup_failure_restores_environment_and_discovery_roots(self):
        original_roots = {h: config["root"] for h, config in convo.HARNESSES.items()}
        env_names = ("CONVO_DATA_DIR", "CONVO_PI_ROOTS", "PI_CODING_AGENT_DIR", "DSH_HOME")
        original_env = {name: os.environ.get(name) for name in env_names}
        interrupted = PiDshHarnessTests("test_pi_sync_status_search_roundtrip_excludes_tools_and_thinking")
        try:
            with mock.patch.object(Path, "write_text", side_effect=OSError("injected fixture write failure")):
                with self.assertRaisesRegex(OSError, "injected fixture write failure"):
                    interrupted.setUp()
            interrupted.doCleanups()
            self.assertEqual({h: config["root"] for h, config in convo.HARNESSES.items()}, original_roots)
            self.assertEqual({name: os.environ.get(name) for name in env_names}, original_env)
        finally:
            for harness, root in original_roots.items():
                convo.HARNESSES[harness]["root"] = root
            for name, value in original_env.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value
            if hasattr(interrupted, "directory"):
                interrupted.directory.cleanup()

    def run_convo(self, *args: str) -> tuple[str, str, int]:
        stdout, stderr = io.StringIO(), io.StringIO()
        code = 0
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            try:
                convo.main(list(args))
            except SystemExit as exc:
                code = int(exc.code) if isinstance(exc.code, int) else 1
        return stdout.getvalue(), stderr.getvalue(), code

    # ---- Pi ----
    def test_pi_final_mode_pairs_prompt_with_last_reply_and_keeps_telegram_prefix(self):
        session = convo.load_pi(self.pi_path)
        self.assertEqual(session.project, "/home/user/proj")
        pairs = convo.build_pairs(session)
        self.assertEqual(len(pairs), 2)
        self.assertEqual(pairs[0]["user"], "[telegram] please list the pelican files")
        self.assertEqual(pairs[0]["assistant_texts"][-1], "Found two pelican files: brown.txt and white.txt.")
        self.assertEqual(pairs[1]["user"], "now count them\n\n[image]")
        out, _, code = self.run_convo("show", str(self.pi_path), "--no-color")
        self.assertEqual(code, 0)
        self.assertIn("Found two pelican files", out)
        self.assertNotIn("Checking the two files", out)
        self.assertNotIn("brown.txt\nwhite.txt", out)

    def test_pi_full_mode_shows_tools_thinking_and_compaction_marker(self):
        out, _, code = self.run_convo("show", str(self.pi_path), "--mode", "full", "--no-color")
        self.assertEqual(code, 0)
        self.assertIn("[tool→ bash]", out)
        self.assertIn('"command": "ls pelicans"', out)
        self.assertIn("[result← bash]", out)
        self.assertIn("[thinking]", out)
        self.assertIn("[compaction", out)
        self.assertIn("List pelican files.", out)

    def test_pi_path_never_routes_to_gemini_even_outside_known_roots(self):
        stray = self.root / "elsewhere" / "daisy-agent" / "s.jsonl"
        stray.parent.mkdir(parents=True)
        stray.write_text(self.pi_path.read_text())
        out, err, code = self.run_convo("show", str(stray), "--no-color")
        self.assertEqual(code, 0, err)
        self.assertNotIn("Gemini", err)
        self.assertIn("[telegram] please list the pelican files", out)
        self.assertEqual(convo._sniff_harness(stray), "pi")

    def test_pi_list_grep_json_and_aliases(self):
        out, _, code = self.run_convo("list", "--harness", "pi", "--all-projects")
        self.assertEqual(code, 0)
        self.assertIn("[PI]", out)
        self.assertIn("2msg", out)
        out, _, _ = self.run_convo("grep", "pelican", "--harness", "pi", "--all-projects")
        self.assertIn("pelican", out)
        self.assertEqual(convo.resolve_harnesses("pi"), ["pi"])
        self.assertEqual(convo.resolve_harnesses("ds"), ["dsh"])
        self.assertEqual(convo.resolve_harnesses("deepseek"), ["dsh"])
        self.assertIn("pi", convo.resolve_harnesses("all"))
        self.assertIn("dsh", convo.resolve_harnesses("all"))
        out, _, _ = self.run_convo("show", str(self.pi_path), "--json")
        self.assertIn("pelican", out)

    def test_pi_project_filter_uses_header_cwd(self):
        out, _, _ = self.run_convo("list", "--harness", "pi", "--project", "/home/user/proj")
        self.assertIn("[PI]", out)
        out, err, _ = self.run_convo("list", "--harness", "pi", "--project", "/home/user/other")
        self.assertNotIn("[PI]", out)

    def test_pi_roots_include_env_override_and_per_project_agent_dirs(self):
        home = self.root / "home"
        per_project = home / "applications" / "daisy" / ".pi" / "agent" / "sessions"
        default = home / ".pi" / "agent" / "sessions"
        override = self.root / "custom-agent"
        for d in (per_project, default, override / "sessions"):
            d.mkdir(parents=True)
        os.environ["CONVO_PI_ROOTS"] = str(override)
        with mock.patch.object(Path, "home", return_value=home):
            roots = convo.pi_session_roots()
        self.assertEqual(set(roots), {per_project, default, override / "sessions"})
        os.environ.pop("CONVO_PI_ROOTS")
        os.environ["PI_CODING_AGENT_DIR"] = str(override)
        with mock.patch.object(Path, "home", return_value=home):
            self.assertIn(override / "sessions", convo.pi_session_roots())

    def test_pi_sync_status_search_roundtrip_excludes_tools_and_thinking(self):
        out, err, code = self.run_convo("sync", "--json")
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertGreaterEqual(report["imported"], 1)
        out, _, code = self.run_convo("search", "pelican", "--json")
        self.assertEqual(code, 0)
        self.assertIn("pelican", out)
        self.assertNotIn("brown.txt\\nwhite.txt", out)           # tool result not retained
        self.assertNotIn("I should look at the directory", out)   # thinking not retained
        out, _, code = self.run_convo("status", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["sources"], {"present": 3})  # 1 pi + 2 dsh fixtures
        second, _, _ = self.run_convo("sync", "--json")
        self.assertEqual(json.loads(second)["imported"], 0)

    def test_pi_stream_normalization_matches_raw_loader(self):
        raw = convo.load_pi(self.pi_path)
        expected = [(m.role, m.text, m.timestamp) for m in
                    convo._normalized_source("pi", self.pi_path, raw, self.pi_path.stat()).messages]
        streamed = convo._stream_jsonl_source("pi", self.pi_path, self.pi_path.stat(), self.data_dir / "spool")
        try:
            actual = [(m.role, m.text, m.timestamp) for m in streamed.source.messages]
        finally:
            streamed.spool_path.unlink(missing_ok=True)
        self.assertEqual(actual, expected)

    # ---- dsh ----
    def test_dsh_real_error_session_keeps_only_human_prompt_and_surfaces_error_in_full_mode(self):
        session = convo.load_dsh(self.dsh_real)
        self.assertEqual(session.project, "/home/user/proj")
        self.assertEqual([(t.role, t.text) for t in session.turns][0],
                         ("user", "print the word banana and nothing else"))
        self.assertEqual(sum(1 for t in session.turns if t.role == "user"), 1)  # plugin context skipped
        final, _, _ = self.run_convo("show", str(self.dsh_real), "--no-color")
        self.assertIn("(no text reply)", final)
        full, _, _ = self.run_convo("show", str(self.dsh_real), "--mode", "full", "--no-color")
        self.assertIn("MISSING_CREDENTIAL", full)
        self.assertEqual(full.count("no API key"), 1)  # chunk + turn/end errors are not duplicated
        self.assertNotIn("runtime context", full)

    def test_dsh_synthetic_success_path_final_and_full(self):
        # UNTESTED AGAINST REAL DATA: the success-path event shapes are inferred.
        final, _, code = self.run_convo("show", str(self.dsh_syn), "--no-color")
        self.assertEqual(code, 0)
        self.assertIn("Two files: brown.txt and white.txt.", final)
        full, _, _ = self.run_convo("show", str(self.dsh_syn), "--mode", "full", "--no-color")
        self.assertIn("[tool→ bash]", full)
        self.assertIn("[result← bash]", full)

    def test_dsh_reads_zstd_sessions_and_sniffs_them(self):
        try:
            from compression import zstd
        except ImportError:
            self.skipTest("Python 3.14 compression.zstd unavailable")
        packed = self.dsh_dir / "session-00000000-0000-4000-8000-000000000003" / "session.jsonl.zstd"
        packed.parent.mkdir(parents=True)
        packed.write_bytes(zstd.compress(self.dsh_syn.read_bytes()))
        self.assertEqual(convo._sniff_harness(packed), "dsh")
        out, _, code = self.run_convo("show", str(packed), "--no-color")
        self.assertEqual(code, 0)
        self.assertIn("Two files", out)
        listing, _, _ = self.run_convo("list", "--harness", "dsh", "--all-projects")
        self.assertEqual(listing.count("[DS]"), 3)

    def test_dsh_session_jsonl_zst_is_still_recognised_as_dsh(self):
        if not shutil.which("zstd"):
            self.skipTest("zstd CLI needed to make the fixture")
        packed = self.dsh_dir / "session-00000000-0000-4000-8000-000000000004" / "session.jsonl.zst"
        packed.parent.mkdir(parents=True)
        packed.write_bytes(subprocess.run(["zstd", "-q", "-c"], input=self.dsh_syn.read_bytes(),
                                          capture_output=True, check=True).stdout)
        self.assertEqual(convo._sniff_harness(packed), "dsh")
        out, _, code = self.run_convo("show", str(packed), "--no-color")
        self.assertEqual(code, 0)
        self.assertIn("Two files", out)

    def test_dsh_sniffed_before_pi_and_sync_search_work(self):
        self.assertEqual(convo._sniff_harness(self.dsh_syn), "dsh")
        self.assertEqual(convo._sniff_harness(self.pi_path), "pi")
        out, err, code = self.run_convo("sync", "--json")
        self.assertEqual(code, 0, err)
        out, _, _ = self.run_convo("search", "pelican", "--json")
        self.assertIn("pelican", out)
        status, _, _ = self.run_convo("status", "--json")
        self.assertEqual(json.loads(status)["sources"], {"present": 3})

    def test_show_resolves_dsh_and_pi_by_session_id_substring(self):
        out, err, code = self.run_convo("show", "4000-8000-000000000002", "--harness", "dsh", "--no-color")
        self.assertEqual(code, 0, err)
        self.assertIn("Two files", out)
        out, err, code = self.run_convo("show", "7000-8000-000000000001", "--harness", "pi", "--no-color")
        self.assertEqual(code, 0, err)
        self.assertIn("Found two pelican files", out)

    def test_dsh_roots_honor_dsh_home(self):
        home = self.root / "dshhome"
        (home / "sessions").mkdir(parents=True)
        os.environ["DSH_HOME"] = str(home)
        self.assertEqual(convo.dsh_session_roots(), [home / "sessions"])

    def test_gemini_pretty_json_is_not_sniffed_as_pi_or_dsh(self):
        gem = self.root / "gem.json"
        gem.write_text('{\n  "sessionId": "x",\n  "messages": []\n}\n')
        self.assertIsNone(convo._sniff_harness(gem))


class LedgerTests(unittest.TestCase):
    """The ledger is exercised through the CLI to keep its public boundary honest."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.data_dir = self.root / "ledger-data"
        self.original_roots = {harness: config["root"] for harness, config in convo.HARNESSES.items()}
        self.old_data_dir = os.environ.get("CONVO_DATA_DIR")
        self.old_source_cap = os.environ.get("CONVO_MAX_SOURCE_BYTES")
        self._ledger = None
        os.environ["CONVO_DATA_DIR"] = str(self.data_dir)
        os.environ["CONVO_MAX_SOURCE_BYTES"] = str(64 * 1024 * 1024)
        for harness, config in convo.HARNESSES.items():
            config["root"] = self.root / harness

    def tearDown(self):
        if self._ledger is not None:
            self._ledger.close()
        for harness, root in self.original_roots.items():
            convo.HARNESSES[harness]["root"] = root
        if self.old_data_dir is None:
            os.environ.pop("CONVO_DATA_DIR", None)
        else:
            os.environ["CONVO_DATA_DIR"] = self.old_data_dir
        if self.old_source_cap is None:
            os.environ.pop("CONVO_MAX_SOURCE_BYTES", None)
        else:
            os.environ["CONVO_MAX_SOURCE_BYTES"] = self.old_source_cap
        self.directory.cleanup()

    def claude_path(self, name: str = "session.jsonl") -> Path:
        return self.root / "claude" / "project" / name

    def write_claude(self, path: Path, user: str, assistant: str, timestamp: str = "2026-08-01T00:00:00Z") -> None:
        write_jsonl(path, [
            {"type": "user", "timestamp": timestamp, "cwd": "/project", "isMeta": False,
             "message": {"content": user}},
            {"type": "assistant", "timestamp": timestamp, "message": {"content": [
                {"type": "text", "text": assistant},
            ]}},
        ])

    def run_convo(self, *args: str) -> tuple[str, str, int]:
        stdout, stderr = io.StringIO(), io.StringIO()
        code = 0
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            try:
                convo.main(list(args))
            except SystemExit as exc:
                code = int(exc.code) if isinstance(exc.code, int) else 1
        return stdout.getvalue(), stderr.getvalue(), code

    def ledger(self):
        if self._ledger is None:
            self._ledger = convo.ledger_lib.Ledger()
        return self._ledger

    def test_sync_is_idempotent_and_uses_the_test_data_directory(self):
        self.write_claude(self.claude_path(), "Find idempotence", "Stored once")
        first, _, first_code = self.run_convo("sync", "--json")
        second, _, second_code = self.run_convo("sync", "--json")
        self.assertEqual(first_code, 0)
        self.assertEqual(second_code, 0)
        self.assertEqual(json.loads(first)["imported"], 1)
        self.assertEqual(json.loads(second)["unchanged"], 1)
        self.assertGreater(json.loads(first)["bytes_processed"], 0)
        self.assertEqual(json.loads(second)["bytes_processed"], 0)
        self.assertGreater(json.loads(second)["bytes_observed"], 0)
        self.assertEqual(self.ledger().status()["messages"], 2)
        self.assertTrue((self.data_dir / "ledger.sqlite3").exists())

    def test_unchanged_full_sync_uses_one_database_connection(self):
        for index in range(25):
            self.write_claude(self.claude_path(f"source-{index}.jsonl"), f"source {index}", "answer")
        self.run_convo("sync")
        real_connect = convo.ledger_lib.sqlite3.connect
        calls = 0

        def counted_connect(*args, **kwargs):
            nonlocal calls
            calls += 1
            return real_connect(*args, **kwargs)

        with mock.patch.object(convo.ledger_lib.sqlite3, "connect", side_effect=counted_connect):
            _, _, code = self.run_convo("sync")
        self.assertEqual(code, 0)
        self.assertEqual(calls, 1)

    def test_thousand_oversized_sources_use_bounded_batch_commits(self):
        os.environ["CONVO_MAX_SOURCE_BYTES"] = "1"
        for index in range(1000):
            path = self.root / "gemini" / f"project-{index}" / "chats" / f"session-{index}.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("too large for this test cap\n", encoding="utf-8")
        real_commit_batch = convo.ledger_lib.Ledger.commit_batch
        commits = 0

        def counted_commit_batch(ledger):
            nonlocal commits
            commits += 1
            return real_commit_batch(ledger)

        with mock.patch.object(convo.ledger_lib.Ledger, "commit_batch", new=counted_commit_batch):
            _, _, code = self.run_convo("sync")
        self.assertEqual(code, 2)
        # 1,000 source transitions at 250/batch plus the final missing-source pass.
        self.assertEqual(commits, 5)

    def test_changed_source_replaces_prior_rows(self):
        path = self.claude_path()
        self.write_claude(path, "old unique topic", "old answer")
        self.run_convo("sync")
        self.write_claude(path, "new unique topic", "new answer", "2026-08-02T00:00:00Z")
        self.run_convo("sync")
        self.assertEqual(self.ledger().search("old unique topic"), [])
        hits = self.ledger().search("new unique topic")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["text"], "new unique topic")

    def test_missing_source_keeps_a_searchable_snapshot_with_honest_labels(self):
        path = self.claude_path()
        self.write_claude(path, "retained deletion topic", "retained answer")
        self.run_convo("sync")
        path.unlink()
        _, _, code = self.run_convo("sync")
        self.assertEqual(code, 0)
        hit = self.ledger().search("retained deletion topic")[0]
        self.assertEqual(hit["source_status"], "missing")
        self.assertEqual(hit["content_basis"], "snapshot")
        self.assertEqual(hit["completeness"], "normalized_snapshot_source_missing")

    def test_reappeared_missing_source_is_reimported_even_with_same_identity(self):
        path = self.claude_path()
        self.write_claude(path, "reappeared source topic", "answer")
        self.run_convo("sync")
        hidden = self.root / "hidden-project"
        path.parent.rename(hidden)
        self.run_convo("sync")
        self.assertEqual(self.ledger().search("reappeared source topic")[0]["source_status"], "missing")
        hidden.rename(path.parent)
        _, _, code = self.run_convo("sync")
        self.assertEqual(code, 0)
        self.assertEqual(self.ledger().search("reappeared source topic")[0]["source_status"], "present")

    def test_access_failure_is_retried_after_the_source_becomes_readable(self):
        path = self.claude_path()
        self.write_claude(path, "access recovery topic", "answer")
        self.run_convo("sync")
        self.ledger().record_access_failure("claude", path, OSError("transient permission failure"))
        _, _, code = self.run_convo("sync")
        self.assertEqual(code, 0)
        hit = self.ledger().search("access recovery topic")[0]
        self.assertEqual(hit["source_status"], "present")

    def test_parse_failure_preserves_last_good_rows_and_is_partial(self):
        path = self.claude_path()
        self.write_claude(path, "preserve good topic", "good answer")
        self.run_convo("sync")
        path.write_text('{"type":"user"}\nnot-json\n', encoding="utf-8")
        first, stderr, code = self.run_convo("sync", "--json")
        self.assertEqual(code, 0)
        self.assertNotIn("source preserved after parse failure", stderr)
        self.assertEqual(json.loads(first)["partial"], 1)
        self.assertEqual(json.loads(first)["failed"], 0)
        hit = self.ledger().search("preserve good topic")[0]
        self.assertEqual(hit["source_status"], "partial")
        self.assertEqual(hit["content_basis"], "snapshot")
        second, _, second_code = self.run_convo("sync", "--json")
        self.assertEqual(second_code, 0)
        self.assertEqual(json.loads(second)["unchanged"], 1)
        self.assertEqual(json.loads(second)["partial"], 1)
        self.assertEqual(json.loads(second)["failed"], 0)
        _, verbose, verbose_code = self.run_convo("sync", "--verbose")
        self.assertEqual(verbose_code, 0)
        self.assertIn(str(path), verbose)
        self.assertIn("cached source partial", verbose)

    def test_jsonl_sources_stream_past_the_legacy_whole_file_cap(self):
        path = self.claude_path()
        self.write_claude(path, "cap preserves topic", "good answer")
        self.run_convo("sync")
        os.environ["CONVO_MAX_SOURCE_BYTES"] = "1"
        _, stderr, code = self.run_convo("sync")
        self.assertEqual(code, 0)
        self.assertNotIn("oversized", stderr)
        hit = self.ledger().search("cap preserves topic")[0]
        self.assertEqual(hit["source_status"], "present")
        self.assertEqual(self.ledger().status()["oversized_sources"], 0)

    def test_streaming_normalization_matches_existing_jsonl_loaders(self):
        cases = {
            "claude": (self.claude_path(), [
                {"type": "user", "isMeta": False, "message": {"content": "# AGENTS.md instructions, but explicit user"}},
                {"type": "assistant", "timestamp": "2026-08-01T00:00:00Z", "message": {"content": [{"type": "text", "text": "first"}]}},
                {"type": "assistant", "timestamp": "2026-08-01T00:00:01Z", "message": {"content": [{"source": {"type": "base64"}}]}},
            ]),
            "codex": (self.root / "codex" / "2026" / "rollout-codex.jsonl", [
                {"type": "session_meta", "payload": {"cwd": "/project"}},
                {"type": "response_item", "timestamp": "2026-08-01T00:00:00Z", "payload": {"type": "message", "role": "user", "content": "question"}},
                {"type": "response_item", "timestamp": "2026-08-01T00:00:01Z", "payload": {"type": "message", "role": "assistant", "content": "first"}},
                {"type": "response_item", "timestamp": "2026-08-01T00:00:02Z", "payload": {"type": "message", "role": "assistant", "content": "second"}},
            ]),
            "qwen": (self.root / "qwen" / "project" / "chats" / "qwen.jsonl", [
                {"type": "user", "provenance": "real_user", "message": {"parts": [{"text": "question"}]}},
                {"type": "assistant", "timestamp": "2026-08-01T00:00:01Z", "message": {"parts": [{"text": "first"}]}},
                {"type": "assistant", "timestamp": "2026-08-01T00:00:02Z", "message": {"parts": [{"text": "second"}]}},
            ]),
        }
        for harness, (path, rows) in cases.items():
            with self.subTest(harness=harness):
                write_jsonl(path, rows)
                raw = convo.HARNESSES[harness]["loader"](path)
                expected = [(m.role, m.text, m.timestamp) for m in convo._normalized_source(harness, path, raw, path.stat()).messages]
                streamed = convo._stream_jsonl_source(harness, path, path.stat(), self.data_dir / "spool")
                try:
                    actual = [(m.role, m.text, m.timestamp) for m in streamed.source.messages]
                finally:
                    streamed.spool_path.unlink(missing_ok=True)
                self.assertEqual(actual, expected)

    def test_streaming_hash_is_exact_and_sync_never_rehashes_jsonl(self):
        path = self.claude_path()
        self.write_claude(path, "single pass hash", "answer")
        expected = hashlib.sha256(path.read_bytes()).hexdigest()
        streamed = convo._stream_jsonl_source("claude", path, path.stat(), self.data_dir / "spool")
        try:
            self.assertEqual(streamed.bytes_read, path.stat().st_size)
            self.assertEqual(streamed.content_hash, expected)
        finally:
            streamed.spool_path.unlink(missing_ok=True)
        with mock.patch.object(convo.ledger_lib.Ledger, "hash_file", side_effect=AssertionError("second pass")), \
                mock.patch.object(convo, "_hash_file_prefix", side_effect=AssertionError("growth proof")):
            _, _, code = self.run_convo("sync")
        self.assertEqual(code, 0)
        with sqlite3.connect(self.data_dir / "ledger.sqlite3") as conn:
            self.assertEqual(conn.execute("SELECT content_hash FROM source_files").fetchone()[0], expected)

    def test_stream_spool_is_removed_when_reading_raises(self):
        path = self.claude_path()
        self.write_claude(path, "spool failure", "answer")
        with mock.patch.object(convo, "_sync_jsonl_rows", side_effect=OSError("injected read failure")):
            with self.assertRaises(OSError):
                convo._stream_jsonl_source("claude", path, path.stat(), self.data_dir / "spool")
        self.assertEqual(list((self.data_dir / "spool").glob("sync-*.jsonl")), [])

    def test_stream_spool_is_removed_on_interrupt_and_next_sync_purges_stale_spools(self):
        path = self.claude_path()
        self.write_claude(path, "interrupt spool", "answer")
        with mock.patch.object(convo, "_sync_jsonl_rows", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                convo._stream_jsonl_source("claude", path, path.stat(), self.data_dir / "spool")
        spool_dir = self.data_dir / "spool"
        self.assertEqual(list(spool_dir.glob("sync-*.jsonl")), [])
        stale = spool_dir / "sync-stale.jsonl"
        stale.write_text("sensitive temporary text", encoding="utf-8")
        _, _, code = self.run_convo("sync")
        self.assertEqual(code, 0)
        self.assertFalse(stale.exists())

    def test_ledger_write_failure_is_not_mislabeled_as_a_source_parse_failure(self):
        path = self.claude_path()
        self.write_claude(path, "write failure", "answer")
        with mock.patch.object(convo.ledger_lib.Ledger, "replace_source", side_effect=sqlite3.OperationalError("disk full")):
            _, stderr, code = self.run_convo("sync")
        self.assertEqual(code, 2)
        self.assertIn("ledger write transaction failed", stderr)
        self.assertNotIn("source preserved after parse failure", stderr)
        self.assertEqual(self.ledger().status()["sources"], {})
        self.assertEqual(list((self.data_dir / "spool").glob("sync-*.jsonl")), [])

    def test_stream_keeps_bounded_malformed_diagnostic_samples(self):
        path = self.claude_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("not-json\n" * 1000, encoding="utf-8")
        streamed = convo._stream_jsonl_source("claude", path, path.stat(), self.data_dir / "spool")
        try:
            self.assertEqual(streamed.source.source_status, "partial")
            self.assertIn("1000 malformed JSONL row(s)", streamed.source.parser_error)
            self.assertEqual(streamed.source.parser_error.count("corrupt JSONL"), 3)
        finally:
            streamed.spool_path.unlink(missing_ok=True)

    def test_stream_chunks_oversized_normalized_assistant_messages(self):
        path = self.claude_path()
        self.write_claude(path, "question", "abcdefghij")
        with mock.patch.object(convo, "MAX_NORMALIZED_MESSAGE_BYTES", 4):
            streamed = convo._stream_jsonl_source("claude", path, path.stat(), self.data_dir / "spool")
        try:
            messages = list(streamed.source.messages)
            self.assertEqual(streamed.source.source_status, "partial")
            self.assertEqual("".join(message.text for message in messages if message.role == "assistant"), "abcdefghij")
            self.assertTrue(all(len(message.text.encode("utf-8")) <= 4 for message in messages if message.role == "assistant"))
        finally:
            streamed.spool_path.unlink(missing_ok=True)

    def test_legacy_oversized_jsonl_is_invalidated_by_streaming_parser_version(self):
        path = self.claude_path()
        self.write_claude(path, "legacy cap topic", "answer")
        self.ledger().record_oversized(
            "claude", path, path.stat(), 1, "whole-session-v0", convo.LEDGER_POLICY_VERSION,
        )
        _, _, code = self.run_convo("sync")
        self.assertEqual(code, 0)
        hit = self.ledger().search("legacy cap topic")[0]
        self.assertEqual(hit["source_status"], "present")
        self.assertEqual(self.ledger().status()["oversized_sources"], 0)

    def test_torn_final_jsonl_row_is_ignored_then_imported_after_resume(self):
        path = self.claude_path()
        self.write_claude(path, "stable before torn", "first reply")
        with path.open("a", encoding="utf-8") as stream:
            stream.write('{"type":"user"')
        _, _, code = self.run_convo("sync")
        self.assertEqual(code, 0)
        self.assertEqual(len(self.ledger().search("stable before torn")), 1)
        with path.open("a", encoding="utf-8") as stream:
            stream.write(',"timestamp":"2026-08-02T00:00:00Z","cwd":"/project","isMeta":false,"message":{"content":"resumed torn row"}}\n')
        self.run_convo("sync")
        self.assertEqual(len(self.ledger().search("resumed torn row")), 1)

    def test_pending_zero_row_rewrite_preserves_prior_snapshot(self):
        path = self.claude_path()
        self.write_claude(path, "prior pending snapshot", "answer")
        self.run_convo("sync")
        path.write_text('{"type":"user"', encoding="utf-8")
        _, _, code = self.run_convo("sync")
        self.assertEqual(code, 0)
        hit = self.ledger().search("prior pending snapshot")[0]
        self.assertEqual(hit["source_status"], "pending")
        self.assertEqual(hit["content_basis"], "snapshot")

    def test_new_pending_zero_row_source_has_no_messages(self):
        path = self.claude_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"type":"user"', encoding="utf-8")
        _, _, code = self.run_convo("sync")
        self.assertEqual(code, 0)
        self.assertEqual(self.ledger().status()["pending_sources"], 1)
        self.assertEqual(self.ledger().status()["messages"], 0)

    def test_no_normalized_messages_are_skipped_and_cached(self):
        path = self.claude_path()
        write_jsonl(path, [{"type": "user", "isMeta": True, "message": {"content": "system only"}}])
        first, stderr, code = self.run_convo("sync", "--json")
        second, _, second_code = self.run_convo("sync", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(second_code, 0)
        self.assertEqual(json.loads(first)["skipped"], 1)
        self.assertEqual(json.loads(second)["unchanged"], 1)
        self.assertEqual(self.ledger().status()["skipped_sources"], 1)
        self.assertNotIn("sync progress", stderr)

    def test_malformed_complete_row_retains_valid_rows_on_both_sides(self):
        path = self.claude_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({"type": "user", "isMeta": False, "message": {"content": "before malformed"}}) + "\n"
            "{definitely bad}\n"
            + json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "after malformed"}]}}) + "\n",
            encoding="utf-8",
        )
        first, _, code = self.run_convo("sync", "--json")
        second, _, second_code = self.run_convo("sync", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(second_code, 0)
        self.assertEqual(json.loads(first)["partial"], 1)
        self.assertEqual(json.loads(first)["failed"], 0)
        self.assertEqual(json.loads(second)["unchanged"], 1)
        self.assertEqual(json.loads(second)["partial"], 1)
        self.assertEqual(json.loads(second)["failed"], 0)
        self.assertEqual(self.ledger().search("before malformed")[0]["source_status"], "partial")
        self.assertEqual(self.ledger().search("after malformed")[0]["source_status"], "partial")

    def test_torn_final_row_is_pending_and_cached_until_changed(self):
        path = self.claude_path()
        self.write_claude(path, "pending prefix", "answer")
        with path.open("a", encoding="utf-8") as stream:
            stream.write('{"type":"assistant"')
        _, _, code = self.run_convo("sync")
        _, verbose, second_code = self.run_convo("sync", "--verbose")
        self.assertEqual(code, 0)
        self.assertEqual(second_code, 0)
        self.assertEqual(self.ledger().status()["pending_sources"], 1)
        self.assertIn(str(path), verbose)
        self.assertIn("cached source pending", verbose)

    def test_search_ranks_equal_text_matches_by_message_timestamp(self):
        self.write_claude(self.claude_path("old.jsonl"), "ranking shared phrase", "old", "2026-08-01T00:00:00Z")
        self.write_claude(self.claude_path("new.jsonl"), "ranking shared phrase", "new", "2026-08-03T00:00:00Z")
        self.run_convo("sync")
        hits = self.ledger().search("ranking shared phrase")
        self.assertEqual([hit["session_id"] for hit in hits], ["new", "old"])

    def test_fts_query_safety_treats_operators_and_punctuation_as_terms(self):
        self.write_claude(self.claude_path(), "safe FTS tokens", "answer")
        self.run_convo("sync")
        for query in ('" OR *', "safe OR tokens", "(((())))"):
            _, _, code = self.run_convo("search", query, "--json")
            self.assertEqual(code, 0, query)

    def write_chat(self, name: str, *exchanges: tuple[str, str], day: int = 1) -> None:
        write_jsonl(self.claude_path(name), [row for minute, (user, assistant) in enumerate(exchanges) for row in (
            {"type": "user", "timestamp": f"2026-08-{day:02}T00:{minute:02}:00Z", "cwd": "/project", "isMeta": False,
             "message": {"content": user}},
            {"type": "assistant", "timestamp": f"2026-08-{day:02}T00:{minute:02}:30Z", "message": {"content": [
                {"type": "text", "text": assistant}]}},
        )])

    def find(self, *args: str) -> list[dict]:
        stdout, stderr, code = self.run_convo("find", *args, "--json")
        self.assertEqual(code, 0, stderr)
        return json.loads(stdout)["results"]

    def test_find_answers_a_question_whose_words_are_in_no_single_message(self):
        self.write_chat("shed.jsonl", ("The shed needs a coat of paint", "Which colour do you want?"),
                        ("Green, like the fence", "Green it is."))
        self.write_chat("soup.jsonl", ("How long does lentil soup keep?", "Four days in the fridge."))
        self.run_convo("sync")
        question = "didn't we pick a colour of paint for the shed?"
        self.assertEqual(self.ledger().search(question), [])
        found = self.find(question)
        self.assertEqual([hit["session_id"] for hit in found], ["shed"])
        self.assertEqual(found[0]["matching_messages"], 2)

    def test_find_shows_a_conversation_once_and_prefers_one_that_stays_on_the_subject(self):
        self.write_chat("passing.jsonl", ("greenhouse", "Noted."), ("Now the lentil soup", "Four days."), day=2)
        self.write_chat("subject.jsonl", ("Where should the greenhouse stand?", "The greenhouse wants morning sun."),
                        ("Is the greenhouse too close to the wall?", "Move the greenhouse one metre."))
        self.run_convo("sync")
        self.assertEqual([hit["session_id"] for hit in self.find("where did we put the greenhouse")],
                         ["subject", "passing"])

    def test_find_folds_a_resumed_copy_but_not_a_conversation_that_shares_one_message(self):
        start = (("Plan the greenhouse", "Start with the greenhouse floor."), ("Greenhouse glass?", "Use old windows."))
        self.write_chat("first.jsonl", *start)
        self.write_chat("resumed.jsonl", *start, day=2)
        self.write_chat("other.jsonl", ("Plan the greenhouse", "A greenhouse heater costs more to run."),
                        ("Greenhouse heater wattage?", "Two kilowatts for that greenhouse."), day=3)
        self.run_convo("sync")
        found = self.find("greenhouse plan")
        self.assertEqual(sorted(len(hit["copies"]) for hit in found), [0, 1])
        self.assertEqual({hit["session_id"] for hit in found} | set(sum((hit["copies"] for hit in found), [])),
                         {"first", "resumed", "other"})

    def test_find_time_window_can_leave_out_the_conversation_that_asks(self):
        self.write_chat("answer.jsonl", ("Paint the shed green", "Done."), day=1)
        self.write_chat("asking.jsonl", ("which paint did we use for the shed", "Let me look."), day=5)
        self.run_convo("sync")
        question = "which paint did we use for the shed"
        self.assertEqual({hit["session_id"] for hit in self.find(question)}, {"answer", "asking"})
        self.assertEqual([hit["session_id"] for hit in self.find(question, "--before", "2026-08-04T00:00:00+00:00")],
                         ["answer"])
        self.assertEqual([hit["session_id"] for hit in self.find(question, "--since", "2026-08-04T00:00:00+00:00")],
                         ["asking"])
        _, stderr, code = self.run_convo("find", question, "--before", "yesterday-ish")
        self.assertNotEqual(code, 0)

    def test_find_treats_operators_as_words_and_survives_a_question_of_common_words_only(self):
        self.write_chat("safe.jsonl", ("NEAR the shed OR NOT", "answer"))
        self.run_convo("sync")
        for question in ('"shed* OR (', "NEAR(shed)", "what did we say about that", "((()))", "col:shed -x ^y"):
            _, _, code = self.run_convo("find", question, "--json")
            self.assertEqual(code, 0, question)

    def test_find_prints_one_clean_line_for_each_conversation(self):
        source = convo.ledger_lib.ParsedSource(
            "claude", "/untrusted/source", 1, 1, 0, 0, 1, "odd\x1b[31m\nid", "/project",
            (convo.ledger_lib.Message("user", "greenhouse\nfloor \x1b[2J plan", "2026-08-01T00:00:00Z"),))
        self.ledger().replace_source(source, "hash")
        stdout, _, code = self.run_convo("find", "greenhouse floor")
        self.assertEqual(code, 0)
        self.assertNotIn("\x1b", stdout)
        self.assertEqual(len(stdout.splitlines()), 2)      # the conversation, and what to do next
        self.assertIn(f"at most {convo.ledger_lib.FIND_MESSAGES} matching messages", stdout)
        self.assertIn("raising --limit only shows more conversations from those messages", stdout)

    def test_search_human_output_sanitizes_ids_and_quotes_next_command(self):
        source = convo.ledger_lib.ParsedSource(
            "claude", "/untrusted/source", 1, 1,
            0, 0, 1,
            "unsafe; touch /tmp/nope\x1b[31m\nnext", "/project",
            (convo.ledger_lib.Message("user", "terminal safety query", "2026-08-01T00:00:00Z"),),
        )
        self.ledger().replace_source(source, "hash")
        stdout, _, code = self.run_convo("search", "terminal safety query")
        self.assertEqual(code, 0)
        self.assertNotIn("\x1b", stdout)
        self.assertNotIn("convo show unsafe;", stdout)
        self.assertIn("next: convo show 'unsafe; touch /tmp/nope[31m", stdout)

    def test_stale_ledger_warns_on_search_but_still_returns_results_with_unchanged_exit_code(self):
        self.write_claude(self.claude_path("indexed.jsonl"), "already indexed topic", "answer")
        self.run_convo("sync")
        self.write_claude(self.claude_path("unindexed.jsonl"), "brand new topic", "answer")
        stdout, stderr, code = self.run_convo("search", "already indexed topic")
        self.assertEqual(code, 0)
        self.assertIn("ledger is stale", stderr)
        self.assertIn("1 source(s)", stderr)
        self.assertIn("run 'convo sync'", stderr)
        self.assertIn("already indexed topic", stdout)
        self.assertNotIn("stale", stdout)

    def test_stale_ledger_warning_goes_to_stderr_only_so_json_stays_parseable(self):
        self.write_claude(self.claude_path("indexed.jsonl"), "json stays clean", "answer")
        self.run_convo("sync")
        self.write_claude(self.claude_path("unindexed.jsonl"), "another topic", "answer")
        stdout, stderr, code = self.run_convo("search", "json stays clean", "--json")
        self.assertEqual(code, 0)
        self.assertIn("ledger is stale", stderr)
        payload = json.loads(stdout)
        self.assertEqual(payload["results"][0]["text"], "json stays clean")

    def test_fresh_ledger_search_is_silent_on_stderr(self):
        self.write_claude(self.claude_path(), "fresh ledger topic", "answer")
        self.run_convo("sync")
        stdout, stderr, code = self.run_convo("search", "fresh ledger topic")
        self.assertEqual(code, 0)
        self.assertEqual(stderr, "")
        self.assertIn("fresh ledger topic", stdout)

    def test_same_size_rewrite_with_restored_mtime_reindexes_from_stat_identity(self):
        path = self.claude_path()
        self.write_claude(path, "same-size alpha", "answer")
        self.run_convo("sync")
        original_stat = path.stat()
        self.write_claude(path, "same-size bravo", "answer")
        self.assertEqual(path.stat().st_size, original_stat.st_size)
        os.utime(path, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
        rewritten_stat = path.stat()
        self.assertNotEqual(rewritten_stat.st_ctime_ns, original_stat.st_ctime_ns)
        _, _, code = self.run_convo("sync")
        self.assertEqual(code, 0)
        self.assertEqual(self.ledger().search("same-size alpha"), [])
        self.assertEqual(self.ledger().search("same-size bravo")[0]["text"], "same-size bravo")

    def test_append_during_stream_publishes_cold_prefix_and_retries(self):
        path = self.claude_path()
        self.write_claude(path, "candidate before append", "answer")
        initial_size = path.stat().st_size
        original_stream = convo._stream_jsonl_source

        def append_after_stream(*args, **kwargs):
            parsed = original_stream(*args, **kwargs)
            with path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps({"type": "user", "isMeta": False,
                                         "message": {"content": "appended live row"}}) + "\n")
            return parsed

        with mock.patch.object(convo, "_stream_jsonl_source", side_effect=append_after_stream):
            stdout, stderr, code = self.run_convo("sync", "--json", "--verbose")
        result = json.loads(stdout)
        self.assertEqual(code, 0, (stdout, stderr))
        self.assertEqual(result["live"], 1)
        self.assertEqual(result["failed"], 0)
        self.assertEqual(result["bytes_verified"], initial_size)
        self.assertIn("source remains live", stderr)
        hit = self.ledger().search("candidate before append")[0]
        self.assertEqual(hit["source_status"], "live")
        self.assertEqual(hit["content_basis"], "snapshot")
        self.assertEqual(self.ledger().search("appended live row"), [])
        self.assertEqual(self.ledger().current_source_outcome(
            "claude", path, path.stat(), convo.LEDGER_JSONL_PARSER_VERSION,
            convo.LEDGER_POLICY_VERSION, None), None)
        _, _, retry_code = self.run_convo("sync")
        self.assertEqual(retry_code, 0)
        self.assertEqual(self.ledger().search("candidate before append")[0]["source_status"], "present")
        self.assertEqual(self.ledger().search("appended live row")[0]["source_status"], "present")

    def test_rewrite_and_growth_during_stream_is_unsafe_not_live(self):
        path = self.claude_path()
        self.write_claude(path, "old prefix that must not publish", "answer")
        initial_size = path.stat().st_size
        original_stream = convo._stream_jsonl_source

        def rewrite_and_append_after_stream(*args, **kwargs):
            parsed = original_stream(*args, **kwargs)
            self.write_claude(path, "rewritten prefix with a larger replacement body", "answer")
            with path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps({"type": "user", "isMeta": False,
                                         "message": {"content": "additional growth"}}) + "\n")
            self.assertGreater(path.stat().st_size, initial_size)
            return parsed

        with mock.patch.object(convo, "_stream_jsonl_source", side_effect=rewrite_and_append_after_stream):
            stdout, stderr, code = self.run_convo("sync", "--json", "--verbose")
        result = json.loads(stdout)
        self.assertEqual(code, 2)
        self.assertEqual(result["live"], 0)
        self.assertGreater(result["bytes_verified"], 0)
        self.assertIn("verifying streamed prefix", stderr)
        self.assertEqual(self.ledger().search("old prefix that must not publish"), [])
        self.assertEqual(self.ledger().status()["parser_failures"], 1)

    def test_mutation_during_stream_is_failure_and_preserves_prior_snapshot(self):
        path = self.claude_path()
        self.write_claude(path, "prior consistent topic", "answer")
        self.run_convo("sync")
        self.write_claude(path, "candidate topic", "answer")

        original_stream = convo._stream_jsonl_source

        def truncate_after_stream(*args, **kwargs):
            parsed = original_stream(*args, **kwargs)
            path.write_text("", encoding="utf-8")
            return parsed

        with mock.patch.object(convo, "_stream_jsonl_source", side_effect=truncate_after_stream):
            _, stderr, code = self.run_convo("sync", "--verbose")
        self.assertEqual(code, 2)
        self.assertIn("source changed while streaming", stderr)
        hit = self.ledger().search("prior consistent topic")[0]
        self.assertEqual(hit["source_status"], "corrupt")
        self.assertEqual(self.ledger().search("candidate topic"), [])

    def test_same_size_mutation_during_stream_is_not_classified_as_live(self):
        path = self.claude_path()
        self.write_claude(path, "prior rewrite snapshot", "answer")
        self.run_convo("sync")
        self.write_claude(path, "candidate rewrite data", "answer")
        rewritten = path.read_text(encoding="utf-8").replace("candidate", "rewritten", 1)
        self.assertEqual(len(rewritten.encode("utf-8")), path.stat().st_size)
        original_stream = convo._stream_jsonl_source

        def rewrite_after_stream(*args, **kwargs):
            parsed = original_stream(*args, **kwargs)
            path.write_text(rewritten, encoding="utf-8")
            return parsed

        with mock.patch.object(convo, "_stream_jsonl_source", side_effect=rewrite_after_stream):
            _, _, code = self.run_convo("sync")
        self.assertEqual(code, 2)
        hit = self.ledger().search("prior rewrite snapshot")[0]
        self.assertEqual(hit["source_status"], "corrupt")

    def test_status_leads_with_stale_verdict_and_json_adds_fields_without_restructuring(self):
        self.write_claude(self.claude_path("indexed.jsonl"), "status topic", "answer")
        self.run_convo("sync")
        self.write_claude(self.claude_path("unindexed.jsonl"), "unseen topic", "answer")

        stdout, _, code = self.run_convo("status")
        self.assertEqual(code, 0)
        self.assertTrue(stdout.startswith("convo: ledger is stale"))

        json_stdout, _, json_code = self.run_convo("status", "--json")
        self.assertEqual(json_code, 0)
        payload = json.loads(json_stdout)
        self.assertTrue(payload["stale"])
        self.assertEqual(payload["unindexed_sources"], 1)
        # existing keys are untouched — machine consumers keyed on them still work.
        self.assertEqual(payload["messages"], 2)
        self.assertIn("sources", payload)

    def test_known_source_growth_warns_without_syncing(self):
        path = self.claude_path("continued.jsonl")
        self.write_claude(path, "original indexed phrase", "answer")
        self.run_convo("sync")
        self.write_claude(path, "new longer phrase not in indexed snapshot", "answer")
        stdout, _, code = self.run_convo("status", "--json")
        self.assertEqual(code, 0)
        status = json.loads(stdout)
        self.assertTrue(status["stale"])
        self.assertEqual(status["changed_sources"], 1)
        self.assertEqual(status["unindexed_sources"], 0)
        for args in (("search", "original indexed phrase", "--json"),
                     ("find", "original indexed phrase", "--json")):
            stdout, stderr, code = self.run_convo(*args)
            self.assertEqual(code, 0)
            self.assertIn("1 source(s) changed since sync", stderr)
            self.assertTrue(json.loads(stdout)["results"])
        self.assertEqual(self.ledger().search("new longer phrase"), [])
        self.run_convo("sync")
        stdout, _, _ = self.run_convo("status", "--json")
        self.assertFalse(json.loads(stdout)["stale"])

    def test_status_detects_same_inode_edit_and_newly_missing_source_without_reading_logs(self):
        path = self.claude_path("edited.jsonl")
        missing = self.claude_path("missing.jsonl")
        self.write_claude(path, "same-size alpha", "answer")
        self.write_claude(missing, "missing snapshot", "answer")
        self.run_convo("sync")
        before = path.stat()
        self.write_claude(path, "same-size bravo", "answer")
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.assertEqual(path.stat().st_size, before.st_size)
        self.assertNotEqual(path.stat().st_ctime_ns, before.st_ctime_ns)
        missing.unlink()
        with mock.patch.object(convo, "_open_binary", side_effect=AssertionError("no log reads")), \
                mock.patch.object(convo, "_open_text", side_effect=AssertionError("no log reads")):
            out, _, code = self.run_convo("status", "--json")
            self.assertEqual(code, 0)
            status = json.loads(out)
            self.assertTrue(status["stale"])
            self.assertEqual(status["changed_sources"], 1)
            self.assertEqual(status["missing_since_sync"], 1)
            out, err, code = self.run_convo("search", "missing snapshot", "--json")
            self.assertEqual(code, 0)
            self.assertEqual(err.count("ledger is stale"), 1)
            self.assertIn("1 source(s) disappeared since sync", err)
            self.assertTrue(json.loads(out)["results"])
        self.assertTrue(self.ledger().search("same-size alpha"))
        self.assertFalse(self.ledger().search("same-size bravo"))
        self.run_convo("sync")
        status = json.loads(self.run_convo("status", "--json")[0])
        self.assertFalse(status["stale"])
        self.assertEqual(status["sources"]["missing"], 1)

    def test_status_and_search_explain_pending_tail_once(self):
        path = self.claude_path()
        self.write_claude(path, "fixture question", "answer")
        with path.open("a", encoding="utf-8") as stream:
            stream.write('{"type":"assistant","message":')
        self.run_convo("sync")
        out, _, code = self.run_convo("status", "--json")
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out)["stale"])
        out, err, code = self.run_convo("search", "fixture question", "--json")
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out)["results"])
        self.assertEqual(err.count("1 source(s) have pending rows"), 1)
        self.assertEqual(err.count("ledger is stale"), 1)

    def test_a_full_disk_or_memory_error_is_tried_again_and_a_damaged_file_is_not(self):
        self.write_claude(self.claude_path(), "read me later", "answer")
        for error in (OSError(errno.ENOSPC, "No space left on device"), MemoryError()):
            with self.subTest(error=type(error).__name__):
                with mock.patch.object(convo, "_stream_jsonl_source", side_effect=error):
                    stdout, _, code = self.run_convo("sync", "--json")
                self.assertEqual((code, json.loads(stdout)["failed"]), (2, 1))
                stdout, _, code = self.run_convo("sync", "--json")
                self.assertEqual((code, json.loads(stdout)["failed"]), (0, 0))
                self.ledger().close()
                self._ledger = None
                os.utime(self.claude_path())
        with mock.patch.object(convo, "_stream_jsonl_source", side_effect=ValueError("damaged")):
            self.run_convo("sync")
        stdout, _, code = self.run_convo("sync", "--json")
        self.assertEqual((code, json.loads(stdout)["unchanged"]), (2, 1))

    def test_a_full_disk_error_that_an_older_convo_cached_is_tried_again(self):
        self.write_claude(self.claude_path(), "read me later", "answer")
        cached = ValueError("[Errno 28] No space left on device")
        with mock.patch.object(convo, "_stream_jsonl_source", side_effect=cached):
            self.run_convo("sync")
        stdout, _, code = self.run_convo("sync", "--json")
        self.assertEqual((code, json.loads(stdout)["imported"]), (0, 1))

    def test_a_changed_reply_format_is_reported_not_skipped_in_silence(self):
        def row(kind, content, **extra):
            return {"type": kind, "uuid": "u", "isMeta": False, "timestamp": "2026-08-01T00:00:00Z",
                    "message": {"role": kind, "content": content}, **extra}
        renamed = [{"type": "model_text", "text": "the shed is green"}]
        write_jsonl(self.claude_path("changed.jsonl"), [row("user", "what colour was the shed"), row("assistant", renamed)])
        write_jsonl(self.claude_path("replies-only.jsonl"), [row("assistant", renamed)])
        stdout, _, code = self.run_convo("sync", "--json")
        self.assertEqual((code, json.loads(stdout)["partial"], json.loads(stdout)["skipped"]), (0, 2, 0))
        for args in (("find", "colour of the shed"), ("search", "shed", "--json"), ("status",)):
            stdout, stderr, _ = self.run_convo(*args)
            self.assertIn("2 source(s) are in a format convo does not know", stdout + stderr, args)
        json.loads(self.run_convo("search", "shed", "--json")[0])

    def test_tool_turns_side_work_and_request_copies_are_not_a_changed_format(self):
        def row(kind, content, **extra):
            return {"type": kind, "uuid": "u", "isMeta": False, "message": {"role": "assistant", "content": content}, **extra}
        write_jsonl(self.claude_path("quiet.jsonl"), [
            row("assistant", [{"type": "tool_use", "name": "Bash", "input": {}}]),
            row("assistant", [{"type": "thinking", "thinking": "hm"}]),
            row("assistant", [{"type": "text", "text": "<system-reminder>x</system-reminder>"}]),
            row("assistant", [{"type": "text", "text": "a side agent"}], isSidechain=True),
            {"type": "api-request-blob", "hash": "h", "message": {"role": "assistant", "content": "a copy"}},
        ])
        stdout, _, _ = self.run_convo("sync", "--json")
        self.assertEqual((json.loads(stdout)["partial"], json.loads(stdout)["skipped"]), (0, 1))

    def test_only_the_newest_replies_unreadable_after_a_long_history_still_warns(self):
        def row(kind, content):
            return {"type": kind, "uuid": "u", "isMeta": False, "timestamp": "2026-08-01T00:00:00Z",
                    "message": {"role": kind, "content": content}}
        readable = [row("assistant", [{"type": "text", "text": f"answer {n}"}]) for n in range(6)]
        unreadable = row("assistant", [{"type": "model_text", "text": "the shed is green"}])
        # A long readable history, then the newest replies in a shape convo cannot read.
        write_jsonl(self.claude_path("tail.jsonl"),
                    [row("user", "what colour was the shed"), *readable, unreadable, unreadable])
        # One newest unread reply, and a short conversation with one, are not a changed format.
        write_jsonl(self.claude_path("one-newest.jsonl"),
                    [row("user", "what colour was the shed"), *readable, unreadable])
        write_jsonl(self.claude_path("short.jsonl"), [row("user", "hi"), readable[0], unreadable])
        stdout, _, code = self.run_convo("sync", "--json")
        self.assertEqual((code, json.loads(stdout)["partial"]), (0, 1))
        stdout, stderr, _ = self.run_convo("status")
        self.assertIn("1 source(s) are in a format convo does not know", stdout + stderr)

    def test_a_renamed_text_content_or_role_field_is_a_changed_format(self):
        # Each row keeps the exact shape its harness writes in the fixtures above,
        # with one field renamed: "text", "content"/"parts", or "role".
        write_jsonl(self.claude_path("text-renamed.jsonl"), [
            {"type": "user", "uuid": "u", "isMeta": False, "message": {"role": "user", "content": "hi"}},
            {"type": "assistant", "uuid": "u", "isMeta": False,
             "message": {"role": "assistant", "content": [{"type": "text", "body": "the shed is green"}]}},
        ])
        write_jsonl(self.claude_path("content-renamed.jsonl"), [
            {"type": "user", "uuid": "u", "isMeta": False, "message": {"role": "user", "content": "hi"}},
            {"type": "assistant", "uuid": "u", "isMeta": False,
             "message": {"role": "assistant", "body": [{"type": "text", "text": "the shed is green"}]}},
        ])
        write_jsonl(self.root / "codex" / "2026" / "rollout-role-renamed.jsonl", [
            {"type": "response_item", "timestamp": "2026-08-01T01:00:01Z", "payload": {
                "type": "message", "role": "user", "content": [{"type": "input_text", "text": "hi"}]}},
            {"type": "response_item", "timestamp": "2026-08-01T01:00:02Z", "payload": {
                "type": "message", "speaker": "assistant",
                "content": [{"type": "output_text", "text": "the shed is green"}]}},
        ])
        write_jsonl(self.root / "codex" / "2026" / "rollout-content-renamed.jsonl", [
            {"type": "response_item", "timestamp": "2026-08-01T01:00:01Z", "payload": {
                "type": "message", "role": "user", "content": "hi"}},
            {"type": "response_item", "timestamp": "2026-08-01T01:00:02Z", "payload": {
                "type": "message", "role": "assistant", "body": "the shed is green"}},
        ])
        write_jsonl(self.root / "pi" / "project" / "role-renamed.jsonl", [
            {"type": "message", "id": "a3", "parentId": "a2", "timestamp": "2026-07-17T18:39:04.545Z",
             "message": {"role": "user", "content": [{"type": "text", "text": "hi"}], "timestamp": 1784313544544}},
            {"type": "message", "id": "a7", "parentId": "a6", "timestamp": "2026-07-17T18:39:41.000Z",
             "message": {"speaker": "assistant", "content": [{"type": "text", "text": "the shed is green"}],
                         "stopReason": "stop", "timestamp": 1784313581000}},
        ])
        write_jsonl(self.root / "qwen" / "project" / "chats" / "parts-renamed.jsonl", [
            {"sessionId": "qwen-target", "timestamp": "2026-08-01T02:00:00Z", "type": "user",
             "provenance": "real_user", "cwd": "/project",
             "message": {"role": "user", "parts": [{"text": "hi"}]}},
            {"sessionId": "qwen-target", "timestamp": "2026-08-01T02:00:03Z", "type": "assistant",
             "provenance": "assistant_output", "cwd": "/project",
             "message": {"role": "model", "body": [{"text": "the shed is green"}]}},
        ])
        write_jsonl(self.root / "qwen" / "project" / "chats" / "text-renamed.jsonl", [
            {"sessionId": "qwen-target", "timestamp": "2026-08-01T02:00:00Z", "type": "user",
             "provenance": "real_user", "cwd": "/project",
             "message": {"role": "user", "parts": [{"text": "hi"}]}},
            {"sessionId": "qwen-target", "timestamp": "2026-08-01T02:00:03Z", "type": "assistant",
             "provenance": "assistant_output", "cwd": "/project",
             "message": {"role": "model", "parts": [{"body": "the shed is green"}]}},
        ])
        # Ordinary tool and thinking turns beside a readable reply are not a changed format.
        write_jsonl(self.root / "pi" / "project" / "ordinary.jsonl", [
            {"type": "message", "id": "a3", "parentId": "a2", "timestamp": "2026-07-17T18:39:04.545Z",
             "message": {"role": "user", "content": [{"type": "text", "text": "hi"}], "timestamp": 1784313544544}},
            {"type": "message", "id": "a4", "parentId": "a3", "timestamp": "2026-07-17T18:39:31.395Z",
             "message": {"role": "assistant", "content": [
                 {"type": "thinking", "thinking": "I should look first.", "thinkingSignature": "reasoning_content"},
                 {"type": "toolCall", "id": "call1", "name": "bash", "arguments": {"command": "ls"}}],
                 "stopReason": "toolUse", "timestamp": 1784313571395}},
            {"type": "message", "id": "a7", "parentId": "a6", "timestamp": "2026-07-17T18:39:41.000Z",
             "message": {"role": "assistant", "content": [{"type": "text", "text": "the shed is green"}],
                         "stopReason": "stop", "timestamp": 1784313581000}},
        ])
        stdout, _, code = self.run_convo("sync", "--json")
        self.assertEqual((code, json.loads(stdout)["partial"]), (0, 7))
        stdout, stderr, _ = self.run_convo("status")
        self.assertIn("7 source(s) are in a format convo does not know", stdout + stderr)

    def test_status_reports_fresh_when_every_disk_source_is_indexed(self):
        self.write_claude(self.claude_path(), "everything synced", "answer")
        self.run_convo("sync")
        stdout, _, code = self.run_convo("status")
        self.assertEqual(code, 0)
        self.assertTrue(stdout.startswith("convo: ledger is fresh"))
        json_stdout, _, _ = self.run_convo("status", "--json")
        self.assertFalse(json.loads(json_stdout)["stale"])

    def test_future_schema_version_is_not_downgraded_and_status_fails_cleanly(self):
        self.ledger().status()
        self._ledger.close()
        self._ledger = None
        with sqlite3.connect(self.data_dir / "ledger.sqlite3") as conn:
            conn.execute("PRAGMA user_version = 99")
        with self.assertRaises(SystemExit) as raised:
            convo.main(["status"])
        self.assertIn("newer than supported", str(raised.exception))
        with sqlite3.connect(self.data_dir / "ledger.sqlite3") as conn:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 99)

    def test_sync_lock_excludes_other_syncs_while_wal_readers_continue(self):
        writer = convo.ledger_lib.Ledger()
        reader = convo.ledger_lib.Ledger()
        contender = convo.ledger_lib.Ledger()
        try:
            writer.status()
            with writer.sync_lock():
                writer.begin_batch()
                self.assertEqual(reader.status()["messages"], 0)
                self.assertEqual(reader.search("anything"), [])
                with self.assertRaises(convo.ledger_lib.LedgerBusyError):
                    with contender.sync_lock():
                        pass
                writer.commit_batch()
        finally:
            writer.close()
            reader.close()
            contender.close()

    def test_rollback_batch_keeps_ledger_connection_usable(self):
        source = convo.ledger_lib.ParsedSource(
            "claude", "/rollback-source", 1, 1, 0, 0, 1, "rollback", None,
            (convo.ledger_lib.Message("user", "discarded", None),),
        )
        ledger = self.ledger()
        ledger.begin_batch()
        ledger.replace_source(source, "hash")
        ledger.rollback_batch()
        self.assertEqual(ledger.status()["messages"], 0)
        self.assertFalse(ledger._batch_active)

    def test_parsing_never_runs_inside_a_buffered_write_batch(self):
        for index in range(convo.ledger_lib.SYNC_BATCH_SIZE + 1):
            self.write_claude(self.claude_path(f"buffered-{index}.jsonl"), f"buffer {index}", "answer")
        original_stream = convo._stream_jsonl_source
        original_begin = convo.ledger_lib.Ledger.begin_batch
        original_commit = convo.ledger_lib.Ledger.commit_batch
        write_active = False

        def checked_stream(*args, **kwargs):
            self.assertFalse(write_active)
            return original_stream(*args, **kwargs)

        def tracked_begin(ledger):
            nonlocal write_active
            original_begin(ledger)
            write_active = True

        def tracked_commit(ledger):
            nonlocal write_active
            original_commit(ledger)
            write_active = False

        convo._stream_jsonl_source = checked_stream
        try:
            with mock.patch.object(convo.ledger_lib.Ledger, "begin_batch", new=tracked_begin), \
                 mock.patch.object(convo.ledger_lib.Ledger, "commit_batch", new=tracked_commit):
                _, _, code = self.run_convo("sync")
        finally:
            convo._stream_jsonl_source = original_stream
        self.assertEqual(code, 0)

    def test_current_commands_remain_direct_raw_readers_after_ledger_commands(self):
        path = self.claude_path()
        self.write_claude(path, "compatibility needle", "compatibility answer")
        before = [
            self.run_convo("list", "--all-projects", "--no-color"),
            self.run_convo("show", str(path), "--all-projects", "--no-color"),
            self.run_convo("grep", "compatibility needle", "--all-projects", "--no-color"),
        ]
        self.run_convo("status")
        after = [
            self.run_convo("list", "--all-projects", "--no-color"),
            self.run_convo("show", str(path), "--all-projects", "--no-color"),
            self.run_convo("grep", "compatibility needle", "--all-projects", "--no-color"),
        ]
        self.assertEqual(before, after)


class CappedScanStarvationTests(unittest.TestCase):
    """The mtime-order candidate cap in discover() can starve out every real session for a
    harness whose newest-by-mtime files are non-sessions (empty scaffolding, test fixtures,
    a corrupt in-progress write) — genuine data goes silently missing even though it exists
    on disk. `list`/`grep` must retry uncapped for a harness that comes back completely empty.
    """

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.original_root = convo.HARNESSES["qwen"]["root"]
        self.addCleanup(self._restore_setup_state)
        convo.HARNESSES["qwen"]["root"] = self.root / "qwen"
        now = time.time()

        # Many recent, empty (non-session) files — these out-rank the real session by
        # mtime and would fill the whole capped candidate window on their own.
        for i in range(80):
            junk = self.root / "qwen" / f"junk-{i}" / "chats" / "empty.jsonl"
            junk.parent.mkdir(parents=True, exist_ok=True)
            junk.write_text("", encoding="utf-8")
            os.utime(junk, (now - i, now - i))

        # One genuine, older session, buried well outside a small mtime-ordered cap.
        real = self.root / "qwen" / "real-project" / "chats" / "real-session.jsonl"
        write_jsonl(real, [{
            "sessionId": "real-session", "timestamp": "2026-08-01T00:00:00Z", "type": "user",
            "provenance": "real_user", "cwd": "/real-project",
            "message": {"role": "user", "parts": [{"text": "buried real question"}]},
        }])
        os.utime(real, (now - 5000, now - 5000))

    def _restore_setup_state(self):
        convo.HARNESSES["qwen"]["root"] = self.original_root
        self.directory.cleanup()

    def run_convo(self, *args: str) -> tuple[str, str, int]:
        stdout, stderr = io.StringIO(), io.StringIO()
        code = 0
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            try:
                convo.main(list(args))
            except SystemExit as exc:
                code = int(exc.code) if isinstance(exc.code, int) else 1
        return stdout.getvalue(), stderr.getvalue(), code

    def test_list_retries_uncapped_and_still_finds_the_buried_real_session(self):
        out, _, code = self.run_convo(
            "list", "--harness", "qwen", "--all-projects", "--limit", "5")
        self.assertEqual(code, 0)
        self.assertIn("real-session", out)

    def test_grep_retries_uncapped_and_still_finds_the_buried_real_session(self):
        out, _, code = self.run_convo(
            "grep", "buried real question", "--harness", "qwen", "--all-projects", "--limit", "5")
        self.assertEqual(code, 0)
        self.assertIn("real-session", out)

    def test_grep_discloses_when_a_harness_scan_was_bounded(self):
        # A capped scan that DOES find hits (so the starvation retry never fires) must not
        # look identical to a full-corpus search — the cap is real and must be disclosed.
        for i in range(80):
            recent = self.root / "qwen" / f"decoy-{i}" / "chats" / "decoy.jsonl"
            recent.parent.mkdir(parents=True, exist_ok=True)
            write_jsonl(recent, [{
                "sessionId": f"decoy-{i}", "timestamp": "2026-08-20T00:00:00Z", "type": "user",
                "provenance": "real_user", "cwd": "/decoy",
                "message": {"role": "user", "parts": [{"text": "buried real question decoy"}]},
            }])
            os.utime(recent, (time.time() - i, time.time() - i))
        _, err, code = self.run_convo(
            "grep", "buried real question", "--harness", "qwen", "--all-projects", "--limit", "5")
        self.assertEqual(code, 0)
        self.assertIn("scan bounded by --limit", err)
        self.assertIn("qwen", err)


class ShowByIdFindsOldSessionsTests(unittest.TestCase):
    """`show <id>` must find a session however old it is. Old logs are the compressed ones, and a
    machine with more sessions than the newest-first scan window could not open any of them by id."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        saved = {k: convo.HARNESSES["claude"][k] for k in ("root", "roots_fn")}
        def restore():
            convo.HARNESSES["claude"].update(saved)
            self.directory.cleanup()
        self.addCleanup(restore)
        convo.HARNESSES["claude"]["root"] = self.root / "claude"
        convo.HARNESSES["claude"]["roots_fn"] = None
        for i in range(65):                                   # session-000 is the oldest
            path = self.root / "claude" / "project" / f"session-{i:03d}.jsonl"
            write_jsonl(path, [{"type": "user", "timestamp": "2026-08-01T00:00:00Z", "cwd": "/project",
                                "isMeta": False, "message": {"content": f"question {i:03d}"}}])
            os.utime(path, (1_700_000_000 + i, 1_700_000_000 + i))

    def test_show_by_id_finds_a_session_older_than_the_scan_window(self):
        real = convo.discover
        def small_window(harnesses, project_filter, since_ts, limit, **kw):   # the window is 60 files at this limit
            return real(harnesses, project_filter, since_ts, 1, **kw)
        stdout = io.StringIO()
        with mock.patch.object(convo, "discover", small_window), contextlib.redirect_stdout(stdout):
            convo.main(["show", "session-000", "--harness", "claude", "--no-color", "--mode", "final"])
        self.assertIn("question 000", stdout.getvalue())


class ShowFromUserTests(unittest.TestCase):
    """`show --from-user` prints only the human's own messages — the ask/decision trail —
    with no agent replies, for the recurring "give me the whole story" use case.
    """

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.original_root = convo.HARNESSES["claude"]["root"]
        self.original_roots_fn = convo.HARNESSES["claude"]["roots_fn"]
        self.addCleanup(self._restore_setup_state)
        convo.HARNESSES["claude"]["root"] = self.root / "claude"
        convo.HARNESSES["claude"]["roots_fn"] = None
        self.path = self.root / "claude" / "project" / "session.jsonl"
        write_jsonl(self.path, [
            {"type": "user", "timestamp": "2026-08-01T00:00:00Z", "cwd": "/project",
             "isMeta": False, "message": {"content": "first human question"}},
            {"type": "assistant", "timestamp": "2026-08-01T00:00:01Z",
             "message": {"content": [{"type": "text", "text": "agent reply one"}]}},
            {"type": "user", "timestamp": "2026-08-01T00:00:02Z", "cwd": "/project",
             "isMeta": False, "message": {"content": "second human question"}},
            {"type": "assistant", "timestamp": "2026-08-01T00:00:03Z",
             "message": {"content": [{"type": "text", "text": "agent reply two"}]}},
        ])

    def _restore_setup_state(self):
        convo.HARNESSES["claude"]["root"] = self.original_root
        convo.HARNESSES["claude"]["roots_fn"] = self.original_roots_fn
        self.directory.cleanup()

    def run_convo(self, *args: str) -> tuple[str, str, int]:
        stdout, stderr = io.StringIO(), io.StringIO()
        code = 0
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            try:
                convo.main(list(args))
            except SystemExit as exc:
                code = int(exc.code) if isinstance(exc.code, int) else 1
        return stdout.getvalue(), stderr.getvalue(), code

    def test_prints_only_user_messages_no_agent_text(self):
        out, err, code = self.run_convo("show", str(self.path), "--from-user")
        self.assertEqual(code, 0, err)
        self.assertIn("first human question", out)
        self.assertIn("second human question", out)
        self.assertNotIn("agent reply", out)

    def test_json_shape_is_user_messages_list(self):
        out, err, code = self.run_convo("show", str(self.path), "--from-user", "--json")
        self.assertEqual(code, 0, err)
        data = json.loads(out)
        self.assertEqual(set(data), {"harness", "session_id", "path", "project", "user_messages"})
        self.assertEqual([m["text"] for m in data["user_messages"]],
                          ["first human question", "second human question"])

    def test_dash_n_bounds_to_the_last_n_user_messages(self):
        out, err, code = self.run_convo("show", str(self.path), "--from-user", "-n", "1")
        self.assertEqual(code, 0, err)
        self.assertNotIn("first human question", out)
        self.assertIn("second human question", out)


class ShowFromUserQueuedMessageTests(unittest.TestCase):
    """A human can type a follow-up while the agent is still mid-turn; Claude Code
    QUEUES it and auto-delivers it at turn end as a normal `type: "user"` row tagged
    `promptSource: "queued"` (real shape confirmed against live ~/.claude/projects
    JSONL). It is still a real human message — origin.kind is "human" — and must
    surface in `--from-user` exactly like a typed one. Also covers back-to-back
    queued messages delivered with no assistant turn between them (a human can queue
    more than one correction in a single agent turn), which is the common real case.
    """

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.original_root = convo.HARNESSES["claude"]["root"]
        self.original_roots_fn = convo.HARNESSES["claude"]["roots_fn"]
        self.addCleanup(self._restore_setup_state)
        convo.HARNESSES["claude"]["root"] = self.root / "claude"
        convo.HARNESSES["claude"]["roots_fn"] = None
        self.path = self.root / "claude" / "project" / "session.jsonl"
        write_jsonl(self.path, [
            {"type": "user", "timestamp": "2026-08-01T00:00:00Z", "cwd": "/project",
             "isMeta": False, "isSidechain": False, "origin": {"kind": "human"},
             "promptSource": "typed",
             "message": {"content": "start the refactor"}},
            {"type": "assistant", "timestamp": "2026-08-01T00:00:01Z", "isSidechain": False,
             "message": {"content": [{"type": "text", "text": "starting now"}]}},
            {"type": "user", "timestamp": "2026-08-01T00:00:02Z", "cwd": "/project",
             "isMeta": False, "isSidechain": False, "origin": {"kind": "human"},
             "promptSource": "queued",
             "message": {"content": "queued while you were mid-turn: also update the docs"}},
            {"type": "user", "timestamp": "2026-08-01T00:00:03Z", "cwd": "/project",
             "isMeta": False, "isSidechain": False, "origin": {"kind": "human"},
             "promptSource": "queued",
             "message": {"content": "second queued correction, same turn"}},
            {"type": "assistant", "timestamp": "2026-08-01T00:00:04Z", "isSidechain": False,
             "message": {"content": [{"type": "text", "text": "done, docs updated too"}]}},
        ])

    def _restore_setup_state(self):
        convo.HARNESSES["claude"]["root"] = self.original_root
        convo.HARNESSES["claude"]["roots_fn"] = self.original_roots_fn
        self.directory.cleanup()

    def run_convo(self, *args: str) -> tuple[str, str, int]:
        stdout, stderr = io.StringIO(), io.StringIO()
        code = 0
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            try:
                convo.main(list(args))
            except SystemExit as exc:
                code = int(exc.code) if isinstance(exc.code, int) else 1
        return stdout.getvalue(), stderr.getvalue(), code

    def test_queued_human_messages_surface_in_from_user(self):
        out, err, code = self.run_convo("show", str(self.path), "--from-user")
        self.assertEqual(code, 0, err)
        self.assertIn("start the refactor", out)
        self.assertIn("queued while you were mid-turn: also update the docs", out)
        self.assertIn("second queued correction, same turn", out)
        self.assertNotIn("starting now", out)
        self.assertNotIn("done, docs updated too", out)

    def test_queued_human_messages_surface_in_from_user_json(self):
        out, err, code = self.run_convo("show", str(self.path), "--from-user", "--json")
        self.assertEqual(code, 0, err)
        data = json.loads(out)
        texts = [m["text"] for m in data["user_messages"]]
        self.assertEqual(texts, [
            "start the refactor",
            "queued while you were mid-turn: also update the docs",
            "second queued correction, same turn",
        ])


class ShowFromUserQueuedCommandAttachmentTests(unittest.TestCase):
    """A human can also type a follow-up that Claude Code delivers not as a fresh
    `type: "user"` row but as a `type: "attachment"` row whose `attachment.type` is
    `"queued_command"` (real shape confirmed against live ~/.claude/projects JSONL —
    421 occurrences found in one session file alone). `commandMode` distinguishes a
    real human prompt ("prompt") from an unrelated queued-command use, background
    task-notification delivery ("task-notification"), which must NOT be attributed
    to the user. A terminal records `origin.kind == "human"` on a prompt; an app
    records no origin (see test_convo_from_user.py). Both must surface in `--from-user`.
    """

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.original_root = convo.HARNESSES["claude"]["root"]
        self.original_roots_fn = convo.HARNESSES["claude"]["roots_fn"]
        self.addCleanup(self._restore_setup_state)
        convo.HARNESSES["claude"]["root"] = self.root / "claude"
        convo.HARNESSES["claude"]["roots_fn"] = None
        self.path = self.root / "claude" / "project" / "session.jsonl"
        write_jsonl(self.path, [
            {"type": "user", "timestamp": "2026-08-01T00:00:00Z", "cwd": "/project",
             "isMeta": False, "isSidechain": False, "origin": {"kind": "human"},
             "promptSource": "typed",
             "message": {"content": "start the refactor"}},
            {"type": "assistant", "timestamp": "2026-08-01T00:00:01Z", "isSidechain": False,
             "message": {"content": [{"type": "text", "text": "starting now"}]}},
            {"type": "attachment", "timestamp": "2026-08-01T00:00:02Z", "isSidechain": False,
             "attachment": {"type": "queued_command",
                             "prompt": "typed mid-turn: also update the docs",
                             "commandMode": "prompt", "origin": {"kind": "human"},
                             "timestamp": "2026-08-01T00:00:02Z"}},
            {"type": "attachment", "timestamp": "2026-08-01T00:00:03Z", "isSidechain": False,
             "attachment": {"type": "queued_command",
                             "prompt": "background task finished",
                             "commandMode": "task-notification",
                             "timestamp": "2026-08-01T00:00:03Z"}},
            {"type": "assistant", "timestamp": "2026-08-01T00:00:04Z", "isSidechain": False,
             "message": {"content": [{"type": "text", "text": "done, docs updated too"}]}},
        ])

    def _restore_setup_state(self):
        convo.HARNESSES["claude"]["root"] = self.original_root
        convo.HARNESSES["claude"]["roots_fn"] = self.original_roots_fn
        self.directory.cleanup()

    def run_convo(self, *args: str) -> tuple[str, str, int]:
        stdout, stderr = io.StringIO(), io.StringIO()
        code = 0
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            try:
                convo.main(list(args))
            except SystemExit as exc:
                code = int(exc.code) if isinstance(exc.code, int) else 1
        return stdout.getvalue(), stderr.getvalue(), code

    def test_queued_command_attachment_surfaces_in_from_user(self):
        out, err, code = self.run_convo("show", str(self.path), "--from-user")
        self.assertEqual(code, 0, err)
        self.assertIn("start the refactor", out)
        self.assertIn("typed mid-turn: also update the docs", out)
        self.assertNotIn("starting now", out)
        self.assertNotIn("done, docs updated too", out)

    def test_task_notification_attachment_is_not_attributed_to_user(self):
        out, err, code = self.run_convo("show", str(self.path), "--from-user")
        self.assertEqual(code, 0, err)
        self.assertNotIn("background task finished", out)

    def test_queued_command_attachment_surfaces_in_from_user_json(self):
        out, err, code = self.run_convo("show", str(self.path), "--from-user", "--json")
        self.assertEqual(code, 0, err)
        data = json.loads(out)
        texts = [m["text"] for m in data["user_messages"]]
        self.assertEqual(texts, [
            "start the refactor",
            "typed mid-turn: also update the docs",
        ])


class CorruptJsonlToleranceTests(unittest.TestCase):
    """A JSONL source with isolated bad lines must not become entirely unreadable.

    Regression for: `convo show` raised ValueError("corrupt JSONL at ...") and dropped a
    2600+ turn real session because 3 out of 100k+ lines were malformed (two interleaved
    writes torn together). The direct/raw readers (list/show/grep) must skip a malformed
    COMPLETE line, keep parsing to EOF, and report the loss honestly on stderr instead of
    hiding the whole session or the loss.
    """

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.original_root = convo.HARNESSES["claude"]["root"]
        self.original_roots_fn = convo.HARNESSES["claude"]["roots_fn"]
        self.addCleanup(self._restore_setup_state)
        convo.HARNESSES["claude"]["root"] = self.root / "claude"
        convo.HARNESSES["claude"]["roots_fn"] = None
        self.path = self.root / "claude" / "project" / "session.jsonl"
        rows = [
            {"type": "user", "timestamp": "2026-08-01T00:00:00Z", "cwd": "/project",
             "isMeta": False, "message": {"content": "first good question"}},
            {"type": "assistant", "timestamp": "2026-08-01T00:00:01Z",
             "message": {"content": [{"type": "text", "text": "first good answer"}]}},
        ]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lines = [json.dumps(r) for r in rows]
        # A malformed line: two JSON objects torn together on one line, mid-file — the
        # real-world shape seen in the corrupt session that motivated this fix.
        bad_line = (json.dumps({"type": "user", "message": {"content": "truncated"}})[:-1]
                    + json.dumps({"type": "user", "message": {"content": "torn-in"}}))
        lines.append(bad_line)
        lines.append(json.dumps({"type": "user", "timestamp": "2026-08-01T00:00:02Z",
                                  "cwd": "/project", "isMeta": False,
                                  "message": {"content": "second good question"}}))
        lines.append(json.dumps({"type": "assistant", "timestamp": "2026-08-01T00:00:03Z",
                                  "message": {"content": [{"type": "text", "text": "second good answer"}]}}))
        self.path.write_text("".join(line + "\n" for line in lines), encoding="utf-8")

    def _restore_setup_state(self):
        convo.HARNESSES["claude"]["root"] = self.original_root
        convo.HARNESSES["claude"]["roots_fn"] = self.original_roots_fn
        self.directory.cleanup()

    def run_convo(self, *args: str) -> tuple[str, str, int]:
        stdout, stderr = io.StringIO(), io.StringIO()
        code = 0
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            try:
                convo.main(list(args))
            except SystemExit as exc:
                code = int(exc.code) if isinstance(exc.code, int) else 1
        return stdout.getvalue(), stderr.getvalue(), code

    def test_show_recovers_good_messages_around_a_bad_line(self):
        out, err, code = self.run_convo("show", str(self.path), "--mode", "final")
        self.assertEqual(code, 0, err)
        self.assertIn("first good question", out)
        self.assertIn("first good answer", out)
        self.assertIn("second good question", out)
        self.assertIn("second good answer", out)

    def test_show_reports_the_loss_honestly_on_stderr(self):
        _, err, code = self.run_convo("show", str(self.path), "--mode", "final")
        self.assertEqual(code, 0, err)
        self.assertIn("partial session", err)
        self.assertIn(str(self.path), err)
        self.assertIn("1 unparseable line(s) skipped", err)
        self.assertIn("2 user message(s) recovered", err)

    def test_grep_still_finds_matches_around_the_bad_line(self):
        out, err, code = self.run_convo("grep", "second good", "--harness", "claude", "--all-projects")
        self.assertEqual(code, 0, err)
        self.assertIn("second good question", out)
        self.assertIn("partial session", err)

    def test_list_shows_the_session_instead_of_dropping_it(self):
        out, err, code = self.run_convo("list", "--harness", "claude", "--all-projects")
        self.assertEqual(code, 0, err)
        self.assertIn(self.path.stem, out)
        self.assertIn("partial session", err)

    def test_show_latest_exits_cleanly_when_the_full_read_cannot_open_the_file(self):
        # The cheap peek found the session, then the full read failed (a zstd decoder that cannot start).
        def unreadable(path):
            raise OSError(f"cannot start the zstd decoder for {path}")
        with mock.patch.dict(convo.HARNESSES["claude"], {"loader": unreadable}), \
                contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as raised:
            convo.main(["show", "--harness", "claude", "--all-projects", "--mode", "final"])
        self.assertIn("convo: cannot start the zstd decoder", str(raised.exception.code))

    def test_clean_file_reports_no_partial_diagnostic(self):
        clean_path = self.path.parent / "clean.jsonl"
        write_jsonl(clean_path, [
            {"type": "user", "timestamp": "2026-08-01T00:00:00Z", "cwd": "/project",
             "isMeta": False, "message": {"content": "only good question"}},
            {"type": "assistant", "timestamp": "2026-08-01T00:00:01Z",
             "message": {"content": [{"type": "text", "text": "only good answer"}]}},
        ])
        out, err, code = self.run_convo("show", str(clean_path), "--mode", "final")
        self.assertEqual(code, 0, err)
        self.assertNotIn("partial session", err)
        self.assertNotIn("corrupt/unreadable session skipped", err)


class ShowNonObjectLineTests(unittest.TestCase):
    """`convo show` goes on after a line that is valid JSON but not an object, and after a
    tool result that is not text; at the end it says how many lines it could not read.

    The Claude rows keep the exact shape of the representative session in
    test_convo_cli_oracle.py (user / assistant tool_use / user tool_result / assistant),
    with the tool result's text replaced by a number.
    """

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.original_root = convo.HARNESSES["claude"]["root"]
        self.original_roots_fn = convo.HARNESSES["claude"]["roots_fn"]
        self.addCleanup(self._restore_setup_state)
        convo.HARNESSES["claude"]["root"] = self.root / "claude"
        convo.HARNESSES["claude"]["roots_fn"] = None
        self.path = self.root / "claude" / "project" / "session.jsonl"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        rows = [
            {"type": "user", "timestamp": "2026-08-01T00:00:01Z", "cwd": "/project",
             "isMeta": False, "message": {"content": "first good question"}},
            [1, 2], 42, "text", None,
            {"type": "assistant", "timestamp": "2026-08-01T00:00:02Z", "cwd": "/project",
             "message": {"content": [
                 {"type": "thinking", "thinking": "hidden reasoning"},
                 {"type": "text", "text": "claude draft"},
                 {"type": "tool_use", "name": "inspect", "input": {"path": "fixture"}},
             ]}},
            {"type": "user", "timestamp": "2026-08-01T00:00:03Z", "cwd": "/project",
             "isMeta": False, "message": {"content": [
                 {"type": "tool_result", "tool_use_id": "inspect",
                  "content": [{"type": "text", "text": 42}]},
             ]}},
            {"type": "assistant", "timestamp": "2026-08-01T00:00:04Z", "cwd": "/project",
             "message": {"content": [{"type": "text", "text": "final good answer"}]}},
        ]
        self.path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")

    def _restore_setup_state(self):
        convo.HARNESSES["claude"]["root"] = self.original_root
        convo.HARNESSES["claude"]["roots_fn"] = self.original_roots_fn
        self.directory.cleanup()

    def run_convo(self, *args: str) -> tuple[str, str, int]:
        stdout, stderr = io.StringIO(), io.StringIO()
        code = 0
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            try:
                convo.main(list(args))
            except SystemExit as exc:
                code = int(exc.code) if isinstance(exc.code, int) else 1
        return stdout.getvalue(), stderr.getvalue(), code

    def test_show_every_mode_goes_on_and_counts_the_unread_lines(self):
        modes = [
            ("final", ["--mode", "final"]), ("text", ["--mode", "text"]),
            ("full", ["--mode", "full"]), ("json", ["--mode", "full", "--json"]),
            ("from-user", ["--from-user"]), ("from-user json", ["--from-user", "--json"]),
            ("tail", ["-n", "1"]), ("tail full", ["-n", "1", "--mode", "full"]),
        ]
        for label, extra in modes:
            with self.subTest(mode=label):
                out, err, code = self.run_convo("show", str(self.path), *extra)
                self.assertEqual(code, 0, err)
                self.assertIn("first good question", out)
                if not label.startswith("from-user"):
                    self.assertIn("final good answer", out)
                self.assertIn("4 unparseable line(s) skipped", err)
                if label == "full":
                    self.assertIn("42", out)  # the non-text tool result, shown as JSON
                if label == "json":
                    self.assertEqual(json.loads(out)["exchanges"][0]["assistant_final"],
                                     "final good answer")

    def test_show_says_how_many_lines_it_could_not_read_at_the_end(self):
        combined = io.StringIO()
        with contextlib.redirect_stdout(combined), contextlib.redirect_stderr(combined):
            convo.main(["show", str(self.path), "--mode", "final"])
        text = combined.getvalue()
        self.assertLess(text.index("final good answer"),
                        text.index("4 unparseable line(s) skipped"))

    def test_show_counts_non_object_lines_in_pi_and_dsh_logs(self):
        for label, fixture, name, needle in (
                ("pi", "pi-session.jsonl", "pi/session.jsonl", "Found two pelican files"),
                ("dsh", "dsh-synthetic-success-session.jsonl",
                 "dsh/session-00000000-0000-4000-8000-000000000002/session.jsonl",
                 "Two files: brown.txt and white.txt.")):
            with self.subTest(harness=label):
                lines = (FIXTURES / fixture).read_text(encoding="utf-8").splitlines(keepends=True)
                path = self.root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(lines[0] + "[1, 2]\nnull\n" + "".join(lines[1:]),
                                encoding="utf-8")
                out, err, code = self.run_convo("show", str(path), "--no-color")
                self.assertEqual(code, 0, err)
                self.assertIn(needle, out)
                self.assertIn("2 unparseable line(s) skipped", err)


class FixtureFailureCleanupTests(unittest.TestCase):
    def test_all_remaining_file_fixtures_restore_roots_after_setup_failure(self):
        for fixture_type in (ShowFromUserTests, ShowFromUserQueuedMessageTests,
                             ShowFromUserQueuedCommandAttachmentTests, CorruptJsonlToleranceTests):
            with self.subTest(fixture=fixture_type.__name__):
                original = dict(convo.HARNESSES["claude"])
                fixture = fixture_type(unittest.defaultTestLoader.getTestCaseNames(fixture_type)[0])
                try:
                    with mock.patch.object(Path, "write_text", side_effect=OSError("fixture write failed")):
                        with self.assertRaisesRegex(OSError, "fixture write failed"):
                            fixture.setUp()
                    fixture.doCleanups()
                    self.assertEqual(convo.HARNESSES["claude"], original)
                finally:
                    convo.HARNESSES["claude"].update(original)
                    if hasattr(fixture, "directory"):
                        fixture.directory.cleanup()


class PackagingBoundaryTests(unittest.TestCase):
    def test_convo_private_ledger_is_not_vendored_with_uncompact(self):
        self.assertTrue((REPO / "tools" / "convo" / "lib" / "convo_ledger.py").is_file())
        self.assertTrue((REPO / "skills" / "convo" / "scripts" / "lib" / "convo_ledger.py").is_file())
        self.assertFalse((REPO / "skills" / "uncompact" / "scripts" / "lib" / "convo_ledger.py").exists())


if __name__ == "__main__":
    unittest.main()
