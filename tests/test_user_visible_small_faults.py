"""Offline user-visible checks for decisions, display time, timer and README."""

import datetime as dt
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]


def load_tool(relative, name):
    loader = importlib.machinery.SourceFileLoader(name, str(ROOT / relative))
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    loader.exec_module(module)
    return module


def test_snooze_writes_the_requested_number_of_days(tmp_path, monkeypatch):
    cli = load_tool("tools/unfinished/unfinished", "fixture_unfinished_snooze")
    (tmp_path / "ledger.jsonl").write_text(json.dumps({"id": "fixture-item", "title": "A task"}) + "\n")

    class Frozen(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 2, 2, 12, tzinfo=dt.timezone.utc)

    monkeypatch.setattr(cli, "dt", SimpleNamespace(datetime=Frozen, timedelta=dt.timedelta))
    cli._decide(SimpleNamespace(DATA=tmp_path), "fixture-item", "snooze", ["3d"])
    decision = json.loads((tmp_path / "decisions.jsonl").read_text())
    assert dt.datetime.fromisoformat(decision["until"]) - dt.datetime.fromisoformat(
        decision["at"]
    ) == dt.timedelta(days=3)


def test_short_timestamp_is_in_the_readers_local_zone():
    if not hasattr(time, "tzset"):
        pytest.skip("tzset unavailable")
    cli = load_tool("tools/convo/convo", "fixture_convo_timezone")
    old = os.environ.get("TZ")
    try:
        os.environ["TZ"] = "EST5"
        time.tzset()
        assert cli._short_ts("2026-02-02T01:05:00Z") == "2026-02-01 20:05"
    finally:
        if old is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = old
        time.tzset()


def test_unfinished_timer_runs_the_next_day_not_next_month():
    binary = shutil.which("systemd-analyze")
    if not binary:
        pytest.skip("systemd calendar parser not installed")
    text = (ROOT / "tools/unfinished/systemd/unfinished.timer").read_text()
    event = re.search(r"^OnCalendar=(.*)$", text, re.M).group(1)
    run = subprocess.run(
        [binary, "calendar", "--base-time=2026-02-02 06:00:00 UTC", event + " UTC"],
        env={**os.environ, "LC_ALL": "C", "TZ": "UTC"},
        capture_output=True,
        text=True,
        check=True,
    )
    assert "2026-02-03 05:30:00" in run.stdout, run.stdout


def test_front_page_picture_sources_exist_in_both_color_schemes():
    text = (ROOT / "README.md").read_text()
    paths = re.findall(r'<(?:source|img)\b[^>]*?\b(?:srcset|src)="([^"]+)"', text)
    assert len(paths) >= 2, "front-page picture should have dark and light sources"
    for path in paths:
        assert (ROOT / path).is_file(), f"front-page image is missing: {path}"
