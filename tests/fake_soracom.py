#!/usr/bin/env python3
"""setup_soracom.sh のテスト用に soracom CLI を模したスタブ。状態は FAKE_SORACOM_DB のJSONに持つ。"""
import json
import os
import sys

DB = os.environ["FAKE_SORACOM_DB"]


def load():
    if os.path.exists(DB):
        with open(DB) as f:
            return json.load(f)
    return {"credentials": {}, "groups": {}, "subs": json.loads(os.environ.get("FAKE_SUBS", "{}")),
            "log": []}


def save(db):
    with open(DB, "w") as f:
        json.dump(db, f)


def opt(args, name):
    return args[args.index(name) + 1] if name in args else None


def body(args):
    raw = opt(args, "--body")
    if raw.startswith("@"):
        with open(raw[1:]) as f:
            return json.load(f)
    return json.loads(raw)


def main():
    args = sys.argv[1:]
    # グローバルオプションを除く
    for flag in ("--coverage-type", "--profile"):
        while flag in args:
            i = args.index(flag)
            del args[i:i + 2]
    db = load()
    db["log"].append(" ".join(args))
    cmd = " ".join(args[:2])
    out = {}
    if cmd == "subscribers list":
        out = [{"imsi": i, "tags": {"name": s["name"]}, "groupId": s["group"]}
               for i, s in db["subs"].items()]
    elif cmd == "subscribers get":
        i = opt(args, "--imsi")
        out = {"imsi": i, "groupId": db["subs"][i]["group"]}
    elif cmd == "subscribers set-group":
        db["subs"][opt(args, "--imsi")]["group"] = opt(args, "--group-id")
    elif cmd == "subscribers unset-group":
        db["subs"][opt(args, "--imsi")]["group"] = None
    elif cmd == "credentials list":
        out = [{"credentialsId": k} for k in db["credentials"]]
    elif cmd in ("credentials create", "credentials update"):
        db["credentials"][opt(args, "--credentials-id")] = body(args)
    elif cmd == "groups create":
        gid = "grp-%d" % (len(db["groups"]) + 1)
        db["groups"][gid] = {"configuration": {}, "tags": body(args).get("tags", {})}
        out = {"groupId": gid}
    elif cmd == "groups list":
        name, value = opt(args, "--tag-name"), opt(args, "--tag-value")
        out = [dict(g, groupId=gid) for gid, g in db["groups"].items()
               if name is None or g.get("tags", {}).get(name) == value]
    elif cmd == "groups list-subscribers":
        gid = opt(args, "--group-id")
        out = [{"imsi": i, "tags": {"name": s["name"]}}
               for i, s in db["subs"].items() if s["group"] == gid]
    elif cmd == "groups put-config":
        cfg = db["groups"][opt(args, "--group-id")]["configuration"]
        cfg[opt(args, "--namespace")] = {kv["key"]: kv["value"] for kv in body(args)}
    elif cmd == "groups get":
        out = db["groups"][opt(args, "--group-id")]
    else:
        sys.stderr.write("fake soracom: unsupported: %s\n" % cmd)
        return 2
    save(db)
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
