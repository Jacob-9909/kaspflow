"""OpenAI GPT-5.4-mini AI 트레이딩 데스크 계층 및 ai_hybrid_leader 통합 테스트."""
import json
import sys
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import autopilot as ap
import autopilot_ai as ai


def _feat(close=100.0, sma20=98.0, sma50=95.0, sma200=90.0, rsi14=55.0, atr14=2.0,
          ret_63=0.12, ret_126=0.25, vol_60=0.22, dv20=50_000_000.0, rel_6m=0.10):
    return {
        "open": close, "high": close + 1.0, "low": close - 1.0, "close": close,
        "sma20": sma20, "sma50": sma50, "sma200": sma200, "rsi14": rsi14, "atr14": atr14,
        "ret_63": ret_63, "ret_126": ret_126, "ret_252": 0.40,
        "vol_60": vol_60, "vol_20": vol_60, "dollar_vol_20": dv20, "rel_6m": rel_6m,
    }


def _bar(o, h, l, c):
    return {"open": o, "high": h, "low": l, "close": c, "dividend": 0.0, "split": 0.0}


class AutopilotAITest(unittest.TestCase):
    def test_disabled_without_api_key(self):
        client = ai.OpenAIAutoClient("", model="gpt-5.4-mini-2026-03-17")
        self.assertFalse(client.enabled)
        with self.assertRaises(ai.AIUnavailable):
            client.generate(None, "test", "sys", {"x": 1}, ai.EntryReview)

    def test_strict_schema_and_gpt5_request_params_and_retry(self):
        seen_bodies = []
        attempts = {"n": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            attempts["n"] += 1
            seen_bodies.append(json.loads(request.content.decode("utf-8")))
            if attempts["n"] == 1:
                return httpx.Response(429, json={"error": "rate limit"})
            return httpx.Response(200, json={
                "usage": {"prompt_tokens": 120, "completion_tokens": 80, "total_tokens": 200},
                "choices": [{
                    "finish_reason": "stop",
                    "message": {
                        "content": json.dumps({
                            "decision": "approve",
                            "conviction": 0.85,
                            "sl_tighten": True,
                            "catalyst": "실적 서프라이즈",
                            "risk_flags": ["단기 과열"],
                            "thesis": "강한 성장 모멘텀 유지",
                            "invalidation": "50일선 이탈",
                        }),
                    },
                }],
            })

        client = ai.OpenAIAutoClient(
            "sk-test", model="gpt-5.4-mini-2026-03-17",
            daily_limit=1_500_000, transport=httpx.MockTransport(handler),
        )
        with patch("autopilot_ai.time.sleep", return_value=None):
            parsed, tokens = client.generate(None, "entry_review", "sys", {"symbol": "NVDA"}, ai.EntryReview)
        self.assertEqual(attempts["n"], 2)
        self.assertEqual(tokens, 200)
        self.assertEqual(parsed.decision, "approve")
        body = seen_bodies[0]
        self.assertEqual(body["model"], "gpt-5.4-mini-2026-03-17")
        self.assertIn("max_completion_tokens", body)
        self.assertNotIn("max_tokens", body)
        self.assertNotIn("temperature", body)
        self.assertNotIn("top_p", body)
        schema = body["response_format"]["json_schema"]["schema"]
        self.assertEqual(schema["additionalProperties"], False)
        self.assertEqual(set(schema["required"]), set(schema["properties"].keys()))

    def test_token_budget_guard_blocks_over_limit(self):
        client = ai.OpenAIAutoClient("sk-test", daily_limit=1000)
        with patch.object(client, "_used_tokens", return_value=950):
            with self.assertRaises(ai.TokenBudgetExceeded):
                client.generate(None, "entry_review", "sys", {"symbol": "AAPL"}, ai.EntryReview)

    def test_veto_committee_conviction_sizing_and_sl_tighten(self):
        cfg = {**ap.PRESETS["ai_hybrid_leader"]["config"], "fee_bps": 0, "slip_bps": 0}
        feats = {
            "VETO": _feat(rel_6m=0.50, atr14=4.0),
            "HIGH": _feat(rel_6m=0.30, atr14=4.0),
            "LOWC": _feat(rel_6m=0.25, atr14=4.0),
        }
        sectors = {"VETO": "Tech", "HIGH": "Health", "LOWC": "Industrials"}
        overlay = {
            "entry_reviews": {
                "VETO": {"decision": "veto", "conviction": 0.1, "sl_tighten": False, "thesis": "소송", "invalidation": ""},
                "HIGH": {"decision": "approve", "conviction": 0.95, "sl_tighten": True, "catalyst": "호실적", "thesis": "성장", "invalidation": "50일선"},
                "LOWC": {"decision": "caution", "conviction": 0.30, "sl_tighten": False, "catalyst": "실적대기", "thesis": "관찰", "invalidation": "50일선"},
            },
            "committee_selected": ["HIGH", "LOWC", "VETO"],
            "position_watches": {},
        }
        m1, _, _ = ap.step_autopilot_day(
            "ai_hybrid_leader", cfg, None, date(2026, 1, 2),
            {s: _bar(100, 101, 99, 100) for s in feats}, feats, sectors, "risk_on",
            capital=100000, ai_overlay=overlay, can_trade=False,
        )
        # VETO blocked even though top quant score & listed in committee
        self.assertEqual([o["symbol"] for o in m1["state"]["pending_orders"]], ["HIGH", "LOWC"])
        m2, o2, _ = ap.step_autopilot_day(
            "ai_hybrid_leader", cfg, m1["state"], date(2026, 1, 5),
            {s: _bar(100, 101, 99, 100) for s in feats}, feats, sectors, "risk_on",
            capital=100000, can_trade=True,
        )
        buys = {o["symbol"]: o["qty"] for o in o2 if o["side"] == "buy"}
        # sl_tighten tightens HIGH stop_px: sl_dist = min(2.5*0.8*4=8, 8*0.8=6.4) -> 93.6
        self.assertAlmostEqual(float(m2["state"]["positions"]["HIGH"]["stop_px"]), 93.6, places=2)
        # LOWC stop_px normal: 92.0
        self.assertAlmostEqual(float(m2["state"]["positions"]["LOWC"]["stop_px"]), 92.0, places=2)
        # HIGH conviction (0.95) gets larger qty than LOWC caution (0.30)
        self.assertGreater(buys["HIGH"], buys["LOWC"])

    def test_position_watch_tighten_stop_and_ai_risk_exit(self):
        cfg = {**ap.PRESETS["ai_hybrid_leader"]["config"], "fee_bps": 0, "slip_bps": 0}
        state = ap.initial_state(100000)
        for sym in ("TIGHT", "EXITME"):
            state["positions"][sym] = {
                "qty": 50, "cost_basis": "5000", "avg_cost": "100", "entry_px": "100",
                "entry_atr": "2", "entry_day": "2026-01-02", "hold_days": 3, "high": "103",
                "close": "102", "market_value": "5100", "stop_px": "95", "target_px": "120",
                "trailing_px": None, "sector": "Tech", "entry_reason": "t", "thesis": "t", "invalidation": "i", "score_detail": {},
            }
        overlay = {
            "entry_reviews": {},
            "committee_selected": None,
            "position_watches": {
                "TIGHT": {"action": "tighten_stop", "severity": "medium", "reason": "실적 임박", "risk_flags": ["실적"]},
                "EXITME": {"action": "exit", "severity": "high", "reason": "SEC 조사 착수", "risk_flags": ["규제"]},
            },
        }
        m1, _, _ = ap.step_autopilot_day(
            "ai_hybrid_leader", cfg, state, date(2026, 1, 6),
            {"TIGHT": _bar(102, 103, 101, 102), "EXITME": _bar(102, 103, 101, 102)},
            {"TIGHT": _feat(close=102, sma50=95), "EXITME": _feat(close=102, sma50=95)},
            {"TIGHT": "Tech", "EXITME": "Tech"}, "risk_on", capital=100000, ai_overlay=overlay, can_trade=True,
        )
        # TIGHT trailing_px tightened to max(102 - 1.2*2, 95) = 99.6
        self.assertAlmostEqual(float(m1["state"]["positions"]["TIGHT"]["trailing_px"]), 99.6, places=2)
        sells = [o for o in m1["state"]["pending_orders"] if o["side"] == "sell"]
        self.assertEqual(len(sells), 1)
        self.assertEqual(sells[0]["symbol"], "EXITME")
        self.assertEqual(sells[0]["exit_kind"], "ai_risk")

    def test_intraday_open_gate_and_watch_caching_and_params(self):
        seen_bodies = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            seen_bodies.append(body)
            name = body["response_format"]["json_schema"]["name"]
            if name == "OpenGateReview":
                content = {"action": "caution", "sl_tighten": True, "reason": "갭상승 주의", "risk_flags": ["갭"]}
            else:
                content = {"action": "tighten_stop", "severity": "medium", "reason": "변동성 확대", "risk_flags": ["변동성"]}
            return httpx.Response(200, json={
                "usage": {"prompt_tokens": 50, "completion_tokens": 30, "total_tokens": 80},
                "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(content)}}],
            })

        saved = []
        client = ai.OpenAIAutoClient("sk-test", model="gpt-5.4-mini-2026-03-17", transport=httpx.MockTransport(handler))
        with (
            patch.object(ai, "_load_cached_decision", return_value=None),
            patch.object(ai, "_save_decision", side_effect=lambda *args: saved.append(args)),
            patch.object(client, "_used_tokens", return_value=0),
            patch.object(client, "_record_usage", return_value=None),
        ):
            gate = ai.review_open_gate(
                None, client, date(2026, 1, 5), "09:35", "ai_hybrid_leader",
                {"symbol": "NVDA", "reason": "선별"}, 104.0, 100.0, {"recent_news": []},
            )
            watch = ai.watch_position_intraday(
                None, client, date(2026, 1, 5), "10:45", "ai_hybrid_leader", "NVDA",
                {"entry_px": "100", "stop_px": "92", "target_px": "120", "hold_days": 2},
                {"open": 104.0, "high": 105.0, "low": 100.0, "close": 100.5},
                {"recent_news": []}, trigger="drop_alert",
            )
        self.assertEqual(gate["action"], "caution")
        self.assertEqual(gate["gap_pct"], 4.0)
        self.assertEqual(watch["action"], "tighten_stop")
        self.assertEqual(saved[0][4], "intraday_open:09:35")
        self.assertEqual(saved[1][4], "intraday_alert:10:45")
        for b in seen_bodies:
            self.assertIn("max_completion_tokens", b)
            self.assertNotIn("temperature", b)
            self.assertNotIn("top_p", b)


if __name__ == "__main__":
    unittest.main()
