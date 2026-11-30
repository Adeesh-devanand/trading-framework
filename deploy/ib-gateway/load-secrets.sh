#!/bin/bash
# Write IB Gateway credentials from SSM Parameter Store into root-only files. Run by ib-gateway.service
# (as root) before the container starts. Values are never printed.
#   /trading/ibkr/paper_user       SecureString  (exists)
#   /trading/ibkr/paper_password   SecureString  (exists)
#   /trading/ibkr/read_only        String, "yes" or "no"; missing means "yes"
set -euo pipefail
REGION="${AWS_REGION:-us-east-2}"
AWS="$(command -v aws || true)"
[ -n "$AWS" ] || AWS=/snap/bin/aws          # Ubuntu's AWS CLI is a snap; systemd's PATH lacks /snap/bin
get() { "$AWS" ssm get-parameter --region "$REGION" --with-decryption --name "$1" --query Parameter.Value --output text; }

user=$(get /trading/ibkr/paper_user)
pass=$(get /trading/ibkr/paper_password)
ro=$("$AWS" ssm get-parameter --region "$REGION" --name /trading/ibkr/read_only \
       --query Parameter.Value --output text 2>/dev/null || echo yes)
case "$ro" in yes|no) ;; *) ro=yes ;; esac

install -d -m 0700 -o root -g root /etc/trading
umask 077
printf 'TWS_USERID=%s\nREAD_ONLY_API=%s\n' "$user" "$ro" > /etc/trading/ib-gateway.env.tmp
printf '%s' "$pass" > /etc/trading/ibkr_password.tmp
unset user pass
mv /etc/trading/ib-gateway.env.tmp /etc/trading/ib-gateway.env
mv /etc/trading/ibkr_password.tmp /etc/trading/ibkr_password
echo "IB Gateway secrets written (READ_ONLY_API=$ro)"
