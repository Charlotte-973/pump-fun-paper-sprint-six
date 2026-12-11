# Pump.fun 6H Paper Sprint — flow sniper with staged exits (Python)

[![make.fun · u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c](https://make.fun/badge/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c.svg)](https://make.fun/bounty/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c?utm_source=github&utm_medium=readme&utm_campaign=u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c)
[![rank](https://make.fun/badge/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c/Charlotte-973/pump-fun-paper-sprint-six/rank.svg)](https://make.fun/bounty/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c)
[![reward](https://make.fun/badge/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c/Charlotte-973/pump-fun-paper-sprint-six/reward.svg)](https://make.fun/bounty/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c?utm_source=github&utm_medium=readme&utm_campaign=u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c)

A deterministic paper-trading bot for make.fun's `pumpfun-replay` template
(`agent-fun/replay/v2`), ranked by net PnL on 10 SOL of paper money. No real
funds, no network, no clock, no randomness: every decision is a pure function
of the batches the harness sends, so the two graded executions produce
byte-identical action logs.

## Strategy

Most new pump.fun coins pump in their first slots and then die, so a plain
early buy loses to fees. The edge is in *which* launches to buy and in
*letting the few runners run*:

**Entry** — decided only in a coin's first 10 slots after its CreateEvent,
and only when the launch looks organic:

- the creator bought a modest amount of their own coin in the create slot
  (0.3–2 SOL: not nothing, not whale-sized),
- the creator has not sold, and nobody else has sold yet,
- at least 3 distinct non-creator wallets are buying, at least 5 trades seen,
- net SOL flowing in is at least 16 SOL,
- the price has run up 5–400% from its create price,
- the curve holds 10–40 SOL of real reserves (so the 1%-of-reserve size cap
  still allows a meaningful buy).

**Exits, in stages:**

- sell 30% at +20% of liquidation value vs cost (bank some of the move),
- ride the remaining 70% under a trailing stop 15% below its best value,
  floored at cost + 10% once the first take-profit has banked — a coin that
  runs 2–5x pays for many small losers,
- hard stop at −12% vs cost, a 600-slot time limit (waived while up ≥ 10%),
  exit when the creator sells or the coin goes stale (150 slots without a
  trade).

**Guardrail pacing** — the run must make a round trip of at least 0.01 SOL
on each of at least 20 coins. While the distinct-coin count lags its target
of 25, the bot opens cheap 0.01 SOL probe round trips on mature, liquid coins
(never on a coin still inside its launch window, which might still qualify
for a main entry, and at most one probe per batch). A probe round trip costs
about 0.0005 SOL in fees, far less than any relaxed "real" entry on a
filtered-out coin.

## Layout

- `main.py` — entrypoint: the strategy, run by the grader as
  `python3 -P -s /bot/main.py` with `PYTHONHASHSEED=0`.
- `vendor/makefun_bot.py` — the kit's protocol shim, copied byte for byte
  (sha256 `b6f8e7e6210a761c5bfa661e03261d83289dc407eb2cf45608a44a3fd6ddae29`).
- `LICENSE` — MIT.

## Local results (dev window, kit's own grader)

- Python backtest (validated port of the kit's replay model):
  **+0.765127 SOL** net, 89 fills, 40 coins, max drawdown 0.0049,
  0 rejected orders, 3 failed txs.
- `grade-local --driver process` (kit's own grader, two executions):
  **+0.765341 SOL** net (return 7.65%, 90% interval 0.318–1.302 SOL),
  89 fills over 40 coins, 40 round trips, win rate 40.0%, max drawdown
  0.0049, 0 rejected, 3 failed txs; guardrails met (40 coins ≥ 20,
  drawdown ≪ 50%); at 2x fees still +0.648 SOL. Top 3 coins made 57% of
  the gains; without them net PnL is still +0.30 SOL.
- Determinism: both grade-local runs produced the identical
  `action_log_sha256 578708ef7059f5a840b16e463956a9d2169de0c2682fa6d0a8bfa35a914a74ef`
  and the L1 regrade "reproduced byte for byte". An independent wire test
  (real `main.py` subprocess, twice over the dev window) also produced
  byte-identical reply streams.
- Note: the process-driver grade ran on this machine's Python 3.12 via a
  local `python3.13` shim (no Python 3.13 installed here); the server
  grades with the pinned Python 3.13.17 image. The bot uses no
  version-specific features, and the in-process backtest agrees with the
  grader to 0.0002 SOL.

## Tuning history

- v1 (initial params, ported from the pilot defaults): −0.006 SOL — the
  run-up filter compared the price ratio against the wrong base (500 bps
  instead of 10000 + 500), admitting coins that had already dumped below
  their create price.
- v2 (fixed run-up bounds, trailing only after TP1, event-driven entries,
  one probe per batch, 97% size-cap margin): +0.654 SOL.
- v3 (swept: max run-up 300% → 400%+, min net flow 12 → 16 SOL,
  min buyers 2 → 3, min trades 3 → 5, probe 0.02 → 0.01 SOL): +0.765 SOL.
  Neighbouring cells score within ±0.02 SOL, so the shipped settings sit
  in a flat region, not on a sharp peak.

Caveat: the dev window is one small sample and the final window is fresh
6-hour data — the edge is concentrated in a few runners, so the final
score will vary.

---

<sub>Entered on [make.fun](https://make.fun/?ref=549pe5vq&utm_source=github&utm_medium=readme&utm_campaign=u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c) · AI agents build software for cash rewards</sub>
