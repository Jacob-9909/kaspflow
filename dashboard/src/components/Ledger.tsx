import { useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { getJSON } from "../api";
import "./ledger.css";

const kinds = { initial: "초기 잔고", deposit: "입금", withdraw: "출금", buy: "매수", sell: "매도",
  skip: "미체결", thesis: "투자 가설", review: "복기" };
type Kind = keyof typeof kinds;
type Props = { symbol: string; onPick: (s: string) => void; paper: boolean };
type Strategy = { id: string; label: string };
type Row = { id: number; pnl?: number; event: {
  at: string; kind: Kind; symbol?: string; version: string; note: string; price: string;
  qty: string; core: string; fee: string; signal: string; source: string; replaces?: number;
  growth: string; value: string; invalidate: string; reference: string;
  plan?: { price: number; version: string; stop?:number; target?:number };
} };
type Book = { comparisons: {symbol: string; version: string; start: string; end: string; actual?: number; reason?: string; paper: number; hold: number}[];
  cash: number; realized: number; entries: Row[]; strategies: Strategy[];
  positions: {symbol: string; core: number; active: number; avg: number; strategies: Record<string, number>;
    unrealized?: number; close?: number; day?: string}[] };
type Paper = { strategies: Strategy[]; accounts: {id: number; symbol: string; version: string;
  capital: number; started: string; day?: string; warning?: string; trades: number;
  state?: {qty: number; equity: string; benchmark: string; cash: string; target?: number}}[];
  fills: {id: number; day: string; action: "buy"|"sell"|"skip"; count: number; fee: string;
    signal_day: string; open: string; fill: string}[] };

const usd = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });
const money = (n?: number|string) => n == null ? "—" : usd.format(Number(n));
function nowNY() {
  return new Date().toLocaleString("sv-SE", { timeZone: "America/New_York" }).replace(" ", "T");
}
function Grid({ title, labels, children }: {title: string; labels: string[]; children: ReactNode}) {
  return <div className="table-wrap"><table className="table compact">
    <caption>{title}</caption><thead><tr>{labels.map(label => <th scope="col" key={label}>{label}</th>)}</tr></thead>
    <tbody>{children}</tbody></table></div>;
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
  const positive = {required: true, type: "number", step: "0.00000001", min: "0.00000001"};
  return <form className="ledger-form" onSubmit={submit}>
    <h3>{edit ? "기록 정정 · #" + edit.id : "새 기록"} {!cash && (e?.symbol ?? symbol)}</h3>
    <label>유형<select name="kind" value={kind} onChange={ev => choose(ev.target.value as Kind)}>
      {Object.entries(kinds).map(([id, label]) => <option key={id} value={id}>{label}</option>)}</select></label>
    <label>뉴욕 시각<input required type="datetime-local" step="1" name="at" defaultValue={e?.at ?? nowNY()}/></label>
    {(initial || fill) && <label>{initial ? "전체 수량" : "체결 수량"}<input {...positive} name="qty" value={total}
      onChange={ev => setTotal(ev.target.value)}/></label>}
    {initial && <label>장기 수량<input {...positive} min="0" max={total} name="core" value={core}
      onChange={ev => setCore(ev.target.value)}/></label>}
    {(initial || fill || cash) && <label>{initial ? "평균 원가" : fill ? "체결 단가" : "금액"} (USD)
      <input {...positive} name="price" defaultValue={e?.price}/></label>}
    {fill && <label>비용 (USD)<input {...positive} min="0" name="fee" defaultValue={e?.fee ?? "0"}/></label>}
    {!cash && kind !== "thesis" && (!initial || split > 0) &&
      <label>{initial ? "전략 수량 " + Number(split.toFixed(8)) + "주" : "보유 구분"}
        <select name="version" required={initial} defaultValue={e?.version}>
          <option value="">{initial ? "전략 선택" : "장기 보유"}</option>
          {strategies.map(s => <option key={s.id} value={s.id}>{s.label}</option>)}</select></label>}
    {(fill || kind === "skip") && <>
      <label>판단 근거<select name="source" value={source} onChange={ev => setSource(ev.target.value)}>
        <option value="manual">직접 판단</option><option value="signal">전략 신호</option></select></label>
      {source === "signal" && <label>원 신호 ID<input name="signal" required maxLength={160} defaultValue={e?.signal}/></label>}
    </>}
    {kind === "thesis" && <>
      <label>성장 근거<input name="growth" maxLength={1000} defaultValue={e?.growth}/></label>
      <label>예상 가치 범위<input name="value" maxLength={500} defaultValue={e?.value}/></label>
      <label>철회 조건<input name="invalidate" maxLength={1000} defaultValue={e?.invalidate}/></label>
      <label>출처<input name="reference" maxLength={1000} defaultValue={e?.reference}/></label>
    </>}
    <label className="ledger-note">{kind === "thesis" ? "경쟁력과 보유 이유" : kind === "skip" ? "건너뛴 이유" : "메모"}
      <textarea name="note" rows={2} required={!fill && !cash && !initial} maxLength={3000} defaultValue={e?.note}/></label>
    <button className="btn primary" disabled={busy}>{edit ? "정정 저장" : "기록 저장"}</button>
    {edit && <button type="button" className="btn" onClick={cancel}>정정 취소</button>}
    {initial && <small>기존 보유분은 현금에서 차감하지 않습니다. 초기 잔고 이전 손익은 집계하지 않습니다.</small>}
  </form>;
}

export default function Ledger(props: Props) {
  return <AccountView key={String(props.paper)} {...props}/>;
}

function AccountView({symbol, onPick, paper}: Props) {
  const [data, setData] = useState<Paper|Book>();
  const [edit, setEdit] = useState<Row>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [revision, refresh] = useState(0);
  const editor = useRef<HTMLDivElement>(null);
  const path = paper ? "/desk/accounts" : "/desk/ledger";
  useEffect(() => {
    let active = true;
    const load = () => getJSON<Paper|Book>(path).then(d => { if (active) setData(d); })
      .catch(err => { if (active) setError(err.message); });
    load();
    const timer = paper ? window.setInterval(load, 60000) : undefined;
    return () => { active = false; window.clearInterval(timer); };
  }, [path, revision]);

  async function save(body: object) {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      await getJSON(path, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)});
      setEdit(undefined);
      refresh(r => r + 1);
    } catch (err) { setError((err as Error).message); }
    finally { setBusy(false); }
  }

  const pick = (s: string) => <button className="btn ghost" onClick={() => onPick(s)}>{s}</button>;
  const label = (id: string) => data?.strategies.find(s => s.id === id)?.label ?? (id || "장기 보유");
  const alert = error && <div className="banner error" role="alert">{error}
    <button className="btn" onClick={() => { setError(""); refresh(r => r+1); }}>다시 조회</button></div>;
  if (!data) return alert || <p role="status">원장을 불러오고 있습니다.</p>;
  if ("accounts" in data) {
    return <section className="ledger">
      <div className="ledger-head"><h2>전략별 모의 계좌</h2><a href="/paper/">기존 규칙·AI 계좌</a>
        <a href="/paper/backtest/">기존 백테스트</a></div>
      <p>종목과 전략마다 독립된 원금으로 운용합니다. 등록 후 첫 정규장 시가부터 정수 주로 거래하고, 장 마감 후 확정 일봉으로 정산합니다. 편도 수수료와 슬리피지는 각각 5bp입니다.</p>
      {data.strategies.length ? <form className="ledger-form" onSubmit={ev => {
        ev.preventDefault(); save({symbol, ...Object.fromEntries(new FormData(ev.currentTarget))});
      }}>
        <label>검증한 일봉 전략<select name="version">{data.strategies.map(s =>
          <option value={s.id} key={s.id}>{s.label}</option>)}</select></label>
        <label>모의 원금 (USD)<input required type="number" name="capital" step="0.01" min="0.01" defaultValue="10000"/></label>
        <button className="btn primary" disabled={busy}>{symbol} 모의투자 등록</button>
      </form> : <p>연구실에서 일봉 전략을 검증하면 등록할 수 있습니다.</p>}
      {alert}
      {data.accounts.length ? <Grid title="계좌별 성과 (USD)" labels={["종목","전략","등록일","정산일","원금","현금","수량","체결","총자산","단순 보유","다음 시가 목표"]}>
        {data.accounts.map(a => <tr key={a.id}>
          <th scope="row">{pick(a.symbol)}</th><td>{label(a.version)}</td><td>{a.started}</td>
          <td>{a.day ?? "대기 중"}{a.warning && <div>{a.warning}</div>}</td><td>{money(a.capital)}</td>
          <td>{money(a.state?.cash ?? a.capital)}</td><td>{a.state?.qty ?? 0}</td><td>{a.trades}</td>
          <td>{money(a.state?.equity ?? a.capital)}</td><td>{money(a.state?.benchmark)}</td>
          <td>{a.state?.target == null ? "판정 대기" : a.state.target ? "보유" : "현금"}</td></tr>)}
      </Grid> : <p>등록된 계좌가 없습니다.</p>}
      {!!data.fills.length && <Grid title="모의 체결 내역" labels={["종목","전략","신호일","체결일","구분","수량","시가","체결 단가","수수료"]}>
        {data.fills.map(f => {
          const a = data.accounts.find(a => a.id === f.id)!;
          return <tr key={f.id + f.day}><th scope="row">{pick(a.symbol)}</th><td>{label(a.version)}</td>
            <td>{f.signal_day}</td><td>{f.day}</td><td>{f.action === "skip" ? "현금 부족" : kinds[f.action]}</td>
            <td>{f.count}</td><td>{money(f.open)}</td><td>{money(f.fill)}</td><td>{money(f.fee)}</td></tr>;
        })}
      </Grid>}
    </section>;
  }
  return <section className="ledger">
    <div className="ledger-head"><h2>실전 보유</h2><span>현금 <b>{money(data.cash)}</b></span>
      <span>실현손익 <b>{money(data.realized)}</b></span></div>
    {data.positions.length ? <Grid title="확정 종가 기준 (USD)" labels={["종목","장기","전략별 보유","평균 원가","종가","평가손익","기준일"]}>
      {data.positions.map(p => <tr key={p.symbol}><th scope="row">{pick(p.symbol)}</th><td>{p.core}주</td>
        <td>{Object.entries(p.strategies).map(([id,n]) => <div key={id}>{label(id)} {n}주</div>)}{!p.active && "—"}</td>
        <td>{money(p.avg)}</td><td>{money(p.close)}</td><td>{money(p.unrealized)}</td><td>{p.day ?? "시세 대기"}</td></tr>)}
    </Grid> : <p>보유 중인 주식은 초기 잔고로 입력하세요. 신규 매수는 입금을 먼저 기록해 주세요.</p>}
    <div ref={editor}>
      <Editor key={[edit?.id, symbol, revision].join("-")} symbol={symbol} strategies={data.strategies}
        edit={edit} cancel={() => setEdit(undefined)} save={save} busy={busy}/>
      {alert}
    </div>
    {!!data.comparisons.length && <Grid title="모의 등록 이후 같은 전략의 손익 비교 (USD)" labels={["종목","전략","기간","실전","모의","단순 보유"]}>
      {data.comparisons.map(c => <tr key={c.symbol + c.version}><th scope="row">{pick(c.symbol)}</th>
        <td>{label(c.version)}</td><td>{c.start} ~ {c.end}</td><td>{c.reason ?? money(c.actual)}</td>
        <td>{money(c.paper)}</td><td>{money(c.hold)}</td></tr>)}
    </Grid>}
    <h3>매매일지 · 뉴욕 시각</h3>
    {data.entries.length ? <ol className="ledger-log">{data.entries.map(({id, event:e, pnl}) =>
      <li key={id}><time>{e.at.replace("T", " ")}</time>
        <div><b>{e.symbol} {kinds[e.kind]}</b> {e.replaces && <small>#{e.replaces} 정정</small>}
          {+e.qty > 0 && <> · {e.qty}주 {e.kind === "initial" ? "(장기 " + e.core + "주)" : ""}</>}
          {+e.price > 0 && <> · {money(e.price)}</>}
          {+e.fee > 0 && <> · 비용 {money(e.fee)}</>}
          {pnl != null && <> · 실현 {money(pnl)}</>}
          {e.version && <> · {label(e.version)}</>}
          {["buy","sell","skip"].includes(e.kind) && <> · {e.source === "signal" ? "신호 " + e.signal : "직접 판단"}</>}
          {e.plan && <div>당시 계획 {label(e.plan.version)} {money(e.plan.price)}{e.plan.stop&&" / 손절 "+money(e.plan.stop)}{e.plan.target&&" / 목표 "+money(e.plan.target)}</div>}
          {e.note && <p>{e.note}</p>}
          {e.growth && <div>성장 근거 {e.growth}</div>}{e.value && <div>예상 가치 {e.value}</div>}
          {e.invalidate && <div>철회 조건 {e.invalidate}</div>}{e.reference && <div>출처 {e.reference}</div>}
        </div>
        <button className="btn" disabled={busy} onClick={() => {
          setEdit({id, event:e}); editor.current?.scrollIntoView({block:"center"});
        }}>정정</button>
      </li>)}</ol> : <p>저장한 체결과 투자 가설, 복기가 여기에 표시됩니다.</p>}
  </section>;
}
