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

class ContractExampleTest(unittest.TestCase):
    def test_candidate_example_is_an_unvalidated_arm(self):
        import re
        import sys
        path = ROOT / 'tools/model-policy-ops/route-contract.md'
        example = json.loads(re.search(r'```json\n(\{"provider": "claude", "model": "claude-opus-5-6".*?\n)```', path.read_text(), re.S).group(1))
        sys.path.insert(0, str(path.parent / 'lib'))
        try:
            from routing import expand_candidates, EVIDENCE_LABEL
            row = expand_candidates({'expands_to': {'provider': 'codex', 'model': 'gpt-6.2-sol', 'effort': 'high'}, 'candidates': [example]})[1]
        finally:
            sys.path.pop(0)
        self.assertEqual(EVIDENCE_LABEL[row['basis']], 'unvalidated')
        self.assertIsNone(row['prior'])
        self.assertTrue(row['known_gaps'])
        for ref in row['evidence_refs']:
            evidence = ROOT / 'data/model-catalog' / (ref.removeprefix('catalog://') + '.json')
            self.assertTrue(evidence.is_file(), ref)
            self.assertTrue(any(r['model'] == row['arm']['model'] for r in json.loads(evidence.read_text())['scores']))


if __name__ == "__main__":
    unittest.main()
