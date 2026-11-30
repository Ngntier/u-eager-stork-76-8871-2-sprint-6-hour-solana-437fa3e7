# Surge-Breakout Scalp Bot — $2 Sprint: 6-Hour Solana Memecoin Paper-Trading Bot

[![make.fun](https://make.fun/badge/u-eager-stork-76-8871-2-sprint-6-hour-solana-437fa3e7.svg)](https://make.fun/bounty/u-eager-stork-76-8871-2-sprint-6-hour-solana-437fa3e7)
[![rank](https://make.fun/badge/u-eager-stork-76-8871-2-sprint-6-hour-solana-437fa3e7/Ngntier/u-eager-stork-76-8871-2-sprint-6-hour-solana-437fa3e7/rank.svg)](https://make.fun/bounty/u-eager-stork-76-8871-2-sprint-6-hour-solana-437fa3e7)
[![reward](https://make.fun/badge/u-eager-stork-76-8871-2-sprint-6-hour-solana-437fa3e7/Ngntier/u-eager-stork-76-8871-2-sprint-6-hour-solana-437fa3e7/reward.svg)](https://make.fun/bounty/u-eager-stork-76-8871-2-sprint-6-hour-solana-437fa3e7)

A deterministic Python (stdlib-only) paper-trading bot for the
[6-Hour Solana Memecoin Sprint](https://make.fun/bounty/u-eager-stork-76-8871-2-sprint-6-hour-solana-437fa3e7)
on make.fun. It trades 10 SOL of paper money on a replay of pump.fun
bonding-curve data and aims to beat holding cash (net PnL > 0 after fees).

## Strategy: deep-curve early-surge scalp

- **Entry:** a curve qualifies only when its last 25 trades show a crowd
  surge just starting — at least 80% buys, at least 4 distinct buyers,
  buy SOL at least 3x sell SOL, price up 2–8% over the window and
  within 4% of the window high, real reserves 8–70 SOL (deep enough
  that a small buy barely moves the price). This filters out
  single-wallet pumps, already-topped coins, and thin curves where
  price impact eats the trade.
- **Sizing:** flat 0.04 SOL per position, clipped by the 1%-of-real-reserve
  cap, minimum 0.02 SOL; at most 5 open positions, 2 entries per mint.
- **Exits:** take profit +6%, stop loss −3%, trailing exit (5% off a
  peak reached at +3%), fade exit when the recent tape turns net-sell
  heavy, and a 300-slot stale exit.

The bot speaks the `agent-fun/replay/v2` protocol (hello, batch of
events, reply with orders per slot) via the vendored SDK shim in
`vendor/makefun_bot.py`. It is fully deterministic: no wall clock, no
randomness, no network.
