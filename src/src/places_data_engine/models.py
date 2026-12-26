"""Domain models. No framework imports (Architecture v1.8 dependency rule)."""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass, field

JOB_STATUSES = ("queued", "running", "paused", "cancelled", "completed",
                "failed", "interrupted")


@dataclass(frozen=True)
class BBox:
    """Bounding box: south, west, north, east (degrees)."""
    south: float
    west: float
    north: float
    east: float

    def validate(self) -> None:
        if not (-90 <= self.south < self.north <= 90):
            raise ValueError("bbox latitude range invalid")
        if not (-180 <= self.west < self.east <= 180):
            raise ValueError("bbox longitude range invalid")
        if (self.north - self.south) > 2.0 or (self.east - self.west) > 2.0:
            raise ValueError("bbox too large for a single job (max 2 degrees per side)")

    @classmethod
    def parse(cls, text: str) -> "BBox":
        parts = [float(p) for p in text.split(",")]
        if len(parts) != 4:
            raise ValueError("bbox must be 'south,west,north,east'")
        box = cls(*parts)
        box.validate()
        return box

    def tiles(self, max_tiles: int = 16) -> list["BBox"]:
        """Split into a bounded grid of tiles; each tile is one checkpointed chunk."""
        lat_span, lng_span = self.north - self.south, self.east - self.west
        # Aim for tiles of roughly <=0.02 degrees, capped by max_tiles.
        import math
        rows = max(1, min(8, math.ceil(lat_span / 0.02)))
        cols = max(1, min(8, math.ceil(lng_span / 0.02)))
        while rows * cols > max_tiles:
            if rows >= cols and rows > 1:
                rows -= 1
            elif cols > 1:
                cols -= 1
            else:
                break
        out = []
        for r in range(rows):
            for c in range(cols):
                out.append(BBox(
                    self.south + lat_span * r / rows,
                    self.west + lng_span * c / cols,
                    self.south + lat_span * (r + 1) / rows,
                    self.west + lng_span * (c + 1) / cols,
                ))
        return out

    def as_tuple(self):
        return (self.south, self.west, self.north, self.east)


@dataclass
class PlaceObservation:
    source: str
    source_id: str
    name: str
    category: str
    lat: float
    lng: float
    address: str = ""
    phone: str = ""
    website: str = ""
    opening_hours: str = ""
    attribution: str = ""

    def validate(self) -> str | None:
        """Return rejection reason or None."""
        if not self.source_id:
            return "missing_source_id"
        if not (-90 <= self.lat <= 90 and -180 <= self.lng <= 180):
            return "coordinates_out_of_range"
        if self.lat == 0 and self.lng == 0:
            return "coordinates_missing"
        return None

    def fingerprint(self) -> str:
        payload = json.dumps(
            [self.name, self.category, round(self.lat, 7), round(self.lng, 7),
             self.address, self.phone, self.website, self.opening_hours],
            ensure_ascii=False, separators=(",", ":"))
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


@dataclass
class JobSpec:
    source: str
    category: str
    bbox: BBox
    max_tiles: int = 16


@dataclass
class Job:
    id: str
    source: str
    category: str
    bbox: BBox
    status: str
    total_tiles: int = 0
    completed_tiles: int = 0
    fetched: int = 0
    accepted: int = 0
    duplicates: int = 0
    updated: int = 0
    rejected: int = 0
    memberships: int = 0
    error: str = ""
    created_at: str = ""
    updated_at: str = ""
    generation: int = 0  # fence: bumped on pause/cancel/resume; commits carry it

    def to_dict(self) -> dict:
        return {
            "id": self.id, "source": self.source, "category": self.category,
            "bbox": list(self.bbox.as_tuple()), "status": self.status,
            "total_tiles": self.total_tiles, "completed_tiles": self.completed_tiles,
            "fetched": self.fetched, "accepted": self.accepted,
            "duplicates": self.duplicates, "updated": self.updated,
            "rejected": self.rejected, "memberships": self.memberships,
            "error": self.error, "created_at": self.created_at,
            "updated_at": self.updated_at, "generation": self.generation,
            "progress_pct": (round(100 * self.completed_tiles / self.total_tiles, 1)
                             if self.total_tiles else 0.0),
        }


_AR_DIACRITICS = re.compile(r"[ً-ٰٟـ]")


def normalize_search(text: str) -> str:
    """Symmetric Arabic/English search normalization (display originals retained).

    Versioned rule v1: NFKC, strip Arabic diacritics/tatweel, fold alef
    variants to ا, ى to ي, ة to ه, lowercase, collapse whitespace.
    Never used as exact source dedup identity.
    """
    t = unicodedata.normalize("NFKC", text or "")
    t = _AR_DIACRITICS.sub("", t)
    t = t.translate({ord(c): "ا" for c in "أإآٱ"})
    t = t.replace("ى", "ي").replace("ة", "ه").replace("ؤ", "و").replace("ئ", "ي")
    return " ".join(t.lower().split())
