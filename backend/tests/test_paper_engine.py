"""포트폴리오 가상 자동매매 엔진(paper_engine) 단위 테스트."""
import sys
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import paper_engine as pe
import research as r
from fixtures import ohlcv


def _bar(o, h, l, c, dividend=0.0, split=0.0):
    return {"open": o, "high": h, "low": l, "close": c, "dividend": dividend, "split": split}


class PaperEngineTest(unittest.TestCase):
    def test_sell_before_buy_priority_and_cap(self):
        cfg = {
            "capital": 1000, "symbols": ["B", "A"], "cap_pct": 100,
            "fee_bps": 5, "slip_bps": 5,
            "stop_loss_pct": None, "take_profit_pct": None, "trailing_stop_pct": None, "max_drawdown_pct": None,
        }
        # Day 1: signal buy both B and A (can_trade=False queues for Day 2)
        m1, o1, k1, w1 = pe.step_session(
            cfg, None, date(2026, 1, 2),
            {"B": _bar(100, 102, 99, 100), "A": _bar(100, 102, 99, 100)},
            {"B": 1, "A": 1}, can_trade=False,
        )
        self.assertEqual(o1, [])
        self.assertIsNone(k1)
        self.assertIsNone(w1)
        self.assertEqual([x["symbol"] for x in m1["state"]["pending_orders"]], ["B", "A"])

        # Day 2: B buys first using almost all cash; A skipped for insufficient cash
        m2, o2, _, _ = pe.step_session(
            cfg, m1["state"], date(2026, 1, 5),
            {"B": _bar(110, 112, 109, 110), "A": _bar(100, 101, 99, 100)},
            {"B": 0, "A": 1}, can_trade=True,
        )
        self.assertEqual([(o["symbol"], o["side"], o["status"]) for o in o2],
                         [("B", "buy", "filled"), ("A", "buy", "skipped")])
        self.assertEqual(o2[0]["qty"], 9)
        self.assertEqual(o2[1]["reason"], "현금 부족")

        # Day 3: B sells at open first, freeing cash so A buys on the same open
        m3, o3, _, _ = pe.step_session(
            cfg, m2["state"], date(2026, 1, 6),
            {"B": _bar(120, 121, 119, 120), "A": _bar(100, 105, 99, 104)},
            {"B": 0, "A": 1}, can_trade=True,
        )
        self.assertEqual([(o["symbol"], o["side"], o["status"]) for o in o3],
                         [("B", "sell", "filled"), ("A", "buy", "filled")])
        self.assertGreater(o3[0]["pnl"], 0)
        self.assertIn("A", m3["state"]["positions"])
        self.assertNotIn("B", m3["state"]["positions"])

    def test_dividend_and_split_adjust_positions_and_benchmark(self):
        cfg = {
            "capital": 1000, "symbols": ["DIV"], "cap_pct": 100,
            "fee_bps": 0, "slip_bps": 0,
            "stop_loss_pct": None, "take_profit_pct": None, "trailing_stop_pct": None, "max_drawdown_pct": None,
        }
        m1, _, _, _ = pe.step_session(cfg, None, date(2026, 1, 2), {"DIV": _bar(100, 101, 99, 100)}, {"DIV": 1}, can_trade=False)
        m2, _, _, _ = pe.step_session(cfg, m1["state"], date(2026, 1, 5), {"DIV": _bar(100, 102, 99, 100)}, {"DIV": 1}, can_trade=True)
        self.assertEqual(m2["state"]["positions"]["DIV"]["qty"], 10)
        # Day 3: 2-for-1 split + $1 dividend per post-split share
        m3, o3, k3, _ = pe.step_session(
            cfg, m2["state"], date(2026, 1, 6),
            {"DIV": _bar(50, 51, 49, 50, dividend=1.0, split=2.0)}, {"DIV": 1}, can_trade=True,
        )
        self.assertIsNone(k3)
        self.assertEqual(m3["state"]["positions"]["DIV"]["qty"], 20)
        self.assertEqual(m3["state"]["benchmark"]["shares"]["DIV"], 20)
        self.assertEqual(Decimal(m3["cash"]), Decimal("20.0"))
        self.assertEqual(Decimal(m3["equity"]), Decimal("1020.0"))
        self.assertEqual(Decimal(m3["benchmark_equity"]), Decimal("1020.0"))
        self.assertEqual({o["side"] for o in o3}, {"split", "dividend"})

    def test_stop_loss_trailing_stop_and_no_same_open_rebuy(self):
        cfg = {
            "capital": 1000, "symbols": ["STK"], "cap_pct": 100,
            "fee_bps": 0, "slip_bps": 0,
            "stop_loss_pct": 10.0, "take_profit_pct": None, "trailing_stop_pct": 5.0, "max_drawdown_pct": None,
        }
        m1, _, _, _ = pe.step_session(cfg, None, date(2026, 1, 2), {"STK": _bar(100, 100, 100, 100)}, {"STK": 1}, can_trade=False)
        # Buy at 100, rally high to 120, close at 112 (trailing 5% below 120 = 114 -> triggers sell)
        m2, o2, _, _ = pe.step_session(cfg, m1["state"], date(2026, 1, 5), {"STK": _bar(100, 120, 99, 112)}, {"STK": 1}, can_trade=True)
        self.assertEqual(o2[0]["side"], "buy")
        self.assertEqual(len(m2["state"]["pending_orders"]), 1)
        self.assertEqual(m2["state"]["pending_orders"][0]["side"], "sell")
        self.assertIn("트레일링", m2["state"]["pending_orders"][0]["reason"])
        # Next open sells at 110; signal stays 1, so must NOT re-buy same open, only queue for next day
        m3, o3, _, _ = pe.step_session(cfg, m2["state"], date(2026, 1, 6), {"STK": _bar(110, 111, 109, 110)}, {"STK": 1}, can_trade=True)
        self.assertEqual([(o["side"], o["status"]) for o in o3], [("sell", "filled")])
        self.assertNotIn("STK", m3["state"]["positions"])
        self.assertEqual(m3["state"]["pending_orders"][0]["side"], "buy")

    def test_kill_switch_halts_and_clears_pending_buys(self):
        cfg = {
            "capital": 1000, "symbols": ["X"], "cap_pct": 100,
            "fee_bps": 0, "slip_bps": 0,
            "stop_loss_pct": None, "take_profit_pct": None, "trailing_stop_pct": None, "max_drawdown_pct": 10.0,
        }
        m1, _, _, _ = pe.step_session(cfg, None, date(2026, 1, 2), {"X": _bar(100, 100, 100, 100)}, {"X": 1}, can_trade=False)
        m2, _, k2, _ = pe.step_session(cfg, m1["state"], date(2026, 1, 5), {"X": _bar(100, 100, 85, 85)}, {"X": 1}, can_trade=True)
        self.assertIsNotNone(k2)
        self.assertIn("최대 낙폭", k2)
        self.assertEqual(m2["state"]["pending_orders"], [])
        self.assertLessEqual(m2["drawdown"], -0.10)

    def test_parity_with_research_compare(self):
        df = ohlcv(300)
        item = r._get(r.BUILTINS, "sma_cross")
        req = r.Request(strategy_id="sma_cross", symbols=["SYN"], capital=10000, cap=100, fee=5, slip=5, stop_loss=8.0)
        bt = r.compare(req, {"SYN": df}, item)["rows"][0]
        target = r._calculate(item, df)[0]
        cfg = {
            "capital": 10000, "symbols": ["SYN"], "cap_pct": 100, "fee_bps": 5, "slip_bps": 5,
            "stop_loss_pct": 8.0, "take_profit_pct": None, "trailing_stop_pct": None, "max_drawdown_pct": None,
        }
        state = None
        fills = []
        for i, day in enumerate(df.index):
            bar = {"SYN": _bar(float(df.Open.iat[i]), float(df.High.iat[i]), float(df.Low.iat[i]), float(df.Close.iat[i]))}
            sig = {"SYN": int(target.iat[i])}
            mark, orders, _, _ = pe.step_session(cfg, state, day.date(), bar, sig, can_trade=True)
            state = mark["state"]
            fills.extend(orders)
        bt_entries = [str(df.index[t["entry"]].date()) for t in bt["trades"]]
        bt_exits = [str(df.index[t["exit"]].date()) for t in bt["trades"] if not t["open"]]
        pe_entries = [o["fill_day"] for o in fills if o["side"] == "buy" and o["status"] == "filled"]
        pe_exits = [o["fill_day"] for o in fills if o["side"] == "sell" and o["status"] == "filled"]
        self.assertEqual(bt_entries, pe_entries)
        self.assertEqual(bt_exits, pe_exits)


if __name__ == "__main__":
    unittest.main()
