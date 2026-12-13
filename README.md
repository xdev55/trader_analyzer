# tradescope

Reconstructs how one Solana wallet trades: **every buy and sell it made, plus every
other trade on the same token around it**. You can then review entries and exits by
hand on charts and confirm the strategy (dip, bounce, dip + bounce, breakout,
momentum, snipe) from the data.

Default target: `haqq6qnVBCZt97amh9VUFZRFCkD6NJxoYifacCuqqqq`, last 7 days.

## How it works

```
1. wallet   Helius getTransactionsForAddress over the 7-day window (parallel time slices)
            -> every swap the wallet made (any DEX; SOL, WBTC, USDC... quotes)
2. meta     token name/symbol/supply (getAssetBatch) + creation time (oldest tx of the mint)
3. market   for each token: EVERY transaction from 10 min before the first trade to
            10 min after the last (or from token creation if it was < 1h old)
            -> the full tape: all buyers/sellers, sizes, prices, slot order
4. analyze  positions, ~150 indicators per trader trade, entry/exit labels, event study
5. serve    web UI + CSV exports
```

**Decoding** is DEX-agnostic. A swap is the opposite-signed change in a token balance
and a quote balance for a signer. SOL flow includes ATA rent and wrap/unwrap, so the
SOL figure is what actually went to the pool. Pump.fun TradeEvents, when present, give
exact SOL amounts and curve reserves. The wallet trades through its own router into the
Pump.fun bonding curve, and some of its curves are quoted in **WBTC**. Those are
converted to SOL/USD with 1-minute Binance closes.

Every fetch is **resumable**. Cursors are saved per time slice after every page, so
re-running a command continues where it stopped.

## Indicators per trader trade

For lookbacks of 5/15/30/60/120/300 s, using other traders' flow only:

| group | fields |
|---|---|
| price path | `chg_W` change over window, `dd_hi_W` vs window high, `depth_W` drop from high to the low after it, `rebound_W` off that low, `runup_W`, `range_pos_W`, `dd_ath` vs ATH |
| buy/sell volume | `buy_sol_W`, `sell_sol_W`, `net_sol_W`, `buy_ratio_W`, `avg_buy_W` |
| speed | `buys_W`, `sells_W`, `tps_W` (trades/s), `uniq_buyers_W`, `uniq_sellers_W` |
| trigger | previous trade by others (side, SOL, seconds/slots gap, same-slot count), streak of same-side trades, largest buy/sell in the last 5 s |
| context | token age, mcap (SOL/USD), size, venue, fee |
| after (forward) | `f_chg_W`, `f_max_W`, `f_min_W`, buy/sell flow after |
| sells | PnL at sell, peak gain since entry, drawdown from peak, seconds since entry, fraction of bag sold |

Positions: number of buys/sells (scale-in, exit chunking), hold time, time to first
sell, buy/sell span, PnL, max gain/drawdown while held, exit efficiency.

## UI

- **Overview**: KPIs (match against GMGN's bought/sold USD), daily PnL, hour-of-day,
  entry/exit label mix with win rates, distributions of hold time, PnL, buy size,
  entry mcap, token age, exit efficiency, scale-in and sell chunking.
- **Tokens**: every traded token. Click one to open it.
- **Token review**: four linked panes:
  1. market-cap candles (1s to 5m) with the trader's B/S markers
  2. buy vs sell SOL volume
  3. trade speed
  4. cumulative net flow
  
  Next to them: positions, the trader's trade list (press `j`/`k` to step), a full
  indicator panel for the selected trade, and the raw tape ±N s with the trader's rows
  highlighted and Solscan links.
- **Trades**: every trader trade with its key indicators, filters and CSV export.
- **Strategy**:
  - threshold editor that relabels everything live
  - label scorecards (n, win rate, PnL)
  - **event study**: the median price path and others' flow from −120 s to +120 s
    around entries and exits, which shows whether it buys dips, bounces or breakouts
  - indicator medians for wins vs losses
  - feature histograms and a scatter plot

## Run locally

```bash
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
cp .env.example .env                               # set HELIUS_API_KEY
python -m tradescope probe      # 1 request: tx rate of the wallet -> estimated pages
python -m tradescope run        # wallet -> meta -> market -> analyze (resumable)
python -m tradescope status     # progress
python -m tradescope serve      # http://localhost:8000
python -m tradescope export     # CSVs to data/exports/
```

Steps can be run on their own: `wallet`, `meta`, `market [--mint M]`, `analyze`.
Re-run `analyze` after changing `features`/`labels` in `config.yaml` (no refetch).

Smoke test without a Helius key (public RPC, small sample). It is slow because the public
RPC throttles `getTransaction`, so expect minutes per token:

```bash
TRADESCOPE_DB=data/sample.sqlite python scripts/sample_public_rpc.py --wallet-txs 100 --tokens 3
TRADESCOPE_DB=data/sample.sqlite python -m tradescope serve
```

## Quote tokens

Pump curves are not always quoted in SOL. This wallet also trades curves quoted in WBTC
and in other tokens (e.g. `SPCX…`).

- SOL, USDC, USDT, USD1, WBTC and cbBTC are priced from 1-minute closes.
- Any other quote token is priced in the `meta` step from Helius `price_info` (its
  current USD price, held fixed over the window).
- To set a price yourself, add the token under `quotes:` in `config.yaml`:
  `ref: FIXED_USD, usd: <price>`.
- Positions with a trade that can't be priced are marked `unpriced` and left out of PnL.

## Large wallets

The UI is built for hundreds of thousands of trader trades:

- Tables (Tokens, Trades) are sorted, filtered and paged on the server.
- Overview charts and the event study are computed on the server over every position.
- The Strategy page loads entries and exit triggers once (gzipped, about 4 MB at 22k positions; sampled
  above 40k each). Its scatter plot shows at most 4,000 dots.
- The API loads a compact column copy of the analysis at startup (about 15 s and 250 MB of RAM at 350k trader
  trades). It reloads it automatically after `analyze` runs again.

**Tokens without a complete market tape** still count toward P&L, hold times, sizes and timing. They get no
market indicators or entry/exit labels, because the only "market" for them would be the trader's own trades.
You can stop the market fetch early: the tokens fetched so far are a sample, and `analyze` labels only those.

## Cost and size

The wallet makes roughly 20 transactions a minute at peak, so 7 days can be 100k+
wallet transactions (1k+ pages). Market tapes are usually the larger part.
`probe` prints an estimate first. Tuning knobs in `config.yaml`:

- `helius.concurrency` and `max_rps`: lower them if you see many retries
- `market.pre_seconds` and `post_seconds`: smaller windows mean fewer pages
- `helius.max_pages_per_slice`: caps very hot tokens (marked "trunc" in the UI)

## Deploy to a VPS

Docker:

```bash
git clone <repo> /opt/tradescope && cd /opt/tradescope
cp .env.example .env && nano .env        # HELIUS_API_KEY, APP_USER, APP_PASSWORD
docker compose run --rm fetch            # the pipeline (re-run to resume)
docker compose up -d web                 # UI on 127.0.0.1:8000
# nginx in front: deploy/nginx.conf, then certbot --nginx -d your.domain
```

Long fetches: run them inside `tmux`/`screen`, or use
`docker compose run -d --rm fetch` and `docker compose logs -f`.

Without Docker: Python 3.11+, `pip install -e .`, then use `deploy/tradescope.service`
(systemd) together with `deploy/nginx.conf`.

Set `APP_USER`/`APP_PASSWORD` in `.env` to put HTTP basic auth on the UI.
