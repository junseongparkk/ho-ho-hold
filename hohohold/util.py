"""Small shared helpers: canonical JSON, hashing, time formatting."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))


def canonical_json(obj) -> str:
    """Stable JSON encoding used for every digest and hash in the receipt."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256_hex(data) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    if not isinstance(data, (bytes, bytearray)):
        raise TypeError("sha256_hex expects str or bytes")
    return hashlib.sha256(data).hexdigest()


def digest_of(obj) -> str:
    return sha256_hex(canonical_json(obj))


def now_iso(now: datetime | None = None) -> str:
    """ISO-8601 with the +09:00 offset, e.g. 2026-12-27T08:00:00+09:00."""
    if now is None:
        now = datetime.now(KST)
    if now.tzinfo is None:
        now = now.replace(tzinfo=KST)
    return now.astimezone(KST).replace(microsecond=0).isoformat()


def parse_iso(value: str) -> datetime:
    if not isinstance(value, str) or not value:
        raise ValueError("invalid timestamp: %r" % (value,))
    text = value[:-1] + "+00:00" if value.endswith("Z") else value
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=KST)
    return dt.astimezone(KST)


def fmt_kst(value: str | datetime) -> str:
    dt = parse_iso(value) if isinstance(value, str) else value.astimezone(KST)
    return dt.strftime("%Y-%m-%d %H:%M") + " KST"


def short(value: str, n: int = 12) -> str:
    return value[:n]
