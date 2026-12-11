"""Scheduled (EventBridge) job: close OPEN requests older than EXPIRY_HOURS."""
import os
from datetime import timedelta

from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

import db
from util import iso, log, utcnow


def lambda_handler(event, context):
    hours = int(os.environ.get("EXPIRY_HOURS", "72"))
    cutoff = iso(utcnow() - timedelta(hours=hours))
    expired = 0
    for item in db.query_all(
        IndexName="GSI2",
        KeyConditionExpression=Key("GSI2PK").eq("STATUS#OPEN") & Key("GSI2SK").lt(cutoff),
    ):
        try:
            db.close_request(item, "EXPIRED")
            expired += 1
        except ClientError as e:
            if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise  # lost a race with fulfill(); that's fine
    log("requests.expired", count=expired, cutoff=cutoff)
    return {"expired": expired}
