import { useEffect, useState } from "react";
import { getJSON } from "../api";
import { dateTime, num } from "../format";

type Table = {name:string;columns:string[];row_count:number;rows_hash:string};
type Source = {source:string;snapshot_hash:string;schema_hash:string;imported_at:string;tables:Table[];row_count:number};
type Rows = {source:string;table:string;snapshot_hash:string;columns:string[];total:number;rows:{key:string;hash:string;data:Record<string,unknown>}[]};
const labels:Record<string,string> = {
  "paper.db":"운영 모의투자", "backtest.db":"기존 백테스트", "comparison-core.db":"핵심 입력 비교",
  "comparison-full.db":"전체 입력 비교", decisions:"판단", marks:"일별 체결·평가", decision_evidence:"판단 근거",
  bars:"시가·종가", chart_history:"가격 이력", usage:"모델 사용량", decision_batches:"판단 배치",
  batch_symbols:"처리 종목",control:"실행 상태",events:"운영 이벤트",meta:"메타데이터",
};
const columns:Record<string,string[]> = {
  decisions:["symbol","horizon","day","trade_day","model","agent","baseline"],
  marks:["symbol","horizon","day","book","shares","cash","equity","delta","fill","fee","close"],
  decision_evidence:["decision_id","role","evidence_key","citation_rank","value_json"]
};
const fields:Record<string,string> = {symbol:"종목",horizon:"기간",day:"기준일",trade_day:"거래일",model:"모델",
  agent:"AI 판단",baseline:"규칙 판단",book:"원장",shares:"보유량",cash:"현금",equity:"자산",
  delta:"체결 수량",fill:"체결가",fee:"비용",close:"종가"};
const PAGE=50;
function value(key:string,v:unknown){
  if(v==null)return "—";
  if(typeof v==="number"&&["cash","equity","fee"].includes(key))return "$"+num(v/100,2);
  if(typeof v==="string"){
    try{
      const parsed=JSON.parse(v);
      if(parsed!==null&&typeof parsed==="object")return <details><summary>상세 보기</summary><pre className="legacy-json">{JSON.stringify(parsed,null,2)}</pre></details>;
    }catch{/* 원본 문자열 표시 */}
    return v;
  }
  if(typeof v==="object")return <details><summary>상세 보기</summary><pre className="legacy-json">{JSON.stringify(v,null,2)}</pre></details>;
  return String(v);
}
export default function LegacyPaper({symbol}:{symbol:string}){
  const [sources,setSources]=useState<Source[]>([]);
  const [source,setSource]=useState("paper.db");
  const [table,setTable]=useState("marks");
  const [query,setQuery]=useState(symbol);
  const [filter,setFilter]=useState("");
  const [offset,setOffset]=useState(0);
  const [rows,setRows]=useState<Rows>();
  const [error,setError]=useState("");
  const [revision,setRevision]=useState(0);
  const [verification,setVerification]=useState("");
  const [checking,setChecking]=useState(false);
  async function verify(){
    setChecking(true);setVerification("");
    try{
      const result=await getJSON<{verified:boolean;source_matches:boolean|null;row_count:number}>("/desk/legacy-paper/"+encodeURIComponent(source)+"/verify");
      setVerification(result.verified?(result.source_matches?"원본 스냅샷과 "+num(result.row_count,0)+"행 일치":"복원 파일과 행 해시 일치 · 스냅샷 동기화 확인 필요"):"검증 실패");
    }catch(e){setVerification((e as Error).message)}
    finally{setChecking(false)}
  }
  useEffect(()=>{
    let active=true;
    getJSON<{sources:Source[]}>("/desk/legacy-paper").then(result=>{
      if(active)setSources(result.sources);
    }).catch(e=>{if(active)setError(e.message)});
    return()=>{active=false};
  },[revision]);
  const selected=sources.find(s=>s.source===source);
  const selectedTable=selected?.tables.find(t=>t.name===table);
  const filterable=selectedTable?.columns.includes("symbol");
  useEffect(()=>{
    if(!selectedTable)return;
    let active=true;
    setRows(undefined);setError("");
    const params=new URLSearchParams({limit:String(PAGE),offset:String(offset)});
    if(filterable&&filter)params.set("symbol",filter);
    getJSON<Rows>("/desk/legacy-paper/"+encodeURIComponent(source)+"/"+encodeURIComponent(table)+"?"+params)
      .then(result=>{if(active)setRows(result)}).catch(e=>{if(active)setError(e.message)});
    return()=>{active=false};
  },[selectedTable,source,table,offset,filter,filterable,revision]);
  const shown=rows?.columns?(columns[table]??rows.columns).filter(c=>rows.columns.includes(c)):[];
  return <section className="desk-page">
    <div className="desk-row"><h2>기존 모의투자 원장 · PostgreSQL</h2><button className="btn" onClick={()=>setRevision(n=>n+1)}>새로고침</button></div>
    <p className="hint">이전 운영·백테스트·비교 원장을 PostgreSQL에서 조회합니다. 기존 일일 작업이 정산하면 새 스냅샷과 동기화합니다. 현금·자산·비용은 원본 센트를 달러로 표시합니다.</p>
    <div className="desk-row"><a href="/paper/">기존 모의투자 화면</a><a href="/paper/backtest/">기존 백테스트 화면</a></div>
    {error&&<p role="alert">{error}</p>}
    {!sources.length&&!error&&<p role="status">이관된 원장을 기다리고 있습니다.</p>}
    {!!sources.length&&<>
      <div className="desk-row desk-filters">
        <label>원장 <select value={source} onChange={e=>{setSource(e.target.value);setVerification("");setTable("marks");setOffset(0);setFilter("")}}>{sources.map(s=><option key={s.source} value={s.source}>{labels[s.source]??s.source} · {num(s.row_count,0)}행</option>)}</select></label>
        <label>자료 <select value={table} onChange={e=>{setTable(e.target.value);setOffset(0);setFilter("")}}>{selected?.tables.map(t=><option key={t.name} value={t.name}>{labels[t.name]??t.name} ({num(t.row_count,0)})</option>)}</select></label>
        {filterable&&<form className="desk-row" onSubmit={e=>{e.preventDefault();setOffset(0);setFilter(query.trim().toUpperCase())}}><input aria-label="종목 필터" value={query} placeholder="NVDA" onChange={e=>setQuery(e.target.value)}/><button className="btn">검색</button><button type="button" className="btn" onClick={()=>{setOffset(0);setQuery("");setFilter("")}}>전체</button></form>}
      </div>
      {selected&&<div className="desk-row"><p className="hint">동기화 {dateTime(selected.imported_at)} · 전체 {num(selected.row_count,0)}행 · 검증 해시 {selected.snapshot_hash.slice(0,12)}</p>
        <button className="btn" disabled={checking} onClick={verify}>{checking?"검증 중…":"무결성 확인"}</button>
        <a href={"/api/desk/legacy-paper/"+encodeURIComponent(source)+"/download?snapshot_hash="+encodeURIComponent(selected.snapshot_hash)}>SQLite 복원 파일</a>
        <span role="status">{verification}</span></div>}
      {rows?<><div className="table-wrap legacy-table"><table className="table compact">
        <thead><tr>{shown.map(c=><th key={c} scope="col">{fields[c]??c}</th>)}<th scope="col">원본</th></tr></thead>
        <tbody>{rows.rows.map(r=><tr key={r.key}>{shown.map(c=><td key={c}>{value(c,r.data[c])}</td>)}<td>{value("",r.data)}</td></tr>)}</tbody>
      </table></div>
      {!rows.total&&<p>조회된 기록이 없습니다.</p>}
      <div className="desk-row"><small>{rows.total?offset+1:0}–{Math.min(offset+PAGE,rows.total)} / {num(rows.total,0)}</small>
        <button className="btn" disabled={!offset} onClick={()=>setOffset(n=>Math.max(0,n-PAGE))}>이전</button>
        <button className="btn" disabled={offset+PAGE>=rows.total} onClick={()=>setOffset(n=>n+PAGE)}>다음</button></div></>:!error&&<p role="status">기록을 불러오고 있습니다.</p>}
    </>}
  </section>
}
