"""autopilot_learn 단위 테스트."""
import sys
import unittest
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, patch

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import autopilot as ap
import autopilot_ai as ai
import autopilot_learn as learn


def _make_df(closes: list[float], start: str = "2026-11-02") -> pd.DataFrame:
    idx = pd.bdate_range(start, periods=len(closes))
    return pd.DataFrame({"Close": closes, "Open": closes, "High": closes, "Low": closes, "Volume": [1_000_000] * len(closes)}, index=idx)


class FakeCursor:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None


def _mock_db(handler):
    class FakeConn:
        def execute(self, sql, params=None):
            return handler(sql, params)

    cm = MagicMock()
    cm.__enter__.return_value = FakeConn()
    cm.__exit__.return_value = False
    tx = MagicMock()
    tx.__enter__.return_value = None
    tx.__exit__.return_value = False
    db = MagicMock()
    db.pool.connection.return_value = cm
    db.pool.connection.return_value.__enter__.return_value = FakeConn()
    # Support `with db.pool.connection() as c, c.transaction():`
    conn = FakeConn()
    conn.transaction = lambda: tx
    cm.__enter__.return_value = conn
    return db


class AutopilotLearnTest(unittest.TestCase):
    def test_forward_return_is_strictly_causal(self):
        df = _make_df([100.0, 102.0, 104.0, 105.0, 108.0, 110.0])  # 6 sessions: idx 0..5
        d0 = df.index[0].date()
        # 5 trading sessions ahead exists (idx 5 = 110)
        self.assertAlmostEqual(learn._forward_return(df, d0, 5), 0.10, places=6)
        # 6 trading sessions ahead does not exist -> None
        self.assertIsNone(learn._forward_return(df, d0, 6))
        # 20 trading sessions ahead does not exist -> None
        self.assertIsNone(learn._forward_return(df, d0, 20))
        # Starting at idx 2 leaves only 3 future bars -> None for 5d
        self.assertIsNone(learn._forward_return(df, df.index[2].date(), 5))

    def test_evaluate_ai_scorecard_buckets_spread_and_exits(self):
        # AAPL rallies +10% in 5d, NVDA falls -8% in 5d, MSFT flat +2% in 5d
        frames = {
            "AAPL": _make_df([100, 101, 103, 105, 108, 110]),
            "NVDA": _make_df([100, 99, 97, 95, 93, 92]),
            "MSFT": _make_df([100, 100, 101, 101, 102, 102]),
        }
        d0 = frames["AAPL"].index[0].date()
        dec_rows = [
            (d0, "AAPL", "entry_review", "approve", 0.85, {"thesis": "강한 추세"}),
            (d0, "NVDA", "entry_review", "veto", 0.2, {"thesis": "가이던스 하향"}),
            (d0, "MSFT", "intraday_open:09:35", "caution", 0.5, {"reason": "변동성"}),
        ]
        sell_rows = [
            (d0, "AAPL", "tp", Decimal("500.0"), 0.08, "익절 도달"),
            (d0, "NVDA", "sl", Decimal("-200.0"), -0.05, "손절 도달"),
        ]

        def handler(sql, params):
            if "FROM stock.autopilot_ai_decision" in sql:
                return FakeCursor(dec_rows)
            if "FROM stock.autopilot_order" in sql:
                return FakeCursor(sell_rows)
            raise AssertionError(f"Unexpected SQL: {sql}")

        sc = learn.evaluate_ai_scorecard(_mock_db(handler), "ai_hybrid_leader", frames, as_of=d0)
        self.assertEqual(sc["total_decisions"], 3)
        self.assertEqual(sc["scored_5d_total"], 3)
        self.assertEqual(sc["scored_20d_total"], 0)
        self.assertAlmostEqual(sc["by_decision"]["approve"]["avg_5d"], 0.10, places=4)
        self.assertAlmostEqual(sc["by_decision"]["veto"]["avg_5d"], -0.08, places=4)
        self.assertAlmostEqual(sc["veto_saved_rate_5d"], 1.0, places=4)
        self.assertAlmostEqual(sc["approve_vs_veto_spread_5d"], 0.18, places=4)
        self.assertEqual(sc["closed_trades"], 2)
        self.assertAlmostEqual(sc["live_win_rate"], 0.5, places=4)
        self.assertEqual(sc["by_exit_kind"]["tp"]["n"], 1)
        self.assertEqual(sc["by_exit_kind"]["sl"]["n"], 1)
        self.assertFalse(sc["ready_for_playbook"])  # closed 2 < 3 and scored 3 < 5

    def test_refresh_ai_playbook_respects_gates_and_persists_lessons(self):
        fake_sc = {
            "as_of": "2026-12-23", "bot_key": "ai_hybrid_leader",
            "total_decisions": 2, "scored_5d_total": 2, "scored_20d_total": 0,
            "by_decision": {}, "veto_saved_rate_5d": None, "approve_vs_veto_spread_5d": None,
            "closed_trades": 1, "live_win_rate": 1.0, "live_avg_ret": 0.05,
            "by_exit_kind": {}, "best_trades": [], "worst_trades": [],
            "recent_evaluated": [], "ready_for_playbook": False,
        }
        # Scheduled call skips when below gate
        with patch.object(learn, "evaluate_ai_scorecard", return_value=fake_sc):
            res = learn.refresh_ai_playbook(_mock_db(lambda *a: FakeCursor([])), force=False)
        self.assertFalse(res["updated"])
        self.assertIn("표본 부족", res["reason"])

        # Forced call generates and stores playbook
        now = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)
        inserted_row = (
            1, "ai_hybrid_leader", date(2026, 12, 23), 1, 2, "요약",
            [{"category": "entry_filter", "rule": "실적 7일 전 신규 진입 보수적 적용", "evidence": "표본 2건", "confidence": "low"}],
            {}, "gpt-5.4-mini-2026-03-17", 350, now,
        )
        fake_client = MagicMock()
        fake_client.enabled = True
        fake_client.model = "gpt-5.4-mini-2026-03-17"
        fake_client.generate.return_value = (
            learn.PlaybookUpdate(
                summary="요약",
                lessons=[learn.PlaybookLesson(
                    category="entry_filter",
                    rule="실적 7일 전 신규 진입 보수적 적용",
                    evidence="표본 2건",
                    confidence="low",
                )],
            ),
            350,
        )

        def handler(sql, params):
            if "SELECT version, bot_key" in sql:
                return FakeCursor([])
            if "INSERT INTO stock.autopilot_ai_playbook" in sql:
                return FakeCursor([inserted_row])
            raise AssertionError(f"Unexpected SQL: {sql}")

        with patch.object(learn, "evaluate_ai_scorecard", return_value=fake_sc), \
                patch.object(ai.OpenAIAutoClient, "from_env", return_value=fake_client):
            res = learn.refresh_ai_playbook(_mock_db(handler), force=True)
        self.assertTrue(res["updated"])
        self.assertEqual(res["playbook"]["version"], 1)
        self.assertEqual(len(res["playbook"]["lessons"]), 1)

    def test_review_candidate_injects_learned_playbook(self):
        captured = {}

        def fake_generate(db, role, system, payload, schema, **kw):
            captured["system"] = system
            captured["payload"] = payload
            return ai.EntryReview(
                decision="approve", conviction=0.75, sl_tighten=False,
                catalyst="실적 호조", risk_flags=[], thesis="추세 양호", invalidation="이탈",
            ), 120

        client = MagicMock()
        client.model = "gpt-5.4-mini-2026-03-17"
        client.generate.side_effect = fake_generate
        lessons = [{"category": "entry_filter", "rule": "과열 종목 추격 금지", "confidence": "medium"}]
        with patch.object(ai, "_load_cached_decision", return_value=None), \
                patch.object(ai, "_save_decision"):
            ai.review_candidate(
                MagicMock(), client, date(2026, 12, 23), "ai_hybrid_leader",
                {"symbol": "AAPL"}, {"recent_news": []}, playbook=lessons,
            )
        self.assertIn("learned_playbook", captured["payload"])
        self.assertEqual(captured["payload"]["learned_playbook"][0]["rule"], "과열 종목 추격 금지")
        self.assertIn("learned_playbook", captured["system"])

    def test_param_candidates_bounds_and_proposal_gate(self):
        base = dict(ap.PRESETS["momentum_leader"]["config"])
        cands = learn.generate_param_candidates(base)
        self.assertGreaterEqual(len(cands), 4)
        for _, cfg in cands:
            for k, (lo, hi) in learn.PARAM_BOUNDS.items():
                if k in cfg:
                    self.assertGreaterEqual(cfg[k], lo)
                    self.assertLessEqual(cfg[k], hi)

        base_m = {"sharpe": 1.0, "oos_ret": 0.10, "drawdown": -0.12, "closed_trades": 40}
        self.assertFalse(learn.passes_proposal_gate(base_m, {**base_m, "sharpe": 1.05, "oos_ret": 0.15}))  # sharpe gain too small
        self.assertFalse(learn.passes_proposal_gate(base_m, {**base_m, "sharpe": 1.20, "oos_ret": 0.11}))  # oos gain too small
        self.assertFalse(learn.passes_proposal_gate(base_m, {**base_m, "sharpe": 1.20, "oos_ret": 0.15, "drawdown": -0.15}))  # mdd worse > 1%p
        self.assertFalse(learn.passes_proposal_gate(base_m, {**base_m, "sharpe": 1.20, "oos_ret": 0.15, "closed_trades": 10}))  # too few trades
        self.assertTrue(learn.passes_proposal_gate(base_m, {**base_m, "sharpe": 1.12, "oos_ret": 0.13, "drawdown": -0.125}))

    def test_proposal_lifecycle_apply_reject_rollback(self):
        now = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)
        base_cfg = {"sl_hard_pct": 8.0}
        prop_cfg = {"sl_hard_pct": 6.5}
        bot_cfg_updates = []

        def make_row(status):
            return (7, 1, "momentum_leader", date(2026, 12, 23), status, base_cfg, prop_cfg,
                    {"sl_hard_pct": {"before": 8.0, "after": 6.5}}, {}, {}, "검증 통과", 25, now, now)

        def apply_handler(sql, params):
            if "FOR UPDATE" in sql:
                return FakeCursor([make_row("pending")])
            if "UPDATE stock.autopilot_bot" in sql:
                bot_cfg_updates.append(("apply", params[0].obj))
                return FakeCursor([])
            if "SET status='applied'" in sql:
                return FakeCursor([make_row("applied")])
            return FakeCursor([])

        applied = learn.apply_proposal(_mock_db(apply_handler), 7)
        self.assertEqual(applied["status"], "applied")
        self.assertEqual(bot_cfg_updates[-1], ("apply", prop_cfg))

        # Cannot reject an already-applied proposal
        with self.assertRaises(ValueError):
            learn.reject_proposal(_mock_db(lambda sql, p: FakeCursor([("applied",)])), 7)

        # Rollback restores exact base_config
        def rollback_handler(sql, params):
            if "FOR UPDATE" in sql:
                return FakeCursor([(7, 1, "applied", base_cfg)])
            if "UPDATE stock.autopilot_bot" in sql:
                bot_cfg_updates.append(("rollback", params[0].obj))
                return FakeCursor([])
            if "SET status='rolled_back'" in sql:
                return FakeCursor([make_row("rolled_back")])
            return FakeCursor([])

        rolled = learn.rollback_proposal(_mock_db(rollback_handler), 7)
        self.assertEqual(rolled["status"], "rolled_back")
        self.assertEqual(bot_cfg_updates[-1], ("rollback", base_cfg))

    def test_evaluate_param_proposals_skips_universe_when_live_days_low(self):
        bot_row = (1, "momentum_leader", "Momentum", "desc", Decimal("100000"),
                   {"sl_hard_pct": 8.0}, "active", None, None, None, None, None, None, None)

        def handler(sql, params):
            if "FROM stock.autopilot_bot" in sql:
                return FakeCursor([bot_row])
            if "count(*) FROM stock.autopilot_mark" in sql:
                return FakeCursor([(3,)])
            raise AssertionError(f"Unexpected SQL: {sql}")

        with patch.object(ap, "load_universe") as load_mock:
            res = learn.evaluate_param_proposals(_mock_db(handler), force=False)
        self.assertTrue(res["skipped"])
        load_mock.assert_not_called()


if __name__ == "__main__":
    unittest.main()
