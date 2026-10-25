"""Identifier and timestamp normalization shared by every parser."""
from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
HASH_RE = re.compile(r"\b[0-9a-fA-F]{64}\b")
USER_RE = re.compile(r"\buser_\d+\b", re.IGNORECASE)
PHONE_RE = re.compile(r"\+\d[\d\s().-]{6,}\d")
RESOURCE_RE = re.compile(
    r"\b(?:account|search|analytics|support|export|data_flow|backup|audit_record|tombstone|cache|"
    r"email_delivery|marketing|legal_hold|object)_\d+\b")

NULL_VALUES = {"", "null", "none", "nil", "[redacted]", "redacted", "n/a", "no direct identifier"}


def is_null(value: object) -> bool:
    return value is None or (isinstance(value, str) and value.strip().lower() in NULL_VALUES)


def email_link(email: str) -> str:
    return "email:" + email.strip().lower()


def hash_link(digest: str) -> str:
    return "hash:" + digest.strip().lower()


def user_link(user_ref: str) -> str:
    return "user:" + user_ref.strip().lower()


def phone_link(phone: str) -> str | None:
    digits = re.sub(r"\D", "", phone)
    return "phone:" + digits if len(digits) >= 7 else None


def email_sha256(email: str) -> str:
    """email_hash in user_identities.csv is sha256 of the lowercased address (verified 850/850)."""
    return hashlib.sha256(email.strip().lower().encode()).hexdigest()


def links_in(value: object) -> set[str]:
    """Every typed identifier found inside a value (string, number, list or dict)."""
    if value is None:
        return set()
    if isinstance(value, dict):
        return set().union(*(links_in(v) for v in value.values())) if value else set()
    if isinstance(value, (list, tuple, set)):
        return set().union(*(links_in(v) for v in value)) if value else set()
    text = str(value)
    found = {email_link(m) for m in EMAIL_RE.findall(text)}
    found |= {hash_link(m) for m in HASH_RE.findall(text)}
    found |= {user_link(m) for m in USER_RE.findall(text)}
    for m in PHONE_RE.findall(text):
        link = phone_link(m)
        if link:
            found.add(link)
    return found


def to_minutes(ts: str) -> float:
    """Minutes since the epoch for a normalized YYYY-MM-DDTHH:MM:SSZ timestamp."""
    return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp() / 60


def to_seconds(ts: str) -> int:
    """Seconds since the epoch for a normalized YYYY-MM-DDTHH:MM:SSZ timestamp."""
    return int(datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp())


def iso(ts: str) -> str:
    """Normalize ISO-like timestamps to YYYY-MM-DDTHH:MM:SSZ so string order equals time order."""
    ts = ts.strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", ts):
        return ts
    dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
