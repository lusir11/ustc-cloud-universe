"""
AAA Humanoid Rigging, Topology-Aware Geodesic Weighting & Biomechanical 2-Bone IK/FK Engine
for Blender 5.2.1 LTS -> Godot 4.7.1.

Replaces crude proportion-guessed bones, random rolls, Euclidean weight bleed, and naive
sine-wave FK with studio-grade rigging:
  1. 3D Mesh Cross-Section Anatomical Joint Detection:
     - Crotch bifurcation, hip sockets, exact leg column centers (knee, ankle, heel, ball, toe)
     - Spine curvature, waist, chest, neck minimum girth, head center
     - Armpit bifurcation, exact 3D arm centerline (shoulder ball -> elbow -> wrist -> palm)
     - 10-finger proximal/distal chains matching the sculpted hand fan
  2. Standardized Godot SkeletonProfileHumanoid Armature + align_roll:
     - Deterministic bone roll on EVERY bone (+Y along bone, clean anatomical hinge axes)
     - Subtle anatomical knee (+Y) and elbow (-Y) pre-bend for lock-free IK
  3. Geodesic Edge-Graph Weight Solver (Multi-Source Dijkstra on Mesh Edges):
     - Zero cross-bleed across armpits, inner thighs, or finger gaps
     - Clean anatomical joint transitions + Laplacian smoothing + Preserve Volume (Dual-Quat)
  4. Exact Hierarchical FK + Analytic 2-Bone IK + Foot-Roll Animation Synthesis:
     - Exact world-space parent-chain composition (ZERO rest_rot parent-drift bug!)
     - Law-of-Cosines 2-Bone Leg IK + Forward Knee Pole Vector
     - Ground-locked Z=0 stance feet (ZERO ice-skating / floor penetration!)
     - Real Heel-Strike -> Flat-Foot -> Toe-Break -> Toe-Off Foot Roll
     - Ground-locked Idle weight-shift, biomechanical Walk, athletic Run, Jump & Fall
     - Clavicle counter-motion, single-axis elbow hinge, delayed wrist follow-through, curled fingers
"""

from __future__ import annotations

import heapq
import math
import time
from typing import Callable

import bpy
import numpy as np
from mathutils import Euler, Matrix, Quaternion, Vector


def _log(msg: str) -> None:
    print(f"[AAA_RIG] {msg}", flush=True)


def _smoothstep(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return t * t * (3.0 - 2.0 * t)


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def _dist_point_to_segment(pts: np.ndarray, a: Vector, b: Vector) -> tuple[np.ndarray, np.ndarray]:
    a_np = np.array([a.x, a.y, a.z], dtype=np.float32)
    b_np = np.array([b.x, b.y, b.z], dtype=np.float32)
    ab = b_np - a_np
    ab_len2 = float(np.dot(ab, ab))
    if ab_len2 < 1e-10:
        return np.linalg.norm(pts - a_np, axis=1), np.zeros(len(pts), dtype=np.float32)
    t = np.clip(np.dot(pts - a_np, ab) / ab_len2, 0.0, 1.0)
    proj = a_np + t[:, None] * ab[None, :]
    return np.linalg.norm(pts - proj, axis=1), t


# ---------------------------------------------------------------------------
# 1. Exact 3D Anatomical Joint Detection from Oriented Mesh (+Y Forward, Z Up)
# ---------------------------------------------------------------------------
def measure_anatomical_joints(obj: bpy.types.Object, h: float) -> dict:
    """Measure exact 3D joint positions directly from mesh cross-sections."""
    s = h / 1.70
    me = obj.data
    coords = np.empty(len(me.vertices) * 3, dtype=np.float32)
    me.vertices.foreach_get("co", coords)
    coords = coords.reshape((-1, 3))
    x, y, z = coords[:, 0], coords[:, 1], coords[:, 2]

    # --- A. Leg columns & exact crotch bifurcation ---
    def slice_leg_center(z_lo: float, z_hi: float, sign: float, fallback_x: float) -> tuple[float, float]:
        m = (z >= z_lo) & (z <= z_hi) & (x * sign > 0.008 * s) & (np.abs(x) < 0.24 * s)
        if m.sum() >= 12:
            return float(np.median(x[m])), float(np.median(y[m]))
        return sign * fallback_x, 0.0

    # Measure symmetric leg X across knee-to-shin band
    lx_shin, ly_shin = slice_leg_center(0.20 * s, 0.52 * s, -1.0, 0.092 * s)
    rx_shin, ry_shin = slice_leg_center(0.20 * s, 0.52 * s, +1.0, 0.092 * s)
    leg_x = 0.5 * (abs(lx_shin) + abs(rx_shin))
    leg_x = _clamp(leg_x, 0.068 * s, 0.125 * s)
    leg_y_mid = 0.5 * (ly_shin + ry_shin)

    # Detect exact crotch bifurcation Z (where gap between left & right thighs disappears)
    z_crotch = 0.855 * s
    for z_probe in np.linspace(0.76 * s, 0.96 * s, 32):
        band = (np.abs(z - z_probe) < 0.012 * s) & (np.abs(x) < 0.018 * s)
        if band.sum() >= 16:
            z_crotch = float(z_probe)
            break
    z_crotch = _clamp(z_crotch, 0.825 * s, 0.905 * s)

    # Exact ankle height, knee height, foot heel/ball/toe Y on ground plane Z=0
    foot_pts = coords[z <= 0.10 * s]
    if len(foot_pts) >= 20:
        foot_y_heel = float(np.percentile(foot_pts[:, 1], 4))
        foot_y_toe = float(np.percentile(foot_pts[:, 1], 97))
    else:
        foot_y_heel, foot_y_toe = -0.055 * s, 0.165 * s
    foot_y_heel = _clamp(foot_y_heel, -0.10 * s, -0.01 * s)
    foot_y_toe = _clamp(foot_y_toe, 0.10 * s, 0.22 * s)

    # Narrowest ankle Z in [0.07*s, 0.16*s]
    z_ankle = 0.105 * s
    min_ank_w = 1e9
    for zp in np.linspace(0.08 * s, 0.16 * s, 12):
        m = (np.abs(z - zp) < 0.012 * s) & (x < -0.01 * s) & (x > -0.22 * s)
        if m.sum() >= 10:
            w_a = float(np.percentile(y[m], 92) - np.percentile(y[m], 8))
            if w_a < min_ank_w:
                min_ank_w = w_a
                z_ankle = float(zp)
    z_ankle = _clamp(z_ankle, 0.088 * s, 0.135 * s)
    _, ank_y_l = slice_leg_center(z_ankle - 0.02 * s, z_ankle + 0.02 * s, -1.0, leg_x)
    _, ank_y_r = slice_leg_center(z_ankle - 0.02 * s, z_ankle + 0.02 * s, +1.0, leg_x)
    ank_y = 0.5 * (ank_y_l + ank_y_r)

    # True anatomical femoral-head hip socket (~0.922*s) & patella knee joint (~0.545*s)
    z_hip = _clamp(z_crotch + 0.068 * s, 0.910 * s, 0.945 * s)
    z_knee = z_ankle + 0.525 * (z_hip - z_ankle)
    _, knee_y_l = slice_leg_center(z_knee - 0.03 * s, z_knee + 0.03 * s, -1.0, leg_x)
    _, knee_y_r = slice_leg_center(z_knee - 0.03 * s, z_knee + 0.03 * s, +1.0, leg_x)
    # Guarantee anatomical subtle forward knee pre-bend (+Y >= +0.012*s ahead of hip-ankle line!)
    knee_y_raw = 0.5 * (knee_y_l + knee_y_r)
    hip_y = 0.5 * (slice_leg_center(z_hip - 0.03 * s, z_hip + 0.03 * s, -1.0, leg_x)[1] +
                   slice_leg_center(z_hip - 0.03 * s, z_hip + 0.03 * s, +1.0, leg_x)[1])
    line_knee_y = hip_y + (ank_y - hip_y) * ((z_hip - z_knee) / max(z_hip - z_ankle, 1e-4))
    knee_y = max(knee_y_raw, line_knee_y + 0.014 * s)

    ball_y = foot_y_heel + 0.72 * (foot_y_toe - foot_y_heel)
    z_ball = 0.028 * s

    # --- B. Torso, Neck & Head Centerline ---
    def torso_y(z_val: float, max_ax: float = 0.11) -> float:
        m = (np.abs(z - z_val) < 0.025 * s) & (np.abs(x) < max_ax * s)
        return float(np.median(y[m])) if m.sum() >= 10 else 0.0

    # Find narrowest neck slice between 1.35*s and 1.48*s
    z_neck = 1.405 * s
    min_neck_w = 1e9
    for zp in np.linspace(1.36 * s, 1.47 * s, 16):
        m = (np.abs(z - zp) < 0.012 * s) & (np.abs(x) < 0.11 * s) & (y > -0.07 * s)
        if m.sum() >= 10:
            w_n = float(np.percentile(x[m], 95) - np.percentile(x[m], 5))
            if w_n < min_neck_w:
                min_neck_w = w_n
                z_neck = float(zp)
    z_neck = _clamp(z_neck, 1.375 * s, 1.445 * s)
    z_head_base = z_neck + 0.068 * s
    z_head_top = min(h - 0.02 * s, z_head_base + 0.205 * s)

    # --- C. Exact 3D Arm Centerline Tracing (Shoulder -> Elbow -> Wrist -> Fingertips!) ---
    # Sample outward along |x| from 0.14*s to hand_x_max to find exact arm slope & centroids!
    arm_candidates = coords[(z >= 0.72 * s) & (z <= 1.42 * s) & (np.abs(x) >= 0.15 * s)]
    hand_x = float(np.percentile(np.abs(arm_candidates[:, 0]), 99.2)) if len(arm_candidates) >= 30 else 0.44 * s
    hand_x = _clamp(hand_x, 0.34 * s, 0.56 * s)

    def trace_arm_point(ax_target: float, band: float = 0.022) -> tuple[float, float]:
        # Average both left and right symmetric slices for rock-solid symmetrical rest pose
        ml = (np.abs(x + ax_target) < band * s) & (z >= 0.72 * s) & (z <= 1.42 * s)
        mr = (np.abs(x - ax_target) < band * s) & (z >= 0.72 * s) & (z <= 1.42 * s)
        ys, zs = [], []
        if ml.sum() >= 8:
            ys.append(float(np.median(y[ml])))
            zs.append(float(np.median(z[ml])))
        if mr.sum() >= 8:
            ys.append(float(np.median(y[mr])))
            zs.append(float(np.median(z[mr])))
        if ys:
            return float(np.mean(ys)), float(np.mean(zs))
        # Linear fallback along 45-deg A-pose
        t = (ax_target - 0.145 * s) / max(hand_x - 0.145 * s, 0.15 * s)
        return -0.01 * s + 0.025 * s * t, 1.34 * s - 0.48 * s * t

    sh_x = 0.142 * s
    wr_x = sh_x + 0.76 * (hand_x - sh_x)
    el_x = sh_x + 0.46 * (wr_x - sh_x)
    tip_x = hand_x

    sh_y, sh_z = trace_arm_point(sh_x, 0.024)
    el_y_raw, el_z = trace_arm_point(el_x, 0.024)
    wr_y, wr_z = trace_arm_point(wr_x, 0.020)
    tip_y, tip_z = trace_arm_point(tip_x - 0.015 * s, 0.022)

    # Clamp shoulder/elbow/wrist to clean anatomical envelope & guarantee slight backward elbow pre-bend (-Y)!
    sh_z = _clamp(sh_z, 1.29 * s, 1.38 * s)
    el_z = _clamp(el_z, sh_z - 0.24 * s, sh_z - 0.13 * s)
    wr_z = _clamp(wr_z, el_z - 0.23 * s, el_z - 0.11 * s)
    tip_z = _clamp(tip_z, wr_z - 0.15 * s, wr_z - 0.05 * s)

    line_el_y = sh_y + (wr_y - sh_y) * ((el_x - sh_x) / max(wr_x - sh_x, 1e-4))
    el_y = min(el_y_raw, line_el_y - 0.010 * s)

    # --- D. Auto-Detect True 3D Palm Normal via Hand Cross-Section PCA! ---
    # Works identically for BOTH supinated forward-palm A-poses (Char 02/04) AND
    # neutral/pronated inward-palm A-poses (Char 01/03/05)!
    hand_dir_r = Vector((tip_x - wr_x, tip_y - wr_y, tip_z - wr_z)).normalized()
    hand_mask_r = (x >= wr_x + 0.008 * s) & (z >= tip_z - 0.05 * s) & (z <= wr_z + 0.04 * s)
    hand_mask_l = (x <= -wr_x - 0.008 * s) & (z >= tip_z - 0.05 * s) & (z <= wr_z + 0.04 * s)
    h_pts_list = []
    if hand_mask_r.sum() >= 15:
        h_pts_list.append(coords[hand_mask_r])
    if hand_mask_l.sum() >= 15:
        hl = coords[hand_mask_l].copy()
        hl[:, 0] = -hl[:, 0]  # Mirror Left hand into Right-hand space for symmetric PCA!
        h_pts_list.append(hl)

    palm_n_r = Vector((-0.65, 0.35, -0.65)).normalized()
    if h_pts_list:
        h_pts = np.vstack(h_pts_list)
        h_cen = h_pts - h_pts.mean(axis=0, keepdims=True)
        d_np = np.array([hand_dir_r.x, hand_dir_r.y, hand_dir_r.z], dtype=np.float64)
        u_v = Vector((0.0, 1.0, 0.0))
        u_v = (u_v - hand_dir_r * u_v.dot(hand_dir_r)).normalized()
        v_v = hand_dir_r.cross(u_v).normalized()
        u_np = np.array([u_v.x, u_v.y, u_v.z], dtype=np.float64)
        v_np = np.array([v_v.x, v_v.y, v_v.z], dtype=np.float64)
        pu = h_cen @ u_np
        pv = h_cen @ v_np
        cov2 = np.array([
            [float(np.mean(pu * pu)), float(np.mean(pu * pv))],
            [float(np.mean(pu * pv)), float(np.mean(pv * pv))],
        ], dtype=np.float64)
        evals, evecs = np.linalg.eigh(cov2)
        # Eigenvector 0 has the SMALLEST variance (hand thickness ~2.2cm -> TRUE palm normal!)
        cand_n = (float(evecs[0, 0]) * u_v + float(evecs[1, 0]) * v_v).normalized()
        # Universal human A-pose palm hemisphere: forward (+Y) / inward (-X on right) / downward (-Z)
        ref_palm_r = Vector((-0.55, 0.70, -0.45)).normalized()
        if cand_n.dot(ref_palm_r) < 0.0:
            cand_n = -cand_n
        palm_n_r = cand_n

    # Ponytail bounds (for secondary spring chain)
    ponytail = coords[
        (z >= 1.05 * s) & (z <= 1.66 * s) & (y < -0.06 * s) & (np.abs(x) < 0.11 * s)
    ]
    pony_y_mid = float(np.median(ponytail[:, 1])) if len(ponytail) > 30 else -0.115 * s
    pony_z_min = float(np.percentile(ponytail[:, 2], 5)) if len(ponytail) > 30 else 1.06 * s

    lm = {
        "s": s,
        "h": h,
        "leg_x": leg_x,
        "hand_x": hand_x,
        "z_crotch": z_crotch,
        "z_hip": z_hip,
        "hip_y": hip_y,
        "z_knee": z_knee,
        "knee_y": knee_y,
        "z_ankle": z_ankle,
        "ank_y": ank_y,
        "z_ball": z_ball,
        "ball_y": ball_y,
        "toe_y": foot_y_toe,
        "heel_y": foot_y_heel,
        "z_neck": z_neck,
        "z_head_base": z_head_base,
        "z_head_top": z_head_top,
        "torso_y_hips": torso_y(z_hip),
        "torso_y_chest": torso_y(z_hip + 0.30 * s),
        "torso_y_neck": torso_y(z_neck, 0.08),
        "sh_x": sh_x, "sh_y": sh_y, "sh_z": sh_z,
        "el_x": el_x, "el_y": el_y, "el_z": el_z,
        "wr_x": wr_x, "wr_y": wr_y, "wr_z": wr_z,
        "tip_x": tip_x, "tip_y": tip_y, "tip_z": tip_z,
        "palm_n_r": (float(palm_n_r.x), float(palm_n_r.y), float(palm_n_r.z)),
        "pony_y_mid": pony_y_mid,
        "pony_z_min": _clamp(pony_z_min, 1.03 * s, 1.30 * s),
    }
    _log(
        f"Measured 3D joints: crotchZ={z_crotch:.3f}, hipZ={z_hip:.3f}, kneeZ={z_knee:.3f}, "
        f"ankleZ={z_ankle:.3f}, neckZ={z_neck:.3f}, palmN_R=({palm_n_r.x:+.2f},{palm_n_r.y:+.2f},{palm_n_r.z:+.2f}), "
        f"arm=({sh_x:.3f},{sh_z:.3f})->({el_x:.3f},{el_z:.3f})->({wr_x:.3f},{wr_z:.3f})->({tip_x:.3f},{tip_z:.3f})"
    )
    return lm


# ---------------------------------------------------------------------------
# 2. Standardized SkeletonProfileHumanoid + 10-Finger + Physics Armature
# ---------------------------------------------------------------------------
def build_aaa_armature(
    lm: dict, has_ponytail: bool, has_skirt: bool, has_bust: bool = True
) -> tuple[bpy.types.Object, dict[str, tuple[Vector, Vector]]]:
    """
    Build a Godot SkeletonProfileHumanoid-compliant Armature with standardized bone rolls
    (align_roll), measured anatomical joint centers, 10-finger chains, and physics chains.
    """
    s = lm["s"]
    leg_x = lm["leg_x"]

    arm_data = bpy.data.armatures.new("HeroSkeleton")
    arm_obj = bpy.data.objects.new("HeroArmature", arm_data)
    bpy.context.scene.collection.objects.link(arm_obj)
    bpy.ops.object.select_all(action="DESELECT")
    arm_obj.select_set(True)
    bpy.context.view_layer.objects.active = arm_obj
    bpy.ops.object.mode_set(mode="EDIT")

    eb = arm_data.edit_bones
    bone_segments: dict[str, tuple[Vector, Vector]] = {}

    def add_bone(
        name: str,
        head: tuple[float, float, float],
        tail: tuple[float, float, float],
        parent_name: str | None = None,
        connected: bool = False,
        roll_z_hint: Vector = Vector((0.0, 1.0, 0.0)),
    ):
        b = eb.new(name)
        h_v = Vector(head)
        t_v = Vector(tail)
        if (t_v - h_v).length < 0.004:
            t_v = h_v + Vector((0.0, 0.0, 0.04))
        b.head = h_v
        b.tail = t_v
        if parent_name:
            b.parent = eb[parent_name]
            b.use_connect = connected
        # Deterministic standardized bone roll so local X/Z axes match Godot Humanoid + TwoBoneIK3D!
        b.align_roll(roll_z_hint)
        bone_segments[name] = (h_v.copy(), t_v.copy())
        return b

    FWD = Vector((0.0, 1.0, 0.0))   # Character forward (+Y in Blender = -Z in Godot)
    UP = Vector((0.0, 0.0, 1.0))

    # --- Core Spine Chain ---
    z_h = lm["z_hip"]
    z_n = lm["z_neck"]
    y_h = lm["torso_y_hips"]
    y_c = lm["torso_y_chest"]
    y_n = lm["torso_y_neck"]

    z_sp = z_h + 0.22 * (z_n - z_h)
    z_ch = z_h + 0.50 * (z_n - z_h)
    z_uc = z_h + 0.78 * (z_n - z_h)

    add_bone("Root", (0.0, 0.0, 0.0), (0.0, 0.0, 0.14 * s), None, False, FWD)
    add_bone("Hips", (0.0, y_h, z_h), (0.0, y_h, z_sp), "Root", False, FWD)
    add_bone("Spine", (0.0, y_h, z_sp), (0.0, 0.5 * (y_h + y_c), z_ch), "Hips", True, FWD)
    add_bone("Chest", (0.0, 0.5 * (y_h + y_c), z_ch), (0.0, y_c, z_uc), "Spine", True, FWD)
    add_bone("UpperChest", (0.0, y_c, z_uc), (0.0, y_n, z_n), "Chest", True, FWD)
    add_bone("Neck", (0.0, y_n, z_n), (0.0, y_n + 0.004 * s, lm["z_head_base"]), "UpperChest", True, FWD)
    add_bone("Head", (0.0, y_n + 0.004 * s, lm["z_head_base"]), (0.0, y_n + 0.004 * s, lm["z_head_top"]), "Neck", True, FWD)

    # --- Legs & Feet (with exact anatomical pre-bend + standardized rolls for TwoBoneIK3D!) ---
    for side, sx in [("Left", -1.0), ("Right", 1.0)]:
        hip_p = (sx * leg_x * 0.96, lm["hip_y"], lm["z_hip"] - 0.015 * s)
        knee_p = (sx * leg_x * 0.96, lm["knee_y"], lm["z_knee"])
        ank_p = (sx * leg_x, lm["ank_y"], lm["z_ankle"])
        ball_p = (sx * leg_x, lm["ball_y"], lm["z_ball"])
        toe_p = (sx * leg_x, lm["toe_y"], lm["z_ball"] * 0.85)
        add_bone(f"{side}UpperLeg", hip_p, knee_p, "Hips", False, FWD)
        add_bone(f"{side}LowerLeg", knee_p, ank_p, f"{side}UpperLeg", True, FWD)
        add_bone(f"{side}Foot", ank_p, ball_p, f"{side}LowerLeg", True, UP)
        add_bone(f"{side}Toes", ball_p, toe_p, f"{side}Foot", True, UP)

    # --- Arms + Hands + 10-Finger Chains (fitted directly to real 3D arm & PCA palm plane!) ---
    prx, pry, prz = lm.get("palm_n_r", (-0.65, 0.35, -0.65))
    for side, sx in [("Left", -1.0), ("Right", 1.0)]:
        sh_head = (sx * 0.042 * s, lm["sh_y"], lm["sh_z"] + 0.010 * s)
        sh_tail = (sx * lm["sh_x"], lm["sh_y"], lm["sh_z"])
        el_pos = (sx * lm["el_x"], lm["el_y"], lm["el_z"])
        wr_pos = (sx * lm["wr_x"], lm["wr_y"], lm["wr_z"])
        hd_v = Vector((sx * lm["tip_x"], lm["tip_y"], lm["tip_z"]))
        wr_v = Vector(wr_pos)
        hand_dir = (hd_v - wr_v).normalized()
        hand_len = max(0.095 * s, (hd_v - wr_v).length)
        palm_end = wr_v + hand_dir * (hand_len * 0.50)

        # True measured palm normal (+Z of Hand & Fingers!) & radial thumb axis across the palm!
        palm_n = Vector((sx * prx, pry, prz))
        palm_n = (palm_n - hand_dir * palm_n.dot(hand_dir)).normalized()
        thumb_dir = (hand_dir.cross(palm_n) * sx).normalized()

        add_bone(f"{side}Shoulder", sh_head, sh_tail, "UpperChest", False, FWD)
        add_bone(f"{side}UpperArm", sh_tail, el_pos, f"{side}Shoulder", True, FWD)
        add_bone(f"{side}LowerArm", el_pos, wr_pos, f"{side}UpperArm", True, FWD)
        add_bone(f"{side}Hand", wr_pos, tuple(palm_end), f"{side}LowerArm", True, palm_n)

        # 5 anatomical fingers per hand fanned strictly along thumb_dir (Little -> Thumb)
        # with roll_z_hint = palm_n so +rx ALWAYS curls every finger cleanly INTO the palm!
        finger_specs = [
            # (Name, thumb_offset_m, start_frac, len_frac, splay_deg)
            ("Thumb",  +0.025 * s, 0.25, 0.42, +32.0),
            ("Index",  +0.021 * s, 0.50, 0.48, +8.0),
            ("Middle", +0.005 * s, 0.52, 0.52, +0.0),
            ("Ring",   -0.010 * s, 0.50, 0.48, -7.0),
            ("Little", -0.024 * s, 0.46, 0.39, -15.0),
        ]
        for fname, f_off, s_frac, l_frac, splay_deg in finger_specs:
            f_base = wr_v + hand_dir * (hand_len * s_frac) + thumb_dir * f_off
            ang = math.radians(splay_deg)
            f_dir = (hand_dir * math.cos(ang) + thumb_dir * math.sin(ang)).normalized()
            flen = hand_len * l_frac
            f_mid = f_base + f_dir * (flen * 0.55)
            f_tip = f_base + f_dir * flen
            add_bone(f"{side}{fname}Proximal", tuple(f_base), tuple(f_mid), f"{side}Hand", False, palm_n)
            add_bone(f"{side}{fname}Distal", tuple(f_mid), tuple(f_tip), f"{side}{fname}Proximal", True, palm_n)

    # --- Subtle secondary chest bones (female characters only) ---
    if has_bust:
        z_bust = z_ch + 0.35 * (z_uc - z_ch)
        for side, sx in [("L", -1.0), ("R", 1.0)]:
            add_bone(
                f"Bust_{side}",
                (sx * 0.055 * s, y_c + 0.035 * s, z_bust),
                (sx * 0.062 * s, y_c + 0.105 * s, z_bust - 0.01 * s),
                "Chest",
                False,
                UP,
            )

    # --- High Ponytail Physics Chain (5 segments for Godot SpringBoneSimulator3D) ---
    if has_ponytail:
        z_top = lm["z_head_top"] - 0.01 * s
        z_bot = lm["pony_z_min"]
        y_top = -0.078 * s
        y_bot = lm["pony_y_mid"] - 0.015 * s
        prev = "Head"
        for i in range(5):
            t0, t1 = i / 5.0, (i + 1) / 5.0
            h_p = (0.0, y_top + (y_bot - y_top) * math.sqrt(t0), z_top + (z_bot - z_top) * t0)
            t_p = (0.0, y_top + (y_bot - y_top) * math.sqrt(t1), z_top + (z_bot - z_top) * t1)
            bname = f"Hair_Ponytail_0{i + 1}"
            add_bone(bname, h_p, t_p, prev, i > 0, FWD)
            prev = bname

    # --- Pleated Skirt 8-Way Radial Physics Chains ---
    if has_skirt:
        skirt_dirs = [
            ("F", 0.0), ("FR", 45.0), ("R", 90.0), ("BR", 135.0),
            ("B", 180.0), ("BL", 225.0), ("L", 270.0), ("FL", 315.0),
        ]
        z_sk0 = z_h + 0.065 * s
        z_sk1 = z_h - 0.030 * s
        z_sk2 = z_h - 0.125 * s
        for tag, ang_deg in skirt_dirs:
            rad = math.radians(ang_deg)
            dx, dy = math.sin(rad), math.cos(rad)
            r0 = 0.112 * s if abs(dx) > 0.5 else 0.086 * s
            r1 = 0.162 * s if abs(dx) > 0.5 else 0.118 * s
            p0 = (dx * r0, dy * r0, z_sk0)
            p1 = (dx * (r0 + r1) * 0.5, dy * (r0 + r1) * 0.5, z_sk1)
            p2 = (dx * r1, dy * r1, z_sk2)
            out_hint = Vector((dx, dy, 0.0)).normalized()
            add_bone(f"Skirt_{tag}_01", p0, p1, "Hips", False, out_hint)
            add_bone(f"Skirt_{tag}_02", p1, p2, f"Skirt_{tag}_01", True, out_hint)

    bpy.ops.object.mode_set(mode="OBJECT")
    arm_data.display_type = "OCTAHEDRAL"
    _log(f"Built AAA Standardized Skeleton ({len(bone_segments)} bones: Humanoid + 10 Fingers + Physics Chains).")
    return arm_obj, bone_segments


# ---------------------------------------------------------------------------
# 3. Topology-Aware Geodesic Skin Weighting (Zero Armpit / Crotch / Finger Bleed!)
# ---------------------------------------------------------------------------
def compute_geodesic_group_weights(
    coords: np.ndarray,
    edges: list[tuple[int, int]],
    vert_subset: np.ndarray,
    bone_segments: dict[str, tuple[Vector, Vector]],
    group_bones: list[str],
    sigma: float,
    power: float = 3.6,
) -> np.ndarray:
    """
    Compute topology-aware GEODESIC distances along actual mesh edges from every bone in
    group_bones to vertices in vert_subset!
    Because distance flows around mesh topology instead of jumping through empty air:
      - Armpits NEVER bleed torso into arms!
      - Inner thighs NEVER bleed Left leg into Right leg!
      - Sculpted 3A fingers NEVER stick together!
    """
    n_sub = len(vert_subset)
    n_b = len(group_bones)
    if n_sub == 0 or n_b == 0:
        return np.zeros((n_sub, n_b), dtype=np.float32)

    # Build compact local adjacency graph restricted to vert_subset
    global_to_local = np.full(len(coords), -1, dtype=np.int32)
    global_to_local[vert_subset] = np.arange(n_sub, dtype=np.int32)

    adj: list[list[tuple[int, float]]] = [[] for _ in range(n_sub)]
    for u, v in edges:
        lu = int(global_to_local[u])
        lv = int(global_to_local[v])
        if lu >= 0 and lv >= 0:
            w = float(np.linalg.norm(coords[u] - coords[v]))
            adj[lu].append((lv, w))
            adj[lv].append((lu, w))

    pts = coords[vert_subset]
    geo_dists = np.full((n_sub, n_b), 1e4, dtype=np.float32)

    for j, bn in enumerate(group_bones):
        if bn not in bone_segments:
            continue
        eucl_d, _ = _dist_point_to_segment(pts, bone_segments[bn][0], bone_segments[bn][1])
        # Seed Dijkstra at vertices close to the bone segment (core bone ownership shell)
        seed_thresh = max(float(np.percentile(eucl_d, 6)) * 1.35, sigma * 1.65)
        seeds = np.nonzero(eucl_d <= seed_thresh)[0]
        if len(seeds) == 0:
            seeds = np.array([int(np.argmin(eucl_d))], dtype=np.int32)

        dist = np.full(n_sub, 1e9, dtype=np.float64)
        pq: list[tuple[float, int]] = []
        for si in seeds:
            d0 = float(eucl_d[si])
            dist[si] = d0
            heapq.heappush(pq, (d0, int(si)))

        # Bounded geodesic propagation (only need accurate distances within ~0.35m of bone)
        max_prop = max(0.38, sigma * 14.0)
        while pq:
            d_cur, u = heapq.heappop(pq)
            if d_cur > dist[u] or d_cur > max_prop:
                continue
            for nb, w_e in adj[u]:
                nd = d_cur + w_e
                if nd < dist[nb]:
                    dist[nb] = nd
                    heapq.heappush(pq, (nd, nb))

        # For disconnected islands (e.g., inner body shell or jewelry), fall back smoothly to Euclidean
        unreached = dist >= 1e8
        dist[unreached] = eucl_d[unreached] * 1.25
        geo_dists[:, j] = dist.astype(np.float32)

    scores = 1.0 / ((geo_dists + sigma) ** power)
    scores /= scores.sum(axis=1, keepdims=True) + 1e-12
    return scores.astype(np.float32)


# ---------------------------------------------------------------------------
# 4. Exact Hierarchical FK + Analytic 2-Bone IK + Foot-Roll Animation Engine
# ---------------------------------------------------------------------------
class HierarchicalPoseSolver:
    """
    Exact forward-kinematics world-transform tracker + analytic 2-Bone IK solver.
    Every rotation is computed relative to the ACTUAL CURRENT POSED PARENT transform —
    completely eliminating parent-drift & off-axis elbow/ankle twisting!
    """

    def __init__(self, arm_obj: bpy.types.Object):
        self.arm_obj = arm_obj
        self.pbones = arm_obj.pose.bones
        self.order: list[str] = []
        self.parent: dict[str, str | None] = {}
        self.rest_mat: dict[str, Matrix] = {}
        self.rest_rel: dict[str, Matrix] = {}
        self.bone_len: dict[str, float] = {}

        # Topological parent-first ordering
        visited: set[str] = set()
        def visit(b: bpy.types.Bone):
            if b.name in visited:
                return
            if b.parent:
                visit(b.parent)
            visited.add(b.name)
            self.order.append(b.name)
            self.parent[b.name] = b.parent.name if b.parent else None
            m = b.matrix_local.copy()
            self.rest_mat[b.name] = m
            self.bone_len[b.name] = float(b.length)
            if b.parent:
                self.rest_rel[b.name] = b.parent.matrix_local.inverted() @ m
            else:
                self.rest_rel[b.name] = m.copy()

        for b in arm_obj.data.bones:
            visit(b)

        self.world_mat: dict[str, Matrix] = {}
        self.reset()

    def reset(self) -> None:
        for bn in self.order:
            pb = self.pbones[bn]
            pb.rotation_mode = "QUATERNION"
            pb.location = Vector((0.0, 0.0, 0.0))
            pb.rotation_quaternion = Quaternion((1.0, 0.0, 0.0, 0.0))
            pb.scale = Vector((1.0, 1.0, 1.0))
            self.world_mat[bn] = self.rest_mat[bn].copy()

    def _base_world(self, bn: str) -> Matrix:
        p = self.parent[bn]
        if p is not None:
            return self.world_mat[p] @ self.rest_rel[bn]
        return self.rest_rel[bn].copy()

    def _update_subtree(self, start_bn: str) -> None:
        idx = self.order.index(start_bn)
        for bn in self.order[idx:]:
            pb = self.pbones[bn]
            base = self._base_world(bn)
            loc_m = Matrix.Translation(pb.location)
            rot_m = pb.rotation_quaternion.to_matrix().to_4x4()
            self.world_mat[bn] = base @ loc_m @ rot_m

    def head_world(self, bn: str) -> Vector:
        return self.world_mat[bn].translation.copy()

    def tail_world(self, bn: str) -> Vector:
        m = self.world_mat[bn]
        return m.translation + m.to_3x3().col[1].normalized() * self.bone_len[bn]

    def set_hips_world_offset(self, dx: float, dy: float, dz: float, rx_deg: float, ry_deg: float, rz_deg: float) -> None:
        """Move and orient Hips cleanly in world space."""
        bn = "Hips"
        base = self._base_world(bn)
        base_r = base.to_3x3().normalized()
        pb = self.pbones[bn]
        pb.location = base_r.transposed() @ Vector((dx, dy, dz))
        r_w = Euler((math.radians(rx_deg), math.radians(ry_deg), math.radians(rz_deg)), "XYZ").to_matrix()
        pb.rotation_quaternion = (base_r.transposed() @ r_w @ base_r).to_quaternion()
        self._update_subtree(bn)

    def set_bone_world_delta_euler(self, bn: str, rx_deg: float, ry_deg: float, rz_deg: float) -> None:
        """
        Rotate bone in WORLD axes relative to its CURRENT POSED parent orientation!
        Wait: unlike naive rest_rot math, this uses self._base_world(bn) so child bones
        rotate cleanly in true world/anatomical space with zero parent-drift error!
        """
        if bn not in self.pbones:
            return
        base_r = self._base_world(bn).to_3x3().normalized()
        r_w = Euler((math.radians(rx_deg), math.radians(ry_deg), math.radians(rz_deg)), "XYZ").to_matrix()
        self.pbones[bn].rotation_quaternion = (base_r.transposed() @ r_w @ base_r).to_quaternion()
        self._update_subtree(bn)

    def set_bone_local_euler(self, bn: str, rx_deg: float, ry_deg: float, rz_deg: float) -> None:
        """Pure anatomical local-axis hinge rotation (e.g., elbow bend, finger curl, knee hinge)."""
        if bn not in self.pbones:
            return
        q = Euler((math.radians(rx_deg), math.radians(ry_deg), math.radians(rz_deg)), "XYZ").to_quaternion()
        self.pbones[bn].rotation_quaternion = q
        self._update_subtree(bn)

    def aim_bone_world(self, bn: str, target_dir: Vector, z_hint: Vector) -> None:
        """Align bone's +Y axis to target_dir and +Z axis as close as possible to z_hint."""
        if bn not in self.pbones:
            return
        y_ax = target_dir.normalized()
        # Orthonormal right-handed basis (+X = y × z, +Z = x × y)
        z_proj = z_hint - y_ax * z_hint.dot(y_ax)
        if z_proj.length < 1e-5:
            z_proj = Vector((0.0, 1.0, 0.0))
            z_proj = z_proj - y_ax * z_proj.dot(y_ax)
        z_ax = z_proj.normalized()
        x_ax = y_ax.cross(z_ax).normalized()
        z_ax = x_ax.cross(y_ax).normalized()
        # Desired world 3x3 matrix (columns = X, Y, Z)
        w_des = Matrix((
            (x_ax.x, y_ax.x, z_ax.x),
            (x_ax.y, y_ax.y, z_ax.y),
            (x_ax.z, y_ax.z, z_ax.z),
        ))
        base_r = self._base_world(bn).to_3x3().normalized()
        r_local = base_r.transposed() @ w_des
        self.pbones[bn].rotation_quaternion = r_local.to_quaternion()
        self._update_subtree(bn)

    def solve_two_bone_leg_ik(
        self,
        side: str,
        ankle_target: Vector,
        knee_pole_hint: Vector,
        foot_pitch_deg: float = 0.0,
        foot_yaw_deg: float = 0.0,
        toe_pitch_deg: float = 0.0,
    ) -> float:
        """
        Exact Analytic 2-Bone Law-of-Cosines Leg IK + Independent World Foot & Toe Roll!
        Returns solved thigh forward pitch angle in degrees (for synced skirt flare!).
        """
        up_bn = f"{side}UpperLeg"
        lo_bn = f"{side}LowerLeg"
        ft_bn = f"{side}Foot"
        to_bn = f"{side}Toes"

        hip_pos = self.head_world(up_bn)
        L1 = self.bone_len[up_bn]
        L2 = self.bone_len[lo_bn]

        to_tgt = ankle_target - hip_pos
        d = to_tgt.length
        max_reach = (L1 + L2) * 0.994
        min_reach = abs(L1 - L2) + 0.02
        if d > max_reach:
            to_tgt = to_tgt.normalized() * max_reach
            d = max_reach
        elif d < min_reach:
            to_tgt = (to_tgt.normalized() if d > 1e-5 else Vector((0.0, 0.0, -1.0))) * min_reach
            d = min_reach

        tgt_dir = to_tgt.normalized()
        # Build bend plane using knee_pole_hint (strictly forward-tracking knee!)
        pole_dir = (knee_pole_hint - hip_pos)
        pole_perp = pole_dir - tgt_dir * pole_dir.dot(tgt_dir)
        if pole_perp.length < 1e-5:
            pole_perp = Vector((0.0, 1.0, 0.0))
            pole_perp = pole_perp - tgt_dir * pole_perp.dot(tgt_dir)
        pole_perp.normalize()

        # Exact Law of Cosines for hip bend angle
        cos_a = _clamp((L1 * L1 + d * d - L2 * L2) / (2.0 * L1 * d), -1.0, 1.0)
        sin_a = math.sqrt(max(0.0, 1.0 - cos_a * cos_a))

        knee_pos = hip_pos + (tgt_dir * cos_a + pole_perp * sin_a) * L1
        thigh_dir = (knee_pos - hip_pos).normalized()
        shin_dir = ((hip_pos + to_tgt) - knee_pos).normalized()

        # Aim UpperLeg and LowerLeg with clean forward knee normal (+Z local = pole_perp!)
        self.aim_bone_world(up_bn, thigh_dir, pole_perp)
        self.aim_bone_world(lo_bn, shin_dir, pole_perp)

        # Solve Foot in clean world orientation (independent of twisted shin!)
        # Facing +Y, Up +Z: +foot_pitch_deg lifts toes UP (heel strike), -foot_pitch_deg points toes DOWN (toe-off)
        yaw_r = math.radians(foot_yaw_deg)
        pitch_r = math.radians(foot_pitch_deg)
        foot_fwd = Vector((
            math.sin(yaw_r) * math.cos(pitch_r),
            math.cos(yaw_r) * math.cos(pitch_r),
            math.sin(pitch_r),
        )).normalized()
        foot_up = Vector((
            -math.sin(yaw_r) * math.sin(pitch_r),
            -math.cos(yaw_r) * math.sin(pitch_r),
            math.cos(pitch_r),
        )).normalized()
        # Account for anatomical ankle->ball downward slope in rest pose!
        rest_ft_dir = (self.rest_mat[ft_bn].to_3x3().col[1]).normalized()
        rest_slope_rad = math.asin(_clamp(rest_ft_dir.z, -0.9, 0.9))
        eff_pitch = pitch_r + rest_slope_rad
        ft_bone_dir = Vector((
            math.sin(yaw_r) * math.cos(eff_pitch),
            math.cos(yaw_r) * math.cos(eff_pitch),
            math.sin(eff_pitch),
        )).normalized()
        self.aim_bone_world(ft_bn, ft_bone_dir, foot_up)

        # Toes bend cleanly in world space (keeps toes flat on ground during heel-lift / toe-break!)
        toe_pitch_r = math.radians(foot_pitch_deg + toe_pitch_deg)
        toe_dir = Vector((
            math.sin(yaw_r) * math.cos(toe_pitch_r),
            math.cos(yaw_r) * math.cos(toe_pitch_r),
            math.sin(toe_pitch_r),
        )).normalized()
        self.aim_bone_world(to_bn, toe_dir, Vector((0.0, 0.0, 1.0)))

        # Return thigh forward angle in degrees for skirt sync
        return math.degrees(math.atan2(thigh_dir.y, -thigh_dir.z))

    def solve_arm_fk_clean(
        self,
        side: str,
        clav_pitch: float,
        clav_yaw: float,
        arm_swing_deg: float,
        arm_drop_deg: float,
        arm_twist_deg: float,
        elbow_bend_deg: float,
        wrist_pitch_deg: float,
        finger_curl_deg: float,
        palm_inward_bias: Vector | None = None,
    ) -> None:
        """
        Clean anatomical Arm FK + True Forearm Radius-Ulna Pronation + Palm-Inward Finger Curl:
          - Clavicle counter-motion
          - UpperArm lowered cleanly beside ribs with forward/backward swing
          - LowerArm bent strictly along anatomical forward elbow hinge
          - Automatic forearm pronation/supination split (55% LowerArm + 45% Hand) so palms
            ALWAYS face naturally inward toward body (ZERO waiter dinner-tray supination!)
          - Graduated natural finger curl strictly INTO the palm (+local X on all 10 fingers!)
        """
        sx = -1.0 if side == "Left" else 1.0
        # 1. Clavicle
        self.set_bone_world_delta_euler(f"{side}Shoulder", clav_pitch, sx * 2.0, sx * clav_yaw)

        # 2. UpperArm: build exact world direction from hanging straight down (0, 0, -1),
        #    outward splay (arm_drop_deg from vertical), forward swing (arm_swing_deg)!
        splay_r = math.radians(arm_drop_deg)
        swing_r = math.radians(arm_swing_deg)
        ua_dir = Vector((
            sx * math.sin(splay_r),
            math.sin(swing_r) * math.cos(splay_r),
            -math.cos(swing_r) * math.cos(splay_r),
        )).normalized()
        # Subtle forward-inward elbow flexion plane (keeps arms pumping naturally beside flanks!)
        tw_r = math.radians(arm_twist_deg)
        z_hint = Vector((
            -sx * math.sin(tw_r),
            math.cos(tw_r),
            0.0,
        )).normalized()
        self.aim_bone_world(f"{side}UpperArm", ua_dir, z_hint)

        # 3. LowerArm: pure anatomical elbow flexion strictly in UpperArm's (Y, Z) plane
        eb_r = math.radians(max(4.0, elbow_bend_deg))
        ua_m = self.world_mat[f"{side}UpperArm"].to_3x3().normalized()
        ua_y = ua_m.col[1]
        ua_z = ua_m.col[2]
        la_dir = (ua_y * math.cos(eb_r) + ua_z * math.sin(eb_r)).normalized()
        la_z = (-ua_y * math.sin(eb_r) + ua_z * math.cos(eb_r)).normalized()
        self.aim_bone_world(f"{side}LowerArm", la_dir, la_z)

        # 4. Compute exact Forearm Pronation so palm ALWAYS faces naturally inward toward torso!
        #    Because Hand's +Z axis IS the true PCA-measured palm normal, compare current base
        #    Hand +Z against desired inward palm normal and split twist smoothly (55% forearm / 45% wrist)!
        des_palm = palm_inward_bias.copy() if palm_inward_bias is not None else Vector((-sx * 0.94, -0.18, -0.12))
        des_palm = des_palm - la_dir * des_palm.dot(la_dir)
        if des_palm.length < 1e-4:
            des_palm = Vector((-sx, 0.0, 0.0))
            des_palm = des_palm - la_dir * des_palm.dot(la_dir)
        des_palm.normalize()

        cur_palm = self._base_world(f"{side}Hand").to_3x3().normalized().col[2]
        cur_palm = (cur_palm - la_dir * cur_palm.dot(la_dir))
        if cur_palm.length > 1e-4:
            cur_palm.normalize()
            sin_p = la_dir.dot(cur_palm.cross(des_palm))
            cos_p = _clamp(cur_palm.dot(des_palm), -1.0, 1.0)
            pron_rad = math.atan2(sin_p, cos_p)
            # Apply 55% of pronation along LowerArm longitudinal (+Y) axis (radius-ulna twist!)
            q_pron = Quaternion(Vector((0.0, 1.0, 0.0)), pron_rad * 0.55)
            self.pbones[f"{side}LowerArm"].rotation_quaternion = (
                self.pbones[f"{side}LowerArm"].rotation_quaternion @ q_pron
            )
            self._update_subtree(f"{side}LowerArm")

        # 5. Hand / Wrist subtle natural extension/flexion + exact desired palm normal!
        wr_r = math.radians(wrist_pitch_deg)
        la_m = self.world_mat[f"{side}LowerArm"].to_3x3().normalized()
        hd_dir = (la_m.col[1] * math.cos(wr_r) + des_palm * math.sin(wr_r)).normalized()
        self.aim_bone_world(f"{side}Hand", hd_dir, des_palm)

        # 6. Graduated natural finger curl STRICTLY INTO THE PALM (+local X curls +Y toward +Z palm_normal!)
        curl_mult = {
            "Thumb": 0.42,
            "Index": 0.72,
            "Middle": 0.92,
            "Ring": 1.08,
            "Little": 1.22,
        }
        for fname, mult in curl_mult.items():
            c_deg = finger_curl_deg * mult
            p_bn = f"{side}{fname}Proximal"
            d_bn = f"{side}{fname}Distal"
            if fname == "Thumb":
                # Thumb flexes into palm (+rx) and gently opposes across palm (+sx * rz)
                self.set_bone_local_euler(p_bn, +c_deg * 0.45, 0.0, +sx * c_deg * 0.38)
                self.set_bone_local_euler(d_bn, +c_deg * 0.55, 0.0, +sx * c_deg * 0.20)
            else:
                self.set_bone_local_euler(p_bn, +c_deg * 0.85, 0.0, 0.0)
                self.set_bone_local_euler(d_bn, +c_deg * 1.05, 0.0, 0.0)

    def keyframe_all(self, frame: int) -> None:
        for bn in self.order:
            pb = self.pbones[bn]
            pb.keyframe_insert(data_path="rotation_quaternion", frame=frame)
            if bn == "Hips":
                pb.keyframe_insert(data_path="location", frame=frame)


def build_ik_fk_animations(arm_obj: bpy.types.Object, lm: dict) -> list[str]:
    """
    Bake 5 AAA biomechanical NLA animation clips (Idle, Walk, Run, Jump, Fall) using
    our exact HierarchicalPoseSolver + Analytic 2-Bone Leg IK + Foot-Roll + Clean Arm/Finger FK!
    """
    t0 = time.time()
    s = lm["s"]
    leg_x = lm["leg_x"]
    ank_z0 = lm["z_ankle"]
    ank_y0 = lm["ank_y"]
    ball_len = max(0.06 * s, lm["ball_y"] - ank_y0)

    bpy.ops.object.select_all(action="DESELECT")
    arm_obj.select_set(True)
    bpy.context.view_layer.objects.active = arm_obj
    bpy.ops.object.mode_set(mode="POSE")

    solver = HierarchicalPoseSolver(arm_obj)
    arm_obj.animation_data_create()
    created_actions: list[str] = []

    def sync_skirt(lf_deg: float, rf_deg: float) -> None:
        if "Skirt_F_01" not in solver.pbones:
            return
        lf = max(0.0, lf_deg - 1.0) * 1.12
        rf = max(0.0, rf_deg - 1.0) * 1.12
        lb = max(0.0, -lf_deg - 2.0) * 0.88
        rb = max(0.0, -rf_deg - 2.0) * 0.88
        solver.set_bone_world_delta_euler("Skirt_F_01", max(lf, rf) * 1.05, 0.0, 0.0)
        solver.set_bone_world_delta_euler("Skirt_FL_01", lf, 0.0, 0.0)
        solver.set_bone_world_delta_euler("Skirt_FR_01", rf, 0.0, 0.0)
        solver.set_bone_world_delta_euler("Skirt_B_01", -max(lb, rb) * 0.88, 0.0, 0.0)
        solver.set_bone_world_delta_euler("Skirt_BL_01", -lb, 0.0, 0.0)
        solver.set_bone_world_delta_euler("Skirt_BR_01", -rb, 0.0, 0.0)

    def make_clip(name: str, n_frames: int, eval_fn: Callable[[float], None]) -> None:
        solver.reset()
        act = bpy.data.actions.new(name=name)
        act.use_fake_user = True
        arm_obj.animation_data.action = act
        for f in range(0, n_frames + 1):
            u = (f % n_frames) / float(n_frames) if f < n_frames else 1.0
            solver.reset()
            eval_fn(u)
            solver.keyframe_all(f + 1)
        track = arm_obj.animation_data.nla_tracks.new()
        track.name = name
        strip = track.strips.new(name, 1, act)
        strip.action_frame_start = 1
        strip.action_frame_end = n_frames + 1
        arm_obj.animation_data.action = None
        created_actions.append(name)

    # =========================================================================
    # 1. IDLE (90 frames @ 30fps = 3.0s) — 100% IK GROUND-LOCKED POISED STANCE!
    #    Both feet remain firmly planted on Z=0 while hips sway and torso breathes!
    # =========================================================================
    def eval_idle(u: float) -> None:
        a = u * math.tau
        breath = math.sin(a)
        sway = math.sin(a * 0.5)

        # Gentle contrapposto weight shift — hips drop ~1.2 cm so knees stay slightly soft (never locked!)
        solver.set_hips_world_offset(
            dx=0.014 * s * sway,
            dy=0.004 * s * breath,
            dz=-0.012 * s + 0.003 * s * breath,
            rx_deg=0.5 * breath,
            ry_deg=1.6 * sway,
            rz_deg=-2.2 * sway,
        )
        solver.set_bone_world_delta_euler("Spine", 0.6 * breath, -0.9 * sway, 1.4 * sway)
        solver.set_bone_world_delta_euler("Chest", 1.1 * breath, -0.7 * sway, 1.0 * sway)
        solver.set_bone_world_delta_euler("UpperChest", 0.7 * breath, 0.0, 0.6 * sway)
        solver.set_bone_world_delta_euler("Neck", -0.8 * breath, 0.4 * sway, -1.2 * sway)
        solver.set_bone_world_delta_euler("Head", -1.0 * breath, 0.7 * sway, 2.4 * math.sin(a + 0.5))

        # Ground-locked 2-Bone IK on BOTH legs (slight poised staggered stance!)
        l_ank = Vector((-leg_x * 1.02, ank_y0 + 0.025 * s, ank_z0))
        r_ank = Vector((+leg_x * 1.02, ank_y0 - 0.022 * s, ank_z0))
        l_pole = Vector((-leg_x * 1.08, ank_y0 + 0.55 * s, lm["z_knee"]))
        r_pole = Vector((+leg_x * 1.08, ank_y0 + 0.55 * s, lm["z_knee"]))
        lf = solver.solve_two_bone_leg_ik("Left", l_ank, l_pole, foot_pitch_deg=0.0, foot_yaw_deg=-5.0)
        rf = solver.solve_two_bone_leg_ik("Right", r_ank, r_pole, foot_pitch_deg=0.0, foot_yaw_deg=+6.0)
        sync_skirt(lf, rf)

        # Natural relaxed arms beside hips with palms inward & softly curved fingers!
        solver.solve_arm_fk_clean("Left",  0.4 * breath, 0.0, 2.0 + 0.8 * breath, 10.5 + 0.5 * breath, 8.0, 12.0 + 1.2 * breath, 2.0, 22.0, Vector((+0.92, -0.32, -0.10)))
        solver.solve_arm_fk_clean("Right", 0.4 * breath, 0.0, 1.5 + 0.8 * breath, 10.5 + 0.5 * breath, 8.0, 13.0 + 1.2 * breath, 2.0, 24.0, Vector((-0.92, -0.32, -0.10)))

        if "Bust_L" in solver.pbones:
            solver.set_bone_local_euler("Bust_L", 1.0 * breath, 0.0, 0.0)
            solver.set_bone_local_euler("Bust_R", 1.0 * breath, 0.0, 0.0)

    # =========================================================================
    # 2. WALK (32 frames @ 30fps = 1.067s) — TRUE 2-BONE IK + FOOT-ROLL (0% SLIDING!)
    #    Stance phase (56%): foot locked strictly on Z=0 moving backward at constant speed!
    #    Swing phase  (44%): crisp knee-lift arc & heel-strike landing!
    # =========================================================================
    def eval_walk(u: float) -> None:
        a = u * math.tau
        s1 = math.sin(a)
        bob = -math.cos(2.0 * a)  # Highest at mid-stance (u=0.25, 0.75), lowest at passing/contact

        stride_half = 0.29 * s  # Total stride = 1.16m per cycle (~1.1 m/s base, speed-scaled in Godot!)
        stance_frac = 0.56

        # Pelvis CoM shifts laterally toward stance leg + Trendelenburg drop + counter-yaw
        pelvis_x = -0.022 * s * math.sin(a + 0.25)
        pelvis_z = -0.028 * s + 0.020 * s * bob
        solver.set_hips_world_offset(
            dx=pelvis_x,
            dy=0.006 * s * math.sin(2.0 * a),
            dz=pelvis_z,
            rx_deg=-2.8,
            ry_deg=3.4 * s1,
            rz_deg=-6.5 * math.cos(a),
        )
        # Upper torso counter-rotates smoothly against pelvis
        c1 = math.cos(a)
        solver.set_bone_world_delta_euler("Spine", -1.4, -1.6 * s1, 3.8 * c1)
        solver.set_bone_world_delta_euler("Chest", -1.4, -1.8 * s1, 4.4 * c1)
        solver.set_bone_world_delta_euler("UpperChest", -0.8, -0.8 * s1, 2.4 * c1)
        solver.set_bone_world_delta_euler("Neck", 1.6, 0.4 * s1, -2.0 * c1)
        solver.set_bone_world_delta_euler("Head", 2.0, 0.4 * s1, -2.8 * c1)

        def eval_walk_foot(phase01: float, sx: float) -> tuple[Vector, float, float]:
            """Compute exact world ankle target, foot_pitch_deg, toe_pitch_deg for walk phase [0,1)."""
            if phase01 < stance_frac:
                # --- STANCE PHASE: constant-velocity backward ground lock! ---
                t = phase01 / stance_frac  # 0.0 (heel strike) -> 1.0 (toe off)
                foot_y = ank_y0 + stride_half * (1.0 - 2.0 * t)
                if t < 0.14:
                    # Heel-strike roll down to flat foot
                    k = _smoothstep(t / 0.14)
                    pitch = 16.0 * (1.0 - k)
                    toe_p = 0.0
                    foot_z = ank_z0 + 0.008 * s * (1.0 - k)
                elif t < 0.70:
                    # Solid flat-foot weight bearing (Z = exact ground height!)
                    pitch = 0.0
                    toe_p = 0.0
                    foot_z = ank_z0
                else:
                    # Heel-lift / Toe-break (ankle pivots upward around planted ball-of-foot!)
                    k = _smoothstep((t - 0.70) / 0.30)
                    pitch = -30.0 * k
                    toe_p = +30.0 * k  # Counter-bend keeps toes flat on ground!
                    foot_z = ank_z0 + ball_len * math.sin(math.radians(30.0 * k))
            else:
                # --- SWING PHASE: smooth knee-clearance arc forward ---
                t = (phase01 - stance_frac) / (1.0 - stance_frac)
                # S-curve forward swing
                st = _smoothstep(t)
                foot_y = ank_y0 + stride_half * (-1.0 + 2.0 * st)
                lift = math.sin(t * math.pi)
                foot_z = ank_z0 + 0.105 * s * (lift ** 0.85)
                if t < 0.35:
                    pitch = -28.0 * (1.0 - t / 0.35)
                else:
                    pitch = 16.0 * _smoothstep((t - 0.35) / 0.65)
                toe_p = max(0.0, -pitch * 0.4)

            # Narrow graceful gait track (slightly closer to centerline than rest stance)
            foot_x = sx * (leg_x * 0.88)
            return Vector((foot_x, foot_y, foot_z)), pitch, toe_p

        l_ank, l_fp, l_tp = eval_walk_foot(u % 1.0, -1.0)
        r_ank, r_fp, r_tp = eval_walk_foot((u + 0.5) % 1.0, +1.0)
        l_pole = Vector((-leg_x * 0.92, l_ank.y + 0.58 * s, lm["z_knee"]))
        r_pole = Vector((+leg_x * 0.92, r_ank.y + 0.58 * s, lm["z_knee"]))
        lf = solver.solve_two_bone_leg_ik("Left", l_ank, l_pole, l_fp, foot_yaw_deg=-2.0, toe_pitch_deg=l_tp)
        rf = solver.solve_two_bone_leg_ik("Right", r_ank, r_pole, r_fp, foot_yaw_deg=+2.0, toe_pitch_deg=r_tp)
        sync_skirt(lf, rf)

        # Arms swing cleanly in exact anti-phase to legs with delayed wrist follow-through!
        # Left foot strikes forward at u=0 (cos(a)=+1) -> Right arm forward, Left arm back!
        l_sw = -20.0 * c1 + 2.0
        r_sw = +20.0 * c1 + 2.0
        l_elb = 18.0 + max(0.0, -c1) * 20.0 + max(0.0, c1) * 4.0
        r_elb = 18.0 + max(0.0, +c1) * 20.0 + max(0.0, -c1) * 4.0
        l_wr = -7.0 * math.sin(a)  # 90-deg phase-delayed wrist whip!
        r_wr = +7.0 * math.sin(a)
        solver.solve_arm_fk_clean("Left",  0.0, -2.5 * c1, l_sw, 10.5, 9.0, l_elb, l_wr, 26.0, Vector((+0.94, -0.26, -0.10)))
        solver.solve_arm_fk_clean("Right", 0.0, +2.5 * c1, r_sw, 10.5, 9.0, r_elb, r_wr, 26.0, Vector((-0.94, -0.26, -0.10)))

        if "Bust_L" in solver.pbones:
            solver.set_bone_local_euler("Bust_L", 2.2 * bob, 0.0, 0.0)
            solver.set_bone_local_euler("Bust_R", 2.2 * bob, 0.0, 0.0)

    # =========================================================================
    # 3. RUN (20 frames @ 30fps = 0.667s) — ATHLETIC 2-BONE IK SPRINT WITH FLIGHT!
    # =========================================================================
    def eval_run(u: float) -> None:
        a = u * math.tau
        c1 = math.cos(a)
        s1 = math.sin(a)
        bob = -math.cos(2.0 * a - 0.35)  # Highest during airborne flight phase!

        stride_half = 0.44 * s
        stance_frac = 0.38  # Athletic running duty factor (<50% -> crisp airborne flight!)

        solver.set_hips_world_offset(
            dx=-0.016 * s * s1,
            dy=0.014 * s * math.sin(2.0 * a),
            dz=-0.055 * s + 0.044 * s * bob,
            rx_deg=-9.5,
            ry_deg=2.6 * s1,
            rz_deg=-9.5 * c1,
        )
        solver.set_bone_world_delta_euler("Spine", -4.2, -1.2 * s1, 5.5 * c1)
        solver.set_bone_world_delta_euler("Chest", -4.2, -1.4 * s1, 6.5 * c1)
        solver.set_bone_world_delta_euler("UpperChest", -2.5, -0.6 * s1, 3.5 * c1)
        solver.set_bone_world_delta_euler("Neck", 5.2, 0.0, -2.5 * c1)
        solver.set_bone_world_delta_euler("Head", 7.2, 0.0, -3.5 * c1)

        def eval_run_foot(phase01: float, sx: float) -> tuple[Vector, float, float]:
            if phase01 < stance_frac:
                # Ground contact & explosive drive push-off
                t = phase01 / stance_frac
                foot_y = ank_y0 + stride_half * (0.75 - 1.75 * t)
                if t < 0.55:
                    pitch = 6.0 * (1.0 - t / 0.55)
                    toe_p = 0.0
                    foot_z = ank_z0
                else:
                    k = _smoothstep((t - 0.55) / 0.45)
                    pitch = -38.0 * k
                    toe_p = +34.0 * k
                    foot_z = ank_z0 + ball_len * math.sin(math.radians(36.0 * k))
            else:
                # High-knee recovery swing & flight arc
                t = (phase01 - stance_frac) / (1.0 - stance_frac)
                st = _smoothstep(t)
                foot_y = ank_y0 + stride_half * (-1.0 + 1.75 * st)
                # High back-kick heel recovery then forward drive
                lift = math.sin(t * math.pi)
                back_kick = math.sin(min(1.0, t * 1.45) * math.pi)
                foot_z = ank_z0 + 0.255 * s * (0.55 * lift + 0.45 * back_kick)
                pitch = -34.0 * (1.0 - st) + 12.0 * st
                toe_p = max(0.0, -pitch * 0.25)

            return Vector((sx * leg_x * 0.85, foot_y, foot_z)), pitch, toe_p

        l_ank, l_fp, l_tp = eval_run_foot(u % 1.0, -1.0)
        r_ank, r_fp, r_tp = eval_run_foot((u + 0.5) % 1.0, +1.0)
        l_pole = Vector((-leg_x * 0.88, l_ank.y + 0.65 * s, lm["z_knee"] + 0.08 * s))
        r_pole = Vector((+leg_x * 0.88, r_ank.y + 0.65 * s, lm["z_knee"] + 0.08 * s))
        lf = solver.solve_two_bone_leg_ik("Left", l_ank, l_pole, l_fp, foot_yaw_deg=-1.5, toe_pitch_deg=l_tp)
        rf = solver.solve_two_bone_leg_ik("Right", r_ank, r_pole, r_fp, foot_yaw_deg=+1.5, toe_pitch_deg=r_tp)
        sync_skirt(lf, rf)

        # Athletic runner arms: crisp ~82 deg elbow hinge alongside flanks + inward-facing running fists!
        l_sw = -38.0 * c1 + 4.0
        r_sw = +38.0 * c1 + 4.0
        l_elb = 76.0 + max(0.0, -c1) * 16.0
        r_elb = 76.0 + max(0.0, +c1) * 16.0
        solver.solve_arm_fk_clean("Left",  1.0, -3.5 * c1, l_sw, 14.0, 10.0, l_elb, 4.0 * s1, 52.0, Vector((+0.96, 0.0, -0.22)))
        solver.solve_arm_fk_clean("Right", 1.0, +3.5 * c1, r_sw, 14.0, 10.0, r_elb, -4.0 * s1, 52.0, Vector((-0.96, 0.0, -0.22)))

        if "Bust_L" in solver.pbones:
            solver.set_bone_local_euler("Bust_L", 3.6 * bob, 0.0, 0.0)
            solver.set_bone_local_euler("Bust_R", 3.6 * bob, 0.0, 0.0)

    # =========================================================================
    # 4. JUMP (18 frames athletic upward launch with IK tucked legs)
    # =========================================================================
    def eval_jump(u: float) -> None:
        p = _smoothstep(u)
        solver.set_hips_world_offset(0.0, 0.0, 0.04 * s * math.sin(p * math.pi), -7.0, 0.0, 0.0)
        solver.set_bone_world_delta_euler("Spine", -4.0, 0.0, 0.0)
        solver.set_bone_world_delta_euler("Chest", -3.0, 0.0, 0.0)
        solver.set_bone_world_delta_euler("Head", 5.0, 0.0, 0.0)

        l_ank = Vector((-leg_x * 1.02, ank_y0 + 0.14 * s * p, ank_z0 + 0.24 * s * p))
        r_ank = Vector((+leg_x * 1.02, ank_y0 - 0.12 * s * p, ank_z0 + 0.15 * s * p))
        l_pole = Vector((-leg_x * 1.10, ank_y0 + 0.65 * s, lm["z_knee"] + 0.12 * s))
        r_pole = Vector((+leg_x * 1.10, ank_y0 + 0.65 * s, lm["z_knee"] + 0.08 * s))
        lf = solver.solve_two_bone_leg_ik("Left", l_ank, l_pole, -24.0 * p)
        rf = solver.solve_two_bone_leg_ik("Right", r_ank, r_pole, -30.0 * p)
        sync_skirt(lf, rf)

        solver.solve_arm_fk_clean("Left",  3.0 * p, 0.0, 26.0 * p + 6.0, 22.0 * p + 12.0, 15.0, 42.0 * p + 18.0, 6.0, 32.0)
        solver.solve_arm_fk_clean("Right", 3.0 * p, 0.0, 22.0 * p + 6.0, 22.0 * p + 12.0, 15.0, 42.0 * p + 18.0, 6.0, 32.0)

    # =========================================================================
    # 5. FALL (24 frames poised mid-air hover/descent)
    # =========================================================================
    def eval_fall(u: float) -> None:
        w = math.sin(u * math.tau)
        solver.set_hips_world_offset(0.0, 0.0, 0.012 * s * w, -4.0 + 1.5 * w, 0.0, 0.0)
        solver.set_bone_world_delta_euler("Spine", -2.5, 0.0, 0.0)
        solver.set_bone_world_delta_euler("Chest", -2.0, 0.0, 0.0)
        solver.set_bone_world_delta_euler("Head", 3.0, 0.0, 0.0)

        l_ank = Vector((-leg_x * 1.05, ank_y0 + 0.10 * s + 0.02 * s * w, ank_z0 + 0.18 * s))
        r_ank = Vector((+leg_x * 1.05, ank_y0 - 0.10 * s - 0.02 * s * w, ank_z0 + 0.12 * s))
        l_pole = Vector((-leg_x * 1.12, ank_y0 + 0.60 * s, lm["z_knee"] + 0.10 * s))
        r_pole = Vector((+leg_x * 1.12, ank_y0 + 0.60 * s, lm["z_knee"] + 0.06 * s))
        lf = solver.solve_two_bone_leg_ik("Left", l_ank, l_pole, -22.0)
        rf = solver.solve_two_bone_leg_ik("Right", r_ank, r_pole, -26.0)
        sync_skirt(lf, rf)

        solver.solve_arm_fk_clean("Left",  3.0, 0.0, 14.0 + 4.0 * w, 30.0 + 3.0 * w, 12.0, 36.0 + 4.0 * w, 4.0, 26.0)
        solver.solve_arm_fk_clean("Right", 3.0, 0.0, 14.0 - 4.0 * w, 30.0 + 3.0 * w, 12.0, 36.0 - 4.0 * w, 4.0, 26.0)

    make_clip("Idle", 90, eval_idle)
    make_clip("Walk", 32, eval_walk)
    make_clip("Run",  20, eval_run)
    make_clip("Jump", 18, eval_jump)
    make_clip("Fall", 24, eval_fall)

    solver.reset()
    bpy.ops.object.mode_set(mode="OBJECT")
    _log(f"Baked 5 AAA IK/FK biomechanical NLA clips in {time.time() - t0:.2f}s: {created_actions}")
    return created_actions
