extends SceneTree

# Substitute only the roster lookup so the exact production avatar methods
# operate on the submitted file in a separate, CPU-only Godot project.
class TestAvatar extends "res://scripts/player_avatar.gd":
	func _ready():
		model_pivot = Node3D.new()
		add_child(model_pivot)

	func attach(imported: Node3D):
		active_model = imported
		model_pivot.add_child(imported)
		is_aaa_rig = true
		_setup_aaa_avatar(imported)

func _initialize():
	call_deferred("test_asset")

func test_asset():
	var args := OS.get_cmdline_user_args()
	var document := GLTFDocument.new()
	var state := GLTFState.new()
	if document.append_from_file(args[0], state) != OK:
		quit(2)
		return
	var body := CharacterBody3D.new()
	root.add_child(body)
	var avatar := TestAvatar.new()
	body.add_child(avatar)
	avatar.attach(document.generate_scene(state))
	if not avatar.anim_player or not avatar.skeleton:
		quit(3)
		return
	var states := []
	for entry in [[0.,0.,true],[4.6,0.,true],[9.4,0.,true],[0.,2.,false],[0.,-2.,false]]:
		avatar.animate(entry[0],entry[1],entry[2],1./30.)
		avatar.anim_player.advance(.25)
		states.append({"state":avatar.locomotion,"clip":avatar.current_clip,"speed_mps":entry[0],"playback":avatar.anim_player.speed_scale})
	var surfaces := {}
	for surface in avatar.active_model.find_children("*","MeshInstance3D",true,false):
		var mat = surface.get_active_material(0)
		surfaces[surface.name] = {"material":mat.resource_name,"sss":mat.subsurf_scatter_enabled}
	var report := {"engine":Engine.get_version_info().string,"mode":"headless asset and production avatar script integration",
		"bones":avatar.skeleton.get_bone_count(),"clips":Array(avatar.anim_player.get_animation_list()),
		"spring_chains":avatar.spring_sim.get_setting_count(),"ik_active":avatar.ik_modifier.active,
		"surfaces":surfaces,"controller_states":states}
	var f := FileAccess.open(args[1],FileAccess.WRITE)
	f.store_string(JSON.stringify(report,"  "))
	f.close()
	print(JSON.stringify(report))
	quit()
