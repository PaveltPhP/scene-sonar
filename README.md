# SceneSonar

[![PyPI](https://img.shields.io/pypi/v/scenesonar-mcp)](https://pypi.org/project/scenesonar-mcp/)
[![GitHub release](https://img.shields.io/github/v/release/PaveltPhP/scene-sonar)](https://github.com/PaveltPhP/scene-sonar/releases)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

**Geometry telemetry for AI agents working in a Unity scene.**

SceneSonar measures, per frame, where one mesh is relative to another: penetration depth,
gaps, contacts. It then hands the result to an agent in a form it can actually read —
counts, an event stream, and point-cloud images — instead of a rendered picture.

It is **touch, not sight**. It answers *where* and *when*, not *how it looks*. That is
the whole point: a cloth solver can be perfectly happy while a hem cuts through a knee,
because the solver collides with capsule proxies, not with the mesh you see.

![render vs sonar](media/render-vs-sonar.png)

*Left: a rendered frame. Right: the same frame measured — red marks where cloth is inside
the body, up to 72 mm. None of it is visible on the left.*

```
renderer  ─┐
           ├─ SceneSonar ─→  numbers (mm) + events (t, part, pos) + point clouds (PNG)
skin mesh ─┘                        │
                                    └─→  MCP tools → any agent
```

## What it catches

- cloth inside a body, a leg through a skirt, a hem cutting a knee;
- gaps that should not exist (fabric floating 3 cm off the skin);
- body through furniture, feet through the floor, props not in the hand;
- **when** it starts and **whether it resolves** — not just "it clips now";
- the class of bugs the physics engine cannot see: proxy colliders smaller than the mesh.

It does **not** see materials, lighting, hair alpha, or whether something "looks right".

## Install

Unity package (UPM):

```
# OpenUPM (recommended)
openupm add com.paveltphp.scenesonar

# or git URL in Package Manager
https://github.com/PaveltPhP/scene-sonar.git?path=/unity
```

MCP server (Python 3.9+):

```
pip install scenesonar-mcp
```

## Configure

`~/.scenesonar/config.json`:

```json
{
  "projectPath": "D:/MyGame",
  "unityPath": "C:/Program Files/Unity/Hub/Editor/6000.0.0f1/Editor/Unity.exe",
  "outRoot": "D:/SceneSonarRuns"
}
```

Add the server to your agent (Claude Desktop, Cursor, OpenCode, …):

```json
{
  "mcpServers": {
    "scenesonar": {
      "command": "scenesonar-mcp"
    }
  }
}
```

## Quickstart

1. Close the Unity editor (batch mode needs it closed).
2. Ask the agent to run:

```
sonar_start scene="Assets/Scenes/MyScene.unity" seconds=8 motion="l_thigh:25:0.35" parts="Dress" capture=true
sonar_status run="run_..."
sonar_report run="run_..."
sonar_view   run="run_..." strip="1,60,120" legs=true
```

3. Read the report:

```json
{
  "samples": 241,
  "max_depth_mm": 71.9,
  "events": { "enter": 6617, "exit": 6471 },
  "detector": { "rate": 99.4, "deep_rate": 86.3 },
  "worst": [{ "depth_mm": 71.9, "pos": [-1.998, 0.636, 0.582],
              "material": "Legs", "bodyBone": "pelvis" }]
}
```

## Output format

```
<out>/
  frames.csv      per-sample aggregates
  sonar.jsonl     events: enter/exit, time, part, vertex, position, depth
  pNNNN.bin       point cloud per sample (MIAS: x,y,z,depth,class)
  summary.json    totals, worst points, detector self-test
  cap/cNNNN.png   optional rendered frames, captured on the same sample
```

Classes in the point cloud: `0` body, `1` measured meshes, `2` environment, `3` floor.

## How it works

- the body is baked (`BakeMesh`) and put into a flat CSR triangle grid (20 mm cells);
- every vertex of every nearby renderer is queried for the nearest surface point and sign;
- `enter` fires above 2 mm, `exit` below 0.5 mm (hysteresis, no chatter);
- points farther than 20 mm from the surface are resolved by a **6-ray first-hit orientation
  test** (front face = outside, back face = inside), so deep penetration is reported as-is
  (a leg 72 mm inside a skirt is 72 mm, not "unreliable"). Parity counting is not used:
  bodies assembled from separate open shells break it;
- the nearest triangle search expands until it is provably the closest one (an early
  "first non-empty cell" stop can return a far triangle from a neighbouring body part);
- a self-test places probe points 12 mm and 45 mm inside the body and checks that they are
  seen; it only probes garment vertices within 20 mm of the surface (a point 80 mm away can
  legitimately probe into a neighbouring crease). 12 mm is the acceptance criterion (≥95 %),
  45 mm is informational and lower on thin limbs by design.

## Limits

- measures geometry, not appearance;
- needs the body mesh to enclose its volume; internal shells (eyes, mouth cavity, hidden body
  dummies) should be excluded via `skip` — they add noise to the nearest-surface query. The
  inside test itself no longer needs a watertight mesh;
- by default every renderer near the body is measured; narrow it with `parts="Dress"`
  (substring match on renderer or material names) to keep piercings, eyelashes and
  accessories out of the report;
- thin parts (fingers) can miss the 45 mm self-test;
- one body vs everything else; self-intersection of the same mesh is not detected yet;
- Unity only (the file format is engine-agnostic; adapters are welcome).

## Support

SceneSonar is free and MIT-licensed. If it saved you a debugging night, you can
support further work on it:

[Boosty](https://boosty.to/paveltphp)

## License

MIT — see [LICENSE](LICENSE).
