"""Google Maps adapter — CONTRACT ONLY, disabled by default (S01).

Built to the fullest level that does not execute live extraction:
descriptor, validate_plan, field schema/mapping for Maps fields only,
normalization from synthetic fixture payloads, governor integration points,
and a config surface for a future verified-permission scope.

There is deliberately NO DOM selector, search/scroll automation, stealth or
anti-bot configuration, and no code path that contacts Google. The execution
entry point raises PolicyDenied before any network activity. Owner
attestation of permission (2026-12-25) is unverified — see
evidence/s01/S01_OWNER_ATTESTATION_2026-12-25.md. Activation requires
verifiable permission evidence plus an explicit code/policy change; filling
in PermissionScope alone does not enable anything.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from ..models import BBox, JobSpec, PlaceObservation
from ..policy import SOURCES, PolicyDenied
from .base import BaseAdapter, ChunkResult

# Maps fields only, per architecture + owner-stated scope. No photos,
# reviews, ratings, or other content.
FIELD_SCHEMA: dict[str, dict] = {
    "place_id": {"type": "str", "required": True, "maps_to": "source_id"},
    "name": {"type": "str", "required": True, "maps_to": "name"},
    "category": {"type": "str", "required": False, "maps_to": "category"},
    "address": {"type": "str", "required": False, "maps_to": "address"},
    "phone": {"type": "str", "required": False, "maps_to": "phone"},
    "website": {"type": "str", "required": False, "maps_to": "website"},
    "opening_hours": {"type": "str", "required": False, "maps_to": "opening_hours"},
    "lat": {"type": "float", "required": True, "maps_to": "lat"},
    "lng": {"type": "float", "required": True, "maps_to": "lng"},
}


@dataclass
class PermissionScope:
    """Config surface for a future verified permission. Empty by default.

    Recording values here is bookkeeping only; the policy gate stays
    default-deny until evidence is verified and the adapter is explicitly
    enabled in a reviewed change.
    """
    issuer: str = ""
    issued_on: str = ""
    expires_on: str = ""
    granted_to: str = ""
    operations: tuple[str, ...] = ()
    fields: tuple[str, ...] = ()
    channel: str = ""            # e.g. browser automation, if explicitly covered
    rate_limit_per_min: int | None = None
    volume_limit: int | None = None
    geographic_scope: str = ""
    storage_export_terms: str = ""
    evidence_reference: str = ""  # where the verifiable document lives

    def missing(self) -> list[str]:
        required = {"issuer": self.issuer, "issued_on": self.issued_on,
                    "expires_on": self.expires_on, "granted_to": self.granted_to,
                    "operations": self.operations, "fields": self.fields,
                    "channel": self.channel,
                    "storage_export_terms": self.storage_export_terms,
                    "evidence_reference": self.evidence_reference}
        return [k for k, v in required.items() if not v]

    def is_complete(self) -> bool:
        return not self.missing()


def normalize_fixture_place(record: dict) -> PlaceObservation:
    """Map one synthetic Maps-shaped fixture record to the common schema.

    Fixture/synthetic input only — this never parses live Google content.
    Unknown fields are dropped (Maps fields only); missing required fields
    raise ValueError.
    """
    for name, spec in FIELD_SCHEMA.items():
        if spec["required"] and record.get(name) in (None, ""):
            raise ValueError(f"fixture record missing required field {name}")
    return PlaceObservation(
        source="google_maps",
        source_id=str(record["place_id"]),
        name=str(record.get("name", "")),
        category=str(record.get("category", "")),
        lat=float(record["lat"]), lng=float(record["lng"]),
        address=str(record.get("address", "")),
        phone=str(record.get("phone", "")),
        website=str(record.get("website", "")),
        opening_hours=str(record.get("opening_hours", "")),
        attribution="Google",
    )


def normalize_fixture_payload(payload: dict) -> list[PlaceObservation]:
    return [normalize_fixture_place(r) for r in payload.get("places", [])]


class GoogleMapsAdapter(BaseAdapter):
    descriptor = SOURCES["google_maps"]
    # Governor accounting key only; never resolved or contacted.
    host = "google_maps.disabled"

    def __init__(self, gate=None, permission_scope: PermissionScope | None = None):
        super().__init__(gate)
        self.permission_scope = permission_scope or PermissionScope()

    def governor_resources(self) -> dict:
        """Credits a future authorized operation would need (S07 model):
        1 HTTP op under per-host cap 2, or 1 browser page globally."""
        return {"http": 1, "browser": 1}

    def validate_plan(self, spec: JobSpec) -> dict:
        """Structural validation, then the policy gate (default deny)."""
        spec.bbox.validate()
        if not spec.category.strip():
            raise ValueError("category required")
        # Raises PolicyDenied while disabled — before any network activity.
        self.gate.check_admission("google_maps", "bbox_category_search")
        return {"ok": True, "tiles": len(spec.bbox.tiles(spec.max_tiles))}

    def healthcheck(self) -> dict:
        return {"source": "google_maps", "status": "disabled",
                "reason": self.descriptor.unavailable_reason,
                "permission_scope_complete": self.permission_scope.is_complete(),
                "permission_scope_missing": self.permission_scope.missing()}

    async def fetch_tile(self, tile: BBox, category: str) -> ChunkResult:
        """Execution entry point: always denied in v1, zero network traffic."""
        raise PolicyDenied(
            "google_maps execution disabled: live operation blocked pending "
            "verifiable permission evidence (S01). No request was sent.")

    # Contract alias matching Architecture §4.1 naming.
    execute = fetch_tile
