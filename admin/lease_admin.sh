#!/usr/bin/env bash
# 管理者用: 緊急停止の状態確認・手動停止・解除。管理者のAWS認証情報で実行する(エージェントには実行権限がない)。
#
#   lease_admin.sh status      凍結中か、承認待ちの依頼があるかを表示
#   lease_admin.sh stop        ボタンと同じ緊急停止を手動で実行
#   lease_admin.sh unfreeze    緊急停止を解除し、貸出を再開できる状態にする
#
# 使うプロファイルは AWS_PROFILE で指定する。
set -euo pipefail

action="${1:-}"
case "$action" in
  status|stop|unfreeze) ;;
  *) sed -n '2,9p' "$0"; exit 2 ;;
esac

out="$(mktemp)"
trap 'rm -f "$out"' EXIT

payload="$(printf '{"action":"%s","who":"%s"}' "$action" "$(id -un)")"
aws lambda invoke --function-name kiro-lease-admin \
  --cli-binary-format raw-in-base64-out --payload "$payload" "$out" >/dev/null
cat "$out"; echo
