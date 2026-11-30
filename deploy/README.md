# TWS switch runbook

> **Conflict, read first (2026-11-30 08:50 UTC).** Another session already built a trading host,
> `trading-box` (Ubuntu 24.04, `t3.large`, user `ubuntu`), on branch `nautilus-stable`. This kit was
> written for a new Amazon Linux 2023 host and does not match it: **do not run `aws/launch.sh` or
> `host/bootstrap.sh`**. `launch.sh` now refuses if `trading-box` exists. Phases 1-2 (IB Gateway
> compose file, secret loader, unit, check, cutover, rollback) still apply once adapted to Ubuntu
> paths and packages.

Moves the paper account from the Client Portal Web API on the KiroCrew box to IB Gateway (TWS API) on a
dedicated trading host. Background and reasons: [ARCHITECTURE.md section 5](../docs/ARCHITECTURE.md).

Where each command runs is marked:
- **WSL**: your WSL terminal with the `vetra-admin` AWS SSO profile logged in.
- **HOST**: an SSM shell on the new trading host (`aws ssm start-session --target <instance-id> ...`).
- **KC**: an SSM shell on the KiroCrew box (the KiroCrew built-in terminal cannot use sudo).

## Phase 0: create the trading host

1. **WSL**, from a checkout of this repo:

   ```
   bash deploy/aws/launch.sh
   ```

   Creates the `trading-host` IAM role and instance profile (SSM access, `/trading/*` parameters,
   Bedrock invoke, the backup bucket), a backup bucket with versioning and public access blocked, a
   security group with no inbound rules, and a `t4g.large` instance with an encrypted 100 GB gp3 disk.
   The disk survives instance termination (`DeleteOnTermination=false`). About $55-60/month on demand.
   Override with `INSTANCE_TYPE=... DISK_GB=... bash deploy/aws/launch.sh`.

2. **WSL**: store the paper credentials in SSM. Values are prompted and not echoed:

   ```
   read -rp "IBKR paper username: " V; aws ssm put-parameter --name /trading/ibkr/paper_user --type SecureString --value "$V" --overwrite --region us-east-2 --profile vetra-admin; unset V
   read -rsp "IBKR paper password: " V; echo; aws ssm put-parameter --name /trading/ibkr/paper_password --type SecureString --value "$V" --overwrite --region us-east-2 --profile vetra-admin; unset V
   aws ssm put-parameter --name /trading/ibkr/read_only --type String --value yes --overwrite --region us-east-2 --profile vetra-admin
   ```

### Phase 0, after launch

3. **WSL**: `aws ssm start-session --target <instance-id> --profile vetra-admin --region us-east-2`

4. **HOST**: check the bootstrap finished, then show the deploy key:

   ```
   sudo tail -3 /var/log/trading-bootstrap.log
   sudo cat /home/trader/.ssh/id_ed25519.pub
   ```

   On GitHub: repo, then Settings, Deploy keys, Add deploy key. Paste it there and leave
   "Allow write access" off. (Kiro Crew's chat filter strips keys, so copy it from the SSM shell
   directly, not through chat.)

5. **HOST**: clone the repo as `trader`:

   ```
   sudo -u trader git clone git@github.com:Adeesh-devanand/trading-framework.git /opt/trading-framework
   ```

## Phase 1: install IB Gateway (paper)

6. **HOST**:

   ```
   sudo bash /opt/trading-framework/deploy/ib-gateway/install.sh
   ```

   Pulls `ghcr.io/gnzsnz/ib-gateway:10.50.1h` (stable channel, IBC 3.24.2), installs the unit and
   enables it, **but does not start it**. Starting it logs in to the paper account, which would log
   out the Client Portal gateway.

7. **HOST**: Python environment for the checks and, later, the framework:

   ```
   sudo -u trader python3.12 -m venv /home/trader/venv
   sudo -u trader /home/trader/venv/bin/pip install -q ib_async==2.1.0
   ```

## Phase 2: cut over and verify read-only

8. **KC**: stop the Client Portal gateway, its auto-login timer and both brokers:

   ```
   sudo bash /home/ec2-user/workplace/backtest/deploy/kirocrew-box/cutover.sh
   ```

   From here the `ibkr-analyst` and `ibkr-paper-trader` agents have no broker.

9. **HOST**: start IB Gateway and watch it log in (about 1-2 minutes):

   ```
   sudo systemctl start ib-gateway
   sudo journalctl -u ib-gateway -f
   ```

   Stop following with Ctrl-C once the log shows the login completed.

10. **HOST**: run the read-only check:

    ```
    sudo -u trader /home/trader/venv/bin/python /opt/trading-framework/deploy/checks/check_gateway.py
    ```

    It must end with `ALL CHECKS PASSED`. It checks the server version (the NautilusTrader IB adapter
    needs 213 or newer), that every account is a paper (`DU...`) account, the account summary,
    positions, server time, and SPY daily and 1-minute history. It never places orders.

11. Leave it running through IB Gateway's nightly restart (`AUTO_RESTART_TIME` 11:45 PM New York) and
    rerun the check the next morning.

## Phase 3: orders on paper (after the account layer exists)

Waits for the framework's account layer (ARCHITECTURE.md 3.5), so that every order goes through
per-bot limits, HALT and the audit log. Then:

- **WSL**: `aws ssm put-parameter --name /trading/ibkr/read_only --type String --value no --overwrite --region us-east-2 --profile vetra-admin`
- **HOST**: `sudo systemctl restart ib-gateway`
- Run the order tests listed in ARCHITECTURE.md section 5, Phase 3.

## Rollback

1. **HOST**: `sudo systemctl stop ib-gateway` (do this first, or the two logins keep knocking each
   other off).
2. **KC**: `sudo bash /home/ec2-user/workplace/backtest/deploy/kirocrew-box/rollback.sh`

## Files

- `aws/launch.sh`, `aws/host-policy.json`, `aws/trust-policy.json`: Phase 0 resources.
- `host/bootstrap.sh`: EC2 user data. Docker, the compose plugin (checksum-verified), Python 3.12,
  the `trader` user, `/etc/trading` (root only), the deploy key.
- `ib-gateway/`: compose file, SSM secret loader, systemd unit, installer.
- `checks/check_gateway.py`: Phase 2 read-only check.
- `kirocrew-box/cutover.sh`, `kirocrew-box/rollback.sh`: stop or restart Client Portal on the KiroCrew box.
