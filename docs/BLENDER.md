# SceneSonar for Blender

The same geometry telemetry as the Unity recorder, inside Blender: every frame it
measures how deep one mesh sits inside another — a garment, hair or a prop inside
the body — and writes the same run files. Every reader (`scenesonar_miasight.py`,
`scenesonar_view.py`, `scenesonar_clip.py`) and every MCP tool that comes after
`sonar_blender` works unchanged.

It is **touch, not sight**: numbers, an event stream and point clouds. It answers
*where* and *when*, not *how it looks*.

```
body mesh ─┐
           ├─ evaluated meshes ─ BVH ─ per-vertex depth + inside test ─ run files ─ MCP
probes   ─┘
```

## Requirements

- Blender 4.x or 5.x (tested on 5.3, Windows).
- For the **live** mode: the *MCP for Blender* add-on (`BlenderMCP`, socket
  `127.0.0.1:9876`). Headless mode needs nothing but `blender.exe`.

## Two modes

| mode | when | how |
|---|---|---|
| **headless** | a saved `.blend`, reproducible runs, fastest | `blender -b scene.blend --python mcp/scenesonar_blender.py` |
| **live** | the scene you are working on, unsaved state | MCP tool `sonar_blender(live=True)`; the run is sliced into chunks of N frames, so Blender's UI stays responsive between slices |

Both produce identical numbers (checked: 24 frames, same motion — 20.94 mm, 144 events
in both modes).

## Manual run (without MCP)

```powershell
$spec = @{
  out     = "I:/runs/blender1"
  body    = "MiaBody"          # empty = the largest skinned mesh
  probes  = ""                 # empty = everything visible near the body
  frames  = "1-48"
  every   = 1
  fps     = 24
  motion  = "l_thigh:25:0.5"   # bone:degrees:Hz, optional
  skip    = ""                 # empty on purpose, see Pitfalls
  skip_obj= "PP"               # objects that must not be measured (jewellery)
  needle  = $true
  capture = $false
} | ConvertTo-Json
$spec | Set-Content I:/runs/spec.json -Encoding utf8

$env:SCENESONAR_SPEC = "I:/runs/spec.json"
& "C:/Program Files/Blender Foundation/Blender 5.3/blender.exe" `
  --background "D:/models/MIA_v156_weights.blend" `
  --python "D:/repos/scene-sonar/mcp/scenesonar_blender.py"
```

Inspect a scene without running anything:

```powershell
$env:SCENESONAR_REPORT = "I:/runs/scene.json"
& blender.exe --background scene.blend --python mcp/scenesonar_blender.py -- --report
```

The report lists objects, vertex/triangle counts, per-material triangle counts (use
them to choose `skip`), armatures, frame range and actions.

## Spec fields

| key | default | meaning |
|---|---|---|
| `out` | — | run directory (required) |
| `body` | largest skinned mesh | object(s) forming the surface, comma-separated |
| `probes` | auto | what is measured; `CURVE` objects (hair) work, `to_mesh` gives vertices |
| `frames` | whole scene range | `"1-120"`, `"1,10,50-60"` |
| `every` | 1 | use every N-th frame |
| `fps` | 24 | animation rate used for time and motion phase |
| `motion` | — | `bone:degrees:Hz` — swing a bone around its local X |
| `action` | — | assign an action to every armature (restored after the run) |
| `skip` | `""` | body materials that must NOT count as surface (substring, comma-separated) |
| `skip_obj` | `""` | object names that must NOT be measured |
| `enter_mm` / `exit_mm` | 2.0 / 0.5 | hysteresis for enter/exit events |
| `needle` | true | detector self-test (12 mm and 45 mm inside) |
| `capture` / `cap_every` | false / 3 | also render frames to `cap/` (Workbench) |
| `body_stride` | 2 | thin body points in the cloud (every N-th vertex) |

## Output contract

Identical to the Unity adapter, so the readers are shared:

```
frames.csv     sample,frame,time,clothVerts,inside15,over3,over8,maxDepthMM,meanInsideMM,...
sonar.jsonl    {"ev":"enter"|"exit","t":..,"sample":..,"part":..,"idx":..,"x","y","z","depth_mm"}
pNNNN.bin      MIAS cloud: header "MIAS", version 1, count, then x,y,z,depth,class
               (Unity writes version 2 with a channel table; readers accept both)
env.bin        environment: class 2 = room, class 3 = floor
summary.json   totals, events, needle, worst points, materials, body/probes
progress.json  live mode: state, sample, frame, frames_total
```

**Coordinates are Y-up.** Blender is Z-up, so points are written as `(x, z, -y)`;
`scenesonar_view.py` and the rest expect exactly that and need no changes.

## MCP tools

`sonar_blender_scene` — objects and materials of the live scene, or of a `.blend`.

`sonar_blender` — start a run:

```
sonar_blender(blend="...", body="MiaBody", frames="1-48",
              motion="l_thigh:25:0.5", skip_obj="PP")
sonar_blender(live=True, frames="1-120", chunk_frames=10)
```

Then the usual `sonar_status` → `sonar_report` → `sonar_view` / `sonar_slice` /
`sonar_events`.

## Pitfalls (earned on Mia, 04.12.2026)

1. **Do not skip skin submeshes.** Skipping is the default trap: inside/outside is
   decided by rays, and a hole in the body makes surface orientation random. On
   `MIA_v156` the 12 mm needle rate fell from 100 % to 87 % once a "hidden" shell was
   skipped. The specific case: **`SH_G9FemGen`** (`Body_SH_G9FemGen`,
   `Legs_SH_G9FemGen`) is not interior geometry — it draws the thighs and the crotch.
   Skip it and the body has holes exactly there.
2. **Check `detector.rate` before believing anything.** It must be ≥ 95 %. `deep_rate`
   (45 mm) is informational: on arms and thighs a 45 mm point simply leaves the body,
   so ~79 % there is expected, not a bug.
3. **Measure evaluated geometry.** Clothing moves by modifiers (armature, cloth,
   subsurf); `evaluated_get(depsgraph).to_mesh()` is the only honest source. Vertex
   groups for bone names are only usable when the evaluated vertex count matches the
   original.
4. **Deep points need rays, not normals.** Beyond ~20 mm the nearest-triangle normal
   lies. The adapter then asks six rays and takes the orientation of the first hit
   (front = outside, back = inside), majority vote — the same `Inside6` idea as the
   Unity recorder. Parity counting is not used: a body assembled from separate open
   shells breaks it.
5. **Hair curves are valid probes.** A `CURVE` object without faces still yields
   vertices through `to_mesh()`, which is all the measurement needs.
6. **The floor grid is a view, not a measurement.** It is written as class 3 (±0.3 m
   under the feet) so the figure is not lost in a wide plane.
7. **Live mode restores the scene.** Frame, the motion bone and any swapped action are
   put back when the run finishes.

## Files

| file | role |
|---|---|
| `scenesonar_blender.py` | the adapter: BVH, per-vertex depth, events, point clouds, self-test |
| `scenesonar_link.py` | socket client for the BlenderMCP add-on (`ping`, `execute_code`) |
| `scenesonar_daemon.py` | live mode: drives a running Blender in slices via the socket |
