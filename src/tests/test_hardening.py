"""Regression tests for the 6 storage/job-integrity defects confirmed
2026-12-25 (external review). Each test fails on the pre-hardening code.
Fixtures only, zero live traffic."""
import pytest

from places_data_engine.models import BBox, JobSpec, PlaceObservation
from places_data_engine.policy import PolicyDenied
from places_data_engine.store import ChunkConflictError, CommitFenceError, Store

CAIRO = BBox(30.04, 31.23, 30.05, 31.24)


def obs(sid="node/1", name="A", source="osm_overpass", **kw):
    return PlaceObservation(source=source, source_id=sid, name=name,
                            category="cafe", lat=30.04, lng=31.23,
                            attribution="© OpenStreetMap contributors", **kw)


def make_job(store, tiles=2, source="osm_overpass"):
    return store.create_job(JobSpec(source, "cafe", CAIRO), total_tiles=tiles)


# Defect 1: later revisions must not rewrite an earlier job's results.
def test_earlier_job_results_immutable(tmp_path):
    store = Store(tmp_path / "a.sqlite")
    j1 = make_job(store, tiles=1)
    store.commit_chunk(j1.id, 0, [obs(name="Old Name", phone="111")])
    j2 = make_job(store, tiles=1)
    store.commit_chunk(j2.id, 0, [obs(name="New Name", phone="222")])
    # Global current state reflects the revision...
    assert store.search_places("new name")["places"][0]["name"] == "New Name"
    # ...but job 1 search + export still show exactly what job 1 committed.
    row = store.search_places(job_id=j1.id)["places"][0]
    assert (row["name"], row["phone"], row["revision"]) == ("Old Name", "111", 1)
    exp = store.export_snapshot(j1.id)[0]
    assert (exp["name"], exp["phone"]) == ("Old Name", "111")
    assert store.export_snapshot(j2.id)[0]["name"] == "New Name"


# Defect 2: paused/cancelled jobs reject writes; stale generation fenced.
def test_paused_and_cancelled_jobs_reject_commits(tmp_path):
    store = Store(tmp_path / "a.sqlite")
    job = make_job(store)
    store.set_job_status(job.id, "paused")
    with pytest.raises(CommitFenceError, match="fence"):
        store.commit_chunk(job.id, 0, [obs()])
    assert store.count_places() == 0
    store.set_job_status(job.id, "cancelled")
    with pytest.raises(CommitFenceError, match="fence"):
        store.commit_chunk(job.id, 0, [obs()])


def test_generation_fence_rejects_stale_run(tmp_path):
    store = Store(tmp_path / "a.sqlite")
    job = make_job(store)
    store.set_job_status(job.id, "running")
    gen = store.get_job(job.id).generation
    # Pause + resume bumps the generation twice; the old run's commit,
    # arriving after resume, must not land.
    store.set_job_status(job.id, "paused")
    store.set_job_status(job.id, "queued")
    store.set_job_status(job.id, "running")
    with pytest.raises(CommitFenceError, match="stale generation"):
        store.commit_chunk(job.id, 0, [obs()], generation=gen)
    current = store.get_job(job.id).generation
    assert store.commit_chunk(job.id, 0, [obs()], generation=current)["accepted"] == 1


# Defect 3: foreign-source observations are rejected at commit.
def test_foreign_source_observation_rejected(tmp_path):
    store = Store(tmp_path / "a.sqlite")
    job = make_job(store, tiles=1)
    with pytest.raises(PolicyDenied, match="does not match"):
        store.commit_chunk(job.id, 0, [obs(), obs("x/1", source="google_maps")])
    # Whole chunk rolled back: no partial writes, no receipt, counts exact.
    assert store.count_places() == 0
    assert store.get_job(job.id).fetched == 0
    assert not store.has_receipt(job.id, 0)


# Defect 4: policy gate cannot be bypassed through the storage layer.
def test_storage_layer_enforces_policy(tmp_path):
    store = Store(tmp_path / "a.sqlite")
    with pytest.raises(PolicyDenied):
        store.create_job(JobSpec("google_maps", "cafe", CAIRO), total_tiles=1)
    with pytest.raises(PolicyDenied):
        store.create_job(JobSpec("unknown_source", "cafe", CAIRO), total_tiles=1)
    # Even a job row planted directly in SQLite cannot commit disabled-source
    # data: the gate is checked inside the commit transaction.
    job = make_job(store, tiles=1)
    store._writer.execute("UPDATE jobs SET source='google_maps' WHERE id=?", (job.id,))
    with pytest.raises(PolicyDenied, match="disabled source"):
        store.commit_chunk(job.id, 0, [obs(source="google_maps")])
    assert store.count_places() == 0


# Defect 5: duplicate batch with changed content is rejected.
def test_chunk_replay_with_changed_payload_rejected(tmp_path):
    store = Store(tmp_path / "a.sqlite")
    job = make_job(store, tiles=1)
    store.commit_chunk(job.id, 0, [obs(name="A")], payload_hash="h1")
    # Identical replay: idempotent no-op.
    assert store.commit_chunk(job.id, 0, [obs(name="A")],
                              payload_hash="h1")["replayed"] is True
    # Same chunk id, changed content: conflict, even with a matching
    # caller-supplied hash or no hash at all.
    with pytest.raises(ChunkConflictError):
        store.commit_chunk(job.id, 0, [obs(name="Changed")], payload_hash="h1")
    with pytest.raises(ChunkConflictError):
        store.commit_chunk(job.id, 0, [obs(name="A"), obs("node/2", "B")])
    assert store.get_job(job.id).fetched == 1
    assert store.search_places(job_id=job.id)["places"][0]["name"] == "A"


# Defect 6: checkpoint advances only over contiguously completed tiles.
def test_checkpoint_never_skips_incomplete_tiles(tmp_path):
    store = Store(tmp_path / "a.sqlite")
    job = make_job(store, tiles=3)
    store.commit_chunk(job.id, 2, [obs("node/3", "C")])
    assert store.get_job(job.id).completed_tiles == 0  # tiles 0,1 incomplete
    store.commit_chunk(job.id, 0, [obs("node/1", "A")])
    assert store.get_job(job.id).completed_tiles == 1
    store.commit_chunk(job.id, 1, [obs("node/2", "B")])
    assert store.get_job(job.id).completed_tiles == 3
    with pytest.raises(ValueError, match="out of range"):
        store.commit_chunk(job.id, 3, [obs("node/4", "D")])
