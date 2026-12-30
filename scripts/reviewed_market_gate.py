"""No-send staging guard. Calendar and quote manifests require independent,
authorized producers. No real producer, licensing or deployment is configured.
"""
from __future__ import annotations

import hashlib
import json
import math
from datetime import datetime, date
from pathlib import Path

class DataGap(ValueError):
    pass

def stamp(value):
    dt = datetime.fromisoformat(value)
    if dt.utcoffset() is None:
        raise DataGap("timezone required")
    return dt

def day(value):
    if date.fromisoformat(value).isoformat() != value:
        raise DataGap("noncanonical session")
    return value

def number(value):
    return type(value) in (int, float) and math.isfinite(value) and value > 0

def unique_rows(rows, expected):
    out = {}
    for row in rows:
        sym = row["symbol"]
        if sym in out:
            raise DataGap("duplicate symbol")
        out[sym] = row
    if set(out) != set(expected):
        raise DataGap("incorrect coverage")
    return out

def reviewed_quotes(calendar_path, snapshot_path, required, approved_sources, as_of):
    """Return normalized equity prices and a common snapshot digest.
    The calendar must be generated independently of the price provider.
    Closed venues are blocked until the renderer supports explicitly labeled carry.
    A digest is an identity receipt, not a cryptographic trust attestation.
    """
    end = stamp(as_of)
    if not calendar_path or not snapshot_path or not approved_sources:
        raise DataGap("reviewed calendar, snapshot and source allowlist required")
    try:
        cb, qb = Path(calendar_path).read_bytes(), Path(snapshot_path).read_bytes()
        cal, snap = json.loads(cb), json.loads(qb)
        if cal["version"] != 1 or snap["version"] != 1:
            raise DataGap("unsupported schema")
        if cal["as_of"] != as_of or snap["as_of"] != as_of:
            raise DataGap("snapshot issuance mismatch")
        if not cal["source"] or snap["calendar_sha256"] != hashlib.sha256(cb).hexdigest():
            raise DataGap("calendar identity mismatch")
        if stamp(cal["published_at"]) > stamp(snap["published_at"]) or stamp(snap["published_at"]) > end:
            raise DataGap("manifest unavailable at decision time")
        exp, rows = unique_rows(cal["sessions"], required), unique_rows(snap["quotes"], required)
        output = {}
        for sym in required:
            c, q = exp[sym], rows[sym]
            if c["status"] != "OPEN":
                raise DataGap(f"{sym}: closure or unknown requires reviewed display")
            cur, prev = day(c["session"]), day(c["prior_session"])
            if prev >= cur or day(q["session"]) != cur or day(q["prior_session"]) != prev:
                raise DataGap(f"{sym}: session mismatch")
            # The reviewed calendar is the independent authority for adjacent sessions.
            prior_close_at, close_at = stamp(c["prior_close_at"]), stamp(c["close_at"])
            if not prior_close_at < close_at <= end:
                raise DataGap(f"{sym}: invalid close clocks")
            actual = stamp(q["published_at"])
            if not close_at <= actual <= stamp(q["read_at"]) <= stamp(snap["published_at"]) <= end:
                raise DataGap(f"{sym}: price unavailable at cutoff")
            if q["source"] not in approved_sources or not q["source_record"]:
                raise DataGap(f"{sym}: unapproved price source")
            a, b = q["close"], q["prior_close"]
            if not number(a) or not number(b):
                raise DataGap(f"{sym}: missing/invalid price")
            pct = (a / b - 1) * 100
            reported = q.get("change_pct")
            if type(reported) not in (int, float) or not math.isfinite(reported) or abs(pct - reported) > 0.011:
                raise DataGap(f"{sym}: return mismatch")
            output[sym] = (a, pct)
        digest = hashlib.sha256(cb + b"\x00" + qb).hexdigest()
        return output, digest
    except DataGap:
        raise
    except (OSError, KeyError, ValueError, TypeError, OverflowError) as exc:
        raise DataGap("invalid or absent reviewed input") from exc
