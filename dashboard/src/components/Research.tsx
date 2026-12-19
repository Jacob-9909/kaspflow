import { useEffect, useMemo, useState } from "react";
import { getJSON, type Candle, type Marker } from "../api";
import { dirClass, pct, usd } from "../format";
import { EquityChart, PriceChart } from "./Charts";
import "./research.css";

type Rule = { left: string; period: number; op: string; right: string; value: number };
type Group = { join: string; rules: Rule[] };
type Definition = { name: string; base: string | null; variant: number; entry: Group; exit: Group; confirm: number };
type Strategy = { id: string; label: string; rule: string; kind: string; definition: Definition; grid: Record<string, number>[] };
type Trade = { symbol: string; entry: number; exit: number; qty: number; price_in: number; net_in: number;
  price_out: number; net_out: number; high: number; low: number; profit: number; ret: number; open: boolean;
  why_in: string; why_out: string; long: boolean; days: number };
type Row = { label: string; cash: number; invested: number; curve: number[]; trades: Trade[]; ret: number;
  profit: number; costs: number; exposure: number; turnover: number; drawdown: number; oos: number | null;
  oos_start: string | null; skips: { symbol: string; date: string; reason: string }[] };
type Settings = { symbols: string[]; fee: number; slip: number; capital: number; cap: number; strategy_id: string;
  compare_id: string | null; start: string | null; end: string | null };
type Fundamentals = { source: string; columns: string[]; values: (string | number | null)[][]; error: string | null; missing: Record<string, number> };
type Run = { fundamentals?: Record<string, Fundamentals>; validation?: {label: string; dsr: number; p: number | null; ret: number; folds: number}; id: string; request: Settings; rows: Row[]; days: string[]; bars: Record<string, number[][]> };
type RecordItem = Pick<Run, "id" | "request"> & { label: string; date: string };

const names: Record<string, string> = { close: "종가", sma: "이동평균", ema: "지수이동평균", rsi: "RSI",
  volume: "거래량", volume_sma: "평균 거래량", high: "직전 최고가", low: "직전 최저가",
  rev_growth_yoy: "매출 성장률 (%)", eps_growth_yoy: "희석 EPS 성장률 (%)", net_margin: "순이익률 (%)", net_income: "순이익 (USD)" };
const fundamentalNames = ["rev_growth_yoy", "eps_growth_yoy", "net_margin", "net_income"];
const fundamentalMeta: Record<string, string> = { fundamental_filed: "공시일", fundamental_start: "기간 시작", fundamental_end: "기간 종료", fundamental_accession: "공시 번호" };
const ops: Record<string, string> = { ">": "초과", "<": "미만", ">=": "이상", "<=": "이하", cross_up: "상향 돌파", cross_down: "하향 이탈" };
const period = (name: string) => !["close", "volume", ...fundamentalNames].includes(name);
const options = (obj: Record<string, string>) => Object.entries(obj).map(([key, label]) => <option value={key} key={key}>{label}</option>);
const newRule = (entry: boolean): Rule => ({ left: "close", period: 14, op: entry ? ">" : "<=", right: "sma", value: 20 });
const post = (body: unknown) => ({ method: "POST", headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body), signal: AbortSignal.timeout(120_000) });
const timestamp = (day: string) => Date.parse(day) / 1000;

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
      <button className="btn" type="button" onClick={() => set({ base: null, name: "", variant: 0, confirm: 1,
        entry: { join: "and", rules: [newRule(true)] }, exit: { join: "and", rules: [newRule(false)] } })}>새 조건식 작성</button>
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

function Results({ run, onPick }: { run: Run; onPick: (s: string) => void }) {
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
    const candles = t ? run.bars[t.symbol].slice(start, t.exit + 11).map((bar, i) => [timestamp(days[start+i]), ...bar] as Candle) : [];
    return { markers, candles };
  }, [t, days, run.bars]);
  return <>
    <section>
      <h2>같은 원금으로 비교한 결과</h2>
      <p className="hint">{req.symbols.join(", ")} · {days[0]} ~ {days[days.length - 1]} · 원금 {usd(req.capital)} · 종목당 {req.cap}% 한도 · 편도 수수료 {req.fee}bp, 슬리피지 {req.slip}bp</p>
      <div className="table-wrap"><table className="table compact">
        <thead><tr>{["전략 선택", "순손익", "수익률", "최대 낙폭", "거래", "거래 비용", "현금", "보유 평가액", "평균 노출", "회전율", "표본 밖"].map(s => <th key={s}>{s}</th>)}</tr></thead>
        <tbody>{rows.map((r, i) => <tr key={i} className={i === active ? "on" : ""}>
          <td><button className="btn link" aria-pressed={i === active} onClick={() => { setActive(i); setIndex(0); }}>{r.label}</button></td>
          <td className={dirClass(r.profit, 0)}>{usd(r.profit)}</td><td>{pct(r.ret)}</td><td>{pct(r.drawdown)}</td>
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
      <input className="rs-slider" type="range" aria-label="자산곡선 거래일" min={0} max={days.length-1} value={cursor} onChange={e => setCursor(+e.target.value)} />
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

export default function Research({ symbol, onPick }: { symbol: string; onPick: (s: string) => void }) {
  const [items, setItems] = useState<Strategy[]>([]);
  const [history, setHistory] = useState<RecordItem[]>([]);
  const [key, setKey] = useState(() => new URLSearchParams(location.search).get("strategy") || "sma_cross");
  const [symbols, setSymbols] = useState(symbol);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [run, setRun] = useState<Run>();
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
    setKey(id);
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
  const list = items.map(s => <option value={s.id} key={s.id}>{s.label}</option>);
  return <div className="research">
    {error && <p role="alert">{error}</p>}
    {!item ? !error && <p role="status">전략을 불러오는 중…</p> : <>
      <section>
        <div className="rs-fields"><h2>전략 연구실</h2>
          <select aria-label="전략 버전 선택" value={item.id} disabled={busy} onChange={e => select(e.target.value)}>{list}</select>
          <span role="status">{notice}</span>
        </div>
        <p>{item.rule} {item.grid.length > 0 && <span className="hint">{Object.entries(item.grid[item.definition.variant]).map(([k, n]) => k + " " + n).join(" / ")}</span>}</p>
        <details><summary>전략 복제 및 조건 편집</summary><Editor key={item.id} source={item} save={save} busy={busy} /></details>
      </section>
      <section>
        <h2>포트폴리오 검증</h2>
        <form onSubmit={e => {
          e.preventDefault();
          const f = new FormData(e.currentTarget);
          void execute(async () => {
            const request = { strategy_id: item.id, compare_id: f.get("compare") || null, start: f.get("start") || null,
              end: f.get("end") || null, capital: Number(f.get("capital")), fee: Number(f.get("fee")),
              slip: Number(f.get("slip")), cap: Number(f.get("cap")), symbols: symbols.trim().toUpperCase().split(/[,\s]+/) };
            const result = await getJSON<Run>("/desk/backtests", post(request));
            setRun(result);
            setHistory(await getJSON<RecordItem[]>("/desk/backtests"));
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
            <button className="btn primary" disabled={busy}>{busy ? "처리 중…" : "백테스트 실행"}</button>
          </div>
        </form>
        <p className="hint">기간을 비우면 공통 일봉 전체를 사용합니다. 직접 선택한 종목의 실제 과거 지수 편입 여부는 달랐을 수 있습니다. 한 계좌에서 매도 후 입력 순서대로 정수 주를 매수합니다. 종목당 한도가 100%면 첫 종목이 원금을 대부분 쓸 수 있습니다.</p>
        {history.length > 0 && <label>이전 검증 기록<select value={run?.id ?? ""} disabled={busy} onChange={e => {
          const id = e.target.value;
          if (id) void execute(async () => setRun(await getJSON<Run>("/desk/backtests/" + id)));
          else setRun(undefined);
        }}><option value="">기록 선택</option>{history.map(r => <option key={r.id} value={r.id}>{new Date(r.date).toLocaleString("ko-KR")} · {r.label} · {r.request.symbols.join(", ")}</option>)}</select></label>}
      </section>
      {run && <Results key={run.id} run={run} onPick={onPick} />}
    </>}
  </div>;
}
