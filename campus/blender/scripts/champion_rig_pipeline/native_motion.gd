extends SceneTree

func _initialize() -> void:
	call_deferred("sample")

func sample() -> void:
	var music := root.get_node_or_null("CampusMusic") as AudioStreamPlayer
	if music:
		music.stop()
	var args := OS.get_cmdline_user_args()
	var output_dir := args[0]
	var sample_hz := args[1].to_float()
	for i in range(2,args.size()):
		var id := args[i]
		var scene := load("res://assets/%s.glb" % id) as PackedScene
		if scene == null:
			quit(2)
			return
		var model := scene.instantiate()
		root.add_child(model)
		var skeleton := model.find_children("*","Skeleton3D",true,false)[0] as Skeleton3D
		var player := model.find_children("*","AnimationPlayer",true,false)[0] as AnimationPlayer
		var boots := model.find_child("Hero_Boots_Accessories",true,false) as MeshInstance3D
		if boots == null or boots.mesh.get_surface_count() != 1 or boots.skin == null:
			push_error("Expected one native skinned boot surface on " + id)
			quit(3)
			return
		if not boots.global_transform.is_equal_approx(skeleton.global_transform):
			push_error("Boots and skeleton do not share an object transform on " + id)
			quit(4)
			return
		player.callback_mode_process = AnimationMixer.ANIMATION_CALLBACK_MODE_PROCESS_MANUAL
		var arrays := boots.mesh.surface_get_arrays(0)
		var vertices: PackedVector3Array = arrays[Mesh.ARRAY_VERTEX]
		var joints: PackedInt32Array = arrays[Mesh.ARRAY_BONES]
		var weights: PackedFloat32Array = arrays[Mesh.ARRAY_WEIGHTS]
		var bin := FileAccess.open(output_dir.path_join(id+".bin"),FileAccess.WRITE)
		bin.store_buffer(vertices.to_byte_array())
		bin.store_buffer(joints.to_byte_array())
		bin.store_buffer(weights.to_byte_array())
		var used := {}
		for w in weights.size():
			if weights[w] > 0:
				used[joints[w]]=true
		var indices: Array = used.keys()
		indices.sort()
		var bone_ids := PackedInt32Array()
		for j in indices:
			var bone := skeleton.find_bone(boots.skin.get_bind_name(j))
			if bone < 0:
				bone = boots.skin.get_bind_bone(j)
			if bone < 0:
				push_error("Unresolved native boot bind on " + id)
				quit(5)
				return
			bone_ids.append(bone)
		var ankles := []
		for side in ["Left","Right"]:
			var foot := skeleton.find_bone(side+"Foot")
			ankles.append((skeleton.global_transform * skeleton.get_bone_global_rest(foot)).origin.x)
		var metadata := {"vertices":vertices.size(),"influences":joints.size()/vertices.size(),
			"bind_indices":indices,"ankle_x_m":ankles,"clips":[]}
		for clip in ["Idle","Walk","Run","Jump","Fall"]:
			var anim := player.get_animation(clip)
			if anim == null:
				quit(6)
				return
			var samples := roundi(anim.length*sample_hz)+1
			var max_keys := 0
			for track in anim.get_track_count():
				max_keys = maxi(max_keys,anim.track_get_key_count(track))
			var clip_info := {"name":clip,"length_s":anim.length,"samples":samples,"max_track_keys":max_keys}
			player.play(clip,0)
			player.advance(0)
			var transforms := PackedVector3Array()
			transforms.resize(samples*indices.size()*4)
			var start_pose: Array[Transform3D] = []
			var row := 0
			for k in samples:
				var t := anim.length*k/(samples-1)
				player.seek(t,true)
				if k == 0 and clip != "Jump":
					for bone in skeleton.get_bone_count():
						start_pose.append(skeleton.get_bone_global_pose(bone))
				elif k == samples-1 and clip != "Jump":
					var err_position := 0.0
					var err_rotation := 0.0
					for bone in skeleton.get_bone_count():
						var end_pose := skeleton.get_bone_global_pose(bone)
						var a := start_pose[bone].basis.orthonormalized().get_rotation_quaternion().normalized()
						var b := end_pose.basis.orthonormalized().get_rotation_quaternion().normalized()
						if a.dot(b) < 0:
							b = -b
						# Quaternion chord length stays accurate down to coincident endpoints.
						var rotation := rad_to_deg(4.0*asin(minf(1.0,(a-b).length()*0.5)))
						err_rotation = maxf(err_rotation,rotation)
						err_position = maxf(err_position,start_pose[bone].origin.distance_to(end_pose.origin)*1000)
					clip_info["native_endpoint_position_mm"]=err_position
					clip_info["native_endpoint_rotation_deg"]=err_rotation
					clip_info["endpoint_bones"]=skeleton.get_bone_count()
				for j in indices.size():
					var xf := skeleton.global_transform * skeleton.get_bone_global_pose(bone_ids[j]) * boots.skin.get_bind_pose(indices[j])
					transforms[row]=xf.basis.x
					transforms[row+1]=xf.basis.y
					transforms[row+2]=xf.basis.z
					transforms[row+3]=xf.origin
					row+=4
			bin.store_buffer(transforms.to_byte_array())
			metadata.clips.append(clip_info)
		bin.close()
		var header := FileAccess.open(output_dir.path_join(id+".json"),FileAccess.WRITE)
		header.store_string(JSON.stringify(metadata))
		header.close()
		root.remove_child(model)
		model.free()
	await process_frame
	quit(0)
