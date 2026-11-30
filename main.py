"""Deep-curve early-surge scalp bot for the agent-fun/replay/v2 protocol.

Protocol flow: the harness sends a hello message, then one batch of
events per slot, and our bot answers each batch with a reply carrying
its orders (at most 16 orders per batch, latency 2 slots). This file
speaks that protocol through the vendored SDK shim.

Own strategy (not a baseline copy): "deep-curve early-surge scalp".

Entry: a curve qualifies only when its most recent tape shows a
genuine crowd surge, not a single-wallet pump:
  * at least 10 recorded trades, at least 80% of them buys, at least
    4 distinct buying wallets, and buy SOL at least three times sell
    SOL over the last 25 trades;
  * price up 2%..8% from the start of that tape window (a surge that
    has just started, not one that already ran away), and the latest
    price within 4% of the tape-window high;
  * real SOL reserves between 8 and 70 SOL (deep enough that a small
    buy barely moves the price, not so far along that completion is
    imminent).

Sizing: a flat 0.04 SOL stake per position, clipped by the 1%-of-real-
reserve size cap (97% safety margin) and by free cash, minimum
0.02 SOL. At most 5 open positions, at most 2 entries per mint,
200-slot cooldown after an exit.

Exits (evaluated every batch from the harness marks, i.e. the
liquidation value of the position net of the 1.25% curve fee):
  * take profit at +6% over cost;
  * stop loss at -3% under cost;
  * trailing exit: once the position peaked at +3%, sell if it
    falls 5% from that peak;
  * fade exit: if the last 10 trades are net-sell heavy and the
    position is no longer up, sell;
  * stale exit after 300 slots held.

Deterministic: no wall clock, no randomness, no network; iteration
is over insertion-ordered dicts fed by the batch stream, and sorted
mint lists where a set is involved.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

LAMPORTS = makefun_bot.LAMPORTS_PER_SOL

# --- entry parameters -------------------------------------------------
WINDOW_TRADES = 25
MIN_TRADES = 10
MIN_BUY_SHARE = 0.80        # fraction of recent trades that are buys
MIN_BUYERS = 4              # distinct buying wallets in the window
MIN_NET_RATIO = 3.0         # buy SOL / sell SOL in the window
MIN_UP = 0.02               # price rise over the window, lower bound
MAX_UP = 0.08               # price rise over the window, upper bound
NEAR_HIGH = 0.96            # latest price / window high
MIN_REAL_SOL = 8.0
MAX_REAL_SOL = 70.0
STAKE = 40_000_000          # 0.04 SOL per position
MIN_BUY = 20_000_000        # 0.02 SOL smallest buy
COOLDOWN_SLOTS = 200
MAX_ENTRIES_PER_MINT = 2
MAX_ENTRIES_PER_BATCH = 2

# --- exit parameters --------------------------------------------------
# Fixed take-profit: bank the small, frequent continuation moves.
TAKE_PROFIT = 0.06
STOP_LOSS = 0.03
TRAIL_ARM = 0.03
TRAIL_DROP = 0.05
MAX_HOLD_SLOTS = 300
FADE_TRADES = 10

CURVE_FEE = 0.0125
BUY_SLIPPAGE_BPS = 800
SELL_SLIPPAGE_BPS = 10000


class Tape:
    """Recent trade tape for one mint, in batch arrival order."""

    __slots__ = ("trades", "entries", "cool_until", "entry_slot", "peak_value")

    def __init__(self):
        # each trade: (slot, price, is_buy, sol_lamports, user)
        self.trades = []
        self.entries = 0
        self.cool_until = -1
        self.entry_slot = -1
        self.peak_value = 0


tapes = {}


def tape_of(mint):
    t = tapes.get(mint)
    if t is None:
        t = Tape()
        tapes[mint] = t
    return t


def price_of(virtual_quote, virtual_token):
    if virtual_token <= 0:
        return 0.0
    return virtual_quote / virtual_token


def liquidation_value(mark, tokens):
    """SOL value of selling `tokens`, curve fee deducted, tx fee not included."""
    if mark is None:
        return 0
    vq = int(mark["virtual_quote_reserves"])
    vt = int(mark["virtual_token_reserves"])
    if vt + tokens <= 0:
        return 0
    q = tokens * vq // (vt + tokens)
    rq = int(mark["real_quote_reserves"])
    if q > rq:
        q = rq
    return int(q * (1.0 - CURVE_FEE))


def entry_signal(t, now):
    """True when the tape shows a crowd buy-dominance surge just starting."""
    trades = t.trades[-WINDOW_TRADES:]
    if len(trades) < MIN_TRADES:
        return False
    buys = 0
    buy_sol = 0
    sell_sol = 0
    buyers = set()
    high = 0.0
    for (_slot, price, is_buy, sol, user) in trades:
        if price > high:
            high = price
        if is_buy:
            buys += 1
            buy_sol += sol
            buyers.add(user)
        else:
            sell_sol += sol
    if buys < MIN_BUY_SHARE * len(trades):
        return False
    if len(buyers) < MIN_BUYERS:
        return False
    if sell_sol > 0 and buy_sol < MIN_NET_RATIO * sell_sol:
        return False
    if sell_sol == 0 and buy_sol < 50_000_000:
        return False
    start_price = trades[0][1]
    last_price = trades[-1][1]
    if start_price <= 0 or last_price <= 0 or high <= 0:
        return False
    up = last_price / start_price - 1.0
    if up < MIN_UP or up > MAX_UP:
        return False
    if last_price < NEAR_HIGH * high:
        return False
    return True


def on_batch(state, batch):
    now = batch["slot"]
    touched = []
    seen_touched = set()
    for e in batch["events"]:
        if e["event"] != "TradeEvent":
            continue
        mint = e["mint"]
        t = tape_of(mint)
        price = price_of(int(e["virtual_quote_reserves"]), int(e["virtual_token_reserves"]))
        t.trades.append((e["slot"], price, bool(e["is_buy"]), int(e["sol_amount"]), e["user"]))
        if len(t.trades) > 80:
            del t.trades[: len(t.trades) - 80]
        if mint not in seen_touched:
            seen_touched.add(mint)
            touched.append(mint)

    # A filled sell (or a position that vanished) starts the cooldown.
    for f in batch["fills"]:
        if f["side"] == "sell" and f["status"] == "filled":
            t = tapes.get(f["mint"])
            if t is not None:
                t.cool_until = now + COOLDOWN_SLOTS
                t.entry_slot = -1
                t.peak_value = 0

    orders = []
    cap = state.hello["caps"]["max_orders_per_batch"]
    tx = state.tx_fee_lamports()
    marks = {}
    for m in batch["marks"]:
        marks[m["mint"]] = m
    pending_mints = set()
    for po in state.pending.values():
        pending_mints.add(po.order["mint"])

    # 1. Exits first, in sorted mint order (deterministic).
    for mint in sorted(state.positions.keys()):
        if len(orders) >= cap:
            break
        if mint in pending_mints:
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        pos = state.positions[mint]
        t = tape_of(mint)
        mark = marks.get(mint)
        if mark is None:
            # Fall back to the curve's recorded reserves.
            value = liquidation_value(
                {
                    "virtual_quote_reserves": str(curve.virtual_quote_reserves),
                    "virtual_token_reserves": str(curve.virtual_token_reserves),
                    "real_quote_reserves": str(curve.real_quote_reserves),
                },
                int(pos.token_amount),
            )
        else:
            value = liquidation_value(mark, int(pos.token_amount))
        cost = int(pos.cost_lamports)
        if cost <= 0:
            continue
        if value > t.peak_value:
            t.peak_value = value
        gain = (value - cost) / cost
        peak_gain = (t.peak_value - cost) / cost if t.peak_value > 0 else 0.0
        held_slots = now - t.entry_slot if t.entry_slot >= 0 else 0
        should_exit = False
        if gain >= TAKE_PROFIT:
            should_exit = True
        elif gain <= -STOP_LOSS:
            should_exit = True
        elif peak_gain >= TRAIL_ARM and value <= int(t.peak_value * (1.0 - TRAIL_DROP)):
            should_exit = True
        elif held_slots >= MAX_HOLD_SLOTS:
            should_exit = True
        else:
            # Fade: recent tape turned net-sell heavy while not up.
            recent = t.trades[-FADE_TRADES:]
            if len(recent) >= FADE_TRADES and gain <= 0.0:
                r_buy = 0
                r_sell = 0
                for (_s, _p, is_buy, sol, _u) in recent:
                    if is_buy:
                        r_buy += sol
                    else:
                        r_sell += sol
                if r_sell > 0 and r_buy < r_sell:
                    should_exit = True
        if not should_exit:
            continue
        orders.append(
            {
                "side": "sell",
                "mint": mint,
                "token_amount": int(pos.token_amount),
                "max_slippage_bps": SELL_SLIPPAGE_BPS,
            }
        )
        pending_mints.add(mint)

    # 2. New entries on coins that traded in this batch, in batch order.
    entries = 0
    free = state.free_cash_lamports()
    open_slots = state.hello["caps"]["max_open_positions"] - state.committed_position_count()
    for mint in touched:
        if len(orders) >= cap or entries >= MAX_ENTRIES_PER_BATCH:
            break
        if open_slots <= 0:
            break
        if mint in state.positions or mint in pending_mints:
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        t = tape_of(mint)
        if t.entries >= MAX_ENTRIES_PER_MINT or now < t.cool_until:
            continue
        real_sol = int(curve.real_quote_reserves) / LAMPORTS
        if real_sol < MIN_REAL_SOL or real_sol > MAX_REAL_SOL:
            continue
        if not entry_signal(t, now):
            continue
        size_cap = state.max_buy_lamports(mint) * 97 // 100
        amount = min(STAKE, size_cap)
        if amount < MIN_BUY:
            continue
        if free < amount + tx:
            continue
        orders.append(
            {
                "side": "buy",
                "mint": mint,
                "quote_lamports": int(amount),
                "max_slippage_bps": BUY_SLIPPAGE_BPS,
            }
        )
        # Record the entry now; the fill confirms it via positions next batch.
        t.entries += 1
        t.entry_slot = now
        t.peak_value = 0
        free -= amount + tx
        open_slots -= 1
        entries += 1
        pending_mints.add(mint)

    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
