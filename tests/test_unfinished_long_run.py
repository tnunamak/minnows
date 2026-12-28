"""What months of nightly use do to `unfinished`: the run goes on, and nothing a person typed is lost."""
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


def run_nightly(tmp_path, monkeypatch, sync_exit, sync_stdout, failing_scripts=()):
    cli = load("unfinished_cli", ROOT / "tools" / "unfinished" / "unfinished")
    cfg = config(tmp_path)
    monkeypatch.setattr(cli, "_cfg", lambda: cfg)
    ran = []

    def fake_run(argv, check=False, **kwargs):
        name = Path(argv[1]).name if argv[0] == sys.executable else argv[0]
        ran.append(name)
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


def t3_ingest(tmp_path, monkeypatch, shell_threads, shown, enabled=True):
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
        elif "inspect" in argv:
            output = {"runtime": {"environmentId": "fixture"}}
        else:
            output = {"threads": shell_threads, "projects": []}
        return subprocess.CompletedProcess(argv, 0, json.dumps(output), "")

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
], ids=["wrapper", "messages"])
def test_t3_threads_that_cannot_be_read_are_counted_in_the_ledger(tmp_path, monkeypatch, answer):
    threads = [thread("one"), thread("two")]

    assert "1 of 2 recent T3 threads could not be read" in t3_ingest(
        tmp_path, monkeypatch, threads, {"one": GOOD, "two": answer})
    assert t3_ingest(tmp_path, monkeypatch, threads, {"one": GOOD, "two": GOOD}) == ""


def test_renamed_t3_activity_times_are_reported(tmp_path, monkeypatch):
    renamed = [{key: value for key, value in thread("one").items() if key != "latestRunCompletedAt"}]

    assert "new replies in T3 threads may be missed" in t3_ingest(tmp_path, monkeypatch, renamed, {"one": GOOD})
    assert t3_ingest(tmp_path, monkeypatch, renamed, {"one": GOOD}, enabled=False) == ""
    assert t3_ingest(tmp_path, monkeypatch, [thread("one")], {"one": GOOD}) == ""  # present, never run: no warning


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
            if self.file.closed:
                return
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


def re_extract(tmp_path, *items):
    """A new turn on the thread: the old rows go, and the model words its actions afresh."""
    drop_items(tmp_path)
    for ident, title in items:
        put_item(tmp_path, ident, title=title)


@pytest.mark.parametrize("renders_before_the_tick_is_saved", [0, 2])
def test_a_tick_stays_when_the_thread_gets_a_new_turn(tmp_path, render, renders_before_the_tick_is_saved):
    put_item(tmp_path, "s:old", title="rotate the database password")
    opened = publish(tmp_path, render)
    re_extract(tmp_path, ("s:new", "rotate the DB password"))
    for _ in range(renders_before_the_tick_is_saved):
        publish(tmp_path, render)
    tick(tmp_path, opened, "s:old")
    text = publish(tmp_path, render)
    assert decisions(tmp_path)["s:new"]["decision"] == "done"
    assert "[ ] rotate the DB password" not in text


def test_a_decision_stays_through_later_turns_and_a_quote_that_left_for_a_while(tmp_path, render):
    cli = load("unfinished_cli_carry", ROOT / "tools" / "unfinished" / "unfinished")
    put_item(tmp_path, "s:old")
    publish(tmp_path, render)
    cli._decide(config(tmp_path), "s:old", "snooze", ["7d"])
    until = decisions(tmp_path)["s:old"]["until"]
    drop_items(tmp_path)
    publish(tmp_path, render)
    publish(tmp_path, render)
    re_extract(tmp_path, ("s:two", "rotate it"))
    publish(tmp_path, render)
    re_extract(tmp_path, ("s:three", "rotate that password"))
    publish(tmp_path, render)
    assert [decisions(tmp_path)[i]["until"] for i in ("s:two", "s:three")] == [until, until]


def test_one_decision_covers_one_item_when_two_share_a_quote(tmp_path, render):
    put_item(tmp_path, "s:rotate", title="rotate the password")
    put_item(tmp_path, "s:delete", title="delete the old key")
    opened = publish(tmp_path, render)
    tick(tmp_path, opened, "s:delete")
    publish(tmp_path, render)
    re_extract(tmp_path, ("s:rotate2", "rotate the password now"), ("s:delete2", "delete that old key"))
    publish(tmp_path, render)
    assert set(decisions(tmp_path)) == {"s:delete", "s:delete2"}


def test_another_quote_or_thread_takes_no_decision(tmp_path, render):
    put_item(tmp_path, "s:old")
    opened = publish(tmp_path, render)
    tick(tmp_path, opened, "s:old")
    publish(tmp_path, render)
    drop_items(tmp_path)
    put_item(tmp_path, "s:quote", quote="we must also delete the logs")
    put_item(tmp_path, "s:thread", seg="t3-b")
    publish(tmp_path, render)
    assert set(decisions(tmp_path)) == {"s:old"}


def test_the_ledger_from_before_this_version_still_carries_a_decision(tmp_path, render):
    put_item(tmp_path, "s:new")
    (tmp_path / "ledger.jsonl").write_text(json.dumps(
        {"id": "s:old", "seg_id": "t3-a", "quote": "We must rotate the  password", "title": "rotate"}) + "\n")
    (tmp_path / "decisions.jsonl").write_text(json.dumps(
        {"id": "s:old", "decision": "drop", "at": "2026-01-01T00:00:00+00:00"}) + "\n")
    publish(tmp_path, render)
    assert decisions(tmp_path)["s:new"]["decision"] == "drop"
