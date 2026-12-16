import json
import unittest
from unittest.mock import patch

from paper.agents import deliberate, llm_call
from paper.dashboard import render
from paper.demo import AT, example, scripted
from paper.ledger import connect, record, report
from paper.source import snapshot
from test_paper import completion


def reviewed(role, instruction, payload):
    if role == "verification":
        return {"approved": True, "reason": "인용과 결론이 원자료에 부합함",
                "evidence": [next(iter(payload["evidence"]))]}
    return scripted(role, instruction, payload)


class DeliberationTests(unittest.TestCase):
    def setUp(self):
        self.db = connect(":memory:")
        self.addCleanup(self.db.close)

    def test_five_calls_keep_analysts_independent_and_store_review(self):
        calls = []

        def ask(role, instruction, payload):
            calls.append(role)
            if role in ("technical", "fundamental"):
                self.assertNotIn("opinions", payload)
            if role == "critic":
                self.assertEqual(set(payload["opinions"]), {"technical", "fundamental"})
            if role == "committee":
                self.assertIn("critic", payload)
            if role == "verification":
                self.assertEqual(payload["candidate"]["action"], "buy")
            return reviewed(role, instruction, payload)

        record(self.db, example(), "model", ask, lambda: AT)
        self.assertEqual(calls, ["technical", "fundamental", "critic", "committee", "verification"])
        decision = report(self.db)["decisions"][0]
        self.assertEqual(set(decision["opinions"]), {"technical", "fundamental", "committee"})
        trace = decision["snapshot"]["deliberation"]
        self.assertEqual(trace["draft"]["action"], "buy")
        self.assertTrue(trace["reviews"][0]["approved"])
        self.assertFalse(trace["revised"])
        self.assertEqual(decision["snapshot"]["input_version"], 3)

    def test_rejected_draft_is_revised_once_and_verified_again(self):
        calls = []

        def ask(role, instruction, payload):
            calls.append(role)
            result = reviewed(role, instruction, payload)
            if role == "verification":
                result["approved"] = calls.count(role) > 1
                result["reason"] = "제공하지 않은 수치 <unsafe>" if not result["approved"] else "수정 완료"
            if role == "committee" and calls.count(role) == 2:
                self.assertIn("<unsafe>", payload["review"]["reason"])
                self.assertEqual(payload["candidate"]["action"], "buy")
                result["action"] = "hold"
            return result

        record(self.db, example(), "model", ask, lambda: AT)
        self.assertEqual(calls, ["technical", "fundamental", "critic", "committee", "verification",
                                 "committee", "verification"])
        decision = report(self.db)["decisions"][0]
        self.assertEqual(decision["agent"], "hold")
        trace = decision["snapshot"]["deliberation"]
        self.assertEqual([r["approved"] for r in trace["reviews"]], [False, True])
        self.assertTrue(trace["revised"])

    def test_second_rejection_prevents_recording(self):
        calls = []

        def ask(role, instruction, payload):
            calls.append(role)
            result = reviewed(role, instruction, payload)
            if role == "verification":
                result["approved"] = False
            return result

        with self.assertRaisesRegex(ValueError, "최종 검증"):
            record(self.db, example(), "model", ask, lambda: AT)
        self.assertEqual(len(calls), 7)
        self.assertEqual(self.db.execute("SELECT count(*) FROM decisions").fetchone()[0], 0)
        self.assertEqual(self.db.execute("SELECT count(*) FROM decision_evidence").fetchone()[0], 0)

    def test_review_contract_rejects_bad_types_and_evidence(self):
        for update in ({"approved": "true"}, {"approved": 1}, {"reason": " "},
                       {"evidence": []}, {"evidence": ["unknown"]},
                       {"evidence": ["technical.rsi14", "technical.rsi14"]}, {"extra": True}):
            with self.subTest(update=update):
                def ask(role, instruction, payload):
                    result = reviewed(role, instruction, payload)
                    return {**result, **update} if role == "verification" else result
                with self.assertRaises(ValueError):
                    deliberate(snapshot(example(), AT), ask)

    def test_review_cannot_cite_only_old_values(self):
        snap = snapshot(example(), AT)
        old = "history.2026-11-26.committee.action"
        snap["evidence"][old] = "buy"

        def ask(role, instruction, payload):
            result = reviewed(role, instruction, payload)
            if role == "verification":
                self.assertIn(old, payload["evidence"])
                result["evidence"] = [old]
            return result

        with self.assertRaisesRegex(ValueError, "근거 검증 실패"):
            deliberate(snap, ask)

    def test_completed_old_decision_is_reused_without_rejudging(self):
        run = example()
        record(self.db, run, "old-model", reviewed, lambda: AT)
        old = report(self.db)["decisions"][0]["snapshot"]
        old["input_version"] = 2
        del old["deliberation"]
        with self.db:
            self.db.execute("UPDATE decisions SET snapshot=?", (json.dumps(old),))
        self.assertEqual(record(self.db, run, "new-model", self.fail, lambda: AT), run["run_id"])
        row = report(self.db)["decisions"][0]
        self.assertEqual(row["model"], "old-model")
        self.assertEqual(row["snapshot"]["input_version"], 2)

    def test_revision_still_requires_both_opposing_analysts(self):
        committees = 0

        def ask(role, instruction, payload):
            nonlocal committees
            result = reviewed(role, instruction, payload)
            if role == "fundamental":
                result["action"] = "sell"
            if role == "committee":
                committees += 1
                result["evidence"] = ["technical.rsi14", "facts.ROE"] if committees == 1 else ["facts.ROE"]
            if role == "verification":
                result["approved"] = False
            return result

        with self.assertRaisesRegex(ValueError, "양측"):
            deliberate(snapshot(example(), AT), ask)

    def test_no_current_evidence_means_no_calls(self):
        snap = snapshot(example(), AT)
        snap["evidence"] = {}
        result = deliberate(snap, self.fail)
        self.assertEqual(result["committee"]["action"], "hold")

    def test_dashboard_shows_review_history_and_escapes_model_text(self):
        def ask(role, instruction, payload):
            result = reviewed(role, instruction, payload)
            result["reason"] = "검토 내용 <script>alert(1)</script>"
            return result

        record(self.db, example(), "model", ask, lambda: AT)
        data = report(self.db)
        html = render(data)
        self.assertTrue("반론과 최종 검증" in html)
        self.assertTrue("1차 검증 · 승인" in html)
        self.assertIn("검토 내용 &lt;script&gt;alert(1)&lt;/script&gt;", html)
        self.assertNotIn("검토 내용 <script>", html)
        del data["decisions"][0]["snapshot"]["deliberation"]
        self.assertNotIn("반론과 최종 검증", render(data))

    def test_verification_schema_reaches_provider(self):
        from paper.agents import REVIEW_SCHEMA

        payload = {"evidence": {"technical.rsi14": 55}}
        obj = reviewed("verification", "", payload)
        with patch.dict("os.environ", {"NVIDIA_API_KEY": "test"}, clear=True), \
                patch("paper.agents.wait_for_slot"), \
                patch("paper.agents.urlopen", return_value=completion(json.dumps(obj))) as remote:
            self.assertEqual(llm_call(self.db, "nvidia", "m", "system", payload, schema=REVIEW_SCHEMA), obj)
            body = json.loads(remote.call_args.args[0].data)
            schema = body["response_format"]["json_schema"]["schema"]
            self.assertEqual(schema["properties"]["approved"]["type"], "boolean")
            self.assertEqual(schema["properties"]["evidence"]["items"]["enum"], ["technical.rsi14"])
            self.assertEqual(schema["properties"]["evidence"]["maxItems"], 1)
            self.assertEqual(body["max_tokens"], 8192)

    def test_nvidia_slots_are_spaced_for_replay_threads(self):
        import paper.agents as agents

        with patch.object(agents, "_next_request", {}), \
                patch("paper.agents.time.monotonic", return_value=100), \
                patch("paper.agents.time.sleep") as sleep:
            agents.wait_for_slot("nvidia")
            sleep.assert_not_called()
            agents.wait_for_slot("nvidia")
            sleep.assert_called_once_with(1.5)

    def test_ultra_uses_documented_high_reasoning_without_changing_other_models(self):
        for provider, model, expected in (("nvidia", "nvidia/nemotron-3-ultra-550b-a55b", True),
                                           ("nvidia", "other-model", False), ("openai", "model", False)):
            with self.subTest(provider=provider, model=model), \
                    patch.dict("os.environ", {"NVIDIA_API_KEY": "test", "OPENAI_API_KEY": "test"}, clear=True), \
                    patch("paper.agents.wait_for_slot"), \
                    patch("paper.agents.urlopen", return_value=completion(json.dumps(scripted(None, None,
                          {"evidence": {"technical.rsi14": 55}})))) as remote:
                llm_call(self.db, provider, model, "system", {"evidence": {"technical.rsi14": 55}})
                body = json.loads(remote.call_args.args[0].data)
                self.assertEqual("chat_template_kwargs" in body, expected)
                if expected:
                    self.assertEqual(body["chat_template_kwargs"], {"enable_thinking": True})


if __name__ == "__main__":
    unittest.main()
