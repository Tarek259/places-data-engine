"""The export endpoint: the new `ids` parameter, and the old ones unchanged.

`/export` used to take `format` and an optional `job`. It now also takes a
comma-separated `ids` list, which is how the Results table exports a selection.
Nothing that already called it changes: no `ids` still means everything.
"""
import csv
import io
import threading
import urllib.request

import pytest

from places_data_engine.engine import JobEngine
from places_data_engine.models import BBox, JobSpec, PlaceObservation
from places_data_engine.store import Store
from places_data_engine.web import make_server

BBOX = BBox(30.04, 31.23, 30.05, 31.24)


def _workspace(tmp_path):
    store = Store(str(tmp_path / "app.sqlite"))
    engine = JobEngine(store)
    job = store.create_job_with_plan(
        JobSpec("osm_overpass", "cafe", BBOX),
        [{"seed_id": "seed-1", "ordinal": 0, "task": {}}],
    )
    generation = store.get_job(job.id).generation
    places = [
        PlaceObservation(source="osm_overpass", source_id="node/1", name="Alpha",
                         category="cafe", lat=30.045, lng=31.235,
                         address="Street", phone="+201000000001",
                         attribution="(c) OpenStreetMap contributors"),
        PlaceObservation(source="osm_overpass", source_id="node/2", name="Beta",
                         category="cafe", lat=30.046, lng=31.236,
                         address="Street", phone="+201000000002",
                         attribution="(c) OpenStreetMap contributors"),
    ]
    store.commit_chunk_v3(job.id, "seed-1", "c0", 0, places, generation, terminal=True)
    store.seal_seed(job.id, "seed-1", generation)
    store.set_job_status(job.id, "completed")
    return engine


@pytest.fixture()
def server(tmp_path):
    engine = _workspace(tmp_path)
    httpd = make_server(engine, port=0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        yield base
    finally:
        httpd.shutdown()
        httpd.server_close()


def _get(url):
    with urllib.request.urlopen(url, timeout=10) as response:
        return response.status, response.read().decode("utf-8")


def _rows(text):
    return list(csv.DictReader(io.StringIO(text)))


def test_export_without_ids_still_returns_everything(server):
    status, body = _get(server + "/export?format=csv")
    assert status == 200
    assert len(_rows(body)) == 2


def test_export_ids_returns_only_the_selection(server):
    status, body = _get(server + "/export?format=csv&ids=node/2")
    assert status == 200
    rows = _rows(body)
    assert [r["source_id"] for r in rows] == ["node/2"]
    assert rows[0]["name"] == "Beta"


def test_export_ids_accepts_a_list_and_ignores_unknown_ids(server):
    status, body = _get(server + "/export?format=csv&ids=node/1,node/2,node/999")
    assert status == 200
    assert sorted(r["source_id"] for r in _rows(body)) == ["node/1", "node/2"]


def test_export_ids_works_for_json_too(server):
    import json

    status, body = _get(server + "/export?format=json&ids=node/1")
    assert status == 200
    payload = json.loads(body)
    assert payload["count"] == 1
    assert [row["source_id"] for row in payload["places"]] == ["node/1"]


def test_export_ids_with_no_match_returns_only_the_header(server):
    status, body = _get(server + "/export?format=csv&ids=node/404")
    assert status == 200
    assert _rows(body) == []
    assert body.splitlines()[0].startswith("source,source_id,name")
