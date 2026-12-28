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


if __name__ == "__main__":
    unittest.main()
