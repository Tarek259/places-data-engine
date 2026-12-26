"""Bridge + protocol tests. Scripted worker only; no network, no real Gosom."""
import json
import sys

import pytest

from places_data_engine.gosom_bridge import (BridgeTimeout, GosomBridge,
                                             WorkerExited)
from places_data_engine.models import BBox, JobSpec
from places_data_engine.protocol import (CreditExhausted, FrameTooLarge,
                                         Limits, MalformedFrame)
from places_data_engine.store import CommitFenceError, Store

CAIRO = BBox(30.04, 31.23, 30.05, 31.24)
REC = {"source_id": "node/1", "name": "A", "lat": 30.04, "lng": 31.23,
       "category": "cafe", "attribution": "© OpenStreetMap contributors"}

WORKER = '''
import json, sys, time
def send(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\\n")
    sys.stdout.flush()
def recv():
    line = sys.stdin.readline()
    return json.loads(line) if line else None

mode = {mode!r}
rec = {rec!r}
hs = recv()
seed = hs["seed_id"]
send({{"type": "handshake_ack", "protocol": hs["protocol"],
       "worker_version": "test-worker", "seeds": 1}})

if mode == "happy":
    send({{"type": "chunk", "chunk_id": "c0", "seed_id": seed, "ordinal": 0,
           "records": [rec], "terminal": True}})
    recv()
    send({{"type": "chunk", "chunk_id": "c1", "seed_id": seed, "ordinal": 1,
           "records": [dict(rec, source_id="node/2")], "terminal": True}})
    recv()
    send({{"type": "heartbeat", "ts": 1}})
    send({{"type": "end_of_work", "seeds": 1, "results": 2, "errors": 0}})
elif mode == "empty":
    send({{"type": "chunk", "chunk_id": "c0", "seed_id": seed, "ordinal": 0,
           "records": [], "terminal": True}})
    recv()
    send({{"type": "end_of_work", "seeds": 1, "results": 0, "errors": 0}})
elif mode == "malformed":
    sys.stdout.write("this is not json\\n"); sys.stdout.flush()
    time.sleep(5)
elif mode == "duplicate":
    sys.stdout.write('{{"type":"chunk","type":"chunk"}}\\n'); sys.stdout.flush()
    time.sleep(5)
elif mode == "nan":
    send({{"type": "chunk", "chunk_id": "c0", "seed_id": seed, "ordinal": 0,
           "records": [dict(rec, lat=float("nan"))], "terminal": True}})
    time.sleep(5)
elif mode == "oversized":
    send({{"type": "chunk", "chunk_id": "c0", "seed_id": seed, "ordinal": 0,
           "records": [dict(rec, name="x" * 4000)], "terminal": True}})
    time.sleep(5)
elif mode == "credit":
    send({{"type": "chunk", "chunk_id": "c0", "seed_id": seed, "ordinal": 0,
           "records": [rec] * 50, "terminal": True}})
    time.sleep(5)
elif mode == "error":
    send({{"type": "classified_error", "seed_id": seed, "ordinal": 0,
           "class": "status code 500", "detail": "fixture induced error"}})
    send({{"type": "chunk", "chunk_id": "c0", "seed_id": seed, "ordinal": 0,
           "records": [], "terminal": True}})
    recv()
    send({{"type": "end_of_work", "seeds": 1, "results": 0, "errors": 1}})
elif mode == "exit_early":
    sys.exit(3)
elif mode == "sleep":
    time.sleep(30)
'''


def worker(tmp_path, mode, rec=REC):
    script = tmp_path / f"worker_{mode}.py"
    script.write_text(WORKER.format(mode=mode, rec=rec), encoding="utf-8")
    return [sys.executable, str(script)]


def job_with_plan(store, n=2, seed="seed-0"):
    plan = [{"seed_id": seed, "ordinal": i, "task": {"tile": i}} for i in range(n)]
    return store.create_job_with_plan(JobSpec("osm_overpass", "cafe", CAIRO), plan)


def run(tmp_path, store, job, mode, **kw):
    limits = kw.pop("limits", Limits())
    bridge = GosomBridge(store, worker(tmp_path, mode), limits=limits, **kw)
    return bridge.run(job_id=job.id, seed_id="seed-0", request={"queries": ["cafe"]})


def test_happy_path_commits_and_seals(tmp_path):
    store = Store(tmp_path / "a.sqlite")
    job = job_with_plan(store)
    out = run(tmp_path, store, job, "happy")
    assert out.stats.chunks == 2 and out.stats.records == 2
    assert out.stats.sealed is True and out.stats.errors == []
    assert store.get_job(job.id).accepted == 2
    assert store.get_job(job.id).completed_tiles == 2
    assert store.seed_completion(job.id, "seed-0")["terminal_receipts"] == 2


def test_empty_batch_seals_with_zero_records(tmp_path):
    store = Store(tmp_path / "a.sqlite")
    job = job_with_plan(store, n=1)
    out = run(tmp_path, store, job, "empty")
    assert out.stats.records == 0 and out.stats.sealed is True
    assert store.seed_completion(job.id, "seed-0")["terminal_receipts"] == 1


def test_classified_error_surfaces_to_caller(tmp_path):
    store = Store(tmp_path / "a.sqlite")
    job = job_with_plan(store, n=1)
    out = run(tmp_path, store, job, "error")
    assert len(out.stats.errors) == 1
    err = out.stats.errors[0]
    assert err["seed_id"] == "seed-0" and err["ordinal"] == 0
    assert err["class"] == "status code 500"
    assert err["detail"] == "fixture induced error"
    assert out.stats.sealed is True


@pytest.mark.parametrize("mode,error,limits", [
    ("malformed", MalformedFrame, Limits(max_frame_bytes=2000, max_records=10,
                                         credit_bytes=2000)),
    ("duplicate", MalformedFrame, Limits(max_frame_bytes=2000, max_records=10,
                                         credit_bytes=2000)),
    ("nan", MalformedFrame, Limits(max_frame_bytes=2000, max_records=10,
                                   credit_bytes=2000)),
    ("oversized", FrameTooLarge, Limits(max_frame_bytes=2000, max_records=10,
                                        credit_bytes=2000)),
    # byte cap first, then the record credit: 50 records fit in 100 kB but not
    # in a 10-record credit.
    ("credit", CreditExhausted, Limits(max_frame_bytes=100000, max_records=10,
                                       credit_bytes=100000)),
])
def test_protocol_violations_never_reach_the_store(tmp_path, mode, error, limits):
    store = Store(tmp_path / "a.sqlite")
    job = job_with_plan(store, n=1)
    with pytest.raises(error):
        run(tmp_path, store, job, mode, limits=limits)
    conn = store._connect(writer=False)
    assert conn.execute("SELECT COUNT(*) FROM chunk_receipts_v3").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0] == 0
    conn.close()


def test_worker_exit_before_end_of_work(tmp_path):
    store = Store(tmp_path / "a.sqlite")
    job = job_with_plan(store, n=1)
    with pytest.raises(WorkerExited):
        run(tmp_path, store, job, "exit_early")


def test_silent_worker_times_out(tmp_path):
    store = Store(tmp_path / "a.sqlite")
    job = job_with_plan(store, n=1)
    with pytest.raises(BridgeTimeout):
        run(tmp_path, store, job, "sleep", timeout_s=0.5)


def test_paused_job_fences_the_bridge(tmp_path):
    store = Store(tmp_path / "a.sqlite")
    job = job_with_plan(store, n=1)
    store.set_job_status(job.id, "paused")
    with pytest.raises(CommitFenceError):
        run(tmp_path, store, job, "happy")
    conn = store._connect(writer=False)
    assert conn.execute("SELECT COUNT(*) FROM chunk_receipts_v3").fetchone()[0] == 0
    conn.close()
