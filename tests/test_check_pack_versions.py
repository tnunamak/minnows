"""Published data-pack versions may not drift."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check_pack_versions.py"


class PackVersionCheck(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name)
        self.git("init", "-q")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.invalid")
        for pack in ("one", "two"):
            self.write_pack(pack, "1.0.0")
            (self.repo / f"data/{pack}/README.md").write_text("Original\n")
        self.git("add", ".")
        self.git("commit", "-qm", "Publish packs")
        for pack in ("one", "two"):
            self.git("tag", "-a", f"data-{pack}-v1.0.0", "-m", "Published")

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.repo, check=True,
                              capture_output=True, text=True)

    def write_pack(self, pack, version):
        folder = self.repo / "data" / pack
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "pack.json").write_text(json.dumps({"tag": f"data-{pack}-v{version}"}))

    def check(self):
        return subprocess.run([sys.executable, str(SCRIPT)], cwd=self.repo,
                              capture_output=True, text=True)

    def assert_red(self, result, *words):
        self.assertEqual(result.returncode, 1, result.stderr + result.stdout)
        for word in words:
            self.assertIn(word, result.stdout)

    def test_unchanged(self):
        self.assertEqual(self.check().returncode, 0)

    def test_changed_readme(self):
        (self.repo / "data/one/README.md").write_text("Changed\n")
        self.assert_red(self.check(), "data/one changed", "data-one-v1.0.0",
                        "data/one/pack.json", "changelog", "data/one/README.md")

    def test_added_file(self):
        (self.repo / "data/one/new.txt").write_text("Extra")
        self.assert_red(self.check(), "data/one changed", "data/one/new.txt")

    def test_ignored_file_still_would_enter_tarball(self):
        (self.repo / ".gitignore").write_text("data/one/new.txt\n")
        (self.repo / "data/one/new.txt").write_text("Extra")
        self.assert_red(self.check(), "data/one changed", "data/one/new.txt")

    def test_removed_manifest(self):
        (self.repo / "data/one/pack.json").unlink()
        self.assert_red(self.check(), "data/one", "missing pack.json")

    def test_removed_file(self):
        (self.repo / "data/one/README.md").unlink()
        self.assert_red(self.check(), "data/one changed", "data/one/README.md")

    def test_new_version(self):
        self.write_pack("one", "1.0.1")
        (self.repo / "data/one/README.md").write_text("Changed\n")
        self.assertEqual(self.check().returncode, 0)

    def test_reports_all_packs(self):
        for pack in ("one", "two"):
            (self.repo / f"data/{pack}/README.md").write_text("Changed\n")
        self.assert_red(self.check(), "data/one changed", "data/two changed",
                        "data/one/README.md", "data/two/README.md")

    def test_shared_schemas_are_not_a_pack(self):
        (self.repo / "data/schemas").mkdir()
        (self.repo / "data/schemas/schema.json").write_text("{}")
        self.assertEqual(self.check().returncode, 0)

    def test_no_data_tags(self):
        self.git("tag", "-d", "data-one-v1.0.0", "data-two-v1.0.0")
        self.git("tag", "v9.0.0")
        self.assert_red(self.check(), "No published data tag", "fetch")


if __name__ == "__main__":
    unittest.main()
