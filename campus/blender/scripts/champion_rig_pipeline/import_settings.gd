extends SceneTree

# The importer operates on the generated AnimationPlayer child of each glTF root.
func _initialize() -> void:
	call_deferred("configure")

func configure() -> void:
	var music := root.get_node_or_null("CampusMusic") as AudioStreamPlayer
	if music:
		music.stop()
	var args := OS.get_cmdline_user_args()
	for i in range(0, args.size(), 2):
		var path := "res://assets/%s.glb.import" % args[i]
		var rate := args[i + 1].to_float()
		var preset := ConfigFile.new()
		if preset.load(path) != OK:
			push_error("Cannot read " + path)
			quit(1)
			return
		var options: Dictionary = preset.get_value("params", "_subresources", {})
		var nodes: Dictionary = options.get("nodes", {})
		var player: Dictionary = nodes.get("PATH:AnimationPlayer", {})
		if preset.get_value("params", "animation/fps") == rate and player.get("optimizer/enabled", true) == false:
			continue
		player["optimizer/enabled"] = false
		nodes["PATH:AnimationPlayer"] = player
		options["nodes"] = nodes
		preset.set_value("params", "_subresources", options)
		preset.set_value("params", "animation/fps", rate)
		if preset.save(path) != OK:
			push_error("Cannot write " + path)
			quit(2)
			return
		# Invalidate the generated scene import stamp when just the options changed.
		var scene_path: String = preset.get_value("remap", "path")
		var stamp := scene_path.get_basename() + ".md5"
		if FileAccess.file_exists(stamp) and DirAccess.remove_absolute(stamp) != OK:
			push_error("Cannot refresh import stamp " + stamp)
			quit(3)
			return
	await process_frame
	quit()
