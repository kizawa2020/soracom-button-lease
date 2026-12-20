#!/usr/bin/env bash
# Button Lease のAWS側(CloudFormation)をパッケージ作成からデプロイまで行う。
# パラメーターは毎回すべて指定する(指定しないパラメーターは既定値に戻るため)。
#
# 必須:
#   LEASE_AWS_PROFILE     デプロイに使うAWSプロファイル(IAMロール・Lambda等を作成できる権限)
# 任意(環境変数):
#   AWS_REGION            既定 ap-northeast-1
#   STACK_NAME            既定 button-lease
#   ARTIFACT_BUCKET       パッケージ置き場。既定 button-lease-artifacts-<アカウントID>-<リージョン>(無ければ作成)
#   NOTIFY_WEBHOOK_URL    Slack の Incoming Webhook URL。未指定なら NOTIFY_WEBHOOK_FILE から読む
#   NOTIFY_WEBHOOK_FILE   既定 ~/.kiro-lease/slack_webhook_url(URLを1行。権限600推奨。値は表示しない)
#   BUTTON_IMSI           使うボタンのIMSI(既定: 空。空の間はどのボタン操作も無視される)
#   BUTTON_NAME           既定 button-lease
#   DEBUG_EVENT           既定 1(ボタンのイベントをログに出す。運用では 0)
#
# 例:
#   LEASE_AWS_PROFILE=test01 deploy/deploy.sh
#   LEASE_AWS_PROFILE=test01 BUTTON_IMSI=440000000000001 DEBUG_EVENT=1 deploy/deploy.sh
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
BL="$(cd "$HERE/.." && pwd)"
PROFILE="${LEASE_AWS_PROFILE:?LEASE_AWS_PROFILE を指定してください}"
export AWS_REGION="${AWS_REGION:-ap-northeast-1}"
STACK_NAME="${STACK_NAME:-button-lease}"
BUTTON_NAME="${BUTTON_NAME:-button-lease}"
BUTTON_IMSI="${BUTTON_IMSI:-}"
DEBUG_EVENT="${DEBUG_EVENT:-1}"
NOTIFY_WEBHOOK_FILE="${NOTIFY_WEBHOOK_FILE:-${KIRO_LEASE_HOME:-$HOME/.kiro-lease}/slack_webhook_url}"
if [[ -z "${NOTIFY_WEBHOOK_URL:-}" && -s "$NOTIFY_WEBHOOK_FILE" ]]; then
  NOTIFY_WEBHOOK_URL="$(head -n1 "$NOTIFY_WEBHOOK_FILE" | tr -d '[:space:]')"
fi
NOTIFY_WEBHOOK_URL="${NOTIFY_WEBHOOK_URL:-}"
if [[ -n "$NOTIFY_WEBHOOK_URL" && ! "$NOTIFY_WEBHOOK_URL" =~ ^https://hooks\.slack\.com/ ]]; then
  echo "WARN: 通知先が Slack の Incoming Webhook ではありません(Slack形式で送信します)" >&2
fi
EXTERNAL_ID_FILE="${KIRO_LEASE_HOME:-$HOME/.kiro-lease}/funk_external_id"

die() { echo "ERROR: $*" >&2; exit 1; }

command -v aws >/dev/null || die "aws が見つかりません"
[[ -s "$EXTERNAL_ID_FILE" ]] || die "外部IDが未作成です。先に soracom/setup_soracom.sh external-id を実行してください"
[[ "$BUTTON_IMSI" =~ ^([0-9]{15})?$ ]] || die "BUTTON_IMSI は15桁の数字か空です"
[[ "$DEBUG_EVENT" =~ ^[01]$ ]] || die "DEBUG_EVENT は 0 か 1 です"

ACCOUNT="$(aws sts get-caller-identity --profile "$PROFILE" --query Account --output text)"
BUCKET="${ARTIFACT_BUCKET:-button-lease-artifacts-${ACCOUNT}-${AWS_REGION}}"

echo "プロファイル: $PROFILE / アカウント: $ACCOUNT / リージョン: $AWS_REGION"
echo "スタック: $STACK_NAME / パッケージ置き場: $BUCKET"
echo "ButtonImsi=${BUTTON_IMSI:-(空)} ButtonName=$BUTTON_NAME DebugEvent=$DEBUG_EVENT" \
     "通知=$([[ -n "$NOTIFY_WEBHOOK_URL" ]] && echo 'Slack(設定あり)' || echo 'なし(ログのみ)')"

# 1. パッケージ置き場(無ければ作成。公開ブロックつき)
if ! aws s3api head-bucket --bucket "$BUCKET" --profile "$PROFILE" >/dev/null 2>&1; then
  echo "S3バケットを作成します: $BUCKET"
  if [[ "$AWS_REGION" == "us-east-1" ]]; then
    aws s3api create-bucket --bucket "$BUCKET" --profile "$PROFILE" >/dev/null
  else
    aws s3api create-bucket --bucket "$BUCKET" --profile "$PROFILE" \
      --create-bucket-configuration "LocationConstraint=$AWS_REGION" >/dev/null
  fi
  aws s3api put-public-access-block --bucket "$BUCKET" --profile "$PROFILE" \
    --public-access-block-configuration \
    BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
fi

# 2. パッケージ作成(Python の __pycache__ は含めない)
rm -rf "$BL/src/__pycache__"
aws cloudformation package --template-file "$BL/template.yaml" \
  --s3-bucket "$BUCKET" --output-template-file "$BL/packaged.yaml" --profile "$PROFILE" >/dev/null
echo "パッケージを作成しました: $BL/packaged.yaml"

# 3. デプロイ(全パラメーターを指定)
aws cloudformation deploy --template-file "$BL/packaged.yaml" --stack-name "$STACK_NAME" \
  --capabilities CAPABILITY_NAMED_IAM CAPABILITY_AUTO_EXPAND \
  --parameter-overrides \
    "NotifyWebhookUrl=$NOTIFY_WEBHOOK_URL" \
    "FunkExternalId=$(cat "$EXTERNAL_ID_FILE")" \
    "ButtonImsi=$BUTTON_IMSI" \
    "ButtonName=$BUTTON_NAME" \
    "DebugEvent=$DEBUG_EVENT" \
  --no-fail-on-empty-changeset --profile "$PROFILE"

# 4. 出力値(次の手順で使う)
echo
echo "出力値:"
aws cloudformation describe-stacks --stack-name "$STACK_NAME" --profile "$PROFILE" \
  --query 'Stacks[0].Outputs[].[OutputKey,OutputValue]' --output text
