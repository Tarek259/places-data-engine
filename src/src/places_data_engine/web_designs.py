"""Three dashboard directions, server-rendered and self-contained.

Design exploration for the owner to choose from. Each renderer returns one
full HTML page. No build step, no CDN, no webfonts: everything is inline and
the font stacks resolve to locally installed families, so the pages work
offline.

Rules applied in all three:
  - Logical CSS properties only (margin-inline-start, inset-inline-end, ...),
    so the Arabic page mirrors from dir="rtl" instead of a second stylesheet.
  - Numbers, ids, phone numbers and codes stay LTR (dir="ltr",
    unicode-bidi:plaintext); progress grows from the inline start.
  - One loudest object per page, and each region has one loudest element.
  - Progress as counters ("3 of 5") next to the ordinal strip, never a bare
    percentage; state colour is consistent inside a page.
  - Density is explicit: 36px rows in the ledger, 44px+ touch targets on phones.
"""
from __future__ import annotations

import html

from .store import Store

STATE_WORDS = {
    "en": {"queued": "Queued", "running": "Running", "paused": "Paused",
           "cancelled": "Cancelled", "completed": "Completed",
           "failed": "Failed", "interrupted": "Interrupted", "partial": "Partial",
           "committed": "committed", "open": "open"},
    "ar": {"queued": "في الانتظار", "running": "قيد التشغيل", "paused": "موقوفة",
           "cancelled": "ملغاة", "completed": "مكتملة",
           "failed": "فاشلة", "interrupted": "منقطعة", "partial": "جزئي",
           "committed": "محسوم", "open": "مفتوح"},
}

L10N = {
    "en": {"product": "Places Data Engine", "dashboard": "Dashboard",
           "jobs": "Jobs", "results": "Results", "places": "places stored",
           "of": "of", "job": "Job", "jobs_n": "jobs", "source": "Source",
           "category": "Category", "state": "State", "progress": "Progress",
           "actions": "", "resume": "Resume", "pause": "Pause",
           "search": "Search places by name, address or phone",
           "needs_attention": "need attention", "stored_as": "stored",
           "attribution": "© OpenStreetMap contributors",
           "current": "Current job", "all_jobs": "All jobs",
           "open_ordinals": "open", "committed": "committed",
           "failed": "failed", "no_jobs": "No jobs yet", "other": "العربية",
           "error": "Last error", "subtitle": "Local workspace"},
    "ar": {"product": "محرك بيانات الأماكن", "dashboard": "لوحة التحكم",
           "jobs": "المهام", "results": "النتائج", "places": "مكان محفوظ",
           "of": "من", "job": "المهمة", "jobs_n": "مهام", "source": "المصدر",
           "category": "الفئة", "state": "الحالة", "progress": "التقدم",
           "actions": "", "resume": "استئناف", "pause": "إيقاف",
           "search": "ابحث بالاسم أو العنوان أو الهاتف",
           "needs_attention": "تحتاج انتباهًا", "stored_as": "المخزّنة",
           "attribution": "© مساهمو OpenStreetMap",
           "current": "المهمة الحالية", "all_jobs": "كل المهام",
           "open_ordinals": "مفتوح", "committed": "محسوم",
           "failed": "فاشل", "no_jobs": "لا مهام بعد", "other": "English",
           "error": "آخر خطأ", "subtitle": "مساحة عمل محلية"},
}

# Locally available families only. On macOS the first entries win (SF Arabic /
# SF Pro); on a bare Linux box the Noto and DejaVu fallbacks do.
FONT_AR = ('"SF Arabic", "Geeza Pro", "Noto Naskh Arabic UI", '
           '"Noto Naskh Arabic", "Segoe UI", Tahoma, sans-serif')
FONT_LAT = ('-apple-system, BlinkMacSystemFont, "SF Pro Text", "Helvetica Neue", '
            '"Segoe UI", system-ui, "DejaVu Sans", sans-serif')
FONT_MONO = '"SF Mono", ui-monospace, Menlo, "DejaVu Sans Mono", monospace'

BASE_CSS = """
*{box-sizing:border-box}
html,body{margin:0;padding:0}
body{font-family:var(--font);-webkit-font-smoothing:antialiased}
:lang(ar){line-height:1.8;letter-spacing:0}
a{text-decoration:none}
.num{font-variant-numeric:tabular-nums;unicode-bidi:plaintext;direction:ltr}
.bar{display:flex;align-items:center;gap:22px;min-height:58px}
.brand{font-weight:600;font-size:1.077rem}
.bar nav{display:flex;gap:20px;font-size:0.962rem}
.bar .lang{margin-inline-start:auto;font-size:0.885rem;padding:6px 12px;
 border-radius:999px;border:1px solid currentColor;opacity:.75}
.wrap{max-width:1180px;margin:0 auto;padding:0 24px 72px}
@media(max-width:640px){.wrap{padding:0 16px 64px}
 .bar{flex-wrap:wrap;min-height:0;padding-block:12px;gap:8px 14px}
 .bar .brand{white-space:nowrap}
 .bar nav{order:3;inline-size:100%;gap:18px;font-size:0.923rem}
 .bar .lang{margin-inline-start:auto}}
html{font-size:13px}body{font-family:system-ui,-apple-system,"SF Arabic","Segoe UI",sans-serif;letter-spacing:normal}:root{--lh-ar:1.65}[dir=rtl] body,[dir=rtl] td,[dir=rtl] th,[dir=rtl] p,[dir=rtl] li,[dir=rtl] h1,[dir=rtl] h2,[dir=rtl] h3{line-height:var(--lh-ar)}[dir=rtl] .chip .ord{opacity:1}"""


def _esc(value) -> str:
    return html.escape("" if value is None else str(value))


def _num(n: int) -> str:
    """Western digits with thousands separators, always LTR."""
    return f'{n:,}'


def dashboard_data(store: Store) -> dict:
    """Everything the three pages show, read once from the store."""
    jobs = []
    for job in store.list_jobs():
        ordinals = store.ordinal_states(job.id)
        jobs.append({
            "id": job.id, "source": job.source, "category": job.category,
            "status": store.display_status(job), "stored": job.status,
            "completed": job.completed_tiles, "total": job.total_tiles,
            "memberships": job.memberships, "error": job.error,
            "ordinals": ordinals,
            "n_committed": sum(1 for s in ordinals if s == "committed"),
            "n_failed": sum(1 for s in ordinals if s == "failed"),
            "n_open": sum(1 for s in ordinals if s == "open"),
        })
    attention = [j for j in jobs if j["status"] in ("partial", "failed", "interrupted")]
    focus = attention[0] if attention else (jobs[0] if jobs else None)
    return {"places": store.count_places(), "jobs": jobs,
            "attention": len(attention), "focus": focus}


def _shell(lang: str, title: str, css: str, body: str, design: str) -> str:
    direction = "rtl" if lang == "ar" else "ltr"
    other = "en" if lang == "ar" else "ar"
    font = FONT_AR if lang == "ar" else FONT_LAT
    return (
        f'<!doctype html><html lang="{lang}" dir="{direction}" data-design="{design}">'
        f'<head><meta charset="utf-8">'
        f'<meta name="viewport" content="width=device-width, initial-scale=1">'
        f'<title>{_esc(title)}</title><style>'
        f':root{{--font:{font};--mono:{FONT_MONO}}}'
        f'{BASE_CSS}{css}</style></head><body>{body}'
        f'</body></html>')


def _bar(lang: str, t: dict, design: str) -> str:
    return (f'<header class="bar"><span class="brand">{t["product"]}</span>'
            f'<nav><a aria-current="page" href="?design={design}&lang={lang}">'
            f'{t["dashboard"]}</a><a href="/jobs?lang={lang}">{t["jobs"]}</a>'
            f'<a href="/results?lang={lang}">{t["results"]}</a></nav>'
            f'<a class="lang" href="?design={design}&lang='
            f'{"en" if lang == "ar" else "ar"}">{t["other"]}</a></header>')


def _strip(ordinals: list[str], cls: str = "strip") -> str:
    cells = "".join(f'<i class="{cls}-c {s}"></i>' for s in ordinals)
    return f'<span class="{cls}" role="img">{cells}</span>'


def _action(job: dict, t: dict, token: str, lang: str) -> str:
    if job["status"] in ("partial", "failed", "interrupted", "paused"):
        act, label = "resume", t["resume"]
    elif job["status"] == "running":
        act, label = "pause", t["pause"]
    else:
        return ""
    return (f'<form method="post" action="/jobs/{_esc(job["id"])}/{act}">'
            f'<input type="hidden" name="csrf" value="{_esc(token)}">'
            f'<input type="hidden" name="lang" value="{_esc(lang)}">'
            f'<button type="submit">{label}</button></form>')


# --------------------------------------------------------------------------
# A. Ledger: the operations table is the page.
# --------------------------------------------------------------------------
LEDGER_CSS = """
body{background:#f7f8fa;color:#15181d;font-size:1.000rem}
.bar{background:#fff;border-block-end:1px solid #e6e9ee;padding-inline:24px;
 position:sticky;inset-block-start:0;z-index:5}
.bar nav a{color:#5b6472}.bar nav a[aria-current]{color:#15181d;font-weight:600}
.bar .lang{color:#3f4753}
.head{display:flex;align-items:flex-end;gap:40px;flex-wrap:wrap;
 padding-block:30px 22px}
.head h1{font-size:1.500rem;font-weight:650;margin:0;letter-spacing:normal}
.head .sub{font-size:0.923rem;color:#6b7280;margin-block-start:5px}
.head .kpis{display:flex;gap:34px;margin-inline-start:auto}
.kpi{display:flex;flex-direction:column;gap:1px;padding-inline-start:16px;
 border-inline-start:1px solid #e6e9ee}
.kpi:first-child{border-inline-start:0;padding-inline-start:0}
.kpi b{font-size:1.731rem;font-weight:600;letter-spacing:normal;line-height:1.2}
.kpi span{font-size:0.846rem;color:#6b7280}
table{width:100%;border-collapse:separate;border-spacing:0;background:#fff;
 border:1px solid #e6e9ee;border-radius:10px;overflow:hidden}
thead th{background:#fbfcfd}
th{font-size:0.846rem;font-weight:600;color:#6b7280;text-align:start;
 padding:10px 14px;border-block-end:1px solid #e6e9ee;white-space:nowrap}
td{padding:0 14px;height:46px;border-block-end:1px solid #eff1f4;
 vertical-align:middle}
tbody tr:last-child td{border-block-end:0}
tbody tr:hover{background:#fbfcfd}
tr.attn td:first-child{border-inline-start:3px solid #c98a1b}
.id{font-family:var(--mono);font-size:0.885rem;color:#3f4753}
.id.cat{font-family:var(--font);color:#8a919c;margin-inline-start:10px}
.sub2{font-size:0.846rem;color:#8a919c;margin-block-start:1px}
.note{white-space:nowrap}
.dot{display:inline-block;inline-size:7px;block-size:7px;border-radius:50%;
 margin-inline-end:7px;vertical-align:1px}
.s-completed{background:#1f9d63}.s-partial{background:#c98a1b}
.s-failed,.s-interrupted{background:#cf3f43}.s-paused{background:#8a919c}
.s-running{background:#2563c9}.s-queued,.s-cancelled{background:#c2c7cf}
.strip{display:inline-flex;gap:2px;vertical-align:middle}
.strip-c{inline-size:9px;block-size:9px;border-radius:2px;background:#eceef1;
 border:1px solid #dcdfe4;display:inline-block}
.strip-c.committed{background:#1f9d63;border-color:#1f9d63}
.strip-c.failed{background:#cf3f43;border-color:#cf3f43}
.count{font-size:0.846rem;color:#4a5260;margin-inline-start:10px}
td.n{text-align:end;font-size:0.923rem}
td form{display:inline;margin:0}
button{font:inherit;font-size:0.846rem;padding:5px 11px;border-radius:6px;
 border:1px solid #d3d8df;background:#fff;color:#15181d;cursor:pointer;
 min-height:28px}
button:hover{border-color:#9aa3af;background:#fbfcfd}
.empty{padding:34px;background:#fff;border:1px dashed #d3d8df;border-radius:10px;
 color:#6b7280;text-align:center}
.foot{margin-block-start:16px;font-size:0.846rem;color:#8a919c}
.col-src{inline-size:132px}.col-state{inline-size:214px}
.list{display:none}
.list .item{background:#fff;border:1px solid #e6e9ee;border-radius:10px;
 padding:12px 14px;margin-block-end:8px}
.list .l1{display:flex;align-items:center;gap:10px;font-size:0.923rem}
.list .l1 .id{font-size:0.846rem;margin-inline-start:8px}
.list .l2{display:flex;align-items:center;gap:10px;margin-block-start:8px;
 font-size:0.846rem;color:#4a5260;flex-wrap:wrap}
.list .l2 form{margin-inline-start:auto}
.col-places{inline-size:110px}.col-act{inline-size:104px}
@media(max-width:760px){
 table{display:none}.list{display:block}
 .col-src,.col-state .note{display:none}
 .head{padding-block:20px 14px;gap:18px}.head .kpis{margin-inline-start:0}
 td{height:48px}button{min-height:34px}
 thead th{position:static}
}
html{font-size:13px}body{font-family:system-ui,-apple-system,"SF Arabic","Segoe UI",sans-serif;letter-spacing:normal}:root{--lh-ar:1.65}[dir=rtl] body,[dir=rtl] td,[dir=rtl] th,[dir=rtl] p,[dir=rtl] li,[dir=rtl] h1,[dir=rtl] h2,[dir=rtl] h3{line-height:var(--lh-ar)}[dir=rtl] .chip .ord{opacity:1}"""


def render_ledger(data: dict, lang: str, token: str) -> str:
    t, s = L10N[lang], STATE_WORDS[lang]
    rows = ""
    items = ""
    for j in data["jobs"]:
        note = (f'<span class="note sub2">({t["stored_as"]} {s[j["stored"]]})</span>'
                if j["status"] != j["stored"] else "")
        attn = ' class="attn"' if j["status"] in ("partial", "failed", "interrupted") else ""
        rows += (
            f'<tr{attn}><td><span class="id num">{_esc(j["id"])}</span>'
            f'<span class="id cat">{_esc(j["category"])}</span></td>'
            f'<td class="col-src"><span class="sub2">{_esc(j["source"])}</span></td>'
            f'<td class="col-state"><span class="dot s-{j["status"]}"></span>'
            f'{s[j["status"]]} {note}</td>'
            f'<td>{_strip(j["ordinals"])}'
            f'<span class="count num">{j["n_committed"]} {t["of"]} {j["total"]}</span></td>'
            f'<td class="n num col-places">{_num(j["memberships"])}</td>'
            f'<td class="col-act">{_action(j, t, token, lang)}</td></tr>')
        items += (
            f'<div class="item"><div class="l1"><span class="dot s-{j["status"]}"></span>'
            f'{s[j["status"]]}<span class="id num">{_esc(j["id"])}</span></div>'
            f'<div class="l2">{_strip(j["ordinals"])}'
            f'<span class="num">{j["n_committed"]} {t["of"]} {j["total"]}</span>'
            f'<span class="num">· {_num(j["memberships"])} {t["places"]}</span>'
            f'{_action(j, t, token, lang)}</div></div>')
    if not rows:
        rows = f'<tr><td colspan="6" class="empty">{t["no_jobs"]}</td></tr>'
    body = f"""{_bar(lang, t, "a")}
<div class="wrap">
  <div class="head">
    <div><h1>{t["dashboard"]}</h1>
      <div class="sub">{len(data["jobs"])} {t["jobs_n"]} · {_num(data["places"])} {t["places"]}</div></div>
    <div class="kpis">
      <div class="kpi"><b class="num">{_num(data["places"])}</b><span>{t["places"]}</span></div>
      <div class="kpi"><b class="num">{len(data["jobs"])}</b><span>{t["jobs_n"]}</span></div>
      <div class="kpi"><b class="num">{data["attention"]}</b><span>{t["needs_attention"]}</span></div>
    </div>
  </div>
  <table><thead><tr><th>{t["job"]}</th><th class="col-src">{t["source"]}</th>
  <th class="col-state">{t["state"]}</th><th>{t["progress"]}</th>
  <th class="n col-places">{t["places"]}</th><th class="col-act"></th></tr></thead>
  <tbody>{rows}</tbody></table>
  <div class="list">{items}</div>
  <div class="foot">{t["attribution"]}</div>
</div>"""
    return _shell(lang, t["product"], LEDGER_CSS, body, "a")


# --------------------------------------------------------------------------
# B. Control room: the focused job and its ordinal map are the page.
# --------------------------------------------------------------------------
ROOM_CSS = """
body{background:#0a0c11;color:#e9ecf2;font-size:1.000rem}
.bar{background:#0d1017;border-block-end:1px solid #1c212b;padding-inline:24px}
.bar nav a{color:#8b95a5}.bar nav a[aria-current]{color:#e9ecf2;font-weight:600}
.bar .lang{color:#9aa3b2;border-color:#2a313d}
.head{padding-block:26px 18px}
.head h1{font-size:1.346rem;font-weight:600;margin:0}
.head .sub{font-size:0.885rem;color:#7b8494;margin-block-start:4px}
.grid{display:grid;grid-template-columns:minmax(0,1fr) 300px;gap:18px;
 align-items:start}
@media(max-width:900px){.grid{grid-template-columns:minmax(0,1fr)}}
.panel{background:#0e1219;border:1px solid #1e2531;border-radius:14px;
 padding:22px 24px 24px}
.panel .topline{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
.label{font-size:0.846rem;color:#7b8494;text-transform:none}
.chip{font-size:0.846rem;padding:3px 10px;border-radius:6px;border:1px solid #232b38;
 color:#9aa3b2;background:#111722}
.state{font-size:0.846rem;padding:4px 11px;border-radius:999px;border:1px solid #2b3240}
.state.partial{color:#f0b429;border-color:#4a3a12;background:#1c1708}
.state.failed,.state.interrupted{color:#ff8487;border-color:#4a1f22;background:#1d1012}
.state.completed{color:#4ade80;border-color:#16351f;background:#0d1c12}
.state.running{color:#7cc4ff;border-color:#1b3550;background:#0c1723}
.state.paused,.state.queued{color:#9aa3b2;border-color:#2b3240}
.figure{display:flex;align-items:baseline;gap:10px;margin-block:20px 4px}
.figure .big{font-size:3.154rem;font-weight:600;letter-spacing:normal;line-height:1}
.figure .unit{font-size:0.923rem;color:#8b95a5}
.map{display:flex;flex-wrap:wrap;gap:7px;margin-block:16px 0}
.map-c{inline-size:40px;block-size:40px;border-radius:7px;background:#141a24;
 border:1px solid #232b38;display:block}
.map-c.committed{background:#123f29;border-color:#1d6b45}
.map-c.failed{background:#481619;border-color:#7a2a2d}
.counters i{inline-size:8px;block-size:8px;border-radius:2px;display:inline-block;
 margin-inline-end:6px;vertical-align:1px}
.counters{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:14px;
 margin-block-start:22px;padding-block-start:18px;border-block-start:1px solid #1a212c}
.counters div{display:flex;flex-direction:column;gap:2px}
.counters b{font-size:1.731rem;font-weight:600;line-height:1.15}
.counters span{font-size:0.846rem;color:#7b8494}
.err{margin-block-start:16px;font-size:0.846rem;color:#ff8487;font-family:var(--mono)}
.err span{color:#7b8494;font-family:var(--font);margin-inline-end:8px}
.act{margin-block-start:20px}
button{font:inherit;font-size:0.885rem;padding:8px 16px;border-radius:8px;
 border:1px solid #2f6b4a;background:#12331f;color:#b7f5cf;cursor:pointer;
 min-height:36px}
button:hover{background:#16402a}
.rail h2{margin:0 0 10px;font-size:0.846rem;color:#7b8494;font-weight:600}
.rail{display:flex;flex-direction:column;gap:6px}
.row{display:flex;align-items:center;gap:10px;padding:10px 12px;border-radius:9px;
 background:#0e1219;border:1px solid #1c222d;color:#e9ecf2}
.row[aria-current]{border-color:#2f6b4a;background:#0f1a14}
.row .id{font-family:var(--mono);font-size:0.846rem;color:#9aa3b2}
.row .meta{margin-inline-start:auto;font-size:0.846rem;color:#7b8494}
.dot{inline-size:7px;block-size:7px;border-radius:50%;display:inline-block;flex:none}
.s-completed{background:#35c48b}.s-partial{background:#f0b429}
.s-failed,.s-interrupted{background:#ff5f63}.s-paused,.s-queued,.s-cancelled{background:#5b6472}
.s-running{background:#7cc4ff}
.foot{margin-block-start:18px;font-size:0.846rem;color:#5b6472}
@media(max-width:900px){.figure .big{font-size:2.846rem}.map-c{inline-size:26px;block-size:26px}
 .counters{grid-template-columns:repeat(2,minmax(0,1fr))}}
html{font-size:13px}body{font-family:system-ui,-apple-system,"SF Arabic","Segoe UI",sans-serif;letter-spacing:normal}:root{--lh-ar:1.65}[dir=rtl] body,[dir=rtl] td,[dir=rtl] th,[dir=rtl] p,[dir=rtl] li,[dir=rtl] h1,[dir=rtl] h2,[dir=rtl] h3{line-height:var(--lh-ar)}[dir=rtl] .chip .ord{opacity:1}"""


def render_room(data: dict, lang: str, token: str) -> str:
    t, s = L10N[lang], STATE_WORDS[lang]
    focus = data["focus"]
    main = f'<section class="panel"><span class="label">{t["no_jobs"]}</span></section>'
    if focus:
        err = (f'<div class="err"><span>{t["error"]}</span>{_esc(focus["error"])}</div>'
               if focus["error"] else "")
        main = f"""
  <section class="panel">
    <div class="topline">
      <span class="label">{t["current"]}</span>
      <span class="state {focus["status"]}">{s[focus["status"]]}</span>
      <span class="chip num">{_esc(focus["id"])}</span>
      <span class="chip num">{_esc(focus["source"])} · {_esc(focus["category"])}</span>
    </div>
    <div class="figure"><span class="big num">{_num(focus["memberships"])}</span>
      <span class="unit">{t["places"]}</span></div>
    <div class="map">{_strip(focus["ordinals"], "map")}</div>
    <div class="counters">
      <div><b class="num">{focus["n_committed"]}</b>
        <span><i style="background:#1d6b45"></i>{t["committed"]}</span></div>
      <div><b class="num">{focus["n_open"]}</b>
        <span><i style="background:#232b38"></i>{t["open_ordinals"]}</span></div>
      <div><b class="num">{focus["n_failed"]}</b>
        <span><i style="background:#7a2a2d"></i>{t["failed"]}</span></div>
      <div><b class="num">{focus["n_committed"]} {t["of"]} {focus["total"]}</b>
      <span>{t["progress"]}</span></div>
    </div>
    {err}
    <div class="act">{_action(focus, t, token, lang)}</div>
  </section>"""
    rail = "".join(
        f'<a class="row" {"aria-current" if focus and j["id"] == focus["id"] else ""} '
        f'href="?design=b&lang={lang}"><span class="dot s-{j["status"]}"></span>'
        f'<span class="id num">{_esc(j["id"])}</span>'
        f'<span class="meta num">{j["n_committed"]}/{j["total"]} · {_num(j["memberships"])}</span></a>'
        for j in data["jobs"])
    body = f"""{_bar(lang, t, "b")}
<div class="wrap">
  <div class="head"><h1>{t["dashboard"]}</h1>
    <div class="sub">{len(data["jobs"])} {t["jobs_n"]} · {data["attention"]} {t["needs_attention"]}</div></div>
  <div class="grid">{main}
    <aside class="rail"><h2>{t["all_jobs"]} · {len(data["jobs"])}</h2>{rail}</aside>
  </div>
  <div class="foot">{t["attribution"]}</div>
</div>"""
    return _shell(lang, t["product"], ROOM_CSS, body, "b")


# --------------------------------------------------------------------------
# C. Catalogue: the stored data and the search box are the page.
# --------------------------------------------------------------------------
CATALOGUE_CSS = """
body{background:#faf8f4;color:#191714;font-size:1.077rem}
.bar{background:transparent}
.bar .brand{color:#6b645b}
.bar nav a{color:#6b645b}.bar nav a[aria-current]{color:#191714;font-weight:600}
.bar .lang{color:#6b645b;border-color:#e0d9cd}
.hero{padding-block:46px 30px;display:flex;flex-direction:column;gap:6px}
.hero .big{font-size:clamp(56px,8vw,92px);line-height:1;font-weight:600;
 letter-spacing:normal}
:lang(ar) .hero .big{letter-spacing:0;line-height:1.1}
.hero .unit{font-size:1.077rem;color:#6b645b}
.hero .unit b{color:#191714;font-weight:600}
form.search{display:flex;gap:10px;margin-block-end:42px}
form.search input{flex:1;font:inherit;font-size:1.115rem;padding:15px 18px;
 border:1px solid #e3dcd1;border-radius:14px;background:#fff;min-height:56px;
 color:#191714}
form.search input::placeholder{color:#a39b8f}
form.search button{font:inherit;font-size:1.038rem;padding:0 26px;border-radius:14px;
 border:1px solid #b4553a;background:#b4553a;color:#fff;cursor:pointer;
 min-height:56px}
form.search button:hover{background:#a04a31}
h2{font-size:0.885rem;font-weight:600;color:#8c857b;margin:0 0 16px;
 letter-spacing:normal}
.cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(272px,1fr));gap:16px}
.card{background:#fff;border:1px solid #ece6dc;border-radius:18px;padding:20px 20px 18px;
 display:flex;flex-direction:column;gap:12px;transition:box-shadow .15s}
.card:hover{box-shadow:0 6px 20px rgba(60,50,40,.07)}
.card .top{display:flex;align-items:center;gap:10px}
.chip{display:inline-flex;align-items:center;gap:7px;font-size:0.846rem;
 padding:4px 11px;border-radius:999px;background:#f4efe7;color:#4a443c}
.chip i{inline-size:6px;block-size:6px;border-radius:50%;display:block}
.chip.partial{background:#fdf1d8;color:#8a5a00}
.chip.failed,.chip.interrupted{background:#fbe3e2;color:#9b2c2b}
.chip.completed{background:#e6f3ea;color:#1d6b45}
.chip.running{background:#e4eefb;color:#1d4f8a}
.chip .ord{margin-inline-start:2px;opacity:.7;font-variant-numeric:tabular-nums}
.cat{font-size:1.346rem;font-weight:600;letter-spacing:normal}
.meta{font-size:0.846rem;color:#8c857b;font-family:var(--mono)}
.figure{display:flex;align-items:baseline;gap:8px}
.figure .n{font-size:2.423rem;font-weight:600;letter-spacing:normal;line-height:1}
.figure .u{font-size:0.846rem;color:#8c857b}
.strip{display:flex;gap:3px;inline-size:100%;flex-wrap:wrap}
.strip-c{inline-size:12px;block-size:6px;border-radius:3px;background:#ece6dc;
 display:block;flex:none}
.strip-c.committed{background:#1f9d63}.strip-c.failed{background:#cf3f43}
.card form{margin:0}
.card button{font:inherit;font-size:0.846rem;padding:8px 14px;border-radius:999px;
 border:1px solid #e3dcd1;background:#fff;color:#191714;cursor:pointer;
 min-height:36px}
.card button:hover{border-color:#b4553a;color:#b4553a}
.empty{padding:40px;border:1px dashed #e3dcd1;border-radius:18px;color:#8c857b;
 text-align:center}
.foot{margin-block-start:44px;font-size:0.846rem;color:#a39b8f}
@media(max-width:640px){
 .hero{padding-block:26px 20px}
 form.search{flex-direction:column}form.search button{min-height:50px}
 .cards{grid-template-columns:1fr}
}
html{font-size:13px}body{font-family:system-ui,-apple-system,"SF Arabic","Segoe UI",sans-serif;letter-spacing:normal}:root{--lh-ar:1.65}[dir=rtl] body,[dir=rtl] td,[dir=rtl] th,[dir=rtl] p,[dir=rtl] li,[dir=rtl] h1,[dir=rtl] h2,[dir=rtl] h3{line-height:var(--lh-ar)}[dir=rtl] .chip .ord{opacity:1}"""


def render_catalogue(data: dict, lang: str, token: str) -> str:
    t, s = L10N[lang], STATE_WORDS[lang]
    cards = ""
    for j in data["jobs"]:
        cards += f"""
    <article class="card">
      <div class="top"><span class="chip {j["status"]}">
        <i class="s-{j["status"]}"></i>{s[j["status"]]}
        <span class="ord num">{j["n_committed"]}/{j["total"]}</span></span></div>
      <div class="cat">{_esc(j["category"])}</div>
      <div class="meta num">{_esc(j["id"])} · {_esc(j["source"])}</div>
      <div class="figure"><span class="n num">{_num(j["memberships"])}</span>
        <span class="u">{t["places"]}</span></div>
      {_strip(j["ordinals"])}
      {_action(j, t, token, lang)}
    </article>"""
    if not cards:
        cards = f'<div class="empty">{t["no_jobs"]}</div>'
    body = f"""{_bar(lang, t, "c")}
<div class="wrap">
  <div class="hero">
    <div class="big num">{_num(data["places"])}</div>
    <div class="unit">{t["places"]} · <b class="num">{len(data["jobs"])}</b> {t["jobs_n"]}</div>
  </div>
  <form class="search" method="get" action="/results">
    <input type="hidden" name="lang" value="{lang}">
    <input name="q" placeholder="{t["search"]}" aria-label="{t["search"]}">
    <button type="submit">{t["results"]}</button>
  </form>
  <h2>{t["jobs"]}</h2>
  <div class="cards">{cards}</div>
  <div class="foot">{t["attribution"]}</div>
</div>"""
    return _shell(lang, t["product"], CATALOGUE_CSS, body, "c")


RENDERERS = {"a": render_ledger, "b": render_room, "c": render_catalogue}


def render(design: str, data: dict, lang: str, token: str) -> str:
    return RENDERERS[design](data, lang, token)
