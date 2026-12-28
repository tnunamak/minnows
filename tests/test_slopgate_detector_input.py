"""The free slopgate check, run the way a user runs it: a command over a draft."""

import json
import shutil
import subprocess
from pathlib import Path

DETECTOR = Path(__file__).resolve().parents[1] / "tools" / "slopgate" / "detector"
WEAK = "In the world of widgets, we have a game changer."


def check(tmp_path, draft, detector=DETECTOR):
    result = subprocess.run(
        ["node", str(detector / "cli.mjs"), "check", "--stdin", "--json"],
        input=draft.encode(), capture_output=True, timeout=60,
        env={"PATH": __import__("os").environ["PATH"], "HOME": str(tmp_path),
             "SLOPGATE_PATTERNS_PATH": str(tmp_path / "no-patterns.js")},
    )
    findings = json.loads(result.stdout)["findings"] if result.stdout.strip() else []
    return result.returncode, [(f["rule"], f["line"]) for f in findings]


def test_a_folder_with_spaces_accents_or_a_link_still_checks_the_draft(tmp_path):
    copy = tmp_path / "my tools é" / "detector"
    shutil.copytree(DETECTOR, copy)
    link = tmp_path / "linked"
    link.symlink_to(copy)
    for folder in (copy, link):
        code, found = check(tmp_path, WEAK, folder)
        assert code == 1
        assert ("game-changer", 1) in found
