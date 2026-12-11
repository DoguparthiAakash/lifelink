"""SQS-triggered worker: find compatible, eligible donors and notify them."""
import json
import os

from boto3.dynamodb.conditions import Key

import db
from compat import CAN_RECEIVE_FROM
from util import city_key, is_eligible, log, mask_phone, now_iso


def send(phone: str, message: str):
    """NOTIFY_MODE=log (default, safe for dev) or sns (real SMS)."""
    if os.environ.get("NOTIFY_MODE", "log") == "sns":
        db.sns().publish(PhoneNumber=phone, Message=message)
    else:
        log("notification.simulated", to=mask_phone(phone), message=message)


def process(request_id: str) -> int:
    item = db.table().get_item(Key={"PK": f"REQUEST#{request_id}", "SK": "META"}).get("Item")
    if not item or item["status"] != "OPEN" or item.get("notified_at"):
        return 0  # gone, closed, or already processed (SQS is at-least-once)

    limit = int(os.environ.get("MAX_NOTIFY", "50"))
    message = (f"[LifeLink] {item['urgency']}: {item['units']} unit(s) of {item['blood_group']} "
               f"blood needed at {item['hospital']}, {item['city']}. "
               f"Open the app to respond. Ref {request_id[:8]}")
    sent, seen = 0, set()
    for group in CAN_RECEIVE_FROM[item["blood_group"]]:  # exact matches first
        for donor in db.query_all(
            IndexName="GSI1",
            KeyConditionExpression=Key("GSI1PK").eq(f"DONOR#{city_key(item['city'])}#{group}"),
        ):
            uid = donor["user_id"]
            if (sent >= limit or uid in seen or uid == item["requester_id"]
                    or not donor.get("available", True)
                    or not is_eligible(donor.get("last_donated"))):
                continue
            seen.add(uid)
            send(donor["phone"], message)
            sent += 1

    db.table().update_item(
        Key={"PK": item["PK"], "SK": "META"},
        UpdateExpression="SET notified_count = :c, notified_at = :t",
        ExpressionAttributeValues={":c": sent, ":t": now_iso()},
    )
    log("request.notified", request_id=request_id, donors_notified=sent)
    return sent


def lambda_handler(event, context):
    failures = []
    for record in event.get("Records", []):
        try:
            process(json.loads(record["body"])["request_id"])
        except Exception as exc:  # noqa: BLE001
            log("notifier.error", error=str(exc), message_id=record["messageId"])
            failures.append({"itemIdentifier": record["messageId"]})  # retried, then DLQ
    return {"batchItemFailures": failures}
