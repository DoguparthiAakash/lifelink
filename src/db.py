"""AWS clients (lazy, cached) and DynamoDB access helpers."""
import os

import boto3

from util import now_iso

_cache = {}


def table():
    if "table" not in _cache:
        _cache["table"] = boto3.resource("dynamodb").Table(os.environ["TABLE_NAME"])
    return _cache["table"]


def sqs():
    if "sqs" not in _cache:
        _cache["sqs"] = boto3.client("sqs")
    return _cache["sqs"]


def sns():
    if "sns" not in _cache:
        _cache["sns"] = boto3.client("sns")
    return _cache["sns"]


def reset():
    _cache.clear()


def query_all(**kwargs):
    """Yield every item of a Query, following pagination."""
    while True:
        resp = table().query(**kwargs)
        yield from resp.get("Items", [])
        if "LastEvaluatedKey" not in resp:
            return
        kwargs["ExclusiveStartKey"] = resp["LastEvaluatedKey"]


def close_request(item: dict, new_status: str):
    """OPEN -> FULFILLED/EXPIRED. Removing GSI2PK drops it from the sparse 'open' index.

    Raises ClientError(ConditionalCheckFailedException) if it is no longer OPEN.
    """
    table().update_item(
        Key={"PK": item["PK"], "SK": "META"},
        UpdateExpression="SET #s = :n, GSI1SK = :g, updated_at = :u REMOVE GSI2PK",
        ConditionExpression="#s = :o",
        ExpressionAttributeNames={"#s": "status"},
        ExpressionAttributeValues={
            ":n": new_status,
            ":o": "OPEN",
            ":g": f"{new_status}#{item['created_at']}",
            ":u": now_iso(),
        },
    )
