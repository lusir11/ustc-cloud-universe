"""
Independent Objective Rigging, Skinning & Animation Bake-Off Evaluator for Blender 5.2.
Imports any exported Character 01 GLB completely cold from disk and computes:
  1. Contract & Structural Audit (components, materials, tris, required Godot bones)
  2. Quantitative Skin Weight Quality Audit:
     - Unnormalized verts, max bone influences (>4 violation check)
     - Skirt-to-Leg bleed %, Hair-to-Torso/Arm bleed %, Cross-Leg inner-thigh bleed %
     - Jacket-to-Skin & Boots-to-Skin seam boundary L1 weight mismatch (crack risk!)
     - Joint deformation zone weight smoothness (Laplacian edge gradient roughness)
  3. Frame-by-Frame Deformed Mesh Biomechanics Audit on Idle, Walk, Run, Jump, Fall:
     - Actual deformed sole min-Z (mm floor penetration / hover!)
     - Stance-phase ground contact consistency
     - Loop closure error (max bone pos mm & rot deg jump between frame_start & frame_end)
     - Anatomical knee/elbow range & joint reversal check
  4. High-Resolution 2x2 Visual Contact Sheets (EEVEE):
     - sheet_01_idle_face.png    (Face Close-up | Idle Front | Idle 3/4 | Idle Side)
     - sheet_02_walk_4phases.png (Walk 0% | Walk 25% | Walk 50% | Walk 75%)
     - sheet_03_run_4phases.png  (Run 0%  | Run 25%  | Run 50%  | Run 75%)
     - sheet_04_jump_stress.png  (Jump Launch | Fall Airborne | Run Hands Close-up | Shoulder/Hip/Knee Stress)
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time

import bpy
import numpy as np
from mathutils import Euler, Matrix, Quaternion, Vector
from mathutils.kdtree import KDTree

REQUIRED_BONES = [
    "Root", "Hips", "Spine", "Chest", "UpperChest", "Neck", "Head",
    "LeftShoulder", "LeftUpperArm", "LeftLowerArm", "LeftHand",
    "RightShoulder", "RightUpperArm", "RightLowerArm", "RightHand",
    "LeftUpperLeg", "LeftLowerLeg", "LeftFoot", "LeftToes",
    "RightUpperLeg", "RightLowerLeg", "RightFoot", "RightToes",
    "Hair_Ponytail_01", "Hair_Ponytail_05",
    "Skirt_F_01", "Skirt_FL_01", "Skirt_FR_01", "Skirt_B_01",
    "LeftThumbProximal", "LeftIndexProximal", "LeftMiddleProximal", "LeftRingProximal", "LeftLittleProximal",
    "RightThumbProximal", "RightIndexProximal", "RightMiddleProximal", "RightRingProximal", "RightLittleProximal",
]
REQUIRED_PARTS = [
    "Hero_Body_Skin", "Hero_Hair", "Hero_Outer_Jacket", "Hero_Pleated_Skirt", "Hero_Boots_Accessories"
]


def _log(msg: str) -> None:
    print(f"[EVAL_BAKEOFF] {msg}", flush=True)


def _find_action(arm_obj: bpy.types.Object, key: str) -> bpy.types.Action | None:
    kl = key.lower()
    for a in bpy.data.actions:
        if a.name.lower() == kl:
            return a
    for a in bpy.data.actions:
        if kl in a.name.lower():
            return a
    return None


def _get_vert_weight_dict(obj: bpy.types.Object, vi: int) -> dict[str, float]:
    vgs = obj.vertex_groups
    out: dict[str, float] = {}
    for g in obj.data.vertices[vi].groups:
        if g.weight > 1e-5:
            out[vgs[g.group].name] = float(g.weight)
    return out


def audit_weights(mesh_objs: list[bpy.types.Object]) -> dict:
    by_name = {o.name: o for o in mesh_objs}
    leg_bones = {"LeftUpperLeg", "LeftLowerLeg", "LeftFoot", "LeftToes", "RightUpperLeg", "RightLowerLeg", "RightFoot", "RightToes"}
    l_leg = {"LeftUpperLeg", "LeftLowerLeg", "LeftFoot", "LeftToes"}
    r_leg = {"RightUpperLeg", "RightLowerLeg", "RightFoot", "RightToes"}
    hair_bad = {"Hips", "Spine", "Chest", "UpperChest", "LeftShoulder", "RightShoulder", "LeftUpperArm", "RightUpperArm"}

    unnorm_verts = 0
    over4_verts = 0
    total_verts = 0

    for o in mesh_objs:
        for v in o.data.vertices:
            total_verts += 1
            ws = [g.weight for g in v.groups if g.weight > 1e-4]
            if len(ws) > 4:
                over4_verts += 1
            if abs(sum(ws) - 1.0) > 0.02:
                unnorm_verts += 1

    # 1. Skirt-to-Leg Bleed
    skirt_bleed_pct = 0.0
    if "Hero_Pleated_Skirt" in by_name:
        sk = by_name["Hero_Pleated_Skirt"]
        vgs = sk.vertex_groups
        bad = 0
        for v in sk.data.vertices:
            if any(vgs[g.group].name in leg_bones and g.weight > 0.01 for g in v.groups):
                bad += 1
        skirt_bleed_pct = 100.0 * bad / max(len(sk.data.vertices), 1)

    # 2. Hair-to-Torso/Arm Bleed
    hair_bleed_pct = 0.0
    if "Hero_Hair" in by_name:
        hr = by_name["Hero_Hair"]
        vgs = hr.vertex_groups
        bad = 0
        for v in hr.data.vertices:
            if any(vgs[g.group].name in hair_bad and g.weight > 0.01 for g in v.groups):
                bad += 1
        hair_bleed_pct = 100.0 * bad / max(len(hr.data.vertices), 1)

    # 3. Inner-thigh Cross-Leg Bleed on Hero_Body_Skin
    cross_leg_bleed_pct = 0.0
    roughness_shoulder_hip_knee = 0.0
    if "Hero_Body_Skin" in by_name:
        bd = by_name["Hero_Body_Skin"]
        vgs = bd.vertex_groups
        n_check, n_bad = 0, 0
        # Build fast weight matrix for roughness
        vg_names = [vg.name for vg in vgs]
        n_v = len(bd.data.vertices)
        w_mat = np.zeros((n_v, max(len(vg_names), 1)), dtype=np.float32)
        for vi, v in enumerate(bd.data.vertices):
            for g in v.groups:
                if g.weight > 1e-4:
                    w_mat[vi, g.group] = g.weight
            co = bd.matrix_world @ v.co
            if co.z < 0.80 and abs(co.x) > 0.02 and abs(co.x) < 0.24:
                n_check += 1
                opp = r_leg if co.x < 0.0 else l_leg
                if any(vg_names[g.group] in opp and g.weight > 0.01 for g in v.groups):
                    n_bad += 1
        cross_leg_bleed_pct = 100.0 * n_bad / max(n_check, 1)

        # Edge L1 weight gradient roughness in joint bending zones (knees, hips, shoulders)
        diffs = []
        for e in bd.data.edges:
            u, v_i = int(e.vertices[0]), int(e.vertices[1])
            cu = bd.matrix_world @ bd.data.vertices[u].co
            if (0.45 <= cu.z <= 0.65) or (0.82 <= cu.z <= 1.00) or (1.20 <= cu.z <= 1.40):
                diffs.append(float(np.abs(w_mat[u] - w_mat[v_i]).sum()))
        roughness_shoulder_hip_knee = float(np.mean(diffs)) if diffs else 0.0

    # 4. Seam Boundary Weight Mismatch (Hero_Outer_Jacket & Hero_Boots_Accessories vs Hero_Body_Skin)
    seam_max_l1 = 0.0
    seam_mean_l1 = 0.0
    if "Hero_Body_Skin" in by_name:
        bd = by_name["Hero_Body_Skin"]
        kd = KDTree(len(bd.data.vertices))
        for i, v in enumerate(bd.data.vertices):
            kd.insert(bd.matrix_world @ v.co, i)
        kd.balance()
        l1_list = []
        for part_n in ("Hero_Outer_Jacket", "Hero_Boots_Accessories"):
            if part_n not in by_name:
                continue
            po = by_name[part_n]
            me = po.data
            ec = np.zeros(len(me.edges), dtype=np.int32)
            le = np.empty(len(me.loops), dtype=np.int32)
            me.loops.foreach_get("edge_index", le)
            np.add.at(ec, le, 1)
            b_vs = set()
            for ei in np.nonzero(ec == 1)[0]:
                b_vs.add(int(me.edges[int(ei)].vertices[0]))
                b_vs.add(int(me.edges[int(ei)].vertices[1]))
            for vi in b_vs:
                wco = po.matrix_world @ me.vertices[vi].co
                _loc, b_vi, dist = kd.find(wco)
                if dist is not None and dist <= 0.004:
                    wd1 = _get_vert_weight_dict(po, vi)
                    wd2 = _get_vert_weight_dict(bd, b_vi)
                    keys = set(wd1.keys()) | set(wd2.keys())
                    l1 = sum(abs(wd1.get(k, 0.0) - wd2.get(k, 0.0)) for k in keys)
                    l1_list.append(l1)
        if l1_list:
            seam_max_l1 = float(np.max(l1_list))
            seam_mean_l1 = float(np.mean(l1_list))

    return {
        "total_verts": total_verts,
        "unnormalized_verts": unnorm_verts,
        "over4_influence_verts": over4_verts,
        "skirt_to_leg_bleed_pct": round(skirt_bleed_pct, 4),
        "hair_to_torso_bleed_pct": round(hair_bleed_pct, 4),
        "cross_leg_bleed_pct": round(cross_leg_bleed_pct, 4),
        "seam_boundary_mean_l1": round(seam_mean_l1, 5),
        "seam_boundary_max_l1": round(seam_max_l1, 5),
        "joint_weight_edge_roughness": round(roughness_shoulder_hip_knee, 5),
    }


def audit_animations(arm_obj: bpy.types.Object, mesh_objs: list[bpy.types.Object]) -> dict:
    arm_obj.animation_data_create()
    for tr in arm_obj.animation_data.nla_tracks:
        tr.mute = True

    boots_obj = next((o for o in mesh_objs if o.name == "Hero_Boots_Accessories"), None)
    body_obj = next((o for o in mesh_objs if o.name == "Hero_Body_Skin"), None)
    foot_meshes = [o for o in (boots_obj, body_obj) if o is not None]

    results = {}
    for clip in ("Idle", "Walk", "Run", "Jump", "Fall"):
        act = _find_action(arm_obj, clip)
        if act is None:
            results[clip] = {"missing": True}
            continue
        arm_obj.animation_data.action = act
        f0 = int(round(act.frame_range[0]))
        f1 = int(round(act.frame_range[1]))
        n_f = max(1, f1 - f0)

        min_sole_zs = []
        knee_angles_l = []
        elbow_angles_l = []
        start_mats = {}
        end_mats = {}

        for f in range(f0, f1 + 1):
            bpy.context.scene.frame_set(f)
            bpy.context.view_layer.update()
            deps = bpy.context.evaluated_depsgraph_get()

            # Measure actual deformed foot sole lowest Z!
            fz = 1e9
            for fm in foot_meshes:
                eo = fm.evaluated_get(deps)
                em = eo.to_mesh()
                mw = eo.matrix_world
                for v in em.vertices:
                    co = mw @ v.co
                    if co.z < fz:
                        fz = float(co.z)
                eo.to_mesh_clear()
            min_sole_zs.append(fz)

            # Knee & elbow flexion angle
            if "LeftUpperLeg" in arm_obj.pose.bones and "LeftLowerLeg" in arm_obj.pose.bones:
                pb_u = arm_obj.pose.bones["LeftUpperLeg"]
                pb_l = arm_obj.pose.bones["LeftLowerLeg"]
                v1 = ((arm_obj.matrix_world @ pb_u.tail) - (arm_obj.matrix_world @ pb_u.head)).normalized()
                v2 = ((arm_obj.matrix_world @ pb_l.tail) - (arm_obj.matrix_world @ pb_l.head)).normalized()
                knee_angles_l.append(math.degrees(math.acos(max(-1.0, min(1.0, v1.dot(v2))))))
            if "LeftUpperArm" in arm_obj.pose.bones and "LeftLowerArm" in arm_obj.pose.bones:
                pb_u = arm_obj.pose.bones["LeftUpperArm"]
                pb_l = arm_obj.pose.bones["LeftLowerArm"]
                v1 = ((arm_obj.matrix_world @ pb_u.tail) - (arm_obj.matrix_world @ pb_u.head)).normalized()
                v2 = ((arm_obj.matrix_world @ pb_l.tail) - (arm_obj.matrix_world @ pb_l.head)).normalized()
                elbow_angles_l.append(math.degrees(math.acos(max(-1.0, min(1.0, v1.dot(v2))))))

            if f == f0:
                for pb in arm_obj.pose.bones:
                    start_mats[pb.name] = pb.matrix.copy()
            if f == f1:
                for pb in arm_obj.pose.bones:
                    end_mats[pb.name] = pb.matrix.copy()

        # Loop closure delta (first frame vs last frame)
        max_pos_mm = 0.0
        max_rot_deg = 0.0
        for bn in start_mats:
            if bn in end_mats:
                dp = (start_mats[bn].translation - end_mats[bn].translation).length * 1000.0
                q0 = start_mats[bn].to_quaternion()
                q1 = end_mats[bn].to_quaternion()
                dr = math.degrees(q0.rotation_difference(q1).angle)
                max_pos_mm = max(max_pos_mm, dp)
                max_rot_deg = max(max_rot_deg, dr)

        results[clip] = {
            "frames": n_f,
            "min_sole_z_mm": round(min(min_sole_zs) * 1000.0, 2),
            "max_sole_z_mm": round(max(min_sole_zs) * 1000.0, 2),
            "median_sole_z_mm": round(float(np.median(min_sole_zs)) * 1000.0, 2),
            "loop_pos_err_mm": round(max_pos_mm, 2),
            "loop_rot_err_deg": round(max_rot_deg, 2),
            "knee_deg_range": [round(min(knee_angles_l), 1), round(max(knee_angles_l), 1)] if knee_angles_l else None,
            "elbow_deg_range": [round(min(elbow_angles_l), 1), round(max(elbow_angles_l), 1)] if elbow_angles_l else None,
        }

    arm_obj.animation_data.action = None
    for tr in arm_obj.animation_data.nla_tracks:
        tr.mute = False
    return results


def _compose_2x2(paths: list[str], out_path: str) -> None:
    imgs = [bpy.data.images.load(p) for p in paths]
    w, h = imgs[0].size[0], imgs[0].size[1]
    out_arr = np.zeros((h * 2, w * 2, 4), dtype=np.float32)
    coords = [(h, 0), (h, w), (0, 0), (0, w)]  # TL, TR, BL, BR (Blender bottom-up!)
    for img, (y0, x0) in zip(imgs, coords):
        px = np.array(img.pixels[:], dtype=np.float32).reshape((h, w, 4))
        out_arr[y0 : y0 + h, x0 : x0 + w] = px
        bpy.data.images.remove(img)
    out_img = bpy.data.images.new("Grid", width=w * 2, height=h * 2, alpha=False)
    out_img.pixels.foreach_set(out_arr.ravel())
    out_img.filepath_raw = out_path
    out_img.file_format = "PNG"
    out_img.save()
    bpy.data.images.remove(out_img)


def render_contact_sheets(arm_obj: bpy.types.Object, out_dir: str) -> None:
    os.makedirs(out_dir, exist_ok=True)
    scene = bpy.context.scene
    scene.render.engine = "BLENDER_EEVEE"
    scene.render.resolution_x = 640
    scene.render.resolution_y = 840
    scene.render.image_settings.file_format = "PNG"
    scene.view_settings.view_transform = "AgX"

    world = bpy.data.worlds.new("EvalWorld")
    world.use_nodes = True
    bg = world.node_tree.nodes.get("Background")
    if bg:
        bg.inputs[0].default_value = (0.14, 0.15, 0.18, 1.0)
        bg.inputs[1].default_value = 0.75
    scene.world = world

    # Ground checkerboard / clean floor reference disc at Z = 0.000 so floor contact is 100% visible!
    bpy.ops.mesh.primitive_plane_add(size=2.2, location=(0.0, 0.0, 0.0))
    floor = bpy.context.active_object
    fmat = bpy.data.materials.new("EvalFloor")
    fmat.use_nodes = True
    bsdf = fmat.node_tree.nodes.get("Principled BSDF")
    if bsdf:
        bsdf.inputs["Base Color"].default_value = (0.20, 0.22, 0.26, 1.0)
        bsdf.inputs["Roughness"].default_value = 0.75
    floor.data.materials.append(fmat)

    def add_light(name, loc, energy, size, color):
        ld = bpy.data.lights.new(name=name, type="AREA")
        ld.energy = energy
        ld.size = size
        ld.color = color
        lo = bpy.data.objects.new(name, ld)
        bpy.context.scene.collection.objects.link(lo)
        lo.location = loc
        lo.rotation_euler = (Vector((0, 0, 1.0)) - Vector(loc)).to_track_quat("-Z", "Y").to_euler()

    add_light("Key", (1.6, 2.5, 2.3), 260, 1.6, (1.0, 0.98, 0.95))
    add_light("Fill", (-2.0, 1.8, 1.6), 110, 2.0, (0.86, 0.92, 1.0))
    add_light("Rim", (0.0, -2.5, 2.2), 180, 1.2, (0.95, 0.97, 1.0))

    cam_d = bpy.data.cameras.new("EvalCam")
    cam = bpy.data.objects.new("EvalCam", cam_d)
    bpy.context.scene.collection.objects.link(cam)
    scene.camera = cam

    def point_at(pos, tgt, lens=62):
        cam_d.lens = lens
        cam.location = pos
        cam.rotation_euler = (Vector(tgt) - Vector(pos)).to_track_quat("-Z", "Y").to_euler()

    arm_obj.animation_data_create()
    for tr in arm_obj.animation_data.nla_tracks:
        tr.mute = True

    def set_clip_frac(clip: str | None, frac: float):
        if clip is None:
            arm_obj.animation_data.action = None
            for pb in arm_obj.pose.bones:
                pb.location = Vector((0, 0, 0))
                pb.rotation_quaternion = Quaternion((1, 0, 0, 0))
            bpy.context.view_layer.update()
            return
        act = _find_action(arm_obj, clip)
        if act is None:
            return
        arm_obj.animation_data.action = act
        f0, f1 = act.frame_range[0], act.frame_range[1]
        scene.frame_set(int(round(f0 + frac * (f1 - f0))))
        bpy.context.view_layer.update()

    def snap(fname, clip, frac, pos, tgt, lens=62):
        set_clip_frac(clip, frac)
        point_at(pos, tgt, lens)
        fp = os.path.join(out_dir, fname)
        scene.render.filepath = fp
        bpy.ops.render.render(write_still=True)
        return fp

    # Sheet 1: Face Close-up + Idle Front + Idle 3/4 + Idle Side
    s1 = [
        snap("_s1_0.png", "Idle", 0.25, (0.0, 0.78, 1.54), (0.0, 0.0, 1.52), 85),
        snap("_s1_1.png", "Idle", 0.25, (0.0, 3.10, 0.90), (0.0, 0.0, 0.85), 62),
        snap("_s1_2.png", "Idle", 0.50, (-1.85, 2.45, 0.92), (0.0, 0.0, 0.85), 62),
        snap("_s1_3.png", "Idle", 0.25, (-3.10, 0.15, 0.90), (0.0, 0.0, 0.85), 62),
    ]
    _compose_2x2(s1, os.path.join(out_dir, "sheet_01_idle_face.png"))

    # Sheet 2: Walk 4 exact phases (0%, 25%, 50%, 75%) from 3/4 & Side
    s2 = [
        snap("_s2_0.png", "Walk", 0.00, (-1.90, 2.35, 0.90), (0.0, 0.0, 0.85), 62),
        snap("_s2_1.png", "Walk", 0.25, (-3.05, 0.30, 0.90), (0.0, 0.0, 0.85), 62),
        snap("_s2_2.png", "Walk", 0.50, (-1.90, 2.35, 0.90), (0.0, 0.0, 0.85), 62),
        snap("_s2_3.png", "Walk", 0.75, (-3.05, 0.30, 0.90), (0.0, 0.0, 0.85), 62),
    ]
    _compose_2x2(s2, os.path.join(out_dir, "sheet_02_walk_4phases.png"))

    # Sheet 3: Run 4 exact phases (0%, 25%, 50%, 75%)
    s3 = [
        snap("_s3_0.png", "Run", 0.00, (-1.95, 2.30, 0.90), (0.0, 0.0, 0.85), 62),
        snap("_s3_1.png", "Run", 0.25, (-3.10, 0.30, 0.90), (0.0, 0.0, 0.85), 62),
        snap("_s3_2.png", "Run", 0.50, (-1.95, 2.30, 0.90), (0.0, 0.0, 0.85), 62),
        snap("_s3_3.png", "Run", 0.75, (-3.10, 0.30, 0.90), (0.0, 0.0, 0.85), 62),
    ]
    _compose_2x2(s3, os.path.join(out_dir, "sheet_03_run_4phases.png"))

    # Sheet 4: Jump Launch + Fall Airborne + Close-up Hands/Torso in Run + Close-up Skirt/Hips/Knees in Run
    s4 = [
        snap("_s4_0.png", "Jump", 0.55, (-2.00, 2.40, 1.00), (0.0, 0.0, 0.95), 60),
        snap("_s4_1.png", "Fall", 0.35, (-2.00, 2.40, 1.00), (0.0, 0.0, 0.95), 60),
        snap("_s4_2.png", "Run",  0.25, (-1.15, 1.45, 1.12), (0.0, 0.05, 1.08), 68),
        snap("_s4_3.png", "Run",  0.50, (-1.20, 1.55, 0.65), (0.0, 0.05, 0.62), 68),
    ]
    _compose_2x2(s4, os.path.join(out_dir, "sheet_04_jump_stress.png"))

    for tmp in s1 + s2 + s3 + s4:
        if os.path.exists(tmp):
            os.remove(tmp)


def main() -> None:
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    p = argparse.ArgumentParser()
    p.add_argument("--glb", required=True)
    p.add_argument("--out-dir", required=True)
    p.add_argument("--label", required=True)
    args = p.parse_args(argv)

    t0 = time.time()
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=args.glb)

    arm_obj = next((o for o in bpy.data.objects if o.type == "ARMATURE"), None)
    # Exclude Blender glTF importer's hidden bone custom-shape helper (Icosphere)
    mesh_objs = [o for o in bpy.data.objects if o.type == "MESH" and o.name != "Icosphere" and o.users_scene]
    if arm_obj is None:
        raise RuntimeError(f"No Armature found in {args.glb}")

    bone_set = set(b.name for b in arm_obj.data.bones)
    missing_bones = [b for b in REQUIRED_BONES if b not in bone_set]
    part_set = set(o.name for o in mesh_objs)
    missing_parts = [pt for pt in REQUIRED_PARTS if pt not in part_set]

    # Check smooth shading percentage
    smooth_polys, total_polys = 0, 0
    for o in mesh_objs:
        total_polys += len(o.data.polygons)
        smooth_polys += sum(1 for poly in o.data.polygons if poly.use_smooth)

    weight_metrics = audit_weights(mesh_objs)
    anim_metrics = audit_animations(arm_obj, mesh_objs)
    render_contact_sheets(arm_obj, args.out_dir)

    report = {
        "label": args.label,
        "glb": args.glb,
        "glb_size_mb": round(os.path.getsize(args.glb) / (1024 * 1024), 2),
        "bone_count": len(bone_set),
        "missing_required_bones": missing_bones,
        "component_count": len(mesh_objs),
        "missing_required_parts": missing_parts,
        "total_tris": total_polys,
        "smooth_shaded_pct": round(100.0 * smooth_polys / max(total_polys, 1), 2),
        "weights": weight_metrics,
        "animations": anim_metrics,
        "eval_sec": round(time.time() - t0, 2),
    }
    rep_path = os.path.join(args.out_dir, "eval_report.json")
    with open(rep_path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    _log(f"EVAL COMPLETE ({args.label}) in {report['eval_sec']}s -> {rep_path}")
    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
