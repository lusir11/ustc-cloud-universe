extends RefCounted
## Forensic live Godot 4.7.1 skirt-vs-body collision & visual close-up diagnostic.

static func frames(c: Node, count: int) -> void:
	for i in range(count):
		Input.mouse_mode = Input.MOUSE_MODE_CAPTURED
		await c.get_tree().physics_frame

static func snap(c: Node, out_dir: String, filename: String) -> bool:
	await c.get_tree().process_frame
	RenderingServer.force_draw()
	var img := c.get_viewport().get_texture().get_image()
	return img.save_png(out_dir + filename) == OK

static func inspect_colliders(skel: Skeleton3D, spring_sim: Node) -> Dictionary:
	var info := {}
	if skel == null or spring_sim == null:
		return info
	for bname in ["Hips", "LeftUpperLeg", "RightUpperLeg", "LeftLowerLeg", "RightLowerLeg", "Skirt_F_01", "Skirt_F_02", "Skirt_B_01", "Skirt_B_02", "Skirt_L_01", "Skirt_R_01"]:
		var bi := skel.find_bone(bname)
		if bi >= 0:
			var gp := skel.get_bone_global_pose(bi)
			info["bone_" + bname] = {
				"pos": [snappedf(gp.origin.x, 0.001), snappedf(gp.origin.y, 0.001), snappedf(gp.origin.z, 0.001)],
				"y_axis": [snappedf(gp.basis.y.x, 0.001), snappedf(gp.basis.y.y, 0.001), snappedf(gp.basis.y.z, 0.001)],
			}
	var cols := []
	for child in spring_sim.get_children():
		var bone_name := String(child.get("bone_name"))
		var bi := skel.find_bone(bone_name)
		var off: Vector3 = child.get("position_offset")
		var world_center := Vector3.ZERO
		if bi >= 0:
			var gp := skel.get_bone_global_pose(bi)
			world_center = gp * off
		cols.append({
			"name": child.name,
			"class": child.get_class(),
			"bone": bone_name,
			"bone_found": bi >= 0,
			"radius": child.get("radius"),
			"height": child.get("height"),
			"offset": [off.x, off.y, off.z],
			"skel_center": [snappedf(world_center.x, 0.001), snappedf(world_center.y, 0.001), snappedf(world_center.z, 0.001)],
		})
	info["colliders"] = cols
	# Also check actual Skirt bone deflection with SpringBoneSimulator3D active!
	var skirt_bones := {}
	for tag in ["F", "FR", "R", "BR", "B", "BL", "L", "FL"]:
		for seg in ["01", "02"]:
			var bn := "Skirt_%s_%s" % [tag, seg]
			var bi := skel.find_bone(bn)
			if bi >= 0:
				var gp := skel.get_bone_global_pose(bi)
				var rp := skel.get_bone_global_rest(bi)
				skirt_bones[bn] = {
					"rest": [snappedf(rp.origin.x, 0.001), snappedf(rp.origin.y, 0.001), snappedf(rp.origin.z, 0.001)],
					"pose": [snappedf(gp.origin.x, 0.001), snappedf(gp.origin.y, 0.001), snappedf(gp.origin.z, 0.001)],
				}
	info["skirt_bones"] = skirt_bones
	return info

static func run(c: Node3D) -> void:
	var out_dir := "D:/AI/Ai_blender/ustc-campus-dev/campus/references/champion_eval/skirt_diag_after_fix/"
	for arg in OS.get_cmdline_user_args():
		if arg.begins_with("--skirt-out="):
			out_dir = arg.trim_prefix("--skirt-out=").trim_suffix("/") + "/"
	DirAccess.make_dir_recursive_absolute(out_dir)
	c.get_window().grab_focus()
	await frames(c, 35)
	var p = c.player
	var report := {}

	for idx in [0, 1, 2, 3]:
		p.avatar.select_character(idx)
		var entry: Dictionary = p.avatar.available_roster[idx]
		var cid: String = String(entry["id"])
		await frames(c, 15)

		# Place on open sunlit Sakura Avenue
		p.set_view(Vector3(0.0, 0.16, 42.0), Vector3(0.0, 1.4, 120.0))
		await frames(c, 12)
		var idle_info := inspect_colliders(p.avatar.skeleton, p.avatar.spring_sim)

		# Close-up WALK side-front view focusing on hips/skirt!
		Input.action_press("forward")
		await frames(c, 35)
		p.orbit.position.y = 0.92
		p.orbit.rotation.y = p.avatar.rotation.y + PI - 0.85
		p.pitch = -0.05
		p.arm.rotation.x = p.pitch
		p._base_arm_len = 1.25
		p.arm.spring_length = 1.25
		await frames(c, 8)
		await snap(c, out_dir, "%s_01_walk_sidefront.png" % cid)
		var walk_info := inspect_colliders(p.avatar.skeleton, p.avatar.spring_sim)

		# Close-up RUN side-front view focusing on hips/skirt at full 9.4 m/s!
		Input.action_press("jog")
		await frames(c, 35)
		await snap(c, out_dir, "%s_02_run_sidefront.png" % cid)
		var run_info := inspect_colliders(p.avatar.skeleton, p.avatar.spring_sim)

		# Close-up RUN rear-3/4 view focusing on back of skirt!
		p.orbit.rotation.y = p.avatar.rotation.y + 0.55
		await frames(c, 10)
		await snap(c, out_dir, "%s_03_run_rear.png" % cid)

		# Close-up JUMP view focusing on skirt during jump!
		Input.action_press("jump")
		await frames(c, 8)
		p.orbit.rotation.y = p.avatar.rotation.y + PI - 0.70
		await frames(c, 4)
		await snap(c, out_dir, "%s_04_jump_closeup.png" % cid)
		Input.action_release("jump")
		Input.action_release("jog")
		Input.action_release("forward")
		await frames(c, 15)

		report[cid] = {"idle": idle_info, "walk": walk_info, "run": run_info}

	var f := FileAccess.open(out_dir + "skirt_diag_report.json", FileAccess.WRITE)
	if f:
		f.store_string(JSON.stringify(report, "\t"))
		f.close()
	print("SKIRT_DIAG_DONE")
	c.get_tree().quit(0)
