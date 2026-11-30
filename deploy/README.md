# TWS switch runbook

Moves the paper account from the Client Portal Web API on the KiroCrew box to IB Gateway (TWS API) on
`trading-box`. Background: [ARCHITECTURE.md section 5](../docs/ARCHITECTURE.md).

**trading-box**: `i-0d592d9f8e7384f99`, private IP 172.31.47.159, Ubuntu 24.04 x86_64, `t3.large`,
user `ubuntu`, instance role `trading-box`. Docker 29 with the compose plugin, AWS CLI (snap). The repo
is checked out at `/home/ubuntu/trading-framework` with its venv in `.venv`. The Discord poller already
runs there as `discord-poller.service`.

Where each command runs:
- **WSL**: your WSL terminal with the `vetra-admin` AWS SSO profile.
- **BOX**: a shell on trading-box (SSM session, or SSH from the KiroCrew box).
- **KC**: an SSM shell on the KiroCrew box (the KiroCrew built-in terminal cannot use sudo).

## Status (2026-11-30)

- Phase 0 done: trading-box exists and has the paper username and password in
  `/trading/ibkr/paper_user` and `/trading/ibkr/paper_password` (SecureString).
- Phase 1 done (08:53 UTC): image pulled, files installed under `/opt/ib-gateway/`.
- Phase 2 done (08:58-09:02 UTC): Client Portal services on the KiroCrew box disabled; IB Gateway logged
  in to the paper account (Simulated Trading) with the read-only API; `check_gateway.py` passed.
  - The paper account's base currency is CAD (net liquidation 25,000.00 CAD, 0 positions).
  - IB Gateway 10.50 negotiates server version 223 with IBKR's `ibapi` client (NautilusTrader's
    adapter needs 213+). `ib_async` reports 178 because that is its own maximum.
  - Still to do: rerun the check after the 11:45 PM New York restart.
- Write access on (09:23 UTC, at Adeesh's request, before the account layer): `/trading/ibkr/read_only`
  is `no` and IBC set the Read-Only API checkbox to false. A what-if SPY limit order was accepted
  (margin and commission estimate returned, nothing placed). Until the account layer exists, any process
  on trading-box that connects to 127.0.0.1:4002 can place paper orders with no caps or HALT.
- Host hardening done (2026-11-30): `broker`, `bots`, `observer` users; firewall on 4002/4004; code in
  `/opt/trading-framework/current`; Discord poller runs as `bots`. See "Trading host" below.
- Phase 3 order tests: wait for the account layer's live broker and socket API.

## Phase 1: install IB Gateway (no login yet)

1. **BOX**, from the repo checkout:

   ```
   sudo bash deploy/ib-gateway/install.sh
   .venv/bin/pip install -r requirements.txt        # (2026-11-30: ib_async now only in /opt/ibkr-data/venv)
   ```

   Pulls `ghcr.io/gnzsnz/ib-gateway:10.50.1h` (stable channel, IBC 3.24.2), installs the compose file
   and secret loader into `/opt/ib-gateway/` and the unit into `/etc/systemd/system/`, all root-owned.
   The unit is **not enabled or started**, because starting it logs in to the paper account and logs
   out the Client Portal gateway.

## Phase 2: cut over and verify read-only

2. **WSL**: make sure the gateway starts read-only:

   ```
   aws ssm put-parameter --name /trading/ibkr/read_only --type String --value yes --overwrite --region us-east-2 --profile vetra-admin
   ```

   (Without the parameter the loader also defaults to read-only.)

3. **KC**: stop the Client Portal gateway, its auto-login timer and both brokers:

   ```
   sudo bash /home/ec2-user/workplace/backtest/deploy/kirocrew-box/cutover.sh
   ```

   From here the `ibkr-analyst` and `ibkr-paper-trader` agents have no broker. Don't log in to the
   paper username anywhere else (portal, app) while IB Gateway runs; IBKR allows one session.

4. **BOX**: start IB Gateway and watch the login (1-2 minutes):

   ```
   sudo systemctl enable --now ib-gateway
   sudo journalctl -u ib-gateway -f
   ```

5. **BOX**: run the read-only check:

   ```
   .venv/bin/python deploy/checks/check_gateway.py
   ```

   It must end with `ALL CHECKS PASSED`. It checks that every account is a paper (`DU...`) account,
   the account summary, positions, server time, and SPY daily and 1-minute history. It connects with `readonly=True` and
   never places orders.

6. Leave it running through IB Gateway's nightly restart (11:45 PM New York) and rerun the check the
   next morning.

## Phase 3: orders on paper (after the account layer exists)

Waits for the framework's account layer (ARCHITECTURE.md 3.5) and the users and firewall
(ARCHITECTURE.md section 6), so that every order goes through per-bot limits, HALT and the audit log
and nothing else can reach port 4002. Write access is already on (see Status). Then:

- Run the order tests in ARCHITECTURE.md section 5, Phase 3, including the firewall check.

## Trading host: users, firewall, live code

One-time, as `ubuntu` on trading-box, from `/home/ubuntu/trading-framework` at the commit to deploy:

```
sudo bash deploy/host/setup-users.sh          # broker, bots, observer, /var/lib/trading/*
sudo bash deploy/host/move-discord-to-bots.sh  # ~/.discord-watch -> /home/bots (stops the poller)
bash deploy/host/deploy.sh <ref>               # code to /opt/trading-framework/current, poller unit
sudo systemctl enable --now discord-poller.service
sudo bash deploy/host/install-firewall.sh      # rules now and at every boot
sudo bash deploy/ib-gateway/install.sh && sudo systemctl restart ib-gateway   # pinned subnet
sudo install -m 0644 deploy/ibkr-data/ibkr-data.service /etc/systemd/system/ && sudo systemctl daemon-reload
sudo bash deploy/checks/check_firewall.sh      # must print "0 failed"
```

Later deploys: `bash deploy/host/deploy.sh origin/main`. Run the gateway check as root
(`sudo /opt/ibkr-data/venv/bin/python deploy/checks/check_gateway.py`; `ib_async` lives only in that
env, because its `tzdata<2026` pin cannot be installed next to `nautilus_trader`): `ubuntu` can no
longer reach 4002. Discord tools run as `bots`, for example
`sudo -u bots python3 /opt/trading-framework/current/ingest/discord/gapfill.py`.

## Rollback

1. **BOX**: `sudo systemctl disable --now ib-gateway` (first, or the two logins keep knocking each
   other off).
2. **KC**: `sudo bash /home/ec2-user/workplace/backtest/deploy/kirocrew-box/rollback.sh`

## Files

- `ib-gateway/docker-compose.yml`: the pinned image, paper mode, API on `127.0.0.1:4002` only, no VNC.
- `ib-gateway/load-secrets.sh`: reads the login and the read-only flag from SSM into `/etc/trading/`
  (directory root-only, 0700). The password file is owned by uid 1000 (the container's `ibgateway`
  user) with mode 0400, because the container reads it through a bind mount. Finds the snap AWS CLI,
  which systemd's PATH lacks.
- `ib-gateway/ib-gateway.service`: runs `docker compose up` after the loader.
- `ib-gateway/install.sh`: copies the three files to root-owned locations and pulls the image.
- `checks/check_gateway.py`: Phase 2 read-only check (run as root since the firewall).
- `checks/check_firewall.sh`: firewall and user-separation check.
- `host/setup-users.sh`, `host/move-discord-to-bots.sh`: users, directories, the poller's data.
- `host/firewall.sh`, `host/trading-firewall.service`, `host/install-firewall.sh`: the firewall.
- `host/deploy.sh`: puts a commit in `/opt/trading-framework/releases/` and switches `current`.
- `kirocrew-box/cutover.sh`, `kirocrew-box/rollback.sh`: stop or restart Client Portal on the KiroCrew box.
