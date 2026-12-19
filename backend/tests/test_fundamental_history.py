import sys
import unittest
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fixtures import MemCache


def companyfacts():
    reports = [
        ("a", "2024-11-01", "10-Q", "2024-01-01", "2024-09-30", 150, 3, 30),
        ("b", "2025-02-14", "10-K", "2024-01-01", "2024-12-31", 220, 4, 44),
        ("c", "2025-05-02", "10-Q", "2025-01-01", "2025-03-31", 80, 2, 16),
        ("d", "2025-05-07", "10-Q/A", "2025-01-01", "2025-03-31", 90, 2, 18),
    ]
    facts = {}
    for i, (tag, unit) in enumerate([("Revenues", "USD"), ("EarningsPerShareDiluted", "USD/shares"), ("NetIncomeLoss", "USD")]):
        rows = []
        for accn, filed, form, start, end, *values in reports:
            if tag == "NetIncomeLoss" and accn == "d":
                continue
            val = values[i]
            rows.extend([
                dict(accn=accn, filed=filed, form=form, start=start, end=end, val=val),
                dict(accn=accn, filed=filed, form=form, start=str(pd.Timestamp(start) - pd.DateOffset(years=1))[:10],
                     end=str(pd.Timestamp(end) - pd.DateOffset(years=1))[:10], val=val/2),
            ])
        facts[tag] = {"units": {unit: rows}}
    return {"facts": {"us-gaap": facts}}


class FundamentalHistoryTest(unittest.TestCase):
    def test_publication_delay_and_amendment(self):
        from fundamental_history import timeline, align
        dates = pd.to_datetime(["2025-02-14", "2025-02-18", "2025-05-02", "2025-05-05", "2025-05-07", "2025-05-08"])
        daily = align(timeline(companyfacts()), dates)
        self.assertEqual(daily.net_income.iloc[:5].tolist(), [30, 44, 44, 16, 16])
        self.assertTrue(pd.isna(daily.net_income.iloc[-1]))
        self.assertAlmostEqual(daily.rev_growth_yoy.iloc[-1], 100)
        self.assertAlmostEqual(daily.eps_growth_yoy.iloc[-1], 100)
        self.assertEqual(daily.fundamental_accession.iloc[-1], "d")
        self.assertEqual(daily.fundamental_filed.iloc[3], "2025-05-02")

    def test_old_and_missing_data_stays_unknown(self):
        from fundamental_history import timeline, align
        dates = pd.to_datetime(["2020-01-01", "2026-01-01"])
        self.assertTrue(align(timeline(companyfacts()), dates).net_margin.isna().all())
        self.assertTrue(align([], dates).eps_growth_yoy.isna().all())

    def test_fetch_cache_and_share_class_normalization(self):
        from unittest.mock import patch
        import fundamental_history as f
        db = MemCache()
        tickers = {"0": {"ticker": "BRK-B", "cik_str": 1067983}, "1": {"ticker": "BRK-A", "cik_str": 1067983}}
        with patch.object(f, "_get_json", side_effect=[tickers, companyfacts()]) as fetch:
            a, error = f.load(db, "BRK.B")
            b, error2 = f.load(db, "BRK-A")
        self.assertEqual(a, b)
        self.assertIsNone(error)
        self.assertIsNone(error2)
        self.assertEqual(fetch.call_count, 2)
