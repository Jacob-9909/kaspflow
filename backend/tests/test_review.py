import asyncio
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import llm
import market
import review
import validation
import strategies
from fixtures import ohlcv, to_cache


class ReviewTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.frame = ohlcv(1500)
        cls.rf = np.full(len(cls.frame), .0001)
        cls.validation = market._jsonable(validation.validate_all(cls.frame, cls.rf))
        cls.run_data = {"symbol": "SYN", "validation": cls.validation,
                        "replay": review.snapshot(to_cache(cls.frame), cls.rf, cls.frame.Close)}

    def test_every_strategy_matches_walk_forward(self):
        for strategy in self.validation["strategies"]:
            with self.subTest(key=strategy["key"]):
                report = review.report(self.run_data, strategy["key"])
                total = sum(t["profit"] for t in report["trades"]) + report["interest"]
                self.assertAlmostEqual(total, report["profit"], places=6)
                self.assertEqual(round(total / 10000, 4), strategy["wf"]["metrics"]["total_return"])
                for t in report["trades"]:
                    if t["open"]:
                        self.assertEqual(t["after"], [None]*3)
                    else:
                        index = self.frame.index.get_loc(t["exit"])
                        for days, value in zip((5, 10, 20), t["after"]):
                            if index + days >= len(self.frame):
                                self.assertIsNone(value)
                            else:
                                self.assertAlmostEqual(value, self.frame.Close.iloc[index+days]/t["exit_px"]-1)

    def test_exit_day_peak_and_delayed_entry(self):
        df = self.frame.iloc[:6].copy()
        df["Open"] = [100, 100, 90, 110, 120, 125]
        df["High"] = [100, 105, 115, 200, 210, 220]
        df["Close"] = [100, 95, 105, 150, 160, 180]
        signal = df.Close.copy()
        signal[:] = [1, 1, 0, 0, 1, 1]
        ledger = review.ledger(df, strategies.BY_KEY["sma_cross"], signal, np.zeros(6),
                               0, df.Close > 0, 1)
        closed, current = ledger["trades"]
        self.assertAlmostEqual(closed["peak"], .15)
        self.assertAlmostEqual(closed["giveback"], .05)
        self.assertAlmostEqual(closed["delay"], 10000 * (110/90 - 110/100))
        self.assertTrue(current["open"])
        self.assertAlmostEqual(current["profit"], 11000 * (180/125 - 1))

    def test_coach_never_sees_holdout(self):
        prompts = []
        def choose(role, prompt, schema):
            prompts.append(prompt)
            return {"rule": "delay", "reason": "진입 직후 손실을 확인합니다."}
        model = llm.ScriptedLLM(choose)
        for factor in (1, 2):
            frame = self.frame.copy()
            frame.iloc[-100:, :4] *= factor
            data = {**self.run_data, "replay": review.snapshot(to_cache(frame), self.rf, frame.Close)}
            result = asyncio.run(review.coach(data, "sma_cross", model, "OTHER", frame))
            self.assertEqual(result["rule"], "delay")
            self.assertEqual(len(result["checks"]), 2)
        self.assertEqual(prompts[0], prompts[1])
