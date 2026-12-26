"""Consistent-snapshot export (CSV/JSON) with attribution + formula guard."""
from __future__ import annotations

import csv
import io
import json

from .policy import PolicyGate
from .store import Store

COLUMNS = ["source", "source_id", "name", "category", "lat", "lng", "address",
           "phone", "website", "opening_hours", "attribution", "revision",
           "first_seen", "last_seen"]


def _guard(value):
    """CSV formula-injection guard."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


def export_rows(store: Store, gate: PolicyGate, job_id: str = "") -> list[dict]:
    rows = store.export_snapshot(job_id)
    for source in {r["source"] for r in rows}:
        gate.check_export(source)
    return rows


def to_csv(rows: list[dict]) -> str:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=COLUMNS, extrasaction="ignore")
    writer.writeheader()
    for r in rows:
        writer.writerow({k: _guard(r.get(k, "")) for k in COLUMNS})
    return buf.getvalue()


def to_json(rows: list[dict]) -> str:
    slim = [{k: r.get(k) for k in COLUMNS} for r in rows]
    return json.dumps({"count": len(slim), "places": slim},
                      ensure_ascii=False, indent=2)
