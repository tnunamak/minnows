"""Replay the scheduled Sol pricing check with synthetic dated evidence."""
from datetime import date
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import test_openai_pricing as pricing


class FakeDate(date):
    value = date(2026, 12, 9)

    @classmethod
    def today(cls):
        return cls.value


class PricingRecheckEvidenceTest(unittest.TestCase):
    def validate(self, gpt62, gpt56=None, today=date(2026, 12, 9), sources=True):
        rows = {"gpt-6.2-sol": gpt62, "gpt-5.6-sol": gpt56}
        cited = ["openai-price-recheck-fixture"] if sources else []
        notes = "\n".join(
            f"[pricing-recheck {model} retrieved_at={stamp} source=openai-price-recheck-fixture]"
            for model, stamp in rows.items()
            if stamp is not None
        )
        with TemporaryDirectory() as directory:
            root = Path(directory)
            card = root / "data/model-catalog/pricing/openai-api-2026-07.json"
            card.parent.mkdir(parents=True)
            card.write_text(json.dumps({
                "retrieved_at": "2026-12-08", "source_ids": cited,
                "models": {m: {} for m in rows}, "notes": notes,
            }))
            with patch.object(FakeDate, "value", today), patch.object(pricing, "ROOT", root), patch.object(pricing, "date", FakeDate):
                pricing.GPT56SolPricingTest().test_provisional_rate_is_rechecked_by_december_8()

    def test_a_fresh_card_and_62_row_do_not_hide_a_stale_56_row(self):
        with self.assertRaisesRegex(AssertionError, r"gpt-5\.6-sol.*2026-12-01"):
            self.validate("2026-12-08", "2026-12-01")

    def test_both_fresh_row_dates_pass(self):
        self.validate("2026-12-08", "2026-12-09")

    def test_before_and_on_the_recheck_date_no_new_evidence_is_required(self):
        self.validate(None, today=date(2026, 12, 7))
        self.validate(None, today=date(2026, 12, 8))

    def test_missing_own_date_is_named(self):
        with self.assertRaisesRegex(AssertionError, r"gpt-5\.6-sol.*missing"):
            self.validate("2026-12-08")

    def test_uncited_and_future_evidence_do_not_count(self):
        with self.assertRaisesRegex(AssertionError, r"gpt-6\.2-sol.*missing"):
            self.validate("2026-12-08", "2026-12-08", sources=False)
        with self.assertRaisesRegex(AssertionError, r"gpt-5\.6-sol.*missing"):
            self.validate("2026-12-08", "2026-12-10")


if __name__ == "__main__":
    unittest.main()
