# SceneSonar

[![PyPI](https://img.shields.io/pypi/v/scenesonar-mcp)](https://pypi.org/project/scenesonar-mcp/)
[![GitHub release](https://img.shields.io/github/v/release/PaveltPhP/scene-sonar)](https://github.com/PaveltPhP/scene-sonar/releases)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

**Geometry telemetry for AI agents working in a Unity or Blender scene.**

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

It does **not** judge appearance — no lighting, no shader effects, no "looks right".
But every point does know its **surface albedo** (texture sampled at UV0 × material
tint), its material, UV, normal, unsigned distance to the body, ray-vote confidence
and the nearest body triangle. So "red hotspot" has an address and a colour, not
just a number.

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

## Blender

The Blender adapter writes exactly the same run files, so every reader and every tool
after the run works unchanged. The only difference is the launch.

| mode | command | when |
|---|---|---|
| headless | `sonar_blender(blend="D:/scene.blend", body="Body", frames="1-48")` | saved file, reproducible, fastest |
| live | `sonar_blender(live=True, frames="1-120", chunk_frames=10)` | the scene you have open; Blender's UI stays responsive between slices |

`sonar_blender_scene` first prints objects, triangle counts and per-material triangle
counts (useful to pick `skip`), armatures, frame range and actions.

```json
{
  "engine": "blender",
  "samples": 48,
  "max_depth_mm": 24.36,
  "clothVerts": 19256,
  "events": { "enter": 161, "exit": 161 },
  "detector": { "rate": 100.0, "deep_rate": 79.1 },
  "worst": [{ "depth_mm": 24.4, "pos": [0.089, 0.738, -0.146],
              "material": "Legs", "clothBone": "MIAg_l_2", "bodyBone": "l_thightwist1" }]
}
```

Live mode needs the *MCP for Blender* add-on (`BlenderMCP`, socket `127.0.0.1:9876`);
headless needs only `blender.exe`. Both modes give identical numbers on the same
frames. Details, spec fields and the Blender-specific pitfalls:
[`docs/BLENDER.md`](docs/BLENDER.md).

## Output format

```
<out>/
  frames.csv      per-sample aggregates
  sonar.jsonl     events: enter/exit, time, part, vertex, position, depth
  pNNNN.bin       point cloud per sample (MIAS v2, see below)
  summary.json    totals, worst points, detector self-test
  cap/cNNNN.png   optional rendered frames, captured on the same sample
```

Classes in the point cloud: `0` body, `1` measured meshes, `2` environment, `3` floor.

### Point cloud channels (MIAS v2)

`pNNNN.bin` starts with `MIAS`, version 2, then a string table and a channel
table (`name, type, components`), then the per-point rows. Mandatory:
`x,y,z` (f32), `depth` (f32, metres), `class` (i32). Everything else is a free
channel, appended and never reordered, so a reader that does not know a channel
skips it by its declared size:

| channel | type | what it adds to the diagnosis |
|---|---|---|
| `color` | u8 ×4 | **true albedo**: material texture sampled at UV0 × tint |
| `uv` | f32 ×2 | texture coordinate of the vertex |
| `normal` | f32 ×3 | surface normal (world) |
| `material`, `part`, `bone`, `vert` | i32 | which material/object/bone/vertex this point is |
| `ud` | f32 | unsigned distance to the body surface (metres) |
| `votes`, `rays` | i32 | how many of the 6 rays voted "inside" / hit the body at all |
| `weight` | f32 | largest skin weight (how rigidly the vertex is bound) |
| `speed` | f32 | vertex speed, m/s (dynamics) |
| `frame`, `time` | i32 / f32 | frame index and sample time |
| `nearMat`, `nearBone`, `nearTri` | i32 | body material/bone/triangle nearest to the point |

So a "red hotspot" can be explained without a render: which garment material, which
body bone it went into, how far, how confident the sign is, and whether a texture
was actually at that spot. The viewer honours the channels out of the box
(`--color` for albedo, `--chan ud|votes|speed|weight|nearTri` for any numeric channel).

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

The Blender adapter does the same with `mathutils.bvhtree.BVHTree`: nearest surface point,
sign by the nearest triangle, deep points by the same 6-ray first-hit test, points written
Y-up because Blender is Z-up.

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
- Unity and Blender; the run format is engine-agnostic, so other adapters only need to
  write the same files (`frames.csv`, `sonar.jsonl`, `pNNNN.bin`, `env.bin`, `summary.json`).

## Support

SceneSonar is free and MIT-licensed. If it saved you a debugging night, you can
support further work on it:

[Boosty](https://boosty.to/paveltphp)

## License

MIT — see [LICENSE](LICENSE).
