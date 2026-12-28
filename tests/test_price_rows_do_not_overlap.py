import datetime as dt
import itertools
import json
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1] / "data/model-catalog"


class PriceRowsDoNotOverlapTest(unittest.TestCase):
    def test_price_windows(self):
        # A dated historical row is an earlier rate for the base model.
        # Each rate card is a separate schedule: retail marketplace rates
        # may coexist with direct API rates, and credits are not dollars.
        schedules = {}
        for path in sorted((ROOT / "pricing").glob("*.json")):
            doc = json.loads(path.read_text())
            for model, rate in doc["models"].items():
                base = re.sub(r"-\d{4}-\d{2}$", "", model)
                if base not in doc["models"]:
                    base = model
                key = (path.name, base)
                start = dt.date.fromisoformat(rate.get("valid_from", "0001-01-01"))
                end = dt.date.fromisoformat(rate.get("valid_until", "9999-12-31"))
                self.assertLessEqual(start, end, (path.name, model))
                rows = schedules.setdefault(key, [])
                rows.append((start, end, path.name, model))
                if rate.get("post_valid_until"):
                    rows.append((end + dt.timedelta(days=1), dt.date.max,
                                 path.name, model + " (post)"))
        for key, rows in schedules.items():
            for a, b in itertools.combinations(rows, 2):
                with self.subTest(schedule=key, rows=(a, b)):
                    self.assertTrue(a[1] < b[0] or b[1] < a[0],
                                    f"Overlapping price rows: {key}: {a}, {b}")

    def test_dotted_model_names(self):
        for name in ("anthropic-api-2026-07.json", "openai-api-2026-07.json",
                     "codex-credits-2026-07.json", "google-api-2026-07.json",
                     "mistral-api-2026-09.json"):
            doc = json.loads((ROOT / "pricing" / name).read_text())
            for model in doc["models"]:
                if re.search(r"-\d{4}-\d{2}$", model):
                    continue
                identifier = re.sub(r"-(\d+)-(\d+)$", r"-\1.\2", model)
                with self.subTest(file=name, model=identifier):
                    actual = next((r["model"] for r in doc["match"]
                                   if r["pattern"] in identifier), None)
                    self.assertEqual(actual, model)


if __name__ == "__main__":
    unittest.main()
