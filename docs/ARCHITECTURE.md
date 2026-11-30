# Architecture

This document is the contract for everything built on this framework: data sources, preprocessors,
bots and strategies. Read it before adding any of those. It also contains the plan for moving from the
IBKR Client Portal API to IB Gateway (TWS API).

Status: design, 2026-11-30. Nothing below is implemented yet except where marked **exists**.
The account layer's core (section 3.5) **exists** in `framework/account/`, tested against a fake broker.

## 1. Scope

**V1**
- Several bots run at the same time on one IBKR account, each with its own virtual sub-account.
- Bots wake on a schedule as often as every 5 minutes (M5) during regular trading hours. Swing and
  portfolio bots wake once a day or once a week; intraday bots wake every M5 bar (section 3.4).
- Intraday trading uses a scanner, a dispatcher and a pool of trade slots (section 3.11).
- S&P 500 stocks only, long and short. **No options in this iteration**, in backtests or live.
- The same bot code runs in a backtest and live. Bar-only strategies can replay from 2016; anything
  that reads news or Discord is limited to about one year (section 3.1).

**Later (not V1)**
- Cadence faster than M5, and events steered into a running turn.
- Options, in backtests and live. History with bid/ask is not free.
- Live (real-money) account. V1 trades the paper account only.

**Out of scope for this framework**
- The bots and strategies themselves, the capital split between bots, and the train/test split of
  backtest windows. The framework makes these configurable; it does not decide them.

## 2. Layers

```
 RAW STREAMS      bars, corporate actions, Discord, news, SEC, Reddit attention, FX
                  stored unchanged, append-only (Parquet)
      |
 PREPROCESSORS    aggregates (daily/weekly bars), indicators, pairings,
                  market gate, scanner, Discord digests, news screening and summaries
                  output stamped with the time it was produced
      |
 QUEUES           one named topic per raw or processed stream
      |
 BOTS             subscribe to queues, wake on their own schedule, drain their queues
      |            ---- northbound interface: never changes between backtest and live ----
 ACCOUNT LAYER    virtual sub-accounts, per-bot ownership of shares, caps, HALT, audit log
      |            ---- southbound interface: swapped ----
 BROKER           backtest: NautilusTrader simulated exchange
                  live:     IB Gateway via the TWS API (paper account in V1)
```

Two rules hold everywhere:
1. **Nothing reads the computer's clock.** Every component asks the framework clock. Live it is real
   time; in a backtest it jumps to the timestamp of the next event.
2. **Nothing sees data before it existed.** An item becomes visible at its `ingest_ts` (section 3.1).
   A test fails the run if any component receives an item with `ingest_ts` later than the clock.

## 3. Components

### 3.1 Raw streams and the data store

Every item from every source is stored as an **event** with this envelope:

| field | meaning |
|---|---|
| `stream` | e.g. `bars.1m`, `discord.messages`, `news.finnhub`, `sec.filings` |
| `key` | instrument or channel the item belongs to, e.g. `AAPL`, `#live-trades` |
| `event_ts` | when it happened (bar close, message posted, article published, filing accepted) |
| `ingest_ts` | when a live system could first have seen it. Visibility is by this field. |
| `provenance` | `live` (recorded as it arrived) or `backfill` (fetched later from history) |
| `source` | provider and endpoint, e.g. `alpaca.v2.bars.sip` |
| `payload` | the provider's fields, unchanged |

For backfilled data, `ingest_ts` is estimated: bar close time for bars, publish time for news,
acceptance time for SEC filings, message time for Discord. Reports always split results by provenance.

**Layout** (git-ignored, under `data/`):

```
data/raw/<stream>/<key>/<YYYY-MM-DD>.parquet      one file per stream, key and day
data/processed/<preprocessor>/<version>/<key>/<YYYY-MM-DD>.parquet
data/llm-cache/<backend>/<model>/                  see 3.7
```

Raw files are never edited. A correction is a new file version, never an overwrite.

**Read-through cache.** Each source implements one interface:

```python
class Source:
    stream: str
    def fetch(self, key: str, start: datetime, end: datetime) -> list[Event]: ...
```

The store asks a source only for days it does not have, writes them, and serves from disk from then on.
Reruns therefore read identical data. The backtest runner prefetches one simulated day ahead so the
replay does not stall on rate limits.

**Archive-only sources** must be recorded continuously from now on, because their history disappears
or never existed: Finnhub news (free tier keeps about one year), ApeWisdom (no history), and Discord
(the live poller is the only source of edits-free, as-seen messages).

**Sources (V1)**

| stream | source | history | notes |
|---|---|---|---|
| `bars.1m`, `bars.5m`, `bars.1d` | Alpaca SIP, `adjustment=raw` | 2016+ | includes delisted symbols; 10,000 bars per call, 200 calls/min |
| `bars.5m` (live) | IBKR via IB Gateway | recorded from go-live | 5-minute bars as seen live; compared with Alpaca (section 3.4) |
| `corporate_actions` | Alpaca | 2016+ | splits and dividends, applied on their dates |
| `discord.messages` | Discord alt account | 2025-11-28+ | **exists** (ingest/discord); threads skipped by decision |
| `news.finnhub` | Finnhub company-news | ~1 year, sliding | fetch one day per call (about 250 items max per call); noisy |
| `news.alpaca` | Alpaca news | 2026-04-29+ | items arrive in batches at :01 and :31 |
| `sec.filings`, `sec.facts` | SEC EDGAR | decades | acceptance time to the second; use only values filed on or before the as-of date |
| `reddit.attention` | ApeWisdom | forward only | hourly snapshot |
| `fx.usdcad` | Bank of Canada Valet | years | daily |
| `universe.sp500` | membership by date | rebuilt | needed so backtests trade what was in the index that day |

Dropped after probing: GDELT (noisy, redundant), Finnhub non-news endpoints (current values only, so
they leak the future), IBKR 5-second bars (malformed), IBKR as the bulk history source (Alpaca is
about 40 times faster for the same bars).

### 3.2 Preprocessors

A preprocessor subscribes to one or more streams and publishes one output stream.

- Output events carry `event_ts = ingest_ts = the time the output was produced`, never the time of the
  inputs. A Discord digest built at 16:30 is visible from 16:30 and contains only messages from before.
- Deterministic preprocessors (daily bars from 1-minute bars, indicators, joins) are plain code.
- LLM preprocessors (news screening, summaries) go through the LLM layer (3.7) and are cached.
- Each preprocessor has a `version`. Changing its code or prompt bumps the version, and outputs are
  stored per version, so old backtests stay reproducible.
- In NautilusTrader terms a preprocessor is an **Actor** that publishes custom data on the message bus.

News screening (planned): exact and near-duplicate removal in code first (embeddings such as
`cohere.embed-v4:0`), then a model judges "noise or redundant?" against news published earlier only.
The verdict is stored as its own event with model and prompt version; articles are never deleted.
Check verdicts against about 100 hand-labelled articles before trusting them.

### 3.3 Queues

- One topic per stream, named like the stream: `bars.1d`, `discord.digest.daily`, `news.summary.daily`.
- Each bot subscribes to a set of topics. Events accumulate in the bot's queue between wake-ups.
- On wake-up the bot drains its queues and gets the events in `ingest_ts` order.
- Implemented on the NautilusTrader message bus (live and backtest use the same bus).

### 3.4 Bots (northbound interface)

Bots depend only on this framework's SDK, never on NautilusTrader or IBKR directly. If the engine
is replaced later, bots do not change.

```python
class Bot:
    id: str                         # unique; prefixes every order id
    schedule: Schedule              # e.g. "after close every trading day", "Friday after close"
    subscriptions: list[str]        # topic names
    config: dict                    # strategy parameters, model choices; hashed into run metadata

    def on_wake(self, ctx: Context) -> None: ...

class Context:
    now: datetime                   # framework clock, ET-aware
    queues: Queues                  # ctx.queues.drain("bars.1d") -> list[Event]
    data: AsOfData                  # point-in-time lookups (bars, filings) bounded by `now`
    account: Account                # the bot's own virtual sub-account (3.5)
    llm: LLM                        # cached model calls (3.7)
    log: Logger                     # structured; stored with the run
```

- `Schedule` uses the NYSE trading calendar (holidays, half days) in America/New_York.
- A bot wakes, reads, decides, places orders, and returns. The finest V1 schedule is every M5 bar close
  (09:35 to 16:00 ET), for example `Schedule.every_bar("5m", start="10:00", end="15:55")`.
- **M5 bars** are a raw stream (`bars.5m`), visible at the bar's close. Live they come from IBKR's
  5-minute bars (TWS `reqHistoricalData` with `keepUpToDate`); backfill comes from Alpaca's 5-minute
  bars. Intraday bots read M5; execution still runs on 1-minute bars (section 3.6).
- **Provider check.** IBKR and Alpaca build bars from different trade feeds, so a backtest on Alpaca
  bars and a live run on IBKR bars can see slightly different highs, lows and volume. Record IBKR's
  live `bars.5m` from the start and compare it with Alpaca's for the same days before trusting
  thresholds tuned on Alpaca history (for example RVOL).
- **Slow turns.** A turn that uses the LLM can outlast one M5 bar. Each bot's wakes run one at a time:
  if a turn is still running when the next wake is due, that wake is skipped (its events stay in the
  queue for the next turn) and the skip is logged. Live, the turn's wall time decides this; in a
  backtest, the turn's virtual thinking time (section 4) decides it, so both behave the same.
- Orders a turn places are stamped with the time the turn ends, not the time it started.
- `AsOfData` is the only way to look up history, and it refuses anything after `now`. LLM tools in a
  backtest (for example a research tool) must read through it instead of the live web.

### 3.5 Account layer

One IBKR account is split into virtual sub-accounts, one per bot. IBKR sees one netted account;
the account layer keeps the truth per bot. **Core exists** in `framework/account/`
(`tests/account/` covers every rule below against `FakeBroker`), including slot order ids, the
daily-loss breaker and the money manager. Not yet built: the NautilusTrader backtest broker, the IB
Gateway live broker, and the local API the `bots` user calls (section 6), which must map each caller
to its own `Account` handle.

**Ownership.** Every order id is `<bot_id>-<seq>`, or `<bot_id>-s<slot>-<seq>` for a slot-pool bot
(section 3.11). It is sent to IBKR as `orderRef`, and every fill is booked to the bot that owns the order. Bot ids are lowercase letters, digits and `_`, so the prefix is
unambiguous. A bot asks for a slot with `Account.submit(order, slot=n)` (`n` a non-negative integer);
`parse_order_id` splits an id and rejects anything malformed (leading-zero slot, missing `s`, extra
parts). Per bot the ledger keeps: cash, signed positions with average-cost basis, realized P&L,
commissions and borrow fees. A sell by a bot that holds no shares opens a short for that bot; it can
never reduce another bot's shares. Two bots may hold the same symbol in opposite directions; IBKR shows the net.

**State is the audit log.** Every change (allocation, limits, accepted or rejected order, fill, status,
borrow fee, symbol halt) is appended to a JSON-lines log, fsynced, and then applied from the record
that was written. A restart rebuilds the ledger by replaying the log through the same code. Records
are never edited. After a restart the live broker must also report its open orders and executions
since the last record; executions are idempotent on the broker's execution id.

**Reconciliation.** The sum of all bots' positions in a symbol must equal the broker's position.
Live position reports lag fills, so this runs after fills settle and on a timer, not inside each fill.
A mismatch halts new orders in that symbol (other symbols keep trading) until someone clears it by hand.
These also halt the symbol: a fill for an order the layer did not send, an overfill, and a fill whose
symbol or side does not match its order. The fill is still booked, because it really happened.

**Pre-trade checks** (values are configuration, `BotLimits`): max order notional, max position
notional, max gross and net exposure, max short exposure (0 = no shorting), orders per New York day,
open orders, an optional symbol allowlist, the daily-loss level (below), and no margin unless allowed (open buys must be covered by
the bot's cash). Exposure checks are worst case over the bot's open orders: each symbol is checked as if
all open buys filled and as if all open sells filled. Market orders are priced at the reference price,
plus a buffer (default 2%) for buys. If any input is missing (no price, shortable lookup failed) the
order is refused, never guessed. Account-wide: the HALT file stops all new orders; cancels still go through.

**Shorting.** Live: IBKR's shortable-shares data. Backtest: S&P 500 stocks are assumed borrowable.
Borrow fees accrue daily at a configurable annual rate on short notional / 360.

**Currency.** Each sub-account has one currency (USD for US stocks) and refuses orders in another.
The paper account's base currency is CAD; conversion and allocation are done only by the money
manager (below).

**Orders cross, they do not net.** If bot A buys and bot B sells the same symbol at once, both orders go
to the broker. Internal netting would save commissions but makes fills harder to simulate honestly.
Phase 3 must test whether IBKR's self-trade prevention rejects or cancels one side.

**Daily-loss circuit breaker.** `BotLimits.max_daily_loss` per bot and `AccountLimits.max_daily_loss`
for the whole account, in dollars (unset = off). A bot's day P&L is its equity now minus its equity at
the start of the New York day, less any allocation changes made that day. Equity is cash plus positions
marked at the latest price, so realized and unrealized losses both count (commissions and borrow fees
too). Marks come from fills and from `update_marks(prices)`, both written to the audit log, so replay
reproduces day P&L. The start-of-day baseline is the equity at the first record of the new NY day. The
breaker is checked after every fill and every mark update. A per-bot trip blocks that bot's new orders; an account-wide trip (sum of
all bots' day P&L) sets HALT. Cancels still go through. The trip is written to the audit log with that
day's losing fills (fills that realized a loss), and only a human can clear it
(`AccountManager.clear_breaker(operator, reason, bot_id=None)`, not on `Account`, so not on the bots'
API; no `bot_id` clears the account-wide trip and removes HALT). A new NY day does not clear a trip.
Clearing re-bases that day's P&L to zero from that moment, so the same loss does not re-trip at once. It is
a fault detector (stale data, a bug, a misread regime causing a run of losses for one reason), not a
strategy rule, so its level is set wide enough never to fire on a normal bad day.

**Money manager.** One component under the reserved id `money` (no bot may use it), with its own audit
records, owns money. Its caller identity is the id of the `Account` handle the call came through:
`mgr.account("money")` is its handle, and every money action on a bot's handle is refused with a reason
and an audit record. Only `money` can:
- change a bot's allocation, moving cash between the account's unallocated pool and the bot;
- place USD.CAD forex orders (IBKR secType CASH; a buy buys USD and pays CAD; the account's base
  currency is CAD). Fills update the pool's USD and CAD balances; commission is charged in CAD;
- record deposits and withdrawals into the pool, which cannot be made through the API, then reallocate after them;
- block new opening orders account-wide when excess liquidity or margin is thin
  (`block_entries(reason)`, `unblock_entries()`). A bot order is refused unless it only reduces the
  position: opposite to it and, with the bot's open orders on that side, no larger than it, so an
  order that would flip through zero is also refused. HALT stops everything, reductions included.

Allocation changes are `move_cash(bot_id, amount)` (positive: pool to bot, negative: bot to pool,
never below the bot's cash). A bot created by `add_bot` is funded directly and not from the pool.

A trading bot that tries any of these is refused. How capital is split between bots is policy, outside
the framework.

```python
class Account:                                   # framework/account/manager.py
    cash: Decimal
    positions: dict[str, Position]
    def equity(self) -> Decimal: ...
    def submit(self, order: OrderRequest) -> str: ...   # raises OrderRejected(reasons); nothing sent
    def cancel(self, order_id: str) -> None: ...        # own orders only
    def open_orders(self) -> list[Order]: ...
    def fills(self, since: datetime | None = None) -> list[Fill]: ...
```

### 3.6 Broker (southbound interface)

```python
class Broker(Protocol):                          # framework/account/broker.py
    def connect(self, on_fill, on_status) -> None: ...  # fills and cancel/reject updates
    def submit(self, order: BrokerOrder) -> None: ...
    def cancel(self, client_order_id: str) -> None: ...
    def positions(self) -> dict[str, Decimal]: ...
    def is_shortable(self, symbol: str) -> bool: ...
```

- **Backtest:** NautilusTrader `BacktestEngine` with its simulated exchange. Bots see daily or M5
  bars; execution runs on 1-minute bars. An order placed after the close fills in the next session.
- **Fill rule:** NautilusTrader fills a market order at the last completed bar's close plus slippage and
  has no next-bar-open mode (verified in `experiments/nt_spike.py`). We add a fill model: next 1-minute
  bar's open plus configurable slippage, plus IBKR commissions. Limit orders fill only if the bar trades
  through the price.
- **Live:** NautilusTrader `LiveNode` with its Interactive Brokers adapter, connected to IB Gateway
  (section 5). The account layer wraps it so limits, HALT and the audit log apply, and the firewall in
  section 6 makes the account layer the only way in.

### 3.7 LLM layer

```python
llm.call(backend="bedrock", model="anthropic.claude-haiku-5-5", prompt_id="news-screen",
         prompt_version=3, inputs={...}, output_schema=Schema, tools=None)
```

- **Backends:** Amazon Bedrock (Converse API, supports tool use) and Jev (TypeSafe AI decision model:
  typed answers with confidence, not text; reached over its own API, not on Bedrock).
- **Cache key:** hash of backend, model, model parameters, prompt id and version, inputs, and for
  multi-step tool use the whole conversation so far including tool results.
- **Stored with each entry:** response, input and output tokens, cost, latency, timestamp.
- **Modes:** `live` calls the model and stores the answer; `replay` uses the cache and calls the model
  only on a miss, within a token budget; `strict` treats a miss as an error.
- Bedrock batch inference (about half price) suits the first run of a new prompt version over a backtest.
- The model is a config value on each bot or preprocessor. Model choice is tuning, done later.

**Exists** (`framework/llm/`, tests in `tests/test_llm.py`): the Bedrock backend over Converse with
retries on throttling, structured output through one forced tool, an optional prompt-cache point after
the system prompt, the SQLite cache per backend and model, the three modes, a token budget, and cost
per call from the AWS price list (`framework/llm/models.py`). Model aliases: `haiku-4.5`, `sonnet-4.6`
(callable now), `haiku-5.5`, `sonnet-5.5` (held by AWS for this account, support case open).
`LLM.step()` runs one turn of a tool-using conversation, cached on the whole conversation so far.
`framework/agents/analyst.py` is the IBKR analyst: a tool-use loop over the read-only data broker
(`deploy/ibkr-data/`, 127.0.0.1:5001 on the trading host, TWS client id 41, paper accounts only).
Not built yet: the Jev backend, batch inference.

### 3.8 Run modes and speed

- `backtest`: events replayed as fast as possible.
- `backtest --speed Nx`: replay paced against wall time, for watching a run.
- `paper`: live data, IB Gateway paper account.
- `live`: real money. Not in V1, and needs a separate go-ahead.

### 3.9 Results and reproducibility

Each run writes `runs/<run_id>/` with: git commit, framework and bot config hashes, data-store
manifest (which raw and processed files were read), LLM cache hit and miss counts and cost, per-bot
equity curve, trades, fees, exposure, and a benchmark (configurable; SPY buy-and-hold by default).
A rerun with the same commit, config, data and a warm cache must produce identical results.

### 3.10 Lookahead guards (tests)

- No component receives an event whose `ingest_ts` is later than the clock.
- `AsOfData` refuses any query past `now`.
- Bars become visible at their close, never at their open (Alpaca stamps bars at the open; the store
  converts).
- Prices are raw; splits are applied on their dates. A bot never sees a split-adjusted price from the
  future.
- SEC values are filtered by filing date, so later restatements do not leak backwards
  (the old `trading-desk` `feeds.py` keeps the latest filed value; it must not be used as-is).
- Processed events are stamped with their production time.
- Scanner events (`setups.scored`, section 3.11) carry only features computable at the scan time. The
  setup evaluator (proposal, `docs/proposals/SCORING.md`) is the one component allowed to read later
  bars, and it runs after a backtest, outside the replay; its output never feeds back into that run.

### 3.11 Scanner, dispatcher and slot pool

Intraday trading is split into components that find trades and components that manage them.

```
 bars.5m, bars.1d, ...
      |
 MARKET GATE (preprocessor)   -> market.regime    trend up / trend down / chop / dangerous chop
      |
 SCANNER (preprocessor)       -> setups.scored    one event per candidate per scan
      |
 DISPATCHER (inside the slot-pool bot)
      |          assigns a passing setup to a free slot, or to a reserve slot if the bar is higher
 SLOTS 1..N                   one trade each: entry, management, exit
```

**Market gate.** A deterministic preprocessor that publishes `market.regime` for SPY at each M5 close.
Its rules are strategy config (not decided here); the framework only fixes the topic and that regime is
judged separately from any setup, so results can be split by regime.

**Scanner.** A preprocessor, not a bot, so it runs every M5 close with no account and cannot trade.
- **Watchlist.** It scores a list, not the whole market: a pre-open list built from daily bars, plus
  intraday additions (live: IBKR scanner hits; backtest: the same rule replayed on stored bars).
- **Persistence.** It tracks candidates across scans and passes a stock only after its condition
  (for example relative strength) has held for a configured number of bars.
- **Output.** One `setups.scored` event per candidate per scan: setup id, symbol, direction, features,
  regime at the time, score, and the scanner's version. A setup id is stable across scans, so the same
  stock re-flagged every bar is one setup, not many.

**Slot-pool bot.** One framework bot (one virtual sub-account) that owns N regular slots and M reserve
slots (V1 default under discussion: 4 + 2). It is a normal `Bot` on an M5 schedule; the dispatcher and
slots live inside it, so the bot SDK does not change.
- **Dispatcher.** On each wake it drains `setups.scored` and `market.regime`. A setup that passes the
  entry threshold goes to a free regular slot. If every regular slot is busy, it goes to a reserve slot
  only if it passes a higher threshold. Otherwise it is dropped and the drop is logged with its reason.
- **Slot.** Holds one trade from entry to exit as a state machine: `idle -> entering -> open -> exiting
  -> idle`. Each wake, each open slot re-reads its stock, SPY and the regime and decides hold, add,
  partial exit or exit. Exit and add rules are strategy config.
- **Limits** beyond the per-bot ones in 3.5: positions per sector, and the long/short imbalance of the
  book. Both are config.
- **Order ids** carry the slot: `<bot_id>-s<slot>-<seq>`, so fills, P&L and scores can be split per slot.
- Several slot-pool bots (say intraday and swing) may run side by side, each with its own capital.

**Scoring.** The framework records what is needed to score setups and trade management separately
(scan events, slot decisions, fills). How they are scored is a proposal: `docs/proposals/SCORING.md`.

## 4. Engine: NautilusTrader

- Version **1.231.0** (stable), pinned in `requirements.txt`. Python 3.12-3.14. The Linux wheels need
  glibc 2.35 or newer, so the trading host runs Ubuntu 24.04; Amazon Linux 2023 (glibc 2.34) cannot
  install it. The 2.0 line is still a release candidate and is not used.
- The spike below ran on 2.0.0rc6 and again on 1.231.0 on the trading host (2026-11-30) with identical results.
- Verified on a real day (2026-11-20, SPY 1-minute bars plus 62 Discord messages as custom data):
  custom data routes to strategies, timers work for virtual "thinking" time, no lookahead was seen,
  and fills and commissions are applied. See `experiments/nt_spike.py`.
- Mapping: preprocessors are Actors, queues are message-bus topics, the framework's bot runner is one
  Strategy per bot, the account layer sits between the runner and the order factory, the simulated
  exchange and the IB adapter are the two brokers.

## 5. TWS switching plan

Today the paper account runs through the Client Portal Web API on the KiroCrew box
(`legacy/clientportal/`). IBKR allows one login per username, so Client Portal and IB Gateway cannot
both be logged in to the paper account. The switch moves everything to IB Gateway on a dedicated trading host.

**Runbook and scripts: [deploy/README.md](../deploy/README.md).** Phases 0-2 are scripted; Phase 3 waits
for the account layer.

**Phase 0: trading host**
- New EC2 instance `trading-box`, separate from the KiroCrew box: `t3.large` (x86, 8 GB), 100 GB gp3,
  Ubuntu 24.04, us-east-2, no inbound ports except SSH from the KiroCrew box's security group.
  The KiroCrew agent has SSH access as `ubuntu` during setup; section 6 replaces that before bots trade.
- Instance role: `bedrock:InvokeModel` for the chosen models, `ssm:GetParameter` on the framework's
  parameters, S3 write to the backup bucket. Nothing else.
- Secrets in SSM Parameter Store (SecureString): IBKR paper username and password, Alpaca key and
  secret, Finnhub key, Discord alt token, Jev key.
- Docker installed; the framework deployed from git; Python 3.12 virtualenv with the pinned packages.

**Phase 1: IB Gateway in Docker (paper)**
- Image `ghcr.io/gnzsnz/ib-gateway:10.50.1h` (stable channel, IBC 3.24.2), **pinned**. The image moves from IBC to
  ibcontroller on `master` no earlier than 2027-01-10, which breaks compose and env files.
- `TRADING_MODE=paper`, password from a file (`TWS_PASSWORD_FILE`) written from SSM at start-up,
  `AUTO_RESTART_TIME` set for IBKR's daily restart, `READ_ONLY_API` from `/trading/ibkr/read_only`
  (missing means `yes`).
- API port bound to `127.0.0.1` only (container 4004 to host 4002 for paper). VNC off.
- Run by `ib-gateway.service` (systemd, root-owned files under `/opt/ib-gateway/`).

**Phase 2: verify read-only against the paper account**
- Before this phase, stop the Client Portal gateway, its auto-login timer and both brokers on the
  KiroCrew box (`deploy/kirocrew-box/cutover.sh`).
  The `ibkr-analyst` and `ibkr-paper-trader` agents lose their brokers from this point.
- Run `deploy/checks/check_gateway.py` (read-only): account summary, positions, 1-minute and daily
  history, server time. IB Gateway's server version must be 213 or newer for the NautilusTrader
  adapter's `ibapi` transport; the adapter needs a distinct `client_id` per process, not a multiple of 1000.

**Phase 3: orders on paper**
- `READ_ONLY_API=no` (done 2026-11-30). Route orders only through the account layer (limits, HALT,
  audit log), and turn on the users and firewall in section 6 first, so nothing else can reach port 4002.
- Tests: a small market order and cancel, a limit order, a short and cover, two bots in the same symbol
  with the ownership invariant holding, HALT blocking new orders, reconciliation after a gateway restart,
  opposite orders from two bots at once (self-trade prevention), and a connection to 4002 as `bots`
  being refused.

**Phase 4: tools for agents (optional)**
- Rebuild the read-only and trade MCP tools on the new host's account layer, if agents should still
  read the account or trade. Agents reach them over a private, authenticated channel, never over the
  public internet.

**Rollback:** the Client Portal install was removed from the KiroCrew box on 2026-11-30 (backup in
`/root/ibkr-clientportal-backup-2026-11-30.tgz` there; source in `legacy/clientportal/`). Rolling back
now means reinstalling it from those. For a quick stop, `sudo systemctl stop ib-gateway` on trading-box.

**Live account (later, separate decision):** IB Gateway with a live login needs its 2FA approved on
the IBKR app, typically about once a week; `AUTO_RESTART_TIME` avoids daily 2FA. Everything above
stays paper-only until then.

## 6. Trading host: users and firewall

Goal: the same guarantee the KiroCrew box had with Client Portal. Only the account layer can reach the
broker, so per-bot limits, HALT and the audit log apply even if a bot is buggy or an LLM misbehaves, and
agents can watch the box without being able to change it. All of this must be in place before bots
trade (Phase 3).

**Background: the KiroCrew box.** `guard.sh` sent every connection to `localhost:5000` (Client Portal)
through an `IBKR_GUARD` iptables chain that allowed only root and the broker service users, and reset
everyone else, including `ec2-user` and every agent. A second rule dropped port 5000 from outside.

**Users on trading-box**
- `ubuntu`: admin, for Adeesh over SSM. The only user with sudo or in the `docker` group.
- `broker`: runs the account layer as a systemd service. With `ibkr-data`, the only non-root user the
  firewall lets reach the gateway. Owns the audit log and HALT file directory (`/var/lib/trading/account/`, mode 0750).
  No sudo, no Docker, no login shell.
- `bots`: runs the framework's bot runner, the preprocessors and the data recorders. Trades only
  through `broker`'s local API (a Unix socket in `/run/trading/`, group `bots`). Reads the data store,
  writes its own run output. No sudo, no Docker, blocked from port 4002 and the container network.
- `observer`: the user KiroCrew agents SSH in as once bots trade. Member of `systemd-journal` and read
  access to logs, the audit log and `runs/`; can run the read-only check scripts. Cannot write code,
  config or state, cannot reach the gateway, no sudo. Deploys happen only through a git pull or deploy
  script Adeesh runs as `ubuntu`.
- `ibkr-data`: runs the read-only data broker (`deploy/ibkr-data/`, 127.0.0.1:5001) that the IBKR
  analyst calls. It connects with `readonly=True` and refuses non-paper accounts, so the firewall lets it
  reach 4002. The analyst itself needs no gateway access.
- `ibgateway` (uid 1000 inside the container): unchanged. The password file stays mode 0400 owned by
  uid 1000 under the root-only `/etc/trading/`.
- Secrets: the HALT file can be created by `ubuntu` or `broker`; the Discord token belongs to `bots`;
  Bedrock goes through the instance role, so no key on disk.

Agents still SSH in as `ubuntu`, which has passwordless sudo and Docker, so they could edit bots,
turn the firewall off or run commands in the container. `observer` already has the KiroCrew box's key;
removing that key from `ubuntu` is the step that closes this, and it happens before Phase 3.

**Firewall** (iptables, applied by `trading-firewall.service` before `ib-gateway.service` starts,
because Ubuntu does not restore iptables rules on boot)
- Clients connect to `127.0.0.1:4002`; Docker's root-owned `docker-proxy` relays to the container's
  port 4004. Rule 1, in `OUTPUT`: a new TCP connection to a local address on port 4002 is accepted only
  from uid 0, `broker` and `ibkr-data`, and rejected with a TCP reset otherwise.
- Rule 2, in `OUTPUT`: the same owner check for connections to the container subnet on port 4004, so
  nobody can skip the proxy. The compose file pins the network to `172.30.40.0/29` so this rule does
  not break when the container's address changes.
- Rule 3, in `DOCKER-USER`: drop new forwarded connections into the container subnet (replies to the
  container's own outbound connections still pass). The host reaches the container without forwarding.
- The rules live in `/usr/local/sbin/trading-firewall` (from `deploy/host/firewall.sh`). The unit has no
  stop action, and `ib-gateway.service` requires it, so a failed firewall keeps the gateway down.
- The published port stays bound to `127.0.0.1`; the security group allows only SSH from the
  KiroCrew box. Port 4002 is never open to the network.
- Check: `deploy/checks/check_firewall.sh` completes the API handshake as root, `broker` and
  `ibkr-data`, expects a reset as `bots`, `observer` and `ubuntu` on both 4002 and the container's 4004,
  and checks the user separation (no sudo/Docker, who can read the account dir, the Discord token and
  the journal).

**Live code** sits in `/opt/trading-framework/` (root-owned, read-only to every service user):
`releases/<sha>/` holds a `git archive` of one commit, `venvs/<hash>/` the Python env for its
`requirements.txt`, and `current` points at the live release. `deploy/host/deploy.sh <ref>`, run as
`ubuntu` from `/home/ubuntu/trading-framework`, fetches with the read-only deploy key, adds the release
and switches `current`; rolling back is the same command with an older commit. Services run from
`current`, never from a checkout an agent or `ubuntu` can edit.

**Build order**
1. Done 2026-11-30: users and directories (`deploy/host/setup-users.sh`); the Discord poller runs as
   `bots` from `current` (`deploy/host/move-discord-to-bots.sh`).
2. Done 2026-11-30: pinned subnet, `trading-firewall.service` (`deploy/host/install-firewall.sh`), the
   check passing with the gateway running.
3. Run the account layer as `broker` with its socket API; point the bot runner at the socket.
4. `observer` exists with the KiroCrew box's key. Left: remove that key from `ubuntu`.

## 7. Repository layout (target)

```
docs/            ARCHITECTURE.md, SETUP.md, proposals/ (designs not yet agreed)
framework/       clock, events, store, sources, preprocess, queues, bot SDK, account (exists), brokers, llm (exists), agents (exists), runner
ingest/          data recorders and backfills (Discord exists; news, bars, SEC to come)
bots/            bots, one package each (out of scope for the framework); rdt/ = RDT indicators and judgment packets
deploy/          trading host: compose file, systemd units, users, firewall, deploy script, checks
experiments/     probes and spikes
legacy/          Client Portal brokers (retired by the TWS switch) and the old Kiro trading-desk workflow
tests/           lookahead guards, account-layer invariants, fill model, reproducibility
data/, runs/     git-ignored
```

## 8. Known caveats

- Discord: edits are baked in, deleted messages are missing, threads are skipped, 93 messages are
  image-only, and volume fell from about 5,000 a month (Dec-Jan) to about 1,100 a month (Aug-Nov).
- Finnhub news: Yahoo is 75-85% of items, and many items for a ticker are not about it.
- Alpaca news starts 2026-04-29, comes from one provider (fiscal.ai), and lands up to 30 minutes late.
- Survivorship: prices for delisted names exist in Alpaca, but S&P 500 membership by date must be
  rebuilt (current list plus dated additions and removals) and spot-checked.
- One year of news and Discord history is short. Bar-only strategies should use 2016 onward, which
  includes the 2022 bear market. Results with fewer than about 30 trades per setup are not evidence.
