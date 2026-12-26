"""Resource governor (promoted from the S07 spike, 25 PASS / 0 FAIL / 2 BLOCKED).

One governor, conservative profile from TECHNICAL_SPIKES S07 / Architecture
6.1: 4 global HTTP ops, max 2 per host, 1 browser page, 2 CPU-heavy slots,
128 MiB aggregate result-message budget (scaled down in tests), bounded
queues with byte accounting. Admission queues new work; it never auto-
cancels prior work. Fair admission across adapters (least-served first).
429 -> per-host cooldown; 403 -> stop that adapter/host. Pause and
simulated memory/disk pressure halt new admission and drain safely while a
reserved control/heartbeat slot stays available. All credits reconcile.
"""
import asyncio
import time
from dataclasses import dataclass, field


class AdmissionRejected(Exception):
    """Queue byte/item budget exceeded, or request can never be admitted."""


class AdapterStopped(Exception):
    """403 stop for this adapter/host; pending and future work rejected."""


@dataclass
class Profile:
    global_http: int = 4
    per_host_http: int = 2
    browser_pages: int = 1
    cpu_slots: int = 2
    result_budget_bytes: int = 128 * 1024 * 1024
    queue_byte_budget: int = 16 * 1024 * 1024
    queue_max_items: int = 256
    control_slots: int = 1  # reserved heartbeat/control capacity


@dataclass
class _Waiter:
    seq: int
    adapter: str
    host: str | None
    resources: dict
    est_bytes: int
    kind: str
    future: asyncio.Future
    enqueued_at: float


class Grant:
    """Idempotent credit handle; release exactly once effectively."""

    def __init__(self, gov, waiter):
        self._gov = gov
        self.adapter = waiter.adapter
        self.host = waiter.host
        self.resources = dict(waiter.resources)
        self.kind = waiter.kind
        self.granted_at = time.monotonic()
        self.wait_s = self.granted_at - waiter.enqueued_at
        self._released = False

    def release(self):
        if not self._released:
            self._released = True
            self._gov._release(self)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        self.release()


class Governor:
    def __init__(self, profile: Profile | None = None):
        self.p = profile or Profile()
        self.caps = {
            "http": self.p.global_http,
            "browser": self.p.browser_pages,
            "cpu": self.p.cpu_slots,
            "result_bytes": self.p.result_budget_bytes,
            "control": self.p.control_slots,
        }
        self.active = {k: 0 for k in self.caps}
        self.per_host_active: dict[str, int] = {}
        self.waiters: list[_Waiter] = []
        self.queue_bytes = 0
        self._seq = 0
        self.served: dict[str, int] = {}
        self.granted_total = {k: 0 for k in self.caps}
        self.released_total = {k: 0 for k in self.caps}
        self.rejected = 0
        self.paused = False
        self.pressure: set[str] = set()  # subset of {"memory", "disk"}
        self.cooldown_until: dict[str, float] = {}
        self.stopped: set[tuple[str, str]] = set()
        self.heartbeats = 0
        self._drain_event = asyncio.Event()
        self._drain_event.set()
        self._timers: list[asyncio.TimerHandle] = []

    # -- admission ------------------------------------------------------
    async def acquire(self, adapter, resources, host=None, est_bytes=0,
                      kind="work") -> Grant:
        for res, amt in resources.items():
            if amt > self.caps[res]:
                self.rejected += 1
                raise AdmissionRejected(f"{res} request {amt} > cap {self.caps[res]}")
        if host is not None and (adapter, host) in self.stopped:
            self.rejected += 1
            raise AdapterStopped(f"{adapter}@{host} stopped (403)")
        if kind != "control":
            if len(self.waiters) >= self.p.queue_max_items:
                self.rejected += 1
                raise AdmissionRejected("queue item budget exceeded")
            if self.queue_bytes + est_bytes > self.p.queue_byte_budget:
                self.rejected += 1
                raise AdmissionRejected("queue byte budget exceeded")
        self._seq += 1
        loop = asyncio.get_running_loop()
        w = _Waiter(self._seq, adapter, host, dict(resources), est_bytes,
                    kind, loop.create_future(), time.monotonic())
        self.waiters.append(w)
        if kind != "control":
            self.queue_bytes += est_bytes
        self._evaluate()
        try:
            return await w.future
        except asyncio.CancelledError:
            # Cancellation of queued work frees its queue-byte accounting.
            if w in self.waiters:
                self.waiters.remove(w)
                if kind != "control":
                    self.queue_bytes -= est_bytes
                self._evaluate()
            elif w.future.done() and not w.future.cancelled():
                # Granted concurrently with cancellation: return the credit.
                exc = w.future.exception()
                if exc is None:
                    w.future.result().release()
            raise

    # Convenience wrappers ------------------------------------------------
    def http(self, adapter, host, est_bytes=0):
        return _AcquireCtx(self, adapter, {"http": 1}, host, est_bytes)

    def browser(self, adapter):
        return _AcquireCtx(self, adapter, {"browser": 1})

    def cpu(self, adapter):
        return _AcquireCtx(self, adapter, {"cpu": 1})

    def result(self, adapter, nbytes):
        return _AcquireCtx(self, adapter, {"result_bytes": nbytes})

    async def heartbeat(self) -> float:
        """Reserved control path: bypasses pause/pressure admission halt."""
        t0 = time.monotonic()
        grant = await self.acquire("control", {"control": 1}, kind="control")
        self.heartbeats += 1
        grant.release()
        return time.monotonic() - t0

    # -- state changes ----------------------------------------------------
    def pause(self):
        self.paused = True

    def resume(self):
        self.paused = False
        self._evaluate()

    def set_pressure(self, kind: str, on: bool):
        if on:
            self.pressure.add(kind)
        else:
            self.pressure.discard(kind)
            self._evaluate()

    def report_status(self, adapter, host, status, retry_after_s=None):
        if status == 429:
            delay = retry_after_s if retry_after_s is not None else 1.0
            until = time.monotonic() + delay
            self.cooldown_until[host] = max(until, self.cooldown_until.get(host, 0))
            loop = asyncio.get_running_loop()
            self._timers.append(loop.call_later(delay + 0.01, self._evaluate))
        elif status == 403:
            self.stopped.add((adapter, host))
            for w in list(self.waiters):
                if w.adapter == adapter and w.host == host:
                    self.waiters.remove(w)
                    self.queue_bytes -= w.est_bytes
                    if not w.future.done():
                        w.future.set_exception(
                            AdapterStopped(f"{adapter}@{host} stopped (403)"))
            self._evaluate()

    async def drain(self, timeout=10.0):
        """Wait until no active (non-control) grants remain."""
        deadline = time.monotonic() + timeout
        while self._active_work() > 0:
            if time.monotonic() > deadline:
                raise TimeoutError("drain timed out")
            await asyncio.sleep(0.005)

    def _active_work(self):
        return sum(v for k, v in self.active.items() if k != "control")

    # -- internals --------------------------------------------------------
    def _eligible(self, w: _Waiter) -> bool:
        if w.kind != "control":
            if self.paused or self.pressure:
                return False
            if w.host is not None:
                if time.monotonic() < self.cooldown_until.get(w.host, 0):
                    return False
                if (w.adapter, w.host) in self.stopped:
                    return False
                if "http" in w.resources and \
                        self.per_host_active.get(w.host, 0) >= self.p.per_host_http:
                    return False
        return all(self.active[r] + amt <= self.caps[r]
                   for r, amt in w.resources.items())

    def _evaluate(self):
        # Fair: among eligible waiters pick least-served adapter, then FIFO.
        # Work-conserving: a waiter blocked by its host cap does not block
        # eligible work for other hosts/resources.
        while True:
            eligible = [w for w in self.waiters if self._eligible(w)]
            if not eligible:
                return
            eligible.sort(key=lambda w: (self.served.get(w.adapter, 0), w.seq))
            w = eligible[0]
            self.waiters.remove(w)
            if w.kind != "control":
                self.queue_bytes -= w.est_bytes
            for r, amt in w.resources.items():
                self.active[r] += amt
                self.granted_total[r] += amt
            if w.host is not None and "http" in w.resources:
                self.per_host_active[w.host] = \
                    self.per_host_active.get(w.host, 0) + 1
            self.served[w.adapter] = self.served.get(w.adapter, 0) + 1
            if not w.future.done():
                w.future.set_result(Grant(self, w))

    def _release(self, grant: Grant):
        for r, amt in grant.resources.items():
            self.active[r] -= amt
            self.released_total[r] += amt
        if grant.host is not None and "http" in grant.resources:
            self.per_host_active[grant.host] -= 1
        self._evaluate()

    # -- accounting -------------------------------------------------------
    def snapshot(self):
        return {
            "t": time.monotonic(),
            "active": dict(self.active),
            "per_host_active": dict(self.per_host_active),
            "queue_items": len(self.waiters),
            "queue_bytes": self.queue_bytes,
            "paused": self.paused,
            "pressure": sorted(self.pressure),
            "served": dict(self.served),
        }

    def reconcile(self):
        return {
            "active": dict(self.active),
            "per_host_active": dict(self.per_host_active),
            "queue_items": len(self.waiters),
            "queue_bytes": self.queue_bytes,
            "granted": dict(self.granted_total),
            "released": dict(self.released_total),
            "balanced": all(self.granted_total[k] == self.released_total[k]
                            for k in self.caps)
            and all(v == 0 for v in self.active.values())
            and self.queue_bytes == 0 and not self.waiters,
            "rejected": self.rejected,
            "heartbeats": self.heartbeats,
        }


class _AcquireCtx:
    def __init__(self, gov, adapter, resources, host=None, est_bytes=0):
        self._args = (adapter, resources, host, est_bytes)
        self._gov = gov
        self.grant = None

    async def __aenter__(self):
        adapter, resources, host, est = self._args
        self.grant = await self._gov.acquire(adapter, resources, host, est)
        return self.grant

    async def __aexit__(self, *exc):
        if self.grant is not None:
            self.grant.release()
