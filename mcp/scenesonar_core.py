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
# Blender adapter. Sourced from the repository checkout (<repo>/blender) or,
# for a pip install, from the installed modules next to this file.
BLENDER_DIR = os.environ.get("SCENESONAR_BLENDER_DIR") or os.path.normpath(
    os.path.join(HERE, "..", "blender"))


def _blender_script():
    """Path to scenesonar_blender.py: repo checkout first, then the installed module."""
    for d in (BLENDER_DIR, HERE):
        p = os.path.join(d, "scenesonar_blender.py")
        if os.path.exists(p):
            return p
    return ""

try:
    import scenesonar_link as bl          # BlenderMCP addon socket, 127.0.0.1:9876
except Exception:                          # everything else keeps working without Blender
    try:
        sys.path.insert(0, BLENDER_DIR)
        sys.path.insert(0, HERE)
        import scenesonar_link as bl
    except Exception:
        bl = None

BLENDER_CANDIDATES = [
    r"C:\Program Files\Blender Foundation\Blender 5.3\blender.exe",
    r"C:\Program Files\Blender Foundation\Blender 5.1\blender.exe",
    r"C:\Program Files\Blender Foundation\Blender 4.5\blender.exe",
    "/Applications/Blender.app/Contents/MacOS/Blender",
    "/usr/bin/blender",
]
# Empty by default: skipping skin submeshes punches holes and breaks the rays.
BLENDER_SKIP = ""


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
BLENDER = os.environ.get("SCENESONAR_BLENDER") or CFG.get("blenderPath", "")


def _blender_exe():
    if BLENDER and os.path.exists(BLENDER):
        return BLENDER
    for c in BLENDER_CANDIDATES:
        if os.path.exists(c):
            return c
    for base in (r"C:\Program Files\Blender Foundation", "/opt/blender", "/usr/local/blender"):
        if not os.path.isdir(base):
            continue
        for v in sorted(os.listdir(base), reverse=True):
            p = os.path.join(base, v, "blender.exe")
            if os.path.exists(p):
                return p
    return ""


# ---------------------------------------------------------------- utils

def _pid_alive(pid):
    try:
        out = subprocess.run(["tasklist", "/FI", "PID eq %d" % int(pid)],
                             capture_output=True, timeout=20,
                             creationflags=0x08000000).stdout
        # No text=True: tasklist prints its header in the console code page
        # (cp866), and decoding it as UTF-8 raised before the comparison.
        return str(int(pid)).encode() in (out or b"")
    except Exception:
        return False


def _unity_busy():
    try:
        out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq Unity.exe"],
                             capture_output=True, timeout=20,
                             creationflags=0x08000000).stdout
        return b"Unity.exe" in (out or b"")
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
    prog = _json(os.path.join(d, "progress.json"), {}) or {}
    if prog.get("state") == "failed":
        return "failed"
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
    for name in ("sonar.log", "batch.log"):
        p = os.path.join(d, name)
        if not os.path.exists(p):
            continue
        raw = open(p, "rb").read().decode("utf-8", "replace").splitlines()
        keep = [l for l in raw if "SceneSonar]" in l or "error CS" in l
                or "Traceback" in l or "Error" in l]
        return keep[-n:]
    return []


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
    info = _json(os.path.join(d, "run.json"), {}) or {}
    return {"ok": True, "run": args["run"], "state": st, "samples": _samples(d),
            "engine": info.get("engine", "unity"),
            "progress": _json(os.path.join(d, "progress.json")),
            "log": _log_tail(d) if st != "done" else []}


def t_report(args):
    d = _dir(args.get("run", ""))
    s = _json(os.path.join(d, "summary.json"))
    if not s:
        return {"ok": False, "error": "not finished", "state": _state(d), "samples": _samples(d)}
    return {"ok": True, "run": args["run"], "engine": s.get("engine", "unity"),
            "samples": s.get("samples"),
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
            i = _json(os.path.join(d, "run.json"), {}) or {}
            items.append({"run": name, "state": _state(d), "samples": _samples(d),
                          "max_depth_mm": s.get("maxDepthMM"),
                          "engine": s.get("engine", i.get("engine", "unity")),
                          "mode": i.get("mode", ""),
                          "needle_rate": (s.get("needle") or {}).get("rate")})
    return {"ok": True, "runs": items}


# ---------------------------------------------------------------- Blender

def _blender_missing():
    """Empty string when the adapter is usable, otherwise the error text."""
    if _blender_script():
        return ""
    return ("Blender adapter not found (looked in %s and %s). Install the package with "
            "Blender support, or set SCENESONAR_BLENDER_DIR to the blender/ folder of the "
            "repository" % (BLENDER_DIR, HERE))


def _blender_code(expr):
    """Code executed inside the running Blender through the addon socket."""
    d = os.path.dirname(_blender_script()) or BLENDER_DIR
    return ("import sys\n"
            "sys.path.insert(0, r'%s')\n"
            "import scenesonar_blender as B\n"
            "%s\n") % (d, expr)


def t_blender_scene(args):
    """What the Blender scene has: body candidates, probes, materials, frames."""
    miss = _blender_missing()
    if miss:
        return {"ok": False, "error": miss}
    live = args.get("live", True)
    blend = (args.get("blend") or "").strip()
    if live and bl is not None and bl.ping():
        try:
            out = bl.execute(_blender_code("B._marker(B.scene_report())"), timeout=300)
        except Exception as e:
            return {"ok": False, "error": "Blender: %s" % e}
        rep = bl.marker(out)
        if rep is None:
            return {"ok": False, "error": "no report came back", "raw": out[-600:]}
        return dict(rep, ok=True, live=True)
    if not blend:
        return {"ok": False, "error": "Blender is not answering on 127.0.0.1:9876. "
                                      "Open Blender, or pass blend=path to a .blend file"}
    exe = _blender_exe()
    if not exe:
        return {"ok": False, "error": "blender executable not found (SCENESONAR_BLENDER)"}
    rep_path = os.path.join(os.path.expanduser("~"), ".scenesonar",
                            "scene_%d.json" % int(time.time() * 1000))
    os.makedirs(os.path.dirname(rep_path), exist_ok=True)
    env = os.environ.copy()
    env["SCENESONAR_REPORT"] = rep_path
    env["PYTHONIOENCODING"] = "utf-8"
    cmd = [exe, "--background", blend, "--python",
           _blender_script(), "--", "--report"]
    r = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=900,
                       encoding="utf-8", errors="replace", creationflags=0x08000000)
    rep = _json(rep_path)
    try:
        if os.path.exists(rep_path):
            os.remove(rep_path)
    except Exception:
        pass
    if rep is None:
        tail = ((r.stdout or "") + (r.stderr or ""))[-800:]
        return {"ok": False, "error": "Blender produced no report", "raw": tail}
    return dict(rep, ok=True, live=False)


def t_blender(args):
    """Start a Blender run: live (open Blender, sliced) or headless (.blend file)."""
    miss = _blender_missing()
    if miss:
        return {"ok": False, "error": miss}
    tag = (args.get("tag") or "").strip() or time.strftime("bl_%Y%m%d_%H%M%S")
    d = _dir(tag)
    if os.path.isdir(d) and os.listdir(d):
        return {"ok": False, "error": "run already exists: " + tag}
    blend = (args.get("blend") or "").strip()
    live = bool(args.get("live")) or not blend
    if live and (bl is None or not bl.ping()):
        return {"ok": False,
                "error": "Blender is not answering on 127.0.0.1:9876. Open Blender with the "
                         "MCP addon, or pass blend=path to a .blend (headless run)"}
    exe = "" if live else _blender_exe()
    if not live and not exe:
        return {"ok": False, "error": "blender executable not found (SCENESONAR_BLENDER)"}

    os.makedirs(d, exist_ok=True)
    spec = {
        "out": d, "engine": "blender", "blend": blend,
        "body": args.get("body") or "", "probes": args.get("probes") or "",
        "skip": args.get("skip") if args.get("skip") is not None else BLENDER_SKIP,
        "skip_obj": args.get("skip_obj") or "",
        "frames": args.get("frames") or "", "every": int(args.get("every", 1)),
        "fps": int(args.get("fps", 24)),
        "enter_mm": float(args.get("enter_mm", 2.0)),
        "exit_mm": float(args.get("exit_mm", 0.5)),
        "needle": bool(args.get("needle", True)),
        "motion": args.get("motion") or "", "action": args.get("action") or "",
        "capture": bool(args.get("capture", False)),
        "cap_every": int(args.get("cap_every", 3)),
        "body_stride": int(args.get("body_stride", 2)),
    }
    spec_path = os.path.join(d, "spec.json")
    with open(spec_path, "w", encoding="utf-8") as f:
        json.dump(spec, f, ensure_ascii=False, indent=1)

    env = os.environ.copy()
    env["SCENESONAR_SPEC"] = spec_path
    env["PYTHONIOENCODING"] = "utf-8"
    if live:
        cmd = [PY, "-X", "utf8", os.path.join(os.path.dirname(_blender_script()), "scenesonar_daemon.py"),
               "--dir", d, "--budget", str(int(args.get("chunk_frames", 10)))]
    else:
        cmd = [exe, "--background", blend, "--python", _blender_script()]
    log = open(os.path.join(d, "sonar.log"), "wb")
    p = subprocess.Popen(cmd, env=env, cwd=os.path.dirname(_blender_script()) or None, stdout=log,
                         stderr=subprocess.STDOUT,
                         creationflags=0x00000008 | 0x00000200)   # DETACHED | NEW_GROUP
    info = {"tag": tag, "dir": d, "pid": p.pid, "engine": "blender",
            "mode": "live" if live else "headless", "blend": blend,
            "body": spec["body"], "probes": spec["probes"],
            "frames": spec["frames"], "motion": spec["motion"],
            "started": time.time()}
    json.dump(info, open(os.path.join(d, "run.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    return {"ok": True, "run": tag, "dir": d, "pid": p.pid, "mode": info["mode"],
            "note": ("live Blender: sliced by %s frames, UI stays responsive"
                     % args.get("chunk_frames", 10)) if live else
                    "headless Blender: started, poll sonar_status",
            "next": "sonar_status(%s) -> sonar_report(%s)" % (repr(tag), repr(tag))}


def t_config(args):
    return {"ok": True, "projectPath": PROJECT, "unityPath": UNITY,
            "blenderPath": _blender_exe(), "blenderScript": _blender_script(), "outRoot": OUTROOT,
            "blenderLive": bool(bl is not None and bl.ping()),
            "config_file": os.path.expanduser("~/.scenesonar/config.json")}


TOOLS = {
    "sonar_start": t_start, "sonar_status": t_status, "sonar_report": t_report,
    "sonar_events": t_events, "sonar_view": t_view, "sonar_slice": t_slice,
    "sonar_clip": t_clip, "sonar_list": t_list, "sonar_config": t_config,
    "sonar_blender": t_blender, "sonar_blender_scene": t_blender_scene,
}
