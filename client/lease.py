#!/usr/bin/env python3
"""エージェント用の貸し出しクライアント(標準ライブラリのみ)。

使い方:
  lease.py request <role> --reason "..." (--changes "..." | --changes-file f | --change-set-arn arn)
                   [--duration 900] [--policy policy.json]
  lease.py wait <id> [--timeout 300]
  lease.py fetch <id>        # 認証情報はファイルに保存し、画面には出さない
  lease.py cached <role>     # AWS CLIの credential_process から呼ばれる

設定: ~/.kiro-lease/config.json  {"api_url": "...", "agent_profile": "kiro-agent", "region": "ap-northeast-1"}
"""
import argparse
import datetime
import hashlib
import hmac
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

HOME = os.path.expanduser("~/.kiro-lease")


def load_config():
    with open(os.path.join(HOME, "config.json")) as f:
        return json.load(f)


def agent_credentials(profile):
    """エージェントの常用プロファイルの認証情報を、AWS SDK(botocore)に解決させる。
    認証情報のファイルを自分で読んだり、CLIで書き出したりはしない。"""
    try:
        import botocore.session
    except ImportError:
        sys.exit("botocore が必要です。次を実行してください:\n"
                 "  python3 -m venv ~/.kiro-lease/venv && ~/.kiro-lease/venv/bin/pip install botocore\n"
                 "  以降は ~/.kiro-lease/venv/bin/python でこのクライアントを実行します")
    creds = botocore.session.Session(profile=profile).get_credentials()
    if creds is None:
        sys.exit(f"プロファイル {profile} の認証情報が見つかりません")
    frozen = creds.get_frozen_credentials()
    return {"AccessKeyId": frozen.access_key, "SecretAccessKey": frozen.secret_key,
            "SessionToken": frozen.token}


def _sign(key, msg):
    return hmac.new(key, msg.encode(), hashlib.sha256).digest()


def sigv4_headers(method, url, body, creds, region, service="execute-api", now=None):
    now = now or datetime.datetime.utcnow()
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date = now.strftime("%Y%m%d")
    parsed = urllib.parse.urlparse(url)
    host = parsed.netloc
    payload_hash = hashlib.sha256(body).hexdigest()
    headers = {"host": host, "x-amz-date": amz_date}
    if creds.get("SessionToken"):
        headers["x-amz-security-token"] = creds["SessionToken"]
    signed = ";".join(sorted(headers))
    canonical_headers = "".join(f"{k}:{headers[k]}\n" for k in sorted(headers))
    canonical_query = "&".join(
        f"{urllib.parse.quote(k, safe='-_.~')}={urllib.parse.quote(v, safe='-_.~')}"
        for k, v in sorted(urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)))
    canonical = "\n".join([method, urllib.parse.quote(parsed.path or "/", safe="/-_.~"),
                           canonical_query, canonical_headers, signed, payload_hash])
    scope = f"{date}/{region}/{service}/aws4_request"
    to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope,
                         hashlib.sha256(canonical.encode()).hexdigest()])
    k = _sign(("AWS4" + creds["SecretAccessKey"]).encode(), date)
    for part in (region, service, "aws4_request"):
        k = _sign(k, part)
    signature = hmac.new(k, to_sign.encode(), hashlib.sha256).hexdigest()
    headers["Authorization"] = (f"AWS4-HMAC-SHA256 Credential={creds['AccessKeyId']}/{scope}, "
                                f"SignedHeaders={signed}, Signature={signature}")
    del headers["host"]
    return headers


def call(method, path, payload=None):
    cfg = load_config()
    body = json.dumps(payload).encode() if payload is not None else b""
    url = cfg["api_url"].rstrip("/") + path
    creds = agent_credentials(cfg["agent_profile"])
    headers = sigv4_headers(method, url, body, creds, cfg["region"])
    headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body or None, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


def cache_path(role):
    return os.path.join(HOME, f"cred-{role}.json")


def cmd_request(args):
    payload = {"role": args.role, "reason": args.reason, "duration": args.duration}
    if args.policy:
        with open(args.policy) as f:
            payload["policy"] = json.load(f)
    changes = args.changes
    if args.changes_file:
        with open(args.changes_file, encoding="utf-8") as f:
            changes = f.read()
    if changes:
        payload["changes"] = changes
    if args.change_set_arn:
        payload["change_set_arn"] = args.change_set_arn
    status, body = call("POST", "/lease", payload)
    print(json.dumps(body, ensure_ascii=False))
    return 0 if status == 202 else 1


def cmd_wait(args):
    deadline = time.time() + args.timeout
    while time.time() < deadline:
        status, body = call("GET", f"/lease/{args.id}")
        if status != 200:
            print(json.dumps(body))
            return 1
        if body["status"] != "pending":
            print(json.dumps(body))
            return 0 if body["status"] == "approved" else 2
        time.sleep(5)
    print(json.dumps({"status": "timeout"}))
    return 3


def cmd_fetch(args):
    status, body = call("POST", f"/lease/{args.id}/credentials")
    if status != 200:
        print(json.dumps(body))
        return 1
    # 認証情報はロール名ごとのファイルに保存する(標準出力には出さない)
    role = args.role
    os.makedirs(HOME, mode=0o700, exist_ok=True)
    fd = os.open(cache_path(role), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(body, f)
    print(json.dumps({"saved": cache_path(role), "expires": body["Expiration"]}))
    return 0


def cmd_cached(args):
    """credential_process用。期限切れなら失敗させる(自動で再申請はしない)。"""
    try:
        with open(cache_path(args.role)) as f:
            cred = json.load(f)
    except FileNotFoundError:
        sys.stderr.write("no lease: run request/wait/fetch first\n")
        return 1
    exp = datetime.datetime.fromisoformat(cred["Expiration"].replace("Z", "+00:00"))
    if exp <= datetime.datetime.now(datetime.timezone.utc):
        sys.stderr.write("lease expired\n")
        return 1
    print(json.dumps(cred))
    return 0


def main(argv=None):
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("request")
    r.add_argument("role")
    r.add_argument("--reason", required=True)
    r.add_argument("--duration", type=int, default=900)
    r.add_argument("--policy")
    r.add_argument("--changes", help="変更内容(何をどう変えるか)。--changes-file でファイルから読める")
    r.add_argument("--changes-file")
    r.add_argument("--change-set-arn", help="CloudFormationの変更セット。内容をサーバー側で読んで通知に載せる")
    r.set_defaults(fn=cmd_request)
    w = sub.add_parser("wait")
    w.add_argument("id")
    w.add_argument("--timeout", type=int, default=300)
    w.set_defaults(fn=cmd_wait)
    f = sub.add_parser("fetch")
    f.add_argument("id")
    f.add_argument("role")
    f.set_defaults(fn=cmd_fetch)
    c = sub.add_parser("cached")
    c.add_argument("role")
    c.set_defaults(fn=cmd_cached)
    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
