import { useEffect, useMemo, useRef, useState, type FormEvent, type ReactNode } from "react";
import { getJSON, type Point } from "../api";
import { dirClass, pct } from "../format";
import { EquityChart } from "./Charts";
import "./ledger.css";

const kinds = {
  initial: "초기 잔고", deposit: "입금", withdraw: "출금", buy: "매수", sell: "매도",
  skip: "미체결", thesis: "투자 가설", review: "복기",
};
type Kind = keyof typeof kinds;
type Props = { symbol: string; onPick: (s: string) => void; paper: boolean };
type Strategy = { id: string; label: string; kind?: string };
type Row = {
  id: number; pnl?: number; event: {
    at: string; kind: Kind; symbol?: string; version: string; note: string; price: string;
    qty: string; core: string; fee: string; signal: string; source: string; replaces?: number;
    growth: string; value: string; invalidate: string; reference: string;
    plan?: { price: number; version: string; stop?: number; target?: number };
  };
};
type Book = {
  comparisons: { symbol: string; version: string; start: string; end: string; actual?: number; reason?: string; paper: number; hold: number }[];
  cash: number; realized: number; entries: Row[]; strategies: Strategy[];
  positions: {
    symbol: string; core: number; active: number; avg: number; strategies: Record<string, number>;
    unrealized?: number; close?: number; day?: string;
  }[];
};
type Paper = {
  strategies: Strategy[]; accounts: {
    id: number; symbol: string; version: string;
    capital: number; started: string; day?: string; warning?: string; trades: number;
    state?: { qty: number; equity: string; benchmark: string; cash: string; target?: number };
  }[];
  fills: {
    id: number; day: string; action: "buy" | "sell" | "skip"; count: number; fee: string;
    signal_day: string; open: string; fill: string;
  }[];
};

type Baseline = {
  start?: string; end?: string; ret?: number | null; cagr?: number | null; drawdown?: number | null;
  sharpe?: number | null; win_rate?: number | null; oos?: number | null; trades?: number | null;
};
type AutoAccount = {
  id: number; name: string; strategy_id: string; strategy_label: string; symbols: string[];
  capital: number; cap_pct: number; fee_bps: number; slip_bps: number;
  stop_loss_pct: number | null; take_profit_pct: number | null; trailing_stop_pct: number | null;
  max_drawdown_pct: number | null; status: "active" | "paused" | "halted" | "archived";
  halt_reason: string | null; warning: string | null; baseline: Baseline | null;
  started: string; last_day: string | null; days_elapsed: number;
  equity: number; cash: number; live_ret: number | null; live_cagr: number | null;
  live_mdd: number | null; benchmark_ret: number | null; vs_bh: number | null;
  spy_ret: number | null; vs_spy: number | null;
  trades: number; closed_sells: number; live_win_rate: number | null;
  open_positions: number; pending_count: number;
};
type AutoDetail = {
  account: AutoAccount;
  marks: { day: string; equity: number; cash: number; benchmark_equity: number | null; spy_return: number | null; drawdown: number }[];
  positions: {
    symbol: string; qty: number; avg_cost: number; entry_px: number; entry_day: string;
    close: number; high: number; market_value: number; unrealized: number; unrealized_pct: number | null;
    stop_px: number | null; target_px: number | null; trailing_px: number | null;
  }[];
  pending_orders: { symbol: string; side: "buy" | "sell"; signal_day: string; reason: string }[];
  orders: {
    id: number; signal_day: string; fill_day: string; symbol: string;
    side: "buy" | "sell" | "dividend" | "split"; status: "filled" | "skipped";
    qty: number; open_px: number | null; fill_px: number | null; fee: number; pnl: number | null; reason: string;
  }[];
};

const usd = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });
const money = (n?: number | string | null) => n == null ? "—" : usd.format(Number(n));
const fmtPct = (n?: number | null) => n == null ? "—" : pct(n, 2);
const STATUS_LABEL: Record<AutoAccount["status"], string> = {
  active: "운용 중", paused: "일시정지", halted: "낙폭 정지", archived: "보관",
};
const SIDE_LABEL: Record<AutoDetail["orders"][number]["side"], string> = {
  buy: "매수", sell: "매도", dividend: "배당", split: "분할",
};
function nowNY() {
  return new Date().toLocaleString("sv-SE", { timeZone: "America/New_York" }).replace(" ", "T");
}
function Grid({ title, labels, children }: { title: string; labels: string[]; children: ReactNode }) {
  return <div className="table-wrap"><table className="table compact">
    <caption>{title}</caption><thead><tr>{labels.map(label => <th scope="col" key={label}>{label}</th>)}</tr></thead>
    <tbody>{children}</tbody></table></div>;
}

function AutoPaperView({ symbol, onPick }: { symbol: string; onPick: (s: string) => void }) {
  const [accounts, setAccounts] = useState<AutoAccount[]>();
  const [strategies, setStrategies] = useState<Strategy[]>([]);
  const [legacy, setLegacy] = useState<Paper>();
  const [selectedId, setSelectedId] = useState<number>();
  const [detail, setDetail] = useState<AutoDetail>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [revision, setRevision] = useState(0);
  const theme = document.documentElement.dataset.theme ?? "dark";

  useEffect(() => {
    let active = true;
    const load = () => Promise.all([
      getJSON<{ accounts: AutoAccount[] }>("/desk/auto/accounts"),
      getJSON<Strategy[]>("/desk/strategies"),
      getJSON<Paper>("/desk/accounts"),
    ]).then(([autoRes, strats, oldPaper]) => {
      if (!active) return;
      setAccounts(autoRes.accounts);
      setStrategies(strats.filter(s => s.kind !== "breakout"));
      setLegacy(oldPaper);
      setSelectedId(prev => prev && autoRes.accounts.some(a => a.id === prev) ? prev : autoRes.accounts[0]?.id);
    }).catch(err => { if (active) setError(err.message); });
    void load();
    const timer = window.setInterval(load, 60000);
    return () => { active = false; window.clearInterval(timer); };
  }, [revision]);

  useEffect(() => {
    if (!selectedId) { setDetail(undefined); return; }
    let active = true;
    getJSON<AutoDetail>(`/desk/auto/accounts/${selectedId}`)
      .then(d => { if (active) setDetail(d); })
      .catch(err => { if (active) setError(err.message); });
    return () => { active = false; };
  }, [selectedId, revision]);

  async function mutate(fn: () => Promise<void>) {
    setBusy(true);
    setError("");
    try { await fn(); setRevision(r => r + 1); }
    catch (err) { setError((err as Error).message); }
    finally { setBusy(false); }
  }

  const lines = useMemo<{ a: Point[]; b: Point[] } | null>(() => {
    if (!detail || detail.marks.length < 2) return null;
    const cap = detail.account.capital;
    const a: Point[] = detail.marks.map(m => [Date.parse(m.day) / 1000, m.equity / cap]);
    const b: Point[] = detail.marks.map(m => [Date.parse(m.day) / 1000, (m.benchmark_equity ?? cap) / cap]);
    return { a, b };
  }, [detail]);

  const alert = error && <div className="banner error" role="alert">{error}
    <button className="btn" onClick={() => { setError(""); setRevision(r => r + 1); }}>다시 조회</button></div>;

  if (!accounts) return alert || <p role="status">가상 자동매매 계좌를 불러오고 있습니다.</p>;

  return <section className="ledger">
    <div className="ledger-head">
      <h2>직접 만든 가상 계좌</h2>
    </div>
    <p>전략 연구실에서 직접 고른 전략을 실제 장 마감 후 일봉으로 자동 실행합니다. 시그널은 조정가, 체결·배당·분할 정산은 무조정가로 처리하며 매도 후 우선순위대로 매수합니다.</p>
    {alert}

    <details>
      <summary>새 계좌 직접 등록</summary>
      <form className="ledger-form" onSubmit={(ev: FormEvent<HTMLFormElement>) => {
        ev.preventDefault();
        const f = new FormData(ev.currentTarget);
        const syms = String(f.get("symbols") ?? "").trim().toUpperCase().split(/[,\s]+/).filter(Boolean);
        const opt = (k: string) => { const s = String(f.get(k) ?? "").trim(); return s ? Number(s) : null; };
        void mutate(async () => {
          const created = await getJSON<AutoDetail>("/desk/auto/accounts", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              name: String(f.get("name") ?? "").trim(),
              strategy_id: String(f.get("strategy_id")),
              symbols: syms,
              capital: Number(f.get("capital")),
              cap_pct: Number(f.get("cap_pct")),
              fee_bps: 5, slip_bps: 5,
              stop_loss_pct: opt("stop_loss_pct"),
              take_profit_pct: opt("take_profit_pct"),
              trailing_stop_pct: opt("trailing_stop_pct"),
              max_drawdown_pct: opt("max_drawdown_pct"),
            }),
          });
          setSelectedId(created.account.id);
          setDetail(created);
        });
      }}>
        <label>계좌 이름<input name="name" required maxLength={80} placeholder="예: 듀얼모멘텀 빅테크" /></label>
        <label>일봉 전략<select name="strategy_id">{strategies.map(s =>
          <option value={s.id} key={s.id}>{s.label}</option>)}</select></label>
        <label>종목 (쉼표 구분)<input name="symbols" required defaultValue={symbol} placeholder="NVDA, MSFT" /></label>
        <label>원금 (USD)<input name="capital" required type="number" step="0.01" min="1" defaultValue="10000" /></label>
        <label>종목당 한도 (%)<input name="cap_pct" required type="number" step="0.01" min="0.01" max="100" defaultValue="100" /></label>
        <label>손절 (%)<input name="stop_loss_pct" type="number" step="any" min="0.1" max="99.9" placeholder="없음" /></label>
        <label>익절 (%)<input name="take_profit_pct" type="number" step="any" min="0.1" max="1000" placeholder="없음" /></label>
        <label>트레일링 (%)<input name="trailing_stop_pct" type="number" step="any" min="0.1" max="99.9" placeholder="없음" /></label>
        <label>킬스위치 MDD (%)<input name="max_drawdown_pct" type="number" step="any" min="1" max="99" defaultValue="15" placeholder="없음" /></label>
        <button className="btn primary" disabled={busy}>가상 계좌 등록</button>
      </form>
    </details>

    {accounts.length ? <div className="table-wrap"><table className="table compact">
      <caption>운용 계좌 목록 (행 클릭으로 상세 검증 보기)</caption>
      <thead><tr>{["계좌명", "전략", "종목", "상태", "시작 / 정산일", "원금", "총자산", "현실 수익률", "단순보유 대비", "SPY 대비", "백테스트 CAGR", "현재 MDD", "체결", "예정"].map(l => <th scope="col" key={l}>{l}</th>)}</tr></thead>
      <tbody>{accounts.map(a => <tr key={a.id} className={a.id === selectedId ? "clickable on" : "clickable"} onClick={() => setSelectedId(a.id)}>
        <th scope="row">{a.name}</th>
        <td>{a.strategy_label}</td>
        <td className="ledger-syms">{a.symbols.join(", ")}</td>
        <td><span className={`badge-status ${a.status}`}>{STATUS_LABEL[a.status]}</span></td>
        <td>{a.started} / {a.last_day ?? "대기"}</td>
        <td>{money(a.capital)}</td>
        <td>{money(a.equity)}</td>
        <td className={dirClass(a.live_ret ?? 0, 0)}>{fmtPct(a.live_ret)}</td>
        <td className={dirClass(a.vs_bh ?? 0, 0)}>{fmtPct(a.vs_bh)}</td>
        <td className={dirClass(a.vs_spy ?? 0, 0)}>{fmtPct(a.vs_spy)}</td>
        <td>{a.baseline?.cagr != null ? fmtPct(a.baseline.cagr) : "—"}</td>
        <td className={dirClass(a.live_mdd ?? 0, 0)}>{fmtPct(a.live_mdd)}</td>
        <td>{a.trades}</td>
        <td>{a.pending_count}</td>
      </tr>)}</tbody>
    </table></div> : <p>등록된 가상 계좌가 없습니다. 전략 연구실 탭의 <b>전체 전략 발굴 (비교)</b>에서 전략을 골라 등록하거나 위 폼으로 직접 등록하세요.</p>}

    {detail && <div className="auto-detail">
      <div className="ledger-head">
        <h3>{detail.account.name} · {detail.account.strategy_label}</h3>
        <span className={`badge-status ${detail.account.status}`}>{STATUS_LABEL[detail.account.status]}</span>
        <div className="ledger-actions">
          {detail.account.status === "active" && <>
            <button className="btn primary" disabled={busy} onClick={() => void mutate(async () => {
              const updated = await getJSON<AutoDetail>(`/desk/auto/accounts/${detail.account.id}/settle`, { method: "POST" });
              setDetail(updated);
            })}>지금 정산</button>
            <button className="btn" disabled={busy} onClick={() => void mutate(async () => {
              const updated = await getJSON<AutoDetail>(`/desk/auto/accounts/${detail.account.id}/status`, {
                method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ status: "paused" }),
              });
              setDetail(updated);
            })}>일시정지</button>
          </>}
          {detail.account.status !== "active" && <button className="btn primary" disabled={busy} onClick={() => void mutate(async () => {
            const updated = await getJSON<AutoDetail>(`/desk/auto/accounts/${detail.account.id}/status`, {
              method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ status: "active" }),
            });
            setDetail(updated);
          })}>운용 재개</button>}
          <button className="btn" disabled={busy} onClick={() => {
            if (!window.confirm(`"${detail.account.name}" 계좌와 기록을 삭제할까요?`)) return;
            void mutate(async () => {
              await getJSON(`/desk/auto/accounts/${detail.account.id}`, { method: "DELETE" });
              setSelectedId(undefined);
              setDetail(undefined);
            });
          }}>계좌 삭제</button>
        </div>
      </div>

      {detail.account.halt_reason && <div className="banner error" role="alert">킬스위치 발동: {detail.account.halt_reason}</div>}
      {detail.account.warning && <div className="banner" role="status">{detail.account.warning}</div>}

      <div className="compare-grid">
        <div className="compare-card">
          <h4>백테스트 기대치</h4>
          {detail.account.baseline ? <dl>
            <div><dt>검증 구간</dt><dd>{detail.account.baseline.start ?? "—"} ~ {detail.account.baseline.end ?? "—"}</dd></div>
            <div><dt>총수익률</dt><dd>{fmtPct(detail.account.baseline.ret)}</dd></div>
            <div><dt>연환산 (CAGR)</dt><dd>{fmtPct(detail.account.baseline.cagr)}</dd></div>
            <div><dt>최대 낙폭 (MDD)</dt><dd>{fmtPct(detail.account.baseline.drawdown)}</dd></div>
            <div><dt>샤프 / 승률</dt><dd>{detail.account.baseline.sharpe?.toFixed(2) ?? "—"} / {detail.account.baseline.win_rate != null ? pct(detail.account.baseline.win_rate, 1, false) : "—"}</dd></div>
          </dl> : <p className="hint">직접 등록한 계좌라 백테스트 기준선이 없습니다.</p>}
        </div>
        <div className="compare-card">
          <h4>현실 검증 성과 ({detail.account.days_elapsed}거래일)</h4>
          <dl>
            <div><dt>총자산 / 현금</dt><dd>{money(detail.account.equity)} / {money(detail.account.cash)}</dd></div>
            <div><dt>현실 수익률</dt><dd className={dirClass(detail.account.live_ret ?? 0, 0)}>{fmtPct(detail.account.live_ret)}</dd></div>
            <div><dt>연환산 (20일+)</dt><dd>{fmtPct(detail.account.live_cagr)}</dd></div>
            <div><dt>최대 낙폭 (MDD)</dt><dd className={dirClass(detail.account.live_mdd ?? 0, 0)}>{fmtPct(detail.account.live_mdd)}</dd></div>
            <div><dt>단순보유 / SPY 대비</dt><dd>{fmtPct(detail.account.vs_bh)} / {fmtPct(detail.account.vs_spy)}</dd></div>
            <div><dt>청산 승률</dt><dd>{detail.account.live_win_rate != null ? `${pct(detail.account.live_win_rate, 1, false)} (${detail.account.closed_sells}건)` : "청산 대기"}</dd></div>
          </dl>
        </div>
      </div>

      {lines ? <EquityChart a={lines.a} b={lines.b} aLabel={detail.account.name} bLabel="동일비중 단순보유" theme={theme} />
        : <p className="hint">일별 정산이 2거래일 이상 쌓이면 자산곡선 차트가 표시됩니다.</p>}

      {detail.pending_orders.length > 0 && <Grid title="다음 정규장 시가 예정 주문" labels={["종목", "구분", "신호일", "사유"]}>
        {detail.pending_orders.map((o, i) => <tr key={i}>
          <th scope="row"><button className="btn ghost" onClick={() => onPick(o.symbol)}>{o.symbol}</button></th>
          <td className={o.side === "buy" ? "up" : "down"}>{o.side === "buy" ? "매수" : "매도"}</td>
          <td>{o.signal_day}</td><td>{o.reason}</td>
        </tr>)}
      </Grid>}

      {detail.positions.length > 0 && <Grid title="현재 보유 포지션 (USD)" labels={["종목", "수량", "평단가", "최근 종가", "평가액", "평가손익", "진입 후 고점", "손절 / 익절 / 트레일링"]}>
        {detail.positions.map(p => <tr key={p.symbol}>
          <th scope="row"><button className="btn ghost" onClick={() => onPick(p.symbol)}>{p.symbol}</button></th>
          <td>{p.qty}주</td><td>{money(p.avg_cost)}</td><td>{money(p.close)}</td><td>{money(p.market_value)}</td>
          <td className={dirClass(p.unrealized, 0)}>{money(p.unrealized)} ({fmtPct(p.unrealized_pct)})</td>
          <td>{money(p.high)}</td>
          <td>{money(p.stop_px)} / {money(p.target_px)} / {money(p.trailing_px)}</td>
        </tr>)}
      </Grid>}

      {detail.orders.length > 0 && <Grid title="체결 · 배당 · 분할 이력" labels={["신호일", "체결일", "종목", "구분", "상태", "수량", "시가", "체결가", "수수료", "실현손익/배당", "사유"]}>
        {detail.orders.map(o => <tr key={o.id}>
          <td>{o.signal_day}</td><td>{o.fill_day}</td>
          <th scope="row"><button className="btn ghost" onClick={() => onPick(o.symbol)}>{o.symbol}</button></th>
          <td>{SIDE_LABEL[o.side]}</td><td>{o.status === "filled" ? "체결" : "보류"}</td>
          <td>{o.qty}</td><td>{money(o.open_px)}</td><td>{money(o.fill_px)}</td><td>{money(o.fee)}</td>
          <td className={dirClass(o.pnl ?? 0, 0)}>{money(o.pnl)}</td><td>{o.reason}</td>
        </tr>)}
      </Grid>}
    </div>}

    {legacy && legacy.accounts.length > 0 && <details className="legacy-paper-box">
      <summary>기존 단일 종목 모의 계좌 ({legacy.accounts.length}개)</summary>
      <p>종목과 전략마다 독립된 원금으로 운용하던 이전 모의 계좌입니다. 배당·분할은 이제 현금·수량으로 자동 반영됩니다.</p>
      <Grid title="계좌별 성과 (USD)" labels={["종목", "전략", "등록일", "정산일", "원금", "현금", "수량", "체결", "총자산", "단순 보유", "다음 시가 목표"]}>
        {legacy.accounts.map(a => <tr key={a.id}>
          <th scope="row"><button className="btn ghost" onClick={() => onPick(a.symbol)}>{a.symbol}</button></th>
          <td>{legacy.strategies.find(s => s.id === a.version)?.label ?? a.version}</td><td>{a.started}</td>
          <td>{a.day ?? "대기 중"}{a.warning && <div>{a.warning}</div>}</td><td>{money(a.capital)}</td>
          <td>{money(a.state?.cash ?? a.capital)}</td><td>{a.state?.qty ?? 0}</td><td>{a.trades}</td>
          <td>{money(a.state?.equity ?? a.capital)}</td><td>{money(a.state?.benchmark)}</td>
          <td>{a.state?.target == null ? "판정 대기" : a.state.target ? "보유" : "현금"}</td></tr>)}
      </Grid>
    </details>}
  </section>;
}

function Editor({ symbol, strategies, save, busy, edit, cancel }: {
  symbol: string; strategies: Strategy[]; save: (data: object) => void; busy: boolean; edit?: Row; cancel: () => void;
}) {
  const e = edit?.event;
  const [kind, choose] = useState<Kind>(e?.kind ?? "initial");
  const [source, setSource] = useState(e?.source ?? "manual");
  const [total, setTotal] = useState(e?.qty ?? "");
  const [core, setCore] = useState(e?.core ?? "0");
  const [key] = useState(() => crypto.randomUUID());
  const cash = kind === "deposit" || kind === "withdraw";
  const fill = kind === "buy" || kind === "sell";
  const initial = kind === "initial";
  const split = Number(total) - Number(core);
  const submit = (ev: FormEvent<HTMLFormElement>) => {
    ev.preventDefault();
    save({ ...Object.fromEntries(new FormData(ev.currentTarget)), key, symbol: cash ? null : e?.symbol ?? symbol, replaces: edit?.id });
  };
  const positive = { required: true, type: "number", step: "0.00000001", min: "0.00000001" };
  return <form className="ledger-form" onSubmit={submit}>
    <h3>{edit ? "기록 정정 · #" + edit.id : "새 기록"} {!cash && (e?.symbol ?? symbol)}</h3>
    <label>유형<select name="kind" value={kind} onChange={ev => choose(ev.target.value as Kind)}>
      {Object.entries(kinds).map(([id, label]) => <option key={id} value={id}>{label}</option>)}</select></label>
    <label>뉴욕 시각<input required type="datetime-local" step="1" name="at" defaultValue={e?.at ?? nowNY()} /></label>
    {(initial || fill) && <label>{initial ? "전체 수량" : "체결 수량"}<input {...positive} name="qty" value={total}
      onChange={ev => setTotal(ev.target.value)} /></label>}
    {initial && <label>장기 수량<input {...positive} min="0" max={total} name="core" value={core}
      onChange={ev => setCore(ev.target.value)} /></label>}
    {(initial || fill || cash) && <label>{initial ? "평균 원가" : fill ? "체결 단가" : "금액"} (USD)
      <input {...positive} name="price" defaultValue={e?.price} /></label>}
    {fill && <label>비용 (USD)<input {...positive} min="0" name="fee" defaultValue={e?.fee ?? "0"} /></label>}
    {!cash && kind !== "thesis" && (!initial || split > 0) &&
      <label>{initial ? "전략 수량 " + Number(split.toFixed(8)) + "주" : "보유 구분"}
        <select name="version" required={initial} defaultValue={e?.version}>
          <option value="">{initial ? "전략 선택" : "장기 보유"}</option>
          {strategies.map(s => <option key={s.id} value={s.id}>{s.label}</option>)}</select></label>}
    {(fill || kind === "skip") && <>
      <label>판단 근거<select name="source" value={source} onChange={ev => setSource(ev.target.value)}>
        <option value="manual">직접 판단</option><option value="signal">전략 신호</option></select></label>
      {source === "signal" && <label>원 신호 ID<input name="signal" required maxLength={160} defaultValue={e?.signal} /></label>}
    </>}
    {kind === "thesis" && <>
      <label>성장 근거<input name="growth" maxLength={1000} defaultValue={e?.growth} /></label>
      <label>예상 가치 범위<input name="value" maxLength={500} defaultValue={e?.value} /></label>
      <label>철회 조건<input name="invalidate" maxLength={1000} defaultValue={e?.invalidate} /></label>
      <label>출처<input name="reference" maxLength={1000} defaultValue={e?.reference} /></label>
    </>}
    <label className="ledger-note">{kind === "thesis" ? "경쟁력과 보유 이유" : kind === "skip" ? "건너뛴 이유" : "메모"}
      <textarea name="note" rows={2} required={!fill && !cash && !initial} maxLength={3000} defaultValue={e?.note} /></label>
    <button className="btn primary" disabled={busy}>{edit ? "정정 저장" : "기록 저장"}</button>
    {edit && <button type="button" className="btn" onClick={cancel}>정정 취소</button>}
    {initial && <small>기존 보유분은 현금에서 차감하지 않습니다. 초기 잔고 이전 손익은 집계하지 않습니다.</small>}
  </form>;
}

export default function Ledger(props: Props) {
  if (props.paper) return <AutoPaperView symbol={props.symbol} onPick={props.onPick} />;
  return <JournalView symbol={props.symbol} onPick={props.onPick} />;
}

function JournalView({ symbol, onPick }: { symbol: string; onPick: (s: string) => void }) {
  const [data, setData] = useState<Book>();
  const [edit, setEdit] = useState<Row>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [revision, refresh] = useState(0);
  const editor = useRef<HTMLDivElement>(null);
  useEffect(() => {
    let active = true;
    getJSON<Book>("/desk/ledger").then(d => { if (active) setData(d); })
      .catch(err => { if (active) setError(err.message); });
    return () => { active = false; };
  }, [revision]);

  async function save(body: object) {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      await getJSON("/desk/ledger", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      setEdit(undefined);
      refresh(r => r + 1);
    } catch (err) { setError((err as Error).message); }
    finally { setBusy(false); }
  }

  const pick = (s: string) => <button className="btn ghost" onClick={() => onPick(s)}>{s}</button>;
  const label = (id: string) => data?.strategies.find(s => s.id === id)?.label ?? (id || "장기 보유");
  const alert = error && <div className="banner error" role="alert">{error}
    <button className="btn" onClick={() => { setError(""); refresh(r => r + 1); }}>다시 조회</button></div>;
  if (!data) return alert || <p role="status">원장을 불러오고 있습니다.</p>;
  return <section className="ledger">
    <div className="ledger-head"><h2>실전 보유</h2><span>현금 <b>{money(data.cash)}</b></span>
      <span>실현손익 <b>{money(data.realized)}</b></span></div>
    {data.positions.length ? <Grid title="확정 종가 기준 (USD)" labels={["종목", "장기", "전략별 보유", "평균 원가", "종가", "평가손익", "기준일"]}>
      {data.positions.map(p => <tr key={p.symbol}><th scope="row">{pick(p.symbol)}</th><td>{p.core}주</td>
        <td>{Object.entries(p.strategies).map(([id, n]) => <div key={id}>{label(id)} {n}주</div>)}{!p.active && "—"}</td>
        <td>{money(p.avg)}</td><td>{money(p.close)}</td><td>{money(p.unrealized)}</td><td>{p.day ?? "시세 대기"}</td></tr>)}
    </Grid> : <p>보유 중인 주식은 초기 잔고로 입력하세요. 신규 매수는 입금을 먼저 기록해 주세요.</p>}
    <div ref={editor}>
      <Editor key={[edit?.id, symbol, revision].join("-")} symbol={symbol} strategies={data.strategies}
        edit={edit} cancel={() => setEdit(undefined)} save={save} busy={busy} />
      {alert}
    </div>
    {!!data.comparisons.length && <Grid title="모의 등록 이후 같은 전략의 손익 비교 (USD)" labels={["종목", "전략", "기간", "실전", "모의", "단순 보유"]}>
      {data.comparisons.map(c => <tr key={c.symbol + c.version}><th scope="row">{pick(c.symbol)}</th>
        <td>{label(c.version)}</td><td>{c.start} ~ {c.end}</td><td>{c.reason ?? money(c.actual)}</td>
        <td>{money(c.paper)}</td><td>{money(c.hold)}</td></tr>)}
    </Grid>}
    <h3>매매일지 · 뉴욕 시각</h3>
    {data.entries.length ? <ol className="ledger-log">{data.entries.map(({ id, event: e, pnl }) =>
      <li key={id}><time>{e.at.replace("T", " ")}</time>
        <div><b>{e.symbol} {kinds[e.kind]}</b> {e.replaces && <small>#{e.replaces} 정정</small>}
          {+e.qty > 0 && <> · {e.qty}주 {e.kind === "initial" ? "(장기 " + e.core + "주)" : ""}</>}
          {+e.price > 0 && <> · {money(e.price)}</>}
          {+e.fee > 0 && <> · 비용 {money(e.fee)}</>}
          {pnl != null && <> · 실현 {money(pnl)}</>}
          {e.version && <> · {label(e.version)}</>}
          {["buy", "sell", "skip"].includes(e.kind) && <> · {e.source === "signal" ? "신호 " + e.signal : "직접 판단"}</>}
          {e.plan && <div>당시 계획 {label(e.plan.version)} {money(e.plan.price)}{e.plan.stop && " / 손절 " + money(e.plan.stop)}{e.plan.target && " / 목표 " + money(e.plan.target)}</div>}
          {e.note && <p>{e.note}</p>}
          {e.growth && <div>성장 근거 {e.growth}</div>}{e.value && <div>예상 가치 {e.value}</div>}
          {e.invalidate && <div>철회 조건 {e.invalidate}</div>}{e.reference && <div>출처 {e.reference}</div>}
        </div>
        <button className="btn" disabled={busy} onClick={() => {
          setEdit({ id, event: e }); editor.current?.scrollIntoView({ block: "center" });
        }}>정정</button>
      </li>)}</ol> : <p>저장한 체결과 투자 가설, 복기가 여기에 표시됩니다.</p>}
  </section>;
}
