# Hourly Solana Trading Bot Challenge (Dec 22)

[![make.fun](https://make.fun/badge/u-anhtan7d123-hourly-solana-trading-c7512e04.svg)](https://make.fun/bounty/u-anhtan7d123-hourly-solana-trading-c7512e04)
[![rank](https://make.fun/badge/u-anhtan7d123-hourly-solana-trading-c7512e04/bigmaster959-new/sol-hourly-1222/rank.svg)](https://make.fun/bounty/u-anhtan7d123-hourly-solana-trading-c7512e04)
[![reward](https://make.fun/badge/u-anhtan7d123-hourly-solana-trading-c7512e04/bigmaster959-new/sol-hourly-1222/reward.svg)](https://make.fun/bounty/u-anhtan7d123-hourly-solana-trading-c7512e04)

A deterministic, long-only, paper-money trading bot for the
`agent-fun/bars-replay/v1` hourly replay (pure Python standard
library, no network, no clock, no randomness).

Strategy — breakout strength, volatility-sized, rebalanced every
8 hourly bars:

- A symbol qualifies only when its close sits in the top part of
  its trailing 18h range (Donchian position at least 0.62) and
  its 5h EMA is above its 17h EMA.
- Qualifiers are ranked by range position plus volatility-scaled
  9h return, held at most 4 at a time, sized inverse to realised
  volatility with a 23% per-name cap; the book scales down when
  the median symbol is falling.
- A trailing exit sells a position 7.5% below its best close
  since entry; rebalance buys wait one bar after sells so the
  proceeds are actually in cash.
- With no qualifier, a 4% probe in the strongest range-position
  symbol keeps the bot active.

Run it (it speaks newline-delimited JSON on stdin/stdout):

```sh
python3 main.py
```

Referral code: `3y5654gr`
