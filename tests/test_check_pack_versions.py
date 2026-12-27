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

    def test_unpublished_version_below_latest_is_rejected(self):
        self.git("tag", "data-one-v1.0.3")
        self.write_pack("one", "1.0.2")
        self.assert_red(self.check(), "data/one/pack.json", "data-one-v1.0.2", "data-one-v1.0.3", "lower")

    def test_existing_old_tag_also_reports_lower_version_and_changes(self):
        self.git("tag", "data-one-v1.0.3")
        (self.repo / "data/one/README.md").write_text("Changed again")
        self.assert_red(self.check(), "data/one/pack.json", "data-one-v1.0.0", "data-one-v1.0.3", "lower",
                        "data/one changed", "data/one/README.md")

    def test_versions_compared_numerically(self):
        self.git("tag", "data-one-v0.9.0")
        self.git("tag", "-d", "data-one-v1.0.0")
        self.write_pack("one", "0.10.0")
        self.assertEqual(self.check().returncode, 0)
        self.git("tag", "data-one-v0.10.0")
        self.write_pack("one", "0.9.0")
        self.assert_red(self.check(), "data/one/pack.json", "data-one-v0.9.0", "data-one-v0.10.0", "lower")

    def test_pack_name_with_version_like_suffix_is_matched_whole(self):
        self.write_pack("one-v2.3.4", "0.2.0")
        self.git("tag", "data-one-v2.3.4-v0.3.0")
        self.assert_red(self.check(), "data/one-v2.3.4/pack.json", "data-one-v2.3.4-v0.2.0", "data-one-v2.3.4-v0.3.0")
        self.write_pack("one-v2.3.4", "0.4.0")
        self.assertEqual(self.check().returncode, 0)

    def test_damaged_manifest_does_not_hide_other_pack(self):
        (self.repo / "data/two/README.md").write_text("Changed")
        manifest = self.repo / "data/one/pack.json"
        for raw, word in [(b"not json", "JSON"), (b"[]", "object"),
                          (b"{}", "tag"), (bytes([255]), "UTF-8")]:
            with self.subTest(raw=raw):
                manifest.write_bytes(raw)
                result = self.check()
                self.assert_red(result, "data/one/pack.json", word,
                                "data/two changed", "data/two/README.md")
                self.assertNotIn("Traceback", result.stderr)

    def test_unpublished_folder_needs_manifest_not_restore(self):
        (self.repo / "data/new-folder").mkdir()
        result = self.check()
        self.assert_red(result, "data/new-folder", "not a data pack", "pack.json", "somewhere else")
        self.assertNotIn("restore the pack version", result.stdout)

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
