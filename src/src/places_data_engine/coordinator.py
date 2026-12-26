"""Coordinator: owns the plan, attempts, pause/cancel, budget and recovery.

Rules (GOSOM_INTEGRATION_PLAN.md Phase 4):
- Python owns the job plan, unit attempts, pause/cancel/recovery and the
  bounded queue. The worker runtime is scoped to one leased unit and never
  holds durable authority.
- Every unit is admitted by the single Governor before its worker starts, so
  a permitted operation cannot happen outside the budget.
- Retries are explicit and bounded (max_attempts) and every attempt is
  recorded; there is no hidden retry and no fallback for a denied operation.
- Units whose ordinal already holds a terminal receipt are never re-run, so a
  restart resumes instead of replaying.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

from .governor import AdmissionRejected, Governor
from .gosom_bridge import BridgeError, BridgeTimeout, WorkerExited
from .policy import PolicyDenied
from .store import CommitFenceError, Store


@dataclass
class UnitOutcome:
    job_id: str
    seed_id: str
    ordinal: int
    status: str            # committed | failed | skipped | cancelled
    attempts: int = 0
    detail: str = ""


@dataclass
class JobOutcome:
    job_id: str
    status: str            # completed | paused | cancelled | failed
    units: list[UnitOutcome] = field(default_factory=list)
    error: str = ""

    @property
    def committed(self) -> int:
        return sum(1 for u in self.units if u.status == "committed")


class Coordinator:
    """Runs job plans through the bridge under one governor."""

    def __init__(self, store: Store, bridge_for, *, governor: Governor | None = None,
                 max_attempts: int = 2, host_for=None):
        self.store = store
        self.bridge_for = bridge_for          # source -> callable(**kw) -> BridgeRun
        self.governor = governor or Governor()
        self.max_attempts = max(1, max_attempts)
        self.host_for = host_for or (lambda source: f"{source}.fixture")

    # -- unit execution ---------------------------------------------------
    async def _run_unit(self, job_id: str, seed_id: str, ordinal: int,
                        request: dict, source: str) -> UnitOutcome:
        attempt = 0
        last = ""
        while attempt < self.max_attempts:
            job = self.store.get_job(job_id)
            if job is None:
                return UnitOutcome(job_id, seed_id, ordinal, "failed",
                                   attempt, "unknown job")
            if job.status == "paused":
                return UnitOutcome(job_id, seed_id, ordinal, "skipped", attempt,
                                   "job paused")
            if job.status == "cancelled":
                return UnitOutcome(job_id, seed_id, ordinal, "cancelled", attempt,
                                   "job cancelled")
            if self.store.has_completed_ordinal(job_id, ordinal):
                return UnitOutcome(job_id, seed_id, ordinal, "committed", attempt,
                                   "already committed")
            attempt += 1
            self.store.start_attempt(job_id, seed_id, ordinal, attempt)
            # The worker must know which unit it runs: unit identity belongs to
            # the coordinator, never to the worker.
            unit_request = dict(request)
            unit_request["seed_id"] = seed_id
            unit_request["ordinal"] = ordinal
            # Admission: one governor, before any worker operation.
            try:
                async with self.governor.http(source, self.host_for(source)):
                    run = await asyncio.to_thread(
                        self.bridge_for(source), job_id=job_id, seed_id=seed_id,
                        request=unit_request)
            except (PolicyDenied, AdmissionRejected) as exc:
                self.store.finish_attempt(job_id, seed_id, ordinal, attempt,
                                          "denied", str(exc))
                return UnitOutcome(job_id, seed_id, ordinal, "failed", attempt,
                                   f"denied: {exc}")
            except (WorkerExited, BridgeTimeout, BridgeError) as exc:
                self.store.finish_attempt(job_id, seed_id, ordinal, attempt,
                                          "worker_error", str(exc))
                last = str(exc)
                continue
            except CommitFenceError as exc:
                self.store.finish_attempt(job_id, seed_id, ordinal, attempt,
                                          "fenced", str(exc))
                return UnitOutcome(job_id, seed_id, ordinal, "cancelled", attempt,
                                   f"fenced: {exc}")
            if run.stats.errors:
                detail = "; ".join(e.get("class", "error") for e in run.stats.errors)
                self.store.finish_attempt(job_id, seed_id, ordinal, attempt,
                                          "classified_error", detail)
                last = detail
                continue
            self.store.finish_attempt(job_id, seed_id, ordinal, attempt, "committed")
            return UnitOutcome(job_id, seed_id, ordinal, "committed", attempt)
        return UnitOutcome(job_id, seed_id, ordinal, "failed", attempt, last)

    # -- one job ----------------------------------------------------------
    async def run_job(self, job_id: str, requests: dict[str, dict],
                      source: str | None = None) -> JobOutcome:
        job = self.store.get_job(job_id)
        if job is None:
            raise KeyError(job_id)
        source = source or job.source
        units = [(r["seed_id"], r["ordinal"]) for r in self.store.plan_rows(job_id)]
        outcome = JobOutcome(job_id=job_id, status="completed")
        if self.store.get_job(job_id).status == "queued":
            self.store.set_job_status(job_id, "running")
        for seed_id, ordinal in units:
            request = requests.get(seed_id, {})
            unit = await self._run_unit(job_id, seed_id, ordinal, request, source)
            outcome.units.append(unit)
            if unit.status in ("skipped", "cancelled"):
                outcome.status = ("paused" if unit.status == "skipped" else "cancelled")
                break
            if unit.status == "failed":
                outcome.status = "failed"
                outcome.error = unit.detail
                self.store.set_job_status(job_id, "failed", error=unit.detail)
                return outcome
        if outcome.status == "completed":
            try:
                self.store.seal_seed(job_id, units[0][0] if units else "seed-0",
                                     self.store.get_job(job_id).generation)
            except Exception as exc:      # seal refused: report, do not fake
                outcome.error = f"seal refused: {exc}"
                return outcome
            self.store.set_job_status(job_id, "completed")
        return outcome

    # -- several jobs, one budget ----------------------------------------
    async def run_jobs(self, jobs: list[dict]) -> list[JobOutcome]:
        """Round-robin one unit per job at a time, so two providers share the
        same governor fairly and a failure in one does not stall the other."""
        queues = []
        for spec in jobs:
            job_id = spec["job_id"]
            job = self.store.get_job(job_id)
            if job is None:
                continue
            plan = self.store.plan_rows(job_id)
            units = [(r["seed_id"], r["ordinal"]) for r in plan]
            queues.append({"job_id": job_id, "source": spec.get("source", job.source),
                           "requests": spec.get("requests", {}), "units": units,
                           "outcome": JobOutcome(job_id=job_id, status="completed")})
            if job.status == "queued":
                self.store.set_job_status(job_id, "running")
        index = 0
        while any(q["units"] for q in queues):
            active = [q for q in queues if q["units"]]
            q = active[index % len(active)]
            index += 1
            seed_id, ordinal = q["units"].pop(0)
            unit = await self._run_unit(q["job_id"], seed_id, ordinal,
                                        q["requests"].get(seed_id, {}), q["source"])
            q["outcome"].units.append(unit)
            if unit.status == "failed":
                q["outcome"].status = "failed"
                q["outcome"].error = unit.detail
                q["units"] = []
                self.store.set_job_status(q["job_id"], "failed", error=unit.detail)
            elif unit.status in ("skipped", "cancelled"):
                q["outcome"].status = ("paused" if unit.status == "skipped"
                                       else "cancelled")
                q["units"] = []
        for q in queues:
            if q["outcome"].status == "completed":
                job = self.store.get_job(q["job_id"])
                try:
                    self.store.seal_seed(q["job_id"], "seed-0", job.generation)
                    self.store.set_job_status(q["job_id"], "completed")
                except Exception as exc:
                    q["outcome"].error = f"seal refused: {exc}"
        return [q["outcome"] for q in queues]
