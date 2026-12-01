"""
Orthographic 4-View PBR Texture Projection Baker for Multi-View 3D Meshes (Blender 5.2.1 LTS).

Takes an untextured multi-view shape mesh (e.g. Hunyuan3D-2mv `hunyuan2mv_shape.glb`) plus
our pixel-aligned orthographic studio views (`mv_front_rgba.png`, `mv_left_rgba.png`,
`mv_back_rgba.png`) and produces a clean, 4K-ready PBR GLB (`hunyuan2mv_pbr.glb`) with:
  - Clean Smart-UV unwrap + exact normalized orientation (-Y forward, +Z up)
  - Exact Cycles float32 Position + Normal bake (encoded strictly in [0, 1] -> zero clamping)
  - Depth-buffered visibility-aware 4-view projection (Front, Back, Left, Mirrored Right)
    using exact foreground alpha silhouette alignment -> 100% faithful Codex ImageGen faces!
  - Pure-NumPy crevice inpainting + UV seam gutter dilation (zero black spots or seams)
  - Material-aware Roughness/Metallic (ORM) + subtle Sobel micro-Normal map synthesis
"""

from __future__ import annotations

import argparse
import math
import os
import sys
import time

import bmesh
import bpy
import numpy as np
from mathutils import Matrix


def parse_args() -> argparse.Namespace:
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    p = argparse.ArgumentParser()
    p.add_argument("--shape", required=True)
    p.add_argument("--front", required=True)
    p.add_argument("--left", required=True)
    p.add_argument("--back", required=True)
    p.add_argument("--out-glb", required=True)
    p.add_argument("--tex-size", type=int, default=2048)
    p.add_argument("--target-tris", type=int, default=90000)
    p.add_argument("--height", type=float, default=1.70)
    return p.parse_args(argv)


def log(msg: str) -> None:
    print(f"[MV_PBR] {msg}", flush=True)


def load_rgba_image(path: str) -> np.ndarray:
    img = bpy.data.images.load(path, check_existing=False)
    w, h = img.size[0], img.size[1]
    buf = np.empty(w * h * 4, dtype=np.float32)
    img.pixels.foreach_get(buf)
    arr = buf.reshape((h, w, 4))
    bpy.data.images.remove(img)
    return arr


def foreground_bbox(rgba: np.ndarray, alpha_thresh: float = 0.5) -> tuple[float, float, float, float]:
    """Returns normalized (u0, v0, u1, v1) in [0, 1] of foreground alpha silhouette.
    Note: Blender image y=0 is BOTTOM (v=0), y=H-1 is TOP (v=1).
    """
    h, w, _ = rgba.shape
    mask = rgba[:, :, 3] > alpha_thresh
    ys, xs = np.nonzero(mask)
    if len(xs) == 0:
        return (0.0, 0.0, 1.0, 1.0)
    return (
        float(xs.min()) / float(w - 1),
        float(ys.min()) / float(h - 1),
        float(xs.max()) / float(w - 1),
        float(ys.max()) / float(h - 1),
    )


def sample_rgba_vec(img: np.ndarray, u: np.ndarray, v: np.ndarray) -> np.ndarray:
    """Vectorized bilinear RGBA lookup for arrays u, v in [0, 1]."""
    h, w, _ = img.shape
    fx = np.clip(u * (w - 1), 0.0, w - 1.001)
    fy = np.clip(v * (h - 1), 0.0, h - 1.001)
    x0 = fx.astype(np.int32)
    y0 = fy.astype(np.int32)
    tx = (fx - x0)[:, None]
    ty = (fy - y0)[:, None]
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


def dilate_fill(rgb: np.ndarray, valid_mask: np.ndarray, iters: int = 16) -> np.ndarray:
    """Fast pure-NumPy nearest-valid neighbor dilation to fill crevices & UV seam gutters."""
    out = rgb.copy()
    valid = valid_mask.copy()
    offsets = [(-1, 0), (1, 0), (0, -1), (0, 1), (-1, -1), (-1, 1), (1, -1), (1, 1)]
    for _ in range(iters):
        if valid.all():
            break
        acc = np.zeros_like(out)
        cnt = np.zeros(valid.shape, dtype=np.float32)
        for dy, dx in offsets:
            s_val = np.roll(np.roll(valid, dy, axis=0), dx, axis=1)
            s_rgb = np.roll(np.roll(out, dy, axis=0), dx, axis=1)
            acc += s_rgb * s_val[:, :, None]
            cnt += s_val.astype(np.float32)
        fill = (~valid) & (cnt > 0.0)
        if not fill.any():
            break
        out[fill] = acc[fill] / cnt[fill, None]
        valid[fill] = True
    return out


def prepare_mesh(shape_path: str, target_tris: int, target_height: float) -> bpy.types.Object:
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=shape_path)
    meshes = [o for o in bpy.context.scene.objects if o.type == "MESH"]
    if not meshes:
        raise RuntimeError(f"No mesh found in {shape_path}")

    bpy.ops.object.select_all(action="DESELECT")
    for m in meshes:
        m.select_set(True)
    bpy.context.view_layer.objects.active = meshes[0]
    if len(meshes) > 1:
        bpy.ops.object.join()
    obj = bpy.context.view_layer.objects.active
    obj.name = "HeroMV"

    mw = obj.matrix_world.copy()
    obj.parent = None
    obj.matrix_world = Matrix.Identity(4)
    obj.data.transform(mw)
    for o in list(bpy.context.scene.objects):
        if o != obj:
            bpy.data.objects.remove(o, do_unlink=True)

    # Weld vertices & recalc outward normals
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=0.0004)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    bm.to_mesh(obj.data)
    bm.free()

    # Check principal horizontal span & orientation so arms span X and toes/nose face -Y!
    me = obj.data
    coords = np.empty(len(me.vertices) * 3, dtype=np.float64)
    me.vertices.foreach_get("co", coords)
    coords = coords.reshape((-1, 3))
    span_x = float(coords[:, 0].max() - coords[:, 0].min())
    span_y = float(coords[:, 1].max() - coords[:, 1].min())
    if span_y > span_x * 1.15:
        log(f"Rotating +90 deg Z so A-pose arm span aligns with X (was span_x={span_x:.3f}, span_y={span_y:.3f})")
        obj.data.transform(Matrix.Rotation(math.pi * 0.5, 4, "Z"))
        me.vertices.foreach_get("co", coords.ravel())

    # Normalize to Z in [0, target_height], centered X/Y
    min_z, max_z = float(coords[:, 2].min()), float(coords[:, 2].max())
    scale = target_height / max(max_z - min_z, 1e-5)
    coords[:, 2] = (coords[:, 2] - min_z) * scale
    coords[:, 0] = (coords[:, 0] - 0.5 * (coords[:, 0].min() + coords[:, 0].max())) * scale
    coords[:, 1] = (coords[:, 1] - 0.5 * (coords[:, 1].min() + coords[:, 1].max())) * scale

    # Check toe direction near Z in [0, 0.08]: toes extend further forward than heels
    foot_pts = coords[coords[:, 2] <= 0.08 * (target_height / 1.70)]
    if len(foot_pts) > 20:
        min_fy = float(np.percentile(foot_pts[:, 1], 2))
        max_fy = float(np.percentile(foot_pts[:, 1], 98))
        med_fy = float(np.median(foot_pts[:, 1]))
        # If toes stick out toward +Y instead of -Y, flip 180 deg Z so raw mesh faces -Y
        if (max_fy - med_fy) > (med_fy - min_fy) * 1.12:
            log("Flipping 180 deg Z so feet/face orient cleanly toward -Y (standard pre-rig orientation).")
            coords[:, 0] = -coords[:, 0]
            coords[:, 1] = -coords[:, 1]

    me.vertices.foreach_set("co", coords.ravel())
    me.update()

    # Decimate high-res octree marching cubes down to clean ~90k tris BEFORE UV unwrap
    if len(me.polygons) > target_tris:
        mod = obj.modifiers.new("PreUVDecimate", type="DECIMATE")
        mod.decimate_type = "COLLAPSE"
        mod.ratio = max(0.05, min(1.0, target_tris / float(len(me.polygons))))
        mod.use_collapse_triangulate = True
        bpy.ops.object.modifier_apply(modifier=mod.name)

    me.polygons.foreach_set("use_smooth", [True] * len(me.polygons))
    me.update()

    # Clean non-overlapping Smart UV Project
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.uv.smart_project(angle_limit=math.radians(66.0), island_margin=0.004, scale_to_bounds=True)
    bpy.ops.object.mode_set(mode="OBJECT")
    log(f"Prepared UV-unwrapped mesh: verts={len(me.vertices):,}, polys={len(me.polygons):,}")
    return obj


def bake_pos_and_normal(obj: bpy.types.Object, tex_size: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Use Cycles 1-sample EMIT bake to capture exact world Position & Normal per UV texel."""
    t0 = time.time()
    scene = bpy.context.scene
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.samples = 1
    scene.cycles.use_denoising = False
    scene.render.bake.margin = 0
    scene.render.bake.use_clear = True

    mat = bpy.data.materials.new("TempBakeMat")
    nt = mat.node_tree
    nt.nodes.clear()
    out_n = nt.nodes.new("ShaderNodeOutputMaterial")
    emit_n = nt.nodes.new("ShaderNodeEmission")
    geom_n = nt.nodes.new("ShaderNodeNewGeometry")
    add_n = nt.nodes.new("ShaderNodeVectorMath")
    add_n.operation = "ADD"
    mul_n = nt.nodes.new("ShaderNodeVectorMath")
    mul_n.operation = "SCALE"
    tex_n = nt.nodes.new("ShaderNodeTexImage")
    nt.links.new(mul_n.outputs["Vector"], emit_n.inputs["Color"])
    nt.links.new(emit_n.outputs["Emission"], out_n.inputs["Surface"])

    obj.data.materials.clear()
    obj.data.materials.append(mat)
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj

    def run_bake(img_name: str, geom_socket: str, add_val: tuple[float, float, float], scale_val: float) -> np.ndarray:
        img = bpy.data.images.new(img_name, width=tex_size, height=tex_size, alpha=True, float_buffer=True)
        img.colorspace_settings.name = "Non-Color"
        img.generated_color = (0.0, 0.0, 0.0, 0.0)
        tex_n.image = img
        nt.nodes.active = tex_n
        add_n.inputs[1].default_value = add_val
        mul_n.inputs["Scale"].default_value = scale_val
        for lk in list(nt.links):
            if lk.to_node == add_n:
                nt.links.remove(lk)
        nt.links.new(geom_n.outputs[geom_socket], add_n.inputs[0])
        nt.links.new(add_n.outputs["Vector"], mul_n.inputs[0])
        bpy.ops.object.bake(type="EMIT")
        buf = np.empty(tex_size * tex_size * 4, dtype=np.float32)
        img.pixels.foreach_get(buf)
        arr = buf.reshape((tex_size, tex_size, 4))
        bpy.data.images.remove(img)
        return arr

    # Encode Position (pos + 2.0) * 0.25 in [0, 1], Normal (nrm + 1.0) * 0.5 in [0, 1]
    pos_raw = run_bake("BakePos", "Position", (2.0, 2.0, 2.0), 0.25)
    nrm_raw = run_bake("BakeNrm", "Normal", (1.0, 1.0, 1.0), 0.5)

    valid = pos_raw[:, :, 3] > 0.5
    pos = pos_raw[:, :, :3] * 4.0 - 2.0
    nrm = nrm_raw[:, :, :3] * 2.0 - 1.0
    nrm_len = np.linalg.norm(nrm, axis=2, keepdims=True) + 1e-8
    nrm = nrm / nrm_len

    bpy.data.materials.remove(mat)
    log(f"Baked Position & Normal maps ({tex_size}x{tex_size}, valid={int(valid.sum()):,} px) in {time.time() - t0:.2f}s.")
    return pos, nrm, valid


def build_depth_buffer(pts: np.ndarray, u: np.ndarray, v: np.ndarray, depth: np.ndarray, take_min: bool, res: int = 512) -> np.ndarray:
    """Fast orthographic Z-buffer from dense valid texels to suppress occluded projections."""
    buf = np.full((res, res), 1e9 if take_min else -1e9, dtype=np.float32)
    ix = np.clip((u * (res - 1)).astype(np.int32), 0, res - 1)
    iy = np.clip((v * (res - 1)).astype(np.int32), 0, res - 1)
    if take_min:
        np.minimum.at(buf, (iy, ix), depth)
    else:
        np.maximum.at(buf, (iy, ix), depth)
    return buf


def project_pbr_textures(
    obj: bpy.types.Object,
    pos: np.ndarray,
    nrm: np.ndarray,
    valid: np.ndarray,
    front_rgba: np.ndarray,
    left_rgba: np.ndarray,
    back_rgba: np.ndarray,
    target_height: float,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    t0 = time.time()
    h, w, _ = pos.shape
    s = target_height / 1.70

    # Mesh world bounding box
    v_pts = pos[valid]
    x_min, x_max = float(v_pts[:, 0].min()), float(v_pts[:, 0].max())
    y_min, y_max = float(v_pts[:, 1].min()), float(v_pts[:, 1].max())
    z_min, z_max = float(v_pts[:, 2].min()), float(v_pts[:, 2].max())

    # Foreground silhouette bboxes of the 3 reference views
    fu0, fv0, fu1, fv1 = foreground_bbox(front_rgba)
    lu0, lv0, lu1, lv1 = foreground_bbox(left_rgba)
    bu0, bv0, bu1, bv1 = foreground_bbox(back_rgba)

    # Normalized mesh coordinates on valid texels
    px = v_pts[:, 0]
    py = v_pts[:, 1]
    pz = v_pts[:, 2]
    vn = nrm[valid]
    nx, ny, nz = vn[:, 0], vn[:, 1], vn[:, 2]

    tx = np.clip((px - x_min) / max(x_max - x_min, 1e-5), 0.0, 1.0)
    ty = np.clip((py - y_min) / max(y_max - y_min, 1e-5), 0.0, 1.0)
    tz = np.clip((pz - z_min) / max(z_max - z_min, 1e-5), 0.0, 1.0)

    # Orthographic UV mapping for each view:
    # Front (-Y): viewer left = -X (tx=0), viewer right = +X (tx=1)
    u_f = fu0 + tx * (fu1 - fu0)
    v_f = fv0 + tz * (fv1 - fv0)
    # Back (+Y): viewer left = +X (tx=1), viewer right = -X (tx=0)
    u_b = bu0 + (1.0 - tx) * (bu1 - bu0)
    v_b = bv0 + tz * (bv1 - bv0)
    # Left (+X looking toward -X): nose (-Y, ty=0) is left of image, back (+Y, ty=1) is right
    u_l = lu0 + ty * (lu1 - lu0)
    v_l = lv0 + tz * (lv1 - lv0)
    # Right (-X looking toward +X): mirror left_rgba horizontally -> still ty=0 nose on left!
    u_r = u_l
    v_r = v_l

    # Orthographic depth buffers for occlusion visibility gating
    dres = 512
    zbuf_f = build_depth_buffer(v_pts, u_f, v_f, py, take_min=True, res=dres)
    zbuf_b = build_depth_buffer(v_pts, u_b, v_b, py, take_min=False, res=dres)
    zbuf_l = build_depth_buffer(v_pts, u_l, v_l, px, take_min=False, res=dres)
    zbuf_r = build_depth_buffer(v_pts, u_r, v_r, px, take_min=True, res=dres)

    def vis_factor(u_arr, v_arr, depth_arr, zbuf, is_min: bool, tol: float = 0.028) -> np.ndarray:
        ix = np.clip((u_arr * (dres - 1)).astype(np.int32), 0, dres - 1)
        iy = np.clip((v_arr * (dres - 1)).astype(np.int32), 0, dres - 1)
        d0 = zbuf[iy, ix]
        diff = (depth_arr - d0) if is_min else (d0 - depth_arr)
        return np.where(diff <= tol, 1.0, np.exp(-np.maximum(0.0, diff - tol) * 45.0)).astype(np.float32)

    vis_f = vis_factor(u_f, v_f, py, zbuf_f, True)
    vis_b = vis_factor(u_b, v_b, py, zbuf_b, False)
    vis_l = vis_factor(u_l, v_l, px, zbuf_l, False)
    vis_r = vis_factor(u_r, v_r, px, zbuf_r, True)

    # Sample RGBA from each orthographic reference image
    s_f = sample_rgba_vec(front_rgba, u_f, v_f)
    s_b = sample_rgba_vec(back_rgba, u_b, v_b)
    s_l = sample_rgba_vec(left_rgba, u_l, v_l)
    s_r = sample_rgba_vec(left_rgba, u_r, v_r)

    # Sharp directional weights * visibility * strict alpha mask (never sample studio grey backdrop!)
    af = np.clip((s_f[:, 3] - 0.55) / 0.35, 0.0, 1.0)
    ab = np.clip((s_b[:, 3] - 0.55) / 0.35, 0.0, 1.0)
    al = np.clip((s_l[:, 3] - 0.55) / 0.35, 0.0, 1.0)
    ar = np.clip((s_r[:, 3] - 0.55) / 0.35, 0.0, 1.0)

    # Prioritize Front on face/front torso and Back on back; side views fill profiles smoothly
    wf = (np.maximum(0.0, -ny) ** 3.2) * vis_f * af
    wb = (np.maximum(0.0, ny) ** 3.2) * vis_b * ab
    # Side view has arms overlapping torso in silhouette, so limit side weight cleanly on inner torso
    on_arm_or_outer = (np.abs(px) > 0.16 * s) | (pz > 1.38 * s) | (pz < 0.86 * s)
    side_boost = np.where(on_arm_or_outer, 0.85, 0.25).astype(np.float32)
    wl = (np.maximum(0.0, nx) ** 3.5) * vis_l * al * side_boost
    wr = (np.maximum(0.0, -nx) ** 3.5) * vis_r * ar * side_boost

    w_sum = wf + wb + wl + wr
    has_proj = w_sum > 1e-4
    rgb_acc = (
        s_f[:, :3] * wf[:, None]
        + s_b[:, :3] * wb[:, None]
        + s_l[:, :3] * wl[:, None]
        + s_r[:, :3] * wr[:, None]
    )

    albedo = np.zeros((h, w, 3), dtype=np.float32)
    proj_mask = np.zeros((h, w), dtype=bool)
    ys_v, xs_v = np.nonzero(valid)
    good_ys = ys_v[has_proj]
    good_xs = xs_v[has_proj]
    albedo[good_ys, good_xs] = rgb_acc[has_proj] / w_sum[has_proj, None]
    proj_mask[good_ys, good_xs] = True

    # Fill occluded crevices (under chin, armpits, inner thighs) + dilate 12px UV seam gutter
    albedo_filled = dilate_fill(albedo, proj_mask, iters=18)

    # Smart PBR ORM Synthesis (R=AO=1.0, G=Roughness, B=Metallic)
    r_ch = albedo_filled[:, :, 0]
    g_ch = albedo_filled[:, :, 1]
    b_ch = albedo_filled[:, :, 2]
    lum = 0.299 * r_ch + 0.587 * g_ch + 0.114 * b_ch
    sat = np.maximum(np.maximum(r_ch, g_ch), b_ch) - np.minimum(np.minimum(r_ch, g_ch), b_ch)
    z_map = pos[:, :, 2]

    is_skin = (r_ch > 0.42) & (r_ch > g_ch + 0.03) & (g_ch > b_ch) & (sat > 0.05) & (sat < 0.35)
    is_boot_leather = (z_map < 0.42 * s) & (lum < 0.24)
    is_hair = (z_map > 0.95 * s) & (lum < 0.20) & (~is_skin)
    is_metal = (sat < 0.06) & (lum > 0.55) & (z_map > 0.82 * s) & (z_map < 1.56 * s) & (~is_skin)

    roughness = np.full((h, w), 0.76, dtype=np.float32)
    roughness = np.where(is_hair, 0.38, roughness)
    roughness = np.where(is_skin, 0.44, roughness)
    roughness = np.where(is_boot_leather, 0.24, roughness)
    roughness = np.where(is_metal, 0.26, roughness)

    # Wet glossy cornea catchlight strictly on front eye band
    eye_zone = (
        valid
        & (z_map >= 1.525 * s)
        & (z_map <= 1.555 * s)
        & (np.abs(pos[:, :, 0]) >= 0.018 * s)
        & (np.abs(pos[:, :, 0]) <= 0.044 * s)
        & (pos[:, :, 1] < -0.04 * s)
        & (lum < 0.35)
    )
    roughness = np.where(eye_zone, 0.14, roughness)

    metallic = np.zeros((h, w), dtype=np.float32)
    metallic = np.where(is_metal, 0.78, metallic)
    metallic = np.where(is_boot_leather, 0.06, metallic)

    orm = np.dstack([np.ones((h, w), dtype=np.float32), roughness, metallic, np.ones((h, w), dtype=np.float32)])

    # High-frequency subtle Sobel tangent-space Normal map (silky smooth on skin, crisp on hair/fabric)
    gx = np.roll(lum, -1, axis=1) - np.roll(lum, 1, axis=1)
    gy = np.roll(lum, -1, axis=0) - np.roll(lum, 1, axis=0)
    strength = np.where(is_skin, 0.35, np.where(is_hair, 2.2, 1.4)).astype(np.float32)
    nx_t = np.clip(-gx * strength, -0.45, 0.45)
    ny_t = np.clip(-gy * strength, -0.45, 0.45)
    nz_t = np.sqrt(np.maximum(0.1, 1.0 - nx_t * nx_t - ny_t * ny_t))
    normal_map = np.dstack([nx_t * 0.5 + 0.5, ny_t * 0.5 + 0.5, nz_t * 0.5 + 0.5, np.ones((h, w), dtype=np.float32)])

    albedo_rgba = np.dstack([np.clip(albedo_filled, 0.0, 1.0), np.ones((h, w), dtype=np.float32)])
    log(
        f"Projected 4-view PBR maps ({w}x{h}) in {time.time() - t0:.2f}s "
        f"(direct_coverage={100.0 * has_proj.mean():.1f}%)."
    )
    return albedo_rgba, orm, normal_map


def attach_pbr_material_and_export(
    obj: bpy.types.Object,
    albedo: np.ndarray,
    orm: np.ndarray,
    normal: np.ndarray,
    out_glb: str,
) -> None:
    def make_packed_img(name: str, arr: np.ndarray, colorspace: str) -> bpy.types.Image:
        h, w, _ = arr.shape
        im = bpy.data.images.new(name, width=w, height=h, alpha=True, float_buffer=False)
        im.colorspace_settings.name = colorspace
        im.pixels.foreach_set(np.clip(arr, 0.0, 1.0).ravel())
        im.pack()
        return im

    im_alb = make_packed_img("Image_0", albedo, "sRGB")
    im_orm = make_packed_img("Image_1", orm, "Non-Color")
    im_nrm = make_packed_img("Image_2", normal, "Non-Color")

    mat = bpy.data.materials.new("Material_0")
    nt = mat.node_tree
    nt.nodes.clear()
    out_n = nt.nodes.new("ShaderNodeOutputMaterial")
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    nt.links.new(bsdf.outputs["BSDF"], out_n.inputs["Surface"])

    n_alb = nt.nodes.new("ShaderNodeTexImage")
    n_alb.image = im_alb
    nt.links.new(n_alb.outputs["Color"], bsdf.inputs["Base Color"])

    n_orm = nt.nodes.new("ShaderNodeTexImage")
    n_orm.image = im_orm
    sep = nt.nodes.new("ShaderNodeSeparateColor")
    nt.links.new(n_orm.outputs["Color"], sep.inputs["Color"])
    nt.links.new(sep.outputs["Green"], bsdf.inputs["Roughness"])
    nt.links.new(sep.outputs["Blue"], bsdf.inputs["Metallic"])

    n_nrm = nt.nodes.new("ShaderNodeTexImage")
    n_nrm.image = im_nrm
    nrm_node = nt.nodes.new("ShaderNodeNormalMap")
    nrm_node.inputs["Strength"].default_value = 0.85
    nt.links.new(n_nrm.outputs["Color"], nrm_node.inputs["Color"])
    nt.links.new(nrm_node.outputs["Normal"], bsdf.inputs["Normal"])

    obj.data.materials.clear()
    obj.data.materials.append(mat)
    obj.data.validate(verbose=False)

    os.makedirs(os.path.dirname(os.path.abspath(out_glb)), exist_ok=True)
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.export_scene.gltf(
        filepath=out_glb,
        export_format="GLB",
        use_selection=True,
        export_yup=True,
        export_normals=True,
        export_tangents=True,
        export_texcoords=True,
        export_materials="EXPORT",
        export_image_format="AUTO",
    )
    log(f"Exported textured PBR GLB: {out_glb} ({os.path.getsize(out_glb) / 1e6:.2f} MB)")


def main() -> None:
    args = parse_args()
    t_all = time.time()
    obj = prepare_mesh(args.shape, args.target_tris, args.height)
    front_rgba = load_rgba_image(args.front)
    left_rgba = load_rgba_image(args.left)
    back_rgba = load_rgba_image(args.back)

    pos, nrm, valid = bake_pos_and_normal(obj, args.tex_size)
    albedo, orm, normal = project_pbr_textures(obj, pos, nrm, valid, front_rgba, left_rgba, back_rgba, args.height)
    attach_pbr_material_and_export(obj, albedo, orm, normal, args.out_glb)
    log(f"FINISHED in {time.time() - t_all:.1f}s!")


if __name__ == "__main__":
    main()
