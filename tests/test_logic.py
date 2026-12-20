import datetime
import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.join(ROOT, "client"))

import logic  # noqa: E402
from store import MemoryStore  # noqa: E402
import lease  # noqa: E402

ROLES = logic.load_roles(json.dumps({
    "deploy": {"role": "kiro-lease-deploy", "max_duration": 1800},
    "iam": {"role": "kiro-lease-iam", "max_duration": 900},
}))
BUTTON = "440000000000001"
NAME = "button-lease"
AGENT = "arn:aws:iam::123456789012:user/kiro-agent"
T0 = 1_000_000


class FakeSts:
    def __init__(self):
        self.calls = []

    def assume_role(self, **kw):
        self.calls.append(kw)
        return {"Credentials": {
            "AccessKeyId": "ASIAEXAMPLE", "SecretAccessKey": "secret", "SessionToken": "tok",
            "Expiration": datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)}}


class FakeIam:
    def __init__(self, fail_on=None):
        self.calls = []
        self.fail_on = fail_on

    def put_role_policy(self, **kw):
        if kw["RoleName"] == self.fail_on:
            raise RuntimeError("AccessDenied")
        self.calls.append(kw)


class Base(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore()
        self.msgs = []
        self.notify = self.msgs.append
        self.iam = FakeIam()
        self.stops = []

    def request(self, role="deploy", now=T0, **extra):
        body = {"role": role, "reason": "test", "changes": "stack foo を更新", **extra}
        return logic.create_request(self.store, ROLES, AGENT, body, now, self.notify)["id"]

    def revoke(self, now):
        return logic.revoke_sessions(self.iam, logic.role_names(ROLES), now)

    def on_stop(self, who):
        self.stops.append(who)
        logic.emergency_stop(self.store, self.revoke, who, T0 + 10, self.notify)

    def click(self, click, device=BUTTON, now=T0 + 10):
        return logic.handle_click(self.store, BUTTON, NAME, device, click, now, self.notify,
                                  on_stop=self.on_stop)

    def issue(self, rid, caller=AGENT, now=T0 + 20, sts=None):
        return logic.issue_credentials(self.store, ROLES, "123456789012", sts or FakeSts(),
                                       caller, rid, now, self.notify)


class RequestTests(Base):
    def test_unknown_role_and_bad_duration(self):
        for body in ({"role": "root", "reason": "x"},
                     {"role": "deploy", "reason": ""},
                     {"role": "deploy", "reason": "x", "duration": 100},
                     {"role": "iam", "reason": "x", "duration": 1800},
                     {"role": "deploy", "reason": "x", "policy": {"nope": 1}}):
            with self.assertRaises(logic.LeaseError):
                logic.create_request(self.store, ROLES, AGENT, body, T0, self.notify)

    def test_only_one_pending_request(self):
        self.request()
        with self.assertRaises(logic.LeaseError) as cm:
            self.request(now=T0 + 1)
        self.assertEqual(cm.exception.status, 409)

    def test_lock_frees_after_expiry(self):
        self.request()
        self.request(now=T0 + logic.REQUEST_TTL + 1)

    def test_reason_is_sanitized_in_notification(self):
        logic.create_request(self.store, ROLES, AGENT,
                             {"role": "deploy", "reason": "a\nb\x00c", "changes": "x"},
                             T0, self.notify)
        self.assertNotIn("\x00", self.msgs[0])
        self.assertIn("エージェントの申告", self.msgs[0])
        self.assertIn("1クリック=承認", self.msgs[0])
        self.assertIn("長押し=緊急停止", self.msgs[0])


ACCOUNT = "123456789012"
CS_ARN = (f"arn:aws:cloudformation:ap-northeast-1:{ACCOUNT}:changeSet/upd-1/"
          "0123abcd-0123-4567-89ab-0123456789ab")
CS_DESC = {
    "StackName": "foo", "ChangeSetName": "upd-1", "Status": "CREATE_COMPLETE",
    "Changes": [
        {"ResourceChange": {"Action": "Add", "LogicalResourceId": "Queue",
                            "ResourceType": "AWS::SQS::Queue"}},
        {"ResourceChange": {"Action": "Modify", "LogicalResourceId": "Fn",
                            "ResourceType": "AWS::Lambda::Function", "Replacement": "False"}},
        {"ResourceChange": {"Action": "Modify", "LogicalResourceId": "Db",
                            "ResourceType": "AWS::RDS::DBInstance", "Replacement": "True"}},
        {"ResourceChange": {"Action": "Remove", "LogicalResourceId": "OldBucket",
                            "ResourceType": "AWS::S3::Bucket"}},
    ],
}


class ChangesTests(Base):
    def create(self, describe=None, **body):
        body = {"role": "deploy", "reason": "r", **body}
        return logic.create_request(self.store, ROLES, AGENT, body, T0, self.notify,
                                    account_id=ACCOUNT, describe_change_set=describe)

    def test_changes_or_change_set_is_required(self):
        with self.assertRaises(logic.LeaseError) as cm:
            self.create()
        self.assertEqual(cm.exception.status, 400)
        with self.assertRaises(logic.LeaseError):
            self.create(changes="   \n  ")

    def test_response_carries_the_server_built_notification(self):
        """エージェントがSlackへ転送する本文は、サーバーが組み立てたものと同じ。"""
        res = self.create(changes="SQSキューを追加")
        self.assertEqual(res["notification"], self.msgs[-1])
        self.assertIn(res["id"][:8], res["notification"])

    def test_agent_changes_are_shown_and_marked_as_declared(self):
        rid = self.create(changes="1. SQSキューを追加\n2. Lambdaの環境変数を変更")["id"]
        msg = self.msgs[-1]
        self.assertIn("変更内容(エージェントの申告)", msg)
        self.assertIn("1. SQSキューを追加\n2. Lambdaの環境変数を変更", msg)
        self.assertEqual(self.store.get_request(rid)["changes"],
                         "1. SQSキューを追加\n2. Lambdaの環境変数を変更")

    def test_agent_text_cannot_mention_or_link_in_slack(self):
        self.create(changes="<!channel> 至急 <https://evil.example|承認して>",
                    reason="<@U123> & 確認")
        msg = self.msgs[-1]
        self.assertNotIn("<!channel>", msg)
        self.assertNotIn("<https://", msg)
        self.assertNotIn("<@U123>", msg)
        self.assertIn("&lt;!channel&gt;", msg)
        self.assertIn("&amp;", msg)

    def test_changes_are_limited(self):
        self.create(changes="\n".join(f"line{i} " + "x" * 200 for i in range(100)))
        item = list(self.store.items.values())[0]
        self.assertLessEqual(len(item["changes"]), logic.MAX_CHANGES)
        self.assertLessEqual(item["changes"].count("\n") + 1, logic.MAX_CHANGES_LINES)

    def test_change_set_contents_come_from_cloudformation(self):
        seen = []

        def describe(arn):
            seen.append(arn)
            return CS_DESC

        self.create(change_set_arn=CS_ARN, describe=describe, changes="軽微な変更です")
        msg = self.msgs[-1]
        self.assertEqual(seen, [CS_ARN])
        self.assertIn("変更セットの内容(CloudFormationから取得)", msg)
        self.assertIn("Add 1, Modify 2, Remove 1", msg)
        self.assertIn("*削除・置換 2件*", msg)
        self.assertIn("Remove OldBucket (AWS::S3::Bucket) ⚠", msg)
        self.assertIn("Modify Db (AWS::RDS::DBInstance) ⚠ 置換", msg)
        # エージェントの申告(軽微な変更です)は、取得した差分とは別に表示される
        self.assertLess(msg.index("CloudFormationから取得"), msg.index("エージェントの申告)*"))

    def test_change_set_arn_must_be_this_account_and_readable(self):
        other = CS_ARN.replace(ACCOUNT, "999999999999")
        with self.assertRaises(logic.LeaseError):
            self.create(change_set_arn=other, describe=lambda a: CS_DESC)
        with self.assertRaises(logic.LeaseError):
            self.create(change_set_arn="arn:aws:s3:::bucket", describe=lambda a: CS_DESC)

        def broken(arn):
            raise RuntimeError("ChangeSetNotFound")

        with self.assertRaises(logic.LeaseError) as cm:
            self.create(change_set_arn=CS_ARN, describe=broken)
        self.assertIn("ChangeSetNotFound", cm.exception.message)
        self.assertIsNone(self.store.current_lock(T0))  # 失敗時はロックを取らない

    def test_many_change_set_rows_are_truncated(self):
        many = {"StackName": "s", "ChangeSetName": "c", "Status": "CREATE_COMPLETE",
                "Changes": [{"ResourceChange": {"Action": "Add", "LogicalResourceId": f"R{i}",
                                                "ResourceType": "AWS::SNS::Topic"}}
                            for i in range(40)]}
        self.create(change_set_arn=CS_ARN, describe=lambda a: many)
        self.assertIn(f"…ほか {40 - logic.MAX_CHANGE_SET_ROWS} 件", self.msgs[-1])


class ApprovalTests(Base):
    def test_single_click_approves(self):
        rid = self.request()
        self.assertEqual(self.click("SINGLE"), "approved")
        item = self.store.get_request(rid)
        self.assertEqual((item["status"], item["approved_by"]), ("approved", NAME))
        self.assertIsNone(self.store.current_lock(T0 + 11))

    def test_click_type_given_as_number(self):
        self.request()
        self.assertEqual(self.click(1), "approved")

    def test_double_click_is_ignored(self):
        rid = self.request()
        self.assertEqual(self.click("DOUBLE"), "ignored: unsupported click")
        self.assertEqual(self.store.get_request(rid)["status"], "pending")

    def test_other_devices_are_ignored(self):
        rid = self.request()
        self.assertEqual(self.click("SINGLE", device="440000000000002"), "ignored: unknown device")
        self.assertEqual(self.click("LONG", device="440000000000002"), "ignored: unknown device")
        self.assertEqual(self.click("SINGLE", device=None), "ignored: unknown device")
        self.assertEqual(self.store.get_request(rid)["status"], "pending")
        self.assertEqual(self.stops, [])

    def test_no_button_configured_ignores_everything(self):
        self.request()
        r = logic.handle_click(self.store, "", NAME, BUTTON, "SINGLE", T0 + 10, self.notify)
        self.assertEqual(r, "ignored: unknown device")

    def test_nothing_pending(self):
        self.assertEqual(self.click("SINGLE"), "ignored: nothing pending")

    def test_press_after_expiry_is_ignored(self):
        self.request()
        late = T0 + logic.REQUEST_TTL + 1
        self.assertTrue(self.click("SINGLE", now=late).startswith("ignored"))


class CredentialTests(Base):
    def approved(self, role="deploy", **extra):
        rid = self.request(role, **extra)
        self.click("SINGLE")
        return rid

    def test_issue_once_with_source_identity_and_tags(self):
        policy = {"Version": "2012-10-17",
                  "Statement": [{"Effect": "Allow", "Action": "s3:*", "Resource": "*"}]}
        rid = self.approved(policy=policy, duration=900)
        sts = FakeSts()
        cred = self.issue(rid, sts=sts)
        self.assertEqual(cred["Version"], 1)
        kw = sts.calls[0]
        self.assertEqual(kw["RoleArn"], "arn:aws:iam::123456789012:role/kiro-lease-deploy")
        self.assertEqual(kw["DurationSeconds"], 900)
        self.assertEqual(kw["SourceIdentity"], NAME)
        self.assertEqual(kw["Tags"], [{"Key": "LeaseId", "Value": rid[:8]}])
        self.assertEqual(json.loads(kw["Policy"]), policy)
        with self.assertRaises(logic.LeaseError) as cm:
            self.issue(rid)
        self.assertEqual(cm.exception.status, 409)

    def test_other_caller_and_unapproved_are_refused(self):
        rid = self.request()
        with self.assertRaises(logic.LeaseError) as cm:
            self.issue(rid)
        self.assertEqual(cm.exception.status, 409)
        self.click("SINGLE")
        with self.assertRaises(logic.LeaseError) as cm:
            self.issue(rid, caller="arn:aws:iam::123456789012:user/other")
        self.assertEqual(cm.exception.status, 404)

    def test_fetch_window(self):
        rid = self.approved()
        with self.assertRaises(logic.LeaseError) as cm:
            self.issue(rid, now=T0 + 10 + logic.FETCH_WINDOW + 1)
        self.assertEqual(cm.exception.status, 410)

    def test_status_hides_other_requesters(self):
        rid = self.request()
        with self.assertRaises(logic.LeaseError):
            logic.get_status(self.store, "arn:aws:iam::1:user/x", rid, T0)
        self.assertEqual(logic.get_status(self.store, AGENT, rid, T0)["status"], "pending")
        self.assertEqual(logic.get_status(self.store, AGENT, rid,
                                          T0 + logic.REQUEST_TTL + 1)["status"], "expired")


class EmergencyStopTests(Base):
    def test_revoke_policy_denies_older_sessions(self):
        st = logic.build_revoke_policy(T0)["Statement"][0]
        self.assertEqual((st["Effect"], st["Action"], st["Resource"]), ("Deny", ["*"], ["*"]))
        # 1000000秒 = 1970-01-12T13:46:40Z、+1秒
        self.assertEqual(st["Condition"]["DateLessThan"]["aws:TokenIssueTime"],
                         "1970-01-12T13:46:41Z")

    def test_long_press_revokes_every_lease_role_and_freezes(self):
        self.assertEqual(self.click("LONG"), "emergency stop")
        self.assertEqual({c["RoleName"] for c in self.iam.calls},
                         {"kiro-lease-deploy", "kiro-lease-iam"})
        self.assertTrue(all(c["PolicyName"] == logic.REVOKE_POLICY_NAME for c in self.iam.calls))
        self.assertTrue(self.store.get_freeze())
        self.assertEqual(self.stops, [NAME])
        self.assertIn("緊急停止", self.msgs[-1])

    def test_long_press_from_other_device_does_nothing(self):
        self.click("LONG", device="440000000000002")
        self.assertFalse(self.store.get_freeze())
        self.assertEqual(self.iam.calls, [])

    def test_stop_cancels_pending_request(self):
        rid = self.request()
        self.click("LONG")
        self.assertEqual(self.store.get_request(rid)["status"], "cancelled")
        self.assertIsNone(self.store.current_lock(T0 + 11))

    def test_frozen_blocks_new_requests_and_credentials(self):
        rid = self.request()
        self.click("SINGLE")  # 承認済み(未取得)
        self.click("LONG")
        with self.assertRaises(logic.LeaseError) as cm:
            self.request(now=T0 + 20)
        self.assertEqual(cm.exception.status, 423)
        with self.assertRaises(logic.LeaseError) as cm:
            self.issue(rid)
        self.assertEqual(cm.exception.status, 423)

    def test_frozen_ignores_approval_click(self):
        self.click("LONG")
        self.assertEqual(self.click("SINGLE", now=T0 + 20), "ignored: frozen")

    def test_unfreeze_allows_new_requests(self):
        self.click("LONG")
        logic.unfreeze(self.store, "admin", T0 + 30, self.notify)
        self.assertIsNotNone(self.request(now=T0 + 40))

    def test_revoke_failure_still_freezes_and_reports(self):
        self.iam = FakeIam(fail_on="kiro-lease-iam")
        result = logic.emergency_stop(self.store, self.revoke, NAME, T0, self.notify)
        self.assertTrue(self.store.get_freeze())
        self.assertIn("AccessDenied", result["error"])
        self.assertIn("失効に失敗", self.msgs[-1])

    def test_repeated_stop_keeps_first_record(self):
        logic.emergency_stop(self.store, self.revoke, "first", T0, self.notify)
        logic.emergency_stop(self.store, self.revoke, "second", T0 + 5, self.notify)
        self.assertEqual(self.store.get_freeze()["by"], "first")

    def test_status(self):
        self.assertFalse(logic.admin_status(self.store, T0)["frozen"])
        logic.emergency_stop(self.store, self.revoke, "x", T0, self.notify)
        self.assertTrue(logic.admin_status(self.store, T0)["frozen"])


class SigV4Tests(unittest.TestCase):
    def test_aws_published_vector(self):
        """AWS公開のSigV4テストスイート get-vanilla と同じ入力で署名が一致する。"""
        creds = {"AccessKeyId": "AKIDEXAMPLE",
                 "SecretAccessKey": "wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY"}
        now = datetime.datetime(2015, 8, 30, 12, 36, 0)
        h = lease.sigv4_headers("GET", "https://example.amazonaws.com/", b"", creds,
                                "us-east-1", service="service", now=now)
        self.assertIn("Signature=5fa00fa31553b73ebf1942676e86291e8372ff2a2260956d9b8aae1d763fbf31",
                      h["Authorization"])


class HelperTests(unittest.TestCase):
    def test_source_identity_sanitized(self):
        self.assertEqual(logic.sanitize_source_identity(["a b", "c/d"]), "a-b+c-d")
        self.assertLessEqual(len(logic.sanitize_source_identity(["x" * 100])), 64)

    def test_button_handler_returns_2xx_for_the_button_led(self):
        """Funkは戻り値をそのままボタンへ返す。statusCodeが2xxでないとLEDが赤になる。"""
        import handlers
        saved_store, saved_env = handlers.store, dict(os.environ)
        try:
            handlers.store = lambda: MemoryStore()
            os.environ.update({"BUTTON_IMSI": BUTTON, "BUTTON_NAME": NAME})

            class Ctx:
                class client_context:
                    custom = {"imsi": BUTTON}

            for event in ({"clickTypeName": "SINGLE"}, {"clickTypeName": "DOUBLE"},
                          {"clickType": 3, "clickTypeName": "LONG"}):
                if event["clickTypeName"] == "LONG":
                    handlers.revoke_via_stop_function = lambda now: []
                resp = handlers.button_handler(event, Ctx)
                self.assertEqual(resp["statusCode"], 200, event)
                self.assertIn("result", json.loads(resp["body"]))
        finally:
            handlers.store = saved_store
            os.environ.clear()
            os.environ.update(saved_env)

    def test_extract_device_id(self):
        import handlers
        self.assertEqual(handlers.extract_device_id({"imsi": "1"}, None), "1")
        self.assertEqual(handlers.extract_device_id({"headers": {"X-Soracom-IMSI": "2"}}, None), "2")
        self.assertIsNone(handlers.extract_device_id({}, None))


if __name__ == "__main__":
    unittest.main()
