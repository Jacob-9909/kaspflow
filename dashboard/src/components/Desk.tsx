import { lazy, Suspense, useEffect, useMemo, useState } from "react";
import { api, getJSON, type Candle, type Me, type Quote, type WatchOverviewItem } from "../api";
import { num, pct, dirClass, dateTime, usd } from "../format";
import { PriceChart, type PriceLevel } from "./Charts";
import { LoginForm } from "./Run";
import IndexHistory from "./IndexHistory";
import "./desk.css";

const Autopilot = lazy(() => import("./Autopilot"));
const Intraday = lazy(() => import("./Intraday"));
const LegacyPaper = lazy(() => import("./LegacyPaper"));
const Research = lazy(() => import("./Research"));
const Ledger = lazy(() => import("./Ledger"));
const Market = lazy(() => import("./Market"));
const History = lazy(() => import("./History").then(m => ({ default: m.History })));
const Method = lazy(() => import("./Method"));

type MainTab = "autopilot" | "backtest" | "strategies" | "monitor" | "ledger";

function resolveDeskTab(rawTab: string | undefined, authed: boolean): { main: MainTab; sub: string } {
  if (rawTab === "paper") return { main: "autopilot", sub: "custom" };
  if (rawTab === "legacy") return { main: "autopilot", sub: "archive" };
  if (rawTab === "autopilot") return { main: "autopilot", sub: "auto" };
  if (rawTab === "backtest" || rawTab === "research") return { main: "backtest", sub: "daily" };
  if (rawTab === "intraday") return { main: "backtest", sub: "intraday" };
  if (rawTab === "strategies") return { main: "strategies", sub: "studio" };
  if (rawTab === "scan") return { main: "monitor", sub: "scan" };
  if (rawTab === "market") return { main: "monitor", sub: "market" };
  if (rawTab === "history") return { main: "monitor", sub: "history" };
  if (rawTab === "method") return { main: "monitor", sub: "method" };
  if (rawTab === "monitor" || rawTab === "home") return { main: "monitor", sub: "monitor" };
  if (rawTab === "ledger") return { main: "ledger", sub: "ledger" };
  if (rawTab === "alerts") return { main: "ledger", sub: "alerts" };
  return authed ? { main: "autopilot", sub: "auto" } : { main: "monitor", sub: "monitor" };
}

function SubNav({ label, items, active, onPick }: {
  label: string;
  items: { key: string; label: string }[];
  active: string;
  onPick: (key: string) => void;
}) {
  return <div className="desk-subnav" role="group" aria-label={label}>
    {items.map(it => (
      <button key={it.key} type="button" aria-pressed={active === it.key} onClick={() => onPick(it.key)}>
        {it.label}
      </button>
    ))}
  </div>;
}

type ScanRow = {
  symbol:string; indices:string[]; sector:string; price:number|null; active:string[];
  entered:string[]; exited:string[]; status:string; missing_fundamentals?:string[];
};
type Scan = {
  date:string|null; running:boolean; total:number; success:number; missing:number;
  error:string|null; rows:ScanRow[];
};
type Alerts = {
  plans:{symbol:string; price:number; version:string; stop:number|null; target:number|null}[];
  alerts:{symbol:string; price:number; level:number; direction:string; at:string; source:string; delivery:string; version:string}[];
  quotes:{symbol:string; price:number; at:string; stale:boolean}[];
  push:boolean;
};
type Bar = {time:number; open:number; high:number; low:number; close:number; volume:number};
type Position = {symbol:string;core:number;active:number;avg:number};
type Push = {managed:boolean;enabled:boolean;topic?:string};
type PickStock=(symbol:string)=>void;
type Props = {
  me: Me|null; onLogin:()=>void; theme:string; tab?:string; selected?:string;
  navigate:(tab:string,symbol:string,replace?:boolean)=>void; analyze:PickStock;
  openRun:(run:string,tab?:string)=>void;
};

function useDeskData<T>(path:string|null, refresh:number, interval=0) {
  const [data,setData]=useState<{path:string;value?:T;error?:string}>();
  useEffect(()=>{
    if(!path) return;
    let active=true;
    let timer:number|undefined;
    async function load(url:string){
      try{
        const value=await getJSON<T>(url);
        if(active) setData({path:url,value});
      }catch(e){
        if(active) setData({path:url,error:(e as Error).message});
      }finally{
        if(active && interval) timer=window.setTimeout(()=>load(url), interval);
      }
    }
    void load(path);
    return ()=>{active=false;clearTimeout(timer)};
  },[path,refresh,interval]);
  return path && data?.path===path ? data : undefined;
}

function Screener({scan,onPick,refresh}:{scan?:Scan;onPick:PickStock;refresh:()=>void}){
  const [query,setQuery]=useState("");
  const [index,setIndex]=useState("");
  const [status,setStatus]=useState("");
  const [strategy,setStrategy]=useState("");
  const [error,setError]=useState("");
  const [busy,setBusy]=useState(false);
  const rows=scan?.rows??[];
  const choices=[...new Set(rows.flatMap(r=>[...r.active,...r.exited]))].sort();
  const results=rows.filter(r=>(!index||r.indices.includes(index)) && (!status||r.status===status)
    && (!strategy||r.active.includes(strategy)||r.exited.includes(strategy))
    && (r.symbol+" "+r.sector).toLowerCase().includes(query.trim().toLowerCase()));
  async function start(){
    setBusy(true);setError("");
    try{await getJSON("/desk/scan",{method:"POST"});refresh()}
    catch(e){setError((e as Error).message)}
    finally{setBusy(false)}
  }
  return <section className="desk-page">
    <div className="desk-row"><h2>나스닥100 · S&amp;P500</h2>
      <span className="hint">{scan?.date??"첫 검색 대기"}　성공 {scan?.success??0} / {scan?.total??0}　누락 {scan?.missing??0}</span>
      <button className="btn primary" disabled={busy||scan?.running} onClick={start}>{scan?.running?"검색 중…":"지금 검색"}</button>
    </div>
    <IndexHistory onPick={onPick}/>
    <p className="hint">현재 지수 구성 종목을 중복 없이 검색합니다. 첫 관측 이후부터 직전 확정 일봉과 비교해 진입과 청산 조건을 표시합니다.</p>
    {(error||scan?.error)&&<p role="alert">{error||scan?.error}</p>}
    <div className="desk-row desk-filters">
      <input aria-label="티커 또는 업종 검색" value={query} placeholder="티커 또는 업종" onChange={e=>setQuery(e.target.value)}/>
      <select aria-label="지수" value={index} onChange={e=>setIndex(e.target.value)}><option value="">전체 지수</option><option value="NASDAQ100">나스닥100</option><option value="SP500">S&amp;P500</option></select>
      <select aria-label="상태" value={status} onChange={e=>setStatus(e.target.value)}><option value="">모든 상태</option>{[...new Set(rows.map(r=>r.status))].map(x=><option key={x}>{x}</option>)}</select>
      <select aria-label="전략" value={strategy} onChange={e=>setStrategy(e.target.value)}><option value="">모든 전략</option>{choices.map(x=><option key={x}>{x}</option>)}</select>
      <b>{results.length}종목</b>
    </div>
    {results.length ? <div className="table-wrap desk-results"><table className="table compact">
      <thead><tr>{["종목","종가","상태","신규 진입","조건 해제","보유 조건 충족","업종","지수"].map(x=><th scope="col" key={x}>{x}</th>)}</tr></thead>
      <tbody>{results.map(r=><tr className="clickable" key={r.symbol} onClick={()=>onPick(r.symbol)}>
        <th scope="row"><button className="link">{r.symbol}</button></th><td>{usd(r.price)}</td>
        <td className={r.exited.length?"down":r.entered.length?"up":""}>{r.status}{!!r.missing_fundamentals?.length&&<small className="desk-missing">재무 보류 {r.missing_fundamentals.length}</small>}</td>
        {[r.entered,r.exited,r.active].map((names,i)=><td key={i} className="desk-names">{names.join(" · ")||"—"}</td>)}
        <td>{r.sector}</td><td>{r.indices.join(" · ")}</td>
      </tr>)}</tbody>
    </table></div>:<p role="status">{scan?.running?"일봉과 전략을 확인하고 있습니다.":rows.length?"조건에 맞는 종목이 없습니다.":"검색 완료 후 종목이 표시됩니다."}</p>}
  </section>
}

function AlertCenter({data,onPick}:{data?:Alerts;onPick:PickStock}){
  const [refresh,setRefresh]=useState(0);
  const push=useDeskData<Push>("/desk/push",refresh);
  const [error,setError]=useState("");
  const [busy,setBusy]=useState(false);
  async function toggle(){
    setBusy(true);setError("");
    try{
      await getJSON("/desk/push",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({enabled:!push?.value?.enabled})});
      setRefresh(x=>x+1)
    }catch(e){setError((e as Error).message)}
    finally{setBusy(false)}
  }
  return <section className="desk-page">
    <h2>알림</h2>
    <p>휴대폰 알림(ntfy)을 켜면 계획 가격 돌파 알림과 자동매매 체결·킬스위치 알림을 함께 받아볼 수 있습니다. 시세가 늦으면 가격 알림은 보류합니다.</p>
    {push?.value?.managed?<p>서버에 설정된 알림 채널 사용 중</p>:<>
      <p className="hint">휴대폰 알림을 켜면 종목과 가격을 ntfy.sh로 보냅니다. 주제 이름을 아는 사람이 구독할 수 있습니다.</p>
      <button className="btn" disabled={busy||!push?.value} onClick={toggle}>{push?.value?.enabled?"휴대폰 알림 끄기":"휴대폰 알림 켜기"}</button>
      {push?.value?.topic&&<p>휴대폰 ntfy 앱에서 다음 주제를 구독하세요. <code>{push.value.topic}</code></p>}
    </>}
    {(push?.error||error)&&<p role="alert">{push?.error||error}</p>}
    <h3>감시 중인 가격</h3>
    <div className="desk-row">{data?.plans.map(p=><button className="btn" key={p.symbol} onClick={()=>onPick(p.symbol)}>{p.symbol}　진입 {usd(p.price)}{p.stop&&" / 손절 "+usd(p.stop)}{p.target&&" / 목표 "+usd(p.target)}</button>)}
      {!data?.plans.length&&<span className="hint">데스크에서 종목을 선택하고 알림 가격을 저장하세요.</span>}</div>
    <h3>발생 기록</h3>
    {data?.alerts.length?<div className="table-wrap"><table className="table">
      <thead><tr><th>종목</th><th>시각</th><th>방향</th><th>계획가</th><th>관측가</th><th>버전</th><th>출처</th><th>전송</th></tr></thead>
      <tbody>{data.alerts.map((a,i)=><tr key={i}><th scope="row"><button className="link" onClick={()=>onPick(a.symbol)}>{a.symbol}</button></th>
        <td>{dateTime(a.at)}</td><td>{a.direction==="up"?"상향":"하향"}</td><td>{usd(a.level)}</td><td>{usd(a.price)}</td><td>{a.version}</td><td>{a.source}</td><td>{a.delivery}</td></tr>)}</tbody>
    </table></div>:<p className="hint">발생한 알림이 없습니다.</p>}
  </section>
}

function PlanEditor({symbol,plan,refresh}:{symbol:string;plan?:Alerts["plans"][number];refresh:()=>void}){
  const [amount,setAmount]=useState(plan?.price.toString()??"");
  const [stop,setStop]=useState(plan?.stop?.toString()??"");
  const [target,setTarget]=useState(plan?.target?.toString()??"");
  const [budget,setBudget]=useState("");
  const [risk,setRisk]=useState("");
  const [busy,setBusy]=useState(false);
  const [message,setMessage]=useState("");
  const entry=Number(amount);
  const loss=stop?entry-Number(stop):0;
  const valid=entry>0&&(!stop||loss>0)&&(!target||Number(target)>entry);
  const size=valid&&loss>0&&Number(budget)>0&&Number(risk)>0
    ? Math.floor(Math.min(Number(budget)/entry,Number(risk)/loss)):null;
  async function save(price:number|null){
    setBusy(true);setMessage("");
    try{
      await getJSON("/desk/plans/"+encodeURIComponent(symbol),{method:"PUT",headers:{"Content-Type":"application/json"},
        body:JSON.stringify({price,stop:price&&stop?Number(stop):null,target:price&&target?Number(target):null,version:"수동 "+new Date().toISOString()})});
      setMessage(price?"저장했습니다.":"해제했습니다.");refresh();
    }catch(e){setMessage((e as Error).message)}
    finally{setBusy(false)}
  }
  return <form className="plan-editor" onSubmit={e=>{e.preventDefault();void save(entry)}}>
    <h3>가격 계획 · USD</h3>
    <label>진입가 <input type="number" required min="0.0001" step="any" value={amount} onChange={e=>setAmount(e.target.value)}/></label>
    <label>손절가 <input type="number" min="0.0001" step="any" value={stop} onChange={e=>setStop(e.target.value)} placeholder="선택"/></label>
    <label>목표가 <input type="number" min="0.0001" step="any" value={target} onChange={e=>setTarget(e.target.value)} placeholder="선택"/></label>
    {valid&&loss>0&&target&&<p>손익비 <b>1 : {num((Number(target)-entry)/loss,2)}</b></p>}
    <details><summary>매수 수량 계산</summary>
      <label>사용 가능 금액 <input type="number" min="0" step="any" value={budget} onChange={e=>setBudget(e.target.value)}/></label>
      <label>계획 손실 한도 <input type="number" min="0" step="any" value={risk} onChange={e=>setRisk(e.target.value)}/></label>
      <p>계산 수량 <b>{size===null?"—":size+"주"}</b></p>
      <small>비용·갭 제외. 입력한 금액과 손절가를 기준으로 계산합니다.</small>
    </details>
    <div className="desk-row">
      <button className="btn primary" disabled={busy||!valid}>계획 저장</button>
      {plan&&<button className="btn" type="button" disabled={busy} onClick={()=>save(null)}>해제</button>}
    </div><small role="status">{message}</small>
  </form>
}

function Monitor({symbol,onPick,watch,scan,alerts,positions,refresh,props}:{
  symbol:string; onPick:PickStock; watch:WatchOverviewItem[]; scan?:Scan; alerts?:Alerts;
  positions:Position[];refresh:()=>void;props:Props;
}){
  const [filter,setFilter]=useState("전체");
  const [range,setRange]=useState("일봉");
  const [watchError,setWatchError]=useState("");
  const [busy,setBusy]=useState(false);
  const [tick,setTick]=useState(0);
  const path=encodeURIComponent(symbol);
  const fetched=useDeskData<Quote>("/quote/"+path,tick,300000);
  const quote=fetched?.value;
  const runs=useDeskData<{runs:{id:string;name:string;created_at:string;headline:string|null}[]}>("/runs?limit=1&symbol="+path,tick);
  const last=runs?.value?.runs[0];
  const intraday=range==="5분봉";
  const bars=useDeskData<Bar[]>(intraday?"/desk/bars/"+path:null,tick,60000);
  const position=positions.find(x=>x.symbol===symbol);
  const holding=watch.find(x=>x.symbol===symbol);
  const plan=alerts?.plans.find(x=>x.symbol===symbol);
  const live=alerts?.quotes.find(x=>x.symbol===symbol);
  const signal=scan?.rows.find(x=>x.symbol===symbol);
  const names=new Set([...positions.map(x=>x.symbol), ...watch.map(x=>x.symbol),...alerts?.plans.map(x=>x.symbol)??[],symbol]);
  if(names.size===1) for(const s of ["NVDA","PLTR","MSFT","AMD","GOOGL","SPY","QQQ"])names.add(s);
  const list=[...names].filter(s=>filter==="전체"||(filter==="보유"?positions:watch).some(w=>w.symbol===s));
  async function toggleWatch(){
    setBusy(true);setWatchError("");
    try{if(holding)await api.watchRemove(symbol);else await api.watchAdd(symbol,"mid");refresh()}
    catch(e){setWatchError((e as Error).message)}
    finally{setBusy(false)}
  }
  const candles=useMemo<Candle[]>(()=>{
    if(intraday)return (bars?.value??[]).slice(-78).map(b=>[b.time,b.open,b.high,b.low,b.close,b.volume]);
    const daily=quote?.candles??[];
    if(range==="일봉")return daily.slice(-100);
    const weeks:Candle[]=[];
    let current=-1;
    for(const [time,open,high,low,close,volume] of daily){
      const week=Math.floor((time/86400+3)/7);
      if(week!==current){
        current=week;weeks.push([time,open,high,low,close,volume]);
      }else{
        const w=weeks[weeks.length-1];
        w[2]=Math.max(w[2],high);w[3]=Math.min(w[3],low);w[4]=close;w[5]+=volume;
      }
    }
    return weeks;
  },[quote,bars,range,intraday]);
  const levels=useMemo(()=>{
    const result:PriceLevel[]=[];
    if(plan){
      result.push({price:plan.price,label:"진입",tone:"accent"});
      if(plan.stop)result.push({price:plan.stop,label:"손절",tone:"down"});
      if(plan.target)result.push({price:plan.target,label:"목표",tone:"up"});
    }
    if(position?.avg)result.push({price:position.avg,label:"평단",tone:"accent"});
    return result;
  },[plan?.price,plan?.stop,plan?.target,position?.avg]);
  const recent=candles[candles.length-1];
  const price=intraday?recent?.[4]:quote?.price;
  const activeRows=scan?.rows.filter(r=>r.entered.length||r.exited.length)??[];
  return <>
    <div className="monitor-grid">
      <aside className="desk-list">
        <div className="desk-row"><h2>종목 모니터</h2><small>{list.length}종목</small></div>
        <div className="desk-options">{["전체","보유","관심"].map(x=><button key={x} aria-pressed={filter===x} onClick={()=>setFilter(x)}>{x}</button>)}</div>
        <div className="desk-symbols">{list.map(s=>{
          const held=positions.some(x=>x.symbol===s);
          const w=watch.find(x=>x.symbol===s);
          const row=scan?.rows.find(x=>x.symbol===s);
          const value=s===symbol&&quote?quote.price:row?.price??w?.price;
          return <button key={s} aria-pressed={s===symbol} onClick={()=>{setWatchError("");onPick(s)}}>
            <span><b>{s}</b><small>{held?"보유":w?"관심":row?"발굴":"조회"}</small></span>
            <span>{usd(value)}<small className={row?.exited.length?"down":row?.entered.length?"up":""}>{row?.status??(w?.created_at?dateTime(w.created_at).slice(0,10):"—")}</small></span>
          </button>
        })}{!list.length&&<p className="hint">등록된 종목이 없습니다.</p>}</div>
      </aside>
      <section className="desk-chart">
        <div className="desk-row desk-head">
          <h1>{symbol}</h1>
          <strong>{usd(price)}</strong>
          {!intraday&&quote&&<b className={dirClass(quote.change,0)}>{pct(quote.change,2)}</b>}
          {props.me?.authenticated&&<button className="btn" disabled={busy} aria-pressed={!!holding} onClick={toggleWatch}>{holding?"★ 관심 해제":"☆ 관심 추가"}</button>}
        </div>
        {watchError&&<p role="alert">{watchError}</p>}
        <p className="hint">{quote?.name??last?.name}　{intraday?(recent?dateTime(new Date(recent[0]*1000).toISOString())+" · 뉴욕 시간축":""):quote?.as_of}　Yahoo Finance · 지연 가능</p>
        <div className="desk-row">
          <div className="desk-options">{(props.me?.authenticated?["5분봉","일봉","주봉"]:["일봉","주봉"]).map(x=><button key={x} aria-pressed={range===x} onClick={()=>setRange(x)}>{x}</button>)}</div>
          {range==="일봉"&&<small><span className="desk-ma50">━ 50일</span>　<span className="desk-ma200">━ 200일</span></small>}
          <button className="link" onClick={()=>setTick(x=>x+1)}>새로고침</button>
        </div>
        {recent?<><PriceChart candles={candles} theme={props.theme} levels={levels} intraday={intraday}
          sma50={range==="일봉"?quote?.sma50.slice(-100):undefined} sma200={range==="일봉"?quote?.sma200.slice(-100):undefined} height={365}/>
          <div className="desk-row desk-ohlc">{["시가","고가","저가","종가","거래량"].map((label,i)=><span key={label}>{label} <b>{num(recent[i+1],i===4?0:2)}</b></span>)}</div>
          <details><summary>가격표</summary><div className="table-wrap"><table className="table compact"><thead><tr><th>{intraday?"시각":"거래일"}</th><th>시가</th><th>고가</th><th>저가</th><th>종가</th><th>거래량</th></tr></thead>
            <tbody>{[...candles].reverse().map(c=><tr key={c[0]}><th scope="row">{intraday?dateTime(new Date(c[0]*1000).toISOString()):new Date(c[0]*1000).toISOString().slice(0,10)}</th>{c.slice(1).map((v,i)=><td key={i}>{num(v,i===4?0:2)}</td>)}</tr>)}</tbody>
          </table></div></details></>:<div className="desk-empty" role="status">{intraday?bars?.error??(bars?"저장된 정규장 5분봉이 없습니다.":"5분봉 조회 중…"):fetched?.error??"시세를 불러오는 중…"}</div>}
      </section>
      <aside className="desk-action">
        <div className="desk-row"><h2>매매 조건</h2><small>{scan?.date??"일봉 기준"}</small></div>
        <h3>{signal?.status??holding?.verdicts[holding.horizon]?.label??"분석 대기"}</h3>
        {signal?.exited.length?<p className="down">해제　{signal.exited.join(" · ")}</p>:null}
        {!!signal?.missing_fundamentals?.length&&<p className="hint">재무 자료 보류　{signal.missing_fundamentals.join(" · ")}</p>}
        {signal?.entered.length?<p className="up">진입　{signal.entered.join(" · ")}</p>:null}
        <p className="hint">{signal?.active.length?"충족　"+signal.active.join(" · "):last?.headline??holding?.headline??"종목 분석에서 전략별 판단을 확인하세요."}</p>
        <div className="desk-row">
          <button className="btn primary" onClick={()=>props.analyze(symbol)}>종목 분석</button>
          {last&&<button className="btn" onClick={()=>props.openRun(last.id,"strategies")}>전략 복기</button>}
        </div>
        {props.me?.authenticated?<>
          <dl>{position?<><div><dt>장기 / 전략</dt><dd>{num(position.core,3)} / {num(position.active,3)}주</dd></div><div><dt>평균 단가</dt><dd>{usd(position.avg)}</dd></div>
          {price!=null&&position.avg>0&&<div><dt>단가 대비</dt><dd className={dirClass(price/position.avg-1,0)}>{pct(price/position.avg-1,2)}</dd></div>}</>:<div><dt>실전 계좌</dt><dd>미보유</dd></div>}
          <div><dt>최근 5분봉</dt><dd>{live?usd(live.price)+(live.stale?" · 지연":""):"대기"}</dd></div></dl>
          {live&&<small>{dateTime(live.at)} 관측</small>}
          {alerts?<PlanEditor key={symbol} symbol={symbol} plan={plan} refresh={refresh}/>:<p className="hint">가격 계획을 불러오는 중…</p>}
          <button className="link" onClick={()=>props.navigate("ledger",symbol)}>보유량과 투자 근거 기록</button>
        </>:<DeskLogin {...props}/>}
      </aside>
    </div>
    <section className="desk-page">
      <div className="desk-row"><h2>{props.me?.authenticated?"오늘 바뀐 조건":"관심 종목 최근 판단"}</h2>
        {props.me?.authenticated&&<button className="link" onClick={()=>props.navigate("scan",symbol)}>종목 발굴　{scan?.success??0} / {scan?.total??0}</button>}
      </div>
      {activeRows.length?<div className="desk-events">{activeRows.slice(0,10).map(r=><button key={r.symbol} onClick={()=>onPick(r.symbol)}><b>{r.symbol}</b>
        <span className={r.exited.length?"down":"up"}>{r.status}</span><span>{[...r.exited,...r.entered].join(" · ")}</span><span>{usd(r.price)}</span></button>)}</div>:
        <>{props.me?.authenticated&&<p className="hint">{scan?.running?"지수 종목을 검색하고 있습니다.":scan?.error??"새로 바뀐 조건이 없어 최근 저장된 관심 종목 판단을 표시합니다."}</p>}
        <div className="desk-events">{watch.filter(w=>w.run_id).map(w=><button key={w.symbol} onClick={()=>props.openRun(w.run_id!)}><b>{w.symbol}</b>
        <span>{w.verdicts[w.horizon]?.label}</span><span>{w.headline}</span><small>{dateTime(w.created_at!)}</small></button>)}</div></>}
      {!activeRows.length&&!watch.some(w=>w.run_id)&&<p className="hint">관심 종목 분석을 저장하면 판단 기록이 표시됩니다.</p>}
    </section>
  </>
}

function DeskLogin({me,onLogin}:Props){
  return <div className="desk-login"><h3>개인 데스크</h3>
    {me?.login_enabled?<LoginForm onDone={onLogin}/>:<p className="hint">{me?"서버에 실행 비밀번호 설정이 필요합니다.":"로그인 상태 확인 중…"}</p>}
  </div>
}

export default function Desk(props:Props){
  const {me,tab,selected,navigate,analyze,openRun}=props;
  const privateView=!!me?.authenticated;
  const { main: active, sub } = resolveDeskTab(tab, privateView);
  const [revision,setRevision]=useState(0);
  const [selectedStrategy,setSelectedStrategy]=useState(()=>new URLSearchParams(location.search).get("strategy")||"sma_cross");
  const refresh=()=>setRevision(x=>x+1);
  const showMonitor=active==="monitor" && sub==="monitor";
  const showScan=active==="monitor" && sub==="scan";
  const showMarket=active==="monitor" && sub==="market";
  const showHistory=active==="monitor" && sub==="history";
  const showMethod=active==="monitor" && sub==="method";
  const showAlerts=active==="ledger" && sub==="alerts";
  const watch=useDeskData<{items:WatchOverviewItem[]}>(showMonitor?"/watchlist/overview":null,revision);
  const scan=useDeskData<Scan>(privateView&&(showMonitor||showScan)?"/desk/scan":null,revision,showMonitor?60000:12000);
  const alerts=useDeskData<Alerts>(privateView&&(showMonitor||showAlerts)?"/desk/alerts":null,revision,60000);
  const positions=useDeskData<Position[]>(privateView&&showMonitor?"/desk/holdings":null,revision);
  const symbol=selected?.match(/^[A-Z0-9^=-]{1,16}$/)?.[0]??positions?.value?.[0]?.symbol??watch?.value?.items[0]?.symbol??"NVDA";
  const pick=(s:string)=>navigate("monitor",s,showMonitor);
  const error=scan?.error||alerts?.error||positions?.error||watch?.error;
  const monitorNav = [
    {key:"monitor",label:"종목 모니터"},
    ...(privateView?[{key:"scan",label:"지수 종목 발굴"}]:[]),
    {key:"market",label:"시장 현황"},
    {key:"history",label:"AI 판단 기록"},
    {key:"method",label:"검증 방법"},
  ];
  return <div className="desk-body">
    {error&&<p role="alert">{error} <button className="link" onClick={refresh}>다시 조회</button></p>}
    <Suspense fallback={<p role="status">불러오는 중…</p>}>
    {active==="monitor" && !showScan ? <>
      <SubNav label="종목 · 시장 보기" active={sub} onPick={k=>navigate(k,symbol)} items={monitorNav}/>
      {showMarket?<div className="desk-doc"><Market onOpen={id=>openRun(id)} onPick={s=>analyze(s)}/></div>:
       showHistory?<div className="desk-doc"><History onOpen={id=>openRun(id)}/></div>:
       showMethod?<div className="desk-doc"><Method authed={privateView}/></div>:
       <Monitor key={String(privateView)} props={props} symbol={symbol} onPick={pick} watch={watch?.value?.items??[]} positions={positions?.value??[]} scan={scan?.value} alerts={alerts?.value} refresh={refresh}/>}
    </>:
      !privateView?<DeskLogin {...props}/>:
      active==="autopilot"?<>
        <SubNav label="AI 자동매매 보기" active={sub==="custom"?"paper":sub==="archive"?"legacy":"autopilot"} onPick={k=>navigate(k,symbol)} items={[
          {key:"autopilot",label:"완전 자동매매 (무인 5봇)"},
          {key:"paper",label:"직접 만든 가상 계좌"},
          {key:"legacy",label:"이전 모의투자 기록"},
        ]}/>
        {sub==="custom"?<Ledger key="paper" symbol={symbol} onPick={pick} paper/>:
         sub==="archive"?<>
           <div className="desk-archive-bar">
             <span>이전 규칙·AI 모의투자 결과와 저장된 백테스트 원장을 조회합니다.</span>
             <div className="desk-row">
               <a className="btn" href="/paper/">규칙·AI 대시보드</a>
               <a className="btn" href="/paper/backtest/">저장된 백테스트</a>
             </div>
           </div>
           <LegacyPaper symbol={symbol}/>
         </>:
         <Autopilot onPick={analyze}/>}
      </>:
      showScan?<>
        <SubNav label="종목 · 시장 보기" active="scan" onPick={k=>navigate(k,symbol)} items={monitorNav}/>
        <Screener scan={scan?.value} onPick={pick} refresh={refresh}/>
      </>:
      active==="backtest"?<>
        <SubNav label="백테스트 보기" active={sub==="intraday"?"intraday":"backtest"} onPick={k=>navigate(k,symbol)} items={[
          {key:"backtest",label:"일봉 백테스트 · 전략 발굴"},
          {key:"intraday",label:"5분봉 당일청산 검증"},
        ]}/>
        {sub==="intraday"?<Intraday key={symbol} symbol={symbol}/>:
         <Research mode="backtest" symbol={symbol} onPick={pick} selectedStrategy={selectedStrategy}
           onSelectStrategy={setSelectedStrategy} onDeploy={()=>navigate("paper",symbol)}
           onOpenStudio={()=>navigate("strategies",symbol)}/>}
      </>:
      active==="strategies"?
        <Research mode="studio" symbol={symbol} onPick={pick} selectedStrategy={selectedStrategy}
          onSelectStrategy={setSelectedStrategy}
          onBacktest={id=>{setSelectedStrategy(id);navigate("backtest",symbol);}}/>:
      <>
        <SubNav label="계좌 · 알림 보기" active={showAlerts?"alerts":"ledger"} onPick={k=>navigate(k,symbol)} items={[
          {key:"ledger",label:"보유 · 매매일지"},
          {key:"alerts",label:"알림"},
        ]}/>
        {showAlerts?<AlertCenter data={alerts?.value} onPick={pick}/>:
         <Ledger key="ledger" symbol={symbol} onPick={pick} paper={false}/>}
      </>}
    </Suspense>
  </div>
}
