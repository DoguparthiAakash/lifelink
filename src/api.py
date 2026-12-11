"""REST API Lambda (API Gateway -> this router)."""
import json
import os
import uuid
from datetime import date

from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

import db
import validators as v
from compat import can_donate
from util import (ApiError, is_eligible, log, next_eligible_date, now_iso,
                  parse_body, response, utcnow, city_key)

INTERNAL = {"PK", "SK", "GSI1PK", "GSI1SK", "GSI2PK", "GSI2SK", "entity"}
COND_FAIL = "ConditionalCheckFailedException"


def user_id(event) -> str:
    try:
        return event["requestContext"]["authorizer"]["claims"]["sub"]
    except (KeyError, TypeError):
        raise ApiError(401, "Unauthorized")


def _strip(item: dict) -> dict:
    return {k: val for k, val in item.items() if k not in INTERNAL}


def public_donor(item: dict) -> dict:
    out = _strip(item)
    out["eligible"] = is_eligible(item.get("last_donated"))
    out["next_eligible_date"] = next_eligible_date(item.get("last_donated"))
    return out


def public_request(item: dict, full: bool = False) -> dict:
    """Need-to-know: patient name, contact phone and requester id are only shown to the owner."""
    out = _strip(item)
    if not full:
        for hidden in ("patient_name", "contact_phone", "requester_id", "notified_at"):
            out.pop(hidden, None)
    return out


def _get_donor(uid):
    return db.table().get_item(Key={"PK": f"DONOR#{uid}", "SK": "PROFILE"}).get("Item")


def _get_request(rid):
    item = db.table().get_item(Key={"PK": f"REQUEST#{rid}", "SK": "META"}).get("Item")
    if not item:
        raise ApiError(404, "Request not found")
    return item


# ---------------------------------------------------------------- handlers
def health(event):
    return response(200, {"status": "ok", "time": now_iso()})


def put_donor(event):
    uid = user_id(event)
    data = v.validate_donor(parse_body(event))
    existing = _get_donor(uid) or {}
    ts = now_iso()
    item = {
        **existing, **data,
        "PK": f"DONOR#{uid}", "SK": "PROFILE", "entity": "DONOR", "user_id": uid,
        "GSI1PK": f"DONOR#{city_key(data['city'])}#{data['blood_group']}",
        "GSI1SK": uid,
        "created_at": existing.get("created_at", ts), "updated_at": ts,
    }
    db.table().put_item(Item=item)
    return response(200 if existing else 201, public_donor(item))


def get_donor(event):
    item = _get_donor(user_id(event))
    if not item:
        raise ApiError(404, "Donor profile not found")
    return response(200, public_donor(item))


def record_donation(event):
    uid = user_id(event)
    body = parse_body(event) if event.get("body") else {}
    day = body.get("date") or utcnow().date().isoformat()
    try:
        parsed = date.fromisoformat(str(day))
    except ValueError:
        raise ApiError(400, "'date' must be YYYY-MM-DD")
    if parsed > utcnow().date():
        raise ApiError(400, "'date' cannot be in the future")
    try:
        res = db.table().update_item(
            Key={"PK": f"DONOR#{uid}", "SK": "PROFILE"},
            UpdateExpression="SET last_donated = :d, updated_at = :u",
            ConditionExpression="attribute_exists(PK)",
            ExpressionAttributeValues={":d": parsed.isoformat(), ":u": now_iso()},
            ReturnValues="ALL_NEW",
        )
    except ClientError as e:
        if e.response["Error"]["Code"] == COND_FAIL:
            raise ApiError(404, "Register a donor profile first")
        raise
    return response(200, public_donor(res["Attributes"]))


def create_request(event):
    uid = user_id(event)
    data = v.validate_request(parse_body(event))
    rid, ts = str(uuid.uuid4()), now_iso()
    item = {
        "PK": f"REQUEST#{rid}", "SK": "META", "entity": "REQUEST",
        "id": rid, "requester_id": uid, **data,
        "status": "OPEN", "notified_count": 0, "created_at": ts, "updated_at": ts,
        "GSI1PK": f"REQ#{city_key(data['city'])}#{data['blood_group']}",
        "GSI1SK": f"OPEN#{ts}",
        "GSI2PK": "STATUS#OPEN", "GSI2SK": ts,
    }
    db.table().put_item(Item=item)
    queued = True
    try:
        db.sqs().send_message(QueueUrl=os.environ["QUEUE_URL"],
                              MessageBody=json.dumps({"request_id": rid}))
    except Exception as exc:  # request is saved; donors can still find it via GET /requests
        queued = False
        log("queue.send_failed", request_id=rid, error=str(exc))
    log("request.created", request_id=rid, blood_group=data["blood_group"], urgency=data["urgency"])
    return response(201, {**public_request(item, full=True), "notification_queued": queued})


def list_requests(event):
    uid = user_id(event)  # must be signed in
    qs = event.get("queryStringParameters") or {}
    if not qs.get("city"):
        raise ApiError(400, "'city' query parameter is required")
    bg = v.blood_group(qs.get("blood_group"))
    items = list(db.query_all(
        IndexName="GSI1",
        KeyConditionExpression=Key("GSI1PK").eq(f"REQ#{city_key(qs['city'])}#{bg}")
        & Key("GSI1SK").begins_with("OPEN#"),
        ScanIndexForward=False, Limit=50,
    ))[:50]
    return response(200, [public_request(i, full=i["requester_id"] == uid) for i in items])


def get_request(event):
    uid = user_id(event)
    item = _get_request(event["pathParameters"]["id"])
    if item["requester_id"] != uid:
        return response(200, public_request(item))
    responders = [_strip(r) for r in db.query_all(
        KeyConditionExpression=Key("PK").eq(item["PK"]) & Key("SK").begins_with("RESP#"))]
    return response(200, {**public_request(item, full=True), "responders": responders})


def respond(event):
    uid = user_id(event)
    item = _get_request(event["pathParameters"]["id"])
    if item["status"] != "OPEN":
        raise ApiError(409, f"Request is {item['status']}")
    if item["requester_id"] == uid:
        raise ApiError(400, "You cannot respond to your own request")
    donor = _get_donor(uid)
    if not donor:
        raise ApiError(404, "Register a donor profile first")
    if not can_donate(donor["blood_group"], item["blood_group"]):
        raise ApiError(400, "Your blood group is not compatible with this request")
    if not is_eligible(donor.get("last_donated")):
        raise ApiError(400, f"You are eligible to donate again on {next_eligible_date(donor['last_donated'])}")
    try:  # donor consents to share their phone with the requester by responding
        db.table().put_item(
            Item={"PK": item["PK"], "SK": f"RESP#{uid}", "entity": "RESPONSE",
                  "donor_id": uid, "name": donor["name"], "phone": donor["phone"],
                  "blood_group": donor["blood_group"], "responded_at": now_iso()},
            ConditionExpression="attribute_not_exists(PK)",
        )
    except ClientError as e:
        if e.response["Error"]["Code"] == COND_FAIL:
            raise ApiError(409, "You have already responded to this request")
        raise
    log("request.responded", request_id=item["id"])
    return response(200, {"hospital": item["hospital"], "city": item["city"],
                          "contact_phone": item["contact_phone"],
                          "message": "Thank you! Please contact the hospital to confirm."})


def fulfill(event):
    uid = user_id(event)
    item = _get_request(event["pathParameters"]["id"])
    if item["requester_id"] != uid:
        raise ApiError(403, "Only the requester can close this request")
    try:
        db.close_request(item, "FULFILLED")
    except ClientError as e:
        if e.response["Error"]["Code"] == COND_FAIL:
            raise ApiError(409, "Request is no longer open")
        raise
    log("request.fulfilled", request_id=item["id"])
    return response(200, {"id": item["id"], "status": "FULFILLED"})


ROUTES = {
    ("GET", "/health"): health,
    ("PUT", "/donors/me"): put_donor,
    ("GET", "/donors/me"): get_donor,
    ("POST", "/donors/me/donations"): record_donation,
    ("POST", "/requests"): create_request,
    ("GET", "/requests"): list_requests,
    ("GET", "/requests/{id}"): get_request,
    ("POST", "/requests/{id}/respond"): respond,
    ("POST", "/requests/{id}/fulfill"): fulfill,
}


def lambda_handler(event, context):
    handler = ROUTES.get((event.get("httpMethod"), event.get("resource")))
    if handler is None:
        return response(404, {"error": "Route not found"})
    try:
        return handler(event)
    except ApiError as e:
        return response(e.status, {"error": e.message})
    except Exception as exc:  # noqa: BLE001
        log("api.unhandled_error", error=str(exc), route=event.get("resource"))
        return response(500, {"error": "Internal server error"})
