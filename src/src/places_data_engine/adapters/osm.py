"""OpenStreetMap Overpass adapter — targeted queries only (not bulk).

HTTPX streaming exception per RUNTIME_CONTRACTS / S02: retries=0,
follow_redirects=False, verify=True, bounded connections, explicit timeouts,
incremental raw-byte cap, honest User-Agent, one attempt per tile.
429 -> cooldown disposition, 403 -> stop disposition (governor enforces).
"""
from __future__ import annotations

import re

import httpx

from ..models import BBox, PlaceObservation
from ..policy import SOURCES
from .base import AdapterError, BaseAdapter, ChunkResult, payload_hash, strict_json_loads

OVERPASS_URL = "https://overpass-api.de/api/interpreter"
USER_AGENT = "PlacesDataEngine/1.0 (local-first POI engine; targeted OSM queries)"
MAX_RESPONSE_BYTES = 8 * 1024 * 1024

# Friendly category -> OSM tag filter. "key=value" passes through verbatim.
CATEGORY_TAGS = {
    "cafe": "amenity=cafe", "restaurant": "amenity=restaurant",
    "pharmacy": "amenity=pharmacy", "hospital": "amenity=hospital",
    "school": "amenity=school", "bank": "amenity=bank",
    "fuel": "amenity=fuel", "parking": "amenity=parking",
    "hotel": "tourism=hotel", "supermarket": "shop=supermarket",
    "bakery": "shop=bakery", "mosque": "amenity=place_of_worship",
    "gym": "leisure=fitness_centre", "park": "leisure=park",
}
_TAG_RE = re.compile(r"^[a-z_]+=[A-Za-z0-9_:-]+$")


def category_filter(category: str) -> str:
    cat = category.strip().lower()
    if cat in CATEGORY_TAGS:
        return CATEGORY_TAGS[cat]
    if _TAG_RE.match(cat):
        return cat
    raise ValueError(f"unknown category {category!r}; use a known name or key=value")


def build_query(tile: BBox, category: str, timeout_s: int = 25) -> str:
    key, value = category_filter(category).split("=", 1)
    bbox = f"{tile.south},{tile.west},{tile.north},{tile.east}"
    return (f'[out:json][timeout:{timeout_s}];'
            f'nwr["{key}"="{value}"]({bbox});out center tags;')


def normalize_element(el: dict) -> PlaceObservation | None:
    tags = el.get("tags") or {}
    center = el.get("center") or {}
    lat = el.get("lat", center.get("lat"))
    lng = el.get("lon", center.get("lon"))
    if lat is None or lng is None:
        return None
    addr_parts = [tags.get(k, "") for k in
                  ("addr:housenumber", "addr:street", "addr:suburb",
                   "addr:city", "addr:postcode")]
    category = (tags.get("amenity") or tags.get("shop") or tags.get("tourism")
                or tags.get("leisure") or tags.get("office") or "")
    return PlaceObservation(
        source="osm_overpass",
        source_id=f"{el.get('type', 'node')}/{el.get('id')}",
        name=tags.get("name") or tags.get("name:ar") or tags.get("name:en") or "",
        category=category, lat=float(lat), lng=float(lng),
        address=", ".join(p for p in addr_parts if p),
        phone=tags.get("phone") or tags.get("contact:phone") or "",
        website=tags.get("website") or tags.get("contact:website") or "",
        opening_hours=tags.get("opening_hours") or "",
        attribution="© OpenStreetMap contributors (ODbL)",
    )


def parse_payload(raw: bytes) -> list[PlaceObservation]:
    data = strict_json_loads(raw)
    out = []
    for el in data.get("elements", []):
        obs = normalize_element(el)
        if obs is not None:
            out.append(obs)
    return out


class OsmOverpassAdapter(BaseAdapter):
    descriptor = SOURCES["osm_overpass"]
    host = "overpass-api.de"

    def __init__(self, gate=None, transport: httpx.AsyncBaseTransport | None = None,
                 url: str = OVERPASS_URL, max_bytes: int = MAX_RESPONSE_BYTES):
        super().__init__(gate)
        self.transport = transport
        self.url = url
        self.max_bytes = max_bytes

    async def fetch_tile(self, tile: BBox, category: str) -> ChunkResult:
        self.gate.check_admission("osm_overpass", "bbox_category_search")
        query = build_query(tile, category)
        timeout = httpx.Timeout(connect=10.0, read=35.0, write=10.0, pool=5.0)
        limits = httpx.Limits(max_connections=4, max_keepalive_connections=4)
        # trust_env=False: some NO_PROXY values break httpx URL parsing (S02).
        # An explicit env proxy, if configured, is still honoured; the
        # governor owns request accounting either way.
        import os
        proxy = None if self.transport else (
            os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY"))
        # Honour an explicitly configured CA bundle (corporate/sandbox egress);
        # verification itself is never disabled.
        verify = os.environ.get("SSL_CERT_FILE") or True
        async with httpx.AsyncClient(timeout=timeout, limits=limits,
                                     follow_redirects=False, verify=verify,
                                     trust_env=False, proxy=proxy,
                                     transport=self.transport,
                                     headers={"User-Agent": USER_AGENT}) as client:
            try:
                async with client.stream("POST", self.url,
                                         data={"data": query}) as resp:
                    if resp.status_code == 429:
                        retry = resp.headers.get("Retry-After")
                        raise AdapterError("Overpass rate limited (429)",
                                           disposition="cooldown", status=429,
                                           retry_after_s=float(retry) if retry and retry.isdigit() else 30.0)
                    if resp.status_code == 403:
                        raise AdapterError("Overpass denied access (403)",
                                           disposition="stop", status=403)
                    if resp.status_code != 200:
                        raise AdapterError(f"Overpass HTTP {resp.status_code}",
                                           status=resp.status_code)
                    body = bytearray()
                    async for chunk in resp.aiter_bytes(65536):
                        body += chunk
                        if len(body) > self.max_bytes:
                            raise AdapterError(
                                f"response exceeds byte cap {self.max_bytes}",
                                disposition="fail")
            except httpx.HTTPError as exc:
                raise AdapterError(f"transport error: {exc}", disposition="fail") from exc
        raw = bytes(body)
        return ChunkResult(observations=parse_payload(raw),
                           payload_hash=payload_hash(raw), raw_bytes=len(raw))
