"""Safety checks for OpenAI pricing rows with a scheduled recheck."""

import json
from datetime import date
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class GPT56SolPricingTest(unittest.TestCase):
    def test_provisional_rate_is_rechecked_by_december_8(self):
        doc = json.loads((ROOT / "data/model-catalog/pricing/openai-api-2026-07.json").read_text())
        retrieved_at = date.fromisoformat(doc["retrieved_at"])
        recheck_by = date(2026, 12, 8)

        if date.today() > recheck_by:
            self.assertGreaterEqual(
                retrieved_at,
                recheck_by,
                f"OpenAI pricing card was not re-read by {recheck_by}; latest read is {retrieved_at}",
            )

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
