#!/usr/bin/env bash
# Button Lease の SORACOM 側設定を SORACOM CLI で行う。
#
#   external-id   Funk用IAMロールの外部IDを生成して保存する(値は表示しない)
#   discover      ボタン候補のSIMを一覧する
#   plan          apply で行う内容を表示する(何も変更しない)
#   apply         認証情報、グループ、Funk設定を作り、ボタンSIMをグループへ所属させる
#   verify        設定が意図どおりか確認する
#   members       SIMグループ(button-lease)に所属するデバイスの一覧と、利用ボタンかどうかを表示する
#   remove-device デバイスをSIMグループから外し、元のグループへ戻す(--imsi)
#   rollback      全デバイスを元のグループへ戻す(グループ・認証情報は削除しない)
#
# 使うボタンは1つ(1クリック=承認、長押し=緊急停止)。機能は SIMグループ「button-lease」に所属する
# デバイスで有効になり、グループにはバイナリパーサーと Funk の設定がある。所属しないSIMのボタン操作は
# Lambda に届かない。
#
# 例:
#   setup_soracom.sh external-id
#   setup_soracom.sh plan  --lambda-arn <ButtonFunctionArn> --role-arn <FunkRoleArn> \
#       --button 440000000000001=button-lease
#   setup_soracom.sh apply (planと同じ引数)
#
# 前提: soracom CLI(認証済みプロファイル)、jq。ボタンは日本カバレッジ。
set -euo pipefail

STATE_DIR="${KIRO_LEASE_HOME:-$HOME/.kiro-lease}"
EXTERNAL_ID_FILE="$STATE_DIR/funk_external_id"
STATE_FILE="$STATE_DIR/soracom_state.json"
CRED_ID="${CRED_ID:-kiro-lease-funk-invoke}"
GROUP_NAME="${GROUP_NAME:-button-lease}"
COVERAGE="${SORACOM_COVERAGE:-jp}"
BUTTON_TAG_NAME="soracom.gadgets"
BUTTON_TAG_VALUE="LTE-M-Button"

SORA=(soracom --coverage-type "$COVERAGE")
if [[ -n "${SORACOM_PROFILE:-}" ]]; then
  SORA+=(--profile "$SORACOM_PROFILE")
fi

cmd="${1:-}"
[[ $# -gt 0 ]] && shift || true

LAMBDA_ARN=""
ROLE_ARN=""
BUTTON=""    # 使うボタン IMSI=name(1つだけ)

die() { echo "ERROR: $*" >&2; exit 1; }

need() { command -v "$1" >/dev/null 2>&1 || die "$1 が見つかりません"; }

parse_args() {
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --lambda-arn) LAMBDA_ARN="${2:?}"; shift 2 ;;
      --role-arn)   ROLE_ARN="${2:?}"; shift 2 ;;
      --button)     [[ -z "$BUTTON" ]] || die "--button は1つだけ指定できます"
                    BUTTON="${2:?}"; shift 2 ;;
      *) die "不明な引数: $1" ;;
    esac
  done
}

validate_args() {
  [[ "$LAMBDA_ARN" =~ ^arn:aws:lambda:[a-z0-9-]+:[0-9]{12}:function:[A-Za-z0-9_-]+$ ]] \
    || die "--lambda-arn の形式が不正です(エイリアス/バージョン無しの関数ARN)"
  [[ "$ROLE_ARN" =~ ^arn:aws:iam::[0-9]{12}:role/[A-Za-z0-9+=,.@_/-]+$ ]] \
    || die "--role-arn の形式が不正です"
  [[ -n "$BUTTON" ]] || die "--button IMSI=名前 を指定してください"
  [[ "$BUTTON" =~ ^[0-9]{15}=[A-Za-z0-9_-]{1,32}$ ]] \
    || die "--button は IMSI(15桁)=名前(英数字と-_) の形式です: $BUTTON"
}

ensure_dir() { mkdir -p "$STATE_DIR"; chmod 700 "$STATE_DIR"; }

precheck() {
  need soracom
  need jq
  "${SORA[@]}" subscribers list --limit 1 >/dev/null 2>&1 \
    || die "SORACOM CLI で認証できません(soracom configure を確認してください)"
}

state_get() {  # state_get [jq options...] <jq-filter>  ファイルが無ければ空
  if [[ -f "$STATE_FILE" ]]; then jq -r "$@" "$STATE_FILE"; fi
}

state_set() {  # state_set [jq options...] <jq-filter>
  ensure_dir
  local cur="{}"
  [[ -f "$STATE_FILE" ]] && cur="$(cat "$STATE_FILE")"
  (umask 077; printf '%s' "$cur" | jq "$@" > "$STATE_FILE.tmp" && mv "$STATE_FILE.tmp" "$STATE_FILE")
}

# 実行 or 表示(DRY=1 のとき表示のみ)。実行時の標準出力は捨てる(認証情報等を画面に出さない)
run() {
  if [[ "${DRY:-0}" == "1" ]]; then
    echo "+ ${SORA[*]} $*"
  else
    "${SORA[@]}" "$@" >/dev/null
  fi
}

# 完了メッセージ(plan では出さない)
said() { [[ "${DRY:-0}" == "1" ]] || echo "$*"; }

credential_exists() {
  "${SORA[@]}" credentials list | jq -e --arg id "$CRED_ID" 'any(.[]; .credentialsId == $id)' >/dev/null
}

group_id_from_state() { state_get '.groupId // empty'; }

# 名前(タグ name)で既存のグループを探す。状態ファイルを失っても重複作成しないため。
group_id_by_name() {
  "${SORA[@]}" groups list --tag-name name --tag-value "$GROUP_NAME" --fetch-all \
    | jq -r '.[0].groupId // empty'
}

# 状態ファイル → 名前検索の順でグループIDを得る(無ければ空)
resolve_group_id() {
  local gid
  gid="$(group_id_from_state)"
  if [[ -z "$gid" ]]; then
    gid="$(group_id_by_name)"
    [[ -z "$gid" ]] || state_set --arg g "$gid" '.groupId=$g'
  fi
  printf '%s' "$gid"
}

# デバイスをグループへ所属させる(元のグループを状態ファイルへ記録してから)。使うボタンとして記録する。
assign_device() {  # assign_device <gid> <imsi> <name>
  local gid="$1" imsi="$2" name="$3" prev
  if [[ "${DRY:-0}" == "1" ]]; then
    echo "+ ${SORA[*]} subscribers set-group --imsi $imsi --group-id $gid   # $name"
    return
  fi
  prev="$("${SORA[@]}" subscribers get --imsi "$imsi" | jq -r '.groupId // ""')"
  # すでに対象グループに所属している場合は、元のグループが不明(rollbackではグループから外す)
  [[ "$prev" != "$gid" ]] || prev=""
  state_set --arg i "$imsi" --arg p "$prev" --arg n "$name" \
    '.button = $i
     | .buttons[$i] = ((.buttons[$i] // {}) + {name:$n})
     | if (.buttons[$i] | has("previousGroupId")) then . else .buttons[$i].previousGroupId=$p end'
  "${SORA[@]}" subscribers set-group --imsi "$imsi" --group-id "$gid" >/dev/null
  prev="$(state_get --arg i "$imsi" '.buttons[$i].previousGroupId // empty')"
  echo "グループ「$GROUP_NAME」に所属させました: $imsi ($name)  元のグループ: ${prev:-なし/不明}"
}

# ---------------------------------------------------------------------------
cmd_external_id() {
  ensure_dir
  if [[ -s "$EXTERNAL_ID_FILE" ]]; then
    echo "外部IDは作成済みです: $EXTERNAL_ID_FILE"
  else
    (umask 077; echo "kiro-lease-$(head -c 24 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 24)" > "$EXTERNAL_ID_FILE")
    echo "外部IDを作成しました: $EXTERNAL_ID_FILE"
  fi
  echo "CloudFormation には FunkExternalId=\$(cat $EXTERNAL_ID_FILE) で渡してください。"
}

cmd_discover() {
  precheck
  # ボタンは内蔵SIMのプランが plan-KM1(LTE-M)。タグ ${BUTTON_TAG_NAME}=${BUTTON_TAG_VALUE} は
  # ユーザーコンソールにボタンとして登録したものにだけ付くため、プランで拾う。
  echo "# プラン plan-KM1 のSIM(ボタン候補)"
  "${SORA[@]}" subscribers list --fetch-all \
    | jq -r '.[] | select(.subscription == "plan-KM1")
             | [.imsi, (.tags.name // "-"), (.subscription // "-"), (.status // "-"), (.groupId // "-")] | @tsv'
  echo "(列: IMSI / 名前 / プラン / 状態 / 現在のグループ。タブ区切り)"
}

build_bodies() {  # 作業用の一時ディレクトリにJSONを作る
  WORK="$(mktemp -d)"
  chmod 700 "$WORK"
  trap 'rm -rf "$WORK"' EXIT
  [[ -s "$EXTERNAL_ID_FILE" ]] || die "外部IDが未作成です。先に external-id を実行してください"
  local ext; ext="$(cat "$EXTERNAL_ID_FILE")"
  jq -n --arg role "$ROLE_ARN" --arg ext "$ext" \
    '{type:"aws-iam-role-credentials", description:"Button Lease: Funk invoke role",
      credentials:{roleArn:$role, externalId:$ext}}' > "$WORK/credentials.json"
  jq -n '[{key:"binaryParserEnabled",value:true},{key:"binaryParserFormat",value:"@button"}]' > "$WORK/air.json"
  jq -n --arg arn "$LAMBDA_ARN" --arg cred "$CRED_ID" \
    '[{key:"enabled",value:true},
      {key:"destination",value:{provider:"aws",service:"lambda",resourceUrl:$arn}},
      {key:"credentialsId",value:{"$credentialsId":$cred}},
      {key:"contentType",value:"json"},
      {key:"useSoracomBinaryFormat",value:false},
      {key:"skipStatusCode",value:false}]' > "$WORK/funk.json"
  jq -n '[{key:"enabled",value:false}]' > "$WORK/harvest.json"
  jq -n --arg name "$GROUP_NAME" '{tags:{name:$name, purpose:"button-lease"}}' > "$WORK/group.json"
}

show_plan_bodies() {
  echo "--- credentials(外部IDは伏せ字)"
  jq '.credentials.externalId="********"' "$WORK/credentials.json"
  echo "--- SoracomAir";     jq -c . "$WORK/air.json"
  echo "--- SoracomFunk";    jq -c . "$WORK/funk.json"
  echo "--- SoracomHarvest"; jq -c . "$WORK/harvest.json"
}

apply_all() {  # DRY=1 なら表示のみ
  local gid existing_cred=0
  # 1. 認証情報(Funk -> IAMロール)
  if [[ "${DRY:-0}" != "1" ]] && credential_exists; then existing_cred=1; fi
  if [[ $existing_cred -eq 1 ]]; then
    run credentials update --credentials-id "$CRED_ID" --body "@$WORK/credentials.json"
    said "認証情報を更新しました: $CRED_ID"
  else
    run credentials create --credentials-id "$CRED_ID" --body "@$WORK/credentials.json"
    said "認証情報を作成しました: $CRED_ID"
  fi

  # 2. SIMグループ「$GROUP_NAME」(状態ファイル、同名の既存グループの順に再利用し、無ければ作成)
  if [[ "${DRY:-0}" == "1" ]]; then
    echo "+ ${SORA[*]} groups create --body @group.json   # グループ名: $GROUP_NAME(同名の既存グループがあれば再利用)"
    gid="<group-id>"
  else
    gid="$(resolve_group_id)"
    if [[ -z "$gid" ]]; then
      gid="$("${SORA[@]}" groups create --body "@$WORK/group.json" | jq -r .groupId)"
      [[ -n "$gid" && "$gid" != "null" ]] || die "グループの作成に失敗しました"
      state_set --arg g "$gid" '.groupId=$g'
      said "SIMグループ「$GROUP_NAME」を作成しました: $gid"
    else
      said "既存のSIMグループ「$GROUP_NAME」を使います: $gid"
    fi
  fi

  # 3. グループ設定
  run groups put-config --group-id "$gid" --namespace SoracomAir     --body "@$WORK/air.json"
  run groups put-config --group-id "$gid" --namespace SoracomFunk    --body "@$WORK/funk.json"
  run groups put-config --group-id "$gid" --namespace SoracomHarvest --body "@$WORK/harvest.json"
  said "グループ設定を反映しました(バイナリパーサー @button、Funk、Harvest Data オフ)"

  # 4. デバイスをSIMグループへ所属させる(所属したデバイスで機能が有効になる)
  assign_device "$gid" "${BUTTON%%=*}" "${BUTTON#*=}"

  # 5. Lambda側(スタックのパラメーター)に設定する値
  echo
  echo "CloudFormation のパラメーターに設定する値:"
  echo "  ButtonImsi=${BUTTON%%=*}"
  echo "  ButtonName=${BUTTON#*=}"
}

# グループへのデバイス追加(group は apply 済みであること)

cmd_remove_device() {
  local imsi=""
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --imsi) imsi="${2:?}"; shift 2 ;;
      *) die "不明な引数: $1" ;;
    esac
  done
  [[ "$imsi" =~ ^[0-9]{15}$ ]] || die "--imsi にIMSI(15桁)を指定してください"
  precheck
  local prev
  if [[ "$(state_get --arg i "$imsi" '.buttons[$i] | type // empty')" != "object" ]]; then
    die "$imsi は状態ファイルに記録がありません(このスクリプトで追加したデバイスのみ外せます)"
  fi
  prev="$(state_get --arg i "$imsi" '.buttons[$i].previousGroupId // empty')"
  if [[ -n "$prev" ]]; then
    "${SORA[@]}" subscribers set-group --imsi "$imsi" --group-id "$prev" >/dev/null
    echo "戻しました: $imsi -> $prev"
  else
    "${SORA[@]}" subscribers unset-group --imsi "$imsi" >/dev/null
    echo "グループから外しました: $imsi"
  fi
  state_set --arg i "$imsi" 'del(.buttons[$i]) | if .button == $i then del(.button) else . end'
  echo "使うボタンを外した場合は、スタックのパラメーター ButtonImsi も空か別のIMSIに更新して再デプロイしてください。"
}

# グループの所属デバイスと、このスクリプトでの登録状況
cmd_members() {
  precheck
  local gid; gid="$(resolve_group_id)"
  [[ -n "$gid" ]] || die "SIMグループ「$GROUP_NAME」がありません"
  echo "# SIMグループ「$GROUP_NAME」($gid)の所属デバイス"
  "${SORA[@]}" groups list-subscribers --group-id "$gid" --fetch-all \
    | jq -r '.[] | [.imsi, (.tags.name // "-")] | @tsv' \
    | while IFS=$'\t' read -r imsi tagname; do
        local current name
        current="$(state_get '.button // empty')"
        name="$(state_get --arg i "$imsi" '.buttons[$i].name // empty')"
        if [[ "$imsi" == "$current" ]]; then
          printf '%s\t%s\t利用ボタン(%s): 1クリック=承認 / 長押し=緊急停止\n' "$imsi" "$tagname" "$name"
        else
          printf '%s\t%s\t利用ボタンではない(Lambdaでは無視される)\n' "$imsi" "$tagname"
        fi
      done
  echo "(列: IMSI / SIMの名前 / 役割。タブ区切り)"
}

cmd_plan()  { parse_args "$@"; validate_args; need jq; ensure_dir; DRY=1; build_bodies; show_plan_bodies; apply_all; }
cmd_apply() { parse_args "$@"; validate_args; precheck; ensure_dir; DRY=0; build_bodies; apply_all; }

cmd_verify() {
  precheck
  local gid ok=1 cfg imsi cur_gid
  gid="$(resolve_group_id)"
  [[ -n "$gid" ]] || die "SIMグループ「$GROUP_NAME」がありません(apply 未実施)"
  cfg="$("${SORA[@]}" groups get --group-id "$gid")"
  check() {  # check <説明> <jq条件>
    if echo "$cfg" | jq -e "$2" >/dev/null; then echo "OK  $1"; else echo "NG  $1"; ok=0; fi
  }
  check "バイナリパーサー @button"     '.configuration.SoracomAir.binaryParserEnabled == true and .configuration.SoracomAir.binaryParserFormat == "@button"'
  check "Funk 有効(AWS Lambda / JSON)" '.configuration.SoracomFunk.enabled == true and .configuration.SoracomFunk.destination.service == "lambda" and .configuration.SoracomFunk.contentType == "json"'
  check "Funk のステータスコードを省略しない" '(.configuration.SoracomFunk.skipStatusCode // false) == false'
  check "Funk の認証情報ID"            ".configuration.SoracomFunk.credentialsId[\"\$credentialsId\"] == \"$CRED_ID\""
  check "Harvest Data オフ"            '(.configuration.SoracomHarvest.enabled // false) == false'
  if credential_exists; then echo "OK  認証情報 $CRED_ID が存在"; else echo "NG  認証情報 $CRED_ID が無い"; ok=0; fi
  for imsi in $(jq -r '.buttons // {} | keys[]' "$STATE_FILE"); do
    cur_gid="$("${SORA[@]}" subscribers get --imsi "$imsi" | jq -r '.groupId // ""')"
    if [[ "$cur_gid" == "$gid" ]]; then echo "OK  $imsi は対象グループに所属"; else echo "NG  $imsi の所属グループが違う(${cur_gid:-なし})"; ok=0; fi
  done
  [[ $ok -eq 1 ]] && echo "すべて期待どおりです。ボタンを押して LED が緑なら成功です。" || { echo "不一致があります。"; exit 1; }
}

cmd_rollback() {
  precheck
  [[ -f "$STATE_FILE" ]] || die "状態ファイルがありません"
  local imsi prev
  for imsi in $(jq -r '.buttons // {} | keys[]' "$STATE_FILE"); do
    prev="$(jq -r --arg i "$imsi" '.buttons[$i].previousGroupId // ""' "$STATE_FILE")"
    if [[ -n "$prev" ]]; then
      "${SORA[@]}" subscribers set-group --imsi "$imsi" --group-id "$prev" >/dev/null
      echo "戻しました: $imsi -> $prev"
    else
      "${SORA[@]}" subscribers unset-group --imsi "$imsi" >/dev/null
      echo "グループから外しました: $imsi"
    fi
  done
  local gid; gid="$(group_id_from_state)"
  echo
  echo "グループ($gid)と認証情報($CRED_ID)は残してあります。不要なら次で削除できます:"
  echo "  soracom --coverage-type $COVERAGE groups delete --group-id $gid"
  echo "  soracom --coverage-type $COVERAGE credentials delete --credentials-id $CRED_ID"
}

case "$cmd" in
  external-id) cmd_external_id ;;
  discover)    cmd_discover ;;
  plan)        cmd_plan "$@" ;;
  apply)       cmd_apply "$@" ;;
  verify)      cmd_verify ;;
  members)     cmd_members ;;
  remove-device) cmd_remove_device "$@" ;;
  rollback)    cmd_rollback ;;
  *) awk 'NR > 1 && /^#/ { print } /^set -/ { exit }' "$0"; exit 2 ;;
esac
