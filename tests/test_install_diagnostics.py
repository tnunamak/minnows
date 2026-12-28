"""Pure diagnostic fixtures: never run install or download code."""

from pathlib import Path
import re
import shlex
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]


class InstallerDiagnosticTests(unittest.TestCase):
    def test_data_home_notice_is_copyable_with_spaces(self):
        source = (ROOT / "install.sh").read_text()
        line = re.search(r"(?m)^(?:echo|printf) .*Data: .*export DATA_PACKS_HOME=.*$", source)
        self.assertIsNotNone(line)
        # Only the one notice line runs, never the setup/installation.
        data = "/invented/home/space folder/minnows-data"
        output = subprocess.check_output(["/bin/bash", "-c", line[0]],
                                         env={"DATA_HOME": data}, text=True)
        command = output.split("(export ", 1)[1].rstrip().removesuffix(")")
        self.assertEqual(shlex.split(command), ["DATA_PACKS_HOME=" + data])

    def test_download_failure_diagnostic_does_not_suggest_release(self):
        source = (ROOT / "scripts/fetch-data-pack.sh").read_text()
        block = re.search(r'(?m)^if ! curl .*pack\.tar\.gz"; then\n((?:  echo .*\n)+)  exit 1$',
                          source)
        self.assertIsNotNone(block)
        # Exercise only the static echo lines with invented values. No curl,
        # tar, release, or filesystem command can run from this slice.
        result = subprocess.run(["/bin/bash", "-c", block[1]],
                                env={"PACK": "invented-pack", "TAG": "data-invented-pack-v1",
                                     "TARBALL": "https://example.invalid/invented.tar.gz"},
                                text=True, capture_output=True, check=True)
        self.assertIn("Download failed", result.stderr)
        self.assertIn("data-invented-pack-v1", result.stderr)
        self.assertIn("connection", result.stderr)
        self.assertIn("destination has not been changed", result.stderr)
        self.assertNotIn("release-data-pack.sh", result.stderr)


if __name__ == "__main__":
    unittest.main()
