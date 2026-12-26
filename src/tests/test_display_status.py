"""Derived display status: 'partial' is computed for display, never stored.

Partial means a run stopped on its own (stored status failed or interrupted),
at least one planned ordinal holds a terminal receipt, at least one ordinal is
still open, and no seed is sealed. Every other case shows the stored status
unchanged. Fixtures only, no network.
"""
import json
import threading
import urllib.request

import pytest

from places_data_engine.cli import main as cli_main
from places_data_engine.engine import JobEngine
from places_data_engine.models import JOB_STATUSES, BBox, JobSpec, PlaceObservation
from places_data_engine.store import Store

CAIRO = BBox(30.04, 31.23, 30.05, 31.24)


def obs(sid="node/1", name="A"):
    return PlaceObservation(source="osm_overpass", source_id=sid, name=name,
                            category="cafe", lat=30.04, lng=31.23,
                            attribution="© OpenStreetMap contributors")


def plan(n, seed="seed-1"):
    return [{"seed_id": seed, "ordinal": i, "task": {"tile": i}} for i in range(n)]


def make_job(store, n=2, seed="seed-1"):
    return store.create_job_with_plan(JobSpec("osm_overpass", "cafe", CAIRO),
                                      plan(n, seed))


def gen(store, job_id):
    return store.get_job(job_id).generation


# -- derivation --------------------------------------------------------------
def test_partial_is_not_a_stored_status():
    assert "partial" not in JOB_STATUSES


def test_failed_job_with_some_receipts_reads_partial(tmp_path):
    store = Store(tmp_path / "a.sqlite")
    job = make_job(store)
    store.commit_chunk_v3(job.id, "seed-1", "c0", 0, [obs()],
                          gen(store, job.id), terminal=True)
    store.set_job_status(job.id, "failed", error="status code 500")
    stored = store.get_job(job.id)
    assert stored.status == "failed"                      # storage untouched
    assert store.display_status(stored) == "partial"      # display derived
    assert store.terminal_receipt_count(job.id) == 1
    assert store.open_ordinal_count(job.id) == 1
    assert store.is_sealed(job.id) is False


def test_interrupted_job_with_some_receipts_reads_partial(tmp_path):
    store = Store(tmp_path / "a.sqlite")
    job = make_job(store)
    store.commit_chunk_v3(job.id, "seed-1", "c0", 0, [obs()],
                          gen(store, job.id), terminal=True)
    store.set_job_status(job.id, "interrupted")
    assert store.get_job(job.id).status == "interrupted"
    assert store.display_status(store.get_job(job.id)) == "partial"


def test_failed_job_with_no_receipts_stays_failed(tmp_path):
    store = Store(tmp_path / "a.sqlite")
    job = make_job(store)
    store.set_job_status(job.id, "failed", error="admission denied")
    stored = store.get_job(job.id)
    assert store.terminal_receipt_count(job.id) == 0
    assert store.display_status(stored) == "failed"


def test_sealed_completed_job_reads_completed(tmp_path):
    store = Store(tmp_path / "a.sqlite")
    job = make_job(store)
    g = gen(store, job.id)
    for i in range(2):
        store.commit_chunk_v3(job.id, "seed-1", f"c{i}", i,
                              [obs(f"node/{i}")], g, terminal=True)
    sealed = store.seal_seed(job.id, "seed-1", g)
    assert sealed["sealed"] is True and sealed["terminal_receipts"] == 2
    store.set_job_status(job.id, "completed")
    stored = store.get_job(job.id)
    assert store.is_sealed(job.id) is True
    assert store.open_ordinal_count(job.id) == 0
    assert store.display_status(stored) == "completed"


def test_paused_and_cancelled_keep_stored_status(tmp_path):
    store = Store(tmp_path / "a.sqlite")
    job = make_job(store)
    store.commit_chunk_v3(job.id, "seed-1", "c0", 0, [obs()],
                          gen(store, job.id), terminal=True)
    store.set_job_status(job.id, "paused")
    assert store.display_status(store.get_job(job.id)) == "paused"
    store.set_job_status(job.id, "cancelled")
    assert store.display_status(store.get_job(job.id)) == "cancelled"


def test_running_and_queued_keep_stored_status(tmp_path):
    store = Store(tmp_path / "a.sqlite")
    job = make_job(store)
    store.commit_chunk_v3(job.id, "seed-1", "c0", 0, [obs()],
                          gen(store, job.id), terminal=True)
    store.set_job_status(job.id, "running")
    assert store.display_status(store.get_job(job.id)) == "running"
    store.set_job_status(job.id, "queued")
    assert store.display_status(store.get_job(job.id)) == "queued"


def test_partial_cannot_be_written_to_the_store(tmp_path):
    store = Store(tmp_path / "a.sqlite")
    job = make_job(store)
    with pytest.raises(ValueError):
        store.set_job_status(job.id, "partial")
    assert store.get_job(job.id).status == "queued"


# -- presentation ------------------------------------------------------------
def _serve(tmp_path):
    engine = JobEngine(Store(tmp_path / "web.sqlite"))
    from places_data_engine.web import make_server
    server = make_server(engine, port=0)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return engine, server, port


def _get(port, path):
    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}") as r:
        return r.read().decode()


def test_web_jobs_page_shows_partial_in_both_languages(tmp_path):
    engine, server, port = _serve(tmp_path)
    try:
        job = make_job(engine.store)
        engine.store.commit_chunk_v3(job.id, "seed-1", "c0", 0, [obs()],
                                     gen(engine.store, job.id), terminal=True)
        engine.store.set_job_status(job.id, "failed", error="status code 500")

        ar = _get(port, "/jobs?lang=ar")
        assert 'data-status="partial"' in ar
        assert 'data-stored="failed"' in ar
        assert "جزئي" in ar
        assert "<td data-status>failed</td>" not in ar

        en = _get(port, "/jobs?lang=en")
        assert 'data-status="partial"' in en and "Partial" in en
        assert 'data-stored="failed"' in en
    finally:
        server.shutdown()


def test_web_jobs_page_leaves_other_statuses_alone(tmp_path):
    engine, server, port = _serve(tmp_path)
    try:
        job = make_job(engine.store)
        engine.store.set_job_status(job.id, "failed", error="admission denied")
        body = _get(port, "/jobs?lang=en")
        assert 'data-status="failed"' in body and 'data-stored="failed"' in body
        assert "partial" not in body
    finally:
        server.shutdown()


def test_api_jobs_exposes_derived_status_without_overwriting_stored(tmp_path):
    engine, server, port = _serve(tmp_path)
    try:
        job = make_job(engine.store)
        engine.store.commit_chunk_v3(job.id, "seed-1", "c0", 0, [obs()],
                                     gen(engine.store, job.id), terminal=True)
        engine.store.set_job_status(job.id, "failed", error="status code 500")
        rows = json.loads(_get(port, "/api/jobs"))
        assert rows[0]["status"] == "failed"
        assert rows[0]["status_display"] == "partial"
    finally:
        server.shutdown()


def test_cli_jobs_shows_partial_and_names_the_stored_status(tmp_path, capsys):
    db = tmp_path / "cli.sqlite"
    store = Store(db)
    job = make_job(store)
    store.commit_chunk_v3(job.id, "seed-1", "c0", 0, [obs()],
                          gen(store, job.id), terminal=True)
    store.set_job_status(job.id, "failed", error="status code 500")
    store.close()
    assert cli_main(["--db", str(db), "jobs"]) == 0
    out = capsys.readouterr().out
    assert "partial" in out and "(stored failed)" in out
