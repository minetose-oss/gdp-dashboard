"""Fail-closed parser for a reviewed sales-brief cash-close snapshot."""
from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

BANGKOK = ZoneInfo("Asia/Bangkok")


@dataclass(frozen=True)
class CashClose:
    close: float
    change_pct: float
    session_date: date
    source: str


def target_cash_date(cutoff: datetime) -> date:
    # The morning report requests the prior Bangkok business date. On local
    # exchange holidays, omit unsupported rows instead of silently rolling them.
    if cutoff.tzinfo is None or cutoff.utcoffset() is None:
        raise ValueError("timezone-aware cutoff required")
    d = cutoff.astimezone(BANGKOK).date() - timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def read_snapshot(path: str, symbols, cutoff: datetime) -> dict[str, CashClose]:
    expected = target_cash_date(cutoff)
    keys = set(symbols)
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if payload.get("schemaVersion") != 1 or not isinstance(payload.get("rows"), dict):
        raise ValueError("invalid snapshot schema")
    out = {}
    for s, row in payload["rows"].items():
        if s not in keys or not isinstance(row, dict):
            continue
        try:
            d = date.fromisoformat(row["sessionDate"])
            published = datetime.fromisoformat(row["knownAt"])
            u = urlsplit(row["source"])
            close, pct = row["close"], row["changePct"]
            if (
                d != expected or row.get("kind") != "cash_close"
                or published.utcoffset() is None or published > cutoff
                or published.astimezone(BANGKOK).date() < d
                or u.scheme != "https" or not u.hostname
                or u.hostname == "yahoo.com" or u.hostname.endswith(".yahoo.com")
                or u.username or u.password
                or type(close) not in (int, float) or type(pct) not in (int, float)
                or not math.isfinite(close) or not math.isfinite(pct) or close <= 0
            ):
                continue
            out[s] = CashClose(float(close), float(pct), d, row["source"])
        except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
            continue
    return out
