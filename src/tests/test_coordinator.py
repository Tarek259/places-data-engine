"""Phase 4 coordinator tests: attempts, pause/cancel, recovery, shared budget."""
import asyncio
import sys

import pytest

from places_data_engine.coordinator import Coordinator
from places_data_engine.gosom_bridge import GosomBridge
from places_data_engine.governor import Governor
from places_data_engine.models import BBox, JobSpec
from places_data_engine.policy import PolicyGate, SourceDescriptor
from places_data_engine.store import Store

CAIRO = BBox(30.04, 31.23, 30.05, 31.24)
REC = {"source_id": "node/1", "name": "A", "lat": 30.04, "lng": 31.23,
       "category": "cafe"}

WORKER = '''
import json, sys
def send(o):
    sys.stdout.write(json.dumps(o) + "\\n"); sys.stdout.flush()
def recv():
    line = sys.stdin.readline()
    return json.loads(line) if line else None
mode = {mode!r}
hs = recv()
seed = hs["seed_id"]
send({{"type": "handshake_ack", "protocol": hs["protocol"], "worker_version": "t", "seeds": 1}})
if mode == "ok":
    send({{"type": "chunk", "chunk_id": seed + ":c", "seed_id": seed,
           "ordinal": hs["request"]["ordinal"], "records": [dict({rec!r}, source_id="node/" + str(hs["request"]["ordinal"]))],
           "terminal": True}})
    recv()
    send({{"type": "end_of_work", "seeds": 1, "results": 1, "errors": 0}})
elif mode == "fail":
    send({{"type": "classified_error", "seed_id": seed,
           "ordinal": hs["request"]["ordinal"], "class": "status code 500",
           "detail": "boom"}})
    send({{"type": "end_of_work", "seeds": 1, "results": 0, "errors": 1}})
elif mode == "fail_once":
    import os
    marker = os.path.join({tmp!r}, "failed_once")
    if not os.path.exists(marker):
        open(marker, "w").write("1")
        send({{"type": "classified_error", "seed_id": seed,
               "ordinal": hs["request"]["ordinal"], "class": "status code 500",
               "detail": "boom once"}})
        send({{"type": "end_of_work", "seeds": 1, "results": 0, "errors": 1}})
    else:
        send({{"type": "chunk", "chunk_id": seed + ":c", "seed_id": seed,
               "ordinal": hs["request"]["ordinal"], "records": [dict({rec!r}, source_id="node/" + str(hs["request"]["ordinal"]))],
               "terminal": True}})
        recv()
        send({{"type": "end_of_work", "seeds": 1, "results": 1, "errors": 0}})
'''


def factory(store, tmp_path, modes):
    """bridge_for(source): scripted worker whose mode depends on (source, ordinal)."""
    def bridge_for(source):
        def run(*, job_id, seed_id, request):
            mode = modes[(source, request.get("ordinal", 0))]
            script = tmp_path / f"w_{mode}_{request.get('ordinal', 0)}.py"
            script.write_text(WORKER.format(mode=mode, rec=REC, tmp=str(tmp_path)),
                              encoding="utf-8")
            return GosomBridge(store, [sys.executable, str(script)],
                               timeout_s=10, deadline_s=30).run(
                job_id=job_id, seed_id=seed_id, request=request)
        return run
    return bridge_for


def make_store(tmp_path, sources=("osm_overpass",)):
    descs = {s: SourceDescriptor(source_id=s, display_name=s, enabled=True,
                                 operations=("bbox_category_search",),
                                 fields=("name",), attribution="fixture",
                                 license_note="fixture-only source")
             for s in sources}
    return Store(tmp_path / "a.sqlite", gate=PolicyGate(descs))


def job(store, n=2, source="osm_overpass"):
    plan = [{"seed_id": "seed-0", "ordinal": i, "task": {}} for i in range(n)]
    return store.create_job_with_plan(JobSpec(source, "cafe", CAIRO), plan)


def requests(n):
    # Per-unit identity is injected by the coordinator, not the caller.
    return {"seed-0": {}}


def test_run_job_commits_every_unit_and_records_attempts(tmp_path):
    store = make_store(tmp_path)
    j = job(store, 2)
    coord = Coordinator(store, factory(store, tmp_path, {("osm_overpass", 0): "ok", ("osm_overpass", 1): "ok"}))
    out = asyncio.run(coord.run_job(j.id, requests(2)))
    assert out.status == "completed" and out.committed == 2
    assert store.get_job(j.id).completed_tiles == 2
    assert store.seed_completion(j.id, "seed-0")["terminal_receipts"] == 2
    attempts = store.attempts_for(j.id)
    assert [(a["ordinal"], a["attempt"], a["outcome"]) for a in attempts] == \
        [(0, 1, "committed"), (1, 1, "committed")]


def test_retry_is_bounded_and_recorded(tmp_path):
    store = make_store(tmp_path)
    j = job(store, 1)
    coord = Coordinator(store, factory(store, tmp_path, {("osm_overpass", 0): "fail"}),
                        max_attempts=2)
    out = asyncio.run(coord.run_job(j.id, requests(1)))
    assert out.status == "failed" and "500" in out.error
    attempts = store.attempts_for(j.id)
    assert len(attempts) == 2
    assert all(a["outcome"] == "classified_error" for a in attempts)
    assert store.get_job(j.id).status == "failed"


def test_retry_then_success(tmp_path):
    store = make_store(tmp_path)
    j = job(store, 1)
    coord = Coordinator(store, factory(store, tmp_path, {("osm_overpass", 0): "fail_once"}),
                        max_attempts=2)
    out = asyncio.run(coord.run_job(j.id, requests(1)))
    assert out.status == "completed"
    attempts = store.attempts_for(j.id)
    assert [a["outcome"] for a in attempts] == ["classified_error", "committed"]


def test_pause_between_units_keeps_committed_state(tmp_path):
    store = make_store(tmp_path)
    j = job(store, 2)
    calls = {"n": 0}
    inner = factory(store, tmp_path, {("osm_overpass", 0): "ok", ("osm_overpass", 1): "ok"})

    def bridge_for(source):
        run = inner(source)
        def wrapped(**kw):
            calls["n"] += 1
            result = run(**kw)
            if calls["n"] == 1:
                store.set_job_status(kw["job_id"], "paused")
            return result
        return wrapped

    out = asyncio.run(Coordinator(store, bridge_for).run_job(j.id, requests(2)))
    assert out.status == "paused"
    assert out.units[0].status == "committed"
    assert out.units[1].status == "skipped"
    assert store.has_completed_ordinal(j.id, 0) is True
    assert store.has_completed_ordinal(j.id, 1) is False


def test_cancelled_job_runs_nothing(tmp_path):
    store = make_store(tmp_path)
    j = job(store, 2)
    store.set_job_status(j.id, "cancelled")
    out = asyncio.run(Coordinator(store, factory(store, tmp_path, {("osm_overpass", 0): "ok", ("osm_overpass", 1): "ok"}))
                      .run_job(j.id, requests(2)))
    assert out.status == "cancelled"
    assert all(u.status == "cancelled" for u in out.units)
    assert store.attempts_for(j.id) == []


def test_recovery_skips_committed_units(tmp_path):
    store = make_store(tmp_path)
    j = job(store, 2)
    g = store.get_job(j.id).generation
    from places_data_engine.models import PlaceObservation
    store.commit_chunk_v3(j.id, "seed-0", "pre", 0,
                          [PlaceObservation(source="osm_overpass", source_id="node/0",
                                            name="A", category="cafe", lat=30.04,
                                            lng=31.23)], g, terminal=True)
    out = asyncio.run(Coordinator(store, factory(store, tmp_path, {("osm_overpass", 0): "ok", ("osm_overpass", 1): "ok"}))
                      .run_job(j.id, requests(2)))
    assert out.status == "completed"
    assert [a["ordinal"] for a in store.attempts_for(j.id)] == [1]


def test_two_providers_share_budget_and_fail_independently(tmp_path, monkeypatch):
    # A second provider must bring its own allow-list; the model stays
    # fail-closed for unknown sources.
    from places_data_engine import provider_model as pm
    monkeypatch.setitem(pm.ALLOWED_FIELDS, "synthetic_b", pm.ALLOWED_FIELDS["osm_overpass"])
    store = make_store(tmp_path, sources=("osm_overpass", "synthetic_b"))
    a = job(store, 2, source="osm_overpass")
    b = job(store, 2, source="synthetic_b")
    governor = Governor()
    coord = Coordinator(store, factory(store, tmp_path, {
        ("osm_overpass", 0): "ok", ("osm_overpass", 1): "ok",
        ("synthetic_b", 0): "ok", ("synthetic_b", 1): "fail"}),
        governor=governor, max_attempts=1)
    outs = asyncio.run(coord.run_jobs([
        {"job_id": a.id, "source": "osm_overpass", "requests": requests(2)},
        {"job_id": b.id, "source": "synthetic_b", "requests": requests(2)},
    ]))
    by_job = {o.job_id: o for o in outs}
    assert by_job[a.id].status == "completed"
    assert by_job[b.id].status == "failed"
    assert store.get_job(a.id).completed_tiles == 2
    assert store.get_job(b.id).completed_tiles == 1   # unit 0 committed, unit 1 failed
    # both providers were admitted through the same governor
    assert governor.granted_total["http"] >= 4
    assert set(governor.served) == {"osm_overpass", "synthetic_b"}
