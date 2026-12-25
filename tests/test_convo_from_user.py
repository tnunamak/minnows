"""`--from-user`: who sent a "user" message.  Every message here is invented."""
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "tools/convo/convo"
LOADER = importlib.machinery.SourceFileLoader("_from_user_convo", str(SCRIPT))
convo = importlib.util.module_from_spec(importlib.util.spec_from_loader(LOADER.name, LOADER))
sys.modules[LOADER.name] = convo
LOADER.exec_module(convo)
sender = convo.sender_lib

NOTE = '[T3 Code: the agent in T3 thread "abc" sent this message, not the user.]'
SCHEDULED = '[T3 Code: scheduled task "tidy" sent this message, not the user.]'
MARKS = "2026-05-01T00:00:00Z"
BEFORE, AFTER = "2026-04-01T00:00:00Z", "2026-06-01T00:00:00Z"


def app(text, ts=AFTER, **kwargs):
    return sender.classify(text, sender.CH_APP, ts, MARKS, **kwargs)


def typed(text, **kwargs):
    return sender.classify(text, sender.CH_TERMINAL, AFTER, MARKS, **kwargs)


class VerdictTests(unittest.TestCase):
    def test_app_message_is_a_person_only_when_the_app_was_marking_agents(self):
        self.assertEqual(app("paint the shed green").sender, "person")
        old = app("paint the shed green", BEFORE)
        self.assertEqual((old.sender, old.reason), ("unsure", sender.REASON_BEFORE_MARKS))
        self.assertEqual(sender.classify("paint it", sender.CH_APP, AFTER, None).sender, "unsure")
        self.assertEqual(sender.classify("paint it", sender.CH_APP, None, MARKS).sender, "unsure")

    def test_openings_that_the_app_writes(self):
        for text, expected in (
            (f"{NOTE}\n\nPaint the shed green.", "agent"),
            (f"{SCHEDULED}\n\nSweep the yard.", "automation"),
            ("Delegated task node:7 reached a terminal state: completed.", "automation"),
            ('Delegated task "Paint the "old" shed" [completed] in child thread thread:delegated-task:7:\nPainted.',
             "automation"),
            ('<hook_prompt hook_run_id="stop:1">Sweep before you stop.</hook_prompt>', "automation"),
            ("<task-notification>\n<task-id>x1</task-id>\n</task-notification>", "automation"),
            ("Pull request #7 (https://example.test/yard/pull/7) was merged into main by bot as 1a2b3c4, "
             "so T3 Code stopped watching it.", "automation"),
            ("<bash-stdout>swept</bash-stdout><bash-stderr></bash-stderr>", "automation"),
            ("Stop hook feedback:\nrun the tests", "automation"),
            ("This session is being continued from a previous conversation that ran out", "automation"),
            ("Act as the review sub-agent for this task. Look at the fence.", "agent"),
        ):
            with self.subTest(text[:30]):
                self.assertEqual(app(text).sender, expected)

    def test_a_persons_words_survive_what_a_program_attached(self):
        for before in (f"{NOTE}\n\nThe fence is done.",):
            both = app(f"{before}\n\nUser message:\nnow the gate")
            self.assertEqual((both.sender, both.reason), ("unsure", sender.REASON_NOTE_INSIDE))
        notice = app("Background task completed.\nexit 0\n\nUser message:\nnow the gate please")
        self.assertEqual((notice.sender, notice.words), ("person", "now the gate please"))
        self.assertEqual([a.kind for a in notice.attached], ["automation"])
        self.assertIn("exit 0", notice.attached[0].text)

        handoff = app("Context handoff (3 messages)\n\nUser message:\nold words\n\nUser message:\nnew words")
        self.assertEqual((handoff.sender, handoff.words), ("person", "new words"))
        self.assertIn("old words", handoff.attached[0].text)

        cited = app('<assistant_citations>\n[{"citation": {"text": "The gate is red.", "comment": "no, blue"}}]\n'
                    "</assistant_citations>\nfix this")
        self.assertEqual((cited.sender, cited.words), ("person", "fix this\n\nno, blue"))
        self.assertEqual(cited.attached[0].text, "The gate is red.")

        image = app("[image]\n[User attached one or more files without additional text. Respond using them.]")
        self.assertEqual((image.sender, image.words), ("person", "[image]"))

        pasted = typed("look at this\n<pasted_content id=\"1\">long log</pasted_content>")
        self.assertEqual((pasted.sender, pasted.words), ("person", "look at this\n[pasted text]"))

    def test_doubt_is_shown_with_its_reason_and_never_hidden(self):
        for verdict, reason in (
            (app("/review the fence"), sender.REASON_COMMAND),
            (app("[yard-bot] gate closed"), sender.REASON_STYLE),
            (typed("[YARD] Fence section 4 merged; HEAD is 1a2b3c4d. Do not paint it."), sender.REASON_STYLE),
            (typed(f"{NOTE}\n\nPaint it."), sender.REASON_STYLE),
            (sender.classify("paint it", sender.CH_SCRIPT, AFTER, MARKS), sender.UNSURE_REASONS["script"]),
            (sender.classify("paint it", None, AFTER, MARKS), sender.UNSURE_REASONS["unknown"]),
            (sender.classify("paint it", sender.CH_ANSWER, AFTER, MARKS), sender.UNSURE_REASONS["answer"]),
        ):
            with self.subTest(reason):
                self.assertEqual((verdict.sender, verdict.reason), ("unsure", reason))
                self.assertTrue(verdict.shown)

    def test_typed_text_in_a_temporary_folder_is_unsure(self):
        for folder, expected in (("/tmp/shop", "unsure"), ("/yard/.tmp/try", "unsure"), ("/yard/tmp", "unsure"),
                                 ("/var/folders/ab/T", "unsure"), ("/yard/tmpl", "person"), ("/yard", "person"),
                                 (None, "person")):
            with self.subTest(folder):
                self.assertEqual(typed("paint the shed", folder=folder).sender, expected)
        self.assertEqual(app("paint the shed", folder="/tmp/shop").sender, "person")    # the app marks agents
        self.assertEqual(typed("Read TASK.md in this directory and do it.").reason, sender.REASON_STYLE)

    def test_a_pasted_notice_with_a_persons_question_is_shown(self):
        for text in ("Background task completed. what does this label mean?",
                     "<task-notification>x</task-notification>\nwhy do i see this",
                     "Stop hook feedback:\nrun the tests\n\nis this from you?"):
            with self.subTest(text):
                self.assertEqual((app(text).sender, app(text).words), ("unsure", text))
        for text in ("Stop hook feedback: fix the fence", "Background task completed.",
                     "<task-notification> is shown in my window",
                     "This session is being continued from a previous conversation. I want to know when."):
            with self.subTest(text):
                self.assertTrue(typed(text).shown, "typed text is never hidden because of its wording")

    def test_long_unclosed_tags_do_not_take_long(self):
        for tag in ("<assistant_citations>", "<pasted_content id=1>", "<t3_context "):
            started = time.monotonic()
            app(tag * 5000)
            app("</assistant_citations></pasted_content></t3_context>" + tag * 5000)
            self.assertLess(time.monotonic() - started, 2, tag)

    def test_ordinary_typing_is_a_person(self):
        for text in ("ok", "can you check whether the gate closes?", "i think the fence is too tall, make it lower",
                     "Please paint the shed.", "no"):
            with self.subTest(text):
                self.assertEqual(typed(text).sender, "person")

    def test_a_quoted_opening_inside_a_message_does_not_change_the_sender(self):
        self.assertEqual(app(f"why did you get this: {NOTE}").sender, "person")
        self.assertEqual(typed("what does <task-notification> mean?").sender, "person")


class ChannelTests(unittest.TestCase):
    def claude(self, **row):
        return sender.ChannelTracker("claude").channel({"type": "user", **row}, "x")

    def test_claude_record_marks(self):
        for row, expected in (
            ({"origin": {"kind": "human"}, "promptSource": "typed"}, "terminal"),
            ({}, "terminal"),
            ({"origin": {"kind": "task-notification"}}, "automation"),
            ({"origin": {"kind": "peer"}}, "agent"),
            ({"isCompactSummary": True}, "automation"),
            ({"entrypoint": "t3-code", "turnAttributionKey": "k"}, "app"),
            ({"entrypoint": "t3-code"}, "unknown"),
            ({"entrypoint": "sdk-py"}, "script"),
            ({"entrypoint": "something-new"}, "unknown"),
            ({"attachment": {"type": "queued_command", "origin": {"kind": "peer"}}}, "agent"),
        ):
            with self.subTest(row):
                self.assertEqual(self.claude(**row), expected)

    def test_claude_app_message_without_a_key_joins_a_keyed_session(self):
        tracker = sender.ChannelTracker("claude")
        queued = {"type": "attachment", "entrypoint": "t3-code", "attachment": {"type": "queued_command"}}
        self.assertEqual(tracker.channel(queued), "unknown")
        self.assertFalse(tracker.settled)
        self.assertEqual(tracker.channel(claude_row("paint the shed", AFTER, **APP)), "app")
        self.assertEqual(tracker.channel(queued), "app")
        self.assertTrue(tracker.settled)

    def test_claude_card_channel_depends_on_the_client_and_on_who_started_the_session(self):
        handoff = "Context handoff (3 messages)\nThread: thread:delegated-task:1\n\nUser message:\nsweep"
        for first, marks, expected in (
            ("paint the shed", {"entrypoint": "cli"}, "card"),
            ("paint the shed", {}, "card"),
            ("paint the shed", APP, "app-card"),
            (f"{NOTE}\n\nPaint the shed.", APP, "agent-card"),
            ("Act as the painting sub-agent for this task. Paint the shed.", APP, "agent-card"),
            (handoff, APP, "agent-card"),
            ("paint the shed", {"entrypoint": "t3-code"}, "agent-card"),
            ("paint the shed", {"entrypoint": "sdk-py"}, "agent-card"),
        ):
            with self.subTest(first[:30], marks=marks):
                tracker = sender.ChannelTracker("claude")
                tracker.channel(claude_row(first, AFTER, **marks))
                self.assertEqual(tracker.channel(card_row({"Colour?": "Red"}, AFTER, **marks)), expected)

    def codex(self, head, *rows):
        tracker = sender.ChannelTracker("codex")
        tracker.channel({"type": "session_meta", "payload": head})
        return [tracker.channel(row, text) for row, text in rows]

    def test_codex_session_head(self):
        for head, expected in (
            ({"originator": "codex_cli_rs", "source": "cli"}, "terminal"),
            ({"originator": "codex_exec", "source": "exec"}, "script"),
            ({"originator": "T3 Code", "source": "vscode"}, "app"),
            ({"originator": "other tool"}, "script"),
            ({"source": {"subagent": {"thread_spawn": {}}}}, "agent"),
            ({"source": {"subagent": "review"}}, "automation"),
            ({"source": {"subagent": {"thread_spawn": {}}}, "forked_from_id": "p"}, "unknown"),
        ):
            with self.subTest(head):
                self.assertEqual(self.codex(head, ({}, "x")), [expected])

    def test_codex_fork_copies_its_parents_messages(self):
        head = {"source": {"subagent": {"thread_spawn": {}}}, "forked_from_id": "p",
                "subagent_history_start_ordinal": 5}
        self.assertEqual(self.codex(head, ({"ordinal": 4}, "old"), ({"ordinal": 5}, "new")), ["copy", "agent"])

    def test_codex_parent_header_repeated_in_a_fork_is_ignored(self):
        parent = {"type": "session_meta", "payload": {"originator": "codex_cli_rs"}}
        self.assertEqual(self.codex({"originator": "T3 Code"}, (parent, ""), ({}, "x")), ["app", "app"])

    def test_codex_answer_to_an_agents_question(self):
        ask = {"payload": {"type": "function_call", "name": "request_user_input",
                           "arguments": json.dumps({"questions": [{"question": "Which colour for the shed?"}]})}}
        self.assertEqual(self.codex({"originator": "T3 Code"}, (ask, ""), ({}, "Which colour for the shed?\ngreen"),
                                    ({}, "green")), ["app", "answer", "app"])

    def test_joined_card_labels_with_commas_are_choices_not_typed_words(self):
        result = {"questions": [{"question": "Colour?", "options": [
            {"label": "Blue"}, {"label": "Hot, dry"}]}],
            "answers": {"Colour?": "Blue, Hot, dry, paint the shed"}}
        verdict = sender.classify(sender.card_text(result), sender.CH_CARD)
        self.assertEqual(verdict.words, "[picked] Blue, Hot, dry\npaint the shed")


class RulesTests(unittest.TestCase):
    def test_private_rules_name_this_machines_scripts(self):
        rules = sender.Rules(automation=[r"\[nightly\]"], agent=[r"\[planner\]"])
        self.assertEqual(typed("[nightly] yard swept", rules=rules).sender, "automation")
        self.assertEqual(app("[planner] paint it", rules=rules).sender, "agent")
        self.assertEqual(app("see [nightly] output", rules=rules).sender, "person")

    def test_a_line_typed_under_a_scripts_text_is_not_hidden(self):
        rules = sender.Rules(automation=[r"\[nightly\]"])
        for channel in (sender.CH_TERMINAL, sender.CH_SCRIPT):
            both = sender.classify("[nightly] Yard swept.\nThe gate is next. < i hope it holds", channel, AFTER,
                                   MARKS, rules)
            self.assertEqual((both.sender, both.reason), ("unsure", sender.REASON_TYPED_END))
            self.assertIn("i hope it holds", both.words)
            command = sender.classify("[nightly] Yard swept. Next:\nyard/tools/sweep --all", channel, AFTER, MARKS, rules)
            self.assertEqual(command.sender, "automation")

    def test_missing_file_is_no_rules_and_a_bad_file_is_an_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rules.json"
            with patch.dict(os.environ, {"CONVO_SENDER_RULES": str(path)}):
                self.assertIsNone(sender.Rules.load().sender("[nightly] x"))
                path.write_text('{"automation": ["\\\\[nightly\\\\]"]}')
                self.assertEqual(sender.Rules.load().sender("[nightly] x"), "automation")
                for bad in ("{", "[]", '{"person": ["x"]}', '{"agent": ["("]}', '{"agent": "x"}'):
                    path.write_text(bad)
                    with self.subTest(bad), self.assertRaisesRegex(ValueError, "bad sender rules"):
                        sender.Rules.load()


def claude_row(text, ts, **marks):
    return {"type": "user", "timestamp": ts, "cwd": "/yard", "isMeta": False,
            "message": {"content": text}, **marks}


def queued_row(prompt, ts, client="t3-code", **attachment):
    """A message sent while the agent worked.  The app records no origin and no key on it."""
    return {"type": "attachment", "timestamp": ts, "cwd": "/yard", "entrypoint": client,
            "attachment": {"type": "queued_command", "commandMode": "prompt", "prompt": prompt, **attachment}}


def card_row(answers, ts, notes=None, **marks):
    questions = [{"question": q, "options": [{"label": "Red"}, {"label": "Blue"}]} for q in answers]
    return {"type": "user", "timestamp": ts, "cwd": "/yard", **marks,
            "message": {"content": [{"type": "tool_result", "tool_use_id": "t", "content": "The gate card was answered"}]},
            "toolUseResult": {"questions": questions, "answers": answers,
                              "annotations": {q: {"notes": n} for q, n in (notes or {}).items()}}}


APP = {"entrypoint": "t3-code", "turnAttributionKey": "k", "promptSource": "sdk"}
ROWS = [
    claude_row("early words about the gate", "2026-05-31T00:00:00Z", **APP),
    claude_row(f"{NOTE}\n\nThe gate must be red.", "2026-06-01T00:00:00Z", **APP),
    {"type": "assistant", "timestamp": "2026-06-01T00:00:01Z",
     "message": {"content": [{"type": "text", "text": "the gate is red"}]}},
    claude_row("make the gate blue", "2026-06-01T00:00:02Z", **APP),
    claude_row("<task-notification>gate job done</task-notification>", "2026-06-01T00:00:03Z", **APP),
    claude_row("Background task completed.\ngate log\n\nUser message:\nand the shed green", "2026-06-01T00:00:04Z", **APP),
    {"type": "user", "timestamp": "2026-06-01T00:00:05Z",
     "message": {"content": [{"type": "tool_result", "tool_use_id": "t", "content": "gate"}]}},
]


class CommandTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "claude/-yard/session-one.jsonl"
        self.write(self.path, ROWS)
        roots = {name: {**cfg, "root": self.root / name, "roots_fn": None} for name, cfg in convo.HARNESSES.items()}
        for item in (patch.dict(convo.HARNESSES, roots),
                     patch.dict(os.environ, {"CONVO_DATA_DIR": str(self.root / "ledger"),
                                             "CONVO_SENDER_RULES": str(self.root / "none.json")})):
            item.start()
            self.addCleanup(item.stop)

    @staticmethod
    def write(path, rows, mode="w"):
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open(mode) as stream:
            stream.writelines(json.dumps(row) + "\n" for row in rows)

    def run_convo(self, *args):
        out, err, code = io.StringIO(), io.StringIO(), 0
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                convo.main(list(args))
            except SystemExit as exc:
                code = exc.code if isinstance(exc.code, int) else 1
                if isinstance(exc.code, str):
                    err.write(exc.code)
        return out.getvalue(), err.getvalue(), code

    def found(self, *args):
        out, err, code = self.run_convo(*args, "--json")
        self.assertEqual(code, 0, err)
        data = json.loads(out)
        return [(m["text"], m["sender"]) for m in (data["results"] if isinstance(data, dict) else data)]

    GATE = [("make the gate blue", "person"), ("early words about the gate", "unsure")]

    def test_grep_reads_only_the_persons_words(self):
        self.assertEqual(self.found("grep", "gate", "--from-user", "--all-projects"), self.GATE)
        out, err, _ = self.run_convo("grep", "gate", "--from-user", "--all-projects")
        self.assertIn("[person]", out)
        self.assertIn(f"[unsure] ({sender.REASON_BEFORE_MARKS})", out)
        self.assertIn("1 match(es) from a person, 1 unsure", err)
        self.assertIn("left out 1 from agents and 1 from automation; 1 matched only in quoted or attached text", err)
        self.assertFalse((self.root / "ledger").exists(), "a filtered read must not create a ledger")

    def test_grep_gives_the_same_answer_from_disk_ledger_and_grown_log(self):
        self.run_convo("sync")
        with patch.object(convo, "_read_user_messages", side_effect=AssertionError("must use the ledger")):
            self.assertEqual(self.found("grep", "gate", "--from-user", "--all-projects"), self.GATE)
        self.write(self.path, [claude_row("no, the gate stays red", "2026-06-02T00:00:00Z", **APP)], "a")
        grown = [("no, the gate stays red", "person"), *self.GATE]
        self.assertEqual(self.found("grep", "gate", "--from-user", "--all-projects"), grown)
        self.write(self.path, ROWS[:1])           # rewritten and shorter: the ledger copy is stale
        self.assertEqual(self.found("grep", "gate", "--from-user", "--all-projects"), self.GATE[1:])

    def test_a_rewritten_log_that_also_grew_is_read_again(self):
        self.run_convo("sync")
        text = self.path.read_text().replace("make the gate blue", "make the gate pink")
        with self.path.open("r+") as stream:      # the same file, longer, with the old line boundary
            stream.write(text + json.dumps(claude_row("gate again", "2026-06-04T00:00:00Z", **APP)) + "\n")
        self.assertEqual(self.found("grep", "gate", "--from-user", "--all-projects"),
                         [("gate again", "person"), ("make the gate pink", "person"), self.GATE[1]])

    def codex(self, name, head, rows):
        path = self.root / f"codex/2026/06/01/rollout-{name}.jsonl"
        self.write(path, [{"type": "session_meta", "ordinal": 0, "payload": {"cwd": "/yard", **head}}, *rows])
        return path

    @staticmethod
    def codex_user(text, ordinal=1):
        return {"type": "response_item", "ordinal": ordinal, "timestamp": "2026-06-01T01:00:00Z",
                "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]}}

    def test_matched_card_reply_is_unsure_and_other_output_is_not_admitted(self):
        ask = {"type": "response_item", "payload": {
            "type": "function_call", "name": "request_user_input", "call_id": "fixture-card",
            "arguments": json.dumps({"questions": [{"id": "colour", "question": "Which colour?",
                "options": [{"label": "Blue, green"}]}]})}}
        response = {"type": "response_item", "timestamp": AFTER, "payload": {
            "type": "function_call_output", "call_id": "fixture-card",
            "output": json.dumps({"answers": {"colour": {"answers": ["quiet teal"]}}})}}
        unrelated = {"type": "response_item", "timestamp": AFTER, "payload": {
            "type": "function_call_output", "call_id": "fixture-other",
            "output": json.dumps({"answers": {"colour": {"answers": ["unrelated teal"]}}})}}
        path = self.codex("card", {"originator": "T3 Code"}, [self.codex_user("ask me"), ask])
        self.run_convo("sync")
        self.write(path, [unrelated, response, response], "a")
        expected = [("quiet teal", "unsure")]
        self.assertEqual(self.found("grep", "teal", "--from-user", "--all-projects"), expected)
        self.run_convo("sync")
        self.assertEqual(self.found("grep", "teal", "--from-user", "--all-projects"), expected)
        self.assertEqual(self.found("search", "teal", "--from-user"), expected)

    def test_two_questions_with_the_same_words_keep_both_answers(self):
        marks = sender.ChannelTracker("codex")
        marks.channel({"type": "response_item", "payload": {
            "type": "function_call", "name": "request_user_input", "call_id": "twins",
            "arguments": json.dumps({"questions": [{"id": "a", "question": "Go on?"}, {"id": "b", "question": "Go on?"}]})}})
        card = marks.take_codex_card({"type": "response_item", "payload": {
            "type": "function_call_output", "call_id": "twins",
            "output": json.dumps({"answers": {"a": {"answers": ["first teal"]}, "b": {"answers": ["then green"]}}})}})
        self.assertEqual(sender.classify(card, sender.CH_CARD).words, "first teal\nthen green")

    def test_an_answer_in_the_new_part_to_a_question_in_the_indexed_part(self):
        ask = {"type": "response_item", "payload": {
            "type": "function_call", "name": "request_user_input",
            "arguments": json.dumps({"questions": [{"question": "Which colour for the shed?"}]})}}
        path = self.codex("ask", {"originator": "T3 Code"}, [self.codex_user("ask me"), ask])
        self.run_convo("sync")
        self.write(path, [self.codex_user("Which colour for the shed?\ngreen", 9)], "a")
        answer = [("Which colour for the shed?\ngreen", "unsure")]
        self.assertEqual(self.found("grep", "colour", "--from-user", "--all-projects"), answer)
        self.run_convo("sync")
        self.assertEqual(self.found("grep", "colour", "--from-user", "--all-projects"), answer)

    def test_the_new_part_of_a_log_whose_header_is_not_the_first_line(self):
        for name, first in (("blank", "\n"), ("other", json.dumps({"type": "event_msg", "payload": {}}) + "\n")):
            with self.subTest(name):
                path = self.codex(name, {"originator": "T3 Code"}, [self.codex_user(f"{name} pump, please")])
                path.write_text(first + path.read_text())
                self.run_convo("sync")
                self.write(path, [{**self.codex_user(f"{NOTE}\n\n{name} pump is in", 8), "timestamp": AFTER},
                                  {**self.codex_user(f"{name} pump leaks", 9), "timestamp": "2026-06-02T00:00:00Z"}], "a")
                grown = self.found("grep", f"{name} pump", "--from-user", "--all-projects")
                self.assertIn((f"{name} pump leaks", "person"), grown)
                self.run_convo("sync")
                self.assertEqual(self.found("grep", f"{name} pump", "--from-user", "--all-projects"), grown)

    def test_a_log_replaced_by_a_broken_one_does_not_answer_with_its_old_messages(self):
        self.run_convo("sync")
        self.path.write_text("{broken\n")
        self.run_convo("sync")                    # the ledger keeps the old rows, for search only
        self.assertEqual(self.run_convo("grep", "gate", "--from-user", "--all-projects")[2], 1)
        self.write(self.path, [claude_row("the gate is back", "2026-06-05T00:00:00Z", **APP)], "a")
        self.assertEqual(self.run_convo("grep", "gate blue", "--from-user", "--all-projects")[2], 1)
        self.assertEqual([text for text, _ in self.found("grep", "gate", "--from-user", "--all-projects")],
                         ["the gate is back"])

    def test_words_beside_a_clients_marker_are_shown_and_other_views_do_not_change(self):
        rows = [
            claude_row(f"{NOTE}\n\nThe shed is done.", "2026-06-01T00:00:00Z", **APP),
            claude_row("why does the gate say # AGENTS.md instructions?", "2026-06-05T00:00:00Z", **APP),
            claude_row("<command-name>/paint</command-name>\n<command-message>paint</command-message>\n"
                       "<command-args>gate in teal</command-args>", "2026-06-05T00:00:01Z", entrypoint="cli"),
            claude_row("~ > open gate\ngate: stuck", "2026-06-05T00:00:02Z", entrypoint="cli"),
            claude_row("# AGENTS.md instructions for /yard\n\n<INSTRUCTIONS>gate rules</INSTRUCTIONS>",
                       "2026-06-05T00:00:03Z", **APP),
            claude_row("<command-name>/gate</command-name>\n<command-args></command-args>", "2026-06-05T00:00:04Z", **APP),
            claude_row("<local-command-stdout>gate</local-command-stdout>", "2026-06-05T00:00:05Z", **APP),
            claude_row("a summary, continued from a previous conversation about the gate", "2026-06-05T00:00:06Z",
                       **APP, isCompactSummary=True),
        ]
        for row in rows:
            del row["isMeta"]                     # the client sets it to false only on some rows
        self.write(self.path, rows)
        expected = [("/paint gate in teal", "person"), ("why does the gate say # AGENTS.md instructions?", "person"),
                    ("~ > open gate\ngate: stuck", "unsure")]
        self.assertEqual(self.found("grep", "gate", "--from-user", "--all-projects"), expected)
        messages = json.loads(self.run_convo("show", str(self.path), "--from-user", "--json")[0])["user_messages"]
        self.assertEqual(sorted((m["text"], m["sender"]) for m in messages), sorted(expected))
        self.run_convo("sync")
        with patch.object(convo, "_read_user_messages", side_effect=AssertionError("must use the ledger")):
            self.assertEqual(self.found("grep", "gate", "--from-user", "--all-projects"), expected)
        self.assertEqual(sorted(self.found("search", "gate", "--from-user")), sorted(expected))
        self.assertEqual(json.loads(self.run_convo("search", "gate", "--json")[0])["results"], [])
        self.write(self.path, ROWS)               # a new version of the source replaces the held texts too
        self.run_convo("sync")
        self.assertEqual(self.found("search", "gate", "--from-user"), self.GATE)

    def test_a_session_with_only_words_beside_a_marker(self):
        words = "what does <INSTRUCTIONS> pump mean"
        self.path.unlink()
        logs = {
            "claude": self.root / "claude/-yard/only.jsonl",
            "codex": self.codex("only", {"originator": "codex_cli_rs", "source": "cli"}, [self.codex_user(words)]),
            "gemini": self.root / "gemini/yard/chats/session-only.json",
        }
        row = claude_row(words, AFTER, entrypoint="cli")
        del row["isMeta"]
        self.write(logs["claude"], [row])
        logs["gemini"].parent.mkdir(parents=True)
        logs["gemini"].write_text(json.dumps({"sessionId": "only", "messages": [
            {"type": "user", "timestamp": AFTER, "content": words}]}))
        for harness, path in logs.items():
            for target in ([str(path)], ["only", "--harness", harness], ["--harness", harness, "--all-projects"]):
                with self.subTest(harness, target=target[0]):
                    out, err, code = self.run_convo("show", *target, "--from-user", "--json")
                    self.assertEqual(code, 0, err)
                    self.assertEqual([(m["text"], m["sender"]) for m in json.loads(out)["user_messages"]], [(words, "person")])
            out, err, code = self.run_convo("show", str(path))      # without the option nothing is shown
            self.assertEqual((out, code), ("", 1))
            self.assertIn("no readable messages", err)
        three = [(words, "person")] * 3
        self.assertEqual(self.found("grep", "pump", "--from-user", "--all-projects"), three)
        self.run_convo("sync")
        self.assertEqual(self.found("grep", "pump", "--from-user", "--all-projects"), three)
        self.assertEqual(self.found("search", "pump", "--from-user"), three)
        self.assertEqual(json.loads(self.run_convo("status", "--json")[0])["skipped_sources"], 3)

    def test_an_older_convo_that_replaces_a_source_removes_its_held_words(self):
        row = claude_row("why <INSTRUCTIONS> at the gate", "2026-06-05T00:00:00Z", **APP)
        del row["isMeta"]
        self.write(self.path, [row], "a")
        self.run_convo("sync")
        self.assertEqual(len(self.found("search", "why gate", "--from-user")), 1)
        with contextlib.closing(sqlite3.connect(self.root / "ledger/ledger.sqlite3")) as conn, conn:
            conn.execute("DELETE FROM messages")          # the two statements of the older version
            conn.execute("UPDATE source_files SET content_hash = 'new', policy_version = 'older'")
        self.assertEqual(self.found("search", "why gate", "--from-user"), [])

    def test_every_command_knows_the_folder_of_the_session(self):
        self.write(self.root / "claude/-tmp-shop/try.jsonl",
                   [{**claude_row("the hinge squeaks", AFTER, entrypoint="cli"), "cwd": "/tmp/shop"}])
        self.assertEqual(self.found("grep", "hinge", "--from-user", "--all-projects"), [("the hinge squeaks", "unsure")])
        self.run_convo("sync")
        self.assertEqual(self.found("search", "hinge", "--from-user"), [("the hinge squeaks", "unsure")])
        self.assertIn(sender.REASON_TEMP_FOLDER, self.run_convo("show", "try", "--from-user", "--all-projects")[0])
        self.assertIn(sender.REASON_TEMP_FOLDER, self.run_convo("list", "--from-user", "--all-projects")[0])

    def test_a_message_sent_while_the_agent_worked(self):
        image = [{"type": "text", "text": "gate with a picture"}, {"type": "image", "source": {}}]
        self.write(self.path, [
            queued_row("the gate, while you work", "2026-06-02T00:00:00Z"),
            queued_row(image, "2026-06-02T00:00:01Z"),
            queued_row(f"{NOTE}\n\ngate from an agent", "2026-06-02T00:00:02Z"),
            queued_row("gate from a peer", "2026-06-02T00:00:03Z", origin={"kind": "peer"}),
            queued_row("gate job", "2026-06-02T00:00:04Z", commandMode="task-notification"),
            queued_row("gate reminder", "2026-06-02T00:00:05Z", isMeta=True),
        ], "a")
        expected = [("gate with a picture\n\n[image]", "person"), ("the gate, while you work", "person"), *self.GATE]
        self.assertEqual(self.found("grep", "gate", "--from-user", "--all-projects"), expected)
        plain = self.run_convo("show", str(self.path))[0]      # the unfiltered view had lost them too
        for text in ("the gate, while you work", "gate with a picture", "gate from an agent"):
            self.assertIn(text, plain)
        for text in ("gate from a peer", "gate job\n", "gate reminder"):
            self.assertNotIn(text, plain)
        self.run_convo("sync")
        with patch.object(convo, "_read_user_messages", side_effect=AssertionError("must use the ledger")):
            self.assertEqual(self.found("grep", "gate", "--from-user", "--all-projects"), expected)

    def test_answers_on_a_question_card(self):
        self.write(self.path, [
            card_row({"Gate colour?": "Blue"}, "2026-06-02T00:00:00Z", **APP),
            card_row({"Gate height?": "as tall as the shed"}, "2026-06-02T00:00:01Z", **APP),
            card_row({"Gate lock?": "(notes only)"}, "2026-06-02T00:00:02Z", {"Gate lock?": "none, it is a yard"}, **APP),
        ], "a")
        expected = [("none, it is a yard", "person"), ("as tall as the shed", "person"), ("[picked] Blue", "person")]
        self.assertEqual(self.found("grep", "yard$|tall|Blue", "--from-user", "--all-projects")[:3], expected)
        out, _, _ = self.run_convo("show", str(self.path), "--from-user")
        self.assertIn("(asked: Gate colour?)\n[picked] Blue", out)
        self.assertNotIn("card was answered", out)
        self.assertIn("(asked: Gate height?)", self.run_convo("grep", "tall", "--from-user", "--all-projects")[0])
        self.assertNotIn("as tall as", self.run_convo("show", str(self.path))[0])    # other views do not change
        self.run_convo("sync")
        self.assertEqual(self.found("search", "tall", "--from-user"), expected[1:2])
        self.assertIn("(asked: Gate height?)", self.run_convo("search", "tall", "--from-user")[0])
        err = self.run_convo("grep", "height", "--from-user", "--all-projects")[1]
        self.assertIn("1 matched only in quoted or attached text", err)

    def test_an_answer_that_an_agent_may_have_given_is_unsure(self):
        for name, first, ts, reason in (
            ("agent", f"{NOTE}\n\nPaint.", AFTER, sender.UNSURE_REASONS["answer"]),
            ("early", "paint", BEFORE, sender.REASON_BEFORE_MARKS),
        ):
            with self.subTest(name):
                self.write(self.root / f"claude/-yard/{name}.jsonl", [
                    claude_row(first, ts, **APP), card_row({"Colour?": f"{name} teal"}, ts, **APP)])
                out = json.loads(self.run_convo("grep", f"{name} teal", "--from-user", "--all-projects", "--json")[0])
                self.assertEqual([(m["sender"], m["unsure_because"]) for m in out], [("unsure", reason)])

    def test_the_new_part_of_a_log_uses_what_the_indexed_part_showed(self):
        self.write(self.path, [claude_row(f"{NOTE}\n\nPaint.", "2026-06-01T00:00:00Z", **APP)])
        self.run_convo("sync")
        self.write(self.path, [queued_row("the gate, please", "2026-06-02T00:00:00Z"),
                               card_row({"Colour?": "gate teal"}, "2026-06-02T00:00:01Z", **APP)], "a")
        grown = [("the gate, please", "person"), ("gate teal", "unsure")]
        self.assertEqual(self.found("grep", "gate", "--from-user", "--all-projects"), grown)
        self.run_convo("sync")
        self.assertEqual(self.found("grep", "gate", "--from-user", "--all-projects"), grown)

    def test_only_claude_logs_indexed_by_the_version_before_are_read_again(self):
        codex = self.codex("old", {"originator": "codex_cli_rs", "source": "cli"}, [self.codex_user("gate by hand")])
        self.run_convo("sync")
        db = self.root / "ledger/ledger.sqlite3"
        with contextlib.closing(sqlite3.connect(db)) as conn, conn:
            versions = dict(conn.execute("SELECT harness, policy_version FROM source_files"))
            conn.execute("UPDATE source_files SET policy_version = ?", (convo.LEDGER_POLICY_VERSION,))
        self.assertEqual(versions, {"claude": convo.LEDGER_CLAUDE_POLICY_VERSION, "codex": convo.LEDGER_POLICY_VERSION})
        read, real = [], convo._read_user_messages
        with patch.object(convo, "_read_user_messages", side_effect=lambda *a, **k: read.append(a[1]) or real(*a, **k)):
            self.found("grep", "gate", "--from-user", "--all-projects")
        self.assertEqual([str(path) for path in read], [str(self.path)])
        self.assertNotIn(str(codex), map(str, read))

    def test_a_damaged_log_with_only_words_beside_a_marker_says_that_lines_were_skipped(self):
        row = claude_row("why does the gate say # AGENTS.md instructions?", AFTER, **APP)
        del row["isMeta"]
        self.path.write_text(json.dumps(row) + "\n{broken\n" + '{"type": "assistant", "message": \n')
        out, err, code = self.run_convo("show", str(self.path), "--from-user")
        self.assertEqual(code, 0, err)
        self.assertIn("why does the gate say", out)
        self.assertEqual(err.count("partial session"), 1)
        self.assertIn("2 unparseable line(s) skipped, 1 user message(s) recovered", err)

    def test_words_beside_a_marker_in_a_whole_document_log(self):
        path = self.root / "gemini/yard/chats/session-1.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"sessionId": "g1", "messages": [
            {"type": "user", "timestamp": f"2026-06-05T00:00:0{index}Z", "content": text}
            for index, text in enumerate(("pump one", "pump two, see <INSTRUCTIONS>", "pump three"))]}))
        expected = [("pump one", "person"), ("pump two, see <INSTRUCTIONS>", "person"), ("pump three", "person")]
        messages = json.loads(self.run_convo("show", str(path), "--from-user", "--json")[0])["user_messages"]
        self.assertEqual([(m["text"], m["sender"]) for m in messages], expected)
        self.assertNotIn("pump two", self.run_convo("show", str(path))[0])
        self.assertEqual(self.found("grep", "pump", "--from-user", "--all-projects"), expected[::-1])
        self.run_convo("sync")
        self.assertEqual(sorted(self.found("search", "pump", "--from-user")), sorted(expected))

    def test_equal_json_spellings_are_all_read(self):
        row = claude_row("the gate is odd", "2026-06-05T00:00:00Z", **APP)
        block = claude_row([{"type": "tool_result", "tool_use_id": "t", "content": "x"},
                            {"type": "text", "text": "the gate is even"}], "2026-06-05T00:00:01Z", **APP)
        self.path.write_text(json.dumps(row).replace('"user"', '"\\u0075ser"') + "\n"
                             + json.dumps(block, separators=(" , ", " : ")) + "\n"
                             + json.dumps(ROWS[1]) + "\n")
        self.assertEqual({text for text, _ in self.found("grep", "gate is", "--from-user", "--all-projects")},
                         {"the gate is odd", "the gate is even"})

    def test_search_keeps_one_state_while_a_sync_commits(self):
        self.run_convo("sync")
        classify, other = sender.classify, []

        def sync_in_between(*args, **kwargs):
            if not other:
                other.append(1)
                with contextlib.closing(sqlite3.connect(self.root / "ledger/ledger.sqlite3")) as conn, conn:
                    conn.execute("UPDATE messages SET text = 'replaced gate'")
            return classify(*args, **kwargs)

        with patch.object(sender, "classify", sync_in_between):
            data = json.loads(self.run_convo("search", "gate", "--from-user", "--json")[0])
        self.assertNotIn("replaced gate", json.dumps(data))
        self.assertEqual([m["text"] for m in data["results"]], [text for text, _ in self.GATE])

    def test_grep_since_uses_the_time_of_the_message(self):
        self.assertEqual(self.found("grep", "gate", "--from-user", "--all-projects", "--since", "2026-06-01T00:00:00+00:00"),
                         self.GATE[:1])

    def test_grep_is_not_bounded_by_limit(self):
        for index in range(70):
            self.write(self.root / f"claude/-yard/other-{index}.jsonl",
                       [claude_row(f"gate number {index}", "2026-06-03T00:00:00Z", **APP)])
        hits = self.found("grep", "gate number", "--from-user", "--all-projects", "--limit", "1")
        self.assertEqual(len(hits), 70)

    def test_parallel_read_gives_the_same_answer(self):
        self.write(self.root / "claude/-yard/two.jsonl", [claude_row("gate two", "2026-06-03T00:00:00Z", **APP)])
        inline = self.found("grep", "gate", "--from-user", "--all-projects")
        jobs = []

        class Pool:                       # the same interface, without processes in a unit test
            def __init__(self, max_workers): jobs.append(max_workers)
            def __enter__(self): return self
            def __exit__(self, *_): return False
            def submit(self, function, *args):
                result = function(*args)
                return type("Job", (), {"result": staticmethod(lambda: result)})

        with patch.object(convo, "PARALLEL_READ_BYTES", 0), patch("concurrent.futures.ProcessPoolExecutor", Pool):
            self.assertEqual(self.found("grep", "gate", "--from-user", "--all-projects"), inline)
        self.assertEqual(len(jobs), 1)

    def test_many_ledger_lookups_give_the_same_answer(self):
        self.run_convo("sync")
        loaded, real = [], convo.ledger_lib.LedgerReader.load_pages
        with patch.object(convo, "PARALLEL_LOOKUPS", 1), \
                patch.object(convo.ledger_lib.LedgerReader, "load_pages",
                             lambda reader, ids: loaded.append(ids) or real(reader, ids)):
            self.assertEqual(self.found("grep", "gate", "--from-user", "--all-projects"), self.GATE)
        self.assertEqual([len(ids) for ids in loaded], [1])

    def test_no_match_exits_1_and_a_bad_pattern_is_reported(self):
        self.assertEqual(self.run_convo("grep", "zebra", "--from-user", "--all-projects")[2], 1)
        self.assertIn("bad pattern", self.run_convo("grep", "(", "--from-user", "--all-projects")[1])

    def test_show(self):
        out, err, _ = self.run_convo("show", str(self.path), "--from-user")
        self.assertIn("[you · ", out)
        self.assertIn("make the gate blue", out)
        self.assertIn(f"] ({sender.REASON_BEFORE_MARKS})\nearly words about the gate", out)
        self.assertNotIn("must be red", out)
        self.assertNotIn("gate job done", out)
        self.assertIn("2 message(s) from a person, 1 unsure", err)
        messages = json.loads(self.run_convo("show", str(self.path), "--from-user", "--json")[0])["user_messages"]
        self.assertEqual([m["text"] for m in messages],
                         ["early words about the gate", "make the gate blue", "and the shed green"])
        self.assertEqual(messages[2]["attached"], [{"kind": "automation", "text": "Background task completed.\ngate log"}])

    def test_list_leaves_out_sessions_without_a_person(self):
        self.write(self.root / "claude/-yard/agents-only.jsonl",
                   [claude_row(f"{NOTE}\n\nSweep.", "2026-06-03T00:00:00Z", **APP)])
        rows = json.loads(self.run_convo("list", "--from-user", "--all-projects", "--json")[0])
        self.assertEqual([(r["session_id"], r["person_msgs"], r["unsure_msgs"], r["first_user"]) for r in rows],
                         [("session-one", 2, 1, "make the gate blue")])
        self.write(self.path, ROWS[:1])
        row = json.loads(self.run_convo("list", "--from-user", "--all-projects", "--json")[0])[0]
        self.assertEqual((row["first_user_sender"], row["first_user_unsure_because"]), ("unsure", sender.REASON_BEFORE_MARKS))
        self.assertIn(f"[unsure: {sender.REASON_BEFORE_MARKS}] early words",
                      self.run_convo("list", "--from-user", "--all-projects")[0])
        self.write(self.path, ROWS)
        out, err, _ = self.run_convo("list", "--from-user", "--all-projects")
        self.assertIn("2 person, 1 unsure", out)
        self.assertIn("left out 2 from agents", err)      # one of them in the session that is not listed

    def test_search(self):
        self.run_convo("sync")
        self.assertEqual(self.found("search", "gate", "--from-user"), self.GATE)
        self.assertEqual(self.found("search", "gate", "--from-user", "--since", "2026-06-01T00:00:00+00:00"), self.GATE[:1])
        self.assertEqual(self.found("search", "shed green", "--from-user"), [("and the shed green", "person")])
        err = self.run_convo("search", "gate", "--from-user", "--limit", "1")[1]
        self.assertIn("1 more match(es) beyond --limit 1", err)
        self.assertIn("matched only in quoted or attached text", err)

    def test_unfiltered_search_is_unchanged_and_since_narrows_it(self):
        self.run_convo("sync")
        data = json.loads(self.run_convo("search", "gate", "--json")[0])
        self.assertEqual(len(data["results"]), 6)
        self.assertEqual(set(data["results"][0]), {
            "message_id", "harness", "session_id", "project", "path", "role", "text", "timestamp",
            "source_status", "completeness", "content_basis", "context", "relevance"})
        late = json.loads(self.run_convo("search", "gate", "--json", "--since", "2026-06-01T00:00:00+00:00")[0])
        self.assertEqual(len(late["results"]), 5)

    def test_ledger_from_an_older_version_is_upgraded_in_place(self):
        self.run_convo("sync")
        db = self.root / "ledger/ledger.sqlite3"
        with contextlib.closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("ALTER TABLE messages DROP COLUMN channel")
            conn.execute("DROP TABLE sender_facts")
            conn.execute("DROP TRIGGER held_user_texts_replaced")
            conn.execute("DROP TABLE held_user_texts")
            conn.execute("UPDATE source_files SET policy_version = 'normalized-user-assistant-v2'")
        # Filtered reads ignore the old ledger and do not touch it.
        self.assertEqual(self.found("grep", "gate", "--from-user", "--all-projects"), self.GATE)
        # Search keeps working: nothing is lost, everything is unsure until the next sync.
        self.assertEqual({who for _, who in self.found("search", "gate", "--from-user")}, {"unsure"})
        self.assertIn("run 'convo sync'", self.run_convo("search", "gate", "--from-user")[1])
        self.run_convo("sync")
        self.assertEqual(self.found("search", "gate", "--from-user"), self.GATE)

    def test_codex_fork_repeats_are_counted_not_shown_twice(self):
        def session(name, head, rows):
            self.codex(name, head, [self.codex_user(text, ordinal) for ordinal, text in rows])

        session("parent", {"originator": "codex_cli_rs", "source": "cli"}, [(1, "build a pond")])
        session("child", {"source": {"subagent": {"thread_spawn": {}}}, "forked_from_id": "p",
                          "subagent_history_start_ordinal": 5}, [(1, "build a pond"), (6, "dig the pond hole")])
        self.assertEqual(self.found("grep", "pond", "--from-user", "--all-projects"), [("build a pond", "person")])
        err = self.run_convo("grep", "pond", "--from-user", "--all-projects")[1]
        self.assertIn("1 from agents", err)
        self.assertIn("1 repeated copies", err)


if __name__ == "__main__":
    unittest.main()
