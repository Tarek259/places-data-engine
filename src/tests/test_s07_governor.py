"""S07 governor unit tests (asyncio.run; no pytest-asyncio dependency)."""
import asyncio

import pytest

from spikes.s07.governor import (AdmissionRejected, AdapterStopped, Governor,
                                 Profile)


def run(coro):
    return asyncio.run(coro)


def test_per_host_cap_and_fairness():
    async def main():
        gov = Governor()
        now = peak = 0
        order = []

        async def job(adapter):
            nonlocal now, peak
            async with gov.http(adapter, "host1"):
                now += 1
                peak = max(peak, now)
                await asyncio.sleep(0.03)
                now -= 1
                order.append(adapter)

        await asyncio.gather(*[job(a) for a in ("A", "B") * 6])
        assert peak <= 2
        assert order.count("A") == order.count("B") == 6
        assert order[:6].count("B") >= 2  # B not starved behind A
        assert gov.reconcile()["balanced"]
    run(main())


def test_queue_byte_budget_rejects():
    async def main():
        gov = Governor(Profile(global_http=1, per_host_http=1,
                               queue_byte_budget=1000))
        hold = await gov.acquire("A", {"http": 1}, "h")
        q = asyncio.create_task(
            gov.acquire("A", {"http": 1}, "h", est_bytes=800))
        await asyncio.sleep(0.02)
        with pytest.raises(AdmissionRejected):
            await gov.acquire("A", {"http": 1}, "h", est_bytes=800)
        hold.release()
        (await q).release()
        assert gov.reconcile()["balanced"]
    run(main())


def test_403_stop_and_429_cooldown():
    async def main():
        gov = Governor()
        gov.report_status("A", "h", 403)
        with pytest.raises(AdapterStopped):
            await gov.acquire("A", {"http": 1}, "h")
        g = await gov.acquire("B", {"http": 1}, "h")  # other adapter ok
        g.release()

        gov2 = Governor()
        gov2.report_status("A", "h", 429, retry_after_s=0.25)
        task = asyncio.create_task(gov2.acquire("B", {"http": 1}, "h"))
        await asyncio.sleep(0.1)
        assert not task.done()  # cooldown holds shared host
        (await asyncio.wait_for(task, 2)).release()
        assert gov2.reconcile()["balanced"]
    run(main())


def test_cancel_queued_frees_bytes():
    async def main():
        gov = Governor(Profile(global_http=1, per_host_http=1))
        hold = await gov.acquire("A", {"http": 1}, "h")
        q = asyncio.create_task(
            gov.acquire("B", {"http": 1}, "h", est_bytes=500))
        await asyncio.sleep(0.02)
        assert gov.queue_bytes == 500
        q.cancel()
        with pytest.raises(asyncio.CancelledError):
            await q
        assert gov.queue_bytes == 0 and not gov.waiters
        hold.release()
        assert gov.reconcile()["balanced"]
    run(main())


def test_pause_pressure_heartbeat_reserve():
    async def main():
        gov = Governor()
        gov.set_pressure("memory", True)
        task = asyncio.create_task(gov.acquire("A", {"http": 1}, "h"))
        await asyncio.sleep(0.05)
        assert not task.done()
        assert await gov.heartbeat() < 1.0  # reserved control path
        gov.set_pressure("memory", False)
        (await asyncio.wait_for(task, 2)).release()

        gov.pause()
        task = asyncio.create_task(gov.acquire("A", {"cpu": 1}))
        await asyncio.sleep(0.05)
        assert not task.done()
        gov.resume()
        (await asyncio.wait_for(task, 2)).release()
        assert gov.reconcile()["balanced"]
    run(main())


def test_result_budget_and_slots():
    async def main():
        gov = Governor(Profile(result_budget_bytes=1000))
        r = await gov.acquire("A", {"result_bytes": 700})
        pending = asyncio.create_task(
            gov.acquire("B", {"result_bytes": 700}))
        await asyncio.sleep(0.05)
        assert not pending.done()
        with pytest.raises(AdmissionRejected):
            await gov.acquire("A", {"result_bytes": 2000})
        r.release()
        (await pending).release()

        peak = now = 0

        async def cpu_job():
            nonlocal peak, now
            async with gov.cpu("A"):
                now += 1
                peak = max(peak, now)
                await asyncio.sleep(0.03)
                now -= 1

        await asyncio.gather(*[cpu_job() for _ in range(5)])
        assert peak == 2
        assert gov.reconcile()["balanced"]
    run(main())


def test_admission_queues_not_cancels_prior():
    async def main():
        gov = Governor(Profile(global_http=1, per_host_http=1))
        order = []

        async def job(tag, ms):
            async with gov.http("A", "h"):
                order.append(("start", tag))
                await asyncio.sleep(ms)
                order.append(("end", tag))

        t1 = asyncio.create_task(job("prior", 0.15))
        await asyncio.sleep(0.02)
        t2 = asyncio.create_task(job("new", 0.01))
        await asyncio.gather(t1, t2)
        assert order == [("start", "prior"), ("end", "prior"),
                         ("start", "new"), ("end", "new")]
    run(main())
