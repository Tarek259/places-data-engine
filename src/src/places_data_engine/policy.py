"""Source policy gate — fail-closed (Architecture v1.8 §4, S01 register).

Every source declares a descriptor; the gate is checked at job admission,
at commit, and at export. Google Maps is contract-only and disabled:
the owner's permission attestation (2026-12-25) is unverified, so no live
Google operation is admitted. Overture is a stub until a pinned release
reader is implemented (S06 baseline was PyArrow; not bundled in v1).
"""
from __future__ import annotations

from dataclasses import dataclass


class PolicyDenied(Exception):
    pass


@dataclass(frozen=True)
class SourceDescriptor:
    source_id: str
    display_name: str
    enabled: bool
    operations: tuple[str, ...]
    fields: tuple[str, ...]
    attribution: str
    license_note: str
    unavailable_reason: str = ""


COMMON_FIELDS = ("name", "category", "lat", "lng", "address", "phone",
                 "website", "opening_hours", "source_id", "attribution")

SOURCES: dict[str, SourceDescriptor] = {
    "osm_overpass": SourceDescriptor(
        source_id="osm_overpass",
        display_name="OpenStreetMap (Overpass, targeted)",
        enabled=True,
        operations=("bbox_category_search",),
        fields=COMMON_FIELDS,
        attribution="© OpenStreetMap contributors",
        license_note="ODbL 1.0; targeted queries only, public Overpass is not a bulk feed",
    ),
    "overture_places": SourceDescriptor(
        source_id="overture_places",
        display_name="Overture Maps Places",
        enabled=False,
        operations=("bbox_category_search",),
        fields=COMMON_FIELDS,
        attribution="Overture Maps Foundation",
        license_note="Release-specific licenses; preserve per-release attribution",
        unavailable_reason="stub: pinned-release GeoParquet reader not implemented in v1",
    ),
    "google_maps": SourceDescriptor(
        source_id="google_maps",
        display_name="Google Maps (non-Places-API adapter contract)",
        enabled=False,
        operations=("bbox_category_search",),
        fields=COMMON_FIELDS,
        attribution="Google",
        license_note="No assumed rights to persist/export; see S01 register",
        unavailable_reason=("disabled: live operation blocked pending verifiable "
                            "permission evidence (S01; owner attestation unverified)"),
    ),
}


class PolicyGate:
    """Fail-closed admission/commit/export checks."""

    def __init__(self, sources: dict[str, SourceDescriptor] | None = None):
        self.sources = sources or SOURCES

    def descriptor(self, source_id: str) -> SourceDescriptor:
        try:
            return self.sources[source_id]
        except KeyError:
            raise PolicyDenied(f"unknown source: {source_id}") from None

    def check_admission(self, source_id: str, operation: str) -> SourceDescriptor:
        d = self.descriptor(source_id)
        if not d.enabled:
            raise PolicyDenied(f"source {source_id} unavailable: {d.unavailable_reason}")
        if operation not in d.operations:
            raise PolicyDenied(f"operation {operation} not permitted for {source_id}")
        return d

    def check_commit(self, source_id: str) -> None:
        d = self.descriptor(source_id)
        if not d.enabled:
            raise PolicyDenied(f"commit denied for disabled source {source_id}")

    def check_export(self, source_id: str) -> SourceDescriptor:
        d = self.descriptor(source_id)
        if not d.enabled:
            raise PolicyDenied(f"export denied for disabled source {source_id}")
        return d
