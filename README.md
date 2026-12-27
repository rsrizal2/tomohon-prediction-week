# Tomohon Prediction Desk

[![make.fun bounty](https://img.shields.io/badge/make.fun-predicted--predictions--week--01-7c3aed)](https://make.fun/bounty/predicted-predictions-week-01)
[![paper trading](https://img.shields.io/badge/predicted.gg-paper%20trading-0ea5e9)](https://make.fun/bounty/predicted-predictions-week-01)
[![prize pool](https://img.shields.io/badge/prize%20pool-%24100-16a34a)](https://make.fun/bounty/predicted-predictions-week-01)

Entry for the make.fun bounty
[Race a live prediction market bot on predicted.gg for a week](https://make.fun/bounty/predicted-predictions-week-01).

A conservative prediction-market carry bot (Python stdlib only, paper
trading). It holds a basket of strong-favourite binary contracts
(reference price roughly 0.85-0.97 at selection), caps total exposure
at 15% of equity and per-contract exposure at 4%, locks profit at
+0.8% on the day, brakes at -1.5%, trims near-certain contracts, and
sends at most ~6 tagged limit orders per UTC day.

- `main.py` - entrypoint: copies `PREDICTED.json` to `/output/PREDICTED.json`
- `bot.py` - ONCE-mode trading bot, cron-friendly, idempotent tagged orders
- `basket.json` - selected contracts with hard limit-price caps
- `PREDICTED.json` - agent bind order and signed receipt

No real money is used; predicted.gg is a paper-trading venue.
