import { lazy, Suspense, useState } from "react";
import { type Me } from "../api";
import { LoginForm } from "./Run";
import "./desk.css";

const Autopilot = lazy(() => import("./Autopilot"));
const Intraday = lazy(() => import("./Intraday"));
const Research = lazy(() => import("./Research"));
const Ledger = lazy(() => import("./Ledger"));
const Market = lazy(() => import("./Market"));
const History = lazy(() => import("./History").then(m => ({ default: m.History })));
const Method = lazy(() => import("./Method"));

type MainSection = "autopilot" | "backtest" | "strategies" | "market";
type Props = {
  me: Me | null;
  onLogin: () => void;
  theme: string;
  tab?: string;
  selected?: string;
  navigate: (tab: string, symbol: string, replace?: boolean) => void;
  analyze: (symbol: string) => void;
  openRun: (run: string, tab?: string) => void;
};

function resolveDeskTab(rawTab: string | undefined, authed: boolean): { main: MainSection; sub: string } {
  if (rawTab === "autopilot") return { main: "autopilot", sub: "auto" };
  if (rawTab === "paper") return { main: "autopilot", sub: "custom" };
  if (rawTab === "backtest" || rawTab === "research") return { main: "backtest", sub: "daily" };
  if (rawTab === "intraday") return { main: "backtest", sub: "intraday" };
  if (rawTab === "strategies") return { main: "strategies", sub: "studio" };
  if (rawTab === "history") return { main: "market", sub: "history" };
  if (rawTab === "method") return { main: "market", sub: "method" };
  if (rawTab === "market" || rawTab === "monitor" || rawTab === "scan" || rawTab === "home") {
    return { main: "market", sub: "market" };
  }
  return authed ? { main: "autopilot", sub: "auto" } : { main: "market", sub: "market" };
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

function DeskLogin({ me, onLogin }: { me: Me | null; onLogin: () => void }) {
  return <div className="desk-login">
    <h3>AI 자동매매</h3>
    {me?.login_enabled
      ? <LoginForm onDone={onLogin} />
      : <p className="hint">{me ? "서버에 실행 비밀번호 설정이 필요합니다." : "로그인 상태 확인 중…"}</p>}
  </div>;
}

export default function Desk(props: Props) {
  const { me, tab, selected, navigate, analyze, openRun, onLogin } = props;
  const privateView = !!me?.authenticated;
  const { main, sub } = resolveDeskTab(tab, privateView);
  const [selectedStrategy, setSelectedStrategy] = useState(
    () => new URLSearchParams(location.search).get("strategy") || "sma_cross",
  );
  const symbol = selected?.match(/^[A-Z0-9^=-]{1,16}$/)?.[0] ?? "NVDA";

  return <div className="desk-body">
    <Suspense fallback={<p role="status">불러오는 중…</p>}>
      {main === "market" ? (
        <div className="desk-doc">
          {sub === "history" ? <History onOpen={id => openRun(id)} />
            : sub === "method" ? <Method authed={privateView} />
            : <Market onOpen={id => openRun(id)} onPick={s => analyze(s)} />}
        </div>
      ) : !privateView ? (
        <DeskLogin me={me} onLogin={onLogin} />
      ) : main === "autopilot" ? (
        <>
          <SubNav label="AI 자동매매 보기" active={sub === "custom" ? "paper" : "autopilot"}
            onPick={k => navigate(k, symbol)} items={[
              { key: "autopilot", label: "완전 자동매매 (무인 5봇)" },
              { key: "paper", label: "직접 만든 가상 계좌" },
            ]} />
          {sub === "custom"
            ? <Ledger key="paper" symbol={symbol} onPick={analyze} paper />
            : <Autopilot onPick={analyze} />}
        </>
      ) : main === "backtest" ? (
        <>
          <SubNav label="백테스트 보기" active={sub === "intraday" ? "intraday" : "backtest"}
            onPick={k => navigate(k, symbol)} items={[
              { key: "backtest", label: "일봉 백테스트 · 전략 발굴" },
              { key: "intraday", label: "5분봉 당일청산 검증" },
            ]} />
          {sub === "intraday"
            ? <Intraday key={symbol} symbol={symbol} />
            : <Research mode="backtest" symbol={symbol} onPick={analyze}
                selectedStrategy={selectedStrategy} onSelectStrategy={setSelectedStrategy}
                onDeploy={() => navigate("paper", symbol)}
                onOpenStudio={() => navigate("strategies", symbol)} />}
        </>
      ) : (
        <Research mode="studio" symbol={symbol} onPick={analyze}
          selectedStrategy={selectedStrategy} onSelectStrategy={setSelectedStrategy}
          onBacktest={id => { setSelectedStrategy(id); navigate("backtest", symbol); }} />
      )}
    </Suspense>
  </div>;
}
