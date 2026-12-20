"""Lambdaハンドラ。3本(依頼受付/ボタン受信/認証情報発行)を1ファイルにまとめる。"""
import json
import logging
import os
import urllib.request

import logic
from store import DynamoStore, now_epoch

log = logging.getLogger()
log.setLevel(logging.INFO)

_store = None
_sts = None


def store():
    global _store
    if _store is None:
        _store = DynamoStore(os.environ["TABLE_NAME"])
    return _store


def sts():
    global _sts
    if _sts is None:
        import boto3
        _sts = boto3.client("sts")
    return _sts


def roles():
    return logic.load_roles(os.environ["LEASE_ROLES_JSON"])


def notify(text):
    url = os.environ.get("NOTIFY_WEBHOOK_URL", "")
    if not url:
        log.info("notify(no webhook): %s", text)
        return
    try:
        req = urllib.request.Request(
            url, data=json.dumps({"text": text}).encode(),
            headers={"Content-Type": "application/json"}, method="POST")
        urllib.request.urlopen(req, timeout=5).read()
    except Exception as exc:  # 通知失敗で承認処理を止めない
        log.warning("notify failed: %s", exc)


def describe_change_set(arn):
    """変更セットの内容を、エージェントの申告ではなくCloudFormationから直接読む(全ページ)。"""
    import boto3
    region = arn.split(":")[3]
    cfn = boto3.client("cloudformation", region_name=region)
    desc = cfn.describe_change_set(ChangeSetName=arn)
    changes = list(desc.get("Changes", []))
    token = desc.get("NextToken")
    while token:
        page = cfn.describe_change_set(ChangeSetName=arn, NextToken=token)
        changes += page.get("Changes", [])
        token = page.get("NextToken")
    desc["Changes"] = changes
    return desc


def respond(status, body):
    return {"statusCode": status, "headers": {"Content-Type": "application/json"},
            "body": json.dumps(body)}


def caller_arn(event):
    return event["requestContext"]["identity"]["userArn"]


def parse_body(event):
    raw = event.get("body") or "{}"
    try:
        body = json.loads(raw)
    except ValueError:
        raise logic.LeaseError(400, "invalid json")
    if not isinstance(body, dict):
        raise logic.LeaseError(400, "body must be an object")
    return body


def api_handler(event, context):
    """POST /lease と GET /lease/{id}"""
    try:
        method = event["httpMethod"]
        if method == "POST":
            result = logic.create_request(store(), roles(), caller_arn(event),
                                          parse_body(event), now_epoch(), notify,
                                          account_id=os.environ["ACCOUNT_ID"],
                                          describe_change_set=describe_change_set)
            return respond(202, result)
        if method == "GET":
            request_id = event["pathParameters"]["id"]
            return respond(200, logic.get_status(store(), caller_arn(event), request_id,
                                                 now_epoch()))
        return respond(405, {"error": "method not allowed"})
    except logic.LeaseError as exc:
        return respond(exc.status, {"error": exc.message})
    except Exception:
        log.exception("api_handler failed")
        return respond(500, {"error": "internal error"})


def credentials_handler(event, context):
    """POST /lease/{id}/credentials"""
    try:
        request_id = event["pathParameters"]["id"]
        result = logic.issue_credentials(
            store(), roles(), os.environ["ACCOUNT_ID"], sts(), caller_arn(event),
            request_id, now_epoch(), notify)
        return respond(200, result)
    except logic.LeaseError as exc:
        return respond(exc.status, {"error": exc.message})
    except Exception:
        log.exception("credentials_handler failed")
        return respond(500, {"error": "internal error"})


def extract_device_id(event, context):
    """ボタンの識別子を取り出す。送られてくる形は実機で確認すること(README参照)。"""
    for key in ("imsi", "IMSI", "deviceId", "device_id", "serialNumber"):
        if isinstance(event.get(key), str):
            return event[key]
    headers = {str(k).lower(): v for k, v in (event.get("headers") or {}).items()}
    if headers.get("x-soracom-imsi"):
        return headers["x-soracom-imsi"]
    client_context = getattr(context, "client_context", None)
    custom = getattr(client_context, "custom", None) or {}
    for key in ("imsi", "deviceId", "device_id"):
        if isinstance(custom.get(key), str):
            return custom[key]
    return None


def button_handler(event, context):
    """SORACOM Funkから直接呼ばれる。"""
    if isinstance(event, str):
        event = json.loads(event)
    if os.environ.get("DEBUG_EVENT") == "1":
        log.info("event=%s", json.dumps(event, default=str)[:2000])
    device_id = extract_device_id(event, context)
    click = event.get("clickTypeName") or event.get("clickType")
    button_imsi = os.environ.get("BUTTON_IMSI", "")
    button_name = os.environ.get("BUTTON_NAME", "button")

    def on_stop(who):
        logic.emergency_stop(store(), revoke_via_stop_function, who, now_epoch(), notify)

    result = logic.handle_click(store(), button_imsi, button_name, device_id, click,
                                now_epoch(), notify, on_stop=on_stop)
    log.info("button device=%s click=%s result=%s", device_id, click, result)
    # Funkはこの戻り値をそのままボタンへ返す。statusCode が2xxならボタンのLEDが緑になる
    return {"statusCode": 200, "body": json.dumps({"result": result})}


def revoke_via_stop_function(now):
    """失効専用Lambda(IAM書き込み権限を持つ唯一の関数)を呼ぶ。"""
    import boto3
    resp = boto3.client("lambda").invoke(
        FunctionName=os.environ["STOP_FUNCTION_NAME"], InvocationType="RequestResponse",
        Payload=json.dumps({}).encode())
    payload = json.loads(resp["Payload"].read() or b"{}")
    if resp.get("FunctionError") or "revoked" not in payload:
        raise RuntimeError(payload.get("errorMessage", "stop function failed"))
    return payload["revoked"]


def stop_handler(event, context):
    """貸出ロールの発行済みセッションを失効させる(button/admin Lambdaからのみ呼ばれる)。"""
    import boto3
    now = now_epoch()
    revoked = logic.revoke_sessions(boto3.client("iam"), logic.role_names(roles()), now)
    return {"revoked": revoked}


def admin_handler(event, context):
    """管理者がAWS認証情報で直接呼ぶ: status / stop / unfreeze。"""
    action = (event or {}).get("action")
    who = str((event or {}).get("who", "admin"))[:64]
    now = now_epoch()
    if action == "status":
        return logic.admin_status(store(), now)
    if action == "stop":
        return logic.emergency_stop(store(), revoke_via_stop_function, who, now, notify)
    if action == "unfreeze":
        return logic.unfreeze(store(), who, now, notify)
    return {"error": "action must be status, stop or unfreeze"}
