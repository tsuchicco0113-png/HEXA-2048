#!/usr/bin/env python3
"""HEXA 2048 のランチャー用アイコン: 光るオレンジの六角形に 2x2 のタイル
usage: python3 make_icon.py OUT.png [SIZE | REFERENCE.png]"""
import math
import sys

from PIL import Image, ImageDraw, ImageFilter


def hexpts(cx, cy, r):
    return [(cx + r * math.cos(math.radians(60 * i + 30)), cy + r * math.sin(math.radians(60 * i + 30)))
            for i in range(6)]


def make(size):
    s = size * 4
    u = s / 100
    acc = (255, 176, 64, 255)
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    glow = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    pts = hexpts(50 * u, 50 * u, 44 * u)
    ImageDraw.Draw(glow).line(pts + [pts[0]], fill=(255, 176, 64, 200), width=int(10 * u))
    img.alpha_composite(glow.filter(ImageFilter.GaussianBlur(4 * u)))
    d = ImageDraw.Draw(img)
    d.polygon(pts, fill=(22, 20, 18, 255))
    d.line(pts + [pts[0]], fill=acc, width=int(4 * u), joint="curve")
    cols = [(238, 228, 218), (242, 177, 121), (246, 94, 59), (237, 194, 46)]
    t, g = 21, 3
    x0 = 50 - t - g / 2
    for i, c in enumerate(cols):
        x = x0 + (i % 2) * (t + g)
        y = x0 + (i // 2) * (t + g)
        d.rounded_rectangle((x * u, y * u, (x + t) * u, (y + t) * u), int(4 * u), fill=c + (255,))
    return img.resize((size, size), Image.LANCZOS)


def main():
    out, size = sys.argv[1], 64
    if len(sys.argv) > 2:
        arg = sys.argv[2]
        if arg.lower().endswith(".png"):
            try:
                size = Image.open(arg).size[0]
            except OSError:
                pass
        else:
            size = int(arg)
    make(size).save(out)
    print(f"icon {size}x{size} -> {out}")


if __name__ == "__main__":
    main()
