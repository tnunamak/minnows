import importlib.machinery
import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


REPO = Path(__file__).parents[1]
SCRIPT = REPO / "tools" / "uncompact" / "uncompact"
VENDORED_SCRIPT = REPO / "skills" / "uncompact" / "scripts" / "uncompact"


def load_cli(script, name):
    loader = importlib.machinery.SourceFileLoader(name, str(script))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


@pytest.mark.parametrize("script", [SCRIPT, VENDORED_SCRIPT], ids=["tool", "vendored-skill"])
@pytest.mark.parametrize("compressed", [False, True])
@pytest.mark.parametrize("ending", ["", "\n"])
def test_jsonl_unicode_separators_are_not_record_delimiters(tmp_path, monkeypatch, script, compressed, ending):
    uncompact = load_cli(script, "uncompact_jsonl_delimiters")
    records = [{"text": "first\u2028second\u2029third"}, {"text": "plain"}]
    encoded = [json.dumps(record, ensure_ascii=False) for record in records]
    raw = "\n".join(encoded) + ending
    if compressed:
        path = tmp_path / "fixture.jsonl.zst"
        # No compressor/decompressor process or real inputs: supply fictional decoded bytes.
        monkeypatch.setattr(uncompact.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(stdout=raw.encode("utf-8")))
    else:
        path = tmp_path / "fixture.jsonl"
        path.write_text(raw, encoding="utf-8")

    lines = uncompact.read_session_lines(path)
    assert lines == [encoded[0] + "\n", encoded[1] + ending]
    assert [json.loads(line) for line in lines] == records


@pytest.mark.parametrize("script", [SCRIPT, VENDORED_SCRIPT], ids=["tool", "vendored-skill"])
def test_keyboard_interrupt_does_not_publish_partial_session(tmp_path, monkeypatch, script):
    uncompact = load_cli(script, f"uncompact_{script.parent.name}")
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    source = project_dir / ("a" * 36 + ".jsonl")
    lines = [
        json.dumps({"sessionId": source.stem, "type": "user", "message": {"content": "one"}}),
        json.dumps({"sessionId": source.stem, "type": "assistant", "message": {"content": "two"}}),
    ]
    real_dumps = uncompact.json.dumps
    calls = 0

    def interrupt_after_first_row(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise KeyboardInterrupt
        return real_dumps(*args, **kwargs)

    monkeypatch.setattr(uncompact.json, "dumps", interrupt_after_first_row)

    with pytest.raises(KeyboardInterrupt):
        uncompact.create_recovered_session(source, project_dir, 2, lines)

    assert list(project_dir.glob("*.jsonl")) == []
    assert list(project_dir.glob(".*.tmp")) == []


@pytest.mark.parametrize("script", [SCRIPT, VENDORED_SCRIPT], ids=["tool", "vendored-skill"])
def test_a_killed_run_leaves_no_session_behind(tmp_path, script):
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    source = project_dir / ("a" * 36 + ".jsonl")
    source.write_text("{}\n")
    lines = [json.dumps({"type": "user", "message": {"content": "x" * 100_000}})] * 2
    program = """
import importlib.machinery, json, os, sys
from pathlib import Path
script, source, lines = sys.argv[1], Path(sys.argv[2]), json.loads(sys.stdin.read())
uncompact = importlib.machinery.SourceFileLoader("uncompact_killed", script).load_module()
real_dumps, calls = uncompact.json.dumps, []
def die_on_the_second_row(*args, **kwargs):
    calls.append(1)
    if len(calls) == 2:
        os._exit(9)
    return real_dumps(*args, **kwargs)
uncompact.json.dumps = die_on_the_second_row
uncompact.create_recovered_session(source, source.parent, 2, lines)
"""

    run = subprocess.run([sys.executable, "-c", program, str(script), str(source)], input=json.dumps(lines),
                         text=True, capture_output=True)

    assert run.returncode == 9, run.stderr
    assert list(project_dir.glob("*.jsonl")) == [source]  # nothing that --find or --resume would pick up


def test_completed_recovery_publishes_rewritten_session(tmp_path):
    uncompact = load_cli(SCRIPT, "uncompact_complete_test")
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    source = project_dir / ("b" * 36 + ".jsonl")
    lines = [json.dumps({"sessionId": source.stem, "type": "user", "message": {"content": "resume"}})]

    recovered_id = uncompact.create_recovered_session(source, project_dir, 1, lines)

    recovered = project_dir / f"{recovered_id}.jsonl"
    assert recovered.is_file()
    assert json.loads(recovered.read_text()) == {
        "sessionId": recovered_id, "type": "user", "message": {"content": "resume"},
    }
    assert list(project_dir.glob(".*.tmp")) == []


# --- compressed (X.jsonl.zst) sessions --------------------------------------------------------

SID = "c" * 36


def compacted_lines(session_id=SID):
    marker = load_cli(SCRIPT, "uncompact_marker").cs.COMPACTION_MARKER
    return [
        {"sessionId": session_id, "type": "user", "message": {"content": "before the compaction"}},
        {"sessionId": session_id, "type": "assistant", "message": {"content": "last real reply"}},
        {"sessionId": session_id, "type": "user", "isCompactSummary": True,
         "message": {"content": f"{marker} summary"}},
    ]


def write_log(path, rows, compress=False):
    import shutil
    import subprocess
    if not compress:
        path.write_text("".join(json.dumps(r) + "\n" for r in rows))
        return
    if not shutil.which("zstd"):
        pytest.skip("zstd CLI needed to make the fixture")
    raw = "".join(json.dumps(r) + "\n" for r in rows).encode()
    path.write_bytes(subprocess.run(["zstd", "-q", "-c"], input=raw, capture_output=True, check=True).stdout)


def run_main(uncompact, monkeypatch, roots, *argv):
    monkeypatch.setattr(uncompact.cs, "claude_project_roots", lambda: roots)
    monkeypatch.setattr("sys.argv", ["uncompact", *argv])
    uncompact.main()


@pytest.mark.parametrize("script", [SCRIPT, VENDORED_SCRIPT], ids=["tool", "vendored-skill"])
def test_zst_session_round_trips_into_a_plain_recovered_session(tmp_path, monkeypatch, capsys, script):
    uncompact = load_cli(script, f"uncompact_zst_{script.parent.name}")
    root = tmp_path / "projects"
    project_dir = root / "-work-proj"
    project_dir.mkdir(parents=True)
    write_log(project_dir / f"{SID}.jsonl.zst", compacted_lines(), compress=True)

    run_main(uncompact, monkeypatch, [root], SID)

    out = capsys.readouterr().out
    new_id = out.split("Recovered session created: ")[1].split()[0]
    recovered = [json.loads(line) for line in (project_dir / f"{new_id}.jsonl").read_text().splitlines()]
    assert [r["message"]["content"] for r in recovered] == ["before the compaction", "last real reply"]
    assert {r["sessionId"] for r in recovered} == {new_id}


def test_truncated_zst_exits_and_writes_no_output_file(tmp_path, monkeypatch, capsys):
    uncompact = load_cli(SCRIPT, "uncompact_zst_trunc")
    root = tmp_path / "projects"
    project_dir = root / "-work-proj"
    project_dir.mkdir(parents=True)
    zst = project_dir / f"{SID}.jsonl.zst"
    write_log(zst, compacted_lines() * 200, compress=True)
    zst.write_bytes(zst.read_bytes()[:-12])

    with pytest.raises(SystemExit) as exited:
        run_main(uncompact, monkeypatch, [root], SID)

    assert "cannot decompress" in str(exited.value) and "zstd exit" in str(exited.value)
    assert [p.name for p in project_dir.iterdir()] == [zst.name]


def test_live_jsonl_beats_a_compressed_copy_in_an_earlier_directory(tmp_path, monkeypatch, capsys):
    uncompact = load_cli(SCRIPT, "uncompact_shadow")
    root = tmp_path / "projects"
    stale_dir, live_dir = root / "-a-stale", root / "-b-live"
    stale_dir.mkdir(parents=True)
    live_dir.mkdir(parents=True)
    write_log(stale_dir / f"{SID}.jsonl.zst", compacted_lines()[:2], compress=True)  # no boundary
    write_log(live_dir / f"{SID}.jsonl", compacted_lines())
    monkeypatch.setattr(uncompact.cs, "claude_project_roots", lambda: [root])
    # iterdir order is arbitrary; force the stale directory to be visited first.
    real_iterdir = Path.iterdir
    monkeypatch.setattr(Path, "iterdir",
                        lambda self: iter(sorted(real_iterdir(self))) if self == root else real_iterdir(self))

    project_dir, path = uncompact.find_session_file(SID)

    assert (project_dir, path) == (live_dir, live_dir / f"{SID}.jsonl")


@pytest.mark.parametrize("go_back,expected", [(1, "third"), (3, "first")])
def test_three_compactions_recover_counting_back_from_newest(
    tmp_path, monkeypatch, capsys, go_back, expected
):
    uncompact = load_cli(SCRIPT, "uncompact_three_boundaries")
    root = tmp_path / "projects"
    project = root / "-fixture"
    project.mkdir(parents=True)
    rows = []
    for name in ("first", "second", "third"):
        rows.extend(
            [
                {"sessionId": SID, "type": "user", "message": {"content": f"request {name}"}},
                {"sessionId": SID, "type": "assistant", "message": {"content": f"answer {name}"}},
                {
                    "sessionId": SID,
                    "type": "user",
                    "isCompactSummary": True,
                    "message": {"content": f"{uncompact.cs.COMPACTION_MARKER} summary"},
                },
            ]
        )
    write_log(project / f"{SID}.jsonl", rows)
    run_main(uncompact, monkeypatch, [root], SID, "--go-back", str(go_back))
    out = capsys.readouterr().out
    recovered = out.split("Recovered session created: ")[1].split()[0]
    lines = [json.loads(line) for line in (project / f"{recovered}.jsonl").read_text().splitlines()]
    assert lines[-1]["message"]["content"] == f"answer {expected}"


# --- what counts as a compaction ----------------------------------------------------------------

def said(role, content, **extra):
    return {"sessionId": SID, "type": role, "message": {"content": content}, **extra}


RECORD = {"sessionId": SID, "type": "system", "subtype": "compact_boundary"}


def recover(tmp_path, monkeypatch, capsys, rows):
    """(stdout, stderr, contents of the recovered session or None) for `uncompact SID`."""
    uncompact = load_cli(SCRIPT, "uncompact_detection")
    project = tmp_path / "projects" / "-fixture"
    project.mkdir(parents=True)
    write_log(project / f"{SID}.jsonl", rows)
    try:
        run_main(uncompact, monkeypatch, [tmp_path / "projects"], SID)
    except SystemExit:
        pass
    out, err = capsys.readouterr()
    new = [p for p in project.iterdir() if p.stem != SID]
    return out, err, [json.loads(line)["message"]["content"] for line in new[0].read_text().splitlines()] if new else None


@pytest.mark.parametrize("summary", [
    [{"type": "text", "text": "This session is being continued from a previous conversation. Summary:"}],
    "Summary of the work so far, in other words.",
], ids=["list-of-blocks", "other-wording"])
def test_a_flagged_summary_is_a_compaction_whatever_its_text_looks_like(tmp_path, monkeypatch, capsys, summary):
    rows = [said("user", "request"), said("assistant", "answer"), RECORD,
            said("user", summary, isCompactSummary=True), said("user", "after"), said("assistant", "later")]

    out, err, recovered = recover(tmp_path, monkeypatch, capsys, rows)

    assert recovered == ["request", "answer"], out + err
    assert err == ""


def test_a_quoted_summary_phrase_is_not_a_compaction(tmp_path, monkeypatch, capsys):
    rows = [said("user", "request"), said("assistant", "answer"),
            said("user", "why does it say it was continued from a previous conversation?"),
            said("assistant", "because of a compaction")]

    out, err, recovered = recover(tmp_path, monkeypatch, capsys, rows)

    assert recovered is None, recovered
    assert "never been compacted" in out


def test_a_compaction_record_without_a_known_summary_is_reported(tmp_path, monkeypatch, capsys):
    rows = [said("user", "request"), said("assistant", "answer"), RECORD,
            said("user", "a summary that carries no flag"), said("assistant", "later")]

    out, err, recovered = recover(tmp_path, monkeypatch, capsys, rows)

    assert recovered is None
    assert "1 compaction(s)" in err, out + err
    assert "never been compacted" not in out


OPENING = "This session is being continued from a previous conversation that ran out of context."


@pytest.mark.parametrize("before,summary", [
    ([], OPENING),
    ([], "continued from a previous conversation summary"),
    ([], [{"type": "text", "text": OPENING}]),
    ([], [{"type": "text", "text": ""}, {"type": "text", "text": OPENING}]),
    ([], [{"type": "text", "text": " \n"}, {"type": "text", "text": OPENING}]),
    ([], [{"type": "tool_result", "content": "done"}, {"type": "text", "text": OPENING}]),
    ([RECORD], OPENING),  # one compaction, so counted once
], ids=["full-opening", "short-opening", "list-of-blocks", "after-empty-text", "after-blank-text", "after-tool-result", "with-record"])
def test_a_summary_without_the_flag_is_reported_and_not_listed(tmp_path, monkeypatch, capsys, before, summary):
    uncompact = load_cli(SCRIPT, "uncompact_unflagged")
    project = tmp_path / "projects" / "-fixture"
    project.mkdir(parents=True)
    write_log(project / f"{SID}.jsonl", [said("user", "request"), said("assistant", "answer"), *before,
                                         said("user", summary), said("assistant", "later")])

    with pytest.raises(SystemExit) as stopped:
        run_main(uncompact, monkeypatch, [tmp_path / "projects"], SID, "--list")

    out, err = capsys.readouterr()
    assert stopped.value.code == 1, out + err
    assert "1 compaction(s) in this session are in a form that this tool does not recognize" in err
    assert out == ""


def test_a_summary_row_with_plain_text_as_its_message_is_counted():
    row = json.dumps({"type": "user", "message": OPENING})

    assert load_cli(SCRIPT, "uncompact_plain_message").cs.parse_boundaries([row]) == ([], 1)


# --- malformed rows and side conversations ------------------------------------------------------

def test_malformed_rows_do_not_end_recovery_with_a_traceback(tmp_path, monkeypatch, capsys):
    uncompact = load_cli(SCRIPT, "uncompact_malformed")
    project = tmp_path / "projects" / "-fixture"
    project.mkdir(parents=True)
    rows = [
        [],  # a row that is not an object at all
        said("user", "request"),
        said("assistant", [{"type": "text", "text": "main answer"}]),
        {"sessionId": SID, "type": "assistant", "timestamp": "2026-08-01T00:00:03Z",
         "isSidechain": False, "message": None},
        {"sessionId": SID, "type": "user", "timestamp": "2026-08-01T00:00:04Z",
         "isSidechain": False, "message": None},
        RECORD,
        said("user", OPENING, isCompactSummary=True),
    ]
    write_log(project / f"{SID}.jsonl", rows)

    run_main(uncompact, monkeypatch, [tmp_path / "projects"], SID)

    out, err = capsys.readouterr()
    assert 'Last context: "main answer"' in out, out + err
    assert "3 malformed log row(s)" in err
    new_id = out.split("Recovered session created: ")[1].split()[0]
    recovered = [json.loads(line) for line in (project / f"{new_id}.jsonl").read_text().splitlines()]
    assert recovered[-1]["message"]["content"] == [{"type": "text", "text": "main answer"}]


def test_the_snippet_and_last_real_message_never_come_from_a_side_conversation(
        tmp_path, monkeypatch, capsys):
    side = {"isSidechain": True, "agentId": "cafef00d1", "timestamp": "2026-08-01T00:00:02Z"}
    rows = [
        said("user", "request"),
        said("assistant", [{"type": "text", "text": "main answer"}]),
        said("assistant", [{"type": "text", "text": "side answer"}], **side),
        said("user", "side prompt", **side),
        RECORD,
        said("user", OPENING, isCompactSummary=True),
    ]

    out, err, recovered = recover(tmp_path, monkeypatch, capsys, rows)

    assert recovered == ["request", [{"type": "text", "text": "main answer"}]], out + err
    assert 'Last context: "main answer"' in out, out + err
    assert "side" not in out, out + err


def test_trimming_trailing_noise_skips_malformed_and_side_rows():
    uncompact = load_cli(SCRIPT, "uncompact_trim_malformed")
    lines = [json.dumps(row) for row in [
        said("assistant", [{"type": "text", "text": "main answer"}]),
        said("assistant", [{"type": "text", "text": "side answer"}], isSidechain=True),
        [],
        {"sessionId": SID, "type": "user", "message": None},
    ]]

    assert uncompact.trim_trailing_noise(lines, len(lines)) == 1


def test_boundary_without_summary_is_not_consumed_by_a_later_summary():
    cs = load_cli(SCRIPT, "uncompact_unmatched_first").cs
    rows = [said("user", "first"), RECORD, said("assistant", "ordinary later answer"),
            said("user", OPENING, isCompactSummary=True)]
    boundaries, unmatched = cs.parse_boundaries([json.dumps(row) for row in rows])
    assert len(boundaries) == 1 and unmatched == 1


def test_adjacent_boundary_records_with_one_summary_count_once():
    cs = load_cli(SCRIPT, "uncompact_adjacent_boundaries").cs
    rows = [said("assistant", "answer"), RECORD, RECORD,
            said("user", OPENING, isCompactSummary=True)]
    boundaries, unmatched = cs.parse_boundaries([json.dumps(row) for row in rows])
    assert len(boundaries) == 1 and unmatched == 0


def test_string_false_is_not_a_compaction_flag():
    cs = load_cli(SCRIPT, "uncompact_flag_type").cs
    rows = [said("user", "ordinary text", isCompactSummary="false")]
    assert cs.parse_boundaries([json.dumps(row) for row in rows]) == ([], 0)


def test_quoted_opening_is_not_a_summary_after_a_record():
    cs = load_cli(SCRIPT, "uncompact_quoted_opening").cs
    rows = [said("assistant", "answer"), RECORD, said("user", '"' + OPENING + '"')]
    assert cs.parse_boundaries([json.dumps(row) for row in rows]) == ([], 1)


def test_malformed_row_count_includes_syntax_nonobject_and_null_message():
    cs = load_cli(SCRIPT, "uncompact_malformed_count").cs
    lines = ["not json", "[]", json.dumps({"type": "user", "message": None, "isCompactSummary": True}),
             json.dumps(said("assistant", "ordinary"))]
    assert cs.malformed_log_rows(lines) == 3
    assert cs.parse_boundaries(lines) == ([], 0)
