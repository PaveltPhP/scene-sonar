// SceneSonarRecorder.cs — geometry telemetry for AI agents.
//
// Each sample:
//   • bakes the body mesh (BakeMesh) and builds a flat CSR triangle grid;
//   • queries every vertex of every other renderer: distance to the surface + sign;
//   • emits enter/exit events with hysteresis (in >2 mm, out <0.5 mm);
//   • writes a point cloud (body + garment with depth) for offline rendering.
//
// Deep points (farther than 20 mm from the surface) are resolved by a 6-ray
// first-hit orientation test, so penetration depth is NOT capped — a leg 70 mm
// inside a skirt is reported as 70 mm, not as "unreliable". Parity counting is not
// used: bodies assembled from separate open shells (legs, arms, head) break it.
//
// Attach at runtime; the editor entry point SceneSonar.Editor.SonarRun launches it
// in Play Mode (works in -batchmode).
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Text;
using UnityEngine;

namespace SceneSonar
{
    [DefaultExecutionOrder(20000)]
    public class SceneSonarRecorder : MonoBehaviour
    {
        [Header("Output")]
        [Tooltip("Empty — <project>/SceneSonarOutput/<timestamp>.")]
        public string outDir = "";

        [Header("What to measure")]
        [Tooltip("Имя SkinnedMeshRenderer тела. Пусто — самый крупный скиннинг в сцене.")]
        public string bodyName = "";
        [Tooltip("Паттерны имён рендереров/материалов, которые измеряем. Пусто — все рядом с телом, кроме самого тела.")]
        public string[] parts = new string[0];
        [Tooltip("Паттерны материалов, которые НЕ считаются поверхностью (внутренние оболочки).")]
        public string[] skipMaterials = new string[0];
        [Tooltip("Нижняя точка пола. NaN — по нижней вершине тела в первом кадре.")]
        public float groundY = float.NaN;

        [Header("Timing")]
        public float seconds = 8f;
        public int sampleEveryFrames = 1;

        [Header("Motion (optional)")]
        [Tooltip("Кость, которой качаем: \"l_thigh:25:0.35\" задаётся через motionBone/deg/hz.")]
        public string motionBone = "";
        public float motionDeg = 0f;
        public float motionHz = 0.5f;

        [Header("Frames (optional)")]
        public bool capture = false;
        public int capEvery = 3;
        public int capW = 640;
        public int capH = 900;

        [Header("Self-test")]
        public bool needleTest = true;

        public bool Done { get; private set; }

        const float EnterDepth = 0.002f;
        const float ExitDepth = 0.0005f;
        const float NearLimit = 0.020f;
        const float NeedleDepth = 0.012f;
        const float Cell = 0.02f;

        static readonly CultureInfo Inv = CultureInfo.InvariantCulture;
        const string Fmt = "F4";

        // Every point carries what may be needed to explain it: surface albedo,
        // UV, normal, unsigned distance, ray votes, skin weight, speed, frame and
        // the nearest body triangle. New channels are appended, never reordered.
        struct Pt
        {
            public Vector3 p;
            public Vector3 nrm;
            public Vector2 uv;
            public float d;
            public float ud;
            public float w;
            public float spd;
            public float t;
            public int c;
            public int mat;
            public int part;
            public int bone;
            public int vert;
            public int votes;
            public int rays;
            public int frame;
            public int nearMat;
            public int nearBone;
            public int nearTri;
            public Color32 col;
        }

        struct Hit
        {
            public float depth;
            public float ud;
            public int votes;
            public Vector3 p;
            public string part;
            public string mat;
            public string clothBone;
            public string bodyBone;
            public int idx;
        }

        class Part
        {
            public Renderer r;
            public Mesh mesh;
            public string name;
            public string[] dom;
            public string[] matOf;
            public Color32[] colOf;
            public Vector2[] uvOf;
            public float[] wOf;
            public Vector3[] prevPos;
            public bool failed;
        }

        GameObject _root;
        SkinnedMeshRenderer _body;
        Mesh _bodyMesh;
        string[] _bodyDom;
        string[] _bodyMatOf;
        Color32[] _bodyColOf;
        Vector2[] _bodyUv;
        float[] _bodyW;
        readonly List<string> _strs = new List<string>();
        readonly Dictionary<string, int> _strDic = new Dictionary<string, int>();
        readonly List<Part> _parts = new List<Part>();
        readonly Dictionary<long, float> _prev = new Dictionary<long, float>(65536);
        readonly List<Hit> _top = new List<Hit>(8192);
        readonly Dictionary<string, int> _perPart = new Dictionary<string, int>();

        Transform _motionBone;
        Quaternion _motionBase;
        bool _motionInit;
        Camera _cam;
        float _warmup;

        StreamWriter _jsonl, _csv;
        readonly StringBuilder _sb = new StringBuilder();

        int _sample, _frame, _enter, _exit, _needleTry, _needleHit, _farHits, _skipped, _total, _deepHits;
        int _needleDeepTry, _needleDeepHit;
        float _startTime, _maxDepth, _ground;
        bool _started, _clothReady, _loggedSubs;

        void LateUpdate()
        {
            if (Done) return;
            if (!_started)
            {
                if (Time.time < 2f) return;
                if (!Begin()) return;
            }
            if (!_body) { Finish("body lost"); return; }
            ApplyMotion();
            if (Time.time < _warmup) return;
            if (!_clothReady) { CollectParts(); _clothReady = true; }

            if (_frame++ % Mathf.Max(1, sampleEveryFrames) != 0) return;
            if (Time.time - _startTime > seconds || _sample >= 600) { Finish("done"); return; }
            Sample();
        }

        bool Begin()
        {
            _body = FindBody();
            if (!_body) return false;
            _root = _body.transform.root.gameObject;

            if (string.IsNullOrEmpty(outDir))
                outDir = Path.Combine(Application.dataPath, "..", "SceneSonarOutput",
                                      DateTime.Now.ToString("yyyyMMdd_HHmmss"));
            Directory.CreateDirectory(outDir);
            _jsonl = new StreamWriter(Path.Combine(outDir, "sonar.jsonl"), false, new UTF8Encoding(false));
            _csv = new StreamWriter(Path.Combine(outDir, "frames.csv"), false, new UTF8Encoding(false));
            _csv.WriteLine("sample,frame,time,clothVerts,inside15,over3,over8,maxDepthMM,meanInsideMM,farHits,needleTry,needleHit,deepHits");

            _bodyMesh = new Mesh { name = "scenesonar_body" };
            _ground = float.IsNaN(groundY) ? -1f : groundY;

            Time.captureDeltaTime = 1f / 30f;
            _startTime = Time.time;
            _warmup = Time.time + 1.5f;
            _started = true;
            Debug.Log("[SceneSonar] start: root=" + _root.name + ", body=" + _body.name +
                      ", seconds=" + seconds.ToString(Fmt, Inv) + ", out=" + outDir);
            return true;
        }

        SkinnedMeshRenderer FindBody()
        {
            SkinnedMeshRenderer best = null;
            int bestN = -1;
            foreach (var s in FindObjectsOfType<SkinnedMeshRenderer>(true))
            {
                if (!s.enabled || !s.gameObject.activeInHierarchy || s.sharedMesh == null) continue;
                if (!string.IsNullOrEmpty(bodyName))
                {
                    if (s.name.IndexOf(bodyName, StringComparison.OrdinalIgnoreCase) >= 0) return s;
                    continue;
                }
                if (s.sharedMesh.vertexCount > bestN) { bestN = s.sharedMesh.vertexCount; best = s; }
            }
            return best;
        }

        bool NearBody(Renderer r, Bounds body)
        {
            if (r == null) return false;
            Mesh mesh = null;
            var smr = r as SkinnedMeshRenderer;
            if (smr != null) mesh = smr.sharedMesh;
            else
            {
                var mf = r.GetComponent<MeshFilter>();
                if (mf != null) mesh = mf.sharedMesh;
            }
            if (mesh == null) return false;
            var sc = r.transform.lossyScale;
            var size = Vector3.Scale(mesh.bounds.size,
                                     new Vector3(Mathf.Abs(sc.x), Mathf.Abs(sc.y), Mathf.Abs(sc.z)));
            if (size.magnitude > 10f) return false;
            var center = r.transform.TransformPoint(mesh.bounds.center);
            return (center - body.center).magnitude <= 1.5f;
        }

        void CollectParts()
        {
            _parts.Clear();
            var bounds = _body.bounds;
            bool filtered = parts != null && parts.Length > 0;
            foreach (var r in _root.GetComponentsInChildren<Renderer>(true))
            {
                if (r == _body) continue;
                if (r.transform.IsChildOf(_body.transform)) continue;
                if (!(r is SkinnedMeshRenderer || r is MeshRenderer)) continue;
                if (!r.enabled || !r.gameObject.activeInHierarchy) continue;
                if (!NearBody(r, bounds)) continue;
                if (filtered && !MatchesPart(r)) continue;
                var p = new Part { r = r, name = r.name, mesh = new Mesh() };
                var smr = r as SkinnedMeshRenderer;
                if (smr != null && smr.sharedMesh != null)
                {
                    p.dom = Dominant(smr.sharedMesh, smr.bones);
                    p.matOf = VertexMats(smr.sharedMesh, smr.sharedMaterials);
                    p.colOf = SurfaceColors(smr.sharedMesh, smr.sharedMaterials);
                    p.uvOf = smr.sharedMesh.uv;
                    p.wOf = MaxWeights(smr.sharedMesh);
                }
                else
                {
                    var mf = r.GetComponent<MeshFilter>();
                    var msh = mf != null ? mf.sharedMesh : null;
                    if (msh != null)
                    {
                        p.matOf = VertexMats(msh, r.sharedMaterials);
                        p.colOf = SurfaceColors(msh, r.sharedMaterials);
                        p.uvOf = msh.uv;
                        p.wOf = MaxWeights(msh);
                    }
                }
                _parts.Add(p);
            }
            var names = new StringBuilder();
            for (int i = 0; i < _parts.Count; i++)
                names.Append(i == 0 ? "" : ", ").Append(_parts[i].name);
            Debug.Log("[SceneSonar] parts: " + _parts.Count +
                      (filtered ? " (filter: " + string.Join("|", parts) + ")" : " (no filter)") +
                      (names.Length > 0 ? " -> " + names : ""));
        }

        bool MatchesPart(Renderer r)
        {
            if (Matches(r.name)) return true;
            var mats = r.sharedMaterials;
            if (mats != null)
                foreach (var m in mats)
                    if (m != null && Matches(m.name)) return true;
            return false;
        }

        bool Matches(string s)
        {
            if (string.IsNullOrEmpty(s)) return false;
            foreach (var pat in parts)
            {
                if (string.IsNullOrEmpty(pat)) continue;
                if (s.IndexOf(pat.Trim(), StringComparison.OrdinalIgnoreCase) >= 0) return true;
            }
            return false;
        }

        static string[] Dominant(Mesh mesh, Transform[] bones)
        {
            var w = mesh.boneWeights;
            if (w == null || w.Length != mesh.vertexCount || bones == null) return null;
            var res = new string[w.Length];
            for (int i = 0; i < w.Length; i++)
            {
                var b = w[i];
                int best = -1; float bw = 0.15f;
                if (b.weight0 > bw) { bw = b.weight0; best = b.boneIndex0; }
                if (b.weight1 > bw) { bw = b.weight1; best = b.boneIndex1; }
                if (b.weight2 > bw) { bw = b.weight2; best = b.boneIndex2; }
                if (b.weight3 > bw) { bw = b.weight3; best = b.boneIndex3; }
                if (best >= 0 && best < bones.Length && bones[best] != null) res[i] = bones[best].name;
            }
            return res;
        }

        int StrId(string s)
        {
            if (string.IsNullOrEmpty(s)) s = "?";
            if (_strDic.TryGetValue(s, out int i)) return i;
            i = _strs.Count;
            _strs.Add(s);
            _strDic[s] = i;
            return i;
        }

        /// <summary>Submesh material name per vertex (per-vertex material id).</summary>
        static string[] VertexMats(Mesh mesh, Material[] mats)
        {
            if (mesh == null) return null;
            var res = new string[mesh.vertexCount];
            for (int s = 0; s < mesh.subMeshCount; s++)
            {
                string nm = mats != null && s < mats.Length && mats[s] != null ? mats[s].name : "?";
                int[] idx;
                try { idx = mesh.GetIndices(s); } catch { continue; }
                for (int k = 0; k < idx.Length; k++)
                {
                    int v = idx[k];
                    if (v >= 0 && v < res.Length && res[v] == null) res[v] = nm;
                }
            }
            return res;
        }

        /// <summary>Surface albedo: material color × texture sampled at UV0. The
        /// texture is downscaled once through the GPU to 128×128 (works for
        /// non-readable textures too) and sampled bilinearly.</summary>
        static Color32[] SurfaceColors(Mesh mesh, Material[] mats)
        {
            if (mesh == null) return null;
            var res = new Color32[mesh.vertexCount];
            var uv = mesh.uv;
            for (int s = 0; s < mesh.subMeshCount; s++)
            {
                Material mat = (mats != null && s < mats.Length) ? mats[s] : null;
                Color32 tint = (mat != null) ? mat.color : new Color32(220, 220, 220, 255);
                Color32[] tex = TexPixels(mat != null ? mat.mainTexture : null);
                int[] idx;
                try { idx = mesh.GetIndices(s); } catch { continue; }
                for (int k = 0; k < idx.Length; k++)
                {
                    int v = idx[k];
                    if (v < 0 || v >= res.Length) continue;
                    Color32 c = tint;
                    if (tex != null && uv != null && v < uv.Length)
                    {
                        Color32 a = SampleBilinear(tex, uv[v].x, uv[v].y);
                        c = new Color32(
                            (byte)(a.r * tint.r / 255),
                            (byte)(a.g * tint.g / 255),
                            (byte)(a.b * tint.b / 255),
                            (byte)Mathf.Min(255, Mathf.Max(a.a, tint.a)));
                    }
                    res[v] = c;
                }
            }
            return res;
        }

        static readonly Dictionary<Texture, Color32[]> _texPx = new Dictionary<Texture, Color32[]>();
        const int TexSize = 128;

        static Color32[] TexPixels(Texture tex)
        {
            if (tex == null) return null;
            if (_texPx.TryGetValue(tex, out Color32[] cachedTex)) return cachedTex;
            Color32[] px = null;
            RenderTexture rt = null;
            RenderTexture prev = RenderTexture.active;
            try
            {
                rt = RenderTexture.GetTemporary(TexSize, TexSize, 0, RenderTextureFormat.ARGB32,
                                                RenderTextureReadWrite.sRGB);
                Graphics.Blit(tex, rt);
                RenderTexture.active = rt;
                var tmp = new Texture2D(TexSize, TexSize, TextureFormat.RGBA32, false, false);
                tmp.ReadPixels(new Rect(0, 0, TexSize, TexSize), 0, 0, false);
                tmp.Apply(false, false);
                px = tmp.GetPixels32();
                Destroy(tmp);
            }
            catch (Exception e)
            {
                Debug.LogWarning("[SceneSonar] texture '" + tex.name + "' not readable: " + e.Message);
            }
            finally
            {
                RenderTexture.active = prev;
                if (rt != null) RenderTexture.ReleaseTemporary(rt);
            }
            _texPx[tex] = px;
            return px;
        }

        static Color32 SampleBilinear(Color32[] px, float u, float v)
        {
            u -= Mathf.Floor(u); v -= Mathf.Floor(v);
            float x = u * (TexSize - 1), y = v * (TexSize - 1);
            int x0 = Mathf.Clamp((int)x, 0, TexSize - 1), y0 = Mathf.Clamp((int)y, 0, TexSize - 1);
            int x1 = Mathf.Clamp(x0 + 1, 0, TexSize - 1), y1 = Mathf.Clamp(y0 + 1, 0, TexSize - 1);
            float fx = x - x0, fy = y - y0;
            Color32 a = px[y0 * TexSize + x0], b = px[y0 * TexSize + x1];
            Color32 c = px[y1 * TexSize + x0], d = px[y1 * TexSize + x1];
            float r = Mathf.Lerp(Mathf.Lerp(a.r, b.r, fx), Mathf.Lerp(c.r, d.r, fx), fy);
            float g = Mathf.Lerp(Mathf.Lerp(a.g, b.g, fx), Mathf.Lerp(c.g, d.g, fx), fy);
            float bl = Mathf.Lerp(Mathf.Lerp(a.b, b.b, fx), Mathf.Lerp(c.b, d.b, fx), fy);
            return new Color32((byte)Mathf.Clamp(r, 0, 255), (byte)Mathf.Clamp(g, 0, 255),
                               (byte)Mathf.Clamp(bl, 0, 255), 255);
        }

        /// <summary>Largest skin weight per vertex: 1 = rigidly bound to one bone.</summary>
        static float[] MaxWeights(Mesh mesh)
        {
            if (mesh == null) return null;
            var bw = mesh.boneWeights;
            if (bw == null || bw.Length == 0 || bw.Length != mesh.vertexCount) return null;
            var res = new float[bw.Length];
            for (int i = 0; i < bw.Length; i++)
            {
                var w = bw[i];
                res[i] = Mathf.Max(w.weight0, Mathf.Max(w.weight1, Mathf.Max(w.weight2, w.weight3)));
            }
            return res;
        }

        void Sample()
        {
            _sample++;
            float t = Time.time;
            _strs.Clear();
            _strDic.Clear();

            if (_bodyMesh == null) _bodyMesh = new Mesh { name = "scenesonar_body" };
            _body.BakeMesh(_bodyMesh, false);
            var bv = _bodyMesh.vertices;
            var bn = _bodyMesh.normals;
            var btri = _bodyMesh.triangles;
            var bmat = _body.transform.localToWorldMatrix;
            if (_bodyMatOf == null)
            {
                _bodyDom = Dominant(_body.sharedMesh, _body.bones);
                _bodyMatOf = VertexMats(_bodyMesh, _body.sharedMaterials);
                _bodyColOf = SurfaceColors(_bodyMesh, _body.sharedMaterials);
                _bodyUv = _bodyMesh.uv;
                _bodyW = MaxWeights(_bodyMesh);
            }

            if (_ground < 0f)
            {
                float mn = float.MaxValue;
                for (int i = 0; i < bv.Length; i++)
                {
                    float w = bmat.MultiplyPoint3x4(bv[i]).y;
                    if (w < mn) mn = w;
                }
                _ground = mn;
            }

            if (!_loggedSubs)
            {
                _loggedSubs = true;
                var sb = new StringBuilder("[SceneSonar] body submeshes:");
                for (int s = 0; s < _bodyMesh.subMeshCount; s++)
                {
                    var d = _bodyMesh.GetSubMesh(s);
                    string nm = (_body.sharedMaterials != null && s < _body.sharedMaterials.Length &&
                                 _body.sharedMaterials[s] != null) ? _body.sharedMaterials[s].name : "?";
                    sb.Append(" [").Append(s).Append("]").Append(nm).Append("=").Append(d.indexCount / 3);
                }
                Debug.Log(sb.ToString());
            }

            var grid = new FastGrid(bv, btri, bn, bmat, Cell,
                                    SubOf(_bodyMesh, btri.Length / 3), _bodyDom, SkipSubs());
            var wn = grid.WorldNormals;
            var matNames = _body.sharedMaterials;

            var pos = new List<Vector3[]>(_parts.Count);
            var norms = new List<Vector3[]>(_parts.Count);
            foreach (var p in _parts)
            {
                if (p.failed) { pos.Add(null); norms.Add(null); continue; }
                try
                {
                    if (p.r is SkinnedMeshRenderer smr) smr.BakeMesh(p.mesh, false);
                    else
                    {
                        var mf = p.r.GetComponent<MeshFilter>();
                        if (mf == null || mf.sharedMesh == null) { p.failed = true; pos.Add(null); norms.Add(null); continue; }
                        p.mesh = mf.sharedMesh;
                    }
                    var v = p.mesh.vertices;
                    var nn = p.mesh.normals;
                    var m = p.r.transform.localToWorldMatrix;
                    var w = new Vector3[v.Length];
                    var nw = new Vector3[v.Length];
                    for (int i = 0; i < v.Length; i++)
                    {
                        w[i] = m.MultiplyPoint3x4(v[i]);
                        nw[i] = i < nn.Length ? m.MultiplyVector(nn[i]).normalized : Vector3.up;
                    }
                    pos.Add(w); norms.Add(nw);
                }
                catch (Exception e) { p.failed = true; pos.Add(null); norms.Add(null); Debug.LogWarning("[SceneSonar] " + p.name + ": " + e.Message); }
            }

            var pts = new List<Pt>(bv.Length / 5 + 8);
            int partBody = StrId("body");
            for (int i = 0; i < bv.Length; i += 5)
                pts.Add(new Pt
                {
                    p = bmat.MultiplyPoint3x4(bv[i]),
                    nrm = i < bn.Length ? bmat.MultiplyVector(bn[i]).normalized : Vector3.up,
                    uv = _bodyUv != null && i < _bodyUv.Length ? _bodyUv[i] : Vector2.zero,
                    d = 0f, c = 0, ud = 0f,
                    w = _bodyW != null && i < _bodyW.Length ? _bodyW[i] : 1f,
                    spd = 0f, t = t,
                    mat = StrId(_bodyMatOf != null && i < _bodyMatOf.Length ? _bodyMatOf[i] : "?"),
                    part = partBody,
                    bone = StrId(_bodyDom != null && i < _bodyDom.Length ? _bodyDom[i] : "?"),
                    vert = i, votes = -1, rays = -1, frame = _frame,
                    nearMat = -1, nearBone = -1, nearTri = -1,
                    col = _bodyColOf != null && i < _bodyColOf.Length ? _bodyColOf[i] : new Color32(200, 200, 200, 255)
                });

            int inside15 = 0, over3 = 0, over8 = 0, total = 0;
            double sumDepth = 0; int nDepth = 0;
            float sampleMax = 0f;

            var dt = Mathf.Max(1e-4f, Time.deltaTime);
            for (int pi = 0; pi < _parts.Count; pi++)
            {
                var part = _parts[pi];
                var arr = pos[pi];
                var nrmArr = norms[pi];
                if (arr == null) continue;
                total += arr.Length;

                for (int i = 0; i < arr.Length; i++)
                {
                    Vector3 p = arr[i];
                    Vector3 pn = nrmArr != null && i < nrmArr.Length ? nrmArr[i] : Vector3.up;
                    Vector2 puv = part.uvOf != null && i < part.uvOf.Length ? part.uvOf[i] : Vector2.zero;
                    float pw = part.wOf != null && i < part.wOf.Length ? part.wOf[i] : 1f;
                    float pspd = part.prevPos != null && i < part.prevPos.Length ? (p - part.prevPos[i]).magnitude / dt : 0f;
                    string cmatN = part.matOf != null && i < part.matOf.Length && part.matOf[i] != null ? part.matOf[i] : "?";
                    string cboneN = part.dom != null && i < part.dom.Length && part.dom[i] != null ? part.dom[i] : "?";
                    Color32 ccol = part.colOf != null && i < part.colOf.Length ? part.colOf[i] : new Color32(200, 200, 200, 255);
                    if (!grid.Nearest(p, out Vector3 cp, out Vector3 nn, out float ud))
                    {
                        _skipped++;
                        pts.Add(new Pt
                        {
                            p = p, nrm = pn, uv = puv, d = 0f, c = 1, ud = 0f, w = pw, spd = pspd, t = t,
                            mat = StrId(cmatN), part = StrId(part.name), bone = StrId(cboneN), vert = i,
                            votes = -1, rays = -1, frame = _frame, nearMat = -1, nearBone = -1, nearTri = -1,
                            col = ccol
                        });
                        continue;
                    }

                    float signed = Vector3.Dot(p - cp, nn);
                    float depth = signed < 0f ? -signed : 0f;
                    int votes = -1, rays = -1;

                    if (depth > 0.003f && ud > NearLimit)
                    {
                        votes = grid.Inside6Votes(p, out rays);
                        if (rays > 0 && votes * 2 > rays) { depth = ud; _deepHits++; }
                        else { depth = 0f; _farHits++; }
                    }

                    string nearMatN = grid.LastMat >= 0 && matNames != null && grid.LastMat < matNames.Length &&
                                      matNames[grid.LastMat] != null ? matNames[grid.LastMat].name : "?";
                    pts.Add(new Pt
                    {
                        p = p, nrm = pn, uv = puv, d = depth, c = 1, ud = ud, w = pw, spd = pspd, t = t,
                        mat = StrId(cmatN), part = StrId(part.name), bone = StrId(cboneN), vert = i,
                        votes = votes, rays = rays, frame = _frame,
                        nearMat = grid.LastMat >= 0 ? StrId(nearMatN) : -1,
                        nearBone = grid.LastBone != "?" ? StrId(grid.LastBone) : -1,
                        nearTri = grid.LastTri,
                        col = ccol
                    });

                    if (depth > 0.0015f) { inside15++; sumDepth += depth; nDepth++; }
                    if (depth > 0.003f)
                    {
                        over3++;
                        string mat = grid.LastMat >= 0 && matNames != null && grid.LastMat < matNames.Length && matNames[grid.LastMat] != null
                                     ? matNames[grid.LastMat].name : "?";
                        _top.Add(new Hit
                        {
                            depth = depth, ud = ud, votes = votes, p = p, part = part.name, idx = i, mat = mat,
                            clothBone = part.dom != null && i < part.dom.Length ? part.dom[i] : "?",
                            bodyBone = grid.LastBone
                        });
                    }
                    if (depth > 0.008f) over8++;
                    if (depth > sampleMax) sampleMax = depth;
                    if (depth > _maxDepth) _maxDepth = depth;

                    long key = ((long)pi << 32) | (uint)i;
                    _prev.TryGetValue(key, out float prevDepth);
                    bool wasInside = prevDepth < 0f;
                    bool insideNow = wasInside ? depth > ExitDepth : depth > EnterDepth;
                    if (insideNow && !wasInside) Emit("enter", part, i, p, depth, t);
                    else if (!insideNow && wasInside) Emit("exit", part, i, p, depth, t);
                    _prev[key] = insideNow ? -Mathf.Max(depth, 1e-5f) : Mathf.Max(depth, 1e-5f);

                    // Self-check only where the garment is actually near the body:
                // 12 mm inward from a point 80 mm away can land in a neighbouring
                // crease and fail even though the detector is right.
                if (needleTest && i % 997 == 0 && depth < 0.001f && ud < 0.020f) Needle(grid, cp, nn);
                }
                part.prevPos = arr;
            }
            _total = total;

            _csv.WriteLine(string.Join(",",
                _sample.ToString(Inv), _frame.ToString(Inv), t.ToString("F3", Inv),
                total.ToString(Inv), inside15.ToString(Inv), over3.ToString(Inv), over8.ToString(Inv),
                (sampleMax * 1000f).ToString("F2", Inv),
                (nDepth > 0 ? (1000.0 * sumDepth / nDepth).ToString("F2", Inv) : "0"),
                _farHits.ToString(Inv), _needleTry.ToString(Inv), _needleHit.ToString(Inv),
                _deepHits.ToString(Inv)));

            WriteCloud(Path.Combine(outDir, "p" + _sample.ToString("D4", Inv) + ".bin"), pts);
            if (capture && _sample % Mathf.Max(1, capEvery) == 0) Capture();

            if (_sample % 5 == 0 || over3 > 0)
                Debug.Log("[SceneSonar] #" + _sample + " t=" + t.ToString("F2", Inv) + " verts " + total +
                          ", >3mm " + over3 + ", max " + (sampleMax * 1000f).ToString("F1", Inv) + " mm");
        }

        bool[] SkipSubs()
        {
            if (skipMaterials == null || skipMaterials.Length == 0 || _body.sharedMaterials == null) return null;
            var res = new bool[_bodyMesh.subMeshCount];
            bool any = false;
            for (int s = 0; s < _bodyMesh.subMeshCount; s++)
            {
                string nm = (s < _body.sharedMaterials.Length && _body.sharedMaterials[s] != null)
                            ? _body.sharedMaterials[s].name : "?";
                foreach (var p in skipMaterials)
                    if (!string.IsNullOrEmpty(p) && nm.IndexOf(p.Trim(), StringComparison.OrdinalIgnoreCase) >= 0)
                    { res[s] = true; any = true; break; }
            }
            return any ? res : null;
        }

        void Needle(FastGrid grid, Vector3 cp, Vector3 n)
        {
            float[] wants = { NeedleDepth, 0.045f };
            for (int k = 0; k < wants.Length; k++)
            {
                float want = wants[k];
                Vector3 inside = cp - n * want;
                if (!grid.Nearest(inside, out Vector3 c2, out Vector3 n2, out float ud2)) continue;
                bool isIn = grid.Inside6(inside);
                bool ok = isIn && Mathf.Abs(ud2 - want) <= want * 0.35f + 0.004f;
                _needleTry++;
                if (ok) _needleHit++;
                if (k == 1) { _needleDeepTry++; if (ok) _needleDeepHit++; }
            }
        }

        void Emit(string ev, Part part, int idx, Vector3 p, float depth, float t)
        {
            if (ev == "enter") { _enter++; _perPart.TryGetValue(part.name, out int c); _perPart[part.name] = c + 1; }
            else _exit++;

            _sb.Length = 0;
            _sb.Append("{\"ev\":\"").Append(ev).Append("\",\"t\":").Append(t.ToString("F3", Inv))
               .Append(",\"sample\":").Append(_sample.ToString(Inv))
               .Append(",\"part\":\"").Append(part.name).Append("\",\"idx\":").Append(idx.ToString(Inv))
               .Append(",\"x\":").Append(p.x.ToString(Fmt, Inv))
               .Append(",\"y\":").Append(p.y.ToString(Fmt, Inv))
               .Append(",\"z\":").Append(p.z.ToString(Fmt, Inv))
               .Append(",\"depth_mm\":").Append((depth * 1000f).ToString("F2", Inv)).Append("}\n");
            _jsonl.Write(_sb.ToString());
        }

        void ApplyMotion()
        {
            if (string.IsNullOrEmpty(motionBone) || motionDeg == 0f) return;
            if (!_motionInit)
            {
                _motionInit = true;
                var bones = _body != null ? _body.bones : null;
                if (bones != null)
                    foreach (var b in bones)
                        if (b != null && b.name == motionBone) { _motionBone = b; break; }
                if (_motionBone == null)
                    foreach (var t in _root.GetComponentsInChildren<Transform>(true))
                        if (t.name == motionBone) { _motionBone = t; break; }
                if (_motionBone == null) { Debug.LogWarning("[SceneSonar] bone not found: " + motionBone); motionDeg = 0f; return; }
                _motionBase = _motionBone.localRotation;
                Debug.Log("[SceneSonar] motion: " + _motionBone.name + " +-" + motionDeg + " deg " + motionHz + " Hz");
            }
            float k = Mathf.Sin(2f * Mathf.PI * motionHz * (Time.time - _startTime));
            _motionBone.localRotation = _motionBase * Quaternion.Euler(motionDeg * k, 0f, 0f);
        }

        void Capture()
        {
            if (_cam == null)
            {
                _cam = Camera.main;
                if (_cam == null)
                    foreach (var c in FindObjectsOfType<Camera>()) { if (c.enabled) { _cam = c; break; } }
                if (_cam == null) return;
            }

            var rt = RenderTexture.GetTemporary(capW, capH, 24, RenderTextureFormat.ARGB32, RenderTextureReadWrite.sRGB);
            var prevTex = _cam.targetTexture;
            var prevFlags = _cam.clearFlags;
            var prevBg = _cam.backgroundColor;

            _cam.clearFlags = CameraClearFlags.SolidColor;
            _cam.backgroundColor = new Color(0.06f, 0.07f, 0.09f, 1f);
            _cam.targetTexture = rt;
            _cam.Render();

            RenderTexture.active = rt;
            var tex = new Texture2D(capW, capH, TextureFormat.RGBA32, false);
            tex.ReadPixels(new Rect(0, 0, capW, capH), 0, 0);
            tex.Apply();
            RenderTexture.active = null;

            _cam.targetTexture = prevTex;
            _cam.clearFlags = prevFlags;
            _cam.backgroundColor = prevBg;

            var dir = Path.Combine(outDir, "cap");
            Directory.CreateDirectory(dir);
            File.WriteAllBytes(Path.Combine(dir, "c" + _sample.ToString("D4", Inv) + ".png"), tex.EncodeToPNG());
            Destroy(tex);
            RenderTexture.ReleaseTemporary(rt);
        }

        /// <summary>MIAS v2: channel table + string table, so every point can carry
        /// data beyond x,y,z,depth,class: albedo, UV, normal, unsigned distance,
        /// ray votes, skin weight, speed, frame, nearest body triangle. Readers that
        /// do not know a channel skip it by its declared size; new channels are
        /// appended, never reordered.</summary>
        void WriteCloud(string path, List<Pt> pts)
        {
            using (var fs = File.Create(path))
            using (var bw = new BinaryWriter(fs))
            {
                bw.Write(Encoding.ASCII.GetBytes("MIAS"));
                bw.Write(2);
                bw.Write(pts.Count);
                bw.Write(22);                 // channels
                bw.Write(_strs.Count);
                var u8 = new UTF8Encoding(false);
                foreach (var s in _strs) { var b = u8.GetBytes(s); bw.Write(b.Length); bw.Write(b); }
                WriteChan(bw, "x", 0, 1);
                WriteChan(bw, "y", 0, 1);
                WriteChan(bw, "z", 0, 1);
                WriteChan(bw, "depth", 0, 1);
                WriteChan(bw, "class", 1, 1);
                WriteChan(bw, "color", 2, 4);
                WriteChan(bw, "material", 1, 1);
                WriteChan(bw, "part", 1, 1);
                WriteChan(bw, "bone", 1, 1);
                WriteChan(bw, "vert", 1, 1);
                WriteChan(bw, "uv", 0, 2);
                WriteChan(bw, "normal", 0, 3);
                WriteChan(bw, "ud", 0, 1);
                WriteChan(bw, "votes", 1, 1);
                WriteChan(bw, "rays", 1, 1);
                WriteChan(bw, "weight", 0, 1);
                WriteChan(bw, "speed", 0, 1);
                WriteChan(bw, "frame", 1, 1);
                WriteChan(bw, "time", 0, 1);
                WriteChan(bw, "nearMat", 1, 1);
                WriteChan(bw, "nearBone", 1, 1);
                WriteChan(bw, "nearTri", 1, 1);
                for (int i = 0; i < pts.Count; i++)
                {
                    var p = pts[i];
                    bw.Write(p.p.x); bw.Write(p.p.y); bw.Write(p.p.z);
                    bw.Write(p.d); bw.Write(p.c);
                    bw.Write(p.col.r); bw.Write(p.col.g); bw.Write(p.col.b); bw.Write(p.col.a);
                    bw.Write(p.mat); bw.Write(p.part); bw.Write(p.bone); bw.Write(p.vert);
                    bw.Write(p.uv.x); bw.Write(p.uv.y);
                    bw.Write(p.nrm.x); bw.Write(p.nrm.y); bw.Write(p.nrm.z);
                    bw.Write(p.ud); bw.Write(p.votes); bw.Write(p.rays);
                    bw.Write(p.w); bw.Write(p.spd); bw.Write(p.frame); bw.Write(p.t);
                    bw.Write(p.nearMat); bw.Write(p.nearBone); bw.Write(p.nearTri);
                }
            }
        }

        static void WriteChan(BinaryWriter bw, string name, int type, int comps)
        {
            var b = Encoding.ASCII.GetBytes(name);
            bw.Write(b.Length); bw.Write(b); bw.Write(type); bw.Write(comps);
        }

        public void RequestFinish() { Finish("requested"); }

        void Finish(string why)
        {
            if (Done) return;
            Done = true;
            try
            {
                _jsonl?.Flush(); _jsonl?.Dispose(); _jsonl = null;
                _csv?.Flush(); _csv?.Dispose(); _csv = null;

                _top.Sort((a, b) => b.depth.CompareTo(a.depth));
                var sb = new StringBuilder();
                sb.Append("{\n");
                sb.Append("  \"reason\": \"").Append(why).Append("\",\n");
                sb.Append("  \"samples\": ").Append(_sample).Append(",\n");
                sb.Append("  \"seconds\": ").Append((Time.time - _startTime).ToString("F2", Inv)).Append(",\n");
                sb.Append("  \"clothVerts\": ").Append(_total).Append(",\n");
                sb.Append("  \"events\": { \"enter\": ").Append(_enter).Append(", \"exit\": ").Append(_exit).Append(" },\n");
                sb.Append("  \"maxDepthMM\": ").Append((_maxDepth * 1000f).ToString("F2", Inv)).Append(",\n");
                sb.Append("  \"farHits\": ").Append(_farHits).Append(", \"deepHits\": ").Append(_deepHits)
                  .Append(", \"skipped\": ").Append(_skipped).Append(",\n");
                sb.Append("  \"groundY\": ").Append(_ground.ToString("F3", Inv)).Append(",\n");
                sb.Append("  \"needle\": { \"try\": ").Append(_needleTry).Append(", \"hit\": ").Append(_needleHit)
                  .Append(", \"rate\": ").Append(_needleTry > 0 ? (_needleHit * 100.0 / _needleTry).ToString("F1", Inv) : "0")
                  .Append(", \"deep_try\": ").Append(_needleDeepTry).Append(", \"deep_hit\": ").Append(_needleDeepHit)
                  .Append(", \"deep_rate\": ").Append(_needleDeepTry > 0 ? (_needleDeepHit * 100.0 / _needleDeepTry).ToString("F1", Inv) : "0")
                  .Append(" },\n");
                sb.Append("  \"perPartEnter\": {");
                bool first = true;
                foreach (var kv in _perPart)
                {
                    if (!first) sb.Append(", ");
                    first = false;
                    sb.Append('"').Append(kv.Key).Append("\": ").Append(kv.Value);
                }
                sb.Append("},\n");
                sb.Append("  \"colorSource\": \"albedo:texture(uv)*tint\",\n");
                sb.Append("  \"channels\": [\"x\",\"y\",\"z\",\"depth\",\"class\",\"color\",\"material\",\"part\",\"bone\",\"vert\",")
                  .Append("\"uv\",\"normal\",\"ud\",\"votes\",\"rays\",\"weight\",\"speed\",\"frame\",\"time\",\"nearMat\",\"nearBone\",\"nearTri\"],\n");
                sb.Append("  \"worst\": [\n");
                int n = Mathf.Min(15, _top.Count);
                for (int i = 0; i < n; i++)
                {
                    var h = _top[i];
                    sb.Append("    {\"depth_mm\": ").Append((h.depth * 1000f).ToString("F1", Inv))
                      .Append(", \"ud_mm\": ").Append((h.ud * 1000f).ToString("F1", Inv))
                      .Append(", \"votes\": ").Append(h.votes)
                      .Append(", \"part\": \"").Append(h.part).Append("#").Append(h.idx)
                      .Append("\", \"pos\": [").Append(h.p.x.ToString("F3", Inv)).Append(", ")
                      .Append(h.p.y.ToString("F3", Inv)).Append(", ").Append(h.p.z.ToString("F3", Inv))
                      .Append("], \"material\": \"").Append(h.mat).Append("\", \"clothBone\": \"").Append(h.clothBone)
                      .Append("\", \"bodyBone\": \"").Append(h.bodyBone).Append("\"}").Append(i < n - 1 ? ",\n" : "\n");
                }
                sb.Append("  ]\n}\n");
                File.WriteAllText(Path.Combine(outDir, "summary.json"), sb.ToString(), new UTF8Encoding(false));

                Debug.Log("[SceneSonar] DONE: " + why + ", samples " + _sample + ", events " + _enter + "/" + _exit +
                          ", max " + (_maxDepth * 1000f).ToString("F1", Inv) + " mm, needle " + _needleHit + "/" + _needleTry +
                          ", deep " + _needleDeepHit + "/" + _needleDeepTry);
            }
            catch (Exception e) { Debug.LogWarning("[SceneSonar] write error: " + e.Message); }
        }

        // ------------------------------------------------------------------
        // flat CSR triangle grid
        // ------------------------------------------------------------------

        public class FastGrid
        {
            readonly float _cell;
            readonly Vector3 _org;
            readonly int _nx, _ny, _nz;
            readonly int[] _starts;
            readonly int[] _items;
            readonly Vector3[] _a, _b, _c;
            readonly int[] _i0, _i1, _i2, _sub;
            readonly bool[] _skip;
            readonly string[] _bodyDom;
            readonly int[] _seen;
            int _stamp;

            public readonly Vector3[] WorldNormals;
            public int LastMat { get; private set; }
            public string LastBone { get; private set; }
            public int LastTri { get; private set; }

            public FastGrid(Vector3[] verts, int[] tris, Vector3[] normals, Matrix4x4 m, float cell,
                            int[] subOf, string[] bodyDom, bool[] skipSub)
            {
                _cell = cell;
                _bodyDom = bodyDom;

                int n = tris.Length;
                int tcount = n / 3;
                _a = new Vector3[tcount]; _b = new Vector3[tcount]; _c = new Vector3[tcount];
                _i0 = new int[tcount]; _i1 = new int[tcount]; _i2 = new int[tcount];
                _sub = new int[tcount]; _skip = new bool[tcount]; _seen = new int[tcount];

                var lo = new Vector3(float.MaxValue, float.MaxValue, float.MaxValue);
                var hi = new Vector3(float.MinValue, float.MinValue, float.MinValue);
                for (int i = 0; i < verts.Length; i++)
                {
                    var w = m.MultiplyPoint3x4(verts[i]);
                    lo = Vector3.Min(lo, w); hi = Vector3.Max(hi, w);
                }
                _org = lo - Vector3.one * cell;
                var size = hi - lo + Vector3.one * cell * 2f;
                _nx = Mathf.Max(1, Mathf.CeilToInt(size.x / cell));
                _ny = Mathf.Max(1, Mathf.CeilToInt(size.y / cell));
                _nz = Mathf.Max(1, Mathf.CeilToInt(size.z / cell));

                for (int t = 0; t < tcount; t++)
                {
                    _a[t] = m.MultiplyPoint3x4(verts[tris[t * 3]]);
                    _b[t] = m.MultiplyPoint3x4(verts[tris[t * 3 + 1]]);
                    _c[t] = m.MultiplyPoint3x4(verts[tris[t * 3 + 2]]);
                    _i0[t] = tris[t * 3]; _i1[t] = tris[t * 3 + 1]; _i2[t] = tris[t * 3 + 2];
                    _sub[t] = subOf != null && t < subOf.Length ? subOf[t] : -1;
                    _skip[t] = skipSub != null && _sub[t] >= 0 && _sub[t] < skipSub.Length && skipSub[_sub[t]];
                }

                WorldNormals = new Vector3[normals.Length];
                for (int i = 0; i < normals.Length; i++) WorldNormals[i] = m.MultiplyVector(normals[i]).normalized;

                int cells = _nx * _ny * _nz;
                var counts = new int[cells + 1];
                for (int t = 0; t < tcount; t++)
                {
                    if (_skip[t]) continue;
                    Bounds8(t, out int x0, out int y0, out int z0, out int x1, out int y1, out int z1);
                    for (int x = x0; x <= x1; x++)
                        for (int y = y0; y <= y1; y++)
                            for (int z = z0; z <= z1; z++) counts[Idx(x, y, z) + 1]++;
                }
                for (int i = 0; i < cells; i++) counts[i + 1] += counts[i];
                _starts = counts;
                _items = new int[_starts[cells]];
                var fill = new int[cells];
                for (int t = 0; t < tcount; t++)
                {
                    if (_skip[t]) continue;
                    Bounds8(t, out int x0, out int y0, out int z0, out int x1, out int y1, out int z1);
                    for (int x = x0; x <= x1; x++)
                        for (int y = y0; y <= y1; y++)
                            for (int z = z0; z <= z1; z++)
                            {
                                int c = Idx(x, y, z);
                                _items[_starts[c] + fill[c]++] = t;
                            }
                }
            }

            int Idx(int x, int y, int z) { return (z * _ny + y) * _nx + x; }

            void Bounds8(int t, out int x0, out int y0, out int z0, out int x1, out int y1, out int z1)
            {
                var lo = Vector3.Min(_a[t], Vector3.Min(_b[t], _c[t]));
                var hi = Vector3.Max(_a[t], Vector3.Max(_b[t], _c[t]));
                x0 = Mathf.Clamp(Mathf.FloorToInt((lo.x - _org.x) / _cell), 0, _nx - 1);
                y0 = Mathf.Clamp(Mathf.FloorToInt((lo.y - _org.y) / _cell), 0, _ny - 1);
                z0 = Mathf.Clamp(Mathf.FloorToInt((lo.z - _org.z) / _cell), 0, _nz - 1);
                x1 = Mathf.Clamp(Mathf.FloorToInt((hi.x - _org.x) / _cell), 0, _nx - 1);
                y1 = Mathf.Clamp(Mathf.FloorToInt((hi.y - _org.y) / _cell), 0, _ny - 1);
                z1 = Mathf.Clamp(Mathf.FloorToInt((hi.z - _org.z) / _cell), 0, _nz - 1);
            }

            public bool Nearest(Vector3 p, out Vector3 cpt, out Vector3 n, out float dist)
            {
                cpt = Vector3.zero; n = Vector3.up; dist = 0f; LastMat = -1; LastBone = "?"; LastTri = -1;
                int cx = Mathf.FloorToInt((p.x - _org.x) / _cell);
                int cy = Mathf.FloorToInt((p.y - _org.y) / _cell);
                int cz = Mathf.FloorToInt((p.z - _org.z) / _cell);

                float best = float.MaxValue;
                int bestTri = -1;
                float bw0 = 0, bw1 = 0, bw2 = 0;
                Vector3 bestCp = Vector3.zero;

                for (int ring = 0; ring <= 12; ring++)
                {
                    int x0 = Mathf.Max(0, cx - ring), x1 = Mathf.Min(_nx - 1, cx + ring);
                    int y0 = Mathf.Max(0, cy - ring), y1 = Mathf.Min(_ny - 1, cy + ring);
                    int z0 = Mathf.Max(0, cz - ring), z1 = Mathf.Min(_nz - 1, cz + ring);
                    if (cx < -1 || cy < -1 || cz < -1 || cx > _nx || cy > _ny || cz > _nz) continue;

                    for (int z = z0; z <= z1; z++)
                        for (int y = y0; y <= y1; y++)
                        {
                            int baseRow = Idx(x0, y, z);
                            int endRow = Idx(x1, y, z);
                            for (int xe = baseRow; xe <= endRow; xe++)
                            {
                                int s = _starts[xe], e = _starts[xe + 1];
                                for (int k = s; k < e; k++)
                                {
                                    int t = _items[k];
                                    var q = ClosestOnTri(_a[t], _b[t], _c[t], p, out float w0, out float w1, out float w2);
                                    float d = (q - p).sqrMagnitude;
                                    if (d < best) { best = d; bestTri = t; bestCp = q; bw0 = w0; bw1 = w1; bw2 = w2; }
                                }
                            }
                        }

                    // Guaranteed nearest: anything outside the searched cube is at
                    // least `rad` away, so a closer hit is globally minimal.
                    float rad = ring * _cell;
                    if (bestTri >= 0 && best <= rad * rad) break;
                    bool covered = (cx - ring <= 0 && cy - ring <= 0 && cz - ring <= 0 &&
                                    cx + ring >= _nx - 1 && cy + ring >= _ny - 1 && cz + ring >= _nz - 1);
                    if (covered) break;
                }

                if (bestTri < 0) return false;
                n = (WorldNormals[_i0[bestTri]] * bw0 + WorldNormals[_i1[bestTri]] * bw1 +
                     WorldNormals[_i2[bestTri]] * bw2);
                n = n.sqrMagnitude < 1e-8f ? Vector3.up : n.normalized;
                cpt = bestCp;
                dist = Mathf.Sqrt(best);
                LastMat = _sub[bestTri];
                LastTri = bestTri;
                LastBone = (_bodyDom != null && _i0[bestTri] >= 0 && _i0[bestTri] < _bodyDom.Length &&
                            _bodyDom[_i0[bestTri]] != null) ? _bodyDom[_i0[bestTri]] : "?";
                return true;
            }

            /// <summary>Inside test that does not require a watertight mesh: six rays,
            /// look at the orientation of the FIRST hit (front face = outside, back
            /// face = inside), majority vote. A body built from separate open shells
            /// breaks parity counting, but first-hit orientation still works.
            /// Inside6Votes also reports how many rays hit at all, so a marginal
            /// verdict can be filtered out from the cloud.</summary>
            public bool Inside6(Vector3 p)
            {
                int v = Inside6Votes(p, out int rays);
                return rays > 0 && v * 2 > rays;
            }

            public int Inside6Votes(Vector3 p, out int rays)
            {
                int inside = 0;
                rays = 0;
                for (int axis = 0; axis < 3; axis++)
                    for (int s = 0; s < 2; s++)
                    {
                        bool inSide;
                        if (FirstHit(p, axis, s == 0 ? 1 : -1, out inSide)) { rays++; if (inSide) inside++; }
                    }
                return inside;
            }

            bool FirstHit(Vector3 p, int axis, int sgn, out bool inSide)
            {
                inSide = false;
                Vector3 dir = axis == 0 ? Vector3.right : (axis == 1 ? Vector3.up : Vector3.forward);
                dir *= sgn;
                _stamp++;

                int cx = Mathf.Clamp(Mathf.FloorToInt((p.x - _org.x) / _cell), 0, _nx - 1);
                int cy = Mathf.Clamp(Mathf.FloorToInt((p.y - _org.y) / _cell), 0, _ny - 1);
                int cz = Mathf.Clamp(Mathf.FloorToInt((p.z - _org.z) / _cell), 0, _nz - 1);

                int from = axis == 0 ? cx : (axis == 1 ? cy : cz);
                int lim = axis == 0 ? _nx : (axis == 1 ? _ny : _nz);
                float bestT = float.MaxValue;
                bool bestIn = false, found = false;

                for (int k = from; sgn > 0 ? k < lim : k >= 0; k += sgn)
                {
                    int cell = axis == 0 ? Idx(k, cy, cz) : (axis == 1 ? Idx(cx, k, cz) : Idx(cx, cy, k));
                    int s0 = _starts[cell], s1 = _starts[cell + 1];
                    for (int s = s0; s < s1; s++)
                    {
                        int t = _items[s];
                        if (_seen[t] == _stamp) continue;
                        _seen[t] = _stamp;
                        if (_skip[t]) continue;
                        if (RayTriT(p, dir, _a[t], _b[t], _c[t], out float hit))
                        {
                            if (hit < bestT)
                            {
                                bestT = hit;
                                Vector3 nn = Vector3.Cross(_b[t] - _a[t], _c[t] - _a[t]);
                                bestIn = Vector3.Dot(dir, nn) > 0f;
                                found = true;
                            }
                        }
                    }
                    if (found && bestT <= (Mathf.Abs(k - from) * _cell)) break;
                }
                inSide = bestIn;
                return found;
            }

            static bool RayTriT(Vector3 o, Vector3 dir, Vector3 a, Vector3 b, Vector3 c, out float hit)
            {
                hit = 0f;
                Vector3 e1 = b - a, e2 = c - a, pv = Vector3.Cross(dir, e2);
                float det = Vector3.Dot(e1, pv);
                if (Mathf.Abs(det) < 1e-12f) return false;
                float inv = 1f / det;
                Vector3 tv = o - a;
                float u = Vector3.Dot(tv, pv) * inv;
                if (u < 0f || u > 1f) return false;
                Vector3 qv = Vector3.Cross(tv, e1);
                float v = Vector3.Dot(dir, qv) * inv;
                if (v < 0f || u + v > 1f) return false;
                hit = Vector3.Dot(e2, qv) * inv;
                return hit > 1e-5f;
            }

            public bool Inside3(Vector3 p)
            {
                int votes = 0;
                if (AxisOdd(p, 0)) votes++;
                if (AxisOdd(p, 1)) votes++;
                if (AxisOdd(p, 2)) votes++;
                return votes >= 2;
            }

            bool AxisOdd(Vector3 p, int axis)
            {
                _stamp++;
                int cx = Mathf.Clamp(Mathf.FloorToInt((p.x - _org.x) / _cell), 0, _nx - 1);
                int cy = Mathf.Clamp(Mathf.FloorToInt((p.y - _org.y) / _cell), 0, _ny - 1);
                int cz = Mathf.Clamp(Mathf.FloorToInt((p.z - _org.z) / _cell), 0, _nz - 1);
                Vector3 dir = axis == 0 ? Vector3.right : (axis == 1 ? Vector3.up : Vector3.forward);
                int from = axis == 0 ? cx : (axis == 1 ? cy : cz);
                int to = axis == 0 ? _nx : (axis == 1 ? _ny : _nz);

                int count = 0;
                for (int k = from; k < to; k++)
                {
                    int cell = axis == 0 ? Idx(k, cy, cz) : (axis == 1 ? Idx(cx, k, cz) : Idx(cx, cy, k));
                    int s0 = _starts[cell], s1 = _starts[cell + 1];
                    for (int s = s0; s < s1; s++)
                    {
                        int t = _items[s];
                        if (_seen[t] == _stamp) continue;
                        _seen[t] = _stamp;
                        if (_skip[t]) continue;
                        if (RayTri(p, dir, _a[t], _b[t], _c[t])) count++;
                    }
                }
                return (count & 1) == 1;
            }

            static bool RayTri(Vector3 o, Vector3 dir, Vector3 a, Vector3 b, Vector3 c)
            {
                Vector3 e1 = b - a, e2 = c - a, pv = Vector3.Cross(dir, e2);
                float det = Vector3.Dot(e1, pv);
                if (Mathf.Abs(det) < 1e-12f) return false;
                float inv = 1f / det;
                Vector3 tv = o - a;
                float u = Vector3.Dot(tv, pv) * inv;
                if (u < 0f || u > 1f) return false;
                Vector3 qv = Vector3.Cross(tv, e1);
                float v = Vector3.Dot(dir, qv) * inv;
                if (v < 0f || u + v > 1f) return false;
                float t = Vector3.Dot(e2, qv) * inv;
                return t > 1e-5f;
            }

            static Vector3 ClosestOnTri(Vector3 a, Vector3 b, Vector3 c, Vector3 p,
                                        out float wa, out float wb, out float wc)
            {
                Vector3 ab = b - a, ac = c - a, ap = p - a;
                float d1 = Vector3.Dot(ab, ap), d2 = Vector3.Dot(ac, ap);
                if (d1 <= 0f && d2 <= 0f) { wa = 1f; wb = 0f; wc = 0f; return a; }
                Vector3 bp = p - b;
                float d3 = Vector3.Dot(ab, bp), d4 = Vector3.Dot(ac, bp);
                if (d3 >= 0f && d4 <= d3) { wa = 0f; wb = 1f; wc = 0f; return b; }
                float vc = d1 * d4 - d3 * d2;
                if (vc <= 0f && d1 >= 0f && d3 <= 0f)
                { float v = d1 / (d1 - d3); wa = 1f - v; wb = v; wc = 0f; return a + ab * v; }
                Vector3 cpv = p - c;
                float d5 = Vector3.Dot(ab, cpv), d6 = Vector3.Dot(ac, cpv);
                if (d6 >= 0f && d5 <= d6) { wa = 0f; wb = 0f; wc = 1f; return c; }
                float vb = d5 * d2 - d1 * d6;
                if (vb <= 0f && d2 >= 0f && d6 <= 0f)
                { float w = d2 / (d2 - d6); wa = 1f - w; wb = 0f; wc = w; return a + ac * w; }
                float va = d3 * d6 - d5 * d4;
                if (va <= 0f && (d4 - d3) >= 0f && (d5 - d6) >= 0f)
                { float w = (d4 - d3) / ((d4 - d3) + (d5 - d6)); wa = 0f; wb = 1f - w; wc = w; return b + (c - b) * w; }
                float denom = 1f / (va + vb + vc);
                float vv = vb * denom, ww = vc * denom;
                wa = 1f - vv - ww; wb = vv; wc = ww;
                return a + ab * vv + ac * ww;
            }
        }

        static int[] SubOf(Mesh mesh, int triCount)
        {
            var res = new int[triCount];
            for (int i = 0; i < triCount; i++) res[i] = -1;
            for (int s = 0; s < mesh.subMeshCount; s++)
            {
                var d = mesh.GetSubMesh(s);
                int t0 = d.indexStart / 3, t1 = t0 + d.indexCount / 3;
                for (int t = t0; t < t1 && t < triCount; t++) res[t] = s;
            }
            return res;
        }
    }
}
