"""skills/<name>/ must be exactly what sync.sh builds from tools/<name>/ (`sync.sh --check`).

The convo copy drifted twice: a fix made in tools/convo never reached the shipped skill. Each case runs in a temp copy
of the repo pieces sync.sh reads, so nothing in the real tree is touched.
"""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


class SkillParity(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name)
        shutil.copy(REPO / "sync.sh", self.repo / "sync.sh")
        for d in ("tools", "lib", "skills"):
            shutil.copytree(REPO / d, self.repo / d, ignore=shutil.ignore_patterns("__pycache__", "node_modules"))

    def tearDown(self):
        self.tmp.cleanup()

    def check(self):
        return subprocess.run(["bash", str(self.repo / "sync.sh"), "--check"], capture_output=True, text=True)

    def test_the_committed_skill_copies_match_what_sync_builds(self):
        r = self.check()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_a_skill_copy_that_differs_from_its_tool_fails_and_is_named(self):
        script = self.repo / "skills/convo/scripts/convo"
        script.write_text(script.read_text() + "\n# drifted\n")
        r = self.check()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("skills/convo/scripts/convo", r.stdout + r.stderr)

    def test_a_tool_fix_that_was_never_synced_fails(self):
        tool = self.repo / "tools/convo/SKILL.md"
        tool.write_text(tool.read_text() + "\nnew line\n")
        r = self.check()
        self.assertNotEqual(r.returncode, 0)

    def test_check_leaves_the_skill_folders_as_they_were(self):
        script = self.repo / "skills/convo/scripts/convo"
        script.write_text("drifted\n")
        self.check()
        self.assertEqual(script.read_text(), "drifted\n")


if __name__ == "__main__":
    unittest.main()
