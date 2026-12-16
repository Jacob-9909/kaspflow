import json
import unittest
from datetime import UTC, datetime
from io import BytesIO
from unittest.mock import patch

from paper.agents import deliberate, llm_call, llm_config
from paper.dashboard import dashboard_data, render
from paper.demo import AT, demo, example, scripted
from paper.ledger import connect, halt, mark, record, refresh_chart_history, report, resume, settle
from paper.source import MARKET, snapshot

END = datetime(2026, 11, 30, 22, tzinfo=UTC)
OPINION = {"action": "hold", "reason": "r", "evidence": ["facts"], "invalidation": "i"}


def completion(content, usage=60):
    body = {"choices": [{"finish_reason": "stop", "message": {"content": content}}]}
    if usage is not None:
        body["usage"] = {"total_tokens": usage}
    return BytesIO(json.dumps(body).encode())


def scripted_action(action, reason=None):
    def ask(role, instruction, payload):
        result = scripted(role, instruction, payload)
        if role != "verification":
            result["action"] = action
            if reason is not None:
                result["reason"] = reason
        return result
    return ask


def rising(symbol, first, last):
    """DEMO gains 1% a session from 100, SPY is flat at 500."""
    days = [str(d.date()) for d in MARKET.sessions_in_range(first, last)]
    if symbol == "SPY":
        return {day: (500, 500, 0) for day in days}
    start = MARKET.sessions.get_loc(MARKET.date_to_session("2026-11-30", "next"))
    out = {}
    for day in days:
        n = MARKET.sessions.get_loc(MARKET.date_to_session(day, "next")) - start
        out[day] = (round(100 * 1.01**n, 4), round(100 * 1.01**n, 4), 0)
    return out


class PaperTests(unittest.TestCase):
    def setUp(self):
        self.db = connect(":memory:")
        self.addCleanup(self.db.close)

    def test_close_window(self):
        run = example()
        self.assertEqual(snapshot(run, AT)["next_day"], "2026-11-30")
        for change in ({"partial_bar": True}, {"exchange": "LSE"}, {"currency": "CAD"}, {"type": "ETF"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                snapshot({**run, "quote": {**run["quote"], **change}}, AT)
        for hour in (datetime(2026, 11, 27, 17, tzinfo=UTC), END):
            with self.assertRaises(ValueError):
                snapshot(run, hour)

    def test_open_during_agent_call(self):
        with self.assertRaises(ValueError):
            record(self.db, example(), "model", scripted, iter([AT, END]).__next__)
        self.assertEqual(report(self.db)["decisions"], [])

    def test_private_fields_and_baseline_excluded(self):
        run = {**example(), "position": "SECRET", "narrative": "SECRET", "personas": "SECRET"}

        def ask(role, instructions, payload):
            text = json.dumps(payload)
            for field in ("SECRET", "baseline", "verdict"):
                self.assertNotIn(field, text)
            return scripted(role, instructions, payload)

        record(self.db, run, "model", ask, lambda: AT)
        self.assertEqual(record(self.db, run, "model", None, lambda: END), run["run_id"])

    def test_bad_evidence(self):
        with self.assertRaises(ValueError):
            record(
                self.db, example(), "model", lambda *a: {**scripted(*a), "evidence": ["missing"]}, lambda: AT
            )
        self.assertEqual(report(self.db)["decisions"], [])

    def test_key_evidence_is_selected_and_queryable(self):
        run = example()
        run["technical"]["detail"].update(above_200=False, ret_3m=0.0, auxiliary=999)
        run["fundamentals"]["facts"].update(ROIC="20%", BPS="999")
        run["news"]["aggregate"] = {"available": True, "score": 0.9, "confidence": 0.2, "labeled": 2}
        seen = {}

        def ask(role, instruction, payload):
            seen[role] = payload["evidence"]
            return scripted(role, instruction, payload)

        record(self.db, run, "model", ask, lambda: AT)
        self.assertNotIn("technical.auxiliary", seen["technical"])
        self.assertNotIn("facts.BPS", seen["fundamental"])
        self.assertNotIn("news.score", seen["fundamental"])
        self.assertIs(seen["technical"]["technical.above_200"], False)
        decision = report(self.db)["decisions"][0]
        self.assertEqual(decision["snapshot"]["evidence"]["technical.auxiliary"], 999)
        self.assertEqual(decision["evidence_inputs"]["committee"][0],
                         {"key": "technical.ret_3m", "value": 0.0, "rank": 1})
        self.assertEqual(self.db.execute("""
            SELECT evidence_key FROM decision_evidence WHERE role='fundamental' AND citation_rank=1
        """).fetchone()[0], "facts.ROIC")

        run["news"]["aggregate"]["confidence"] = 0.8
        snap = snapshot(run, AT)
        deliberate(snap, ask)
        self.assertIn("news.score", seen["fundamental"])

        def repeat_references(role, instruction, payload):
            decision = scripted(role, instruction, payload)
            decision["evidence"] *= 2
            return decision

        with self.assertRaisesRegex(ValueError, "근거 검증 실패"):
            deliberate(snap, repeat_references)

    def test_missing_evidence_abstains_without_calls(self):
        run = example()
        run["technical"]["detail"] = {"empty": None, "rsi14": float("nan")}
        run["risk"] = {}
        run["fundamentals"]["facts"] = {}
        record(self.db, run, "model", self.fail, lambda: AT)
        decision = report(self.db)["decisions"][0]
        self.assertEqual(decision["agent"], "hold")
        self.assertEqual(decision["snapshot"]["evidence"], {})
        self.assertEqual(decision["execution"]["agent"]["status"], "pending")

    def test_opposing_analysts_require_both_citations(self):
        snap = snapshot(example(), AT)
        def ask(role, instruction, payload):
            result = scripted(role, instruction, payload)
            if role == "fundamental":
                result["action"] = "sell"
            return result
        with self.assertRaisesRegex(ValueError, "양측"):
            deliberate(snap, ask)
        def balanced(role, instruction, payload):
            result = ask(role, instruction, payload)
            if role == "committee":
                result["evidence"] = ["technical.rsi14", "facts.ROE"]
            return result
        self.assertEqual(deliberate(snap, balanced)["committee"]["action"], "buy")

    def test_execution_explains_unfilled_actions(self):
        for action, price, status in (("sell", 100, "no_position"), ("buy", 2000, "below_one_share")):
            with self.subTest(action=action):
                db = connect(":memory:")
                self.addCleanup(db.close)
                record(db, example(), "model", scripted_action(action), lambda: AT)
                mark(db, "DEMO", "mid", "2026-11-30", price, price, 0, END)
                outcome = report(db)["decisions"][0]["execution"]
                self.assertEqual(outcome["agent"]["status"], status)
                self.assertEqual(outcome["baseline"]["status"], "hold")
                self.assertIsNone(outcome["agent"]["price"])

    def test_old_snapshot_still_renders(self):
        demo(self.db)
        decision = report(self.db)["decisions"][0]
        self.assertEqual(decision["execution"]["agent"]["quantity"], 9)
        self.assertEqual(decision["execution"]["agent"]["status"], "filled")
        decision["snapshot"]["evidence"] = {"technical": {"rsi14": 55}}
        for opinion in decision["opinions"].values():
            opinion["evidence"] = ["technical"]
        html = render({"portfolios": [], "fills": [], "decisions": [decision]})
        self.assertIn("rsi14", html)
        self.assertIn("체결", html)

    def test_dashboard_filter_and_evidence(self):
        demo(self.db)
        data = report(self.db)
        html = render(data, "DEMO")
        self.assertIn("가상 데이터 데모", html)
        self.assertIn("technical.rsi14 = 55", html)
        self.assertIn("판단 철회 조건", html)
        self.assertIn("+0.351%", html)
        self.assertIn("9주 × $100.0500", html)
        self.assertIn("채점 대기", html)
        other = render(data, "MSFT")
        self.assertIn("표시할 판단이 없습니다", other)
        self.assertNotIn("분석 기간 <time", other)
        self.assertNotIn("technical.rsi14 = 55", other)
        self.assertNotIn("100.0500", other)

    def test_chart_links_actual_fills_to_their_own_decisions(self):
        first = example()
        first["verdict"] = {"verdict": "buy", "contributions": {"technical": 0.3, "valuation": -0.1}}
        record(self.db, first, "model", scripted, lambda: AT)
        mark(self.db, "DEMO", "mid", "2026-11-30", 100, 104, 0, END)
        second = example()
        second.update(run_id="sell", as_of=END.isoformat())
        second["quote"]["as_of"] = second["validation"]["end"] = "2026-11-30"
        second["technical"]["detail"]["rsi14"] = 41
        record(self.db, second, "model", scripted_action("sell", "매도 근거입니다. 상세 검증 결과입니다."), lambda: END)
        tomorrow = datetime(2026, 12, 1, 22, tzinfo=UTC)
        mark(self.db, "DEMO", "mid", "2026-12-01", 105, 100, 0, tomorrow)

        data = dashboard_data(self.db)
        self.assertEqual(data["prices"]["DEMO"], {"2026-11-30": 104, "2026-12-01": 100})
        self.assertIn("종목별 최신 판단", render(data))
        html = render(data, "DEMO")
        self.assertEqual(html.count('data-trade="fill-'), 3)
        self.assertIn('data-trip="fill-64656d6f2d6561726c792d636c6f7365-agent"', html)
        self.assertIn('href="#fill-73656c6c-agent"', html)
        self.assertIn("진입 · 2026-11-30", html)
        self.assertIn("청산 · 2026-12-01", html)
        self.assertIn("판단이 바뀐 날", html)
        self.assertIn("매수에서 매도", html)
        self.assertIn("<td>RSI(14)</td><td>55</td><td>41</td>", html)
        self.assertIn('분석 기간 <time datetime="2026-11-27">2026-11-27</time> ~ '
                      '<time datetime="2026-11-30">2026-11-30</time> <span>2거래일</span>', html)
        self.assertIn('차트 기간 <time datetime="2026-11-30">2026-11-30</time> ~ '
                      '<time datetime="2026-12-01">2026-12-01</time> <span>2거래일</span>', html)
        self.assertIn('종가 · <time datetime="2026-12-01">2026-12-01</time>', html)
        self.assertIn('aria-label="2026-12-01 · 에이전트 매도 · 3개월 · $104.9475"', html)
        self.assertIn('data-chart-fill data-day="2026-12-01" data-price="104.9475"', html)
        self.assertIn("2026-11-30 판단 당시", html)
        self.assertIn('aria-label="2026-11-30 · 기존 전략 매수 · 3개월 · $100.0500"', html)
        self.assertIn("<dd>매도 근거입니다.</dd>", html)
        self.assertIn("기술 지표 +0.300 · 가치평가 -0.100", html)
        self.assertIn("거래별 실현 수익률", html)
        self.assertIn('href="#decision-73656c6c"', html)
        self.assertIn('id="decision-73656c6c"', html)
        self.assertIn('class="opinion-full"><summary>원문과 철회 조건</summary>', html)
        self.assertIn("<p>매도 근거입니다.</p>", html)
        self.assertIn("<p>매도 근거입니다. 상세 검증 결과입니다.</p>", html)
        trip, open_trade = data["round_trips"]
        self.assertEqual(trip["pnl_cents"], 4316)
        self.assertEqual(trip["entry_evidence"], "technical.rsi14")
        self.assertEqual(data["evidence_outcomes"][0][:5], ("mid", "model", 3, "technical.rsi14", 1))
        self.assertAlmostEqual(trip["return_pct"], 100 * 4316 / 90090)
        self.assertEqual((trip["entry"]["decision_day"], trip["exit"]["decision_day"]),
                         ("2026-11-27", "2026-11-30"))
        self.assertIsNone(open_trade["return_pct"])
        self.assertIn('id="trade-latest">', html)
        replay_html = render({**data, "mode": "replay"})
        self.assertIn("청산 1건 · 보유 중 1건", replay_html)
        self.assertIn("핵심 근거별 청산 결과", replay_html)
        self.assertIn("<strong>+4.79%</strong>", replay_html)
        self.assertIn("순손익 +43.16달러", replay_html)
        self.assertIn('<a class="decision-link" href="#decision-73656c6c">2026-12-01</a>', replay_html)
        self.assertLess(replay_html.index("거래별 실현 수익률"), replay_html.index("계좌별 누적 성과"))

    def test_chart_history_precedes_first_decision_without_affecting_settlement(self):
        record(self.db, example(), "model", scripted, lambda: AT)
        calls = []
        warnings = []

        def load(symbol, first, last):
            calls.append((symbol, first, last))
            return {first: (75, 80, 0), "2026-11-27": (99, 100, 0), "2026-12-01": (20, 20, 0)}

        refresh_chart_history(self.db, load, warnings.append)
        refresh_chart_history(self.db, load, warnings.append)
        first = str(MARKET.session_offset("2026-11-27", -60).date())
        self.assertEqual(calls, [("DEMO", first, "2026-11-27")])
        self.assertEqual(warnings, [])
        self.assertEqual(self.db.execute("SELECT count(*) FROM bars").fetchone()[0], 0)
        data = dashboard_data(self.db)
        self.assertEqual(data["prices"]["DEMO"], {first: 80, "2026-11-27": 100})
        html = render(data, "DEMO")
        self.assertIn(f'차트 기간 <time datetime="{first}">{first}</time>', html)
        self.assertIn('class="legend-first">첫 판단 2026-11-27</span>', html)
        self.assertIn('[["' + first + '",80.0],["2026-11-27",100.0]]', html)
        self.assertIn('id="chart-day" min="0" max="1"', html)
        self.assertIn(f"<td>{first}</td><td>80.00</td>", html)

    def test_prior_inputs_are_dated_and_exclude_future_decisions(self):
        record(self.db, example(), "model", scripted, lambda: AT)
        future = example()
        tomorrow = datetime(2026, 12, 1, 22, tzinfo=UTC)
        future.update(run_id="future", as_of=tomorrow.isoformat())
        future["quote"]["as_of"] = future["validation"]["end"] = "2026-12-01"
        record(self.db, future, "model", scripted, lambda: tomorrow)
        now = example()
        now.update(run_id="current", as_of=END.isoformat())
        now["quote"]["as_of"] = now["validation"]["end"] = "2026-11-30"
        seen = {}

        def ask(role, instruction, payload):
            seen[role] = payload["evidence"]
            return scripted(role, instruction, payload)

        record(self.db, now, "model", ask, lambda: END)
        past_rsi = "history.2026-11-27.technical.rsi14"
        past_action = "history.2026-11-27.committee.action"
        self.assertEqual(seen["technical"][past_rsi], 55)
        self.assertEqual(seen["committee"][past_action], "buy")
        self.assertNotIn(past_action, seen["technical"])
        self.assertNotIn(past_rsi, seen["fundamental"])
        self.assertFalse(any("history.2026-12-01." in key for key in seen["committee"]))
        snap = snapshot(now, END)
        snap["evidence"][past_rsi] = 55
        with self.assertRaisesRegex(ValueError, "근거 검증 실패"):
            deliberate(snap, lambda *args: {**scripted(*args), "evidence": [past_rsi]})

    def test_volatility_limits_both_books_at_execution(self):
        for vol, cap, shares in ((0.23, 1000, 9), (0.60, 500, 4), (None, 0, 0), (False, 0, 0)):
            with self.subTest(vol=vol), connect(":memory:") as db:
                self.addCleanup(db.close)
                run = example()
                run["risk"]["vol_1y"] = vol
                run["verdict"]["verdict"] = "buy"
                record(db, run, "model", scripted, lambda: AT)
                mark(db, "DEMO", "mid", "2026-11-30", 100, 104, 0, END)
                d = report(db)["decisions"][0]
                self.assertEqual(d["snapshot"]["entry_limit"]["entry_bps"], cap)
                for outcome in d["execution"].values():
                    self.assertEqual(outcome["quantity"], shares)
                    self.assertEqual(outcome["status"], "filled" if shares else "risk_blocked")

    def test_old_pending_buy_keeps_original_sizing(self):
        run = example()
        run["risk"]["vol_1y"] = 0.60
        record(self.db, run, "model", scripted, lambda: AT)
        d = report(self.db)["decisions"][0]
        del d["snapshot"]["entry_limit"]
        self.db.execute("UPDATE decisions SET snapshot=?", (json.dumps(d["snapshot"]),))
        self.db.commit()
        mark(self.db, "DEMO", "mid", "2026-11-30", 100, 104, 0, END)
        self.assertEqual(report(self.db)["fills"][0]["delta"], 9)
        self.assertIn("기존 고정 한도", render(report(self.db)))

    def test_abstention_is_not_a_hold_vote(self):
        run = example()
        run["fundamentals"]["facts"] = {}
        def ask(role, instruction, payload):
            if role == "committee":
                self.assertEqual(payload["abstained_roles"], ["fundamental"])
                self.assertEqual(list(payload["opinions"]), ["technical"])
            return scripted(role, instruction, payload)
        record(self.db, run, "model", ask, lambda: AT)
        self.assertIn("자료 부족 · 기권", render(report(self.db)))

    def test_settlement_and_repeat(self):
        demo(self.db)
        demo(self.db)
        data = report(self.db)
        self.assertEqual(len(data["fills"]), 1)
        self.assertEqual(data["portfolios"][0]["cash"], 9099.1)
        self.assertEqual(data["portfolios"][0]["equity"], 10035.1)
        self.assertEqual(data["portfolios"][1]["cash"], 10000)
        self.assertIn("demo-script", render(data))

    def test_sell_following_session(self):
        demo(self.db)
        run = example()
        run["run_id"], run["as_of"] = "demo-exit", END.isoformat()
        run["quote"]["as_of"] = run["validation"]["end"] = "2026-11-30"
        record(self.db, run, "model", scripted_action("sell"), lambda: END)
        tomorrow = datetime(2026, 12, 1, 22, tzinfo=UTC)
        for bad in [float("nan"), -1]:
            with self.assertRaises(ValueError):
                mark(self.db, "DEMO", "mid", "2026-12-01", bad, 102, 0, tomorrow)
        with self.assertRaises(ValueError):
            mark(self.db, "DEMO", "mid", "2026-12-01", 103, 102, 2, tomorrow)
        settle(self.db, tomorrow, lambda *a: {"2026-12-01": (103, 102, 0)})
        data = report(self.db)
        self.assertEqual(data["fills"][0]["delta"], -9)
        self.assertEqual(data["portfolios"][0]["shares"], 0)
        self.assertGreater(data["portfolios"][0]["cash"], 10000)

    def test_missing_session(self):
        record(self.db, example(), "model", scripted, lambda: AT)
        with self.assertRaises(ValueError):
            settle(self.db, END, lambda *a: {})
        self.assertEqual(report(self.db)["portfolios"], [])

    def test_api_budget(self):
        with (
            patch.dict("os.environ", {"OPENAI_API_KEY": "test", "PAPER_DAILY_TOKENS": "1"}),
            patch("paper.agents.urlopen") as remote,
        ):
            with self.assertRaises(ValueError):
                llm_call(self.db, "openai", "model", "system", {})
            remote.assert_not_called()
        obj = {"action": "hold", "reason": "r", "evidence": ["facts"], "invalidation": "i"}
        response = {
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(obj)}}],
            "usage": {"total_tokens": 60},
        }
        with (
            patch.dict("os.environ", {"OPENAI_API_KEY": "test"}),
            patch("paper.agents.urlopen", return_value=BytesIO(json.dumps(response).encode())) as remote,
        ):
            self.assertEqual(llm_call(self.db, "openai", "model", "system", {}), obj)
            self.assertEqual(
                json.loads(remote.call_args.args[0].data)["response_format"]["type"], "json_schema"
            )
        self.assertEqual(self.db.execute("SELECT SUM(tokens) FROM usage").fetchone()[0], 60)

    def test_nvidia_shares_the_openai_contract(self):
        with (
            patch.dict("os.environ", {"NVIDIA_API_KEY": "test"}, clear=True),
            patch("paper.agents.urlopen", return_value=completion(json.dumps(OPINION))) as remote,
        ):
            payload = {"evidence": {"technical.rsi14": 55, "facts.ROE": "18%"}}
            self.assertEqual(llm_call(self.db, "nvidia", "m", "system", payload), OPINION)
            request = remote.call_args.args[0]
            body = json.loads(request.data)
            self.assertEqual(request.full_url, "https://integrate.api.nvidia.com/v1/chat/completions")
            self.assertEqual(request.headers["Authorization"], "Bearer test")
            self.assertEqual(body["max_tokens"], 8192)
            schema = body["response_format"]["json_schema"]["schema"]
            self.assertEqual(schema["properties"]["evidence"]["items"]["enum"], ["technical.rsi14", "facts.ROE"])
            self.assertEqual(schema["properties"]["evidence"]["minItems"], 1)
            self.assertNotIn("max_completion_tokens", body)
            self.assertEqual(body["response_format"]["type"], "json_schema")
            self.assertEqual(remote.call_args.kwargs["timeout"], 200)
        with patch.dict("os.environ", {"PAPER_PROVIDER": "openrouter"}, clear=True), self.assertRaises(ValueError):
            llm_config()
        with patch.dict("os.environ", {"PAPER_PROVIDER": "nvidia"}, clear=True), self.assertRaises(ValueError):
            llm_config()
        with patch.dict("os.environ", {"PAPER_PROVIDER": "other"}, clear=True), self.assertRaises(ValueError):
            llm_config()
        with patch.dict("os.environ", {}, clear=True):
            self.assertEqual(llm_config(), ("openai", "gpt-4.1-mini"))

    def test_free_model_responses_fail_closed(self):
        bad = [completion(None), completion("```json {}```"), completion(json.dumps({"action": "buy"}))]
        for response in bad:
            with (
                self.subTest(),
                patch.dict("os.environ", {"NVIDIA_API_KEY": "test"}),
                patch("paper.agents.urlopen", return_value=response),
                self.assertRaises(ValueError),
            ):
                llm_call(self.db, "nvidia", "m", "system", {})
        # Without a usage report the conservative reservation stays on the books.
        with (
            patch.dict("os.environ", {"NVIDIA_API_KEY": "test"}),
            patch("paper.agents.urlopen", return_value=completion(json.dumps(OPINION), usage=None)),
        ):
            llm_call(self.db, "nvidia", "m", "system", {})
        self.assertGreater(self.db.execute("SELECT max(tokens) FROM usage").fetchone()[0], 600)

    def test_halt_blocks_every_write(self):
        with self.assertRaises(ValueError):
            halt(self.db, " ")
        halt(self.db, "모델 응답 점검", lambda: AT)
        for attempt in (
            lambda: record(self.db, example(), "model", scripted, lambda: AT),
            lambda: settle(self.db, END, rising),
            lambda: mark(self.db, "DEMO", "mid", "2026-11-30", 100, 104, 0, END),
        ):
            with self.assertRaisesRegex(ValueError, "정지"):
                attempt()
        data = report(self.db)
        self.assertEqual(data["control"]["reason"], "모델 응답 점검")
        self.assertIn("원장 정지 중", render(data))
        resume(self.db, lambda: END)
        record(self.db, example(), "model", scripted, lambda: AT)
        self.assertEqual(settle(self.db, END, rising), 1)
        self.assertIsNone(report(self.db)["control"])
        kinds = [r[0] for r in self.db.execute("SELECT kind FROM events ORDER BY rowid")]
        self.assertEqual(kinds, ["halt", "resume"])

    def test_benchmark_alongside_books(self):
        demo(self.db)
        data = report(self.db)
        self.assertEqual({p["benchmark_return_pct"] for p in data["portfolios"]}, {4.0})
        self.assertIn("같은 기간 SPY", render(data))
        with self.assertRaisesRegex(ValueError, "SPY"):
            settle(self.db, datetime(2026, 12, 1, 22, tzinfo=UTC),
                   lambda symbol, *a: {} if symbol == "SPY" else {"2026-12-01": (103, 102, 0)})

    def test_scorecard_grades_each_role_at_its_horizon(self):
        run = {**example(), "horizon": "short"}
        record(self.db, run, "model", scripted, lambda: AT)
        target = str(MARKET.session_offset("2026-11-27", 21).date())
        before = datetime.combine(MARKET.session_offset("2026-11-27", 20).date(), END.timetz())
        settle(self.db, before, rising)
        rows = {r["role"]: r for r in report(self.db)["scorecard"]}
        self.assertEqual({r["n_pending"] for r in rows.values()}, {1})
        settle(self.db, datetime.fromisoformat(target + "T22:00:00+00:00"), rising)
        data = report(self.db)
        rows = {r["role"]: r for r in data["scorecard"]}
        for role in ("technical", "committee"):
            self.assertEqual(rows[role]["hit_rate"], 1.0)
            self.assertEqual(rows[role]["n_directional"], 1)
        # DEMO opens the window at 100 and closes 20 sessions later; SPY is flat.
        self.assertEqual(rows["committee"]["mean_excess_pct"], round(100 * (round(1.01**20, 6) - 1), 3))
        for role in ("fundamental", "baseline"):
            self.assertEqual((rows[role]["n_views"], rows[role]["n_directional"]), (1, 0))
            self.assertIsNone(rows[role]["hit_rate"])
        html = render(data, "DEMO")
        self.assertIn("역할별 성적표", html)
        self.assertIn(f'{rows["committee"]["mean_excess_pct"]:+.3f}%p · {target} 채점', html)

    def test_scorecard_counts_abstention_and_sell_misses(self):
        run = {**example(), "horizon": "short"}
        run["fundamentals"]["facts"] = {}
        record(self.db, run, "model", scripted_action("sell"), lambda: AT)
        target = str(MARKET.session_offset("2026-11-27", 21).date())
        settle(self.db, datetime.fromisoformat(target + "T22:00:00+00:00"), rising)
        rows = {r["role"]: r for r in report(self.db)["scorecard"]}
        self.assertEqual((rows["fundamental"]["n_abstained"], rows["fundamental"]["n_views"]), (1, 0))
        self.assertEqual(rows["committee"]["hit_rate"], 0.0)
        self.assertLess(rows["committee"]["mean_excess_pct"], 0)

    def test_flat_hold_scores_relative_opportunity_after_the_horizon(self):
        run = {**example(), "horizon": "short"}
        record(self.db, run, "model", scripted_action("hold"), lambda: AT)
        target = str(MARKET.session_offset(run["quote"]["as_of"], 21).date())
        settle(self.db, datetime.fromisoformat(target + "T22:00:00+00:00"), rising)
        html = render(report(self.db))
        self.assertIn("미보유·관망 결과", html)
        self.assertIn("<td>1개월</td><td>0</td><td>0</td><td>1</td><td>0</td>", html)

    def test_settle_backfills_bars_for_old_ledgers(self):
        demo(self.db)
        with self.db:
            self.db.execute("DELETE FROM bars")
        tomorrow = datetime(2026, 12, 1, 22, tzinfo=UTC)
        calls = []
        def bars(symbol, first, last):
            calls.append((symbol, first, last))
            return {"2026-11-30": (100, 104, 0), "2026-12-01": (103, 102, 0)}
        self.assertEqual(settle(self.db, tomorrow, bars), 1)
        self.assertEqual(sorted(calls), [("DEMO", "2026-11-30", "2026-12-01"), ("SPY", "2026-11-30", "2026-12-01")])
        self.assertEqual(self.db.execute("SELECT count(*) FROM bars").fetchone()[0], 4)
        self.assertEqual(self.db.execute("SELECT count(*) FROM marks").fetchone()[0], 4)

    def test_static_export_links_symbols(self):
        import tempfile
        from pathlib import Path

        from paper.dashboard import export

        demo(self.db)
        with tempfile.TemporaryDirectory() as out:
            self.assertEqual(export(self.db, out, END), 2)
            index = Path(out, "index.html").read_text()
            self.assertIn('<a href="/DEMO">DEMO</a>', index)
            self.assertIn('list="symbol-options"', index)
            self.assertNotIn('class="chart-pane"', index)
            self.assertIn("2026-11-30T22:00+00:00 원장 기준 스냅샷", index)
            self.assertIn('value="DEMO" autocomplete="off"', Path(out, "DEMO.html").read_text())
            self.assertTrue(json.loads(Path(out, "vercel.json").read_text())["cleanUrls"])

    def test_overview_shows_hold_without_fill_and_removes_markup_from_summary(self):
        record(self.db, example(), "model",
               scripted_action("hold", "**관망**입니다."),
               lambda: AT)
        html = render(report(self.db))
        self.assertIn('<span class="signal-status">체결 없음</span>', html)
        self.assertIn("<p>관망입니다.</p>", html)
        self.assertNotIn('class="chart-pane"', html)

    def test_watchlist_decides_each_symbol_and_reports_failures(self):
        import tempfile
        from contextlib import redirect_stderr, redirect_stdout
        from io import StringIO
        from pathlib import Path

        import paper.__main__ as cli

        def latest(base, symbol):
            if symbol == "BAD":
                raise cli.MissingAnalysis("분석 기록이 없습니다")
            if symbol == "ERR":
                raise OSError("자료 조회 실패")
            if symbol == "OLD":
                return {**example(), "symbol": symbol, "quote": {**example()["quote"], "symbol": symbol, "as_of": "2026-11-25"}}
            return {**example(), "run_id": f"run-{symbol}", "symbol": symbol,
                    "quote": {**example()["quote"], "symbol": symbol}}

        watchlist = BytesIO(json.dumps({"items": [{"symbol": s} for s in ("AAA", "BAD", "BBB", "OLD", "ERR")]}).encode())
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp, "w.db")
            with (
                patch("sys.argv", ["paper", "--db", str(db), "decide", "--watchlist", "--base", "http://k"]),
                patch.dict("os.environ", {"PAPER_PROVIDER": "openai"}, clear=True),
                patch.object(cli, "load_env_file"),
                patch.object(cli, "urlopen", return_value=watchlist),
                patch.object(cli, "latest_run", side_effect=latest),
                patch.object(cli, "llm_call", side_effect=lambda db, p, m, role_system, payload, schema:
                             scripted("verification" if "approved" in schema["properties"] else None, None, payload)),
                patch.object(cli, "utcnow", return_value=AT),
                redirect_stdout(StringIO()) as out,
                redirect_stderr(StringIO()) as err,
                self.assertRaisesRegex(ValueError, "5개 중 3개 실패: BAD, OLD, ERR"),
            ):
                cli.main()
            self.assertIn("AAA run-AAA", out.getvalue())
            self.assertIn("BBB run-BBB", out.getvalue())
            self.assertIn("BAD 건너뜀", err.getvalue())
            with connect(db) as check:
                self.assertEqual(check.execute("SELECT count(*) FROM decisions").fetchone()[0], 2)
                data = report(check)
                self.assertEqual(data["batch"]["symbols"],
                                 {"AAA": "recorded", "BAD": "missing", "BBB": "recorded", "ERR": "failed", "OLD": "missing"})
                html = render(data)
                self.assertIn("완료 2/5 · 분석 누락 2 · 판단 실패 1", html)
                self.assertIn("저장된 판단이 없습니다.", html)

    def test_replay_judges_each_stored_run_at_its_own_time(self):
        import tempfile
        from pathlib import Path

        from paper.ledger import mark_replay, mode
        from paper.replay import replay

        later = example()
        later["run_id"], later["as_of"] = "demo-later", END.isoformat()
        later["quote"]["as_of"] = later["validation"]["end"] = "2026-11-30"
        same_day = {**example(), "run_id": "demo-same-day", "as_of": "2026-11-27T19:00:00+00:00"}
        runs = {"demo-early-close": example(), "demo-same-day": same_day, "demo-later": later}
        seen = []

        def ask_with(db):
            def ask(role, instruction, payload):
                seen.append(payload["day"])
                return scripted(role, instruction, payload)
            return ask

        def load(base, run_id):
            if run_id == "broken":
                raise KeyError("quote")
            return runs[run_id]

        logs = []
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "b.db")
            with connect(path) as db:
                mark_replay(db)
            result = replay(path, "http://k", ["DEMO"], "model", ask_with, logs.append, 1, load=load,
                            list_runs=lambda base, s: ["demo-early-close", "broken", "demo-same-day", "demo-later"])
            self.assertEqual(result, [("DEMO", 2, 1, 1)])
            with self.assertRaisesRegex(ValueError, "새 --db"):
                replay(path, "http://k", ["DEMO"], "other-model", ask_with, logs.append, 1)
            self.assertIn("broken 건너뜀", logs[0])
            db = connect(path)
            self.addCleanup(db.close)
            self.assertEqual(mode(db), "replay")
            rows = db.execute("SELECT id, day, decided_at FROM decisions ORDER BY day").fetchall()
            # The same-day rerun keeps the first analysis, and each decision is stamped at its analysis time.
            self.assertEqual([tuple(r) for r in rows], [
                ("demo-early-close", "2026-11-27", AT.isoformat()),
                ("demo-later", "2026-11-30", END.isoformat()),
            ])
            self.assertEqual(seen.count("2026-11-27"), 5)
            settle(db, datetime(2026, 12, 1, 22, tzinfo=UTC), rising)
            data = report(db)
            self.assertEqual(data["mode"], "replay")
            html = render(data, "", "2026-12-01T22:00+00:00", "/backtest", True)
            self.assertIn("저장된 분석 재생 백테스트", html)
            self.assertIn('<a href="/backtest/DEMO">DEMO</a>', html)
            self.assertIn('<a href="/backtest" aria-current="page">분석 재생 백테스트</a>', html)
            # A rerun that fills a session already settled must reach the books.
            from paper.ledger import resettle
            with db:
                db.execute("DELETE FROM decisions WHERE id='demo-later'")
            db.execute("DELETE FROM marks")
            settle(db, datetime(2026, 12, 1, 22, tzinfo=UTC), rising)
            replay(path, "http://k", ["DEMO"], "model", lambda conn: scripted_action("sell"),
                   logs.append, 1, load=load, list_runs=lambda base, s: ["demo-later"])
            self.assertEqual(settle(db, datetime(2026, 12, 1, 22, tzinfo=UTC), rising), 0)
            self.assertNotEqual(report(db)["decisions"][0]["execution"]["agent"]["status"], "filled")
            self.assertEqual(resettle(db, datetime(2026, 12, 1, 22, tzinfo=UTC), rising), 2)
            self.assertEqual(report(db)["decisions"][0]["execution"]["agent"]["status"], "filled")
            with self.assertRaises(ValueError):
                resettle(self.db, END, rising)

    def test_failed_rebuild_leaves_replay_marks_and_bars_untouched(self):
        from paper.ledger import mark_replay, resettle

        mark_replay(self.db)
        for symbol in ("AAA", "ZZZ"):
            run = example()
            run["run_id"] = run["symbol"] = run["quote"]["symbol"] = symbol
            record(self.db, run, "model", scripted, lambda: AT)
        settle(self.db, END, rising)
        before = report(self.db)
        bars = self.db.execute("SELECT count(*) FROM bars").fetchone()[0]

        def splits(symbol, first, last):
            return {"2026-12-01": (52, 54, 2 if symbol == "AAA" else 0)}

        with self.assertRaisesRegex(ValueError, "분할"):
            resettle(self.db, datetime(2026, 12, 1, 22, tzinfo=UTC), splits)
        self.assertEqual(report(self.db), before)
        self.assertEqual(self.db.execute("SELECT count(*) FROM bars").fetchone()[0], bars)

    def test_input_comparison_requires_matching_models_runs_and_prices(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from paper.ledger import mark_replay
        from paper.replay import compare_replays

        with TemporaryDirectory() as directory:
            paths = [Path(directory, policy + ".db") for policy in ("full", "core")]
            for path, policy in zip(paths, ("full", "core"), strict=True):
                db = connect(path)
                try:
                    mark_replay(db)
                    run = example()
                    run["technical"]["detail"]["extra"] = 99

                    def ask(role, instructions, payload):
                        if role == "technical":
                            self.assertEqual("technical.extra" in payload["evidence"], policy == "full")
                        return scripted(role, instructions, payload)

                    record(db, run, "model", ask, lambda: AT, input_policy=policy)
                    settle(db, END, rising)
                    with db:
                        db.execute("INSERT INTO usage VALUES ('2026-11-30',?)", (100 if policy == "full" else 50,))
                finally:
                    db.close()
            comparison = compare_replays(paths)
            self.assertEqual(comparison["settled_to"], "2026-11-30")
            self.assertEqual(comparison["symbols"], ["DEMO"])
            self.assertEqual([(*row[:5], row[-1]) for row in comparison["rows"]],
                             [("full", 1, 0, 1, None, 100), ("core", 1, 0, 1, None, 50)])
            db = connect(paths[1])
            try:
                with db:
                    db.execute("UPDATE bars SET close='102' WHERE symbol='DEMO'")
                with self.assertRaisesRegex(ValueError, "시세가 다릅니다"):
                    compare_replays(paths)
            finally:
                db.close()

    def test_replay_and_live_ledgers_stay_apart(self):
        from paper.ledger import mark_replay

        record(self.db, example(), "model", scripted, lambda: AT)
        with self.assertRaisesRegex(ValueError, "별도 DB"):
            mark_replay(self.db)

    def test_nested_export_has_no_vercel_config(self):
        import tempfile
        from pathlib import Path

        from paper.dashboard import export

        demo(self.db)
        with tempfile.TemporaryDirectory() as out:
            export(self.db, out, END, "/backtest", True)
            self.assertFalse(Path(out, "vercel.json").exists())
            self.assertIn('href="/backtest/DEMO"', Path(out, "index.html").read_text())

    def test_integrated_navigation_stays_under_paper(self):
        demo(self.db)
        data = dashboard_data(self.db)
        live = render(data, "", "2026-12-01T22:00+00:00", "/paper", True)
        replay = render(data, "", "2026-12-01T22:00+00:00", "/paper/backtest", True)
        self.assertIn('<a href="/paper" aria-current="page">운영 원장</a>', live)
        self.assertIn('<a href="/paper/backtest">분석 재생 백테스트</a>', live)
        self.assertIn('<a href="/paper/backtest" aria-current="page">분석 재생 백테스트</a>', replay)
        self.assertIn('href="/"', live)
        self.assertIn('<script src="/paper/dashboard.js"></script>', live)
