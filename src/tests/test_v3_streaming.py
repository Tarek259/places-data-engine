"""v3 store tests: sealed plan, versioned streaming receipts, seed seal.

Fixtures only, no network. Each test exercises behaviour added for
GOSOM Phase 1 (GOS-R01 replay fence, GOS-R02 versioned receipts).
"""
import sqlite3

import pytest

from places_data_engine.models import BBox, JobSpec, PlaceObservation
from places_data_engine.policy import PolicyDenied
from places_data_engine.store import (
    ChunkConflictError, CommitFenceError, PlanError, SealError, Store)

CAIRO = BBox(30.04, 31.23, 30.05, 31.24)


def obs(sid="node/1", name="A", **kw):
    return PlaceObservation(source="osm_overpass", source_id=sid, name=name,
                            category="cafe", lat=30.04, lng=31.23,
                            attribution="© OpenStreetMap contributors", **kw)


def plan(n, seed="seed-1"):
    return [{"seed_id": seed, "ordinal": i, "task": {"tile": i}} for i in range(n)]


def make_job(store, n=2, seed="seed-1"):
    return store.create_job_with_plan(JobSpec("osm_overpass", "cafe", CAIRO),
                                      plan(n, seed))


def gen(store, job_id):
    return store.get_job(job_id).generation


# -- sealed plan -------------------------------------------------------------
def test_plan_is_immutable(tmp_path):
    store = Store(tmp_path / "a.sqlite")
    job = make_job(store)
    rows = store.plan_rows(job.id)
    assert [r["ordinal"] for r in rows] == [0, 1]
    w = sqlite3.connect(tmp_path / "a.sqlite")
    with pytest.raises(sqlite3.DatabaseError):
        w.execute("UPDATE job_plan SET seed_id='x' WHERE job_id=?", (job.id,))
    with pytest.raises(sqlite3.DatabaseError):
        w.execute("DELETE FROM job_plan WHERE job_id=?", (job.id,))
    w.close()


def test_plan_rejects_non_contiguous_ordinals(tmp_path):
    store = Store(tmp_path / "a.sqlite")
    bad = [{"seed_id": "s", "ordinal": 1, "task": {}}]
    with pytest.raises(PlanError):
        store.create_job_with_plan(JobSpec("osm_overpass", "cafe", CAIRO), bad)


def test_ordinal_outside_plan_rejected(tmp_path):
    store = Store(tmp_path / "a.sqlite")
    job = make_job(store)
    with pytest.raises(PlanError):
        store.commit_chunk_v3(job.id, "seed-1", "c9", 7, [obs()], gen(store, job.id))
    with pytest.raises(PlanError):
        store.commit_chunk_v3(job.id, "other-seed", "c1", 0, [obs()], gen(store, job.id))


# -- generation fence --------------------------------------------------------
def test_generation_is_mandatory(tmp_path):
    store = Store(tmp_path / "a.sqlite")
    job = make_job(store)
    with pytest.raises(TypeError):
        store.commit_chunk_v3(job.id, "seed-1", "c1", 0, [obs()])


def test_stale_generation_rejected(tmp_path):
    store = Store(tmp_path / "a.sqlite")
    job = make_job(store)
    stale = gen(store, job.id)
    store.set_job_status(job.id, "paused")          # bumps generation
    store.set_job_status(job.id, "running")
    with pytest.raises(CommitFenceError):
        store.commit_chunk_v3(job.id, "seed-1", "c1", 0, [obs()], stale)


def test_paused_job_rejects_commit(tmp_path):
    store = Store(tmp_path / "a.sqlite")
    job = make_job(store)
    store.set_job_status(job.id, "paused")
    with pytest.raises(CommitFenceError):
        store.commit_chunk_v3(job.id, "seed-1", "c1", 0, [obs()], gen(store, job.id))


def test_stale_generation_replay_rejected_gos_r01(tmp_path):
    """GOS-R01: an exact replay with a stale generation must not be ACKed."""
    store = Store(tmp_path / "a.sqlite")
    job = make_job(store)
    g = gen(store, job.id)
    store.commit_chunk_v3(job.id, "seed-1", "c1", 0, [obs()], g, terminal=True)
    store.set_job_status(job.id, "paused")
    with pytest.raises(CommitFenceError):
        store.commit_chunk_v3(job.id, "seed-1", "c1", 0, [obs()], g, terminal=True)
    store.set_job_status(job.id, "running")
    replay = store.commit_chunk_v3(job.id, "seed-1", "c1", 0, [obs()],
                                   gen(store, job.id), terminal=True)
    assert replay["replayed"] is True
    assert replay["terminal"] is True


def test_identical_replay_is_noop(tmp_path):
    store = Store(tmp_path / "a.sqlite")
    job = make_job(store)
    g = gen(store, job.id)
    first = store.commit_chunk_v3(job.id, "seed-1", "c1", 0, [obs()], g)
    again = store.commit_chunk_v3(job.id, "seed-1", "c1", 0, [obs()], g)
    assert first["replayed"] is False and again["replayed"] is True
    assert store.get_job(job.id).accepted == 1
    with pytest.raises(ChunkConflictError):
        store.commit_chunk_v3(job.id, "seed-1", "c1", 0, [obs(name="B")], g)


def test_policy_denied_source_rejected(tmp_path):
    store = Store(tmp_path / "a.sqlite")
    job = make_job(store)
    bad = PlaceObservation(source="google_maps", source_id="x", name="X",
                           category="cafe", lat=30.04, lng=31.23)
    with pytest.raises(PolicyDenied):
        store.commit_chunk_v3(job.id, "seed-1", "c1", 0, [bad], gen(store, job.id))


# -- streaming receipts ------------------------------------------------------
def test_multiple_chunks_per_ordinal(tmp_path):
    store = Store(tmp_path / "a.sqlite")
    job = make_job(store)
    g = gen(store, job.id)
    a = store.commit_chunk_v3(job.id, "seed-1", "c1", 0, [obs("node/1")], g)
    b = store.commit_chunk_v3(job.id, "seed-1", "c2", 0, [obs("node/2")], g,
                              terminal=True)
    assert a["terminal"] is False and b["terminal"] is True
    assert store.get_job(job.id).accepted == 2
    assert store.get_job(job.id).completed_tiles == 1


def test_out_of_order_ordinal_does_not_advance_checkpoint(tmp_path):
    store = Store(tmp_path / "a.sqlite")
    job = make_job(store, n=3)
    g = gen(store, job.id)
    store.commit_chunk_v3(job.id, "seed-1", "c2", 2, [obs("node/3")], g, terminal=True)
    assert store.get_job(job.id).completed_tiles == 0
    store.commit_chunk_v3(job.id, "seed-1", "c0", 0, [obs("node/1")], g, terminal=True)
    assert store.get_job(job.id).completed_tiles == 1
    store.commit_chunk_v3(job.id, "seed-1", "c1", 1, [obs("node/2")], g, terminal=True)
    assert store.get_job(job.id).completed_tiles == 3


# -- seal --------------------------------------------------------------------
def test_seal_requires_every_terminal_receipt(tmp_path):
    store = Store(tmp_path / "a.sqlite")
    job = make_job(store)
    g = gen(store, job.id)
    store.commit_chunk_v3(job.id, "seed-1", "c0", 0, [obs()], g, terminal=True)
    with pytest.raises(SealError):
        store.seal_seed(job.id, "seed-1", g)
    assert store.seed_completion(job.id, "seed-1") is None


def test_seal_writes_completion_marker(tmp_path):
    store = Store(tmp_path / "a.sqlite")
    job = make_job(store)
    g = gen(store, job.id)
    for i in range(2):
        store.commit_chunk_v3(job.id, "seed-1", f"c{i}", i, [obs(f"node/{i}")], g,
                              terminal=True)
    out = store.seal_seed(job.id, "seed-1", g)
    assert out == {"sealed": True, "terminal_receipts": 2, "ordinals": 2}
    row = store.seed_completion(job.id, "seed-1")
    assert row["terminal_receipts"] == 2 and row["ordinals"] == 2


def test_seal_stale_generation_rejected(tmp_path):
    store = Store(tmp_path / "a.sqlite")
    job = make_job(store)
    g = gen(store, job.id)
    for i in range(2):
        store.commit_chunk_v3(job.id, "seed-1", f"c{i}", i, [obs(f"node/{i}")], g,
                              terminal=True)
    store.set_job_status(job.id, "paused")
    with pytest.raises(CommitFenceError):
        store.seal_seed(job.id, "seed-1", g)


def test_empty_seed_can_be_sealed(tmp_path):
    store = Store(tmp_path / "a.sqlite")
    job = store.create_job_with_plan(JobSpec("osm_overpass", "cafe", CAIRO), [])
    out = store.seal_seed(job.id, "seed-empty", gen(store, job.id))
    assert out == {"sealed": True, "terminal_receipts": 0, "ordinals": 0}


# -- migration ---------------------------------------------------------------
def test_migration_v2_to_v3_on_copy_and_rollback(tmp_path):
    """Build a v2 database, migrate a copy, verify, restore the backup."""
    from places_data_engine import store as store_mod

    v2 = tmp_path / "v2.sqlite"
    w = sqlite3.connect(v2)
    w.executescript(store_mod._V1)
    w.executescript(store_mod._V2_TABLES)
    w.execute("ALTER TABLE jobs ADD COLUMN generation INTEGER NOT NULL DEFAULT 0")
    w.execute("ALTER TABLE chunk_receipts ADD COLUMN canonical_hash TEXT NOT NULL DEFAULT ''")
    w.execute("INSERT INTO jobs(id,source,category,south,west,north,east,status,"
              "total_tiles,created_at,updated_at) VALUES "
              "('legacy','osm_overpass','cafe',30.04,31.23,30.05,31.24,'completed',1,"
              "'2026-12-24T00:00:00+00:00','2026-12-24T00:00:00+00:00')")
    w.execute("INSERT INTO chunk_receipts(job_id,tile_index,chunk_key,payload_hash,canonical_hash,"
              "fetched,accepted,duplicates,updated,rejected,memberships,committed_at) VALUES "
              "('legacy',0,'legacy:0','h','',1,1,0,0,0,1,'2026-12-24T00:00:00+00:00')")
    w.execute("INSERT INTO schema_migrations VALUES (1,'2026-12-24T00:00:00+00:00')")
    w.execute("INSERT INTO schema_migrations VALUES (2,'2026-12-24T00:00:00+00:00')")
    w.commit()
    w.close()

    backup = tmp_path / "v2.backup.sqlite"
    backup.write_bytes(v2.read_bytes())

    s = Store(v2)                      # migrates the copy to v3
    tables = {r[0] for r in s._writer.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"job_plan", "chunk_receipts_v3", "completed_ordinals",
            "seed_completions", "place_aliases", "unit_attempts"} <= tables
    assert s.get_job("legacy").completed_tiles == 1
    versions = {r[0] for r in s._writer.execute("SELECT version FROM schema_migrations")}
    assert versions == {1, 2, 3, 4, 5}
    s.close()

    # Rollback: restore the backup and confirm it is still a valid v2 database
    # that migrates again cleanly, with the legacy receipt intact.
    v2.write_bytes(backup.read_bytes())
    s2 = Store(v2)
    assert s2.get_job("legacy") is not None
    assert s2.has_receipt("legacy", 0) is True
    s2.close()
