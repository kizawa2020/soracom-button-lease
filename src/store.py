"""依頼の保存先。DynamoDB実装とテスト用のメモリ実装を同じ形で持つ。"""
import time
from decimal import Decimal

LOCK_ID = "LOCK"
FREEZE_ID = "FREEZE"


def _clean(value):
    """DynamoDBのDecimalをint/floatに戻す。"""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, list):
        return [_clean(v) for v in value]
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items()}
    return value


class DynamoStore:
    def __init__(self, table_name, table=None):
        if table is None:
            import boto3
            table = boto3.resource("dynamodb").Table(table_name)
        self.table = table

    def _cond_failed(self, exc):
        return exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException"

    def acquire_lock(self, request_id, expires_at, now):
        from botocore.exceptions import ClientError
        try:
            self.table.put_item(
                Item={"id": LOCK_ID, "request_id": request_id, "expires_at": expires_at,
                      "ttl": expires_at + 3600},
                ConditionExpression="attribute_not_exists(id) OR expires_at < :now",
                ExpressionAttributeValues={":now": now},
            )
            return True
        except ClientError as exc:
            if self._cond_failed(exc):
                return False
            raise

    def current_lock(self, now):
        item = self.table.get_item(Key={"id": LOCK_ID}, ConsistentRead=True).get("Item")
        if not item:
            return None
        item = _clean(item)
        return item["request_id"] if item["expires_at"] >= now else None

    def release_lock(self, request_id):
        from botocore.exceptions import ClientError
        try:
            self.table.delete_item(
                Key={"id": LOCK_ID},
                ConditionExpression="request_id = :r",
                ExpressionAttributeValues={":r": request_id},
            )
        except ClientError as exc:
            if not self._cond_failed(exc):
                raise

    def put_request(self, item):
        self.table.put_item(Item=item)

    def get_request(self, request_id):
        item = self.table.get_item(Key={"id": request_id}, ConsistentRead=True).get("Item")
        return _clean(item) if item else None

    # --- 緊急停止(凍結)フラグ ---
    def get_freeze(self):
        item = self.table.get_item(Key={"id": FREEZE_ID}, ConsistentRead=True).get("Item")
        return _clean(item) if item else None

    def set_freeze(self, by, now):
        """すでに凍結中なら最初の記録を残す。"""
        from botocore.exceptions import ClientError
        try:
            self.table.put_item(
                Item={"id": FREEZE_ID, "by": by, "frozen_at": now},
                ConditionExpression="attribute_not_exists(id)",
            )
        except ClientError as exc:
            if not self._cond_failed(exc):
                raise

    def clear_freeze(self):
        self.table.delete_item(Key={"id": FREEZE_ID})

    def transition(self, request_id, from_status, to_status, extra=None):
        from botocore.exceptions import ClientError
        extra = extra or {}
        sets = ["#s = :to"]
        values = {":to": to_status, ":from": from_status}
        for i, (key, val) in enumerate(extra.items()):
            sets.append(f"{key} = :x{i}")
            values[f":x{i}"] = val
        try:
            self.table.update_item(
                Key={"id": request_id},
                UpdateExpression="SET " + ", ".join(sets),
                ConditionExpression="#s = :from",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues=values,
            )
            return True
        except ClientError as exc:
            if self._cond_failed(exc):
                return False
            raise


class MemoryStore:
    """テスト用。DynamoStoreと同じ条件で動く。"""

    def __init__(self):
        self.items = {}
        self.lock = None
        self.freeze = None

    def get_freeze(self):
        return dict(self.freeze) if self.freeze else None

    def set_freeze(self, by, now):
        if self.freeze is None:
            self.freeze = {"by": by, "frozen_at": now}

    def clear_freeze(self):
        self.freeze = None

    def acquire_lock(self, request_id, expires_at, now):
        if self.lock is None or self.lock["expires_at"] < now:
            self.lock = {"request_id": request_id, "expires_at": expires_at}
            return True
        return False

    def current_lock(self, now):
        if self.lock and self.lock["expires_at"] >= now:
            return self.lock["request_id"]
        return None

    def release_lock(self, request_id):
        if self.lock and self.lock["request_id"] == request_id:
            self.lock = None

    def put_request(self, item):
        self.items[item["id"]] = dict(item)

    def get_request(self, request_id):
        item = self.items.get(request_id)
        return dict(item) if item else None

    def transition(self, request_id, from_status, to_status, extra=None):
        item = self.items.get(request_id)
        if not item or item["status"] != from_status:
            return False
        item["status"] = to_status
        item.update(extra or {})
        return True


def now_epoch():
    return int(time.time())
