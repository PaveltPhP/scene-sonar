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
    version="0.1.0",
    instructions=(
        "Geometry telemetry for a Unity scene: per-frame penetration, gaps and contacts "
        "between a body and everything around it. Returns numbers, an event stream and "
        "point-cloud images. This is touch, not sight: it answers WHERE and WHEN, not how "
        "it looks. Start with sonar_start, poll sonar_status, then sonar_report."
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


@srv.tool(description="Show the resolved configuration (project, Unity path, output root).")
def sonar_config() -> dict:
    return core.t_config({})


def main():
    srv.run("stdio")


if __name__ == "__main__":
    main()
