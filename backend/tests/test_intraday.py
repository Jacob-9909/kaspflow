import sys
import unittest
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import intraday as i
import scanner as s


DAY = pd.Timestamp("2026-11-27").date()
NOW = pd.Timestamp("2026-11-28 00:00Z")


def bars(day=DAY):
    index = i.expected_bars(day)
    df = pd.DataFrame(100., index=index, columns=s.OHLCV)
    return df


class TestIntraday(unittest.TestCase):
    def test_early_close_and_missing_data(self):
        df = bars().drop(bars().index[3])
        start = pd.Timestamp("2026-11-25").date()
        result = i.coverage(df, start, DAY, NOW)
        self.assertEqual([r["date"] for r in result["sessions"]], ["2026-11-25", "2026-11-27"])
        self.assertEqual([r["status"] for r in result["sessions"]], ["자료 없음", "결측"])
        self.assertEqual(result["expected"], 78 + 42)
        self.assertEqual(result["available"], 41)
        req = i.Request(start=start, end=DAY)
        run = i.simulate(req, df, NOW)
        self.assertIsNone(run["profit"])
        self.assertFalse(run["trades"])

    def test_incomplete_future_bars_are_not_counted(self):
        df = bars()
        now = df.index[2] + pd.Timedelta(seconds=5)
        df = s.clean_minutes(df, now)
        self.assertEqual(len(df), 3)
        result = i.coverage(df, DAY, DAY, now)
        self.assertEqual(result["sessions"][0]["status"], "진행 중")
        run = i.simulate(i.Request(start=DAY, end=DAY), df, now)
        self.assertIsNone(run["ret"])

    def test_signal_next_open_costs_and_scheduled_liquidation(self):
        df = bars()
        df.iloc[0] = [98, 99, 97, 98, 100]
        df.iloc[1] = [99, 102, 99, 101, 100]
        df.iloc[2] = [103, 104, 101, 103, 100]
        df.iloc[-1] = [110, 113, 109, 112, 200]
        req = i.Request(start=DAY, end=DAY, mode="price", entry=100, capital=1000,
                        fee=10, slip=20)
        result = i.simulate(req, df, NOW)
        t = result["trades"][0]
        self.assertEqual(t["qty"], 9)
        self.assertEqual(t["entry_time"], i.seconds(df.index[1]))
        self.assertEqual(t["entry"], i.seconds(df.index[2]))
        self.assertEqual(t["price_in"], 103)
        self.assertEqual(t["price_out"], 112)
        self.assertEqual(t["exit_time"], i.seconds(df.index[-1]))
        self.assertEqual(t["reason"], "정규장 종료")
        expected = 9*(112*.998*.999 - 103*1.002*1.001)
        self.assertAlmostEqual(result["profit"], expected)
        self.assertAlmostEqual(result["costs"], 81-expected)

    def test_stop_trigger_does_not_fill_at_same_bar_close(self):
        df = bars()
        df.iloc[0] = [98, 99, 97, 98, 100]
        df.iloc[1] = [99, 102, 99, 101, 100]
        df.iloc[2] = [103, 104, 94, 95, 100]
        df.iloc[3] = [93, 95, 92, 94, 100]
        req = i.Request(start=DAY, end=DAY, mode="price", entry=100, stop=96, capital=1000)
        t = i.simulate(req, df, NOW)["trades"][0]
        self.assertEqual(t["price_out"], 93)
        self.assertEqual(t["exit_time"], i.seconds(df.index[2]))

    def test_indicator_signals_do_not_use_future_values(self):
        close = bars().Close.copy()
        close.iloc[:20] = range(80, 100)
        for mode in ("sma", "rsi"):
            req = i.Request(start=DAY, end=DAY, mode=mode, period=5)
            first = i.signals(req, close.iloc[:22])
            close.iloc[22:] = 1000
            second = i.signals(req, close)
            for a, b in zip(first, second):
                self.assertTrue(a.equals(b.iloc[:22]))
