# Quickstart (manual, without MCP)

1. Install the package: `openupm add com.paveltphp.scenesonar`, or add to `Packages/manifest.json`:

```json
"com.paveltphp.scenesonar": "https://github.com/PaveltPhP/scene-sonar.git?path=/unity"
```

2. Close the Unity editor.

3. Run in batch mode:

```powershell
$env:SCENESONAR_OUT     = "D:/runs/run1"
$env:SCENESONAR_SCENE   = "Assets/Scenes/MyScene.unity"
$env:SCENESONAR_SECONDS = "8"
$env:SCENESONAR_BODY    = "Body"                # renderer name; empty = largest skinned mesh
$env:SCENESONAR_PARTS   = "Dress,Stocking"      # only these renderers/materials; empty = all
$env:SCENESONAR_SKIP    = "Eye,Mouth,Teeth"     # materials that are not a real surface
$env:SCENESONAR_MOTION  = "l_thigh:25:0.35"     # optional bone swing
$env:SCENESONAR_CAPTURE = "1"                   # also save rendered frames

& "C:/Program Files/Unity/Hub/Editor/6000.0.0f1/Editor/Unity.exe" `
  -batchmode -projectPath "D:/MyGame" `
  -executeMethod SceneSonar.Editor.SonarRun.Run `
  -logFile "D:/runs/run1/batch.log"
```

4. Read `summary.json`. `maxDepthMM` is the deepest penetration; `needle.rate` is the
   detector self-test (should be > 95 %). If it is not, fix `SCENESONAR_SKIP` first.

5. Look at the point cloud:

```powershell
python -X utf8 mcp/scenesonar_view.py --dir D:/runs/run1 --frame 30 --angle 20
python -X utf8 mcp/scenesonar_miasight.py --dir D:/runs/run1 --frame 30 --auto
python -X utf8 mcp/scenesonar_clip.py gif --dir D:/runs/run1
```

# In the editor

`Tools → SceneSonar → Run in Play Mode` does the same with the active scene and writes to
`<project>/SceneSonarOutput/<timestamp>`.

# Blender (manual, without MCP)

1. Write a spec file (see `blender/README.md` for every key):

```json
{
  "out": "D:/runs/bl1",
  "body": "Body",
  "probes": "",
  "frames": "1-48",
  "fps": 24,
  "motion": "l_thigh:25:0.5",
  "skip": "",
  "skip_obj": "",
  "needle": true
}
```

2. Run it headless, or inside the open Blender:

```powershell
$env:SCENESONAR_SPEC = "D:/runs/bl1/spec.json"
& "C:/Program Files/Blender Foundation/Blender 5.3/blender.exe" `
  --background "D:/models/scene.blend" `
  --python "D:/repos/scene-sonar/blender/scenesonar_blender.py"
```

3. Read the result with the same scripts as Unity:

```powershell
python -X utf8 mcp/scenesonar_view.py --dir D:/runs/bl1 --frame 13 --sheet
python -X utf8 mcp/scenesonar_miasight.py --dir D:/runs/bl1 --frame 13 --auto
```

Check `summary.json`: `needle.rate` must be ≥ 95 %, otherwise the detector is being lied
to by the surface (usually a skipped submesh leaving a hole).
