"""skills/<name>/ must be exactly what sync.sh builds from tools/<name>/ (`sync.sh --check`).

The convo copy drifted twice: a fix made in tools/convo never reached the shipped skill. One case checks the real
checkout (--check writes nothing there); the rest run in a tiny temp repo, so each stays fast and isolated.
"""
import os
import shutil
import subprocess
import tempfile
import time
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
        shutil.copy(REPO / "install.sh", self.repo / "install.sh")
        helper = REPO / "scripts/checkout-lock.py"
        if helper.exists():
            (self.repo / "scripts").mkdir()
            shutil.copy(helper, self.repo / "scripts/checkout-lock.py")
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
        self.assertFails("git --literal-pathspecs rm -r -- skills/old")
        sync(self.repo)  # plain sync leaves it alone
        self.assertTrue((self.repo / "skills/old/SKILL.md").exists())

    def test_a_vendored_file_replaced_by_a_link_to_identical_data_fails(self):
        skill_md = self.repo / "skills/foo/SKILL.md"
        skill_md.unlink()
        skill_md.symlink_to(self.repo / "tools/foo/SKILL.md")  # same bytes, but not the file sync builds
        self.assertFails("SKILL.md")

    def test_a_link_in_place_of_a_directory_or_a_retargeted_link_fails(self):
        (self.repo / "tools/foo/references").mkdir()
        (self.repo / "tools/foo/references/a.md").write_text("a\n")
        sync(self.repo)
        shutil.rmtree(self.repo / "skills/foo/references")
        (self.repo / "skills/foo/references").symlink_to(self.repo / "tools/foo/references")
        self.assertFails("references")

    def test_filenames_with_newlines_are_compared_whole(self):
        # an executable reference file whose name has a newline: lost mode must be named, a clean copy must pass
        weird = "we\nird"
        (self.repo / "tools/foo/references").mkdir()
        (self.repo / "tools/foo/references" / weird).write_text("x\n")
        (self.repo / "tools/foo/references" / weird).chmod(0o755)
        sync(self.repo)
        r = self.check()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        (self.repo / "skills/foo/references" / weird).chmod(0o644)
        self.assertFails("Executable bit differs")

    def test_a_retired_skill_hint_quotes_the_path(self):
        (self.repo / "skills/old skill").mkdir()
        (self.repo / "skills/old skill/SKILL.md").write_text("# retired\n")
        r = self.assertFails()
        self.assertIn("git --literal-pathspecs rm -r -- skills/old\\ skill", r.stdout + r.stderr)

    def test_a_retired_skill_hint_removes_only_that_folder(self):
        # Git reads a path argument as a pattern: `git rm -r skills/old*` would also remove skills/older.
        for name in ("old*", "older"):
            (self.repo / "skills" / name).mkdir()
            (self.repo / "skills" / name / "SKILL.md").write_text("# retired\n")
        git = lambda *a: subprocess.run(["git", "-C", str(self.repo), *a], capture_output=True, text=True, check=True)
        git("init", "-q")
        git("add", "-A")
        git("-c", "user.name=test", "-c", "user.email=test@example.invalid", "commit", "-qm", "fixture")
        r = self.assertFails()
        hint = next(line.split("Remove it: ", 1)[1] for line in (r.stdout + r.stderr).splitlines() if "skills/old*" in line)
        subprocess.run(["bash", "-c", hint], cwd=self.repo, capture_output=True, text=True, check=True)
        self.assertFalse((self.repo / "skills/old*").exists())
        self.assertTrue((self.repo / "skills/older/SKILL.md").exists())

    def test_an_empty_skills_dir_does_not_report_a_literal_glob(self):
        shutil.rmtree(self.repo / "skills")
        (self.repo / "skills").mkdir()
        r = self.check()
        self.assertNotIn("skills/*", r.stdout + r.stderr)
        self.assertNotEqual(r.returncode, 0)  # foo is missing, but nothing "retired"

    def test_check_leaves_the_skill_folders_as_they_were(self):
        self.script.write_text("drifted\n")
        self.check()
        self.assertEqual(self.script.read_text(), "drifted\n")


class ConcurrentFixture(unittest.TestCase):
    setUp = Fixture.setUp
    tearDown = Fixture.tearDown

    def test_sync_and_install_wait_for_one_checkout(self):
        # Only an invented tool and a disposable home: no actual agent or config is touched.
        home = self.repo / "home"
        home.mkdir()
        (self.repo / "tools/foo/references").mkdir()
        (self.repo / "tools/foo/references/example.md").write_text("fixture\n")
        bin_dir = self.repo / "fake-bin"
        bin_dir.mkdir()
        marker = self.repo / "first-copy"
        second = self.repo / "second-copy"
        release = self.repo / "release"
        real_cp = shutil.which("cp")
        wrapper = bin_dir / "cp"
        wrapper.write_text("""#!/usr/bin/env bash
if [[ "$1" == "tools/foo/SKILL.md" ]]; then
  if mkdir "$FIRST" 2>/dev/null; then
    while [[ ! -e "$RELEASE" ]]; do sleep 0.02; done
  else
    touch "$SECOND"
  fi
fi
exec "$REAL_CP" "$@"
""")
        wrapper.chmod(0o755)
        env = {**os.environ, "HOME": str(home), "XDG_DATA_HOME": str(home / "share"),
               "PATH": str(bin_dir) + os.pathsep + os.environ.get("PATH", ""),
               "FIRST": str(marker), "SECOND": str(second), "RELEASE": str(release), "REAL_CP": real_cp}
        processes = []
        def launch(script):
            p = subprocess.Popen(["bash", str(self.repo / script)], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            processes.append(p)
        def wait_for(predicate, seconds):
            deadline = time.monotonic() + seconds
            while time.monotonic() < deadline and not predicate():
                time.sleep(.02)
            return predicate()
        launch("install.sh")
        try:
            self.assertTrue(wait_for(marker.exists, 5), "first copy reached its barrier")
            launch("sync.sh")
            for _ in range(4):
                launch("install.sh")
            self.assertFalse(wait_for(second.exists, .6), "another writer entered the copy while the first was held")
        finally:
            release.touch()
            results = [p.communicate(timeout=20) for p in processes]
        for p, (out, err) in zip(processes, results):
            self.assertEqual(p.returncode, 0, out + err)
        self.assertEqual(sync(self.repo, "--check").returncode, 0)
        self.assertFalse((self.repo / "skills/foo/references/references").exists())
        self.assertTrue((home / ".local/bin/foo").is_symlink())
        self.assertTrue((home / ".claude/skills/foo").is_symlink())

    def test_lock_wait_has_a_bound_and_released_on_process_exit(self):
        import runpy
        import sys

        helper = self.repo / "scripts/checkout-lock.py"
        acquire = runpy.run_path(str(helper))["acquire"]
        target = self.repo / "sync.sh"
        child = subprocess.Popen(
            [sys.executable, "-c",
             "import fcntl,os,sys; fd=os.open(sys.argv[1],os.O_RDONLY); "
             "fcntl.flock(fd,fcntl.LOCK_EX); print('held',flush=True); sys.stdin.read(); os._exit(0)",
             str(target)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
        )
        fd = os.open(target, os.O_RDONLY)
        try:
            self.assertEqual(child.stdout.readline().strip(), "held")
            self.assertFalse(acquire(fd, timeout=.05))
            child.communicate(timeout=5)
            self.assertEqual(child.returncode, 0)
            self.assertTrue(acquire(fd, timeout=.05))
        finally:
            os.close(fd)
            if child.poll() is None:
                child.communicate(timeout=5)


if __name__ == "__main__":
    unittest.main()
