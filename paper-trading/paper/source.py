import json
import math
import re
from datetime import UTC, datetime
from urllib.request import urlopen
from uuid import UUID

import exchange_calendars as xcals

MARKET = xcals.get_calendar("XNYS")
EXCHANGES = {
    "nyse",
    "nyq",
    "nms",
    "ngm",
    "ncm",
    "ase",
    "pcx",
    "bts",
    "new york stock exchange",
    "nyse american",
    "nysearca",
    "nyse arca",
    "nasdaqgs",
    "nasdaqgm",
    "nasdaqcm",
    "nasdaq",
    "bats",
}
ACTIONS = ("buy", "hold", "sell")


def utcnow():
    return datetime.now(UTC)


def fetch(base, run_id):
    endpoint = f"{base.rstrip('/')}/runs/{UUID(run_id)}"
    with urlopen(endpoint, timeout=20) as response:
        run = json.load(response)
    if run["run_id"] != run_id:
        raise ValueError("분석 ID 불일치")
    return run


def snapshot(run, now):
    quote = run["quote"]
    symbol = run["symbol"]
    if not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,14}", symbol) or quote["symbol"] != symbol:
        raise ValueError("미국 종목 코드 오류")
    if (quote["currency"], quote["type"]) != ("USD", "EQUITY") or quote["exchange"].lower() not in EXCHANGES:
        raise ValueError("미국 거래소 USD 주식만 지원합니다")
    day = quote["as_of"]
    if quote["partial_bar"] is not False or run["validation"]["end"] != day or not MARKET.is_session(day):
        raise ValueError("확정 일봉과 검증일이 일치해야 합니다")
    next_day = MARKET.next_session(day)
    created = datetime.fromisoformat(run["as_of"])
    if not MARKET.session_close(day) <= created <= now < MARKET.session_open(next_day):
        raise ValueError("분석일 장 마감부터 다음 정규장 개장 전까지 판단할 수 있습니다")
    horizon = run["horizon"]
    verdict = run["verdict"]
    baseline = verdict["verdict"]
    if horizon not in ("short", "mid", "long") or baseline not in ACTIONS:
        raise ValueError("판단 기간 또는 기존 판단 오류")
    evidence = {}
    for key in ("technical", "regime"):
        module = run[key]
        if module["available"]:
            evidence[key] = module["detail"]
    for strategy in run["validation"]["strategies"]:
        if strategy["weight"] > 0 and strategy.get("wf"):
            evidence[f"strategies.{strategy['key']}"] = {
                "grade": strategy["grade"],
                "vote": strategy["current"]["vote"],
                "oos_sharpe": strategy["wf"]["metrics"]["sharpe"],
                "permutation_p": strategy["perm_p"],
            }
    evidence["risk"] = {k: run["risk"].get(k) for k in ("vol_1y", "mdd_1y", "beta", "atr_pct")}
    fundamentals = run["fundamentals"]
    for key in ("quality", "valuation", "consensus"):
        if fundamentals[key]["available"]:
            evidence[key] = {k: fundamentals[key][k] for k in ("score", "confidence", "summary")}
    if fundamentals["facts"]:
        evidence["facts"] = fundamentals["facts"]
    news = run["news"]["aggregate"]
    if news["available"]:
        evidence["news"] = {k: news[k] for k in ("score", "confidence", "labeled")}
    contributions = verdict.get("contributions")
    baseline_factors = {
        key: value for key, value in contributions.items()
        if type(value) in (int, float) and -1 <= value <= 1
    } if isinstance(contributions, dict) else {}
    return {
        "symbol": symbol,
        "day": day,
        "horizon": horizon,
        "next_day": str(next_day.date()),
        "run_id": run["run_id"],
        "as_of": run["as_of"],
        "baseline": baseline,
        "baseline_factors": baseline_factors,
        "evidence": {
            f"{group}.{field}": value
            for group, fields in evidence.items()
            for field, value in fields.items()
            if isinstance(value, (str, int, float))
            and (not isinstance(value, str) or value.strip())
            and (not isinstance(value, float) or math.isfinite(value))
        },
    }
