import json
import os

import boto3
import pytest
from moto import mock_aws

os.environ.update(TABLE_NAME="lifelink-test", AWS_DEFAULT_REGION="us-east-1",
                  AWS_ACCESS_KEY_ID="test", AWS_SECRET_ACCESS_KEY="test",
                  NOTIFY_MODE="log", EXPIRY_HOURS="72")

import api  # noqa: E402
import db  # noqa: E402
import expirer  # noqa: E402
import notifier  # noqa: E402
from compat import BLOOD_GROUPS, CAN_RECEIVE_FROM, can_donate  # noqa: E402


@pytest.fixture(autouse=True)
def aws():
    with mock_aws():
        db.reset()
        ddb = boto3.client("dynamodb")
        attrs = ["PK", "SK", "GSI1PK", "GSI1SK", "GSI2PK", "GSI2SK"]
        ddb.create_table(
            TableName="lifelink-test", BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[{"AttributeName": a, "AttributeType": "S"} for a in attrs],
            KeySchema=[{"AttributeName": "PK", "KeyType": "HASH"},
                       {"AttributeName": "SK", "KeyType": "RANGE"}],
            GlobalSecondaryIndexes=[
                {"IndexName": n, "Projection": {"ProjectionType": "ALL"},
                 "KeySchema": [{"AttributeName": f"{n}PK", "KeyType": "HASH"},
                               {"AttributeName": f"{n}SK", "KeyType": "RANGE"}]}
                for n in ("GSI1", "GSI2")])
        os.environ["QUEUE_URL"] = boto3.client("sqs").create_queue(QueueName="q")["QueueUrl"]
        yield
        db.reset()


def call(method, resource, uid=None, body=None, rid=None, query=None):
    event = {"httpMethod": method, "resource": resource,
             "pathParameters": {"id": rid} if rid else None,
             "queryStringParameters": query,
             "body": json.dumps(body) if body is not None else None,
             "requestContext": {"authorizer": {"claims": {"sub": uid}}} if uid else {}}
    r = api.lambda_handler(event, None)
    return r["statusCode"], (json.loads(r["body"]) if r["body"] else None)


def donor(uid, bg, city="Karur", **kw):
    body = {"name": f"Donor {uid}", "phone": "+919876543210", "blood_group": bg, "city": city, **kw}
    status, out = call("PUT", "/donors/me", uid, body)
    assert status == 201, out
    return out


REQ = {"patient_name": "Ravi", "blood_group": "A+", "units": 2, "city": "karur",
       "hospital": "Govt Hospital", "contact_phone": "+919000000001", "urgency": "critical"}


# ------------------------------------------------------------- unit
def test_compatibility_matrix():
    assert can_donate("O-", "AB+") and can_donate("A+", "AB+")
    assert not can_donate("A+", "O-") and not can_donate("B+", "A+")
    for g in BLOOD_GROUPS:
        assert CAN_RECEIVE_FROM[g][0] == g  # exact match is first


def test_auth_and_validation():
    assert call("GET", "/donors/me")[0] == 401
    assert call("PUT", "/donors/me", "u1", {"name": "x"})[0] == 400
    bad = {"name": "x", "phone": "12345", "blood_group": "A+", "city": "Karur"}
    assert call("PUT", "/donors/me", "u1", bad)[0] == 400
    assert call("POST", "/requests", "u1", {**REQ, "units": 99})[0] == 400
    assert call("POST", "/requests", "u1", {**REQ, "blood_group": "Z+"})[0] == 400
    assert call("GET", "/nope")[0] == 404


# ------------------------------------------------------------- donors
def test_donor_profile_and_cooldown():
    donor("u1", "O+")
    status, d = call("GET", "/donors/me", "u1")
    assert status == 200 and d["eligible"] is True
    status, d = call("POST", "/donors/me/donations", "u1", {})
    assert status == 200 and d["eligible"] is False and d["next_eligible_date"]
    assert call("POST", "/donors/me/donations", "u1", {"date": "2999-01-01"})[0] == 400
    assert call("POST", "/donors/me/donations", "nobody", {})[0] == 404


# ------------------------------------------------------------- full flow
def test_request_flow_end_to_end(monkeypatch):
    sent = []
    monkeypatch.setattr(notifier, "send", lambda phone, msg: sent.append(msg))

    donor("exact", "A+")
    donor("universal", "O-")
    donor("wrong-group", "B+")
    donor("wrong-city", "A+", city="Chennai")
    donor("cooldown", "A+")
    call("POST", "/donors/me/donations", "cooldown", {})
    donor("unavailable", "A+", available=False)
    donor("requester", "A+")  # requester is also a donor: must not be notified

    status, req = call("POST", "/requests", "requester", REQ)
    assert status == 201 and req["urgency"] == "CRITICAL" and req["notification_queued"]
    rid = req["id"]

    # the message really reached the queue
    msgs = boto3.client("sqs").receive_message(QueueUrl=os.environ["QUEUE_URL"])["Messages"]
    assert json.loads(msgs[0]["Body"]) == {"request_id": rid}

    # worker: only compatible + eligible + available + same-city donors
    event = {"Records": [{"messageId": "m1", "body": msgs[0]["Body"]}]}
    assert notifier.lambda_handler(event, None) == {"batchItemFailures": []}
    assert len(sent) == 2
    assert "Ravi" not in sent[0]  # no patient PII in SMS
    notifier.lambda_handler(event, None)  # duplicate delivery is idempotent
    assert len(sent) == 2

    # privacy: other users don't see patient/contact details
    status, view = call("GET", "/requests/{id}", "exact", rid=rid)
    assert status == 200 and "contact_phone" not in view and "patient_name" not in view
    status, listing = call("GET", "/requests", "exact", query={"city": "Karur", "blood_group": "A "})
    assert status == 200 and len(listing) == 1 and "contact_phone" not in listing[0]

    # respond: compat / duplicate / own-request rules
    assert call("POST", "/requests/{id}/respond", "wrong-group", rid=rid)[0] == 400
    assert call("POST", "/requests/{id}/respond", "cooldown", rid=rid)[0] == 400
    assert call("POST", "/requests/{id}/respond", "requester", rid=rid)[0] == 400
    status, out = call("POST", "/requests/{id}/respond", "universal", rid=rid)
    assert status == 200 and out["contact_phone"] == "+919000000001"
    assert call("POST", "/requests/{id}/respond", "universal", rid=rid)[0] == 409

    # requester sees responders; others cannot close it
    status, owner = call("GET", "/requests/{id}", "requester", rid=rid)
    assert owner["contact_phone"] and len(owner["responders"]) == 1
    assert call("POST", "/requests/{id}/fulfill", "exact", rid=rid)[0] == 403
    assert call("POST", "/requests/{id}/fulfill", "requester", rid=rid)[0] == 200
    assert call("POST", "/requests/{id}/fulfill", "requester", rid=rid)[0] == 409
    assert call("POST", "/requests/{id}/respond", "exact", rid=rid)[0] == 409
    assert call("GET", "/requests", "exact", query={"city": "Karur", "blood_group": "A+"})[1] == []


def test_notifier_failure_goes_to_batch_failures():
    event = {"Records": [{"messageId": "bad", "body": "not json"}]}
    assert notifier.lambda_handler(event, None) == {"batchItemFailures": [{"itemIdentifier": "bad"}]}


# ------------------------------------------------------------- scheduled job
def test_expirer_only_closes_old_open_requests():
    _, old = call("POST", "/requests", "r1", REQ)
    _, fresh = call("POST", "/requests", "r2", REQ)
    db.table().update_item(
        Key={"PK": f"REQUEST#{old['id']}", "SK": "META"},
        UpdateExpression="SET GSI2SK = :t",
        ExpressionAttributeValues={":t": "2020-01-01T00:00:00.000000Z"})
    assert expirer.lambda_handler({}, None) == {"expired": 1}
    assert call("GET", "/requests/{id}", "x", rid=old["id"])[1]["status"] == "EXPIRED"
    assert call("GET", "/requests/{id}", "x", rid=fresh["id"])[1]["status"] == "OPEN"
    assert expirer.lambda_handler({}, None) == {"expired": 0}
