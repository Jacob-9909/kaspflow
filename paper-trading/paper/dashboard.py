import json
import re
from collections import defaultdict
from datetime import datetime
from html import escape
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit
from zoneinfo import ZoneInfo

from .ledger import evidence_outcomes, report


ACTIONS = {"buy": "매수", "hold": "관망", "sell": "매도"}
BOOKS = {"agent": "에이전트", "baseline": "기존 전략"}
HORIZONS = {"short": "1개월", "mid": "3개월", "long": "1년"}
ROLES = {"technical": "기술·전략", "fundamental": "재무·이벤트", "committee": "종합 판단", "baseline": "기존 전략"}
STATUS = {
    "risk_blocked": "신규 매수 한도 0%", "pending": "정산 대기", "filled": "체결", "hold": "보유량 유지",
    "already_held": "이미 보유", "no_position": "보유 수량 없음", "below_one_share": "배정액 1주 미만",
}
BATCH_STATUS = {"recorded": "새로 기록", "reused": "기존 판단 확인", "missing": "분석 누락",
                "failed": "판단 실패", "waiting": "처리 대기"}
STYLE = Path(__file__).with_name("dashboard.css").read_text()
SCRIPT = Path(__file__).with_name("dashboard.js").read_text()
FACTORS = {
    "technical": "기술 지표", "strategies": "검증된 전략", "analogs": "유사 국면", "sentiment": "뉴스 감성",
    "consensus": "애널리스트 전망", "valuation": "가치평가", "quality": "재무 품질",
    "personas": "투자 대가 패널", "regime": "시장 국면",
}


def table(headings, rows, empty):
    def cell(value):
        if isinstance(value, tuple):
            label, href = value
            return f'<a class="decision-link" href="{escape(href)}">{escape(label)}</a>'
        return escape(str(value))

    th = "".join(f'<th scope="col">{escape(title)}</th>' for title in headings)
    body = "".join("<tr>" + "".join(f"<td>{cell(v)}</td>" for v in row) + "</tr>" for row in rows)
    if not body:
        return f'<p class="empty">{escape(empty)}</p>'
    return f'<div class="scroll" tabindex="0" aria-label="{escape(headings[0])}별 표"><table><thead><tr>{th}</tr></thead><tbody>{body}</tbody></table></div>'


def opinion_label(opinion):
    return ACTIONS[opinion["action"]] if opinion["evidence"] else "자료 부족 · 기권"


def entry_description(snap):
    limit = snap.get("entry_limit")
    if limit is None:
        return "현금의 10% · 기존 고정 한도"
    if limit["annual_vol"] is None:
        return "0% · 유효한 연 변동성 자료 없음"
    return (f"현금의 {limit['entry_bps'] / 100:g}% · 연 변동성 {limit['annual_vol']:.1%}, "
            f"계좌 변동성 예산 {limit['vol_budget_bps'] / 100:g}%")


def ratio(value, digits=1, percent=True):
    if value is None:
        return "—"
    return f"{value:.{digits}%}" if percent else f"{value:.{digits}f}"


NAV = (("운영 원장", "/"), ("분석 재생 백테스트", "/backtest"))


def date_range(first, last):
    days = (first,) if first == last else (first, last)
    return " ~ ".join(f'<time datetime="{escape(day)}">{escape(day)}</time>' for day in days)


def symbol_url(symbol, base, static):
    if static:
        return f"{base}/{symbol}"
    return "/?" + urlencode({"symbol": symbol}) if symbol else "/"


def batch_summary(batch):
    if not batch:
        return ""
    outcomes = batch["symbols"].values()
    complete = sum(status in ("recorded", "reused") for status in outcomes)
    warning = ""
    if batch["source_error"]:
        warning = " · 관심 종목 조회 실패"
    elif not batch["finished"]:
        warning = " · 배치 미완료"
    warn_class = " batch-warning" if warning or complete < len(outcomes) else ""
    return (f'<p class="batch-summary{warn_class}"><b>{escape(batch["day"])} 장 마감 처리</b> · '
            f'완료 {complete}/{len(outcomes)} · 분석 누락 {sum(s == "missing" for s in outcomes)} · '
            f'판단 실패 {sum(s == "failed" for s in outcomes)} · '
            f'대기 {sum(s == "waiting" for s in outcomes)}{warning} '
            f'<small>새 기록 {sum(s == "recorded" for s in outcomes)} · 재사용 {sum(s == "reused" for s in outcomes)}</small></p>')


def latest_signals(decisions, portfolios, base, static, batch=None):
    latest = {}
    for decision in sorted(decisions, key=lambda row: (row["day"], row["decided_at"]), reverse=True):
        latest.setdefault(decision["symbol"], decision)
    rows = []
    holdings = {(p["symbol"], p["horizon"]): p["shares"] for p in portfolios if p["book"] == "agent"}
    states = batch["symbols"] if batch else {}
    for symbol in sorted(latest.keys() | states.keys()):
        decision = latest.get(symbol)
        outcome = states.get(symbol)
        batch_status = BATCH_STATUS.get(outcome, "")
        if not decision:
            rows.append(f'<li class="signal-row"><b>{escape(symbol)}</b><span>—</span>'
                        f'<span class="signal-status batch-warning">{escape(batch_status)}</span>'
                        '<p>저장된 판단이 없습니다.</p></li>')
            continue
        result = decision["execution"]["agent"]
        status = STATUS[result["status"]]
        if result["status"] == "pending":
            status = "체결 없음" if decision["agent"] == "hold" else f'{decision["trade_day"]} 시가 대기'
        shares = holdings.get((symbol, decision["horizon"]))
        if shares is not None:
            status += f" · 보유 {shares}주" if shares else " · 미보유"
        opinion = decision["opinions"]["committee"]
        if outcome in ("missing", "failed", "waiting"):
            status = f'{batch_status} · 이전 판단'
        rows.append(f"""<li class="signal-row">
          <a href="{escape(symbol_url(symbol, base, static))}">{escape(symbol)}</a>
          <strong class="action-{decision["agent"]}">{ACTIONS[decision["agent"]]}</strong>
          <span class="signal-status{" batch-warning" if outcome in ("missing", "failed", "waiting") else ""}">{escape(status)}</span>
          <p>{escape(brief(opinion["reason"]))}</p>
          <time datetime="{escape(decision["day"])}">{escape(decision["day"])}</time>
        </li>""")
    return ('<section class="latest-signals"><h2>종목별 최신 판단</h2>'
            f'{batch_summary(batch)}<ul>{"".join(rows)}</ul></section>') if rows or batch else ""


def dashboard_data(db):
    data = report(db)
    prices = {}
    for symbol, day, close, _ in db.execute("""
        SELECT symbol,day,close,0 AS priority FROM chart_history
        UNION ALL
        SELECT DISTINCT m.symbol,m.day,m.close,1 FROM marks m
        WHERE NOT EXISTS (SELECT 1 FROM bars b WHERE b.symbol=m.symbol AND b.day=m.day)
        UNION ALL
        SELECT symbol,day,close,2 FROM bars
        ORDER BY priority
    """):
        prices.setdefault(symbol, {})[day] = float(close)
    data["prices"] = prices
    return data


def brief(reason):
    reason = " ".join(reason.split())
    reason = re.sub(r"(`|\*\*|__)(.+?)\1", r"\2", reason)
    first = re.split(r"(?<=[.!?。])\s+", reason, maxsplit=1)[0]
    if len(first) <= 120:
        return first
    excerpt = first[:120]
    return (excerpt.rpartition(" ")[0] or excerpt) + "…"


def decision_anchor(decision_id):
    return "decision-" + decision_id.encode().hex()


def fill_anchor(decision_id, book):
    return f'fill-{decision_id.encode().hex()}-{book}'


def baseline_reason(decision):
    factors = decision["snapshot"].get("baseline_factors", {})
    ranked = sorted(factors, key=lambda key: abs(factors[key]), reverse=True)
    return " · ".join(f"{FACTORS.get(key, key)} {factors[key]:+.3f}" for key in ranked[:3] if factors[key])


def evidence_label(key):
    labels = {"technical": "기술", "risk": "위험", "regime": "시장", "facts": "재무",
              "quality": "재무 품질", "valuation": "가치평가", "consensus": "컨센서스", "news": "뉴스",
              "strategies": "전략"}
    group, _, metric = key.partition(".")
    return labels.get(group, group) if metric == "score" else f"{labels.get(group, group)} · {metric}"


def signal_changes(decisions):
    labels = {"technical.ret_1m": "1개월 수익률", "technical.ret_3m": "3개월 수익률",
              "technical.ret_6m": "6개월 수익률", "technical.ret_12m": "1년 수익률",
              "technical.rsi14": "RSI(14)", "technical.macd_hist": "MACD 히스토그램",
              "technical.above_50": "50일선 대비", "technical.above_200": "200일선 대비"}

    def display(key, value):
        if type(value) is bool:
            return ("위" if value else "아래") if key.startswith("technical.above_") else ("예" if value else "아니요")
        if type(value) in (int, float):
            if key.startswith("technical.ret_"):
                return f"{value:+.2%}"
            return f"{value:,.3f}".rstrip("0").rstrip(".")
        return brief(str(value))

    previous = {}
    changes = []
    for decision in sorted(decisions, key=lambda row: (row["day"], row["decided_at"])):
        key = decision["symbol"], decision["horizon"]
        prior = previous.get(key)
        previous[key] = decision
        if not prior or prior["agent"] == decision["agent"]:
            continue
        before, after = prior["snapshot"]["evidence"], decision["snapshot"]["evidence"]
        old, new = prior["opinions"]["committee"], decision["opinions"]["committee"]
        keys = dict.fromkeys((*new["evidence"], *old["evidence"], "technical.rsi14", "technical.above_50"))
        diffs = [(labels.get(k, evidence_label(k)), display(k, before[k]), display(k, after[k])) for k in keys
                 if not k.startswith("history.") and k in before and k in after and before[k] != after[k]][:3]
        metrics = table(["함께 변한 지표", prior["day"], decision["day"]], diffs, "두 판단에 공통으로 남은 변경 지표가 없습니다.")
        anchor = decision_anchor(decision["id"])
        changes.append(f"""<details class="signal-change"><summary>{escape(decision["day"])}
          · {HORIZONS[decision["horizon"]]} · {ACTIONS[prior["agent"]]}에서 {ACTIONS[decision["agent"]]}</summary>
          <div class="detail signal-change-detail"><p><b>이전 근거</b> {escape(brief(old["reason"]))}</p>
          <p><b>새 근거</b> {escape(brief(new["reason"]))}</p>{metrics}
          <p><b>이전 철회 조건</b> {escape(brief(old["invalidation"]))} <small>자동 판정 없음</small></p>
          <a class="decision-link" href="#{anchor}">판단 전체 보기</a></div></details>""")
    return ('<section class="signal-changes"><h2>판단이 바뀐 날</h2>' + "".join(reversed(changes)) + "</section>") if changes else ""


def trade_panel(panel_id, decision, book, active, *, latest=False, trip=None, by_id=None):
    action = decision[book]
    execution = decision["execution"][book]
    filled = execution["status"] == "filled"
    amount = (f'{abs(execution["quantity"])}주 × ${escape(execution["price"])}' if filled
              else STATUS[execution["status"]])
    if book == "agent":
        reason = brief(decision["opinions"]["committee"]["reason"])
        refs = decision.get("evidence_inputs", {}).get("committee", [])
        primary = next((ref for ref in refs if ref["rank"] == 1), None)
        core = (f'<p class="trade-meta">핵심 근거 · {escape(evidence_label(primary["key"]))} '
                f'{escape(str(primary["value"]))}</p>' if primary else "")
    else:
        factors = baseline_reason(decision)
        reason = f"점수 기여 상위 · {factors}" if factors else "이 기록에는 기존 전략의 판단 근거가 저장되지 않았습니다."
        core = ""
    date = (f'{decision["day"]} 장 마감 판단' if latest or not filled
            else f'{decision["trade_day"]} 시가 체결')
    trade_return = ""
    if trip and trip["return_pct"] is not None:
        trade_return = f'<p class="trade-reason">청산 순수익률 <strong>{trip["return_pct"]:+.2f}%</strong></p>'
    elif trip:
        trade_return = '<p class="trade-reason">보유 중</p>'
    legs = []
    if trip:
        for label, fill in (("진입", trip["entry"]), ("청산", trip["exit"])):
            if not fill:
                continue
            stored = by_id.get(fill["decision_id"])
            if stored and book == "agent":
                explanation = brief(stored["opinions"]["committee"]["reason"])
            else:
                explanation = baseline_reason(stored) if stored else ""
            legs.append(f'<div><dt>{label} · {escape(fill["day"])} · ${escape(fill["fill"])}</dt>'
                        f'<dd>{escape(explanation) or "저장된 판단 근거 없음"}</dd></div>')
    trade_legs = f'<dl class="trade-legs">{"".join(legs)}</dl>' if legs else ""
    reason_line = "" if legs else f'<p class="trade-reason">{escape(reason)}</p>'
    evidence = decision["snapshot"]["evidence"]
    indicators = [f"{label} {evidence[key]:.{digits}f}"
                  for label, key, digits in (("RSI(14)", "technical.rsi14", 1),
                                             ("MACD 히스토그램", "technical.macd_hist", 3))
                  if type(evidence.get(key)) in (int, float)]
    for period in (50, 200):
        above = evidence.get(f"technical.above_{period}")
        if type(above) is bool:
            indicators.append(f'{period}일선 {"위" if above else "아래"}')
    technical = (f'<p class="trade-meta"><b>{escape(decision["day"])} 판단 당시</b><br>'
                 f'{escape(" · ".join(indicators))}</p>' if indicators else "")
    return f"""<div class="trade-panel" id="{panel_id}"{"" if active else " hidden"}>
    <p class="trade-meta">{escape(date)} · {BOOKS[book]} · {HORIZONS[decision["horizon"]]}</p>
    <p class="trade-result"><strong class="action-{action}">{ACTIONS[action]}</strong><span>{amount}</span></p>
    {trade_return}{trade_legs}{core}{reason_line}{technical}
    <a class="reason-link" href="#{decision_anchor(decision["id"])}">역할별 근거 보기</a></div>"""


def price_workspace(latest, decisions, prices, trips):
    symbol = latest["symbol"]
    first_decision = min(d["day"] for d in decisions if d["symbol"] == symbol)
    executions = [
        (decision, book, execution)
        for decision in decisions if decision["symbol"] == symbol
        for book, execution in decision["execution"].items() if execution["status"] == "filled"
    ]
    executions.sort(key=lambda item: item[0]["trade_day"], reverse=True)
    days = sorted(set(prices) | {d["trade_day"] for d, _, _ in executions})
    values = [*prices.values(), *(float(e["price"]) for _, _, e in executions)]
    has_fills = bool(executions)
    trips_by_leg = {(leg["decision_id"], leg["book"]): trip for trip in trips
                    for leg in (trip["entry"], trip["exit"]) if leg and leg["decision_id"]}
    by_id = {decision["id"]: decision for decision in decisions if decision["symbol"] == symbol}
    panels = [trade_panel("trade-latest", latest, "agent", True, latest=True,
                          trip=trips_by_leg.get((latest["id"], "agent")), by_id=by_id)]
    options = ['<option value="trade-latest">최근 에이전트 판단</option>']
    history_guide = ""
    chart_interaction = ""
    plot = '<p class="chart-empty">첫 정산 후 종가와 체결 지점이 표시됩니다.</p>'
    if values:
        low, high = min(values), max(values)
        padding = max((high - low) * .13, high * .004)
        low, high = max(0, low - padding), high + padding
        x = {day: 50 if len(days) == 1 else 4 + 92 * i / (len(days) - 1) for i, day in enumerate(days)}

        def y(value):
            return 100 * (high - value) / (high - low)

        points = " ".join(f"{x[day]:.3f},{y(prices[day]):.3f}" for day in sorted(prices))
        line = f'<polyline class="series-close" points="{points}"/>'
        dot = ""
        if len(prices) == 1:
            day, close = next(iter(prices.items()))
            dot = f'<span class="close-point" style="--x:{x[day]:.3f}%;--y:{y(close):.3f}%"></span>'
        ticks = "".join(
            f'<span class="price-tick" style="--y:{p}%">${high - (high - low) * p / 100:,.2f}</span>'
            for p in (0, 25, 50, 75, 100)
        )
        date_ticks = "".join(
            f'<time class="date-tick" datetime="{escape(days[i])}" style="--x:{x[days[i]]:.3f}%">{escape(days[i][5:])}</time>'
            for i in sorted({0, len(days) // 2, len(days) - 1})
        )
        markers = []
        markers_by_day = defaultdict(int)
        for decision, book, execution in executions:
            panel_id = fill_anchor(decision["id"], book)
            day, price = decision["trade_day"], execution["price"]
            action = "buy" if execution["quantity"] > 0 else "sell"
            label = escape(f'{day} · {BOOKS[book]} {ACTIONS[action]} · {HORIZONS[decision["horizon"]]}')
            trip = trips_by_leg.get((decision["id"], book))
            panels.append(trade_panel(panel_id, decision, book, False, trip=trip, by_id=by_id))
            options.append(f'<option value="{panel_id}">{label}</option>')
            position = f'--x:{x[day]:.3f}%;--y:{y(float(price)):.3f}%'
            slot = markers_by_day[day]
            markers_by_day[day] += 1
            coordinates = f'data-chart-fill data-day="{escape(day)}" data-price="{escape(price)}" data-slot="{slot}"'
            pair = f' data-trip="{fill_anchor(trip["entry"]["decision_id"], book)}"' if trip and trip["entry"]["decision_id"] else ""
            if slot:
                # Separate fills on the same session and connect each marker to its exact price.
                side = 1 if x[day] < 50 else -1
                step = slot if x[day] < 22 or x[day] > 78 else (slot + 1) // 2 * (1 if slot % 2 else -1)
                position += f";--step:{side * step}"
                markers.append(f'<span class="fill-origin action-{action}" {coordinates} aria-hidden="true" style="{position}"></span>')
            markers.append(f"""<button type="button" class="trade-marker action-{action}" data-trade="{panel_id}"
                aria-controls="{panel_id}" aria-pressed="false" aria-label="{label} · ${escape(price)}"
                title="{label} · ${escape(price)}" {coordinates}{pair} style="{position}">
                <span>{ACTIONS[action][1]}</span></button>""")
        graph = f'<svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">{line}<polyline class="series-ma20"/><polyline class="series-ma50"/></svg>{dot}'
        first_marker = ""
        if first_decision in x and days[0] < first_decision:
            history_guide = f'<span class="legend-first">첫 판단 {escape(first_decision)}</span>'
            first_marker = f'<span class="first-decision" aria-hidden="true" style="--x:{x[first_decision]:.3f}%"></span>'
        plot = (f'<div class="plot" data-first-day="{first_decision}" data-latest-day="{latest["day"]}" '
                f'role="group" aria-label="{escape(symbol)} 일별 종가와 체결 지점">{ticks}{first_marker}'
                f'{graph}{"".join(markers)}<div class="date-axis">{date_ticks}</div>'
                '<span class="chart-cursor" aria-hidden="true" hidden></span></div>')
        chart_interaction = f"""<div class="chart-tools" hidden>
          <div class="chart-zoom" role="group" aria-label="차트 배율">
            <button type="button" data-zoom="in">확대</button><button type="button" data-zoom="out">축소</button>
            <button type="button" data-zoom="reset">전체</button>
          </div>
          <label>조회 거래일 <input type="range" id="chart-day" min="0" max="{len(days) - 1}" value="{len(days) - 1}"></label>
          <dl class="chart-values" aria-live="polite">
            <div><dt>날짜</dt><dd data-value="day"></dd></div><div><dt>종가</dt><dd data-value="close"></dd></div>
            <div class="ma20"><dt>20일선</dt><dd data-value="ma20"></dd></div><div class="ma50"><dt>50일선</dt><dd data-value="ma50"></dd></div>
            <div><dt>RSI(14)</dt><dd data-value="rsi"></dd></div><div><dt>MACD 히스토그램</dt><dd data-value="macd"></dd></div>
          </dl>
        </div>"""
        indicators = """<div class="indicator-lanes" hidden>
          <div class="indicator-lane" data-indicator="rsi"><span>RSI(14)</span>
            <svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
              <path class="indicator-grid" d="M0 30H100 M0 70H100"/><polyline/>
            </svg><span class="chart-cursor" aria-hidden="true"></span>
          </div>
          <div class="indicator-lane" data-indicator="macd"><span>MACD</span>
            <svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
              <path class="indicator-grid" d="M0 50H100"/><path class="macd-rise"/><path class="macd-fall"/>
            </svg><span class="chart-cursor" aria-hidden="true"></span>
          </div>
          <p class="indicator-note">일봉 종가로 계산한 지표입니다. 필요한 일봉이 쌓인 시점부터 표시합니다.</p>
        </div>"""
        series = json.dumps([(day, prices.get(day)) for day in days], separators=(",", ":"))
        plot += indicators + f'<script type="application/json" id="chart-series">{series}</script>'
    quote = ""
    price_table = ""
    if prices:
        close_day = max(prices)
        quote = (f'<strong>${prices[close_day]:,.2f}</strong>'
                 f'<span>종가 · <time datetime="{escape(close_day)}">{escape(close_day)}</time></span>')
        closes = table(["거래일", "종가 $"], ((day, f"{prices[day]:,.2f}") for day in sorted(prices, reverse=True)), "")
        price_table = f'<details class="chart-prices"><summary>일별 종가 보기</summary>{closes}</details>'
    picker = (f'<label for="trade-picker">체결 선택</label><select id="trade-picker">{"".join(options)}</select>'
              if has_fills else '<span>아직 체결이 없습니다</span>')
    coverage = (f'<p class="coverage">차트 기간 {date_range(days[0], days[-1])}'
                f' <span>{len(days)}거래일</span></p>' if days else "")
    return f"""<section class="workspace" aria-label="시세와 체결 복기">
    <div class="chart-pane">
        <div class="chart-heading"><h2>{escape(symbol)} <span>시세</span></h2><div class="last-close">{quote}</div></div>
        <div class="chart-meta">{coverage}
          <div class="chart-legend"><span>일별 종가</span><span class="legend-buy">매수</span><span class="legend-sell">매도</span>{history_guide}</div>
        </div>
        {chart_interaction}
        {plot}
        <div class="chart-controls">{picker}</div>
        {price_table}
    </div>
    <section class="trade-inspector" aria-labelledby="trade-title"><h2 id="trade-title">판단 근거</h2>
        <div id="trade-panels" aria-live="polite">{"".join(panels)}</div>
    </section></section>"""


def trade_results(trips, base="", static=False, symbol=""):
    def fill_date(fill):
        if fill["decision_id"]:
            return fill["day"], "#" + decision_anchor(fill["decision_id"])
        return fill["day"]

    rows = []
    closed = 0
    for trip in trips:
        entry, exit_ = trip["entry"], trip["exit"]
        closed += exit_ is not None
        fill = exit_ or entry
        state = "closed" if exit_ else "open"
        return_pct = f'{trip["return_pct"]:+.2f}%' if trip["return_pct"] is not None else "보유 중"
        day_range = (f'{entry["day"]} ~ {exit_["day"]}' if exit_ else f'{entry["day"]} 매수')
        reasoning = []
        for side, label in (("entry", "매수"), ("exit", "청산")):
            if trip[f"{side}_evidence"]:
                reasoning.append(f'{label} {evidence_label(trip[f"{side}_evidence"])}')
        core = f'<p>{escape(" · ".join(reasoning))}</p>' if reasoning else ""
        legs = table(["구분", "판단일", "체결일", "가격 $", "수수료 $"], (
            (label, leg["decision_day"] or "—", fill_date(leg), leg["fill"], f'{leg["fee"] / 100:.2f}')
            for label, leg in (("매수", entry), ("매도", exit_)) if leg
        ), "")
        href = (symbol_url(entry["symbol"], base, static) if not symbol else "") + (
            "#" + fill_anchor(fill["decision_id"], fill["book"]) if fill["decision_id"] else ""
        )
        chart_link = f'<a class="review-trade" href="{escape(href)}">차트에서 보기</a>' if href else ""
        pnl = f' · 순손익 {trip["pnl_cents"] / 100:+,.2f}달러' if exit_ else ""
        rows.append(f"""<article class="trade-record" data-trade-record data-symbol="{escape(entry["symbol"])}"
            data-book="{entry["book"]}" data-state="{state}" data-day="{escape(fill["day"])}">
          <div class="trade-record-main"><strong>{escape(entry["symbol"])}</strong>
            <span>{BOOKS[entry["book"]]} · {HORIZONS[entry["horizon"]]}</span><strong>{return_pct}</strong></div>
          <p>{escape(day_range)}</p>{core}
          <div class="trade-record-actions">{chart_link}
            <details><summary>체결 상세</summary><p>{entry["delta"]}주{pnl}</p>{legs}</details>
          </div></article>""")
    results = '<p class="empty">아직 매수 체결이 없습니다.</p>'
    if rows:
        tickers = "".join(f'<option>{escape(ticker)}</option>'
                          for ticker in sorted({trip["entry"]["symbol"] for trip in trips}))
        symbol_filter = (f'<label>종목<select name="symbol"><option value="">전체</option>{tickers}</select></label>'
                         if not symbol else "")
        results = f"""<form class="trade-filters" hidden>{symbol_filter}
        <label>전략<select name="book"><option value="">전체</option><option value="agent">에이전트</option>
        <option value="baseline">기존 전략</option></select></label>
        <label>상태<select name="state"><option value="">전체</option><option value="closed">청산</option>
        <option value="open">보유 중</option></select></label>
        <label>체결일 시작<input type="date" name="from"></label><label>체결일 끝<input type="date" name="to"></label>
        </form><p class="note trade-filter-count" aria-live="polite" hidden></p>
        <div class="trade-records">{"".join(rows)}</div>"""
    outcomes = evidence_outcomes(trips)
    evidence_review = ""
    if outcomes:
        summary = table(
            ["매수 핵심 근거", "청산 건수", "평균 순수익률", "전망 기간", "모델", "입력 버전"],
            ((evidence_label(key), count, f"{average:+.2f}%", HORIZONS[horizon], model, version)
             for horizon, model, version, key, count, average in outcomes), "",
        )
        evidence_review = ('<details class="evidence-results"><summary>핵심 근거별 청산 결과</summary>'
                           '<div class="detail"><p class="note">첫 번째 매수 근거로 묶은 결과입니다. 지표의 독립적인 수익 기여도를 뜻하지 않습니다.</p>'
                           f'{summary}</div></details>')
    return f"""<section class="trade-results" id="trade-results">
    <h2>거래별 실현 수익률</h2><p class="note">청산 {closed}건 · 보유 중 {len(trips) - closed}건.
    매수에 실제 투입한 금액을 기준으로 시가 슬리피지와 양쪽 수수료를 반영합니다.</p>{results}{evidence_review}</section>"""


def comparison_section(comparison):
    columns = ["입력 방식", "판단", "청산", "보유 중", "평균 청산 순수익률", "최대 낙폭", "판단당 기록 토큰"]
    rows = comparison["rows"] if comparison else ()
    values = (("전체 지표" if policy == "full" else "핵심 지표", decisions, closed, opened,
               f"{profit:+.2f}%" if profit is not None else "—",
               f"{drawdown:.2f}%" if drawdown is not None else "—", f"{tokens:,.0f}" if tokens is not None else "—")
              for policy, decisions, closed, opened, profit, drawdown, tokens in rows)
    result = table(columns, values, "같은 분석·모델·체결 조건의 비교 원장이 준비되면 결과를 표시합니다.")
    notes = ""
    if comparison:
        scope = escape(", ".join(comparison["symbols"]))
        dates = date_range(comparison["first"], comparison["last"])
        model = escape(comparison["model"])
        settled = escape(comparison["settled_to"] or "미정산")
        notes = (f'<p class="note">{scope} · 분석 {dates} · 정산 종료 {settled} · {model}</p>'
                 '<p class="note">청산된 거래만 평균에 포함합니다. 최대 낙폭은 개별 계좌 중 가장 큰 값입니다. '
                 '기록 토큰에는 재시도와 응답 사용량이 없을 때의 예산 예약분이 포함됩니다.</p>')
    return f'<section><h2>입력 방식 비교</h2>{notes}{result}</section>'


def flat_hold_section(decisions, benchmark):
    groups = defaultdict(list)
    for decision in decisions:
        if (decision["agent"] == "hold" and decision["execution"]["agent"].get("shares") == 0
                and decision["opinions"]["committee"]["evidence"]):
            groups[decision["horizon"]].append(decision.get("outcome", {}).get("excess_pct"))
    if not groups:
        return ""
    rows = []
    for horizon, outcomes in groups.items():
        rows.append((HORIZONS[horizon], sum(value is None for value in outcomes),
                     sum(value is not None and value < 0 for value in outcomes),
                     sum(value is not None and value > 0 for value in outcomes), outcomes.count(0)))
    results = table(["전망 기간", "채점 대기", f"{benchmark} 하회", f"{benchmark} 상회", "같음"], rows, "")
    return ('<section><h2>미보유·관망 결과</h2>'
            '<p class="note">주식을 보유하지 않은 채 관망한 판단입니다. 모의 체결 예정일 시가부터 '
            '전망 기간 종료일 종가까지 시장 대비 종목 수익률을 봅니다.</p>' + results + '</section>')


def render(data, symbol="", generated_at=None, base="", nav=False):
    """Render the ledger. With *generated_at*, build a static snapshot: symbol links
    replace the query form and the footer names the snapshot time."""
    symbols = sorted({d["symbol"] for d in data["decisions"]})
    decisions = [d for d in data["decisions"] if not symbol or d["symbol"] == symbol]
    portfolios = [p for p in data["portfolios"] if not symbol or p["symbol"] == symbol]
    fills = [f for f in data["fills"] if not symbol or f["symbol"] == symbol]
    trips = [t for t in data.get("round_trips", []) if not symbol or t["entry"]["symbol"] == symbol]
    options = "".join(f'<option value="{escape(s)}"></option>' for s in symbols)
    replay = data.get("mode") == "replay"
    mode = "가상 데이터 데모" if any(d["model"] == "demo-script" for d in data["decisions"]) else "운영 모의계좌"
    if replay:
        mode = "저장된 분석 재생 백테스트"
    here = ' aria-current="page"'
    back = f'<a href="{escape(symbol_url("", base, generated_at))}">전체 종목</a>' if symbol else ""
    static_target = f' data-symbol-base="{escape(base)}"' if generated_at else ""
    picker = f"""<form class="symbol-search" action="/" method="get"{static_target}>
    <label for="symbol">종목</label><input id="symbol" name="symbol" list="symbol-options"
      placeholder="종목 코드" value="{escape(symbol)}" autocomplete="off" maxlength="15">
    <datalist id="symbol-options">{options}</datalist><button>조회</button>{back}</form>"""
    switch = ""
    if nav:
        integrated = base == "/paper" or base.startswith("/paper/")
        links = (("분석 화면", "/"), ("운영 원장", "/paper"), ("분석 재생 백테스트", "/paper/backtest")) if integrated else NAV
        switch = '<nav class="switch" aria-label="원장">' + "".join(
            f'<a href="{href}"{here if href == (base or "/") else ""}>{label}</a>' for label, href in links) + "</nav>"
    decision_days = {decision["day"] for decision in decisions}
    coverage = (f'<p class="coverage">분석 기간 {date_range(min(decision_days), max(decision_days))}'
                f' <span>{len(decision_days)}거래일</span></p>' if decision_days else "")
    home = "/" if base == "/paper" or base.startswith("/paper/") else "https://bit-kaspflow.duckdns.org/"
    header = f"""<a class="skip" href="#main">본문으로 건너뛰기</a><header><div class="frame mast"><a class="brand" href="{home}" aria-label="kaspflow 홈"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 17l5-6 4 4 8-10M14 5h6v6" /></svg><strong>kaspflow</strong><span>모의투자</span></a>
    {switch}<div class="mast-settings"><span>{mode}</span>
    <label id="theme-setting" hidden>테마 <select id="theme">
      <option value="system">시스템</option><option value="light">라이트</option><option value="dark">다크</option>
    </select></label></div></div></header><main id="main" class="frame">
    <div class="heading"><div><h1>{"분석 재생 백테스트" if replay else "모의매매 현황"}</h1>{coverage}</div>{picker}</div>"""
    if replay:
        header += ('<p class="note replay">과거 장 마감 분석을 현재 모델로 다시 판단한 결과입니다. '
                   '체결·채점에는 운영 원장과 같은 규칙을 적용합니다.</p>')
    if not replay and decisions:
        newest = max(decisions, key=lambda row: (row["day"], row["decided_at"]))
        stamp = (datetime.fromisoformat(generated_at).astimezone(ZoneInfo("Asia/Seoul")).strftime("%m-%d %H:%M KST")
                 if generated_at else "조회 시 반영")
        upcoming = newest["trade_day"]
        header += (f'<p class="ledger-clock"><span>최근 분석일 <time>{escape(newest["day"])}</time></span>'
                   f'<span>예정 시가 <time>{escape(upcoming)}</time></span><span>갱신 {escape(stamp)}</span></p>')
    control = data.get("control")
    if control:
        header += (f'<p class="halted" role="alert"><b>원장 정지 중</b> {escape(control["reason"])} · '
                   f'{escape(control["since"])} 이후 decide와 settle이 실행되지 않습니다. 재개는 resume 명령으로 합니다.</p>')
    benchmark = escape(data.get("benchmark", "SPY"))
    review = ""
    workspace = '<p class="empty">표시할 판단이 없습니다.</p>'
    if symbol and decisions:
        d = decisions[0]
        workspace = price_workspace(d, decisions, data.get("prices", {}).get(d["symbol"], {}), trips)
        latest_accounts = {
            p["book"]: p for p in portfolios if (p["symbol"], p["horizon"]) == (d["symbol"], d["horizon"])
        }
        comparison = []
        for book, label in BOOKS.items():
            account = latest_accounts.get(book)
            execution = d["execution"][book]
            result = STATUS[execution["status"]]
            if execution["status"] == "filled":
                result += f" · {abs(execution['quantity'])}주 × ${execution['price']}"
            performance = (
                f'<strong>{account["return_pct"]:+.3f}%</strong>'
                f'<span>${account["equity"]:,.2f} · {escape(account["day"])} 평가</span>'
                if account else '<strong>—</strong><span>첫 정산 대기</span>'
            )
            comparison.append(f"""<div><h3>{label}</h3>
            <p><b>{ACTIONS[d[book]]}</b> · {escape(result)}</p>
            <p class="performance">{performance}</p></div>""")
        outcome = d.get("outcome", {})
        excess = outcome.get("excess_pct")
        evaluation = (
            f'{excess:+.3f}%p · {escape(outcome["target_day"])} 채점' if excess is not None else
            f'{escape(outcome["target_day"])} 종료 · 채점 대기' if outcome.get("target_day") else "채점 대기"
        )
        review = f"""<section class="review" aria-labelledby="review-heading">
        <h2 id="review-heading">{escape(d['symbol'])} · {HORIZONS[d['horizon']]} 계좌 비교</h2>
        <p class="note">최근 판단의 예정 거래일 {escape(d['trade_day'])} · 계좌 수익률은 초기 $10,000 대비 누적</p>
        <div class="comparison">{''.join(comparison)}</div>
        <p class="note"><b>최근 판단의 종목 성과</b> · {benchmark} 대비 {evaluation}</p>
        </section>"""
    accounts = table(
        ["종목", "기간", "계좌", "평가일", "평가액 $", "누적 수익률", f"같은 기간 {data.get('benchmark', 'SPY')}", "최대 낙폭", "현금 $",
         "보유 주", "거래대금 / 초기자본"],
        ((p["symbol"], HORIZONS[p["horizon"]], BOOKS[p["book"]], p["day"], f'{p["equity"]:,.2f}',
          f'{p["return_pct"]:+.3f}%',
          "—" if p.get("benchmark_return_pct") is None else f'{p["benchmark_return_pct"]:+.3f}%',
          f'{p["mdd_pct"]:.3f}%', f'{p["cash"]:,.2f}',
          p["shares"], f'{p["traded_pct_initial"]:.3f}%') for p in portfolios),
        "첫 정산 후 두 계좌의 평가액과 수익률이 표시됩니다.",
    )
    scores = table(
        ["역할", "기간", "채점 완료", "채점 대기", "방향 의견", "적중률", "방향 반영 평균 초과수익", "적중/실패 평균 크기", "기권"],
        ((ROLES[r["role"]], f'{HORIZONS[r["horizon"]]} · {r["horizon_days"]}거래일', r["n_views"],
          r["n_pending"], r["n_directional"], ratio(r["hit_rate"]),
          "—" if r["mean_excess_pct"] is None else f'{r["mean_excess_pct"]:+.3f}%p',
          ratio(r["slugging"], 2, False), r["n_abstained"]) for r in data.get("scorecard", [])),
        "판단이 기록되면 역할별 성적이 표시됩니다.",
    )
    cards = []
    for d in decisions:
        outcome = d.get("outcome", {})
        excess = outcome.get("excess_pct")
        target = escape(outcome.get("target_day") or "—")
        result = f"{excess:+.3f}%p" if excess is not None else "채점 대기"
        opinions = []
        for role, v in d["opinions"].items():
            evidence = d["snapshot"]["evidence"]
            key = v["evidence"][0] if v["evidence"] else None
            primary = (f'<p class="opinion-primary">{escape(evidence_label(key))} · {escape(str(evidence[key]))}</p>'
                       if key else "")
            refs = ", ".join(
                f"{ref} = {json.dumps(evidence[ref], ensure_ascii=False)}"
                for ref in v["evidence"]
            )
            excerpt = brief(v["reason"])
            full_reason = f"<p>{escape(v['reason'])}</p>" if excerpt != v["reason"] else ""
            opinions.append(f"""<section class="opinion"><h4>{ROLES[role]} · {opinion_label(v) if role != "committee" else ACTIONS[v["action"]]}</h4>
            <p>{escape(excerpt)}</p>{primary}
            <details class="opinion-full"><summary>원문과 철회 조건</summary>
            <div class="detail">{full_reason}<p><b>판단 철회 조건</b> {escape(v['invalidation'])}</p>
            <p class="refs">{escape(refs) or '인용 지표 없음'}</p></div></details></section>""")
        trace = d["snapshot"].get("deliberation")
        review_detail = ""
        if trace:
            reviews = "".join(
                f'<p><b>{i}차 검증 · {"승인" if review["approved"] else "수정 요청"}</b> '
                f'{escape(review["reason"])}</p>'
                f'<p class="refs">{escape(", ".join(review["evidence"]))}</p>'
                for i, review in enumerate(trace["reviews"], 1)
            )
            critic = trace["critic"]
            review_detail = (
                '<details class="role-details"><summary>반론과 최종 검증</summary><div class="detail">'
                f'<p><b>반론 검토 · {ACTIONS[critic["action"]]}</b> {escape(critic["reason"])}</p>'
                f'<p class="refs">{escape(", ".join(critic["evidence"]))}</p>'
                f'<p>위원회 초안 · {ACTIONS[trace["draft"]["action"]]} · '
                f'{escape(trace["draft"]["reason"])}</p>{reviews}</div></details>'
            )
        execution = table(
            ["계좌", "판단", "체결 상태", "수량", "체결가 $", "수수료 $"],
            ((BOOKS[book], ACTIONS[d[book]], STATUS[r["status"]],
              abs(r["quantity"]) if r["quantity"] else "—", r["price"] or "—",
              f'{r["fee_cents"] / 100:.2f}' if r["status"] == "filled" else "—")
             for book, r in d["execution"].items()), "",
        )
        actions = f"에이전트 {ACTIONS[d['agent']]} · 기존 전략 {ACTIONS[d['baseline']]}"
        factors = baseline_reason(d)
        baseline_detail = f'<p class="note">기존 전략 점수 기여 상위 · {escape(factors)}</p>' if factors else ""
        history = [key.split(".")[1] for key in d["snapshot"]["evidence"]
                   if key.startswith("history.") and key.endswith(".committee.action")]
        history_days = f' · 이전 기록 {len(history)}일 참조' if history else ""
        cards.append(f"""<details id="{decision_anchor(d["id"])}"><summary><strong>{escape(d['symbol'])} · {escape(d['day'])}</strong>
        <span>{HORIZONS[d['horizon']]} · {actions} · {benchmark} 대비 {result}</span></summary>
        <div class="detail"><p class="meta">{escape(d['model'])} · 판단 완료 {escape(d['decided_at'])}{history_days}</p>
        <p><b>{escape(d['trade_day'])} 시가 모의 체결</b></p>{execution}
        <p class="note"><b>종목의 {benchmark} 대비 초과수익</b> · {result} · 채점 종료일 {target}</p>
        <p class="note">양 계좌 신규 매수 한도 · {entry_description(d['snapshot'])}</p>
        {review_detail}{baseline_detail}<details class="role-details"><summary>역할별 판단 근거</summary>
        <div class="detail">{''.join(opinions)}</div></details></div></details>""")
    trades = table(
        ["거래일", "종목", "기간", "계좌", "매매", "수량", "체결가 $", "수수료 $"],
        ((f["day"], f["symbol"], HORIZONS[f["horizon"]], BOOKS[f["book"]], "매수" if f["delta"] > 0 else "매도",
          abs(f["delta"]), f["fill"], f'{f["fee"]/100:.2f}') for f in fills),
        "아직 모의 체결이 없습니다. 예정 거래일과 사유는 판단 기록에서 확인할 수 있습니다.",
    )
    robots = '<meta name="robots" content="noindex">' if generated_at else ""
    freshness = f"{escape(generated_at)} 원장 기준 스냅샷" if generated_at else "조회 시 최신 원장 반영"
    results = trade_results(trips, base, bool(generated_at), symbol)
    if symbol:
        overview = results + workspace + review if replay else workspace + review + results
        overview += signal_changes(decisions)
    else:
        summary = latest_signals(decisions, portfolios, base, bool(generated_at), None if replay else data.get("batch"))
        overview = results + summary if replay else summary + results
        if not decisions:
            overview = workspace + overview
    experiment = comparison_section(data.get("input_comparison")) if replay and not symbol else ""
    hold_review = flat_hold_section(decisions, data.get("benchmark", "SPY"))
    return f"""<!doctype html><html lang="ko"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1">{robots}<title>모의매매 현황 · KASPFLOW</title>
    {('<script src="/paper/dashboard.js"></script>' if base == '/paper' or base.startswith('/paper/') else f'<script>{SCRIPT}</script>')}<style>{STYLE}</style></head><body>{header}{overview}{experiment}
    <section><h2>판단 복기 <small>{len(decisions)}</small></h2>{''.join(cards) or '<p class="empty">기록이 없습니다.</p>'}</section>
    <section><h2>계좌별 누적 성과</h2><p class="note">현금과 보유 주식의 종가 평가액을 초기 $10,000과 비교합니다. 체결 수수료와 슬리피지를 반영하며 배당·세금은 제외합니다. {benchmark}는 같은 기간의 비용 차감 전 가격 수익률이며 계좌와 투자 비중이 다릅니다.</p>{accounts}</section>
    <section><h2>역할별 성적표</h2><p class="note">전체 종목 기준. 다음 거래일 시가부터 판단 기간 종료일 종가까지 {benchmark} 대비 성과를 봅니다. 초과수익이 양수면 매수 적중, 음수면 매도 적중입니다. 관망은 방향 채점에서 제외하며, 판단 기간이 겹친 표본은 서로 독립적이지 않습니다.</p>{scores}</section>
    {hold_review}
    <section><h2>체결 내역 <small>{len(fills)}</small></h2>{trades}</section>
    <footer>미국 정규장 기준 · USD · 다음 거래일 시가 모의 체결 · {freshness}</footer></main></body></html>"""


def export(db, out, now, base="", nav=False, comparison=None):
    """Write a static copy of the dashboard: index.html and one page per symbol."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    data = dashboard_data(db)
    data["input_comparison"] = comparison
    stamp = now.isoformat(timespec="minutes")
    symbols = sorted({d["symbol"] for d in data["decisions"]})
    (out / "index.html").write_text(render(data, "", stamp, base, nav))
    if base == "/paper":
        (out / "dashboard.js").write_text(SCRIPT)
    for symbol in symbols:  # Symbols already match [A-Z][A-Z0-9.-]*, so they are safe file names.
        (out / f"{symbol}.html").write_text(render(data, symbol, stamp, base, nav))
    if base:  # Vercel reads vercel.json only at the site root.
        return len(symbols) + 1
    (out / "vercel.json").write_text(json.dumps({
        "cleanUrls": True,
        "headers": [{"source": "/(.*)", "headers": [
            {"key": "Cache-Control", "value": "no-cache"},
            {"key": "X-Robots-Tag", "value": "noindex"},
        ]}],
    }, indent=2))
    return len(symbols) + 1


def serve(db, port):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            url = urlsplit(self.path)
            if url.path != "/":
                return self.send_error(404)
            symbol = parse_qs(url.query).get("symbol", [""])[0].strip().upper()
            body = render(dashboard_data(db), symbol).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with HTTPServer(("127.0.0.1", port), Handler) as server:
        print(f"http://127.0.0.1:{port}", flush=True)
        server.serve_forever()
