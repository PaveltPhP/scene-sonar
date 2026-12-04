#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""clip.py — clips from captured frames and render-vs-sonar pairs.

  python clip.py gif  --dir <run> [--fps 10] [--width 360]
  python clip.py pair --dir <run> --sample 120 [--angle 20]
  python clip.py worst --dir <run> [--top 3]

pair: the real rendered frame (cap/cNNNN.png) on the left, the same figure
reconstructed from the sensors on the right.
"""
import argparse
import csv
import glob
import os

import numpy as np
from PIL import Image, ImageDraw

import scenesonar_labeltext as labeltext
import scenesonar_miasight as M
import scenesonar_view as V

BG = (16, 18, 23)


def label(dr, xy, text, size=16):
    labeltext.label(dr, xy, text, size=size, fill=(235, 238, 245))


def load_env(d):
    p = os.path.join(d, "env.bin")
    return M.load(p) if os.path.exists(p) else None


def cap_for(d, sample):
    files = sorted(glob.glob(os.path.join(d, "cap", "c*.png")))
    if not files:
        return None
    return min(files, key=lambda f: abs(int(os.path.basename(f)[1:5]) - sample))


def pair(d, sample, angle=20, out=None):
    p = M.load(os.path.join(d, "p%04d.bin" % sample))
    env = load_env(d)
    cloud = p if env is None else np.concatenate([env, p])
    cloud = cloud[cloud["c"] != 2]                  # no furniture
    canvas = V.render(cloud, angle, px_per_m=560, title="")

    cap_path = cap_for(d, sample)
    if cap_path is not None:
        img = Image.open(cap_path).convert("RGB")
        h = canvas.height
        w = int(img.width * h / img.height)
        img = img.resize((w, h), Image.LANCZOS)
    else:
        img = Image.new("RGB", (canvas.width, canvas.height), BG)
        label(ImageDraw.Draw(img), (10, 8), "no render captured")

    W = img.width + canvas.width + 12
    sheet = Image.new("RGB", (W, canvas.height + 34), BG)
    sheet.paste(img, (0, 34))
    sheet.paste(canvas, (img.width + 12, 34))
    dr = ImageDraw.Draw(sheet)
    label(dr, (10, 8), "RENDER  sample %d" % sample)
    label(dr, (img.width + 22, 8), "SONAR  sample %d" % sample)

    out = out or os.path.join(d, "shots", "pair_%04d.png" % sample)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    sheet.save(out)
    return out


def gif(d, fps=10, width=360, out=None):
    files = sorted(glob.glob(os.path.join(d, "cap", "c*.png")))
    if not files:
        raise SystemExit("no frames in " + os.path.join(d, "cap"))
    frames = []
    for f in files:
        im = Image.open(f).convert("RGB")
        h = int(im.height * width / im.width)
        frames.append(im.resize((width, h), Image.LANCZOS))
    out = out or os.path.join(d, "shots", "clip.gif")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    frames[0].save(out, save_all=True, append_images=frames[1:],
                   duration=max(20, int(1000 / fps)), loop=0, optimize=True)
    return out


def worst(d, top=3):
    """Samples with the deepest penetration (from frames.csv)."""
    rows = list(csv.DictReader(open(os.path.join(d, "frames.csv"), encoding="utf-8")))
    rows = [r for r in rows if r.get("maxDepthMM")]
    rows.sort(key=lambda r: float(r["maxDepthMM"]), reverse=True)
    seen, res = set(), []
    for r in rows:
        s = int(r["sample"])
        if any(abs(s - x) < 8 for x in seen):
            continue
        seen.add(s)
        res.append((s, float(r["maxDepthMM"]), int(r["over3"])))
        if len(res) >= top:
            break
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["gif", "pair", "worst"])
    ap.add_argument("--dir", required=True)
    ap.add_argument("--fps", type=int, default=10)
    ap.add_argument("--width", type=int, default=360)
    ap.add_argument("--sample", type=int, default=1)
    ap.add_argument("--angle", type=float, default=20)
    ap.add_argument("--top", type=int, default=3)
    ap.add_argument("--out", default=None)
    a = ap.parse_args()

    if a.cmd == "gif":
        print(gif(a.dir, a.fps, a.width, a.out))
    elif a.cmd == "pair":
        print(pair(a.dir, a.sample, a.angle, a.out))
    else:
        for s, mx, o3 in worst(a.dir, a.top):
            print(s, "max %.1f mm, >3mm %d" % (mx, o3))


if __name__ == "__main__":
    main()
