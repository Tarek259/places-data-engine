"""CLI — same application service as the web workbench."""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from .engine import JobEngine
from .export import export_rows, to_csv, to_json
from .models import BBox, JobSpec
from .policy import PolicyDenied, PolicyGate, SOURCES
from .store import Store

DEFAULT_DB = "places_data/app.sqlite"


def _engine(db: str) -> JobEngine:
    return JobEngine(Store(db))


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="places-data-engine")
    p.add_argument("--db", default=DEFAULT_DB, help="SQLite workspace path")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init")
    sub.add_parser("sources")
    r = sub.add_parser("run"); r.add_argument("--source", default="osm_overpass")
    r.add_argument("--category", required=True)
    r.add_argument("--bbox", required=True, help="south,west,north,east")
    sub.add_parser("jobs")
    s = sub.add_parser("status"); s.add_argument("job_id")
    for name in ("pause", "resume", "cancel"):
        q = sub.add_parser(name); q.add_argument("job_id")
    sr = sub.add_parser("search"); sr.add_argument("query", nargs="?", default="")
    sr.add_argument("--category", default=""); sr.add_argument("--job", default="")
    sr.add_argument("--limit", type=int, default=20)
    e = sub.add_parser("export"); e.add_argument("--job", default="")
    e.add_argument("--format", choices=("csv", "json"), default="csv")
    e.add_argument("--out", required=True)
    w = sub.add_parser("serve"); w.add_argument("--port", type=int, default=8765)
    d = sub.add_parser("desktop", help="open the app in a native window (OS webview)")
    d.add_argument("--design", default="plain", choices=("plain", "a", "b", "c"))
    d.add_argument("--lang", default="ar", choices=("ar", "en"))
    d.add_argument("--check", action="store_true", help="print the URL and exit")
    args = p.parse_args(argv)

    try:
        if args.cmd == "sources":
            for d in SOURCES.values():
                state = "enabled" if d.enabled else f"disabled ({d.unavailable_reason})"
                print(f"{d.source_id}: {d.display_name} — {state}")
            return 0
        engine = _engine(args.db)
        store = engine.store
        if args.cmd == "init":
            print(f"workspace ready: {args.db} pragmas={store.pragmas()}")
        elif args.cmd == "run":
            spec = JobSpec(source=args.source, category=args.category,
                           bbox=BBox.parse(args.bbox))
            job = engine.create_job(spec)
            print(f"job {job.id} created ({job.total_tiles} tiles), running…")
            job = asyncio.run(engine.run_job(job.id))
            print(json.dumps(job.to_dict(), ensure_ascii=False, indent=2))
            return 0 if job.status == "completed" else 1
        elif args.cmd == "jobs":
            for job in store.list_jobs():
                shown = store.display_status(job)
                marker = "" if shown == job.status else f" (stored {job.status})"
                print(f"{job.id} {shown:11s} {job.source} {job.category} "
                      f"tiles {job.completed_tiles}/{job.total_tiles} "
                      f"places {job.memberships}{marker}")
        elif args.cmd == "status":
            job = store.get_job(args.job_id)
            if not job:
                print("unknown job", file=sys.stderr); return 1
            print(json.dumps(dict(job.to_dict(),
                                  status_display=store.display_status(job)),
                             ensure_ascii=False, indent=2))
        elif args.cmd == "pause":
            print(engine.pause_job(args.job_id).status)
        elif args.cmd == "cancel":
            print(engine.cancel_job(args.job_id).status)
        elif args.cmd == "resume":
            job = engine.resume_job(args.job_id, background=False)
            print(json.dumps(job.to_dict(), ensure_ascii=False, indent=2))
        elif args.cmd == "search":
            result = store.search_places(args.query, args.category, args.job,
                                         limit=args.limit)
            for place in result["places"]:
                print(f"{place['source_id']:14s} {place['name']} "
                      f"[{place['category']}] {place['lat']},{place['lng']}")
            print(f"-- {len(result['places'])} shown")
        elif args.cmd == "export":
            rows = export_rows(store, engine.gate, args.job)
            text = to_csv(rows) if args.format == "csv" else to_json(rows)
            Path(args.out).parent.mkdir(parents=True, exist_ok=True)
            Path(args.out).write_text(text, encoding="utf-8")
            print(f"exported {len(rows)} places -> {args.out}")
        elif args.cmd == "serve":
            from .web import serve
            serve(engine, port=args.port)
        elif args.cmd == "desktop":
            from .desktop import main as desktop_main
            return desktop_main(["--db", args.db, "--design", args.design,
                                 "--lang", args.lang] + (["--check"] if args.check else []))
        return 0
    except (PolicyDenied, ValueError, KeyError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
