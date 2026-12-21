import json
import sys
import unittest
from pathlib import Path

import pandas as pd
from pydantic import ValidationError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import research as r
import strategies
from fixtures import ohlcv


def builder(n=20):
    rule = dict(left="close", right="ema", value=n)
    return r._item("mine", r.Definition(name="직접", entry={"rules": [dict(rule, op=">")]},
                                       exit={"rules": [dict(rule, op="<=")]}))


def bars(prices):
    df = ohlcv(len(prices))
    df[["Open", "High", "Low", "Close"]] = [[p]*4 for p in prices]
    return df


class ResearchTest(unittest.TestCase):
    def test_variants_unchanged_and_causal(self):
        df = ohlcv(350)
        for s in strategies.STRATEGIES:
            for i, params in enumerate(s.grid):
                with self.subTest(key=s.key, variant=i):
                    item = r._item("test", r.Definition(name="검증", base=s.key, variant=i))
                    actual = r._calculate(item, df)[0]
                    pd.testing.assert_series_equal(actual, s.fn(df, params)[0])
                    pd.testing.assert_series_equal(actual[:300], r._calculate(item, df[:300])[0])

    def test_python_and_builder_agree(self):
        df = ohlcv(400)
        req = r.Request(strategy_id="ema_v1", symbols=["ABC"])
        python = r._get(r.BUILTINS, "ema_v1")
        self.assertTrue(r._calculate(builder(), df)[0].equals(r._calculate(python, df)[0]))
        result = r.compare(req, {"ABC": df}, python, builder())
        json.dumps(result, allow_nan=False)
        a, b = result["rows"][0], result["rows"][-1]
        self.assertEqual(a["curve"], b["curve"])
        self.assertEqual(a["costs"], b["costs"])
        self.assertEqual([t["entry"] for t in a["trades"]], [t["entry"] for t in b["trades"]])
        for row in result["rows"]:
            self.assertAlmostEqual(sum(t["profit"] for t in row["trades"]), row["profit"])
            self.assertAlmostEqual(row["cash"] + row["invested"], row["curve"][-1])

    def test_priority_next_open_exit_extrema_and_reuse(self):
        first = bars([10, 11, 11, 9, 12, 12])
        first.iloc[4, first.columns.get_loc("High")] = 500
        second = bars([10, 11, 11, 12, 13, 15])
        req = r.Request(strategy_id="mine", symbols=["B", "A"], capital=100)
        row = r.compare(req, {"B": first, "A": second}, builder(2))["rows"][0]
        t, u = row["trades"][:2]
        self.assertEqual((t["symbol"], t["entry"], t["exit"], t["high"]), ("B", 2, 4, 12))
        self.assertAlmostEqual(t["profit"], 9*(12*.9995**2-11*1.0005**2))
        self.assertEqual((u["symbol"], u["entry"]), ("A", 4))
        self.assertEqual(row["skips"][0]["reason"], "현금 부족")
        self.assertTrue(u["open"])
        self.assertGreaterEqual(row["cash"], 0)

    def test_cross_requires_prior_and_rejects_invalid_input(self):
        rule = dict(left="close", op="cross_up", right="value", value=10)
        group = r.Group(rules=[rule])
        self.assertEqual(r._group(bars([11, 10, 11, 12]), group, {}, "").tolist(), [False, False, True, False])
        for invalid in [dict(base="eval"), dict(base="ema_v1", code="pass"), dict(base="vol_breakout", confirm=2)]:
            with self.assertRaises(ValidationError):
                r.Definition(name="x", **invalid)
        with self.assertRaises(ValidationError):
            r.Condition(**dict(rule, right="sma", value=-1))

    def test_breakout_and_date_limit(self):
        df = bars([10, 11, 12, 15, 20])
        df.iloc[0, 1] = 12
        df.iloc[1, 1] = 14
        req = r.Request(strategy_id="vol_breakout", symbols=["A"], end=df.index[2].date())
        result = r.compare(req, {"A": df}, r._get(r.BUILTINS, "vol_breakout"))
        trade, = result["rows"][0]["trades"]
        self.assertEqual((trade["price_in"], trade["price_out"]), (11.8, 12))
        self.assertEqual(len(result["days"]), 3)

    def test_fundamental_unknown_pauses_trading_and_resume(self):
        rule = dict(left="rev_growth_yoy", op=">", right="value", value=10)
        item = r._item("fund", r.Definition(name="매출", entry={"rules": [rule]}, exit={"rules": [dict(rule, op="<=")]}))
        df = bars([10, 11, 12, 13, 14, 15, 16])
        df["rev_growth_yoy"] = [float("nan"), 20, float("nan"), 20, 5, 5, 5]
        target, _ = r._calculate(item, df)
        self.assertTrue(pd.isna(target.iloc[0]) and pd.isna(target.iloc[2]))
        self.assertEqual(target.dropna().tolist(), [1, 1, 0, 0, 0])
        result = r.compare(r.Request(strategy_id="fund", symbols=["A"]), {"A": df}, item)
        trade, = result["rows"][0]["trades"]
        self.assertEqual((trade["entry"], trade["exit"]), (2, 5))
        self.assertEqual(result["fundamentals"]["A"]["missing"]["fund"], 2)
        json.dumps(result, allow_nan=False)

    def test_missing_fundamental_preserves_technical_scan(self):
        from unittest.mock import patch
        technical = builder(2)
        rule = dict(left="net_margin", op=">", right="value", value=10)
        item = r._item("fund", r.Definition(name="재무 전략", entry={"rules": [rule]},
                                            exit={"rules": [dict(rule, op="<=")]}))
        df = bars([10, 11, 12, 13])
        with patch.object(r, "catalog", return_value=[technical, item]), patch.object(r.fh, "load", return_value=([], "SEC 조회 실패")):
            active, missing = r.evaluate(None, df, symbol="A", with_missing=True)
            self.assertEqual(active, [technical["label"]])
            self.assertEqual(missing, ["재무 전략"])
            self.assertTrue(r.signal(None, "fund", df, symbol="A").isna().all())
        with patch.object(r, "catalog", return_value=[technical]), patch.object(r.fh, "load", side_effect=AssertionError):
            self.assertEqual(r.evaluate(None, df, symbol="A"), [technical["label"]])

    def test_new_python_strategies_are_causal(self):
        df = ohlcv(360)
        for key in ("dual_mom_v1", "trend_pullback_v1", "donchian_trend_v1"):
            with self.subTest(key=key):
                item = r._get(r.BUILTINS, key)
                full = r._calculate(item, df)[0]
                prefix = r._calculate(item, df.iloc[:300])[0]
                pd.testing.assert_series_equal(full.iloc[:300], prefix)

    def test_risk_exits_stop_loss_take_profit_and_trailing(self):
        # Buy at day 2 open (100), plunge on day 3 close (85) -> stop-loss exits day 4 open (86), no same-open re-buy
        df = bars([10, 100, 100, 85, 86, 86, 86])
        item = r._item("always", r.Definition(name="항상보유", entry={"rules": [dict(left="close", op=">", right="value", value=50)]},
                                              exit={"rules": [dict(left="close", op="<", right="value", value=1)]}))
        req = r.Request(strategy_id="always", symbols=["A"], capital=1000, stop_loss=10)
        row = r.compare(req, {"A": df}, item)["rows"][0]
        self.assertEqual((row["trades"][0]["entry"], row["trades"][0]["exit"]), (2, 4))
        self.assertIn("손절", row["trades"][0]["why_out"])
        # Re-entry happens on day 5, not day 4
        self.assertEqual(row["trades"][1]["entry"], 5)

        df_tp = bars([10, 100, 100, 130, 131])
        row_tp = r.compare(r.Request(strategy_id="always", symbols=["A"], capital=1000, take_profit=20), {"A": df_tp}, item)["rows"][0]
        self.assertIn("목표 수익", row_tp["trades"][0]["why_out"])

    def test_discover_strategies_returns_ranked_metrics(self):
        df = ohlcv(320)
        items = [r._get(r.BUILTINS, k) for k in ("sma_cross", "ema_v1", "dual_mom_v1", "vol_breakout")]
        res = r.discover_strategies(items, {"ABC": df}, r.DiscoverRequest(symbols=["ABC"], include_user=False))
        json.dumps(res, allow_nan=False)
        self.assertEqual(len(res["strategies"]), 3)  # vol_breakout excluded (breakout kind)
        self.assertIn("cagr", res["benchmark"])
        self.assertIn("excess_ret", res["strategies"][0])
        keys = [(s["oos"] is not None, s["oos"] if s["oos"] is not None else s["ret"], s["sharpe"]) for s in res["strategies"]]
        self.assertEqual(keys, sorted(keys, reverse=True))
