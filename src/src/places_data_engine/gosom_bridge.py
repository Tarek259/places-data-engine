"""Supervision of the isolated Gosom worker process.

The bridge owns the durable side: it validates every frame, commits each chunk
through Store.commit_chunk_v3 with the generation negotiated at handshake, and
ACKs only after COMMIT returns. A protocol violation is answered with nack and
the worker tree is killed, so a malformed frame can never reach the store.

The worker never sees the database. Failure travels on the control channel as
classified_error frames, because the writer and the runner's return value both
report success for a failed job (Phase 0 evidence).
"""
from __future__ import annotations

import os
import queue
import subprocess
import threading
import time
from dataclasses import dataclass, field

import json

from .models import PlaceObservation
from .provider_model import ProviderModelError, map_entry
from .protocol import (PROTOCOL, BridgeStats, CreditExhausted, FrameTooLarge,
                       Limits, MalformedFrame, ProtocolError, decode_frame,
                       encode_frame, validate_chunk)
from .store import (ChunkConflictError, CommitFenceError, PlanError, SealError,
                    Store)

RECORD_FIELDS = ("source", "source_id", "name", "category", "lat", "lng",
                 "address", "phone", "website", "opening_hours", "attribution")
REQUIRED_FIELDS = ("source_id", "name", "lat", "lng")


class BridgeError(RuntimeError):
    """Base class for bridge failures."""


class BridgeTimeout(BridgeError):
    """The worker went silent past the negotiated window."""


class WorkerExited(BridgeError):
    """The worker exited before end_of_work."""


@dataclass
class BridgeRun:
    stats: BridgeStats
    stderr_tail: str = ""
    frames: list[str] = field(default_factory=list)


def _map_records(records: list[dict], source: str, stats) -> list[tuple]:
    """Map raw worker records through the provider model.

    Only allow-listed fields survive; the count of dropped fields is reported.
    Structured hours are stored as canonical JSON text because the observation
    column is text. Aliases come back with the observation so the caller can
    record them after the commit.
    """
    out: list[tuple] = []
    for record in records:
        mapped = map_entry(record, source)
        stats.dropped += len(mapped.dropped)
        stats.missing += len(mapped.missing)
        fields = mapped.fields
        hours = fields.get("opening_hours", "")
        if isinstance(hours, (dict, list)):
            hours = json.dumps(hours, ensure_ascii=False, sort_keys=True,
                               separators=(",", ":"))
        observation = PlaceObservation(
            source=source, source_id=mapped.source_id,
            name=fields.get("name", ""), category=fields.get("category", ""),
            lat=fields["lat"], lng=fields["lng"],
            address=fields.get("address", ""), phone=fields.get("phone", ""),
            website=fields.get("website", ""), opening_hours=hours,
            attribution=fields.get("attribution", ""))
        out.append((observation, mapped.aliases))
    return out


class GosomBridge:
    """Runs one worker process for one job and commits what it streams."""

    def __init__(self, store: Store, worker_cmd: list[str], *,
                 limits: Limits | None = None, timeout_s: float = 30.0,
                 deadline_s: float = 900.0, env: dict | None = None):
        self.store = store
        self.worker_cmd = worker_cmd
        self.limits = limits or Limits()
        self.timeout_s = timeout_s
        self.deadline_s = deadline_s
        self.env = env

    # -- process plumbing -------------------------------------------------
    def _spawn(self) -> subprocess.Popen:
        env = dict(os.environ)
        if self.env:
            env.update(self.env)
        return subprocess.Popen(
            self.worker_cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, bufsize=0, env=env, start_new_session=True)

    def _pump(self, stream, sink: queue.Queue, cap: int) -> None:
        try:
            while True:
                line = stream.readline(cap + 1)
                if not line:
                    break
                sink.put(line)
        finally:
            sink.put(None)

    def _send(self, proc: subprocess.Popen, obj: dict) -> None:
        proc.stdin.write(encode_frame(obj))
        proc.stdin.flush()

    def _stop(self, proc: subprocess.Popen) -> None:
        """Terminate the whole process group, then reap."""
        try:
            os.killpg(os.getpgid(proc.pid), 15)
        except (ProcessLookupError, PermissionError):
            try:
                proc.terminate()
            except ProcessLookupError:
                pass
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(os.getpgid(proc.pid), 9)
            except (ProcessLookupError, PermissionError):
                proc.kill()
            proc.wait(timeout=5)

    # -- main loop --------------------------------------------------------
    def run(self, *, job_id: str, seed_id: str, request: dict) -> BridgeRun:
        job = self.store.get_job(job_id)
        if job is None:
            raise BridgeError(f"unknown job {job_id}")
        generation = job.generation
        stats = BridgeStats()
        frames: list[str] = []

        proc = self._spawn()
        out_q: queue.Queue = queue.Queue()
        err_q: queue.Queue = queue.Queue()
        threading.Thread(target=self._pump, args=(proc.stdout, out_q,
                                                  self.limits.max_frame_bytes),
                         daemon=True).start()
        threading.Thread(target=self._pump, args=(proc.stderr, err_q, 64 << 10),
                         daemon=True).start()

        deadline = time.monotonic() + self.deadline_s
        try:
            self._send(proc, {"type": "handshake", "protocol": PROTOCOL,
                              "job_id": job_id, "seed_id": seed_id,
                              "generation": generation,
                              "limits": self.limits.as_dict(),
                              "request": request})
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise BridgeTimeout("worker exceeded the run deadline")
                try:
                    raw = out_q.get(timeout=min(self.timeout_s, remaining))
                except queue.Empty:
                    raise BridgeTimeout(
                        f"no frame from worker within {self.timeout_s}s") from None
                if raw is None:
                    code = proc.poll()
                    if code is None:
                        try:
                            code = proc.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            code = None
                    stats.exit_code = code
                    raise WorkerExited(
                        f"worker exited (code {code}) before end_of_work")
                frame = decode_frame(raw, limits=self.limits)
                kind = frame["type"]
                frames.append(kind)

                if kind == "handshake_ack":
                    if frame.get("protocol") != PROTOCOL:
                        raise MalformedFrame(
                            f"worker protocol {frame.get('protocol')!r} "
                            f"!= {PROTOCOL!r}")
                elif kind == "chunk":
                    records = validate_chunk(frame, limits=self.limits)
                    mapped = _map_records(records, job.source, stats)
                    observations = [m[0] for m in mapped]
                    counts = self.store.commit_chunk_v3(
                        job_id, seed_id, str(frame["chunk_id"]),
                        int(frame["ordinal"]), observations, generation,
                        terminal=bool(frame.get("terminal", False)))
                    for observation, aliases in mapped:
                        recorded = self.store.record_aliases(
                            job.source, observation.source_id, aliases)
                        stats.aliases += recorded["recorded"]
                        stats.quarantined.extend(recorded["quarantined"])
                    stats.chunks += 1
                    stats.records += len(observations)
                    self._send(proc, {"type": "ack",
                                      "chunk_id": frame["chunk_id"],
                                      "counts": {k: v for k, v in counts.items()
                                                 if k != "replayed"}})
                elif kind == "classified_error":
                    stats.errors.append({"seed_id": frame.get("seed_id", seed_id),
                                         "ordinal": frame.get("ordinal"),
                                         "depth": frame.get("depth"),
                                         "job_id": frame.get("job_id"),
                                         "class": frame.get("class", "unknown"),
                                         "detail": str(frame.get("detail", ""))[:500]})
                elif kind == "heartbeat":
                    continue
                elif kind == "end_of_work":
                    break
                else:
                    self._send(proc, {"type": "nack", "chunk_id": frame.get("chunk_id"),
                                      "reason": f"unexpected frame type {kind!r}"})
                    raise MalformedFrame(f"unexpected frame type {kind!r}")
        except (MalformedFrame, FrameTooLarge, CreditExhausted) as exc:
            try:
                self._send(proc, {"type": "cancel"})
            except (BrokenPipeError, OSError):
                pass
            self._stop(proc)
            raise
        except BaseException:
            self._stop(proc)
            raise
        finally:
            if proc.poll() is None:
                self._stop(proc)

        stderr_tail = b""
        while True:
            chunk = err_q.get_nowait() if not err_q.empty() else None
            if chunk is None:
                break
            stderr_tail = (stderr_tail + chunk)[-(8 << 10):]

        stats.sealed = self._seal_if_complete(job_id, seed_id, generation)
        return BridgeRun(stats=stats, stderr_tail=stderr_tail.decode("utf-8", "replace"),
                         frames=frames)

    def _seal_if_complete(self, job_id: str, seed_id: str, generation: int) -> bool:
        planned = [r["ordinal"] for r in self.store.plan_rows(job_id)
                   if r["seed_id"] == seed_id]
        if planned and not all(self.store.has_completed_ordinal(job_id, o)
                               for o in planned):
            return False
        try:
            self.store.seal_seed(job_id, seed_id, generation)
            return True
        except (SealError, CommitFenceError):
            return False
