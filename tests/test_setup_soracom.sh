#!/usr/bin/env bash
# setup_soracom.sh を、soracom CLI のスタブ相手に通しで確認する(実際のSORACOMには接続しない)。
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
SCRIPT="$HERE/../soracom/setup_soracom.sh"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

mkdir -p "$WORK/bin"
cat > "$WORK/bin/soracom" <<EOF
#!/usr/bin/env bash
exec python3 "$HERE/fake_soracom.py" "\$@"
EOF
chmod +x "$WORK/bin/soracom"

export PATH="$WORK/bin:$PATH"
export KIRO_LEASE_HOME="$WORK/home"
export FAKE_SORACOM_DB="$WORK/db.json"
export FAKE_SUBS='{"440000000000001":{"name":"a","group":"old-1"},"440000000000002":{"name":"b","group":"old-2"}}'

ARGS=(--lambda-arn arn:aws:lambda:ap-northeast-1:123456789012:function:kiro-lease-button
      --role-arn arn:aws:iam::123456789012:role/kiro-button-funk-invoke
      --button 440000000000001=button-lease)

fail() { echo "FAIL: $*" >&2; exit 1; }
db() { jq -r "$1" "$FAKE_SORACOM_DB"; }
state() { jq -r "$1" "$KIRO_LEASE_HOME/soracom_state.json"; }

"$SCRIPT" external-id >/dev/null
[[ "$(stat -c %a "$KIRO_LEASE_HOME/funk_external_id")" == "600" ]] || fail "外部IDファイルの権限が600でない"

# 引数の検証: ボタンは1つだけ、形式が正しいこと
if "$SCRIPT" plan "${ARGS[@]}" --button 440000000000002=other >/dev/null 2>&1; then fail "--button の複数指定が通った"; fi
if "$SCRIPT" plan --lambda-arn "${ARGS[1]}" --role-arn "${ARGS[3]}" >/dev/null 2>&1; then fail "--button なしが通った"; fi
if "$SCRIPT" plan "${ARGS[@]:0:4}" --button 1234=x >/dev/null 2>&1; then fail "不正なIMSIが通った"; fi
if "$SCRIPT" plan "${ARGS[@]}" --stop-button 440000000000002=x >/dev/null 2>&1; then fail "--stop-button が残っている"; fi

"$SCRIPT" plan "${ARGS[@]}" >"$WORK/plan.out"
grep -q '\*\*\*\*\*\*\*\*' "$WORK/plan.out" || fail "plan で外部IDが伏せられていない"
! grep -q "$(cat "$KIRO_LEASE_HOME/funk_external_id")" "$WORK/plan.out" || fail "plan に外部IDが漏れている"
[[ ! -f "$FAKE_SORACOM_DB" ]] || fail "plan がCLIを呼んでいる(変更しないはず)"

"$SCRIPT" apply "${ARGS[@]}" >"$WORK/apply.out"
! grep -q "$(cat "$KIRO_LEASE_HOME/funk_external_id")" "$WORK/apply.out" || fail "apply の出力に外部IDが漏れている"
[[ "$(db '.credentials["kiro-lease-funk-invoke"].credentials.roleArn')" == *kiro-button-funk-invoke ]] || fail "認証情報が作られていない"
[[ "$(db '.groups["grp-1"].tags.name')" == "button-lease" ]] || fail "グループ名が button-lease でない"
[[ "$(db '.groups["grp-1"].configuration.SoracomFunk.destination.service')" == "lambda" ]] || fail "Funk設定がない"
[[ "$(db '.groups["grp-1"].configuration.SoracomAir.binaryParserFormat')" == "@button" ]] || fail "バイナリパーサー設定がない"
[[ "$(db '.groups["grp-1"].configuration.SoracomHarvest.enabled')" == "false" ]] || fail "Harvestがオフでない"
[[ "$(db '.groups["grp-1"].configuration.SoracomFunk.skipStatusCode')" == "false" ]] || fail "ステータスコードを省略している(ボタンのLEDが赤になる)"
[[ "$(db '.subs["440000000000001"].group')" == "grp-1" ]] || fail "ボタンがグループに入っていない"
[[ "$(db '.subs["440000000000002"].group')" == "old-2" ]] || fail "対象外のSIMが動かされた"
grep -q 'ButtonImsi=440000000000001' "$WORK/apply.out" || fail "ButtonImsi が出力されない"
grep -q 'ButtonName=button-lease' "$WORK/apply.out" || fail "ButtonName が出力されない"

"$SCRIPT" verify >"$WORK/verify.out" || { cat "$WORK/verify.out"; fail "verify が失敗"; }
! grep -q '^NG' "$WORK/verify.out" || fail "verify にNGがある"

# members: 利用ボタンと、グループに入っているだけのデバイスを区別する
python3 - "$FAKE_SORACOM_DB" <<'PY'
import json, sys
p = sys.argv[1]
d = json.load(open(p))
d["subs"]["440000000000002"]["group"] = "grp-1"   # 別のSIMがグループに入っている状態
json.dump(d, open(p, "w"))
PY
"$SCRIPT" members >"$WORK/members.out"
grep -q '440000000000001.*利用ボタン(button-lease)' "$WORK/members.out" || fail "members に利用ボタンが出ない"
grep -q '440000000000002.*利用ボタンではない' "$WORK/members.out" || fail "members が他のデバイスを区別しない"
python3 - "$FAKE_SORACOM_DB" <<'PY'
import json, sys
p = sys.argv[1]
d = json.load(open(p))
d["subs"]["440000000000002"]["group"] = "old-2"
json.dump(d, open(p, "w"))
PY

# 2回目のapplyは同じグループ・認証情報を再利用し、元のグループ記録を上書きしない
"$SCRIPT" apply "${ARGS[@]}" >/dev/null
[[ "$(db '.groups | length')" == "1" ]] || fail "グループが重複作成された"
[[ "$(state '.buttons["440000000000001"].previousGroupId')" == "old-1" ]] || fail "元のグループ記録が上書きされた"

# rollback は元のグループへ戻す
"$SCRIPT" rollback >/dev/null
[[ "$(db '.subs["440000000000001"].group')" == "old-1" ]] || fail "ボタンが元のグループに戻らない"

# 状態ファイルを失っても、同名の既存グループを再利用する(重複作成しない)。
# すでに所属しているデバイスは、対象グループ自身を「元のグループ」として記録しない。
"$SCRIPT" apply "${ARGS[@]}" >/dev/null
rm -f "$KIRO_LEASE_HOME/soracom_state.json"
"$SCRIPT" apply "${ARGS[@]}" >/dev/null
[[ "$(db '.groups | length')" == "1" ]] || fail "状態ファイル喪失後にグループが重複作成された"
[[ "$(state '.buttons["440000000000001"].previousGroupId')" == "" ]] || fail "対象グループ自身が元のグループとして記録された"

# ボタンの差し替え: 新しいボタンを apply し、古いボタンは remove-device で外す
"$SCRIPT" apply --lambda-arn "${ARGS[1]}" --role-arn "${ARGS[3]}" --button 440000000000002=button-lease >/dev/null
[[ "$(state '.button')" == "440000000000002" ]] || fail "使うボタンが切り替わらない"
"$SCRIPT" remove-device --imsi 440000000000001 >/dev/null
[[ "$(db '.subs["440000000000001"].group')" == "null" ]] || fail "remove-device でグループから外れない"
[[ "$(state '.buttons | has("440000000000001")')" == "false" ]] || fail "状態ファイルから消えていない"
if "$SCRIPT" remove-device --imsi 440000000000099 >/dev/null 2>&1; then fail "未登録デバイスの remove-device が通った"; fi

# 設定を壊すと verify がNGを返す
python3 - "$FAKE_SORACOM_DB" <<'PY'
import json, sys
p = sys.argv[1]
d = json.load(open(p))
d["groups"]["grp-1"]["configuration"]["SoracomFunk"]["enabled"] = False
json.dump(d, open(p, "w"))
PY
if "$SCRIPT" verify >"$WORK/verify2.out"; then fail "壊した設定を verify が見逃した"; fi
grep -q '^NG  Funk' "$WORK/verify2.out" || fail "verify がFunk無効を指摘しない"

echo "ALL PASSED"
