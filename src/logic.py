"""貸し出しの中核ロジック。AWSやHTTPには依存せず、storeとstsを差し込んで動く。"""
import datetime
import json
import re
import uuid

REQUEST_TTL = 600        # 承認待ちの有効期間(秒)
FETCH_WINDOW = 300       # 承認後に認証情報を取得できる期間(秒)
MIN_DURATION = 900       # AssumeRoleの下限
MAX_REASON = 200
MAX_POLICY_CHARS = 2000  # セッションポリシーの上限(AWSの圧縮前サイズ制限に余裕を持たせる)
MAX_CHANGES = 1500       # 変更内容(エージェントの申告)の上限
MAX_CHANGES_LINES = 20
MAX_CHANGE_SET_ROWS = 15  # 通知に出す変更セットの行数
CHANGE_SET_ARN = re.compile(
    r"arn:aws:cloudformation:[a-z0-9-]+:(\d{12}):changeSet/[A-Za-z][A-Za-z0-9-]{0,127}/[0-9a-f-]{36}")

CLICK_NAMES = {1: "SINGLE", 2: "DOUBLE", 3: "LONG"}
REVOKE_POLICY_NAME = "AWSRevokeOlderSessions"
FROZEN_STATUS = 423


class LeaseError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def sanitize_text(text, limit):
    """通知に出す文字列から制御文字を除き、長さを制限する。"""
    text = re.sub(r"[\x00-\x1f\x7f]", " ", str(text)).strip()
    return text[:limit]


def sanitize_multiline(text, limit, max_lines):
    """改行は残し、それ以外の制御文字を除く。行数と長さを制限する。"""
    lines = [re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", " ", ln).rstrip()
             for ln in str(text).replace("\r\n", "\n").split("\n")]
    lines = [ln for ln in lines if ln.strip()][:max_lines]
    return "\n".join(lines)[:limit]


def slack_escape(text):
    """Slackの制御文字(&, <, >)を無効化する。エージェントの申告に含まれる
    <!channel> やリンク表記が、メンションやリンクとして解釈されないようにする。"""
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def sanitize_source_identity(names):
    """SourceIdentityは英数字と +=,.@- のみ、64文字まで。"""
    joined = "+".join(names)
    return re.sub(r"[^\w+=,.@-]", "-", joined)[:64] or "unknown"


def load_roles(raw):
    """環境変数のJSONを検証して返す。"""
    roles = json.loads(raw)
    for name, cfg in roles.items():
        if not re.fullmatch(r"[a-z0-9-]{1,32}", name):
            raise ValueError(f"role key invalid: {name}")
        cfg.setdefault("max_duration", MIN_DURATION)
        if cfg["max_duration"] < MIN_DURATION:
            raise ValueError(f"role config invalid: {name}")
    return roles


def validate_body(body, roles):
    role = body.get("role")
    if role not in roles:
        raise LeaseError(400, "unknown role")
    reason = sanitize_text(body.get("reason", ""), MAX_REASON)
    if not reason:
        raise LeaseError(400, "reason required")
    duration = body.get("duration", MIN_DURATION)
    if not isinstance(duration, int) or duration < MIN_DURATION \
            or duration > roles[role]["max_duration"]:
        raise LeaseError(400, f"duration must be {MIN_DURATION}..{roles[role]['max_duration']}")
    policy = body.get("policy")
    if policy is not None:
        if not isinstance(policy, dict) or "Statement" not in policy:
            raise LeaseError(400, "policy must be an IAM policy document")
        if len(json.dumps(policy, separators=(",", ":"))) > MAX_POLICY_CHARS:
            raise LeaseError(400, "policy too large")
    return role, reason, duration, policy


def validate_changes(body, account_id):
    """変更内容の申告(changes)と、CloudFormationの変更セットARN(change_set_arn)を検証する。"""
    changes = body.get("changes")
    if changes is not None:
        if not isinstance(changes, str):
            raise LeaseError(400, "changes must be a string")
        changes = sanitize_multiline(changes, MAX_CHANGES, MAX_CHANGES_LINES) or None
    arn = body.get("change_set_arn")
    if arn is not None:
        m = CHANGE_SET_ARN.fullmatch(arn) if isinstance(arn, str) else None
        if not m:
            raise LeaseError(400, "change_set_arn is not a change set ARN")
        if m.group(1) != account_id:
            raise LeaseError(400, "change set must be in this account")
    if changes is None and arn is None:
        raise LeaseError(400, "changes or change_set_arn required")
    return changes, arn


def summarize_change_set(desc):
    """DescribeChangeSet の結果から、通知用の行と件数を作る(この値はシステムが確定する)。"""
    rows, counts, risky = [], {}, 0
    for rc in desc.get("Changes", []):
        r = rc.get("ResourceChange", {})
        action = r.get("Action", "?")
        replacement = r.get("Replacement")
        counts[action] = counts.get(action, 0) + 1
        mark = ""
        if action == "Remove" or replacement == "True":
            risky += 1
            mark = " ⚠"
        elif replacement == "Conditional":
            mark = " (条件付きで置換)"
        if replacement == "True":
            mark += " 置換"
        rows.append(f"{action} {r.get('LogicalResourceId', '?')} "
                    f"({r.get('ResourceType', '?')}){mark}")
    status = desc.get("Status", "?")
    head = (f"スタック `{desc.get('StackName', '?')}` / 変更セット `{desc.get('ChangeSetName', '?')}` "
            f"/ 状態 {status} / " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())))
    if risky:
        head += f" / *削除・置換 {risky}件*"
    shown = rows[:MAX_CHANGE_SET_ROWS]
    if len(rows) > len(shown):
        shown.append(f"…ほか {len(rows) - len(shown)} 件")
    return head, shown, risky


def changes_message(changes, change_set):
    lines = []
    if change_set:
        head, rows, _ = change_set
        lines.append("*変更セットの内容(CloudFormationから取得)*: " + slack_escape(head))
        lines.append("```\n" + slack_escape("\n".join(rows) or "(変更なし)") + "\n```")
    if changes:
        lines.append("*変更内容(エージェントの申告)*:")
        lines.append("```\n" + slack_escape(changes) + "\n```")
    return "\n".join(lines)


def policy_summary(policy):
    if not policy:
        return "なし(ロール本来の権限)"
    actions, resources = [], []
    statements = policy["Statement"]
    if isinstance(statements, dict):
        statements = [statements]
    for st in statements:
        a = st.get("Action", [])
        r = st.get("Resource", [])
        actions += [a] if isinstance(a, str) else a
        resources += [r] if isinstance(r, str) else r
    return f"Action: {', '.join(actions)[:300]} / Resource: {', '.join(resources)[:300]}"


def ensure_not_frozen(store):
    if store.get_freeze():
        raise LeaseError(FROZEN_STATUS, "emergency stop is active; an administrator must unfreeze")


def create_request(store, roles, caller_arn, body, now, notify,
                   account_id="", describe_change_set=None):
    """describe_change_set(arn) は、DescribeChangeSet の結果を返す関数。"""
    ensure_not_frozen(store)
    role, reason, duration, policy = validate_body(body, roles)
    changes, change_set_arn = validate_changes(body, account_id)
    change_set = None
    if change_set_arn:
        if describe_change_set is None:
            raise LeaseError(400, "change set lookup is not available")
        try:
            desc = describe_change_set(change_set_arn)
        except Exception as exc:
            raise LeaseError(400, f"change set could not be read: {str(exc)[:200]}")
        change_set = summarize_change_set(desc)
    request_id = uuid.uuid4().hex
    expires_at = now + REQUEST_TTL
    if not store.acquire_lock(request_id, expires_at, now):
        raise LeaseError(409, "another request is pending")
    item = {
        "id": request_id, "status": "pending", "role": role, "reason": reason,
        "duration": duration, "requester": caller_arn,
        "created_at": now, "expires_at": expires_at, "ttl": expires_at + 86400,
    }
    if policy:
        item["policy"] = json.dumps(policy, separators=(",", ":"))
    if changes:
        item["changes"] = changes
    if change_set_arn:
        item["change_set_arn"] = change_set_arn
    store.put_request(item)
    message = (
        f":lock: *承認依頼* `{request_id[:8]}`\n"
        f"ロール: `{role}` / 時間: {duration // 60}分\n"
        f"依頼元(IAM): `{caller_arn}`\n"
        f"範囲の絞り込み: {slack_escape(policy_summary(policy))}\n"
        f"理由(エージェントの申告): {slack_escape(reason)}\n"
        f"{changes_message(changes, change_set)}\n"
        f"操作: 1クリック=承認(期限 {REQUEST_TTL // 60}分) / 長押し=緊急停止"
    )
    notify(message)
    # 承認依頼の本文はサーバー側で組み立てて返す。エージェントは、これを加工せずに
    # Kiro Crew の管理者宛Slack通知へ転送する。
    return {"id": request_id, "status": "pending", "notification": message}


def get_status(store, caller_arn, request_id, now):
    item = store.get_request(request_id)
    if not item or item["requester"] != caller_arn:
        raise LeaseError(404, "not found")
    status = item["status"]
    if status == "pending" and item["expires_at"] < now:
        status = "expired"
    return {"id": request_id, "status": status}


def normalize_click(click):
    if isinstance(click, int):
        return CLICK_NAMES.get(click)
    if isinstance(click, str):
        click = click.upper()
        return click if click in CLICK_NAMES.values() else None
    return None


def handle_click(store, button_imsi, button_name, device_id, click, now, notify, on_stop=None):
    """ボタン押下を処理する。戻り値はログ用の文字列。

    使うボタンは1つ(button_imsi)だけ。1クリック=承認、長押し=緊急停止、それ以外は無視する。
    on_stop(名前) が緊急停止の本体を実行する。
    """
    if not button_imsi or device_id != button_imsi:
        return "ignored: unknown device"
    click = normalize_click(click)
    if click == "LONG":
        if on_stop is None:
            return "ignored: no stop handler"
        on_stop(button_name)
        return "emergency stop"
    if click != "SINGLE":
        return "ignored: unsupported click"
    if store.get_freeze():
        notify(":no_entry_sign: 緊急停止中のため承認操作は無視しました(管理者が解除するまで貸出はできません)")
        return "ignored: frozen"
    request_id = store.current_lock(now)
    if not request_id:
        return "ignored: nothing pending"
    item = store.get_request(request_id)
    if not item or item["status"] != "pending" or item["expires_at"] < now:
        return "ignored: not pending"
    if store.transition(request_id, "pending", "approved",
                        {"approved_by": button_name, "approved_at": now, "decided_at": now}):
        store.release_lock(request_id)
        notify(f":white_check_mark: `{request_id[:8]}` 承認しました "
               f"{FETCH_WINDOW // 60}分以内に取得してください")
        return "approved"
    return "ignored: race"


def issue_credentials(store, roles, account_id, sts, caller_arn, request_id, now, notify):
    """承認済みの依頼に対し、その場でAssumeRoleして一時認証情報を返す(1回限り)。"""
    ensure_not_frozen(store)
    item = store.get_request(request_id)
    if not item or item["requester"] != caller_arn:
        raise LeaseError(404, "not found")
    if item["status"] != "approved":
        raise LeaseError(409, f"status is {item['status']}")
    if now - item["approved_at"] > FETCH_WINDOW:
        store.transition(request_id, "approved", "expired")
        raise LeaseError(410, "fetch window passed")
    # 先に消費済みにして二重取得を防ぐ
    if not store.transition(request_id, "approved", "consumed", {"consumed_at": now}):
        raise LeaseError(409, "already consumed")

    cfg = roles[item["role"]]
    kwargs = {
        "RoleArn": f"arn:aws:iam::{account_id}:role/{cfg['role']}",
        "RoleSessionName": f"lease-{request_id[:8]}",
        "DurationSeconds": int(item["duration"]),
        "SourceIdentity": sanitize_source_identity([item["approved_by"]]),
        "Tags": [{"Key": "LeaseId", "Value": request_id[:8]}],
    }
    if item.get("policy"):
        kwargs["Policy"] = item["policy"]
    resp = sts.assume_role(**kwargs)
    cred = resp["Credentials"]
    notify(f":key: `{request_id[:8]}` 認証情報を発行 role=`{item['role']}` "
           f"{item['duration'] // 60}分 承認ボタン={item['approved_by']}")
    return {
        "Version": 1,
        "AccessKeyId": cred["AccessKeyId"],
        "SecretAccessKey": cred["SecretAccessKey"],
        "SessionToken": cred["SessionToken"],
        "Expiration": cred["Expiration"].isoformat() if hasattr(cred["Expiration"], "isoformat")
        else str(cred["Expiration"]),
    }


# ---------------------------------------------------------------------------
# 緊急停止(権限剥奪)

def role_names(roles):
    return [cfg["role"] for cfg in roles.values()]


def build_revoke_policy(now):
    """IAMコンソールの「アクティブなセッションを取り消す」と同じ形のインラインポリシー。
    この時刻より前に発行されたセッションの全操作を拒否する(以後に発行されるものには効かない)。"""
    stamp = datetime.datetime.fromtimestamp(now + 1, datetime.timezone.utc) \
        .strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "Version": "2012-10-17",
        "Statement": [{
            "Effect": "Deny",
            "Action": ["*"],
            "Resource": ["*"],
            "Condition": {"DateLessThan": {"aws:TokenIssueTime": stamp}},
        }],
    }


def revoke_sessions(iam, names, now):
    """各貸出ロールに失効ポリシーを付ける。戻り値は処理したロール名。"""
    doc = json.dumps(build_revoke_policy(now))
    for name in names:
        iam.put_role_policy(RoleName=name, PolicyName=REVOKE_POLICY_NAME, PolicyDocument=doc)
    return list(names)


def emergency_stop(store, revoke, who, now, notify):
    """貸出の凍結、承認待ちの取消、発行済みセッションの失効を行う。
    失効に失敗しても凍結と取消は完了させ、失敗を通知する。"""
    store.set_freeze(who, now)
    cancelled = None
    request_id = store.current_lock(now)
    if request_id and store.transition(request_id, "pending", "cancelled",
                                       {"cancelled_by": who, "decided_at": now}):
        store.release_lock(request_id)
        cancelled = request_id
    revoked, error = [], None
    try:
        revoked = revoke(now)
    except Exception as exc:  # 失効の失敗は握りつぶさず通知する
        error = str(exc)[:200]
    lines = [f":rotating_light: *緊急停止* 実行者: {who}",
             "貸出を凍結しました(管理者が解除するまで新規の貸出はできません)"]
    if cancelled:
        lines.append(f"承認待ちの依頼 `{cancelled[:8]}` を取り消しました")
    if error:
        lines.append(f":warning: セッションの失効に失敗しました: {error}")
        lines.append("管理者が貸出ロールの失効を手動で行ってください")
    else:
        lines.append("貸出ロールの発行済みセッションを失効しました: " + ", ".join(revoked))
    notify("\n".join(lines))
    return {"frozen": True, "cancelled": cancelled, "revoked": revoked, "error": error}


def unfreeze(store, who, now, notify):
    info = store.get_freeze()
    store.clear_freeze()
    notify(f":unlock: 緊急停止を解除しました(解除者: {who})")
    return {"frozen": False, "was": info}


def admin_status(store, now):
    return {"frozen": bool(store.get_freeze()), "freeze": store.get_freeze(),
            "pending_request": store.current_lock(now)}
