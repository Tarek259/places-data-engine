"""Bounded JSONL protocol between the Python coordinator and the Gosom worker.

Frame = one JSON object per line, UTF-8, no duplicate keys, no NaN/Infinity.
Every frame carries a "type". The coordinator enforces a hard byte cap before
parsing (so an oversized frame is never materialised) and per-chunk record and
byte credits, so a misbehaving worker cannot exhaust memory.

Message types (worker -> coordinator):
  handshake_ack  {protocol, worker_version, seeds}
  chunk          {chunk_id, seed_id, ordinal, seq, records[], canonical_hash, bytes}
  classified_error {seed_id, ordinal, class, detail}
  heartbeat      {ts}
  end_of_work    {seeds, results, errors}
  drained        {}
Coordinator -> worker:
  handshake      {protocol, job_id, limits{max_frame_bytes, max_records, credit_bytes}, request{...}}
  ack            {chunk_id, counts}
  nack           {chunk_id, reason}
  cancel         {}
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field

PROTOCOL = "gosom-bridge/1"


class ProtocolError(RuntimeError):
    """Base class for protocol violations."""


class FrameTooLarge(ProtocolError):
    """A frame exceeded the negotiated byte cap."""


class MalformedFrame(ProtocolError):
    """A frame was not valid UTF-8 JSON, had duplicate keys, or was non-finite."""


class CreditExhausted(ProtocolError):
    """A chunk exceeded the negotiated record or byte credit."""


def _no_duplicates(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise MalformedFrame(f"duplicate key {key!r} in frame")
        out[key] = value
    return out


def _no_constants(name):
    raise MalformedFrame(f"non-finite number {name} in frame")


@dataclass(frozen=True)
class Limits:
    max_frame_bytes: int = 1 << 20
    max_records: int = 500
    credit_bytes: int = 8 << 20

    def as_dict(self) -> dict:
        return {"max_frame_bytes": self.max_frame_bytes,
                "max_records": self.max_records,
                "credit_bytes": self.credit_bytes}


def decode_frame(raw: bytes, *, limits: Limits | None = None) -> dict:
    """Parse one frame, enforcing the byte cap before any allocation."""
    limits = limits or Limits()
    if len(raw) > limits.max_frame_bytes:
        raise FrameTooLarge(
            f"frame of {len(raw)} bytes exceeds cap {limits.max_frame_bytes}")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise MalformedFrame(f"frame is not valid UTF-8: {exc}") from exc
    if not text.strip():
        raise MalformedFrame("empty frame")
    try:
        obj = json.loads(text, object_pairs_hook=_no_duplicates,
                         parse_constant=_no_constants)
    except json.JSONDecodeError as exc:
        raise MalformedFrame(f"frame is not valid JSON: {exc}") from exc
    if not isinstance(obj, dict):
        raise MalformedFrame("frame must be a JSON object")
    kind = obj.get("type")
    if not isinstance(kind, str) or not kind:
        raise MalformedFrame("frame has no type")
    return obj


def encode_frame(obj: dict) -> bytes:
    """Serialise one frame. allow_nan=False keeps non-finite numbers out."""
    return (json.dumps(obj, ensure_ascii=False, separators=(",", ":"),
                       allow_nan=False) + "\n").encode("utf-8")


def validate_chunk(frame: dict, *, limits: Limits | None = None) -> list[dict]:
    """Validate a chunk frame and return its records.

    Rejects unknown record shapes, over-credit record counts and over-credit
    payload sizes before the coordinator builds any observation objects.
    """
    limits = limits or Limits()
    for key in ("chunk_id", "seed_id", "ordinal", "records"):
        if key not in frame:
            raise MalformedFrame(f"chunk frame missing {key!r}")
    records = frame["records"]
    if not isinstance(records, list):
        raise MalformedFrame("chunk records must be a list")
    if len(records) > limits.max_records:
        raise CreditExhausted(
            f"chunk carries {len(records)} records, credit is {limits.max_records}")
    payload = 0
    for record in records:
        if not isinstance(record, dict):
            raise MalformedFrame("chunk record must be an object")
        payload += len(json.dumps(record, ensure_ascii=False).encode("utf-8"))
    if payload > limits.credit_bytes:
        raise CreditExhausted(
            f"chunk payload {payload} bytes exceeds credit {limits.credit_bytes}")
    return records


@dataclass
class BridgeStats:
    chunks: int = 0
    records: int = 0
    errors: list[dict] = field(default_factory=list)
    sealed: bool = False
    exit_code: int | None = None
    dropped: int = 0
    missing: int = 0
    aliases: int = 0
    quarantined: list[dict] = field(default_factory=list)
