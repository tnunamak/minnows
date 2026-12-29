"""What months of nightly use do to `unfinished`: the run goes on, and nothing a person typed is lost."""
import datetime as dt
import importlib.machinery
import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
import types
from pathlib import Path
from unittest.mock import patch

import pytest


ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "tools" / "unfinished" / "lib"
sys.path.insert(0, str(LIB))


def load(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    loader.exec_module(module)
    return module


def config(tmp_path, **extra):
    cfg = types.ModuleType("uf_config")
    cfg.DATA = cfg.STATE = tmp_path
    cfg.EVIDENCE = tmp_path / "evidence"
    cfg.WORK_DB = tmp_path / "work.db"
    cfg.ensure_dirs = lambda: None
    cfg.since_default = lambda *a: "2026-10-01"
    cfg.__dict__.update(extra)
    return cfg


def run_nightly(tmp_path, monkeypatch, sync_exit, sync_stdout, failing_scripts=(), unstartable=()):
    cli = load("unfinished_cli", ROOT / "tools" / "unfinished" / "unfinished")
    cfg = config(tmp_path)
    monkeypatch.setattr(cli, "_cfg", lambda: cfg)
    ran = []

    def fake_run(argv, check=False, **kwargs):
        name = Path(argv[1]).name if argv[0] == sys.executable else argv[0]
        ran.append(name)
        if name in unstartable:
            raise OSError(12, "Cannot allocate memory")
        code = sync_exit if name == "convo" else int(name in failing_scripts)
        if check and code:
            raise subprocess.CalledProcessError(code, argv, sync_stdout)
        return subprocess.CompletedProcess(argv, code, sync_stdout if name == "convo" else "", "")

    monkeypatch.setattr(cli.subprocess, "run", fake_run)
    return cli.cmd_run([]), ran


def test_an_unreadable_session_does_not_stop_the_nightly_run(tmp_path, monkeypatch):
    code, ran = run_nightly(tmp_path, monkeypatch, 2, json.dumps({"failed": 3}))
    assert code == 0 and ran[-1] == "render.py"
    assert "3 session source(s) could not be read" in (tmp_path / "gap-sync.txt").read_text()
    run_nightly(tmp_path, monkeypatch, 0, json.dumps({"failed": 0}))
    assert not (tmp_path / "gap-sync.txt").exists()
    with pytest.raises(subprocess.CalledProcessError):
        run_nightly(tmp_path, monkeypatch, 1, "")


def test_a_failed_grouping_call_still_ends_with_the_last_render(tmp_path, monkeypatch, render):
    put_item(tmp_path, "s:one")

    code, ran = run_nightly(tmp_path, monkeypatch, 0, "", failing_scripts=("cluster_top.py",))

    assert code == 0 and ran[-2:] == ["cluster_top.py", "render.py"]
    assert "**Incomplete:** The grouping of checked items failed" in publish(tmp_path, render)
    run_nightly(tmp_path, monkeypatch, 0, "")
    assert "Incomplete" not in publish(tmp_path, render)
    with pytest.raises(subprocess.CalledProcessError):  # only the grouping may be skipped
        run_nightly(tmp_path, monkeypatch, 0, "", failing_scripts=("materialize.py",))


def refuse_gap_files(monkeypatch):
    """A full or read-only disk: no gap note can be written or removed."""
    for name in ("write_text", "unlink"):
        real = getattr(Path, name)

        def refuse(path, *args, real=real, **kwargs):
            if path.name.startswith("gap-"):
                raise OSError(28, "No space left on device")
            return real(path, *args, **kwargs)

        monkeypatch.setattr(Path, name, refuse)


@pytest.mark.parametrize("sync_exit,failing", [(0, ()), (0, ("cluster_top.py",)), (2, ())],
                         ids=["clean-run", "grouping-failed", "sync-incomplete"])
def test_a_gap_note_that_cannot_be_saved_does_not_stop_the_last_render(tmp_path, monkeypatch, sync_exit, failing):
    refuse_gap_files(monkeypatch)

    code, ran = run_nightly(tmp_path, monkeypatch, sync_exit, json.dumps({"failed": 1}), failing_scripts=failing)

    assert code == 0 and ran[-2:] == ["cluster_top.py", "render.py"]


def test_a_grouping_that_cannot_start_does_not_stop_the_last_render(tmp_path, monkeypatch):
    code, ran = run_nightly(tmp_path, monkeypatch, 0, "", unstartable=("cluster_top.py",))

    assert code == 0 and ran[-1] == "render.py"
    assert "grouping of checked items failed" in (tmp_path / "gap-cluster.txt").read_text()


@pytest.fixture
def render(tmp_path):
    cfg = config(tmp_path)
    with patch.dict(sys.modules, {"uf_config": cfg}):
        module = load("render_long_run", LIB / "render.py")
    with sqlite3.connect(cfg.WORK_DB) as db:
        db.executescript("""
            create table items(item_id text primary key, source_type text, kind text, project text, title text,
                detail text, owner text, ts text, last_ts text, status_reason text, links text, quote text,
                session_key text, seg_id text);
            create table prerank(item_id text, score int, bundle text);
            create table adj(item_id text, out text);
            create table evidence(item_id text, prs text, snippets text);
            create table dups(item_id text, survivor text);
        """)
    module.write_evidence = lambda db, item: None
    return module


def put_item(tmp_path, ident, title="rotate the password", quote="we must rotate the password", seg="t3-a"):
    with sqlite3.connect(tmp_path / "work.db") as db:
        db.execute("insert into items values(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (ident, "session", "task", "fixture", title, "{}", "owner", "2026-01-01", "2026-01-01", "", "[]",
                    quote, "", seg))
        db.execute("insert into prerank values(?,?,?)", (ident, 1, None))
        db.execute("insert into adj values(?,?)", (ident, json.dumps(
            {"verdict": "open", "next_action": title, "why": "fixture", "priority": 3, "effort": "minutes",
             "needs_owner": True})))


def drop_items(tmp_path):
    with sqlite3.connect(tmp_path / "work.db") as db:
        for table in ("items", "prerank", "adj"):
            db.execute(f"delete from {table}")


def publish(tmp_path, render):
    render.main()
    return (tmp_path / "LEDGER.md").read_text()


def decisions(tmp_path):
    path = tmp_path / "decisions.jsonl"
    return {e["id"]: e for e in map(json.loads, path.read_text().splitlines())} if path.exists() else {}


def test_the_ledger_says_what_could_not_be_read(tmp_path, render):
    (tmp_path / "gap-sync.txt").write_text("3 session source(s) could not be read.\n")
    assert "3 session source(s) could not be read." in publish(tmp_path, render)


def t3_ingest(tmp_path, monkeypatch, shell_threads, shown, enabled=True, shell_answer=None, inspect_answer=None):
    """One run of the T3 step against invented answers; `shown` maps a thread id to its `show` output."""
    with sqlite3.connect(tmp_path / "work.db") as db:
        db.execute("create table if not exists segments (seg_id text primary key, kind text, harness text, "
                   "session_key text, source_path text, project text, ts text, ordinal int, text text, context text, "
                   "unanswered int, human_rule int, next_ts text)")
    with sqlite3.connect(tmp_path / "convo.db") as db:
        db.execute("create table if not exists source_files (id int, harness text, session_id text, path text)")
        db.execute("create table if not exists messages (source_id int, text text, message_ts text, role text)")
    cfg = config(tmp_path, CFG={"t3": enabled}, CONVO_LEDGER=tmp_path / "convo.db")
    monkeypatch.setattr(sys, "argv", ["ingest_t3.py", "2026-10-01"])
    with patch.dict(sys.modules, {"uf_config": cfg}):
        ingest = load("ingest_t3_long_run", LIB / "ingest_t3.py")

    def answer(argv, **kwargs):
        if "show" in argv:
            output = shown[argv[argv.index("show") + 1]]
            return subprocess.CompletedProcess(argv, 0, json.dumps(output), "")
        given, output = (inspect_answer, {"runtime": {"environmentId": "fixture"}}) if "inspect" in argv \
            else (shell_answer, {"threads": shell_threads, "projects": []})
        if isinstance(given, Exception):
            raise given
        if isinstance(given, subprocess.CompletedProcess):
            return given
        return subprocess.CompletedProcess(argv, 0, json.dumps(output if given is None else given), "")

    monkeypatch.setattr(ingest.subprocess, "run", answer)
    ingest.main()
    gap = tmp_path / "gap-t3.txt"
    return gap.read_text() if gap.exists() else ""


def thread(ident, **activity):
    return {"id": ident, "projectId": "p", "title": ident, "status": "idle", "createdAt": "2026-10-02",
            "latestUserMessageAt": None, "latestRunCompletedAt": None, **activity}


GOOD = {"thread": {}, "messages": [{"role": "assistant", "text": "done", "createdAt": "2026-10-03"}]}


@pytest.mark.parametrize("answer", [
    {"renamed": {}, "messages": []},                                       # no `thread`: the read fails
    {"thread": {}, "messages": [{"author": "assistant", "body": "done"}]},  # messages in another shape
    {"thread": {}, "messages": ["role: assistant, text: done"]},
    {"thread": {}, "messages": [7]},
    {"thread": {}, "messages": 7},
    {"thread": {}, "messages": 0},
    {"thread": {}, "messages": ""},
    {"thread": {}, "messages": {}},
    {"thread": {}, "messages": None},
    {"thread": {}, "messages": [{"role": "model", "text": "done"}]},
    {"thread": {}, "messages": [{"role": "assistant", "text": "done"}, {"role": "model", "text": "note"}]},
    {"thread": {}, "messages": [{"role": "user", "text": "hi"}, {"role": "assistant"}]},
    {"thread": {}, "messages": [{"role": "assistant", "text": "done"}, {"role": "user"}]},
    {"thread": {}, "messages": [{"role": "assistant", "text": 7}]},
], ids=["wrapper", "messages", "strings", "numbers", "not-a-list", "zero", "empty-text", "empty-object", "null",
        "unknown-role", "unknown-role-beside-a-good-one", "missing-text", "missing-text-beside-a-good-one",
        "text-is-not-text"])
def test_t3_threads_that_cannot_be_read_are_counted_in_the_ledger(tmp_path, monkeypatch, answer):
    threads = [thread("one"), thread("two")]

    assert "1 of 2 recent T3 threads could not be read" in t3_ingest(
        tmp_path, monkeypatch, threads, {"one": GOOD, "two": answer})
    assert t3_ingest(tmp_path, monkeypatch, threads, {"one": GOOD, "two": GOOD}) == ""


def test_a_system_message_does_not_make_a_t3_thread_unread(tmp_path, monkeypatch):
    noted = {"thread": {}, "messages": [*GOOD["messages"], {"role": "system", "text": "note"}]}

    assert t3_ingest(tmp_path, monkeypatch, [thread("one")], {"one": noted}) == ""


@pytest.mark.parametrize("enabled", [True, False], ids=["read", "switched-off"])
def test_a_gap_note_that_cannot_be_saved_does_not_stop_the_t3_step(tmp_path, monkeypatch, enabled):
    refuse_gap_files(monkeypatch)

    t3_ingest(tmp_path, monkeypatch, [thread("one")], {"one": {"renamed": {}}}, enabled=enabled)


def test_renamed_t3_activity_times_are_reported(tmp_path, monkeypatch):
    renamed = [{key: value for key, value in thread("one").items() if key != "latestRunCompletedAt"}]

    assert "new replies in T3 threads may be missed" in t3_ingest(tmp_path, monkeypatch, renamed, {"one": GOOD})
    assert t3_ingest(tmp_path, monkeypatch, renamed, {"one": GOOD}, enabled=False) == ""
    assert t3_ingest(tmp_path, monkeypatch, [thread("one")], {"one": GOOD}) == ""  # present, never run: no warning


@pytest.mark.parametrize("missing", ["latestUserMessageAt", "latestRunCompletedAt"])
def test_a_t3_activity_time_that_only_some_threads_lack_is_reported(tmp_path, monkeypatch, missing):
    untimed = {key: value for key, value in thread("two").items() if key != missing}
    gone = {key: value for key, value in thread("gone", deletedAt="2026-10-03").items() if key != missing}

    gap = t3_ingest(tmp_path, monkeypatch, [thread("one"), untimed], {"one": GOOD, "two": GOOD})

    assert "1 of 2 threads were last active" in gap and "new replies in T3 threads may be missed" in gap
    # A deleted thread without the time is not part of the list, so it alone says nothing.
    assert t3_ingest(tmp_path, monkeypatch, [thread("one"), gone], {"one": GOOD}) == ""


@pytest.mark.parametrize("shell_answer,inspect_answer", [
    (subprocess.CompletedProcess(["fixture"], 1, "", "t3 is down"), None),
    (OSError(2, "No such file or directory"), None),
    (subprocess.TimeoutExpired("fixture", 180), None),
    (subprocess.CompletedProcess(["fixture"], 0, "not json", ""), None),
    ([], None),
    ({"threads": [thread("one")]}, None),          # no projects
    ({"projects": []}, None),                       # no threads at all
    ({"threads": [], "projects": []}, None),
    ({"threads": ["one"], "projects": []}, None),
    ({"threads": [thread("one"), {"id": "two"}], "projects": []}, None),
    (None, subprocess.CompletedProcess(["fixture"], 1, "", "t3 is down")),
    (None, {"runtime": {}}),
], ids=["shell-fails", "shell-missing", "shell-times-out", "shell-not-json", "shell-a-list", "no-projects",
        "no-threads-key", "no-threads", "threads-are-not-objects", "one-thread-without-its-fields", "inspect-fails", "inspect-renamed"])
def test_t3_threads_that_cannot_be_fetched_do_not_stop_the_run(tmp_path, monkeypatch, shell_answer, inspect_answer):
    gap = t3_ingest(tmp_path, monkeypatch, [thread("one")], {"one": GOOD},
                    shell_answer=shell_answer, inspect_answer=inspect_answer)

    assert "T3 threads could not be fetched" in gap and "T3 work may be missing" in gap
    assert t3_ingest(tmp_path, monkeypatch, [thread("one")], {"one": GOOD}) == ""  # fetched again: note goes


def tick(tmp_path, text, ident):
    """The person's editor saves `text` with the first box for `ident` ticked."""
    lines = text.split("\n")
    at = next(k for k, line in enumerate(lines) if f"`{ident}`" in line)
    at = at if "[ ]" in lines[at] else at - 1
    lines[at] = lines[at].replace("[ ]", "[x]", 1)
    (tmp_path / "LEDGER.md").write_text("\n".join(lines))


def kept(tmp_path):
    return sorted(tmp_path.glob("LEDGER.kept-*.md"))


def test_a_tick_saved_from_an_older_copy_still_counts(tmp_path, render):
    put_item(tmp_path, "s:one")
    opened = publish(tmp_path, render)
    publish(tmp_path, render)
    publish(tmp_path, render)
    tick(tmp_path, opened, "s:one")
    publish(tmp_path, render)
    assert decisions(tmp_path)["s:one"]["decision"] == "done"
    assert kept(tmp_path) == []  # nothing but the tick was typed, so there is nothing else to keep


def test_a_tick_in_another_list_form_counts(tmp_path, render):
    forms = ["* [x] star `s:star`", "-  [x] spaces `s:spaces`", "> - [x] quoted `s:quoted`",
             "1) [x] paren `s:paren`", "-\t[x] tab after the dash `s:tab-after`",
             "\t- [x] tab before the dash `s:tab-before`", "- [ ] still open `s:open`"]
    # The copy starts with a byte-order mark, as some editors save it.
    (tmp_path / "LEDGER.md").write_bytes(b"\xef\xbb\xbf" + ("\n".join(forms) + "\n").encode())

    assert render.import_ticks() == 6
    assert set(decisions(tmp_path)) == {"s:star", "s:spaces", "s:quoted", "s:paren", "s:tab-after", "s:tab-before"}


def test_a_copy_saved_with_a_byte_order_mark_is_the_same_copy(tmp_path, render):
    put_item(tmp_path, "s:one")
    opened = publish(tmp_path, render)
    tick(tmp_path, opened, "s:one")
    (tmp_path / "LEDGER.md").write_bytes(b"\xef\xbb\xbf" + (tmp_path / "LEDGER.md").read_bytes())

    publish(tmp_path, render)

    assert decisions(tmp_path)["s:one"]["decision"] == "done"
    assert kept(tmp_path) == []  # the mark alone is not something typed that must be kept aside


@pytest.mark.parametrize("renders_between", [0, 1], ids=["last-copy", "older-copy"])
def test_saving_an_old_copy_again_does_not_undo_a_later_snooze(tmp_path, render, monkeypatch, renders_between):
    cli = load("unfinished_cli_snooze", ROOT / "tools" / "unfinished" / "unfinished")
    put_item(tmp_path, "s:one")
    opened = publish(tmp_path, render)
    cli._decide(config(tmp_path), "s:one", "snooze", ["7d"])
    for _ in range(renders_between):
        publish(tmp_path, render)
    tick(tmp_path, opened + "\nan unrelated note\n", "s:one")

    publish(tmp_path, render)

    assert decisions(tmp_path)["s:one"]["decision"] == "snooze"
    # A tick in a copy written after the snooze, on the snoozed line, still closes the item.
    monkeypatch.setattr(render, "NOW", dt.datetime.now().astimezone())
    newer = publish(tmp_path, render)
    ticked = [f"- [x]{line[1:]}" if "`s:one`" in line else line for line in newer.split("\n")]
    (tmp_path / "LEDGER.md").write_text("\n".join(ticked))
    publish(tmp_path, render)
    assert decisions(tmp_path)["s:one"]["decision"] == "done"


def test_typed_words_are_kept_aside_and_the_ledger_says_where(tmp_path, render):
    put_item(tmp_path, "s:one")
    opened = publish(tmp_path, render)
    tick(tmp_path, opened + "\nmy own note\n", "s:one")
    text = publish(tmp_path, render)
    [copy] = kept(tmp_path)
    assert "my own note" in copy.read_text() and copy.name in text
    assert copy.name in publish(tmp_path, render) and kept(tmp_path) == [copy]
    assert decisions(tmp_path)["s:one"]["decision"] == "done"


def test_an_edit_in_the_ledger_from_before_this_version_is_kept(tmp_path, render):
    put_item(tmp_path, "s:one")
    (tmp_path / ".generation").write_text("newer")
    (tmp_path / "LEDGER.md").write_text("<!-- generation: older -->\nmy own note\n")
    publish(tmp_path, render)
    assert "my own note" in kept(tmp_path)[0].read_text()


def test_a_tick_saved_while_the_ledger_is_being_written_counts(tmp_path, render):
    put_item(tmp_path, "s:one")
    opened = publish(tmp_path, render)
    render.write_evidence = lambda db, item: tick(tmp_path, opened, "s:one")
    publish(tmp_path, render)
    assert decisions(tmp_path)["s:one"]["decision"] == "done"


def test_a_decision_written_after_a_cut_off_line_is_not_swallowed(tmp_path, render):
    cli = load("unfinished_cli_disk", ROOT / "tools" / "unfinished" / "unfinished")
    cut = '{"id": "s:earlier", "decision": "dr'
    (tmp_path / "decisions.jsonl").write_text(cut)
    put_item(tmp_path, "s:one")
    put_item(tmp_path, "s:two", title="other", quote="something else entirely here")
    opened = publish(tmp_path, render)
    cli._decide(config(tmp_path), "s:one", "drop", [])
    assert [e["id"] for e in parsed(tmp_path)] == ["s:one"]
    (tmp_path / "decisions.jsonl").write_text(cut)
    tick(tmp_path, opened, "s:two")
    publish(tmp_path, render)
    assert [e["id"] for e in parsed(tmp_path)] == ["s:two"]


def test_bytes_that_are_not_utf8_in_the_decisions_do_not_stop_the_list(tmp_path, render):
    put_item(tmp_path, "s:one")
    put_item(tmp_path, "s:two", title="other", quote="something else entirely here")
    good = [json.dumps({"id": "s:one", "decision": "done"}).encode(),
            b'{"id": "s:lost", "decision": "done", "note": "\xff"}',
            json.dumps({"id": "s:two", "decision": "snooze", "until": "2999-01-01"}).encode()]
    (tmp_path / "decisions.jsonl").write_bytes(b"\n".join(good) + b"\n")

    ledger = publish(tmp_path, render)

    assert "**Incomplete:** 1 line(s) of decisions.jsonl are not UTF-8" in ledger
    assert "closed by you (1)" in ledger and "Snoozed (1)" in ledger  # the decisions around it were read
    (tmp_path / "decisions.jsonl").write_bytes(b"\n".join([good[0], good[2]]) + b"\n")
    assert "not UTF-8" not in publish(tmp_path, render)


@pytest.mark.parametrize("until", ["next week", "2026-13-01", 123, ["2999-01-01"], None],
                         ids=["words", "no-such-month", "a-number", "a-list", "missing"])
def test_a_damaged_snooze_time_shows_the_item_and_says_so(tmp_path, render, until):
    put_item(tmp_path, "s:one")
    entry = {"id": "s:one", "decision": "snooze"}
    if until is not None:
        entry["until"] = until
    (tmp_path / "decisions.jsonl").write_text(json.dumps(entry) + "\n")

    ledger = publish(tmp_path, render)

    assert "the snooze time for `s:one` in decisions.jsonl could not be read" in ledger
    assert "snoozed until" not in ledger and "`s:one`" in ledger  # shown again, not hidden for good


def test_a_damaged_time_on_a_snooze_does_not_stop_the_list(tmp_path, render):
    put_item(tmp_path, "s:one")
    opened = publish(tmp_path, render)
    tick(tmp_path, opened, "s:one")
    (tmp_path / "decisions.jsonl").write_text(json.dumps(
        {"id": "s:one", "decision": "snooze", "at": "whenever", "until": "2999-01-01"}) + "\n")

    ledger = publish(tmp_path, render)

    assert "the time the snooze for `s:one` was made in decisions.jsonl could not be read" in ledger
    assert decisions(tmp_path)["s:one"]["decision"] == "snooze"  # the tick does not undo it on a guess


def test_a_snooze_until_the_far_future_does_not_stop_the_list(tmp_path, render):
    put_item(tmp_path, "s:one")
    (tmp_path / "decisions.jsonl").write_text(json.dumps(
        {"id": "s:one", "decision": "snooze", "until": "9999-12-31T23:00:00-10:00"}) + "\n")

    ledger = publish(tmp_path, render)

    assert "Snoozed (1)" in ledger and "could not be read" not in ledger


def parsed(tmp_path):
    entries = []
    for line in (tmp_path / "decisions.jsonl").read_text().splitlines():
        try:
            entries.append(json.loads(line))
        except ValueError:
            pass
    return entries


def test_a_full_disk_does_not_replace_the_ledger_with_a_cut_off_one(tmp_path, render, monkeypatch):
    put_item(tmp_path, "s:one")
    before = publish(tmp_path, render)
    real_open = open

    class Full:
        def __init__(self, path):
            self.file = real_open(path, "w")

        def write(self, text):
            self.file.write(text[:10])
            return len(text)

        def close(self):
            self.file.close()
            raise OSError(28, "No space left on device")

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.close()

        def __del__(self):
            self.close()

    monkeypatch.setattr(render, "open", lambda path, mode="r", *a, **k: Full(path)
                        if str(path).endswith("LEDGER.md.tmp") else real_open(path, mode, *a, **k), raising=False)
    with pytest.raises(OSError):
        render.main()
    assert (tmp_path / "LEDGER.md").read_text() == before


def test_a_gap_note_that_cannot_be_read_does_not_stop_the_render(tmp_path, render):
    (render.STATE / "gap-sync.txt").mkdir()
    (render.STATE / "gap-t3.txt").write_bytes(b"cut off \xff")

    render.main()

    ledger = (render.DATA / "LEDGER.md").read_text()
    assert "the note gap-sync.txt cannot be read" in ledger and "cut off" in ledger
