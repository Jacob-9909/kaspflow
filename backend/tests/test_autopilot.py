"""완전 자동(Zero-Click) 가상 자동매매 엔진(autopilot) 단위 테스트."""
import json
import sys
import unittest
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import autopilot as ap


def _feat(close=100.0, sma20=98.0, sma50=95.0, sma200=90.0, rsi14=55.0, atr14=2.0,
          ret_63=0.12, ret_126=0.25, ret_252=0.40, vol_60=0.22, dv20=50_000_000.0, rel_6m=0.10):
    return {
        "open": close, "high": close + 1.0, "low": close - 1.0, "close": close,
        "sma20": sma20, "sma50": sma50, "sma200": sma200,
        "rsi14": rsi14, "atr14": atr14, "ret_63": ret_63, "ret_126": ret_126,
        "ret_252": ret_252, "vol_60": vol_60, "vol_20": vol_60,
        "dollar_vol_20": dv20, "rel_6m": rel_6m,
    }


def _bar(o, h, l, c, dividend=0.0, split=0.0):
    return {"open": o, "high": h, "low": l, "close": c, "dividend": dividend, "split": split}


def _synth_df(n=300, start_px=100.0, drift=0.001, seed=0):
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2023-01-02", periods=n)
    rets = drift + rng.normal(0, 0.012, n)
    close = start_px * np.exp(np.cumsum(rets))
    op = close * (1 + rng.normal(0, 0.003, n))
    hi = np.maximum(op, close) * (1 + np.abs(rng.normal(0, 0.006, n)))
    lo = np.minimum(op, close) * (1 - np.abs(rng.normal(0, 0.006, n)))
    vol = rng.integers(500_000, 3_000_000, n).astype(float)
    return pd.DataFrame({"Open": op, "High": hi, "Low": lo, "Close": close, "Volume": vol}, index=idx)


class AutopilotTest(unittest.TestCase):
    def test_pending_preview(self):
        bot = dict(id=1, key="test", name="test", description="", capital=100, config={}, status="active",
                   started=datetime.now(ap.NY), warning=None, halt_reason=None, backtest_summary=None,
                   backtest_updated_at=None)
        mark = (date.today(), 100, 100, None, None, 0, "risk_on", {
            "pending_orders": [{"symbol": "MSFT", "side": "buy", "score_detail": {"score": 1}}],
        })
        summary = ap._summarize_bot(bot, mark, 1, 0, (0, 0, 0))
        self.assertEqual(summary["pending_preview"], [{"symbol": "MSFT", "side": "buy"}])
        self.assertEqual(ap._summarize_bot(bot, None, 0, 0, (0, 0, 0))["pending_preview"], [])

    def test_score_candidates_liquidity_trend_and_ranking(self):
        feats = {
            "ILLIQ": _feat(dv20=1_000_000.0, rel_6m=0.50),
            "DOWN": _feat(close=80.0, sma50=85.0, sma200=90.0, rel_6m=-0.10),
            "MID": _feat(rel_6m=0.10, ret_63=0.08),
            "LEAD": _feat(rel_6m=0.35, ret_63=0.22),
            "SPY": _feat(rel_6m=0.0),
        }
        sectors = {"ILLIQ": "Tech", "DOWN": "Tech", "MID": "Tech", "LEAD": "Tech", "SPY": "Index"}
        ranked = ap.score_candidates("momentum_leader", feats, sectors, "risk_on")
        self.assertEqual([r["symbol"] for r in ranked], ["LEAD", "MID"])
        # Risk-Off halts momentum_leader entries
        self.assertEqual(ap.score_candidates("momentum_leader", feats, sectors, "risk_off"), [])

    def test_defensive_rotation_switches_to_defensive_in_risk_off(self):
        feats = {
            "NVDA": _feat(close=120.0, sma50=110.0, sma200=100.0, ret_63=0.2, ret_126=0.4),
            "GLD": _feat(close=210.0, sma50=200.0, sma200=190.0, ret_63=0.06, vol_60=0.12),
            "TLT": _feat(close=85.0, sma50=90.0, sma200=95.0, ret_63=-0.05, vol_60=0.15),
        }
        sectors = {"NVDA": "Tech", "GLD": "Defensive", "TLT": "Defensive"}
        off = ap.score_candidates("defensive_rotation", feats, sectors, "risk_off")
        self.assertEqual([r["symbol"] for r in off], ["GLD"])
        on = ap.score_candidates("defensive_rotation", feats, sectors, "risk_on")
        self.assertEqual([r["symbol"] for r in on], ["NVDA"])

    def test_atr_sizing_and_sector_cap(self):
        cfg = {**ap.PRESETS["momentum_leader"]["config"], "fee_bps": 0, "slip_bps": 0, "max_per_sector": 1}
        feats = {
            "T1": _feat(close=100, atr14=4.0, rel_6m=0.40),
            "T2": _feat(close=100, atr14=4.0, rel_6m=0.35),
            "H1": _feat(close=100, atr14=4.0, rel_6m=0.30),
        }
        sectors = {"T1": "Tech", "T2": "Tech", "H1": "Health"}
        m1, _, _ = ap.step_autopilot_day(
            "momentum_leader", cfg, None, date(2026, 1, 2),
            {s: _bar(100, 101, 99, 100) for s in feats}, feats, sectors, "risk_on",
            capital=100000, can_trade=False,
        )
        # T1 & H1 queued (T2 blocked by max_per_sector=1)
        self.assertEqual([o["symbol"] for o in m1["state"]["pending_orders"]], ["T1", "H1"])
        m2, o2, _ = ap.step_autopilot_day(
            "momentum_leader", cfg, m1["state"], date(2026, 1, 5),
            {s: _bar(100, 101, 99, 100) for s in feats}, feats, sectors, "risk_on",
            capital=100000, can_trade=True,
        )
        buys = {o["symbol"]: o["qty"] for o in o2 if o["side"] == "buy" and o["status"] == "filled"}
        # sl_dist = min(2.5*4=10, 8)=8 -> risk_shares = 1500/8 = 187 <= max_weight 25000/100 = 250
        self.assertEqual(buys, {"T1": 187, "H1": 187})
        pos = m2["state"]["positions"]["T1"]
        self.assertEqual(float(pos["stop_px"]), 92.0)
        self.assertEqual(float(pos["target_px"]), 120.0)

    def test_pessimistic_same_bar_stop_beats_target_and_gap_down(self):
        cfg = {**ap.PRESETS["momentum_leader"]["config"], "fee_bps": 0, "slip_bps": 0}
        state = ap.initial_state(100000)
        state["pending_orders"] = [
            {"symbol": "BOTH", "side": "buy", "signal_day": "2026-01-02", "sector": "Tech", "atr": 2.0, "reason": "t"},
            {"symbol": "GAP", "side": "buy", "signal_day": "2026-01-02", "sector": "Health", "atr": 2.0, "reason": "t"},
        ]
        # Day 1: enter both at 100 (SL=95, TP=110)
        m1, _, _ = ap.step_autopilot_day(
            "momentum_leader", cfg, state, date(2026, 1, 5),
            {"BOTH": _bar(100, 101, 99, 100), "GAP": _bar(100, 101, 99, 100)}, {},
            {"BOTH": "Tech", "GAP": "Health"}, "risk_on", capital=100000, can_trade=True,
        )
        # Day 2: BOTH touches both SL(95) and TP(110) -> pessimistic SL wins at 95; GAP gaps down to open 88 -> fills at 88
        _, o2, _ = ap.step_autopilot_day(
            "momentum_leader", cfg, m1["state"], date(2026, 1, 6),
            {"BOTH": _bar(100, 115, 90, 105), "GAP": _bar(88, 92, 85, 90)}, {},
            {"BOTH": "Tech", "GAP": "Health"}, "risk_on", capital=100000, can_trade=True,
        )
        sells = {o["symbol"]: o for o in o2 if o["side"] == "sell"}
        self.assertEqual(sells["BOTH"]["exit_kind"], "sl")
        self.assertEqual(sells["BOTH"]["fill_px"], 95.0)
        self.assertEqual(sells["GAP"]["exit_kind"], "sl")
        self.assertEqual(sells["GAP"]["fill_px"], 88.0)

    def test_trailing_stop_no_lookahead_and_ratchets_up(self):
        cfg = {
            **ap.PRESETS["momentum_leader"]["config"],
            "fee_bps": 0, "slip_bps": 0, "trail_activate_pct": 5.0, "trail_atr_mult": 2.0,
            "tp_hard_pct": 50.0, "tp_atr_mult": 20.0,
        }
        state = ap.initial_state(100000)
        state["pending_orders"] = [
            {"symbol": "TR", "side": "buy", "signal_day": "2026-01-02", "sector": "Tech", "atr": 2.0, "reason": "t"},
        ]
        # Enter at 100 (SL=95, TP=140). Day 1 rallies to high=112 (+12% >= 5% -> activates trail = max(112-4, 100) = 108 at close)
        m1, o1, _ = ap.step_autopilot_day(
            "momentum_leader", cfg, state, date(2026, 1, 5),
            {"TR": _bar(100, 112, 99, 110)}, {}, {"TR": "Tech"}, "risk_on", capital=100000, can_trade=True,
        )
        self.assertEqual([o["side"] for o in o1], ["buy"])
        self.assertEqual(float(m1["state"]["positions"]["TR"]["trailing_px"]), 108.0)
        # Day 2 drops to low=107 -> triggers trailing stop at 108!
        _, o2, _ = ap.step_autopilot_day(
            "momentum_leader", cfg, m1["state"], date(2026, 1, 6),
            {"TR": _bar(110, 111, 107, 109)}, {}, {"TR": "Tech"}, "risk_on", capital=100000, can_trade=True,
        )
        self.assertEqual(o2[0]["exit_kind"], "trailing")
        self.assertEqual(o2[0]["fill_px"], 108.0)
        self.assertGreater(o2[0]["pnl"], 0)

    def test_time_stop_queues_exit(self):
        cfg = {**ap.PRESETS["momentum_leader"]["config"], "fee_bps": 0, "slip_bps": 0, "time_stop_days": 5, "time_stop_min_ret": 2.0}
        state = ap.initial_state(100000)
        state["positions"]["FLAT"] = {
            "qty": 100, "cost_basis": "10000", "avg_cost": "100", "entry_px": "100",
            "entry_atr": "2", "entry_day": "2026-01-02", "hold_days": 4, "high": "101",
            "close": "100.5", "market_value": "10050", "stop_px": "92", "target_px": "125",
            "trailing_px": None, "sector": "Tech", "entry_reason": "test", "score_detail": {},
        }
        m1, _, _ = ap.step_autopilot_day(
            "momentum_leader", cfg, state, date(2026, 1, 9),
            {"FLAT": _bar(100.5, 101, 100, 100.5)}, {"FLAT": _feat(close=100.5, sma50=95)},
            {"FLAT": "Tech"}, "risk_on", capital=100000, can_trade=True,
        )
        sells = [o for o in m1["state"]["pending_orders"] if o["side"] == "sell"]
        self.assertEqual(len(sells), 1)
        self.assertEqual(sells[0]["exit_kind"], "time_stop")

    def test_stock_split_scales_brackets_without_false_stop(self):
        cfg = {**ap.PRESETS["momentum_leader"]["config"], "fee_bps": 0, "slip_bps": 0}
        state = ap.initial_state(100000)
        state["positions"]["SPL"] = {
            "qty": 100, "cost_basis": "10000", "avg_cost": "100", "entry_px": "100",
            "entry_atr": "2", "entry_day": "2026-01-02", "hold_days": 1, "high": "102",
            "close": "100", "market_value": "10000", "stop_px": "95", "target_px": "120",
            "trailing_px": None, "sector": "Tech", "entry_reason": "test", "score_detail": {},
        }
        # 2:1 split + $0.50 dividend on post-split shares
        m1, o1, _ = ap.step_autopilot_day(
            "momentum_leader", cfg, state, date(2026, 1, 5),
            {"SPL": _bar(50, 51, 49, 50, dividend=0.5, split=2.0)}, {},
            {"SPL": "Tech"}, "risk_on", capital=100000, can_trade=True,
        )
        self.assertIn("SPL", m1["state"]["positions"])
        pos = m1["state"]["positions"]["SPL"]
        self.assertEqual(pos["qty"], 200)
        self.assertEqual(float(pos["stop_px"]), 47.5)
        self.assertEqual(float(pos["target_px"]), 60.0)
        self.assertEqual(Decimal(m1["cash"]), Decimal("100100.0"))
        self.assertEqual({o["side"] for o in o1}, {"split", "dividend"})

    def test_kill_switch_halts_and_clears_orders(self):
        cfg = {
            **ap.PRESETS["momentum_leader"]["config"],
            "fee_bps": 0, "slip_bps": 0, "max_weight_pct": 100.0, "risk_per_trade_pct": 25.0,
            "sl_hard_pct": 50.0, "sl_atr_mult": 20.0, "max_drawdown_pct": 10.0,
        }
        state = ap.initial_state(100000)
        state["positions"]["DROP"] = {
            "qty": 1000, "cost_basis": "100000", "avg_cost": "100", "entry_px": "100",
            "entry_atr": "2", "entry_day": "2026-01-02", "hold_days": 1, "high": "100",
            "close": "100", "market_value": "100000", "stop_px": "50", "target_px": "200",
            "trailing_px": None, "sector": "Tech", "entry_reason": "test", "score_detail": {},
        }
        state["cash"] = "0"
        m1, _, kill = ap.step_autopilot_day(
            "momentum_leader", cfg, state, date(2026, 1, 5),
            {"DROP": _bar(95, 95, 88, 88)}, {}, {"DROP": "Tech"}, "risk_on",
            capital=100000, can_trade=True,
        )
        self.assertIsNotNone(kill)
        self.assertIn("최대 낙폭", kill)
        self.assertEqual(m1["state"]["pending_orders"], [])

    def test_simulate_bot_json_safe_and_causal(self):
        spy = _synth_df(320, 400, 0.0007, seed=1)
        syms = {f"S{i}": _synth_df(320, 80 + i * 10, 0.0012 + i * 0.0002, seed=10 + i) for i in range(6)}
        sectors = {f"S{i}": ("Tech" if i % 2 == 0 else "Health") for i in range(6)}
        feats = {s: ap.compute_features(df, spy["Close"]) for s, df in syms.items()}
        cfg = ap.PRESETS["momentum_leader"]["config"]

        summary, curve = ap.simulate_bot("momentum_leader", cfg, feats, sectors, spy, days_limit=180)
        json.dumps({"summary": summary, "curve": curve}, allow_nan=False)
        self.assertIn("exit_breakdown", summary)
        self.assertIn("recent_orders", summary)
        self.assertLessEqual(len(summary["recent_orders"]), 120)
        fill_days = [o["fill_day"] for o in summary["recent_orders"]]
        self.assertEqual(fill_days, sorted(fill_days, reverse=True))
        for o in summary["recent_orders"]:
            self.assertIn(o["side"], ("buy", "sell"))
            self.assertEqual(o["status"], "filled")
            self.assertNotIn("score_detail", o)
        self.assertIn("recent_trades", summary)
        self.assertLessEqual(len(summary["recent_trades"]), 120)
        for t in summary["recent_trades"]:
            for key in ("symbol", "open", "entry_day", "exit_day", "pnl", "pnl_pct", "hold_days"):
                self.assertIn(key, t)
        self.assertGreater(len(curve), 10)
        self.assertEqual(summary["universe_size"], 6)

        # Causality: truncating future bars keeps earlier feature rows identical
        short_df = syms["S0"].iloc[:260]
        pd.testing.assert_frame_equal(
            ap.compute_features(short_df, spy["Close"].iloc[:260]),
            feats["S0"].iloc[:260],
        )

    def test_pair_round_trips_fifo_same_day_and_open(self):
        orders = [
            {
                "signal_day": "2026-01-02", "fill_day": "2026-01-05", "symbol": "AAPL",
                "side": "buy", "exit_kind": None, "status": "filled", "qty": 10,
                "open_px": 100.0, "fill_px": 100.05, "fee": 0.5, "pnl": None, "pnl_pct": None, "reason": "진입1",
            },
            {
                "signal_day": "2026-01-05", "fill_day": "2026-01-05", "symbol": "AAPL",
                "side": "sell", "exit_kind": "sl", "status": "filled", "qty": 10,
                "open_px": 100.0, "fill_px": 95.0, "fee": 0.48, "pnl": -51.48, "pnl_pct": -0.0514, "reason": "손절1",
            },
            {
                "signal_day": "2026-01-06", "fill_day": "2026-01-07", "symbol": "AAPL",
                "side": "buy", "exit_kind": None, "status": "filled", "qty": 20,
                "open_px": 98.0, "fill_px": 98.0, "fee": 1.0, "pnl": None, "pnl_pct": None, "reason": "진입2",
            },
            {
                "signal_day": "2026-01-12", "fill_day": "2026-01-13", "symbol": "AAPL",
                "side": "sell", "exit_kind": "tp", "status": "filled", "qty": 20,
                "open_px": 110.0, "fill_px": 110.0, "fee": 1.1, "pnl": 237.9, "pnl_pct": 0.1213, "reason": "익절2",
            },
            {
                "signal_day": "2026-01-14", "fill_day": "2026-01-15", "symbol": "NVDA",
                "side": "buy", "exit_kind": None, "status": "filled", "qty": 5,
                "open_px": 130.0, "fill_px": 130.0, "fee": 0.3, "pnl": None, "pnl_pct": None, "reason": "NVDA 진입",
            },
        ]
        open_positions = {
            "NVDA": {
                "qty": 5, "cost_basis": "650.3", "avg_cost": "130.06", "entry_px": "130.0",
                "entry_day": "2026-01-15", "hold_days": 3, "close": "140.0", "market_value": "700.0",
                "stop_px": "120.0", "target_px": "155.0", "trailing_px": "132.0", "entry_reason": "NVDA 진입",
            }
        }
        trips = ap._pair_round_trips(orders, open_positions)
        self.assertEqual(len(trips), 3)
        # Open position first
        self.assertTrue(trips[0]["open"])
        self.assertEqual(trips[0]["symbol"], "NVDA")
        self.assertEqual(trips[0]["entry_px"], 130.0)
        self.assertEqual(trips[0]["pnl"], 49.7)
        self.assertEqual(trips[0]["stop_px"], 120.0)
        self.assertEqual(trips[0]["target_px"], 155.0)
        self.assertEqual(trips[0]["trailing_px"], 132.0)
        # Closed trades newest-first
        self.assertEqual(trips[1]["exit_kind"], "tp")
        self.assertEqual(trips[1]["hold_days"], 6)
        self.assertEqual(trips[1]["fee"], 2.1)
        self.assertEqual(trips[2]["exit_kind"], "sl")
        self.assertEqual(trips[2]["hold_days"], 0)
        json.dumps(trips, allow_nan=False)

    def test_intraday_open_fill_no_double_exec_and_eod_handoff(self):
        cfg = {**ap.PRESETS["momentum_leader"]["config"], "fee_bps": 0, "slip_bps": 0}
        state = ap.initial_state(100000)
        state["pending_orders"] = [
            {"symbol": "INTRA", "side": "buy", "signal_day": "2026-01-02", "sector": "Tech", "atr": 2.0, "reason": "t"},
        ]
        # 1) Intraday open tick fills pending buy
        m1, o1, _ = ap.step_autopilot_intraday(
            "momentum_leader", cfg, state, date(2026, 1, 5),
            {"INTRA": _bar(100, 102, 99, 101)}, {"INTRA": "Tech"}, "risk_on",
            capital=100000, spy_bar=_bar(500, 502, 499, 501), can_trade=True,
        )
        self.assertEqual(m1["state"]["phase"], "intraday")
        self.assertTrue(m1["state"]["open_executed"])
        self.assertEqual(len([o for o in o1 if o["side"] == "buy" and o["status"] == "filled"]), 1)
        self.assertEqual(m1["state"]["pending_orders"], [])
        self.assertEqual(m1["state"]["positions"]["INTRA"]["hold_days"], 1)

        # 2) Second intraday tick must NOT re-execute buy or increment hold_days
        m2, o2, _ = ap.step_autopilot_intraday(
            "momentum_leader", cfg, m1["state"], date(2026, 1, 5),
            {"INTRA": _bar(100, 103, 99, 102)}, {"INTRA": "Tech"}, "risk_on",
            capital=100000, spy_bar=_bar(500, 503, 499, 502), can_trade=True,
        )
        self.assertEqual(o2, [])
        self.assertEqual(m2["state"]["positions"]["INTRA"]["hold_days"], 1)

        # 3) EOD handoff skips open fill (already_opened=True) and closes phase to 'eod'
        m3, o3, _ = ap.step_autopilot_day(
            "momentum_leader", cfg, m2["state"], date(2026, 1, 5),
            {"INTRA": _bar(100, 104, 99, 103)}, {"INTRA": _feat(close=103, sma50=95)},
            {"INTRA": "Tech"}, "risk_on", capital=100000,
            spy_bar=_bar(500, 504, 499, 503), can_trade=True,
            already_opened=True, corp_done=False,
            pre_entered=set(m2["state"]["entered_today"]),
            pre_exited=set(m2["state"]["exited_today"]),
        )
        self.assertEqual(m3["state"]["phase"], "eod")
        self.assertEqual([o for o in o3 if o["side"] == "buy"], [])
        self.assertEqual(m3["state"]["positions"]["INTRA"]["hold_days"], 1)
        self.assertNotIn("open_executed", m3["state"])

    def test_intraday_open_gate_cancel_and_ai_tighten_exit(self):
        cfg = {**ap.PRESETS["ai_hybrid_leader"]["config"], "fee_bps": 0, "slip_bps": 0}
        state = ap.initial_state(100000)
        state["pending_orders"] = [
            {"symbol": "CXL", "side": "buy", "signal_day": "2026-01-02", "sector": "Tech", "atr": 2.0, "reason": "t"},
        ]
        for sym in ("TIGHT", "OUT"):
            state["positions"][sym] = {
                "qty": 50, "cost_basis": "5000", "avg_cost": "100", "entry_px": "100",
                "entry_atr": "2", "entry_day": "2026-01-02", "hold_days": 2, "high": "102",
                "close": "101", "market_value": "5050", "stop_px": "95", "target_px": "125",
                "trailing_px": None, "sector": "Tech", "entry_reason": "t", "thesis": "t", "invalidation": "", "score_detail": {},
            }
        m1, o1, _ = ap.step_autopilot_intraday(
            "ai_hybrid_leader", cfg, state, date(2026, 1, 5),
            {"CXL": _bar(90, 91, 89, 90), "TIGHT": _bar(101, 102, 100, 101), "OUT": _bar(96, 97, 95.5, 96)},
            {"CXL": "Tech", "TIGHT": "Tech", "OUT": "Tech"}, "risk_on",
            capital=100000, spy_bar=_bar(500, 501, 499, 500),
            open_gate_reviews={"CXL": {"action": "cancel", "sl_tighten": False, "reason": "가이던스 하향"}},
            ai_watches={
                "TIGHT": {"action": "tighten_stop", "severity": "medium", "reason": "변동성 확대"},
                "OUT": {"action": "exit", "severity": "high", "reason": "SEC 조사 속보"},
            },
            can_trade=True,
        )
        skipped = [o for o in o1 if o["symbol"] == "CXL" and o["status"] == "skipped"]
        self.assertEqual(len(skipped), 1)
        self.assertIn("AI 개장 보류", skipped[0]["reason"])
        self.assertAlmostEqual(float(m1["state"]["positions"]["TIGHT"]["trailing_px"]), 98.6, places=2)
        exits = [o for o in o1 if o["symbol"] == "OUT" and o["side"] == "sell"]
        self.assertEqual(len(exits), 1)
        self.assertEqual(exits[0]["exit_kind"], "ai_risk")
        self.assertEqual(exits[0]["fill_px"], 96.0)

    def test_run_daily_cycle_skips_load_universe_when_all_bots_settled(self):
        from unittest.mock import MagicMock, patch

        last = date(2026, 12, 22)
        bot_row = (1, "momentum_leader", "Momentum", "desc", Decimal("100000"), {}, "active", None, None,
                   None, None, None, None, None)

        class FakeCursor:
            def __init__(self, rows):
                self._rows = rows

            def fetchall(self):
                return self._rows

            def fetchone(self):
                return self._rows[0] if self._rows else None

        class FakeConn:
            def execute(self, sql, params=None):
                if "FROM stock.autopilot_bot" in sql:
                    return FakeCursor([bot_row])
                if "FROM stock.autopilot_mark" in sql:
                    return FakeCursor([(last, {"phase": "eod"})])
                raise AssertionError(f"Unexpected SQL: {sql}")

        fake_conn = FakeConn()
        cm = MagicMock()
        cm.__enter__.return_value = fake_conn
        cm.__exit__.return_value = False
        db = MagicMock()
        db.pool.connection.return_value = cm

        with patch("scanner.last_session", return_value=last), \
                patch.object(ap, "bootstrap_bots"), \
                patch.object(ap, "load_universe") as load_mock:
            res = ap.run_daily_cycle(db)
        self.assertTrue(res.get("skipped"))
        load_mock.assert_not_called()


if __name__ == "__main__":
    unittest.main()
