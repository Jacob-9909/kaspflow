import assert from "node:assert/strict";
import test from "node:test";
import { summarizeAccounts } from "../src/components/autopilotSummary.ts";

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
