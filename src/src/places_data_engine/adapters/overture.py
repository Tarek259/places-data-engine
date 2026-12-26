"""Overture Places adapter — stub with clear status.

S06 baseline is a pinned-release GeoParquet reader (PyArrow, by-name fields,
taxonomy mapping, immutable release manifest). PyArrow is not bundled in v1,
so this adapter declares the contract and refuses execution via policy gate
rather than pretending to work.
"""
from __future__ import annotations

from ..models import BBox
from ..policy import SOURCES, PolicyDenied
from .base import BaseAdapter, ChunkResult


class OverturePlacesAdapter(BaseAdapter):
    descriptor = SOURCES["overture_places"]
    host = "overture.disabled"

    def healthcheck(self) -> dict:
        return {"source": "overture_places", "status": "stub",
                "reason": self.descriptor.unavailable_reason}

    async def fetch_tile(self, tile: BBox, category: str) -> ChunkResult:
        raise PolicyDenied(
            "overture_places unavailable: pinned-release GeoParquet reader "
            "not implemented in v1. No request was sent.")
