#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SceneSonar for Blender - geometry telemetry for AI agents.

Per frame it measures how deep one mesh sits inside another: a garment, hair or a
prop inside the body. It writes the same run files as the Unity recorder, so every
reader (scenesonar_miasight / scenesonar_view / scenesonar_clip) works unchanged:

    frames.csv    one row per sample (verts deeper than 1.5 / 3 / 8 mm, max depth)
    sonar.jsonl   enter/exit events: when and which vertex went inside
    pNNNN.bin     point cloud of the frame (MIAS): body + probes with depth
    env.bin       environment (room + floor), written once
    summary.json  totals: max depth, detector self-test, worst points

Blender is Z-up while every reader expects Y-up, so points are written as
(x, z, -y). Nothing else differs from the Unity output.

Launch modes:
  1) headless:  blender -b scene.blend --python scenesonar_blender.py
                (spec path from SCENESONAR_SPEC / MIA_SONAR_SPEC, or --spec)
  2) live:      import inside a running Blender and call
                live_chunk(spec_path, frames_budget) repeatedly. The BlenderMCP
                addon executes one command in the main thread, so the run is
                sliced: the UI stays responsive between slices and the run state
                lives in this module.
  3) report:    blender -b scene.blend --python scenesonar_blender.py -- --report
                (prints @MIA <json>, or writes SCENESONAR_REPORT if set)

Body vs probe:
  body   - the surface depth is measured against (MiaBody, the skin);
  probes - everything that must not end up inside: clothes, hair, jewellery.
           CURVE objects (hair) work too: to_mesh gives vertices, which is enough.

Detector self-test (needle) is part of the contract: a point placed 12 mm inside
the surface must be reported as inside, at ~12 mm. If `detector.rate` is below
95 %, do not trust the numbers of that run.
"""
import json
import math
import os
import struct
import sys
import time
import traceback

# Materials that are not the real skin surface. Empty by default - see the note.
#
# Dropping submeshes is the most common way to get lies: inside/outside is decided
# by rays, and a hole in the body makes surface orientation random. On MIA_v156 the
# 12 mm needle rate fell from 100 % to 87 % when the skin graft below was skipped.
# Real case: on MiaBody the thighs and the crotch are drawn by the SH_G9FemGen
# graft; skipping it "as internal" punches holes exactly there. Never skip visible
# skin. Extra closed shells (teeth, eyes, tongue) do not disturb the rays.
# Set skip only for things that must not count as a surface (jewellery, lash cards):
#   "skip": "PP_,Metal"
DEFAULT_SKIP = ""

MIAS_MAGIC = b"MIAS"
MIAS_VER = 1

LOG_TAG = "[SceneSonar]"


def log(msg):
    print("%s %s" % (LOG_TAG, msg), flush=True)


def _np():
    import numpy
    return numpy


# --------------------------------------------------------------------------
# launch
# --------------------------------------------------------------------------

def load_spec(path=None):
    """Spec is a JSON dict; path from argument, env, or a bare default."""
    path = path or os.environ.get("SCENESONAR_SPEC") or os.environ.get("MIA_SONAR_SPEC") or ""
    if path and os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return json.load(f), path
    out = os.environ.get("SCENESONAR_OUT") or os.environ.get("MIA_SONAR_OUT") or "scenesonar_run"
    return {"out": out}, path


def parse_frames(spec):
    """"1-120" / "1,10,50-60" / empty = the whole scene range."""
    import bpy
    sc = bpy.context.scene
    txt = (spec.get("frames") or "").strip()
    if not txt:
        return list(range(int(sc.frame_start), int(sc.frame_end) + 1))
    out = []
    for part in txt.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part[1:]:
            a, b = part.split("-", 1)
            out.extend(range(int(a), int(b) + 1))
        else:
            out.append(int(part))
    return out


def _bbox(o):
    """World-space AABB of the object (rest state, ignores deformation)."""
    from mathutils import Vector
    try:
        mw = o.matrix_world
        pts = [mw @ Vector(c) for c in o.bound_box]
        lo = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
        hi = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
        return lo, hi
    except Exception:
        return None


def _np_verts(o):
    if o.type == 'MESH':
        return len(o.data.vertices)
    if o.type == 'CURVE':
        return len(o.data.splines)
    return 0


# --------------------------------------------------------------------------
# geometry of one frame
# --------------------------------------------------------------------------

def _eval_geom(o, dg, np):
    """World vertices/triangles of the EVALUATED object (modifiers applied)."""
    eo = o.evaluated_get(dg)
    me = eo.to_mesh()
    if me is None or len(me.vertices) == 0:
        eo.to_mesh_clear()
        return None
    n = len(me.vertices)
    co = np.empty(n * 3, dtype=np.float64)
    me.vertices.foreach_get("co", co)
    co = co.reshape(n, 3)
    mw = np.array(eo.matrix_world, dtype=np.float64)          # 4x4, translation in [:3,3]
    co = co @ mw[:3, :3].T + mw[:3, 3]

    tri = np.zeros((0, 3), dtype=np.int64)
    tri_mat = np.zeros(0, dtype=np.int64)
    try:
        me.calc_loop_triangles()
        m = len(me.loop_triangles)
        if m:
            tri = np.empty(m * 3, dtype=np.int64)
            me.loop_triangles.foreach_get("vertices", tri)
            tri = tri.reshape(m, 3)
            pidx = np.empty(m, dtype=np.int64)
            me.loop_triangles.foreach_get("polygon_index", pidx)
            pmat = np.zeros(len(me.polygons), dtype=np.int64)
            me.polygons.foreach_get("material_index", pmat)
            tri_mat = pmat[pidx]
    except Exception as e:
        log("triangles %s: %s" % (o.name, e))

    mats = [(me.materials[i].name if i < len(me.materials) and me.materials[i] else "?")
            for i in range(len(me.materials))]
    eo.to_mesh_clear()
    return {"co": co, "tri": tri, "tri_mat": tri_mat, "mats": mats, "n": n}


class Surface(object):
    """Body surface: BVH + mapping from triangle to material and bone."""

    def __init__(self, verts, tris, tri_mat, mats, tri_bone, bones, np):
        from mathutils.bvhtree import BVHTree
        self.verts = verts
        self.tris = tris
        self.tri_mat = tri_mat
        self.mats = mats
        self.tri_bone = tri_bone
        self.bones = bones
        self.bvh = None
        if len(tris):
            vl = verts.tolist()
            pl = [tuple(t) for t in tris.tolist()]
            self.bvh = BVHTree.FromPolygons(vl, pl, all_triangles=True)
        self.np = np

    def material(self, idx):
        if idx is None or idx < 0 or idx >= len(self.tri_mat):
            return "?"
        k = int(self.tri_mat[idx])
        return self.mats[k] if 0 <= k < len(self.mats) else "?"

    def bone(self, idx):
        if idx is None or idx < 0 or idx >= len(self.tri_bone):
            return "?"
        k = int(self.tri_bone[idx])
        return self.bones[k] if 0 <= k < len(self.bones) else "?"

    def inside6(self, p):
        """Inside? Six rays, orientation of the FIRST hit, majority vote.

        Front face (normal towards the ray) = outside, back face = inside. No
        parity counting is needed, so the test survives a body assembled from
        separate open shells. The Unity adapter uses the same idea (Inside6).
        """
        from mathutils import Vector
        if self.bvh is None:
            return False
        inside = total = 0
        for d in ((1.0, 0.0, 0.0), (-1.0, 0.0, 0.0),
                  (0.0, 1.0, 0.0), (0.0, -1.0, 0.0),
                  (0.0, 0.0, 1.0), (0.0, 0.0, -1.0)):
            dv = Vector(d)
            loc, nor, idx, dist = self.bvh.ray_cast(Vector(p), dv, 50.0)
            if loc is None:
                continue
            total += 1
            if nor.dot(dv) > 0.0:
                inside += 1
        return total > 0 and inside * 2 > total


# --------------------------------------------------------------------------
# run
# --------------------------------------------------------------------------

class Run(object):
    def __init__(self, spec, np):
        self.spec = spec
        self.np = np
        self.out = spec["out"]
        self.enter = float(spec.get("enter_mm", 2.0)) / 1000.0
        self.exit = float(spec.get("exit_mm", 0.5)) / 1000.0
        self.near = 0.020
        self.needle_depths = (0.012, 0.045)
        self.body_stride = max(1, int(spec.get("body_stride", 2)))
        self.capture = bool(spec.get("capture"))
        self.cap_every = max(1, int(spec.get("cap_every", 3)))
        self.needle_on = bool(spec.get("needle", True))
        self.skip = [s.strip().lower() for s in (spec.get("skip") or "").split(",") if s.strip()]
        self.skip_obj = [s.strip().lower() for s in (spec.get("skip_obj") or "").split(",") if s.strip()]

        self.sample = 0
        self.enter_ev = 0
        self.exit_ev = 0
        self.needle_try = self.needle_hit = 0
        self.deep_try = self.deep_hit = 0
        self.far = self.deep = self.skipped = 0
        self.max_depth = 0.0
        self.prev = {}
        self.top = []
        self.per_part = {}
        self.cloth_total = 0
        self.t0 = time.time()
        self.started = False
        self.done = False
        self.body = []
        self.probes = []
        self._dom = {}
        self._csv = None
        self._jsonl = None
        self.frames = []
        self.fi = 0
        self.frame_now = None
        self.frame0 = 1
        self._motion = None
        self._motion_deg = 0.0
        self._motion_hz = 0.5
        self._motion_base = None
        self._ground = 0.0
        self._mat_report = []
        self._frame_saved = None
        self._anim_saved = []
        self._finished = False
        self._cam = None

    # ---------------------------------------------------------------- start
    def begin(self):
        import bpy
        sc = bpy.context.scene
        self.frame0 = int(sc.frame_start)
        every = max(1, int(self.spec.get("every", 1)))
        self.frames = parse_frames(self.spec)[::every]
        if not self.frames:
            raise RuntimeError("empty frame list")
        self._frame_saved = int(sc.frame_current)
        self.body = self._pick_body()
        self.probes = self._pick_probes()
        self._apply_action()
        self._motion_init()
        os.makedirs(self.out, exist_ok=True)
        self._csv = open(os.path.join(self.out, "frames.csv"), "w", encoding="utf-8", newline="")
        self._csv.write("sample,frame,time,clothVerts,inside15,over3,over8,maxDepthMM,"
                        "meanInsideMM,farHits,needleTry,needleHit,deepHits\n")
        self._jsonl = open(os.path.join(self.out, "sonar.jsonl"), "w", encoding="utf-8")
        self._write_env()
        self._write_run_json_if_missing()
        self.started = True
        log("start: body=%s (%d verts), probes=%s, frames=%d, fps=%s, out=%s" % (
            ",".join(o.name for o in self.body),
            sum(len(o.data.vertices) for o in self.body if o.type == 'MESH'),
            ",".join(o.name for o in self.probes) or "-",
            len(self.frames), sc.render.fps, self.out))

    def _write_run_json_if_missing(self):
        """Marks direct (non-MCP) headless runs so sonar_list shows the engine."""
        p = os.path.join(self.out, "run.json")
        if os.path.exists(p):
            return
        try:
            import bpy
            with open(p, "w", encoding="utf-8") as f:
                json.dump({"tag": os.path.basename(self.out), "dir": self.out,
                           "pid": os.getpid(), "engine": "blender", "mode": "headless",
                           "blend": bpy.data.filepath, "body": self.spec.get("body", ""),
                           "probes": self.spec.get("probes", ""),
                           "frames": self.spec.get("frames", ""),
                           "motion": self.spec.get("motion", ""), "started": time.time()},
                          f, ensure_ascii=False, indent=1)
        except Exception as e:
            log("run.json: %s" % e)

    def _pick_body(self):
        import bpy
        want = (self.spec.get("body") or "").strip()
        if want:
            out = []
            for name in [x.strip() for x in want.split(",") if x.strip()]:
                o = bpy.data.objects.get(name)
                if o is None:
                    cand = [x for x in bpy.data.objects
                            if x.type == 'MESH' and name.lower() in x.name.lower()]
                    if not cand:
                        raise RuntimeError("body not found: " + name)
                    o = cand[0]
                out.append(o)
            return out
        best, bestn = None, 0
        for o in bpy.data.objects:
            if o.type != 'MESH' or o.hide_render:
                continue
            n = len(o.data.vertices)
            if n > bestn and any(m.type == 'ARMATURE' for m in o.modifiers):
                best, bestn = o, n
        if best is None:
            for o in bpy.data.objects:
                if o.type == 'MESH' and len(o.data.vertices) > bestn:
                    best, bestn = o, len(o.data.vertices)
        if best is None:
            raise RuntimeError("no mesh to use as body")
        return [best]

    def _pick_probes(self):
        import bpy
        want = (self.spec.get("probes") or "").strip()
        bodyset = set(o.name for o in self.body)
        if want:
            out = []
            for name in [x.strip() for x in want.split(",") if x.strip()]:
                o = bpy.data.objects.get(name)
                if o is None:
                    cand = [x for x in bpy.data.objects
                            if x.type in ('MESH', 'CURVE') and name.lower() in x.name.lower()]
                    if not cand:
                        raise RuntimeError("probe not found: " + name)
                    o = cand[0]
                out.append(o)
            return out

        bb = None
        for o in self.body:
            b = _bbox(o)
            if b is None:
                continue
            if bb is None:
                bb = [b[0].copy(), b[1].copy()]
            else:
                for k in range(3):
                    bb[0][k] = min(bb[0][k], b[0][k])
                    bb[1][k] = max(bb[1][k], b[1][k])
        out = []
        for o in bpy.data.objects:
            if o.type not in ('MESH', 'CURVE') or o.name in bodyset:
                continue
            if o.hide_render or o.hide_viewport:
                continue
            if any(s in o.name.lower() for s in self.skip_obj):
                continue
            if _np_verts(o) == 0:
                continue
            if bb is not None:
                ob = _bbox(o)
                if ob is None:
                    continue
                pad = 0.40
                if (ob[1][0] < bb[0][0] - pad or ob[0][0] > bb[1][0] + pad or
                        ob[1][1] < bb[0][1] - pad or ob[0][1] > bb[1][1] + pad or
                        ob[1][2] < bb[0][2] - pad or ob[0][2] > bb[1][2] + pad):
                    continue
            out.append(o)
        out.sort(key=lambda o: -_np_verts(o))
        return out

    def _apply_action(self):
        import bpy
        name = (self.spec.get("action") or "").strip()
        if not name:
            return
        act = bpy.data.actions.get(name)
        if act is None:
            cand = [a for a in bpy.data.actions if name.lower() in a.name.lower()]
            if not cand:
                log("action not found: " + name)
                return
            act = cand[0]
        done = []
        for o in bpy.data.objects:
            if o.type != 'ARMATURE':
                continue
            try:
                if o.animation_data is None:
                    o.animation_data_create()
                prev = (o, o.animation_data.action,
                        getattr(o.animation_data, "action_slot", None))
                self._anim_saved.append(prev)
                o.animation_data.action = act
                if hasattr(o.animation_data, "action_slot") and getattr(act, "slots", None):
                    try:
                        o.animation_data.action_slot = act.slots[0]
                    except Exception:
                        pass
                done.append(o.name)
            except Exception as e:
                log("action on %s: %s" % (o.name, e))
        log("action %s -> %s" % (act.name, ",".join(done) or "no armatures"))

    def _motion_init(self):
        spec = (self.spec.get("motion") or "").strip()
        if not spec:
            return
        try:
            bone, deg, hz = spec.split(":")
            self._motion_deg = float(deg)
            self._motion_hz = float(hz)
        except Exception:
            log("motion: expected \"bone:degrees:Hz\", got %r" % spec)
            return
        import bpy
        arm = None
        for o in bpy.data.objects:
            if o.type == 'ARMATURE' and bone in o.pose.bones:
                arm = o
                break
        if arm is None:
            for o in bpy.data.objects:
                if o.type == 'ARMATURE':
                    for pb in o.pose.bones:
                        if pb.name.endswith(bone):
                            arm, bone = o, pb.name
                            break
                if arm:
                    break
        if arm is None:
            log("motion bone not found: " + bone)
            return
        self._motion = arm.pose.bones[bone]
        self._motion_base = self._motion.matrix_basis.copy()
        log("motion: %s.%s +-%s deg %s Hz" % (arm.name, bone, self._motion_deg, self._motion_hz))

    def _motion_apply(self, frame):
        if self._motion is None:
            return
        from mathutils import Matrix
        t = (frame - self.frames[0]) / float(max(1, int(self.spec.get("fps", 24))))
        k = math.sin(2.0 * math.pi * self._motion_hz * t)
        self._motion.matrix_basis = (self._motion_base @
                                     Matrix.Rotation(math.radians(self._motion_deg) * k, 4, 'X'))

    # ------------------------------------------------------------- environment
    def _write_env(self):
        import bpy
        np = self.np
        bb = None
        for o in self.body:
            b = _bbox(o)
            if b is None:
                continue
            if bb is None:
                bb = [b[0].copy(), b[1].copy()]
            else:
                for k in range(3):
                    bb[0][k] = min(bb[0][k], b[0][k])
                    bb[1][k] = max(bb[1][k], b[1][k])
        if bb is None:
            return
        self._ground = float(bb[0][2])
        skip = set(o.name for o in self.body) | set(o.name for o in self.probes)
        dg = bpy.context.evaluated_depsgraph_get()
        pts = []
        for o in bpy.data.objects:
            if o.type not in ('MESH', 'CURVE') or o.name in skip:
                continue
            if o.hide_render or o.hide_viewport or _np_verts(o) == 0:
                continue
            ob = _bbox(o)
            if ob is None:
                continue
            pad = 0.40
            if (ob[1][0] < bb[0][0] - pad or ob[0][0] > bb[1][0] + pad or
                    ob[1][1] < bb[0][1] - pad or ob[0][1] > bb[1][1] + pad or
                    ob[1][2] < bb[0][2] - pad or ob[0][2] > bb[1][2] + pad):
                continue
            # fully inside the body bounding box - a part of the character
            # (jewellery, piercings), not the room
            if (ob[0][0] >= bb[0][0] and ob[1][0] <= bb[1][0] and
                    ob[0][1] >= bb[0][1] and ob[1][1] <= bb[1][1] and
                    ob[0][2] >= bb[0][2] and ob[1][2] <= bb[1][2]):
                continue
            try:
                g = _eval_geom(o, dg, np)
                if g is None:
                    continue
                co = g["co"]
                stride = max(1, len(co) // 900)
                for p in co[::stride].tolist():
                    if (bb[0][0] - pad <= p[0] <= bb[1][0] + pad and
                            bb[0][1] - pad <= p[1] <= bb[1][1] + pad and
                            bb[0][2] - pad <= p[2] <= bb[1][2] + pad):
                        pts.append(p)
            except Exception as e:
                log("environment %s: %s" % (o.name, e))
            if len(pts) > 40000:
                break
        n_room = len(pts)
        cx = (bb[0][0] + bb[1][0]) / 2.0
        cy = (bb[0][1] + bb[1][1]) / 2.0
        # Floor: only under the feet, +-0.3 m, 10 cm step. A wide +-0.6 m grid
        # eats half of the frame and dims the figure (that was the Unity default).
        step = 0.10
        n = 7
        for i in range(n):
            for j in range(n):
                pts.append((cx - 0.3 + i * step, cy - 0.3 + j * step, self._ground))

        # Blender coordinates; _write_cloud converts to Y-up
        P = np.array(pts, dtype=np.float64) if pts else np.zeros((0, 3))
        C = np.full(len(P), 2, dtype=np.int64)          # 2 = room
        C[n_room:] = 3                                   # 3 = floor
        self._write_cloud(os.path.join(self.out, "env.bin"), P, np.zeros(len(P)), C)
        log("environment: %d room points + %d floor grid, ground z=%s" % (
            n_room, len(P) - n_room, round(self._ground, 3)))

    # ---------------------------------------------------------------- surface
    def _bones_of(self, o, n_eval):
        if o.name in self._dom:
            return self._dom[o.name]
        np = self.np
        res = None
        try:
            if o.type == 'MESH' and len(o.data.vertices) == n_eval and len(o.vertex_groups):
                gid = np.full(n_eval, -1, dtype=np.int64)
                for i, v in enumerate(o.data.vertices):
                    best, bw = -1, 0.0
                    for g in v.groups:
                        if g.weight > bw:
                            bw, best = g.weight, g.group
                    if bw >= 0.15:
                        gid[i] = best
                res = (gid, [g.name for g in o.vertex_groups])
        except Exception as e:
            log("weights %s: %s" % (o.name, e))
        self._dom[o.name] = res
        return res

    def _build_surface(self, dg):
        np = self.np
        vs, ts, tms, tbs = [], [], [], []
        mats, bones = [], []
        base = 0
        report = []
        for o in self.body:
            g = _eval_geom(o, dg, np)
            if g is None or len(g["tri"]) == 0:
                log("body %s: no triangles" % o.name)
                continue
            co, tri, tri_mat = g["co"], g["tri"], g["tri_mat"]
            # skip interior shells by material name (before index offsetting)
            if self.skip and len(g["mats"]):
                bad = set(k for k, nm in enumerate(g["mats"])
                          if any(p in nm.lower() for p in self.skip))
                if bad:
                    keep = np.array([int(m) not in bad for m in tri_mat], dtype=bool)
                    tri, tri_mat = tri[keep], tri_mat[keep]
            mo = len(mats)
            mats.extend(g["mats"])
            tri_mat = tri_mat + mo
            if len(tri) == 0:
                continue
            bn = self._bones_of(o, len(co))
            if bn is not None:
                gid, gnames = bn
                bo = len(bones)
                bones.extend(gnames)
                tbi = gid[tri[:, 0]] + bo
            else:
                tbi = np.full(len(tri), -1, dtype=np.int64)
            vs.append(co)
            ts.append(tri + base)
            tms.append(tri_mat)
            tbs.append(tbi)
            base += len(co)
            cnt = {}
            for m in tri_mat.tolist():
                cnt[m] = cnt.get(m, 0) + 1
            for m, c in sorted(cnt.items()):
                report.append("%s=%d" % (mats[m] if m < len(mats) else "?", c))
        if not vs:
            raise RuntimeError("body has no triangles after the skip filter")
        verts = np.concatenate(vs)
        tris = np.concatenate(ts)
        self._mat_report = report
        return Surface(verts, tris, np.concatenate(tms), mats,
                       np.concatenate(tbs), bones, np)

    # ------------------------------------------------------------------ frame
    def step(self):
        import bpy
        np = self.np
        from mathutils import Vector
        frame = self.frames[self.fi]
        self.fi += 1
        self.frame_now = frame
        bpy.context.scene.frame_set(frame)
        self._motion_apply(frame)
        bpy.context.view_layer.update()
        dg = bpy.context.evaluated_depsgraph_get()

        surf = self._build_surface(dg)
        self.sample += 1
        t = (frame - self.frame0) / float(max(1, int(self.spec.get("fps", 24))))

        recs = []          # (x, y, z, depth) of probes
        inside15 = over3 = over8 = 0
        sum_depth = 0.0
        n_depth = 0
        sample_max = 0.0
        cloth_verts = 0

        for oi, o in enumerate(self.probes):
            g = _eval_geom(o, dg, np)
            if g is None:
                continue
            co = g["co"]
            n = len(co)
            cloth_verts += n
            bn = self._bones_of(o, n)
            for i in range(n):
                p = co[i].tolist()
                loc, nor, idx, ud = (surf.bvh.find_nearest(Vector(p))
                                     if surf.bvh else (None, None, None, None))
                if loc is None:
                    self.skipped += 1
                    recs.append((p[0], p[1], p[2], 0.0))
                    continue
                nx, ny, nz = nor
                signed = (p[0] - loc[0]) * nx + (p[1] - loc[1]) * ny + (p[2] - loc[2]) * nz
                depth = -signed if signed < 0 else 0.0
                if depth > 0.003 and ud > self.near:
                    # deeper than 20 mm the nearest-triangle normal lies; ask rays
                    if surf.inside6(tuple(p)):
                        depth = float(ud)
                        self.deep += 1
                    else:
                        depth = 0.0
                        self.far += 1
                recs.append((p[0], p[1], p[2], depth))

                if depth > 0.0015:
                    inside15 += 1
                    sum_depth += depth
                    n_depth += 1
                if depth > 0.003:
                    over3 += 1
                    bone = "?"
                    if bn is not None and bn[1] and bn[0][i] >= 0:
                        bone = bn[1][bn[0][i]]
                    self.top.append((depth, o.name, i, (p[0], p[1], p[2]),
                                     surf.material(idx), bone, surf.bone(idx)))
                if depth > 0.008:
                    over8 += 1
                if depth > sample_max:
                    sample_max = depth
                if depth > self.max_depth:
                    self.max_depth = depth

                key = (oi << 32) | i
                was = self.prev.get(key, False)
                now = depth > self.exit if was else depth > self.enter
                if now and not was:
                    self.emit("enter", o.name, i, p, depth, t)
                elif was and not now:
                    self.emit("exit", o.name, i, p, depth, t)
                self.prev[key] = now

                if self.needle_on and depth < 0.001 and i % 251 == 0:
                    self._needle(surf, loc, nor)

        self.cloth_total = cloth_verts
        mean = (1000.0 * sum_depth / n_depth) if n_depth else 0.0
        self._csv.write("%d,%d,%.3f,%d,%d,%d,%d,%.2f,%.2f,%d,%d,%d,%d\n" % (
            self.sample, frame, t, cloth_verts, inside15, over3, over8,
            sample_max * 1000.0, mean, self.far, self.needle_try, self.needle_hit, self.deep))
        self._csv.flush()

        # cloud: body (thinned) + probes with depth
        bpts = surf.verts[::self.body_stride]
        P = np.empty((len(bpts) + len(recs), 3), dtype=np.float64)
        D = np.zeros(len(P), dtype=np.float64)
        C = np.zeros(len(P), dtype=np.int64)
        P[:len(bpts)] = bpts
        if recs:
            r = np.array(recs, dtype=np.float64)
            P[len(bpts):] = r[:, :3]
            D[len(bpts):] = r[:, 3]
            C[len(bpts):] = 1
        self._write_cloud(os.path.join(self.out, "p%04d.bin" % self.sample), P, D, C)

        if self.capture and self.sample % self.cap_every == 0:
            self._capture(frame)

        if self.sample % 5 == 0 or over3 > 0:
            log("#%d frame %d t=%.2f probe %d verts, >3mm %d, max %.1f mm" % (
                self.sample, frame, t, cloth_verts, over3, sample_max * 1000.0))
        if self.fi >= len(self.frames):
            self.done = True
        self.progress()
        return self.done

    def _needle(self, surf, loc, nor):
        """Self-test: a point 12 mm and 45 mm inside must be seen as inside.

        The acceptance criterion is 12 mm (`rate` >= 95 %) - the scale sonar is
        meant to catch. 45 mm is reported separately (`deep_rate`): on arms and
        thighs a 45 mm point leaves the body, so misses there are a limit of the
        method, not a bug.
        """
        from mathutils import Vector
        c = Vector(loc)
        nn = Vector(nor)
        for k, depth in enumerate(self.needle_depths):
            inside = c - nn * depth
            hit = surf.bvh.find_nearest(inside)
            if hit[0] is None:
                continue
            ok = surf.inside6(tuple(inside)) and abs(hit[3] - depth) <= depth * 0.35 + 0.004
            if k == 0:
                self.needle_try += 1
                if ok:
                    self.needle_hit += 1
            else:
                self.deep_try += 1
                if ok:
                    self.deep_hit += 1

    def emit(self, ev, part, idx, p, depth, t):
        if ev == "enter":
            self.enter_ev += 1
            self.per_part[part] = self.per_part.get(part, 0) + 1
        else:
            self.exit_ev += 1
        self._jsonl.write(json.dumps({
            "ev": ev, "t": round(t, 3), "sample": self.sample, "part": part,
            "idx": idx, "x": round(p[0], 4), "y": round(p[2], 4), "z": round(-p[1], 4),
            "depth_mm": round(depth * 1000.0, 2)}, ensure_ascii=False) + "\n")
        self._jsonl.flush()

    # ---------------------------------------------------------------- output
    def _write_cloud(self, path, P, D, C):
        np = self.np
        n = len(P)
        arr = np.zeros(n, dtype=[("x", "<f4"), ("y", "<f4"), ("z", "<f4"),
                                 ("d", "<f4"), ("c", "<i4")])
        if n:
            # Y-up: (x, z, -y) - the same frame the Unity adapter writes
            arr["x"] = P[:, 0]
            arr["y"] = P[:, 2]
            arr["z"] = -P[:, 1]
            arr["d"] = D
            arr["c"] = C
        with open(path, "wb") as f:
            f.write(MIAS_MAGIC)
            f.write(struct.pack("<ii", MIAS_VER, n))
            arr.tofile(f)

    def _capture(self, frame):
        import bpy
        sc = bpy.context.scene
        try:
            if self._cam is None:
                self._cam = sc.camera
                if self._cam is None:
                    for o in bpy.data.objects:
                        if o.type == 'CAMERA':
                            self._cam = o
                            break
                if self._cam is None:
                    log("capture: no camera")
                    self.capture = False
                    return
                sc.camera = self._cam
                try:
                    sc.render.engine = 'BLENDER_WORKBENCH'
                except Exception:
                    pass
                sc.render.resolution_x = 640
                sc.render.resolution_y = 900
                sc.render.resolution_percentage = 100
                sc.render.image_settings.file_format = 'PNG'
            d = os.path.join(self.out, "cap")
            os.makedirs(d, exist_ok=True)
            sc.render.filepath = os.path.join(d, "c%04d.png" % self.sample)
            bpy.ops.render.render(write_still=True)
        except Exception as e:
            log("capture disabled: %s" % e)
            self.capture = False

    def _restore_scene(self):
        """Put the scene back: frame, motion bone, any swapped action."""
        try:
            import bpy
            if self._motion is not None and self._motion_base is not None:
                self._motion.matrix_basis = self._motion_base
            for o, act, slot in self._anim_saved:
                if o.animation_data is None:
                    continue
                o.animation_data.action = act
                if slot is not None and hasattr(o.animation_data, "action_slot"):
                    try:
                        o.animation_data.action_slot = slot
                    except Exception:
                        pass
            self._anim_saved = []
            if self._frame_saved is not None:
                bpy.context.scene.frame_set(self._frame_saved)
            bpy.context.view_layer.update()
        except Exception as e:
            log("could not restore the scene: %s" % e)

    def progress(self):
        info = {"state": "done" if self.done else "running",
                "sample": self.sample, "frame": self.frame_now,
                "frames_total": len(self.frames), "frames_done": min(self.fi, len(self.frames)),
                "max_depth_mm": round(self.max_depth * 1000.0, 2),
                "updated": round(time.time(), 2)}
        with open(os.path.join(self.out, "progress.json"), "w", encoding="utf-8") as f:
            json.dump(info, f, ensure_ascii=False)
        return info

    def finish(self, why):
        if not self.started or self._finished:
            return
        self._finished = True
        self._restore_scene()
        try:
            if self._csv:
                self._csv.flush()
                self._csv.close()
                self._csv = None
            if self._jsonl:
                self._jsonl.flush()
                self._jsonl.close()
                self._jsonl = None
            self.top.sort(key=lambda x: -x[0])
            worst = []
            for (depth, part, idx, p, mat, cbone, bbone) in self.top[:15]:
                worst.append({"depth_mm": round(depth * 1000.0, 1),
                              "part": "%s#%d" % (part, idx),
                              "pos": [round(p[0], 3), round(p[2], 3), round(-p[1], 3)],
                              "material": mat, "clothBone": cbone, "bodyBone": bbone})
            secs = time.time() - self.t0
            rates = lambda a, b: round(100.0 * a / b, 1) if b else 0.0
            summary = {
                "engine": "blender",
                "reason": why,
                "samples": self.sample,
                "seconds": round(secs, 2),
                "clothVerts": self.cloth_total,
                "events": {"enter": self.enter_ev, "exit": self.exit_ev},
                "maxDepthMM": round(self.max_depth * 1000.0, 2),
                "farHits": self.far, "deepHits": self.deep, "skipped": self.skipped,
                "needle": {"try": self.needle_try, "hit": self.needle_hit,
                           "rate": rates(self.needle_hit, self.needle_try),
                           "deep_try": self.deep_try, "deep_hit": self.deep_hit,
                           "deep_rate": rates(self.deep_hit, self.deep_try)},
                "perPartEnter": self.per_part,
                "worst": worst,
                "materials": self._mat_report,
                "body": [o.name for o in self.body],
                "probes": [o.name for o in self.probes],
                "frames": [self.frames[0], self.frames[-1]] if self.frames else [],
                "up": "Y (Blender Z-up converted)",
            }
            with open(os.path.join(self.out, "summary.json"), "w", encoding="utf-8") as f:
                json.dump(summary, f, ensure_ascii=False, indent=1)
            self.progress()
            log("DONE: %s, samples %d, enter/exit %d/%d, max %.1f mm, needle %d/%d, "
                "deep %d/%d, far %d" % (
                    why, self.sample, self.enter_ev, self.exit_ev, self.max_depth * 1000.0,
                    self.needle_hit, self.needle_try, self.deep_hit, self.deep_try, self.far))
        except Exception as e:
            log("summary write failed: %s" % e)
            traceback.print_exc()

    def run_all(self):
        self.begin()
        while not self.done:
            self.step()
        self.finish("captured")


# --------------------------------------------------------------------------
# modes
# --------------------------------------------------------------------------

_LIVE = {}


def _marker(payload):
    print("@MIA " + json.dumps(payload, ensure_ascii=False), flush=True)
    return payload


def live_chunk(spec_path=None, frames_budget=10):
    """Process the next frames inside a running Blender. State lives in this module."""
    np = _np()
    spec, path = load_spec(spec_path)
    key = spec["out"]
    run = _LIVE.get(key)
    err = None
    try:
        if run is None:
            run = Run(spec, np)
            run.begin()
            _LIVE[key] = run
        n = 0
        while not run.done and n < int(frames_budget):
            run.step()
            n += 1
        if run.done:
            run.finish("captured")
        prog = run.progress()
    except Exception as e:
        err = "%s: %s" % (type(e).__name__, e)
        traceback.print_exc()
        if run is not None:
            run.done = True
            try:
                run.finish("error: " + err)
            except Exception:
                pass
            prog = run.progress()
        else:
            prog = {"state": "failed", "error": err}
        prog["state"] = "failed"
    prog["error"] = err
    return _marker(prog)


def scene_report():
    """What the scene has: body candidates, probes, materials, frames."""
    import bpy
    sc = bpy.context.scene
    out = {"blender": bpy.app.version_string,
           "file": bpy.data.filepath,
           "frames": [int(sc.frame_start), int(sc.frame_end), sc.render.fps],
           "unit_scale": sc.unit_settings.scale_length,
           "actions": [a.name for a in bpy.data.actions][:20],
           "objects": []}
    for o in bpy.data.objects:
        if o.type not in ('MESH', 'CURVE'):
            continue
        e = {"name": o.name, "type": o.type,
             "hidden": bool(o.hide_render or o.hide_viewport),
             "parent": o.parent.name if o.parent else None,
             "armature": any(m.type == 'ARMATURE' for m in o.modifiers)}
        if o.type == 'MESH':
            me = o.data
            try:
                me.calc_loop_triangles()
                tris = len(me.loop_triangles)
            except Exception:
                tris = 0
            e["verts"] = len(me.vertices)
            e["tris"] = tris
            cnt = {}
            try:
                for lt in me.loop_triangles:
                    mi = me.polygons[lt.polygon_index].material_index
                    cnt[mi] = cnt.get(mi, 0) + 1
            except Exception:
                for p in me.polygons:
                    cnt[p.material_index] = cnt.get(p.material_index, 0) + 1
            e["materials"] = [
                "%s=%d" % (me.materials[k].name if k < len(me.materials) and me.materials[k] else "?",
                           c) for k, c in sorted(cnt.items())]
        else:
            e["splines"] = len(o.data.splines)
            e["points"] = sum(len(s.bezier_points) or len(s.points) for s in o.data.splines)
        out["objects"].append(e)
    return out


def main():
    argv = sys.argv
    try:
        if "--report" in argv:
            rep = scene_report()
            dest = os.environ.get("SCENESONAR_REPORT") or os.environ.get("MIA_SONAR_REPORT")
            if dest:
                with open(dest, "w", encoding="utf-8") as f:
                    json.dump(rep, f, ensure_ascii=False, indent=1)
            _marker(rep)
            return
        spec, path = load_spec()
        run = Run(spec, _np())
        try:
            run.run_all()
        except Exception as e:
            log("FAILED: %s: %s" % (type(e).__name__, e))
            traceback.print_exc()
            run.done = True
            run.finish("error: %s: %s" % (type(e).__name__, e))
            raise
    except SystemExit:
        raise
    except Exception:
        sys.exit(1)


if __name__ == "__main__":
    main()
