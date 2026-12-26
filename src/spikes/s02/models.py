"""Equivalent-strictness decoders: msgspec / Pydantic / stdlib reference."""
import json
from typing import Annotated, List, Optional

import msgspec
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter


class PlaceMsg(msgspec.Struct, forbid_unknown_fields=True):
    id: str
    name: str
    lat: Annotated[float, msgspec.Meta(ge=-90, le=90)]
    lon: Annotated[float, msgspec.Meta(ge=-180, le=180)]
    rating: Optional[float]
    categories: List[str]
    description: str = ""


class PlacePyd(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: str
    name: str
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    rating: Optional[float]
    categories: List[str]
    description: str = ""


MSG_DECODER = msgspec.json.Decoder(List[PlaceMsg])
PYD_ADAPTER = TypeAdapter(List[PlacePyd])


def _reject_dupes(pairs):
    obj = {}
    for k, v in pairs:
        if k in obj:
            raise ValueError(f"duplicate key: {k}")
        obj[k] = v
    return obj


def _reject_constant(x):
    raise ValueError(f"non-finite constant: {x}")


def decode_stdlib(raw: bytes):
    """Reference route: json + explicit domain validation, duplicate-key and
    NaN/Infinity rejection enforced."""
    data = json.loads(raw, object_pairs_hook=_reject_dupes,
                      parse_constant=_reject_constant)
    if not isinstance(data, list):
        raise ValueError("top level must be a list")
    out = []
    for r in data:
        if not isinstance(r, dict):
            raise ValueError("record must be an object")
        allowed = {"id", "name", "lat", "lon", "rating", "categories", "description"}
        if set(r) - allowed:
            raise ValueError(f"extra fields: {set(r) - allowed}")
        for f in ("id", "name", "lat", "lon", "rating", "categories"):
            if f not in r:
                raise ValueError(f"missing field: {f}")
        if not isinstance(r["id"], str) or not isinstance(r["name"], str):
            raise ValueError("id/name must be str")
        for f, lo, hi in (("lat", -90, 90), ("lon", -180, 180)):
            v = r[f]
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                raise ValueError(f"{f} must be a number")
            if not (lo <= v <= hi):
                raise ValueError(f"{f} out of range")
        if r["rating"] is not None and (
                isinstance(r["rating"], bool)
                or not isinstance(r["rating"], (int, float))):
            raise ValueError("rating must be number or null")
        if not isinstance(r["categories"], list) or not all(
                isinstance(c, str) for c in r["categories"]):
            raise ValueError("categories must be list[str]")
        out.append({
            "id": r["id"], "name": r["name"], "lat": float(r["lat"]),
            "lon": float(r["lon"]),
            "rating": None if r["rating"] is None else float(r["rating"]),
            "categories": list(r["categories"]),
            "description": r.get("description", ""),
        })
    return out


def duplicate_key_scan(raw: bytes) -> None:
    """Bounded validated-route guard: neither msgspec nor Pydantic rejects
    duplicate keys (S02 evidence), so authoritative normalization requires
    this pre-scan (stdlib parser, duplicate + non-finite rejection) before
    the typed decoder. Cost is a second parse; measured in the runner."""
    json.loads(raw, object_pairs_hook=_reject_dupes,
               parse_constant=_reject_constant)


def normalize(records) -> list:
    """Strip description; golden-comparable shape from any decoder."""
    out = []
    for r in records:
        if isinstance(r, dict):
            d = r
        elif isinstance(r, msgspec.Struct):
            d = msgspec.to_builtins(r)
        else:
            d = r.model_dump()
        out.append({k: d[k] for k in
                    ("id", "name", "lat", "lon", "rating", "categories")})
    return out
