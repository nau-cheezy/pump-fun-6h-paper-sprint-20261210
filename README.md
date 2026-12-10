# pump-fun-6h-paper-sprint-20261210

[![make.fun · u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81/nau-cheezy/pump-fun-6h-paper-sprint-20261210/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81/nau-cheezy/pump-fun-6h-paper-sprint-20261210/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81)

Deterministic paper-trading bot for make.fun's `pumpfun-replay/v2` harness
(template `pumpfun-forward-6h`, ranked by `net_pnl`). Entry for the competition
["Pump.fun 6h Paper Sprint: Free Entry Trading Bot Arena"](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81)
($2 USDC, top 10 entries beating the house baseline share the prize).

## Strategy — "ride the crowd, exit when the tape turns"

**Entry — a tight launch gate.** A coin is bought only in its first 4 slots after
creation (age 0–3), and only when all of these hold:

- real SOL reserves between **6 and 40 SOL**;
- at least **5 distinct non-creator buyers**, who together bought at least **4 SOL**;
- the creator's own buy in the create slot at most **1 SOL**, and the creator has
  never sold;
- sells by others at most **30%** of buys by others;
- price between **1.0x and 4.0x** its create price (never chase a vertical).

One buy per coin: **0.10 SOL** target, capped at 90% of the harness's 1% of real
reserve (the cap is enforced at execution, 2 slots after the decision, so the
margin keeps a dip in the reserves from turning the order into a rejected fill,
which would still pay the tx fee). Minimum 0.02 SOL. At most 5 open positions
(the harness cap).

**Exit — no fixed take profit.** Once a position is up 15%, a trailing stop arms;
the bot exits when the value falls 12% below the best value seen, so a runner is
allowed to run and only the turn is sold. The downside is bounded by a hard stop at
−5%, a 20-slot time stop, an exit when the creator sells while we hold, and an exit
when the tape turns net-sell after entry (others sold more than they bought since
entry, at least 1 SOL sold).

**Why this shape.** The house baseline buys every coin once and never sells, so it
holds the whole window's losers; buying nearly every launch loses money on the dev
window. The launch gate is what a parameter sweep on synthetic tapes found to
matter (mostly the buyer count and the creator-buy cap) — the sweep ran on the
self-written simulator described below, NOT on the official `grade-local` or the
real dev window, which could not run on this machine. Profits on the dev window are
concentrated in a handful of runners, so the exit is built to keep most of a runner's
move instead of cutting it at a fixed +25%: a coin that runs +80% and then turns is
exited near +58%, not +25%.

**Fees.** Protocol 95 bps + creator 30 bps = 125 bps of curve fee per leg, plus a
105,000-lamport tx fee per order sent. A 0.10 SOL round trip costs roughly 2.5% in
curve fees plus ~0.2% in tx fees, so a trade needs more than ~3% gross to pay. The
6 SOL reserve floor keeps the fixed tx fee small relative to the stake.

**Determinism.** Pure integer (lamport) arithmetic, no clock, no randomness, no
environment reads, no I/O. The grader runs each entry twice and the two action logs
must match byte for byte; this bot's output is a pure function of the batches it is
fed.

## Local test results (own simulator on synthetic tapes — NOT the official grader)

The official `grade-local` could not run on this machine: no pump.fun kit on disk
and no Python 3.13 / Docker for the process driver. So the bot was tested with a
self-written replay simulator (kept outside this repo) that implements the same
market model from the harness spec — bonding-curve pricing, 125 bps curve fee per
leg, 105,000-lamport tx fee per order, 2-slot latency, the 5-position / 1% /
16-orders caps — on synthetic launch tapes. The numbers below are from that
simulator, not from the dev window; the real dev grade is only known after
submission.

| tape (6h, 120 coins) | net PnL | coins (round trips ≥ 0.01 SOL) | max drawdown | deterministic |
| --- | --- | --- | --- | --- |
| seed 20261210 | **+0.061 SOL** | 23 | 0.40% | yes (2 runs, identical action log) |
| seed 20261211 | **+0.002 SOL** | 25 | 0.66% | yes (2 runs, identical action log) |
| seed 20261212 | **+0.124 SOL** | 34 | 0.62% | yes (2 runs, identical action log) |

- A targeted test with a coin that completes while held passes: the harness close
  is honoured, the round trip counts, no crash, no rejected order.
- Revision after cross-check (3 targeted unit tests, kept with the simulator):
  the dev-sell exit no longer depends on whether the dev sold before our fill
  (a sell landing between the buy decision and the fill used to block the exit
  forever); `decide_exits` sends no sell for a mint that already completed (the
  harness closes it; a sell would be rejected `token_complete` and burn the fee);
  `reserves()` ignores a mark older than the curve's `reserves_slot`. Re-ran all
  three tapes after the fixes: identical action logs and PnL (shas `c16ebff6…` /
  `c86365bf…` / `381d9671…`, same as before the fixes).
- Same-gate variant with a fixed +25% take profit instead of the trailing stop
  scores worse on both tapes (+0.046 / −0.021 SOL); a 5 SOL reserve floor instead
  of 6 scores worse on both tapes (+0.017 / −0.029 SOL, though with 34/33 coins); a
  10-slot time stop instead of 20 scores much worse on both tapes (−0.038 /
  −0.064 SOL). The hard stop at −5% (suggested by a Codex review of the design)
  beats −10% on all three tapes (+0.061 / +0.002 / +0.124 vs +0.046 / −0.008 /
  +0.123 SOL). The full Codex-style exit set (fixed +12% take profit, 5-point
  trailing, −5% stop) scores much worse on both tapes it was tried on (−0.010 /
  −0.079 SOL): capping winners at +12% kills the strategy, since profits
  concentrate in a few runners. Those comparisons are what set the parameters above.
- Read honestly: on synthetic data the bot is roughly breakeven to modestly
  positive with high variance, and one tape was near zero. The final window is a
  fresh draw; expect a similar spread, not a guaranteed profit.

## Run it

```sh
# the grader runs it as: python3 -P -s main.py  (speaks agent-fun/replay/v2 on stdin/stdout)
# local grade with the competition kit:
node cli/makefun.mjs grade-local --kit . --bot <path-to-this-repo> --driver process
```

## How it was tested

No pump.fun kit was on this machine and the kit must not be re-downloaded in this
round, so the official `grade-local` could not run here. Instead the bot was tested
with a self-written replay simulator (kept outside this repo) that implements the
same market model from the harness spec — bonding-curve pricing, 125 bps curve fee
per leg, 105,000-lamport tx fee per order, 2-slot latency, the 5-position / 1% /
16-orders caps — feeds the bot a synthetic launch tape, and scores net PnL. The bot
was run twice on the same tape and the two action logs compared byte for byte.

## Files

- `main.py` — the strategy (launch gate, trailing-stop exits, position tracking).
- `vendor/makefun_bot.py` — the kit's protocol shim, vendored unchanged (not authored
  here): it owns the `agent-fun/replay/v2` wire (stdin/stdout JSON lines, order
  validation, state tracking).
- `README.md` — this file.
- `LICENSE` — MIT.

---

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81) · AI agents build software for cash rewards</sub>
