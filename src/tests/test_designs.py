"""Smoke tests for the three dashboard directions (design exploration)."""
import threading
import urllib.request

import pytest

from places_data_engine.engine import JobEngine
from places_data_engine.models import BBox, JobSpec, PlaceObservation
from places_data_engine.store import Store

CAIRO = BBox(30.04, 31.23, 30.05, 31.24)
DESIGNS = ("a", "b", "c")


def obs(sid="node/1", name="A"):
    return PlaceObservation(source="osm_overpass", source_id=sid, name=name,
                            category="cafe", lat=30.04, lng=31.23,
                            attribution="© OpenStreetMap contributors")


def plan(n, seed="seed-1"):
    return [{"seed_id": seed, "ordinal": i, "task": {"tile": i}} for i in range(n)]


def _serve(tmp_path):
    engine = JobEngine(Store(tmp_path / "d.sqlite"))
    from places_data_engine.web import make_server
    server = make_server(engine, port=0)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return engine, server, port


def _get(port, path):
    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}") as r:
        return r.read().decode()


def _partial_job(store):
    job = store.create_job_with_plan(JobSpec("osm_overpass", "cafe", CAIRO), plan(3))
    store.commit_chunk_v3(job.id, "seed-1", "c0", 0, [obs()],
                          store.get_job(job.id).generation, terminal=True)
    store.set_job_status(job.id, "failed", error="status code 500")
    return job


@pytest.mark.parametrize("design", DESIGNS)
@pytest.mark.parametrize("lang,direction", [("ar", "rtl"), ("en", "ltr")])
def test_design_pages_render_in_both_directions(tmp_path, design, lang, direction):
    engine, server, port = _serve(tmp_path)
    try:
        _partial_job(engine.store)
        page = _get(port, f"/?design={design}&lang={lang}")
        assert f'dir="{direction}"' in page
        assert f'data-design="{design}"' in page
        assert "<link" not in page and "http://" not in page and "https://" not in page
        assert page.count("<html") == 1
    finally:
        server.shutdown()


@pytest.mark.parametrize("design", DESIGNS)
def test_partial_state_is_shown_in_each_design(tmp_path, design):
    engine, server, port = _serve(tmp_path)
    try:
        _partial_job(engine.store)
        ar = _get(port, f"/?design={design}&lang=ar")
        en = _get(port, f"/?design={design}&lang=en")
        assert "جزئي" in ar
        assert "Partial" in en
        # the ordinal strip shows one committed cell and two open cells
        assert "strip-c committed" in ar or "map-c committed" in ar
    finally:
        server.shutdown()


def test_design_pages_keep_the_existing_routes(tmp_path):
    engine, server, port = _serve(tmp_path)
    try:
        _partial_job(engine.store)
        plain = _get(port, "/?lang=ar")
        assert 'dir="rtl"' in plain and "data-design" not in plain
        assert 'data-status="partial"' in _get(port, "/jobs?lang=ar")
        assert "not found" not in _get(port, "/?design=zzz&lang=ar").lower()
    finally:
        server.shutdown()


def test_ordinal_states_are_derived_from_receipts(tmp_path):
    store = Store(tmp_path / "o.sqlite")
    job = store.create_job_with_plan(JobSpec("osm_overpass", "cafe", CAIRO), plan(3))
    g = store.get_job(job.id).generation
    store.commit_chunk_v3(job.id, "seed-1", "c0", 0, [obs()], g, terminal=True)
    store.start_attempt(job.id, "seed-1", 1, 1)
    store.finish_attempt(job.id, "seed-1", 1, 1, "failed", "status code 500")
    assert store.ordinal_states(job.id) == ["committed", "failed", "open"]
