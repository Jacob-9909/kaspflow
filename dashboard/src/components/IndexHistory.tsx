import { useState } from "react";
import { getJSON } from "../api";
type Snapshot = {month?:string;day?:string;source:string;members:{symbol:string;name:string;indices:string[]}[];resolution:string};
export default function IndexHistory({onPick}:{onPick:(symbol:string)=>void}){
  const [mode,setMode]=useState("month");
  const [date,setDate]=useState(new Date().toISOString().slice(0,7));
  const [day,setDay]=useState(new Date().toISOString().slice(0,10));
  const [query,setQuery]=useState("");
  const [value,setValue]=useState<Snapshot>();
  const [error,setError]=useState("");
  const [busy,setBusy]=useState(false);
  async function load(){
    setBusy(true);setError("");setValue(undefined);
    try{
      setValue(await getJSON<Snapshot>(mode==="month"?"/desk/index-history?month="+date+"-01":"/desk/index-history/observed?day="+day));
    }catch(e){setError((e as Error).message)}
    finally{setBusy(false)}
  }
  const members=value?.members.filter(m=>(m.symbol+" "+m.name).toLowerCase().includes(query.toLowerCase()))??[];
  return <details className="desk-history">
    <summary>과거 지수 구성 종목 조회</summary>
    <p className="hint">월별 공개 보관 목록은 2023년 7월부터 조회합니다. 거래일별 정확한 편입일과 상장폐지 가격은 보장되지 않습니다. 직접 관측한 거래일은 해당 날짜의 검색 기록을 사용합니다.</p>
    <form className="desk-row desk-filters" onSubmit={e=>{e.preventDefault();void load()}}>
      <label>자료 <select value={mode} onChange={e=>{setMode(e.target.value);setValue(undefined)}}><option value="month">월별 보관</option><option value="observed">데스크 관측</option></select></label>
      {mode==="month"?<label>기준 월 <input type="month" required min="2023-07" max={new Date().toISOString().slice(0,7)} value={date} onChange={e=>setDate(e.target.value)}/></label>:
       <label>거래일 <input type="date" required max={new Date().toISOString().slice(0,10)} value={day} onChange={e=>setDay(e.target.value)}/></label>}
      <button className="btn" disabled={busy}>{busy?"조회 중…":"구성 종목 조회"}</button>
    </form>
    {error&&<p role="alert">{error}</p>}
    {value&&<>
      <div className="desk-row"><p>{value.month??value.day} · {value.members.length}종목 · {value.source.startsWith("https://")?<a href={value.source} target="_blank" rel="noreferrer">공개 보관 자료</a>:value.source}</p>
        <input aria-label="과거 구성 종목 필터" placeholder="티커 또는 종목명" value={query} onChange={e=>setQuery(e.target.value)}/></div>
      <div className="table-wrap" style={{maxHeight:"300px"}}><table className="table compact">
        <thead><tr><th scope="col">종목</th><th scope="col">이름</th><th scope="col">편입 지수</th></tr></thead>
        <tbody>{members.map(m=><tr key={m.symbol}><th scope="row"><button className="link" onClick={()=>onPick(m.symbol)}>{m.symbol}</button></th><td>{m.name}</td><td>{m.indices.join(" · ")}</td></tr>)}</tbody>
      </table></div>
    </>}
  </details>
}
