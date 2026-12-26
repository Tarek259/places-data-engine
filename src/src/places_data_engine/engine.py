"""Job engine — one scheduler, governor credits, tile checkpoints.

A job's bbox is split into bounded tiles; each tile fetch+commit is one
checkpoint. Pause/cancel are durable intents in SQLite checked between
tiles; resume (including after process restart, where 'running' jobs are
recovered as 'interrupted') continues from completed_tiles. Exact counts
come only from committed chunk receipts.
"""
from __future__ import annotations

import asyncio
import threading

from .adapters import AdapterError, build_registry
from .governor import Governor
from .models import Job, JobSpec
from .policy import PolicyGate
from .store import CommitFenceError, Store


SEED_ID = "seed-0"


class JobEngine:
    def __init__(self, store: Store, gate: PolicyGate | None = None,
                 registry: dict | None = None, governor: Governor | None = None):
        self.store = store
        self.gate = gate or PolicyGate()
        # Transactional policy enforcement in the store uses the same gate.
        self.store.gate = self.gate
        self.registry = registry or build_registry(self.gate)
        self.governor = governor or Governor()
        self._threads: dict[str, threading.Thread] = {}
        self._lock = threading.Lock()

    # -- lifecycle ---------------------------------------------------------
    def create_job(self, spec: JobSpec) -> Job:
        adapter = self.registry.get(spec.source)
        if adapter is None:
            self.gate.check_admission(spec.source, "bbox_category_search")  # raises
            raise KeyError(spec.source)
        plan = adapter.validate_plan(spec)  # policy gate + structural checks
        # Sealed plan: one seed per job in v1, one ordinal per tile. The store
        # refuses any commit that is not in this plan.
        tasks = [{"seed_id": SEED_ID, "ordinal": i,
                  "task": {"source": spec.source, "category": spec.category}}
                 for i in range(plan["tiles"])]
        return self.store.create_job_with_plan(spec, tasks)

    def pause_job(self, job_id: str) -> Job:
        job = self._require(job_id)
        if job.status in ("running", "queued"):
            self.store.set_job_status(job_id, "paused")
        return self._require(job_id)

    def cancel_job(self, job_id: str) -> Job:
        job = self._require(job_id)
        if job.status not in ("completed", "cancelled", "failed"):
            self.store.set_job_status(job_id, "cancelled")
        return self._require(job_id)

    def resume_job(self, job_id: str, background: bool = True) -> Job:
        job = self._require(job_id)
        if job.status in ("paused", "interrupted", "queued", "failed"):
            self.store.set_job_status(job_id, "queued")
            if background:
                self.start_background(job_id)
            else:
                asyncio.run(self.run_job(job_id))
        return self._require(job_id)

    def start_background(self, job_id: str) -> None:
        with self._lock:
            t = self._threads.get(job_id)
            if t and t.is_alive():
                return
            t = threading.Thread(target=lambda: asyncio.run(self.run_job(job_id)),
                                 name=f"job-{job_id}", daemon=True)
            self._threads[job_id] = t
            t.start()

    def wait(self, job_id: str, timeout: float | None = None) -> Job:
        t = self._threads.get(job_id)
        if t:
            t.join(timeout)
        return self._require(job_id)

    def _require(self, job_id: str) -> Job:
        job = self.store.get_job(job_id)
        if job is None:
            raise KeyError(f"unknown job {job_id}")
        return job

    # -- execution -----------------------------------------------------------
    async def run_job(self, job_id: str) -> Job:
        job = self._require(job_id)
        if job.status in ("completed", "cancelled"):
            return job
        adapter = self.registry[job.source]
        # Re-check policy at execution time, not only admission.
        self.gate.check_admission(job.source, "bbox_category_search")
        tiles = job.bbox.tiles()
        self.store.set_job_status(job_id, "running")
        # Generation fence token for this run: pause/cancel/resume bump it,
        # so an in-flight tile from a superseded run cannot commit.
        generation = self._require(job_id).generation
        try:
            for idx in range(job.completed_tiles, len(tiles)):
                current = self._require(job_id)
                if current.status == "paused":
                    return current
                if current.status == "cancelled":
                    return current
                if self.store.has_completed_ordinal(job_id, idx):
                    continue  # already committed (out-of-order gap fill)
                await self._run_tile(job, adapter, tiles[idx], idx, generation)
            done = self._require(job_id)
            if done.status not in ("paused", "cancelled") \
                    and done.completed_tiles >= len(tiles):
                # Seal only after every ordinal holds a terminal receipt.
                self.store.seal_seed(job_id, SEED_ID, generation)
                self.store.set_job_status(job_id, "completed")
        except CommitFenceError:
            # Paused/cancelled mid-tile: durable intent wins, not a failure.
            return self._require(job_id)
        except AdapterError as exc:
            self.store.set_job_status(job_id, "failed", error=str(exc))
        except Exception as exc:  # policy denial, etc.
            current = self._require(job_id)
            if current.status not in ("cancelled", "paused"):
                self.store.set_job_status(job_id, "failed", error=str(exc))
        return self._require(job_id)

    async def _run_tile(self, job: Job, adapter, tile, idx: int,
                        generation: int) -> None:
        attempts = 0
        while True:
            attempts += 1
            try:
                async with self.governor.http(job.source, adapter.host):
                    result = await adapter.fetch_tile(tile, job.category)
                break
            except AdapterError as exc:
                if exc.disposition == "cooldown" and attempts < 3:
                    self.governor.report_status(job.source, adapter.host, 429,
                                                retry_after_s=exc.retry_after_s)
                    await asyncio.sleep(min(exc.retry_after_s or 1.0, 65.0))
                    continue
                if exc.disposition == "stop":
                    self.governor.report_status(job.source, adapter.host, 403)
                raise
        self.gate.check_commit(job.source)
        # ACK boundary: counts/checkpoint durable before we proceed.
        self.store.commit_chunk_v3(job.id, SEED_ID, f"{job.id}:{idx}", idx,
                                   result.observations, generation,
                                   terminal=True,
                                   payload_hash=result.payload_hash)
