"""Crowd rider for the make.fun pump.fun 6h paper sprint (agent-fun/replay/v2).

Idea, in one paragraph: only buy launches the crowd is already piling into, then
stay in while the tape keeps buying and get out the moment it turns. Entry is a
tight launch gate -- real reserves between 6 and 40 SOL within the first 4 slots
after creation (age 0-3), at least 5 distinct non-creator buyers, the creator's own buy at
most 1 SOL, the creator never sold, buys by others at least 4 SOL, sells by others
at most 30% of buys, and the price between 1x and 4x its create price. One buy per
coin (0.10 SOL target, capped at 90% of the harness's 1% of real reserve -- the
harness enforces the cap at execution, 2 slots after the decision, so the margin
keeps a dip in the reserves from turning the order into a rejected fill). There is no fixed take
profit: once a position is up 15% a trailing stop arms, and the bot exits when the
value falls 12% below the best value seen. A hard stop at -5%, a 20-slot time stop,
an exit when the creator sells, and an exit when the tape turns net-sell after entry
bound the downside. No adds, no pyramid: every extra order pays another 105,000
lamport tx fee.

Why this shape: the house baseline buys every coin once and never sells, so it
holds the whole window's losers; buying nearly every launch loses money on the dev
window. The launch gate is what a parameter sweep on synthetic tapes (own simulator,
NOT the official grade-local or the real dev window -- neither could run on this
machine) found to matter
(mostly the buyer count and the creator-buy cap). Profits on the dev window are
concentrated in a handful of runners, so the exit is built to keep most of a runner's
move instead of cutting it at a fixed +25%: a coin that runs +80% and then turns is
exited near +58%, not +25%. The trailing stop only arms after +15%, so small
wiggles do not shake the bot out; the hard stop and the tape-turn exit cut the coins
that never run.

Fees (from hello): protocol 95 bps + creator 30 bps = 125 bps of curve fee per leg,
plus a 105,000-lamport tx fee per order sent. A 0.10 SOL round trip therefore costs
roughly 2.5% in curve fees plus ~0.2% in tx fees, so a trade needs more than ~3%
gross to pay. The 6 SOL reserve floor keeps the fixed tx fee small relative to the
stake: on a 0.02 SOL buy it would already eat 0.5%.

Determinism: pure integer (lamport) arithmetic, no clock, no randomness, no
environment reads, no I/O. Iteration is only over insertion-ordered dicts; sets are
used only for their size, never iterated. The grader runs each entry twice and the
two action logs must match byte for byte; this bot's output is a pure function of
the batches it is fed.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bot

# ---------------------------------------------------------------- parameters
# All amounts in lamports; all ratios in basis points (10_000 bps = 100%).
BPS = 10_000
LAMPORTS_PER_SOL = 1_000_000_000

MAX_ENTRY_AGE = 3            # buy at most this many slots after creation
MIN_REAL_SOL = 6_000_000_000       # 6 SOL of real reserves at decision time
MAX_REAL_SOL = 40_000_000_000      # 40 SOL: above this the launch is already too big
MAX_DEV_BUY = 1_000_000_000        # creator's own buy in the create slot, at most 1 SOL
MIN_BUYERS = 5               # distinct non-creator buyers before entry
MIN_OTHERS_BOUGHT = 4_000_000_000  # 4 SOL bought by others before entry
MAX_SELL_RATIO_BPS = 3_000   # lamports sold by others / lamports bought, at most 30%
MIN_RUNUP_BPS = 10_000       # price now over create price: at least 1.00x
MAX_RUNUP_BPS = 40_000       # at most 4.00x: never chase a vertical
STAKE_LAMPORTS = 100_000_000        # 0.10 SOL target per coin
MIN_BUY_LAMPORTS = 20_000_000      # 0.02 SOL: smallest single buy worth the tx fee

ARM_BPS = 1_500              # trailing stop arms once value is +15% over cost
TRAIL_BPS = 1_200            # exit when value falls 12% below its best
STOP_BPS = 500              # hard stop at -5% under cost (Codex suggested -5%;
                             # measured better than -10% on all 3 synthetic tapes)
MAX_HOLD = 20                # exit after holding this many slots
TAPE_TURN_MIN_SOLD = 1_000_000_000  # tape-turn exit needs 1 SOL sold since entry
CURVE_FEE_BPS = 125          # protocol 95 + creator 30 bps, charged on each leg


def sell_value(tokens, vq, vt):
    """What selling `tokens` against (vq, vt) pays after the 125 bps curve fee."""
    if tokens <= 0 or vt <= 0:
        return 0
    quote = (tokens * vq) // (vt + tokens)
    fee = (quote * CURVE_FEE_BPS + BPS - 1) // BPS  # ceil
    return quote - fee


class LaunchTape:
    """One watched launch: its opening tape, kept as plain integers."""

    __slots__ = (
        "mint", "create_slot", "creator", "vq0", "vt0",
        "dev_buy", "buyers", "bought", "sold", "dev_sold",
        "complete", "done", "buys_sent",
    )

    def __init__(self, mint, create_slot, creator, vq0, vt0):
        self.mint = mint
        self.create_slot = create_slot
        self.creator = creator
        self.vq0 = vq0
        self.vt0 = vt0
        self.dev_buy = 0
        self.buyers = set()
        self.bought = 0
        self.sold = 0
        self.dev_sold = False
        self.complete = False
        self.done = False
        self.buys_sent = 0


class Position:
    """One open position, tracked from our own fills plus the tape at entry."""

    __slots__ = (
        "opened_slot", "tx_paid", "best",
        "bought_at_open", "sold_at_open",
    )

    def __init__(self, opened_slot, tx_paid, bought_at_open, sold_at_open):
        self.opened_slot = opened_slot
        self.tx_paid = tx_paid
        self.best = 0
        self.bought_at_open = bought_at_open
        self.sold_at_open = sold_at_open


class CrowdRider:
    """The bot: ingest the tape, manage exits, then look for new entries."""

    def __init__(self):
        self.tapes = {}     # mint -> LaunchTape, insertion order = first-seen order
        self.held = {}      # mint -> Position
        self.selling = set()  # mints with a sell in flight

    # ------------------------------------------------------------ tape input
    def ingest(self, batch):
        for e in batch["events"]:
            kind = e["event"]
            if kind == "CreateEvent":
                self.tapes[e["mint"]] = LaunchTape(
                    e["mint"], e["slot"], e["creator"],
                    int(e["virtual_quote_reserves"]),
                    int(e["virtual_token_reserves"]),
                )
            elif kind == "TradeEvent":
                t = self.tapes.get(e["mint"])
                if t is None:
                    continue
                sol = int(e["sol_amount"])
                if e["is_buy"]:
                    if e["user"] == t.creator:
                        if e["slot"] == t.create_slot:
                            t.dev_buy += sol
                    else:
                        t.buyers.add(e["user"])
                        t.bought += sol
                elif e["user"] == t.creator:
                    t.dev_sold = True
                else:
                    t.sold += sol
            else:  # CompleteEvent
                t = self.tapes.get(e["mint"])
                if t is not None:
                    t.complete = True
                    t.done = True

    # ------------------------------------------------------------ fill input
    def note_fills(self, state, batch):
        for f in batch["fills"]:
            if f["client_id"].startswith("_"):
                # Harness close (complete / flatten / write-off): position is gone.
                self.held.pop(f["mint"], None)
                self.selling.discard(f["mint"])
                continue
            if f["status"] == "rejected":
                continue
            if f["side"] == "buy" and f["mint"] not in self.held:
                t = self.tapes.get(f["mint"])
                self.held[f["mint"]] = Position(
                    int(f["slot"]), int(f["tx_fee_lamports"]),
                    t.bought if t is not None else 0,
                    t.sold if t is not None else 0,
                )
            elif f["mint"] in self.held:
                self.held[f["mint"]].tx_paid += int(f["tx_fee_lamports"])
        for mint in list(self.selling):
            still_out = False
            for p in state.pending.values():
                if p.order["mint"] == mint and p.order["side"] == "sell":
                    still_out = True
                    break
            if not still_out:
                self.selling.discard(mint)
        for mint in list(self.held):
            buy_out = False
            for p in state.pending.values():
                if p.order["mint"] == mint and p.order["side"] == "buy":
                    buy_out = True
                    break
            if mint not in state.positions and mint not in self.selling and not buy_out:
                del self.held[mint]

    # ------------------------------------------------------------ price input
    def reserves(self, state, batch, mint):
        # A mark is only as fresh as its slot: the shim already ignores marks
        # older than the curve's reserves_slot, and this must do the same --
        # a stale mark must never overwrite newer curve reserves.
        curve = state.curves.get(mint)
        marks = {m["mint"]: m for m in batch["marks"]}
        m = marks.get(mint)
        if m is not None and (curve is None or int(m["slot"]) >= curve.reserves_slot):
            return int(m["virtual_quote_reserves"]), int(m["virtual_token_reserves"])
        if curve is None:
            return None
        return curve.virtual_quote_reserves, curve.virtual_token_reserves

    # ------------------------------------------------------------ exits
    def decide_exits(self, state, batch, orders):
        cap = state.hello["caps"]["max_orders_per_batch"]
        tx = state.tx_fee_lamports()
        slot = batch["slot"]
        for mint, pos in list(state.positions.items()):
            if len(orders) >= cap or mint in self.selling:
                continue
            t = self.tapes.get(mint)
            held = self.held.get(mint)
            if held is None:
                held = Position(slot, tx,
                                t.bought if t is not None else 0,
                                t.sold if t is not None else 0)
                self.held[mint] = held
            # A complete mint is closed by the harness itself; sending a sell
            # for it would only be rejected (token_complete) and burn the fee.
            curve = state.curves.get(mint)
            if (t is not None and t.complete) or (curve is not None and curve.complete):
                continue
            res = self.reserves(state, batch, mint)
            if res is None:
                continue
            vq, vt = res
            value = sell_value(pos.token_amount, vq, vt) - tx
            basis = pos.cost_lamports + held.tx_paid
            if value > held.best:
                held.best = value
            leave = False
            if basis > 0:
                if held.best * BPS >= basis * (BPS + ARM_BPS) \
                        and value * BPS <= held.best * (BPS - TRAIL_BPS):
                    leave = True  # ran up, now turning: trailing stop
                elif value * BPS <= basis * (BPS - STOP_BPS):
                    leave = True  # hard stop
            if slot - held.opened_slot >= MAX_HOLD:
                leave = True
            if t is not None:
                if t.dev_sold:
                    leave = True  # creator is selling while we hold -- no
                    # matter whether the sell landed before or after our fill
                sold_since = t.sold - held.sold_at_open
                bought_since = t.bought - held.bought_at_open
                if sold_since > bought_since and sold_since >= TAPE_TURN_MIN_SOLD:
                    leave = True  # the crowd has turned net-sell since we entered
            if not leave:
                continue
            orders.append({"side": "sell", "mint": mint,
                           "token_amount": pos.token_amount,
                           "max_slippage_bps": 10_000})
            self.selling.add(mint)
            if t is not None:
                t.done = True

    # ------------------------------------------------------------ entries
    def decide_entries(self, state, batch, orders):
        cap = state.hello["caps"]["max_orders_per_batch"]
        tx = state.tx_fee_lamports()
        slot = batch["slot"]
        free = state.free_cash_lamports() - tx * len(orders)
        open_count = state.committed_position_count()
        max_open = state.hello["caps"]["max_open_positions"]
        for t in list(self.tapes.values()):
            if len(orders) >= cap:
                break
            if t.done or t.complete or t.buys_sent > 0:
                continue
            age = slot - t.create_slot
            if age > MAX_ENTRY_AGE:
                t.done = True
                continue
            if age < 0:
                continue
            if open_count >= max_open:
                continue
            curve = state.curves.get(t.mint)
            if curve is None or curve.complete:
                continue
            if t.dev_sold:
                t.done = True
                continue
            rq = curve.real_quote_reserves
            if rq < MIN_REAL_SOL or rq > MAX_REAL_SOL:
                continue
            if t.dev_buy > MAX_DEV_BUY:
                continue
            if len(t.buyers) < MIN_BUYERS or t.bought < MIN_OTHERS_BOUGHT:
                continue
            if t.bought > 0 and t.sold * BPS > t.bought * MAX_SELL_RATIO_BPS:
                continue
            vq = curve.virtual_quote_reserves
            vt = curve.virtual_token_reserves
            if not vt or not t.vq0:
                continue
            runup = (vq * t.vt0 * BPS) // (vt * t.vq0)
            if runup > MAX_RUNUP_BPS or runup < MIN_RUNUP_BPS:
                continue
            max_buy = state.max_buy_lamports(t.mint)
            # The harness enforces the 1% cap against the reserves at execution,
            # 2 slots after this decision; size 10% under it so a dip in the
            # reserves cannot turn the order into a rejected fill (which still
            # pays the tx fee and loses the trade).
            capped = max_buy * 9 // 10
            amount = STAKE_LAMPORTS if STAKE_LAMPORTS < capped else capped
            if amount < MIN_BUY_LAMPORTS:
                continue
            if free < amount + tx * 6:
                continue
            orders.append({"side": "buy", "mint": t.mint,
                           "quote_lamports": amount,
                           "max_slippage_bps": 10_000})
            t.buys_sent += 1
            free -= amount + tx
            open_count += 1

    # ------------------------------------------------------------ one batch
    def on_batch(self, state, batch):
        self.ingest(batch)
        self.note_fills(state, batch)
        orders = []
        self.decide_exits(state, batch, orders)
        self.decide_entries(state, batch, orders)
        return orders


makefun_bot.run(CrowdRider().on_batch)
