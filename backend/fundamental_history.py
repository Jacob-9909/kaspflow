"""SEC Companyfacts의 공시 시점별 누적 실적(USD) 이력.

공식 문서: https://www.sec.gov/search-filings/edgar-application-programming-interfaces
공정 이용: https://www.sec.gov/search-filings/edgar-search-assistance/accessing-edgar-data
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date
import math
import os
import threading
import time

import httpx
import pandas as pd

SOURCE = "SEC EDGAR Companyfacts"
FIELDS = ("rev_growth_yoy", "eps_growth_yoy", "net_margin", "net_income")
META = ("fundamental_filed", "fundamental_start", "fundamental_end", "fundamental_accession")
COLUMNS = (*FIELDS, *META)
TAGS = {
    "revenue": ("USD", ("RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet", "Revenue")),
    "eps": ("USD/shares", ("EarningsPerShareDiluted", "DilutedEarningsLossPerShare")),
    "income": ("USD", ("NetIncomeLoss", "ProfitLoss", "ProfitLossAttributableToOwnersOfParent")),
}
FORMS = ("10-K", "10-Q", "20-F", "40-F")
_lock = threading.Lock()
_last_request = _blocked_until = 0.0


def _get_json(url):
    global _last_request, _blocked_until
    # SEC는 IP 단위 최대 10요청/초. 같은 프로세스 내 검색·백테스트·정산을 함께 제한한다.
    with _lock:
        if time.monotonic() < _blocked_until:
            raise ValueError("SEC 데이터 요청 일시 중단")
        time.sleep(max(0, .2 - (time.monotonic() - _last_request)))
        try:
            response = httpx.get(url, timeout=10, headers={
                "User-Agent": os.environ.get("SEC_USER_AGENT") or "Kaspflow research https://github.com/Jacob-9909",
                "Accept-Encoding": "gzip, deflate",
            }, follow_redirects=True)
            if response.status_code in (403, 429, 503):
                _blocked_until = time.monotonic() + 1800
            response.raise_for_status()
            return response.json()
        except httpx.RequestError:
            _blocked_until = time.monotonic() + 60
            raise
        finally:
            _last_request = time.monotonic()


def _growth(new, old):
    return (new / old - 1) * 100 if new is not None and old is not None and old > 0 else None


def timeline(payload):
    """한 공시에서 동일 회계기간·단위의 전년 값과 비교한다. 미래 공시의 정정/분할 보정은 사용하지 않는다."""
    filings = defaultdict(dict)
    for field, (unit, tags) in TAGS.items():
        for taxonomy in ("us-gaap", "ifrs-full"):
            facts = payload.get("facts", {}).get(taxonomy, {})
            for tag in tags:
                for row in facts.get(tag, {}).get("units", {}).get(unit, []):
                    if row.get("form", "").removesuffix("/A") not in FORMS:
                        continue
                    try:
                        start, end, filed = (date.fromisoformat(row[k]) for k in ("start", "end", "filed"))
                        val = float(row["val"])
                        accn = row["accn"]
                    except (TypeError, ValueError, KeyError):
                        continue
                    if not 65 <= (end - start).days <= 380 or end > filed or not math.isfinite(val):
                        continue
                    # 동일 기간의 우선 표준 태그를 사용한다.
                    filings[(filed, accn, row["form"])].setdefault((field, start, end), val)

    events = {}
    latest_end = date.min
    for (filed, accn, form), values in sorted(filings.items()):
        end = max(k[2] for k in values)
        if end < latest_end:
            continue
        latest_end = end
        # 분기 보고서는 분기까지의 누적 실적, 연차 보고서는 연간 실적.
        start = min(k[1] for k in values if k[2] == end)
        current = {field: values.get((field, start, end)) for field in TAGS}
        old = {}
        for (field, s, e), val in values.items():
            if abs((end - e).days - 365) <= 14 and abs((start - s).days - 365) <= 14:
                old[field] = val
        revenue, income = current["revenue"], current["income"]
        events[filed] = dict(
            rev_growth_yoy=_growth(revenue, old.get("revenue")),
            eps_growth_yoy=_growth(current["eps"], old.get("eps")),
            net_margin=income / revenue * 100 if income is not None and revenue is not None and revenue > 0 else None,
            net_income=income,
            fundamental_filed=filed.isoformat(), fundamental_start=start.isoformat(),
            fundamental_end=end.isoformat(), fundamental_accession=accn,
            max_age=550 if form.removesuffix("/A") in ("20-F", "40-F") else 185,
        )
    return list(events.values())


def align(events, days):
    """filed 날짜에는 공개 시각을 알 수 없으므로 이후 첫 거래일에만 새 실적을 사용한다."""
    if not events:
        return pd.DataFrame(index=days, columns=COLUMNS)
    rows = pd.DataFrame(events).set_index(pd.to_datetime([e["fundamental_filed"] for e in events]))
    out = rows.reindex(days - pd.Timedelta(days=1), method="ffill")
    out.index = days
    stale = (days - pd.to_datetime(out.fundamental_end)).dt.days > out.max_age
    out.loc[stale, list(FIELDS)] = None
    return out[list(COLUMNS)]


def load(db, symbol):
    """공급 실패는 빈 데이터와 이유를 반환한다. 최신 공시를 놓칠 수 있는 오래된 캐시는 사용하지 않는다."""
    try:
        key = "sec:tickers:v1"
        tickers = db.get(key, 7 * 86400)
        if tickers is None:
            data = _get_json("https://www.sec.gov/files/company_tickers.json")
            tickers = {row["ticker"].upper().replace(".", "-"): row["cik_str"] for row in data.values()}
            db.set(key, tickers)
        cik = tickers.get(symbol.upper().replace(".", "-"))
        if not cik:
            return [], "SEC CIK 없음"
        key = f"sec:fundamentals:v1:{cik}"
        events = db.get(key, 12 * 3600)
        if events is None:
            url = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{int(cik):010d}.json"
            try:
                events = timeline(_get_json(url))
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code != 404:
                    raise
                events = []
            db.set(key, events)
        return events, None if events else "지원되는 SEC 실적 없음"
    except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError):
        return [], "SEC 공시 데이터 조회 실패"


def attach(db, symbol, frame):
    events, error = load(db, symbol)
    result = frame.join(align(events, frame.index))
    result.attrs["fundamental_error"] = error
    return result


def snapshot(frame):
    columns = [c for c in COLUMNS if c in frame]
    data = frame[columns].astype(object)
    return dict(source=SOURCE, columns=columns, values=data.where(pd.notna(data), None).values.tolist(),
                error=frame.attrs.get("fundamental_error"))
