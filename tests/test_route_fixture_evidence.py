import json
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class RouteFixtureEvidenceTest(unittest.TestCase):
    def test_opus_fixture_evidence_is_model_specific(self):
        overlay = json.loads(
            (ROOT / "tests/fixtures/route-live-20261010/pack-overlay.json").read_text()
        )
        reference = "catalog://performance/artificial-analysis-claude-opus-5-6-2026-12-21"
        evidence = ROOT / "data/model-catalog/performance" / (reference.rsplit("/", 1)[-1] + ".json")
        doc = json.loads(evidence.read_text())
        self.assertTrue(any(row["model"] == "claude-opus-5-6" for row in doc["scores"]))
        arms = [arm for candidates in overlay["candidates"].values()
                for arm in candidates if arm["model"] == "claude-opus-5-6"]
        self.assertEqual(len(arms), 3)
        for arm in arms:
            self.assertEqual(arm["basis"], "unvalidated")
            self.assertIn(reference, arm["evidence_refs"])
            self.assertTrue(arm["known_gaps"])


if __name__ == "__main__":
    unittest.main()
