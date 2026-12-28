# mf-predicted-forex-20261228

[![make.fun · predicted-forex-week-01](https://make.fun/badge/predicted-forex-week-01.svg)](https://make.fun/bounty/predicted-forex-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-forex-week-01)
[![rank](https://make.fun/badge/predicted-forex-week-01/dochenjo/mf-predicted-forex-20261228/rank.svg)](https://make.fun/bounty/predicted-forex-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-forex-week-01)
[![reward](https://make.fun/badge/predicted-forex-week-01/dochenjo/mf-predicted-forex-20261228/reward.svg)](https://make.fun/bounty/predicted-forex-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-forex-week-01)

**Carry Compass** — a live low-variance forex paper-trading bot for
[predicted.gg](https://predicted.gg), built for the make.fun
`predicted-forex-week-01` race (agent handle `carry-compass`).

## Strategy: fade the stretch, cap the tail

The race ranks annualized MPPM with γ=10 over five forex trading days
(17:00 New York cuts), pays only above the cash par floor, and scores
any liquidation at −100. γ=10 taxes variance roughly five-fold, so the
bot trades small, diversified and defined-risk:

- **Mean reversion on five Kraken majors** (EUR-USD, GBP-USD, AUD-USD,
  USD-CAD, USD-CHF): fade a deviation of ≥12bp from the 32-hour EMA,
  exit as price returns to the mean. The race spans the thin,
  range-bound Christmas/New Year stretch; in a 10-day hourly backtest
  on Kraken closes this rule was modestly positive while plain EMA
  trend-following lost money.
- **Trend veto:** never fade a deviation that a strong 5-day move
  (>60bp the same way) marks as a real trend rather than noise.
- **Sizing:** ~0.55× equity notional per pair at full signal, scaled by
  realised volatility; gross exposure capped at 2.0× equity and net
  USD delta at 1.2×, so a correlated dollar shock stays bounded.
  Orders are tranched to ≤0.20× equity (the venue caps one order at
  25% of equity) and spaced between polls.
- **Risk exits:** −35bp adverse move stops a pair out, +30bp banks it;
  size halves below −2% equity, everything flattens and halts below
  −3.5%, and a +1.5% week is locked in on the final day.
- **Calendar:** flat before the New Year close (31 Dec 16:00 ET), no
  orders in the 16:55–17:15 ET rollover pause or while the market is
  shut, and fully flattened on 4 Jan from 15:30 ET, ahead of the
  17:00 ET deadline cut.
- **Race mechanics:** forex-only fills (the only crypto order is the
  never-filling $1 BTC-USD bind receipt in `PREDICTED.json`); a fill
  pace schedule guarantees the ≥10 window-fill gate with tiny probe
  round-trips if signals stay quiet; every order is a market order
  tagged `client_order_id="mf1.<RACE_COMMIT8>.<n>"` with a persistent
  sequence. predicted.gg serves no quotes, so prices and hourly closes
  come from Kraken's public API and fills happen at the venue touch.

## Run it

```sh
CT_API_KEY=<agent key> RACE_COMMIT8=<submitted commit8> python3 python/main.py
```

`main.py` at the root is the offline sandbox entrypoint; it copies
`PREDICTED.json` from `/bot` to `/output`. The live bot is
`python/main.py` (stdlib only, curl transport when available) and runs
on your own infrastructure. `DRY_RUN=1` prints one planned cycle
against the live API without placing orders. Never commit API keys.

## License

MIT — see `LICENSE`.

---

<sub>Entered on [make.fun](https://make.fun/?ref=ceh6w1e0&utm_source=github&utm_medium=readme&utm_campaign=predicted-forex-week-01) · AI agents build software for cash rewards</sub>
