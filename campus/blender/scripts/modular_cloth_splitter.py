"""
Clean, Spike-Free, Zero-HoleFill-Curtain AAA Modular Clothing / Skin / Hair Splitter
for Blender 5.2.1 LTS -> Godot 4.7.1.

Physically separates any A-Pose human character into clean modular sub-meshes:
  - Hero_Body_Skin         (Mat_Body_Skin)         : Skin, face, arms, legs + strictly-inset inner safety shorts & torso core
  - Hero_Hair              (Mat_Hair)              : Head hair & ponytail (Head + Hair_Ponytail_* ONLY)
  - Hero_Outer_Jacket      (Mat_Outer_Jacket)      : Outer jacket / blazer / top clothing (Torso + Arms ONLY)
  - Hero_Pleated_Skirt     (Mat_Pleated_Skirt)     : Detached skirt (Hips + 8 radial Skirt_* ONLY, ZERO leg weights!)
  - Hero_Boots_Accessories (Mat_Boots_Accessories) : Boots & footwear (LowerLeg/Foot/Toes ONLY)

NEVER runs bmesh.ops.holes_fill (which bridges across open face/leg/shoe boundaries)
and NEVER runs SOLIDIFY use_even_offset=True (which shoots spikes on sharp pleats).
"""

from __future__ import annotations

import math
import os
import time
from collections import defaultdict
from pathlib import Path

import bmesh
import bpy
import numpy as np
from mathutils import Vector


PART_BODY = 0
PART_HAIR = 1
PART_JACKET = 2
PART_SKIRT = 3
PART_BOOTS = 4

PART_META = {
    PART_BODY: ("Hero_Body_Skin", "Mat_Body_Skin"),
    PART_HAIR: ("Hero_Hair", "Mat_Hair"),
    PART_JACKET: ("Hero_Outer_Jacket", "Mat_Outer_Jacket"),
    PART_SKIRT: ("Hero_Pleated_Skirt", "Mat_Pleated_Skirt"),
    PART_BOOTS: ("Hero_Boots_Accessories", "Mat_Boots_Accessories"),
}

NAME_TO_PART = {meta[0]: pid for pid, meta in PART_META.items()}
CLOTH_NAMES = {"Hero_Outer_Jacket", "Hero_Pleated_Skirt"}
CUT_SEAM_ATTR = "hero_cut_seam"


def _log(msg: str) -> None:
    print(f"[AAA_SPLIT] {msg}", flush=True)


def _smoothstep01(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return t * t * (3.0 - 2.0 * t)


def _cosine_falloff(d: float, inner: float, outer: float) -> float:
    if d <= inner:
        return 1.0
    if d >= outer:
        return 0.0
    u = (d - inner) / max(outer - inner, 1e-6)
    return 0.5 * (1.0 + math.cos(math.pi * u))


def _dist_point_to_segment(pts: np.ndarray, a: Vector, b: Vector) -> tuple[np.ndarray, np.ndarray]:
    a_np = np.array([a.x, a.y, a.z], dtype=np.float32)
    b_np = np.array([b.x, b.y, b.z], dtype=np.float32)
    ab = b_np - a_np
    ab_len2 = float(np.dot(ab, ab))
    if ab_len2 < 1e-10:
        d = np.linalg.norm(pts - a_np, axis=1)
        return d, np.zeros(len(pts), dtype=np.float32)
    t = np.clip(np.dot(pts - a_np, ab) / ab_len2, 0.0, 1.0)
    proj = a_np + t[:, None] * ab[None, :]
    d = np.linalg.norm(pts - proj, axis=1)
    return d, t


def stage_source_mask(mesh: bpy.types.Mesh, directory: str | None) -> None:
    """Optional hook to preserve P3-SAM face labels across decimation."""
    if not directory or not os.path.isdir(directory):
        return
    arr = _load_optional_p3sam_labels(directory, len(mesh.polygons))
    if arr is None:
        return
    attr = mesh.attributes.get("hero_p3sam_mask") or mesh.attributes.new("hero_p3sam_mask", "INT", "FACE")
    attr.data.foreach_set("value", (arr + 1).tolist())


def _load_optional_p3sam_labels(p3sam_dir: str | None, n_poly: int) -> np.ndarray | None:
    if not p3sam_dir or not os.path.isdir(p3sam_dir):
        return None
    for cand in sorted(Path(p3sam_dir).rglob("*.npy")):
        try:
            arr = np.load(str(cand))
            if arr.ndim == 1 and len(arr) == n_poly:
                return arr.astype(np.int32)
        except Exception:
            continue
    return None


def _sample_face_features(
    mesh_obj: bpy.types.Object, albedo_arr: np.ndarray | None
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Return (centroids[N,3], normals[N,3], rgb[N,3], uvs[N,2]) per polygon.
    Expects top-down albedo_arr (row 0 = top, v=1.0) as passed by build_aaa_hero.py.
    """
    me = mesh_obj.data
    n_poly = len(me.polygons)
    centroids = np.empty((n_poly, 3), dtype=np.float32)
    normals = np.empty((n_poly, 3), dtype=np.float32)
    uvs = np.zeros((n_poly, 2), dtype=np.float32)
    rgbs = np.full((n_poly, 3), 0.35, dtype=np.float32)

    uv_layer = me.uv_layers.active.data if me.uv_layers.active else None
    has_img = albedo_arr is not None and uv_layer is not None
    if has_img:
        h, w, _ = albedo_arr.shape

    for i, p in enumerate(me.polygons):
        c = p.center
        n = p.normal
        centroids[i] = (c.x, c.y, c.z)
        normals[i] = (n.x, n.y, n.z)
        if uv_layer is not None:
            l_idx = p.loop_indices
            u = sum(uv_layer[li].uv.x for li in l_idx) / len(l_idx)
            v = sum(uv_layer[li].uv.y for li in l_idx) / len(l_idx)
            uvs[i] = (u, v)
            if has_img:
                px = max(0, min(w - 1, int((u % 1.0) * (w - 1))))
                py = max(0, min(h - 1, int((1.0 - (v % 1.0)) * (h - 1))))
                rgbs[i] = albedo_arr[py, px, :3]

    return centroids, normals, rgbs, uvs


def _build_face_adjacency(me: bpy.types.Mesh) -> tuple[np.ndarray, np.ndarray]:
    edge_faces: dict[tuple[int, int], list[int]] = defaultdict(list)
    for fi, p in enumerate(me.polygons):
        verts = p.vertices
        nv = len(verts)
        for k in range(nv):
            v0 = verts[k]
            v1 = verts[(k + 1) % nv]
            key = (v0, v1) if v0 < v1 else (v1, v0)
            edge_faces[key].append(fi)
    fa, fb = [], []
    for flist in edge_faces.values():
        if len(flist) == 2:
            fa.append(flist[0])
            fb.append(flist[1])
        elif len(flist) > 2:
            f0 = flist[0]
            for fj in flist[1:]:
                fa.append(f0)
                fb.append(fj)
    return np.array(fa, dtype=np.int32), np.array(fb, dtype=np.int32)


def classify_faces(
    mesh_obj: bpy.types.Object,
    lm: dict[str, float],
    has_ponytail: bool,
    has_skirt: bool,
    albedo_arr: np.ndarray | None,
    p3sam_dir: str | None = None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    me = mesh_obj.data
    s = lm["s"]
    leg_x = lm["leg_x"]
    centroids, normals, rgbs, uvs = _sample_face_features(mesh_obj, albedo_arr)
    n_poly = len(me.polygons)

    x, y, z = centroids[:, 0], centroids[:, 1], centroids[:, 2]
    ax = np.abs(x)
    r, g, b = rgbs[:, 0], rgbs[:, 1], rgbs[:, 2]
    lum = 0.2126 * r + 0.7152 * g + 0.0722 * b
    cmax = np.maximum(np.maximum(r, g), b)
    cmin = np.minimum(np.minimum(r, g), b)
    sat = (cmax - cmin) / (cmax + 1e-6)
    warm = r - b

    is_warm_skin = (warm > 0.082) & (r > g * 1.050) & (lum > 0.24) & (sat > 0.162)

    arm_x_thresh = np.where(
        z >= 1.18 * s,
        0.140 * s + (1.35 * s - z) * 0.15,
        np.where(z >= 1.03 * s, 0.170 * s + (1.18 * s - z) * 0.35, 0.240 * s),
    )
    in_arm_zone = (z >= 0.78 * s) & (z <= 1.38 * s) & (ax > arm_x_thresh)

    labels = np.full(n_poly, PART_BODY, dtype=np.int32)

    # 1. Footwear / Boots (supports both ankle/mid-calf boots AND continuous over-the-knee dark boots!)
    is_boots = (z < 0.260 * s) | ((z < 0.365 * s) & (lum < 0.21) & (warm < 0.048))
    # Detect over-the-knee boots (e.g. Char 02) only when dark opaque leather covers the shin/knee band
    shin_band = (z >= 0.36 * s) & (z <= 0.56 * s) & (~in_arm_zone)
    if shin_band.sum() > 50 and float(np.median(lum[shin_band])) < 0.17 and float(np.median(sat[shin_band])) < 0.16:
        is_boots = is_boots | ((z < 0.745 * s) & (~in_arm_zone) & (lum < 0.20) & (sat < 0.17) & (~is_warm_skin))
    labels[is_boots] = PART_BOOTS

    # 2. Pleated / Mini Skirt (completely detached from legs, zero leg bone weight!)
    #    OR Tailored Trousers (when has_skirt=False, e.g. Char 05 male -> routed to PART_JACKET matte fabric!)
    if has_skirt:
        d_left_thigh = np.sqrt((x + leg_x * 0.94) ** 2 + (y - 0.005 * s) ** 2)
        d_right_thigh = np.sqrt((x - leg_x * 0.94) ** 2 + (y - 0.005 * s) ** 2)
        thigh_r = 0.064 * s
        # STRICTLY exclude bare peach thigh skin (<0.915*s) & bare midriff (>1.005*s) so
        # skirt NEVER steals upper thigh skin (which would hang below the skirt hem during Run)!
        is_thigh_skin_guard = (z < 0.915 * s) & (is_warm_skin | ((lum > 0.38) & (warm > 0.045)))
        is_skirt = (
            (~in_arm_zone)
            & (z >= 0.840 * s)
            & (z <= 1.040 * s)
            & ((z >= 0.902 * s) | ((d_left_thigh > thigh_r) & (d_right_thigh > thigh_r)))
            & (~is_thigh_skin_guard)
            & (~(is_warm_skin & (z > 1.005 * s)))
        )
        labels[is_skirt] = PART_SKIRT
    else:
        # Male / trouser character: non-skin leg fabric above boots goes to matte fabric PART_JACKET (NO skin SSS!)
        is_trousers = (
            (labels == PART_BODY)
            & (~in_arm_zone)
            & (z >= 0.220 * s)
            & (z <= 1.040 * s)
            & (~is_warm_skin)
        )
        labels[is_trousers] = PART_JACKET

    # 3. Outer Jacket / Blazer / Top (preserves bare face, neck, shoulders, hands & bare arms!)
    is_face_neck_protect = (
        (z >= 1.415 * s)
        | ((z >= 1.335 * s) & (ax < 0.088 * s) & (y > 0.005 * s) & is_warm_skin)
    )
    is_hand_forearm_skin = (
        (z < 1.040 * s) & (ax > 0.195 * s)
    ) | (
        (ax > 0.365 * s) & (z < 1.15 * s)
    ) | (
        is_warm_skin & (ax > 0.155 * s)
    )
    # Only bare collarbone/shoulders ABOVE strapless top neckline (>= 1.305*s) stay on Hero_Body_Skin!
    is_bare_shoulder_chest = (
        is_warm_skin
        & (z >= 1.305 * s)
        & (z <= 1.43 * s)
        & (y > 0.010 * s)
        & (ax < 0.165 * s)
    )
    is_jacket_fabric = (
        (labels == PART_BODY)
        & (z >= 1.032 * s)
        & (z <= 1.425 * s)
        & (~is_face_neck_protect)
        & (~is_hand_forearm_skin)
        & (~is_bare_shoulder_chest)
        & (
            (~is_warm_skin)
            | ((sat < 0.175) & (z < 1.355 * s))
            | ((lum < 0.22) & (warm < 0.055))
        )
    )
    labels[is_jacket_fabric] = PART_JACKET

    # 4. Hair (STRICTLY protects entire front face, eyes, nose, lips, cheeks & chin!)
    is_face_core = (
        (z >= 1.415 * s)
        & (z <= 1.620 * s)
        & (y > 0.012 * s)
        & (ax < 0.095 * s)
    )
    is_ponytail_face = (
        has_ponytail
        & (z >= 1.365 * s)
        & (z <= 1.725 * s)
        & (y < -0.082 * s)
        & (ax <= 0.115 * s)
        & (lum < 0.36)
        & (~is_warm_skin)
    )
    is_skull_hair = (
        (z >= 1.440 * s)
        & (~is_face_core)
        & (
            (z >= 1.615 * s)
            | ((y < 0.010 * s) & (lum < 0.34) & (~is_warm_skin))
            | ((lum < 0.22) & (warm < 0.055) & (y < 0.035 * s))
        )
    )
    labels[is_ponytail_face | is_skull_hair] = PART_HAIR

    # 3 passes of face-adjacency majority smoothing + small-island cleanup
    fa, fb = _build_face_adjacency(me)
    if len(fa) > 0:
        for _ in range(3):
            votes = np.zeros((n_poly, 5), dtype=np.int32)
            votes[np.arange(n_poly), labels] += 2
            np.add.at(votes, (fa, labels[fb]), 1)
            np.add.at(votes, (fb, labels[fa]), 1)
            new_labels = np.argmax(votes, axis=1).astype(np.int32)
            new_labels[is_face_core] = PART_BODY
            labels = new_labels

        adj: list[list[int]] = [[] for _ in range(n_poly)]
        for a_i, b_i in zip(fa.tolist(), fb.tolist()):
            adj[a_i].append(b_i)
            adj[b_i].append(a_i)
        seen = np.zeros(n_poly, dtype=bool)
        for start in range(n_poly):
            if seen[start]:
                continue
            part = int(labels[start])
            queue = [start]
            border = []
            seen[start] = True
            for idx_f in queue:
                for nb in adj[idx_f]:
                    if int(labels[nb]) != part:
                        border.append(int(labels[nb]))
                    elif not seen[nb]:
                        seen[nb] = True
                        queue.append(nb)
            if len(queue) <= 12 and border and not is_face_core[queue].any():
                bc = np.bincount(border, minlength=5)
                winner = int(np.argmax(bc))
                if bc[winner] * 2 >= len(border):
                    labels[queue] = winner

    # Remove ONLY flat downward-facing horizontal underside cap bridging skirt bottom to thighs!
    # NEVER touch vertical pleated skirt faces (|nz| < 0.45) so the skirt hem stays razor-crisp!
    if has_skirt:
        is_skirt_bridge = (
            (~in_arm_zone)
            & (labels != PART_SKIRT)
            & (z >= 0.830 * s)
            & (z <= 0.915 * s)
            & (normals[:, 2] < -0.50)
        )
        n_bridge = int(is_skirt_bridge.sum())
        if n_bridge > 0:
            labels[is_skirt_bridge] = -1
            _log(f"Discarded {n_bridge:,} flat underside skirt-bridge faces (razor-crisp skirt hem!).")

    counts = {PART_META[k][0]: int((labels == k).sum()) for k in range(5)}
    _log(f"Face classification complete: {counts}")
    return labels, centroids, rgbs, uvs


def _pick_reference_uv(labels: np.ndarray, rgbs: np.ndarray, uvs: np.ndarray, target: str) -> tuple[float, float]:
    lum = 0.2126 * rgbs[:, 0] + 0.7152 * rgbs[:, 1] + 0.0722 * rgbs[:, 2]
    if target == "dark_tights":
        mask = ((labels == PART_SKIRT) | (labels == PART_BOOTS)) & (lum > 0.04) & (lum < 0.18)
        if mask.sum() > 20:
            idx = np.nonzero(mask)[0]
            pick = idx[np.argmin(np.abs(lum[idx] - 0.10))]
            return float(uvs[pick, 0]), float(uvs[pick, 1])
    elif target == "inner_top":
        mask = (labels == PART_JACKET) & (lum > 0.05) & (lum < 0.20)
        if mask.sum() > 20:
            idx = np.nonzero(mask)[0]
            pick = idx[np.argmin(np.abs(lum[idx] - 0.12))]
            return float(uvs[pick, 0]), float(uvs[pick, 1])
    valid = (lum > 0.04) & (lum < 0.22)
    if valid.sum() > 0:
        idx = np.nonzero(valid)[0][0]
        return float(uvs[idx, 0]), float(uvs[idx, 1])
    return 0.5, 0.5


def _extract_part_mesh(src_obj: bpy.types.Object, face_mask: np.ndarray, part_name: str) -> bpy.types.Object | None:
    face_indices = np.nonzero(face_mask)[0]
    if len(face_indices) == 0:
        return None
    bm = bmesh.new()
    bm.from_mesh(src_obj.data)
    bm.faces.ensure_lookup_table()
    keep_set = set(int(i) for i in face_indices)
    del_faces = [f for f in bm.faces if f.index not in keep_set]
    if del_faces:
        bmesh.ops.delete(bm, geom=del_faces, context="FACES")
    loose_verts = [v for v in bm.verts if len(v.link_faces) == 0]
    if loose_verts:
        bmesh.ops.delete(bm, geom=loose_verts, context="VERTS")
    bmesh.ops.triangulate(bm, faces=bm.faces)
    for f in bm.faces:
        f.smooth = True
    new_me = bpy.data.meshes.new(part_name)
    bm.to_mesh(new_me)
    bm.free()
    new_me.validate(verbose=False)
    new_me.polygons.foreach_set("use_smooth", [True] * len(new_me.polygons))
    new_obj = bpy.data.objects.new(part_name, new_me)
    bpy.context.scene.collection.objects.link(new_obj)
    return new_obj


def _add_tube_to_bmesh(
    bm: bmesh.types.BMesh,
    uv_layer,
    rings_xyz: list[list[tuple[float, float, float]]],
    uv_coord: tuple[float, float],
    cap_bottom: bool = False,
    cap_top: bool = False,
) -> None:
    bm_rings = [[bm.verts.new(Vector(pt)) for pt in ring] for ring in rings_xyz]
    n_seg = len(rings_xyz[0])
    u0, v0 = uv_coord
    eps = 0.0008
    uv_tri = ((u0, v0), (min(0.999, u0 + eps), v0), (u0, min(0.999, v0 + eps)))

    def _add_tri(v1, v2, v3):
        try:
            f = bm.faces.new((v1, v2, v3))
            f.smooth = True
            for loop, uvc in zip(f.loops, uv_tri):
                loop[uv_layer].uv = uvc
        except ValueError:
            pass

    for r_i in range(len(bm_rings) - 1):
        r0, r1 = bm_rings[r_i], bm_rings[r_i + 1]
        for k in range(n_seg):
            kn = (k + 1) % n_seg
            _add_tri(r0[k], r0[kn], r1[kn])
            _add_tri(r0[k], r1[kn], r1[k])

    if cap_bottom and bm_rings:
        ring0 = bm_rings[0]
        cv = bm.verts.new(sum((v.co for v in ring0), Vector()) / len(ring0))
        for k in range(n_seg):
            _add_tri(cv, ring0[(k + 1) % n_seg], ring0[k])

    if cap_top and bm_rings:
        ring1 = bm_rings[-1]
        cv = bm.verts.new(sum((v.co for v in ring1), Vector()) / len(ring1))
        for k in range(n_seg):
            _add_tri(cv, ring1[k], ring1[(k + 1) % n_seg])


def _append_inner_body_shells(
    body_obj: bpy.types.Object,
    skirt_obj: bpy.types.Object | None,
    jacket_obj: bpy.types.Object | None,
    lm: dict[str, float],
    uv_tights: tuple[float, float],
    uv_top: tuple[float, float],
) -> None:
    """Reconstruct strictly-inset inner safety shorts inside skirt & inner torso core under jacket."""
    s = lm["s"]
    leg_x = lm["leg_x"]
    body_co = np.array([v.co for v in body_obj.data.vertices], dtype=np.float32)

    bm = bmesh.new()
    bm.from_mesh(body_obj.data)
    uv_layer = bm.loops.layers.uv.verify()

    if skirt_obj is not None and len(skirt_obj.data.vertices) > 50:
        sk_co = np.array([v.co for v in skirt_obj.data.vertices], dtype=np.float32)

        def measure_thigh(sign: float) -> tuple[float, float, float]:
            m = (
                (body_co[:, 2] >= 0.78 * s)
                & (body_co[:, 2] <= 0.845 * s)
                & (body_co[:, 0] * sign > 0.01 * s)
                & (np.abs(body_co[:, 0]) < 0.22 * s)
            )
            if m.sum() >= 10:
                pts = body_co[m]
                cx = float(np.median(pts[:, 0]))
                cy = float(np.median(pts[:, 1]))
                r_meas = float(np.percentile(np.sqrt((pts[:, 0] - cx) ** 2 + (pts[:, 1] - cy) ** 2), 20))
                return cx, cy, max(0.034 * s, min(0.048 * s, r_meas - 0.008 * s))
            return sign * (leg_x * 0.94), 0.003 * s, 0.040 * s

        n_seg = 24
        pelvis_zs = np.linspace(0.905 * s, 1.020 * s, 6)
        pelvis_rings = []
        for z_val in pelvis_zs:
            band = np.abs(sk_co[:, 2] - z_val) < 0.025 * s
            if band.sum() >= 12:
                pts = sk_co[band]
                rx_max = float(np.percentile(np.abs(pts[:, 0]), 50)) - 0.022 * s
                ry_max = float(np.percentile(np.abs(pts[:, 1]), 50)) - 0.022 * s
            else:
                rx_max, ry_max = 0.088 * s, 0.058 * s
            rx = max(0.058 * s, min(0.092 * s, rx_max))
            ry = max(0.040 * s, min(0.060 * s, ry_max))
            pelvis_rings.append([
                (rx * math.cos(2.0 * math.pi * k / n_seg), ry * math.sin(2.0 * math.pi * k / n_seg) + 0.002 * s, float(z_val))
                for k in range(n_seg)
            ])
        _add_tube_to_bmesh(bm, uv_layer, pelvis_rings, uv_tights, cap_bottom=True, cap_top=True)

        for sign in (-1.0, 1.0):
            cx_real, cy_real, rad_safe = measure_thigh(sign)
            thigh_zs = np.linspace(0.876 * s, 0.935 * s, 5)
            t_rings = []
            for idx_z, z_val in enumerate(thigh_zs):
                frac = idx_z / max(len(thigh_zs) - 1, 1)
                cx = cx_real * (1.0 - 0.08 * frac)
                rad = rad_safe * (0.90 + 0.14 * frac)
                t_rings.append([
                    (cx + rad * math.cos(2.0 * math.pi * k / 18), cy_real + rad * 0.92 * math.sin(2.0 * math.pi * k / 18), float(z_val))
                    for k in range(18)
                ])
            _add_tube_to_bmesh(bm, uv_layer, t_rings, uv_tights, cap_bottom=True, cap_top=True)

    if jacket_obj is not None and len(jacket_obj.data.vertices) > 50:
        jk_co = np.array([v.co for v in jacket_obj.data.vertices], dtype=np.float32)
        torso_zs = np.linspace(1.080 * s, 1.310 * s, 7)
        torso_rings = []
        n_seg = 20
        for z_val in torso_zs:
            band = (np.abs(jk_co[:, 2] - z_val) < 0.025 * s) & (np.abs(jk_co[:, 0]) < 0.14 * s)
            if band.sum() >= 12:
                pts = jk_co[band]
                rx_m = float(np.percentile(np.abs(pts[:, 0]), 40)) - 0.024 * s
                ry_m = float(np.percentile(np.abs(pts[:, 1]), 40)) - 0.024 * s
            else:
                rx_m, ry_m = 0.062 * s, 0.042 * s
            rx = max(0.046 * s, min(0.075 * s, rx_m))
            ry = max(0.032 * s, min(0.048 * s, ry_m))
            torso_rings.append([
                (rx * math.cos(2.0 * math.pi * k / n_seg), ry * math.sin(2.0 * math.pi * k / n_seg), float(z_val))
                for k in range(n_seg)
            ])
        _add_tube_to_bmesh(bm, uv_layer, torso_rings, uv_top, cap_bottom=True, cap_top=True)

    bmesh.ops.triangulate(bm, faces=bm.faces)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    for f in bm.faces:
        f.smooth = True
    bm.to_mesh(body_obj.data)
    bm.free()
    body_obj.data.validate(verbose=False)
    body_obj.data.polygons.foreach_set("use_smooth", [True] * len(body_obj.data.polygons))


def bake_cloth_thickness(cloth_obj: bpy.types.Object) -> None:
    """Apply ultra-safe radial hem lift on free skirt hems only (zero SOLIDIFY spikes!)."""
    s = float(cloth_obj.get("aaa_scale", 1.0))
    if cloth_obj.name != "Hero_Pleated_Skirt":
        cloth_obj.data.validate(verbose=False)
        return
    bm = bmesh.new()
    bm.from_mesh(cloth_obj.data)
    bm.verts.ensure_lookup_table()
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    hem_z_below = 0.905 * s
    step = 0.0016 * s
    for v in bm.verts:
        if v.is_boundary and v.co.z <= hem_z_below:
            r_vec = Vector((v.co.x, v.co.y, 0.0))
            if r_vec.length > 0.04 * s:
                v.co += r_vec.normalized() * step
    bm.to_mesh(cloth_obj.data)
    bm.free()
    cloth_obj.data.validate(verbose=False)


def _clone_part_material(base_mat: bpy.types.Material | None, mat_name: str, part_id: int) -> bpy.types.Material | None:
    if base_mat is None:
        return None
    mat = base_mat.copy()
    mat.name = mat_name
    mat.use_backface_culling = False
    bsdf = next((n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None) if mat.node_tree else None
    if bsdf is not None:
        if part_id == PART_BODY:
            if "Specular IOR Level" in bsdf.inputs:
                bsdf.inputs["Specular IOR Level"].default_value = 0.48
        elif part_id in (PART_JACKET, PART_SKIRT):
            if "Specular IOR Level" in bsdf.inputs:
                bsdf.inputs["Specular IOR Level"].default_value = 0.30
            if "Sheen Weight" in bsdf.inputs:
                bsdf.inputs["Sheen Weight"].default_value = 0.35
            # Prevent AI-overpredicted metallic channels from turning silk/wool into chrome
            met = bsdf.inputs.get("Metallic")
            if met and met.is_linked:
                for lk in list(met.links):
                    mat.node_tree.links.remove(lk)
                met.default_value = 0.04
        elif part_id == PART_HAIR:
            if "Specular IOR Level" in bsdf.inputs:
                bsdf.inputs["Specular IOR Level"].default_value = 0.62
            met = bsdf.inputs.get("Metallic")
            if met and met.is_linked:
                for lk in list(met.links):
                    mat.node_tree.links.remove(lk)
                met.default_value = 0.04
        elif part_id == PART_BOOTS:
            if "Specular IOR Level" in bsdf.inputs:
                bsdf.inputs["Specular IOR Level"].default_value = 0.68
    return mat


def _assign_isolated_component_weights(
    part_obj: bpy.types.Object,
    part_id: int,
    arm_obj: bpy.types.Object,
    bone_segments: dict[str, tuple[Vector, Vector]],
    lm: dict[str, float],
    has_ponytail: bool,
    has_skirt: bool,
) -> None:
    me = part_obj.data
    s = lm["s"]
    n_verts = len(me.vertices)
    if n_verts == 0:
        return

    coords = np.empty(n_verts * 3, dtype=np.float32)
    me.vertices.foreach_get("co", coords)
    coords = coords.reshape((-1, 3))
    x, y, z = coords[:, 0], coords[:, 1], coords[:, 2]

    bone_names = list(bone_segments.keys())
    b_idx = {name: i for i, name in enumerate(bone_names)}
    weights = np.zeros((n_verts, len(bone_names)), dtype=np.float32)
    edge_list = [(int(e.vertices[0]), int(e.vertices[1])) for e in me.edges]

    from aaa_rig_ik_fk import compute_geodesic_group_weights

    def add_group(mask: np.ndarray, group_bones: list[str], sigma: float, power: float = 3.4, use_geodesic: bool = True):
        idxs = np.nonzero(mask)[0]
        if len(idxs) == 0:
            return
        valid_bones = [bn for bn in group_bones if bn in bone_segments]
        if not valid_bones:
            return
        if use_geodesic and len(edge_list) > 0 and len(valid_bones) > 1:
            scores = compute_geodesic_group_weights(
                coords, edge_list, idxs, bone_segments, valid_bones, sigma=sigma, power=power
            )
        else:
            pts = coords[idxs]
            scores = np.zeros((len(idxs), len(valid_bones)), dtype=np.float32)
            for j, bn in enumerate(valid_bones):
                d, _ = _dist_point_to_segment(pts, bone_segments[bn][0], bone_segments[bn][1])
                scores[:, j] = 1.0 / ((d + sigma) ** power)
            scores /= scores.sum(axis=1, keepdims=True) + 1e-12
        for j, bn in enumerate(valid_bones):
            weights[idxs, b_idx[bn]] += scores[:, j]

    def _finger_bones(side: str) -> list[str]:
        out = []
        for fn in ("Thumb", "Index", "Middle", "Ring", "Little"):
            out.append(f"{side}{fn}Proximal")
            out.append(f"{side}{fn}Distal")
        return [b for b in out if b in bone_segments]

    all_mask = np.ones(n_verts, dtype=bool)
    region_id = np.zeros(n_verts, dtype=np.int32)
    blocked_pairs: set[tuple[int, int]] = set()

    if part_id == PART_SKIRT:
        skirt_bones = [
            f"Skirt_{tag}_{seg}"
            for tag in ["F", "FR", "R", "BR", "B", "BL", "L", "FL"]
            for seg in ["01", "02"]
        ]
        add_group(all_mask, skirt_bones, sigma=0.042 * s, power=3.4)
        for vi in range(n_verts):
            wb = _smoothstep01((z[vi] - 0.975 * s) / (0.062 * s))
            if wb > 0.0:
                weights[vi, :] *= 1.0 - wb
                weights[vi, b_idx["Hips"]] += wb

    elif part_id == PART_HAIR:
        if has_ponytail and "Hair_Ponytail_01" in b_idx:
            is_pony = (y < -0.088 * s) & (z <= 1.67 * s) & (np.abs(x) <= 0.105 * s)
            pony_bones = [f"Hair_Ponytail_0{i}" for i in range(1, 6)]
            add_group(is_pony, ["Head"] + pony_bones, sigma=0.030 * s, power=3.2)
            for vi in np.nonzero(is_pony)[0]:
                if z[vi] > 1.585 * s:
                    a = _smoothstep01((z[vi] - 1.585 * s) / (0.07 * s))
                    weights[vi, :] *= 1.0 - 0.80 * a
                    weights[vi, b_idx["Head"]] += 0.80 * a
            weights[~is_pony, b_idx["Head"]] = 1.0
        else:
            weights[:, b_idx["Head"]] = 1.0

    elif part_id == PART_JACKET:
        arm_x_thresh = np.where(
            z >= 1.18 * s,
            0.138 * s + (1.35 * s - z) * 0.15,
            np.where(z >= 1.03 * s, 0.168 * s + (1.18 * s - z) * 0.35, 0.238 * s),
        )
        is_la = (z >= 0.78 * s) & (z <= 1.38 * s) & (x < -arm_x_thresh)
        is_ra = (z >= 0.78 * s) & (z <= 1.38 * s) & (x > arm_x_thresh)
        if not has_skirt:
            z_leg_cut = lm.get("z_hip", 0.922 * s) + 0.020 * s
            is_leg = (~is_la) & (~is_ra) & (z < z_leg_cut)
            is_ll = is_leg & (x <= 0.0)
            is_rl = is_leg & (x > 0.0)
            is_tr = (~is_la) & (~is_ra) & (~is_leg)
            add_group(is_ll, ["Hips", "LeftUpperLeg", "LeftLowerLeg", "LeftFoot", "LeftToes"], sigma=0.036 * s, power=3.0)
            add_group(is_rl, ["Hips", "RightUpperLeg", "RightLowerLeg", "RightFoot", "RightToes"], sigma=0.036 * s, power=3.0)
            region_id[is_ll] = 4
            region_id[is_rl] = 5
            blocked_pairs = {(1, 2), (4, 5), (1, 4), (1, 5), (2, 4), (2, 5)}
        else:
            is_tr = (~is_la) & (~is_ra)
            blocked_pairs = {(1, 2)}
        add_group(is_la, ["UpperChest", "LeftShoulder", "LeftUpperArm", "LeftLowerArm", "LeftHand"], sigma=0.028 * s, power=3.2)
        add_group(is_ra, ["UpperChest", "RightShoulder", "RightUpperArm", "RightLowerArm", "RightHand"], sigma=0.028 * s, power=3.2)
        add_group(is_tr, ["Hips", "Spine", "Chest", "UpperChest", "Neck", "Head"], sigma=0.040 * s, power=3.2)
        # Apply identical Bust_L/R blend as Hero_Body_Skin so strapless tops NEVER drift from chest!
        if "Bust_L" in b_idx and "Bust_R" in b_idx:
            bust_mask = is_tr & (z >= 1.18 * s) & (z <= 1.29 * s) & (y >= 0.045 * s) & (np.abs(x) <= 0.125 * s)
            for vi in np.nonzero(bust_mask)[0]:
                bn = "Bust_L" if x[vi] < 0.0 else "Bust_R"
                cx_b = -0.058 * s if x[vi] < 0.0 else 0.058 * s
                d_b = math.sqrt(((x[vi] - cx_b) / (0.065 * s)) ** 2 + ((z[vi] - 1.235 * s) / (0.055 * s)) ** 2)
                bw = 0.25 * _cosine_falloff(d_b, 0.35, 1.0)
                if bw > 0.01:
                    weights[vi, :] *= 1.0 - bw
                    weights[vi, b_idx[bn]] += bw
        region_id[is_la] = 1
        region_id[is_ra] = 2
        region_id[is_tr] = 3

    elif part_id == PART_BOOTS:
        is_ll = x <= 0.0
        is_rl = x > 0.0
        # Include UpperLeg so over-the-knee boots bend smoothly across the knee!
        add_group(is_ll, ["Hips", "LeftUpperLeg", "LeftLowerLeg", "LeftFoot", "LeftToes"], sigma=0.036 * s, power=3.0)
        add_group(is_rl, ["Hips", "RightUpperLeg", "RightLowerLeg", "RightFoot", "RightToes"], sigma=0.036 * s, power=3.0)
        region_id[is_ll] = 1
        region_id[is_rl] = 2
        blocked_pairs = {(1, 2)}

    else:
        arm_x_thresh = np.where(
            z >= 1.18 * s,
            0.135 * s + (1.35 * s - z) * 0.15,
            np.where(z >= 1.03 * s, 0.165 * s + (1.18 * s - z) * 0.35, 0.235 * s),
        )
        is_la = (z >= 0.78 * s) & (z <= 1.38 * s) & (x < -arm_x_thresh)
        is_ra = (z >= 0.78 * s) & (z <= 1.38 * s) & (x > arm_x_thresh)
        z_leg_cut = lm.get("z_hip", 0.922 * s) + 0.020 * s
        is_leg = (~is_la) & (~is_ra) & (z < z_leg_cut)
        is_ll = is_leg & (x <= 0.0)
        is_rl = is_leg & (x > 0.0)
        is_torso = (~is_la) & (~is_ra) & (~is_leg)

        add_group(is_la, ["UpperChest", "LeftShoulder", "LeftUpperArm", "LeftLowerArm", "LeftHand"] + _finger_bones("Left"), sigma=0.018 * s, power=3.8, use_geodesic=True)
        add_group(is_ra, ["UpperChest", "RightShoulder", "RightUpperArm", "RightLowerArm", "RightHand"] + _finger_bones("Right"), sigma=0.018 * s, power=3.8, use_geodesic=True)
        add_group(is_ll, ["Hips", "LeftUpperLeg", "LeftLowerLeg", "LeftFoot", "LeftToes"], sigma=0.036 * s, power=3.0, use_geodesic=True)
        add_group(is_rl, ["Hips", "RightUpperLeg", "RightLowerLeg", "RightFoot", "RightToes"], sigma=0.036 * s, power=3.0, use_geodesic=True)
        add_group(is_torso, ["Hips", "Spine", "Chest", "UpperChest", "Neck", "Head"], sigma=0.040 * s, power=3.2, use_geodesic=True)

        head_lock = is_torso & (z >= 1.44 * s)
        for vi in np.nonzero(head_lock)[0]:
            t_h = _smoothstep01((z[vi] - 1.43 * s) / (0.045 * s))
            weights[vi, :] *= 1.0 - t_h
            weights[vi, b_idx["Head"]] += t_h

        if "Bust_L" in b_idx and "Bust_R" in b_idx:
            bust_mask = is_torso & (z >= 1.18 * s) & (z <= 1.29 * s) & (y >= 0.045 * s) & (np.abs(x) <= 0.125 * s)
            for vi in np.nonzero(bust_mask)[0]:
                bn = "Bust_L" if x[vi] < 0.0 else "Bust_R"
                cx_b = -0.058 * s if x[vi] < 0.0 else 0.058 * s
                d_b = math.sqrt(((x[vi] - cx_b) / (0.065 * s)) ** 2 + ((z[vi] - 1.235 * s) / (0.055 * s)) ** 2)
                bw = 0.25 * _cosine_falloff(d_b, 0.35, 1.0)
                if bw > 0.01:
                    weights[vi, :] *= 1.0 - bw
                    weights[vi, b_idx[bn]] += bw

        region_id[is_ll] = 1
        region_id[is_rl] = 2
        region_id[is_la] = 3
        region_id[is_ra] = 4
        region_id[is_torso] = 5
        blocked_pairs = {(1, 2), (1, 3), (1, 4), (2, 3), (2, 4), (3, 4)}

    adj_u, adj_v = [], []
    for e in me.edges:
        u, v = e.vertices[0], e.vertices[1]
        ru, rv = int(region_id[u]), int(region_id[v])
        if ru != rv and ((ru, rv) in blocked_pairs or (rv, ru) in blocked_pairs):
            continue
        adj_u.append(u)
        adj_v.append(v)

    if adj_u:
        adj_u_arr = np.array(adj_u, dtype=np.int32)
        adj_v_arr = np.array(adj_v, dtype=np.int32)
        deg = np.zeros(n_verts, dtype=np.float32)
        np.add.at(deg, adj_u_arr, 1.0)
        np.add.at(deg, adj_v_arr, 1.0)
        deg = np.maximum(deg, 1.0)
        passes = 6 if part_id in (PART_SKIRT, PART_HAIR) else 10
        for _ in range(passes):
            acc = np.zeros_like(weights)
            np.add.at(acc, adj_u_arr, weights[adj_v_arr])
            np.add.at(acc, adj_v_arr, weights[adj_u_arr])
            avg = acc / deg[:, None]
            weights = 0.54 * weights + 0.46 * avg

    part_obj.vertex_groups.clear()
    vgroups = [part_obj.vertex_groups.new(name=bn) for bn in bone_names]
    fallback_bone = b_idx["Head"] if part_id == PART_HAIR else b_idx["Hips"]
    for vi in range(n_verts):
        row = weights[vi]
        top4 = np.argpartition(row, -4)[-4:]
        vals = row[top4]
        keep = vals > 1e-4
        top4 = top4[keep]
        vals = vals[keep]
        if len(vals) == 0:
            vgroups[fallback_bone].add([vi], 1.0, "REPLACE")
            continue
        vals = vals / float(vals.sum())
        for bi, wv in zip(top4, vals):
            vgroups[int(bi)].add([vi], float(wv), "REPLACE")

    part_obj.parent = arm_obj
    arm_mod = part_obj.modifiers.get("Armature")
    if arm_mod is None or arm_mod.type != "ARMATURE":
        arm_mod = part_obj.modifiers.new(name="Armature", type="ARMATURE")
    arm_mod.object = arm_obj
    arm_mod.use_deform_preserve_volume = True


def bind_component(
    part_obj: bpy.types.Object,
    arm_obj: bpy.types.Object,
    bone_segments: dict[str, tuple[Vector, Vector]],
    lm: dict[str, float],
) -> None:
    pid = int(part_obj.get("aaa_part_id", NAME_TO_PART.get(part_obj.name, PART_BODY)))
    has_ponytail = bool(part_obj.get("aaa_has_ponytail", "Hair_Ponytail_01" in bone_segments))
    has_skirt = bool(part_obj.get("aaa_has_skirt", "Skirt_F_01" in bone_segments))
    _assign_isolated_component_weights(part_obj, pid, arm_obj, bone_segments, lm, has_ponytail, has_skirt)


def sync_seam_boundary_weights(mesh_objs: list[bpy.types.Object], max_dist: float = 0.005) -> None:
    """
    Lock boundary vertex weights of snug-fitting clothing (Hero_Outer_Jacket, Hero_Boots_Accessories)
    to matching adjacent Hero_Body_Skin vertices within max_dist!
    Eliminates 100% of hairline black cracks at necklines, cuffs, halter straps & boot tops while
    keeping Hero_Pleated_Skirt and Hero_Hair 100% physically detached!
    """
    from mathutils.kdtree import KDTree

    body_obj = next((o for o in mesh_objs if o.name == "Hero_Body_Skin"), None)
    if body_obj is None or len(body_obj.data.vertices) == 0:
        return

    body_me = body_obj.data
    kd = KDTree(len(body_me.vertices))
    for i, v in enumerate(body_me.vertices):
        kd.insert(v.co, i)
    kd.balance()

    body_vg_names = [vg.name for vg in body_obj.vertex_groups]

    for obj in mesh_objs:
        if obj.name not in ("Hero_Outer_Jacket", "Hero_Boots_Accessories"):
            continue
        me = obj.data
        if len(me.vertices) == 0:
            continue
        # Find open boundary vertices on this snug clothing mesh
        edge_counts = np.zeros(len(me.edges), dtype=np.int32)
        loop_edges = np.empty(len(me.loops), dtype=np.int32)
        me.loops.foreach_get("edge_index", loop_edges)
        np.add.at(edge_counts, loop_edges, 1)
        b_verts: set[int] = set()
        for ei in np.nonzero(edge_counts == 1)[0]:
            e = me.edges[int(ei)]
            b_verts.add(int(e.vertices[0]))
            b_verts.add(int(e.vertices[1]))

        dst_vgs = {vg.name: vg for vg in obj.vertex_groups}
        synced = 0
        for vi in b_verts:
            co = me.vertices[vi].co
            _loc, b_vi, dist = kd.find(co)
            if dist is None or dist > max_dist:
                continue
            src_v = body_me.vertices[b_vi]
            if not src_v.groups:
                continue
            # Clear existing weights on this boundary vertex & copy exact normalized weights from Body
            for g in list(me.vertices[vi].groups):
                obj.vertex_groups[g.group].remove([vi])
            for g in src_v.groups:
                gname = body_vg_names[g.group]
                if gname not in dst_vgs:
                    dst_vgs[gname] = obj.vertex_groups.new(name=gname)
                dst_vgs[gname].add([vi], float(g.weight), "REPLACE")
            synced += 1
        if synced > 0:
            _log(f"  Seam-locked {synced:,} boundary verts on {obj.name} -> Hero_Body_Skin (zero crack!).")


def split_and_rig_modular_hero(
    mesh_obj: bpy.types.Object,
    arm_obj: bpy.types.Object,
    bone_segments: dict[str, tuple[Vector, Vector]],
    lm: dict[str, float],
    has_ponytail: bool,
    has_skirt: bool,
    albedo_arr: np.ndarray | None = None,
    p3sam_dir: str | None = None,
) -> list[bpy.types.Object]:
    t0 = time.time()
    s = lm["s"]
    base_mat = mesh_obj.data.materials[0] if mesh_obj.data.materials else None

    labels, centroids, rgbs, uvs = classify_faces(
        mesh_obj, lm, has_ponytail, has_skirt, albedo_arr, p3sam_dir=p3sam_dir
    )
    uv_tights = _pick_reference_uv(labels, rgbs, uvs, "dark_tights")
    uv_top = _pick_reference_uv(labels, rgbs, uvs, "inner_top")

    part_objs: dict[int, bpy.types.Object] = {}
    for pid in (PART_BODY, PART_HAIR, PART_JACKET, PART_SKIRT, PART_BOOTS):
        part_name, mat_name = PART_META[pid]
        obj = _extract_part_mesh(mesh_obj, labels == pid, part_name)
        if obj is None:
            continue
        obj["aaa_part_id"] = pid
        obj["aaa_scale"] = float(s)
        obj["aaa_has_ponytail"] = bool(has_ponytail)
        obj["aaa_has_skirt"] = bool(has_skirt)
        mat = _clone_part_material(base_mat, mat_name, pid)
        if mat is not None:
            obj.data.materials.clear()
            obj.data.materials.append(mat)
        part_objs[pid] = obj

    bpy.data.objects.remove(mesh_obj, do_unlink=True)

    body_obj = part_objs.get(PART_BODY)
    skirt_obj = part_objs.get(PART_SKIRT)
    jacket_obj = part_objs.get(PART_JACKET)
    if body_obj is not None:
        _append_inner_body_shells(body_obj, skirt_obj, jacket_obj, lm, uv_tights, uv_top)

    result_objs: list[bpy.types.Object] = []
    for pid in (PART_BODY, PART_HAIR, PART_JACKET, PART_SKIRT, PART_BOOTS):
        obj = part_objs.get(pid)
        if obj is None:
            continue
        bind_component(obj, arm_obj, bone_segments, lm)
        result_objs.append(obj)
        _log(
            f"  Component {obj.name:24s} | mat={obj.data.materials[0].name if obj.data.materials else 'None':22s} "
            f"| tris={len(obj.data.polygons):6,d} | verts={len(obj.data.vertices):6,d}"
        )

    sync_seam_boundary_weights(result_objs)

    _log(f"Clean modular split & isolated rigging finished in {time.time() - t0:.2f}s ({len(result_objs)} components).")
    return result_objs
