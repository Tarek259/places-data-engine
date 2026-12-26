"""Bundled provider registry (stable IDs, Architecture v1.8 §4)."""
from __future__ import annotations

from ..policy import PolicyGate
from .base import AdapterError, BaseAdapter, ChunkResult
from .google_maps import GoogleMapsAdapter, PermissionScope
from .osm import OsmOverpassAdapter
from .overture import OverturePlacesAdapter

__all__ = ["AdapterError", "BaseAdapter", "ChunkResult", "GoogleMapsAdapter",
           "OsmOverpassAdapter", "OverturePlacesAdapter", "PermissionScope",
           "build_registry"]


def build_registry(gate: PolicyGate | None = None, osm_transport=None) -> dict[str, BaseAdapter]:
    gate = gate or PolicyGate()
    return {
        "osm_overpass": OsmOverpassAdapter(gate=gate, transport=osm_transport),
        "overture_places": OverturePlacesAdapter(gate=gate),
        "google_maps": GoogleMapsAdapter(gate=gate),
    }
