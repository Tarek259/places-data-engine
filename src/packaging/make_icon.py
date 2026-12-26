"""Build PlacesDataEngine.icns from code, no external assets.

The mark: one bold marker on an ink field. The "data" half of the idea is the
dot lattice behind it (every dot is a place the engine found) plus, in the
"bars" variant, rows of results inside the marker itself, clipped by its
silhouette.

Run:  python3 packaging/make_icon.py [--variant plain|bars] [--preview DIR]
Writes packaging/PlacesDataEngine.icns and, with --preview, PNGs for review.
"""

from __future__ import annotations

import argparse
import math
import struct
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw

INK_TOP = (32, 38, 52, 255)
INK_BOTTOM = (13, 16, 22, 255)
GREEN_TOP = (63, 199, 138, 255)
GREEN_BOTTOM = (26, 138, 88, 255)
BAR = (242, 246, 244, 255)

SS = 4  # supersampling factor


def squircle(size: int, n: float = 5.0) -> Image.Image:
    """Superellipse mask, the shape macOS icons sit in."""
    s = size * SS
    mask = Image.new("L", (s, s), 0)
    d = ImageDraw.Draw(mask)
    a = s / 2.0
    pts = []
    steps = 2000
    for i in range(steps):
        t = 2 * math.pi * i / steps
        ct, st = math.cos(t), math.sin(t)
        x = a + a * math.copysign(abs(ct) ** (2.0 / n), ct)
        y = a + a * math.copysign(abs(st) ** (2.0 / n), st)
        pts.append((x, y))
    d.polygon(pts, fill=255)
    return mask.resize((size, size), Image.LANCZOS)


def vertical_gradient(size: int, top, bottom) -> Image.Image:
    s = size * SS
    img = Image.new("RGBA", (1, s))
    for y in range(s):
        t = y / (s - 1)
        img.putpixel((0, y), tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(4)))
    return img.resize((size, size), Image.BICUBIC)


def draw_mark(canvas: int, variant: str = "plain") -> Image.Image:
    """The marker and the dot field behind it, drawn at canvas*SS."""
    s = canvas * SS
    layer = Image.new("RGBA", (s, s), (0, 0, 0, 0))

    # Dot field: a 7x7 lattice with the centre left clear for the marker.
    d = ImageDraw.Draw(layer)
    step = s * 0.104
    dot_r = s * 0.0075
    origin = s / 2 - 3 * step
    for row in range(7):
        for col in range(7):
            if abs(row - 3) <= 1 and abs(col - 3) <= 1:
                continue
            x = origin + col * step
            y = origin + row * step
            d.ellipse([x - dot_r, y - dot_r, x + dot_r, y + dot_r],
                      fill=(255, 255, 255, 40))

    cx = s / 2
    head_r = s * 0.200
    head_cy = s * 0.430
    tip_y = s * 0.790

    body = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    bd = ImageDraw.Draw(body)
    shoulder = head_cy + head_r * 0.55
    bd.polygon([(cx - head_r * 0.80, shoulder), (cx + head_r * 0.80, shoulder),
                (cx, tip_y)], fill=GREEN_BOTTOM)
    bd.ellipse([cx - head_r, head_cy - head_r, cx + head_r, head_cy + head_r],
               fill=GREEN_TOP)
    grad = vertical_gradient(canvas, GREEN_TOP, GREEN_BOTTOM).resize((s, s), Image.BICUBIC)
    body = Image.composite(grad, Image.new("RGBA", (s, s), (0, 0, 0, 0)),
                           body.getchannel("A"))
    layer = Image.alpha_composite(layer, body)

    if variant in ("bars", "bars2"):
        bars = Image.new("RGBA", (s, s), (0, 0, 0, 0))
        bd2 = ImageDraw.Draw(bars)
        right = cx + head_r * 0.52
        if variant == "bars2":
            thickness = s * 0.075
            gap = s * 0.058
            top_y = s * 0.545
            lengths = (s * 0.235, s * 0.150)
        else:
            thickness = s * 0.042
            gap = s * 0.032
            top_y = s * 0.555
            lengths = (s * 0.250, s * 0.155, s * 0.205)
        for i, length in enumerate(lengths):
            y0 = top_y + i * (thickness + gap)
            bd2.rounded_rectangle([right - length, y0, right, y0 + thickness],
                                  radius=thickness / 2, fill=BAR)
        bars.putalpha(ImageChops.multiply(bars.getchannel("A"), layer.getchannel("A")))
        layer = Image.alpha_composite(layer, bars)

    # Hole: cut through the marker, so the background shows through it.
    hole_r = head_r * 0.40
    hole = Image.new("L", (s, s), 0)
    hd = ImageDraw.Draw(hole)
    hd.ellipse([cx - hole_r, head_cy - hole_r, cx + hole_r, head_cy + hole_r], fill=255)
    layer.putalpha(ImageChops.subtract(layer.getchannel("A"), hole))

    return layer.resize((canvas, canvas), Image.LANCZOS)


def build(size: int, variant: str = "plain") -> Image.Image:
    bg = vertical_gradient(size, INK_TOP, INK_BOTTOM)
    mask = squircle(size)
    icon = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    icon.paste(bg, (0, 0), mask)
    return Image.alpha_composite(icon, draw_mark(size, variant))


ICNS_TYPES = [
    ("icp4", 16), ("icp5", 32), ("icp6", 64),
    ("ic07", 128), ("ic08", 256), ("ic09", 512), ("ic10", 1024),
]


def write_icns(out: Path, images: dict) -> None:
    chunks = []
    for kind, size in ICNS_TYPES:
        tmp = out.parent / f".icns-{size}.png"
        images[size].save(tmp, format="PNG")
        data = tmp.read_bytes()
        tmp.unlink()
        chunks.append(kind.encode("ascii") + struct.pack(">I", len(data) + 8) + data)
    body = b"".join(chunks)
    out.write_bytes(b"icns" + struct.pack(">I", len(body) + 8) + body)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--preview", default=None, help="directory for PNG previews")
    ap.add_argument("--variant", default="plain", choices=["plain", "bars", "bars2"])
    args = ap.parse_args()

    here = Path(__file__).resolve().parent
    sizes = [16, 32, 64, 128, 256, 512, 1024]
    images = {s: build(s, args.variant) for s in sizes}
    icns = here / "PlacesDataEngine.icns"
    write_icns(icns, images)
    print(f"wrote {icns} ({icns.stat().st_size} bytes, variant={args.variant})")

    if args.preview:
        out = Path(args.preview)
        out.mkdir(parents=True, exist_ok=True)
        for s in (1024, 32, 16):
            p = out / f"icon-{args.variant}-{s}.png"
            images[s].save(p)
            print("preview", p)


if __name__ == "__main__":
    main()
