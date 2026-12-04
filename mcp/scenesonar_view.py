#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""view.py — draws a "figure" from the sonar point cloud (pseudo-3D).

Points are sorted by depth and shaded by distance, so volume reads.
Body is light grey, clean cloth is blue-teal, penetration is red.

  python view.py --dir ... --frame 1 --sheet
  python view.py --dir ... --frame 1 --angle 35 --zoom
"""
import argparse
import math
import os

import numpy as np
from PIL import Image, ImageDraw

import scenesonar_labeltext as labeltext
import scenesonar_miasight as M

BODY = np.array([205, 205, 212], float)
CLOTH = np.array([86, 150, 178], float)
HIT = np.array([255, 84, 58], float)
ROOM = np.array([104, 92, 74], float)
FLOOR = np.array([74, 146, 116], float)


def shade(col, k):
    return tuple(int(min(255, c * k)) for c in col)


def project(pts, angle_deg):
    a = math.radians(angle_deg)
    ca, sa = math.cos(a), math.sin(a)
    x = pts["x"] * ca - pts["z"] * sa
    z = pts["x"] * sa + pts["z"] * ca
    return x, pts["y"], z          # screen X, screen Y, depth (towards camera +)


CHAN_LUT = np.array([
    (40, 60, 120), (40, 140, 190), (60, 190, 160), (150, 200, 80),
    (240, 200, 70), (245, 140, 60), (215, 70, 60), (150, 40, 120),
], dtype=np.float32)


def chan_colors(v, lo=None, hi=None):
    """Any numeric channel -> colour: blue (low) ... red (high). Bounds use the
    2/98 percentiles so a few outliers do not eat the whole range."""
    v = np.asarray(v, dtype=np.float32)
    finite = v[np.isfinite(v)]
    if len(finite) == 0:
        return np.full((len(v), 3), 120, dtype=np.uint8)
    if lo is None:
        lo = float(np.percentile(finite, 2))
    if hi is None:
        hi = float(np.percentile(finite, 98))
    if hi <= lo:
        hi = lo + 1e-6
    t = np.clip((v - lo) / (hi - lo), 0, 1)
    pos = t * (len(CHAN_LUT) - 1)
    i0 = np.floor(pos).astype(np.int32)
    i1 = np.minimum(i0 + 1, len(CHAN_LUT) - 1)
    f = (pos - i0)[:, None]
    rgb = CHAN_LUT[i0] * (1 - f) + CHAN_LUT[i1] * f
    return rgb.astype(np.uint8)


def render(pts, angle=0.0, px_per_m=560, pad=0.03, bg=(16, 18, 23), mark=None,
           crop=None, title="", bounds=None, crop_y=None, true_color=False, chan=None):
    x, y, d = project(pts, angle)
    colarr = pts["color"] if (true_color and "color" in pts.dtype.names) else None
    carr = chan_colors(pts[chan]) if (chan and chan in pts.dtype.names) else None
    if crop_y is not None:
        m = (y >= crop_y[0]) & (y <= crop_y[1])
        x, y, d = x[m], y[m], d[m]
        pts = pts[m]
        if colarr is not None:
            colarr = colarr[m]
        if carr is not None:
            carr = carr[m]
    if crop is not None:
        cx, cy, half = crop
        m = (np.abs(x - cx) <= half) & (np.abs(y - cy) <= half)
        x, y, d = x[m], y[m], d[m]
        cls = pts["c"][m]
        dep = pts["d"][m]
        if colarr is not None:
            colarr = colarr[m]
        if carr is not None:
            carr = carr[m]
        px_per_m = 420.0 / (2.0 * half)          # hotspot ~420 px wide
    else:
        cls = pts["c"]
        dep = pts["d"]

    if len(x) == 0:
        raise SystemExit("no points")

    if bounds is not None:
        x0, x1, y0, y1 = bounds
    else:
        # Frame the figure (body + probes), not the floor/furniture: a wide floor
        # grid otherwise takes half of the image and the figure becomes tiny.
        fig = (cls == 0) | (cls == 1)
        if bool(fig.any()) and len(x) > 8:
            x0, x1 = float(x[fig].min()), float(x[fig].max())
            y0, y1 = float(y[fig].min()), float(y[fig].max())
        else:
            x0, x1 = float(x.min()), float(x.max())
            y0, y1 = float(y.min()), float(y.max())
    W = max(32, int((x1 - x0 + 2 * pad) * px_per_m))
    H = max(32, int((y1 - y0 + 2 * pad) * px_per_m))
    img = Image.new("RGB", (W, H), bg)
    dr = ImageDraw.Draw(img)

    def px(a, b):
        return ((a - x0 + pad) * px_per_m, (y1 - b + pad) * px_per_m)

    dmin, dmax = float(d.min()), float(d.max())
    span = max(1e-6, dmax - dmin)
    order = np.argsort(d)          # far first

    for i in order:
        k = 0.42 + 0.58 * ((d[i] - dmin) / span)
        if carr is not None:
            col = shade(tuple(int(v) for v in carr[i][:3]), k)
            r = 1 if cls[i] == 1 else 0
        elif cls[i] == 0:
            col = shade(tuple(int(v) for v in colarr[i][:3]) if colarr is not None else BODY, k)
            r = 0
        elif cls[i] == 2:
            col = shade(ROOM, k)
            r = 0
        elif cls[i] == 3:
            col = shade(FLOOR, 0.7 + 0.3 * k)
            r = 1
        elif dep[i] > 0.0005:
            col = shade(HIT, 0.75 + 0.25 * k)
            r = 1
        else:
            col = shade(tuple(int(v) for v in colarr[i][:3]) if colarr is not None else CLOTH, k)
            r = 0
        X, Y = px(float(x[i]), float(y[i]))
        if r:
            dr.rectangle([X - r, Y - r, X + r, Y + r], fill=col)
        else:
            dr.point([X, Y], fill=col)

    # floor line — so the height reads, not just points
    fl = np.nonzero(cls == 3)[0]
    if len(fl):
        fy = float(np.median(y[fl]))
        Y = px(0.0, fy)[1]
        dr.line([(0, Y), (W, Y)], fill=(80, 160, 122))
        dr.line([(0, Y + 1), (W, Y + 1)], fill=(54, 104, 82))

    if mark is not None:
        X, Y = px(mark[0], mark[1])
        rr = 14
        dr.ellipse([X - rr, Y - rr, X + rr, Y + rr], outline=(255, 255, 255))

    if title:
        labeltext.label(dr, (8, 6), title, size=15, fill=(230, 233, 240))
    return img


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True)
    ap.add_argument("--frame", type=int, default=1)
    ap.add_argument("--angle", type=float, default=0.0)
    ap.add_argument("--sheet", action="store_true")
    ap.add_argument("--strip", default=None, help="1,60,120 — frame strip")
    ap.add_argument("--legs", action="store_true", help="legs + floor only, zoomed")
    ap.add_argument("--zoom", action="store_true", help="close-up on the worst point")
    ap.add_argument("--out", default=None)
    ap.add_argument("--color", action="store_true", help="use the native surface colour (MIAS v2)")
    ap.add_argument("--chan", default=None,
                    help="colour by any numeric channel: ud, votes, speed, weight, nearTri, depth ...")
    ap.add_argument("--list", action="store_true", help="list cloud channels and exit")
    a = ap.parse_args()

    pts = M.load(os.path.join(a.dir, "p%04d.bin" % a.frame))
    env_path = os.path.join(a.dir, "env.bin")
    env = M.load(env_path) if os.path.exists(env_path) else None
    if env is not None:
        pts = np.concatenate([env, pts])

    if a.list:
        print("channels:", ", ".join(pts.dtype.names))
        print("strings:", len(M.LAST_STRINGS), "points:", len(pts))
        return

    if a.strip:
        nums = [int(x) for x in a.strip.split(",")]
        cy = (0.0, 0.85) if a.legs else None
        ppm = 900 if a.legs else 560
        imgs = []
        allp = []
        for n in nums:
            p = M.load(os.path.join(a.dir, "p%04d.bin" % n))
            p = p if env is None else np.concatenate([env, p])
            if a.legs:
                p = p[p["c"] != 2]          # no furniture: frame around the legs
            if cy is not None:
                p = p[(p["y"] >= cy[0]) & (p["y"] <= cy[1])]
            allp.append(p)
        xs, ys, _ = project(np.concatenate(allp), a.angle)
        # strip frame is the figure only: floor/environment stay out of the bounds
        figmask = np.concatenate([p["c"] <= 1 for p in allp])
        if bool(figmask.any()):
            bounds = (float(xs[figmask].min()), float(xs[figmask].max()),
                      float(ys[figmask].min()), float(ys[figmask].max()))
        else:
            bounds = (float(xs.min()), float(xs.max()), float(ys.min()), float(ys.max()))
        for n, p in zip(nums, allp):
            imgs.append(render(p, a.angle, px_per_m=ppm, bounds=bounds, chan=a.chan, title="sample %d" % n))
        gap = 8
        W = sum(i.width for i in imgs) + gap * (len(imgs) - 1)
        H = max(i.height for i in imgs)
        sheet = Image.new("RGB", (W, H), (16, 18, 23))
        X = 0
        for im in imgs:
            sheet.paste(im, (X, 0))
            X += im.width + gap
        out = a.out or os.path.join(a.dir, "shots", "strip_%s.png" % "_".join(map(str, nums)))
        os.makedirs(os.path.dirname(out), exist_ok=True)
        sheet.save(out)
        print(out)
        return

    cloth = pts[pts["c"] == 1]
    i = int(np.argmax(cloth["d"]))
    hit = (float(cloth["x"][i]), float(cloth["y"][i]), float(cloth["z"][i]), float(cloth["d"][i]))
    print("worst point: %.1f mm at (%.3f, %.3f, %.3f)" % (hit[3] * 1000, hit[0], hit[1], hit[2]))

    if a.sheet:
        front = render(pts, 0, true_color=a.color, chan=a.chan, title="sample %d: front" % a.frame)
        q = render(pts, 35, true_color=a.color, chan=a.chan, title="three-quarter")
        side = render(pts, 90, true_color=a.color, chan=a.chan, title="side")
        crop = (hit[0], hit[1], 0.10) if not a.zoom else (hit[0], hit[1], 0.075)
        zoom = render(pts, 0, crop=crop, mark=None, true_color=a.color, chan=a.chan, title="hotspot %.1f mm" % (hit[3] * 1000))
        gap = 10
        H = max(front.height, q.height, side.height, zoom.height)
        W = front.width + q.width + side.width + zoom.width + gap * 3
        sheet = Image.new("RGB", (W, H), (16, 18, 23))
        X = 0
        for im in (front, q, side, zoom):
            sheet.paste(im, (X, 0))
            X += im.width + gap
        out = a.out or os.path.join(a.dir, "shots", "figure_f%04d.png" % a.frame)
        os.makedirs(os.path.dirname(out), exist_ok=True)
        sheet.save(out)
        print(out)
        return

    im = render(pts, a.angle, true_color=a.color, chan=a.chan, title="sample %d" % a.frame)
    out = a.out or os.path.join(a.dir, "shots", "v_f%04d_%03d.png" % (a.frame, int(a.angle)))
    os.makedirs(os.path.dirname(out), exist_ok=True)
    im.save(out)
    print(out)


if __name__ == "__main__":
    main()
