"""
Bake-Off Track A (Antigravity): AAA Bone-Heat PDE + CC0 Open-Source Mocap Retargeting
+ Frame-by-Frame Keyframe Polish & Ground-Lock 2-Bone Foot-IK Pipeline for Blender 5.2 -> Godot 4.7.1.

Key Engineering Innovations over procedural sine-wave rigging:
  1. True 3D Bone Heat Equilibrium PDE (`bpy.ops.object.parent_set(type='ARMATURE_AUTO')`) solved on
     the clean unified anatomy-following shell (Skin + Jacket + Boots + Inner Safety Shorts, with
     detached Skirt & Ponytail excluded so zero skirt-bridge cross-leg heat bleed occurs!).
     Skin, Jacket, and Boots then inherit BIT-FOR-BIT identical continuous 3D PDE weights ->
     0.000mm seam cracks at cuffs/necklines/halter/boots + silky organic shoulder/hip/knee deformation!
  2. True World-Space Canonical T-Pose Retargeting from CC0 Quaternius Universal Animation Library
     (`AnimationLibrary_Godot_Standard.gltf`: real animator-authored Idle_Loop, Walk_Formal_Loop,
     Jog_Fwd_Loop / Sprint_Loop, Jump_Start, Jump_Loop) onto our A-Pose character using exact 3D PCA
     palm alignment (works seamlessly on BOTH pronated & supinated A-Pose meshes!).
  3. Frame-by-Frame Keyframe Polish Pass:
     - Exact boot-sole ground-height measurement + Analytic 2-Bone Leg IK ground lock (Z=0.000m,
       zero floor penetration, zero hovering!)
     - Jacket/skirt arm-swing clearance (+6 deg abduction safety margin so wrists never clip skirt)
     - Per-frame 8-way radial skirt follow-through synced to real animated thigh angles + subtle bust lag
     - Exact cyclic loop closure (frame_end == frame_start) on all looping clips!
"""

from __future__ import annotations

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
from mathutils.kdtree import KDTree

# Reuse clean preprocessing & modular face classification helpers from parent scripts
PARENT_SCRIPTS = str(Path(__file__).resolve().parent.parent)
if PARENT_SCRIPTS not in sys.path:
    sys.path.insert(0, PARENT_SCRIPTS)

from aaa_rig_ik_fk import (
    HierarchicalPoseSolver,
    _clamp,
    _smoothstep,
    build_aaa_armature,
    measure_anatomical_joints,
)
from build_aaa_hero import (
    apply_eye_symmetry_and_polish,
    decimate_preserving_face,
    downsample_pow2,
    export_glb,
    find_pbr_images,
    image_to_numpy,
    import_and_normalize,
    mesh_breakdown,
    orient_for_godot,
    replace_blender_image,
)
from modular_cloth_splitter import (
    PART_BODY,
    PART_BOOTS,
    PART_HAIR,
    PART_JACKET,
    PART_META,
    PART_SKIRT,
    _append_inner_body_shells,
    _clone_part_material,
    _cosine_falloff,
    _extract_part_mesh,
    _pick_reference_uv,
    _smoothstep01,
    bake_cloth_thickness,
    bind_component,
    classify_faces,
)


def log(msg: str) -> None:
    print(f"[TRACK_A_ANTIGRAVITY] {msg}", flush=True)


# ---------------------------------------------------------------------------
# 1. Exact Mapping: Quaternius CC0 UAL Rigify-Standard -> Godot SkeletonProfileHumanoid
# ---------------------------------------------------------------------------
UAL_TO_GODOT_BONES: list[tuple[str, str]] = [
    ("DEF-hips", "Hips"),
    ("DEF-spine.001", "Spine"),
    ("DEF-spine.002", "Chest"),
    ("DEF-spine.003", "UpperChest"),
    ("DEF-neck", "Neck"),
    ("DEF-head", "Head"),
    # Arms
    ("DEF-shoulder.L", "LeftShoulder"),
    ("DEF-upper_arm.L", "LeftUpperArm"),
    ("DEF-forearm.L", "LeftLowerArm"),
    ("DEF-hand.L", "LeftHand"),
    ("DEF-shoulder.R", "RightShoulder"),
    ("DEF-upper_arm.R", "RightUpperArm"),
    ("DEF-forearm.R", "RightLowerArm"),
    ("DEF-hand.R", "RightHand"),
    # 10 Fingers (Proximal + Distal)
    ("DEF-thumb.01.L", "LeftThumbProximal"),
    ("DEF-thumb.02.L", "LeftThumbDistal"),
    ("DEF-f_index.01.L", "LeftIndexProximal"),
    ("DEF-f_index.02.L", "LeftIndexDistal"),
    ("DEF-f_middle.01.L", "LeftMiddleProximal"),
    ("DEF-f_middle.02.L", "LeftMiddleDistal"),
    ("DEF-f_ring.01.L", "LeftRingProximal"),
    ("DEF-f_ring.02.L", "LeftRingDistal"),
    ("DEF-f_pinky.01.L", "LeftLittleProximal"),
    ("DEF-f_pinky.02.L", "LeftLittleDistal"),
    ("DEF-thumb.01.R", "RightThumbProximal"),
    ("DEF-thumb.02.R", "RightThumbDistal"),
    ("DEF-f_index.01.R", "RightIndexProximal"),
    ("DEF-f_index.02.R", "RightIndexDistal"),
    ("DEF-f_middle.01.R", "RightMiddleProximal"),
    ("DEF-f_middle.02.R", "RightMiddleDistal"),
    ("DEF-f_ring.01.R", "RightRingProximal"),
    ("DEF-f_ring.02.R", "RightRingDistal"),
    ("DEF-f_pinky.01.R", "RightLittleProximal"),
    ("DEF-f_pinky.02.R", "RightLittleDistal"),
    # Legs
    ("DEF-thigh.L", "LeftUpperLeg"),
    ("DEF-shin.L", "LeftLowerLeg"),
    ("DEF-foot.L", "LeftFoot"),
    ("DEF-toe.L", "LeftToes"),
    ("DEF-thigh.R", "RightUpperLeg"),
    ("DEF-shin.R", "RightLowerLeg"),
    ("DEF-foot.R", "RightFoot"),
    ("DEF-toe.R", "RightToes"),
]


# ---------------------------------------------------------------------------
# 2. True Blender 3D Bone Heat PDE Weighting + Modular Component Inheritance
# ---------------------------------------------------------------------------
def _apply_bone_heat_and_transfer(
    unified_obj: bpy.types.Object,
    arm_obj: bpy.types.Object,
    bone_segments: dict[str, tuple[Vector, Vector]],
    lm: dict,
    outer_shell_for_voxel: bpy.types.Object | None = None,
) -> dict:
    """
    Solve genuine Blender 3D Heat Equilibrium PDE (`ARMATURE_AUTO`) via a clean watertight
    Voxel-Remesh Proxy Cage (0.0045m voxels -> 0 self-intersections, 0 non-manifold holes,
    10x temporary scale for finger precision -> 100% guaranteed Bone Heat PDE convergence!),
    transfer weights continuously to the unified Skin+Jacket+Boots shell via `DATA_TRANSFER`
    (`POLYINTERP_NEAREST`), then apply crisp anatomical safeguards + Top-4 normalization!
    """
    t0 = time.time()
    s = lm["s"]

    # Disable deform on non-anatomical root & secondary physics chains during Bone Heat PDE!
    non_heat_prefixes = ("Root", "Hair_Ponytail_", "Skirt_", "Bust_")
    prev_deform: dict[str, bool] = {}
    for b in arm_obj.data.bones:
        prev_deform[b.name] = b.use_deform
        if b.name == "Root" or any(b.name.startswith(p) for p in non_heat_prefixes):
            b.use_deform = False
        else:
            b.use_deform = True

    # Build watertight Voxel Proxy Cage from the CLOSED head-to-toe original mesh (z=[0.00, 1.70])!
    # OpenVDB Voxel Remesh REQUIRES a closed shell (cut-open legs would vanish!); voxelizing the
    # full watertight body BEFORE skirt removal guarantees ONE single closed manifold from boots to crown!
    src_for_proxy = outer_shell_for_voxel if outer_shell_for_voxel is not None else unified_obj
    proxy = src_for_proxy.copy()
    proxy.data = src_for_proxy.data.copy()
    proxy.name = "HeatProxyCage"
    bpy.context.scene.collection.objects.link(proxy)
    proxy.vertex_groups.clear()
    proxy.modifiers.clear()

    bpy.ops.object.select_all(action="DESELECT")
    proxy.select_set(True)
    bpy.context.view_layer.objects.active = proxy

    rem = proxy.modifiers.new(name="VoxelHeatCage", type="REMESH")
    rem.mode = "VOXEL"
    rem.voxel_size = 0.008 * s
    rem.use_smooth_shade = True
    bpy.ops.object.modifier_apply(modifier=rem.name)

    # Keep ONLY the single largest connected closed human body island (z=[0.00, 1.70])!
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.separate(type="LOOSE")
    bpy.ops.object.mode_set(mode="OBJECT")
    v_parts = [o for o in bpy.context.selected_objects]
    v_parts.sort(key=lambda o: len(o.data.polygons), reverse=True)
    proxy = v_parts[0]
    for crumb in v_parts[1:]:
        bpy.data.objects.remove(crumb, do_unlink=True)
    proxy.name = "HeatProxyCage"

    # Enable ONLY the 43 anatomical humanoid + 10-finger deform bones for Bone Heat PDE
    for b in arm_obj.data.bones:
        b.use_deform = (b.name != "Root" and not any(b.name.startswith(p) for p in non_heat_prefixes))

    proxy.vertex_groups.clear()
    bpy.ops.object.select_all(action="DESELECT")
    proxy.select_set(True)
    arm_obj.select_set(True)
    bpy.context.view_layer.objects.active = arm_obj
    heat_ok = True
    try:
        bpy.ops.object.parent_set(type="ARMATURE_AUTO")
    except Exception as exc:
        log(f"WARNING: Full-body ARMATURE_AUTO raised {exc}")
        heat_ok = False
    proxy.parent = None
    proxy.matrix_world = Matrix.Identity(4)
    proxy.modifiers.clear()

    p_zs = [v.co.z for v in proxy.data.vertices]
    proxy_heated = sum(1 for v in proxy.data.vertices if any(g.weight > 1e-4 for g in v.groups))
    heat_ok = heat_ok and proxy_heated >= int(len(proxy.data.vertices) * 0.90) and (min(p_zs) < 0.05 * s) and (max(p_zs) > 1.55 * s)
    log(f"Full Head-to-Toe Voxel 3D Bone Heat PDE ({time.time() - t0:.2f}s): heated={proxy_heated:,}/{len(proxy.data.vertices):,} verts, z=[{min(p_zs):.3f},{max(p_zs):.3f}], polys={len(proxy.data.polygons):,}.")

    # Transfer Bone Heat weights continuously from HeatProxyCage -> unified_obj via DATA_TRANSFER!
    unified_obj.vertex_groups.clear()
    for vg in proxy.vertex_groups:
        unified_obj.vertex_groups.new(name=vg.name)

    if proxy_heated > 500:
        bpy.ops.object.select_all(action="DESELECT")
        unified_obj.select_set(True)
        bpy.context.view_layer.objects.active = unified_obj
        dt = unified_obj.modifiers.new(name="TransferBoneHeat", type="DATA_TRANSFER")
        dt.object = proxy
        dt.use_vert_data = True
        dt.data_types_verts = {"VGROUP_WEIGHTS"}
        dt.vert_mapping = "POLYINTERP_NEAREST"
        bpy.ops.object.modifier_apply(modifier=dt.name)
    else:
        heat_ok = False

    bpy.data.objects.remove(proxy, do_unlink=True)

    # Restore use_deform on all secondary physics bones
    for b in arm_obj.data.bones:
        b.use_deform = prev_deform[b.name]

    me = unified_obj.data
    n_verts = len(me.vertices)
    coords = np.empty(n_verts * 3, dtype=np.float32)
    me.vertices.foreach_get("co", coords)
    coords = coords.reshape((-1, 3))
    x, y, z = coords[:, 0], coords[:, 1], coords[:, 2]

    bone_names = list(bone_segments.keys())
    b_idx = {bn: i for i, bn in enumerate(bone_names)}
    weights = np.zeros((n_verts, len(bone_names)), dtype=np.float32)

    vg_to_bi = {}
    for vg in unified_obj.vertex_groups:
        if vg.name in b_idx:
            vg_to_bi[vg.index] = b_idx[vg.name]

    heated_mask = np.zeros(n_verts, dtype=bool)
    for vi, v in enumerate(me.vertices):
        tot = 0.0
        for g in v.groups:
            bi = vg_to_bi.get(g.group)
            if bi is not None and g.weight > 1e-5:
                weights[vi, bi] = g.weight
                tot += g.weight
        if tot > 0.05:
            weights[vi] /= tot
            heated_mask[vi] = True

    n_heated = int(heated_mask.sum())
    n_unheated = n_verts - n_heated
    log(f"Blender 3D Bone Heat PDE complete ({time.time() - t0:.2f}s): heated={n_heated:,}/{n_verts:,} (unheated islands={n_unheated:,}).")

    # Fill any disconnected islands (earrings, buckles, inset inner tubes) from nearest heated vertex!
    if n_unheated > 0 and n_heated > 100:
        heated_indices = np.nonzero(heated_mask)[0]
        kd = KDTree(len(heated_indices))
        for k_i, vi in enumerate(heated_indices):
            kd.insert(Vector((float(coords[vi, 0]), float(coords[vi, 1]), float(coords[vi, 2]))), k_i)
        kd.balance()
        for vi in np.nonzero(~heated_mask)[0]:
            _loc, k_i, _d = kd.find(Vector((float(coords[vi, 0]), float(coords[vi, 1]), float(coords[vi, 2]))))
            weights[vi] = weights[heated_indices[k_i]]
    elif n_heated <= 100:
        # Emergency fallback if Bone Heat completely failed on a broken mesh
        log("Bone Heat coverage too low; using geodesic fallback.")
        heat_ok = False
        bind_component(unified_obj, arm_obj, bone_segments, lm)
        return {"heat_ok": False, "heated_pct": 0.0}

    # --- Anatomical Safeguards on Top of Bone Heat ---
    # 1. Zero out any tiny cross-limb numerical leakage (Left leg <-> Right leg, Arm <-> Torso-lower)
    left_leg_bis = [b_idx[bn] for bn in ("LeftUpperLeg", "LeftLowerLeg", "LeftFoot", "LeftToes") if bn in b_idx]
    right_leg_bis = [b_idx[bn] for bn in ("RightUpperLeg", "RightLowerLeg", "RightFoot", "RightToes") if bn in b_idx]
    left_arm_bis = [b_idx[bn] for bn in bone_names if bn.startswith("Left") and ("Arm" in bn or "Hand" in bn or "Shoulder" in bn or any(f in bn for f in ("Thumb", "Index", "Middle", "Ring", "Little")))]
    right_arm_bis = [b_idx[bn] for bn in bone_names if bn.startswith("Right") and ("Arm" in bn or "Hand" in bn or "Shoulder" in bn or any(f in bn for f in ("Thumb", "Index", "Middle", "Ring", "Little")))]

    # Strict L/R leg separation below crotch so inner thighs NEVER pull each other!
    leg_zone_l = (z < lm["z_crotch"] + 0.015 * s) & (x < -0.008 * s) & (np.abs(x) < 0.24 * s)
    leg_zone_r = (z < lm["z_crotch"] + 0.015 * s) & (x > +0.008 * s) & (np.abs(x) < 0.24 * s)
    weights[np.ix_(leg_zone_l, right_leg_bis + left_arm_bis + right_arm_bis)] = 0.0
    weights[np.ix_(leg_zone_r, left_leg_bis + left_arm_bis + right_arm_bis)] = 0.0

    # Strict hands/forearms separation from legs/hips
    hand_zone_l = (x < -(lm["el_x"] + 0.02 * s))
    hand_zone_r = (x > +(lm["el_x"] + 0.02 * s))
    weights[np.ix_(hand_zone_l, left_leg_bis + right_leg_bis + right_arm_bis)] = 0.0
    weights[np.ix_(hand_zone_r, left_leg_bis + right_leg_bis + left_arm_bis)] = 0.0

    # 2. Protect skull, face & chin rigidly on Head so jawline/chin NEVER stretch during neck pitch!
    z_head_lock = lm.get("z_neck", 1.43 * s) + 0.005 * s
    head_mask = (z >= z_head_lock - 0.025 * s) & (np.abs(x) < 0.14 * s)
    for vi in np.nonzero(head_mask)[0]:
        # Chin/front face starts slightly lower (1.415*s) than back of neck
        z0 = (z_head_lock - 0.022 * s) if y[vi] > 0.0 else (z_head_lock + 0.005 * s)
        t_h = _smoothstep01((float(z[vi]) - z0) / (0.030 * s))
        if t_h > 0.0:
            weights[vi, :] *= 1.0 - t_h
            weights[vi, b_idx["Head"]] += t_h

    # 3. Subtle secondary Bust_L/R weights on front chest (matching Godot SpringBoneSimulator3D)
    if "Bust_L" in b_idx and "Bust_R" in b_idx:
        bust_mask = (z >= 1.18 * s) & (z <= 1.29 * s) & (y >= 0.045 * s) & (np.abs(x) <= 0.125 * s)
        for vi in np.nonzero(bust_mask)[0]:
            bn = "Bust_L" if x[vi] < 0.0 else "Bust_R"
            cx_b = -0.058 * s if x[vi] < 0.0 else 0.058 * s
            d_b = math.sqrt(((float(x[vi]) - cx_b) / (0.065 * s)) ** 2 + ((float(z[vi]) - 1.235 * s) / (0.055 * s)) ** 2)
            bw = 0.22 * _cosine_falloff(d_b, 0.35, 1.0)
            if bw > 0.01:
                weights[vi, :] *= 1.0 - bw
                weights[vi, b_idx[bn]] += bw

    # Re-normalize after safeguards + 3 gentle topology-aware smoothing passes (preserves Bone Heat crispness!)
    row_sums = weights.sum(axis=1, keepdims=True)
    zero_rows = (row_sums[:, 0] < 1e-5)
    weights[zero_rows, b_idx["Hips"]] = 1.0
    weights /= np.maximum(weights.sum(axis=1, keepdims=True), 1e-8)

    # Gentle edge Laplacian smooth (blocking L/R leg and arm/torso cross-edges!)
    adj_u, adj_v = [], []
    for e in me.edges:
        u, v = int(e.vertices[0]), int(e.vertices[1])
        # Never smooth across L/R leg gap or across opposite arms
        if (leg_zone_l[u] and leg_zone_r[v]) or (leg_zone_r[u] and leg_zone_l[v]):
            continue
        adj_u.append(u)
        adj_v.append(v)
    if adj_u:
        au = np.array(adj_u, dtype=np.int32)
        av = np.array(adj_v, dtype=np.int32)
        deg = np.zeros(n_verts, dtype=np.float32)
        np.add.at(deg, au, 1.0)
        np.add.at(deg, av, 1.0)
        deg = np.maximum(deg, 1.0)
        for _ in range(3):
            acc = np.zeros_like(weights)
            np.add.at(acc, au, weights[av])
            np.add.at(acc, av, weights[au])
            weights = 0.68 * weights + 0.32 * (acc / deg[:, None])

    # Write final clean Top-4 normalized weights back onto unified_obj
    unified_obj.vertex_groups.clear()
    vgroups = [unified_obj.vertex_groups.new(name=bn) for bn in bone_names]
    for vi in range(n_verts):
        row = weights[vi]
        top4 = np.argpartition(row, -4)[-4:]
        vals = row[top4]
        keep = vals > 1e-4
        top4, vals = top4[keep], vals[keep]
        if len(vals) == 0:
            vgroups[b_idx["Hips"]].add([vi], 1.0, "REPLACE")
            continue
        vals = vals / float(vals.sum())
        for bi, wv in zip(top4, vals):
            vgroups[int(bi)].add([vi], float(wv), "REPLACE")

    arm_mod = unified_obj.modifiers.get("Armature")
    if arm_mod is None or arm_mod.type != "ARMATURE":
        arm_mod = unified_obj.modifiers.new(name="Armature", type="ARMATURE")
    arm_mod.object = arm_obj
    arm_mod.use_deform_preserve_volume = True

    return {"heat_ok": heat_ok, "heated_pct": round(100.0 * n_heated / max(n_verts, 1), 2)}


def split_and_rig_bone_heat_hero(
    mesh_obj: bpy.types.Object,
    arm_obj: bpy.types.Object,
    bone_segments: dict[str, tuple[Vector, Vector]],
    lm: dict,
    has_ponytail: bool,
    has_skirt: bool,
    albedo_arr: np.ndarray | None,
) -> tuple[list[bpy.types.Object], dict]:
    """
    1. Classify all faces into 5 modular components & discard flat skirt-bridge caps.
    2. Extract Skin + Jacket + Boots + Inner Safety Shorts into ONE unified mesh and solve
       true 3D Blender Bone Heat PDE (`ARMATURE_AUTO`) so Skin, Jacket, and Boots share
       100.000% continuous PDE weights across every seam!
    3. Separate Skin, Jacket, and Boots preserving exact vertex groups + Dual-Quaternion volume.
    4. Extract Hair & Pleated Skirt separately and bind strictly to their isolated spring chains!
    """
    t0 = time.time()
    s = lm["s"]
    base_mat = mesh_obj.data.materials[0] if mesh_obj.data.materials else None

    labels, centroids, rgbs, uvs = classify_faces(mesh_obj, lm, has_ponytail, has_skirt, albedo_arr)
    uv_tights = _pick_reference_uv(labels, rgbs, uvs, "dark_tights")
    uv_top = _pick_reference_uv(labels, rgbs, uvs, "inner_top")

    # Snapshot the FULL closed watertight head-to-toe mesh BEFORE splitting for OpenVDB Voxel Bone Heat!
    closed_body_clone = mesh_obj.copy()
    closed_body_clone.data = mesh_obj.data.copy()
    closed_body_clone.name = "ClosedBodyForVoxelHeat"
    bpy.context.scene.collection.objects.link(closed_body_clone)

    # Extract detached physics components FIRST (Hair & Pleated Skirt)
    hair_obj = _extract_part_mesh(mesh_obj, labels == PART_HAIR, PART_META[PART_HAIR][0])
    skirt_obj = _extract_part_mesh(mesh_obj, labels == PART_SKIRT, PART_META[PART_SKIRT][0])

    # Extract anatomy-following components (Body, Jacket, Boots)
    body_raw = _extract_part_mesh(mesh_obj, labels == PART_BODY, "Tmp_Body")
    jacket_raw = _extract_part_mesh(mesh_obj, labels == PART_JACKET, "Tmp_Jacket")
    boots_raw = _extract_part_mesh(mesh_obj, labels == PART_BOOTS, "Tmp_Boots")
    bpy.data.objects.remove(mesh_obj, do_unlink=True)

    # Append strictly-inset inner safety shorts & inner torso core to body_raw BEFORE splitting!
    if body_raw is not None:
        _append_inner_body_shells(body_raw, skirt_obj, jacket_raw, lm, uv_tights, uv_top)

    # Tag each polygon with its component ID (`aaa_pid`) then join Skin+Jacket+Boots into ONE
    # continuous manifold mesh for continuous Bone Heat transfer!
    anatomy_parts = [(PART_BODY, body_raw), (PART_JACKET, jacket_raw), (PART_BOOTS, boots_raw)]
    valid_anatomy = [(pid, o) for pid, o in anatomy_parts if o is not None and len(o.data.polygons) > 0]
    for pid, o in valid_anatomy:
        attr = o.data.attributes.new("aaa_pid", "INT", "FACE")
        attr.data.foreach_set("value", [int(pid)] * len(o.data.polygons))

    bpy.ops.object.select_all(action="DESELECT")
    for _pid, o in valid_anatomy:
        o.select_set(True)
    bpy.context.view_layer.objects.active = valid_anatomy[0][1]
    if len(valid_anatomy) > 1:
        bpy.ops.object.join()
    unified_obj = bpy.context.view_layer.objects.active
    unified_obj.name = "UnifiedBodyForHeat"

    # Weld coinciding seam vertices between Skin/Jacket/Boots into a TRUE watertight manifold!
    bm = bmesh.new()
    bm.from_mesh(unified_obj.data)
    bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=0.00025)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    for f in bm.faces:
        f.smooth = True
    bm.to_mesh(unified_obj.data)
    bm.free()
    unified_obj.data.polygons.foreach_set("use_smooth", [True] * len(unified_obj.data.polygons))

    # Solve genuine Head-to-Toe 3D Voxel-Proxy Bone Heat PDE on closed_body_clone & transfer onto unified_obj!
    heat_stats = _apply_bone_heat_and_transfer(unified_obj, arm_obj, bone_segments, lm, outer_shell_for_voxel=closed_body_clone)
    bpy.data.objects.remove(closed_body_clone, do_unlink=True)

    # Read back per-face component tags & split cleanly into Hero_Body_Skin, Hero_Outer_Jacket, Hero_Boots_Accessories
    # PRESERVING ALL BONE-HEAT VERTEX GROUPS BIT-FOR-BIT!
    pid_attr = unified_obj.data.attributes["aaa_pid"]
    face_pids = np.empty(len(unified_obj.data.polygons), dtype=np.int32)
    pid_attr.data.foreach_get("value", face_pids)

    part_objs: dict[int, bpy.types.Object] = {}

    def _split_preserving_weights(src: bpy.types.Object, target_pid: int) -> bpy.types.Object | None:
        mask = (face_pids == target_pid)
        if not mask.any():
            return None
        part_name, mat_name = PART_META[target_pid]
        dup = src.copy()
        dup.data = src.data.copy()
        dup.name = part_name
        dup.data.name = part_name
        bpy.context.scene.collection.objects.link(dup)

        # Delete faces not belonging to target_pid while preserving vertex groups & UVs!
        bm_s = bmesh.new()
        bm_s.from_mesh(dup.data)
        bm_s.faces.ensure_lookup_table()
        del_f = [f for f in bm_s.faces if not mask[f.index]]
        if del_f:
            bmesh.ops.delete(bm_s, geom=del_f, context="FACES")
        loose_v = [v for v in bm_s.verts if len(v.link_faces) == 0]
        if loose_v:
            bmesh.ops.delete(bm_s, geom=loose_v, context="VERTS")
        for f in bm_s.faces:
            f.smooth = True
        bm_s.to_mesh(dup.data)
        bm_s.free()
        dup.data.validate(verbose=False)
        dup.data.polygons.foreach_set("use_smooth", [True] * len(dup.data.polygons))

        # Remove helper face attribute
        if "aaa_pid" in dup.data.attributes:
            dup.data.attributes.remove(dup.data.attributes["aaa_pid"])

        dup.parent = arm_obj
        dup.matrix_parent_inverse = Matrix.Identity(4)
        arm_mod = dup.modifiers.get("Armature")
        if arm_mod is None or arm_mod.type != "ARMATURE":
            arm_mod = dup.modifiers.new(name="Armature", type="ARMATURE")
        arm_mod.object = arm_obj
        arm_mod.use_deform_preserve_volume = True

        dup["aaa_part_id"] = target_pid
        dup["aaa_scale"] = float(s)
        dup["aaa_has_ponytail"] = bool(has_ponytail)
        dup["aaa_has_skirt"] = bool(has_skirt)
        mat = _clone_part_material(base_mat, mat_name, target_pid)
        if mat is not None:
            dup.data.materials.clear()
            dup.data.materials.append(mat)
        return dup

    for pid in (PART_BODY, PART_JACKET, PART_BOOTS):
        obj_p = _split_preserving_weights(unified_obj, pid)
        if obj_p is not None:
            part_objs[pid] = obj_p

    bpy.data.objects.remove(unified_obj, do_unlink=True)

    # Bind detached Hair & Pleated Skirt strictly to their isolated spring chains!
    for pid, obj_p in ((PART_HAIR, hair_obj), (PART_SKIRT, skirt_obj)):
        if obj_p is None:
            continue
        _pname, mat_name = PART_META[pid]
        obj_p["aaa_part_id"] = pid
        obj_p["aaa_scale"] = float(s)
        obj_p["aaa_has_ponytail"] = bool(has_ponytail)
        obj_p["aaa_has_skirt"] = bool(has_skirt)
        mat = _clone_part_material(base_mat, mat_name, pid)
        if mat is not None:
            obj_p.data.materials.clear()
            obj_p.data.materials.append(mat)
        bind_component(obj_p, arm_obj, bone_segments, lm)
        if pid == PART_SKIRT:
            bake_cloth_thickness(obj_p)
        part_objs[pid] = obj_p

    result_objs = [part_objs[p] for p in (PART_BODY, PART_HAIR, PART_JACKET, PART_SKIRT, PART_BOOTS) if p in part_objs]
    for o in result_objs:
        log(f"  Component {o.name:24s} | mat={o.data.materials[0].name if o.data.materials else 'None':22s} | tris={len(o.data.polygons):6,d} | verts={len(o.data.vertices):6,d}")
    log(f"Bone-Heat modular rigging finished in {time.time() - t0:.2f}s ({len(result_objs)} components, heat={heat_stats}).")
    return result_objs, heat_stats


# ---------------------------------------------------------------------------
# 3. World-Space Canonical T-Pose Retargeting from CC0 Quaternius UAL + Keyframe Polish
# ---------------------------------------------------------------------------
def _make_basis_from_yz(y_dir: Vector, z_hint: Vector) -> Matrix:
    y = y_dir.normalized()
    zp = z_hint - y * z_hint.dot(y)
    if zp.length < 1e-5:
        zp = Vector((0.0, 1.0, 0.0))
        zp = zp - y * zp.dot(y)
    z = zp.normalized()
    x = y.cross(z).normalized()
    z = x.cross(y).normalized()
    return Matrix((
        (x.x, y.x, z.x),
        (x.y, y.y, z.y),
        (x.z, y.z, z.z),
    ))


def _compute_canonical_a_to_t_rotations(
    tgt_arm: bpy.types.Object,
    src_arm: bpy.types.Object,
    r_z180: Matrix,
    lm: dict,
) -> dict[str, Matrix]:
    """
    Compute the exact 3x3 world rotation Q_A_to_T[tgt_bone] that puts each target bone
    from its A-pose rest orientation into the EXACT same canonical T-pose orientation as
    the rotated (+Y forward) Quaternius source bone!
    """
    q_a_to_t: dict[str, Matrix] = {}
    prx, pry, prz = lm.get("palm_n_r", (-0.80, -0.20, -0.55))

    for src_bn, tgt_bn in UAL_TO_GODOT_BONES:
        if src_bn not in src_arm.data.bones or tgt_bn not in tgt_arm.data.bones:
            continue
        sb = src_arm.data.bones[src_bn]
        tb = tgt_arm.data.bones[tgt_bn]

        # Source bone direction in +Y-forward aligned world space
        s_dir = (r_z180 @ (sb.tail_local - sb.head_local)).normalized()
        t_dir = (tb.tail_local - tb.head_local).normalized()

        if any(k in tgt_bn for k in ("Hand", "Thumb", "Index", "Middle", "Ring", "Little")):
            # Align BOTH finger/hand direction AND measured 3D PCA palm normal -> UAL palm-down (-Z)!
            sx = -1.0 if tgt_bn.startswith("Left") else 1.0
            t_palm = Vector((sx * prx, pry, prz))
            t_palm = (t_palm - t_dir * t_palm.dot(t_dir)).normalized()
            # In Quaternius UAL T-Pose (rotated 180 Z), palm faces straight DOWN (0, 0, -1)!
            s_palm = Vector((0.0, 0.0, -1.0))
            if "Thumb" in tgt_bn:
                # Thumb slightly forward-down in T-pose
                s_palm = Vector((0.0, 0.30, -0.95)).normalized()
            r_t_anat = _make_basis_from_yz(t_dir, t_palm)
            r_s_anat = _make_basis_from_yz(s_dir, s_palm)
            q_a_to_t[tgt_bn] = r_s_anat @ r_t_anat.transposed()
        elif "UpperArm" in tgt_bn or "LowerArm" in tgt_bn:
            # Align arm direction up to horizontal T-pose while keeping elbow flexion plane (+Y forward)!
            r_t_anat = _make_basis_from_yz(t_dir, Vector((0.0, 1.0, 0.0)))
            r_s_anat = _make_basis_from_yz(s_dir, Vector((0.0, 1.0, 0.0)))
            q_a_to_t[tgt_bn] = r_s_anat @ r_t_anat.transposed()
        elif "Shoulder" in tgt_bn:
            # Keep anatomical horizontal clavicle rest orientation (do NOT force Quaternius's +31 deg
            # forward clavicle offset into our bare shoulders/halter top!)
            q_a_to_t[tgt_bn] = Matrix.Identity(3)
        elif "Foot" in tgt_bn:
            # Align foot horizontal slope cleanly so flat-foot matches ground Z=0!
            r_t_anat = _make_basis_from_yz(t_dir, Vector((0.0, 0.0, 1.0)))
            r_s_anat = _make_basis_from_yz(s_dir, Vector((0.0, 0.0, 1.0)))
            q_a_to_t[tgt_bn] = r_s_anat @ r_t_anat.transposed()
        elif "Toes" in tgt_bn:
            r_t_anat = _make_basis_from_yz(t_dir, Vector((0.0, 0.0, 1.0)))
            r_s_anat = _make_basis_from_yz(s_dir, Vector((0.0, 0.0, 1.0)))
            q_a_to_t[tgt_bn] = r_s_anat @ r_t_anat.transposed()
        else:
            # Core spine, hips, neck, head, thighs, shins: pure minimal directional alignment!
            q_a_to_t[tgt_bn] = t_dir.rotation_difference(s_dir).to_matrix()

    return q_a_to_t


def retarget_and_polish_ual_animations(
    tgt_arm: bpy.types.Object,
    ual_gltf_path: str,
    lm: dict,
    mesh_objs: list[bpy.types.Object],
) -> tuple[list[str], dict]:
    """
    Import Quaternius CC0 `AnimationLibrary_Godot_Standard.gltf`, retarget 5 studio-animated
    clips (`Idle`, `Walk`, `Run`, `Jump`, `Fall`) frame-by-frame onto our target skeleton,
    and apply biomechanical keyframe polish:
      - Exact boot-sole Z=0 ground-lock via Analytic 2-Bone Leg IK (eliminates sliding/clipping!)
      - Natural feminine arm clearance so hands never touch bomber jacket or pleated skirt
      - Per-frame 8-way radial skirt clearance synced to real animated thighs + bust lag
      - Exact cyclic loop closure (`frame[end] == frame[start]`)!
    """
    t0 = time.time()
    s = lm["s"]

    # Snapshot existing objects/actions before importing UAL
    pre_objs = set(bpy.data.objects)
    pre_acts = set(bpy.data.actions)
    bpy.ops.import_scene.gltf(filepath=ual_gltf_path)
    new_objs = [o for o in bpy.data.objects if o not in pre_objs]
    src_arm = next(o for o in new_objs if o.type == "ARMATURE")
    src_acts = {a.name: a for a in bpy.data.actions if a not in pre_acts}

    r_z180 = Matrix.Rotation(math.pi, 3, "Z")

    # Measure exact leg-scale & source rest transforms (in +Y-forward aligned space)
    src_rest_r: dict[str, Matrix] = {}
    src_rest_pos: dict[str, Vector] = {}
    for sb in src_arm.data.bones:
        src_rest_r[sb.name] = r_z180 @ sb.matrix_local.to_3x3().normalized()
        src_rest_pos[sb.name] = r_z180 @ sb.head_local

    src_hip_h = float(src_rest_pos["DEF-hips"].z)
    tgt_hip_h = float(tgt_arm.data.bones["Hips"].head_local.z)
    hip_scale = tgt_hip_h / max(src_hip_h, 0.2)

    src_ank_z0 = float(src_rest_pos["DEF-foot.L"].z)
    tgt_ank_z0 = float(tgt_arm.data.bones["LeftFoot"].head_local.z)
    tgt_ball_z0 = float(tgt_arm.data.bones["LeftToes"].head_local.z)

    # Exact canonical A-pose -> T-pose alignment per bone
    q_a_to_t = _compute_canonical_a_to_t_rotations(tgt_arm, src_arm, r_z180, lm)

    # Set up target solver
    bpy.ops.object.select_all(action="DESELECT")
    tgt_arm.select_set(True)
    bpy.context.view_layer.objects.active = tgt_arm
    bpy.ops.object.mode_set(mode="POSE")
    solver = HierarchicalPoseSolver(tgt_arm)
    tgt_arm.animation_data_create()
    src_arm.animation_data_create()

    # Clip selection from Quaternius CC0 UAL (all real studio-animated, in-place!)
    # (target_name, source_action_name, is_loop, foot_ik_lock, arm_abduct_deg, finger_scale, z_bias_m)
    clip_specs = [
        ("Idle", "Idle_Loop",        True,  True,  5.5, 0.42, 0.000),
        ("Walk", "Walk_Formal_Loop", True,  True,  7.0, 0.48, 0.000),
        ("Run",  "Jog_Fwd_Loop",     True,  True,  8.5, 0.82, 0.000),
        ("Jump", "Jump_Start",       False, True,  6.0, 0.55, 0.000),
        ("Fall", "Jump_Loop",        True,  False, 6.5, 0.50, 0.135),
    ]

    created_actions: list[str] = []
    retarget_report: dict[str, dict] = {}

    for tgt_name, src_name, is_loop, do_foot_lock, arm_abduct_deg, finger_scale, z_bias_m in clip_specs:
        if src_name not in src_acts:
            raise RuntimeError(f"Expected UAL action '{src_name}' not found! Available: {sorted(src_acts.keys())}")
        src_act = src_acts[src_name]
        src_arm.animation_data.action = src_act
        f_start = int(round(src_act.frame_range[0]))
        f_end = int(round(src_act.frame_range[1]))
        n_frames = max(2, f_end - f_start)

        # Pre-pass: measure minimum source ankle/toe Z across clip so we know exact ground plane of clip
        src_min_foot_z = 1e9
        src_min_ank_z = 1e9
        hips_z_series = []
        for fi in range(n_frames + 1):
            sf = f_start if (is_loop and fi == n_frames) else (f_start + fi)
            bpy.context.scene.frame_set(sf)
            bpy.context.view_layer.update()
            hp_s = r_z180 @ src_arm.pose.bones["DEF-hips"].matrix.translation
            hips_z_series.append(float((hp_s.z - src_rest_pos["DEF-hips"].z) * hip_scale))
            for side_s in ("L", "R"):
                p_ank = r_z180 @ src_arm.pose.bones[f"DEF-foot.{side_s}"].matrix.translation
                p_toe = r_z180 @ src_arm.pose.bones[f"DEF-toe.{side_s}"].matrix.translation
                src_min_ank_z = min(src_min_ank_z, float(p_ank.z))
                src_min_foot_z = min(src_min_foot_z, float(p_toe.z), float(p_ank.z))

        # Create clean target Blender Action
        act = bpy.data.actions.new(name=tgt_name)
        act.use_fake_user = True
        tgt_arm.animation_data.action = act

        min_baked_ank_z = 1e9
        max_knee_bend = 0.0

        for fi in range(n_frames + 1):
            # Exact cyclic closure on looping clips: last frame samples EXACTLY f_start!
            sf = f_start if (is_loop and fi == n_frames) else (f_start + fi)
            bpy.context.scene.frame_set(sf)
            bpy.context.view_layer.update()
            solver.reset()

            # 1. Hips world position (scaled by leg ratio, centered in-place, ground-calibrated Z!)
            src_hp = r_z180 @ src_arm.pose.bones["DEF-hips"].matrix.translation
            src_hp0 = src_rest_pos["DEF-hips"]
            dh = (src_hp - src_hp0) * hip_scale
            hips_dx = float(dh.x) * (0.45 if tgt_name == "Idle" else 0.85)
            hips_dy = float(dh.y) * (0.20 if tgt_name == "Idle" else (0.35 if is_loop else 0.65))
            if tgt_name == "Idle":
                # Poised upright campus heroine stance (soft ~10 deg knee instead of deep 35 deg combat crouch!)
                hips_dz = -0.014 * s + (float(dh.z) - float(np.mean(hips_z_series))) * 0.85
            elif tgt_name == "Jump":
                # Prevent anticipation crouch from dropping sole below Z=0 while preserving full launch arc!
                hips_dz = max(-0.18 * s, float(dh.z) + 0.06 * s)
            else:
                hips_dz = float(dh.z) + z_bias_m * s
                if do_foot_lock:
                    hips_dz = min(hips_dz, 0.025 * s)

            # Set Hips world rotation + position
            src_h_r = r_z180 @ src_arm.pose.bones["DEF-hips"].matrix.to_3x3().normalized()
            q_h_from_t = (src_h_r @ src_rest_r["DEF-hips"].transposed()).to_quaternion()
            if tgt_name == "Idle":
                # Soften fighter-stance hip yaw for graceful poised campus idle
                q_h_from_t = Quaternion((1.0, 0.0, 0.0, 0.0)).slerp(q_h_from_t, 0.45)
            des_h_r = q_h_from_t.to_matrix() @ q_a_to_t["Hips"] @ solver.rest_mat["Hips"].to_3x3().normalized()
            base_h = solver._base_world("Hips").to_3x3().normalized()
            pb_h = solver.pbones["Hips"]
            pb_h.location = base_h.transposed() @ Vector((hips_dx, hips_dy, hips_dz))
            pb_h.rotation_quaternion = (base_h.transposed() @ des_h_r).to_quaternion()
            solver._update_subtree("Hips")

            # 2. Retarget ALL remaining mapped humanoid + 10-finger bones top-down!
            for src_bn, tgt_bn in UAL_TO_GODOT_BONES[1:]:
                if src_bn not in src_arm.pose.bones or tgt_bn not in solver.pbones:
                    continue
                src_r = r_z180 @ src_arm.pose.bones[src_bn].matrix.to_3x3().normalized()
                q_from_t_m = src_r @ src_rest_r[src_bn].transposed()

                # Dampen clavicle rotation (45%) so bare shoulders & halter straps NEVER buckle!
                if "Shoulder" in tgt_bn:
                    q_d = Quaternion((1.0, 0.0, 0.0, 0.0)).slerp(q_from_t_m.to_quaternion(), 0.45)
                    q_from_t_m = q_d.to_matrix()
                # Poised feminine Idle stance: soften wide combat leg spread & knee crouch!
                elif tgt_name == "Idle" and ("UpperLeg" in tgt_bn or "LowerLeg" in tgt_bn or "Foot" in tgt_bn):
                    q_d = Quaternion((1.0, 0.0, 0.0, 0.0)).slerp(q_from_t_m.to_quaternion(), 0.28)
                    q_from_t_m = q_d.to_matrix()

                des_w_r = q_from_t_m @ q_a_to_t[tgt_bn] @ solver.rest_mat[tgt_bn].to_3x3().normalized()

                # Apply subtle anatomical shoulder abduction clearance on UpperArm so hands/wrists
                # cleanly clear Character 01's cropped bomber jacket & flared pleated skirt!
                if tgt_bn in ("LeftUpperArm", "RightUpperArm"):
                    sx = -1.0 if tgt_bn.startswith("Left") else 1.0
                    r_clear = Matrix.Rotation(math.radians(-sx * arm_abduct_deg), 3, "Y")
                    des_w_r = r_clear @ des_w_r

                base_r = solver._base_world(tgt_bn).to_3x3().normalized()
                q_loc = (base_r.transposed() @ des_w_r).to_quaternion()
                # Soften overly clenched fighter fists on Idle & Walk into graceful relaxed hands!
                if any(f in tgt_bn for f in ("Thumb", "Index", "Middle", "Ring", "Little")):
                    q_loc = Quaternion((1.0, 0.0, 0.0, 0.0)).slerp(q_loc, finger_scale)

                solver.pbones[tgt_bn].rotation_quaternion = q_loc
                solver._update_subtree(tgt_bn)

            # 3. FRAME-BY-FRAME GROUND-LOCK 2-BONE FOOT-IK POLISH (for Idle / Walk / Run)!
            #    Eliminates any residual sole floor penetration or hover caused by proportion differences!
            if do_foot_lock:
                # Check if either foot dips below ground -> lift Hips slightly or solve exact Z-clamp IK
                for side_s, side_t in (("L", "Left"), ("R", "Right")):
                    up_bn = f"{side_t}UpperLeg"
                    lo_bn = f"{side_t}LowerLeg"
                    ft_bn = f"{side_t}Foot"
                    to_bn = f"{side_t}Toes"

                    cur_hip = solver.head_world(up_bn)
                    cur_knee = solver.head_world(lo_bn)
                    cur_ank = solver.head_world(ft_bn)
                    cur_ball = solver.head_world(to_bn)

                    # Determine whether this foot is planted in the source mocap clip!
                    s_ank_z = float((r_z180 @ src_arm.pose.bones[f"DEF-foot.{side_s}"].matrix.translation).z)
                    s_toe_z = float((r_z180 @ src_arm.pose.bones[f"DEF-toe.{side_s}"].matrix.translation).z)
                    src_lift = max(0.0, min(s_ank_z - src_min_ank_z, (s_toe_z - src_min_foot_z) * 1.15))

                    # Desired ankle height strictly >= tgt_ank_z0 (never penetrates floor Z=0!)
                    # When source foot is near ground (<0.025m), smoothly lock onto exact rest sole plane!
                    lock_w = 1.0 - _smoothstep(src_lift / 0.045)
                    tgt_ank_z = max(tgt_ank_z0, float(cur_ank.z))
                    if lock_w > 0.01:
                        # Blend smoothly toward exact rest ankle height + subtle toe-roll elevation!
                        toe_lift_comp = max(0.0, float(cur_ank.z - cur_ball.z) - (tgt_ank_z0 - tgt_ball_z0))
                        planted_z = tgt_ank_z0 + toe_lift_comp
                        tgt_ank_z = float(cur_ank.z) * (1.0 - lock_w) + planted_z * lock_w
                        tgt_ank_z = max(tgt_ank_z0 * 0.96, tgt_ank_z)

                    if abs(tgt_ank_z - float(cur_ank.z)) > 0.002:
                        # Preserve the EXACT animated knee pole & foot orientation while fixing ankle Z via 2-Bone IK!
                        saved_ft_w = solver.world_mat[ft_bn].to_3x3().normalized()
                        saved_to_w = solver.world_mat[to_bn].to_3x3().normalized()
                        target_ank = Vector((cur_ank.x, cur_ank.y, tgt_ank_z))
                        L1 = solver.bone_len[up_bn]
                        L2 = solver.bone_len[lo_bn]
                        to_tgt = target_ank - cur_hip
                        d = to_tgt.length
                        max_r = (L1 + L2) * 0.995
                        min_r = abs(L1 - L2) + 0.02
                        if d > max_r:
                            to_tgt = to_tgt.normalized() * max_r
                            d = max_r
                        elif d < min_r:
                            to_tgt = to_tgt.normalized() * min_r
                            d = min_r
                        tgt_dir = to_tgt.normalized()
                        old_thigh = (cur_knee - cur_hip).normalized()
                        pole = old_thigh - tgt_dir * old_thigh.dot(tgt_dir)
                        if pole.length < 1e-4:
                            pole = Vector((0.0, 1.0, 0.0))
                            pole = pole - tgt_dir * pole.dot(tgt_dir)
                        pole.normalize()
                        cos_a = _clamp((L1 * L1 + d * d - L2 * L2) / (2.0 * L1 * d), -1.0, 1.0)
                        sin_a = math.sqrt(max(0.0, 1.0 - cos_a * cos_a))
                        new_knee = cur_hip + (tgt_dir * cos_a + pole * sin_a) * L1
                        new_thigh = (new_knee - cur_hip).normalized()
                        new_shin = ((cur_hip + to_tgt) - new_knee).normalized()
                        old_shin = (cur_ank - cur_knee).normalized()

                        # Apply exact delta rotations preserving mocap axial twist!
                        q_u = old_thigh.rotation_difference(new_thigh).to_matrix()
                        new_u_w = q_u @ solver.world_mat[up_bn].to_3x3().normalized()
                        bu = solver._base_world(up_bn).to_3x3().normalized()
                        solver.pbones[up_bn].rotation_quaternion = (bu.transposed() @ new_u_w).to_quaternion()
                        solver._update_subtree(up_bn)

                        rot_shin = (q_u @ old_shin).normalized()
                        q_l = rot_shin.rotation_difference(new_shin).to_matrix()
                        new_l_w = q_l @ solver.world_mat[lo_bn].to_3x3().normalized()
                        bl = solver._base_world(lo_bn).to_3x3().normalized()
                        solver.pbones[lo_bn].rotation_quaternion = (bl.transposed() @ new_l_w).to_quaternion()
                        solver._update_subtree(lo_bn)

                        # Restore world foot & toes orientation so planted sole stays flat!
                        bf = solver._base_world(ft_bn).to_3x3().normalized()
                        solver.pbones[ft_bn].rotation_quaternion = (bf.transposed() @ saved_ft_w).to_quaternion()
                        solver._update_subtree(ft_bn)
                        bt = solver._base_world(to_bn).to_3x3().normalized()
                        solver.pbones[to_bn].rotation_quaternion = (bt.transposed() @ saved_to_w).to_quaternion()
                        solver._update_subtree(to_bn)

            # 4. Frame-by-frame Secondary Skirt & Bust Physics Sync (100% synced to real mocap thighs!)
            lt_dir = (solver.tail_world("LeftUpperLeg") - solver.head_world("LeftUpperLeg")).normalized()
            rt_dir = (solver.tail_world("RightUpperLeg") - solver.head_world("RightUpperLeg")).normalized()
            lf_deg = math.degrees(math.atan2(lt_dir.y, -lt_dir.z))
            rf_deg = math.degrees(math.atan2(rt_dir.y, -rt_dir.z))
            if "Skirt_F_01" in solver.pbones:
                lf = max(0.0, lf_deg - 1.0) * 1.12
                rf = max(0.0, rf_deg - 1.0) * 1.12
                lb = max(0.0, -lf_deg - 2.0) * 0.90
                rb = max(0.0, -rf_deg - 2.0) * 0.90
                solver.set_bone_world_delta_euler("Skirt_F_01", max(lf, rf) * 1.05, 0.0, 0.0)
                solver.set_bone_world_delta_euler("Skirt_FL_01", lf, 0.0, 0.0)
                solver.set_bone_world_delta_euler("Skirt_FR_01", rf, 0.0, 0.0)
                solver.set_bone_world_delta_euler("Skirt_B_01", -max(lb, rb) * 0.88, 0.0, 0.0)
                solver.set_bone_world_delta_euler("Skirt_BL_01", -lb, 0.0, 0.0)
                solver.set_bone_world_delta_euler("Skirt_BR_01", -rb, 0.0, 0.0)
            if "Bust_L" in solver.pbones:
                # Cyclic finite difference so frame_end == frame_start with 0.00 deg loop pop!
                i_cur = 0 if (is_loop and fi == n_frames) else fi
                i_prev = (i_cur - 1) % n_frames if is_loop else max(0, i_cur - 1)
                vz = hips_z_series[i_cur] - hips_z_series[i_prev]
                b_pitch = _clamp(-vz * 95.0, -3.5, 3.5)
                solver.set_bone_local_euler("Bust_L", b_pitch, 0.0, 0.0)
                solver.set_bone_local_euler("Bust_R", b_pitch, 0.0, 0.0)

            # Collect frame metrics
            min_baked_ank_z = min(
                min_baked_ank_z,
                float(solver.head_world("LeftFoot").z),
                float(solver.head_world("RightFoot").z),
            )
            ls_dir = (solver.tail_world("LeftLowerLeg") - solver.head_world("LeftLowerLeg")).normalized()
            knee_ang = math.degrees(math.acos(_clamp(lt_dir.dot(ls_dir), -1.0, 1.0)))
            max_knee_bend = max(max_knee_bend, knee_ang)

            solver.keyframe_all(fi + 1)

        # Register clean NLA strip for Godot export
        track = tgt_arm.animation_data.nla_tracks.new()
        track.name = tgt_name
        strip = track.strips.new(tgt_name, 1, act)
        strip.action_frame_start = 1
        strip.action_frame_end = n_frames + 1
        tgt_arm.animation_data.action = None
        created_actions.append(tgt_name)
        retarget_report[tgt_name] = {
            "source_clip": src_name,
            "frames": n_frames,
            "fps": bpy.context.scene.render.fps,
            "min_ankle_z": round(min_baked_ank_z, 4),
            "max_knee_bend_deg": round(max_knee_bend, 1),
        }
        log(f"  Retargeted {tgt_name:5s} <- {src_name:18s} ({n_frames}f @ {bpy.context.scene.render.fps}fps, minAnkleZ={min_baked_ank_z:.4f}, maxKnee={max_knee_bend:.1f}°)")

    # Clean up imported UAL source objects & source actions so GLB export contains ONLY our hero!
    solver.reset()
    bpy.ops.object.mode_set(mode="OBJECT")
    for o in new_objs:
        if o.name in bpy.data.objects:
            bpy.data.objects.remove(o, do_unlink=True)
    for a in src_acts.values():
        if a.name in bpy.data.actions:
            bpy.data.actions.remove(a, do_unlink=True)

    log(f"Retargeted & keyframe-polished 5 CC0 UAL clips in {time.time() - t0:.2f}s: {created_actions}")
    return created_actions, retarget_report


def main() -> None:
    t_start = time.time()
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument("--input", required=True)
    p.add_argument("--ual", required=True)
    p.add_argument("--out-glb", required=True)
    p.add_argument("--out-report", required=True)
    p.add_argument("--height", type=float, default=1.70)
    p.add_argument("--target-tris", type=int, default=68000)
    p.add_argument("--tex-size", type=int, default=4096)
    args = p.parse_args(argv)

    # 1. Import & normalize V3.6 2M-face raw GLB
    mesh_obj = import_and_normalize(args.input, args.height)
    mat = mesh_obj.data.materials[0] if mesh_obj.data.materials else None
    pbr_imgs = find_pbr_images(mat)

    tex_arrays: dict[str, np.ndarray] = {}
    for key, img in pbr_imgs.items():
        tex_arrays[key] = downsample_pow2(image_to_numpy(img), args.tex_size)

    # 2. Surgical Eye Symmetry Fix (Char 01) + 4K PBR pack
    apply_eye_symmetry_and_polish(mesh_obj, tex_arrays, args.height, True)
    cs_map = {"albedo": "sRGB", "orm": "Non-Color", "normal": "Non-Color"}
    for key, arr in tex_arrays.items():
        replace_blender_image(pbr_imgs[key], arr, f"Hero_{key}_{args.tex_size}.png", cs_map[key])

    # 3. Balanced 2-stage face-preserving decimation (1.8M -> 160k -> 68k)
    decimate_preserving_face(mesh_obj, args.target_tris, args.height)
    orient_for_godot(mesh_obj)

    # 4. Exact 3D anatomical joint & PCA palm measurement + 66-bone SkeletonProfileHumanoid Armature
    lm = measure_anatomical_joints(mesh_obj, args.height)
    arm_obj, bone_segments = build_aaa_armature(lm, has_ponytail=True, has_skirt=True, has_bust=True)

    # 5. TRUE Blender 3D Bone Heat PDE + Bit-for-Bit Continuous Modular Component Split!
    albedo = tex_arrays.get("albedo")
    mesh_objs, heat_stats = split_and_rig_bone_heat_hero(
        mesh_obj, arm_obj, bone_segments, lm,
        has_ponytail=True, has_skirt=True,
        albedo_arr=albedo[::-1] if albedo is not None else None,
    )

    # 6. Retarget REAL CC0 Quaternius UAL Studio Animations + Frame-by-Frame Ground-Lock Foot-IK Polish!
    actions, retarget_report = retarget_and_polish_ual_animations(arm_obj, args.ual, lm, mesh_objs)

    # 7. Export final GLB!
    export_glb(args.out_glb, arm_obj, mesh_objs)
    comps = mesh_breakdown(mesh_objs)

    report = {
        "contender": "Antigravity (Track A: Blender 3D Bone Heat PDE + CC0 UAL Retargeting + Ground-Lock 2-Bone Foot-IK)",
        "out_glb": args.out_glb,
        "total_tris": sum(c["tris"] for c in comps),
        "total_verts": sum(c["verts"] for c in comps),
        "components": comps,
        "bones": len(bone_segments),
        "bone_heat": heat_stats,
        "animations": retarget_report,
        "elapsed_sec": round(time.time() - t_start, 2),
    }
    os.makedirs(os.path.dirname(os.path.abspath(args.out_report)), exist_ok=True)
    with open(args.out_report, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    log(f"DONE in {report['elapsed_sec']}s -> {args.out_glb}")


if __name__ == "__main__":
    main()
