extends RefCounted
## Automated live Forward+ visual & locomotion QA showcase for AAA player characters.

static func frames(c: Node, count: int) -> void:
	for i in range(count):
		Input.mouse_mode = Input.MOUSE_MODE_CAPTURED
		await c.get_tree().physics_frame

static func snap(c: Node, out_dir: String, filename: String) -> bool:
	await c.get_tree().process_frame
	RenderingServer.force_draw()
	var img := c.get_viewport().get_texture().get_image()
	return img.save_png(out_dir + filename) == OK

static func run(c: Node3D) -> void:
	var out_dir := "D:/AI/Ai_blender/ustc-campus-dev/campus/references/hero_female_b/godot_verify/"
	for arg in OS.get_cmdline_user_args():
		if arg.begins_with("--hero-output="):
			out_dir = arg.trim_prefix("--hero-output=").trim_suffix("/") + "/"
	DirAccess.make_dir_recursive_absolute(out_dir)

	c.get_window().grab_focus()
	await frames(c, 45)
	var p = c.player
	var results := {}
	results["character_label"] = p.avatar.get_character_label() if p.avatar.has_method("get_character_label") else "unknown"
	results["is_aaa_rig"] = bool(p.avatar.get("is_aaa_rig"))
	results["has_skeleton"] = p.avatar.get("skeleton") != null
	results["has_anim_player"] = p.avatar.get("anim_player") != null
	results["has_spring_sim"] = p.avatar.get("spring_sim") != null

	# 1. Place on sunlit Sakura Avenue facing the camera so we see her face & full body clearly
	p.set_view(Vector3(0.0, 0.16, 42.0), Vector3(0.0, 1.4, 80.0))
	await frames(c, 15)
	# Orbit around front for crisp 3/4 portrait showcase in real campus sunlight
	p.orbit.rotation.y = p.avatar.rotation.y + PI - 0.32
	p.pitch = -0.05
	p.arm.rotation.x = p.pitch
	p._base_arm_len = 2.45
	p.arm.spring_length = 2.45
	await frames(c, 20)
	results["shot_01_campus_front"] = await snap(c, out_dir, "godot_01_campus_front.png")

	# 2. Close-up face & upper body check in real Godot 4.7 Forward+ SSS sunlight
	p.orbit.rotation.y = p.avatar.rotation.y + PI - 0.12
	p.orbit.position.y = 1.48
	p.pitch = 0.0
	p.arm.rotation.x = 0.0
	p._base_arm_len = 1.15
	p.arm.spring_length = 1.15
	await frames(c, 12)
	results["shot_02_campus_face"] = await snap(c, out_dir, "godot_02_campus_face.png")

	# 3. Standard third-person behind-the-shoulder gameplay view + Walking test
	p._base_arm_len = 3.25
	p.set_view(Vector3(0.0, 0.16, 42.0), Vector3(0.0, 1.4, 120.0))
	await frames(c, 12)
	var walk_start: Vector3 = p.global_position
	Input.action_press("forward")
	await frames(c, 45)
	results["shot_03_walking"] = await snap(c, out_dir, "godot_03_walking.png")
	results["walk_locomotion"] = p.avatar.locomotion
	results["walk_distance_m"] = snappedf(p.global_position.distance_to(walk_start), 0.01)

	# 4. Dynamic Sprinting + Turning test (checks Second-Order Dynamics banking + SpringBone hair/skirt flow!)
	Input.action_press("jog")
	Input.action_press("right")
	await frames(c, 36)
	# Swing camera slightly to side-rear 3/4 to capture full dynamic sprint silhouette + ponytail flow
	p.orbit.rotation.y += 0.65
	await frames(c, 14)
	results["shot_04_sprinting"] = await snap(c, out_dir, "godot_04_sprinting.png")
	results["run_locomotion"] = p.avatar.locomotion
	results["run_speed_mps"] = snappedf(Vector2(p.velocity.x, p.velocity.z).length(), 0.01)
	Input.action_release("right")
	Input.action_release("jog")
	Input.action_release("forward")

	# 5. Verify character switching across ALL AAA heroes + snap live Forward+ portrait of every hero
	p.set_view(Vector3(0.0, 0.16, 42.0), Vector3(0.0, 1.4, 80.0))
	await frames(c, 8)
	p.orbit.rotation.y = p.avatar.rotation.y + PI - 0.25
	p.orbit.position.y = 1.15
	p.pitch = -0.04
	p.arm.rotation.x = p.pitch
	p._base_arm_len = 2.35
	p.arm.spring_length = 2.35
	var roster_shots: Array = []
	var n_roster: int = p.avatar.available_roster.size()
	for idx in range(n_roster):
		var entry: Dictionary = p.avatar.available_roster[idx]
		if not bool(entry.get("aaa", false)):
			continue
		p.avatar.select_character(idx)
		await frames(c, 16)
		var cid: String = String(entry.get("id", "hero_%d" % idx))
		var ok: bool = await snap(c, out_dir, "godot_roster_%d_%s.png" % [idx, cid])
		roster_shots.append({
			"idx": idx,
			"id": cid,
			"label": p.avatar.get_character_label(),
			"has_skeleton": p.avatar.get("skeleton") != null,
			"has_anim_player": p.avatar.get("anim_player") != null,
			"has_spring_sim": p.avatar.get("spring_sim") != null,
			"shot_ok": ok,
		})
	p.avatar.select_character(0)
	await frames(c, 6)
	results["roster_all_5_qa"] = roster_shots

	var report_file := FileAccess.open(out_dir + "godot_qa_report.json", FileAccess.WRITE)
	if report_file:
		report_file.store_string(JSON.stringify(results, "\t"))
		report_file.close()
	print("HERO_SHOWCASE_QA ", JSON.stringify(results))
	c.get_tree().quit(0)
