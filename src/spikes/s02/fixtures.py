"""Synthetic golden fixture data for S02. Loopback only, no real provider data."""
import gzip
import hashlib
import json

# 20 synthetic places; deterministic, bilingual names, edge-ish coordinates.
GOLDEN = [
    {
        "id": f"syn-{i:03d}",
        "name": f"مكان تجريبي {i}" if i % 2 else f"Synthetic Place {i}",
        "lat": round(29.9 + i * 0.01, 6),
        "lon": round(31.1 + i * 0.01, 6),
        "rating": None if i % 5 == 0 else round(3.0 + (i % 20) / 10, 1),
        "categories": ["cafe", "synthetic"] if i % 3 else ["park"],
    }
    for i in range(20)
]


def canonical(records) -> bytes:
    return json.dumps(records, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode()


GOLDEN_HASH = hashlib.sha256(canonical(GOLDEN)).hexdigest()


def json_payload() -> bytes:
    """~110 KB representative JSON response (20 observations + padding field
    is NOT used; instead each record carries a synthetic description so the
    wire shape stays a plain list — decoders validate GOLDEN fields only via
    the schema in models.py, description is part of the schema)."""
    records = [dict(r, description="وصف تجريبي " * 220) for r in GOLDEN]
    return json.dumps(records, ensure_ascii=False).encode()


def _place_div(r) -> str:
    rating = "" if r["rating"] is None else str(r["rating"])
    return (
        f'<div class="place" data-id="{r["id"]}" data-lat="{r["lat"]}" '
        f'data-lon="{r["lon"]}" data-rating="{rating}" '
        f'data-categories="{",".join(r["categories"])}">'
        f'<span class="name">{r["name"]}</span></div>'
    )


def html_payload() -> bytes:
    body = "".join(_place_div(r) for r in GOLDEN)
    return f"<!doctype html><html><body><main id=places>{body}</main></body></html>".encode()


def js_html_payload() -> bytes:
    """Same golden records, rendered by inline JS after load."""
    data = json.dumps(GOLDEN, ensure_ascii=False)
    script = (
        f"const rows={data};"
        "const main=document.getElementById('places');"
        "for(const r of rows){const d=document.createElement('div');"
        "d.className='place';d.dataset.id=r.id;d.dataset.lat=r.lat;"
        "d.dataset.lon=r.lon;d.dataset.rating=r.rating??'';"
        "d.dataset.categories=r.categories.join(',');"
        "const s=document.createElement('span');s.className='name';"
        "s.textContent=r.name;d.appendChild(s);main.appendChild(d);}"
        "document.title='rendered';"
    )
    return ("<!doctype html><html><head><title>loading</title></head><body>"
            f"<main id=places></main><script>{script}</script></body></html>").encode()


def gzip_payload() -> bytes:
    return gzip.compress(json_payload())


def gzip_bomb_payload() -> bytes:
    """Small on the wire, ~5 MiB decompressed."""
    return gzip.compress(b'{"pad":"' + b"a" * (5 * 1024 * 1024) + b'"}')


OVERSIZED = b"x" * (2 * 1024 * 1024)
