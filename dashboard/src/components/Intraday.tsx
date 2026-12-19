import { useEffect, useMemo, useState } from "react";
import { getJSON, type Candle, type Marker } from "../api";
import { dirClass, num, pct, usd } from "../format";
import { PriceChart } from "./Charts";
import "./research.css";

type Session = { date: string; expected: number; available: number; status: string };
type Coverage = {
  start: string; end: string; expected: number; available: number; complete: number; sessions: Session[];
};
type Data = Coverage & {
  plan: { price: number; stop: number | null; target: number | null; version: string; updated_at: string } | null;
  sync: { attempted_at: string; succeeded_at: string | null; error: string | null } | null;
  bounds: { first: string | null; last: string | null }; source: string;
};
type Trade = {
  date: string; entry: number; exit: number; entry_time: number; exit_time: number; qty: number;
  price_in: number; price_out: number; spent: number; profit: number; cost: number; ret: number; reason: string;
};
type Result = { coverage: Coverage; trades: Trade[]; capital: number; cash: number; profit: number | null;
  costs: number; ret: number | null; drawdown: number | null };
type Mode = "price" | "sma" | "rsi";
const modeName = { price: "가격 돌파", sma: "이동평균 돌파", rsi: "RSI 과매도" };
const nyDate = new Intl.DateTimeFormat("en-CA", { timeZone: "America/New_York", year: "numeric", month: "2-digit", day: "2-digit" });
const nyTime = new Intl.DateTimeFormat("ko-KR", { timeZone: "America/New_York", hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
const dateOf = (iso: string | null) => iso ? nyDate.format(new Date(iso)) : "—";
const timeOf = (t: number) => nyTime.format(new Date(t * 1000));

export default function Intraday({ symbol }: { symbol: string }) {
  const [start, setStart] = useState(() => nyDate.format(new Date(Date.now() - 90 * 86400000)));
  const [end, setEnd] = useState(() => nyDate.format(new Date()));
  const [mode, setMode] = useState<Mode>("sma");
  const [entry, setEntry] = useState("");
  const [stop, setStop] = useState("");
  const [target, setTarget] = useState("");
  const [period, setPeriod] = useState("14");
  const [rsiBuy, setRsiBuy] = useState("30");
  const [rsiSell, setRsiSell] = useState("70");
  const [capital, setCapital] = useState("10000");
  const [fee, setFee] = useState("5");
  const [slip, setSlip] = useState("5");
  const [data, setData] = useState<Data>();
  const [run, setRun] = useState<{ label: string; settings: string; result: Result }>();
  const [day, setDay] = useState("");
  const [chart, setChart] = useState<{ day: string; bars: Candle[]; error?: string }>();
  const [refresh, setRefresh] = useState(0);
  const [working, setWorking] = useState("");
  const [error, setError] = useState("");
  const [loadError, setLoadError] = useState("");
  const path = encodeURIComponent(symbol);
  const rangeValid = Boolean(start && end && start <= end);
  useEffect(() => {
    setData(undefined);
    setLoadError("");
    if (!rangeValid) return;
    let live = true;
    getJSON<Data>(`/desk/intraday/coverage/${path}?start=${start}&end=${end}`)
      .then(d => { if (live) setData(d); })
      .catch(e => { if (live) setLoadError(e.message); });
    return () => { live = false; };
  }, [path, start, end, refresh, rangeValid]);
  useEffect(() => {
    if (!day) return;
    let live = true;
    getJSON<Candle[]>(`/desk/intraday/session/${path}?day=${day}`)
      .then(bars => { if (live) setChart({ day, bars }); })
      .catch(e => { if (live) setChart({ day, bars: [], error: e.message }); });
    return () => { live = false; };
  }, [path, day, refresh]);
  const markers = useMemo(() => (run?.result.trades ?? []).filter(t => t.date === day).flatMap<Marker>(t => [
    { time: t.entry, side: "buy", price: t.price_in },
    { time: t.exit, side: "sell", price: t.price_out, ret: t.ret },
  ]), [run, day]);
  async function backfill() {
    setWorking("수집 중…");
    setError("");
    try {
      await getJSON(`/desk/intraday/backfill/${path}`, { method: "POST", signal: AbortSignal.timeout(120000) });
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setWorking("");
      setRefresh(n => n + 1);
    }
  }
  async function test() {
    setWorking("검증 중…");
    setError("");
    setRun(undefined);
    try {
      const result = await getJSON<Result>(`/desk/intraday/backtest/${path}`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        signal: AbortSignal.timeout(120000),
        body: JSON.stringify({ start, end, capital: Number(capital), fee: Number(fee), slip: Number(slip),
          mode, entry: mode === "price" && entry ? Number(entry) : null, stop: mode === "price" && stop ? Number(stop) : null,
          target: mode === "price" && target ? Number(target) : null, period: Number(period),
          rsi_buy: Number(rsiBuy), rsi_sell: Number(rsiSell) }),
      });
      const rule = mode === "price" ? `진입 $${entry} · 손절 ${stop || "미설정"} · 목표 ${target || "미설정"}` :
        mode === "sma" ? `SMA ${period}봉` : `RSI ${period}봉 · 진입 ${rsiBuy} · 청산 ${rsiSell}`;
      setRun({ label: modeName[mode], settings: `${rule} · 편도 수수료 ${fee}bp · 슬리피지 ${slip}bp`, result });
      setDay(result.trades[0]?.date ?? result.coverage.sessions.find(s => s.status === "완전")?.date ?? "");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setWorking("");
    }
  }
  const busy = Boolean(working);
  const result = run?.result;
  const sessions = result?.coverage.sessions ?? data?.sessions ?? [];
  const bars = chart?.day === day ? chart.bars : [];
  return <div className="research">
    <section>
      <h2>{symbol} 분봉 수집 범위</h2>
      <p className="hint">관심·보유·계획 종목의 5분봉을 정규장 중 증분 저장하고, 장 마감 후 무료 최근 과거 데이터를 주기적으로 보충합니다. 공급원의 조회 한도 이전 데이터는 보존된 봉이 있어야 검증할 수 있습니다.</p>
      <div className="rs-fields">
        <label>시작일<input type="date" value={start} disabled={busy} onChange={e => setStart(e.target.value)} /></label>
        <label>종료일<input type="date" value={end} max={nyDate.format(new Date())} disabled={busy} onChange={e => setEnd(e.target.value)} /></label>
        <button className="btn" disabled={busy || !rangeValid} onClick={backfill}>{working === "수집 중…" ? working : "최근 과거 분봉 보충"}</button>
      </div>
      {loadError && <p role="alert">{loadError}</p>}
      {!rangeValid && <p role="alert">시작일과 종료일을 확인해 주세요.</p>}
      {data ? <>
        <p>전체 보관 {dateOf(data.bounds.first)} ~ {dateOf(data.bounds.last)}　·　최근 보충 {dateOf(data.sync?.succeeded_at ?? null)}</p>
        <p><strong>완전 거래일 {data.complete} / {data.sessions.length}</strong>　·　검증된 봉 {data.available.toLocaleString()} / {data.expected.toLocaleString()} ({data.expected ? pct(data.available / data.expected, 1, false) : "—"})</p>
        <details open={data.complete !== data.sessions.length}>
          <summary>거래일별 데이터 검증</summary>
          <div className="table-wrap"><table className="table compact">
            <thead><tr><th scope="col">뉴욕 거래일</th><th scope="col">확인된 봉</th><th scope="col">기대 봉</th><th scope="col">검증 상태</th></tr></thead>
            <tbody>{data.sessions.map(s => <tr key={s.date}><th scope="row">{s.date}</th><td>{s.available}</td><td>{s.expected}</td><td>{s.status}</td></tr>)}</tbody>
          </table></div>
        </details>
        {data.sync?.error && <p role="alert">{data.sync.error}</p>}
        <p className="hint">{data.source} · 정규장 78개, 조기마감 42개 기준 · 휴장일 제외</p>
      </> : !loadError && rangeValid && <p role="status">저장된 분봉을 확인하고 있습니다.</p>}
    </section>
    <section>
      <h2>분봉 전략 검증</h2>
      <p className="hint">직전 완성 봉의 종가 조건으로 다음 5분봉 시가에 체결합니다. 지표는 당일 정규장부터 계산하고, 장 종료 시 보유분을 종가에 청산합니다. 누락 또는 미완성 거래일은 검증에서 제외됩니다.</p>
      <form onSubmit={e => { e.preventDefault(); void test(); }}>
        <div className="rs-fields">
          <label>전략<select disabled={busy} value={mode} onChange={e => setMode(e.target.value as Mode)}>
            {Object.entries(modeName).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select></label>
          {mode === "price" ? <>
            <label>진입가 ($)<input type="number" required min="0.000001" step="any" value={entry} onChange={e => setEntry(e.target.value)} disabled={busy} /></label>
            <label>손절가 ($)<input type="number" min="0.000001" step="any" value={stop} onChange={e => setStop(e.target.value)} disabled={busy} /></label>
            <label>목표가 ($)<input type="number" min="0.000001" step="any" value={target} onChange={e => setTarget(e.target.value)} disabled={busy} /></label>
            <button type="button" className="btn" disabled={busy || !data?.plan} onClick={() => {
              const plan = data?.plan;
              if (plan) { setEntry(String(plan.price)); setStop(plan.stop == null ? "" : String(plan.stop)); setTarget(plan.target == null ? "" : String(plan.target)); }
            }}>등록 가격 불러오기</button>
          </> : <>
            <label>지표 기간 (봉)<input type="number" required min={2} max={75} value={period} onChange={e => setPeriod(e.target.value)} disabled={busy} /></label>
            {mode === "rsi" && <>
              <label>RSI 진입 이하<input type="number" required min={0} max={100} value={rsiBuy} onChange={e => setRsiBuy(e.target.value)} disabled={busy} /></label>
              <label>RSI 청산 이상<input type="number" required min={0} max={100} value={rsiSell} onChange={e => setRsiSell(e.target.value)} disabled={busy} /></label>
            </>}
          </>}
        </div>
        <p className="hint">{mode === "price" ? "종가가 진입가를 상향 돌파하면 매수하고, 손절가 이하 또는 목표가 이상이면 청산합니다. 등록 가격을 과거에 적용하는 가정 검증입니다." :
          mode === "sma" ? "종가가 단순이동평균을 상향 돌파하면 매수하고, 이동평균 이하에서 청산합니다." :
          "RSI가 진입 기준 이하일 때 매수하고 청산 기준 이상일 때 매도합니다."}</p>
        <div className="rs-fields">
          <label>원금 ($)<input type="number" required min={1} max={1e10} step="0.01" value={capital} onChange={e => setCapital(e.target.value)} disabled={busy} /></label>
          <label>편도 수수료 (bp)<input type="number" required min={0} max={500} step="any" value={fee} onChange={e => setFee(e.target.value)} disabled={busy} /></label>
          <label>편도 슬리피지 (bp)<input type="number" required min={0} max={500} step="any" value={slip} onChange={e => setSlip(e.target.value)} disabled={busy} /></label>
          <button className="btn primary" disabled={busy || !rangeValid}>{working === "검증 중…" ? working : "백테스트 실행"}</button>
        </div>
      </form>
      {error && <p role="alert">{error}</p>}
    </section>
    {result && <section>
      <h2>{symbol} · {run.label} 검증 결과</h2>
      <p className="hint">{result.coverage.start} ~ {result.coverage.end} · 검증 거래일 {result.coverage.complete} / {result.coverage.sessions.length} · 원금 {usd(result.capital)} · {run.settings}</p>
      {result.coverage.complete ? <>
        <div className="table-wrap"><table className="table compact"><thead><tr>
          <th>순손익</th><th>수익률</th><th>최대 낙폭</th><th>비용</th><th>거래</th><th>종료 현금</th>
        </tr></thead><tbody><tr>
          <td className={dirClass(result.profit, 0)}>{usd(result.profit)}</td><td>{pct(result.ret)}</td>
          <td>{pct(result.drawdown)}</td><td>{usd(result.costs)}</td><td>{result.trades.length}</td><td>{usd(result.cash)}</td>
        </tr></tbody></table></div>
        <p className="hint">수수료와 슬리피지가 양쪽 체결에 적용된 순손익입니다. 원금 내 정수 주수 매수, 종가 기준 최대 낙폭이며 장중 마지막 봉 신규 진입은 보류합니다.</p>
      </> : <p role="status">완전한 거래일이 없어 성과를 산출할 수 없습니다. 기간을 조정하거나 최근 분봉을 보충해 주세요.</p>}
      {result.coverage.complete !== result.coverage.sessions.length && <p className="hint">결측·미완성 거래일 {result.coverage.sessions.length - result.coverage.complete}일이 검증에서 제외되었습니다. 해당 기간 전체의 성과를 추정할 수 없습니다.</p>}
      <h3>체결 복기</h3>
      <div className="rs-fields"><label>뉴욕 거래일<select value={day} onChange={e => setDay(e.target.value)}>
        <option value="">거래일 선택</option>
        {sessions.filter(s => s.available > 0).map(s => <option key={s.date} value={s.date}>{s.date} · {s.status}</option>)}
      </select></label></div>
      {day && (chart?.day === day ? chart.error ? <p role="alert">{chart.error}</p> : bars.length ? <>
        <PriceChart candles={bars} markers={markers} theme={document.documentElement.dataset.theme ?? "dark"} intraday tradeLabels height={320} />
        <p className="hint">뉴욕 시각 · 캔들 기준은 봉 종료 시각, 거래 표는 실제 가정 체결 시각입니다.</p>
        <details><summary>정규장 5분봉 가격표</summary><div className="table-wrap"><table className="table compact">
          <thead><tr><th>봉 종료</th><th>시가</th><th>고가</th><th>저가</th><th>종가</th><th>거래량</th></tr></thead>
          <tbody>{bars.map(([t, o, h, l, c, v]) => <tr key={t}><th scope="row">{timeOf(t)}</th>{[o, h, l, c].map((x, k) => <td key={k}>{usd(x)}</td>)}<td>{num(v, 0)}</td></tr>)}</tbody>
        </table></div></details>
      </> : <p role="status">해당 거래일의 5분봉이 없습니다.</p> : <p role="status">5분봉을 불러오는 중입니다.</p>)}
      {result.trades.length ? <div className="table-wrap"><table className="table compact">
        <thead><tr>{["거래일", "매수 시각", "매수가", "매도 시각", "매도가", "수량", "순손익", "비용", "수익률", "청산"].map(s => <th key={s} scope="col">{s}</th>)}</tr></thead>
        <tbody>{result.trades.map(t => <tr className={day === t.date ? "on" : ""} key={t.entry}>
          <th scope="row"><button className="btn link" aria-pressed={day === t.date} onClick={() => setDay(t.date)}>{t.date}</button></th>
          <td>{timeOf(t.entry_time)}</td><td>{usd(t.price_in)}</td><td>{timeOf(t.exit_time)}</td><td>{usd(t.price_out)}</td>
          <td>{t.qty}</td><td className={dirClass(t.profit, 0)}>{usd(t.profit)}</td><td>{usd(t.cost)}</td><td>{pct(t.ret)}</td><td>{t.reason}</td>
        </tr>)}</tbody>
      </table></div> : <p>이 검증 범위에는 체결이 없습니다.</p>}
    </section>}
  </div>;
}
