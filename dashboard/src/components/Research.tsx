import { useEffect, useMemo, useState, type FormEvent } from "react";
import { getJSON, type Candle, type Marker } from "../api";
import { dirClass, pct, usd } from "../format";
import { EquityChart, PriceChart } from "./Charts";
import "./research.css";

type Rule = { left: string; period: number; op: string; right: string; value: number };
type Group = { join: string; rules: Rule[] };
type Definition = { name: string; base: string | null; variant: number; entry: Group; exit: Group; confirm: number };
type Strategy = { id: string; label: string; rule: string; kind: string; definition: Definition; grid: Record<string, number>[] };
type Trade = {
  symbol: string; entry: number; exit: number; qty: number; price_in: number; net_in: number;
  price_out: number; net_out: number; high: number; low: number; profit: number; ret: number; open: boolean;
  why_in: string; why_out: string; long: boolean; days: number;
};
type Row = {
  label: string; cash: number; invested: number; curve: number[]; trades: Trade[]; ret: number;
  cagr?: number; sharpe?: number; closed_trades?: number; win_rate?: number | null; profit_factor?: number | null;
  profit: number; costs: number; exposure: number; turnover: number; drawdown: number; oos: number | null;
  oos_start: string | null; skips: { symbol: string; date: string; reason: string }[];
};
type Settings = {
  symbols: string[]; fee: number; slip: number; capital: number; cap: number; strategy_id: string;
  compare_id: string | null; start: string | null; end: string | null;
  stop_loss?: number | null; take_profit?: number | null; trailing_stop?: number | null;
};
type Fundamentals = { source: string; columns: string[]; values: (string | number | null)[][]; error: string | null; missing: Record<string, number> };
type Run = {
  fundamentals?: Record<string, Fundamentals>;
  validation?: { label: string; dsr: number; p: number | null; ret: number; folds: number };
  id: string; request: Settings; rows: Row[]; days: string[]; bars: Record<string, number[][]>;
};
type RecordItem = Pick<Run, "id" | "request"> & { label: string; date: string };

type DiscoverRow = {
  strategy_id: string; label: string; rule: string; ret: number; cagr: number; excess_ret: number;
  sharpe: number; drawdown: number; oos: number | null; oos_excess: number | null; oos_start: string | null;
  trades: number; closed_trades: number; win_rate: number | null; profit_factor: number | null;
  costs: number; exposure: number; turnover: number; profit: number; missing_days: number;
};
type DiscoverResult = {
  request: {
    symbols: string[]; start: string | null; end: string | null; capital: number; cap: number;
    fee: number; slip: number; stop_loss: number | null; take_profit: number | null; trailing_stop: number | null;
  };
  start: string; end: string; trading_days: number;
  benchmark: DiscoverRow;
  strategies: DiscoverRow[];
};
type DeployDraft = {
  name: string;
  strategy_id: string;
  strategy_label: string;
  symbols: string[];
  capital: number;
  cap_pct: number;
  fee_bps: number;
  slip_bps: number;
  stop_loss_pct: number | null;
  take_profit_pct: number | null;
  trailing_stop_pct: number | null;
  baseline: {
    start: string; end: string; ret: number; cagr: number | null; drawdown: number;
    sharpe: number | null; win_rate: number | null; oos: number | null; trades: number;
  };
};

const PRESETS: { label: string; symbols: string }[] = [
  { label: "빅테크 7", symbols: "AAPL, MSFT, NVDA, AMZN, GOOGL, META, TSLA" },
  { label: "반도체", symbols: "NVDA, AMD, AVGO, TSM, MU" },
  { label: "미국 ETF", symbols: "SPY, QQQ, XLK, XLF, GLD" },
];
const names: Record<string, string> = {
  close: "종가", sma: "이동평균", ema: "지수이동평균", rsi: "RSI",
  volume: "거래량", volume_sma: "평균 거래량", high: "직전 최고가", low: "직전 최저가",
  rev_growth_yoy: "매출 성장률 (%)", eps_growth_yoy: "희석 EPS 성장률 (%)", net_margin: "순이익률 (%)", net_income: "순이익 (USD)",
};
const fundamentalNames = ["rev_growth_yoy", "eps_growth_yoy", "net_margin", "net_income"];
const fundamentalMeta: Record<string, string> = { fundamental_filed: "공시일", fundamental_start: "기간 시작", fundamental_end: "기간 종료", fundamental_accession: "공시 번호" };
const ops: Record<string, string> = { ">": "초과", "<": "미만", ">=": "이상", "<=": "이하", cross_up: "상향 돌파", cross_down: "하향 이탈" };
const period = (name: string) => !["close", "volume", ...fundamentalNames].includes(name);
const options = (obj: Record<string, string>) => Object.entries(obj).map(([key, label]) => <option value={key} key={key}>{label}</option>);
const newRule = (entry: boolean): Rule => ({ left: "close", period: 14, op: entry ? ">" : "<=", right: "sma", value: 20 });
const post = (body: unknown) => ({
  method: "POST", headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body), signal: AbortSignal.timeout(120_000),
});
const timestamp = (day: string) => Date.parse(day) / 1000;
const optNum = (v: FormDataEntryValue | null) => {
  const s = String(v ?? "").trim();
  return s ? Number(s) : null;
};
const fmtSharpe = (v?: number | null) => (v == null ? "—" : v.toFixed(2));
const fmtWin = (v?: number | null) => (v == null ? "—" : pct(v, 1, false));

function Conditions({ entry, group, change }: { entry: boolean; group: Group; change: (g: Group) => void }) {
  const title = entry ? "진입" : "청산";
  return <section>
    <div className="rs-fields"><strong>{title}</strong>
      <select aria-label={title + " 조건 조합"} value={group.join} onChange={e => change({ ...group, join: e.target.value })}>
        <option value="and">모두 충족</option><option value="or">하나 이상 충족</option>
      </select>
      <button type="button" className="btn" disabled={group.rules.length >= 8}
        onClick={() => change({ ...group, rules: [...group.rules, newRule(entry)] })}>+ 조건 추가</button>
    </div>
    {group.rules.map((rule, i) => {
      const update = (patch: Partial<Rule>) => change({ ...group, rules: group.rules.map((r, j) => j === i ? { ...r, ...patch } : r) });
      const label = title + " " + (i + 1);
      return <div className="rs-fields" key={i}>
        <select aria-label={label + " 지표"} value={rule.left} onChange={e => update({ left: e.target.value })}>{options(names)}</select>
        {period(rule.left) && <input aria-label={label + " 지표 기간"} type="number" min="1" max="500" required value={rule.period} onChange={e => update({ period: +e.target.value })} />}
        <select aria-label={label + " 비교"} value={rule.op} onChange={e => update({ op: e.target.value })}>{options(ops)}</select>
        <select aria-label={label + " 기준"} value={rule.right} onChange={e => update({ right: e.target.value, ...(e.target.value === "value" ? { value: 0 } : {}) })}>{options({ value: "숫자", ...names })}</select>
        {period(rule.right) && <input aria-label={label + " 기준값 또는 기간"} type="number" required step={rule.right === "value" ? "any" : 1}
          min={rule.right === "value" ? undefined : 1} max={rule.right === "value" ? undefined : 500}
          value={rule.value} onChange={e => update({ value: +e.target.value })} />}
        <button className="btn ghost" type="button" aria-label={label + " 삭제"} onClick={() => change({ ...group, rules: group.rules.filter((_, j) => j !== i) })}>삭제</button>
      </div>;
    })}
  </section>;
}

function Editor({ source, save, busy }: { source: Strategy; save: (d: Definition) => void; busy: boolean }) {
  const [d, set] = useState(source.definition);
  function summary(v: Definition) {
    const text = (group: Group) => group.rules.map(r => [
      names[r.left], period(r.left) ? r.period : "", ops[r.op], names[r.right], period(r.right) ? r.value : "",
    ].join(" ")).join(group.join === "and" ? " 그리고 " : " 또는 ");
    return [v.base && source.label + " " + Object.values(source.grid[v.variant]).join("/"),
      v.entry.rules.length > 0 && "진입 " + text(v.entry), v.exit.rules.length > 0 && "청산 " + text(v.exit),
      "청산 확인 " + v.confirm + "일"].filter(Boolean).join(" · ");
  }
  return <form className="rs-editor" onSubmit={e => { e.preventDefault(); save(d); }}>
    <div className="rs-fields">
      <label>전략 이름<input maxLength={50} value={d.name} required onChange={e => set({ ...d, name: e.target.value })} /></label>
      {d.base && <label>기본 설정<select value={d.variant} onChange={e => set({ ...d, variant: +e.target.value })}>
        {source.grid.map((v, i) => <option value={i} key={i}>{Object.entries(v).map(([k, n]) => k + " " + n).join(" / ")}</option>)}
      </select></label>}
      <button className="btn" type="button" onClick={() => set({
        base: null, name: "", variant: 0, confirm: 1,
        entry: { join: "and", rules: [newRule(true)] }, exit: { join: "and", rules: [newRule(false)] },
      })}>새 조건식 작성</button>
    </div>
    {(!d.base || source.kind === "position") && <>
      <p className="hint">{d.base ? "기본 전략이 보유일 때 진입 조건을 더 확인합니다. 기본 청산 또는 추가 청산 조건 중 하나가 맞으면 매도합니다." : "각 지표 옆에 거래일 수를 입력하세요. 진입과 청산이 겹치면 청산을 우선합니다."}</p>
      <p className="hint">SEC 재무 지표는 최근 공시의 회계연도 누적 또는 연간 실적입니다. 성장률은 전년 동기간 대비이며 20은 20%를 뜻합니다. 전년 값이 0 이하이면 성장률은 미확인입니다. 공시 다음 거래일에 반영하고, 필요한 실적이 없으면 진입·청산을 보류합니다.</p>
      <div className="rs-groups">
        <Conditions entry group={d.entry} change={entry => set({ ...d, entry })} />
        <Conditions entry={false} group={d.exit} change={exit => set({ ...d, exit })} />
      </div>
      <label>청산 신호 연속 확인일<input type="number" required min="1" max="10" value={d.confirm} onChange={e => set({ ...d, confirm: +e.target.value })} /></label>
    </>}
    <p className="hint">기존　{summary(source.definition)}</p><p>변경　{summary(d)}</p>
    <button className="btn primary" disabled={busy || !d.name.trim() || (!d.base && !(d.entry.rules.length && d.exit.rules.length))}>새 버전 발행</button>
    <span className="hint"> 같은 이름으로 저장해도 이전 버전과 모의투자 설정은 유지됩니다.</span>
  </form>;
}

function DeployPanel({ draft, onCancel, onCreated, busy }: {
  draft: DeployDraft; onCancel: () => void; onCreated: (name: string) => void; busy: boolean;
}) {
  const [name, setName] = useState(draft.name);
  const [capital, setCapital] = useState(String(draft.capital));
  const [capPct, setCapPct] = useState(String(draft.cap_pct));
  const [maxDd, setMaxDd] = useState("15");
  const [stopLoss, setStopLoss] = useState(draft.stop_loss_pct != null ? String(draft.stop_loss_pct) : "");
  const [takeProfit, setTakeProfit] = useState(draft.take_profit_pct != null ? String(draft.take_profit_pct) : "");
  const [trailing, setTrailing] = useState(draft.trailing_stop_pct != null ? String(draft.trailing_stop_pct) : "");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");

  async function submit(e: FormEvent) {
    e.preventDefault();
    setSubmitting(true);
    setError("");
    try {
      await getJSON("/desk/auto/accounts", post({
        name: name.trim(),
        strategy_id: draft.strategy_id,
        symbols: draft.symbols,
        capital: Number(capital),
        cap_pct: Number(capPct),
        fee_bps: draft.fee_bps,
        slip_bps: draft.slip_bps,
        stop_loss_pct: stopLoss.trim() ? Number(stopLoss) : null,
        take_profit_pct: takeProfit.trim() ? Number(takeProfit) : null,
        trailing_stop_pct: trailing.trim() ? Number(trailing) : null,
        max_drawdown_pct: maxDd.trim() ? Number(maxDd) : null,
        baseline: draft.baseline,
      }));
      onCreated(name.trim());
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setSubmitting(false);
    }
  }

  return <section className="rs-deploy" aria-label="가상 자동매매 등록">
    <div className="rs-fields">
      <h3>가상 자동매매 계좌 등록</h3>
      <span className="hint">{draft.strategy_label} · {draft.symbols.join(", ")}</span>
    </div>
    <p className="hint">등록 직후의 확정 일봉부터 신호를 계산해 다음 정규장 시가에 가상 주문을 체결합니다. 백테스트 기대치(수익률 {pct(draft.baseline.ret)}, 연환산 {draft.baseline.cagr != null ? pct(draft.baseline.cagr) : "—"}, MDD {pct(draft.baseline.drawdown)})를 함께 저장해 현실 성과와 나란히 검증합니다.</p>
    {error && <p role="alert">{error}</p>}
    <form onSubmit={submit}>
      <div className="rs-fields">
        <label className="rs-symbols">계좌 이름<input required maxLength={80} value={name} onChange={e => setName(e.target.value)} /></label>
        <label>원금 (USD)<input required type="number" min="1" step="any" value={capital} onChange={e => setCapital(e.target.value)} /></label>
        <label>종목당 한도 (%)<input required type="number" min="0.01" max="100" step="any" value={capPct} onChange={e => setCapPct(e.target.value)} /></label>
      </div>
      <div className="rs-fields">
        <label>손절 (%)<input type="number" min="0.1" max="99.9" step="any" placeholder="없음" value={stopLoss} onChange={e => setStopLoss(e.target.value)} /></label>
        <label>익절 (%)<input type="number" min="0.1" max="1000" step="any" placeholder="없음" value={takeProfit} onChange={e => setTakeProfit(e.target.value)} /></label>
        <label>트레일링 (%)<input type="number" min="0.1" max="99.9" step="any" placeholder="없음" value={trailing} onChange={e => setTrailing(e.target.value)} /></label>
        <label>킬스위치 MDD (%)<input type="number" min="1" max="99" step="any" placeholder="없음" value={maxDd} onChange={e => setMaxDd(e.target.value)} /></label>
        <button className="btn primary" disabled={busy || submitting}>{submitting ? "등록 중…" : "가상 자동매매 시작"}</button>
        <button className="btn" type="button" onClick={onCancel}>취소</button>
      </div>
    </form>
  </section>;
}

type SortKey = "oos" | "ret" | "cagr" | "sharpe" | "drawdown" | "win_rate" | "trades";

function DiscoveryBoard({ data, onInspect, onDeployRow, busy }: {
  data: DiscoverResult;
  onInspect: (strategyId: string) => void;
  onDeployRow: (row: DiscoverRow) => void;
  busy: boolean;
}) {
  const [sortBy, setSortBy] = useState<SortKey>("oos");
  const sorted = useMemo(() => {
    const arr = [...data.strategies];
    arr.sort((a, b) => {
      const av = a[sortBy];
      const bv = b[sortBy];
      if (sortBy === "drawdown") return (bv ?? -1) - (av ?? -1);
      if (av == null && bv == null) return b.ret - a.ret;
      if (av == null) return 1;
      if (bv == null) return -1;
      return bv - av;
    });
    return arr;
  }, [data.strategies, sortBy]);
  const bh = data.benchmark;
  return <section>
    <div className="rs-fields">
      <h2>전략 발굴 리더보드</h2>
      <span className="hint">{data.request.symbols.join(", ")} · {data.start} ~ {data.end} ({data.trading_days}거래일) · 원금 {usd(data.request.capital)} · 종목당 {data.request.cap}% · 비용 {data.request.fee}+{data.request.slip}bp</span>
    </div>
    <div className="rs-bench">
      <b>기준선 · 동일비중 단순 보유</b>
      <span>수익률 <b className={dirClass(bh.ret, 0)}>{pct(bh.ret)}</b></span>
      <span>연환산 <b>{pct(bh.cagr)}</b></span>
      <span>후반(OOS) <b>{pct(bh.oos)}</b></span>
      <span>최대 낙폭 <b className="down">{pct(bh.drawdown)}</b></span>
      <span>샤프 <b>{fmtSharpe(bh.sharpe)}</b></span>
    </div>
    <div className="rs-fields">
      <span className="hint">정렬 기준</span>
      {([["oos", "후반(OOS)"], ["ret", "전체 수익률"], ["cagr", "연환산"], ["sharpe", "샤프"], ["drawdown", "낮은 MDD"], ["win_rate", "승률"], ["trades", "거래수"]] as [SortKey, string][]).map(([k, label]) =>
        <button key={k} type="button" className="btn" aria-pressed={sortBy === k} onClick={() => setSortBy(k)}>{label}</button>
      )}
    </div>
    <div className="table-wrap"><table className="table compact">
      <thead><tr>{["전략", "수익률", "연환산", "단순보유 대비", "후반(OOS)", "OOS 초과", "샤프", "MDD", "승률", "거래수", "동작"].map(x => <th key={x}>{x}</th>)}</tr></thead>
      <tbody>{sorted.map(r => <tr key={r.strategy_id}>
        <th scope="row" title={r.rule}>{r.label}{r.missing_days > 0 && <small className="rs-warn"> 보류 {r.missing_days}일</small>}</th>
        <td className={dirClass(r.ret, 0)}>{pct(r.ret)}</td>
        <td>{pct(r.cagr)}</td>
        <td className={dirClass(r.excess_ret, 0)}>{pct(r.excess_ret)}</td>
        <td>{pct(r.oos)}</td>
        <td className={dirClass(r.oos_excess ?? 0, 0)}>{r.oos_excess != null ? pct(r.oos_excess) : "—"}</td>
        <td>{fmtSharpe(r.sharpe)}</td>
        <td>{pct(r.drawdown)}</td>
        <td>{fmtWin(r.win_rate)}</td>
        <td>{r.trades}</td>
        <td className="rs-actions">
          <button type="button" className="btn" disabled={busy} onClick={() => onInspect(r.strategy_id)}>상세 보기</button>
          <button type="button" className="btn primary" disabled={busy} onClick={() => onDeployRow(r)}>가상 자동매매 시작</button>
        </td>
      </tr>)}</tbody>
    </table></div>
    <p className="hint">과거에 잘 나온 전략은 우연이나 과최적화일 수 있습니다. 반드시 가상 자동매매 계좌로 현실 시간의 미사용 구간에서 재검증하세요.</p>
  </section>;
}

function Results({ run, onPick, onDeploy }: { run: Run; onPick: (s: string) => void; onDeploy?: (row: Row, id: string) => void }) {
  const { rows, days, request: req } = run;
  const [active, setActive] = useState(0);
  const [index, setIndex] = useState(0);
  const [cursor, setCursor] = useState(days.length - 1);
  const row = rows[active], t = row.trades[index];
  const theme = document.documentElement.dataset.theme ?? "dark";
  const early = row.trades.filter(x => !x.open && x.days <= 3 && x.profit < 0);
  const lines = useMemo(() => rows.map(r => r.curve.map((v, i): [number, number] =>
    [timestamp(days[i]), v / req.capital])), [rows, days, req.capital]);
  const other = rows[active === 1 ? 0 : 1];
  const { markers, candles } = useMemo(() => {
    const markers: Marker[] = t ? [{ time: timestamp(days[t.entry]), side: "buy", price: t.price_in }] : [];
    if (t && !t.open) markers.push({ time: timestamp(days[t.exit]), side: "sell", price: t.price_out, ret: t.ret });
    const start = t ? Math.max(0, t.entry - 10) : 0;
    const candles = t ? run.bars[t.symbol].slice(start, t.exit + 11).map((bar, i) => [timestamp(days[start + i]), ...bar] as Candle) : [];
    return { markers, candles };
  }, [t, days, run.bars]);
  return <>
    <section>
      <div className="rs-fields">
        <h2>같은 원금으로 비교한 결과</h2>
        {onDeploy && <button type="button" className="btn primary" onClick={() => onDeploy(rows[0], req.strategy_id)}>이 설정으로 가상 자동매매 시작</button>}
      </div>
      <p className="hint">{req.symbols.join(", ")} · {days[0]} ~ {days[days.length - 1]} · 원금 {usd(req.capital)} · 종목당 {req.cap}% 한도 · 편도 수수료 {req.fee}bp, 슬리피지 {req.slip}bp
        {req.stop_loss != null && ` · 손절 -${req.stop_loss}%`}
        {req.take_profit != null && ` · 익절 +${req.take_profit}%`}
        {req.trailing_stop != null && ` · 트레일링 -${req.trailing_stop}%`}</p>
      <div className="table-wrap"><table className="table compact">
        <thead><tr>{["전략 선택", "순손익", "수익률", "연환산", "샤프", "최대 낙폭", "승률", "거래", "거래 비용", "현금", "보유 평가액", "평균 노출", "회전율", "표본 밖"].map(s => <th key={s}>{s}</th>)}</tr></thead>
        <tbody>{rows.map((r, i) => <tr key={i} className={i === active ? "on" : ""}>
          <td><button className="btn link" aria-pressed={i === active} onClick={() => { setActive(i); setIndex(0); }}>{r.label}</button></td>
          <td className={dirClass(r.profit, 0)}>{usd(r.profit)}</td><td>{pct(r.ret)}</td>
          <td>{r.cagr != null ? pct(r.cagr) : "—"}</td><td>{fmtSharpe(r.sharpe)}</td>
          <td>{pct(r.drawdown)}</td><td>{fmtWin(r.win_rate)}</td>
          <td>{r.trades.length}</td><td>{usd(r.costs)}</td><td>{usd(r.cash)}</td><td>{usd(r.invested)}</td>
          <td>{pct(r.exposure, 1, false)}</td><td>{pct(r.turnover, 0, false)}</td><td>{pct(r.oos)}</td>
        </tr>)}</tbody>
      </table></div>
      <p className="hint">{row.oos_start ? row.oos_start + "부터 고정 규칙의 후반 구간 수익률입니다. 전략 제작에 사용한 구간이라면 별도 미사용 기간에서 검증하세요." : "후반 구간을 나눌 일봉이 부족합니다."} 단순 보유는 첫 시가에 균등 배분합니다. 병행은 원금의 절반까지 장기 보유에 씁니다.</p>
      {run.validation && <details><summary>{run.validation.label} 기본형 통계 검증</summary>
        <p>워크포워드 {run.validation.folds}구간 수익률 {pct(run.validation.ret)} · 무작위 검정 p값 {run.validation.p ?? "자료 부족"} · DSR {run.validation.dsr}</p>
        <p className="hint">기본 전략의 설정을 구간마다 다시 고른 결과입니다. 추가 조건과 정수 주 제약은 적용하지 않으며 비용은 수수료와 슬리피지의 합으로 계산합니다.</p>
      </details>}
      <EquityChart a={lines[active]} b={lines[active === 1 ? 0 : 1]} aLabel={row.label} bLabel={other.label} theme={theme} />
      <input className="rs-slider" type="range" aria-label="자산곡선 거래일" min={0} max={days.length - 1} value={cursor} onChange={e => setCursor(+e.target.value)} />
      <p aria-live="polite">{days[cursor]}　{row.label} {usd(row.curve[cursor])}　{other.label} {usd(other.curve[cursor])}</p>
      {run.fundamentals && Object.keys(run.fundamentals).length > 0 && <details>
        <summary>시점별 SEC 재무 데이터 · 판단 보류 내역</summary>
        <p className="hint">공시일 다음 거래일 종가 판단부터 사용합니다. 실적이 없는 날짜는 신호를 보류하고 보유 상태를 유지합니다.</p>
        <p>자산곡선에서 선택한 {days[cursor]}의 실적</p>
        <div className="table-wrap"><table className="table compact">
          <thead><tr><th>종목</th>{fundamentalNames.map(c => <th key={c}>{names[c]}</th>)}
            {Object.values(fundamentalMeta).map(c => <th key={c}>{c}</th>)}</tr></thead>
          <tbody>{Object.entries(run.fundamentals).map(([symbol, data]) => <tr key={symbol}>
            <th scope="row">{symbol}</th>{[...fundamentalNames, ...Object.keys(fundamentalMeta)].map(c => {
              const value = data.values[cursor]?.[data.columns.indexOf(c)];
              return <td key={c}>{value == null ? "—" : typeof value === "number" ? (c === "net_income" ? usd(value) : value.toFixed(2)) : value}</td>;
            })}
          </tr>)}</tbody>
        </table></div>
        <p className="hint">SEC EDGAR Companyfacts · 기간 내 판단 보류 일수</p>
        {Object.entries(run.fundamentals).map(([symbol, data]) => <p key={symbol}>
          {symbol} · {Object.entries(data.missing).map(([id, count]) => (id === req.strategy_id ? rows[0].label : rows[rows.length - 1].label) + " " + count + "일").join(" · ")}
          {data.error && <span role="alert"> · {data.error}</span>}
        </p>)}
      </details>}
      <details><summary>일별 자산 표</summary><div className="table-wrap"><table className="table compact"><thead><tr><th>거래일</th><th>{row.label}</th><th>{other.label}</th></tr></thead>
        <tbody>{days.map((day, i) => <tr key={day}><td>{day}</td><td>{usd(row.curve[i])}</td><td>{usd(other.curve[i])}</td></tr>)}</tbody></table></div></details>
    </section>
    <section>
      <h2>{row.label} 거래 복기</h2>
      <p>3거래일 이내 손실 {early.length}건 · {usd(early.reduce((sum, x) => sum + x.profit, 0))}</p>
      {row.skips.length > 0 && <details><summary>매수 보류 {row.skips.length}건</summary>{row.skips.map((s, i) => <div key={i}>{s.date}　{s.symbol} · {s.reason}</div>)}</details>}
      {!t ? <p>이 기간에는 체결이 없습니다.</p> : <div className="rs-review">
        <div className="table-wrap"><table className="table compact"><thead><tr><th>거래 선택</th><th>매도·평가일</th><th>수량</th><th>손익</th><th>수익률</th></tr></thead>
          <tbody>{row.trades.map((x, i) => <tr key={i} className={index === i ? "on" : ""}>
            <td><button className="btn link" aria-pressed={index === i} onClick={() => setIndex(i)}>{x.symbol} {days[x.entry]}{x.long && " 장기"}</button></td>
            <td>{x.open ? "평가 " : ""}{days[x.exit]}</td><td>{x.qty}</td><td className={dirClass(x.profit, 0)}>{usd(x.profit)}</td><td>{pct(x.ret)}</td>
          </tr>)}</tbody>
        </table></div>
        <div>
          <button className="btn link" onClick={() => onPick(t.symbol)}>{t.symbol} 종목 보기</button>　{t.days}거래일 · {t.open ? "평가" : "실현"}손익 {usd(t.profit)} ({pct(t.ret)})
          <PriceChart candles={candles} markers={markers} theme={theme} tradeLabels height={245} />
          <details><summary>체결 구간 일봉 표</summary><div className="table-wrap"><table className="table compact">
            <thead><tr><th>거래일</th><th>시가</th><th>고가</th><th>저가</th><th>종가</th></tr></thead>
            <tbody>{candles.map(([time, o, h, l, c]) => <tr key={time} className={time >= timestamp(days[t.entry]) && time <= timestamp(days[t.exit]) ? "on" : ""}>
              <td>{new Date(time * 1000).toISOString().slice(0, 10)}</td><td>{usd(o)}</td><td>{usd(h)}</td><td>{usd(l)}</td><td>{usd(c)}</td>
            </tr>)}</tbody></table></div></details>
          <p><b className="up">▲ 매수</b> {days[t.entry]}　{usd(t.price_in)} → 비용 포함 {usd(t.net_in)} × {t.qty}주</p>
          <p className="hint">{t.why_in}</p>
          <p><b className="down">{t.open ? "평가" : "▼ 매도"}</b> {days[t.exit]}　{usd(t.price_out)}{!t.open && " → 비용 차감 " + usd(t.net_out)}</p>
          <p className="hint">{t.why_out}</p><p>보유 중 고가 {usd(t.high)} · 저가 {usd(t.low)}</p>
        </div>
      </div>}
    </section>
  </>;
}

export default function Research({
  symbol,
  onPick,
  onDeploy,
  mode = "backtest",
  selectedStrategy,
  onSelectStrategy,
  onBacktest,
  onOpenStudio,
}: {
  symbol: string;
  onPick: (s: string) => void;
  onDeploy?: () => void;
  mode?: "studio" | "backtest";
  selectedStrategy?: string;
  onSelectStrategy?: (id: string) => void;
  onBacktest?: (strategyId: string) => void;
  onOpenStudio?: () => void;
}) {
  const [items, setItems] = useState<Strategy[]>([]);
  const [history, setHistory] = useState<RecordItem[]>([]);
  const [localKey, setLocalKey] = useState(() => selectedStrategy || new URLSearchParams(location.search).get("strategy") || "sma_cross");
  const key = selectedStrategy ?? localKey;
  const [symbols, setSymbols] = useState(symbol);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [run, setRun] = useState<Run>();
  const [discovery, setDiscovery] = useState<DiscoverResult>();
  const [deploy, setDeploy] = useState<DeployDraft>();
  const [deployedName, setDeployedName] = useState("");
  const [notice, setNotice] = useState("");
  const item = items.find(s => s.id === key) ?? items[0];

  useEffect(() => {
    let alive = true;
    Promise.all([getJSON<Strategy[]>("/desk/strategies"), getJSON<RecordItem[]>("/desk/backtests")])
      .then(([list, records]) => { if (alive) { setItems(list); setHistory(records); } })
      .catch(e => { if (alive) setError(e.message); });
    return () => { alive = false; };
  }, []);

  function select(id: string) {
    const url = new URL(location.href);
    url.searchParams.set("strategy", id);
    window.history.replaceState(window.history.state, "", url);
    if (onSelectStrategy) onSelectStrategy(id);
    else setLocalKey(id);
    setNotice("");
  }

  async function execute(task: () => Promise<void>) {
    setBusy(true);
    setError("");
    setNotice("");
    try { await task(); }
    catch (e) { setError((e as Error).message === "422" ? "조건과 기간, 종목 기호를 확인해 주세요." : (e as Error).message); }
    finally { setBusy(false); }
  }

  function save(d: Definition) {
    void execute(async () => {
      const saved = await getJSON<Strategy>("/desk/strategies", post(d));
      setItems([saved, ...items]);
      select(saved.id);
      setNotice(saved.label + " 발행 완료");
    });
  }

  function formPayload(f: FormData) {
    return {
      start: f.get("start") || null,
      end: f.get("end") || null,
      capital: Number(f.get("capital")),
      fee: Number(f.get("fee")),
      slip: Number(f.get("slip")),
      cap: Number(f.get("cap")),
      stop_loss: optNum(f.get("stop_loss")),
      take_profit: optNum(f.get("take_profit")),
      trailing_stop: optNum(f.get("trailing_stop")),
      symbols: symbols.trim().toUpperCase().split(/[,\s]+/).filter(Boolean),
    };
  }

  const kindLabel = (s: Strategy) => s.definition.base ? "파생 버전" : s.kind === "position" ? "조건식" : "내장 전략";
  const list = items.map(s => <option value={s.id} key={s.id}>{s.label}</option>);
  return <div className="research">
    {error && <p role="alert">{error}</p>}
    {deployedName && <section className="rs-success" role="status">
      <b>가상 자동매매 계좌 &ldquo;{deployedName}&rdquo; 등록 완료</b>
      <span>장 마감 후 확정 일봉 기준으로 자동 정산·체결됩니다.</span>
      {onDeploy && <button type="button" className="btn primary" onClick={onDeploy}>가상 자동매매 화면으로 이동</button>}
    </section>}
    {!item ? !error && <p role="status">전략을 불러오는 중…</p> : mode === "studio" ? <>
      <section>
        <div className="rs-fields">
          <h2>전략 연구실</h2>
          <span className="hint">내장 전략, Python 전략, 직접 만든 조건식 버전을 조회·편집·발행합니다.</span>
          <span role="status">{notice}</span>
        </div>
        <div className="table-wrap"><table className="table compact">
          <thead><tr><th>이름</th><th>유형</th><th>규칙 요약</th><th>동작</th></tr></thead>
          <tbody>{items.map(s => <tr key={s.id} className={s.id === item.id ? "on" : ""}>
            <th scope="row">{s.label}</th>
            <td>{kindLabel(s)}</td>
            <td className="rs-rule-cell">{s.rule}</td>
            <td className="rs-actions">
              <button type="button" className="btn" aria-pressed={s.id === item.id} onClick={() => select(s.id)}>선택 / 편집</button>
              {onBacktest && <button type="button" className="btn primary" onClick={() => onBacktest(s.id)}>백테스트 실행</button>}
            </td>
          </tr>)}</tbody>
        </table></div>
      </section>
      <section>
        <div className="rs-fields">
          <h3>{item.label} 편집 · 새 버전 발행</h3>
          {item.grid.length > 0 && <span className="hint">{Object.entries(item.grid[item.definition.variant]).map(([k, n]) => k + " " + n).join(" / ")}</span>}
        </div>
        <p className="hint">{item.rule}</p>
        <Editor key={item.id} source={item} save={save} busy={busy} />
      </section>
    </> : <>
      <section>
        <div className="rs-fields">
          <h2>백테스트 · 전략 발굴</h2>
          <select aria-label="검증할 전략 선택" value={item.id} disabled={busy} onChange={e => select(e.target.value)}>{list}</select>
          {onOpenStudio && <button type="button" className="btn" onClick={onOpenStudio}>전략 편집·새 조건식 만들기</button>}
          <span role="status">{notice}</span>
        </div>
        <p className="hint">{item.rule}{item.grid.length > 0 && ` · ${Object.entries(item.grid[item.definition.variant]).map(([k, n]) => k + " " + n).join(" / ")}`}</p>
        <div className="rs-fields rs-presets">
          <span className="hint">빠른 종목군</span>
          {PRESETS.map(p => <button key={p.label} type="button" className="btn" onClick={() => setSymbols(p.symbols)}>{p.label}</button>)}
        </div>
        <form onSubmit={e => {
          e.preventDefault();
          const submitter = (e.nativeEvent as SubmitEvent).submitter as HTMLButtonElement | null;
          const runMode = submitter?.value || "single";
          const payload = formPayload(new FormData(e.currentTarget));
          const compareId = new FormData(e.currentTarget).get("compare") || null;
          void execute(async () => {
            setDeployedName("");
            if (runMode === "discover") {
              const result = await getJSON<DiscoverResult>("/desk/discover", post({ ...payload, include_user: true }));
              setDiscovery(result);
            } else {
              const result = await getJSON<Run>("/desk/backtests", post({ ...payload, strategy_id: item.id, compare_id: compareId }));
              setRun(result);
              setHistory(await getJSON<RecordItem[]>("/desk/backtests"));
            }
          });
        }}>
          <div className="rs-fields">
            <label className="rs-symbols">매수 우선순위 · 최대 20종목<input required value={symbols} onChange={e => setSymbols(e.target.value)} placeholder="NVDA, PLTR" /></label>
            <label>시작일<input type="date" name="start" /></label><label>종료일<input type="date" name="end" /></label>
            <label>추가 비교<select name="compare"><option value="">선택 안 함</option>{list}</select></label>
          </div>
          <div className="rs-fields">
            <label>원금 (USD)<input name="capital" required type="number" min="1" max="10000000000" step="any" defaultValue="10000" /></label>
            <label>종목당 한도 (%)<input name="cap" required type="number" min=".01" max="100" step="any" defaultValue="100" /></label>
            <label>수수료 (bp)<input name="fee" required type="number" min="0" max="500" step="any" defaultValue="5" /></label>
            <label>슬리피지 (bp)<input name="slip" required type="number" min="0" max="500" step="any" defaultValue="5" /></label>
          </div>
          <div className="rs-fields">
            <label>손절 (%)<input name="stop_loss" type="number" min="0.1" max="99.9" step="any" placeholder="없음" /></label>
            <label>익절 (%)<input name="take_profit" type="number" min="0.1" max="1000" step="any" placeholder="없음" /></label>
            <label>트레일링 스톱 (%)<input name="trailing_stop" type="number" min="0.1" max="99.9" step="any" placeholder="없음" /></label>
            <button type="submit" value="single" className="btn" disabled={busy}>{busy ? "처리 중…" : "선택 전략 백테스트"}</button>
            <button type="submit" value="discover" className="btn primary" disabled={busy}>{busy ? "탐색 중…" : "전체 전략 발굴 (비교)"}</button>
          </div>
        </form>
        <p className="hint">기간을 비우면 공통 일봉 전체를 사용합니다. 직접 선택한 종목의 실제 과거 지수 편입 여부는 달랐을 수 있습니다. 한 계좌에서 매도 후 입력 순서대로 정수 주를 매수합니다. 손절·익절·트레일링 스톱은 종가 기준으로 확인해 다음 날 시가에 청산합니다.</p>
        {history.length > 0 && <label>이전 검증 기록<select value={run?.id ?? ""} disabled={busy} onChange={e => {
          const id = e.target.value;
          if (id) void execute(async () => setRun(await getJSON<Run>("/desk/backtests/" + id)));
          else setRun(undefined);
        }}><option value="">기록 선택</option>{history.map(r => <option key={r.id} value={r.id}>{new Date(r.date).toLocaleString("ko-KR")} · {r.label} · {r.request.symbols.join(", ")}</option>)}</select></label>}
      </section>
      {deploy && <DeployPanel draft={deploy} busy={busy} onCancel={() => setDeploy(undefined)} onCreated={name => { setDeploy(undefined); setDeployedName(name); }} />}
      {discovery && <DiscoveryBoard data={discovery} busy={busy}
        onInspect={strategyId => {
          select(strategyId);
          void execute(async () => {
            const req = discovery.request;
            const result = await getJSON<Run>("/desk/backtests", post({ ...req, strategy_id: strategyId, compare_id: null }));
            setRun(result);
            setHistory(await getJSON<RecordItem[]>("/desk/backtests"));
          });
        }}
        onDeployRow={row => {
          const req = discovery.request;
          setDeployedName("");
          setDeploy({
            name: `${row.label} (${req.symbols.slice(0, 3).join(",")}${req.symbols.length > 3 ? `+${req.symbols.length - 3}` : ""})`.slice(0, 80),
            strategy_id: row.strategy_id,
            strategy_label: row.label,
            symbols: req.symbols,
            capital: req.capital,
            cap_pct: req.cap,
            fee_bps: req.fee,
            slip_bps: req.slip,
            stop_loss_pct: req.stop_loss,
            take_profit_pct: req.take_profit,
            trailing_stop_pct: req.trailing_stop,
            baseline: {
              start: discovery.start, end: discovery.end, ret: row.ret, cagr: row.cagr, drawdown: row.drawdown,
              sharpe: row.sharpe, win_rate: row.win_rate, oos: row.oos, trades: row.trades,
            },
          });
        }} />}
      {run && <Results key={run.id} run={run} onPick={onPick} onDeploy={(row, strategyId) => {
        const req = run.request;
        setDeployedName("");
        setDeploy({
          name: `${row.label} (${req.symbols.slice(0, 3).join(",")}${req.symbols.length > 3 ? `+${req.symbols.length - 3}` : ""})`.slice(0, 80),
          strategy_id: strategyId,
          strategy_label: row.label,
          symbols: req.symbols,
          capital: req.capital,
          cap_pct: req.cap,
          fee_bps: req.fee,
          slip_bps: req.slip,
          stop_loss_pct: req.stop_loss ?? null,
          take_profit_pct: req.take_profit ?? null,
          trailing_stop_pct: req.trailing_stop ?? null,
          baseline: {
            start: run.days[0], end: run.days[run.days.length - 1], ret: row.ret, cagr: row.cagr ?? null,
            drawdown: row.drawdown, sharpe: row.sharpe ?? null, win_rate: row.win_rate ?? null,
            oos: row.oos, trades: row.trades.length,
          },
        });
      }} />}
    </>}
  </div>;
}
