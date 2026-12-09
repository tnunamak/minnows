"""skills/<name>/ must be exactly what sync.sh builds from tools/<name>/ (`sync.sh --check`).

The convo copy drifted twice: a fix made in tools/convo never reached the shipped skill. One case checks the real
checkout (--check writes nothing there); the rest run in a tiny temp repo, so each stays fast and isolated.
"""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def sync(repo, *args):
    return subprocess.run(["bash", str(repo / "sync.sh"), *args], capture_output=True, text=True)


class RealCheckout(unittest.TestCase):
    def test_the_committed_skill_copies_match_what_sync_builds(self):
        r = sync(REPO, "--check")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name)
        shutil.copy(REPO / "sync.sh", self.repo / "sync.sh")
        (self.repo / "lib").mkdir()
        (self.repo / "lib/shared.py").write_text("X = 1\n")
        tool = self.repo / "tools/foo"
        tool.mkdir(parents=True)
        (tool / "SKILL.md").write_text("# foo\n")
        (tool / "foo").write_text("#!/usr/bin/env python3\nprint('foo')\n")
        (tool / "foo").chmod(0o755)
        r = sync(self.repo)  # build skills/ the way a contributor does
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.script = self.repo / "skills/foo/scripts/foo"

    def tearDown(self):
        self.tmp.cleanup()

    def check(self):
        return sync(self.repo, "--check")

    def assertFails(self, *named):
        r = self.check()
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        for text in named:
            self.assertIn(text, r.stdout + r.stderr)
        return r

    def test_a_clean_tree_passes(self):
        r = self.check()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_a_drifted_skill_file_fails_and_is_named(self):
        self.script.write_text(self.script.read_text() + "# drifted\n")
        self.assertFails("skills/foo/scripts/foo")

    def test_a_tool_edit_that_was_never_synced_fails(self):
        tool = self.repo / "tools/foo/SKILL.md"
        tool.write_text(tool.read_text() + "new line\n")
        self.assertFails()

    def test_a_missing_and_an_extra_skill_file_fail(self):
        self.script.unlink()
        self.assertFails("foo")
        sync(self.repo)
        (self.repo / "skills/foo/extra.md").write_text("stray\n")
        self.assertFails("extra.md")

    def test_a_lost_executable_bit_fails_and_is_named(self):
        self.script.chmod(0o644)  # contents identical; only the mode differs
        self.assertFails("skills/foo/scripts/foo")

    def test_a_skill_dir_no_tool_generates_is_reported_with_the_git_rm_fix(self):
        (self.repo / "skills/old").mkdir()
        (self.repo / "skills/old/SKILL.md").write_text("# retired\n")
        self.assertFails("git rm -r skills/old")
        sync(self.repo)  # plain sync leaves it alone
        self.assertTrue((self.repo / "skills/old/SKILL.md").exists())

    def test_check_leaves_the_skill_folders_as_they_were(self):
        self.script.write_text("drifted\n")
        self.check()
        self.assertEqual(self.script.read_text(), "drifted\n")


if __name__ == "__main__":
    unittest.main()
