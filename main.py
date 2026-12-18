"""Deterministic Pump.fun 6H paper-trading bot (agent-fun/replay/v2).

Paper money only: this bot answers hello/batch messages with orders and
never touches a wallet, the network, the clock, or any randomness.

Strategy sketch
---------------
Most fresh bonding-curve coins die within minutes, so the bot only buys
coins that already show broad, sustained buy flow: many distinct buyers,
net SOL inflow over the last trades, a moderate (not vertical) price
rise, price near its window high, and limited sell pressure / buyer
concentration. Candidates in the same batch are ranked by a quality
score instead of first-come-first-served. Winners are given room with a
wide trailing stop and a high take-profit; losers are cut by a hard
stop, a dead-money timer, and a maximum holding time. A small probe
round trip keeps the 20-coin guardrail pace if real entries are scarce,
and everything is flattened near the end of the 6-hour window.
"""

import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL

# --- entry filters -------------------------------------------------------
MIN_AGE_SLOTS = 60          # ignore the first instants after creation
WINDOW_TRADES = 20          # trades examined for flow quality
MIN_WINDOW_TRADES = 12
MIN_BUYERS = 7              # distinct buyers in the window
MIN_NET_INFLOW = 1.0        # SOL, buys minus sells in the window
MAX_WINDOW_SPAN = 2000      # slots; flow must be recent, not stale
MIN_RISE = 1.15             # price vs window start: confirmed momentum
MAX_RISE = 1.35             # ... but not already vertical (mean reversion)
MAX_OFF_HIGH = 0.98         # price at least 98% of the window high
MAX_SELL_SHARE = 0.45       # sells / gross flow in the window
MAX_TOP_BUYER_SHARE = 0.50  # one wallet must not dominate the buying
MIN_RESERVE_SOL = 4.0       # real quote reserves: enough liquidity
MAX_RESERVE_SOL = 35.0      # ... but still early enough to move
COOLDOWN_SLOTS = 1200       # per-coin pause after any exit

# --- sizing --------------------------------------------------------------
STAKE = int(0.11 * SOL)         # first tranche
ADD_STAKE = int(0.11 * SOL)     # confirmation tranche
MAX_PER_COIN = int(0.22 * SOL)
ADD_TRIGGER = 1.10              # add only above 1.10x the average cost
ADD_MIN_INFLOW = 0.3            # SOL net inflow in the window to add
MAX_CONCURRENT = 3
BUY_SLIPPAGE_BPS = 4000

# --- exits (net sell value vs cost) --------------------------------------
TAKE_PROFIT = 2.4           # sell at +140%
HARD_STOP = 0.80            # sell at -20%
TRAIL_ARM = 1.20            # trailing stop arms after +20%
TRAIL_KEEP = 0.85           # ... and exits 15% below the peak value
DEAD_SLOTS = 1500           # flat-and-going-nowhere timer
DEAD_VALUE = 0.97
MAX_HOLD_SLOTS = 2000

# --- guardrail pacing / end of window ------------------------------------
WINDOW_SLOTS = 54000        # ~6 hours at 0.4 s per slot
NO_NEW_AFTER = 48000
FLATTEN_AFTER = 52500
PROBE_STAKE = int(0.015 * SOL)
PROBE_EVERY = 2400          # minimum slots between probes
TARGET_TRIPS = 24           # guardrail needs 20 round trips


class Coin:
    """Per-mint rolling state: recent trades and our own bookkeeping."""

    __slots__ = ("created_slot", "trades", "entered_slot", "peak_ratio",
                 "last_exit_slot", "probe", "probe_selling", "adds")

    def __init__(self, created_slot):
        self.created_slot = created_slot
        self.trades = deque(maxlen=48)  # (slot, is_buy, sol, user, price)
        self.entered_slot = None
        self.peak_ratio = 0.0
        self.last_exit_slot = -10 ** 9
        self.probe = False
        self.probe_selling = False
        self.adds = 0


coins = {}
first_slot = None
entered_mints = set()       # mints already given a real entry (once each)
bought_mints = set()        # mints with a filled buy >= 0.01 SOL
tripped_mints = set()       # mints that completed a round trip
last_probe_slot = -10 ** 9


def price_of(curve):
    if curve.virtual_token_reserves <= 0:
        return 0.0
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def sell_value(curve, token_amount):
    """Estimated net lamports from selling token_amount on the curve.

    Constant-product bonding curve: the quote side shrinks to
    vq * vt / (vt + tokens); protocol+creator fees (~1.25%) come off.
    """
    vt = curve.virtual_token_reserves
    vq = curve.virtual_quote_reserves
    if vt <= 0 or vq <= 0 or token_amount <= 0:
        return 0
    gross = vq - (vq * vt) // (vt + token_amount)
    return int(gross * 0.9875)


def window_stats(coin):
    """Flow quality over the last WINDOW_TRADES trades, or None."""
    trades = list(coin.trades)[-WINDOW_TRADES:]
    if len(trades) < MIN_WINDOW_TRADES:
        return None
    buy_sol = sell_sol = 0.0
    buyers = {}
    for _slot, is_buy, sol, user, _price in trades:
        if is_buy:
            buy_sol += sol
            buyers[user] = buyers.get(user, 0.0) + sol
        else:
            sell_sol += sol
    gross = buy_sol + sell_sol
    if gross <= 0 or buy_sol <= 0:
        return None
    start_price = trades[0][4]
    end_price = trades[-1][4]
    high = max(t[4] for t in trades)
    if start_price <= 0 or high <= 0:
        return None
    last3 = trades[-3:]
    return {
        "count": len(trades),
        "buyers": len(buyers),
        "net": buy_sol - sell_sol,
        "span": trades[-1][0] - trades[0][0],
        "rise": end_price / start_price,
        "off_high": end_price / high,
        "sell_share": sell_sol / gross,
        "top_share": max(buyers.values()) / buy_sol,
        "last3_buys": sum(1 for t in last3 if t[1]),
        "last3_net": sum(t[2] if t[1] else -t[2] for t in last3),
    }


def entry_score(stats):
    """Rank same-batch candidates: inflow and breadth first."""
    return (stats["net"] * 2.0
            + stats["buyers"] * 0.15
            + (stats["rise"] - 1.0) * 3.0
            - stats["sell_share"] * 2.0
            - stats["top_share"] * 1.5)


def passes_entry(stats):
    return (stats["buyers"] >= MIN_BUYERS
            and stats["net"] >= MIN_NET_INFLOW
            and stats["span"] <= MAX_WINDOW_SPAN
            and MIN_RISE <= stats["rise"] <= MAX_RISE
            and stats["off_high"] >= MAX_OFF_HIGH
            and stats["sell_share"] <= MAX_SELL_SHARE
            and stats["top_share"] <= MAX_TOP_BUYER_SHARE
            and stats["last3_buys"] >= 2
            and stats["last3_net"] > 0)


def pending_sides(state, mint):
    sides = set()
    for order in state.pending.values():
        if order.order["mint"] == mint:
            sides.add(order.order["side"])
    return sides


def on_batch(state, batch):
    global first_slot, last_probe_slot
    slot = batch["slot"]
    if first_slot is None:
        first_slot = slot
    elapsed = slot - first_slot
    caps = state.hello["caps"]
    max_orders = caps["max_orders_per_batch"]
    tx_fee = state.tx_fee_lamports()
    orders = []

    # Fold this batch's events into per-coin trade history.
    touched = []
    for event in batch["events"]:
        mint = event["mint"]
        coin = coins.get(mint)
        if coin is None:
            created = event["slot"] if event["event"] == "CreateEvent" else None
            coin = coins[mint] = Coin(created)
        if event["event"] == "CreateEvent" and coin.created_slot is None:
            coin.created_slot = event["slot"]
        if event["event"] == "TradeEvent":
            vt = int(event["virtual_token_reserves"])
            vq = int(event["virtual_quote_reserves"])
            coin.trades.append((
                event["slot"],
                bool(event["is_buy"]),
                int(event["sol_amount"]) / SOL,
                event["user"],
                vq / vt if vt > 0 else 0.0,
            ))
            touched.append(mint)

    # Track completed round trips from fills (guardrail pacing).
    for fill in batch["fills"]:
        if fill.get("status") != "filled":
            continue
        if fill["side"] == "buy" and int(fill.get("quote_lamports", 0)) >= SOL // 100:
            bought_mints.add(fill["mint"])
        elif fill["side"] == "sell" and fill["mint"] in bought_mints:
            tripped_mints.add(fill["mint"])

    free = state.free_cash_lamports()

    # --- exits first: they free slots and cash for new entries ---------
    for mint in sorted(state.positions):
        if len(orders) >= max_orders:
            break
        holding = state.positions[mint]
        curve = state.curves.get(mint)
        coin = coins.get(mint)
        if curve is None or curve.complete or coin is None:
            continue
        if "sell" in pending_sides(state, mint):
            continue
        value = sell_value(curve, holding.token_amount)
        cost = max(holding.cost_lamports, 1)
        ratio = value / cost
        coin.peak_ratio = max(coin.peak_ratio, ratio)
        held = slot - coin.entered_slot if coin.entered_slot is not None else 0
        reason = None
        if coin.probe:
            reason = "probe"  # sell a probe as soon as it has landed
        elif elapsed >= FLATTEN_AFTER:
            reason = "flatten"
        elif ratio >= TAKE_PROFIT:
            reason = "take_profit"
        elif ratio <= HARD_STOP:
            reason = "hard_stop"
        elif coin.peak_ratio >= TRAIL_ARM and ratio <= coin.peak_ratio * TRAIL_KEEP:
            reason = "trailing"
        elif held >= MAX_HOLD_SLOTS:
            reason = "max_hold"
        elif held >= DEAD_SLOTS and ratio < DEAD_VALUE:
            reason = "dead_money"
        if reason:
            orders.append({"side": "sell", "mint": mint,
                           "token_amount": holding.token_amount,
                           "max_slippage_bps": 10_000})
            coin.last_exit_slot = slot
            coin.entered_slot = None
            coin.peak_ratio = 0.0
            coin.adds = 0
            if coin.probe:
                coin.probe_selling = True

    # Clear probe flags once the probe position is gone.
    for mint, coin in coins.items():
        if coin.probe and mint not in state.positions and "buy" not in pending_sides(state, mint):
            coin.probe = False
            coin.probe_selling = False

    if elapsed >= NO_NEW_AFTER:
        return orders

    committed = state.committed_position_count()
    # Positions we just decided to sell still count as committed until
    # the fill lands, which is fine: it only makes entries conservative.

    # --- confirmation adds on open winners ------------------------------
    for mint in sorted(state.positions):
        if len(orders) >= max_orders or committed >= caps["max_open_positions"]:
            break
        holding = state.positions[mint]
        curve = state.curves.get(mint)
        coin = coins.get(mint)
        if curve is None or curve.complete or coin is None or coin.probe:
            continue
        if pending_sides(state, mint):
            continue
        if coin.adds >= 1 or holding.cost_lamports >= MAX_PER_COIN:
            continue
        value = sell_value(curve, holding.token_amount)
        if value < holding.cost_lamports * ADD_TRIGGER:
            continue
        stats = window_stats(coin)
        if stats is None or stats["net"] < ADD_MIN_INFLOW:
            continue
        if stats["sell_share"] > MAX_SELL_SHARE:
            continue
        amount = min(ADD_STAKE, state.max_buy_lamports(mint),
                     MAX_PER_COIN - holding.cost_lamports)
        if amount < SOL // 100 or free < amount + tx_fee:
            continue
        orders.append({"side": "buy", "mint": mint, "quote_lamports": amount,
                       "max_slippage_bps": BUY_SLIPPAGE_BPS})
        coin.adds += 1
        free -= amount + tx_fee

    # --- new entries, best candidates first ----------------------------
    candidates = []
    for mint in dict.fromkeys(touched):  # unique, arrival order
        if mint in state.positions or mint in entered_mints or pending_sides(state, mint):
            continue
        coin = coins[mint]
        curve = state.curves.get(mint)
        if curve is None or curve.complete or coin.created_slot is None:
            continue
        if slot - coin.created_slot < MIN_AGE_SLOTS:
            continue
        if slot - coin.last_exit_slot < COOLDOWN_SLOTS:
            continue
        reserve_sol = curve.real_quote_reserves / SOL
        if not (MIN_RESERVE_SOL <= reserve_sol <= MAX_RESERVE_SOL):
            continue
        stats = window_stats(coin)
        if stats is None or not passes_entry(stats):
            continue
        candidates.append((entry_score(stats), mint))
    candidates.sort(key=lambda item: (-item[0], item[1]))

    for _score, mint in candidates:
        if len(orders) >= max_orders:
            break
        if committed >= min(MAX_CONCURRENT, caps["max_open_positions"]):
            break
        amount = min(STAKE, state.max_buy_lamports(mint))
        if amount < SOL // 100 or free < amount + tx_fee:
            continue
        orders.append({"side": "buy", "mint": mint, "quote_lamports": amount,
                       "max_slippage_bps": BUY_SLIPPAGE_BPS})
        coin = coins[mint]
        coin.entered_slot = slot
        coin.peak_ratio = 0.0
        coin.adds = 0
        entered_mints.add(mint)
        committed += 1
        free -= amount + tx_fee

    # --- guardrail probe if round trips are behind pace -----------------
    expected = TARGET_TRIPS * elapsed / WINDOW_SLOTS
    if (len(tripped_mints) < expected
            and slot - last_probe_slot >= PROBE_EVERY
            and len(orders) < max_orders
            and committed < caps["max_open_positions"]
            and free >= PROBE_STAKE + tx_fee):
        best = None
        for mint in dict.fromkeys(touched):
            if mint in state.positions or pending_sides(state, mint):
                continue
            curve = state.curves.get(mint)
            coin = coins[mint]
            if curve is None or curve.complete or coin.probe:
                continue
            if curve.real_quote_reserves < PROBE_STAKE * 150:  # 1% cap headroom
                continue
            stats = window_stats(coin)
            if stats is None or stats["net"] <= 0 or stats["sell_share"] > 0.5:
                continue
            score = stats["net"] + stats["buyers"] * 0.1
            if best is None or score > best[0]:
                best = (score, mint)
        if best is not None:
            mint = best[1]
            orders.append({"side": "buy", "mint": mint,
                           "quote_lamports": PROBE_STAKE,
                           "max_slippage_bps": BUY_SLIPPAGE_BPS})
            coins[mint].probe = True
            coins[mint].entered_slot = slot
            last_probe_slot = slot

    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
