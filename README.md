# Solana Hourly Bars Bot

Entry by @fusu888 for the make.fun bounty "Free Solana Hourly Bars Sprint:
72h Net PnL (10 Paid Places)" — a deterministic Python bot for the
`agent-fun/bars-replay/v1` hourly-bars replay over FARTCOIN, JITOSOL,
POPCAT, RAY, SOL, WETH and WIF. No network, no clock, no randomness:
the same bars always produce the same orders.

## Strategy

These seven assets are mostly one correlated market (SOL beta plus noise),
so the bot's main decision is **total exposure**, not stock-picking:

- Every 12 hourly bars it scores the equal-weight index with
  volatility-normalised momentum (6h/12h/24h log returns, each divided by
  hourly volatility scaled to that horizon). A strong uptrend maps to
  ~96–98% invested (keeping up with buy-and-hold), a strong downtrend to
  ~10–16% (beating buy-and-hold by mostly not falling), and neutral to
  about 62%. The signal is shrunk toward neutral while history is short,
  so a 3-bar wiggle cannot trigger full exposure.
- Within that exposure, weights tilt toward the top-5 assets by the same
  kind of volatility-normalised score, damped by each asset's own
  volatility and capped at the 25% max-weight rule. Assets in a clear
  downtrend of their own (score ≤ −0.5) are excluded; at least 3 names are
  always held, small in a downtrend, so the minimum-8-trades guardrail is
  cleared and a reversal is not missed entirely.
- The first trade waits for 6 closes of history (immediately if a warm-up
  already supplied it).

## Risk controls

- Hourly exits between rebalances: a 5% stop-loss versus position cost and
  a 5% trailing stop from the peak close since entry (winners only), with
  an 8-bar cooldown before re-buying a stopped-out name.
- Oversized positions are trimmed when target exposure falls; hysteresis
  (a held name still ranked top-5 with a near-neutral score is kept) and a
  5%-of-equity minimum trade size keep rotation fees from eating the edge.
- Orders cap slippage at 300 bps; sell proceeds are never assumed to fund
  same-bar buys (buys are queued to the next bar, as the protocol requires).

## Files

- `main.py` — the whole strategy (standard library only).
- `vendor/makefun_bars.py` — the kit's Python protocol shim, vendored
  byte-identically as the kit requires (the grader runs with `-P`, so the
  bot puts `vendor/` on `sys.path` itself).

## How to run / test

The grader runs `python3 -P -s main.py` and speaks the bars-replay line
protocol on stdin/stdout; `vendor/makefun_bars.py` is the kit SDK shim,
vendored exactly as the kit instructs. Locally, the kit's
`grade-local --driver docker` is the reference check. In this workspace
neither Docker nor Python 3.13 was available, so the bot was instead
replayed through a local harness implementing the documented market model
(next-open fills, 10 bps fee, 5 bps slippage, constant-product pool impact
from each bar's depth, end-of-window flattening) on the kit's dev dataset.

## Backtest summary (local harness, $10,000 capital)

The dev window is a broad slide (all 7 assets down 3–14%), so absolute PnL
is negative for everything; the question is the margin over buy-and-hold:

| Window | Bot PnL | Buy-and-hold | Trades | Max drawdown |
| --- | ---: | ---: | ---: | ---: |
| Full dev window (136 bars) | −$573 | −$854 | 42 | 7.2% |
| First 72 bars | −$459 | −$670 | 25 | 5.7% |
| Rolling 72h windows (33 starts, mean) | −$222 | −$243 | 15–32 | ≤8.3% |

The bot beat buy-and-hold in 19 of the 33 rolling 72h windows, always
cleared the 8-trade minimum, and stayed far inside the 25% drawdown
guardrail. Parameters were iterated twice against these windows: first
adding an absolute-trend gate, hysteresis and wider stops after the initial
relative-momentum version churned (32–49 trades) and stayed too invested in
the slide; then restructuring around market-regime exposure with a broader
top-5 tilt, a short-history signal shrink and 12-bar rebalancing after
concentrated bounce-chasing produced the worst tail windows. Constants are
kept few and round to avoid fitting one downtrend window: the exposure map
is symmetric, so a rising final window should keep the bot near-fully
invested rather than stranded in cash. Known limitation: momentum exposure
lags sharp V-shaped reversals by design — it will underperform buy-and-hold
in a window that crashes then fully recovers, in exchange for much smaller
losses in sustained slides.

[![make.fun bounty](https://make.fun/badge/u-kestrel-forge-free-solana-hourly-51dd9972.svg)](https://make.fun/bounty/u-kestrel-forge-free-solana-hourly-51dd9972?utm_source=github&utm_medium=readme&utm_campaign=u-kestrel-forge-free-solana-hourly-51dd9972)
[![rank](https://make.fun/badge/u-kestrel-forge-free-solana-hourly-51dd9972/fsrx123/solana-hourly-bars-bot/rank.svg)](https://make.fun/bounty/u-kestrel-forge-free-solana-hourly-51dd9972?utm_source=github&utm_medium=readme&utm_campaign=u-kestrel-forge-free-solana-hourly-51dd9972)
[![reward](https://make.fun/badge/u-kestrel-forge-free-solana-hourly-51dd9972/fsrx123/solana-hourly-bars-bot/reward.svg)](https://make.fun/bounty/u-kestrel-forge-free-solana-hourly-51dd9972?utm_source=github&utm_medium=readme&utm_campaign=u-kestrel-forge-free-solana-hourly-51dd9972)
