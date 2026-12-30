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
    scale: Math.max(0, ...settled.map(a => Math.abs(a.live_ret))) || 1,
  };
}
