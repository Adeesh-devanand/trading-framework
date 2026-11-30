# Setup

How to set up each data source, the IBKR connection and the model backends. Secrets are never committed
and never pasted into chat. On the KiroCrew box they live in chmod-600 files; on the trading host they
live in SSM Parameter Store (SecureString) and are read at start-up.

Suggested SSM parameter names on the trading host:

```
/trading/alpaca/key_id        /trading/alpaca/secret_key
/trading/finnhub/key          /trading/discord/token
/trading/ibkr/paper_user      /trading/ibkr/paper_password
/trading/jev/key
```

Writing one from your own terminal (the value is prompted, not echoed, and not kept in shell history):

```
read -rsp "value: " V; echo; aws ssm put-parameter --name /trading/finnhub/key --type SecureString \
  --value "$V" --overwrite --region us-east-2 --profile vetra-admin; unset V
```

## Python environment

```
uv venv -p python3.12 .venv
uv pip install -r requirements.txt
```

`requirements.txt` pins `nautilus_trader==1.231.0`, the current stable release. Its Linux wheels need
glibc 2.35 or newer, so use Ubuntu 24.04 (glibc 2.39); Amazon Linux 2023 (glibc 2.34) cannot install it.

Version notes are in ARCHITECTURE.md section 4.

## Alpaca (bars, corporate actions, news)

1. Create a free Alpaca account and generate **paper** API keys (market data works the same, and the
   keys cannot touch real money).
2. KiroCrew box: run as `ec2-user` (not `ssm-user`, which cannot write to the home directory):

   ```
   ( umask 077; read -rp "Alpaca key ID: " k; read -rsp "Alpaca secret: " s; echo; read -rp "Alpaca endpoint: " e; \
     K="$k" S="$s" E="$e" python3 -c 'import json,os; json.dump({"key_id":os.environ["K"],"secret_key":os.environ["S"],"endpoint":os.environ["E"]}, open("/home/ec2-user/.trading-desk-secrets/alpaca.json","w"))'; \
     chmod 600 /home/ec2-user/.trading-desk-secrets/alpaca.json )
   ```

   Trading host: the two SSM parameters above.
3. Data comes from `https://data.alpaca.markets` regardless of the paper/live trading endpoint.
   Use `feed=sip` and `adjustment=raw` for bars. Free plan: 200 calls/min, latest 15 minutes withheld.
4. Check: `python3 experiments/probe_alpaca.py`.

## Finnhub (company news)

1. Free key from finnhub.io.
2. KiroCrew box: `/home/ec2-user/.trading-desk-secrets/finnhub.key` (chmod 600), or the
   `FINNHUB_API_KEY` environment variable. Trading host: `/trading/finnhub/key`.
3. Free tier: 60 calls/min, news back about one year. Query one day at a time; a multi-day query is
   silently cut at about 250 items.
4. Check: `python3 experiments/probe_finnhub.py`.

## SEC EDGAR (filings, fundamentals)

No key. SEC requires a descriptive User-Agent with a contact email on every request
(`sec_user_agent` in the config, e.g. `trading-framework yourname@example.com`). Keep to fewer than
10 requests per second. Endpoints used: `company_tickers.json`, `companyfacts`, daily filing indexes.

## ApeWisdom (Reddit attention) and Bank of Canada (USD/CAD)

No keys. ApeWisdom has no history, so it must be recorded hourly from day one.

## Discord (alt account, read-only)

Code: `ingest/discord/`. The scripts keep their working directory at `~/.discord-watch/` (`BASE`,
resolved from the running user's home directory); it will move into the framework config later.

- `poller.py`: live poller. Polls `GET /channels/{id}/messages` every 45 s for the channels in
  `filters.json`, with an honest User-Agent, and appends to `messages.log`. Stops on 401/403 and alerts.
  Never posts to Discord.
- `backfill.py`, `backfill2.py`: one-year history into `history.jsonl`, slow pacing (4-9 s between
  requests, longer breaks), resumable. Threads exist in the code but were skipped by decision
  (`--no-threads`).
- `discord_desk.py`: the KiroCrew feeder cron (drops greetings and emoji-only lines, filters to NYSE
  hours, batches by author priority). Depends on KiroCrew; it is kept for reference.
- `greetings.py`, `names.py`, `ledger.py` (trade-call parser), `check_sync.py`: helpers.

Setup:
1. Use the throwaway alt account only, never your main account.
2. Log in to the alt in a browser yourself (you solve any captcha), then save the account's
   `Authorization` request header value into the token file without echoing it:

   ```
   ( umask 077; read -rsp "Discord alt token: " T; echo; printf '%s' "$T" > /home/ec2-user/.discord-watch/token; unset T )
   ```

   Trading host: `/trading/discord/token`.
3. Copy `filters.example.json` to `filters.json` (channel ids to watch).
4. Run the poller as a service (systemd, `Restart=on-failure`), and make sure a stop raises an alert.
5. Check sync: `python3 check_sync.py`.

## IBKR

### Current: Client Portal Web API on the KiroCrew box (legacy)

Code and install scripts: `legacy/clientportal/`. Run each from an SSM shell with sudo:

- `install/setup.sh`: Client Portal gateway (`ibkr-gateway.service`, port 5000), read-only broker
  (`127.0.0.1:5001`), firewall guard so only the broker users can reach the gateway.
- `install/setup-autologin.sh`: Playwright auto-login for the **paper** username every 5 minutes.
  Prompts for the paper username and password and stores them in `/etc/ibkr-paper/credentials`
  (root and `ibkrlogin` only). `--reset-credentials` replaces them.
- `install/setup-trading.sh`: paper-only trade broker (`127.0.0.1:5002`) with caps from
  `/etc/ibkr-trade/limits.json` (re-read on every order), HALT file `/etc/ibkr-trade/HALT`, audit log
  `/var/log/ibkr-trade/orders.jsonl`.
- `install/update-broker.sh`: redeploys the read-only broker; `--rollback` restores the previous copy.

IBKR allows one session per username: logging in to the paper username anywhere else (portal, app)
logs the gateway out.

### Target: IB Gateway (TWS API) on the trading host

Follow [deploy/README.md](../deploy/README.md) (scripts in `deploy/`). The compose file is
`deploy/ib-gateway/docker-compose.yml`; credentials come from SSM through `deploy/ib-gateway/load-secrets.sh`.
Its main settings, for reference:

```yaml
services:
  ib-gateway:
    image: ghcr.io/gnzsnz/ib-gateway:10.50.1h
    restart: always
    environment:
      TWS_USERID: ${TWS_USERID}
      TWS_PASSWORD_FILE: /run/secrets/ibkr_password
      TRADING_MODE: paper
      READ_ONLY_API: "yes"          # "no" only from Phase 3
      AUTO_RESTART_TIME: "11:45 PM"
      TIME_ZONE: America/New_York
    secrets: [ibkr_password]
    ports:
      - "127.0.0.1:4002:4004"       # paper API, localhost only
secrets:
  ibkr_password:
    file: /etc/trading/ibkr_password  # written from SSM by the bootstrap script, chmod 600
```

## Amazon Bedrock

1. The trading host's instance role needs `bedrock:InvokeModel` (and `bedrock:InvokeModelWithResponseStream`
   if streaming) on the chosen models and inference profiles. The KiroCrew box's role cannot call Bedrock
   (its permissions boundary blocks it).
2. Some models must be enabled in the Bedrock console first, and newer ones are often callable only
   through a cross-region inference profile id (`us.` prefix), not the plain model id.
3. Anthropic models need the one-time use-case form per account (Bedrock console, Model access), and
   each newer model needs its Marketplace offer accepted (`aws bedrock list-foundation-model-agreement-offers`
   then `create-foundation-model-agreement`). Check with `aws bedrock get-foundation-model-availability`.
   Smoke test on the trading host: `python3 experiments/smoke_bedrock.py haiku-4.5`.
4. List what your account offers: `aws bedrock list-foundation-models --region us-east-2 --profile vetra-admin --query 'modelSummaries[].modelId' --output text`

## Jev (TypeSafe AI)

1. Create an account with TypeSafe AI and an API key; store it at `/trading/jev/key`.
2. Jev is not on Bedrock; it is called over TypeSafe's own API. Its cost does not come out of AWS credits.
3. Endpoint and request format: to be confirmed from TypeSafe's docs when the backend is built.
