"""
AAA Character Production Pipeline for Blender 5.2.1 LTS -> Godot 4.7.1.

Takes a raw high-poly Hunyuan 3D V3.6 GLB (~2M polys, 8K PBR textures) and:
  1. Cleans stray floating islands, normalizes metric height & nose-bridge X centerline.
  2. Surgically fixes left/right eye asymmetry in BOTH 3D geometry AND 4K Albedo/ORM/Normal
     textures via BVH barycentric UV-to-UV projection with smooth cosine feathering,
     plus subtle glossy corneal roughness polish.
  3. Performs face/hand detail-protected UV-preserving collapse decimation (~52k desktop / ~18k web).
  4. Aligns character forward to +Y in Blender (= -Z forward in Godot 4.7).
  5. Auto-measures anatomy landmarks and rigs a Godot SkeletonProfileHumanoid-compatible
     Armature PLUS secondary physics chains (Hair_Ponytail_01..05, 8 radial Skirt chains,
     Bust_L/R) with region-partitioned smooth weights (max 4 influences/vertex).
  6. Bakes 5 fluid looping animations (Idle, Walk, Run, Jump, Fall) via world-axis-exact
     quaternion math and NLA tracks.
  7. Exports Desktop (4K PBR) & Web (2K PBR) GLBs and renders 4 verification shots.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from pathlib import Path

import bmesh
import bpy
import numpy as np
from mathutils import Euler, Matrix, Quaternion, Vector
from mathutils.bvhtree import BVHTree


def parse_args() -> argparse.Namespace:
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    p = argparse.ArgumentParser()
    p.add_argument("--input", required=True)
    p.add_argument("--out-desktop", required=True)
    p.add_argument("--out-web", required=True)
    p.add_argument("--out-renders", required=True)
    p.add_argument("--height", type=float, default=1.70)
    p.add_argument("--fix-eye-symmetry", action="store_true", default=True)
    p.add_argument("--no-fix-eye-symmetry", dest="fix_eye_symmetry", action="store_false")
    p.add_argument("--target-tris-desktop", type=int, default=68000)
    p.add_argument("--target-tris-web", type=int, default=18000)
    p.add_argument("--tex-desktop", type=int, default=4096)
    p.add_argument("--tex-web", type=int, default=2048)
    p.add_argument("--has-ponytail", action="store_true", default=True)
    p.add_argument("--has-skirt", action="store_true", default=True)
    p.add_argument("--no-ponytail", dest="has_ponytail", action="store_false")
    p.add_argument("--no-skirt", dest="has_skirt", action="store_false")
    p.add_argument("--has-bust", action="store_true", default=True)
    p.add_argument("--no-bust", dest="has_bust", action="store_false")
    p.add_argument("--split-components", action=argparse.BooleanOptionalAction, default=True)
    p.add_argument("--p3sam-dir", default=None)
    return p.parse_args(argv)


def log(msg: str) -> None:
    print(f"[AAA_HERO] {msg}", flush=True)


def smoothstep01(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return t * t * (3.0 - 2.0 * t)


def cosine_falloff(d: float, inner: float, outer: float) -> float:
    if d <= inner:
        return 1.0
    if d >= outer:
        return 0.0
    u = (d - inner) / max(outer - inner, 1e-6)
    return 0.5 * (1.0 + math.cos(math.pi * u))


# ---------------------------------------------------------------------------
# 1. Import, Clean Stray Islands, Normalize & Center on Nose Bridge
# ---------------------------------------------------------------------------
def import_and_normalize(glb_path: str, target_height: float) -> bpy.types.Object:
    bpy.ops.wm.read_factory_settings(use_empty=True)
    t0 = time.time()
    bpy.ops.import_scene.gltf(filepath=glb_path)
    meshes = [o for o in bpy.context.scene.objects if o.type == "MESH"]
    if not meshes:
        raise RuntimeError(f"No meshes imported from {glb_path}")

    bpy.ops.object.select_all(action="DESELECT")
    for m in meshes:
        m.select_set(True)
    bpy.context.view_layer.objects.active = meshes[0]
    if len(meshes) > 1:
        bpy.ops.object.join()
    obj = bpy.context.view_layer.objects.active
    obj.name = "HeroMesh"

    # Remove parent empties cleanly while baking world transform into mesh data
    mw = obj.matrix_world.copy()
    obj.parent = None
    obj.matrix_world = Matrix.Identity(4)
    obj.data.transform(mw)

    for o in list(bpy.context.scene.objects):
        if o != obj:
            bpy.data.objects.remove(o, do_unlink=True)

    # Weld unwelded UV-seam/chart duplicate vertices into a watertight manifold surface
    # (bmesh.ops.remove_doubles preserves per-loop UV coordinates across UV seams!)
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    v_before = len(bm.verts)
    bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=0.0004)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    bm.to_mesh(obj.data)
    v_after = len(bm.verts)
    bm.free()
    log(f"Welded unwelded glTF seam vertices: {v_before:,} -> {v_after:,} (merged {v_before - v_after:,}).")

    # Compute raw bounding box and normalize height to target_height with feet at Z = 0
    me = obj.data
    n_verts = len(me.vertices)
    coords = np.empty(n_verts * 3, dtype=np.float64)
    me.vertices.foreach_get("co", coords)
    coords = coords.reshape((-1, 3))

    min_z = float(coords[:, 2].min())
    max_z = float(coords[:, 2].max())
    raw_h = max(max_z - min_z, 1e-5)
    scale = target_height / raw_h

    coords[:, 2] = (coords[:, 2] - min_z) * scale
    coords[:, 0] *= scale
    coords[:, 1] *= scale

    # Center X: on high-poly eye-fix targets use exact nose tip; otherwise use exact midpoint of the two legs!
    s = target_height / 1.70
    nose_mask = (
        (coords[:, 2] >= 1.495 * s)
        & (coords[:, 2] <= 1.525 * s)
        & (np.abs(coords[:, 0] - np.median(coords[:, 0])) < 0.04 * s)
    )
    if len(coords) > 100000 and np.count_nonzero(nose_mask) > 30:
        nose_pts = coords[nose_mask]
        y_thresh = np.percentile(nose_pts[:, 1], 2)
        front_nose = nose_pts[nose_pts[:, 1] <= y_thresh]
        x_center = float(np.median(front_nose[:, 0]))
    else:
        # 2-means midpoint of left & right leg columns (guarantees x=0 sits strictly in the gap between legs!)
        leg_m = (coords[:, 2] >= 0.12 * s) & (coords[:, 2] <= 0.62 * s)
        if np.count_nonzero(leg_m) > 40:
            lx_vals = coords[leg_m, 0]
            c_l = float(np.percentile(lx_vals, 20))
            c_r = float(np.percentile(lx_vals, 80))
            for _ in range(6):
                mid = 0.5 * (c_l + c_r)
                left_v = lx_vals[lx_vals < mid]
                right_v = lx_vals[lx_vals >= mid]
                if len(left_v) > 5 and len(right_v) > 5:
                    c_l = float(np.median(left_v))
                    c_r = float(np.median(right_v))
            x_center = 0.5 * (c_l + c_r)
        else:
            x_center = float(np.median(coords[:, 0]))

    # Center Y on torso/ankle vertical column median
    ankle_mask = (coords[:, 2] >= 0.12 * s) & (coords[:, 2] <= 0.30 * s)
    y_center = float(np.median(coords[ankle_mask, 1])) if np.any(ankle_mask) else float(np.median(coords[:, 1]))

    coords[:, 0] -= x_center
    coords[:, 1] -= y_center
    me.vertices.foreach_set("co", coords.ravel())
    me.update()

    log(
        f"Imported & normalized in {time.time() - t0:.2f}s: "
        f"verts={n_verts:,}, polys={len(me.polygons):,}, "
        f"height={target_height:.3f}m, x_shift={-x_center:.4f}, y_shift={-y_center:.4f}"
    )
    return obj


# ---------------------------------------------------------------------------
# 2. Extract PBR Images & Fast Downsample (NumPy)
# ---------------------------------------------------------------------------
def find_pbr_images(mat: bpy.types.Material) -> dict[str, bpy.types.Image]:
    imgs: dict[str, bpy.types.Image] = {}
    if not mat or not mat.node_tree:
        return imgs
    nt = mat.node_tree
    bsdf = next((n for n in nt.nodes if n.type == "BSDF_PRINCIPLED"), None)
    if not bsdf:
        return imgs

    def trace_image(sock) -> bpy.types.Image | None:
        if not sock or not sock.is_linked:
            return None
        visited = set()
        stack = [sock.links[0].from_node]
        while stack:
            n = stack.pop()
            if n in visited:
                continue
            visited.add(n)
            if n.type == "TEX_IMAGE" and n.image:
                return n.image
            for inp in n.inputs:
                if inp.is_linked:
                    stack.append(inp.links[0].from_node)
        return None

    for key, sock_name in [("albedo", "Base Color"), ("orm", "Roughness"), ("normal", "Normal")]:
        im = trace_image(bsdf.inputs.get(sock_name))
        if im:
            imgs[key] = im
    return imgs


def image_to_numpy(img: bpy.types.Image) -> np.ndarray:
    w, h = img.size[0], img.size[1]
    buf = np.empty(w * h * 4, dtype=np.float32)
    img.pixels.foreach_get(buf)
    return buf.reshape((h, w, 4))


def downsample_pow2(arr: np.ndarray, target_size: int) -> np.ndarray:
    cur = arr
    while cur.shape[0] > target_size and cur.shape[0] % 2 == 0 and cur.shape[1] % 2 == 0:
        h, w, c = cur.shape
        cur = cur.reshape((h // 2, 2, w // 2, 2, c)).mean(axis=(1, 3))
    return np.ascontiguousarray(cur, dtype=np.float32)


def replace_blender_image(old_img: bpy.types.Image, arr: np.ndarray, new_name: str, colorspace: str) -> bpy.types.Image:
    h, w, _ = arr.shape
    new_img = bpy.data.images.new(new_name, width=w, height=h, alpha=True, float_buffer=False)
    new_img.colorspace_settings.name = colorspace
    new_img.pixels.foreach_set(np.clip(arr, 0.0, 1.0).ravel())
    new_img.pack()

    # Re-link any TEX_IMAGE nodes pointing to old_img
    for mat in bpy.data.materials:
        if mat.node_tree:
            for n in mat.node_tree.nodes:
                if n.type == "TEX_IMAGE" and n.image == old_img:
                    n.image = new_img
    return new_img


# ---------------------------------------------------------------------------
# 3. Surgical Left/Right Eye Symmetry Fix (Geometry + Exact UV-to-UV Texture)
# ---------------------------------------------------------------------------
def compute_eye_mirror_weight(
    x: float, y: float, z: float, s: float, y_eye: float, eye_z: float | None = None
) -> float:
    """
    Surgical cosine weight in [0, 1] targeting ONLY the left eye socket & eyelids (X > 0)
    strictly below the forehead hair bangs, centered vertically at eye_z (default 1.540*s).
    Mirrors the crisp, wider right eye (X < 0) across X = 0 onto X > 0 cleanly.
    """
    zc = eye_z if eye_z is not None else 1.540 * s
    if x <= 0.010 * s or x >= 0.056 * s:
        return 0.0
    if z < zc - 0.022 * s or z > zc + 0.022 * s:
        return 0.0
    # Strictly front facial skin/eye surface (excludes hair bangs hanging out or back of head)
    if y > y_eye + 0.024 * s or y < y_eye - 0.022 * s:
        return 0.0

    dx = (x - 0.032 * s) / (0.023 * s)
    dy = (y - y_eye) / (0.024 * s)
    dz = (z - zc) / (0.020 * s)
    d = math.sqrt(dx * dx + dy * dy + dz * dz)
    w_eye = cosine_falloff(d, 0.58, 1.0)
    w_nose = smoothstep01((x - 0.010 * s) / (0.007 * s))
    return w_eye * w_nose


def compute_ear_cleanup_weight(x: float, y: float, z: float, s: float) -> float:
    """Keep ears untouched unless explicitly needed."""
    return 0.0


def barycentric_3d(p: Vector, a: Vector, b: Vector, c: Vector) -> tuple[float, float, float]:
    v0 = b - a
    v1 = c - a
    v2 = p - a
    d00 = v0.dot(v0)
    d01 = v0.dot(v1)
    d11 = v1.dot(v1)
    d20 = v2.dot(v0)
    d21 = v2.dot(v1)
    denom = d00 * d11 - d01 * d01
    if abs(denom) < 1e-14:
        return (1.0 / 3.0, 1.0 / 3.0, 1.0 / 3.0)
    v = (d11 * d20 - d01 * d21) / denom
    w = (d00 * d21 - d01 * d20) / denom
    u = 1.0 - v - w
    return (u, v, w)


def sample_bilinear(img: np.ndarray, u: float, v: float) -> np.ndarray:
    h, w, _ = img.shape
    fx = max(0.0, min(w - 1.001, (u % 1.0) * (w - 1)))
    fy = max(0.0, min(h - 1.001, (v % 1.0) * (h - 1)))
    x0 = int(fx)
    y0 = int(fy)
    tx = fx - x0
    ty = fy - y0
    c00 = img[y0, x0]
    c10 = img[y0, x0 + 1]
    c01 = img[y0 + 1, x0]
    c11 = img[y0 + 1, x0 + 1]
    return (
        c00 * ((1.0 - tx) * (1.0 - ty))
        + c10 * (tx * (1.0 - ty))
        + c01 * ((1.0 - tx) * ty)
        + c11 * (tx * ty)
    )


def apply_eye_symmetry_and_polish(
    obj: bpy.types.Object,
    tex_arrays: dict[str, np.ndarray],
    target_height: float,
    do_eye_mirror: bool,
    eye_z: float | None = None,
) -> None:
    t0 = time.time()
    me = obj.data
    s = target_height / 1.70
    zc = eye_z if eye_z is not None else 1.540 * s

    # Ensure triangulated looptris for exact BVH & barycentric UV transfer
    me.calc_loop_triangles()
    uv_layer = me.uv_layers.active.data if me.uv_layers.active else None

    n_verts = len(me.vertices)
    coords = np.empty(n_verts * 3, dtype=np.float32)
    me.vertices.foreach_get("co", coords)
    coords = coords.reshape((-1, 3))

    # Build BVH ONLY on head-region triangles (z > 1.40*s) -> 10x faster build & query!
    head_vert_mask = coords[:, 2] >= 1.40 * s
    tri_list = []
    tri_uvs = []
    tri_dudx_sign = []
    eye_dst_tris = []
    cornea_tris = []

    # Auto-measure exact eye-plane Y on the good right eye (X in [-0.045, -0.018], Z near zc)
    good_eye_pts = coords[
        (coords[:, 2] >= zc - 0.010 * s)
        & (coords[:, 2] <= zc + 0.010 * s)
        & (coords[:, 0] >= -0.045 * s)
        & (coords[:, 0] <= -0.018 * s)
        & (coords[:, 1] < -0.03 * s)
    ]
    y_eye = float(np.percentile(good_eye_pts[:, 1], 15)) if len(good_eye_pts) > 20 else -0.078 * s
    log(f"Measured exact eye-plane Y={y_eye:.4f}, Z={zc:.4f} (n={len(good_eye_pts)})")

    # Precompute vertex eye weights on head vertices
    v_eye_w = np.zeros(n_verts, dtype=np.float32)
    v_ear_w = np.zeros(n_verts, dtype=np.float32)
    head_indices = np.nonzero(head_vert_mask)[0]
    for vi in head_indices:
        x, y, z = float(coords[vi, 0]), float(coords[vi, 1]), float(coords[vi, 2])
        if do_eye_mirror:
            w = compute_eye_mirror_weight(x, y, z, s, y_eye, zc)
            if w > 0.0:
                v_eye_w[vi] = w
            ew = compute_ear_cleanup_weight(x, y, z, s)
            if ew > 0.0:
                v_ear_w[vi] = ew

    # Build compact local vertex list for eye-mirror BVH:
    # ONLY include front facial triangles near zc & y_eye so BVH NEVER hits forehead hair bangs!
    local_map = {}
    bvh_verts: list[Vector] = []
    bvh_polys: list[tuple[int, int, int]] = []

    for lt in me.loop_triangles:
        v0, v1, v2 = lt.vertices[0], lt.vertices[1], lt.vertices[2]
        if not (head_vert_mask[v0] or head_vert_mask[v1] or head_vert_mask[v2]):
            continue
        cz_t = (coords[v0, 2] + coords[v1, 2] + coords[v2, 2]) / 3.0
        cy_t = (coords[v0, 1] + coords[v1, 1] + coords[v2, 1]) / 3.0
        cx_t = (coords[v0, 0] + coords[v1, 0] + coords[v2, 0]) / 3.0
        if cz_t > zc + 0.025 * s or cz_t < zc - 0.030 * s or cy_t > y_eye + 0.030 * s:
            continue
        lv = []
        for vi in (v0, v1, v2):
            idx = local_map.get(vi)
            if idx is None:
                idx = len(bvh_verts)
                local_map[vi] = idx
                bvh_verts.append(Vector((coords[vi, 0], coords[vi, 1], coords[vi, 2])))
            lv.append(idx)
        t_idx = len(bvh_polys)
        bvh_polys.append((lv[0], lv[1], lv[2]))
        tri_list.append((v0, v1, v2))

        if uv_layer:
            l0, l1, l2 = lt.loops[0], lt.loops[1], lt.loops[2]
            uv0 = uv_layer[l0].uv
            uv1 = uv_layer[l1].uv
            uv2 = uv_layer[l2].uv
            tri_uvs.append(((uv0.x, uv0.y), (uv1.x, uv1.y), (uv2.x, uv2.y)))
            du = (uv1.x - uv0.x) * (coords[v1, 0] - coords[v0, 0]) + (uv2.x - uv0.x) * (
                coords[v2, 0] - coords[v0, 0]
            )
            tri_dudx_sign.append(1.0 if du >= 0.0 else -1.0)
        else:
            tri_uvs.append(((0.0, 0.0), (0.0, 0.0), (0.0, 0.0)))
            tri_dudx_sign.append(1.0)

        if do_eye_mirror and max(v_eye_w[v0], v_eye_w[v1], v_eye_w[v2]) > 0.01:
            eye_dst_tris.append(t_idx)

        # Detect ONLY true eyeball/iris triangles on BOTH eyes (never lower-lid cheek skin!)
        if (
            0.022 * s <= abs(cx_t) <= 0.039 * s
            and cy_t < y_eye + 0.010 * s
            and zc - 0.005 * s <= cz_t <= zc + 0.009 * s
        ):
            cornea_tris.append(t_idx)

    log(f"Head BVH built: {len(bvh_verts):,} verts, {len(bvh_polys):,} tris, eye_dst_tris={len(eye_dst_tris):,}")
    head_bvh = BVHTree.FromPolygons(bvh_verts, bvh_polys)

    # Step 3a: Exact Barycentric UV-to-UV Texture Mirror on left-eye patch
    if do_eye_mirror and uv_layer and eye_dst_tris and "albedo" in tex_arrays:
        albedo_orig = tex_arrays["albedo"].copy()
        orm_orig = tex_arrays["orm"].copy() if "orm" in tex_arrays else None
        norm_orig = tex_arrays["normal"].copy() if "normal" in tex_arrays else None

        albedo_out = tex_arrays["albedo"]
        orm_out = tex_arrays.get("orm")
        norm_out = tex_arrays.get("normal")

        h_tex, w_tex, _ = albedo_out.shape
        touched = 0
        best_w: dict[tuple[int, int], float] = {}

        for t_idx in eye_dst_tris:
            v0, v1, v2 = tri_list[t_idx]
            (u0, v0t), (u1, v1t), (u2, v2t) = tri_uvs[t_idx]
            w0, w1, w2 = float(v_eye_w[v0]), float(v_eye_w[v1]), float(v_eye_w[v2])

            x0p = u0 * (w_tex - 1)
            y0p = v0t * (h_tex - 1)
            x1p = u1 * (w_tex - 1)
            y1p = v1t * (h_tex - 1)
            x2p = u2 * (w_tex - 1)
            y2p = v2t * (h_tex - 1)

            min_px = max(0, int(math.floor(min(x0p, x1p, x2p))))
            max_px = min(w_tex - 1, int(math.ceil(max(x0p, x1p, x2p))))
            min_py = max(0, int(math.floor(min(y0p, y1p, y2p))))
            max_py = min(h_tex - 1, int(math.ceil(max(y0p, y1p, y2p))))

            # Guard against degenerate UV seam triangles spanning the entire image
            if (max_px - min_px) > 128 or (max_py - min_py) > 128:
                continue

            denom = (y1p - y2p) * (x0p - x2p) + (x2p - x1p) * (y0p - y2p)
            if abs(denom) < 1e-8:
                continue

            p0 = Vector((coords[v0, 0], coords[v0, 1], coords[v0, 2]))
            p1 = Vector((coords[v1, 0], coords[v1, 1], coords[v1, 2]))
            p2 = Vector((coords[v2, 0], coords[v2, 1], coords[v2, 2]))
            dst_sign = tri_dudx_sign[t_idx]

            for py in range(max(0, min_py - 1), min(h_tex - 1, max_py + 1) + 1):
                for px in range(max(0, min_px - 1), min(w_tex - 1, max_px + 1) + 1):
                    b0 = ((y1p - y2p) * (px - x2p) + (x2p - x1p) * (py - y2p)) / denom
                    b1 = ((y2p - y0p) * (px - x2p) + (x0p - x2p) * (py - y2p)) / denom
                    b2 = 1.0 - b0 - b1
                    if b0 < -0.15 or b1 < -0.15 or b2 < -0.15:
                        continue
                    # Clamp extrapolated UV-padding coords safely onto triangle for bleed-free seam pixels
                    cb0 = max(0.0, b0)
                    cb1 = max(0.0, b1)
                    cb2 = max(0.0, b2)
                    cs = cb0 + cb1 + cb2 + 1e-8
                    cb0 /= cs; cb1 /= cs; cb2 /= cs
                    w_px = max(0.0, min(1.0, cb0 * w0 + cb1 * w1 + cb2 * w2))
                    if w_px <= 0.005:
                        continue
                    prev = best_w.get((px, py), 0.0)
                    if w_px <= prev:
                        continue

                    pos = p0 * cb0 + p1 * cb1 + p2 * cb2
                    mirrored = Vector((-pos.x, pos.y, pos.z))
                    hit_loc, _hit_n, hit_tidx, _dist = head_bvh.find_nearest(mirrored)
                    if hit_loc is None or hit_tidx is None:
                        continue

                    sv0, sv1, sv2 = tri_list[hit_tidx]
                    sp0 = Vector((coords[sv0, 0], coords[sv0, 1], coords[sv0, 2]))
                    sp1 = Vector((coords[sv1, 0], coords[sv1, 1], coords[sv1, 2]))
                    sp2 = Vector((coords[sv2, 0], coords[sv2, 1], coords[sv2, 2]))
                    sb0, sb1, sb2 = barycentric_3d(hit_loc, sp0, sp1, sp2)
                    (su0, sv0t), (su1, sv1t), (su2, sv2t) = tri_uvs[hit_tidx]
                    u_src = sb0 * su0 + sb1 * su1 + sb2 * su2
                    v_src = sb0 * sv0t + sb1 * sv1t + sb2 * sv2t

                    a_samp = sample_bilinear(albedo_orig, u_src, v_src)
                    albedo_out[py, px] = (1.0 - w_px) * albedo_orig[py, px] + w_px * a_samp
                    if orm_out is not None and orm_orig is not None:
                        o_samp = sample_bilinear(orm_orig, u_src, v_src)
                        orm_out[py, px] = (1.0 - w_px) * orm_orig[py, px] + w_px * o_samp
                    if norm_out is not None and norm_orig is not None:
                        n_samp = sample_bilinear(norm_orig, u_src, v_src).copy()
                        # If both UV islands have the same dU/dX sign, mirroring in X flips tangent X
                        if dst_sign * tri_dudx_sign[hit_tidx] > 0.0:
                            n_samp[0] = 1.0 - n_samp[0]
                        norm_out[py, px] = (1.0 - w_px) * norm_orig[py, px] + w_px * n_samp

                    best_w[(px, py)] = w_px
                    touched += 1

        log(f"Eye UV-to-UV texture mirror updated {touched:,} pixels in {time.time() - t0:.2f}s.")

    # Step 3b: Subtle wet glossy eye cornea polish on ORM Roughness (Green channel)
    if uv_layer and "orm" in tex_arrays and cornea_tris:
        orm_out = tex_arrays["orm"]
        h_tex, w_tex, _ = orm_out.shape
        for t_idx in cornea_tris:
            (u0, v0t), (u1, v1t), (u2, v2t) = tri_uvs[t_idx]
            min_px = max(0, int(math.floor(min(u0, u1, u2) * (w_tex - 1))))
            max_px = min(w_tex - 1, int(math.ceil(max(u0, u1, u2) * (w_tex - 1))))
            min_py = max(0, int(math.floor(min(v0t, v1t, v2t) * (h_tex - 1))))
            max_py = min(h_tex - 1, int(math.ceil(max(v0t, v1t, v2t) * (h_tex - 1))))
            if (max_px - min_px) <= 64 and (max_py - min_py) <= 64:
                patch = orm_out[min_py : max_py + 1, min_px : max_px + 1, 1]
                orm_out[min_py : max_py + 1, min_px : max_px + 1, 1] = np.minimum(patch, 0.16)

    # Step 3c: 3D Geometry Mirror on Left Eye + Left Earlobe Artifact Cleanup
    if do_eye_mirror:
        moved = 0
        new_coords = coords.copy()
        for vi in head_indices:
            w = float(max(v_eye_w[vi], v_ear_w[vi]))
            if w <= 0.001:
                continue
            p = Vector((coords[vi, 0], coords[vi, 1], coords[vi, 2]))
            hit_loc, _hn, _hi, _d = head_bvh.find_nearest(Vector((-p.x, p.y, p.z)))
            if hit_loc is not None:
                tgt = Vector((-hit_loc.x, hit_loc.y, hit_loc.z))
                blended = p.lerp(tgt, w)
                new_coords[vi, 0] = blended.x
                new_coords[vi, 1] = blended.y
                new_coords[vi, 2] = blended.z
                moved += 1
        me.vertices.foreach_set("co", new_coords.ravel())
        me.update()
        log(f"Symmetrized {moved:,} 3D eye/ear vertices.")


# ---------------------------------------------------------------------------
# 4. Detail-Protected UV-Preserving Decimation
# ---------------------------------------------------------------------------
def decimate_preserving_face(
    obj: bpy.types.Object, target_tris: int, target_height: float, *, modular: bool = False,
) -> None:
    t0 = time.time()
    me = obj.data
    me.calc_loop_triangles()
    cur_polys = len(me.loop_triangles)
    if cur_polys <= target_tris:
        return
    s = target_height / 1.70

    # Stage 1 (high-poly raw inputs only): Uniform pre-decimation 2M -> ~160k so raw head/hair
    # (150k+ tris) can never starve the body budget during weighted collapse!
    if not modular and cur_polys > max(target_tris * 3, 180000):
        bpy.ops.object.select_all(action="DESELECT")
        obj.select_set(True)
        bpy.context.view_layer.objects.active = obj
        pre_mod = obj.modifiers.new(name="UniformPreDecimate", type="DECIMATE")
        pre_mod.decimate_type = "COLLAPSE"
        pre_mod.ratio = min(1.0, 160000.0 / float(cur_polys))
        pre_mod.use_collapse_triangulate = True
        obj.modifiers.move(len(obj.modifiers) - 1, 0)
        bpy.ops.object.modifier_apply(modifier=pre_mod.name)
        me = obj.data
        me.calc_loop_triangles()
        cur_polys = len(me.loop_triangles)

    vg = obj.vertex_groups.get("VG_KeepDetail") or obj.vertex_groups.new(name="VG_KeepDetail")
    n_verts = len(me.vertices)
    coords = np.empty(n_verts * 3, dtype=np.float32)
    me.vertices.foreach_get("co", coords)
    coords = coords.reshape((-1, 3))

    # Protect strictly front Face/Eyes/Nose/Lips at MetaHuman density without locking massive back hair!
    front_y = coords[:, 1] if modular else -coords[:, 1]
    is_face = (coords[:, 2] >= 1.44 * s) & (front_y > 0.005 * s) & (np.abs(coords[:, 0]) < 0.095 * s)
    face_ids = np.nonzero(is_face)[0].tolist()
    head_back_ids = np.nonzero((coords[:, 2] >= 1.40 * s) & (~is_face))[0].tolist()
    hand_ids = np.nonzero((np.abs(coords[:, 0]) >= 0.34 * s) & (coords[:, 2] <= 1.05 * s))[0].tolist()
    torso_ids = np.nonzero((coords[:, 2] >= 0.85 * s) & (coords[:, 2] < 1.40 * s) & (np.abs(coords[:, 0]) < 0.34 * s))[0].tolist()
    leg_ids = np.nonzero(coords[:, 2] < 0.85 * s)[0].tolist()

    if leg_ids:
        vg.add(leg_ids, 0.50, "REPLACE")
    if torso_ids:
        vg.add(torso_ids, 0.50, "REPLACE")
    if head_back_ids:
        vg.add(head_back_ids, 0.42, "REPLACE")
    if hand_ids:
        vg.add(hand_ids, 0.68, "REPLACE")
    if face_ids:
        vg.add(face_ids, 0.90, "REPLACE")
    if modular:
        from modular_cloth_splitter import CUT_SEAM_ATTR

        edge_indices = np.empty(len(me.loops), dtype=np.int32)
        me.loops.foreach_get("edge_index", edge_indices)
        boundary = np.flatnonzero(np.bincount(edge_indices, minlength=len(me.edges)) == 1)
        seam_verts = {vi for ei in boundary for vi in me.edges[int(ei)].vertices}
        cut_seams = me.attributes.get(CUT_SEAM_ATTR)
        if cut_seams is not None:
            mask = np.empty(len(me.vertices), dtype=np.int32)
            cut_seams.data.foreach_get("value", mask)
            seam_verts.update(np.flatnonzero(mask).tolist())
        if seam_verts:
            vg.add(sorted(seam_verts), 1.0, "REPLACE")

    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj

    ratio = max(0.005, min(1.0, target_tris / float(cur_polys)))
    mod = obj.modifiers.new(name="DetailDecimate", type="DECIMATE")
    mod.decimate_type = "COLLAPSE"
    mod.ratio = ratio
    mod.use_collapse_triangulate = True
    mod.vertex_group = vg.name
    mod.invert_vertex_group = True
    mod.vertex_group_factor = 0.65
    obj.modifiers.move(len(obj.modifiers) - 1, 0)
    bpy.ops.object.modifier_apply(modifier=mod.name)

    # Gentle second pass STILL respecting VG_KeepDetail so the face never coarsens!
    obj.data.calc_loop_triangles()
    cur2 = len(obj.data.loop_triangles)
    if cur2 > int(target_tris * 1.25):
        vg_ref2 = obj.vertex_groups.get("VG_KeepDetail")
        mod2 = obj.modifiers.new(name="BudgetDecimate", type="DECIMATE")
        mod2.decimate_type = "COLLAPSE"
        mod2.ratio = max(0.05, min(1.0, target_tris / float(cur2)))
        mod2.use_collapse_triangulate = True
        if vg_ref2 is not None:
            mod2.vertex_group = vg_ref2.name
            mod2.invert_vertex_group = True
            mod2.vertex_group_factor = 0.60
        obj.modifiers.move(len(obj.modifiers) - 1, 0)
        bpy.ops.object.modifier_apply(modifier=mod2.name)

    # Remove helper vertex group before rigging (re-fetch after modifier_apply in Blender 5.2)
    vg_ref = obj.vertex_groups.get("VG_KeepDetail")
    if vg_ref is not None:
        obj.vertex_groups.remove(vg_ref)

    # Validate geometry & smooth shading cleanly (eliminates glTF mesh validation warning)
    obj.data.validate(verbose=False)
    obj.data.polygons.foreach_set("use_smooth", [True] * len(obj.data.polygons))
    obj.data.update()
    log(
        f"Decimated {cur_polys:,} -> {len(obj.data.polygons):,} tris "
        f"({len(obj.data.vertices):,} verts) in {time.time() - t0:.2f}s."
    )


# ---------------------------------------------------------------------------
# 5. Rotate to +Y Forward (Godot -Z Forward) & Measure Landmarks
# ---------------------------------------------------------------------------
def orient_for_godot(obj: bpy.types.Object) -> None:
    rot = Matrix.Rotation(math.pi, 4, "Z")
    obj.data.transform(rot)
    obj.data.update()
    log("Oriented mesh +Y forward in Blender (= -Z forward in Godot 4.7).")


def measure_landmarks(obj: bpy.types.Object, h: float) -> dict[str, float]:
    s = h / 1.70
    me = obj.data
    coords = np.empty(len(me.vertices) * 3, dtype=np.float32)
    me.vertices.foreach_get("co", coords)
    coords = coords.reshape((-1, 3))

    # Measure leg X center from shin slice (z = 0.25..0.55)
    shin = coords[(coords[:, 2] >= 0.25 * s) & (coords[:, 2] <= 0.55 * s)]
    left_shin = shin[shin[:, 0] < 0.0]
    right_shin = shin[shin[:, 0] > 0.0]
    leg_x = 0.5 * (
        (abs(float(np.median(left_shin[:, 0]))) if len(left_shin) else 0.095 * s)
        + (abs(float(np.median(right_shin[:, 0]))) if len(right_shin) else 0.095 * s)
    )

    # Measure arm tip X extent and shoulder Z
    hands = coords[(coords[:, 2] >= 0.78 * s) & (coords[:, 2] <= 0.96 * s)]
    hand_x = float(np.percentile(np.abs(hands[:, 0]), 98)) if len(hands) else 0.44 * s

    # Measure ponytail back Y profile
    ponytail = coords[(coords[:, 2] >= 1.05 * s) & (coords[:, 2] <= 1.66 * s) & (coords[:, 1] < -0.06 * s) & (np.abs(coords[:, 0]) < 0.11 * s)]
    pony_y_mid = float(np.median(ponytail[:, 1])) if len(ponytail) > 30 else -0.115 * s
    pony_z_min = float(np.percentile(ponytail[:, 2], 5)) if len(ponytail) > 30 else 1.06 * s

    return {
        "s": s,
        "leg_x": leg_x,
        "hand_x": hand_x,
        "pony_y_mid": pony_y_mid,
        "pony_z_min": max(1.03 * s, min(1.30 * s, pony_z_min)),
    }


# ---------------------------------------------------------------------------
# 6. Build Godot SkeletonProfileHumanoid + Physics Bone Chains
# ---------------------------------------------------------------------------
def build_armature(
    lm: dict[str, float], has_ponytail: bool, has_skirt: bool, has_bust: bool = True
) -> tuple[bpy.types.Object, dict[str, tuple[Vector, Vector]]]:
    s = lm["s"]
    leg_x = lm["leg_x"]
    hand_x = lm["hand_x"]

    arm_data = bpy.data.armatures.new("HeroSkeleton")
    arm_obj = bpy.data.objects.new("HeroArmature", arm_data)
    bpy.context.scene.collection.objects.link(arm_obj)
    bpy.ops.object.select_all(action="DESELECT")
    arm_obj.select_set(True)
    bpy.context.view_layer.objects.active = arm_obj
    bpy.ops.object.mode_set(mode="EDIT")

    eb = arm_data.edit_bones
    bone_segments: dict[str, tuple[Vector, Vector]] = {}

    def add_bone(name: str, head: tuple[float, float, float], tail: tuple[float, float, float], parent_name: str | None = None, connected: bool = False):
        b = eb.new(name)
        h_v = Vector(head)
        t_v = Vector(tail)
        if (t_v - h_v).length < 0.005:
            t_v = h_v + Vector((0.0, 0.0, 0.05))
        b.head = h_v
        b.tail = t_v
        if parent_name:
            b.parent = eb[parent_name]
            b.use_connect = connected
        bone_segments[name] = (h_v.copy(), t_v.copy())
        return b

    # Core Humanoid Spine (Facing +Y, Left = -X, Right = +X)
    add_bone("Root", (0.0, 0.0, 0.0), (0.0, 0.0, 0.14 * s))
    add_bone("Hips", (0.0, 0.0, 0.94 * s), (0.0, 0.0, 1.04 * s), "Root")
    add_bone("Spine", (0.0, 0.0, 1.04 * s), (0.0, 0.0, 1.15 * s), "Hips", True)
    add_bone("Chest", (0.0, 0.0, 1.15 * s), (0.0, 0.0, 1.27 * s), "Spine", True)
    add_bone("UpperChest", (0.0, 0.0, 1.27 * s), (0.0, 0.0, 1.38 * s), "Chest", True)
    add_bone("Neck", (0.0, 0.0, 1.38 * s), (0.0, 0.005 * s, 1.46 * s), "UpperChest", True)
    add_bone("Head", (0.0, 0.005 * s, 1.46 * s), (0.0, 0.005 * s, 1.66 * s), "Neck", True)

    # Arms (45-deg A-Pose matching mesh geometry cleanly)
    for side, sx in [("Left", -1.0), ("Right", 1.0)]:
        sh_head = (sx * 0.045 * s, -0.005 * s, 1.34 * s)
        sh_tail = (sx * 0.145 * s, -0.008 * s, 1.33 * s)
        el_pos = (sx * 0.265 * s, -0.015 * s, 1.14 * s)
        wr_pos = (sx * (hand_x - 0.075 * s), 0.005 * s, 0.955 * s)
        hd_tip = (sx * hand_x, 0.018 * s, 0.855 * s)
        add_bone(f"{side}Shoulder", sh_head, sh_tail, "UpperChest", False)
        add_bone(f"{side}UpperArm", sh_tail, el_pos, f"{side}Shoulder", True)
        add_bone(f"{side}LowerArm", el_pos, wr_pos, f"{side}UpperArm", True)
        add_bone(f"{side}Hand", wr_pos, hd_tip, f"{side}LowerArm", True)

    # Legs & Feet
    for side, sx in [("Left", -1.0), ("Right", 1.0)]:
        hip_p = (sx * leg_x * 0.96, 0.0, 0.92 * s)
        knee_p = (sx * leg_x * 0.95, 0.012 * s, 0.55 * s)
        ank_p = (sx * leg_x, -0.008 * s, 0.125 * s)
        ball_p = (sx * leg_x, 0.085 * s, 0.032 * s)
        toe_p = (sx * leg_x, 0.155 * s, 0.028 * s)
        add_bone(f"{side}UpperLeg", hip_p, knee_p, "Hips", False)
        add_bone(f"{side}LowerLeg", knee_p, ank_p, f"{side}UpperLeg", True)
        add_bone(f"{side}Foot", ank_p, ball_p, f"{side}LowerLeg", True)
        add_bone(f"{side}Toes", ball_p, toe_p, f"{side}Foot", True)

    # Subtle secondary chest bones (female characters only)
    if has_bust:
        for side, sx in [("L", -1.0), ("R", 1.0)]:
            add_bone(
                f"Bust_{side}",
                (sx * 0.055 * s, 0.035 * s, 1.24 * s),
                (sx * 0.062 * s, 0.105 * s, 1.23 * s),
                "Chest",
                False,
            )

    # High Ponytail Physics Chain (5 segments for Godot SpringBoneSimulator3D)
    if has_ponytail:
        z_top = 1.65 * s
        z_bot = lm["pony_z_min"]
        y_top = -0.078 * s
        y_bot = lm["pony_y_mid"] - 0.015 * s
        n_seg = 5
        prev = "Head"
        for i in range(n_seg):
            t0 = i / n_seg
            t1 = (i + 1) / n_seg
            h_p = (0.0, y_top + (y_bot - y_top) * math.sqrt(t0), z_top + (z_bot - z_top) * t0)
            t_p = (0.0, y_top + (y_bot - y_top) * math.sqrt(t1), z_top + (z_bot - z_top) * t1)
            bname = f"Hair_Ponytail_0{i + 1}"
            add_bone(bname, h_p, t_p, prev, i > 0)
            prev = bname

    # Pleated Skirt 8-Way Radial Physics Chains (for Godot SpringBoneSimulator3D)
    if has_skirt:
        skirt_dirs = [
            ("F", 0.0),
            ("FR", 45.0),
            ("R", 90.0),
            ("BR", 135.0),
            ("B", 180.0),
            ("BL", 225.0),
            ("L", 270.0),
            ("FL", 315.0),
        ]
        for tag, ang_deg in skirt_dirs:
            rad = math.radians(ang_deg)
            dx = math.sin(rad)
            dy = math.cos(rad)
            r0 = 0.115 * s if abs(dx) > 0.5 else 0.088 * s
            r1 = 0.165 * s if abs(dx) > 0.5 else 0.120 * s
            r2 = 0.215 * s if abs(dx) > 0.5 else 0.148 * s
            p0 = (dx * r0, dy * r0, 1.035 * s)
            p1 = (dx * r1, dy * r1, 0.945 * s)
            p2 = (dx * r2, dy * r2, 0.855 * s)
            b1 = f"Skirt_{tag}_01"
            b2 = f"Skirt_{tag}_02"
            add_bone(b1, p0, p1, "Hips", False)
            add_bone(b2, p1, p2, b1, True)

    # Set clean deterministic bone rolls (Z-axis facing forward +Y where sensible)
    for b in eb:
        b.roll = 0.0

    bpy.ops.object.mode_set(mode="OBJECT")
    log(f"Built Armature with {len(arm_data.bones)} bones (Humanoid + Ponytail + 8-Way Skirt + Bust).")
    return arm_obj, bone_segments


# ---------------------------------------------------------------------------
# 7. Region-Aware Smooth Skin Weighting (Zero Skirt/Thigh or Hair/Back Glue!)
# ---------------------------------------------------------------------------
def dist_point_to_segment(pts: np.ndarray, a: Vector, b: Vector) -> tuple[np.ndarray, np.ndarray]:
    av = np.array([a.x, a.y, a.z], dtype=np.float32)
    bv = np.array([b.x, b.y, b.z], dtype=np.float32)
    ab = bv - av
    ab_len2 = float(np.dot(ab, ab)) + 1e-10
    ap = pts - av
    t = np.clip(np.dot(ap, ab) / ab_len2, 0.0, 1.0)
    proj = av + t[:, None] * ab[None, :]
    d = np.linalg.norm(pts - proj, axis=1)
    return d, t


def sample_vertex_luminance(mesh_obj: bpy.types.Object, albedo_arr: np.ndarray | None) -> np.ndarray:
    """Sample per-vertex Albedo luminance [0, 1] so dark hair/skirt never capture bright jacket/skin!"""
    me = mesh_obj.data
    n_verts = len(me.vertices)
    if albedo_arr is None or not me.uv_layers.active:
        return np.full(n_verts, 0.25, dtype=np.float32)
    h, w, _ = albedo_arr.shape
    uv_data = me.uv_layers.active.data
    v_lum = np.full(n_verts, 0.25, dtype=np.float32)
    v_seen = np.zeros(n_verts, dtype=bool)
    for poly in me.polygons:
        for li, vi in zip(poly.loop_indices, poly.vertices):
            if v_seen[vi]:
                continue
            uv = uv_data[li].uv
            px = max(0, min(w - 1, int((uv.x % 1.0) * (w - 1))))
            py = max(0, min(h - 1, int((uv.y % 1.0) * (h - 1))))
            c = albedo_arr[py, px]
            v_lum[vi] = 0.299 * c[0] + 0.587 * c[1] + 0.114 * c[2]
            v_seen[vi] = True
    return v_lum


def assign_region_weights(
    mesh_obj: bpy.types.Object,
    arm_obj: bpy.types.Object,
    bone_segments: dict[str, tuple[Vector, Vector]],
    lm: dict[str, float],
    has_ponytail: bool,
    has_skirt: bool,
    albedo_arr: np.ndarray | None = None,
) -> None:
    t0 = time.time()
    me = mesh_obj.data
    s = lm["s"]
    leg_x = lm["leg_x"]
    n_verts = len(me.vertices)
    coords = np.empty(n_verts * 3, dtype=np.float32)
    me.vertices.foreach_get("co", coords)
    coords = coords.reshape((-1, 3))
    v_lum = sample_vertex_luminance(mesh_obj, albedo_arr)

    bone_names = list(bone_segments.keys())
    b_idx = {name: i for i, name in enumerate(bone_names)}
    n_bones = len(bone_names)
    weights = np.zeros((n_verts, n_bones), dtype=np.float32)

    x = coords[:, 0]
    y = coords[:, 1]
    z = coords[:, 2]

    # Classify each vertex into strict anatomical region masks:
    # 1. Ponytail: dark hair only (v_lum < 0.36) AND strictly free-hanging behind skull/upper neck
    #    (excludes back-jacket contact zone so fused jacket fabric NEVER stretches during sprint!)
    if has_ponytail:
        is_ponytail = (
            (v_lum < 0.36)
            & (z >= 1.38 * s)
            & (z <= 1.72 * s)
            & (np.abs(x) <= 0.088 * s)
            & (y < -0.095 * s)
        )
    else:
        is_ponytail = np.zeros(n_verts, dtype=bool)

    # 2. Arms: outside sloping torso boundary plane (from shoulder x=±0.145@z=1.34 down to waist x=±0.175@z=1.05, hands x=±0.24@z=0.82)
    arm_x_thresh = np.where(
        z >= 1.18 * s,
        0.135 * s + (1.35 * s - z) * 0.15,
        np.where(z >= 1.03 * s, 0.165 * s + (1.18 * s - z) * 0.35, 0.235 * s),
    )
    is_left_arm = (~is_ponytail) & (z >= 0.78 * s) & (z <= 1.38 * s) & (x < -arm_x_thresh)
    is_right_arm = (~is_ponytail) & (z >= 0.78 * s) & (z <= 1.38 * s) & (x > arm_x_thresh)

    # 3. Pleated Skirt: z in [0.845, 1.045], outside inner thigh cores (or above crotch 0.895*s)
    if has_skirt:
        d_left_thigh = np.sqrt((x + leg_x * 0.94) ** 2 + (y - 0.005 * s) ** 2)
        d_right_thigh = np.sqrt((x - leg_x * 0.94) ** 2 + (y - 0.005 * s) ** 2)
        thigh_r = 0.066 * s
        is_skirt = (
            (~is_ponytail)
            & (~is_left_arm)
            & (~is_right_arm)
            & (z >= 0.850 * s)
            & (z <= 1.042 * s)
            & ((z >= 0.905 * s) | ((d_left_thigh > thigh_r) & (d_right_thigh > thigh_r)))
        )
    else:
        is_skirt = np.zeros(n_verts, dtype=bool)

    # 4. Legs: below hip/skirt boundary, split cleanly Left (-X) vs Right (+X)
    is_leg_zone = (~is_ponytail) & (~is_left_arm) & (~is_right_arm) & (~is_skirt) & (z < 0.915 * s)
    is_left_leg = is_leg_zone & (x <= 0.0)
    is_right_leg = is_leg_zone & (x > 0.0)

    # 5. Torso & Head: everything else
    is_torso_head = (~is_ponytail) & (~is_left_arm) & (~is_right_arm) & (~is_skirt) & (~is_leg_zone)

    def add_group_weights(mask: np.ndarray, group_bones: list[str], sigma: float, power: float = 2.6):
        idxs = np.nonzero(mask)[0]
        if len(idxs) == 0:
            return
        pts = coords[idxs]
        scores = np.zeros((len(idxs), len(group_bones)), dtype=np.float32)
        for j, bn in enumerate(group_bones):
            if bn not in bone_segments:
                continue
            d, _ = dist_point_to_segment(pts, bone_segments[bn][0], bone_segments[bn][1])
            scores[:, j] = 1.0 / ((d + sigma) ** power)
        row_sum = scores.sum(axis=1, keepdims=True) + 1e-12
        scores /= row_sum
        for j, bn in enumerate(group_bones):
            if bn in b_idx:
                weights[idxs, b_idx[bn]] += scores[:, j]

    # Assign per-region weights
    if has_ponytail:
        pony_bones = [f"Hair_Ponytail_0{i}" for i in range(1, 6)]
        add_group_weights(is_ponytail, ["Head"] + pony_bones, sigma=0.032 * s, power=3.2)
        # Ensure ponytail root smoothly anchors to Head above z=1.59*s
        p_idx = np.nonzero(is_ponytail)[0]
        for vi in p_idx:
            if z[vi] > 1.59 * s:
                alpha = smoothstep01((z[vi] - 1.59 * s) / (0.07 * s))
                weights[vi, :] *= 1.0 - 0.75 * alpha
                weights[vi, b_idx["Head"]] += 0.75 * alpha

    if has_skirt:
        skirt_bones = [
            f"Skirt_{tag}_{seg}"
            for tag in ["F", "FR", "R", "BR", "B", "BL", "L", "FL"]
            for seg in ["01", "02"]
        ]
        add_group_weights(is_skirt, skirt_bones, sigma=0.045 * s, power=3.4)
        # Blend skirt waistband smoothly to Hips so belt stays locked to waist!
        sk_idx = np.nonzero(is_skirt)[0]
        for vi in sk_idx:
            waist_blend = smoothstep01((z[vi] - 0.975 * s) / (0.065 * s))
            if waist_blend > 0.0:
                weights[vi, :] *= 1.0 - waist_blend
                weights[vi, b_idx["Hips"]] += waist_blend

    add_group_weights(is_left_arm, ["UpperChest", "LeftShoulder", "LeftUpperArm", "LeftLowerArm", "LeftHand"], sigma=0.028 * s, power=3.4)
    add_group_weights(is_right_arm, ["UpperChest", "RightShoulder", "RightUpperArm", "RightLowerArm", "RightHand"], sigma=0.028 * s, power=3.4)
    add_group_weights(is_left_leg, ["Hips", "LeftUpperLeg", "LeftLowerLeg", "LeftFoot", "LeftToes"], sigma=0.030 * s, power=3.6)
    add_group_weights(is_right_leg, ["Hips", "RightUpperLeg", "RightLowerLeg", "RightFoot", "RightToes"], sigma=0.030 * s, power=3.6)

    torso_bones = ["Hips", "Spine", "Chest", "UpperChest", "Neck", "Head"]
    add_group_weights(is_torso_head, torso_bones, sigma=0.042 * s, power=3.2)

    # Hard lock entire skull/face above chin (z > 1.455*s, not ponytail) cleanly to Head + Neck blend
    head_lock = is_torso_head & (z >= 1.44 * s)
    h_idx = np.nonzero(head_lock)[0]
    for vi in h_idx:
        t_head = smoothstep01((z[vi] - 1.43 * s) / (0.045 * s))
        weights[vi, :] *= 1.0 - t_head
        weights[vi, b_idx["Head"]] += t_head

    # Add very subtle, classy localized Bust_L/R secondary weight on front chest only
    bust_mask = is_torso_head & (z >= 1.18 * s) & (z <= 1.29 * s) & (y >= 0.045 * s) & (np.abs(x) <= 0.125 * s)
    for vi in np.nonzero(bust_mask)[0]:
        bn = "Bust_L" if x[vi] < 0.0 else "Bust_R"
        cx_b = -0.058 * s if x[vi] < 0.0 else 0.058 * s
        d_b = math.sqrt(((x[vi] - cx_b) / (0.065 * s)) ** 2 + ((z[vi] - 1.235 * s) / (0.055 * s)) ** 2)
        bw = 0.28 * cosine_falloff(d_b, 0.35, 1.0)
        if bw > 0.01:
            weights[vi, :] *= 1.0 - bw
            weights[vi, b_idx[bn]] += bw

    # Build mesh edge adjacency for region-respecting Laplacian weight smoothing
    # Region ID prevents smoothing across skirt-thigh or hair-back seams
    region_id = np.zeros(n_verts, dtype=np.int32)
    region_id[is_ponytail] = 1
    region_id[is_skirt] = 2
    region_id[is_left_leg] = 3
    region_id[is_right_leg] = 4
    region_id[is_left_arm] = 5
    region_id[is_right_arm] = 6
    region_id[is_torso_head] = 7

    # Allow smooth transitions across natural joints (arm<->torso, leg<->torso, skirt<->torso-waist, ponytail<->head)
    # Disallow bleeding between skirt(2)<->legs(3,4), ponytail(1)<->arms(5,6), arms(5,6)<->skirt(2)
    blocked_pairs = {(1, 5), (1, 6), (2, 3), (2, 4), (2, 5), (2, 6), (3, 4)}

    adj_u = []
    adj_v = []
    for e in me.edges:
        u, v = e.vertices[0], e.vertices[1]
        ru, rv = int(region_id[u]), int(region_id[v])
        if ru != rv and ((ru, rv) in blocked_pairs or (rv, ru) in blocked_pairs):
            continue
        # Don't bleed ponytail into lower back below neck!
        if (ru == 1 or rv == 1) and min(z[u], z[v]) < 1.56 * s and ru != rv:
            continue
        adj_u.append(u)
        adj_v.append(v)

    adj_u_arr = np.array(adj_u, dtype=np.int32)
    adj_v_arr = np.array(adj_v, dtype=np.int32)
    deg = np.zeros(n_verts, dtype=np.float32)
    np.add.at(deg, adj_u_arr, 1.0)
    np.add.at(deg, adj_v_arr, 1.0)
    deg = np.maximum(deg, 1.0)

    # 8 fast vectorized Laplacian smoothing passes for ultra-clean shoulder/sleeve/hip transitions
    for _ in range(8):
        acc = np.zeros_like(weights)
        np.add.at(acc, adj_u_arr, weights[adj_v_arr])
        np.add.at(acc, adj_v_arr, weights[adj_u_arr])
        avg = acc / deg[:, None]
        weights = 0.52 * weights + 0.48 * avg

    # Clamp to max 4 bone influences per vertex & normalize strictly to 1.0
    vgroups = [mesh_obj.vertex_groups.new(name=bn) for bn in bone_names]
    for vi in range(n_verts):
        row = weights[vi]
        top4 = np.argpartition(row, -4)[-4:]
        vals = row[top4]
        keep = vals > 1e-4
        top4 = top4[keep]
        vals = vals[keep]
        if len(vals) == 0:
            vgroups[b_idx["Hips"]].add([vi], 1.0, "REPLACE")
            continue
        vals = vals / float(vals.sum())
        for bi, wv in zip(top4, vals):
            vgroups[int(bi)].add([vi], float(wv), "REPLACE")

    # Parent mesh to Armature with Armature Modifier
    mesh_obj.parent = arm_obj
    arm_mod = mesh_obj.modifiers.new(name="Armature", type="ARMATURE")
    arm_mod.object = arm_obj
    arm_mod.use_deform_preserve_volume = True
    log(
        f"Assigned smooth region-aware skin weights in {time.time() - t0:.2f}s "
        f"(ponytail={int(is_ponytail.sum())}, skirt={int(is_skirt.sum())}, "
        f"arms={int((is_left_arm | is_right_arm).sum())}, legs={int(is_leg_zone.sum())})."
    )


# ---------------------------------------------------------------------------
# 8. World-Axis-Exact Animation Synthesis (Idle, Walk, Run, Jump, Fall)
# ---------------------------------------------------------------------------
def build_animations(arm_obj: bpy.types.Object, lm: dict[str, float]) -> list[str]:
    s = lm["s"]
    bpy.ops.object.select_all(action="DESELECT")
    arm_obj.select_set(True)
    arm_obj.select_set(True)
    bpy.context.view_layer.objects.active = arm_obj
    bpy.ops.object.mode_set(mode="POSE")

    # Cache orthonormal rest 3x3 basis per bone for exact world-axis rotation conversion
    rest_rot: dict[str, Matrix] = {}
    rest_rot_inv: dict[str, Matrix] = {}
    for pb in arm_obj.pose.bones:
        pb.rotation_mode = "QUATERNION"
        m3 = pb.bone.matrix_local.to_3x3().normalized()
        rest_rot[pb.name] = m3
        rest_rot_inv[pb.name] = m3.transposed()

    def set_world_rot(bname: str, rx_deg: float, ry_deg: float, rz_deg: float, frame: int) -> None:
        pb = arm_obj.pose.bones.get(bname)
        if not pb:
            return
        # Intrinsic XYZ world delta:
        # Facing +Y, Up +Z, Right +X:
        #   For downward limbs (legs/arms): +rx swings FORWARD (+Y), -rx swings BACKWARD (-Y)
        #   For upward torso/head: -rx leans FORWARD (+Y), +rx leans BACKWARD (-Y)
        #   +ry rolls RightUpperArm INWARD (adduction toward side), -ry rolls LeftUpperArm INWARD
        #   +rz twists counter-clockwise looking from above (facing toward left -X)
        r_world = Euler((math.radians(rx_deg), math.radians(ry_deg), math.radians(rz_deg)), "XYZ").to_matrix()
        r_local = rest_rot_inv[bname] @ r_world @ rest_rot[bname]
        pb.rotation_quaternion = r_local.to_quaternion()
        pb.keyframe_insert(data_path="rotation_quaternion", frame=frame)

    def set_world_loc(bname: str, dx: float, dy: float, dz: float, frame: int) -> None:
        pb = arm_obj.pose.bones.get(bname)
        if not pb:
            return
        v_local = rest_rot_inv[bname] @ Vector((dx, dy, dz))
        pb.location = v_local
        pb.keyframe_insert(data_path="location", frame=frame)

    def reset_pose():
        for pb in arm_obj.pose.bones:
            pb.location = Vector((0.0, 0.0, 0.0))
            pb.rotation_quaternion = Quaternion((1.0, 0.0, 0.0, 0.0))
            pb.scale = Vector((1.0, 1.0, 1.0))

    arm_obj.animation_data_create()
    created_actions: list[str] = []

    def make_clip(name: str, n_frames: int, eval_fn) -> None:
        reset_pose()
        act = bpy.data.actions.new(name=name)
        act.use_fake_user = True
        arm_obj.animation_data.action = act
        for f in range(0, n_frames + 1):
            u = (f % n_frames) / float(n_frames) if f < n_frames else 1.0
            eval_fn(u, f + 1)
        # Push onto dedicated NLA track so glTF exports all clips cleanly
        track = arm_obj.animation_data.nla_tracks.new()
        track.name = name
        strip = track.strips.new(name, 1, act)
        strip.action_frame_start = 1
        strip.action_frame_end = n_frames + 1
        arm_obj.animation_data.action = None
        created_actions.append(name)

    # ---- 1. IDLE (90 frames @ 30fps = 3.0s graceful feminine breathing & subtle weight shift) ----
    def eval_idle(u: float, f: int):
        a = u * math.tau
        breath = math.sin(a)
        sway = math.sin(a * 0.5)
        set_world_loc("Hips", 0.008 * s * sway, 0.0, 0.004 * s * breath, f)
        set_world_rot("Hips", 0.0, 1.4 * sway, -1.5 * sway, f)
        set_world_rot("Spine", 0.5 * breath, -0.8 * sway, 1.2 * sway, f)
        set_world_rot("Chest", 1.2 * breath, -0.6 * sway, 0.8 * sway, f)
        set_world_rot("UpperChest", 0.8 * breath, 0.0, 0.5 * sway, f)
        set_world_rot("Neck", -0.6 * breath, 0.4 * sway, -1.0 * sway, f)
        set_world_rot("Head", -0.8 * breath, 0.8 * sway, 2.2 * math.sin(a + 0.6), f)
        # Relaxed arms lowered gracefully beside hips (hands visible from front, zero tucked-behind look!)
        set_world_rot("LeftShoulder", 0.0, -2.5, 0.0, f)
        set_world_rot("RightShoulder", 0.0, 2.5, 0.0, f)
        set_world_rot("LeftUpperArm", 5.0 + 1.0 * breath, -25.0 - 0.8 * breath, 3.0, f)
        set_world_rot("RightUpperArm", 5.0 + 1.0 * breath, 25.0 + 0.8 * breath, -3.0, f)
        set_world_rot("LeftLowerArm", 14.0 + 1.5 * breath, -2.0, -5.0, f)
        set_world_rot("RightLowerArm", 14.0 + 1.5 * breath, 2.0, 5.0, f)
        set_world_rot("LeftHand", 3.0, 0.0, 0.0, f)
        set_world_rot("RightHand", 3.0, 0.0, 0.0, f)
        # Grounded slightly poised legs
        set_world_rot("LeftUpperLeg", 1.5, 1.5, 2.0, f)
        set_world_rot("RightUpperLeg", -1.0, -1.5, -2.0, f)
        set_world_rot("LeftLowerLeg", -3.0, 0.0, 0.0, f)
        set_world_rot("RightLowerLeg", -1.5, 0.0, 0.0, f)
        set_world_rot("LeftFoot", 1.5, 0.0, 0.0, f)
        set_world_rot("RightFoot", 2.5, 0.0, 0.0, f)
        set_world_rot("Bust_L", 0.9 * breath, 0.0, 0.0, f)
        set_world_rot("Bust_R", 0.9 * breath, 0.0, 0.0, f)

    # ---- 2. WALK (30 frames @ 30fps = 1.0s confident feminine catwalk-campus stride) ----
    def eval_walk(u: float, f: int):
        a = u * math.tau
        s1 = math.sin(a)
        c1 = math.cos(a)
        bob = -math.cos(2.0 * a)  # 2x stride vertical bobbing (highest at mid-stance)
        set_world_loc("Hips", 0.018 * s * s1, 0.008 * s * math.sin(2.0 * a), 0.018 * s * bob - 0.012 * s, f)
        set_world_rot("Hips", -3.0, 3.2 * s1, -6.5 * s1, f)
        set_world_rot("Spine", -1.5, -1.5 * s1, 4.0 * s1, f)
        set_world_rot("Chest", -1.5, -1.8 * s1, 4.5 * s1, f)
        set_world_rot("UpperChest", -1.0, -0.8 * s1, 2.5 * s1, f)
        set_world_rot("Neck", 1.5, 0.5 * s1, -2.0 * s1, f)
        set_world_rot("Head", 2.0, 0.4 * s1, -2.5 * s1, f)

        # Arms lowered gracefully with natural opposite-phase swing
        set_world_rot("LeftShoulder", 0.0, -3.5, -2.0 * s1, f)
        set_world_rot("RightShoulder", 0.0, 3.5, 2.0 * s1, f)
        set_world_rot("LeftUpperArm", -20.0 * s1 - 2.0, -32.0, 5.0, f)
        set_world_rot("RightUpperArm", 20.0 * s1 - 2.0, 32.0, -5.0, f)
        set_world_rot("LeftLowerArm", 16.0 + max(0.0, -s1) * 18.0, 0.0, -6.0, f)
        set_world_rot("RightLowerArm", 16.0 + max(0.0, s1) * 18.0, 0.0, 6.0, f)

        # Legs: asymmetric flex + crisp swing-phase knee bend + heel-strike/toe-off ankle
        leg_fwd = {}
        for side, ph in [("Left", a), ("Right", a + math.pi)]:
            st = math.sin(ph)
            ct = math.cos(ph)
            hip_x = 26.0 * st + 4.0
            leg_fwd[side] = hip_x
            knee_bend = -max(0.0, -ct) * 44.0 - max(0.0, st) * 6.0 - 4.0
            foot_x = -12.0 * st + max(0.0, ct) * 12.0 - 4.0
            toe_x = max(0.0, -st) * 18.0
            inward = 2.2 if side == "Left" else -2.2
            set_world_rot(f"{side}UpperLeg", hip_x, inward, 0.0, f)
            set_world_rot(f"{side}LowerLeg", knee_bend, 0.0, 0.0, f)
            set_world_rot(f"{side}Foot", foot_x, 0.0, 0.0, f)
            set_world_rot(f"{side}Toes", toe_x, 0.0, 0.0, f)

        # Proactive skirt clearance so pleats flow cleanly over swinging thighs (zero clipping!)
        lf = max(0.0, leg_fwd["Left"] - 6.0) * 0.72
        rf = max(0.0, leg_fwd["Right"] - 6.0) * 0.72
        lb = max(0.0, -leg_fwd["Left"] - 6.0) * 0.65
        rb = max(0.0, -leg_fwd["Right"] - 6.0) * 0.65
        set_world_rot("Skirt_F_01", max(lf, rf) * 0.85, 0.0, 0.0, f)
        set_world_rot("Skirt_FL_01", lf, 0.0, 0.0, f)
        set_world_rot("Skirt_FR_01", rf, 0.0, 0.0, f)
        set_world_rot("Skirt_B_01", -max(lb, rb) * 0.75, 0.0, 0.0, f)
        set_world_rot("Skirt_BL_01", -lb, 0.0, 0.0, f)
        set_world_rot("Skirt_BR_01", -rb, 0.0, 0.0, f)

        set_world_rot("Bust_L", 2.2 * bob, 0.0, 0.0, f)
        set_world_rot("Bust_R", 2.2 * bob, 0.0, 0.0, f)

    # ---- 3. RUN (20 frames @ 30fps = 0.667s athletic dynamic sprint) ----
    def eval_run(u: float, f: int):
        a = u * math.tau
        s1 = math.sin(a)
        bob = -math.cos(2.0 * a)
        set_world_loc("Hips", 0.015 * s * s1, 0.014 * s * math.sin(2.0 * a), 0.036 * s * bob - 0.038 * s, f)
        set_world_rot("Hips", -8.0, 2.5 * s1, -9.0 * s1, f)
        set_world_rot("Spine", -4.5, -1.2 * s1, 5.5 * s1, f)
        set_world_rot("Chest", -4.5, -1.5 * s1, 6.5 * s1, f)
        set_world_rot("UpperChest", -3.0, -0.8 * s1, 3.5 * s1, f)
        set_world_rot("Neck", 5.0, 0.0, -2.5 * s1, f)
        set_world_rot("Head", 7.0, 0.0, -3.5 * s1, f)

        set_world_rot("LeftShoulder", 0.0, -3.5, -3.5 * s1, f)
        set_world_rot("RightShoulder", 0.0, 3.5, 3.5 * s1, f)
        set_world_rot("LeftUpperArm", -36.0 * s1 + 2.0, -26.0, 6.0, f)
        set_world_rot("RightUpperArm", 36.0 * s1 + 2.0, 26.0, -6.0, f)
        set_world_rot("LeftLowerArm", 58.0 + max(0.0, -s1) * 18.0, 0.0, -8.0, f)
        set_world_rot("RightLowerArm", 58.0 + max(0.0, s1) * 18.0, 0.0, 8.0, f)

        leg_fwd = {}
        for side, ph in [("Left", a), ("Right", a + math.pi)]:
            st = math.sin(ph)
            ct = math.cos(ph)
            hip_x = 42.0 * st + 8.0
            leg_fwd[side] = hip_x
            knee_bend = -max(0.0, -ct) * 80.0 - max(0.0, st) * 16.0 - 10.0
            foot_x = -16.0 * st - 6.0
            toe_x = max(0.0, -st) * 24.0
            inward = 1.8 if side == "Left" else -1.8
            set_world_rot(f"{side}UpperLeg", hip_x, inward, 0.0, f)
            set_world_rot(f"{side}LowerLeg", knee_bend, 0.0, 0.0, f)
            set_world_rot(f"{side}Foot", foot_x, 0.0, 0.0, f)
            set_world_rot(f"{side}Toes", toe_x, 0.0, 0.0, f)

        # Dynamic sprint skirt flare synced to thighs (SpringBoneSimulator3D adds flutter on top!)
        lf = max(0.0, leg_fwd["Left"] - 4.0) * 0.85
        rf = max(0.0, leg_fwd["Right"] - 4.0) * 0.85
        lb = max(0.0, -leg_fwd["Left"] - 4.0) * 0.78
        rb = max(0.0, -leg_fwd["Right"] - 4.0) * 0.78
        set_world_rot("Skirt_F_01", max(lf, rf) * 0.90, 0.0, 0.0, f)
        set_world_rot("Skirt_FL_01", lf, 0.0, 0.0, f)
        set_world_rot("Skirt_FR_01", rf, 0.0, 0.0, f)
        set_world_rot("Skirt_B_01", -max(lb, rb) * 0.82, 0.0, 0.0, f)
        set_world_rot("Skirt_BL_01", -lb, 0.0, 0.0, f)
        set_world_rot("Skirt_BR_01", -rb, 0.0, 0.0, f)

        set_world_rot("Bust_L", 4.0 * bob, 0.0, 0.0, f)
        set_world_rot("Bust_R", 4.0 * bob, 0.0, 0.0, f)

    # ---- 4. JUMP (18 frames athletic upward lift) ----
    def eval_jump(u: float, f: int):
        p = smoothstep01(u)
        set_world_loc("Hips", 0.0, 0.0, 0.03 * s * math.sin(p * math.pi), f)
        set_world_rot("Hips", -6.0, 0.0, 0.0, f)
        set_world_rot("Spine", -4.0, 0.0, 0.0, f)
        set_world_rot("Chest", -3.0, 0.0, 0.0, f)
        set_world_rot("Head", 5.0, 0.0, 0.0, f)
        set_world_rot("LeftUpperArm", 24.0 * p + 6.0, -24.0, 8.0, f)
        set_world_rot("RightUpperArm", 16.0 * p + 6.0, 24.0, -8.0, f)
        set_world_rot("LeftLowerArm", 48.0, 0.0, -8.0, f)
        set_world_rot("RightLowerArm", 42.0, 0.0, 8.0, f)
        set_world_rot("LeftUpperLeg", 44.0 * p + 12.0, 1.5, 0.0, f)
        set_world_rot("LeftLowerLeg", -68.0 * p - 18.0, 0.0, 0.0, f)
        set_world_rot("LeftFoot", -22.0, 0.0, 0.0, f)
        set_world_rot("RightUpperLeg", 14.0 * p - 8.0, -1.5, 0.0, f)
        set_world_rot("RightLowerLeg", -32.0 * p - 10.0, 0.0, 0.0, f)
        set_world_rot("RightFoot", -26.0, 0.0, 0.0, f)

    # ---- 5. FALL (20 frames poised mid-air loop) ----
    def eval_fall(u: float, f: int):
        a = u * math.tau
        flutter = math.sin(a)
        set_world_loc("Hips", 0.0, 0.0, 0.0, f)
        set_world_rot("Hips", -5.0, 0.0, 0.0, f)
        set_world_rot("Spine", -3.0, 0.0, 0.0, f)
        set_world_rot("Chest", -2.0, 0.0, 0.0, f)
        set_world_rot("Head", -4.0, 0.0, 0.0, f)
        set_world_rot("LeftUpperArm", 18.0 + 4.0 * flutter, -18.0, 8.0, f)
        set_world_rot("RightUpperArm", 18.0 - 4.0 * flutter, 18.0, -8.0, f)
        set_world_rot("LeftLowerArm", 36.0, 0.0, -6.0, f)
        set_world_rot("RightLowerArm", 36.0, 0.0, 6.0, f)
        set_world_rot("LeftUpperLeg", 30.0 + 3.0 * flutter, 1.5, 0.0, f)
        set_world_rot("LeftLowerLeg", -52.0, 0.0, 0.0, f)
        set_world_rot("LeftFoot", -16.0, 0.0, 0.0, f)
        set_world_rot("RightUpperLeg", 14.0 - 3.0 * flutter, -1.5, 0.0, f)
        set_world_rot("RightLowerLeg", -32.0, 0.0, 0.0, f)
        set_world_rot("RightFoot", -18.0, 0.0, 0.0, f)

    make_clip("Idle", 90, eval_idle)
    make_clip("Walk", 30, eval_walk)
    make_clip("Run", 20, eval_run)
    make_clip("Jump", 18, eval_jump)
    make_clip("Fall", 20, eval_fall)

    reset_pose()
    bpy.ops.object.mode_set(mode="OBJECT")
    log(f"Created & baked NLA animations: {created_actions}")
    return created_actions


# ---------------------------------------------------------------------------
# 9. Render Verification Shots (Symmetry Close-up + Walk/Run Deform Checks)
# ---------------------------------------------------------------------------
def render_verification_shots(arm_obj: bpy.types.Object, out_dir: str, h: float) -> None:
    os.makedirs(out_dir, exist_ok=True)
    s = h / 1.70
    scene = bpy.context.scene
    scene.render.engine = "BLENDER_EEVEE"
    scene.render.resolution_x = 900
    scene.render.resolution_y = 1200
    scene.render.image_settings.file_format = "PNG"
    scene.view_settings.view_transform = "AgX"
    scene.view_settings.look = "AgX - Medium High Contrast"

    world = bpy.data.worlds.new("VerifyWorld")
    scene.world = world
    bg = world.node_tree.nodes.get("Background")
    if bg:
        bg.inputs[0].default_value = (0.16, 0.17, 0.20, 1.0)
        bg.inputs[1].default_value = 0.90

    def point_at(o, tgt):
        o.rotation_euler = (Vector(tgt) - o.location).to_track_quat("-Z", "Y").to_euler()

    def add_light(name, loc, tgt, energy, sz, col):
        ld = bpy.data.lights.new(name, type="AREA")
        ld.energy = energy
        ld.color = col
        ld.shape = "RECTANGLE"
        ld.size = sz[0]
        ld.size_y = sz[1]
        lo = bpy.data.objects.new(name, ld)
        scene.collection.objects.link(lo)
        lo.location = loc
        point_at(lo, tgt)
        return lo

    # NOTE: character now faces +Y! Camera sits at +Y looking toward -Y!
    add_light("Key", (-1.8, 2.2, 2.2), (0, 0, 1.05 * s), 190, (1.5, 1.5), (1.0, 0.97, 0.94))
    add_light("Fill", (2.0, 1.8, 1.5), (0, 0, 1.0 * s), 85, (2.0, 2.0), (0.88, 0.94, 1.0))
    add_light("Rim", (-0.2, -2.2, 2.1), (0, 0, 1.15 * s), 140, (1.8, 1.2), (0.92, 0.96, 1.0))

    cam_d = bpy.data.cameras.new("VerifyCam")
    cam = bpy.data.objects.new("VerifyCam", cam_d)
    scene.collection.objects.link(cam)
    scene.camera = cam

    def set_pose_from_action(action_name: str | None, frame: int):
        # Mute all NLA tracks temporarily so only chosen action evaluates
        for tr in arm_obj.animation_data.nla_tracks:
            tr.mute = True
        if action_name:
            arm_obj.animation_data.action = bpy.data.actions[action_name]
            scene.frame_set(frame)
        else:
            arm_obj.animation_data.action = None
            for pb in arm_obj.pose.bones:
                pb.location = Vector((0, 0, 0))
                pb.rotation_quaternion = Quaternion((1, 0, 0, 0))
            bpy.context.view_layer.update()

    shots = [
        ("verify_01_face_symmetry.png", None, 1, (0.0, 0.78 * s, 1.54 * s), (0.0, 0.0, 1.525 * s), 88),
        ("verify_02_idle_front.png", "Idle", 15, (0.0, 3.05 * s, 0.90 * s), (0.0, 0.0, 0.88 * s), 65),
        ("verify_03_pose_walk.png", "Walk", 8, (-1.75 * s, 2.45 * s, 0.92 * s), (0.0, 0.0, 0.88 * s), 65),
        ("verify_04_pose_run.png", "Run", 6, (-1.85 * s, 2.35 * s, 0.92 * s), (0.0, 0.0, 0.88 * s), 65),
    ]
    for fname, act_name, frame, pos, tgt, lens in shots:
        set_pose_from_action(act_name, frame)
        cam_d.lens = lens
        cam.location = pos
        point_at(cam, tgt)
        scene.render.filepath = os.path.join(out_dir, fname)
        bpy.ops.render.render(write_still=True)
        log(f"Rendered {fname}")

    # Restore NLA tracks unmuted
    arm_obj.animation_data.action = None
    for tr in arm_obj.animation_data.nla_tracks:
        tr.mute = False


# ---------------------------------------------------------------------------
# 10. Main Orchestration
# ---------------------------------------------------------------------------
def export_glb(filepath: str, arm_obj: bpy.types.Object, mesh_objs: list[bpy.types.Object]) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(filepath)), exist_ok=True)
    bpy.ops.object.select_all(action="DESELECT")
    arm_obj.select_set(True)
    for obj in mesh_objs:
        obj.data.validate(verbose=False)
        obj.select_set(True)
    bpy.context.view_layer.objects.active = arm_obj
    bpy.ops.export_scene.gltf(
        filepath=filepath,
        export_format="GLB",
        use_selection=True,
        export_yup=True,
        export_apply=False,
        export_normals=True,
        export_tangents=True,
        export_texcoords=True,
        export_materials="EXPORT",
        export_image_format="AUTO",
        export_skins=True,
        export_all_influences=False,
        export_animations=True,
        export_nla_strips=True,
        export_nla_strips_merged_animation_name="Animation",
        export_frame_range=False,
        export_force_sampling=True,
        export_frame_step=1,
    )
    sz_mb = os.path.getsize(filepath) / (1024 * 1024)
    log(f"Exported {filepath} ({sz_mb:.2f} MB)")


def mesh_breakdown(mesh_objs: list[bpy.types.Object]) -> list[dict]:
    components = []
    for obj in mesh_objs:
        mesh = obj.data
        mesh.calc_loop_triangles()
        material = mesh.materials[0] if mesh.materials else None
        components.append({
            "name": obj.name,
            "material": material.name if material else None,
            "tris": len(mesh.loop_triangles),
            "verts": len(mesh.vertices),
        })
    return components


def decimate_components(mesh_objs, target_tris, height, cloth_names) -> list[bpy.types.Object]:
    # Clean double-sided cloth rendering (no SOLIDIFY doubling): use actual triangle counts directly!
    priority = {
        "Hero_Body_Skin": 1.30, "Hero_Hair": 1.05, "Hero_Outer_Jacket": 1.12,
        "Hero_Pleated_Skirt": 1.15, "Hero_Boots_Accessories": 0.95,
    }
    counts = np.array([part["tris"] for part in mesh_breakdown(mesh_objs)], dtype=np.float64)
    if float(counts.sum()) <= float(target_tris) * 1.12:
        return []
    density = np.array([priority.get(obj.name, 1.0) for obj in mesh_objs], dtype=np.float64)
    low, high = 0.0, 1.0 / float(density.min())
    for _ in range(20):
        scale = (low + high) * 0.5
        if counts @ np.minimum(1.0, density * scale) > target_tris:
            high = scale
        else:
            low = scale
    changed = []
    for obj, count, fraction in zip(mesh_objs, counts, np.minimum(1.0, density * high)):
        budget = min(int(count), max(32, math.ceil(count * fraction)))
        if budget < int(count) * 0.97:
            decimate_preserving_face(obj, int(budget), height, modular=True)
            changed.append(obj)
    return changed


def main() -> None:
    args = parse_args()
    t_start = time.time()

    if args.split_components:
        # Blender can execute --python without putting the script directory on sys.path.
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from modular_cloth_splitter import (
            CLOTH_NAMES, bake_cloth_thickness, bind_component, split_and_rig_modular_hero,
            stage_source_mask, sync_seam_boundary_weights,
        )

    mesh_obj = import_and_normalize(args.input, args.height)
    mat = mesh_obj.data.materials[0] if mesh_obj.data.materials else None
    pbr_imgs = find_pbr_images(mat)
    log(f"Found PBR images: { {k: f'{v.name}({v.size[0]}x{v.size[1]})' for k, v in pbr_imgs.items()} }")

    # Downsample 8K -> 4K desktop numpy arrays cleanly
    tex_desktop_arrays: dict[str, np.ndarray] = {}
    for key, img in pbr_imgs.items():
        arr = image_to_numpy(img)
        tex_desktop_arrays[key] = downsample_pow2(arr, args.tex_desktop)
        log(f"Prepared desktop {key}: {tex_desktop_arrays[key].shape}")

    # Surgical Eye Symmetry Fix (Geometry + 4K UV-to-UV Texture Mirror + Cornea Gloss Polish)
    apply_eye_symmetry_and_polish(mesh_obj, tex_desktop_arrays, args.height, args.fix_eye_symmetry)

    # Replace images in Blender with symmetrized 4K packed PNGs
    cs_map = {"albedo": "sRGB", "orm": "Non-Color", "normal": "Non-Color"}
    desktop_imgs: dict[str, bpy.types.Image] = {}
    for key, arr in tex_desktop_arrays.items():
        desktop_imgs[key] = replace_blender_image(
            pbr_imgs[key], arr, f"Hero_{key}_{args.tex_desktop}.png", cs_map[key]
        )

    # Preserve input-face labels through the staging decimation.
    if args.split_components and args.p3sam_dir:
        stage_source_mask(mesh_obj.data, args.p3sam_dir)
    decimate_preserving_face(mesh_obj, args.target_tris_desktop, args.height)

    # Rotate +Y forward in Blender (= -Z forward in Godot 4.7)
    orient_for_godot(mesh_obj)

    # Measure exact 3D anatomical landmarks & build AAA Standardized Armature (Humanoid + 10 Fingers + Physics)
    script_dir = str(Path(__file__).resolve().parent)
    if script_dir not in sys.path:
        sys.path.insert(0, script_dir)
    from aaa_rig_ik_fk import build_aaa_armature, build_ik_fk_animations, measure_anatomical_joints

    lm = measure_anatomical_joints(mesh_obj, args.height)
    arm_obj, bone_segments = build_aaa_armature(lm, args.has_ponytail, args.has_skirt, args.has_bust)
    cloth_surfaces = {}
    if args.split_components:
        albedo = tex_desktop_arrays.get("albedo")
        # Blender returns bottom-up pixels. Give the UV classifier a top-down atlas.
        mesh_objs = split_and_rig_modular_hero(
            mesh_obj, arm_obj, bone_segments, lm, args.has_ponytail, args.has_skirt,
            albedo[::-1] if albedo is not None else None, args.p3sam_dir,
        )
        for obj in decimate_components(mesh_objs, args.target_tris_desktop, args.height, CLOTH_NAMES):
            bind_component(obj, arm_obj, bone_segments, lm)
        for obj in mesh_objs:
            if obj.name in CLOTH_NAMES:
                cloth_surfaces[obj] = obj.data.copy()
                bake_cloth_thickness(obj)
    else:
        assign_region_weights(
            mesh_obj, arm_obj, bone_segments, lm, args.has_ponytail, args.has_skirt, tex_desktop_arrays.get("albedo")
        )
        mesh_objs = [mesh_obj]

    # Bake 5 AAA biomechanical IK/FK looping animations (ground-locked feet + clean elbow/wrist/finger chains)
    actions = build_ik_fk_animations(arm_obj, lm)

    # Export Desktop GLB (4K PBR, ~52k tris)
    export_glb(args.out_desktop, arm_obj, mesh_objs)
    desktop_components = mesh_breakdown(mesh_objs)

    # Render verification shots on the exact Desktop Hero rig & textures
    render_verification_shots(arm_obj, args.out_renders, args.height)

    # Produce lightweight WebGL 2 GLB (2K PBR, ~18k tris)
    if args.split_components:
        for obj, surface in cloth_surfaces.items():
            baked = obj.data
            obj.data = surface
            if baked.users == 0:
                bpy.data.meshes.remove(baked)
        decimated_web = decimate_components(mesh_objs, args.target_tris_web, args.height, CLOTH_NAMES)
        for obj in mesh_objs:
            bind_component(obj, arm_obj, bone_segments, lm)
            if obj in cloth_surfaces:
                bake_cloth_thickness(obj)
        if decimated_web:
            sync_seam_boundary_weights(mesh_objs)
    else:
        decimate_preserving_face(mesh_obj, args.target_tris_web, args.height)
    for key, arr in tex_desktop_arrays.items():
        web_arr = downsample_pow2(arr, args.tex_web)
        replace_blender_image(desktop_imgs[key], web_arr, f"Hero_{key}_{args.tex_web}.png", cs_map[key])
    export_glb(args.out_web, arm_obj, mesh_objs)
    web_components = mesh_breakdown(mesh_objs)

    # Write build metadata report
    report = {
        "input": args.input,
        "height_m": args.height,
        "eye_symmetry_fixed": args.fix_eye_symmetry,
        "desktop_glb": args.out_desktop,
        "desktop_tris": sum(part["tris"] for part in desktop_components),
        "desktop_verts": sum(part["verts"] for part in desktop_components),
        "desktop_tex": args.tex_desktop,
        "web_glb": args.out_web,
        "web_tris": sum(part["tris"] for part in web_components),
        "web_verts": sum(part["verts"] for part in web_components),
        "web_tex": args.tex_web,
        "components": {"desktop": desktop_components, "web": web_components},
        "bones": list(bone_segments.keys()),
        "animations": actions,
        "elapsed_sec": round(time.time() - t_start, 2),
    }
    report_path = os.path.join(args.out_renders, "hero_build_report.json")
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    log(f"ALL DONE in {report['elapsed_sec']}s! Report: {report_path}")


if __name__ == "__main__":
    main()
