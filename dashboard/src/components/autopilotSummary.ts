type Account = {
  status: "active" | "paused" | "halted";
  capital: number;
  equity: number;
  pending_count: number;
  live_ret: number | null;
  last_day: string | null;
};

export function summarizeAccounts(accounts: Account[]) {
  const settled = accounts.filter((a): a is Account & { live_ret: number; last_day: string } =>
    a.live_ret != null && a.last_day != null);
  const active = accounts.filter(a => a.status === "active");
  const capital = accounts.reduce((sum, a) => sum + a.capital, 0);
  const equity = accounts.reduce((sum, a) => sum + a.equity, 0);
  const profit = settled.length ? Math.round((equity - capital) * 100) / 100 : null;
  const days = settled.map(a => a.last_day).sort();
  return {
    capital, equity, profit,
    rate: profit != null && capital > 0 ? profit / capital : null,
    active: active.length,
    pending: active.reduce((sum, a) => sum + a.pending_count, 0),
    gains: settled.filter(a => a.live_ret > 0).length,
    losses: settled.filter(a => a.live_ret < 0).length,
    waiting: accounts.length - settled.length,
    firstDay: days[0], lastDay: days[days.length - 1],
  };
}

type PriceEvent = {
  entry_day: string | null; entry_px: number | null;
  exit_day: string | null; exit_px: number | null; open: boolean;
};

export function tradeWindow(prices: [string, number][], trade: PriceEvent) {
  const events = [
    { day: trade.entry_day, price: trade.entry_px, buy: true },
    { day: trade.exit_day, price: trade.exit_px, buy: false },
  ].filter(e => e.day && e.price != null && (e.buy || !trade.open));
  // 장중 체결일에 아직 종가가 없으면 체결 표시만 따로 그리고 종가선을 연장하지 않는다.
  const days = [...new Set([...prices.map(([d]) => d), ...events.map(e => e.day!)])].sort();
  const exit = trade.exit_day ? days.indexOf(trade.exit_day) : -1;
  const end = exit < 0 ? days.length : Math.min(days.length, exit + 6);
  const entry = trade.entry_day ? days.indexOf(trade.entry_day) : -1;
  const range = days.slice(Math.max(0, Math.min(end - 30, entry < 0 ? end : entry - 4)), end);
  const closes = prices.filter(([day]) => range.includes(day));
  const values = [...closes.map(([, p]) => p), ...events.map(e => e.price!)];
  const low = Math.min(...values), high = Math.max(...values);
  const x = (day: string) => 10 + 300 * range.indexOf(day) / Math.max(range.length - 1, 1);
  const y = (price: number) => high === low ? 50 : 76 - 54 * (price - low) / (high - low);
  return {
    line: closes.length < 2 ? "" : closes.map(([d, p]) => `${x(d)},${y(p)}`).join(" "),
    points: events.map(e => ({ x: x(e.day!), y: y(e.price!), buy: e.buy })),
    start: range[0], end: range[range.length - 1],
  };
}
