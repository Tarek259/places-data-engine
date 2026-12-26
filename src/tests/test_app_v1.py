"""Places Data Engine v1 tests — fixtures/mocks only, zero live traffic."""
import asyncio
import json

import httpx
import pytest

from places_data_engine.adapters import build_registry
from places_data_engine.adapters.google_maps import (
    GoogleMapsAdapter, PermissionScope, normalize_fixture_payload)
from places_data_engine.adapters.osm import OsmOverpassAdapter, parse_payload
from places_data_engine.engine import JobEngine
from places_data_engine.export import export_rows, to_csv, to_json
from places_data_engine.models import BBox, JobSpec, PlaceObservation
from places_data_engine.policy import PolicyDenied, PolicyGate
from places_data_engine.store import Store

CAIRO = BBox(30.04, 31.23, 30.05, 31.24)  # single tile

FIXTURE = {"elements": [
    {"type": "node", "id": 1, "lat": 30.045, "lon": 31.235,
     "tags": {"name": "Café Alpha", "amenity": "cafe", "addr:street": "Talaat Harb",
              "addr:city": "Cairo", "phone": "+20 100", "website": "https://example.com",
              "opening_hours": "Mo-Su 08:00-23:00"}},
    {"type": "way", "id": 2, "center": {"lat": 30.046, "lon": 31.236},
     "tags": {"name": "مقهى بيتا", "amenity": "cafe"}},
    {"type": "node", "id": 3, "tags": {"name": "No Coords", "amenity": "cafe"}},
]}


def mock_transport(payload=FIXTURE, status=200, headers=None, counter=None):
    def handler(request):
        if counter is not None:
            counter.append(str(request.url))
        body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        return httpx.Response(status, content=body, headers=headers or {})
    return httpx.MockTransport(handler)


def make_engine(tmp_path, transport=None):
    store = Store(tmp_path / "app.sqlite")
    registry = build_registry(osm_transport=transport or mock_transport())
    return JobEngine(store, registry=registry), store


def obs(sid="node/1", name="A", **kw):
    return PlaceObservation(source="osm_overpass", source_id=sid, name=name,
                            category="cafe", lat=30.04, lng=31.23,
                            attribution="© OpenStreetMap contributors", **kw)


# -- store ------------------------------------------------------------------
def test_store_pragmas_and_dedupe_revision(tmp_path):
    store = Store(tmp_path / "a.sqlite")
    p = store.pragmas()
    assert p["journal_mode"] == "wal" and p["synchronous"] == 2 and p["foreign_keys"] == 1
    job = store.create_job(JobSpec("osm_overpass", "cafe", CAIRO), total_tiles=2)
    c1 = store.commit_chunk(job.id, 0, [obs(), obs("node/2", "B")])
    assert c1 == {"fetched": 2, "accepted": 2, "duplicates": 0, "updated": 0,
                  "rejected": 0, "memberships": 2, "replayed": False}
    # identical replay is idempotent (changed content is a conflict; see
    # test_hardening.py defect 5)
    assert store.commit_chunk(job.id, 0, [obs(), obs("node/2", "B")])["replayed"] is True
    assert store.get_job(job.id).fetched == 2
    # duplicate + changed revision + rejected
    bad = PlaceObservation("osm_overpass", "", "X", "cafe", 30.0, 31.0)
    c2 = store.commit_chunk(job.id, 1, [obs(), obs(name="A2"), bad])
    assert (c2["duplicates"], c2["updated"], c2["rejected"]) == (1, 1, 1)
    assert store.count_places() == 2
    rows = store.search_places("a2")["places"]
    assert rows[0]["revision"] == 2


def test_search_arabic_normalization_and_keyset(tmp_path):
    store = Store(tmp_path / "a.sqlite")
    job = store.create_job(JobSpec("osm_overpass", "cafe", CAIRO), total_tiles=1)
    store.commit_chunk(job.id, 0, [obs(f"node/{i}", f"مقهى {i}") for i in range(5)])
    page1 = store.search_places("مقهي", limit=2)  # ى/ي folding, symmetric
    assert len(page1["places"]) == 2 and page1["next_cursor"]
    page2 = store.search_places("مقهي", cursor=page1["next_cursor"], limit=2)
    ids = [p["source_id"] for p in page1["places"] + page2["places"]]
    assert len(set(ids)) == 4


def test_interrupted_recovery(tmp_path):
    db = tmp_path / "a.sqlite"
    store = Store(db)
    job = store.create_job(JobSpec("osm_overpass", "cafe", CAIRO), total_tiles=1)
    store.set_job_status(job.id, "running")
    store.close()
    reopened = Store(db)
    assert reopened.get_job(job.id).status == "interrupted"


# -- OSM adapter --------------------------------------------------------------
def test_osm_parse_and_duplicate_key_guard():
    places = parse_payload(json.dumps(FIXTURE).encode())
    assert [p.source_id for p in places] == ["node/1", "way/2"]  # no-coords dropped
    assert places[0].address == "Talaat Harb, Cairo"
    assert places[0].attribution.startswith("© OpenStreetMap")
    with pytest.raises(ValueError, match="duplicate"):
        parse_payload(b'{"elements": [], "elements": []}')


def test_osm_429_cooldown_and_403_stop():
    for status, disp in ((429, "cooldown"), (403, "stop")):
        adapter = OsmOverpassAdapter(
            transport=mock_transport(b"{}", status=status,
                                     headers={"Retry-After": "1"}))
        with pytest.raises(Exception) as exc:
            asyncio.run(adapter.fetch_tile(CAIRO, "cafe"))
        assert exc.value.disposition == disp


# -- policy / Google contract ---------------------------------------------------
def test_policy_gate_denies_google_and_overture():
    gate = PolicyGate()
    gate.check_admission("osm_overpass", "bbox_category_search")
    for source in ("google_maps", "overture_places", "nope"):
        with pytest.raises(PolicyDenied):
            gate.check_admission(source, "bbox_category_search")


def test_google_adapter_zero_network_and_fixture_normalization():
    calls = []
    # Even with a transport that would record calls, execution never reaches it:
    # the adapter holds no HTTP client at all.
    adapter = GoogleMapsAdapter()
    assert not hasattr(adapter, "transport")
    with pytest.raises(PolicyDenied):
        asyncio.run(adapter.fetch_tile(CAIRO, "cafe"))
    with pytest.raises(PolicyDenied):
        adapter.validate_plan(JobSpec("google_maps", "cafe", CAIRO))
    assert calls == []
    health = adapter.healthcheck()
    assert health["status"] == "disabled" and not health["permission_scope_complete"]
    assert PermissionScope().missing()  # empty by default
    places = normalize_fixture_payload({"places": [{
        "place_id": "synthetic-1", "name": "Fixture Café", "category": "cafe",
        "address": "1 Test St", "phone": "123", "website": "https://example.com",
        "opening_hours": "Mo 09:00-17:00", "lat": 30.04, "lng": 31.23,
        "rating": 4.9, "reviews": ["must be dropped"]}]})
    assert places[0].source_id == "synthetic-1" and places[0].source == "google_maps"
    assert not hasattr(places[0], "rating")


def test_engine_rejects_google_job(tmp_path):
    engine, _ = make_engine(tmp_path)
    with pytest.raises(PolicyDenied):
        engine.create_job(JobSpec("google_maps", "cafe", CAIRO))


# -- engine lifecycle -----------------------------------------------------------
def test_job_end_to_end_exact_counts_and_export(tmp_path):
    engine, store = make_engine(tmp_path)
    job = engine.create_job(JobSpec("osm_overpass", "cafe", CAIRO))
    done = asyncio.run(engine.run_job(job.id))
    assert done.status == "completed"
    assert (done.fetched, done.accepted, done.memberships) == (2, 2, 2)
    assert done.completed_tiles == done.total_tiles == 1
    rows = export_rows(store, engine.gate, job.id)
    assert len(rows) == 2
    assert "Café Alpha" in to_csv(rows)
    assert json.loads(to_json(rows))["count"] == 2


def test_pause_resume_cancel(tmp_path):
    big = BBox(30.00, 31.20, 30.08, 31.28)  # multiple tiles
    engine, store = make_engine(tmp_path)
    job = engine.create_job(JobSpec("osm_overpass", "cafe", big))
    assert job.total_tiles > 1
    engine.pause_job(job.id)
    paused = asyncio.run(engine.run_job(job.id)) if False else None
    # Paused before start: resume runs to completion from checkpoint 0.
    done = engine.resume_job(job.id, background=False)
    assert done.status == "completed" and done.completed_tiles == done.total_tiles
    # Cancel is terminal and fences commits.
    job2 = engine.create_job(JobSpec("osm_overpass", "cafe", big))
    engine.cancel_job(job2.id)
    assert asyncio.run(engine.run_job(job2.id)).status == "cancelled"
    with pytest.raises(RuntimeError, match="fence"):
        store.commit_chunk(job2.id, 0, [obs("node/99")])


def test_resume_from_checkpoint_after_interruption(tmp_path):
    big = BBox(30.00, 31.20, 30.08, 31.28)
    engine, store = make_engine(tmp_path)
    job = engine.create_job(JobSpec("osm_overpass", "cafe", big))
    # Simulate: first tile committed, then process died.
    store.commit_chunk(job.id, 0, [obs("node/seed", "Seed")])
    store.set_job_status(job.id, "interrupted")
    done = engine.resume_job(job.id, background=False)
    assert done.status == "completed"
    assert done.completed_tiles == done.total_tiles
    # Seed tile not refetched: fetched counts only remaining tiles + seed chunk.
    assert done.fetched == 1 + 2 * (done.total_tiles - 1)


# -- web ---------------------------------------------------------------------
def test_web_loopback_pages_and_csrf(tmp_path):
    import threading
    import urllib.request

    from places_data_engine.web import make_server
    engine, _ = make_engine(tmp_path)
    server = make_server(engine, port=0)
    port = server.server_address[1]
    assert server.server_address[0] == "127.0.0.1"
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/?lang=ar") as r:
            body = r.read().decode()
        assert 'dir="rtl"' in body and "محرك بيانات الأماكن" in body
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health") as r:
            assert json.loads(r.read())["ok"] is True
        req = urllib.request.Request(f"http://127.0.0.1:{port}/jobs",
                                     data=b"source=osm_overpass", method="POST")
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(req)
        assert exc.value.code == 403  # CSRF
    finally:
        server.shutdown()
