# Autopilot Progressive Learning & Strategy Improvement Design

- **Date:** 2026-12-23
- **Status:** Approved

## Intent and Why
The 5 `autopilot` bots accumulate execution history (`stock.autopilot_order`, `stock.autopilot_mark`) and AI deliberation logs (`stock.autopilot_ai_decision`), yet every decision currently uses static rules or stateless per-day prompts. We want accumulated data to gradually improve future decisions without overfitting small early samples (currently 3 trading days, 7 closed sells) or destroying pure-quant benchmarks.

## Approaches Considered
1. **A — AI review & playbook memory only**: Score past AI decisions and closed trades into versioned lessons injected into `ai_hybrid_leader` prompts. Pure quant bots remain untouched.
2. **A + B (Selected) — AI playbook memory + OOS-gated quant parameter proposals**: Combine Approach A with periodic bounded parameter searches for pure quant bots that surface `pending` proposals only after strict out-of-sample (OOS), Sharpe, and MDD gates pass, requiring one-click approval (with rollback).
3. **C — Unsupervised full auto-mutation**: Automatically mutate quant bot parameters without human approval. Rejected because it breaks benchmark comparability and amplifies early-sample noise.

## Goals, Non-Goals, and Anti-Goals
- **Goals:**
  - Deterministically score past `ai_hybrid_leader` entry/open-gate decisions (`approve`/`execute`, `caution`, `veto`/`cancel`) using strictly causal forward 5d and 20d returns plus closed live trade breakdowns.
  - Synthesize versioned, concise structured lessons (`stock.autopilot_ai_playbook`, max 8 rules) once sample/cadence gates are met, and inject them into `ai_hybrid_leader` prompts without overriding hard current risk facts.
  - Periodically evaluate a bounded neighborhood of stop-loss, take-profit, trailing, and time-stop settings for pure quant bots and record `pending` proposals (`stock.autopilot_param_proposal`) with diff, metrics comparison, apply, reject, and rollback controls.
- **Non-Goals:**
  - Rewriting strategy entry formulas or adding new ML libraries.
  - Mutating `ai_hybrid_leader`'s core rules via quant parameter proposals.
- **Anti-Goals:**
  - Using future prices in scoring (forward return stays `None` until the session exists).
  - Running `load_universe()` on every 5-minute tick when no bot is eligible for proposal evaluation.
  - Silently overwriting live quant bot configs without explicit user approval.

## Data Model & Safety Gates
- **`stock.autopilot_ai_playbook`**: Versioned playbook (`version`, `bot_key`, `as_of`, `sample_closed`, `sample_decisions`, `summary`, `lessons`, `scorecard`, `model`, `tokens`, `created_at`).
  - Scheduled gate: `closed_trades >= 3` or `scored_5d_total >= 5`, cadence `7` days (with new closed trades or `>= 3` new scored decisions). Manual trigger allows `>= 1` closed trade or scored decision.
- **`stock.autopilot_param_proposal`**: Proposal lifecycle (`pending` -> `applied` / `rejected` / `superseded`, `applied` -> `rolled_back`).
  - Scheduled gate: pure quant bot (`not use_ai`), `live_days >= 20`, cadence `7` days.
  - Promotion gate: `closed_trades >= 20`, `sharpe >= base.sharpe + 0.08`, `oos_ret >= base.oos_ret + 0.015`, `drawdown >= base.drawdown - 0.01`.
  - Parameter bounds: `sl_atr_mult [1.5, 4.0]`, `sl_hard_pct [4.0, 14.0]`, `tp_atr_mult [2.5, 8.0]`, `tp_hard_pct [10.0, 40.0]`, `trail_activate_pct [3.0, 14.0]`, `trail_atr_mult [1.4, 3.5]`, `time_stop_days [10, 90]`.

## API & UI Surfaces
- `GET /desk/autopilot/learning` — Read-only snapshot of AI scorecard, active playbook, history, proposals, and gates.
- `POST /desk/autopilot/learning/review` — Trigger manual AI playbook review.
- `POST /desk/autopilot/learning/propose` — Trigger manual quant parameter candidate evaluation.
- `POST /desk/autopilot/proposals/{id}/apply|reject|rollback` — Manage proposal lifecycle.
- Dashboard `Autopilot` 3rd subtab **`학습 · 전략 개선`**: AI post-hoc accuracy metrics, playbook viewer/history, and quant parameter proposal cards.
