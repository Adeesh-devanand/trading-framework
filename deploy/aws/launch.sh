#!/bin/bash
# Phase 0: create the trading host. Run from your WSL terminal (AWS SSO logged in), from the repo root:
#   bash deploy/aws/launch.sh
# Creates: IAM role + instance profile "trading-host", an S3 backup bucket, a security group with NO
# inbound rules (access is through SSM only), and one EC2 instance with an encrypted 100 GB gp3 disk.
# Safe to rerun: existing role, profile, bucket and security group are reused. It refuses to start a
# second instance if one tagged Name=trading-host is already running or stopped.
set -euo pipefail

PROFILE="${AWS_PROFILE_NAME:-vetra-admin}"
REGION="${AWS_REGION_NAME:-us-east-2}"
TYPE="${INSTANCE_TYPE:-t4g.large}"
DISK_GB="${DISK_GB:-100}"
NAME=trading-host
AWS="aws --profile $PROFILE --region $REGION"
HERE="$(cd "$(dirname "$0")" && pwd)"

ACCOUNT=$($AWS sts get-caller-identity --query Account --output text)
BUCKET="${BACKUP_BUCKET:-trading-host-backup-$ACCOUNT}"
echo "account $ACCOUNT, region $REGION, type $TYPE, bucket $BUCKET"

existing=$($AWS ec2 describe-instances \
  --filters "Name=tag:Name,Values=$NAME,trading-box" "Name=instance-state-name,Values=pending,running,stopping,stopped" \
  --query 'Reservations[].Instances[].[InstanceId,Tags[?Key==`Name`]|[0].Value]' --output text)
if [ -n "$existing" ]; then
  echo "A trading host already exists:"; echo "$existing"
  echo "Not creating another. Use the existing host (see deploy/README.md)."
  exit 1
fi

echo "== IAM role and instance profile"
if ! $AWS iam get-role --role-name "$NAME" >/dev/null 2>&1; then
  $AWS iam create-role --role-name "$NAME" --assume-role-policy-document "file://$HERE/trust-policy.json" >/dev/null
fi
$AWS iam attach-role-policy --role-name "$NAME" --policy-arn arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore
sed -e "s/__REGION__/$REGION/g" -e "s/__ACCOUNT__/$ACCOUNT/g" -e "s/__BUCKET__/$BUCKET/g" \
  "$HERE/host-policy.json" > "/tmp/$NAME-policy.json"
$AWS iam put-role-policy --role-name "$NAME" --policy-name "$NAME-inline" --policy-document "file:///tmp/$NAME-policy.json"
rm -f "/tmp/$NAME-policy.json"
if ! $AWS iam get-instance-profile --instance-profile-name "$NAME" >/dev/null 2>&1; then
  $AWS iam create-instance-profile --instance-profile-name "$NAME" >/dev/null
  $AWS iam add-role-to-instance-profile --instance-profile-name "$NAME" --role-name "$NAME"
  echo "waiting for the instance profile to propagate"
  sleep 15
fi

echo "== S3 backup bucket"
if ! $AWS s3api head-bucket --bucket "$BUCKET" >/dev/null 2>&1; then
  $AWS s3api create-bucket --bucket "$BUCKET" --create-bucket-configuration "LocationConstraint=$REGION" >/dev/null
  $AWS s3api put-public-access-block --bucket "$BUCKET" --public-access-block-configuration \
    BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
  $AWS s3api put-bucket-versioning --bucket "$BUCKET" --versioning-configuration Status=Enabled
fi

echo "== Security group (no inbound rules)"
VPC=$($AWS ec2 describe-vpcs --filters Name=isDefault,Values=true --query 'Vpcs[0].VpcId' --output text)
SG=$($AWS ec2 describe-security-groups --filters "Name=group-name,Values=$NAME" "Name=vpc-id,Values=$VPC" \
  --query 'SecurityGroups[0].GroupId' --output text)
if [ "$SG" = "None" ]; then
  SG=$($AWS ec2 create-security-group --group-name "$NAME" --vpc-id "$VPC" \
    --description "trading host: no inbound, SSM only" --query GroupId --output text)
fi

echo "== Instance"
case "$TYPE" in
  t4g.*|m7g.*|c7g.*|m8g.*|c8g.*|r7g.*|r8g.*) ARCH=arm64 ;;
  *) ARCH=x86_64 ;;
esac
AMI=$($AWS ssm get-parameter --name "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-$ARCH" \
  --query Parameter.Value --output text)
ID=$($AWS ec2 run-instances --image-id "$AMI" --instance-type "$TYPE" \
  --iam-instance-profile "Name=$NAME" --security-group-ids "$SG" \
  --metadata-options HttpTokens=required,HttpEndpoint=enabled \
  --block-device-mappings "DeviceName=/dev/xvda,Ebs={VolumeSize=$DISK_GB,VolumeType=gp3,Encrypted=true,DeleteOnTermination=false}" \
  --user-data "file://$HERE/../host/bootstrap.sh" \
  --tag-specifications "ResourceType=instance,Tags=[{Key=Name,Value=$NAME}]" "ResourceType=volume,Tags=[{Key=Name,Value=$NAME}]" \
  --query 'Instances[0].InstanceId' --output text)
echo "instance $ID starting; waiting until it is running"
$AWS ec2 wait instance-running --instance-ids "$ID"
echo
echo "Done. Instance: $ID   Backup bucket: $BUCKET"
echo "Bootstrap takes a few minutes. Then connect with:"
echo "  aws ssm start-session --target $ID --profile $PROFILE --region $REGION"
echo "and follow deploy/README.md from 'Phase 0, after launch'."
