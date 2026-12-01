extends RefCounted
## Cinematic 60 FPS AAA Character Showcase Video Recorder for USTC Cloud Universe.
## Usage:
##   Godot --audio-driver Dummy --resolution 1600x900 --fixed-fps 60 --write-movie <raw.avi>
##         --path <godot_dir> -- --character-reel=<0..4>
## Produces clean, distraction-free 18.8s showcase:
##   Beat 1 (0.0-2.2s): Sunlit Front Face Close-Up
##   Beat 2 (2.2-4.5s): Side Profile Close-Up (Right -> Left 3/4)
##   Beat 3 (4.5-9.0s): Full-Body 360° Turntable Showcase
##   Beat 4 (9.0-13.0s): Campus Walk Tracking (Front-3/4 -> Side -> Rear-3/4)
##   Beat 5 (13.0-16.5s): Campus Run & Physics Tracking (Rear-3/4 -> Side -> Front-3/4)
##   Beat 6 (16.5-18.8s): Jump & Landing -> Hero Finale Hold

const META := [
	{"id": "hero_female_b", "num": "01", "name": "高马尾甜酷女神", "sub": "混元 V3.6 8K PBR · 76 骨独立分件 · 双物理碰撞裙摆/马尾", "height": 1.70},
	{"id": "hero_female_a", "num": "02", "name": "黑长卷高定御姐", "sub": "混元 V3.6 8K PBR · 71 骨独立分件 · T 台窄步轨 & 防穿裙物理", "height": 1.72},
	{"id": "hero_female_c", "num": "03", "name": "清冷学院女神",   "sub": "混元 V3.6 8K PBR · 71 骨独立分件 · 学院轻盈步态 & 格纹百褶裙", "height": 1.70},
	{"id": "hero_female_d", "num": "04", "name": "新中式冷美人",   "sub": "混元 V3.6 8K PBR · 71 骨独立分件 · 细高跟仪态 & 樱花一片裙", "height": 1.70},
	{"id": "hero_male_e",   "num": "05", "name": "冷峻校园男神",   "sub": "混元 V3.6 8K PBR · 53 骨独立分件 · 1.82m 挺拔校园步态", "height": 1.82},
]


static func ease_io(t: float) -> float:
	var x := clampf(t, 0.0, 1.0)
	return x * x * (3.0 - 2.0 * x)


static func hide_all_game_ui(c: Node) -> void:
	if c.get("hud") != null:
		c.hud.visible = false
	if c.get("locator") != null:
		c.locator.visible = false
	for child in c.find_children("*", "CanvasLayer", true, false):
		child.visible = false


static func create_reel_overlay(c: Node, info: Dictionary) -> Dictionary:
	var layer := CanvasLayer.new()
	layer.name = "CharacterReelOverlay"
	layer.layer = 50
	c.add_child(layer)

	var root := Control.new()
	root.set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	root.mouse_filter = Control.MOUSE_FILTER_IGNORE
	layer.add_child(root)

	var font: Font = preload("res://scripts/campus_font.gd").get_font()

	# Bottom-left sleek glass title badge
	var card := PanelContainer.new()
	card.set_anchors_and_offsets_preset(Control.PRESET_BOTTOM_LEFT)
	card.offset_left = 34
	card.offset_bottom = -28
	card.offset_right = 640
	card.offset_top = -114
	var style := StyleBoxFlat.new()
	style.bg_color = Color(0.05, 0.07, 0.10, 0.68)
	style.border_width_left = 4
	style.border_color = Color(0.98, 0.78, 0.84, 0.92)
	style.corner_radius_top_right = 10
	style.corner_radius_bottom_right = 10
	style.content_margin_left = 18
	style.content_margin_right = 20
	style.content_margin_top = 11
	style.content_margin_bottom = 11
	card.add_theme_stylebox_override("panel", style)
	root.add_child(card)

	var vb := VBoxContainer.new()
	vb.add_theme_constant_override("separation", 4)
	card.add_child(vb)

	var title := Label.new()
	title.text = "角色 %s · %s" % [info["num"], info["name"]]
	title.add_theme_font_override("font", font)
	title.add_theme_font_size_override("font_size", 24)
	title.add_theme_color_override("font_color", Color(1.0, 0.98, 0.94, 1.0))
	vb.add_child(title)

	var sub := Label.new()
	sub.text = String(info["sub"])
	sub.add_theme_font_override("font", font)
	sub.add_theme_font_size_override("font_size", 14)
	sub.add_theme_color_override("font_color", Color(0.86, 0.90, 0.94, 0.92))
	vb.add_child(sub)

	# Top-right sleek live action pill
	var pill := PanelContainer.new()
	pill.set_anchors_and_offsets_preset(Control.PRESET_TOP_RIGHT)
	pill.offset_right = -34
	pill.offset_left = -330
	pill.offset_top = 28
	pill.offset_bottom = 70
	var pstyle := StyleBoxFlat.new()
	pstyle.bg_color = Color(0.05, 0.07, 0.10, 0.62)
	pstyle.corner_radius_top_left = 18
	pstyle.corner_radius_top_right = 18
	pstyle.corner_radius_bottom_left = 18
	pstyle.corner_radius_bottom_right = 18
	pstyle.content_margin_left = 18
	pstyle.content_margin_right = 18
	pstyle.content_margin_top = 7
	pstyle.content_margin_bottom = 7
	pill.add_theme_stylebox_override("panel", pstyle)
	root.add_child(pill)

	var beat_label := Label.new()
	beat_label.horizontal_alignment = HORIZONTAL_ALIGNMENT_CENTER
	beat_label.text = "正脸五官特写"
	beat_label.add_theme_font_override("font", font)
	beat_label.add_theme_font_size_override("font_size", 17)
	beat_label.add_theme_color_override("font_color", Color(1.0, 0.92, 0.78, 1.0))
	pill.add_child(beat_label)

	# Top-left subtle project signature
	var sig := Label.new()
	sig.text = "科大云宇宙 · 3A 角色实机展示（Godot 4.7 Forward+）"
	sig.position = Vector2(34, 30)
	sig.add_theme_font_override("font", font)
	sig.add_theme_font_size_override("font_size", 15)
	sig.add_theme_color_override("font_color", Color(1.0, 0.98, 0.93, 0.88))
	sig.add_theme_color_override("font_shadow_color", Color(0.0, 0.0, 0.0, 0.65))
	sig.add_theme_constant_override("shadow_offset_x", 1)
	sig.add_theme_constant_override("shadow_offset_y", 1)
	root.add_child(sig)

	return {"layer": layer, "beat_label": beat_label}


static func run(c: Node3D) -> void:
	var char_idx := 0
	for arg in OS.get_cmdline_user_args():
		if arg.begins_with("--character-reel="):
			char_idx = int(arg.trim_prefix("--character-reel="))
	char_idx = clampi(char_idx, 0, META.size() - 1)
	var info: Dictionary = META[char_idx]
	var h: float = float(info["height"])

	# Silence BGM cleanly
	var music := c.get_tree().root.get_node_or_null("CampusMusic") as AudioStreamPlayer
	if music:
		music.stop()

	# Warm up world, shaders, GI, and character selection cleanly before recording window starts
	c.get_window().grab_focus()
	hide_all_game_ui(c)
	var p = c.player
	p.avatar.select_character(char_idx)

	# Position in center of open sunlit Sakura Avenue facing South (+Z) so sunlight bathes front face!
	# Note: set_view(pos, target) faces +Z when target.z > pos.z -> forward direction is +Z (azimuth = 0)
	p.set_view(Vector3(0.0, 0.16, 36.0), Vector3(0.0, 1.4, 140.0))
	for _i in range(36):
		Input.mouse_mode = Input.MOUSE_MODE_CAPTURED
		hide_all_game_ui(c)
		await c.get_tree().physics_frame

	# Dedicated cinema camera (zero spring-arm jitter or tree collision snaps!)
	var cam := Camera3D.new()
	cam.name = "CinemaReelCamera"
	cam.fov = 38.0
	cam.near = 0.06
	cam.far = 1600.0
	cam.cull_mask = p.camera.cull_mask
	c.add_child(cam)
	cam.current = true

	# Soft subtle fill light attached to cinema camera so shadow-side profiles stay luminous & crisp
	var fill := OmniLight3D.new()
	fill.name = "CinemaFaceFill"
	fill.light_color = Color(1.0, 0.96, 0.92)
	fill.light_energy = 0.42
	fill.omni_range = 5.5
	fill.omni_attenuation = 1.6
	fill.shadow_enabled = false
	cam.add_child(fill)

	var ui := create_reel_overlay(c, info)
	var beat_label: Label = ui["beat_label"]

	# Place camera smoothly at initial Beat 1 Front Face shot and let 2 frames settle
	var base_yaw: float = p.avatar.rotation.y
	# Character faces local -Z in avatar space; compute world forward direction directly from avatar basis!
	var fwd_init: Vector3 = (p.avatar.global_transform.basis * Vector3(0.0, 0.0, -1.0)).normalized()
	var face_y: float = h - 0.145
	var smooth_focus: Vector3 = p.global_position + Vector3(0.0, face_y, 0.0)
	var smooth_cam: Vector3 = smooth_focus + fwd_init * 1.12 + Vector3(0.0, 0.02, 0.0)
	cam.global_position = smooth_cam
	cam.look_at(smooth_focus, Vector3.UP)
	await c.get_tree().process_frame
	await c.get_tree().process_frame

	# Record exact starting rendered frame so FFmpeg trims startup loading cleanly!
	var start_frame: int = Engine.get_frames_drawn()
	print("REEL_META ", JSON.stringify({
		"char_idx": char_idx,
		"id": info["id"],
		"start_frame": start_frame,
		"fps": 60,
	}))

	var fps := 60.0
	var total_sec := 19.2
	var total_frames := int(round(total_sec * fps))

	for fi in range(total_frames):
		Input.mouse_mode = Input.MOUSE_MODE_CAPTURED
		var t: float = float(fi) / fps
		var char_pos: Vector3 = p.global_position
		# Forward vector of character in world XZ plane (Godot humanoid faces local -Z)
		var char_fwd: Vector3 = (p.avatar.global_transform.basis * Vector3(0.0, 0.0, -1.0))
		char_fwd.y = 0.0
		if char_fwd.length_squared() < 0.001:
			char_fwd = Vector3(0.0, 0.0, 1.0)
		char_fwd = char_fwd.normalized()
		var char_yaw: float = atan2(char_fwd.x, char_fwd.z)

		# Locomotion input timeline (keep player orbit pointed cleanly down Sakura Avenue +Z!)
		if t >= 9.0 and t < 13.0:
			p.orbit.rotation.y = PI # camera forward = +Z so "forward" walks straight south down Sakura Avenue
			if not Input.is_action_pressed("forward"):
				Input.action_press("forward")
			if Input.is_action_pressed("jog"):
				Input.action_release("jog")
		elif t >= 13.0 and t < 17.5:
			p.orbit.rotation.y = PI
			if not Input.is_action_pressed("forward"):
				Input.action_press("forward")
			if not Input.is_action_pressed("jog"):
				Input.action_press("jog")
			# Subtle graceful gentle S-curve weave at 14.5-15.6s to showcase Head Look-At & SpringBones!
			if t >= 14.6 and t < 15.15:
				if not Input.is_action_pressed("right"):
					Input.action_press("right")
			else:
				if Input.is_action_pressed("right"):
					Input.action_release("right")
			if t >= 15.15 and t < 15.70:
				if not Input.is_action_pressed("left"):
					Input.action_press("left")
			else:
				if Input.is_action_pressed("left"):
					Input.action_release("left")
			# Clean Jump at t = 16.35s!
			if t >= 16.35 and t < 16.52:
				if not Input.is_action_pressed("jump"):
					Input.action_press("jump")
			else:
				if Input.is_action_pressed("jump"):
					Input.action_release("jump")
		else:
			if Input.is_action_pressed("jump"):
				Input.action_release("jump")
			if Input.is_action_pressed("left"):
				Input.action_release("left")
			if Input.is_action_pressed("right"):
				Input.action_release("right")
			if Input.is_action_pressed("jog"):
				Input.action_release("jog")
			if Input.is_action_pressed("forward"):
				Input.action_release("forward")

		# Camera choreography (azimuth relative to character front: 0 = front face, PI/2 = right profile, PI = back)
		var azim: float = 0.0
		var dist: float = 1.12
		var target_y: float = face_y
		var cam_elev: float = 0.02
		var target_fov: float = 36.0
		var cam_lerp: float = 0.16

		if t < 2.2:
			# Beat 1: Sunlit Front Face Close-Up (subtle dolly-in & slight 12° living glance)
			beat_label.text = "01 · 正脸五官与材质特写"
			var u := ease_io(t / 2.2)
			azim = lerpf(-0.14, 0.14, u)
			dist = lerpf(1.16, 0.96, u)
			target_y = face_y
			cam_elev = 0.015
			target_fov = 35.0
		elif t < 4.6:
			# Beat 2: Side Profile Close-Up (Right profile -> Left 3/4 profile)
			beat_label.text = "02 · 侧脸轮廓与发型细节"
			var u := (t - 2.2) / 2.4
			if u < 0.55:
				var k := ease_io(u / 0.55)
				azim = lerpf(0.14, 1.18, k)
			else:
				var k := ease_io((u - 0.55) / 0.45)
				azim = lerpf(1.18, -0.88, k)
			dist = 1.06
			target_y = face_y - 0.03
			cam_elev = 0.01
			target_fov = 36.0
		elif t < 9.0:
			# Beat 3: Full-Body 360° Turntable Showcase
			beat_label.text = "03 · 360° 全身建模环绕"
			var u := (t - 4.6) / 4.4
			var pull := ease_io(minf(u / 0.22, 1.0))
			var orbit_u := ease_io(u)
			azim = lerpf(-0.88, -0.88 + TAU, orbit_u)
			dist = lerpf(1.06, 2.75 if h < 1.76 else 2.95, pull)
			target_y = lerpf(face_y - 0.03, h * 0.52, pull)
			cam_elev = lerpf(0.01, 0.16, pull)
			target_fov = lerpf(36.0, 42.0, pull)
		elif t < 13.0:
			# Beat 4: Campus Walk Tracking (Front-3/4 -> Side Profile -> Rear-3/4)
			beat_label.text = "04 · 优雅校园行走步态"
			var u := ease_io((t - 9.0) / 4.0)
			azim = lerpf(0.55, PI - 0.48, u)
			dist = 2.60 if h < 1.76 else 2.80
			target_y = h * 0.53
			cam_elev = 0.20
			target_fov = 45.0
			cam_lerp = 0.14
		elif t < 16.2:
			# Beat 5: Campus Run & Skirt/Hair Physics Tracking (Rear-3/4 -> Side -> Front-3/4)
			beat_label.text = "05 · 轻盈奔跑与物理动态"
			var u := ease_io((t - 13.0) / 3.2)
			azim = lerpf(PI - 0.42, 0.62, u)
			dist = 2.65 if h < 1.76 else 2.85
			target_y = h * 0.54
			cam_elev = 0.22
			target_fov = 47.0
			cam_lerp = 0.18
		else:
			# Beat 6: Jump, Landing & Full-Body Hero Finale (keep full body + boots cleanly in frame!)
			beat_label.text = "06 · 轻盈起跳落地 & 定格"
			var u := ease_io((t - 16.2) / 3.0)
			azim = lerpf(0.62, -0.26, u)
			dist = lerpf(2.95 if h < 1.76 else 3.15, 2.70 if h < 1.76 else 2.90, u)
			target_y = lerpf(h * 0.54, h * 0.50, u)
			cam_elev = lerpf(0.24, 0.14, u)
			target_fov = lerpf(47.0, 43.0, u)
			cam_lerp = 0.18

		var cam_angle: float = char_yaw + azim
		var offset := Vector3(sin(cam_angle) * dist, cam_elev, cos(cam_angle) * dist)
		var desired_focus := char_pos + Vector3(0.0, target_y, 0.0)
		var desired_cam := desired_focus + offset

		smooth_focus = smooth_focus.lerp(desired_focus, cam_lerp)
		smooth_cam = smooth_cam.lerp(desired_cam, cam_lerp)
		cam.fov = lerpf(cam.fov, target_fov, 0.12)
		cam.global_position = smooth_cam
		cam.look_at(smooth_focus, Vector3.UP)

		await c.get_tree().physics_frame

	var end_frame: int = Engine.get_frames_drawn()
	print("REEL_DONE ", JSON.stringify({
		"char_idx": char_idx,
		"id": info["id"],
		"start_frame": start_frame,
		"end_frame": end_frame,
		"recorded_frames": end_frame - start_frame,
	}))
	c.get_tree().quit(0)
