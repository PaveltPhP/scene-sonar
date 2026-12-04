#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SceneSonar MCP server (stdio).

Install:  pip install mcp
Run:      python -X utf8 server.py
Config:   ~/.scenesonar/config.json  (projectPath, unityPath, outRoot)
"""
import sys

import scenesonar_core as core
from mcp.server.mcpserver import MCPServer

srv = MCPServer(
    "scenesonar",
    version="0.2.1",
    instructions=(
        "Geometry telemetry for a 3D scene (Unity or Blender): per-frame penetration, gaps "
        "and contacts between a body and everything around it. Returns numbers, an event "
        "stream and point-cloud images. This is touch, not sight: it answers WHERE and WHEN, "
        "not how it looks. Unity: sonar_start -> sonar_status -> sonar_report. Blender: "
        "sonar_blender_scene (find objects) -> sonar_blender -> sonar_status -> sonar_report."
    ),
)


@srv.tool(description="Start a SceneSonar run (Unity in -batchmode, Play Mode). Takes 2-4 minutes. "
                      "The editor must be closed.")
def sonar_start(tag: str = "", scene: str = "", seconds: float = 8.0, motion: str = "",
                body: str = "", parts: str = "", skip: str = "", every: int = 1,
                capture: bool = False, cap_every: int = 3) -> dict:
    return core.t_start({"tag": tag, "scene": scene, "seconds": seconds, "motion": motion,
                         "body": body, "parts": parts, "skip": skip, "every": every,
                         "capture": capture, "cap_every": cap_every})


@srv.tool(description="Run state: running / done / failed, sample count, log tail.")
def sonar_status(run: str) -> dict:
    return core.t_status({"run": run})


@srv.tool(description="Result: max penetration, event counts, detector self-test, "
                      "10 worst points, timeline over time.")
def sonar_report(run: str) -> dict:
    return core.t_report({"run": run})


@srv.tool(description="Event stream: when a vertex entered or left another mesh.")
def sonar_events(run: str, part: str = "", ev: str = "", limit: int = 40) -> dict:
    return core.t_events({"run": run, "part": part, "ev": ev, "limit": limit})


@srv.tool(description="PNG of the point cloud. strip=\"1,60,120\" makes a frame strip; "
                      "legs=True crops to legs and floor.")
def sonar_view(run: str, frame: int = 1, strip: str = "", angle: float = 20.0,
               legs: bool = False) -> dict:
    return core.t_view({"run": run, "frame": frame, "strip": strip, "angle": angle, "legs": legs})


@srv.tool(description="PNG cross-section (slice=\"z=0.62\", scale=3) or auto = three sections "
                      "through the worst point.")
def sonar_slice(run: str, frame: int = 1, auto: bool = False, view: str = "xz",
                slice: str = "", thick: float = 0.0, scale: float = 1.0) -> dict:
    return core.t_slice({"run": run, "frame": frame, "auto": auto, "view": view,
                         "slice": slice, "thick": thick or None, "scale": scale})


@srv.tool(description="Clip from captured frames (gif), render-vs-pointcloud pair (pair), "
                      "or worst frames (worst).")
def sonar_clip(run: str, mode: str = "gif", fps: int = 10, sample: int = 1,
               angle: float = 20.0, top: int = 3) -> dict:
    return core.t_clip({"run": run, "mode": mode, "fps": fps, "sample": sample,
                        "angle": angle, "top": top})


@srv.tool(description="List runs with state and max penetration.")
def sonar_list() -> dict:
    return core.t_list({})


@srv.tool(description="Blender: measure per frame how deep a mesh (cloth, hair, props) sits "
                      "inside the body. Writes the same run files as Unity, so sonar_status / "
                      "sonar_report / sonar_events / sonar_view / sonar_slice work unchanged. "
                      "live=True runs inside the open Blender in slices (UI stays responsive); "
                      "blend=path makes a headless run. Call sonar_blender_scene first to learn "
                      "object names. Checks detector self-test: detector.rate must be >=95 %.")
def sonar_blender(tag: str = "", blend: str = "", live: bool = False,
                  body: str = "", probes: str = "", frames: str = "", every: int = 1,
                  fps: int = 24, motion: str = "", action: str = "", skip: str = "",
                  skip_obj: str = "", capture: bool = False, cap_every: int = 3,
                  needle: bool = True, enter_mm: float = 2.0, exit_mm: float = 0.5,
                  body_stride: int = 2, chunk_frames: int = 10) -> dict:
    return core.t_blender({"tag": tag, "blend": blend, "live": live, "body": body,
                           "probes": probes, "frames": frames, "every": every,
                           "fps": fps, "motion": motion, "action": action, "skip": skip,
                           "skip_obj": skip_obj, "capture": capture,
                           "cap_every": cap_every, "needle": needle,
                           "enter_mm": enter_mm, "exit_mm": exit_mm,
                           "body_stride": body_stride, "chunk_frames": chunk_frames})


@srv.tool(description="Blender scene contents: objects, vertices/triangles, materials with "
                      "triangle counts (use them to choose skip), armatures, frame range, "
                      "actions. Works on the open Blender (live) or on a .blend file.")
def sonar_blender_scene(blend: str = "", live: bool = True) -> dict:
    return core.t_blender_scene({"blend": blend, "live": live})


@srv.tool(description="Show the resolved configuration (project, Unity path, output root).")
def sonar_config() -> dict:
    return core.t_config({})


def main():
    srv.run("stdio")


if __name__ == "__main__":
    main()
