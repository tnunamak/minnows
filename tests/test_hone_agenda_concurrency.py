"""Exercise the offline Node agenda race in the normal pytest discovery suite."""

from pathlib import Path
import subprocess


def test_hone_agenda_same_publication_is_single_admission():
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        ["node", "--test", "tools/hone/lib/agenda-concurrency.test.mjs"],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "same publication ID invokes the provider once and then replays the receipt" in result.stdout
