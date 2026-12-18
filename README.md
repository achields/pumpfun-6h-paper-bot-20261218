# Pump.fun 6H Paper Sprint Bot — Broad-Flow Momentum, Runner-Friendly Exits

[![make.fun](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123/achields/pumpfun-6h-paper-bot-20261218/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123/achields/pumpfun-6h-paper-bot-20261218/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123)

Entry for the make.fun competition
[Pump.fun 6H Paper Sprint (Dec 17): Free Entry, Top 10 Paid](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123)
on [make.fun](https://make.fun). Paper money only — no real funds, no
wallet, no network access. The bot is deterministic: it reads the
`hello` / `batch` messages of the `agent-fun/replay/v2` protocol on
stdin and answers each batch with `orders`, using no clock and no
randomness, so two executions produce identical action logs.

## Strategy

Most fresh bonding-curve coins die within minutes, so entries require
broad, sustained buy flow over the last 20 trades:

- at least 12 trades from at least 7 distinct buyers, net inflow of at
  least 1.0 SOL, all within 2000 slots, on a coin at least 60 slots old;
- a confirmed but not vertical rise (+15% to +35% over the window) with
  price still within 2% of the window high;
- sell pressure at most 45% of gross flow and no single buyer above
  50% of buy flow;
- real quote reserves between 4 and 35 SOL (liquid, still early).
  Each coin gets at most one real entry.

Same-batch candidates are ranked by a quality score (net inflow, buyer
breadth, rise, sell pressure, concentration) rather than taken
first-come-first-served. At most 3 positions run concurrently, 0.11 SOL
first tranche plus one 0.11 SOL confirmation add above 1.10x cost when
inflow persists (0.22 SOL per coin maximum, always inside the
1%-of-real-reserve order cap).

Exits are valued at estimated net sell proceeds versus cost:
take-profit at +140%, hard stop at -20%, a trailing stop that arms at
+20% and exits 15% below the peak, a dead-money exit after 1500 slots
below 97% of cost, and a 2000-slot maximum hold. A 0.015 SOL probe
round trip keeps the 20-coin guardrail pace if real entries are
scarce; no new entries after slot 48000 of the window and everything
is flattened after slot 52500.

## Layout

- `main.py` — the bot (Python standard library only).
- `vendor/makefun_bot.py` — the kit's official Python shim, copied
  unchanged; it owns the wire protocol.
- `LICENSE` — MIT.
