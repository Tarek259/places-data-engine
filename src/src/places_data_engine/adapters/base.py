"""Provider contract (Architecture v1.8 §4.1, v1 subset)."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from ..models import BBox, JobSpec, PlaceObservation
from ..policy import PolicyGate, SourceDescriptor


class AdapterError(Exception):
    """Classified adapter failure; disposition drives governor/job handling."""
    def __init__(self, message: str, disposition: str = "fail",
                 status: int | None = None, retry_after_s: float | None = None):
        super().__init__(message)
        self.disposition = disposition  # fail | cooldown | stop
        self.status = status
        self.retry_after_s = retry_after_s


@dataclass
class ChunkResult:
    observations: list[PlaceObservation]
    payload_hash: str
    raw_bytes: int


def strict_json_loads(raw: bytes):
    """stdlib json with duplicate-key rejection (S02 finding: typed decoders
    silently last-win on duplicate keys, so guard before normalization)."""
    def no_dupes(pairs):
        obj = {}
        for k, v in pairs:
            if k in obj:
                raise ValueError(f"duplicate JSON key: {k!r}")
            obj[k] = v
        return obj
    return json.loads(raw.decode("utf-8"), object_pairs_hook=no_dupes,
                      parse_constant=_reject_constant)


def _reject_constant(name):
    raise ValueError(f"non-finite JSON constant: {name}")


def payload_hash(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


class BaseAdapter:
    descriptor: SourceDescriptor
    host: str = ""

    def __init__(self, gate: PolicyGate | None = None):
        self.gate = gate or PolicyGate()

    def validate_plan(self, spec: JobSpec) -> dict:
        self.gate.check_admission(spec.source, "bbox_category_search")
        spec.bbox.validate()
        if not spec.category.strip():
            raise ValueError("category required")
        return {"ok": True, "tiles": len(spec.bbox.tiles(spec.max_tiles))}

    async def fetch_tile(self, tile: BBox, category: str) -> ChunkResult:
        raise NotImplementedError
