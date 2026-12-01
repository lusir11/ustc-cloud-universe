extends SceneTree

class RigProbe extends "res://scripts/player_avatar.gd":
	func _ready() -> void:
		model_pivot = Node3D.new()
		add_child(model_pivot)

	func attach(rig: Node3D) -> void:
		active_model = rig
		model_pivot.add_child(rig)
		is_aaa_rig = true
		_setup_aaa_avatar(rig)

func _initialize() -> void:
	call_deferred("check_assets")

func check_assets() -> void:
	var music := root.get_node_or_null("CampusMusic") as AudioStreamPlayer
	if music:
		music.stop()
	var args := OS.get_cmdline_user_args()
	var result := {}
	for i in range(1, args.size()):
		var id := args[i]
		for suffix in ["", "_web"]:
			var key: String = id + suffix
			var asset := load("res://assets/%s.glb" % key) as PackedScene
			if asset == null:
				quit(2)
				return
			var model := asset.instantiate()
			var probe := RigProbe.new()
			root.add_child(probe)
			probe.attach(model)
			var skeletons := model.find_children("*", "Skeleton3D", true, false)
			var players := model.find_children("*", "AnimationPlayer", true, false)
			if skeletons.size() != 1 or players.size() != 1:
				push_error("Missing rig or player on " + key)
				quit(3)
				return
			var skeleton := skeletons[0] as Skeleton3D
			var player := players[0] as AnimationPlayer
			var names := player.get_animation_list()
			var parts := {}
			# Keep surface overrides alive until the dummy renderer releases its mesh instances.
			var overrides: Array[Material] = []
			for mesh in model.find_children("*", "MeshInstance3D", true, false):
				var mat := mesh.get_active_material(0) as StandardMaterial3D
				if mat == null or mat.albedo_texture == null:
					push_error("Missing imported material on " + key)
					quit(4)
					return
				parts[mesh.name] = {"material": mat.resource_name, "ao_enabled": mat.ao_enabled,
					"albedo_size": [mat.albedo_texture.get_width(), mat.albedo_texture.get_height()]}
				overrides.append(mat)
			var track_keys := {}
			for clip in ["Idle", "Walk", "Run", "Jump", "Fall"]:
				if not player.has_animation(clip):
					push_error("Missing clip " + clip + " on " + key)
					quit(5)
					return
				var anim := player.get_animation(clip)
				var keys := 0
				for track in anim.get_track_count():
					keys = maxi(keys, anim.track_get_key_count(track))
				track_keys[clip] = keys
			var total_springs := 0
			for node in skeleton.get_children():
				if node.is_class("SpringBoneSimulator3D"):
					total_springs += int(node.call("get_setting_count"))
			result[key] = {"bones": skeleton.get_bone_count(), "animations": Array(names), "parts": parts,
				"spring_chains": total_springs, "ik_active": probe.ik_modifier.active,
				"max_keys_per_track": track_keys}
			root.remove_child(probe)
			probe.free()
	var file := FileAccess.open(args[0], FileAccess.WRITE)
	file.store_string(JSON.stringify(result, "  "))
	file.close()
	await process_frame
	quit(0)
