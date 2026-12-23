import { useEffect, useMemo, useRef, useState } from "react";
import { getJSON, type Candle, type Marker, type Point } from "../api";
import { dateTime, dirClass, pct } from "../format";
import { EquityChart, PriceChart, type PriceLevel } from "./Charts";
import "./autopilot.css";

type TradeOrder = {
  id?: number; bot_id?: number; bot_name?: string;
  signal_day: string; fill_day: string; symbol: string;
  side: "buy" | "sell" | "dividend" | "split"; exit_kind: string | null; status: "filled" | "skipped";
  qty: number; open_px: number | null; fill_px: number | null; fee: number | null;
  pnl: number | null; pnl_pct: number | null; reason: string;
};
type TradeRecord = {
  symbol: string; open: boolean; entry_day: string | null; exit_day: string | null;
  qty: number; entry_px: number | null; exit_px: number | null; fee: number | null;
  pnl: number | null; pnl_pct: number | null; hold_days: number;
  exit_kind: string | null; entry_reason: string; exit_reason: string;
  stop_px: number | null; target_px: number | null; trailing_px: number | null;
};
type BotChartData = {
  symbol: string; adjusted: boolean; as_of: string;
  candles: Candle[]; sma50: Point[]; sma200: Point[];
};
type ExitStats = Record<string, { n: number; avg_ret: number | null; win_rate: number | null }>;
type BacktestSummary = {
  start: string; end: string; trading_days: number; universe_size: number;
  ret: number | null; cagr: number | null; sharpe: number | null; drawdown: number | null;
  trades: number; closed_trades: number; win_rate: number | null; profit_factor: number | null;
  avg_win_pct: number | null; avg_loss_pct: number | null; costs: number | null;
  spy_ret: number | null; spy_cagr: number | null; excess_ret: number | null;
  oos_ret: number | null; oos_spy_ret: number | null; oos_excess: number | null;
  exit_breakdown: ExitStats;
  recent_orders?: TradeOrder[];
  recent_trades?: TradeRecord[];
};
type BotConfig = {
  max_positions: number; max_per_sector: number; max_weight_pct: number; risk_per_trade_pct: number;
  sl_atr_mult: number; sl_hard_pct: number; tp_atr_mult: number; tp_hard_pct: number;
  trail_activate_pct: number; trail_atr_mult: number; time_stop_days: number; time_stop_min_ret: number;
  max_drawdown_pct: number | null; use_ai?: boolean;
};
type BotSummary = {
  id: number; key: string; name: string; description: string; capital: number; config: BotConfig;
  status: "active" | "paused" | "halted"; halt_reason: string | null; warning: string | null;
  started: string; last_day: string | null; days_elapsed: number; regime: string;
  equity: number; cash: number; live_ret: number | null; live_cagr: number | null;
  live_mdd: number | null; spy_ret: number | null; qqq_ret: number | null; vs_spy: number | null;
  trades: number; closed_sells: number; live_win_rate: number | null;
  open_positions: number; pending_count: number;
  backtest_summary: BacktestSummary | null; backtest_updated_at: string | null;
};
type RunInfo = {
  started_at: string; finished_at: string | null; session_day: string | null;
  universe_size: number; regime: string | null; bots_settled: number; orders_filled: number; error: string | null;
};
type AIStatus = {
  day: string; model: string; enabled: boolean; calls: number;
  prompt_tokens: number; completion_tokens: number; total_tokens: number; daily_limit: number;
};
type AIBriefing = {
  session_day: string; model: string; headline: string;
  regime_bias: "bullish" | "neutral" | "defensive";
  market_view: string; key_decisions: string[]; risk_watch: string[]; bot_comparison: string;
  tokens: number; created_at: string;
};
type AIDecision = {
  id: number; session_day: string; symbol: string;
  kind: string;
  model: string; decision: string; conviction: number | null; sl_tighten: boolean;
  payload: Record<string, unknown>; tokens: number; created_at: string;
};
type IntradayInfo = {
  market_open: boolean;
  session_day: string | null;
  checkpoints: string[];
  completed_checkpoints: string[];
  next_checkpoint: string | null;
  last_tick_at: string | null;
};
type Overview = {
  bots: BotSummary[]; last_run: RunInfo | null; running: boolean; regime: string;
  ai_status?: AIStatus; briefing?: AIBriefing | null;
  recent_orders?: TradeOrder[];
  intraday?: IntradayInfo;
};
type OpenPosition = {
  symbol: string; sector: string; qty: number; avg_cost: number; entry_px: number; entry_day: string;
  close: number; high: number; market_value: number; unrealized: number; unrealized_pct: number | null;
  stop_px: number; target_px: number; trailing_px: number | null;
  hold_days: number; time_stop_days: number; entry_reason: string; score_detail: Record<string, unknown> | null;
};
type BotDetail = {
  bot: BotSummary;
  live_marks: { day: string; equity: number; cash: number; spy_return: number | null; drawdown: number; regime: string }[];
  positions: OpenPosition[];
  pending_orders: { symbol: string; side: "buy" | "sell"; signal_day: string; exit_kind?: string; reason: string }[];
  top_candidates: { symbol: string; sector: string; score: number; price: number; atr: number; detail: Record<string, unknown> }[];
  orders: TradeOrder[];
  live_trades?: TradeRecord[];
  live_exit_breakdown: ExitStats;
  ai_decisions?: AIDecision[];
  backtest_summary: BacktestSummary | null;
  backtest_curve: [number, number, number][];
};

type AIScoreBucket = {
  n: number; scored_5d: number; avg_5d: number | null; hit_5d: number | null;
  scored_20d: number; avg_20d: number | null; hit_20d: number | null;
};
type EvaluatedAIDecision = {
  day: string; symbol: string; kind: string; decision: string; bucket: string;
  conviction: number | null; ret_5d: number | null; ret_20d: number | null; reason: string;
};
type AIScorecard = {
  as_of: string; bot_key: string; total_decisions: number;
  scored_5d_total: number; scored_20d_total: number;
  by_decision: Record<string, AIScoreBucket>;
  veto_saved_rate_5d: number | null; approve_vs_veto_spread_5d: number | null;
  closed_trades: number; live_win_rate: number | null; live_avg_ret: number | null;
  by_exit_kind: ExitStats;
  recent_evaluated: EvaluatedAIDecision[];
  ready_for_playbook: boolean;
};
type PlaybookLesson = {
  category: string; rule: string; evidence: string; confidence: "low" | "medium" | "high";
};
type Playbook = {
  version: number; bot_key: string; as_of: string; sample_closed: number; sample_decisions: number;
  summary: string; lessons: PlaybookLesson[]; model: string; tokens: number; created_at: string;
};
type ProposalMetrics = {
  ret: number | null; cagr: number | null; sharpe: number | null; drawdown: number | null;
  oos_ret: number | null; oos_excess: number | null; win_rate: number | null; closed_trades: number;
};
type ParamProposal = {
  id: number; bot_id: number; bot_key: string; as_of: string;
  status: "pending" | "applied" | "rejected" | "rolled_back" | "superseded";
  base_config: Record<string, unknown>; proposed_config: Record<string, unknown>;
  diff: Record<string, { before: unknown; after: unknown }>;
  base_metrics: ProposalMetrics; proposed_metrics: ProposalMetrics;
  rationale: string; live_days: number; created_at: string; decided_at: string | null;
};
type LearningGates = {
  playbook_min_closed: number; playbook_min_scored: number; playbook_every_days: number;
  proposal_min_live_days: number; proposal_every_days: number; proposal_min_trades: number;
  proposal_min_sharpe_gain: number; proposal_min_oos_gain: number; proposal_max_mdd_worse: number;
};
type LearningOverview = {
  ai_scorecard: AIScorecard;
  active_playbook: Playbook | null;
  playbook_history: Playbook[];
  proposals: ParamProposal[];
  gates: LearningGates;
};

type SubTab = "queue" | "ai" | "learn";
type TradeView = "live" | "backtest";
type SymbolSort = "recent" | "pnl_desc" | "pnl_asc" | "trades" | "win_rate";
type TradeSort = "recent" | "pnl_desc" | "pnl_asc" | "ret_desc" | "ret_asc" | "hold_desc";

const SYMBOL_SORTS: [SymbolSort, string][] = [
  ["recent", "최근순"],
  ["pnl_desc", "수익 높은순"],
  ["pnl_asc", "손실 큰순"],
  ["trades", "매매 많은순"],
  ["win_rate", "승률순"],
];
const TRADE_SORTS: [TradeSort, string][] = [
  ["recent", "최신순"],
  ["pnl_desc", "손익($) 높은순"],
  ["pnl_asc", "손익($) 낮은순"],
  ["ret_desc", "수익률(%) 높은순"],
  ["ret_asc", "수익률(%) 낮은순"],
  ["hold_desc", "보유기간 긴순"],
];

function sortTrades(list: TradeRecord[], by: TradeSort): TradeRecord[] {
  if (by === "recent") return list;
  const copy = [...list];
  copy.sort((a, b) => {
    if (by === "pnl_desc") return (b.pnl ?? -Infinity) - (a.pnl ?? -Infinity);
    if (by === "pnl_asc") return (a.pnl ?? Infinity) - (b.pnl ?? Infinity);
    if (by === "ret_desc") return (b.pnl_pct ?? -Infinity) - (a.pnl_pct ?? -Infinity);
    if (by === "ret_asc") return (a.pnl_pct ?? Infinity) - (b.pnl_pct ?? Infinity);
    return (b.hold_days ?? 0) - (a.hold_days ?? 0);
  });
  return copy;
}

const usd = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });
const usdInt = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 0 });
const numFmt = new Intl.NumberFormat("ko-KR");
const money = (n?: number | null) => n == null ? "—" : usd.format(n);
const signedMoney = (n?: number | null) => {
  if (n == null) return "—";
  return (n > 0 ? "+" : "") + usdInt.format(n);
};
const fmtPct = (n?: number | null, digits = 2) => n == null ? "—" : pct(n, digits);
const clamp = (v: number, lo = 0, hi = 100) => Math.max(lo, Math.min(hi, v));
const parseDay = (d?: string | null) => (d ? Math.floor(Date.parse(d) / 1000) : null);
const makeTradeKey = (t: TradeRecord) => `${t.symbol}|${t.entry_day ?? ""}|${t.exit_day ?? "open"}|${t.qty}`;

const REGIME_LABEL: Record<string, string> = {
  risk_on: "Risk-On 상승 국면", caution: "주의 · 변동성 확대", risk_off: "Risk-Off 방어 국면", unknown: "국면 파악 중",
};
const STATUS_LABEL: Record<BotSummary["status"], string> = {
  active: "자동 운용", paused: "일시정지", halted: "낙폭 정지",
};
const EXIT_LABEL: Record<string, string> = {
  tp: "익절 (TP)", sl: "손절 (SL)", trailing: "트레일링", time_stop: "타임스톱",
  signal: "신호 청산", regime: "국면 전환", fundamental: "실적 악화", ai_risk: "AI 리스크", kill_switch: "킬스위치",
};
const EXIT_SHORT: Record<string, string> = {
  tp: "익절", sl: "손절", trailing: "트레일", time_stop: "타임",
  signal: "신호", regime: "국면", fundamental: "실적", ai_risk: "AI", kill_switch: "킬",
};
function formatAiKind(kind: string): string {
  if (kind === "entry_review") return "진입 심의";
  if (kind === "position_watch") return "보유 감시";
  if (kind === "committee") return "투자위원회";
  if (kind.startsWith("intraday_open:")) return `개장 점검 (${kind.slice("intraday_open:".length)})`;
  if (kind.startsWith("intraday_watch:")) return `장중 감시 (${kind.slice("intraday_watch:".length)})`;
  if (kind.startsWith("intraday_alert:")) return `급락 긴급 (${kind.slice("intraday_alert:".length)})`;
  return kind;
}
const AI_DEC_LABEL: Record<string, string> = {
  approve: "승인", caution: "주의", veto: "거부",
  hold: "유지", tighten_stop: "손절 강화", exit: "청산 권고",
  execute: "진입 승인", cancel: "진입 보류",
  select: "선정 완료", hold_cash: "현금 대기",
};
const BIAS_LABEL: Record<AIBriefing["regime_bias"], string> = {
  bullish: "우호적", neutral: "중립", defensive: "방어적",
};
const LESSON_CAT_LABEL: Record<string, string> = {
  entry_filter: "진입 필터", risk_exit: "손절·청산", regime: "시장 국면", sector: "업종·집중", sizing: "비중 조절",
};
const CONF_LABEL: Record<string, string> = { low: "낮음", medium: "보통", high: "높음" };
const PROPOSAL_STATUS_LABEL: Record<ParamProposal["status"], string> = {
  pending: "검토 대기", applied: "적용됨", rejected: "기각됨", rolled_back: "되돌림", superseded: "대체됨",
};
const PARAM_LABEL: Record<string, string> = {
  sl_atr_mult: "손절 ATR 배수", sl_hard_pct: "최대 손절(%)",
  tp_atr_mult: "익절 ATR 배수", tp_hard_pct: "최대 익절(%)",
  trail_activate_pct: "트레일링 시작(%)", trail_atr_mult: "트레일링 ATR 배수",
  time_stop_days: "타임스톱(일)",
};
const SIDE_LABEL: Record<TradeOrder["side"], string> = {
  buy: "매수", sell: "매도", dividend: "배당", split: "분할",
};

function fmtDetail(detail: Record<string, unknown> | null | undefined) {
  if (!detail) return "—";
  return Object.entries(detail).map(([k, v]) => {
    if (v == null) return null;
    if (typeof v === "number") return `${k} ${Number.isInteger(v) ? v : v.toFixed(3)}`;
    return `${k} ${String(v)}`;
  }).filter(Boolean).join(", ");
}

function BracketGauge({ pos }: { pos: OpenPosition }) {
  const stop = pos.stop_px;
  const target = pos.target_px;
  const span = target - stop;
  if (!(span > 0)) {
    return <p className="hint">손절 {money(stop)}, 익절 {money(target)}</p>;
  }
  const at = (price: number) => clamp(((price - stop) / span) * 100);
  const entryAt = at(pos.entry_px);
  const closeAt = at(pos.close);
  const trailAt = pos.trailing_px != null ? at(pos.trailing_px) : null;
  const gain = pos.close >= pos.entry_px;
  const fillLeft = Math.min(entryAt, closeAt);
  const fillWidth = Math.max(1.2, Math.abs(closeAt - entryAt));

  return <div className="ap-bracket" role="img" aria-label={`손절 ${money(stop)}, 진입 ${money(pos.entry_px)}, 현재 ${money(pos.close)}, 익절 ${money(target)}`}>
    <div className="ap-bracket-track">
      <div className={`ap-bracket-span ${gain ? "up" : "down"}`} style={{ left: `${fillLeft}%`, width: `${fillWidth}%` }} />
      <span className="ap-tick entry" style={{ left: `${entryAt}%` }} title={`진입 ${money(pos.entry_px)}`} />
      {trailAt != null && <span className="ap-tick trail" style={{ left: `${trailAt}%` }} title={`트레일링 ${money(pos.trailing_px)}`} />}
      <span className={`ap-dot ${gain ? "up" : "down"}`} style={{ left: `${closeAt}%` }} title={`현재 ${money(pos.close)}`} />
    </div>
    <div className="ap-bracket-labels num">
      <span className="down">손절 {money(stop)}</span>
      <span>진입 {money(pos.entry_px)}{pos.trailing_px != null && <em className="ap-trail-label"> · 추적 {money(pos.trailing_px)}</em>}</span>
      <span className="up">익절 {money(target)}</span>
    </div>
  </div>;
}

export default function Autopilot({ onPick }: { onPick: (s: string) => void }) {
  const [data, setData] = useState<Overview>();
  const [learning, setLearning] = useState<LearningOverview>();
  const [learnNotice, setLearnNotice] = useState("");
  const [selectedId, setSelectedId] = useState<number>();
  const [detail, setDetail] = useState<BotDetail>();
  const [chartMode, setChartMode] = useState<"backtest" | "live">("backtest");
  const [subTab, setSubTab] = useState<SubTab>("queue");
  const [tradeView, setTradeView] = useState<TradeView>("backtest");
  const [symbolSort, setSymbolSort] = useState<SymbolSort>("recent");
  const [tradeSort, setTradeSort] = useState<TradeSort>("recent");
  const [chartSym, setChartSym] = useState<string>("");
  const [focusedKey, setFocusedKey] = useState<string | null>(null);
  const [chartState, setChartState] = useState<{ key: string; data?: BotChartData; error?: string; loading: boolean }>({
    key: "", loading: false,
  });
  const chartCacheRef = useRef<Map<string, BotChartData>>(new Map());
  const autoTradeBotRef = useRef<number | null>(null);
  const studioRef = useRef<HTMLElement>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);
  const theme = document.documentElement.dataset.theme ?? "dark";

  useEffect(() => {
    let active = true;
    const load = () => getJSON<Overview>("/desk/autopilot")
      .then(res => {
        if (!active) return;
        setData(res);
        setSelectedId(prev => prev && res.bots.some(b => b.id === prev) ? prev : res.bots[0]?.id);
      })
      .catch(err => { if (active) setError((err as Error).message); });
    const loadLearning = () => getJSON<LearningOverview>("/desk/autopilot/learning")
      .then(res => { if (active) setLearning(res); })
      .catch(() => { /* 학습 패널 보조 호출 실패는 본 화면을 막지 않는다 */ });
    void load();
    void loadLearning();
    const timer = window.setInterval(() => { void load(); void loadLearning(); }, 60000);
    return () => { active = false; window.clearInterval(timer); };
  }, [revision]);

  useEffect(() => {
    if (!selectedId) { setDetail(undefined); return; }
    let active = true;
    getJSON<BotDetail>(`/desk/autopilot/bots/${selectedId}`)
      .then(d => {
        if (!active) return;
        setDetail(d);
        if (autoTradeBotRef.current !== d.bot.id) {
          autoTradeBotRef.current = d.bot.id;
          const liveLen = d.live_trades?.length ?? 0;
          const btLen = d.backtest_summary?.recent_trades?.length ?? 0;
          setTradeView(liveLen > 0 ? "live" : btLen > 0 ? "backtest" : "live");
          setFocusedKey(null);
        }
      })
      .catch(err => { if (active) setError((err as Error).message); });
    return () => { active = false; };
  }, [selectedId, revision]);

  const activeTrades = useMemo<TradeRecord[]>(() => {
    if (!detail) return [];
    return tradeView === "live" ? (detail.live_trades ?? []) : (detail.backtest_summary?.recent_trades ?? []);
  }, [detail, tradeView]);

  const symbolGroups = useMemo(() => {
    const map = new Map<string, { symbol: string; trades: TradeRecord[]; pnl: number; wins: number; closed: number; open: boolean }>();
    for (const t of activeTrades) {
      let g = map.get(t.symbol);
      if (!g) {
        g = { symbol: t.symbol, trades: [], pnl: 0, wins: 0, closed: 0, open: false };
        map.set(t.symbol, g);
      }
      g.trades.push(t);
      g.pnl += t.pnl ?? 0;
      if (t.open) g.open = true;
      else {
        g.closed += 1;
        if ((t.pnl ?? 0) > 0) g.wins += 1;
      }
    }
    return [...map.values()];
  }, [activeTrades]);

  const sortedSymbolGroups = useMemo(() => {
    if (symbolSort === "recent") return symbolGroups;
    const arr = [...symbolGroups];
    arr.sort((a, b) => {
      if (symbolSort === "pnl_desc") return b.pnl - a.pnl;
      if (symbolSort === "pnl_asc") return a.pnl - b.pnl;
      if (symbolSort === "trades") return b.trades.length - a.trades.length || b.pnl - a.pnl;
      const aw = a.closed > 0 ? a.wins / a.closed : -1;
      const bw = b.closed > 0 ? b.wins / b.closed : -1;
      return bw - aw || b.pnl - a.pnl;
    });
    return arr;
  }, [symbolGroups, symbolSort]);

  const sortedAllTrades = useMemo(() => sortTrades(activeTrades, tradeSort), [activeTrades, tradeSort]);

  useEffect(() => {
    if (!symbolGroups.length) {
      setChartSym("");
      setFocusedKey(null);
      return;
    }
    if (!chartSym || !symbolGroups.some(g => g.symbol === chartSym)) {
      setChartSym((sortedSymbolGroups[0] ?? symbolGroups[0]).symbol);
      setFocusedKey(null);
    }
  }, [symbolGroups, sortedSymbolGroups, chartSym]);

  const activeGroup = useMemo(
    () => symbolGroups.find(g => g.symbol === chartSym) ?? sortedSymbolGroups[0] ?? symbolGroups[0],
    [symbolGroups, sortedSymbolGroups, chartSym],
  );
  const sortedGroupTrades = useMemo(
    () => sortTrades(activeGroup?.trades ?? [], tradeSort),
    [activeGroup, tradeSort],
  );
  const adjustedChart = tradeView === "backtest";
  const chartCacheKey = activeGroup ? `${activeGroup.symbol}:${adjustedChart ? "adj" : "raw"}` : "";

  useEffect(() => {
    if (!activeGroup || !chartCacheKey) return;
    const cached = chartCacheRef.current.get(chartCacheKey);
    if (cached) {
      setChartState({ key: chartCacheKey, data: cached, loading: false });
      return;
    }
    let active = true;
    setChartState({ key: chartCacheKey, loading: true });
    getJSON<BotChartData>(`/desk/autopilot/chart/${encodeURIComponent(activeGroup.symbol)}?adjusted=${adjustedChart}&days=820`)
      .then(res => {
        chartCacheRef.current.set(chartCacheKey, res);
        if (active) setChartState({ key: chartCacheKey, data: res, loading: false });
      })
      .catch(err => {
        if (active) setChartState({ key: chartCacheKey, error: (err as Error).message, loading: false });
      });
    return () => { active = false; };
  }, [activeGroup?.symbol, adjustedChart, chartCacheKey]);

  async function runAction(fn: () => Promise<void>) {
    setBusy(true);
    setError("");
    try { await fn(); setRevision(r => r + 1); }
    catch (err) { setError((err as Error).message); }
    finally { setBusy(false); }
  }

  function jumpToStudio(sym: string, key: string | null = null) {
    setChartSym(sym);
    setFocusedKey(key);
    studioRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  const btLines = useMemo<{ a: Point[]; b: Point[] } | null>(() => {
    if (!detail || detail.backtest_curve.length < 2) return null;
    return {
      a: detail.backtest_curve.map(([t, v]) => [t, v]),
      b: detail.backtest_curve.map(([t, , s]) => [t, s]),
    };
  }, [detail]);

  const liveLines = useMemo<{ a: Point[]; b: Point[] } | null>(() => {
    if (!detail || detail.live_marks.length < 2) return null;
    const cap = detail.bot.capital;
    return {
      a: detail.live_marks.map(m => [Date.parse(m.day) / 1000, m.equity / cap]),
      b: detail.live_marks.map(m => [Date.parse(m.day) / 1000, 1 + (m.spy_return ?? 0)]),
    };
  }, [detail]);

  const leagueMaxAbs = useMemo(() => {
    const vals = (data?.bots ?? []).map(b => Math.abs(b.live_ret ?? b.backtest_summary?.cagr ?? 0));
    return Math.max(0.1, ...vals);
  }, [data?.bots]);

  const chartData = chartState.key === chartCacheKey ? chartState.data : undefined;
  const focusedTrade = useMemo(
    () => (activeGroup?.trades ?? []).find(t => makeTradeKey(t) === focusedKey) ?? null,
    [activeGroup, focusedKey],
  );
  const detailTrade = focusedTrade ?? activeGroup?.trades[0] ?? null;

  const studioMarkers = useMemo<Marker[]>(() => {
    if (!activeGroup) return [];
    const out: Marker[] = [];
    for (const t of activeGroup.trades) {
      const et = parseDay(t.entry_day);
      if (et != null && t.entry_px != null) {
        out.push({ time: et, side: "buy", price: t.entry_px, label: `매수 $${t.entry_px.toFixed(1)}` });
      }
      if (!t.open) {
        const xt = parseDay(t.exit_day);
        if (xt != null && t.exit_px != null) {
          const shortTag = EXIT_SHORT[t.exit_kind ?? "signal"] ?? "매도";
          const pctStr = t.pnl_pct != null ? ` ${pct(t.pnl_pct, 1)}` : "";
          out.push({ time: xt, side: "sell", price: t.exit_px, ret: t.pnl_pct ?? undefined, label: `${shortTag}${pctStr}` });
        }
      }
    }
    return out;
  }, [activeGroup]);

  const studioLevels = useMemo<PriceLevel[]>(() => {
    const out: PriceLevel[] = [];
    const targetOpen = focusedTrade?.open
      ? focusedTrade
      : (!focusedTrade ? activeGroup?.trades.find(t => t.open) ?? null : null);

    if (targetOpen) {
      if (targetOpen.entry_px != null) out.push({ price: targetOpen.entry_px, label: "진입", tone: "accent" });
      if (targetOpen.stop_px != null) out.push({ price: targetOpen.stop_px, label: "손절", tone: "down" });
      if (targetOpen.trailing_px != null) out.push({ price: targetOpen.trailing_px, label: "트레일링", tone: "accent" });
      if (targetOpen.target_px != null) out.push({ price: targetOpen.target_px, label: "익절", tone: "up" });
      return out;
    }
    if (focusedTrade) {
      if (focusedTrade.entry_px != null) out.push({ price: focusedTrade.entry_px, label: "진입", tone: "accent" });
      if (focusedTrade.exit_px != null) {
        out.push({ price: focusedTrade.exit_px, label: "청산", tone: (focusedTrade.pnl ?? 0) >= 0 ? "up" : "down" });
      }
    }
    return out;
  }, [focusedTrade, activeGroup]);

  const studioFocusRange = useMemo<[number, number] | null>(() => {
    if (!focusedTrade) return null;
    const entryTs = parseDay(focusedTrade.entry_day);
    if (entryTs == null) return null;
    const lastCandleTs = chartData?.candles.length ? chartData.candles[chartData.candles.length - 1][0] : entryTs;
    const exitTs = focusedTrade.exit_day ? (parseDay(focusedTrade.exit_day) ?? lastCandleTs) : lastCandleTs;
    return [entryTs - 20 * 86400, exitTs + 20 * 86400];
  }, [focusedTrade, chartData]);

  const alert = error && <div className="banner error" role="alert">{error}
    <button className="btn" onClick={() => { setError(""); setRevision(r => r + 1); }}>다시 조회</button></div>;

  if (!data) return alert || <p role="status" className="ap-loading">완전 자동매매 현황을 불러오는 중입니다.</p>;

  const run = data.last_run;
  const ai = data.ai_status;
  const aiRatio = ai && ai.daily_limit > 0 ? clamp((ai.total_tokens / ai.daily_limit) * 100) : 0;
  const activeLines = chartMode === "live" ? liveLines : btLines;
  const exitKeys = [...new Set([
    ...Object.keys(detail?.backtest_summary?.exit_breakdown ?? {}),
    ...Object.keys(detail?.live_exit_breakdown ?? {}),
  ])];
  const maxExitAbs = Math.max(
    0.05,
    ...exitKeys.flatMap(k => [
      Math.abs(detail?.backtest_summary?.exit_breakdown?.[k]?.avg_ret ?? 0),
      Math.abs(detail?.live_exit_breakdown?.[k]?.avg_ret ?? 0),
    ]),
  );

  const aiDecisions = detail?.ai_decisions ?? [];
  const pendingProposals = learning?.proposals.filter(p => p.status === "pending").length ?? 0;
  const activePbVer = learning?.active_playbook?.version;
  const approveCount = aiDecisions.filter(d => d.kind === "entry_review" && d.decision === "approve").length;
  const vetoCount = aiDecisions.filter(d => d.kind === "entry_review" && d.decision === "veto").length;
  const watchCount = aiDecisions.filter(d => d.kind === "position_watch").length;
  const maxCandScore = Math.max(0.1, ...(detail?.top_candidates ?? []).map(c => Math.abs(c.score)));
  const crossBotOrders = data.recent_orders ?? [];
  const liveTradesCount = detail?.live_trades?.length ?? 0;
  const btTradesCount = detail?.backtest_summary?.recent_trades?.length ?? 0;
  const nonPairLiveOrders = (detail?.orders ?? []).filter(o => o.side === "dividend" || o.side === "split" || o.status === "skipped");
  const intra = data.intraday;
  const cpDone = intra?.completed_checkpoints.length ?? 0;
  const cpTotal = intra?.checkpoints.length ?? 6;

  return <section className="ap">
    <header className="ap-command">
      <div className="ap-command-left">
        <h2>완전 자동매매</h2>
        <span className={`ap-regime ${data.regime}`}>
          <i className="ap-dot-live" aria-hidden="true" />
          {REGIME_LABEL[data.regime] ?? data.regime}
        </span>
        {intra && <span className={`ap-session ${intra.market_open ? "open" : "closed"}`}>
          {intra.market_open ? "정규장 5분 감시" : "장외 · 마감 정산"}
        </span>}
        <div className="ap-meta num">
          <span>유니버스 <b>{run?.universe_size ?? "—"}</b>종목</span>
          <span>기준 거래일 <b>{run?.session_day ?? "대기"}</b></span>
          {intra && <span className="ap-cp-wrap">
            장중 AI <b>{cpDone}/{cpTotal}</b>
            <span className="ap-cp-ticks" role="img" aria-label={`장중 AI 체크포인트 ${cpDone}/${cpTotal} 완료`}>
              {intra.checkpoints.map(cp => {
                const done = intra.completed_checkpoints.includes(cp);
                const next = intra.market_open && intra.next_checkpoint === cp;
                return <i key={cp} title={`${cp} NY`} className={done ? "done" : next ? "next" : ""} />;
              })}
            </span>
            {intra.market_open && intra.next_checkpoint ? ` ${intra.next_checkpoint} NY` : ""}
          </span>}
          {run?.finished_at && <span>최근 실행 {dateTime(run.finished_at)}</span>}
        </div>
      </div>

      <div className="ap-command-right">
        {ai && <div className={`ap-token-box ${ai.enabled ? "on" : "off"}`}>
          <div className="ap-token-top">
            <span>{ai.enabled ? ai.model : "AI 비활성 (키 미설정)"}</span>
            {ai.enabled && <b className="num">{numFmt.format(ai.total_tokens)} / {numFmt.format(ai.daily_limit)}</b>}
          </div>
          {ai.enabled && <div className="ap-token-bar" aria-hidden="true"><span style={{ width: `${aiRatio}%` }} /></div>}
        </div>}
        <button className="btn" disabled={busy || data.running} onClick={() => void runAction(async () => {
          const res = await getJSON<{ overview: Overview }>("/desk/autopilot/run", { method: "POST", signal: AbortSignal.timeout(120_000) });
          setData(res.overview);
        })}>{data.running ? "점검 중…" : "지금 점검"}</button>
        <button className="btn" disabled={busy} onClick={() => void runAction(async () => {
          const res = await getJSON<{ overview: Overview }>("/desk/autopilot/backtest", { method: "POST", signal: AbortSignal.timeout(180_000) });
          setData(res.overview);
        })}>백테스트 갱신</button>
      </div>
    </header>

    {run?.error && <div className="banner error" role="alert">최근 자동 실행 오류: {run.error}</div>}
    {alert}

    <div className="ap-hero">
      <div className="ap-panel ap-league">
        <div className="ap-rule-head">
          <h3>전략 봇 비교 리그</h3>
          <span className="hint">봇마다 가상 원금 $100,000 독립 운용</span>
        </div>
        {!data.bots.length ? <p role="status" className="hint ap-pad">초기 전략 봇 생성 및 첫 백테스트·선별을 준비하고 있습니다.</p>
          : <div className="ap-league-list">
            {data.bots.map(b => {
              const bt = b.backtest_summary;
              const metricVal = b.days_elapsed >= 2 && b.live_ret != null ? b.live_ret : (bt?.cagr ?? 0);
              const barPct = clamp((Math.abs(metricVal) / leagueMaxAbs) * 100, 2, 100);
              const selected = b.id === selectedId;
              return <button key={b.id} type="button" className={`ap-bot-row${selected ? " on" : ""}`}
                aria-pressed={selected} onClick={() => setSelectedId(b.id)}>
                <div className="ap-bot-top">
                  <div className="ap-bot-name">
                    <b>{b.name}</b>
                    {b.config.use_ai && <span className="ap-tag-ai">GPT-5.4-mini</span>}
                    <span className={`ap-status ${b.status}`}>{STATUS_LABEL[b.status]}</span>
                  </div>
                  <div className="ap-bot-counts num">
                    <span>보유 {b.open_positions}/{b.config.max_positions}</span>
                    {b.pending_count > 0 && <span className="ap-pending-pill">예정 {b.pending_count}</span>}
                  </div>
                </div>
                <div className="ap-bot-metrics num">
                  <div className="ap-metric-main">
                    <small>현실 수익률</small>
                    <strong className={dirClass(b.live_ret ?? 0, 0)}>{fmtPct(b.live_ret)}</strong>
                  </div>
                  <div>
                    <small>SPY 대비</small>
                    <span className={dirClass(b.vs_spy ?? 0, 0)}>{fmtPct(b.vs_spy)}</span>
                  </div>
                  <div>
                    <small>3년 BT 연환산</small>
                    <span className={dirClass(bt?.cagr ?? 0, 0)}>{fmtPct(bt?.cagr)}</span>
                  </div>
                  <div>
                    <small>후반 1년 OOS</small>
                    <span className={dirClass(bt?.oos_ret ?? 0, 0)}>{fmtPct(bt?.oos_ret)}</span>
                  </div>
                  <div>
                    <small>MDD</small>
                    <span>{fmtPct(b.days_elapsed > 0 ? b.live_mdd : bt?.drawdown)}</span>
                  </div>
                </div>
                <div className="ap-relbar" aria-hidden="true">
                  <span className={metricVal >= 0 ? "up" : "down"} style={{ width: `${barPct}%` }} />
                </div>
              </button>;
            })}
          </div>}
      </div>

      <aside className="ap-rail">
        <div className="ap-panel">
          <div className="ap-rule-head">
            <h3>자동 매매 의사결정 흐름</h3>
            <span className="hint">{data.running ? "실행 중" : "장 마감 후 자동"}</span>
          </div>
          <ol className="ap-pipeline">
            <li>
              <span className="ap-step-num">1</span>
              <div>
                <b>시장 유니버스 1차 선별</b>
                <p>{run?.universe_size ?? "—"}종목 중 유동성·추세·변동성 조건을 통과한 상위 후보 추출</p>
              </div>
            </li>
            <li>
              <span className="ap-step-num">2</span>
              <div>
                <b>GPT-5.4-mini 뉴스·위원회 심의</b>
                <p>{ai?.enabled
                  ? `최근 기록 기준 승인 ${approveCount} · 거부 ${vetoCount} · 보유 감시 ${watchCount}`
                  : "OPENAI_API_KEY 연결 시 악재 거부(Veto) 및 포트폴리오 심의 가동"}</p>
              </div>
            </li>
            <li>
              <span className="ap-step-num">3</span>
              <div>
                <b>ATR 위험 사이징 & 다음 시가 진입</b>
                <p>거래당 허용 손실·섹터 분산(최대 2종목)·AI 확신도로 수량 자동 계산</p>
              </div>
            </li>
            <li>
              <span className="ap-step-num">4</span>
              <div>
                <b>장중 5분 감시 &amp; 6회 AI 체크포인트</b>
                <p>정규장 5분마다 실시간 체결·SL/TP/트레일링 스톱(토큰 0) 감시, 하루 6회 AI 점검 및 급락(-3%) 긴급 감시</p>
              </div>
            </li>
          </ol>
        </div>

        <div className="ap-panel ap-briefing">
          <div className="ap-rule-head">
            <h3>오늘의 AI CIO 브리핑</h3>
            {data.briefing && <span className={`ap-bias ${data.briefing.regime_bias}`}>{BIAS_LABEL[data.briefing.regime_bias]}</span>}
          </div>
          {data.briefing ? <>
            <h4 className="ap-briefing-title">{data.briefing.headline}</h4>
            <p className="ap-briefing-view">{data.briefing.market_view}</p>
            {data.briefing.key_decisions.length > 0 && <ul className="ap-brief-list">
              {data.briefing.key_decisions.map((x, i) => <li key={i}>{x}</li>)}
            </ul>}
            {data.briefing.risk_watch.length > 0 && <div className="ap-brief-risk">
              <strong>리스크 점검</strong>
              <ul>{data.briefing.risk_watch.map((x, i) => <li key={i}>{x}</li>)}</ul>
            </div>}
            <p className="ap-brief-foot">{data.briefing.bot_comparison}</p>
            <footer className="ap-source num">{data.briefing.session_day} · {data.briefing.model} · {numFmt.format(data.briefing.tokens)} 토큰</footer>
          </> : <p className="hint">첫 장 마감 정산 사이클이 완료되면 GPT-5.4-mini가 시장 국면, 5개 봇 비교, 핵심 심의 내역을 요약해 표시합니다.</p>}
        </div>
      </aside>
    </div>

    {crossBotOrders.length > 0 && <section className="ap-panel ap-recent-strip">
      <div className="ap-rule-head">
        <h3>전체 봇 최근 실시간 매매 기록</h3>
        <span className="hint num">최신 {crossBotOrders.length}건</span>
      </div>
      <div className="table-wrap"><table className="table compact">
        <thead><tr>{["체결일", "봇", "종목", "구분", "유형", "수량", "체결가", "손익", "사유"].map(h => <th scope="col" key={h}>{h}</th>)}</tr></thead>
        <tbody>{crossBotOrders.map((o, i) => <tr key={`${o.bot_id ?? i}-${o.fill_day}-${o.symbol}-${o.side}-${i}`}>
          <td>{o.fill_day}</td>
          <td>{o.bot_name ? <button type="button" className="btn ghost" onClick={() => o.bot_id && setSelectedId(o.bot_id)}>{o.bot_name}</button> : "—"}</td>
          <th scope="row"><button type="button" className="btn ghost" onClick={() => onPick(o.symbol)}>{o.symbol}</button></th>
          <td className={o.side === "buy" ? "up" : o.side === "sell" ? "down" : ""}>{SIDE_LABEL[o.side]}</td>
          <td>{o.exit_kind ? (EXIT_LABEL[o.exit_kind] ?? o.exit_kind) : (o.status === "skipped" ? "보류" : "—")}</td>
          <td className="num">{o.qty}</td>
          <td className="num">{money(o.fill_px)}</td>
          <td className={`num ${dirClass(o.pnl ?? 0, 0)}`}>{money(o.pnl)}</td>
          <td className="ap-wrap-cell">{o.reason}</td>
        </tr>)}</tbody>
      </table></div>
    </section>}

    {detail && <div className="ap-panel ap-desk">
      <div className="ap-desk-head">
        <div>
          <h3>{detail.bot.name}</h3>
          <p className="hint">{detail.bot.description}</p>
        </div>
        <div className="ap-actions">
          <span className={`ap-status ${detail.bot.status}`}>{STATUS_LABEL[detail.bot.status]}</span>
          {detail.bot.status === "active"
            ? <button className="btn" disabled={busy} onClick={() => void runAction(async () => {
              const updated = await getJSON<BotDetail>(`/desk/autopilot/bots/${detail.bot.id}/status`, {
                method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ status: "paused" }),
              });
              setDetail(updated);
            })}>일시정지</button>
            : <button className="btn primary" disabled={busy} onClick={() => void runAction(async () => {
              const updated = await getJSON<BotDetail>(`/desk/autopilot/bots/${detail.bot.id}/status`, {
                method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ status: "active" }),
              });
              setDetail(updated);
            })}>운용 재개</button>}
        </div>
      </div>

      {detail.bot.halt_reason && <div className="banner error" role="alert">킬스위치 정지: {detail.bot.halt_reason}</div>}
      {detail.bot.warning && <div className="banner" role="status">{detail.bot.warning}</div>}

      <div className="ap-chips num">
        <span>최대 {detail.bot.config.max_positions}종목 (섹터당 {detail.bot.config.max_per_sector})</span>
        <span>위험 {detail.bot.config.risk_per_trade_pct}% / 비중 한도 {detail.bot.config.max_weight_pct}%</span>
        <span>손절 ATR×{detail.bot.config.sl_atr_mult} (최대 -{detail.bot.config.sl_hard_pct}%)</span>
        <span>익절 ATR×{detail.bot.config.tp_atr_mult} (최대 +{detail.bot.config.tp_hard_pct}%)</span>
        <span>트레일링 +{detail.bot.config.trail_activate_pct}% 이후 ATR×{detail.bot.config.trail_atr_mult}</span>
        <span>타임스톱 {detail.bot.config.time_stop_days}일 (&lt;{detail.bot.config.time_stop_min_ret}%)</span>
        {detail.bot.config.max_drawdown_pct != null && <span>킬스위치 MDD -{detail.bot.config.max_drawdown_pct}%</span>}
      </div>

      <div className="ap-kpis num">
        <div className="ap-kpi">
          <span className="ap-kpi-label">현실 총자산 · 수익률</span>
          <strong className={dirClass(detail.bot.live_ret ?? 0, 0)}>{fmtPct(detail.bot.live_ret)}</strong>
          <small>{money(detail.bot.equity)} (현금 {money(detail.bot.cash)})</small>
          <small>SPY 대비 {fmtPct(detail.bot.vs_spy)} / {detail.bot.days_elapsed}거래일</small>
        </div>
        <div className="ap-kpi">
          <span className="ap-kpi-label">3년 백테스트 기대치</span>
          <strong className={dirClass(detail.backtest_summary?.cagr ?? 0, 0)}>{fmtPct(detail.backtest_summary?.cagr)}</strong>
          <small>후반 1년 OOS {fmtPct(detail.backtest_summary?.oos_ret)} (초과 {fmtPct(detail.backtest_summary?.oos_excess)})</small>
          <small>{detail.bot.key === "ai_hybrid_leader" ? "계량 기준선 · AI 심의는 현실부터 반영" : `샤프 ${detail.backtest_summary?.sharpe?.toFixed(2) ?? "—"} / ${detail.backtest_summary?.universe_size ?? "—"}종목`}</small>
        </div>
        <div className="ap-kpi">
          <span className="ap-kpi-label">최대 낙폭 (MDD)</span>
          <strong className={dirClass(detail.bot.live_mdd ?? 0, 0)}>{fmtPct(detail.bot.live_mdd)}</strong>
          <small>백테스트 MDD {fmtPct(detail.backtest_summary?.drawdown)}</small>
          <small>킬스위치 한도 {detail.bot.config.max_drawdown_pct != null ? `-${detail.bot.config.max_drawdown_pct}%` : "없음"}</small>
        </div>
        <div className="ap-kpi">
          <span className="ap-kpi-label">거래 품질 (청산 기준)</span>
          <strong>{detail.backtest_summary?.win_rate != null ? pct(detail.backtest_summary.win_rate, 1, false) : "—"}</strong>
          <small>손익비 {detail.backtest_summary?.profit_factor?.toFixed(2) ?? "—"} ({detail.backtest_summary?.closed_trades ?? 0}건)</small>
          <small>평균 {fmtPct(detail.backtest_summary?.avg_win_pct, 1)} / {fmtPct(detail.backtest_summary?.avg_loss_pct, 1)}</small>
        </div>
      </div>

      <section className="ap-studio" ref={studioRef} aria-label="종목별 매매 차트 및 거래 손익">
        <div className="ap-rule-head">
          <h4>종목별 매매 차트 &amp; 거래 손익</h4>
          <div className="ap-seg" role="group" aria-label="매매 기록 구분">
            <button type="button" aria-pressed={tradeView === "live"} onClick={() => { setTradeView("live"); setFocusedKey(null); }}>
              실시간 매매 ({liveTradesCount}건)
            </button>
            <button type="button" aria-pressed={tradeView === "backtest"} onClick={() => { setTradeView("backtest"); setFocusedKey(null); }}>
              3년 백테스트 ({btTradesCount}건)
            </button>
          </div>
        </div>

        {!sortedSymbolGroups.length ? <p className="hint ap-pad">
          {tradeView === "live"
            ? "실시간 체결은 봇 등록 이후 다음 미국 정규장 시가(09:30 NY)부터 자동 기록됩니다. 오른쪽 '3년 백테스트'를 눌러 매매 타점과 손익을 미리 확인하세요."
            : "백테스트 매매 기록이 아직 없습니다. 상단 '백테스트 갱신'을 누르면 종목별 매수·매도 타점과 손익이 생성됩니다."}
        </p> : <>
          <div className="ap-sort-bar">
            <span className="hint num">총 {sortedSymbolGroups.length}종목</span>
            <div className="ap-sort-pills" role="group" aria-label="종목 정렬">
              {SYMBOL_SORTS.map(([key, label]) => (
                <button key={key} type="button" aria-pressed={symbolSort === key} onClick={() => setSymbolSort(key)}>
                  {label}
                </button>
              ))}
            </div>
          </div>
          <div className="ap-sym-strip" role="group" aria-label="매매 종목 선택">
            {sortedSymbolGroups.map(g => {
              const selected = g.symbol === activeGroup?.symbol;
              return <button key={g.symbol} type="button" className={`ap-sym-chip${selected ? " on" : ""}`}
                aria-pressed={selected} onClick={() => { setChartSym(g.symbol); setFocusedKey(null); }}>
                <span className="ap-sym-chip-top">
                  <b>{g.symbol}</b>
                  <small>{g.open ? "보유" : `${g.trades.length}건`}</small>
                </span>
                <span className={`num ap-sym-chip-pnl ${dirClass(g.pnl, 0)}`}>{signedMoney(g.pnl)}</span>
              </button>;
            })}
          </div>

          {activeGroup && <div className="ap-studio-grid">
            <div className="ap-studio-chart">
              <div className="ap-chart-bar">
                <div className="ap-chart-title">
                  <strong>{activeGroup.symbol}</strong>
                  <span className={`num ap-chart-pnl ${dirClass(activeGroup.pnl, 0)}`}>{signedMoney(activeGroup.pnl)}</span>
                  <span className="hint num">
                    {activeGroup.closed > 0
                      ? `청산 ${activeGroup.closed}건 · 승률 ${pct(activeGroup.wins / activeGroup.closed, 0, false)}`
                      : `보유 ${activeGroup.trades.length}건`}
                  </span>
                </div>
                <div className="ap-chart-tools">
                  <span className="ap-ma-legend"><i className="ma50" />50일 <i className="ma200" />200일</span>
                  {focusedTrade && <button type="button" className="btn ghost" onClick={() => setFocusedKey(null)}>전체 기간 보기</button>}
                  <button type="button" className="btn ghost" onClick={() => onPick(activeGroup.symbol)}>종목 상세 ↗</button>
                </div>
              </div>

              {chartData && chartData.candles.length > 0 ? <>
                <PriceChart
                  candles={chartData.candles}
                  sma50={chartData.sma50}
                  sma200={chartData.sma200}
                  markers={studioMarkers}
                  levels={studioLevels}
                  focusRange={studioFocusRange}
                  theme={theme}
                  tradeLabels
                  height={380}
                />
                {!chartData.adjusted && <p className="ap-chart-note">무조정 실제 체결가 기준 캔들 · 기준일 {chartData.as_of}</p>}
              </> : <div className="ap-chart-empty" role="status">
                {chartState.loading ? `${activeGroup.symbol} 일봉 차트를 불러오는 중…` : (chartState.error || `${activeGroup.symbol} 차트 데이터가 없습니다.`)}
              </div>}

              {detailTrade && <div className="ap-trade-detail">
                <div>
                  <span className="ap-td-label">매수 진입</span>
                  <strong className="num">{detailTrade.entry_day ?? "—"} · {money(detailTrade.entry_px)}</strong>
                  <small>{detailTrade.qty}주{detailTrade.entry_reason ? ` · ${detailTrade.entry_reason}` : ""}</small>
                </div>
                <div>
                  <span className="ap-td-label">{detailTrade.open ? "현재 평가" : "매도 청산"}</span>
                  <strong className="num">
                    {detailTrade.open ? `보유 중 · ${money(detailTrade.exit_px)}` : `${detailTrade.exit_day ?? "—"} · ${money(detailTrade.exit_px)}`}
                  </strong>
                  <small>
                    {detailTrade.open ? "실시간 브래킷 감시 중" : `${EXIT_LABEL[detailTrade.exit_kind ?? "signal"] ?? detailTrade.exit_kind} · ${detailTrade.exit_reason}`}
                  </small>
                </div>
                <div className="ap-td-pnl num">
                  <span className="ap-td-label">{detailTrade.open ? "미실현 손익" : "실현 손익"}</span>
                  <strong className={dirClass(detailTrade.pnl ?? 0, 0)}>
                    {signedMoney(detailTrade.pnl)} ({fmtPct(detailTrade.pnl_pct, 1)})
                  </strong>
                  <small>{detailTrade.hold_days}일 보유 · 수수료 {money(detailTrade.fee)}</small>
                </div>
              </div>}
            </div>

            <div className="ap-studio-trades">
              <div className="ap-trades-head">
                <div>
                  <b>{activeGroup.symbol} 매매 기록</b>
                  <span className="hint num"> {sortedGroupTrades.length}건 · 클릭 시 확대</span>
                </div>
                <select className="ap-sort-select" aria-label="매매 기록 정렬" value={tradeSort}
                  onChange={e => setTradeSort(e.target.value as TradeSort)}>
                  {TRADE_SORTS.map(([key, label]) => <option key={key} value={key}>{label}</option>)}
                </select>
              </div>
              <div className="ap-trade-list">
                {sortedGroupTrades.map((t, idx) => {
                  const key = makeTradeKey(t);
                  const selected = focusedKey === key;
                  const badgeCls = t.open ? "open" : (t.exit_kind === "tp" || t.exit_kind === "trailing" ? "win" : t.exit_kind === "sl" ? "loss" : "neutral");
                  return <button key={`${key}-${idx}`} type="button" className={`ap-trade-row${selected ? " on" : ""}`}
                    aria-pressed={selected} onClick={() => setFocusedKey(selected ? null : key)}>
                    <div className="ap-tr-top">
                      <span className="num ap-tr-dates">{t.entry_day ?? "—"} → {t.open ? "보유중" : (t.exit_day ?? "—")}</span>
                      <span className={`ap-exit-badge ${badgeCls}`}>
                        {t.open ? "보유중" : (EXIT_LABEL[t.exit_kind ?? "signal"] ?? t.exit_kind)}
                      </span>
                    </div>
                    <div className="ap-tr-mid">
                      <span className="num ap-tr-px">
                        {money(t.entry_px)} → {money(t.exit_px)} · {t.qty}주 · {t.hold_days}일
                      </span>
                      <div className="num ap-tr-pnl">
                        <strong className={dirClass(t.pnl ?? 0, 0)}>{signedMoney(t.pnl)}</strong>
                        <small className={dirClass(t.pnl_pct ?? 0, 0)}>{fmtPct(t.pnl_pct, 1)}</small>
                      </div>
                    </div>
                    <p className="ap-tr-reason">{t.open ? t.entry_reason : (t.exit_reason || t.entry_reason)}</p>
                  </button>;
                })}
              </div>
            </div>
          </div>}

          <details className="ap-all-trades">
            <summary>전체 종목 매매 기록 표 ({sortedAllTrades.length}건)</summary>
            <div className="table-wrap"><table className="table compact">
              <thead><tr>{["종목", "매수일", "매도일", "유형", "수량", "진입가", "청산/현재가", "보유일", "수수료", "손익($)", "수익률", "사유"].map(h => <th scope="col" key={h}>{h}</th>)}</tr></thead>
              <tbody>{sortedAllTrades.map((t, idx) => {
                const key = makeTradeKey(t);
                return <tr key={`${key}-${idx}`} className="ap-click-row" onClick={() => jumpToStudio(t.symbol, key)}>
                  <th scope="row"><button type="button" className="btn ghost" onClick={e => { e.stopPropagation(); jumpToStudio(t.symbol, key); }}>{t.symbol}</button></th>
                  <td className="num">{t.entry_day ?? "—"}</td>
                  <td className="num">{t.open ? "보유중" : (t.exit_day ?? "—")}</td>
                  <td>{t.open ? "보유중" : (EXIT_LABEL[t.exit_kind ?? "signal"] ?? t.exit_kind)}</td>
                  <td className="num">{t.qty}</td>
                  <td className="num">{money(t.entry_px)}</td>
                  <td className="num">{money(t.exit_px)}</td>
                  <td className="num">{t.hold_days}일</td>
                  <td className="num">{money(t.fee)}</td>
                  <td className={`num ${dirClass(t.pnl ?? 0, 0)}`}>{signedMoney(t.pnl)}</td>
                  <td className={`num ${dirClass(t.pnl_pct ?? 0, 0)}`}>{fmtPct(t.pnl_pct, 1)}</td>
                  <td className="ap-wrap-cell">{t.open ? t.entry_reason : (t.exit_reason || t.entry_reason)}</td>
                </tr>;
              })}</tbody>
            </table></div>
            {tradeView === "live" && nonPairLiveOrders.length > 0 && <div className="table-wrap"><table className="table compact">
              <caption>배당 · 액면분할 · 보류 기록</caption>
              <thead><tr>{["거래일", "종목", "구분", "수량", "가격", "금액/손익", "사유"].map(h => <th scope="col" key={h}>{h}</th>)}</tr></thead>
              <tbody>{nonPairLiveOrders.map((o, i) => <tr key={o.id ?? i}>
                <td className="num">{o.fill_day}</td>
                <th scope="row">{o.symbol}</th>
                <td>{o.status === "skipped" ? "보류" : SIDE_LABEL[o.side]}</td>
                <td className="num">{o.qty}</td>
                <td className="num">{money(o.fill_px ?? o.open_px)}</td>
                <td className={`num ${dirClass(o.pnl ?? 0, 0)}`}>{money(o.pnl)}</td>
                <td className="ap-wrap-cell">{o.reason}</td>
              </tr>)}</tbody>
            </table></div>}
          </details>
        </>}
      </section>

      <div className="ap-viz-pair">
        <div className="ap-viz-chart">
          <div className="ap-rule-head">
            <h4>누적 수익 비교</h4>
            <div className="ap-seg" role="group" aria-label="차트 기간 선택">
              <button type="button" aria-pressed={chartMode === "backtest"} onClick={() => setChartMode("backtest")}>3년 백테스트</button>
              <button type="button" aria-pressed={chartMode === "live"} onClick={() => setChartMode("live")}>현실 검증</button>
            </div>
          </div>
          {activeLines
            ? <EquityChart a={activeLines.a} b={activeLines.b} aLabel={detail.bot.name} bLabel="SPY" theme={theme} />
            : <div className="ap-chart-empty" role="status">
              {chartMode === "live" ? "실시간 정산이 2거래일 이상 쌓이면 현실 검증 곡선이 그려집니다." : "백테스트 곡선을 계산하는 중입니다."}
            </div>}
          <footer className="ap-source">자료: 확정 일봉 기준(조정가 백테스트, 무조정가+배당·분할 현실 원장). 편도 수수료·슬리피지 각 5bp.</footer>
        </div>

        <div className="ap-viz-exits">
          <div className="ap-rule-head">
            <h4>청산 사유별 수익 기여</h4>
            <span className="hint">평균 수익률</span>
          </div>
          {exitKeys.length ? <div className="ap-exit-list">
            {exitKeys.map(k => {
              const b = detail.backtest_summary?.exit_breakdown?.[k];
              const l = detail.live_exit_breakdown?.[k];
              const avg = l?.avg_ret ?? b?.avg_ret ?? 0;
              const width = clamp((Math.abs(avg) / maxExitAbs) * 50, 2, 50);
              return <div key={k} className="ap-exit-row num">
                <div className="ap-exit-top">
                  <b>{EXIT_LABEL[k] ?? k}</b>
                  <span className="ap-exit-meta">
                    BT {b?.n ?? 0}건 ({b ? fmtPct(b.avg_ret, 1) : "—"}) · 현실 {l?.n ?? 0}건 ({l ? fmtPct(l.avg_ret, 1) : "—"})
                  </span>
                </div>
                <div className="ap-divbar" aria-hidden="true">
                  <span className="mid" />
                  <span className={`fill ${avg >= 0 ? "up" : "down"}`}
                    style={avg >= 0 ? { left: "50%", width: `${width}%` } : { right: "50%", width: `${width}%` }} />
                </div>
              </div>;
            })}
          </div> : <p className="hint ap-pad">청산 이력이 쌓이면 TP·SL·트레일링·타임스톱 기여도가 표시됩니다.</p>}
        </div>
      </div>

      <section className="ap-positions">
        <div className="ap-rule-head">
          <h4>현재 보유 포지션 &amp; 브래킷 범위</h4>
          <span className="hint num">{detail.positions.length} / {detail.bot.config.max_positions}종목</span>
        </div>
        {detail.positions.length ? <div className="ap-pos-list">
          {detail.positions.map(p => <article key={p.symbol} className="ap-pos-row">
            <div className="ap-pos-info">
              <div className="ap-pos-title">
                <button type="button" className="ap-sym-btn" onClick={() => {
                  if (tradeView !== "live" && liveTradesCount > 0) setTradeView("live");
                  jumpToStudio(p.symbol, null);
                }}>{p.symbol}</button>
                <span className="hint">{p.sector}</span>
                <span className="hint num">{p.qty}주 · {p.hold_days}/{p.time_stop_days}일</span>
                <button type="button" className="btn ghost ap-pos-link" onClick={() => onPick(p.symbol)}>종목 분석 ↗</button>
              </div>
              <p className="ap-pos-reason">{p.entry_reason || "자동 선정 진입"}</p>
            </div>
            <BracketGauge pos={p} />
            <div className="ap-pos-pnl num">
              <strong className={dirClass(p.unrealized, 0)}>{fmtPct(p.unrealized_pct)}</strong>
              <span className={dirClass(p.unrealized, 0)}>{money(p.unrealized)}</span>
              <small>현재 {money(p.close)}</small>
            </div>
          </article>)}
        </div> : <p className="hint ap-pad">현재 보유 중인 포지션이 없습니다. 다음 장 마감 후 선별 조건을 통과한 종목이 자동 편입됩니다.</p>}
      </section>

      <div className="ap-subtabs" role="tablist" aria-label="자동매매 상세 기록">
        <button role="tab" aria-selected={subTab === "queue"} onClick={() => setSubTab("queue")}>
          예정 주문 · 오늘의 자동 후보 <span className="num">{detail.pending_orders.length + detail.top_candidates.length}</span>
        </button>
        <button role="tab" aria-selected={subTab === "ai"} onClick={() => setSubTab("ai")}>
          AI 심의 · 거부 · 감시 <span className="num">{aiDecisions.length}</span>
        </button>
        <button role="tab" aria-selected={subTab === "learn"} onClick={() => setSubTab("learn")}>
          학습 · 전략 개선{" "}
          <span className="num">
            {pendingProposals > 0 ? `제안 ${pendingProposals}` : activePbVer ? `v${activePbVer}` : "준비"}
          </span>
        </button>
      </div>

      {subTab === "queue" && <div className="ap-subpanel">
        {detail.pending_orders.length > 0 && <div className="table-wrap"><table className="table compact">
          <caption>다음 정규장 시가 예정 주문</caption>
          <thead><tr><th>종목</th><th>구분</th><th>신호일</th><th>유형</th><th>사유</th></tr></thead>
          <tbody>{detail.pending_orders.map((o, i) => <tr key={i}>
            <th scope="row"><button type="button" className="btn ghost" onClick={() => onPick(o.symbol)}>{o.symbol}</button></th>
            <td className={o.side === "buy" ? "up" : "down"}>{o.side === "buy" ? "매수" : "매도"}</td>
            <td>{o.signal_day}</td><td>{o.exit_kind ? (EXIT_LABEL[o.exit_kind] ?? o.exit_kind) : "신규 진입"}</td>
            <td className="ap-wrap-cell">{o.reason}</td>
          </tr>)}</tbody>
        </table></div>}

        {detail.top_candidates.length > 0 ? <div className="table-wrap"><table className="table compact">
          <caption>오늘의 자동 선별 상위 후보 (Top 10)</caption>
          <thead><tr><th>순위</th><th>종목</th><th>업종</th><th>선별 점수</th><th>종가</th><th>ATR(14)</th><th>세부 근거</th></tr></thead>
          <tbody>{detail.top_candidates.map((c, idx) => <tr key={c.symbol}>
            <td>{idx + 1}</td>
            <th scope="row"><button type="button" className="btn ghost" onClick={() => onPick(c.symbol)}>{c.symbol}</button></th>
            <td>{c.sector}</td>
            <td className="ap-score-cell">
              <b>{c.score.toFixed(3)}</b>
              <span className="ap-mini-bar" aria-hidden="true"><i style={{ width: `${clamp((Math.abs(c.score) / maxCandScore) * 100, 6, 100)}%` }} /></span>
            </td>
            <td>{money(c.price)}</td><td>{money(c.atr)}</td>
            <td className="ap-wrap-cell">{fmtDetail(c.detail)}</td>
          </tr>)}</tbody>
        </table></div> : <p className="hint ap-pad">첫 장 마감 정산 후 오늘의 자동 선별 상위 후보가 표시됩니다.</p>}
      </div>}

      {subTab === "ai" && <div className="ap-subpanel">
        {aiDecisions.length ? <div className="table-wrap"><table className="table compact">
          <caption>GPT-5.4-mini 심의 · 거부(Veto) · 보유 감시 기록</caption>
          <thead><tr><th>거래일</th><th>종목</th><th>구분</th><th>판정</th><th>확신도</th><th>손절 강화</th><th>근거 · 리스크 · 철회 조건</th></tr></thead>
          <tbody>{aiDecisions.map(d => {
            const p = d.payload;
            const flags = Array.isArray(p.risk_flags) ? (p.risk_flags as string[]).join(", ") : "";
            const text = String(p.thesis || p.reason || p.rationale || p.catalyst || "—");
            const inv = p.invalidation ? ` / 철회: ${String(p.invalidation)}` : "";
            const sel = Array.isArray(p.selected_symbols) && p.selected_symbols.length > 0 ? `선정: ${(p.selected_symbols as string[]).join(", ")} / ` : "";
            return <tr key={d.id}>
              <td>{d.session_day}</td>
              <th scope="row">{d.symbol === "__PORTFOLIO__" ? "포트폴리오" : <button type="button" className="btn ghost" onClick={() => onPick(d.symbol)}>{d.symbol}</button>}</th>
              <td>{formatAiKind(d.kind)}</td>
              <td><span className={`ap-ai-dec ${d.decision}`}>{AI_DEC_LABEL[d.decision] ?? d.decision}</span></td>
              <td>{d.conviction != null ? pct(d.conviction, 0, false) : "—"}</td>
              <td>{d.sl_tighten ? "적용" : "—"}</td>
              <td className="ap-wrap-cell">{sel}{text}{flags && ` [${flags}]`}{inv}</td>
            </tr>;
          })}</tbody>
        </table></div> : <p className="hint ap-pad">이 봇의 AI 심의 기록이 아직 없습니다. `AI 하이브리드 모멘텀` 봇은 장 마감 후 자동 심의를 실행합니다.</p>}
      </div>}

      {subTab === "learn" && <div className="ap-subpanel ap-learn">
        {learnNotice && <div className="ap-learn-notice" role="status">{learnNotice}</div>}

        <section className="ap-learn-sec">
          <div className="ap-rule-head">
            <div>
              <h4>AI 판단 사후 적중률 &amp; 복기 지표</h4>
              <span className="hint num">
                {learning ? `청산 ${learning.ai_scorecard.closed_trades}/${learning.gates.playbook_min_closed}건 · 5일 채점 ${learning.ai_scorecard.scored_5d_total}/${learning.gates.playbook_min_scored}건 · 20일 채점 ${learning.ai_scorecard.scored_20d_total}건` : "지표 불러오는 중…"}
              </span>
            </div>
          </div>
          {learning && <>
            <div className="ap-learn-kpis num">
              <div>
                <small>승인(Approve) 5일 평균</small>
                <strong className={dirClass(learning.ai_scorecard.by_decision.approve?.avg_5d ?? 0, 0)}>
                  {fmtPct(learning.ai_scorecard.by_decision.approve?.avg_5d)}
                </strong>
                <span>채점 {learning.ai_scorecard.by_decision.approve?.scored_5d ?? 0}/{learning.ai_scorecard.by_decision.approve?.n ?? 0}건</span>
              </div>
              <div>
                <small>거부(Veto) 5일 평균</small>
                <strong className={dirClass(learning.ai_scorecard.by_decision.veto?.avg_5d ?? 0, 0)}>
                  {fmtPct(learning.ai_scorecard.by_decision.veto?.avg_5d)}
                </strong>
                <span>채점 {learning.ai_scorecard.by_decision.veto?.scored_5d ?? 0}/{learning.ai_scorecard.by_decision.veto?.n ?? 0}건</span>
              </div>
              <div>
                <small>승인 − 거부 스프레드</small>
                <strong className={dirClass(learning.ai_scorecard.approve_vs_veto_spread_5d ?? 0, 0)}>
                  {fmtPct(learning.ai_scorecard.approve_vs_veto_spread_5d)}
                </strong>
                <span>5거래일 기준</span>
              </div>
              <div>
                <small>거부 방어율 (5일 하락)</small>
                <strong>{fmtPct(learning.ai_scorecard.veto_saved_rate_5d, 1)}</strong>
                <span>veto·cancel 적중</span>
              </div>
              <div>
                <small>실전 청산 승률</small>
                <strong>{fmtPct(learning.ai_scorecard.live_win_rate, 1)}</strong>
                <span>청산 {learning.ai_scorecard.closed_trades}건 · 평균 {fmtPct(learning.ai_scorecard.live_avg_ret, 1)}</span>
              </div>
            </div>
            {learning.ai_scorecard.recent_evaluated.length > 0 && <details className="ap-all-trades">
              <summary>최근 AI 판정 사후 채점표 ({learning.ai_scorecard.recent_evaluated.length}건)</summary>
              <div className="table-wrap"><table className="table compact">
                <thead><tr><th>거래일</th><th>종목</th><th>구분</th><th>판정</th><th>5일 수익률</th><th>20일 수익률</th><th>근거</th></tr></thead>
                <tbody>{learning.ai_scorecard.recent_evaluated.map((ev, i) => <tr key={`${ev.day}-${ev.symbol}-${ev.kind}-${i}`}>
                  <td className="num">{ev.day}</td>
                  <th scope="row"><button type="button" className="btn ghost" onClick={() => onPick(ev.symbol)}>{ev.symbol}</button></th>
                  <td>{formatAiKind(ev.kind)}</td>
                  <td><span className={`ap-ai-dec ${ev.decision}`}>{AI_DEC_LABEL[ev.decision] ?? ev.decision}</span></td>
                  <td className={`num ${dirClass(ev.ret_5d ?? 0, 0)}`}>{fmtPct(ev.ret_5d)}</td>
                  <td className={`num ${dirClass(ev.ret_20d ?? 0, 0)}`}>{fmtPct(ev.ret_20d)}</td>
                  <td className="ap-wrap-cell">{ev.reason || "—"}</td>
                </tr>)}</tbody>
              </table></div>
            </details>}
          </>}
        </section>

        <section className="ap-learn-sec">
          <div className="ap-rule-head">
            <div>
              <h4>AI 운용 교훈 (Playbook) {learning?.active_playbook && <span className="ap-tag-ai num">v{learning.active_playbook.version}</span>}</h4>
              <span className="hint">
                {learning?.active_playbook
                  ? `${learning.active_playbook.as_of} 갱신 · 청산 ${learning.active_playbook.sample_closed}건 / 채점 ${learning.active_playbook.sample_decisions}건 반영 · 이후 심의에 자동 주입`
                  : "표본 조건(청산 3건 또는 5일 채점 5건) 충족 시 주 1회 자동 생성되며, 버튼으로 수동 복기도 가능합니다."}
              </span>
            </div>
            <button type="button" className="btn" disabled={busy} onClick={() => void runAction(async () => {
              setLearnNotice("");
              const res = await getJSON<{ result: { updated: boolean; reason?: string }; learning: LearningOverview }>(
                "/desk/autopilot/learning/review", { method: "POST", signal: AbortSignal.timeout(90_000) },
              );
              setLearning(res.learning);
              setLearnNotice(res.result.updated ? "새 AI 운용 교훈 버전을 생성해 이후 심의에 반영합니다." : (res.result.reason ?? "갱신 건너뜀"));
            })}>지금 복기·교훈 갱신</button>
          </div>
          {learning?.active_playbook ? <>
            <p className="ap-pb-summary">{learning.active_playbook.summary}</p>
            <div className="ap-lesson-grid">
              {learning.active_playbook.lessons.map((l, idx) => <article key={idx} className="ap-lesson-card">
                <div className="ap-lesson-top">
                  <span className="ap-cat-pill">{LESSON_CAT_LABEL[l.category] ?? l.category}</span>
                  <span className={`ap-conf ${l.confidence}`}>신뢰도 {CONF_LABEL[l.confidence] ?? l.confidence}</span>
                </div>
                <p className="ap-lesson-rule">{l.rule}</p>
                <small className="ap-lesson-ev">{l.evidence}</small>
              </article>)}
            </div>
            {learning.playbook_history.length > 1 && <details className="ap-all-trades">
              <summary>교훈 버전 이력 ({learning.playbook_history.length}건)</summary>
              <div className="table-wrap"><table className="table compact">
                <thead><tr><th>버전</th><th>기준일</th><th>표본(청산/채점)</th><th>규칙 수</th><th>요약</th></tr></thead>
                <tbody>{learning.playbook_history.map(h => <tr key={h.version}>
                  <td className="num">v{h.version}</td>
                  <td className="num">{h.as_of}</td>
                  <td className="num">{h.sample_closed} / {h.sample_decisions}</td>
                  <td className="num">{h.lessons.length}</td>
                  <td className="ap-wrap-cell">{h.summary}</td>
                </tr>)}</tbody>
              </table></div>
            </details>}
          </> : <p className="hint ap-pad">아직 저장된 운용 교훈이 없습니다.</p>}
        </section>

        <section className="ap-learn-sec">
          <div className="ap-rule-head">
            <div>
              <h4>계량 봇 파라미터 개선 제안 (OOS 검증)</h4>
              <span className="hint num">
                {learning
                  ? `자동 탐색: 실전 ${learning.gates.proposal_min_live_days}거래일+ · 게이트: 청산 ${learning.gates.proposal_min_trades}건+ · 샤프 +${learning.gates.proposal_min_sharpe_gain} · OOS +${(learning.gates.proposal_min_oos_gain * 100).toFixed(1)}%p · MDD 악화 ≤ ${(learning.gates.proposal_max_mdd_worse * 100).toFixed(1)}%p`
                  : ""}
              </span>
            </div>
            <button type="button" className="btn" disabled={busy} onClick={() => void runAction(async () => {
              setLearnNotice("");
              const res = await getJSON<{ result: { evaluated: number; created: number; reason?: string }; learning: LearningOverview }>(
                "/desk/autopilot/learning/propose", { method: "POST", signal: AbortSignal.timeout(180_000) },
              );
              setLearning(res.learning);
              setLearnNotice(
                res.result.created > 0
                  ? `검증 게이트 통과 개선안 ${res.result.created}건을 제안 목록에 추가했습니다.`
                  : (res.result.reason ?? `계량 봇 ${res.result.evaluated}개를 탐색했으나 게이트를 통과한 개선안이 없습니다.`),
              );
            })}>개선 후보 탐색</button>
          </div>
          {learning && learning.proposals.length > 0 ? <div className="ap-prop-list">
            {learning.proposals.map(p => {
              const botName = data.bots.find(b => b.id === p.bot_id)?.name ?? p.bot_key;
              return <article key={p.id} className={`ap-prop-card ${p.status}`}>
                <div className="ap-prop-top">
                  <div>
                    <b>{botName}</b>
                    <span className={`ap-prop-status ${p.status}`}>{PROPOSAL_STATUS_LABEL[p.status]}</span>
                    <span className="hint num"> {p.as_of} · 실전 {p.live_days}거래일</span>
                  </div>
                  <div className="ap-prop-actions">
                    {p.status === "pending" && <>
                      <button type="button" className="btn" disabled={busy} onClick={() => void runAction(async () => {
                        const res = await getJSON<{ learning: LearningOverview; overview: Overview }>(
                          `/desk/autopilot/proposals/${p.id}/apply`, { method: "POST" },
                        );
                        setLearning(res.learning);
                        setData(res.overview);
                        setLearnNotice(`${botName}에 제안 #${p.id} 설정을 적용했습니다.`);
                      })}>적용</button>
                      <button type="button" className="btn ghost" disabled={busy} onClick={() => void runAction(async () => {
                        const res = await getJSON<{ learning: LearningOverview }>(
                          `/desk/autopilot/proposals/${p.id}/reject`, { method: "POST" },
                        );
                        setLearning(res.learning);
                        setLearnNotice(`제안 #${p.id}을 기각했습니다.`);
                      })}>기각</button>
                    </>}
                    {p.status === "applied" && <button type="button" className="btn ghost" disabled={busy} onClick={() => void runAction(async () => {
                      const res = await getJSON<{ learning: LearningOverview; overview: Overview }>(
                        `/desk/autopilot/proposals/${p.id}/rollback`, { method: "POST" },
                      );
                      setLearning(res.learning);
                      setData(res.overview);
                      setLearnNotice(`${botName} 설정을 제안 #${p.id} 적용 전으로 되돌렸습니다.`);
                    })}>원래 설정으로 되돌리기</button>}
                  </div>
                </div>
                <p className="ap-prop-rationale">{p.rationale}</p>
                <div className="ap-prop-body num">
                  <div className="ap-diff-list">
                    {Object.entries(p.diff).map(([k, v]) => <span key={k} className="ap-diff-chip">
                      {PARAM_LABEL[k] ?? k}: {String(v.before)} → <b>{String(v.after)}</b>
                    </span>)}
                  </div>
                  <div className="ap-prop-metrics">
                    <span>샤프 {p.base_metrics.sharpe?.toFixed(2) ?? "—"} → <b>{p.proposed_metrics.sharpe?.toFixed(2) ?? "—"}</b></span>
                    <span>OOS {fmtPct(p.base_metrics.oos_ret, 1)} → <b>{fmtPct(p.proposed_metrics.oos_ret, 1)}</b></span>
                    <span>MDD {fmtPct(p.base_metrics.drawdown, 1)} → <b>{fmtPct(p.proposed_metrics.drawdown, 1)}</b></span>
                    <span>승률 {fmtPct(p.base_metrics.win_rate, 1)} → <b>{fmtPct(p.proposed_metrics.win_rate, 1)}</b></span>
                  </div>
                </div>
              </article>;
            })}
          </div> : <p className="hint ap-pad">아직 생성된 파라미터 개선 제안이 없습니다. 게이트를 통과한 개선안이 생기면 여기에 표시됩니다.</p>}
        </section>
      </div>}
    </div>}
  </section>;
}
