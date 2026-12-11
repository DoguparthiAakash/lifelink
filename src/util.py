"""Shared helpers: responses, errors, time, structured logging."""
import json
import os
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def _default(o):
    if isinstance(o, Decimal):
        return int(o) if o % 1 == 0 else float(o)
    raise TypeError(f"Not serializable: {type(o)}")


def response(status, body=None):
    return {
        "statusCode": status,
        "headers": {
            "Content-Type": "application/json",
            "Access-Control-Allow-Origin": "*",
        },
        "body": json.dumps(body, default=_default) if body is not None else "",
    }


def parse_body(event) -> dict:
    raw = event.get("body")
    if not raw:
        raise ApiError(400, "Request body is required")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        raise ApiError(400, "Invalid JSON body")
    if not isinstance(data, dict):
        raise ApiError(400, "JSON body must be an object")
    return data


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    # Fixed-width format so string comparison == chronological comparison.
    return dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def now_iso() -> str:
    return iso(utcnow())


def city_key(city: str) -> str:
    return re.sub(r"\s+", " ", city.replace("#", "").strip().lower())


def eligibility_days() -> int:
    return int(os.environ.get("ELIGIBILITY_DAYS", "90"))


def is_eligible(last_donated) -> bool:
    if not last_donated:
        return True
    elapsed = (utcnow().date() - date.fromisoformat(last_donated)).days
    return elapsed >= eligibility_days()


def next_eligible_date(last_donated):
    if not last_donated:
        return None
    return (date.fromisoformat(last_donated) + timedelta(days=eligibility_days())).isoformat()


def mask_phone(phone: str) -> str:
    return phone[:3] + "****" + phone[-2:] if phone and len(phone) > 6 else "****"


def log(event: str, **fields):
    """Structured JSON logs -> easy to query with CloudWatch Logs Insights."""
    print(json.dumps({"event": event, "ts": now_iso(), **fields}, default=_default))
