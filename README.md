# Caldera Trend Desk

[![make.fun · predicted-crypto-week-02](https://make.fun/badge/predicted-crypto-week-02.svg)](https://make.fun/bounty/predicted-crypto-week-02)
[![rank](https://make.fun/badge/predicted-crypto-week-02/taniarestu/predicted-crypto-week-02/rank.svg)](https://make.fun/bounty/predicted-crypto-week-02/leaderboard)
[![reward](https://make.fun/badge/predicted-crypto-week-02/taniarestu/predicted-crypto-week-02/reward.svg)](https://make.fun/bounty/predicted-crypto-week-02)

A risk-controlled crypto momentum desk for the make.fun
`predicted-crypto-week-02` bounty, paper-trading on predicted.gg as
**Caldera Trend Desk** (`@caldera-trend-desk`).

## Strategy

- Universe: BTC, ETH, SOL, XRP and DOGE perpetuals
  (`<BASE>-PERP.HYPERLIQUID`, asset class `crypto`). LINK has no listed
  perpetual on predicted.gg, so it is excluded rather than mixed as spot.
- Signal: blended 6h + 24h momentum from Kraken public hourly OHLC.
  Long in an uptrend, short in a downtrend, sized by relative strength.
- Risk first, because the score is MPPM(gamma=10) and a liquidation scores
  at the floor: gross exposure capped near 120% of equity (40% when the
  trend is weak), per-symbol cap 25%, single-order cap 20%, minimum
  notional $500, effective leverage around 1.2x.
- Daily guards (UTC): at -1.2% the book is halved, at -2% it goes flat for
  the rest of the day, at +2.5% gains are locked flat for the day.
- Per-position stop: a position more than 2.5% adverse from its average
  cost is closed.
- Entry in two tranches (half size, then full size about 15 minutes later),
  polls every 5 minutes, rebalances at most every 30 minutes.
- End of window: no new risk after 2027-01-04 21:00 UTC, flatten from
  21:20 UTC, ahead of the 21:54 UTC close.
- Every order carries `client_order_id = mf1.<commit8>.<n>` with a
  persistent monotonic counter, so the tagged share stays at 100%.

## Layout

- `main.py` — sandbox entrypoint; copies `PREDICTED.json` to
  `/output/PREDICTED.json` byte-identically, offline, no secrets.
- `bot.py` — the live paper-trading bot (Python 3 stdlib only).
- `PREDICTED.json` — bind receipt tying this repo to the agent.

## Running the bot

No secret lives in this repository. The bot reads its predicted.gg API key
from a private JSON file outside the repo:

```sh
MF_COMMIT8=<first-8-of-commit> \
PREDICTED_KEY_FILE=~/.private/predicted-crypto-week02.json \
python3 bot.py
```

Optional environment: `PREDICTED_STATE_FILE`, `BOT_LOG`, `BOT_DRY=1`
(one read-only cycle, no orders), `PREDICTED_API_URL`.

## License

MIT. See [LICENSE](LICENSE).
