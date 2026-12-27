"""convo must find an old conversation and give each word to the one who wrote it.  Invented sessions only."""

import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path


TOOL = Path(__file__).parents[1] / "tools" / "convo" / "convo"


def claude_user(text, second, **extra):
    return {"type": "user", "timestamp": f"2026-08-01T00:00:{second:02d}Z", "message": {"content": text}, **extra}


def claude_agent(text, second, **extra):
    return {"type": "assistant", "timestamp": f"2026-08-01T00:00:{second:02d}Z",
            "message": {"content": [{"type": "text", "text": text}]}, **extra}


def codex_message(role, text, second):
    return {"type": "response_item", "timestamp": f"2026-08-01T00:00:{second:02d}Z", "payload": {
        "type": "message", "role": role, "content": [{"type": "input_text", "text": text}]}}


class MissedWordsTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        while "_" in Path(directory.name).name:      # only the first two tests are about such a folder
            directory = tempfile.TemporaryDirectory()
            self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.home = self.root / "home"
        self.project = self.root / "work" / "garden"
        self.project.mkdir(parents=True)

    def write(self, path, rows):
        path = self.home / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
        return path

    def write_claude(self, name, rows, project=None):
        project = project or self.project
        slug = re.sub(r"[^A-Za-z0-9]", "-", str(project))        # how Claude Code names the folder
        return self.write(f".claude/projects/{slug}/{name}.jsonl", [{"cwd": str(project), **row} for row in rows])

    def write_codex(self, name, rows):
        return self.write(f".codex/sessions/2026/08/01/rollout-{name}.jsonl",
                          [{"type": "session_meta", "payload": {"cwd": str(self.project)}}, *rows])

    def run_cli(self, *args, cwd=None):
        env = {**os.environ, "HOME": str(self.home), "PYTHONNOUSERSITE": "1",
               "CONVO_DATA_DIR": str(self.root / "ledger")}
        for name in ("CLAUDE_CONFIG_DIR", "CONVO_PI_ROOTS", "PI_CODING_AGENT_DIR", "DSH_HOME"):
            env.pop(name, None)
        return subprocess.run([str(TOOL), *args], cwd=str(cwd or self.project), env=env, text=True,
                              capture_output=True, check=False)

    def listed(self, *args, cwd=None):
        result = self.run_cli("list", "--json", *args, cwd=cwd)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def shown(self, *args):
        result = self.run_cli("show", *args, "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        return [(pair["user"], pair["assistant_final"]) for pair in json.loads(result.stdout)["exchanges"]]

    # A folder name with a dot, an underscore or a space.

    def test_sessions_of_a_folder_with_a_dot_or_underscore_are_found(self):
        project = self.root / "work" / "seed_shop.example"
        project.mkdir(parents=True)
        self.write_claude("dotted", [claude_user("where are the tomato seeds", 1)], project)
        slug = re.sub(r"[^A-Za-z0-9]", "-", str(project))
        self.write(f".qwen/projects/{slug}/chats/dotted-qwen.jsonl", [{
            "type": "user", "provenance": "real_user", "timestamp": "2026-08-01T00:00:01Z", "cwd": str(project),
            "message": {"parts": [{"text": "where are the tomato pots"}]}}])
        for scope in ((), ("--project", str(project)), ("--project", "seed_shop.example")):
            with self.subTest(scope=scope):
                self.assertEqual({item["session_id"] for item in self.listed(*scope, cwd=project)},
                                 {"dotted", "dotted-qwen"})
                self.assertEqual(self.run_cli("grep", "tomato", "--from-user", *scope, cwd=project).returncode, 0)

    def test_a_folder_whose_name_only_encodes_alike_stays_out(self):
        dotted, dashed = self.root / "work" / "seed.shop", self.root / "work" / "seed-shop"
        for project in (dotted, dashed):
            project.mkdir(parents=True)
        self.write_claude("of-dotted", [claude_user("tomato", 1)], dotted)
        self.write_claude("of-dashed", [claude_user("tomato", 1)], dashed)
        self.assertEqual([item["session_id"] for item in self.listed(cwd=dotted)], ["of-dotted"])
        self.assertEqual([item["session_id"] for item in self.listed(cwd=dashed)], ["of-dashed"])

    # An id or path that convo itself printed.

    def test_the_id_that_list_prints_for_gemini_opens_the_session(self):
        session_id = "1a2b3c4d-0000-4000-8000-000000000001"
        path = self.home / ".gemini/tmp/abc/chats/session-2026-08-01T00-00-1a2b3c4d.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"sessionId": session_id, "messages": [
            {"type": "user", "timestamp": "2026-08-01T00:00:01Z", "content": "when do I sow beans"},
            {"type": "gemini", "timestamp": "2026-08-01T00:00:02Z", "content": "In May."}]}), encoding="utf-8")
        printed = self.listed("--harness", "gemini", "--all-projects")[0]["session_id"]
        self.assertEqual(printed, session_id)
        self.assertEqual(self.shown(printed), [("when do I sow beans", "In May.")])
        # Another session with the same first eight characters is not the one that was asked for.
        self.assertNotEqual(self.run_cli("show", "1a2b3c4d-0000-4000-8000-000000000002").returncode, 0)

    def test_the_id_and_path_that_list_prints_for_a_subagent_open_it(self):
        self.write_claude("parent-one", [claude_user("ask a helper", 1)])
        self.write_claude("parent-one/subagents/agent-a1", [
            claude_user("count the beds", 2, isSidechain=True), claude_agent("Six beds.", 3, isSidechain=True)])
        item = self.listed("--harness", "claude-agent")[0]
        for target in ((item["session_id"], "--harness", "claude-agent"), (item["path"],)):
            with self.subTest(target=target):
                self.assertEqual(self.shown(*target), [("count the beds", "Six beds.")])

    # Text that a client wrote.

    def test_text_that_only_a_client_writes_is_not_shown_as_the_persons(self):
        self.write_codex("client-text", [
            codex_message("user", "<environment_context>\n  <cwd>/work</cwd>\n</environment_context>", 1),
            codex_message("user", "plant the leeks", 2), codex_message("assistant", "Planted.", 3),
            codex_message("user", "<turn_aborted>\nThe user interrupted the previous turn.\n</turn_aborted>", 4)])
        self.write_claude("client-text-claude", [
            claude_user("water the leeks", 1), claude_agent("Watered.", 2),
            claude_user("<task-notification>\n<status>completed</status>\n</task-notification>", 3),
            claude_user("<bash-stdout>swept</bash-stdout><bash-stderr></bash-stderr>", 4),
            claude_user([{"type": "text", "text": "[Request interrupted by user for tool use]"}], 5)])
        self.assertEqual(self.shown("client-text", "--harness", "codex"), [("plant the leeks", "Planted.")])
        self.assertEqual(self.shown("client-text-claude"), [("water the leeks", "Watered.")])
        self.assertEqual({(item["first_user"], item["user_msgs"]) for item in self.listed()},
                         {("plant the leeks", 1), ("water the leeks", 1)})
        self.assertEqual(self.run_cli("sync").returncode, 0)
        found = json.loads(self.run_cli("search", "completed", "--json").stdout)["results"]
        self.assertEqual(found, [])

    def test_words_around_a_clients_block_stay_the_persons(self):
        for number, text in enumerate(("what does <turn_aborted> mean?",
                                       "<task-notification>x</task-notification>\nwhy do i see this",
                                       "why <bash-stdout>swept</bash-stdout>")):
            with self.subTest(text=text):
                self.write_claude(f"quoted-{number}", [claude_user(text, 1), claude_agent("Because.", 2)])
                self.assertEqual(self.shown(f"quoted-{number}"), [(text, "Because.")])

    # A session that opens with a command.

    def test_a_session_whose_only_words_are_a_typed_command_is_listed(self):
        old = self.write_claude("older", [claude_user("old question", 1), claude_agent("Old answer.", 2)])
        os.utime(old, (1_750_000_000, 1_750_000_000))
        command = ("<command-message>review</command-message>\n<command-name>/review</command-name>\n"
                   "<command-args>the shed plan</command-args>")
        self.write_claude("newer", [claude_user(command, 3), claude_agent("The roof is too flat.", 4)])
        self.assertEqual([(item["session_id"], item["first_user"], item["user_msgs"]) for item in self.listed()],
                         [("newer", "/review the shed plan", 1), ("older", "old question", 1)])
        self.assertEqual(self.shown(), [("/review the shed plan", "The roof is too flat.")])

    def test_a_message_sent_while_the_agent_worked_is_counted_in_the_list(self):
        self.write_claude("queued", [{"type": "attachment", "timestamp": "2026-08-01T00:00:01Z", "attachment": {
            "type": "queued_command", "commandMode": "prompt", "prompt": "also paint the gate"}}])
        self.assertEqual([(item["first_user"], item["user_msgs"]) for item in self.listed()],
                         [("also paint the gate", 1)])

    # The time of an answer.

    def test_the_time_of_an_answer_is_when_it_was_written(self):
        tool = {"type": "tool_use", "name": "dig", "input": {}}
        self.write_claude("slow", [claude_user("dig", 1),
            {"type": "assistant", "timestamp": "2026-08-01T00:00:02Z", "message": {"content": [tool]}},
            {"type": "assistant", "timestamp": "2026-08-03T09:00:00Z", "message": {"content": [{"type": "text", "text": "Dug."}]}}])
        hit = json.loads(self.run_cli("grep", "Dug", "--json").stdout)[0]
        self.assertEqual(hit["ts"], "2026-08-03T09:00:00Z")
        self.write_codex("slow-codex", [codex_message("user", "rake", 1),
            {"type": "response_item", "timestamp": "2026-08-01T00:00:02Z",
             "payload": {"type": "function_call", "name": "rake", "arguments": "{}", "call_id": "c1"}},
            codex_message("assistant", "Raked.", 40)])
        hit = json.loads(self.run_cli("grep", "Raked", "--json").stdout)[0]
        self.assertEqual(hit["ts"], "2026-08-01T00:00:40Z")


if __name__ == "__main__":
    unittest.main()
