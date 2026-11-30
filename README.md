# Trading framework

Backtesting and live-trading framework for multiple bots on one IBKR account.
The same bot code runs in backtest and live; only the southbound side changes.

- **Raw streams** (bars, Discord, news, SEC) stored unchanged as Parquet, one file per stream per day.
- **Preprocessors** turn raw streams into processed queues (bar aggregates, indicators, summaries).
  Processed events are stamped with the time they were produced.
- **Bots** subscribe to queues and wake on their own cadence.
- **Account layer** splits one IBKR account into virtual sub-accounts and records which bot owns which shares.
- **Southbound**: NautilusTrader simulated exchange in backtests; IB Gateway (TWS API) live.
- **LLM layer**: one interface (Amazon Bedrock, Jev), every call cached by inputs + prompt version + model.

Status: design. Start with [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md); setup for every source is in
[docs/SETUP.md](docs/SETUP.md).

## Layout

- `docs/` – architecture (including the TWS switching plan) and setup steps.
- `deploy/` – TWS switch runbook and scripts: trading host launch, IB Gateway in Docker, checks, cutover.
- `ingest/discord/` – Discord alt-account poller, one-year backfill, feeder, helpers.
- `ingest/news/` – SEC, Finnhub, ApeWisdom and Bank of Canada fetchers (from the trading-desk workflow).
- `legacy/clientportal/` – the current Client Portal Web API brokers, auto-login and MCP servers, kept for
  reference while they are rebuilt on the TWS API. Not used by the framework.
- `experiments/` – probes and spikes (NautilusTrader spike, data-source probes).
- `data/`, `runs/` – local data store and run output, git-ignored.

## Secrets

Never commit keys. IBKR, Alpaca and Finnhub credentials are read at runtime from SSM Parameter Store
(on the trading host) or chmod-600 files outside the repo.
