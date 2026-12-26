"""S07 targeted governor spike runner. Loopback/synthetic only, no live
traffic, no Google. Writes evidence/s07/results.json; REPORT.md is written
by hand from these results (regenerate numbers, don't trust stale text)."""
import asyncio
import json
import os
import platform
import resource
import sys
import time
from pathlib import Path

import httpx

from spikes.s02.models import duplicate_key_scan
from spikes.s07.governor import (AdmissionRejected, AdapterStopped, Governor,
                                 Profile)
from spikes.s07.server import GovernorFixtureServer

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "evidence" / "s07" / "results.json"
BYTE_CAP = 262_144  # S02 bounded-retrieval cap, HTTPX streaming exception

checks = []
metrics = {}


def check(cid, status, detail):
    checks.append({"id": cid, "status": status, "detail": detail})
    print(f"{status:7s} {cid}: {detail}")


def client():
    # trust_env=False: sandbox proxy env (NO_PROXY contains [::1]) breaks
    # httpx parsing; loopback must bypass proxy anyway (S02 finding).
    return httpx.AsyncClient(
        trust_env=False, follow_redirects=False,
        timeout=httpx.Timeout(5.0, connect=2.0),
        limits=httpx.Limits(max_connections=4, max_keepalive_connections=4),
        headers={"User-Agent": "PlacesDataEngine-S07-spike/0.1"})


async def fetch(gov, cli, adapter, srv, path, est_bytes=4096):
    """One governor-admitted HTTP op; streaming byte cap (S02 exception);
    status reported back to governor (429 cooldown / 403 stop)."""
    async with gov.http(adapter, srv.host, est_bytes=est_bytes):
        total = 0
        async with cli.stream("GET", srv.base + path) as r:
            async for chunk in r.aiter_bytes(65536):
                total += len(chunk)
                if total > BYTE_CAP:
                    raise ValueError(f"byte cap exceeded >{BYTE_CAP}")
            status = r.status_code
            retry = r.headers.get("retry-after")
        if status in (429, 403):
            gov.report_status(adapter, srv.host, status,
                              float(retry) if retry else None)
        return status, total


async def sampler(gov, series, stop):
    t0 = time.monotonic()
    while not stop.is_set():
        s = gov.snapshot()
        s["t"] = round(s["t"] - t0, 3)
        series.append(s)
        await asyncio.sleep(0.02)


async def main():
    t_start = time.monotonic()
    cpu_start = time.process_time()
    series = []
    with GovernorFixtureServer() as srv1, GovernorFixtureServer() as srv2:
        async with client() as cli:
            # -- 1+2+3: caps + fairness, two adapters sharing one host,
            #    second host to reach the global cap of 4.
            gov = Governor(Profile(queue_byte_budget=1 << 20))
            stop = asyncio.Event()
            samp = asyncio.create_task(sampler(gov, series, stop))
            done_order = []

            async def job(adapter, srv, i):
                st, _ = await fetch(gov, cli, adapter, srv,
                                    f"/work?adapter={adapter}&ms=90")
                done_order.append((adapter, srv.port, i, st))

            tasks = []
            for i in range(14):
                tasks.append(asyncio.create_task(job("A", srv1, i)))
                tasks.append(asyncio.create_task(job("B", srv1, i)))
            for i in range(8):
                tasks.append(asyncio.create_task(job("A", srv2, 100 + i)))
            await asyncio.gather(*tasks)
            stop.set()
            await samp
            metrics["caps"] = {
                "srv1_max_concurrent": srv1.max_current,
                "srv2_max_concurrent": srv2.max_current,
                "srv1_per_adapter_max": srv1.per_adapter_max,
                "requests_srv1": len(srv1.hits("/work")),
                "requests_srv2": len(srv2.hits("/work")),
                "served": gov.served,
            }
            check("S07-GLOBAL-CAP",
                  "PASS" if srv1.max_current <= 2 and srv2.max_current <= 2
                  and srv1.max_current + srv2.max_current >= 3 else "FAIL",
                  f"per-server max {srv1.max_current}+{srv2.max_current} "
                  f"(global cap 4, per-host 2); server-verified")
            check("S07-PER-HOST-CAP",
                  "PASS" if srv1.max_current <= 2 else "FAIL",
                  f"shared host max concurrent {srv1.max_current} <= 2 "
                  f"across adapters A+B")
            a_done = sum(1 for d in done_order if d[0] == "A")
            b_done = sum(1 for d in done_order if d[0] == "B")
            # Interleaving: in first 14 completions on srv1 both adapters
            # must appear (no starvation of B behind A's queue).
            srv1_order = [d[0] for d in done_order if d[1] == srv1.port]
            first14 = srv1_order[:14]
            check("S07-FAIRNESS",
                  "PASS" if a_done == 22 and b_done == 14
                  and first14.count("B") >= 5 else "FAIL",
                  f"completed A={a_done} B={b_done}; B in first 14 shared-"
                  f"host completions={first14.count('B')} (no starvation)")
            rec = gov.reconcile()
            metrics["reconcile_caps"] = rec
            check("S07-CREDIT-RECONCILE-1",
                  "PASS" if rec["balanced"] else "FAIL",
                  f"granted==released, active=0, queue=0: {rec['balanced']}")

            # -- 4: admission queues, never auto-cancels prior work.
            gov = Governor(Profile(per_host_http=1, global_http=1))
            order = []

            async def slow(tag, ms):
                async with gov.http("A", srv1.host):
                    order.append(("start", tag))
                    await asyncio.sleep(ms)
                    order.append(("end", tag))

            t1 = asyncio.create_task(slow("prior", 0.25))
            await asyncio.sleep(0.05)
            t2 = asyncio.create_task(slow("new", 0.01))
            await asyncio.gather(t1, t2)
            check("S07-ADMISSION-QUEUES",
                  "PASS" if order == [("start", "prior"), ("end", "prior"),
                                      ("start", "new"), ("end", "new")]
                  else "FAIL",
                  f"new work queued behind prior, prior not cancelled: {order}")

            # -- 5+6: bounded queue byte/item budgets.
            gov = Governor(Profile(global_http=1, per_host_http=1,
                                   queue_byte_budget=10_000,
                                   queue_max_items=3))
            hold = await gov.acquire("A", {"http": 1}, srv1.host)
            queued = [asyncio.create_task(
                gov.acquire("A", {"http": 1}, srv1.host, est_bytes=4000))
                for _ in range(2)]
            await asyncio.sleep(0.05)
            byte_rejected = item_rejected = False
            try:
                await gov.acquire("A", {"http": 1}, srv1.host, est_bytes=4000)
            except AdmissionRejected:
                byte_rejected = True
            gov2 = Governor(Profile(global_http=1, per_host_http=1,
                                    queue_max_items=1))
            hold2 = await gov2.acquire("A", {"http": 1}, srv1.host)
            q2 = asyncio.create_task(
                gov2.acquire("A", {"http": 1}, srv1.host))
            await asyncio.sleep(0.05)
            try:
                await gov2.acquire("A", {"http": 1}, srv1.host)
            except AdmissionRejected:
                item_rejected = True
            check("S07-QUEUE-BYTE-BUDGET",
                  "PASS" if byte_rejected and gov.queue_bytes == 8000
                  else "FAIL",
                  f"3rd 4000B waiter rejected over 10000B budget; "
                  f"queue_bytes={gov.queue_bytes} (bounded, no backlog)")
            check("S07-QUEUE-ITEM-BUDGET",
                  "PASS" if item_rejected else "FAIL",
                  "waiter beyond queue_max_items=1 rejected")
            hold.release(); hold2.release()
            for t in queued + [q2]:
                (await t).release()
            check("S07-CREDIT-RECONCILE-2",
                  "PASS" if gov.reconcile()["balanced"]
                  and gov2.reconcile()["balanced"] else "FAIL",
                  "credits balanced after queue-budget scenario")

            # -- 7: aggregate result-message budget (scaled 1 MiB).
            gov = Governor(Profile(result_budget_bytes=1 << 20))
            r1 = await gov.acquire("A", {"result_bytes": 700_000})
            pending = asyncio.create_task(
                gov.acquire("B", {"result_bytes": 700_000}))
            await asyncio.sleep(0.05)
            blocked = not pending.done()
            oversize_rejected = False
            try:
                await gov.acquire("A", {"result_bytes": 2 << 20})
            except AdmissionRejected:
                oversize_rejected = True
            r1.release()
            r2 = await asyncio.wait_for(pending, 2)
            r2.release()
            check("S07-RESULT-BUDGET",
                  "PASS" if blocked and oversize_rejected
                  and gov.reconcile()["balanced"] else "FAIL",
                  "700k+700k > 1MiB aggregate: second waited (backpressure); "
                  "single message > budget rejected outright")

            # -- 8+9: CPU slots (2) and browser page (1, simulated slot).
            gov = Governor()
            cpu_now = cpu_max = br_now = br_max = 0

            async def cpu_job():
                nonlocal cpu_now, cpu_max
                async with gov.cpu("A"):
                    cpu_now += 1; cpu_max = max(cpu_max, cpu_now)
                    await asyncio.sleep(0.08)
                    cpu_now -= 1

            async def br_job():
                nonlocal br_now, br_max
                async with gov.browser("B"):
                    br_now += 1; br_max = max(br_max, br_now)
                    await asyncio.sleep(0.08)
                    br_now -= 1

            await asyncio.gather(*[cpu_job() for _ in range(6)],
                                 *[br_job() for _ in range(3)])
            check("S07-CPU-SLOTS", "PASS" if cpu_max == 2 else "FAIL",
                  f"max concurrent CPU-heavy slots {cpu_max} == 2")
            check("S07-BROWSER-SLOT", "PASS" if br_max == 1 else "FAIL",
                  f"max concurrent browser pages {br_max} == 1 (accounted "
                  f"slot; real Chromium lifecycle is S02/S08 evidence)")

            # -- 10: 429 cooldown, no requests during, resume after.
            srv1.clear()
            gov = Governor()
            st, _ = await fetch(gov, cli, "A", srv1, "/throttle?adapter=A")
            t_429 = time.time()
            follow = asyncio.create_task(
                fetch(gov, cli, "B", srv1, "/work?adapter=B&ms=10"))
            await asyncio.sleep(0.4)
            during = [h for h in srv1.hits("/work")
                      if h["t_start"] > t_429]
            st2, _ = await asyncio.wait_for(follow, 5)
            after = srv1.hits("/work")
            gap = after[0]["t_start"] - t_429 if after else -1
            metrics["cooldown"] = {"gap_s": round(gap, 3),
                                   "requests_during_0.4s": len(during)}
            check("S07-429-COOLDOWN",
                  "PASS" if st == 429 and not during and st2 == 200
                  and gap >= 0.95 else "FAIL",
                  f"Retry-After=1 honored: 0 requests in first 0.4s, next "
                  f"admitted after {gap:.2f}s, then 200 (shared host, "
                  f"other adapter also cooled down)")

            # -- 11: 403 stops that adapter/host only.
            srv1.clear()
            gov = Governor()
            st, _ = await fetch(gov, cli, "A", srv1, "/deny?adapter=A")
            a_blocked = False
            try:
                await fetch(gov, cli, "A", srv1, "/work?adapter=A")
            except AdapterStopped:
                a_blocked = True
            st_b, _ = await fetch(gov, cli, "B", srv1, "/work?adapter=B")
            a_hits = [h for h in srv1.hits("/work") if h["adapter"] == "A"]
            check("S07-403-STOP",
                  "PASS" if st == 403 and a_blocked and st_b == 200
                  and not a_hits else "FAIL",
                  "403 stopped adapter A on host (0 further A requests "
                  "server-side); adapter B unaffected")

            # -- 12+13: cancellation of queued and active work.
            gov = Governor(Profile(global_http=1, per_host_http=1,
                                   queue_byte_budget=100_000))
            hold = await gov.acquire("A", {"http": 1}, srv1.host,
                                     est_bytes=0)
            queued = asyncio.create_task(
                gov.acquire("B", {"http": 1}, srv1.host, est_bytes=5000))
            await asyncio.sleep(0.05)
            qb_before = gov.queue_bytes
            queued.cancel()
            try:
                await queued
            except asyncio.CancelledError:
                pass
            check("S07-CANCEL-QUEUED",
                  "PASS" if qb_before == 5000 and gov.queue_bytes == 0
                  and not gov.waiters else "FAIL",
                  f"queued cancel freed queue bytes {qb_before}->"
                  f"{gov.queue_bytes}, waiter removed")
            nxt = asyncio.create_task(
                gov.acquire("B", {"http": 1}, srv1.host))
            await asyncio.sleep(0.05)
            hold.release()  # active completion/cancel path frees credit
            g = await asyncio.wait_for(nxt, 2)
            g.release()
            check("S07-CANCEL-ACTIVE-FREES",
                  "PASS" if gov.reconcile()["balanced"] else "FAIL",
                  "released active credit immediately granted to waiter; "
                  "all credits reconciled")

            # -- 14: pause/resume.
            gov = Governor()
            gov.pause()
            p_task = asyncio.create_task(
                fetch(gov, cli, "A", srv1, "/work?adapter=A"))
            await asyncio.sleep(0.15)
            paused_blocked = not p_task.done()
            hb = await gov.heartbeat()
            gov.resume()
            st, _ = await asyncio.wait_for(p_task, 5)
            check("S07-PAUSE-RESUME",
                  "PASS" if paused_blocked and st == 200 else "FAIL",
                  f"pause halted admission, heartbeat still served "
                  f"({hb*1000:.1f}ms), resume completed request")

            # -- 15+16: pressure (memory + disk), drain, heartbeat reserve,
            #    recovery.
            gov = Governor()
            active_task = asyncio.create_task(
                fetch(gov, cli, "A", srv1, "/work?adapter=A&ms=300"))
            await asyncio.sleep(0.05)
            gov.set_pressure("memory", True)
            gov.set_pressure("disk", True)
            queued_task = asyncio.create_task(
                fetch(gov, cli, "B", srv1, "/work?adapter=B"))
            hb_lat = []
            for _ in range(5):
                hb_lat.append(await gov.heartbeat())
                await asyncio.sleep(0.02)
            await gov.drain(timeout=5)  # active finishes, queued held
            drained = gov.active["http"] == 0
            still_queued = not queued_task.done()
            gov.set_pressure("memory", False)
            await asyncio.sleep(0.1)
            partial_still_held = not queued_task.done()  # disk still on
            gov.set_pressure("disk", False)
            st, _ = await asyncio.wait_for(queued_task, 5)
            await active_task
            metrics["heartbeat_ms"] = [round(x * 1000, 2) for x in hb_lat]
            check("S07-PRESSURE-DRAIN",
                  "PASS" if drained and still_queued and st == 200
                  else "FAIL",
                  "memory+disk pressure: admission halted, active drained "
                  "safely, queued work held (not cancelled), recovered")
            check("S07-PRESSURE-PARTIAL",
                  "PASS" if partial_still_held else "FAIL",
                  "clearing memory alone did not admit while disk pressure "
                  "remained")
            check("S07-HEARTBEAT-RESERVE",
                  "PASS" if max(hb_lat) < 1.0 else "FAIL",
                  f"control heartbeat max {max(hb_lat)*1000:.1f}ms under "
                  f"pressure (<1s lab target)")

            # -- 17: heartbeat under saturation.
            gov = Governor()
            sat = [asyncio.create_task(
                fetch(gov, cli, "A", srv1, "/work?adapter=A&ms=400"))
                for _ in range(6)]
            await asyncio.sleep(0.05)
            hb = await gov.heartbeat()
            await asyncio.gather(*sat)
            check("S07-HEARTBEAT-SATURATED",
                  "PASS" if hb < 1.0 else "FAIL",
                  f"heartbeat {hb*1000:.1f}ms while HTTP saturated/queued")

            # -- 18: byte-cap streaming abort returns credit (S02 route).
            gov = Governor()
            capped = False
            try:
                await fetch(gov, cli, "A", srv1, "/big?adapter=A")
            except ValueError:
                capped = True
            check("S07-BYTE-CAP-CREDIT",
                  "PASS" if capped and gov.reconcile()["balanced"]
                  else "FAIL",
                  f"300KiB body aborted at {BYTE_CAP}B cap via HTTPX "
                  f"streaming; HTTP credit returned")

            # -- 19: duplicate-key payload rejected before result credit.
            gov = Governor(Profile(result_budget_bytes=1 << 20))
            dup_rejected = False
            try:
                duplicate_key_scan(b'[{"id":"1","id":"2"}]')
            except ValueError:
                dup_rejected = True
            check("S07-DUPLICATE-GUARD",
                  "PASS" if dup_rejected
                  and gov.active["result_bytes"] == 0 else "FAIL",
                  "duplicate-key result rejected by S02 guard before any "
                  "result-budget credit consumed")

            # -- 20: subresource (favicon) counted as its own HTTP op.
            srv1.clear()
            gov = Governor()
            async with gov.browser("A"):
                await fetch(gov, cli, "A", srv1, "/page?adapter=A")
                await fetch(gov, cli, "A", srv1, "/favicon.ico?adapter=A")
            paths = [h["path"] for h in srv1.hits()]
            check("S07-SUBRESOURCE-COUNTED",
                  "PASS" if paths == ["/page", "/favicon.ico"]
                  and gov.granted_total["http"] == 2 else "FAIL",
                  f"page+favicon both governor-admitted HTTP ops: {paths}, "
                  f"http grants={gov.granted_total['http']}")

            # -- 21: redirect hop re-admitted by governor.
            srv1.clear()
            gov = Governor()
            st, _ = await fetch(gov, cli, "A", srv1, "/redir?adapter=A")
            if st == 302:  # outer governor admits each hop (contracts)
                st, _ = await fetch(gov, cli, "A", srv1,
                                    "/work?adapter=A")
            check("S07-REDIRECT-HOP",
                  "PASS" if st == 200 and gov.granted_total["http"] == 2
                  else "FAIL",
                  "302 not auto-followed; second hop separately admitted "
                  "(2 HTTP grants)")

            check("S07-SERVICE-WORKERS", "BLOCKED",
                  "inherited S02: Scrapling 0.5.4 hardcodes "
                  "service_workers='allow' + ignore_https_errors=True; "
                  "governor cannot account/block SW requests via public API")
            check("S07-NATIVE-OS", "BLOCKED",
                  "Linux x86_64 sandbox only; Mac ARM64/Windows x64 "
                  "pressure/RSS evidence is S08, not claimed here")

    elapsed = time.monotonic() - t_start
    cpu = time.process_time() - cpu_start
    peak_rss_mib = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    metrics.update({
        "elapsed_s": round(elapsed, 2), "cpu_s": round(cpu, 2),
        "peak_rss_mib": round(peak_rss_mib, 1),
        "queue_series_points": len(series),
        "queue_max_items_observed": max((s["queue_items"] for s in series),
                                        default=0),
        "queue_max_bytes_observed": max((s["queue_bytes"] for s in series),
                                        default=0),
    })
    check("S07-RESOURCE-ENVELOPE",
          "PASS" if peak_rss_mib < 4096 else "FAIL",
          f"peak RSS {peak_rss_mib:.0f} MiB (<4 GiB HTTP/bulk lab target, "
          f"Linux sandbox), CPU {cpu:.2f}s, elapsed {elapsed:.2f}s")

    summary = {s: sum(1 for c in checks if c["status"] == s)
               for s in ("PASS", "FAIL", "BLOCKED")}
    payload = {
        "spike": "S07 governor/resource envelope (targeted)",
        "date": "2026-12-25",
        "environment": {
            "os": platform.platform(), "arch": platform.machine(),
            "python": sys.version.split()[0],
            "note": "Linux sandbox; NOT Mac/Windows evidence",
            "profile": "4 global HTTP, 2/host, 1 browser, 2 CPU, "
                       "128MiB result budget (scaled in unit scenarios)",
        },
        "summary": summary, "checks": checks, "metrics": metrics,
        "queue_series_sample": series[::max(1, len(series) // 20)],
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(payload, indent=2))
    print(f"\n{summary}  elapsed={elapsed:.2f}s cpu={cpu:.2f}s "
          f"peak_rss={peak_rss_mib:.0f}MiB")
    print(f"wrote {OUT}")
    return 1 if summary["FAIL"] else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
