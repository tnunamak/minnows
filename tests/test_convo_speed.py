"""What keeps `convo` quick on a large history, counted in statements and bytes, not in seconds."""
import importlib.machinery
import importlib.util
import json
import sys
import tracemalloc
from pathlib import Path

import pytest


REPO = Path(__file__).resolve().parents[1]
CONVO = REPO / "tools" / "convo" / "convo"


def load(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    sys.modules[name] = module
    loader.exec_module(module)
    return module


def test_sync_adds_many_messages_with_each_statement(tmp_path, monkeypatch):
    """The index is written out once a statement, so a statement a message doubles a first sync."""
    ledger_lib = load("convo_ledger_speed", REPO / "tools" / "convo" / "lib" / "convo_ledger.py")
    monkeypatch.setenv("CONVO_DATA_DIR", str(tmp_path / "data"))
    messages = [ledger_lib.Message("user" if i % 2 == 0 else "assistant", f"invented message {i}", None)
                for i in range(400)]
    source = ledger_lib.ParsedSource("claude", str(tmp_path / "s.jsonl"), 1, 1, 1, 1, 1, "s", None, messages,
                                     "present", None)
    statements = []
    with ledger_lib.Ledger() as ledger:
        conn = ledger._connect()

        class Counted:
            def execute(self, sql, parameters=()):
                statements.append(sql)
                return conn.execute(sql, parameters)

            def executemany(self, sql, rows):
                rows = list(rows)
                statements.extend([sql] * len(rows))  # SQLite runs one statement for each row
                return conn.executemany(sql, rows)

        with conn:
            ledger_lib.Ledger._replace_source_rows(Counted(), source, "hash", "v", "v", None)
        stored = [tuple(row) for row in conn.execute("SELECT ordinal, role, text FROM messages ORDER BY id")]
        found = conn.execute("SELECT count(*) FROM messages_fts WHERE messages_fts MATCH 'invented'").fetchone()[0]

    assert stored == [(i, m.role, m.text) for i, m in enumerate(messages)]
    assert found == len(messages)
    assert sum("INTO messages(" in sql for sql in statements) <= 3


# --- `show -n` reads a long log for its last exchanges only --------------------------------------

def claude_row(role, content, minute=0, **extra):
    return json.dumps({"type": role, "timestamp": f"2026-11-01T10:{minute % 60:02d}:00Z", "cwd": "/work/demo",
                       "message": {"role": role, "content": content}, **extra})


def claude_exchange(k, size=10):
    """A request, a reply, a tool round with a `size` character result, and a last reply."""
    return [claude_row("user", f"request {k}", k),
            claude_row("assistant", [{"type": "text", "text": f"looking {k}"},
                                     {"type": "tool_use", "id": "t", "name": "Bash", "input": {"command": f"ls {k}"}}], k),
            claude_row("user", [{"type": "tool_result", "tool_use_id": "t", "content": "r" * size}], k),
            claude_row("assistant", [{"type": "thinking", "thinking": "hm"}, {"type": "text", "text": f"done {k}"}], k)]


def codex_exchange(k):
    def item(**payload):
        return json.dumps({"type": "response_item", "timestamp": "2026-11-01T10:00:00Z", "payload": payload})
    return [item(type="message", role="user", content=[{"type": "input_text", "text": f"request {k}"}]),
            item(type="reasoning", summary=[{"type": "summary_text", "text": "hm"}]),
            item(type="function_call", name="shell", call_id="c", arguments="ls"),
            item(type="function_call_output", call_id="c", output="out " * 50),
            item(type="message", role="assistant", content=[{"type": "output_text", "text": f"done {k}"}])]


def many(exchange, count):
    return [row for k in range(count) for row in exchange(k)]


FIRST_SPEAKS = [claude_row("assistant", "hello before any request")]
LOGS = {
    "plain": many(claude_exchange, 7),
    "starts-with-a-reply": FIRST_SPEAKS + many(claude_exchange, 3),
    "no-user-turn": FIRST_SPEAKS * 2,
    "damaged-line": claude_exchange(0) + ['{"type": "user", torn'] + many(claude_exchange, 6) + ["[1"],
    "very-long-line": many(claude_exchange, 3) + [claude_row("user", "long " * 300_000)] + claude_exchange(9),
    "meta-and-sidechain": many(claude_exchange, 4) + [claude_row("user", "noise", isMeta=True),
                                                      claude_row("assistant", "aside", isSidechain=True)],
    "empty": [],
}
CUT_OFF = {"cut-off-last-line": many(claude_exchange, 4)}  # written without its final newline


def shown(convo, capsys, monkeypatch, argv):
    """(exit status, stdout, stderr) of one `convo` command."""
    status = 0
    try:
        convo.main(argv)
    except SystemExit as stopped:
        status = str(stopped.code)
    out, err = capsys.readouterr()
    return status, out, err


@pytest.fixture
def history(tmp_path, monkeypatch):
    """Logs of two Claude accounts and one Codex log, with every root inside `tmp_path`."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("CODEX_HOME", raising=False)
    paths = {}
    for at, (name, rows) in enumerate({**LOGS, **CUT_OFF}.items()):
        folder = tmp_path / (".claude" if at % 2 else ".claude-second") / "projects" / "-work-demo"
        folder.mkdir(parents=True, exist_ok=True)
        paths[name] = folder / f"{name}.jsonl"
        paths[name].write_text("\n".join(rows) + ("" if name in CUT_OFF or not rows else "\n"))
    agent = paths["plain"].with_suffix("") / "subagents" / "agent-helper.jsonl"
    agent.parent.mkdir(parents=True)
    agent.write_text("".join(claude_row(*args, isSidechain=True) + "\n"
                             for k in range(4) for args in (("user", f"task {k}"), ("assistant", f"result {k}"))))
    paths["subagent"] = agent
    codex = tmp_path / ".codex" / "sessions" / "2026" / "11" / "01" / "rollout-codex.jsonl"
    codex.parent.mkdir(parents=True)
    codex.write_text("\n".join(many(codex_exchange, 6)) + "\n")
    paths["codex"] = codex
    return paths


@pytest.mark.parametrize("flags", [[], ["--json"], ["--mode", "full"], ["--mode", "full", "--json"],
                                   ["--mode", "text"]], ids=lambda flags: "".join(flags) or "final")
def test_show_n_prints_what_reading_the_whole_session_prints(history, capsys, monkeypatch, flags):
    convo = load("convo_speed_show", CONVO)
    tail_loader = convo._tail_loader
    for name, path in history.items():
        for n in (1, 3, 100):
            argv = ["show", str(path), "-n", str(n), "--no-color", *flags]
            monkeypatch.setattr(convo, "_tail_loader", lambda n, mode: None)  # read it all, then cut
            whole = shown(convo, capsys, monkeypatch, argv)
            monkeypatch.setattr(convo, "_tail_loader", tail_loader)
            assert shown(convo, capsys, monkeypatch, argv) == whole, (name, n)


def test_show_n_holds_only_the_exchanges_it_prints(tmp_path):
    convo = load("convo_speed_tail", CONVO)
    log = tmp_path / "long.jsonl"
    log.write_text("".join(row + "\n" for k in range(2000) for row in claude_exchange(k, size=2000)))
    formatted, real = [], convo._stringify_tool_result
    convo._stringify_tool_result = lambda content, limit=2000: formatted.append(1) or real(content, limit)

    def peak(**load_options):
        tracemalloc.start()
        session = convo.load_claude(log, **load_options)
        size = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
        return session, size

    _, whole = peak()
    formatted.clear()
    session, tail = peak(keep=5, events_text=True)

    assert [t.text for t in session.turns if t.role == "user"] == [f"request {k}" for k in range(1995, 2000)]
    assert len(formatted) == 5 and tail * 20 < whole, (len(formatted), tail, whole)
    formatted.clear()
    peak(keep=5, events_text=False)
    assert formatted == []


@pytest.mark.parametrize("flags", [[], ["--json"]], ids=["text", "json"])
def test_grep_formats_no_tool_output_and_prints_the_same(history, capsys, monkeypatch, flags):
    convo = load("convo_speed_grep", CONVO)
    argv = ["grep", "request|done|long", "--all-projects", "--include-subagents", "--harness", "all", "--no-color", *flags]
    real = (convo._stringify_tool_result, convo._stringify_tool_input)
    formatted = []
    monkeypatch.setattr(convo, "_stringify_tool_result", lambda content: formatted.append(1) or real[0](content))
    light = shown(convo, capsys, monkeypatch, argv)
    assert formatted == []

    every_event = convo._event_formatters
    monkeypatch.setattr(convo, "_event_formatters", lambda keep, wanted: every_event(keep, True))
    assert shown(convo, capsys, monkeypatch, argv) == light
    assert formatted and "request 3" in light[1]
