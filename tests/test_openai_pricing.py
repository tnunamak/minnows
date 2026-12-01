"""Safety checks for OpenAI pricing rows with a scheduled recheck."""

import json
import re
from datetime import date
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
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

    def test_gpt_56_sol_keeps_only_the_rate_openai_still_lists(self):
        doc = json.loads((ROOT / "data/model-catalog/pricing/openai-api-2026-07.json").read_text())
        row = doc["models"]["gpt-5.6-sol"]

        self.assertEqual(
            (row["fresh_input_per_m"], row["cache_read_per_m"], row["cache_write_per_m"], row["output_per_m"]),
            (4.0, 0.4, 5.0, 20.0),
        )
        self.assertNotIn("valid_until", row)
        self.assertNotIn("post_valid_until", row)


if __name__ == "__main__":
    unittest.main()
