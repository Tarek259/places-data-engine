"""Bilingual (Arabic RTL / English) local web workbench.

Loopback only (127.0.0.1), Host-header check, per-process CSRF token on
POSTs, dependency-light server-rendered pages + vanilla JS polling.
Architecture v1.8 candidate was React/TanStack; v1 deliberately ships a
dependency-light shell (see BUILD_REPORT.md) — same daemon/service as CLI.
"""
from __future__ import annotations

import html
import json
import secrets

from .table_ui import TABLE_CSS, TABLE_JS
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from .engine import JobEngine
from .export import export_rows, to_csv, to_json
from .models import BBox, JobSpec
from .policy import PolicyDenied, SOURCES
from . import web_designs

STRINGS = {
    "en": {"title": "Places Data Engine", "dashboard": "Dashboard",
           "new_job": "New job", "jobs": "Jobs", "results": "Results",
           "source": "Source", "category": "Category", "bbox": "BBox (S,W,N,E)",
           "start": "Start job", "search": "Search", "export_csv": "Export CSV",
           "export_json": "Export JSON", "places": "places stored",
           "status": "Status", "progress": "Progress", "actions": "Actions",
           "pause": "Pause", "resume": "Resume", "cancel": "Cancel",
           "name": "Name", "address": "Address", "phone": "Phone",
           "disabled": "disabled", "next": "Next page",
           "partial": "Partial", "tiles": "tiles", "per_second": "rows/s"},
    "ar": {"title": "محرك بيانات الأماكن", "dashboard": "لوحة التحكم",
           "new_job": "مهمة جديدة", "jobs": "المهام", "results": "النتائج",
           "source": "المصدر", "category": "الفئة", "bbox": "النطاق (جنوب،غرب،شمال،شرق)",
           "start": "ابدأ المهمة", "search": "بحث", "export_csv": "تصدير CSV",
           "export_json": "تصدير JSON", "places": "مكان محفوظ",
           "status": "الحالة", "progress": "التقدم", "actions": "إجراءات",
           "pause": "إيقاف مؤقت", "resume": "استئناف", "cancel": "إلغاء",
           "name": "الاسم", "address": "العنوان", "phone": "الهاتف",
           "disabled": "معطّل", "next": "الصفحة التالية",
           "partial": "جزئي", "tiles": "خلية", "per_second": "صف/ث"},
}

CSS = """body{font-family:system-ui,sans-serif;margin:2rem;background:#0f1115;color:#e8eaf0}
.num{unicode-bidi:plaintext;text-align:left}a{color:#7cc4ff}table{border-collapse:collapse;width:100%}td,th{border:1px solid #333;padding:.4rem}
input,select,button{padding:.45rem;margin:.2rem;background:#1a1e27;color:#e8eaf0;border:1px solid #444;border-radius:6px}
button{cursor:pointer}.card{background:#161a22;padding:1rem;border-radius:10px;margin:1rem 0}
.bar{background:#333;height:10px;border-radius:5px}.bar>i{display:block;background:#3fae6a;height:10px;border-radius:5px}.stats{display:block;color:#9aa3b2;font-size:.846rem;margin-top:.3rem;font-variant-numeric:tabular-nums}.err{color:#e8a3a3}.hint{color:#8a919c;font-size:.77rem;margin-top:.3rem;max-width:22rem}html{font-size:13px}body{font-family:system-ui,-apple-system,"SF Arabic","Segoe UI",sans-serif;letter-spacing:normal}:root{--lh-ar:1.65}[dir=rtl] body,[dir=rtl] td,[dir=rtl] th,[dir=rtl] p,[dir=rtl] li,[dir=rtl] h1,[dir=rtl] h2,[dir=rtl] h3{line-height:var(--lh-ar)}[dir=rtl] .chip .ord{opacity:1}"""


def error_span(j) -> str:
    """An error is a state in the row, never a modal."""
    if not j.error:
        return ""
    return ' <span class="err">' + html.escape(j.error) + "</span>"

def job_stats(j, s=None, now=None) -> str:
    """Honest progress: cells done, rows collected, rate, elapsed. No ETA."""
    from datetime import datetime, timezone

    rate = ""
    elapsed = ""
    try:
        started = datetime.fromisoformat(j.created_at)
        if started.tzinfo is None:
            started = started.replace(tzinfo=timezone.utc)
        end = now or datetime.now(timezone.utc)
        if j.status != "running" and j.updated_at:
            end = datetime.fromisoformat(j.updated_at)
            if end.tzinfo is None:
                end = end.replace(tzinfo=timezone.utc)
        seconds = max(0.0, (end - started).total_seconds())
        mins, secs = divmod(int(seconds), 60)
        elapsed = f"{mins}:{secs:02d}"
        if j.status == "running" and seconds > 2:
            rate = f"{j.completed_tiles / seconds:.1f}"
    except (TypeError, ValueError):
        pass
    words = s or {}
    parts = [f"{j.completed_tiles}/{j.total_tiles} " + words.get("tiles", "tiles"),
             f"{j.memberships} " + words.get("places", "places")]
    if rate:
        parts.append(rate + " " + words.get("per_second", "rows/s"))
    if elapsed and elapsed != "0:00":
        parts.append(elapsed)
    return " \u00b7 ".join(parts)

def status_label(status: str, s: dict) -> str:
    """Bilingual label for a status. Unlisted statuses show as stored."""
    return s.get(status, status)


def make_handler(engine: JobEngine, token: str):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):  # keep logs clean; no tokens/URLs logged
            pass

        def _lang(self, q):
            lang = q.get("lang", ["ar"])[0]
            return lang if lang in STRINGS else "ar"

        def _send(self, code, body, ctype="text/html; charset=utf-8", extra=None):
            data = body.encode("utf-8") if isinstance(body, str) else body
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def _guard(self) -> bool:
            host = (self.headers.get("Host") or "").split(":")[0]
            if host not in ("127.0.0.1", "localhost", "[::1]"):
                self._send(403, "forbidden host")
                return False
            return True

        def _page(self, lang, title, body):
            s = STRINGS[lang]
            direction = "rtl" if lang == "ar" else "ltr"
            other = "en" if lang == "ar" else "ar"
            return (f'<!doctype html><html lang="{lang}" dir="{direction}"><head>'
                    f'<meta charset="utf-8"><title>{html.escape(title)}</title>'
                    f'<style>{CSS}</style></head><body>'
                    f'<h1>{s["title"]}</h1><nav>'
                    f'<a href="/?lang={lang}">{s["dashboard"]}</a> | '
                    f'<a href="/jobs?lang={lang}">{s["jobs"]}</a> | '
                    f'<a href="/results?lang={lang}">{s["results"]}</a> | '
                    f'<a href="?lang={other}">{"English" if other=="en" else "العربية"}</a>'
                    f'</nav>{body}</body></html>')

        def do_GET(self):
            if not self._guard():
                return
            parsed = urlparse(self.path)
            q = parse_qs(parsed.query)
            lang, s = self._lang(q), STRINGS[self._lang(q)]
            store = engine.store
            design = q.get("design", [""])[0]
            if parsed.path == "/" and design in web_designs.RENDERERS:
                self._send(200, web_designs.render(
                    design, web_designs.dashboard_data(store), lang, token))
                return
            if parsed.path == "/":
                options = "".join(
                    f'<option value="{d.source_id}"{" disabled" if not d.enabled else ""}>'
                    f'{html.escape(d.display_name)}'
                    f'{" (" + s["disabled"] + ")" if not d.enabled else ""}</option>'
                    for d in SOURCES.values())
                body = f"""<div class="card"><b>{store.count_places()}</b> {s["places"]}
                · {len(store.list_jobs())} {s["jobs"]}</div>
                <div class="card"><h2>{s["new_job"]}</h2>
                <form method="post" action="/jobs">
                <input type="hidden" name="csrf" value="{token}">
                <input type="hidden" name="lang" value="{lang}">
                <label>{s["source"]} <select name="source">{options}</select></label>
                <label>{s["category"]} <input name="category" value="cafe" required></label>
                <label>{s["bbox"]} <input name="bbox" value="30.04,31.23,30.06,31.25" required></label>
                <button>{s["start"]}</button></form></div>"""
                self._send(200, self._page(lang, s["dashboard"], body))
            elif parsed.path == "/jobs":
                rows = "".join(
                    f'<tr><td>{j.id}</td><td>{j.source}</td><td>{html.escape(j.category)}</td>'
                    f'<td data-status="{store.display_status(j)}" '
                    f'data-stored="{j.status}">'
                    f'{html.escape(status_label(store.display_status(j), s))}</td>'
                    f'<td><div class="bar"><i style="width:{j.to_dict()["progress_pct"]}%"></i></div>'
                    f'<span class="stats">{job_stats(j, s)}</span>{error_span(j)}</td>'
                    f'<td>{self._actions(j, lang)}</td></tr>'
                    for j in store.list_jobs())
                body = (f'<div class="card"><h2>{s["jobs"]}</h2><table>'
                        f'<tr><th>ID</th><th>{s["source"]}</th><th>{s["category"]}</th>'
                        f'<th>{s["status"]}</th><th>{s["progress"]}</th><th>{s["actions"]}</th></tr>'
                        f'{rows}</table></div>'
                        '<script>setTimeout(()=>location.reload(),3000)</script>')
                self._send(200, self._page(lang, s["jobs"], body))
            elif parsed.path == "/results":
                query = q.get("q", [""])[0]
                cursor = q.get("cursor", [""])[0]
                result = store.search_places(query, cursor=cursor, limit=25)
                rows = "".join(
                    f'<tr><td><bdi>{html.escape(p["name"])}</bdi></td><td><bdi>{html.escape(p["category"])}</bdi></td>'
                    f'<td><bdi>{html.escape(p["address"])}</bdi></td>'
                    f'<td class="num"><bdi dir="ltr">{html.escape(p["phone"])}</bdi></td>'
                    f'<td class="num"><bdi dir="ltr">{p["lat"]:.5f},{p["lng"]:.5f}</bdi></td>'
                    f'<td class="num"><bdi dir="ltr">{html.escape(p["source_id"])}</bdi></td></tr>'
                    for p in result["places"])
                nxt = (f'<a href="/results?lang={lang}&q={html.escape(query)}'
                       f'&cursor={html.escape(result["next_cursor"])}">{s["next"]}</a>'
                       if result["next_cursor"] else "")
                body = f"""<div class="card"><h2>{s["results"]}</h2>
                <form><input type="hidden" name="lang" value="{lang}">
                <input name="q" value="{html.escape(query)}" placeholder="{s["search"]}">
                <button>{s["search"]}</button></form>
                <p><a href="/export?format=csv">{s["export_csv"]}</a> ·
                <a href="/export?format=json">{s["export_json"]}</a></p>
                <table id="results-table"><thead><tr><th>{s["name"]}</th><th>{s["category"]}</th>
                <th>{s["address"]}</th><th>{s["phone"]}</th><th>lat,lng</th><th>ID</th></tr></thead>
                <tbody>{rows}</tbody></table>{nxt}</div>
                <style>{TABLE_CSS}</style><script>{TABLE_JS}</script>"""
                self._send(200, self._page(lang, s["results"], body))
            elif parsed.path == "/export":
                fmt = q.get("format", ["csv"])[0]
                try:
                    rows = export_rows(store, engine.gate, q.get("job", [""])[0])
                    ids_raw = q.get("ids", [""])[0]
                    wanted = {i.strip() for i in ids_raw.split(",") if i.strip()}
                    if wanted:
                        rows = [r for r in rows if str(r.get("source_id", "")) in wanted]
                except PolicyDenied as exc:
                    self._send(403, str(exc)); return
                text = to_json(rows) if fmt == "json" else to_csv(rows)
                self._send(200, text,
                           "application/json" if fmt == "json" else "text/csv; charset=utf-8",
                           {"Content-Disposition": f'attachment; filename="places.{fmt}"'})
            elif parsed.path == "/api/jobs":
                payload = [dict(j.to_dict(), status_display=store.display_status(j))
                           for j in store.list_jobs()]
                self._send(200, json.dumps(payload, ensure_ascii=False),
                           "application/json")
            elif parsed.path == "/api/health":
                self._send(200, json.dumps({"ok": True,
                                            "places": store.count_places()}),
                           "application/json")
            else:
                self._send(404, "not found")

        def _actions(self, job, lang):
            s = STRINGS[lang]
            hints = {
                "pause": "Pausing keeps every place collected so far",
                "resume": "Resuming continues from the last finished cell",
                "cancel": "Cancelling ends the job for good",
            }
            buttons = "".join(
                f'<form method="post" action="/jobs/{job.id}/{act}" style="display:inline">'
                f'<input type="hidden" name="csrf" value="{token}">'
                f'<input type="hidden" name="lang" value="{lang}">'
                f'<button title="{hints[act]}">{s[act]}</button></form>'
                for act in ("pause", "resume", "cancel"))
            if job.status == "running":
                buttons += '<div class="hint">' + hints["pause"] + '</div>'
            return buttons

        def do_POST(self):
            if not self._guard():
                return
            length = int(self.headers.get("Content-Length") or 0)
            form = parse_qs(self.rfile.read(length).decode("utf-8"))
            if form.get("csrf", [""])[0] != token:
                self._send(403, "bad csrf token"); return
            lang = form.get("lang", ["ar"])[0]
            parsed = urlparse(self.path)
            try:
                if parsed.path == "/jobs":
                    spec = JobSpec(source=form["source"][0],
                                   category=form["category"][0],
                                   bbox=BBox.parse(form["bbox"][0]))
                    job = engine.create_job(spec)
                    engine.start_background(job.id)
                elif parsed.path.startswith("/jobs/"):
                    _, _, job_id, action = parsed.path.split("/", 3)
                    if action == "pause":
                        engine.pause_job(job_id)
                    elif action == "cancel":
                        engine.cancel_job(job_id)
                    elif action == "resume":
                        engine.resume_job(job_id, background=True)
                    else:
                        self._send(404, "not found"); return
                else:
                    self._send(404, "not found"); return
            except (PolicyDenied, ValueError, KeyError) as exc:
                self._send(400, f"error: {html.escape(str(exc))}"); return
            self.send_response(303)
            self.send_header("Location", f"/jobs?lang={lang}")
            self.end_headers()

    return Handler


def make_server(engine: JobEngine, port: int = 8765) -> ThreadingHTTPServer:
    """Loopback only — never a LAN bind."""
    return ThreadingHTTPServer(("127.0.0.1", port),
                               make_handler(engine, secrets.token_hex(16)))


def serve(engine: JobEngine, port: int = 8765) -> None:
    server = make_server(engine, port)
    print(f"Places Data Engine workbench: http://127.0.0.1:{port}/ (loopback only)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.shutdown()
