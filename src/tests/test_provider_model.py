"""Phase 3 provider-model tests: allow-list, coordinates, aliases. Fixtures only."""
import hashlib
import json

import pytest

from places_data_engine.models import BBox, JobSpec, PlaceObservation
from places_data_engine.provider_model import (Alias, CoordinateConflict,
                                               MappedPlace, ProviderModelError,
                                               map_entry)
from places_data_engine.store import Store

CAIRO = BBox(30.04, 31.23, 30.05, 31.24)
GOLDEN = "edc009e87b077ab7e07d9174b4e9988132a43a1c42b2c230b08398308ef303ed"

ENTRY = {
    "source_id": "ChIJfixture001",
    "name": "مقهى النيل",
    "category": "Cafe",
    "address": "12 Nile St, Cairo, Egypt",
    "phone": "+201000000001",
    "website": "https://cafe-nile.example.invalid",
    "opening_hours": {"Monday": ["8:00-23:00"], "Tuesday": ["8:00-23:00"]},
    "lat": 30.0451,
    "longitude": 31.2357,
    "longtitude": 31.2357,
    "attribution": "Google Maps",
    "place_id": "ChIJfixture001",
    "data_id": "0x1:0x2",
    "cid": "2",
    "link": "https://www.google.com/maps/search/?api=1&query=x",
    "review_rating": 4.7,
    "review_count": 128,
    "images": [{"title": "x", "image": "y"}],
    "owner": {"id": "1", "name": "o"},
    "plus_code": "8G2H26WP+27",
    "timezone": "Africa/Cairo",
}


def test_golden_mapping_keeps_allowed_fields_and_drops_the_rest():
    m = map_entry(ENTRY, "google_maps")
    assert m.source_id == "ChIJfixture001"
    assert m.fields["name"] == "مقهى النيل"
    assert m.fields["lat"] == 30.0451 and m.fields["lng"] == 31.2357
    assert m.fields["opening_hours"]["Monday"] == ["8:00-23:00"]
    assert set(m.dropped) >= {"review_rating", "review_count", "images",
                              "owner", "plus_code", "timezone"}
    assert not ({"review_rating", "review_count", "images"} & set(m.fields))
    assert {(a.kind, a.value) for a in m.aliases} == {
        ("place_id", "ChIJfixture001"), ("data_id", "0x1:0x2"),
        ("cid", "2"), ("url", "https://www.google.com/maps/search/?api=1&query=x")}


def test_missing_and_empty_are_different():
    payload = dict(ENTRY, phone="")
    payload.pop("website")
    m = map_entry(payload, "google_maps")
    assert m.fields["phone"] == ""
    assert "phone" not in m.missing
    assert "website" in m.missing


def test_coordinate_conflict_is_rejected():
    with pytest.raises(CoordinateConflict):
        map_entry(dict(ENTRY, longtitude=31.30), "google_maps")


def test_legacy_longtitude_is_accepted_as_fallback():
    payload = dict(ENTRY)
    payload.pop("longitude")
    m = map_entry(payload, "google_maps")
    assert m.fields["lng"] == 31.2357


def test_coordinates_out_of_range_rejected():
    with pytest.raises(ProviderModelError):
        map_entry(dict(ENTRY, lat=130.0), "google_maps")


def test_unknown_source_rejected():
    with pytest.raises(ProviderModelError):
        map_entry(ENTRY, "some_other_source")


def test_hours_must_be_structured():
    with pytest.raises(ProviderModelError):
        map_entry(dict(ENTRY, opening_hours="Mo-Su 08:00-23:00"), "google_maps")


def test_alias_conflict_is_quarantined_not_merged(tmp_path):
    store = Store(tmp_path / "a.sqlite")
    first = map_entry(ENTRY, "google_maps")
    out1 = store.record_aliases("google_maps", first.source_id, first.aliases)
    assert out1["recorded"] == 4 and out1["quarantined"] == []
    # A second place claiming the same place_id is quarantined, never merged.
    other = map_entry(dict(ENTRY, source_id="ChIJfixture999"), "google_maps")
    out2 = store.record_aliases("google_maps", other.source_id, other.aliases)
    assert out2["recorded"] == 0
    assert {q["kind"] for q in out2["quarantined"]} == {"place_id", "data_id",
                                                        "cid", "url"}
    kept = {(a["kind"], a["value"]) for a in store.aliases_for("google_maps", first.source_id)}
    assert ("place_id", "ChIJfixture001") in kept
    assert store.aliases_for("google_maps", other.source_id) == []


def test_aliases_are_source_scoped(tmp_path):
    store = Store(tmp_path / "a.sqlite")
    m = map_entry(ENTRY, "google_maps")
    store.record_aliases("google_maps", m.source_id, m.aliases)
    # The same value under a different source is a different alias space.
    out = store.record_aliases("osm_overpass", "node/1", [Alias("place_id", "ChIJfixture001")])
    assert out == {"recorded": 1, "quarantined": []}


def test_no_fuzzy_name_merge(tmp_path):
    store = Store(tmp_path / "a.sqlite")
    job = store.create_job(JobSpec("osm_overpass", "cafe", CAIRO), total_tiles=1)
    same_name = [
        PlaceObservation(source="osm_overpass", source_id="node/1", name="Cafe",
                         category="cafe", lat=30.04, lng=31.23),
        PlaceObservation(source="osm_overpass", source_id="node/2", name="Cafe",
                         category="cafe", lat=30.041, lng=31.231),
    ]
    counts = store.commit_chunk(job.id, 0, same_name)
    assert counts["accepted"] == 2 and counts["memberships"] == 2


def test_mapping_is_deterministic_for_the_golden_hash():
    m = map_entry(ENTRY, "google_maps")
    payload = json.dumps({"fields": m.fields,
                          "aliases": sorted(a.as_row() for a in m.aliases),
                          "dropped": m.dropped, "missing": m.missing},
                         ensure_ascii=False, sort_keys=True)
    assert hashlib.sha256(payload.encode()).hexdigest() == GOLDEN
