#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Runs a SceneSonar run inside an ALREADY OPEN Blender, in slices.

The MCP server starts this process detached and answers the agent immediately.
The daemon sends `execute_code` commands to the BlenderMCP addon one at a time;
each command measures the next N frames (10 by default) and returns progress.
Between slices Blender's UI stays responsive, and the run state (BVH, counters)
lives inside Blender, in the scenesonar_blender module.

Progress goes to progress.json in the run directory, the log to sonar.log.
"""
import argparse
import json
import os
import sys
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import scenesonar_link as L  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True, help="run directory (holds spec.json)")
    ap.add_argument("--budget", type=int, default=10, help="frames per slice")
    ap.add_argument("--timeout", type=float, default=3600.0)
    a = ap.parse_args()

    d = a.dir
    spec_path = os.path.join(d, "spec.json")
    with open(spec_path, encoding="utf-8") as f:
        spec = json.load(f)

    def say(msg):
        print(msg, flush=True)
        try:
            with open(os.path.join(d, "sonar.log"), "a", encoding="utf-8") as f:
                f.write(msg + "\n")
        except Exception:
            pass

    def write_progress(obj):
        try:
            with open(os.path.join(d, "progress.json"), "w", encoding="utf-8") as f:
                json.dump(obj, f, ensure_ascii=False)
        except Exception:
            pass

    tools = os.path.dirname(os.path.abspath(__file__))
    # First slice reloads the module so edits on disk are picked up; later slices
    # must reuse the same module object or the run state is lost.
    code = ("import sys, importlib\n"
            "sys.path.insert(0, r'%s')\n"
            "import scenesonar_blender as B\n"
            "if r'%s' not in getattr(B, '_LIVE', {}):\n"
            "    B = importlib.reload(B)\n"
            "B.live_chunk(r'%s', %d)\n") % (tools, spec["out"], spec_path, a.budget)

    fails = 0
    while True:
        try:
            out = L.execute(code, timeout=a.timeout)
        except Exception as e:
            fails += 1
            say("[SceneSonar] slice failed (%d): %s" % (fails, e))
            if fails >= 3:
                write_progress({"state": "failed", "error": str(e)})
                return 1
            continue
        for line in out.splitlines():
            if line.strip():
                say(line.rstrip())
        prog = L.marker(out)
        if prog is None:
            fails += 1
            say("[SceneSonar] no progress marker in the answer (%d)" % fails)
            if fails >= 3:
                write_progress({"state": "failed", "error": "no @MIA marker"})
                return 1
            continue
        fails = 0
        prog = dict(prog)
        prog["state"] = prog.get("state") or ("done" if prog.get("done") else "running")
        write_progress(prog)
        if prog.get("error"):
            return 1
        if prog.get("done") or prog.get("state") == "done":
            return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        traceback.print_exc()
        sys.exit(1)
