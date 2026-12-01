extends SkeletonModifier3D
class_name AAAIKModifier
## Native Godot 4.7.1 Runtime IK/FK Modifier (stacked BEFORE SpringBoneSimulator3D):
##   1. Terrain-Hugging Two-Bone Analytic Foot-IK (Law of Cosines + preserved knee pole)
##      with smooth Pelvis Ground-Drop & Foot Surface-Normal Alignment on curbs/slopes/stairs.
##   2. Organic Spine/Chest Dynamic Acceleration Lean & Turn Banking (bone-level, not rigid tilt).
##   3. Smooth Anatomical Head & Neck Look-At toward travel/turn direction.

@export var foot_ik_enabled: bool = true
@export var max_foot_step_up: float = 0.32
@export var max_foot_step_down: float = 0.28
@export var ik_smooth_speed: float = 14.0

var exclude_rids: Array[RID] = []
var is_grounded: bool = true
var travel_speed: float = 0.0
var target_look_yaw: float = 0.0
var target_look_pitch: float = 0.0
var target_spine_lean: float = 0.0
var target_spine_bank: float = 0.0

var _hips_idx: int = -1
var _spine_idx: int = -1
var _chest_idx: int = -1
var _neck_idx: int = -1
var _head_idx: int = -1

var _l_up: int = -1
var _l_lo: int = -1
var _l_ft: int = -1
var _r_up: int = -1
var _r_lo: int = -1
var _r_ft: int = -1

var _pelvis_offset: float = 0.0
var _l_foot_offset: float = 0.0
var _r_foot_offset: float = 0.0
var _l_normal: Vector3 = Vector3.UP
var _r_normal: Vector3 = Vector3.UP
var _cur_look_yaw: float = 0.0
var _cur_look_pitch: float = 0.0
var _cur_spine_lean: float = 0.0
var _cur_spine_bank: float = 0.0
var _rest_foot_height: float = 0.105


func _validate_bone_names() -> void:
	var skel: Skeleton3D = get_skeleton()
	if skel == null:
		return
	_hips_idx = skel.find_bone("Hips")
	_spine_idx = skel.find_bone("Spine")
	_chest_idx = skel.find_bone("Chest")
	_neck_idx = skel.find_bone("Neck")
	_head_idx = skel.find_bone("Head")
	_l_up = skel.find_bone("LeftUpperLeg")
	_l_lo = skel.find_bone("LeftLowerLeg")
	_l_ft = skel.find_bone("LeftFoot")
	_r_up = skel.find_bone("RightUpperLeg")
	_r_lo = skel.find_bone("RightLowerLeg")
	_r_ft = skel.find_bone("RightFoot")
	if _l_ft >= 0:
		var rest_y: float = skel.get_bone_global_rest(_l_ft).origin.y
		if rest_y > 0.03 and rest_y < 0.25:
			_rest_foot_height = rest_y


func _process_modification_with_delta(delta: float) -> void:
	var skel: Skeleton3D = get_skeleton()
	if skel == null:
		return
	if _hips_idx < 0:
		_validate_bone_names()
		if _hips_idx < 0:
			return

	var dt: float = clampf(delta, 0.001, 0.05)
	var k_smooth: float = 1.0 - exp(-ik_smooth_speed * dt)
	var k_look: float = 1.0 - exp(-7.5 * dt)

	# 1. Organic Upper-Body Spine/Chest Acceleration Lean & Turn Bank
	_cur_spine_lean = lerpf(_cur_spine_lean, clampf(target_spine_lean, -0.14, 0.16), k_look)
	_cur_spine_bank = lerpf(_cur_spine_bank, clampf(target_spine_bank, -0.18, 0.18), k_look)
	if _spine_idx >= 0 and (absf(_cur_spine_lean) > 0.002 or absf(_cur_spine_bank) > 0.002):
		var q_sp: Quaternion = Quaternion.from_euler(Vector3(-_cur_spine_lean * 0.55, 0.0, _cur_spine_bank * 0.50))
		skel.set_bone_pose_rotation(_spine_idx, skel.get_bone_pose_rotation(_spine_idx) * q_sp)
	if _chest_idx >= 0 and (absf(_cur_spine_lean) > 0.002 or absf(_cur_spine_bank) > 0.002):
		var q_ch: Quaternion = Quaternion.from_euler(Vector3(-_cur_spine_lean * 0.45, 0.0, _cur_spine_bank * 0.50))
		skel.set_bone_pose_rotation(_chest_idx, skel.get_bone_pose_rotation(_chest_idx) * q_ch)

	# 2. Smooth Anatomical Head & Neck Look-At
	_cur_look_yaw = lerpf(_cur_look_yaw, clampf(target_look_yaw, -0.58, 0.58), k_look)
	_cur_look_pitch = lerpf(_cur_look_pitch, clampf(target_look_pitch, -0.24, 0.24), k_look)
	if _neck_idx >= 0 and (absf(_cur_look_yaw) > 0.002 or absf(_cur_look_pitch) > 0.002):
		var q_nk: Quaternion = Quaternion.from_euler(Vector3(_cur_look_pitch * 0.35, _cur_look_yaw * 0.35, 0.0))
		skel.set_bone_pose_rotation(_neck_idx, skel.get_bone_pose_rotation(_neck_idx) * q_nk)
	if _head_idx >= 0 and (absf(_cur_look_yaw) > 0.002 or absf(_cur_look_pitch) > 0.002):
		var q_hd: Quaternion = Quaternion.from_euler(Vector3(_cur_look_pitch * 0.65, _cur_look_yaw * 0.65, 0.0))
		skel.set_bone_pose_rotation(_head_idx, skel.get_bone_pose_rotation(_head_idx) * q_hd)

	# 3. Live Terrain-Hugging Two-Bone Analytic Foot-IK
	if not foot_ik_enabled or _l_up < 0 or _l_lo < 0 or _l_ft < 0 or _r_up < 0 or _r_lo < 0 or _r_ft < 0:
		return

	var space: PhysicsDirectSpaceState3D = skel.get_world_3d().direct_space_state if skel.get_world_3d() else null
	if space == null or not is_grounded:
		_pelvis_offset = lerpf(_pelvis_offset, 0.0, k_smooth)
		_l_foot_offset = lerpf(_l_foot_offset, 0.0, k_smooth)
		_r_foot_offset = lerpf(_r_foot_offset, 0.0, k_smooth)
		return

	var skel_xform: Transform3D = skel.global_transform
	var skel_inv: Transform3D = skel_xform.affine_inverse()
	var l_hit: Dictionary = _raycast_foot(space, skel_xform, skel.get_bone_global_pose(_l_ft).origin)
	var r_hit: Dictionary = _raycast_foot(space, skel_xform, skel.get_bone_global_pose(_r_ft).origin)

	var tgt_l_off: float = 0.0
	var tgt_r_off: float = 0.0
	var tgt_l_nrm: Vector3 = Vector3.UP
	var tgt_r_nrm: Vector3 = Vector3.UP

	if not l_hit.is_empty():
		var local_hit: Vector3 = skel_inv * (l_hit["position"] as Vector3)
		tgt_l_off = clampf(local_hit.y, -max_foot_step_down, max_foot_step_up)
		tgt_l_nrm = (skel_inv.basis * (l_hit["normal"] as Vector3)).normalized()
	if not r_hit.is_empty():
		var local_hit: Vector3 = skel_inv * (r_hit["position"] as Vector3)
		tgt_r_off = clampf(local_hit.y, -max_foot_step_down, max_foot_step_up)
		tgt_r_nrm = (skel_inv.basis * (r_hit["normal"] as Vector3)).normalized()

	# Smoothly blend out IK delta slightly during very fast airborne sprint strides
	var speed_weight: float = clampf(1.0 - maxf(0.0, travel_speed - 5.5) * 0.08, 0.45, 1.0)
	_l_foot_offset = lerpf(_l_foot_offset, tgt_l_off * speed_weight, k_smooth)
	_r_foot_offset = lerpf(_r_foot_offset, tgt_r_off * speed_weight, k_smooth)
	_l_normal = _l_normal.lerp(tgt_l_nrm, k_smooth).normalized()
	_r_normal = _r_normal.lerp(tgt_r_nrm, k_smooth).normalized()

	var tgt_pelvis: float = minf(_l_foot_offset, _r_foot_offset)
	_pelvis_offset = lerpf(_pelvis_offset, tgt_pelvis, k_smooth)

	# Drop Hips so the lower foot reaches curbs/slopes without hyper-extending the knee
	if absf(_pelvis_offset) > 0.0015:
		var hips_g: Transform3D = skel.get_bone_global_pose(_hips_idx)
		hips_g.origin.y += _pelvis_offset
		skel.set_bone_global_pose(_hips_idx, hips_g)

	# Solve Analytic 2-Bone Leg IK for Left and Right Legs
	_solve_leg_two_bone_ik(skel, _l_up, _l_lo, _l_ft, _l_foot_offset, _l_normal)
	_solve_leg_two_bone_ik(skel, _r_up, _r_lo, _r_ft, _r_foot_offset, _r_normal)


func _raycast_foot(space: PhysicsDirectSpaceState3D, skel_xform: Transform3D, foot_local: Vector3) -> Dictionary:
	var foot_world: Vector3 = skel_xform * Vector3(foot_local.x, 0.0, foot_local.z)
	var from_pt: Vector3 = foot_world + Vector3.UP * (max_foot_step_up + 0.35)
	var to_pt: Vector3 = foot_world - Vector3.UP * (max_foot_step_down + 0.25)
	var q: PhysicsRayQueryParameters3D = PhysicsRayQueryParameters3D.create(from_pt, to_pt, 1)
	q.exclude = exclude_rids
	return space.intersect_ray(q)


func _solve_leg_two_bone_ik(
	skel: Skeleton3D,
	up_idx: int,
	lo_idx: int,
	ft_idx: int,
	ground_y_offset: float,
	ground_normal: Vector3
) -> void:
	var g_up: Transform3D = skel.get_bone_global_pose(up_idx)
	var g_lo: Transform3D = skel.get_bone_global_pose(lo_idx)
	var g_ft: Transform3D = skel.get_bone_global_pose(ft_idx)

	var p_hip: Vector3 = g_up.origin
	var p_knee: Vector3 = g_lo.origin
	var p_ank: Vector3 = g_ft.origin

	# Weight IK strictly by how close the animated foot is to ground contact (lifted swing foot stays free!)
	var anim_lift: float = maxf(0.0, (p_ank.y - _pelvis_offset) - _rest_foot_height)
	var ik_weight: float = clampf(1.0 - anim_lift / 0.16, 0.0, 1.0)
	if ik_weight < 0.02 or (absf(ground_y_offset - _pelvis_offset) < 0.002 and ground_normal.dot(Vector3.UP) > 0.998):
		return

	var L1: float = p_hip.distance_to(p_knee)
	var L2: float = p_knee.distance_to(p_ank)
	if L1 < 0.05 or L2 < 0.05:
		return

	var target_ank: Vector3 = p_ank
	target_ank.y = lerpf(p_ank.y, (_rest_foot_height + anim_lift) + ground_y_offset, ik_weight)

	var to_tgt: Vector3 = target_ank - p_hip
	var dist: float = to_tgt.length()
	var max_reach: float = (L1 + L2) * 0.992
	var min_reach: float = absf(L1 - L2) + 0.025
	if dist > max_reach:
		to_tgt = to_tgt.normalized() * max_reach
		dist = max_reach
	elif dist < min_reach:
		to_tgt = (to_tgt.normalized() if dist > 0.001 else Vector3.DOWN) * min_reach
		dist = min_reach

	var tgt_dir: Vector3 = to_tgt.normalized()
	# Preserve anatomical knee bend plane from the animation pose (fallback: forward -Z in Godot)
	var old_thigh: Vector3 = (p_knee - p_hip).normalized()
	var old_shin: Vector3 = (p_ank - p_knee).normalized()
	var pole_vec: Vector3 = old_thigh - tgt_dir * old_thigh.dot(tgt_dir)
	if pole_vec.length_squared() < 0.0005:
		pole_vec = Vector3(0.0, 0.0, -1.0)
		pole_vec = pole_vec - tgt_dir * pole_vec.dot(tgt_dir)
	pole_vec = pole_vec.normalized()

	var cos_a: float = clampf((L1 * L1 + dist * dist - L2 * L2) / (2.0 * L1 * dist), -1.0, 1.0)
	var sin_a: float = sqrt(maxf(0.0, 1.0 - cos_a * cos_a))

	var new_knee: Vector3 = p_hip + (tgt_dir * cos_a + pole_vec * sin_a) * L1
	var new_thigh: Vector3 = (new_knee - p_hip).normalized()
	var new_shin: Vector3 = ((p_hip + to_tgt) - new_knee).normalized()

	var q_up_delta: Quaternion = Quaternion(old_thigh, new_thigh)
	var new_g_up: Transform3D = Transform3D(Basis(q_up_delta) * g_up.basis, p_hip)
	skel.set_bone_global_pose(up_idx, new_g_up)

	var rotated_shin: Vector3 = (q_up_delta * old_shin).normalized()
	var q_lo_delta: Quaternion = Quaternion(rotated_shin, new_shin)
	var new_g_lo: Transform3D = Transform3D(Basis(q_lo_delta) * Basis(q_up_delta) * g_lo.basis, new_knee)
	skel.set_bone_global_pose(lo_idx, new_g_lo)

	# Align planted foot smoothly to campus ground slope normal
	var q_slope: Quaternion = Quaternion(Vector3.UP, ground_normal)
	var q_slope_blended: Quaternion = Quaternion.IDENTITY.slerp(q_slope, ik_weight * 0.85)
	var new_g_ft: Transform3D = Transform3D(Basis(q_slope_blended) * g_ft.basis, p_hip + to_tgt)
	skel.set_bone_global_pose(ft_idx, new_g_ft)
