"""Targeted S02 spike runner (Handoff v1.5 / ADR-02 / RUNTIME_CONTRACTS).

Loopback synthetic fixtures only. One command:
    uv run python -m spikes.s02.run_s02
Writes evidence/s02/results.json + evidence/s02/server_log.json
"""
import asyncio
import hashlib
import inspect
import json
import os
import statistics
import time
from pathlib import Path

import httpx

from . import fixtures, models
from .server import FixtureServer

REPO = Path(__file__).resolve().parents[2]
EVIDENCE = REPO / "evidence" / "s02"
CAP = 256 * 1024  # decompressed + raw byte cap for bounded routes
UA = "PlacesDataEngine-S02-Spike/0.1 (synthetic loopback fixture)"
CHECKS = []


def check(cid, route, status, detail, **metrics):
    CHECKS.append({"id": cid, "route": route, "status": status,
                   "detail": detail, "metrics": metrics})
    print(f"[{status}] {cid}: {detail}")


def chrome_processes():
    """PIDs whose cmdline references the Patchright Chromium install."""
    out = []
    for pid in os.listdir("/proc"):
        if not pid.isdigit() or int(pid) == os.getpid():
            continue
        try:
            cmd = Path(f"/proc/{pid}/cmdline").read_bytes().decode(errors="ignore")
            stat = Path(f"/proc/{pid}/stat").read_text().split()
            rss_kb = int(Path(f"/proc/{pid}/status").read_text()
                         .split("VmRSS:")[1].split()[0])
        except Exception:
            continue
        if "ms-playwright" in cmd and ("chrome" in cmd):
            out.append({"pid": int(pid), "rss_kb": rss_kb,
                        "cpu_ticks": int(stat[13]) + int(stat[14])})
    return out


def records_from_html(response):
    out = []
    for el in response.css(".place"):
        a = el.attrib
        out.append({
            "id": a["data-id"],
            "name": el.css(".name::text").get(),
            "lat": float(a["data-lat"]), "lon": float(a["data-lon"]),
            "rating": None if a["data-rating"] == "" else float(a["data-rating"]),
            "categories": a["data-categories"].split(","),
        })
    return out


def golden_ok(records):
    return hashlib.sha256(fixtures.canonical(records)).hexdigest() == fixtures.GOLDEN_HASH


# ---------------------------------------------------------------- static route
async def static_route(srv):
    from scrapling.fetchers import FetcherSession

    before = chrome_processes()
    async with FetcherSession(
            impersonate=None, stealthy_headers=False, retries=1,
            follow_redirects=False, verify=True, timeout=5,
            headers={"User-Agent": UA},
            selector_config={"adaptive": False}) as sess:
        # JSON golden + headers + single attempt
        srv.clear()
        t = time.monotonic()
        r = await sess.get(srv.base + "/places.json")
        dt = time.monotonic() - t
        recs = models.normalize(models.MSG_DECODER.decode(r.body))
        hits = srv.hits("/places.json")
        ok = r.status == 200 and golden_ok(recs) and len(hits) == 1 \
            and hits[0]["headers"].get("user-agent") == UA
        check("S02-STATIC-JSON", "scrapling-static", "PASS" if ok else "FAIL",
              f"status={r.status} bytes={len(r.body)} golden={golden_ok(recs)} "
              f"attempts={len(hits)} ua_honest={hits[0]['headers'].get('user-agent') == UA}",
              elapsed_s=round(dt, 3), bytes=len(r.body),
              observed_headers=hits[0]["headers"])

        # HTML golden via Selector
        r = await sess.get(srv.base + "/places.html")
        recs = records_from_html(r)
        check("S02-STATIC-HTML", "scrapling-static",
              "PASS" if r.status == 200 and golden_ok(recs) else "FAIL",
              f"status={r.status} records={len(recs)} golden={golden_ok(recs)}")

        # Redirect not followed (governor admits hops, session must not)
        srv.clear()
        r = await sess.get(srv.base + "/redirect/1")
        ok = r.status == 302 and len(srv.log) == 1
        check("S02-STATIC-REDIRECT", "scrapling-static", "PASS" if ok else "FAIL",
              f"status={r.status} location={r.headers.get('location')} "
              f"server_hits={[e['path'] for e in srv.log]}")

        # Deny / throttle classification, exactly one attempt each (retries=1)
        for path, want, cid in (("/deny", 403, "S02-STATIC-403"),
                                ("/throttle", 429, "S02-STATIC-429")):
            srv.clear()
            r = await sess.get(srv.base + path)
            ok = r.status == want and len(srv.hits(path)) == 1
            check(cid, "scrapling-static", "PASS" if ok else "FAIL",
                  f"status={r.status} attempts={len(srv.hits(path))} "
                  f"retry_after={r.headers.get('retry-after')}")

        # Gzip normal payload decodes to golden
        r = await sess.get(srv.base + "/gzip.json")
        recs = models.normalize(models.MSG_DECODER.decode(r.body))
        check("S02-STATIC-GZIP", "scrapling-static",
              "PASS" if golden_ok(recs) else "FAIL",
              f"status={r.status} decompressed_bytes={len(r.body)} golden={golden_ok(recs)}")

        # Byte caps: no max-bytes parameter exists in the pinned API, so the
        # full decompressed/oversized body is materialized. Honest BLOCKED.
        for path, cid in (("/gzip-bomb", "S02-STATIC-CAP-DECOMPRESSED"),
                          ("/oversized", "S02-STATIC-CAP-RAW")):
            r = await sess.get(srv.base + path)
            check(cid, "scrapling-static", "BLOCKED",
                  f"cap={CAP}B unenforceable: FetcherSession 0.5.4 exposes no "
                  f"max-bytes/streaming parameter; full body materialized "
                  f"({len(r.body)}B, status={r.status}). Bounded route must use "
                  f"the documented HTTPX streaming exception (see S02-HTTPX-*).",
                  body_bytes=len(r.body), cap_bytes=CAP)

        # Cancellation on slow-drip + session reuse afterwards
        task = asyncio.create_task(sess.get(srv.base + "/slow-drip"))
        await asyncio.sleep(0.6)
        task.cancel()
        try:
            await task
            cancelled = False
        except asyncio.CancelledError:
            cancelled = True
        r = await sess.get(srv.base + "/places.json")
        check("S02-STATIC-CANCEL-REUSE", "scrapling-static",
              "PASS" if cancelled and r.status == 200 else "FAIL",
              f"cancelled={cancelled} reuse_status={r.status}")

        # Finite deadline on slow-drip (outer governor deadline)
        t = time.monotonic()
        try:
            await asyncio.wait_for(sess.get(srv.base + "/slow-drip"), timeout=1.5)
            deadline_ok = False
        except (asyncio.TimeoutError, TimeoutError):
            deadline_ok = True
        check("S02-STATIC-DEADLINE", "scrapling-static",
              "PASS" if deadline_ok else "FAIL",
              f"outer deadline 1.5s enforced={deadline_ok} "
              f"elapsed={round(time.monotonic() - t, 2)}s")

    after = chrome_processes()
    check("S02-STATIC-NO-CHROMIUM", "scrapling-static",
          "PASS" if not before and not after else "FAIL",
          f"chromium processes before={len(before)} after={len(after)}")


# ----------------------------------------------------------------- httpx route
async def _httpx_capped(client, url, cap=CAP):
    """Incremental raw+decompressed budget; abort as soon as exceeded."""
    raw = dec = 0
    chunks = []
    async with client.stream("GET", url) as resp:
        status = resp.status_code
        async for chunk in resp.aiter_raw(chunk_size=65536):
            raw += len(chunk)
            if raw > cap:
                return status, raw, dec, None, "raw_cap"
        # aiter_raw consumed; decompressed counted via second pass below is
        # not possible on same stream, so callers use _httpx_capped_dec for
        # content-encoded bodies.
    return status, raw, dec, b"".join(chunks), None


async def _httpx_fetch_capped(client, url, cap=CAP):
    """Stream decoded bytes with incremental cap (httpx decodes gzip in
    aiter_bytes; raw wire bytes tracked via aiter_raw on a parallel request
    is avoided — instead we cap decoded here and raw in _httpx_capped)."""
    dec = 0
    chunks = []
    async with client.stream("GET", url) as resp:
        status = resp.status_code
        headers = dict(resp.headers)
        async for chunk in resp.aiter_bytes(chunk_size=65536):
            dec += len(chunk)
            if dec > cap:
                return status, headers, dec, None, "decompressed_cap"
            chunks.append(chunk)
    return status, headers, dec, b"".join(chunks), None


async def httpx_route(srv):
    limits = httpx.Limits(max_connections=4, max_keepalive_connections=4)
    timeout = httpx.Timeout(connect=2.0, read=5.0, write=2.0, pool=2.0)
    transport = httpx.AsyncHTTPTransport(retries=0, verify=True, limits=limits)
    async with httpx.AsyncClient(transport=transport, timeout=timeout,
                                 follow_redirects=False, trust_env=False,
                                 headers={"User-Agent": UA}) as client:
        # Golden JSON under cap
        status, _h, dec, body, err = await _httpx_fetch_capped(
            client, srv.base + "/places.json")
        recs = models.normalize(models.MSG_DECODER.decode(body)) if body else []
        check("S02-HTTPX-JSON", "httpx-exception",
              "PASS" if status == 200 and golden_ok(recs) and err is None else "FAIL",
              f"status={status} decoded_bytes={dec} golden={golden_ok(recs)}")

        # Redirect not followed, deny/throttle single attempt
        for path, want, cid in (("/redirect/1", 302, "S02-HTTPX-REDIRECT"),
                                ("/deny", 403, "S02-HTTPX-403"),
                                ("/throttle", 429, "S02-HTTPX-429")):
            srv.clear()
            resp = await client.get(srv.base + path)
            ok = resp.status_code == want and len(srv.hits(path)) == 1
            check(cid, "httpx-exception", "PASS" if ok else "FAIL",
                  f"status={resp.status_code} attempts={len(srv.hits(path))} "
                  f"retry_after={resp.headers.get('retry-after')}")

        # Decompressed cap aborts gzip bomb incrementally
        t = time.monotonic()
        status, _h, dec, body, err = await _httpx_fetch_capped(
            client, srv.base + "/gzip-bomb")
        check("S02-HTTPX-CAP-DECOMPRESSED", "httpx-exception",
              "PASS" if err == "decompressed_cap" and body is None else "FAIL",
              f"aborted incrementally at decoded>{CAP}B (counted {dec}B in 64KiB chunks) "
              f"elapsed={round(time.monotonic() - t, 2)}s; remainder never read")

        # Raw cap aborts oversized body
        status, raw, _d, _b, err = await _httpx_capped(client, srv.base + "/oversized")
        check("S02-HTTPX-CAP-RAW", "httpx-exception",
              "PASS" if err == "raw_cap" else "FAIL",
              f"aborted at raw>{CAP}B (counted {raw}B)")

        # Truncated body surfaces as error, not silent partial success
        try:
            await _httpx_fetch_capped(client, srv.base + "/truncated")
            trunc_ok, trunc_detail = False, "no error raised"
        except Exception as exc:
            trunc_ok, trunc_detail = True, f"{type(exc).__name__}: {exc}"
        check("S02-HTTPX-TRUNCATED", "httpx-exception",
              "PASS" if trunc_ok else "FAIL", trunc_detail)

        # Slow-drip: outer total deadline + cancellation, then reuse
        t = time.monotonic()
        try:
            async with asyncio.timeout(1.5):
                await _httpx_fetch_capped(client, srv.base + "/slow-drip",
                                          cap=10 * 1024 * 1024)
            deadline_ok = False
        except TimeoutError:
            deadline_ok = True
        task = asyncio.create_task(
            _httpx_fetch_capped(client, srv.base + "/slow-drip",
                                cap=10 * 1024 * 1024))
        await asyncio.sleep(0.5)
        task.cancel()
        try:
            await task
            cancelled = False
        except asyncio.CancelledError:
            cancelled = True
        status, _h, _d, body, _e = await _httpx_fetch_capped(
            client, srv.base + "/places.json")
        check("S02-HTTPX-DEADLINE-CANCEL", "httpx-exception",
              "PASS" if deadline_ok and cancelled and status == 200 else "FAIL",
              f"deadline_ok={deadline_ok} ({round(time.monotonic() - t, 2)}s) "
              f"cancelled={cancelled} reuse_status={status}")


# -------------------------------------------------------------- serialization
def serialization():
    valid = fixtures.json_payload()
    base = json.loads(valid)

    def variant(mut):
        rows = json.loads(valid)
        mut(rows)
        return json.dumps(rows).encode()

    corpus = [
        ("valid", valid, True),
        ("extra_field", variant(lambda r: r[0].update(extra=1)), False),
        ("missing_field", variant(lambda r: r[0].pop("name")), False),
        ("wrong_type_lat", variant(lambda r: r[0].update(lat="29.9")), False),
        ("bool_lat", variant(lambda r: r[0].update(lat=True)), False),
        ("lat_out_of_range", variant(lambda r: r[0].update(lat=91.0)), False),
        ("lon_out_of_range", variant(lambda r: r[0].update(lon=-181.0)), False),
        ("rating_wrong_type", variant(lambda r: r[0].update(rating="high")), False),
        ("categories_wrong_type", variant(lambda r: r[0].update(categories="cafe")), False),
        ("duplicate_key",
         b'[{"id":"a","id":"b","name":"x","lat":1,"lon":2,"rating":null,'
         b'"categories":[]}]', False),
        ("nan_literal",
         b'[{"id":"a","name":"x","lat":NaN,"lon":2,"rating":null,'
         b'"categories":[]}]', False),
        ("infinity_literal",
         b'[{"id":"a","name":"x","lat":Infinity,"lon":2,"rating":null,'
         b'"categories":[]}]', False),
        ("malformed", b'[{"id": ', False),
        ("top_level_object", b'{"id":"a"}', False),
        ("oversized_record_count",
         json.dumps(base * 500).encode(), True),  # valid shape; size cap is transport's job
    ]
    decoders = {
        "msgspec": lambda b: models.MSG_DECODER.decode(b),
        "pydantic": lambda b: models.PYD_ADAPTER.validate_json(b),
        "stdlib": models.decode_stdlib,
    }
    results = {}
    for name, fn in decoders.items():
        results[name] = {}
        for case, raw, expect_valid in corpus:
            try:
                recs = fn(raw)
                accepted = True
                norm_hash = hashlib.sha256(
                    fixtures.canonical(models.normalize(recs))).hexdigest() \
                    if case == "valid" else None
            except Exception as exc:
                accepted, norm_hash = False, None
                err = f"{type(exc).__name__}"
            results[name][case] = {"accepted": accepted,
                                   "expected_valid": expect_valid,
                                   "match": accepted == expect_valid,
                                   "normalized_hash": norm_hash}
    for name in decoders:
        mismatches = [c for c, r in results[name].items() if not r["match"]]
        check(f"S02-SER-{name.upper()}", "serialization",
              "PASS" if not mismatches else "FAIL",
              f"{len(corpus) - len(mismatches)}/{len(corpus)} corpus cases as expected"
              + (f"; mismatches={mismatches}" if mismatches else ""),
              corpus=results[name])
    hashes = {n: results[n]["valid"]["normalized_hash"] for n in decoders}
    check("S02-SER-HASH-EQUALITY", "serialization",
          "PASS" if len(set(hashes.values())) == 1
          and hashes["msgspec"] == fixtures.GOLDEN_HASH else "FAIL",
          f"normalized hashes={hashes} golden={fixtures.GOLDEN_HASH}")

    # Duplicate-key guard: raw msgspec/Pydantic accept duplicates (FAILs
    # above, kept on record); contract route is a bounded pre-scan.
    dup = next(raw for name, raw, _ in corpus if name == "duplicate_key")
    guard_ok = True
    for name, fn in decoders.items():
        try:
            models.duplicate_key_scan(dup)
            fn(dup)
            guard_ok = False
        except Exception:
            pass
    t = time.monotonic()
    for _ in range(200):
        models.duplicate_key_scan(valid)
    scan_rate = 200 / (time.monotonic() - t)
    check("S02-SER-DUPLICATE-GUARD", "serialization",
          "PASS" if guard_ok else "FAIL",
          "duplicate keys rejected for all decoders only with stdlib "
          f"pre-scan guard; guard alone={scan_rate:.0f} pages/s on "
          f"{len(valid)}B (second parse cost must be counted in any "
          "msgspec promotion math)",
          guard_pages_s=round(scan_rate, 1))

    # Throughput: identical bytes, warmup + 5 repeats x 200 iterations, median.
    bench = {}
    for name, fn in decoders.items():
        fn(valid)
        rates = []
        for _ in range(5):
            t = time.monotonic()
            for _ in range(200):
                fn(valid)
            rates.append(200 / (time.monotonic() - t))
        bench[name] = {"median_pages_s": round(statistics.median(rates), 1),
                       "runs_pages_s": [round(r, 1) for r in rates],
                       "payload_bytes": len(valid)}
    check("S02-SER-THROUGHPUT", "serialization", "PASS",
          "component-only decode+validate throughput on "
          f"{len(valid)}B payload (Linux sandbox, median of 5x200): " +
          ", ".join(f"{k}={v['median_pages_s']}/s" for k, v in bench.items()),
          bench=bench)


# ------------------------------------------------------------------- rendered
async def rendered_route(srv):
    from scrapling.fetchers import AsyncStealthySession

    sess = AsyncStealthySession(
        max_pages=1, headless=True, record_requests=False, load_dom=False,
        network_idle=False, google_search=False, solve_cloudflare=False,
        retries=1, timeout=30000, selector_config={"adaptive": False})
    samples = []
    stop = asyncio.Event()

    async def sampler():
        while not stop.is_set():
            procs = chrome_processes()
            if procs:
                samples.append({
                    "procs": len(procs),
                    "rss_mib": round(sum(p["rss_kb"] for p in procs) / 1024, 1),
                    "cpu_ticks": sum(p["cpu_ticks"] for p in procs)})
            await asyncio.sleep(0.05)

    srv.clear()
    task = asyncio.create_task(sampler())
    await sess.start()
    timings = []
    golden = []
    pool = []
    for i in range(3):  # 1 cold + 2 warm
        t = time.monotonic()
        r = await sess.fetch(srv.base + "/places-js.html", wait_selector=".place")
        timings.append(round(time.monotonic() - t, 3))
        golden.append(golden_ok(records_from_html(r)))
        pool.append(sess.get_pool_stats())
    await sess.close()
    stop.set()
    await task
    await asyncio.sleep(1.0)
    leaked = chrome_processes()
    peak_rss = max((s["rss_mib"] for s in samples), default=0)
    cpu_s = 0.0
    if len(samples) >= 2:
        cpu_s = round((samples[-1]["cpu_ticks"] - samples[0]["cpu_ticks"])
                      / os.sysconf("SC_CLK_TCK"), 2)
    hits = [e["path"] for e in srv.log]
    ua = srv.log[0]["headers"].get("user-agent") if srv.log else None
    check("S02-RENDERED-GOLDEN", "scrapling-rendered",
          "PASS" if all(golden) else "FAIL",
          f"cold={timings[0]}s warm={timings[1:]}s golden={golden} pool={pool}",
          timings_s=timings, pool_stats=pool, server_hits=hits,
          observed_user_agent=ua)
    check("S02-RENDERED-RESOURCES", "scrapling-rendered",
          "PASS" if samples else "FAIL",
          f"sampled process-tree peak RSS={peak_rss} MiB, sampled CPU={cpu_s}s, "
          f"samples={len(samples)} (summed RSS double-counts shared pages)",
          peak_rss_mib=peak_rss, cpu_s=cpu_s)
    check("S02-RENDERED-CLEANUP", "scrapling-rendered",
          "PASS" if not leaked else "FAIL",
          f"chromium processes after close+1s: {len(leaked)}")
    check("S02-RENDERED-ACCOUNTING", "scrapling-rendered", "PASS",
          f"server-observed requests={hits} (favicon is a real subresource "
          f"request the governor must count); UA is browser-default, not honest "
          f"custom identity — eligibility decision for owner/S01-style review "
          f"before any real source")


# --------------------------------------------------------------- API inventory
def api_inventory():
    from scrapling.fetchers import AsyncStealthySession, FetcherSession
    from scrapling.engines._browsers import _types

    def sig_params(fn):
        return {k: (None if v.default is inspect.Parameter.empty
                    else repr(v.default))
                for k, v in inspect.signature(fn).parameters.items()
                if k != "self"}

    inv = {
        "FetcherSession.__init__": sig_params(FetcherSession.__init__),
        "AsyncStealthySession.__init__": "kwargs: StealthSession TypedDict",
        "AsyncStealthySession.methods": sorted(
            m for m in dir(AsyncStealthySession) if not m.startswith("_")),
        "StealthSession.keys": sorted(_types.StealthSession.__annotations__),
        "StealthFetchParams.keys": sorted(_types.StealthFetchParams.__annotations__),
        "GetRequestParams.keys": sorted(_types.GetRequestParams.__annotations__),
    }
    contract_gaps = {
        "service_workers": "NOT exposed; hardcoded 'allow' in "
                           "engines/_browsers/_base.py StealthySessionMixin "
                           "(also ignore_https_errors=True, geolocation+"
                           "notifications permissions granted by default)",
        "adaptive": "no session parameter, but selector_config={'adaptive': False} "
                    "enforces it at Selector level (also the default); verified "
                    "accepted by both session types in this run",
        "max_response_bytes": "NOT exposed on FetcherSession or fetch params; "
                              "no streaming API — caps unenforceable on static route",
        "routing/network_events": "no public route()/request-event API on "
                                  "AsyncStealthySession; record_requests + "
                                  "session.network exist but contract sets "
                                  "record_requests=False, so accounting must be "
                                  "server/governor-side",
        "error_classification": "no typed error taxonomy exposed; HTTP status on "
                                "Response, exceptions for transport failures",
    }
    check("S02-API-INVENTORY", "api-surface", "PASS",
          "pinned 0.5.4 surface inventoried from installed signatures/TypedDicts",
          inventory=inv)
    for item, finding in contract_gaps.items():
        status = "PASS" if item == "adaptive" else "BLOCKED"
        check(f"S02-API-GAP-{item.upper()}", "api-surface", status, finding)


async def main():
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    with FixtureServer() as srv:
        await static_route(srv)
        await httpx_route(srv)
        serialization()
        await rendered_route(srv)
        api_inventory()
        server_log = list(srv.log)
    summary = {s: sum(1 for c in CHECKS if c["status"] == s)
               for s in ("PASS", "FAIL", "BLOCKED")}
    out = {
        "spike": "S02 targeted (Handoff v1.5 / ADR-02 / RUNTIME_CONTRACTS)",
        "environment": "Linux x86_64 sandbox only — NOT Mac/Windows evidence",
        "golden_hash": fixtures.GOLDEN_HASH,
        "fixture_json_bytes": len(fixtures.json_payload()),
        "cap_bytes": CAP,
        "summary": summary,
        "checks": CHECKS,
    }
    (EVIDENCE / "results.json").write_text(json.dumps(out, indent=2, ensure_ascii=False))
    (EVIDENCE / "server_log.json").write_text(
        json.dumps(server_log, indent=2, ensure_ascii=False))
    print(f"\nSummary: {summary}")
    print(f"Wrote {EVIDENCE / 'results.json'}")


if __name__ == "__main__":
    asyncio.run(main())
