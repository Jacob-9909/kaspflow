import { useEffect, useMemo, useRef, useState } from "react";
import { api, type Coach, type Marker, type Review, type StrategyResult } from "../api";
import { dirClass, num, pct } from "../format";
import { PriceChart } from "./Charts";

interface Props {
  runId: string;
  strategy: StrategyResult;
  symbol: string;
  currency: string;
  theme: string;
}

function CoachPanel({ runId, strategy, symbol }: Props) {
  const [other, setOther] = useState(symbol === "NVDA" ? "PLTR" : "NVDA");
  const [coach, setCoach] = useState<Coach>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function test() {
    setBusy(true);
    setCoach(undefined);
    setError("");
    try {
      setCoach(await api.coach(runId, strategy.key, other.trim()));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return <div className="review-coach">
    <h3>다음 가설 검증</h3>
    <p className="hint">앞 ⅔ 구간의 청산 통계로 가설 하나를 고르고 뒤 ⅓ 구간에서 원래 규칙과 비교합니다. 로그인 후 실행할 수 있습니다.</p>
    <form onSubmit={e => { e.preventDefault(); void test(); }}>
      <label>비교 종목 <input value={other} disabled={busy} maxLength={20} required
        onChange={e => { setOther(e.target.value.toUpperCase()); setCoach(undefined); setError(""); }} /></label>
      <button className="btn primary" disabled={busy || !other.trim() || other.trim() === symbol}>
        {busy ? "다른 기간과 종목에서 검증 중…" : "AI 가설 검증"}
      </button>
    </form>
    {error && <p role="alert">{error}</p>}
    {coach && <div aria-live="polite">
      <h3>{coach.ai ? "AI 가설" : "기본 가설"} · {coach.label}</h3>
      <p>{coach.reason}</p>
      <p className="hint">{coach.through}까지 청산 {coach.count}건 사용 · 이후 구간은 현금으로 시작</p>
      <div className="table-wrap"><table className="table compact">
        <thead><tr><th>종목 · 검증 기간</th><th>규칙</th><th>누적 수익률</th><th>최대 낙폭</th><th>청산</th></tr></thead>
        <tbody>{coach.checks.flatMap(c => [c.base, c.trial].map((row, i) =>
          <tr key={c.symbol+i}><td>{c.symbol} · {c.start} ~ {c.end}</td><td>{i ? "변경" : "기존"}</td>
            <td className={dirClass(row.total_return, 0)}>{pct(row.total_return, 2)}</td>
            <td>{pct(row.max_drawdown, 2)}</td><td>{row.trades}건</td></tr>))}</tbody>
      </table></div>
      {coach.checks.length < 2 && <p role="status">{other}의 시세를 확보하지 못했거나 검증 기간이 짧습니다. 다른 종목으로 다시 시도하세요.</p>}
      <p className="hint">같은 구간에 반복해서 맞춘 결과는 새 표본에서 다시 확인하세요. 운영 전략에는 자동 반영되지 않습니다.</p>
    </div>}
  </div>;
}

export function TradeReview(props: Props) {
  const { runId, strategy, theme, currency } = props;
  const [review, setReview] = useState<Review>();
  const [error, setError] = useState("");
  const [index, setIndex] = useState(0);
  useEffect(() => {
    let active = true;
    api.review(runId, strategy.key).then(data => {
      if (active) setReview(data);
    }).catch(e => { if (active) setError(e.message); });
    return () => { active = false; };
  }, [runId, strategy.key]);
  const chartRef = useRef<HTMLDivElement>(null);
  const trades = useMemo(() => [...(review?.trades ?? [])].reverse(), [review]);
  if (!review) return <p role="status" className="hint">{error || "워크포워드 거래를 불러오는 중…"}</p>;
  const current = trades[index];
  if (!current) return <p className="hint">검증 기간에 체결된 거래가 없습니다.</p>;
  const amount = (value: number) => (value < 0 ? "−" : value > 0 ? "+" : "") + num(Math.abs(value));
  const start = Date.parse(current.entry) / 1000;
  const end = Date.parse(current.exit) / 1000;
  const from = review.candles.findIndex(c => c[0] === start);
  const to = review.candles.findIndex(c => c[0] === end);
  const candles = review.candles.slice(Math.max(0, from-18), to+23);
  const markers: Marker[] = [{ time: start, side: "buy", price: current.entry_px }];
  if (!current.open) markers.push({ time: end, side: "sell", price: current.exit_px, ret: current.ret });
  const closed = trades.filter(t => !t.open);
  const realized = closed.reduce((sum, t) => sum + t.profit, 0);
  const open = trades.find(t => t.open)?.profit ?? 0;
  const peak = Math.max(1, ...trades.map(t => Math.abs(t.profit)));
  const regimes = [...new Set(closed.map(t => t.regime))];
  const params = strategy.wf?.folds.find(f => f.oos_start <= current.entry && f.oos_end >= current.entry)?.params;
  return <section className="trade-review" aria-label="워크포워드 거래 복기">
    <h3>{strategy.label} · 거래 복기</h3>
    <p className="hint">워크포워드 원금 {num(review.capital, 0)} {currency} · 편도 비용 {pct(review.fee, 2, false)} · 조정주가 기준</p>
    <div className="review-totals">
      {[["총손익", review.profit], ["실현", realized], ["평가", open], ["현금 이자", review.interest]].map(([label, value]) =>
        <div key={label}>{label}<strong className={dirClass(Number(value), 0)}>{amount(Number(value))}</strong></div>)}
    </div>
    <div className="review-grid" ref={chartRef}>
      <div>
        <div className="review-controls">
          <label>거래 <select value={index} onChange={e => setIndex(Number(e.target.value))}>
            {trades.map((t,i) => <option key={t.entry} value={i}>{t.entry} · {amount(t.profit)} {t.open ? "평가" : "실현"}</option>)}
          </select></label>
          <button className="btn" disabled={index === trades.length-1} onClick={()=>setIndex(index+1)}>이전 거래</button>
          <button className="btn" disabled={!index} onClick={()=>setIndex(index-1)}>다음 거래</button>
        </div>
        <PriceChart candles={candles} markers={markers} theme={theme} height={310} tradeLabels />
        <p className="hint">▲ 매수　{current.open ? "마지막 종가 평가" : "▼ 매도"}　·　{strategy.rule} {Object.entries(params ?? {}).map(([key,value])=>key+"="+value).join(", ")}</p>
      </div>
      <div aria-live="polite">
        <strong className={dirClass(current.profit, 0)}>{current.open ? "평가" : "실현"} {amount(current.profit)} {currency} ({pct(current.ret, 2)})</strong>
        <dl className="kv">
          <div><dt>{current.entry} 매수</dt><dd>{num(current.entry_px)}</dd></div>
          <div><dt>{current.exit} {current.open ? "평가" : "매도"}</dt><dd>{num(current.exit_px)}</dd></div>
          <div><dt>보유 기간</dt><dd>{current.days}거래일</dd></div>
          <div><dt>진입 전 SPY</dt><dd>{current.regime}</dd></div>
          <div><dt>장중 최고 수익률</dt><dd>{pct(current.peak, 2)}</dd></div>
          <div><dt>고점에서 반납</dt><dd>{num(current.giveback*100)}%p</dd></div>
          {strategy.family !== "day" && <div><dt>하루 늦게 진입 시 손익 차이</dt><dd className={dirClass(current.delay,0)}>{current.delay === null ? "-" : amount(current.delay)+" "+currency}</dd></div>}
          {!current.open && current.after.map((v,i)=><div key={i}><dt>매도 {[5,10,20][i]}거래일 후</dt><dd className={dirClass(v,0)}>{pct(v,2)}</dd></div>)}
        </dl>
        <p className="hint">고점과 매도 이후 등락은 비용 전 가격 기준입니다. 진입 연기는 청산일을 고정해 비교합니다. 비교할 봉이 부족하면 ‘-’로 표시합니다.</p>
      </div>
    </div>
    <h3>거래별 손익</h3>
    <div className="review-list">
      {trades.map((t,i)=><button key={t.entry} aria-pressed={index===i} onClick={()=>{ setIndex(i); chartRef.current?.scrollIntoView({block:"nearest"}); }}>
        <span>{t.entry} ~ {t.open ? "보유 중" : t.exit}</span>
        <span className="review-bar"><i className={dirClass(t.profit,0)} style={{width: Math.abs(t.profit)/peak*100+"%"}} /></span>
        <b className={dirClass(t.profit,0)}>{amount(t.profit)}</b><span>{pct(t.ret,2)}</span>
      </button>)}
    </div>
    {closed.length>0 && <div className="review-regime">
      <h3>진입 전 시장별 손실</h3>
      {regimes.map(regime=>{
        const group = closed.filter(t=>t.regime===regime);
        const losses = group.filter(t=>t.profit<0);
        return <p key={regime}>SPY {regime} · 청산 {group.length}건 중 손실 {losses.length}건 · 손실 합계 {amount(losses.reduce((sum,t)=>sum+t.profit,0))} {currency}</p>;
      })}
    </div>}
    <CoachPanel {...props} />
  </section>;
}
