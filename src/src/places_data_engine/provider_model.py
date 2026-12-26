"""Provider data model: allow-list mapping and typed, source-scoped aliases.

Rules (GOSOM_INTEGRATION_PLAN.md Phase 3):
- Only allow-listed fields are persisted. Anything else is dropped and counted,
  never stored: ratings, review counts, images, owner, menu, plus codes.
- "missing" and "empty" are different: a field absent from the payload is
  reported as missing, a field present with an empty value is retained as empty.
- Coordinates: the upstream Entry carries both `longitude` and the historical
  misspelling `longtitude`. If both are present and disagree, that is a
  conflict and the record is rejected rather than silently picking one.
- Aliases are typed (place_id, data_id, cid, url) and scoped to one source. The
  same alias value pointing at two different source ids is a conflict and is
  quarantined, never merged. There is no fuzzy name matching anywhere: identity
  is the exact (source, source_id) pair or an exact source-scoped alias.
- Opening hours are kept as the structured object the provider returns, never
  re-parsed from a string.
"""
from __future__ import annotations

from dataclasses import dataclass, field

MODEL_VERSION = "provider-model/1"

_COMMON = ("source_id", "name", "category", "address", "phone", "website",
           "opening_hours", "lat", "lng", "attribution")

ALLOWED_FIELDS: dict[str, tuple[str, ...]] = {
    "google_maps": _COMMON,
    "osm_overpass": _COMMON,
    "overture_places": _COMMON,
}

# Present in provider payloads but deliberately not retained.
DROPPED_FIELDS: dict[str, tuple[str, ...]] = {
    "google_maps": ("rating", "review_count", "review_rating", "reviews",
                    "reviews_link", "images", "owner", "menu", "plus_code",
                    "status", "timezone", "description", "about",
                    "credit_cards_accepted", "reservations", "order_online",
                    "complete_address", "data_id", "place_id", "link", "cid"),
}
ALIAS_KINDS = ("place_id", "data_id", "cid", "url")
COORD_EPSILON = 1e-9


class ProviderModelError(RuntimeError):
    """Base class for provider-model rejections."""


class CoordinateConflict(ProviderModelError):
    """longitude and the legacy longtitude disagree."""


class AliasConflict(ProviderModelError):
    """One alias value points at two different source ids."""


@dataclass(frozen=True)
class Alias:
    kind: str
    value: str

    def __post_init__(self) -> None:
        if self.kind not in ALIAS_KINDS:
            raise ProviderModelError(f"unknown alias kind {self.kind!r}")
        if not isinstance(self.value, str) or not self.value.strip():
            raise ProviderModelError("alias value must be a non-empty string")

    def as_row(self) -> tuple[str, str]:
        return (self.kind, self.value)


@dataclass
class MappedPlace:
    source: str
    source_id: str
    fields: dict = field(default_factory=dict)
    aliases: list[Alias] = field(default_factory=list)
    dropped: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    model_version: str = MODEL_VERSION


def canonical_coordinates(payload: dict) -> tuple[float, float]:
    """Return (lat, lng), rejecting a real longitude/longtitude conflict."""
    lat = payload.get("lat")
    lng = payload.get("lng")
    if lng is None:
        lng = payload.get("longitude")   # upstream Entry spelling
    legacy = payload.get("longtitude")
    if lat is None:
        raise ProviderModelError("payload has no latitude")
    if lng is None and legacy is None:
        raise ProviderModelError("payload has no longitude")
    if lng is not None and legacy is not None:
        try:
            if abs(float(lng) - float(legacy)) > COORD_EPSILON:
                raise CoordinateConflict(
                    f"longitude {lng!r} and longtitude {legacy!r} disagree")
        except (TypeError, ValueError) as exc:
            raise ProviderModelError(f"non-numeric longitude: {exc}") from exc
    lon = lng if lng is not None else legacy
    try:
        latf, lonf = float(lat), float(lon)
    except (TypeError, ValueError) as exc:
        raise ProviderModelError(f"non-numeric coordinates: {exc}") from exc
    if not (-90.0 <= latf <= 90.0) or not (-180.0 <= lonf <= 180.0):
        raise ProviderModelError(f"coordinates out of range: {latf},{lonf}")
    return latf, lonf


def map_entry(payload: dict, source: str) -> MappedPlace:
    """Map a provider payload into the allow-listed model.

    Raises ProviderModelError for an unknown source, CoordinateConflict for a
    coordinate disagreement and ProviderModelError for unstructured hours.
    Never raises on extra or missing fields: those are reported instead.
    """
    if source not in ALLOWED_FIELDS:
        raise ProviderModelError(f"no provider model for source {source!r}")
    allowed = ALLOWED_FIELDS[source]
    source_id = payload.get("source_id")
    if not isinstance(source_id, str) or not source_id.strip():
        raise ProviderModelError("payload has no source_id")

    lat, lng = canonical_coordinates(payload)
    fields: dict = {}
    missing: list[str] = []
    for name in allowed:
        if name in ("lat", "lng"):
            continue
        if name not in payload or payload[name] is None:
            missing.append(name)
            continue
        value = payload[name]
        if name == "opening_hours":
            if not isinstance(value, (dict, list)):
                raise ProviderModelError(
                    "opening_hours must be structured, not a string")
        fields[name] = value
    fields["lat"] = lat
    fields["lng"] = lng

    aliases: list[Alias] = []
    for kind, key in (("place_id", "place_id"), ("data_id", "data_id"),
                      ("cid", "cid"), ("url", "link")):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            aliases.append(Alias(kind, value.strip()))

    known = set(allowed) | {"lat", "lng", "longitude", "longtitude", "place_id",
                            "data_id", "cid", "link"}
    dropped = sorted(k for k in payload if k not in known)
    return MappedPlace(source=source, source_id=source_id.strip(), fields=fields,
                       aliases=aliases, dropped=dropped, missing=missing)


def alias_conflicts(existing: dict[tuple[str, str], str],
                    aliases: list[Alias], source_id: str) -> list[Alias]:
    """Aliases whose (kind, value) is already owned by another source id."""
    return [a for a in aliases
            if existing.get(a.as_row()) not in (None, source_id)]
