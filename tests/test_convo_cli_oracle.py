"""Black-box compatibility oracle for the current ``convo`` CLI.

The subprocess boundary is intentional.  ``convo`` resolves its discovery roots from
``Path.home()`` at import time and its default project from ``Path.cwd()``; setting
``HOME`` and ``cwd`` gives these tests isolated roots without adding a production seam.
"""

import importlib.machinery
import importlib.util
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Optional
from unittest import mock


TOOL = Path(__file__).parents[1] / "tools" / "convo" / "convo"


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def claude_slug(cwd: Path) -> str:
    return "-" + str(cwd).replace("/", "-").lstrip("-")


class ConvoCliOracleTests(unittest.TestCase):
    """Characterize default/list/show/grep across all four supported harnesses."""

    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name)
        self.home = self.root / "home"
        self.project = self.root / "workspace" / "target"
        self.other_project = self.root / "workspace" / "other"
        self.project.mkdir(parents=True)
        self.other_project.mkdir(parents=True)
        self.paths = self._write_representative_sessions()

    def tearDown(self):
        self.tempdir.cleanup()

    def run_cli(self, *args: str, cwd: Optional[Path] = None) -> subprocess.CompletedProcess:
        env = os.environ.copy()
        env["HOME"] = str(self.home)
        env["PYTHONNOUSERSITE"] = "1"
        # This oracle simulates a single-config-dir machine via $HOME alone. Inherited
        # discovery overrides must not pull operator sessions into fixture assertions.
        for variable in ("CLAUDE_CONFIG_DIR", "CONVO_PI_ROOTS", "PI_CODING_AGENT_DIR", "DSH_HOME"):
            env.pop(variable, None)
        return subprocess.run(
            [str(TOOL), *args],
            cwd=str(cwd or self.project),
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )

    def _write_representative_sessions(self) -> dict[str, Path]:
        target = str(self.project)
        paths: dict[str, Path] = {}

        paths["claude"] = self.home / ".claude" / "projects" / claude_slug(self.project) / "claude-target.jsonl"
        write_jsonl(paths["claude"], [
            {
                "type": "user", "timestamp": "2026-08-01T00:00:00Z", "cwd": target,
                "isMeta": True, "message": {"content": "# AGENTS.md instructions"},
            },
            {
                "type": "user", "timestamp": "2026-08-01T00:00:01Z", "cwd": target,
                "isMeta": False, "message": {"content": "needle-claude user"},
            },
            {
                "type": "assistant", "timestamp": "2026-08-01T00:00:02Z", "cwd": target,
                "message": {"content": [
                    {"type": "thinking", "thinking": "hidden reasoning"},
                    {"type": "text", "text": "claude draft"},
                    {"type": "tool_use", "name": "inspect", "input": {"path": "fixture"}},
                ]},
            },
            {
                "type": "user", "timestamp": "2026-08-01T00:00:03Z", "cwd": target,
                "isMeta": False, "message": {"content": [
                    {"type": "tool_result", "tool_use_id": "inspect", "content": "ok"},
                ]},
            },
            {
                "type": "assistant", "timestamp": "2026-08-01T00:00:04Z", "cwd": target,
                "message": {"content": [{"type": "text", "text": "claude final"}]},
            },
            {
                "type": "user", "timestamp": "2026-08-01T00:00:06Z", "cwd": target,
                "isMeta": False, "message": {"content": "second claude prompt"},
            },
            {
                "type": "assistant", "timestamp": "2026-08-01T00:00:07Z", "cwd": target,
                "message": {"content": [{"type": "text", "text": "second claude reply"}]},
            },
            {
                "type": "assistant", "timestamp": "2026-08-01T00:00:08Z", "cwd": target,
                "isSidechain": True, "message": {"content": [{"type": "text", "text": "sidechain noise"}]},
            },
        ])

        paths["codex"] = self.home / ".codex" / "sessions" / "2026" / "08" / "01" / "rollout-codex-target.jsonl"
        write_jsonl(paths["codex"], [
            {"type": "session_meta", "timestamp": "2026-08-01T01:00:00Z", "payload": {"cwd": target}},
            {"type": "response_item", "timestamp": "2026-08-01T01:00:01Z", "payload": {
                "type": "message", "role": "user", "content": "# AGENTS.md instructions preamble",
            }},
            {"type": "response_item", "timestamp": "2026-08-01T01:00:02Z", "payload": {
                "type": "message", "role": "user", "content": [{"type": "input_text", "text": "needle-codex user"}],
            }},
            {"type": "response_item", "timestamp": "2026-08-01T01:00:03Z", "payload": {
                "type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "codex draft"}],
            }},
            {"type": "response_item", "timestamp": "2026-08-01T01:00:04Z", "payload": {
                "type": "reasoning", "summary": [{"text": "hidden reasoning"}],
            }},
            {"type": "response_item", "timestamp": "2026-08-01T01:00:05Z", "payload": {
                "type": "function_call", "name": "inspect", "arguments": {"path": "fixture"}, "call_id": "call-1",
            }},
            {"type": "response_item", "timestamp": "2026-08-01T01:00:06Z", "payload": {
                "type": "function_call_output", "call_id": "call-1", "output": "ok",
            }},
            {"type": "response_item", "timestamp": "2026-08-01T01:00:07Z", "payload": {
                "type": "message", "role": "assistant", "content": "codex final",
            }},
        ])

        qwen_slug = str(self.project).replace("/", "-")
        paths["qwen"] = self.home / ".qwen" / "projects" / qwen_slug / "chats" / "qwen-target.jsonl"
        write_jsonl(paths["qwen"], [
            {
                "sessionId": "qwen-target", "timestamp": "2026-08-01T02:00:00Z", "type": "user",
                "provenance": "real_user", "cwd": target,
                "message": {"role": "user", "parts": [{"text": "needle-qwen user"}]},
            },
            {
                "sessionId": "qwen-target", "timestamp": "2026-08-01T02:00:01Z", "type": "assistant",
                "provenance": "assistant_output", "cwd": target,
                "message": {"role": "model", "parts": [
                    {"text": "hidden reasoning", "thought": True},
                    {"functionCall": {"id": "call-1", "name": "inspect", "args": {"path": "fixture"}}},
                    {"text": "qwen draft"},
                ]},
            },
            {
                "sessionId": "qwen-target", "timestamp": "2026-08-01T02:00:02Z", "type": "tool_result",
                "provenance": "tool_result", "cwd": target,
                "message": {"role": "user", "parts": [{"functionResponse": {
                    "id": "call-1", "name": "inspect", "response": "ok",
                }}]},
            },
            {
                "sessionId": "qwen-target", "timestamp": "2026-08-01T02:00:03Z", "type": "assistant",
                "provenance": "assistant_output", "cwd": target,
                "message": {"role": "model", "parts": [{"text": "qwen final"}]},
            },
            {
                "sessionId": "qwen-target", "timestamp": "2026-08-01T02:00:04Z", "type": "user",
                "provenance": "system", "cwd": target,
                "message": {"role": "user", "parts": [{"text": "internal notification"}]},
            },
        ])

        paths["gemini"] = self.home / ".gemini" / "tmp" / "project-hash" / "chats" / "session-gemini.json"
        paths["gemini"].parent.mkdir(parents=True, exist_ok=True)
        paths["gemini"].write_text(json.dumps({
            "sessionId": "gemini-target", "projectHash": "project-hash",
            "summary": "summary is metadata, not a user turn",
            "messages": [
                {"type": "user", "timestamp": "2026-08-01T03:00:00Z", "content": "needle-gemini user"},
                {"type": "gemini", "timestamp": "2026-08-01T03:00:01Z", "content": "gemini final"},
            ],
        }), encoding="utf-8")

        remote = self.home / ".claude" / "projects" / claude_slug(self.other_project) / "claude-remote.jsonl"
        write_jsonl(remote, [
            {"type": "user", "timestamp": "2026-08-01T04:00:00Z", "cwd": str(self.other_project),
             "isMeta": False, "message": {"content": "needle-remote user"}},
            {"type": "assistant", "timestamp": "2026-08-01T04:00:01Z", "cwd": str(self.other_project),
             "message": {"content": [{"type": "text", "text": "remote reply"}]}},
        ])
        paths["remote"] = remote

        for offset, path in enumerate(paths.values()):
            os.utime(path, (1_754_000_000 + offset, 1_754_000_000 + offset))
        return paths

    def test_default_is_list_and_filters_to_current_project(self):
        default = self.run_cli()
        explicit = self.run_cli("list")

        self.assertEqual(default.returncode, 0)
        self.assertEqual(default.stdout, explicit.stdout)
        self.assertIn("[CC]", default.stdout)
        self.assertIn("[CX]", default.stdout)
        self.assertIn("[QW]", default.stdout)
        self.assertNotIn("claude-remote", default.stdout)
        self.assertNotIn("[GM]", default.stdout)

    def test_list_json_shape_across_all_harnesses(self):
        result = self.run_cli("list", "--all-projects", "--harness", "all", "--limit", "20", "--json")

        self.assertEqual(result.returncode, 0, result.stderr)
        entries = json.loads(result.stdout)
        self.assertEqual({entry["harness"] for entry in entries}, {"claude", "codex", "gemini", "qwen"})
        self.assertIn("claude-remote", {entry["session_id"] for entry in entries})
        self.assertTrue(all(set(entry) == {
            "harness", "session_id", "path", "project", "mtime", "user_msgs",
            "user_msgs_truncated", "first_user", "parse_error_count",
        } for entry in entries))

    def test_list_ignores_inherited_pi_and_dsh_roots(self):
        external = self.root / "external"
        pi_root = external / "pi-agent"
        dsh_home = external / "dsh-home"
        slug = str(self.project).replace("/", "-")
        pi_session = pi_root / "sessions" / slug / "2026-08-01T00-00-00-000Z_00000000-0000-7000-8000-000000000001.jsonl"
        dsh_session = dsh_home / "sessions" / slug / "session-00000000-0000-4000-8000-000000000001" / "session.jsonl"
        for destination, fixture in (
            (pi_session, "pi-session.jsonl"),
            (dsh_session, "dsh-real-error-session.jsonl"),
        ):
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes((Path(__file__).parent / "fixtures" / "convo" / fixture).read_bytes())

        for variable, value in (
            ("CONVO_PI_ROOTS", str(pi_root)),
            ("PI_CODING_AGENT_DIR", str(pi_root)),
            ("DSH_HOME", str(dsh_home)),
        ):
            with self.subTest(variable=variable), mock.patch.dict(os.environ, {variable: value}):
                result = self.run_cli("list", "--all-projects", "--harness", "all", "--limit", "20", "--json")
                self.assertEqual(result.returncode, 0, result.stderr)
                entries = json.loads(result.stdout)
                self.assertEqual({entry["harness"] for entry in entries}, {"claude", "codex", "gemini", "qwen"})

    def test_show_json_shape_and_clean_exchange_for_each_harness(self):
        expected = {
            "claude": ("needle-claude user", "claude final"),
            "codex": ("needle-codex user", "codex final"),
            "gemini": ("needle-gemini user", "gemini final"),
            "qwen": ("needle-qwen user", "qwen final"),
        }
        for harness, path in self.paths.items():
            if harness == "remote":
                continue
            with self.subTest(harness=harness):
                result = self.run_cli("show", str(path), "--json")
                self.assertEqual(result.returncode, 0, result.stderr)
                data = json.loads(result.stdout)
                self.assertEqual(set(data), {"harness", "session_id", "path", "project", "exchanges"})
                self.assertEqual(data["harness"], harness)
                exchange = data["exchanges"][0]
                self.assertEqual(set(exchange), {"ts", "user", "assistant_final", "assistant_all"})
                self.assertEqual((exchange["user"], exchange["assistant_final"]), expected[harness])
                self.assertEqual(exchange["assistant_all"][-1], expected[harness][1])

    def test_grep_regex_json_and_all_projects(self):
        pattern = r"needle-(?:claude|codex|gemini|qwen|remote)"
        scoped = self.run_cli("grep", pattern, "--json")
        all_projects = self.run_cli("grep", pattern, "--all-projects", "--json")

        self.assertEqual(scoped.returncode, 0, scoped.stderr)
        self.assertEqual(all_projects.returncode, 0, all_projects.stderr)
        scoped_hits = json.loads(scoped.stdout)
        all_hits = json.loads(all_projects.stdout)
        self.assertEqual({hit["harness"] for hit in scoped_hits}, {"claude", "codex", "qwen"})
        self.assertEqual({hit["session_id"] for hit in scoped_hits}, {
            "claude-target", "codex-target", "qwen-target",
        })
        self.assertEqual({hit["session_id"] for hit in all_hits}, {
            "claude-target", "codex-target", "gemini-target", "qwen-target", "claude-remote",
        })
        self.assertTrue(all(set(hit) == {"harness", "session_id", "path", "role", "ts", "text"} for hit in all_hits))

    def test_grep_excerpt_follows_late_regex_match(self):
        path = self.home / ".claude" / "projects" / claude_slug(self.project) / "claude-grep-window.jsonl"
        text = "x " * 300 + "needle42\nsecond line after-match"
        write_jsonl(path, [{"type":"user", "timestamp":"2026-08-02T00:00:00Z",
                            "cwd":str(self.project), "isMeta":False, "message":{"content":text}}])
        for pattern, want in ((r"needle[0-9]+", "needle42"),
                              (r"needle42\s+second", "needle42 second"),
                              (r"(?m)^second", "second line"),
                              ("needle42","needle42")):
            with self.subTest(pattern=pattern):
                result = self.run_cli("grep",pattern,"--harness","claude","--no-color")
                self.assertEqual(result.returncode,0,result.stderr)
                self.assertIn(want,result.stdout)
        structured = self.run_cli("grep",r"needle[0-9]+","--harness","claude","--json")
        self.assertEqual(structured.returncode,0,structured.stderr)
        hits = json.loads(structured.stdout)
        self.assertEqual(hits[0]["text"],text)

    def test_grep_excerpt_uses_terminal_safe_text(self):
        path = self.home / ".claude" / "projects" / claude_slug(self.project) / "claude-control-fixture.jsonl"
        text = "local fixture match\x07 after"
        write_jsonl(path, [{"type":"user", "timestamp":"2026-08-02T00:00:00Z",
                            "cwd":str(self.project), "isMeta":False, "message":{"content":text}}])
        result = self.run_cli("grep","local fixture match","--harness","claude","--no-color")
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertIn("after",result.stdout)
        self.assertNotIn("\x07",result.stdout)

    def test_torn_unterminated_final_jsonl_row_is_ignored(self):
        path = self.home / ".claude" / "projects" / claude_slug(self.project) / "claude-torn.jsonl"
        write_jsonl(path, [
            {"type": "user", "timestamp": "2026-08-02T00:00:00Z", "cwd": str(self.project),
             "isMeta": False, "message": {"content": "torn prompt"}},
            {"type": "assistant", "timestamp": "2026-08-02T00:00:01Z", "cwd": str(self.project),
             "message": {"content": [{"type": "text", "text": "safe prefix"}]}},
        ])
        with path.open("a", encoding="utf-8") as fh:
            fh.write('{"type":"assistant","message":{"content":[{"type":"text","text":"incomplete')

        result = self.run_cli("show", str(path), "--no-color")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("torn prompt", result.stdout)
        self.assertIn("safe prefix", result.stdout)
        self.assertNotIn("incomplete", result.stdout)

    def test_corrupt_terminated_jsonl_row_is_recovered_as_partial_not_dropped(self):
        """An isolated malformed row must not take out the whole session (regression:
        this used to raise ValueError and drop `claude-corrupt` entirely with exit 2).
        The good rows around the bad line are still recovered and shown; the loss is
        reported honestly via `parse_error_count` and on stderr, but list still succeeds.
        """
        path = self.home / ".claude" / "projects" / claude_slug(self.project) / "claude-corrupt.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({"type": "user", "timestamp": "2026-08-03T00:00:00Z", "cwd": str(self.project),
                        "isMeta": False, "message": {"content": "valid prefix"}}) + "\n"
            + "{not valid json}\n"
            + json.dumps({"type": "assistant", "timestamp": "2026-08-03T00:00:01Z", "cwd": str(self.project),
                          "message": {"content": [{"type": "text", "text": "unreachable"}]}}) + "\n",
            encoding="utf-8",
        )

        result = self.run_cli("list", "--all-projects", "--harness", "claude", "--limit", "20", "--json")

        self.assertEqual(result.returncode, 0, result.stderr)
        entries = {entry["session_id"]: entry for entry in json.loads(result.stdout)}
        self.assertIn("claude-target", entries)
        self.assertIn("claude-corrupt", entries)
        self.assertEqual(entries["claude-corrupt"]["parse_error_count"], 1)
        self.assertIn("partial session", result.stderr)
        self.assertIn("claude-corrupt.jsonl", result.stderr)

    def test_human_output_removes_terminal_control_bytes(self):
        path = self.home / ".claude" / "projects" / claude_slug(self.project) / "claude-terminal.jsonl"
        write_jsonl(path, [
            {"type": "user", "timestamp": "2026-08-04T00:00:00Z", "cwd": str(self.project),
             "isMeta": False, "message": {"content": "terminal \x1b[31muser\x1b[0m\x7f"}},
            {"type": "assistant", "timestamp": "2026-08-04T00:00:01Z", "cwd": str(self.project),
             "message": {"content": [{"type": "text", "text": "terminal \x1b[32massistant\x1b[0m\x9b"}]}},
        ])

        result = self.run_cli("show", str(path), "--no-color")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotRegex(result.stdout, r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
        self.assertIn("terminal [31muser[0m", result.stdout)
        self.assertIn("terminal [32massistant[0m", result.stdout)


@unittest.skipUnless(shutil.which("zstd"), "zstd CLI needed to make fixtures")
class CompressedLogTests(unittest.TestCase):
    """X.jsonl.zst (session-log-zstd) must read exactly like X.jsonl in every command, with no ledger duplicates."""

    _write_representative_sessions = ConvoCliOracleTests._write_representative_sessions
    run_cli = ConvoCliOracleTests.run_cli

    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name)
        self.home = self.root / "home"
        self.project = self.root / "workspace" / "target"
        self.other_project = self.root / "workspace" / "other"
        self.project.mkdir(parents=True)
        self.other_project.mkdir(parents=True)
        self.paths = self._write_representative_sessions()
        self.logs = [p for p in self.paths.values() if p.suffix == ".jsonl"]
        self.env_data = self.root / "ledger"

    def tearDown(self):
        self.tempdir.cleanup()

    def cli(self, *args):
        env_before = os.environ.get("CONVO_DATA_DIR")
        os.environ["CONVO_DATA_DIR"] = str(self.env_data)
        try:
            result = self.run_cli(*args)
        finally:
            if env_before is None:
                os.environ.pop("CONVO_DATA_DIR", None)
            else:
                os.environ["CONVO_DATA_DIR"] = env_before
        return result

    def compress(self, path: Path, suffix: str = ".zst") -> Path:
        stat = path.stat()
        zst = Path(str(path) + suffix)
        subprocess.run(["zstd", "-q", "-o", str(zst), str(path)], check=True)
        os.utime(zst, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        path.unlink()
        return zst

    def search_without_row_ids(self, query: str) -> list:
        """Search hits minus the ledger's internal row ids, which a re-read legitimately renumbers."""
        hits = json.loads(self.cli("search", query, "--json").stdout)["results"]
        strip = lambda item: {k: v for k, v in item.items() if k not in ("id", "message_id")}
        return [{**strip(h), "context": [strip(c) for c in h["context"]]} for h in hits]

    @staticmethod
    def normalized(text: str) -> str:
        return text.replace(".jsonl.zst", ".jsonl")

    def snapshot(self) -> dict:
        out = {}
        out["list"] = self.cli("list", "--all-projects", "--harness", "all", "--limit", "20", "--json")
        out["grep"] = self.cli("grep", "needle", "--all-projects", "--harness", "all", "--json")
        out["grep-human"] = self.cli("grep", "claude", "--all-projects")
        for name in ("claude-target", "rollout-codex-target", "qwen-target", "claude-remote"):
            out["show " + name] = self.cli("show", name, "--json")
            out["show-full " + name] = self.cli("show", name, "--mode", "full", "--no-color")
        out["show default"] = self.cli("show", "--no-color")
        return {k: (v.returncode, self.normalized(v.stdout)) for k, v in out.items()}

    def test_every_reader_gives_the_same_output_for_compressed_logs(self):
        before = self.snapshot()
        self.assertTrue(all(code == 0 for code, _ in before.values()), before)
        for log in self.logs:
            self.compress(log)
        after = self.snapshot()
        self.assertEqual(after, before)

    def test_show_accepts_the_zst_path_directly(self):
        zst = self.compress(self.paths["claude"])
        result = self.cli("show", str(zst), "--no-color")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("needle-claude user", result.stdout)
        self.assertIn("second claude reply", result.stdout)

    def test_sync_recognizes_a_compressed_source_instead_of_duplicating_it(self):
        self.assertEqual(self.cli("sync").returncode, 0)
        before = self.search_without_row_ids("needle-claude")
        status = json.loads(self.cli("status", "--json").stdout)
        for log in self.logs:
            self.compress(log)
        stale = self.cli("status", "--json")
        self.assertFalse(json.loads(stale.stdout)["stale"], stale.stdout)  # same logical path: not "unindexed"
        synced = self.cli("sync")
        self.assertEqual(synced.returncode, 0, synced.stderr)
        self.assertEqual(self.search_without_row_ids("needle-claude"), before)
        after = json.loads(self.cli("status", "--json").stdout)
        self.assertEqual(after["messages"], status["messages"])
        self.assertEqual(after["sources"], status["sources"])  # nothing "missing", nothing new
        again = self.cli("sync", "--json")
        self.assertEqual(json.loads(again.stdout)["imported"], 0)  # a compressed source is cached like any other

    def test_a_plain_log_wins_over_a_stale_zst_twin(self):
        log = self.paths["claude"]
        subprocess.run(["zstd", "-q", "-o", str(log) + ".zst", str(log)], check=True)
        with log.open("a") as handle:
            handle.write(json.dumps({"type": "user", "timestamp": "2026-08-01T00:00:09Z", "cwd": str(self.project),
                                     "isMeta": False, "message": {"content": "resumed after restore"}}) + "\n")
        listing = json.loads(self.cli("list", "--all-projects", "--harness", "claude", "--json").stdout)
        mine = [e for e in listing if e["session_id"] == "claude-target"]
        self.assertEqual(len(mine), 1)
        self.assertTrue(mine[0]["path"].endswith("claude-target.jsonl"))
        self.assertIn("resumed after restore", self.cli("show", "claude-target", "--no-color").stdout)

    def test_an_empty_plain_log_does_not_hide_its_compressed_twin(self):
        for suffix in (".zst", ".zstd"):
            with self.subTest(suffix):
                log = self.paths["claude"]
                content = log.read_bytes()
                self.assertEqual(self.cli("sync").returncode, 0)
                before = self.search_without_row_ids("needle-claude")
                self.assertTrue(before)
                twin = Path(str(log) + suffix)
                subprocess.run(["zstd", "-q", "-o", str(twin), str(log)], check=True)
                log.write_bytes(b"")
                synced = self.cli("sync")
                self.assertEqual(synced.returncode, 0, synced.stderr)
                self.assertEqual(self.search_without_row_ids("needle-claude"), before)
                twin.unlink()
                log.write_bytes(content)

    def test_sync_recognizes_a_zstd_source_instead_of_duplicating_it(self):
        # X.jsonl.zstd is matched to X.jsonl like X.jsonl.zst: compressing a synced
        # session that way neither loses it nor imports its messages a second time.
        self.assertEqual(self.cli("sync").returncode, 0)
        before = self.search_without_row_ids("needle-claude")
        status = json.loads(self.cli("status", "--json").stdout)
        packed = self.compress(self.paths["claude"], ".zstd")
        self.assertEqual(self.cli("sync").returncode, 0)
        self.assertEqual(self.search_without_row_ids("needle-claude"), before)
        after = json.loads(self.cli("status", "--json").stdout)
        self.assertEqual(after["messages"], status["messages"])
        self.assertEqual(after["sources"], status["sources"])  # nothing "missing", nothing new
        shown = self.cli("show", str(packed), "--no-color")
        self.assertEqual(shown.returncode, 0, shown.stderr)
        self.assertIn("second claude reply", shown.stdout)
        listing = json.loads(self.cli("list", "--all-projects", "--harness", "claude", "--json").stdout)
        self.assertEqual([e["session_id"] for e in listing].count("claude-target"), 1)

    def test_a_plain_dsh_log_wins_over_its_zstd_twin(self):
        # dsh's glob picks up both session.jsonl and session.jsonl.zstd; together they
        # are one session, so sync must not import its messages twice.
        rows = [
            {"type": "session", "id": "session-00000000-0000-4000-8000-0000000000aa",
             "cwd": str(self.project), "createdAt": 1754000000000, "time": 1754000000000},
            {"type": "user/message", "time": 1754000001000,
             "data": {"role": "user", "source": {"kind": "user"},
                      "content": [{"type": "text", "text": "dsh-needle prompt"}]}},
        ]
        log = (self.home / ".dsh" / "sessions" / "--proj--"
               / "session-00000000-0000-4000-8000-0000000000aa" / "session.jsonl")
        write_jsonl(log, rows)
        self.assertEqual(self.cli("sync").returncode, 0)
        status = json.loads(self.cli("status", "--json").stdout)
        subprocess.run(["zstd", "-q", "-o", str(log) + ".zstd", str(log)], check=True)
        self.assertEqual(self.cli("sync").returncode, 0)
        after = json.loads(self.cli("status", "--json").stdout)
        self.assertEqual(after["messages"], status["messages"])
        self.assertEqual(after["sources"], status["sources"])
        hits = json.loads(self.cli("search", "dsh-needle", "--json").stdout)["results"]
        self.assertEqual(len(hits), 1)
        listing = json.loads(self.cli("list", "--all-projects", "--harness", "dsh", "--json").stdout)
        self.assertEqual(len(listing), 1)
        self.assertTrue(listing[0]["path"].endswith("session.jsonl"))

    def test_zstd_cli_fallback_reads_the_same_bytes_as_the_stdlib_decoder(self):
        loader = importlib.machinery.SourceFileLoader("convo_zst_fallback", str(TOOL))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        module = importlib.util.module_from_spec(spec)
        loader.exec_module(module)
        zst = self.compress(self.paths["codex"])
        with module._open_text(zst) as handle:
            expected = handle.read()
        with mock.patch.dict(sys.modules, {"compression": None}):  # `from compression import zstd` -> ImportError
            with module._open_text(zst) as handle:
                self.assertEqual(handle.read(), expected)
        self.assertIn("needle-codex user", expected)

    def test_a_corrupt_zst_is_reported_not_skipped_silently(self):
        zst = self.compress(self.paths["claude"])
        data = zst.read_bytes()
        zst.write_bytes(data[:len(data) // 2])
        result = self.cli("show", str(zst), "--no-color")
        self.assertNotEqual(result.returncode, 0)

    # --- the Python < 3.14 path: `zstd -dc` behind a pipe -------------------------------------------

    def cli_without_stdlib_zstd(self, *args, path: Optional[str] = None):
        """Run the CLI as Python < 3.14 would: `from compression import zstd` fails, so the zstd CLI decodes."""
        shadow = self.root / "shadow"
        (shadow / "compression").mkdir(parents=True, exist_ok=True)
        (shadow / "compression" / "__init__.py").write_text("raise ImportError('no stdlib zstd (test shadow)')\n")
        saved = {k: os.environ.get(k) for k in ("PYTHONPATH", "PATH", "CONVO_DATA_DIR")}
        os.environ["PYTHONPATH"] = str(shadow)
        os.environ["CONVO_DATA_DIR"] = str(self.env_data)
        if path is not None:
            os.environ["PATH"] = path
        try:
            return self.run_cli(*args)
        finally:
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

    def write_multiframe_zst(self, name: str, frames: int = 4, rows_per_frame: int = 250) -> tuple[Path, list[int]]:
        """A claude log of several zstd frames (each a few hundred KB decoded); returns (path, frame end offsets)."""
        rows = []
        for i in range(frames * rows_per_frame):
            kind = "user" if i % 2 == 0 else "assistant"
            text = f"multiblock-{i:05d} " + ("lorem ipsum dolor sit amet " * 8)
            message = {"content": text} if kind == "user" else {"content": [{"type": "text", "text": text}]}
            rows.append({"type": kind, "timestamp": f"2026-08-02T00:{i // 60 % 60:02d}:{i % 60:02d}Z",
                         "cwd": str(self.project), "isMeta": False, "message": message})
        directory = self.home / ".claude" / "projects" / claude_slug(self.project)
        out = directory / f"{name}.jsonl.zst"
        blob, ends = b"", []
        for f in range(frames):
            chunk = "".join(json.dumps(r) + "\n" for r in rows[f * rows_per_frame:(f + 1) * rows_per_frame]).encode()
            proc = subprocess.run(["zstd", "-q", "-c"], input=chunk, capture_output=True, check=True)
            blob += proc.stdout
            ends.append(len(blob))
        out.write_bytes(blob)
        return out, ends

    def test_truncated_multiblock_zst_never_replaces_the_indexed_session(self):
        zst, ends = self.write_multiframe_zst("multiblock")
        first = self.cli_without_stdlib_zstd("sync", "--json")
        self.assertEqual(first.returncode, 0, first.stderr)
        before = json.loads(self.cli("status", "--json").stdout)
        self.assertGreaterEqual(before["messages"], 1000)
        data = zst.read_bytes()
        zst.write_bytes(data[:ends[-1] - 25])  # the last frame is cut off; frames 1-3 still decode cleanly
        second = self.cli_without_stdlib_zstd("sync", "--json")
        self.assertEqual(second.returncode, 2, second.stderr)  # sync reports unreadable sources loudly
        result = json.loads(second.stdout)
        self.assertEqual((result["failed"], result["imported"]), (1, 0), second.stdout)
        after = json.loads(self.cli("status", "--json").stdout)
        self.assertEqual(after["messages"], before["messages"])  # old code: shortened to the first three frames
        hits = json.loads(self.cli("search", "multiblock-00999", "--json").stdout)["results"]
        self.assertTrue(hits, "the message from the lost frame must still be indexed")

    def test_cli_fallback_raises_when_zstd_fails_after_the_good_blocks(self):
        zst, ends = self.write_multiframe_zst("multiblock-read")
        zst.write_bytes(zst.read_bytes()[:ends[-1] - 25])
        loader = importlib.machinery.SourceFileLoader("convo_zst_trunc", str(TOOL))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        module = importlib.util.module_from_spec(spec)
        loader.exec_module(module)
        with mock.patch.dict(sys.modules, {"compression": None}):
            with self.assertRaises(OSError) as caught:
                with module._open_text(zst) as handle:
                    handle.read()
        self.assertIn("zstd could not decompress", str(caught.exception))

    def test_stopping_a_read_early_is_not_a_zstd_failure(self):
        zst, _ = self.write_multiframe_zst("multiblock-early")
        loader = importlib.machinery.SourceFileLoader("convo_zst_early", str(TOOL))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        module = importlib.util.module_from_spec(spec)
        loader.exec_module(module)
        with mock.patch.dict(sys.modules, {"compression": None}):
            with module._open_text(zst) as handle:
                self.assertIn("multiblock-00000", handle.readline())  # closing now SIGPIPEs zstd; no error

    def test_unterminated_final_row_in_a_zst_is_partial_not_pending(self):
        log = self.paths["claude"]
        with log.open("a") as handle:
            handle.write('{"type": "user", "message": {"content": "cut off mid-wri')
        self.compress(log)
        result = self.cli("sync", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        counts = json.loads(result.stdout)
        self.assertEqual((counts["partial"], counts["pending"]), (1, 0), result.stdout)

    def test_missing_zstd_is_one_clear_message_not_a_corrupt_session_error(self):
        self.compress(self.paths["claude"])
        bin_dir = self.root / "bin-without-zstd"
        bin_dir.mkdir()
        (bin_dir / "python3").symlink_to(sys.executable)
        listing = self.cli_without_stdlib_zstd("list", "--all-projects", "--harness", "claude", path=str(bin_dir))
        self.assertEqual(listing.returncode, 0, listing.stderr)
        self.assertEqual(listing.stderr.count("install zstd"), 1, listing.stderr)
        self.assertNotIn("corrupt/unreadable", listing.stderr)
        synced = self.cli_without_stdlib_zstd("sync", "--json", path=str(bin_dir))
        self.assertEqual(synced.returncode, 2, synced.stderr)  # unreadable source: loud, but with a clear reason
        self.assertEqual(synced.stderr.count("install zstd"), 1, synced.stderr)
        self.assertNotIn("corrupt/unreadable", synced.stderr)
        self.assertEqual(json.loads(synced.stdout)["marked_missing"], 0)


class CompressedFinalRowTests(unittest.TestCase):
    """A compressed log is a frozen copy: its last row counts if it parses and is malformed if not.

    A plain log may still be written, so there the same unterminated row stays pending.
    """

    _write_representative_sessions = ConvoCliOracleTests._write_representative_sessions
    run_cli = ConvoCliOracleTests.run_cli
    cli = CompressedLogTests.cli
    compress = CompressedLogTests.compress
    cli_without_stdlib_zstd = CompressedLogTests.cli_without_stdlib_zstd

    LAST_ROW = {"type": "user", "timestamp": "2026-08-01T00:00:09Z", "isMeta": False,
                "message": {"content": "final-row-needle prompt"}}

    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name)
        self.home = self.root / "home"
        self.project = self.root / "workspace" / "target"
        self.other_project = self.root / "workspace" / "other"
        self.project.mkdir(parents=True)
        self.other_project.mkdir(parents=True)
        self.paths = self._write_representative_sessions()
        self.env_data = self.root / "ledger"
        self.addCleanup(self.tempdir.cleanup)

    @staticmethod
    def load_module(name: str):
        loader = importlib.machinery.SourceFileLoader(name, str(TOOL))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        module = importlib.util.module_from_spec(spec)
        loader.exec_module(module)
        return module

    def append_unterminated(self, log: Path, text: str) -> None:
        with log.open("a", encoding="utf-8") as handle:
            handle.write(text)

    def sync_counts(self) -> dict:
        result = self.cli("sync", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def search_hits(self, query: str) -> list:
        return json.loads(self.cli("search", query, "--json").stdout)["results"]

    def test_valid_unterminated_final_row_in_a_zst_is_indexed(self):
        log = self.paths["claude"]
        self.append_unterminated(log, json.dumps(self.LAST_ROW))
        self.compress(log)
        counts = self.sync_counts()
        self.assertEqual((counts["partial"], counts["pending"]), (0, 0), counts)
        self.assertTrue(self.search_hits("final-row-needle"), "the complete final row must be indexed")

    def test_the_same_unterminated_row_in_a_live_plain_log_stays_pending(self):
        self.append_unterminated(self.paths["claude"], json.dumps(self.LAST_ROW))
        counts = self.sync_counts()
        self.assertEqual((counts["partial"], counts["pending"]), (0, 1), counts)
        self.assertFalse(self.search_hits("final-row-needle"), "a row the writer may still be extending is not indexed")

    def test_broken_unterminated_final_row_in_a_zst_is_malformed_not_pending(self):
        log = self.paths["claude"]
        self.append_unterminated(log, json.dumps(self.LAST_ROW)[:-12])
        self.compress(log)
        counts = self.sync_counts()
        self.assertEqual((counts["partial"], counts["pending"]), (1, 0), counts)
        self.assertTrue(self.search_hits("needle-claude"), "the rows before the broken one stay indexed")

    @staticmethod
    def packed_copy(plain: Path, suffix: str) -> Path:
        packed = Path(str(plain) + suffix)
        subprocess.run(["zstd", "-q", "-o", str(packed), str(plain)], check=True)
        return packed

    def test_direct_reader_keeps_a_valid_final_row_and_reports_a_broken_one_for_zst_only(self):
        convo = self.load_module("convo_final_row_direct")
        for label, tail, valid in (("valid", json.dumps(self.LAST_ROW), True),
                                   ("broken", json.dumps(self.LAST_ROW)[:-12], False)):
            plain = self.root / f"direct-{label}.jsonl"
            plain.write_text(json.dumps({"type": "user", "n": 1}) + "\n" + tail, encoding="utf-8")
            for path, may_grow in ((plain, True), (self.packed_copy(plain, ".zst"), False)):
                errors: list = []
                rows = list(convo._read_jsonl(path, parse_errors=errors))
                with self.subTest(label=label, path=path.name):
                    self.assertEqual(len(rows), 2 if valid else 1)
                    self.assertEqual(bool(errors), not valid and not may_grow, errors)

    def dsh_rows_text(self) -> str:
        rows = [
            {"type": "session", "id": "session-00000000-0000-4000-8000-0000000000aa", "cwd": str(self.project),
             "createdAt": 1754000000000, "time": 1754000000000},
            {"type": "user/message", "time": 1754000001000,
             "data": {"role": "user", "source": {"kind": "user"}, "content": [{"type": "text", "text": "dsh-needle prompt"}]}},
        ]
        return "".join(json.dumps(row) + "\n" for row in rows)

    def test_dsh_reader_applies_the_same_final_row_rule(self):
        convo = self.load_module("convo_final_row_dsh")
        final = {"type": "user/message", "time": 1754000002000,
                 "data": {"role": "user", "source": {"kind": "user"}, "content": [{"type": "text", "text": "dsh-last"}]}}
        for label, tail, valid in (("valid", json.dumps(final), True), ("broken", json.dumps(final)[:-9], False)):
            text = self.dsh_rows_text() + tail
            plain = self.root / f"dsh-{label}" / "session.jsonl"
            plain.parent.mkdir()
            plain.write_text(text, encoding="utf-8")
            for path, may_grow in ((plain, True), (self.packed_copy(plain, ".zstd"), False)):
                errors: list = []
                rows = list(convo._dsh_rows(path, errors))
                with self.subTest(label=label, path=path.name):
                    self.assertEqual(len(rows), 3 if valid else 2)
                    self.assertEqual(bool(errors), not valid and not may_grow, errors)

    def dsh_tail_log(self, tail: str) -> Path:
        path = self.home / ".dsh" / "sessions" / "--proj--" / "session-00000000-0000-4000-8000-0000000000bb" / "session.jsonl"
        path.parent.mkdir(parents=True)
        path.write_text(self.dsh_rows_text() + tail, encoding="utf-8")
        return path

    def test_dsh_zst_with_a_broken_tail_is_stored_as_partial(self):
        broken = json.dumps({"type": "user/message", "time": 1754000002000, "data": {"role": "user"}})[:-7]
        packed = self.packed_copy(self.dsh_tail_log(broken), ".zstd")
        packed.with_suffix("").unlink()
        counts = self.sync_counts()
        self.assertEqual((counts["partial"], counts["pending"]), (1, 0), counts)
        self.assertTrue(self.search_hits("dsh-needle"), "the rows before the broken tail stay indexed")

    def test_dsh_zst_with_a_complete_unterminated_tail_is_present_and_indexed(self):
        last = {"type": "user/message", "time": 1754000002000,
                "data": {"role": "user", "source": {"kind": "user"}, "content": [{"type": "text", "text": "dsh-last-row"}]}}
        packed = self.packed_copy(self.dsh_tail_log(json.dumps(last)), ".zstd")
        packed.with_suffix("").unlink()
        counts = self.sync_counts()
        self.assertEqual((counts["partial"], counts["pending"]), (0, 0), counts)
        self.assertTrue(self.search_hits("dsh-last-row"))

    def test_sources_cached_as_present_by_the_old_whole_document_parser_are_re_read(self):
        broken = json.dumps({"type": "user/message", "time": 1754000002000, "data": {"role": "user"}})[:-7]
        packed = self.packed_copy(self.dsh_tail_log(broken), ".zstd")
        packed.with_suffix("").unlink()
        self.assertEqual(self.sync_counts()["partial"], 1)
        with sqlite3.connect(self.env_data / "ledger.sqlite3") as db:  # what an older convo left behind
            db.execute("UPDATE source_files SET parser_version = 'whole-document-v1', source_status = 'present', "
                       "parser_error = NULL WHERE harness = 'dsh'")
        self.assertEqual(self.sync_counts()["partial"], 1)

    def test_dsh_zst_with_an_unstartable_decoder_is_a_clear_error_for_show(self):
        packed = self.packed_copy(self.dsh_tail_log(""), ".zstd")
        packed.with_suffix("").unlink()
        bin_dir = self.root / "bin-broken-zstd"
        bin_dir.mkdir()
        (bin_dir / "python3").symlink_to(sys.executable)
        (bin_dir / "zstd").write_text("#!/nonexistent/interpreter\n")
        (bin_dir / "zstd").chmod(0o755)
        for target in (str(packed), "session-00000000-0000-4000-8000-0000000000bb"):
            with self.subTest(target=target):
                result = self.cli_without_stdlib_zstd("show", target, "--no-color", "--harness", "dsh",
                                                      "--all-projects", path=str(bin_dir))
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertNotIn("Traceback", result.stderr)
                self.assertIn("install zstd", result.stderr)

    def write_dsh_zstd(self) -> Path:
        path = self.home / ".dsh" / "sessions" / "--proj--" / "session-00000000-0000-4000-8000-0000000000aa" / "session.jsonl"
        path.parent.mkdir(parents=True)
        path.write_text(self.dsh_rows_text(), encoding="utf-8")
        packed = Path(str(path) + ".zstd")
        subprocess.run(["zstd", "-q", "-o", str(packed), str(path)], check=True)
        path.unlink()
        return packed

    def no_zstd_path(self) -> str:
        bin_dir = self.root / "bin-without-zstd"
        bin_dir.mkdir(exist_ok=True)
        if not (bin_dir / "python3").exists():
            (bin_dir / "python3").symlink_to(sys.executable)
        return str(bin_dir)

    def test_dsh_wildcard_paths_give_the_missing_decoder_message(self):
        self.write_dsh_zstd()
        listing = self.cli_without_stdlib_zstd("list", "--all-projects", "--harness", "dsh", path=self.no_zstd_path())
        self.assertEqual(listing.returncode, 0, listing.stderr)
        self.assertEqual(listing.stderr.count("install zstd"), 1, listing.stderr)
        self.assertNotIn("corrupt/unreadable", listing.stderr)
        grep = self.cli_without_stdlib_zstd("grep", "dsh-needle", "--all-projects", "--harness", "dsh", path=self.no_zstd_path())
        self.assertNotIn("corrupt/unreadable", grep.stderr)
        self.assertNotIn("Traceback", grep.stderr)
        synced = self.cli_without_stdlib_zstd("sync", "--json", path=self.no_zstd_path())
        self.assertEqual(synced.stderr.count("install zstd"), 1, synced.stderr)
        self.assertNotIn("corrupt/unreadable", synced.stderr)
        self.assertEqual(json.loads(synced.stdout)["marked_missing"], 0)

    def assert_clean_failure(self, result, expected: str = "install zstd"):
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn(expected, result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_show_by_known_root_path_without_a_decoder_is_a_clear_error(self):
        zst = self.compress(self.paths["claude"])
        result = self.cli_without_stdlib_zstd("show", str(zst), "--no-color", path=self.no_zstd_path())
        self.assert_clean_failure(result)

    def test_show_by_id_without_a_decoder_is_a_clear_error(self):
        self.compress(self.paths["claude"])
        result = self.cli_without_stdlib_zstd("show", "claude-target", "--no-color", path=self.no_zstd_path())
        self.assert_clean_failure(result)

    def test_show_by_id_when_the_decoder_cannot_start_is_a_clear_error(self):
        self.compress(self.paths["claude"])
        bin_dir = self.root / "bin-broken-zstd"
        bin_dir.mkdir()
        (bin_dir / "python3").symlink_to(sys.executable)
        (bin_dir / "zstd").write_text("#!/nonexistent/interpreter\n")
        (bin_dir / "zstd").chmod(0o755)
        result = self.cli_without_stdlib_zstd("show", "claude-target", "--no-color", path=str(bin_dir))
        self.assert_clean_failure(result, expected="convo:")


if __name__ == "__main__":
    unittest.main()
