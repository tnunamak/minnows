"""Exercise only the installer PATH message, never the installer itself."""
from pathlib import Path
import re
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]

def read(path):
    return (ROOT / path).read_text()

class InstallNoticeTests(unittest.TestCase):
    def notice(self, path):
        source = read("install.sh")
        block = re.search(r"(?ms)^# BEGIN PATH notice\n(.*?)^# END PATH notice$", source)
        # Historical baseline: the old unconditional message is itself safe to run.
        command = block[1] if block else re.search(r'(?m)^echo "Note: ~/\.local/bin must be on .*$', source)[0]
        return subprocess.check_output(
            ["/bin/bash", "-c", command],
            env={"HOME": "/invented/home", "PATH": path}, text=True)

    def test_missing_path_prints_the_export_and_start_file(self):
        for path in ("", "/bin:/invented/home/.local/bin-other", "/bin"):
            with self.subTest(path=path):
                message = self.notice(path)
                self.assertIn('export PATH="$HOME/.local/bin:$PATH"', message)
                self.assertIn("shell's start file", message)

    def test_existing_path_entry_needs_no_message(self):
        for path in ("/invented/home/.local/bin:/bin", "/bin:/invented/home/.local/bin", "/invented/home/.local/bin", "/bin:/invented/home/.local/bin/"):
            with self.subTest(path=path):
                self.assertEqual(self.notice(path), "")

    def test_readme_describes_prerequisites_path_and_xdg_default(self):
        page = read("README.md")
        before_data = page.split("## Data packs")[0]
        for program in ("git", "bash", "python3", "curl", "jq"):
            self.assertIn(program, before_data)
        self.assertIn("git clone https://github.com/tnunamak/minnows.git", before_data)
        self.assertIn("cd minnows", before_data)
        self.assertIn('export PATH="$HOME/.local/bin:$PATH"', page)
        self.assertIn('${XDG_DATA_HOME:-$HOME/.local/share}/minnows-data', page)

if __name__ == "__main__":
    unittest.main()
