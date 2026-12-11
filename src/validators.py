"""Input validation. Raise ApiError(400, ...) on bad input."""
import re

from compat import BLOOD_GROUPS
from util import ApiError

PHONE_RE = re.compile(r"^\+[1-9]\d{9,14}$")  # E.164
URGENCY = ("CRITICAL", "URGENT", "PLANNED")


def _text(data, field, max_len=100):
    val = data.get(field)
    if val is None or (isinstance(val, str) and not val.strip()):
        raise ApiError(400, f"'{field}' is required")
    if not isinstance(val, str):
        raise ApiError(400, f"'{field}' must be a string")
    val = val.strip()
    if len(val) > max_len:
        raise ApiError(400, f"'{field}' must be at most {max_len} characters")
    return val


def blood_group(raw) -> str:
    # '+' arrives as a space in unescaped query strings ("A+" -> "A ")
    bg = str(raw or "").upper().replace(" ", "+")
    if bg not in BLOOD_GROUPS:
        raise ApiError(400, f"blood_group must be one of {BLOOD_GROUPS}")
    return bg


def phone(raw, field="phone") -> str:
    if not isinstance(raw, str) or not PHONE_RE.match(raw.strip()):
        raise ApiError(400, f"'{field}' must be in E.164 format, e.g. +919876543210")
    return raw.strip()


def validate_donor(data: dict) -> dict:
    available = data.get("available", True)
    if not isinstance(available, bool):
        raise ApiError(400, "'available' must be a boolean")
    return {
        "name": _text(data, "name"),
        "phone": phone(data.get("phone")),
        "blood_group": blood_group(data.get("blood_group")),
        "city": _text(data, "city", 60),
        "available": available,
    }


def validate_request(data: dict) -> dict:
    units = data.get("units", 1)
    if isinstance(units, bool) or not isinstance(units, int) or not 1 <= units <= 10:
        raise ApiError(400, "'units' must be an integer between 1 and 10")
    urgency = str(data.get("urgency", "URGENT")).upper()
    if urgency not in URGENCY:
        raise ApiError(400, f"'urgency' must be one of {list(URGENCY)}")
    return {
        "patient_name": _text(data, "patient_name"),
        "blood_group": blood_group(data.get("blood_group")),
        "units": units,
        "city": _text(data, "city", 60),
        "hospital": _text(data, "hospital", 120),
        "contact_phone": phone(data.get("contact_phone"), "contact_phone"),
        "urgency": urgency,
    }
