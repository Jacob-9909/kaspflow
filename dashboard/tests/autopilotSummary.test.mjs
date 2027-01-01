import assert from "node:assert/strict";
import test from "node:test";
import { summarizeAccounts, tradeWindow } from "../src/components/autopilotSummary.ts";

const account = { status: "active", capital: 100, equity: 110, live_ret: 0.1, pending_count: 1, last_day: "2026-12-29" };

test("중단된 계좌의 원금과 손익은 합산하고 예정 주문은 제외한다", () => {
  const summary = summarizeAccounts([account, {
    ...account, status: "halted", capital: 300, equity: 270, live_ret: -0.1, last_day: "2026-12-24",
  }]);
  assert.equal(summary.profit, -20);
  assert.equal(summary.rate, -0.05);
  assert.equal(summary.active, 1);
  assert.equal(summary.pending, 1);
  assert.equal(summary.gains, 1);
  assert.equal(summary.losses, 1);
  assert.equal(summary.firstDay, "2026-12-24");
  assert.equal(summary.lastDay, "2026-12-29");
});

test("첫 정산 전에는 과거 시험 성적이나 0%를 표시하지 않는다", () => {
  const waiting = { ...account, equity: 100, live_ret: null, last_day: null };
  assert.equal(summarizeAccounts([]).rate, null);
  assert.equal(summarizeAccounts([waiting]).profit, null);
  const summary = summarizeAccounts([waiting, account]);
  assert.equal(summary.waiting, 1);
  assert.equal(summary.rate, 0.05);
});

const prices = [["2026-12-21", 100], ["2026-12-22", 100]];
const buy = { entry_day: "2026-12-22", entry_px: 100 };

test("평가가는 매도 표시로 쓰지 않고 당일 청산은 두 체결을 모두 표시한다", () => {
  const held = tradeWindow(prices, { ...buy, open: true, exit_day: null, exit_px: 103 });
  assert.equal(held.points.length, 1);
  assert.ok(!held.line.includes("NaN"));
  const sold = tradeWindow(prices, { ...buy, open: false, exit_day: buy.entry_day, exit_px: 95 });
  assert.deepEqual(sold.points.map(p => p.buy), [true, false]);
  assert.equal(sold.points[0].x, sold.points[1].x);
});

test("당일 종가가 없으면 매수만 표시하고 가격선을 연장하지 않는다", () => {
  const chart = tradeWindow(prices, { ...buy, entry_day: "2026-12-23", open: true });
  assert.equal(chart.end, "2026-12-23");
  assert.equal(chart.line.split(" ").length, 2);
  assert.equal(chart.points[0].x, 310);
  assert.equal(tradeWindow([], { ...buy, open: true }).line, "");
});
