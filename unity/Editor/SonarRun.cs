// SonarRun.cs — batch/menu entry point for SceneSonar.
//
// Batch:
//   Unity.exe -batchmode -projectPath <project> \
//     -executeMethod SceneSonar.Editor.SonarRun.Run \
//     -logFile <out>\batch.log
//
// Env:
//   SCENESONAR_SCENE     scene path (default: active scene)
//   SCENESONAR_OUT       output folder
//   SCENESONAR_SECONDS   seconds to record (default 8)
//   SCENESONAR_EVERY     sample every N frames (default 1)
//   SCENESONAR_BODY      body renderer name (default: largest skinned mesh)
//   SCENESONAR_PARTS     comma-separated renderer/material patterns to measure (default: all)
//   SCENESONAR_SKIP      comma-separated material patterns to ignore
//   SCENESONAR_MOTION    "bone:deg:hz" (optional)
//   SCENESONAR_CAPTURE   1 = also save rendered frames
//   SCENESONAR_CAPEVERY  capture every N samples (default 3)
using System;
using System.Globalization;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;

namespace SceneSonar.Editor
{
    public static class SonarRun
    {
        static SceneSonarRecorder _rt;
        static double _t0;
        static string _outDir;
        static float _seconds;
        static bool _attached, _finished, _askedOnce;
        static string _motion = "";
        static string _body = "";
        static string _parts = "";
        static string _skip = "";
        static bool _capture;
        static int _capEvery = 3;

        [MenuItem("Tools/SceneSonar/Run in Play Mode")]
        public static void RunMenu()
        {
            Run();
        }

        public static void Run()
        {
            _outDir = Env("SCENESONAR_OUT", System.IO.Path.Combine(
                Application.dataPath, "..", "SceneSonarOutput", DateTime.Now.ToString("yyyyMMdd_HHmmss")));
            _seconds = ParseF(Env("SCENESONAR_SECONDS", "8"), 8f);
            _body = Env("SCENESONAR_BODY", "");
            _parts = Env("SCENESONAR_PARTS", "");
            _skip = Env("SCENESONAR_SKIP", "");
            _motion = Env("SCENESONAR_MOTION", "");
            _capture = Env("SCENESONAR_CAPTURE", "0") == "1";
            _capEvery = Mathf.Max(1, (int)ParseF(Env("SCENESONAR_CAPEVERY", "3"), 3));
            int every = Mathf.Max(1, (int)ParseF(Env("SCENESONAR_EVERY", "1"), 1));

            _attached = false;
            _finished = false;
            _askedOnce = false;
            _rt = null;
            State.Every = every;

            EditorSettings.enterPlayModeOptionsEnabled = true;
            EditorSettings.enterPlayModeOptions =
                EnterPlayModeOptions.DisableDomainReload | EnterPlayModeOptions.DisableSceneReload;

            string scene = Env("SCENESONAR_SCENE", "");
            if (!string.IsNullOrEmpty(scene)) EditorSceneManager.OpenScene(scene);

            EditorApplication.update += Tick;
            EditorApplication.EnterPlaymode();
            _t0 = EditorApplication.timeSinceStartup;
            Debug.Log("[SceneSonar] play mode requested, seconds=" + _seconds.ToString("F1", CultureInfo.InvariantCulture) +
                      ", out=" + _outDir);
        }

        static class State { public static int Every = 1; }

        static void Tick()
        {
            if (_finished) return;
            double now = EditorApplication.timeSinceStartup;

            if (!EditorApplication.isPlaying)
            {
                if (now - _t0 > 300) Finish("editor never entered play mode");
                return;
            }

            if (!_attached)
            {
                if (now - _t0 < 2.5) return;
                var body = FindBody();
                if (body == null) return;

                var go = body.transform.root.gameObject;
                _rt = go.GetComponent<SceneSonarRecorder>();
                if (_rt == null) _rt = go.AddComponent<SceneSonarRecorder>();
                _rt.outDir = _outDir;
                _rt.seconds = _seconds;
                _rt.sampleEveryFrames = State.Every;
                _rt.bodyName = _body;
                _rt.capture = _capture;
                _rt.capEvery = _capEvery;
                _rt.parts = Split(_parts);
                _rt.skipMaterials = Split(_skip);
                if (!string.IsNullOrEmpty(_motion))
                {
                    var mp = _motion.Split(':');
                    if (mp.Length >= 2)
                    {
                        _rt.motionBone = mp[0].Trim();
                        _rt.motionDeg = ParseF(mp[1], 0f);
                        if (mp.Length >= 3) _rt.motionHz = ParseF(mp[2], 0.5f);
                    }
                }
                _attached = true;
                Debug.Log("[SceneSonar] recorder attached to " + go.name);
                return;
            }

            if (_rt != null && _rt.Done) { Finish("recorder finished"); return; }
            if (now - _t0 > _seconds * 90 + 300)
            {
                if (!_askedOnce) { _askedOnce = true; _rt?.RequestFinish(); return; }
                Finish("timeout");
            }
        }

        static SkinnedMeshRenderer FindBody()
        {
            SkinnedMeshRenderer best = null;
            int bestN = -1;
            foreach (var s in UnityEngine.Object.FindObjectsOfType<SkinnedMeshRenderer>(true))
            {
                if (!s.enabled || s.sharedMesh == null) continue;
                if (!string.IsNullOrEmpty(_body))
                {
                    if (s.name.IndexOf(_body, StringComparison.OrdinalIgnoreCase) >= 0) return s;
                    continue;
                }
                if (s.sharedMesh.vertexCount > bestN) { bestN = s.sharedMesh.vertexCount; best = s; }
            }
            return best;
        }

        static string[] Split(string s)
        {
            if (string.IsNullOrEmpty(s)) return new string[0];
            var raw = s.Split(',');
            var res = new string[raw.Length];
            for (int i = 0; i < raw.Length; i++) res[i] = raw[i].Trim();
            return res;
        }

        static void Finish(string why)
        {
            if (_finished) return;
            _finished = true;
            EditorApplication.update -= Tick;
            Debug.Log("[SceneSonar] exit: " + why);
#if UNITY_EDITOR
            if (Application.isBatchMode) EditorApplication.Exit(0);
            else EditorApplication.isPlaying = false;
#endif
        }

        static string Env(string name, string def)
        {
            var v = Environment.GetEnvironmentVariable(name);
            return string.IsNullOrEmpty(v) ? def : v;
        }

        static float ParseF(string s, float def)
        {
            return float.TryParse(s, NumberStyles.Float, CultureInfo.InvariantCulture, out float v) ? v : def;
        }
    }
}
