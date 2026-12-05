#!/usr/bin/env python3
"""push-r1.1: public/badge-96.png = the app's house glyph (the same path as favicon-32.svg / icon-192.png), WHITE on TRANSPARENT,
96x96, alpha only (Android draws notification badges from the alpha channel). Deterministic (PIL, no metadata). Usage: make-badge.py OUT"""
import sys
from PIL import Image, ImageDraw

SS, N = 8, 96                       # 8x supersampling
S = N * SS / 100.0                  # glyph units 0..100 -> 96 px (the house + its 8-unit round stroke spans ~12..88 x 12..86)
OFF = (0.0, 1.0 * SS)               # optical centring (the stroke makes the roof taller than the floor)


def P(x, y): return (x * S + OFF[0], y * S + OFF[1])


a = Image.new("L", (N * SS, N * SS), 0)
d = ImageDraw.Draw(a)
house = [P(50, 16), P(84, 44), P(84, 82), P(16, 82), P(16, 44)]
d.polygon(house, fill=255)
w = int(round(8 * S))
d.line(house + [house[0]], fill=255, width=w, joint="curve")
for x, y in house: r = w / 2; d.ellipse((x - r, y - r, x + r, y + r), fill=255)   # round joins
# the door (a 9-radius arch, 41..59, from y 66 down through the floor) and the window dot: cut out (transparent)
x0, y0 = P(41, 57); x1, y1 = P(59, 75); d.pieslice((x0, y0, x1, y1), 180, 360, fill=0)
d.rectangle((*P(41, 66), *P(59, 90)), fill=0)
cx, cy = P(50, 45); r = 6 * S; d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=0)
a = a.resize((N, N), Image.LANCZOS)
img = Image.new("RGBA", (N, N), (255, 255, 255, 0)); img.putalpha(a)
px = img.load()
for y in range(N):
    for x in range(N):
        if px[x, y][3] == 0: px[x, y] = (0, 0, 0, 0)    # fully transparent pixels carry no colour
        else: px[x, y] = (255, 255, 255, px[x, y][3])
img.save(sys.argv[1], format="PNG", optimize=True)
