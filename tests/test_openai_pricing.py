"""Safety checks for OpenAI pricing rows with a scheduled recheck."""

import importlib.util
import json
import re
import sys
from datetime import date
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location("recommend_ops_for_pricing", ROOT / "scripts" / "recommend_ops.py")
recommend_ops = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = recommend_ops
_SPEC.loader.exec_module(recommend_ops)
SOL_RECHECK_ROWS = ('gpt-6.2-sol', 'gpt-5.6-sol')
ROW_EVIDENCE = re.compile(
    r'^\[pricing-recheck (?P<model>gpt-(?:6\.2|5\.6)-sol) '
    r'retrieved_at=(?P<stamp>\d{4}-\d{2}-\d{2}) source=(?P<source>[a-z0-9_-]+)\]$',
    re.MULTILINE,
)


class GPT56SolPricingTest(unittest.TestCase):
    def test_provisional_rate_is_rechecked_by_december_8(self):
        doc = json.loads((ROOT / "data/model-catalog/pricing/openai-api-2026-07.json").read_text())
        recheck_by = date(2026, 12, 8)
        today = date.today()
        if today <= recheck_by:
            return

        # pricing-v1 does not allow row properties beyond rate/tier fields, so
        # the card keeps each row's own dated source citation in its notes.
        cited = set(doc.get("source_ids", []))
        latest = {}
        for item in ROW_EVIDENCE.finditer(doc.get("notes", "")):
            model, stamp, source = item.group("model", "stamp", "source")
            if source not in cited:
                continue
            try:
                retrieved = date.fromisoformat(stamp)
            except ValueError:
                continue
            if retrieved <= today and (model not in latest or latest[model] < retrieved):
                latest[model] = retrieved

        errors = []
        for model in SOL_RECHECK_ROWS:
            as_of = latest.get(model)
            if model not in doc.get("models", {}) or as_of is None or as_of < recheck_by:
                errors.append(f"{model}: own evidence is {as_of or 'missing'} (need {recheck_by} or later)")
        self.assertFalse(errors, "OpenAI pricing needs a per-row re-read: " + "; ".join(errors))

    def test_gpt_56_sol_uses_the_list_rate_openai_publishes(self):
        doc = json.loads((ROOT / "data/model-catalog/pricing/openai-api-2026-07.json").read_text())
        row = doc["models"]["gpt-5.6-sol"]

        self.assertEqual(
            (row["fresh_input_per_m"], row["cache_read_per_m"], row["cache_write_per_m"], row["output_per_m"]),
            (5.0, 0.5, 6.25, 30.0),
        )
        self.assertNotIn("valid_until", row)
        self.assertNotIn("post_valid_until", row)

    def test_gpt_56_sol_rate_changes_at_the_end_of_the_promotion(self):
        catalog = recommend_ops.Catalog.from_dir(ROOT / "data/model-catalog")

        def rate(day):
            row = catalog.price_at("gpt-5.6-sol", date.fromisoformat(day))
            return (row["fresh_input_per_m"], row["cache_read_per_m"], row["cache_write_per_m"], row["output_per_m"])

        promo, list_price = (4.0, 0.4, 5.0, 20.0), (5.0, 0.5, 6.25, 30.0)
        self.assertEqual(rate("2026-09-04"), list_price)
        self.assertEqual(rate("2026-09-05"), promo)
        self.assertEqual(rate("2026-09-06"), promo)
        self.assertEqual(rate("2026-11-30"), promo)
        self.assertEqual(rate("2026-12-01"), list_price)
        self.assertEqual(rate("2026-12-09"), list_price)


if __name__ == "__main__":
    unittest.main()
