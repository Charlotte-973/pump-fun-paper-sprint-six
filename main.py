"""Pump.fun paper sprint bot (Python): flow sniper with staged exits.

Plays make.fun's ``pumpfun-replay`` template (protocol agent-fun/replay/v2) on
10 SOL of paper money. A deterministic function of the batches the harness
sends: no clock, no randomness, no I/O, no network, standard library only.
Iteration order is fixed everywhere (dict insertion order, sorted mint order
for exits), so the two graded executions produce byte-identical action logs.

Strategy
--------
Most new pump.fun coins pump in their first slots and then die, so a plain
early buy loses to fees. The edge is in *which* launches to buy and in
*letting the few runners run*:

Entry -- decided only in a coin's first ``max_age`` slots after its
CreateEvent, and only when the launch looks organic:

- the creator bought a modest amount of their own coin in the create slot
  (``min_dev_buy`` .. ``max_dev_buy``: not nothing, not whale-sized),
- the creator has not sold, and nobody else has sold yet,
- at least ``min_buyers`` distinct non-creator wallets are buying, at least
  ``min_trades`` trades seen,
- net SOL flowing in is at least ``min_net_flow``,
- the price has run up ``min_runup_bps`` .. ``max_runup_bps`` from its
  create price,
- the curve holds ``min_real_sol`` .. ``max_real_sol`` of real reserves (so
  the 1%-of-reserve size cap still allows a meaningful buy).

Exits, in stages:

- sell ``tp1_part_bps`` of the position at +``tp1_bps`` of liquidation value
  vs cost (bank some of the move),
- ride the rest under a trailing stop ``trail_bps`` below its best value,
  floored at cost + ``trail_floor_bps`` once the first take-profit banked --
  a coin that runs 2-5x pays for many small losers,
- hard stop at -``stop_loss_bps`` vs cost, a ``max_hold_slots`` time limit
  (waived while up >= ``hold_if_up_bps``), exit when the creator sells or
  the coin goes stale (``stale_slots`` without a trade).

Guardrail pacing -- the run must make a round trip of at least 0.01 SOL on
each of at least 20 coins. While the distinct-coin count lags ``target_coins``,
the bot opens cheap ``probe_sol`` probe round trips on mature, liquid coins
(never on a coin still inside its launch window, which might still qualify
for a main entry). A probe round trip costs about 0.0005 SOL in fees, far
less than any relaxed "real" entry on a filtered-out coin.

Run by the grader as ``python3 -P -s /bot/main.py`` with ``PYTHONHASHSEED=0``.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402  (after the sys.path line: -P leaves the script directory off sys.path)

BPS = 10_000
LAMPORTS_PER_SOL = makefun_bot.LAMPORTS_PER_SOL
#: Curve fees charged on every bonding-curve trade: protocol 95 + creator 30 bps.
FEE_BPS = 125

#: Tunable knobs. Lamports unless a name says bps or slots.
PARAMS = {
    "min_age": 0,
    "max_age": 10,
    "min_real_sol": 10 * LAMPORTS_PER_SOL,
    "max_real_sol": 40 * LAMPORTS_PER_SOL,
    "min_dev_buy": 300_000_000,
    "max_dev_buy": 2_000_000_000,
    "min_buyers": 3,
    "min_trades": 5,
    "min_net_flow": 16 * LAMPORTS_PER_SOL,
    "min_runup_bps": 500,
    "max_runup_bps": 50_000,
    "skip_dev_sold": True,
    "skip_any_sell": True,
    "stake_lamports": 250_000_000,
    "min_buy_lamports": 10_000_000,
    "buy_slippage_bps": 10_000,
    "sell_slippage_bps": 10_000,
    "tp1_bps": 2_000,
    "tp1_part_bps": 3_000,
    "stop_loss_bps": 1_200,
    "trail_bps": 1_500,
    "trail_floor_bps": 1_000,
    "max_hold_slots": 600,
    "hold_if_up_bps": 1_000,
    "stale_slots": 150,
    "exit_on_dev_sell": True,
    "target_coins": 25,
    "probe_sol": 10_000_000,
    "probe_min_real_sol": 20 * LAMPORTS_PER_SOL,
    "probe_max_stale_slots": 50,
}


def sell_value(tokens, vq, vt):
    """What selling ``tokens`` against (vq, vt) would pay after curve fees."""
    if tokens <= 0 or vt <= 0:
        return 0
    q = (tokens * vq) // (vt + tokens)
    return q - (q * FEE_BPS + BPS - 1) // BPS


class Tape:
    """Everything watched about one mint, from its CreateEvent and trades."""

    __slots__ = (
        "mint", "create_slot", "creator", "vq0", "vt0", "dev_buy", "dev_sold",
        "any_sold", "buyers", "bought", "sold_by_others", "trades",
        "last_trade_slot", "entry_done", "probed", "complete",
    )

    def __init__(self, mint, create_slot, creator, vq0, vt0):
        self.mint = mint
        self.create_slot = create_slot
        self.creator = creator
        self.vq0 = vq0
        self.vt0 = vt0
        self.dev_buy = 0
        self.dev_sold = False
        self.any_sold = False
        self.buyers = set()
        self.bought = 0
        self.sold_by_others = 0
        self.trades = 0
        self.last_trade_slot = create_slot
        self.entry_done = False
        self.probed = False
        self.complete = False


class Held:
    """Bookkeeping for one open position."""

    __slots__ = ("opened_slot", "tx_paid", "best", "took_tp1", "dev_sold_at_open", "probe")

    def __init__(self, opened_slot, tx_paid, dev_sold_at_open, probe):
        self.opened_slot = opened_slot
        self.tx_paid = tx_paid
        self.best = 0
        self.took_tp1 = False
        self.dev_sold_at_open = dev_sold_at_open
        self.probe = probe


class Sniper:
    def __init__(self, params=None):
        self.p = dict(PARAMS)
        if params:
            self.p.update(params)
        #: Tapes by mint, in first-seen order (dicts keep insertion order).
        self.tapes = {}
        #: Held bookkeeping by mint.
        self.held = {}
        #: Mints with a sell in flight (membership only, never iterated).
        self.selling = set()
        #: Mints where one of our buys filled (guardrail coin counting).
        self.my_coins = set()

    # -- tape maintenance -------------------------------------------------

    def read_events(self, batch):
        for e in batch["events"]:
            kind = e["event"]
            mint = e["mint"]
            if kind == "CreateEvent":
                if mint not in self.tapes:
                    self.tapes[mint] = Tape(
                        mint, e["slot"], e["creator"],
                        int(e["virtual_quote_reserves"]),
                        int(e["virtual_token_reserves"]),
                    )
            elif kind == "TradeEvent":
                tape = self.tapes.get(mint)
                if tape is None:
                    # Created before the window started: no launch tape, but
                    # the coin can still be a probe candidate later.
                    tape = Tape(mint, -1, "", 0, 1)
                    self.tapes[mint] = tape
                sol = int(e["sol_amount"])
                tape.trades += 1
                tape.last_trade_slot = e["slot"]
                is_dev = e["user"] == tape.creator
                if e["is_buy"]:
                    tape.bought += sol
                    if is_dev and e["slot"] == tape.create_slot:
                        tape.dev_buy += sol
                    elif not is_dev:
                        tape.buyers.add(e["user"])
                else:
                    tape.any_sold = True
                    if is_dev:
                        tape.dev_sold = True
                    else:
                        tape.sold_by_others += sol
            else:  # CompleteEvent
                tape = self.tapes.get(mint)
                if tape is not None:
                    tape.complete = True
                    tape.entry_done = True

    def _has_pending_buy(self, state, mint):
        for pending in state.pending.values():
            if pending.order["mint"] == mint and pending.order["side"] == "buy":
                return True
        return False

    def _has_pending_sell(self, state, mint):
        for pending in state.pending.values():
            if pending.order["mint"] == mint and pending.order["side"] == "sell":
                return True
        return False

    # -- fills ------------------------------------------------------------

    def read_fills(self, state, batch, tx):
        for f in batch["fills"]:
            if f["client_id"].startswith("_"):
                # Harness close (complete / flatten / writeoff).
                self.held.pop(f["mint"], None)
                self.selling.discard(f["mint"])
                continue
            held = self.held.get(f["mint"])
            if f["status"] != "rejected" and held is not None:
                held.tx_paid += int(f["tx_fee_lamports"])
            if f["side"] == "buy" and f["status"] == "filled":
                self.my_coins.add(f["mint"])
                if held is None:
                    tape = self.tapes.get(f["mint"])
                    # A buy on a tape flagged probed is a guardrail probe.
                    self.held[f["mint"]] = Held(
                        f["slot"], int(f["tx_fee_lamports"]),
                        tape.dev_sold if tape is not None else False,
                        probe=tape.probed if tape is not None else False,
                    )
        for mint in list(self.selling):
            if not self._has_pending_sell(state, mint):
                self.selling.discard(mint)
        for mint in list(self.held):
            if (mint not in state.positions and mint not in self.selling
                    and not self._has_pending_buy(state, mint)):
                del self.held[mint]

    # -- decisions --------------------------------------------------------

    def on_batch(self, state, batch):
        p = self.p
        self.read_events(batch)
        tx = state.tx_fee_lamports()
        self.read_fills(state, batch, tx)
        orders = []
        cap = state.hello["caps"]["max_orders_per_batch"]
        marks = {}
        for m in batch["marks"]:
            marks[m["mint"]] = (int(m["virtual_quote_reserves"]),
                                int(m["virtual_token_reserves"]))

        # Exits first, in sorted mint order so the reply order is fixed
        # whatever order the harness lists positions in.
        for mint in sorted(state.positions):
            if len(orders) >= cap:
                break
            if mint in self.selling:
                continue
            pos = state.positions[mint]
            tape = self.tapes.get(mint)
            held = self.held.get(mint)
            if held is None:
                held = Held(state.slot, tx,
                            tape.dev_sold if tape is not None else False,
                            probe=False)
                self.held[mint] = held
            mk = marks.get(mint)
            if mk is None:
                curve = state.curves.get(mint)
                if curve is None:
                    continue
                mk = (curve.virtual_quote_reserves, curve.virtual_token_reserves)
            value = sell_value(pos.token_amount, mk[0], mk[1]) - tx
            basis = pos.cost_lamports + held.tx_paid
            if held.probe:
                # Guardrail probe: dump it at once, win or lose.
                orders.append({"side": "sell", "mint": mint,
                               "token_amount": pos.token_amount,
                               "max_slippage_bps": p["sell_slippage_bps"]})
                self.selling.add(mint)
                continue
            if value > held.best:
                held.best = value
            if basis <= 0:
                continue
            exit_now = False
            if (not held.took_tp1
                    and value * BPS >= basis * (BPS + p["tp1_bps"])):
                part = (pos.token_amount * p["tp1_part_bps"]) // BPS
                if 0 < part < pos.token_amount:
                    orders.append({"side": "sell", "mint": mint,
                                   "token_amount": part,
                                   "max_slippage_bps": p["sell_slippage_bps"]})
                    self.selling.add(mint)
                    held.took_tp1 = True
                    # Re-arm the trail from the post-TP1 value.
                    held.best = value
                    continue
            if value * BPS <= basis * (BPS - p["stop_loss_bps"]):
                exit_now = True
            if held.took_tp1 and held.best > basis:
                floor = basis * (BPS + p["trail_floor_bps"]) // BPS
                trail_at = held.best * (BPS - p["trail_bps"]) // BPS
                if value <= (trail_at if trail_at > floor else floor):
                    exit_now = True
            if (state.slot - held.opened_slot >= p["max_hold_slots"]
                    and value * BPS < basis * (BPS + p["hold_if_up_bps"])):
                exit_now = True
            if tape is not None:
                if (p["exit_on_dev_sell"] and tape.dev_sold
                        and not held.dev_sold_at_open):
                    exit_now = True
                if state.slot - tape.last_trade_slot >= p["stale_slots"]:
                    exit_now = True
            if not exit_now:
                continue
            orders.append({"side": "sell", "mint": mint,
                           "token_amount": pos.token_amount,
                           "max_slippage_bps": p["sell_slippage_bps"]})
            self.selling.add(mint)
            if tape is not None:
                tape.entry_done = True

        # Entries: only coins that traded in this batch, only inside their
        # launch window. A coin is decided once; a failed filter just means
        # it is retried on a later batch while it is still young.
        free = state.free_cash_lamports() - tx * len(orders)
        open_slots = state.hello["caps"]["max_open_positions"] - state.committed_position_count()
        need_probes = len(self.my_coins) < p["target_coins"]
        traded = []
        seen = set()
        for e in batch["events"]:
            if e["event"] == "TradeEvent" and e["mint"] not in seen:
                seen.add(e["mint"])
                traded.append(e["mint"])
        for mint in traded:
            if len(orders) >= cap:
                break
            tape = self.tapes.get(mint)
            if tape is None or tape.entry_done or tape.complete:
                continue
            age = state.slot - tape.create_slot if tape.create_slot >= 0 else 1 << 30
            if age < p["min_age"]:
                continue
            if age > p["max_age"]:
                tape.entry_done = True
                continue
            if (mint in state.positions or mint in self.selling
                    or self._has_pending_buy(state, mint)
                    or self._has_pending_sell(state, mint)):
                continue
            if open_slots <= 0:
                continue
            curve = state.curves.get(mint)
            if curve is None or curve.complete:
                continue
            # Strict launch filters (see the module docstring).
            rq = curve.real_quote_reserves
            if rq < p["min_real_sol"] or rq > p["max_real_sol"]:
                continue
            if tape.dev_buy < p["min_dev_buy"] or tape.dev_buy > p["max_dev_buy"]:
                continue
            if tape.trades < p["min_trades"] or len(tape.buyers) < p["min_buyers"]:
                continue
            if tape.dev_sold and p["skip_dev_sold"]:
                tape.entry_done = True
                continue
            if tape.any_sold and p["skip_any_sell"]:
                tape.entry_done = True
                continue
            net_flow = tape.bought - tape.sold_by_others
            if net_flow < p["min_net_flow"]:
                continue
            vq = curve.virtual_quote_reserves
            vt = curve.virtual_token_reserves
            if tape.vq0 <= 0 or tape.vt0 <= 0 or vt <= 0:
                continue
            # Price now over the create price, in bps (10000 = flat).
            runup = (vq * tape.vt0 * BPS) // (vt * tape.vq0)
            if (runup < BPS + p["min_runup_bps"]
                    or runup > BPS + p["max_runup_bps"]):
                continue
            # 97% of the size cap: a safety margin so the fill does not trip
            # max_order_size if reserves move in the latency window.
            capped = state.max_buy_lamports(mint) * 97 // 100
            amount = min(p["stake_lamports"], capped)
            if amount < p["min_buy_lamports"]:
                continue
            if free < amount + tx:
                continue
            orders.append({"side": "buy", "mint": mint,
                           "quote_lamports": amount,
                           "max_slippage_bps": p["buy_slippage_bps"]})
            free -= amount + tx
            open_slots -= 1
            tape.entry_done = True

        # Guardrail pacing: at most one cheap probe round trip per batch,
        # only on a coin that traded now but is past its launch window (so a
        # probe can never block a main entry), liquid enough that our buy is
        # a rounding error, and not one we already probed or traded.
        if need_probes and open_slots > 0:
            for mint in traded:
                if len(orders) >= cap:
                    break
                if (mint in state.positions or mint in self.selling
                        or mint in self.my_coins):
                    continue
                tape = self.tapes.get(mint)
                if tape is None or tape.probed or tape.complete:
                    continue
                age = state.slot - tape.create_slot if tape.create_slot >= 0 else 1 << 30
                if age <= p["max_age"]:
                    continue
                if (self._has_pending_buy(state, mint)
                        or self._has_pending_sell(state, mint)):
                    continue
                curve = state.curves.get(mint)
                if curve is None or curve.complete:
                    continue
                if curve.real_quote_reserves < p["probe_min_real_sol"]:
                    continue
                if state.slot - tape.last_trade_slot > p["probe_max_stale_slots"]:
                    continue
                capped = state.max_buy_lamports(mint) * 97 // 100
                amount = min(p["probe_sol"], capped)
                if amount < p["min_buy_lamports"]:
                    continue
                if free < amount + tx:
                    continue
                orders.append({"side": "buy", "mint": mint,
                               "quote_lamports": amount,
                               "max_slippage_bps": p["buy_slippage_bps"]})
                free -= amount + tx
                open_slots -= 1
                tape.probed = True
                tape.entry_done = True
                # Pre-book the position as a probe so the exits loop sells
                # it on the first batch after its buy fills.
                self.held[mint] = Held(state.slot, 0, tape.dev_sold, probe=True)
                break
        return orders


def on_batch(state, batch):
    return _STRATEGY.on_batch(state, batch)


_STRATEGY = Sniper()


if __name__ == "__main__":
    makefun_bot.run(on_batch)
