extends "res://scripts/ambient_actor.gd"
## AAA Player Avatar Controller for USTC Cloud Universe (Godot 4.7.1)
## Supports skinned Skeleton3D AAA characters with:
##   - Forward+ Skin Subsurface Scattering & double-sided cloth/hair rendering
##   - Decoupled Godot 4.7 SpringBoneSimulator3D (world-space hair ponytail + Hips-relative anti-clipping skirt)
##   - Cross-faded Walk/Run/Idle/Jump/Fall locomotion synced to actual ground speed
##   - Second-Order Dynamics lean/bank overlay from third_person_player.gd
##   - Seamless live character roster switching (F6 / HUD) while preserving upstream campus_student.glb

const MOVEMENT = preload("res://scripts/player.gd")

const ROSTER := [
	{
		"id": "hero_female_b",
		"label": "高马尾甜酷女神",
		"desktop": "res://assets/hero_female_b.glb",
		"web": "res://assets/hero_female_b_web.glb",
		"aaa": true,
		"walk_ref_mps": 3.45,
		"walk_max_scale": 1.38,
		"run_ref_mps": 6.80,
		"run_max_scale": 1.42,
	},
	{
		"id": "hero_female_a",
		"label": "黑长卷高定御姐",
		"desktop": "res://assets/hero_female_a.glb",
		"web": "res://assets/hero_female_a_web.glb",
		"aaa": true,
		"walk_ref_mps": 3.75,
		"walk_max_scale": 1.24,
		"run_ref_mps": 7.35,
		"run_max_scale": 1.30,
	},
	{
		"id": "hero_female_c",
		"label": "清冷学院女神",
		"desktop": "res://assets/hero_female_c.glb",
		"web": "res://assets/hero_female_c_web.glb",
		"aaa": true,
		"walk_ref_mps": 3.70,
		"walk_max_scale": 1.26,
		"run_ref_mps": 7.25,
		"run_max_scale": 1.32,
	},
	{
		"id": "hero_female_d",
		"label": "新中式冷美人",
		"desktop": "res://assets/hero_female_d.glb",
		"web": "res://assets/hero_female_d_web.glb",
		"aaa": true,
		"walk_ref_mps": 3.95,
		"walk_max_scale": 1.18,
		"run_ref_mps": 7.60,
		"run_max_scale": 1.24,
	},
	{
		"id": "hero_male_e",
		"label": "冷峻校园男神",
		"desktop": "res://assets/hero_male_e.glb",
		"web": "res://assets/hero_male_e_web.glb",
		"aaa": true,
		"walk_ref_mps": 3.55,
		"walk_max_scale": 1.32,
		"run_ref_mps": 6.90,
		"run_max_scale": 1.38,
	},
	{
		"id": "campus_student",
		"label": "经典校园男生",
		"desktop": "res://assets/campus_student.glb",
		"web": "res://assets/campus_student.glb",
		"aaa": false,
		"campus_student": true,
	},
]

var phase := 0.0
var blend := 0.0
var locomotion := "idle"

var available_roster: Array[Dictionary] = []
var roster_index := 0
var is_aaa_rig := false
var is_campus_student := false
var model_pivot: Node3D
var active_model: Node3D
var skeleton: Skeleton3D
var anim_player: AnimationPlayer
var animator: AnimationPlayer
var ik_modifier: AAAIKModifier
var spring_sim: Node
var hair_spring_sim: Node
var clip_map: Dictionary = {}
var current_clip := ""

var _wind_clock := 0.0
var _target_pitch_lean := 0.0
var _target_roll_bank := 0.0
var _cur_pitch_lean := 0.0
var _cur_roll_bank := 0.0
var _world_vel := Vector3.ZERO


func _ready():
	model_pivot = Node3D.new()
	model_pivot.name = "ModelPivot"
	add_child(model_pivot)
	_build_available_roster()
	# Keep multiplayer remote peers lightweight (upstream campus_student.glb);
	# local player defaults to first AAA hero.
	var default_idx := 0
	if name == "RemoteAvatar":
		default_idx = available_roster.size() - 1
	select_character(default_idx)


func _build_available_roster() -> void:
	available_roster.clear()
	var is_web := OS.has_feature("web")
	for entry in ROSTER:
		var path: String = String(entry["web"]) if is_web else String(entry["desktop"])
		if not ResourceLoader.exists(path):
			path = String(entry["desktop"])
		if ResourceLoader.exists(path):
			var item: Dictionary = entry.duplicate()
			item["resolved_path"] = path
			available_roster.append(item)
	if available_roster.is_empty():
		available_roster.append({
			"id": "classic_student",
			"label": "经典科大同学",
			"resolved_path": "res://assets/ambient_study_walk.glb",
			"aaa": false,
			"campus_student": false,
		})


func get_character_label() -> String:
	if available_roster.is_empty():
		return "角色"
	return String(available_roster[roster_index].get("label", "角色"))


func cycle_character(step: int = 1) -> String:
	if available_roster.size() <= 1:
		return get_character_label()
	var next_idx := posmod(roster_index + step, available_roster.size())
	select_character(next_idx)
	return get_character_label()


func select_character(idx: int) -> void:
	if available_roster.is_empty():
		return
	roster_index = clampi(idx, 0, available_roster.size() - 1)
	var entry: Dictionary = available_roster[roster_index]

	# Clean up previous avatar instance
	if is_instance_valid(active_model):
		active_model.queue_free()
		active_model = null
	model_pivot.rotation = Vector3.ZERO
	skeleton = null
	anim_player = null
	animator = null
	ik_modifier = null
	spring_sim = null
	hair_spring_sim = null
	clip_map.clear()
	current_clip = ""
	bones.clear()
	rest.clear()

	var scene_res := load(String(entry["resolved_path"])) as PackedScene
	if scene_res == null:
		return
	active_model = scene_res.instantiate()
	active_model.name = "CharacterModel"
	model_pivot.add_child(active_model)
	is_aaa_rig = bool(entry.get("aaa", false))
	is_campus_student = bool(entry.get("campus_student", false))

	if is_aaa_rig:
		_setup_aaa_avatar(active_model)
	elif is_campus_student:
		_setup_campus_student(active_model)
	else:
		_setup_classic_student(active_model)

	# Keep reflection layer synced if parent game has reflectable()
	var game := _find_campus_game()
	if game and game.has_method("reflectable"):
		game.reflectable(self)


func _find_campus_game() -> Node:
	var p := get_parent()
	if p and p.get_parent():
		return p.get_parent()
	return null


func _setup_campus_student(model: Node3D) -> void:
	model.scale = Vector3.ONE
	model.position = Vector3.ZERO
	model.rotation = Vector3(0.0, PI, 0.0) # glTF character front is +Z; the player moves toward -Z.
	# glTF COLOR_0 multiplies base color. The scene importer can leave this off
	# even when the skinned mesh contains the painted skin tones.
	for instance in model.find_children("*", "MeshInstance3D", true, false):
		var mi := instance as MeshInstance3D
		if not mi or not (mi.mesh is ArrayMesh):
			continue
		var mesh := mi.mesh as ArrayMesh
		for surface in mesh.get_surface_count():
			var material := mesh.surface_get_material(surface) as StandardMaterial3D
			if material and (mesh.surface_get_format(surface) & Mesh.ARRAY_FORMAT_COLOR):
				material.vertex_color_use_as_albedo = true
	skeleton = _find_first_typed(model, "Skeleton3D") as Skeleton3D
	anim_player = _find_first_typed(model, "AnimationPlayer") as AnimationPlayer
	animator = anim_player
	if anim_player:
		anim_player.callback_mode_process = AnimationMixer.ANIMATION_CALLBACK_MODE_PROCESS_MANUAL
		for clip in [&"idle", &"walk", &"run"]:
			if anim_player.has_animation(clip):
				anim_player.get_animation(clip).loop_mode = Animation.LOOP_LINEAR
		if anim_player.has_animation(&"idle"):
			anim_player.play(&"idle")
			anim_player.advance(0.0)
			current_clip = "idle"


func _setup_classic_student(model: Node3D) -> void:
	model.scale = Vector3.ONE * 1.12
	model.position.y = 0.04
	prepare()
	if bones.has("Book"):
		bones.Book.hide()
	var game := _find_campus_game()
	if game and game.has_method("style"):
		game.style(model)


func _setup_aaa_avatar(model: Node3D) -> void:
	model.scale = Vector3.ONE
	model.position = Vector3.ZERO
	_enhance_aaa_materials(model)

	skeleton = _find_first_typed(model, "Skeleton3D") as Skeleton3D
	anim_player = _find_first_typed(model, "AnimationPlayer") as AnimationPlayer
	animator = anim_player

	if anim_player:
		_index_animations(anim_player)
		_play_clip("idle", 0.0, 1.0)

	if skeleton:
		# Stack 1: Live Terrain Two-Bone Foot-IK + Head Look-At + Dynamic Spine Lean (BEFORE SpringBones!)
		ik_modifier = AAAIKModifier.new()
		ik_modifier.name = "AAAIKModifier"
		var body_parent: Node = get_parent()
		if body_parent is CollisionObject3D:
			var rids: Array[RID] = [(body_parent as CollisionObject3D).get_rid()]
			ik_modifier.exclude_rids = rids
		skeleton.add_child(ik_modifier)

		# Stack 2: Secondary Hair Ponytail & Pleated Skirt Spring Physics (reacts to IK-driven legs!)
		if ClassDB.class_exists("SpringBoneSimulator3D"):
			_setup_spring_bones(skeleton)


func _find_first_typed(root: Node, type_name: String) -> Node:
	if root.is_class(type_name):
		return root
	for child in root.get_children():
		var hit := _find_first_typed(child, type_name)
		if hit:
			return hit
	return null


func _enhance_aaa_materials(root: Node) -> void:
	var forward_plus := not OS.has_feature("web")
	var meshes := root.find_children("*", "MeshInstance3D", true, false)
	var is_modular := meshes.size() > 1
	for node in meshes:
		var mi := node as MeshInstance3D
		if not mi or not mi.mesh:
			continue
		mi.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_ON
		var node_lower := mi.name.to_lower()
		for s in mi.mesh.get_surface_count():
			var base_mat := mi.get_active_material(s)
			if base_mat is StandardMaterial3D:
				var mat := base_mat.duplicate() as StandardMaterial3D
				var mat_lower := mat.resource_name.to_lower()
				var tag := node_lower + " " + mat_lower
				var is_skin := ("skin" in tag) or ("body" in tag) or (not is_modular)
				var is_cloth := ("jacket" in tag) or ("skirt" in tag) or ("cloth" in tag)
				var is_hair := "hair" in tag
				var is_boots := ("boot" in tag) or ("accessor" in tag) or ("metal" in tag)

				# Double-sided ensures detached skirt pleats, jacket lining, and hair wisps never cull away
				mat.cull_mode = BaseMaterial3D.CULL_DISABLED

				if is_hair:
					mat.metallic = 0.05
					mat.metallic_specular = 0.62
					mat.subsurf_scatter_enabled = false
					if forward_plus:
						mat.rim_enabled = true
						mat.rim = 0.22
						mat.rim_tint = 0.35
				elif is_cloth:
					# Matte woven fabric: NEVER apply skin SSS or chrome metallic to cloth!
					mat.metallic = 0.06
					mat.metallic_specular = 0.34
					mat.subsurf_scatter_enabled = false
					if forward_plus:
						mat.rim_enabled = true
						mat.rim = 0.09
						mat.rim_tint = 0.25
				elif is_boots:
					mat.metallic_specular = 0.72
					mat.subsurf_scatter_enabled = false
					if forward_plus:
						mat.rim_enabled = true
						mat.rim = 0.14
						mat.rim_tint = 0.15
				elif is_skin:
					mat.metallic = 0.0
					mat.metallic_specular = 0.48
					if forward_plus:
						# Warm realistic skin subsurface scattering EXCLUSIVELY on skin!
						mat.subsurf_scatter_enabled = true
						mat.subsurf_scatter_strength = 0.28
						mat.subsurf_scatter_skin_mode = true
						mat.rim_enabled = true
						mat.rim = 0.14
						mat.rim_tint = 0.45
				mi.set_surface_override_material(s, mat)


func _index_animations(ap: AnimationPlayer) -> void:
	clip_map.clear()
	for anim_name in ap.get_animation_list():
		var full := String(anim_name)
		var lower := full.get_slice("/", full.get_slice_count("/") - 1).to_lower()
		var anim := ap.get_animation(full)
		if anim:
			if "idle" in lower:
				anim.loop_mode = Animation.LOOP_LINEAR
				clip_map["idle"] = full
			elif "walk" in lower:
				anim.loop_mode = Animation.LOOP_LINEAR
				clip_map["walk"] = full
			elif "run" in lower:
				anim.loop_mode = Animation.LOOP_LINEAR
				clip_map["run"] = full
			elif "jump" in lower:
				anim.loop_mode = Animation.LOOP_NONE
				clip_map["jump"] = full
			elif "fall" in lower:
				anim.loop_mode = Animation.LOOP_LINEAR
				clip_map["fall"] = full


func _add_spring_collider(sim: Node, cls_name: String, col_name: String, bone_name: String, offset: Vector3, radius: float, height: float = 0.0) -> void:
	if not ClassDB.class_exists(cls_name):
		return
	var col: Node = ClassDB.instantiate(cls_name)
	if col == null:
		return
	col.name = col_name
	col.set("bone_name", bone_name)
	col.set("position_offset", offset)
	col.set("radius", maxf(0.015, radius))
	if height > 0.0:
		col.set("height", maxf(height, radius * 2.0 + 0.01))
	sim.add_child(col)


func _min_dist_to_points(p: Vector3, pts: Array[Vector3]) -> float:
	var best: float = 1e9
	for q in pts:
		best = minf(best, p.distance_to(q))
	return best


func _min_dist_to_segment(a: Vector3, b: Vector3, pts: Array[Vector3]) -> float:
	var ab: Vector3 = b - a
	var ab_len2: float = maxf(ab.length_squared(), 1e-8)
	var best: float = 1e9
	for q in pts:
		var t: float = clampf((q - a).dot(ab) / ab_len2, 0.0, 1.0)
		best = minf(best, q.distance_to(a + ab * t))
	return best


func _setup_spring_bones(skel: Skeleton3D) -> void:
	# -------------------------------------------------------------------------
	# 1. Hair Ponytail Simulator (world-space inertia + campus breeze & air drag)
	#    Decoupled from skirt so wind/sprint drag NEVER blows front skirt into legs!
	# -------------------------------------------------------------------------
	if skel.find_bone("Hair_Ponytail_01") >= 0 and skel.find_bone("Hair_Ponytail_05") >= 0:
		var hsim: Node = ClassDB.instantiate("SpringBoneSimulator3D")
		if hsim:
			hsim.name = "AAAHairSpringBones"
			skel.add_child(hsim)
			hair_spring_sim = hsim
			if skel.find_bone("Chest") >= 0:
				_add_spring_collider(hsim, "SpringBoneCollisionCapsule3D", "ColChest", "Chest", Vector3(0.0, 0.06, -0.042), 0.088, 0.28)
			if skel.find_bone("Head") >= 0:
				_add_spring_collider(hsim, "SpringBoneCollisionCapsule3D", "ColHead", "Head", Vector3(0.0, 0.09, -0.040), 0.066, 0.20)
			hsim.call("set_setting_count", 1)
			hsim.call("set_root_bone_name", 0, "Hair_Ponytail_01")
			hsim.call("set_end_bone_name", 0, "Hair_Ponytail_05")
			hsim.call("set_extend_end_bone", 0, true)
			hsim.call("set_end_bone_length", 0, 0.04)
			hsim.call("set_center_from", 0, 0) # CENTER_FROM_WORLD_ORIGIN for flowing ponytail trail
			hsim.call("set_stiffness", 0, 2.35)
			hsim.call("set_drag", 0, 0.58)
			hsim.call("set_gravity", 0, 0.52)
			hsim.call("set_gravity_direction", 0, Vector3.DOWN)
			hsim.call("set_radius", 0, 0.020)
			hsim.call("set_enable_all_child_collisions", 0, true)

	# -------------------------------------------------------------------------
	# 2. Skirt & Bust Simulator (Hips/Chest-relative frame + full pelvis/glute/thigh colliders)
	#    Simulates in bone-local reference space (CENTER_FROM_BONE = 2) with zero inward
	#    wind drag, preserving the zero-clipping authored skirt animation while adding soft
	#    secondary flutter shielded by dynamically fitted pelvis, buttock, and thigh colliders.
	# -------------------------------------------------------------------------
	var sim: Node = ClassDB.instantiate("SpringBoneSimulator3D")
	if sim == null:
		return
	sim.name = "AAASpringBones"
	skel.add_child(sim)
	spring_sim = sim

	var chains: Array[Dictionary] = []
	var skirt_rest_pts: Array[Vector3] = []
	var skirt_radius: float = 0.018
	var skirt_ext_len: float = 0.032

	for tag in ["F", "FR", "R", "BR", "B", "BL", "L", "FL"]:
		var rname := "Skirt_%s_01" % tag
		var ename := "Skirt_%s_02" % tag
		var r_idx := skel.find_bone(rname)
		var e_idx := skel.find_bone(ename)
		if r_idx >= 0 and e_idx >= 0:
			var gp1 := skel.get_bone_global_rest(r_idx)
			var gp2 := skel.get_bone_global_rest(e_idx)
			skirt_rest_pts.append(gp1.origin)
			skirt_rest_pts.append(gp2.origin)
			skirt_rest_pts.append(gp2.origin + gp2.basis.y.normalized() * skirt_ext_len)
			chains.append({
				"root": rname,
				"end": ename,
				"center_bone": "Hips",
				"stiffness": 3.85,
				"drag": 0.74,
				"gravity": 0.06,
				"radius": skirt_radius,
				"ext_len": skirt_ext_len,
			})

	var has_skirt_chains := not chains.is_empty()

	for side in ["L", "R"]:
		var bname := "Bust_%s" % side
		if skel.find_bone(bname) >= 0:
			var c_bone := "UpperChest" if skel.find_bone("UpperChest") >= 0 else "Chest"
			chains.append({
				"root": bname,
				"end": bname,
				"center_bone": c_bone,
				"stiffness": 3.4,
				"drag": 0.72,
				"gravity": 0.04,
				"radius": 0.014,
				"ext_len": 0.025,
			})

	# Dynamically fit lower-body pelvis, buttock, and thigh colliders strictly inside the rest skirt ring
	# so Idle never bulges out, while Run/Jump/Stop can NEVER fold skirt bones into thighs or safety shorts.
	if has_skirt_chains:
		var hips_idx := skel.find_bone("Hips")
		var lu_idx := skel.find_bone("LeftUpperLeg")
		var ru_idx := skel.find_bone("RightUpperLeg")
		var ll_idx := skel.find_bone("LeftLowerLeg")
		var rl_idx := skel.find_bone("RightLowerLeg")
		var fb_idx := skel.find_bone("Skirt_B_02")
		var ff_idx := skel.find_bone("Skirt_F_02")
		var margin: float = skirt_radius + 0.005

		if hips_idx >= 0:
			var hips_rest := skel.get_bone_global_rest(hips_idx)
			var hips_inv := hips_rest.affine_inverse()
			var z_mid_world: float = 0.0
			var y_mid_world: float = hips_rest.origin.y - 0.02
			var back_dir_world := Vector3(0.0, 0.0, 1.0)
			if fb_idx >= 0 and ff_idx >= 0:
				var pb := skel.get_bone_global_rest(fb_idx).origin
				var pf := skel.get_bone_global_rest(ff_idx).origin
				z_mid_world = (pb.z + pf.z) * 0.5
				y_mid_world = (pb.y + pf.y) * 0.5
				var fb_vec := Vector3(0.0, 0.0, pb.z - pf.z)
				if fb_vec.length() > 0.01:
					back_dir_world = fb_vec.normalized()

			# Central Pelvis / Hips core sphere
			var pelvis_world := Vector3(hips_rest.origin.x, y_mid_world + 0.015, z_mid_world)
			var pelvis_r := clampf(_min_dist_to_points(pelvis_world, skirt_rest_pts) - margin, 0.045, 0.082)
			_add_spring_collider(sim, "SpringBoneCollisionSphere3D", "ColPelvis", "Hips", hips_inv * pelvis_world, pelvis_r)

			# Left & Right Buttock / Glute spheres (blocks rear skirt panels from crumpling into shorts!)
			for side_pair in [["ColGluteL", lu_idx], ["ColGluteR", ru_idx]]:
				var u_idx: int = int(side_pair[1])
				if u_idx < 0:
					continue
				var u_orig := skel.get_bone_global_rest(u_idx).origin
				var glute_world := Vector3(u_orig.x * 0.72, y_mid_world - 0.005, z_mid_world) + back_dir_world * 0.022
				var glute_r := clampf(_min_dist_to_points(glute_world, skirt_rest_pts) - margin, 0.042, 0.072)
				_add_spring_collider(sim, "SpringBoneCollisionSphere3D", String(side_pair[0]), "Hips", hips_inv * glute_world, glute_r)

		# Left & Right Upper Thigh capsules + hip-root guard spheres (move live with leg animations & Foot-IK!)
		for leg_spec in [
			{"cap": "ColThighL", "sph": "ColHipGuardL", "up": lu_idx, "lo": ll_idx, "name": "LeftUpperLeg"},
			{"cap": "ColThighR", "sph": "ColHipGuardR", "up": ru_idx, "lo": rl_idx, "name": "RightUpperLeg"},
		]:
			var u_idx: int = int(leg_spec["up"])
			var l_idx: int = int(leg_spec["lo"])
			if u_idx < 0 or l_idx < 0:
				continue
			var u_rest := skel.get_bone_global_rest(u_idx)
			var l_rest := skel.get_bone_global_rest(l_idx)
			var thigh_len: float = clampf(u_rest.origin.distance_to(l_rest.origin), 0.30, 0.52)
			var thigh_dir := u_rest.basis.y.normalized()
			var seg_a := u_rest.origin + thigh_dir * (thigh_len * 0.14)
			var seg_b := u_rest.origin + thigh_dir * (thigh_len * 0.78)
			var thigh_r := clampf(_min_dist_to_segment(seg_a, seg_b, skirt_rest_pts) - margin, 0.056, 0.086)
			_add_spring_collider(
				sim,
				"SpringBoneCollisionCapsule3D",
				String(leg_spec["cap"]),
				String(leg_spec["name"]),
				Vector3(0.0, thigh_len * 0.44, 0.0),
				thigh_r,
				thigh_len * 0.86
			)
			var guard_world := u_rest.origin + thigh_dir * (thigh_len * 0.12)
			var guard_r := clampf(_min_dist_to_points(guard_world, skirt_rest_pts) - margin, 0.052, 0.082)
			_add_spring_collider(
				sim,
				"SpringBoneCollisionSphere3D",
				String(leg_spec["sph"]),
				String(leg_spec["name"]),
				Vector3(0.0, thigh_len * 0.12, 0.0),
				guard_r
			)

	if chains.is_empty():
		return

	sim.call("set_setting_count", chains.size())
	for i in range(chains.size()):
		var c: Dictionary = chains[i]
		sim.call("set_root_bone_name", i, c["root"])
		sim.call("set_end_bone_name", i, c["end"])
		sim.call("set_extend_end_bone", i, true)
		sim.call("set_end_bone_length", i, c["ext_len"])
		var c_bone: String = String(c.get("center_bone", ""))
		if c_bone != "" and skel.find_bone(c_bone) >= 0:
			sim.call("set_center_from", i, 2) # CENTER_FROM_BONE (prevents world velocity lag!)
			sim.call("set_center_bone_name", i, c_bone)
		sim.call("set_stiffness", i, c["stiffness"])
		sim.call("set_drag", i, c["drag"])
		sim.call("set_gravity", i, c["gravity"])
		sim.call("set_gravity_direction", i, Vector3.DOWN)
		sim.call("set_radius", i, c["radius"])
		sim.call("set_enable_all_child_collisions", i, true)


func set_motion_dynamics(pitch_lean: float, roll_bank: float, world_velocity: Vector3 = Vector3.ZERO) -> void:
	_target_pitch_lean = clampf(pitch_lean, -0.16, 0.18)
	_target_roll_bank = clampf(roll_bank, -0.20, 0.20)
	_world_vel = world_velocity


func _play_clip(state_key: String, blend_sec: float, speed_scale: float) -> void:
	if not anim_player or not clip_map.has(state_key):
		return
	var target: String = clip_map[state_key]
	if current_clip != target or not anim_player.is_playing():
		anim_player.play(target, blend_sec)
		current_clip = target
	anim_player.speed_scale = speed_scale


func animate(speed: float, vertical: float, grounded: bool, dt: float):
	if is_campus_student:
		_animate_campus_student(speed, vertical, grounded, dt)
		return

	locomotion = "idle" if speed < 0.16 else "run" if speed > 6.4 else "walk"
	if not grounded:
		locomotion = "jump" if vertical > 0.25 else "fall"

	if is_aaa_rig:
		_animate_aaa(speed, vertical, grounded, dt)
	else:
		_animate_classic(speed, vertical, grounded, dt)


func _animate_campus_student(speed: float, vertical: float, grounded: bool, dt: float) -> void:
	model_pivot.rotation = Vector3.ZERO
	if not anim_player:
		return
	var next := "idle"
	var rate := 1.0
	if not grounded:
		next = "jump" if vertical > 0.0 else "fall"
	elif speed > (MOVEMENT.WALK_SPEED + MOVEMENT.RUN_SPEED) * 0.5:
		next = "run"
		rate = clampf(speed / MOVEMENT.RUN_SPEED, 0.7, 1.25)
	elif speed > 0.12:
		next = "walk"
		rate = clampf(speed / MOVEMENT.WALK_SPEED, 0.55, 1.3)
	locomotion = next
	if next != current_clip and anim_player.has_animation(StringName(next)):
		current_clip = next
		anim_player.play(StringName(next), 0.13)
	anim_player.speed_scale = rate
	anim_player.advance(dt)


func _animate_aaa(speed: float, _vertical: float, grounded: bool, dt: float) -> void:
	_wind_clock += dt
	# Keep full-body pivot almost upright so IK-planted feet stay firmly grounded;
	# route organic acceleration pitch, curve banking, and Head Look-At into AAAIKModifier bones!
	var k: float = 1.0 - exp(-dt * 11.0)
	_cur_pitch_lean = lerpf(_cur_pitch_lean, _target_pitch_lean if grounded else 0.0, k)
	_cur_roll_bank = lerpf(_cur_roll_bank, _target_roll_bank if grounded else 0.0, k)
	model_pivot.rotation.x = -_cur_pitch_lean * 0.25
	model_pivot.rotation.z = _cur_roll_bank * 0.28

	if ik_modifier and is_instance_valid(ik_modifier):
		ik_modifier.is_grounded = grounded
		ik_modifier.travel_speed = speed
		ik_modifier.target_spine_lean = _cur_pitch_lean * 0.85
		ik_modifier.target_spine_bank = _cur_roll_bank * 0.85
		# Smoothly glance into turns as the player steers around campus corners
		ik_modifier.target_look_yaw = clampf(-_cur_roll_bank * 2.2, -0.48, 0.48)
		ik_modifier.target_look_pitch = clampf(_cur_pitch_lean * 0.45, -0.14, 0.16)

	# Drive cross-faded IK-baked skeletal animation with persona-tuned graceful cadence
	var entry: Dictionary = available_roster[roster_index] if not available_roster.is_empty() else {}
	match locomotion:
		"idle":
			_play_clip("idle", 0.24, 1.0)
		"walk":
			var w_ref: float = float(entry.get("walk_ref_mps", 3.6))
			var w_max: float = float(entry.get("walk_max_scale", 1.32))
			var w_scale: float = clampf(speed / w_ref, 0.72, w_max)
			_play_clip("walk", 0.22, w_scale)
		"run":
			var r_ref: float = float(entry.get("run_ref_mps", 7.0))
			var r_max: float = float(entry.get("run_max_scale", 1.38))
			var r_scale: float = clampf(speed / r_ref, 0.85, r_max)
			_play_clip("run", 0.18, r_scale)
		"jump":
			_play_clip("jump", 0.08, 1.08)
		"fall":
			_play_clip("fall", 0.14, 1.0)

	# Dynamic campus breeze + aerodynamic drag EXCLUSIVELY on hair ponytail (never blows front skirt into legs!)
	if hair_spring_sim and is_instance_valid(hair_spring_sim):
		var breeze := Vector3(
			0.12 * sin(_wind_clock * 1.45) + 0.05 * sin(_wind_clock * 3.1),
			0.02 * sin(_wind_clock * 2.2),
			0.14 * cos(_wind_clock * 1.15)
		)
		var air_drag := (-_world_vel * 0.055).limit_length(0.55)
		air_drag.y = clampf(air_drag.y, -0.35, 0.35)
		hair_spring_sim.set("external_force", breeze + air_drag)

	# Skirt/bust simulator stays strictly Hips-relative with zero inward wind drag!
	if spring_sim and is_instance_valid(spring_sim):
		spring_sim.set("external_force", Vector3.ZERO)


func _animate_classic(speed: float, vertical: float, grounded: bool, dt: float) -> void:
	model_pivot.rotation = Vector3.ZERO
	if bones.is_empty():
		return
	_restore()
	blend = move_toward(blend, clampf(speed / 2.6, 0.0, 1.0), dt * 7.0)
	phase += speed * dt * 3.5
	var stride := sin(phase) * blend
	if grounded:
		bones.Human.position.y += absf(stride) * 0.016
		bones.Torso.rotation.x = -0.025 * speed
		for side in ["L", "R"]:
			var wave := stride * (1.0 if side == "L" else -1.0)
			bones["Leg" + side].rotation.x = wave * 0.50
			bones["Knee" + side].rotation.x = -maxf(0.0, -wave) * 0.65
			bones["Foot" + side].rotation.x = -wave * 0.20
			bones["Arm" + side].rotation.x = -wave * 0.38
			bones["Arm" + side].rotation.z = 0.06 * (1.0 if side == "L" else -1.0)
			bones["Fore" + side].rotation.x = -0.14 - absf(wave) * 0.22
	else:
		for side in ["L", "R"]:
			bones["Leg" + side].rotation.x = 0.35
			bones["Knee" + side].rotation.x = -0.70
			bones["Foot" + side].rotation.x = 0.20
			bones["Arm" + side].rotation.x = -0.65
			bones["Arm" + side].rotation.z = 0.18 * (1.0 if side == "L" else -1.0)
			bones["Fore" + side].rotation.x = -0.35
