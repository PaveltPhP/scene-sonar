#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SceneSonar MCP — geometry telemetry for AI agents in Unity.

Transport: stdio, JSON-RPC 2.0 (official `mcp` SDK, MCPServer).

Config (first found wins):
  ~/.scenesonar/config.json
  ./config.json next to this file
  env: SCENESONAR_PROJECT, SCENESONAR_UNITY, SCENESONAR_OUTROOT

{
  "projectPath": "D:/MyGame",
  "unityPath": "C:/Program Files/Unity/Hub/Editor/6000.0.0f1/Editor/Unity.exe",
  "outRoot": "D:/SceneSonarRuns"
}
"""
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PY = sys.executable
EXECUTE = "SceneSonar.Editor.SonarRun.Run"


def _load_cfg():
    cfg = {}
    for p in (os.path.expanduser("~/.scenesonar/config.json"), os.path.join(HERE, "config.json")):
        if os.path.exists(p):
            try:
                cfg.update(json.load(open(p, encoding="utf-8")))
                break
            except Exception:
                pass
    return cfg


CFG = _load_cfg()
PROJECT = os.environ.get("SCENESONAR_PROJECT") or CFG.get("projectPath", "")
UNITY = os.environ.get("SCENESONAR_UNITY") or CFG.get("unityPath", "")
OUTROOT = os.environ.get("SCENESONAR_OUTROOT") or CFG.get("outRoot", os.path.expanduser("~/SceneSonarRuns"))


# ---------------------------------------------------------------- utils

def _pid_alive(pid):
    try:
        out = subprocess.run(["tasklist", "/FI", "PID eq %d" % int(pid)],
                             capture_output=True, text=True, timeout=20,
                             creationflags=0x08000000).stdout
        return str(pid) in out
    except Exception:
        return False


def _unity_busy():
    try:
        out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq Unity.exe"],
                             capture_output=True, text=True, timeout=20,
                             creationflags=0x08000000).stdout
        return "Unity.exe" in out
    except Exception:
        return False


def _dir(name):
    return os.path.join(OUTROOT, name)


def _json(path, default=None):
    try:
        return json.load(open(path, encoding="utf-8"))
    except Exception:
        return default


def _state(d):
    if os.path.exists(os.path.join(d, "summary.json")):
        return "done"
    info = _json(os.path.join(d, "run.json"), {}) or {}
    pid = info.get("pid")
    if pid and _pid_alive(pid):
        return "running"
    return "failed" if pid else "unknown"


def _samples(d):
    try:
        return len([f for f in os.listdir(d) if f.startswith("p") and f.endswith(".bin")])
    except Exception:
        return 0


def _timeline(d, rows=28):
    p = os.path.join(d, "frames.csv")
    if not os.path.exists(p):
        return []
    data = [l.strip().split(",") for l in open(p, encoding="utf-8").read().splitlines()[1:] if l.strip()]
    if not data:
        return []
    step = max(1, len(data) // rows)
    out = []
    for r in data[::step]:
        try:
            out.append({"t": float(r[2]), "over3": int(r[5]), "max_mm": float(r[7])})
        except Exception:
            continue
    return out


def _log_tail(d, n=12):
    p = os.path.join(d, "batch.log")
    if not os.path.exists(p):
        return []
    raw = open(p, "rb").read().decode("utf-8", "replace").splitlines()
    keep = [l for l in raw if "[SceneSonar]" in l or "error CS" in l]
    return keep[-n:]


def _tool(script, args, timeout=900):
    r = subprocess.run([PY, "-X", "utf8", os.path.join(HERE, script)] + args,
                       capture_output=True, text=True, timeout=timeout,
                       creationflags=0x08000000)
    if r.returncode != 0:
        return None, (r.stderr or r.stdout)[-800:]
    return [l.strip() for l in r.stdout.splitlines() if l.strip()], None


# ---------------------------------------------------------------- tools

def t_start(args):
    if not PROJECT or not os.path.isdir(PROJECT):
        return {"ok": False, "error": "projectPath is not set. Create ~/.scenesonar/config.json"}
    if not UNITY or not os.path.exists(UNITY):
        return {"ok": False, "error": "unityPath is not set or does not exist"}
    tag = args.get("tag") or time.strftime("run_%Y%m%d_%H%M%S")
    d = _dir(tag)
    if os.path.exists(d) and os.listdir(d):
        return {"ok": False, "error": "run already exists: " + tag}
    if _unity_busy():
        return {"ok": False, "error": "Unity is already running: batch mode needs the editor closed"}

    os.makedirs(d, exist_ok=True)
    env = os.environ.copy()
    env.update({
        "SCENESONAR_OUT": d,
        "SCENESONAR_SECONDS": str(args.get("seconds", 8)),
        "SCENESONAR_EVERY": str(args.get("every", 1)),
        "SCENESONAR_BODY": args.get("body", ""),
        "SCENESONAR_PARTS": args.get("parts", ""),
        "SCENESONAR_SKIP": args.get("skip", ""),
        "SCENESONAR_CAPTURE": "1" if args.get("capture") else "0",
        "SCENESONAR_CAPEVERY": str(args.get("cap_every", 3)),
    })
    if args.get("scene"):
        env["SCENESONAR_SCENE"] = args["scene"]
    if args.get("motion"):
        env["SCENESONAR_MOTION"] = args["motion"]

    p = subprocess.Popen([UNITY, "-batchmode", "-projectPath", PROJECT,
                          "-executeMethod", EXECUTE, "-logFile", os.path.join(d, "batch.log")],
                         env=env, cwd=PROJECT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=0x00000008 | 0x00000200)
    json.dump({"tag": tag, "dir": d, "pid": p.pid, "scene": args.get("scene", ""),
               "seconds": args.get("seconds", 8), "started": time.time(),
               "motion": args.get("motion", "")},
              open(os.path.join(d, "run.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return {"ok": True, "run": tag, "dir": d, "pid": p.pid, "note": "2-4 minutes; poll sonar_status"}


def t_status(args):
    d = _dir(args.get("run", ""))
    if not os.path.isdir(d):
        return {"ok": False, "error": "no such run"}
    st = _state(d)
    return {"ok": True, "run": args["run"], "state": st, "samples": _samples(d),
            "log": _log_tail(d) if st != "done" else []}


def t_report(args):
    d = _dir(args.get("run", ""))
    s = _json(os.path.join(d, "summary.json"))
    if not s:
        return {"ok": False, "error": "not finished", "state": _state(d), "samples": _samples(d)}
    return {"ok": True, "run": args["run"], "samples": s.get("samples"),
            "seconds": s.get("seconds"), "verts": s.get("clothVerts"),
            "max_depth_mm": s.get("maxDepthMM"), "events": s.get("events"),
            "detector": s.get("needle"), "ground_y": s.get("groundY"),
            "worst": (s.get("worst") or [])[:10], "timeline": _timeline(d)}


def t_events(args):
    d = _dir(args.get("run", ""))
    p = os.path.join(d, "sonar.jsonl")
    if not os.path.exists(p):
        return {"ok": False, "error": "no sonar.jsonl"}
    limit = int(args.get("limit", 40))
    part, ev = args.get("part", ""), args.get("ev", "")
    out = []
    for line in open(p, encoding="utf-8", errors="replace"):
        if len(out) >= limit:
            break
        try:
            o = json.loads(line)
        except Exception:
            continue
        if part and part not in o.get("part", ""):
            continue
        if ev and o.get("ev") != ev:
            continue
        out.append({k: o.get(k) for k in ("ev", "t", "part", "idx", "depth_mm", "x", "y", "z")})
    return {"ok": True, "count": len(out), "events": out}


def t_view(args):
    d = _dir(args.get("run", ""))
    if not os.path.isdir(d):
        return {"ok": False, "error": "no such run"}
    if args.get("strip"):
        a = ["--dir", d, "--strip", str(args["strip"]), "--angle", str(args.get("angle", 20))]
        if args.get("legs"):
            a.append("--legs")
    else:
        a = ["--dir", d, "--frame", str(args.get("frame", 1)), "--angle", str(args.get("angle", 20))]
        if args.get("legs"):
            a.append("--legs")
    out, err = _tool("scenesonar_view.py", a)
    return {"ok": bool(out), "png": (out or [""])[-1], "error": err}


def t_slice(args):
    d = _dir(args.get("run", ""))
    if not os.path.isdir(d):
        return {"ok": False, "error": "no such run"}
    a = ["--dir", d, "--frame", str(args.get("frame", 1))]
    if args.get("auto"):
        a.append("--auto")
    else:
        a += ["--view", args.get("view", "xz")]
        if args.get("slice"):
            a += ["--slice", args["slice"]]
        if args.get("thick"):
            a += ["--thick", str(args["thick"])]
    if args.get("scale"):
        a += ["--scale", str(args["scale"])]
    out, err = _tool("scenesonar_miasight.py", a)
    return {"ok": bool(out), "png": [x for x in (out or []) if x.lower().endswith(".png")], "error": err}


def t_clip(args):
    d = _dir(args.get("run", ""))
    if not os.path.isdir(d):
        return {"ok": False, "error": "no such run"}
    mode = args.get("mode", "gif")
    a = [mode, "--dir", d]
    if mode == "gif":
        a += ["--fps", str(args.get("fps", 10))]
    elif mode == "pair":
        a += ["--sample", str(args.get("sample", 1)), "--angle", str(args.get("angle", 20))]
    else:
        a += ["--top", str(args.get("top", 3))]
    out, err = _tool("scenesonar_clip.py", a)
    return {"ok": bool(out), "mode": mode,
            "files": [x for x in (out or []) if x.lower().endswith((".png", ".gif", ".mp4"))],
            "lines": out, "error": err}


def t_list(args):
    items = []
    if os.path.isdir(OUTROOT):
        for name in sorted(os.listdir(OUTROOT)):
            d = os.path.join(OUTROOT, name)
            if not os.path.isdir(d):
                continue
            s = _json(os.path.join(d, "summary.json"), {}) or {}
            items.append({"run": name, "state": _state(d), "samples": _samples(d),
                          "max_depth_mm": s.get("maxDepthMM")})
    return {"ok": True, "runs": items}


def t_config(args):
    return {"ok": True, "projectPath": PROJECT, "unityPath": UNITY, "outRoot": OUTROOT,
            "config_file": os.path.expanduser("~/.scenesonar/config.json")}


TOOLS = {
    "sonar_start": t_start, "sonar_status": t_status, "sonar_report": t_report,
    "sonar_events": t_events, "sonar_view": t_view, "sonar_slice": t_slice,
    "sonar_clip": t_clip, "sonar_list": t_list, "sonar_config": t_config,
}
