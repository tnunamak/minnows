"""`hone`'s lane self-test, started from a folder whose name a URL would escape."""
import shutil
import subprocess
from pathlib import Path

HONE = Path(__file__).resolve().parents[1] / "tools" / "hone"


def test_a_folder_with_spaces_accents_or_a_link_still_runs_the_self_test(tmp_path):
    copy = tmp_path / "my tools é" / "hone"
    shutil.copytree(HONE, copy, ignore=shutil.ignore_patterns("node_modules"))
    link = tmp_path / "linked"
    link.symlink_to(copy)

    for node_args in ([], ["--preserve-symlinks-main"]):
        result = subprocess.run(["node", *node_args, str(link / "lib" / "test-lane.mjs")],
                                capture_output=True, text=True, timeout=600)

        # Only that it ran: before, it printed nothing and reported success.
        assert "hone lane --self-test:" in result.stdout, (node_args, result.returncode, result.stderr[-2000:])
