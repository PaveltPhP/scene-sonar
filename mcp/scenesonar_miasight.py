#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""miasight — turns a sonar point cloud into an image.

Input: a run folder (p0001.bin ... + frames.csv + sonar.jsonl + summary.json).
Output: a PNG with a cross-section or a projection. This is an "X-ray": the body
under the clothing is visible and the penetration depth is colour-coded.

Examples:
  python miasight.py --dir <run> --list
  python miasight.py --dir <run> --auto
  python miasight.py --dir <run> --frame 40 --slice z=0.62
  python miasight.py --dir <run> --frame 40 --view xz --slice y=0.05
  python miasight.py --dir <run> --sheet 1,20,40,60 --view xz
"""
import argparse
import csv
import math
import os
import struct

import numpy as np
from PIL import Image, ImageDraw

import scenesonar_labeltext as labeltext

DT = np.dtype([("x", "<f4"), ("y", "<f4"), ("z", "<f4"), ("d", "<f4"), ("c", "<i4")])

# MIAS v2: the writer declares its own channel table; the reader takes everything
# it announces and renames depth/class to the usual d/c names. Unknown channels
# are read too (the size is known from the type), so new data never breaks it.
_CH_TYPES = {0: "<f4", 1: "<i4", 2: "u1", 3: "<i2"}
LAST_STRINGS = []       # string table of the last v2 cloud read


def _read_str(f):
    (ln,) = struct.unpack("<i", f.read(4))
    return f.read(max(0, ln)).decode("utf-8", "replace")
PX = 0.002          # 2 mm per pixel
BG = (14, 16, 20)
BODY = (150, 156, 168)
CLOTH_DIM = (26, 40, 56)
ENV_DIM = (46, 40, 34)
FLOOR_DIM = (34, 54, 46)
GRID = (38, 42, 50)
TXT = (235, 238, 245)


def load(path):
    with open(path, "rb") as f:
        magic = f.read(4)
        if magic != b"MIAS":
            raise SystemExit("not a MIAS cloud: " + path)
        ver, n = struct.unpack("<ii", f.read(8))
        if ver == 1:
            return np.fromfile(f, dtype=DT, count=n)

        nchan, nstr = struct.unpack("<ii", f.read(8))
        strings = [_read_str(f) for _ in range(nstr)]
        global LAST_STRINGS
        LAST_STRINGS = strings
        chans = []
        for _ in range(nchan):
            name = _read_str(f)
            typ, comp = struct.unpack("<ii", f.read(8))
            chans.append((name, typ, comp))

        fields = []
        for name, typ, comp in chans:
            fname = {"depth": "d", "class": "c"}.get(name, name)
            dt = _CH_TYPES.get(typ, "<f4")
            fields.append((fname, dt) if comp == 1 else (fname, dt, (comp,)))
        return np.fromfile(f, dtype=np.dtype(fields), count=n)


def depth_color(d):
    """0 mm — cold, 3 mm — yellow, 8 mm and deeper — red."""
    t = min(1.0, max(0.0, d / 0.015))
    if t < 0.4:
        k = t / 0.4
        return (int(40 + 215 * k), int(210 - 40 * k), int(190 - 120 * k))
    k = (t - 0.4) / 0.6
    return (255, int(170 - 120 * k), int(70 - 50 * k))


class Canvas:
    def __init__(self, lo, hi, pad=0.03):
        self.lo = np.array(lo, float) - pad
        self.hi = np.array(hi, float) + pad
        self.w = max(64, int(math.ceil((self.hi[0] - self.lo[0]) / PX)))
        self.h = max(64, int(math.ceil((self.hi[1] - self.lo[1]) / PX)))
        self.img = Image.new("RGB", (self.w, self.h), BG)
        self.dr = ImageDraw.Draw(self.img)

    def px(self, a, b, flip_v=True):
        x = (a - self.lo[0]) / PX
        y = (b - self.lo[1]) / PX
        if flip_v:
            y = self.h - 1 - y
        return x, y

    def grid(self, step_m=0.1):
        step = step_m / PX
        x = 0.0
        while x < self.w:
            self.dr.line([(x, 0), (x, self.h)], fill=GRID)
            x += step
        y = 0.0
        while y < self.h:
            self.dr.line([(0, y), (self.w, y)], fill=GRID)
            y += step

    def label(self, text, xy=(10, 8), size=17):
        labeltext.label(self.dr, xy, text, size=size, fill=TXT)

    def save(self, path):
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self.img.save(path)
        return path


def pick_axes(view):
    # (horizontal, vertical, depth)
    return {"xy": (0, 1, 2), "xz": (0, 2, 1), "yz": (1, 2, 0)}[view]


def render(points, view="xz", slice_axis=None, slice_val=None, thick=0.012,
           title="", draw_body=True):
    ha, va, da = pick_axes(view)
    a, b, d = points["x"], points["y"], points["z"]
    if slice_axis is not None:
        coord = {"x": a, "y": b, "z": d}[slice_axis]
        m = np.abs(coord - slice_val) <= thick / 2.0
        a, b, d, c, dep = a[m], b[m], d[m], points["c"][m], points["d"][m]
    else:
        c, dep = points["c"], points["d"]

    if len(a) == 0:
        raise SystemExit("no points in the selected layer")

    lo = (float(a.min()), float(b.min()))
    hi = (float(a.max()), float(b.max()))
    cv = Canvas(lo, hi)
    cv.grid()

    order = np.argsort(d)  # far first
    is_body = c == 0
    is_hit = (c == 1) & (dep > 0.0005)
    is_room = c == 2
    is_floor = c == 3

    # 0) environment — dim, so the floor reads
    for i in order:
        if is_room[i]:
            x, y = cv.px(float(a[i]), float(b[i]))
            cv.dr.point([x, y], fill=ENV_DIM)
        elif is_floor[i]:
            x, y = cv.px(float(a[i]), float(b[i]))
            cv.dr.point([x, y], fill=FLOOR_DIM)

    # 1) clean cloth — dim, so it does not hide the body
    for i in order:
        if is_body[i] or is_hit[i] or is_room[i] or is_floor[i]:
            continue
        x, y = cv.px(float(a[i]), float(b[i]))
        cv.dr.point([x, y], fill=CLOTH_DIM)

    # 2) body — light, on top of clean cloth (X-ray)
    if draw_body:
        for i in order:
            if not is_body[i]:
                continue
            x, y = cv.px(float(a[i]), float(b[i]))
            cv.dr.point([x, y], fill=BODY)

    # 3) penetration — bright and thicker
    for i in order:
        if not is_hit[i]:
            continue
        x, y = cv.px(float(a[i]), float(b[i]))
        cv.dr.rectangle([x - 1, y - 1, x + 1, y + 1], fill=depth_color(float(dep[i])))

    if slice_axis:
        cv.label(f"{title}  slice {slice_axis}={slice_val*1000:.0f} mm  (+/-{thick*1000:.0f})")
    else:
        cv.label(f"{title}  {view} projection")
    cv.label("body grey; cloth by depth: cold=0, yellow=3, red=8+ mm", (10, 30), 15)
    cv.label("grid 10 cm", (10, 50), 14)
    return cv


def auto_slice_point(points):
    """The deepest penetration point (or centre if clean)."""
    cloth = points[points["c"] == 1]
    if len(cloth) == 0:
        return None
    i = int(np.argmax(cloth["d"]))
    return (float(cloth["x"][i]), float(cloth["y"][i]),
            float(cloth["z"][i]), float(cloth["d"][i]))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=".", help="run folder with pNNNN.bin")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--timeline", action="store_true")
    ap.add_argument("--frame", type=int)
    ap.add_argument("--auto", action="store_true")
    ap.add_argument("--view", default="xz", choices=["xy", "xz", "yz"])
    ap.add_argument("--slice", default=None, help="z=0.62 / x=0 / y=0.1")
    ap.add_argument("--thick", type=float, default=0.012)
    ap.add_argument("--sheet", default=None, help="1,20,40 — contact sheet")
    ap.add_argument("--scale", type=float, default=1.0,
                    help="image zoom (4 = 0.5 mm/px)")
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    global PX
    if args.scale and args.scale != 1.0:
        PX = PX / args.scale

    frames = sorted(f for f in os.listdir(args.dir) if f.startswith("p") and f.endswith(".bin"))
    if not frames:
        raise SystemExit("no pNNNN.bin in " + args.dir)

    if args.list:
        print("samples:", len(frames))
        p = os.path.join(args.dir, "frames.csv")
        if os.path.exists(p):
            print(open(p, encoding="utf-8").read().strip())
        return

    if args.timeline:
        rows = list(csv.DictReader(open(os.path.join(args.dir, "frames.csv"), encoding="utf-8")))
        rows = [r for r in rows if r.get("over3")]
        step = max(1, len(rows) // 32)
        print("  t     over3   max,mm  bar")
        for r in rows[::step]:
            o = int(r["over3"])
            mx = float(r["maxDepthMM"])
            t = float(r["time"])
            bar = "#" * min(50, int(o / 20))
            print("%5.2f %6d %7.1f  %s" % (t, o, mx, bar))
        return

    def fr(n):
        return os.path.join(args.dir, "p%04d.bin" % n)

    if args.sheet:
        nums = [int(x) for x in args.sheet.split(",")]
        imgs = []
        for n in nums:
            p = load(fr(n))
            imgs.append(render(p, args.view, None, None, args.thick, "sample %d" % n).img)
        w = max(i.width for i in imgs)
        h = max(i.height for i in imgs)
        cols = 2
        rows = int(math.ceil(len(imgs) / cols))
        sheet = Image.new("RGB", (w * cols, h * rows), BG)
        for k, im in enumerate(imgs):
            sheet.paste(im, ((k % cols) * w, (k // cols) * h))
        out = args.out or os.path.join(args.dir, "shots", "sheet_%s.png" % "_".join(map(str, nums)))
        os.makedirs(os.path.dirname(out), exist_ok=True)
        sheet.save(out)
        print(out)
        return

    n = args.frame if args.frame is not None else 1
    if not os.path.exists(fr(n)):
        raise SystemExit("no such frame " + fr(n))
    pts = load(fr(n))

    axis = val = None
    if args.auto:
        hit = auto_slice_point(pts)
        if hit is None:
            print("no cloth points in this frame")
            return
        print("worst point: %.1f mm at (%.3f, %.3f, %.3f)" % (hit[3] * 1000, hit[0], hit[1], hit[2]))
        # three orthogonal sections through the worst point
        for ax, v in zip(("x", "y", "z"), hit[:3]):
            cv = render(pts, "yz" if ax == "x" else ("xz" if ax == "y" else "xy"),
                        ax, v, args.thick, "sample %d" % n)
            out = os.path.join(args.dir, "shots", "f%04d_%s.png" % (n, ax))
            print(cv.save(out))
        return

    if args.slice:
        axis, val = args.slice.split("=")
        val = float(val)
    cv = render(pts, args.view, axis, val, args.thick, "sample %d" % n)
    out = args.out or os.path.join(
        args.dir, "shots", "f%04d_%s%s.png" % (n, args.view, ("_%s%.2f" % (axis, val)) if axis else ""))
    print(cv.save(out))


if __name__ == "__main__":
    main()
