from datetime import UTC, datetime

from .ledger import record, settle

DAY = "2026-11-27"  # Friday after Thanksgiving, 13:00 New York close.
AT = datetime(2026, 11, 27, 18, 5, tzinfo=UTC)


def example():
    absent = {"available": False}
    return {
        "run_id": "demo-early-close",
        "symbol": "DEMO",
        "horizon": "mid",
        "as_of": AT.isoformat(),
        "quote": {
            "symbol": "DEMO",
            "currency": "USD",
            "type": "EQUITY",
            "exchange": "NYSE",
            "as_of": DAY,
            "partial_bar": False,
        },
        "validation": {"end": DAY, "strategies": []},
        "technical": {"available": True, "detail": {"rsi14": 55}},
        "regime": absent,
        "risk": {"vol_1y": 0.23},
        "verdict": {"verdict": "hold"},
        "fundamentals": {
            "quality": absent,
            "valuation": absent,
            "consensus": absent,
            "facts": {"ROE": "18%"},
        },
        "news": {"aggregate": absent},
    }


def scripted(role, instruction, payload):
    if role == "verification":
        return {"approved": True, "reason": "실행 확인용 고정 검증",
                "evidence": [next(iter(payload["evidence"]))]}
    action = "hold" if role == "fundamental" else "buy"
    return {
        "action": action,
        "reason": "실행 확인용 고정 응답",
        "evidence": [next(iter(payload["evidence"]))],
        "invalidation": "다음 일봉에서 다시 평가",
    }


def demo(db):
    record(db, example(), "demo-script", scripted, lambda: AT)
    settle(db, datetime(2026, 11, 30, 22, tzinfo=UTC), lambda *args: {"2026-11-30": (100, 104, 0)})
