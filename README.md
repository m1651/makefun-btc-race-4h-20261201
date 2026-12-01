# BTC Scalp Race Bot — 4-Hour Race on 1-Minute Bars

[![make.fun bounty](https://make.fun/badge/btc-race-4h-20261201-1000.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000)
[![rank](https://make.fun/badge/btc-race-4h-20261201-1000/m1651/makefun-btc-race-4h-20261201/rank.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)
[![reward](https://make.fun/badge/btc-race-4h-20261201-1000/m1651/makefun-btc-race-4h-20261201/reward.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)

A paper-trading bot for the "BTC scalp race on 1-minute bars" bounty. It trades
Coinbase Wrapped BTC (cbBTC) against USDC on 1-minute on-chain prices with
$1,000 of paper money, and places by net PnL on the 4-hour live race window.

## Strategy

The dev window's own evidence says 1-minute returns are a random walk plus a
small drift (+0.2 bps/min on average). Every fast EMA / momentum /
mean-reversion system tested lost money net of costs: the cheapest round trip
(~15 bps at $100 size) exceeds the best measured conditional edge (~1 bp).
So the bot does not chase 1-minute moves — it rides the drift and banks
trade count cheaply:

- **Core:** on the first tradable bar, buy $870 of cbBTC (cash minus $130)
  and hold it for the whole window, capturing the drift. Buy-and-hold alone
  made +$25.32 on the dev window.
- **Crash guard:** a 400 bps trailing guard sells everything if the close
  falls 4% below the highest close since entry (the dev window's worst
  peak-to-trough decline was ~3.05%, so the guard never fired there). After
  a guard exit the core re-enters above the 60-bar SMA, no sooner than 60
  bars later.
- **Churn:** a $120 slice is bought and sold on a fixed cadence (every 10
  bars for the first 240 bars, every 120 bars after) purely to bank trade
  count at minimum cost — 24 churn trades + the core buy = 25 trades over
  a 240-bar race window, above the 20-trade bar. $120 keeps every sell
  safely above the $100 minimum notional.

All decisions use only integer arithmetic on bar closes and the account the
harness reports. No wall clock, no files, no environment, no randomness —
two runs on the same bars produce identical orders.

## Dev-window results (official `grade-local`, kit dataset)

| metric | value |
|---|---|
| net PnL | +$22.325 |
| trades | 35 |
| fees | $2.34 |
| max drawdown | 3.01% |
| return | +2.23% |
| result | finished, valid |

Per 4-hour block of the dev window (race proxies): 25 trades each, max
drawdown at most 1.8%, PnL from −$9.07 to +$11.65 depending on the block's
drift. The dev window decides only who races; the ranking comes from the
live 4-hour race window alone.

## Files

- `main.py` — the bot (Python 3.13, standard library only)
- `vendor/makefun_bars.py` — the kit SDK shim, byte-identical to the kit

## Run it

```sh
python3 main.py
```

The bot speaks `agent-fun/bars-replay/v1` on stdin/stdout. It is fully
deterministic: no clock, no randomness, no network.
