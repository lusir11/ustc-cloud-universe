extends "res://scripts/player.gd"

const SecondOrder = preload("res://scripts/second_order_dynamics.gd")

# WALK_SPEED (5.2) and RUN_SPEED (10.0) are inherited from player.gd to preserve
# upstream speed contracts without constant shadowing.
const GRAVITY = 16.5
const JUMP_SPEED = 5.8

var orbit: Node3D
var arm: SpringArm3D
var avatar: Node3D
var third_person = true
var jump_buffer = 0.0
var floor_grace = 0.0
var jump_count = 0
var fly_speed = 12.0
var touch_mode = false
var touch_move = Vector2.ZERO
var touch_jump = false

# Second-Order Dynamics solvers for organic AAA motion & spring camera feel
var vel_spring
var lean_spring
var cam_lag_spring
var fov_spring
var _prev_heading := 0.0
var _prev_speed := 0.0
var _base_arm_len := 3.35


func touch_look(relative: Vector2):
	if not enabled or not touch_mode:
		return
	orbit.rotation.y -= relative.x * 0.003
	pitch = clampf(pitch - relative.y * 0.003, -1.05, 0.65)
	arm.rotation.x = pitch


func clear_touch():
	touch_move = Vector2.ZERO
	touch_jump = false


func set_free_camera(flying: bool):
	if flying == free_camera:
		return
	free_camera = flying
	velocity = Vector3.ZERO
	if vel_spring:
		vel_spring.reset(Vector3.ZERO)
	if flying:
		camera.reparent(self, true)
		camera.projection = Camera3D.PROJECTION_PERSPECTIVE
		camera.far = 1800
		camera.fov = 64.0
	else:
		camera.reparent(arm, false)
		camera.position = Vector3.ZERO
		camera.rotation = Vector3.ZERO
	avatar.visible = third_person


func toggle_free_camera():
	set_free_camera(not free_camera)


func _ready():
	super._ready()
	name = "StudentPlayer"
	orbit = Node3D.new()
	orbit.name = "CameraPivot"
	orbit.position.y = 1.38
	add_child(orbit)
	arm = SpringArm3D.new()
	arm.name = "CameraArm"
	arm.spring_length = _base_arm_len
	arm.margin = 0.15
	arm.collision_mask = 1
	arm.add_excluded_object(get_rid())
	orbit.add_child(arm)
	camera.reparent(arm)
	camera.position = Vector3.ZERO
	camera.rotation = Vector3.ZERO
	camera.fov = 62.0

	avatar = preload("res://scripts/player_avatar.gd").new()
	avatar.name = "StudentAvatar"
	add_child(avatar)

	# Initialize Second-Order Dynamics springs:
	# - vel_spring: organic inertia acceleration + crisp deceleration (eliminates robotic linear ramp)
	# - lean_spring: subtle anticipation/overshoot for sprint lean & turn banking
	# - cam_lag_spring: luxurious spring-damped third-person follow camera offset
	# - fov_spring: dynamic sprint FOV widen (62 -> 68.5 deg)
	vel_spring = SecondOrder.new(2.7, 0.88, 0.45, Vector3.ZERO)
	lean_spring = SecondOrder.new(3.1, 0.72, 0.80, Vector3.ZERO)
	cam_lag_spring = SecondOrder.new(2.4, 0.92, 0.15, Vector3.ZERO)
	fov_spring = SecondOrder.new(1.8, 0.95, 0.0, Vector3(62.0, 0.0, 0.0))

	pitch = -0.14
	arm.rotation.x = pitch
	set_view(respawn_position, respawn_target)


func set_view(pos: Vector3, target: Vector3):
	# The inherited ready uses set_view before the third-person rig exists.
	if not orbit:
		super.set_view(pos, target)
		return
	global_position = pos
	velocity = Vector3.ZERO
	rotation = Vector3.ZERO
	jump_buffer = 0.0
	floor_grace = 0.0
	_prev_speed = 0.0
	if vel_spring:
		vel_spring.reset(Vector3.ZERO)
	if lean_spring:
		lean_spring.reset(Vector3.ZERO)
	if cam_lag_spring:
		cam_lag_spring.reset(Vector3.ZERO)
	var dir := target - pos
	dir.y = 0.0
	orbit.rotation.y = atan2(-dir.x, -dir.z)
	avatar.rotation.y = orbit.rotation.y
	_prev_heading = avatar.rotation.y
	pitch = -0.14 if third_person else 0.0
	arm.rotation.x = pitch
	orbit.position = Vector3(0.0, 1.38 if third_person else 1.62, 0.0)
	camera.projection = Camera3D.PROJECTION_PERSPECTIVE
	last_ground = pos
	if free_camera:
		camera.global_position = pos + Vector3.UP * 1.65
		camera.look_at(target)


func toggle_view():
	third_person = not third_person
	avatar.visible = third_person
	orbit.position = Vector3(0.0, 1.38 if third_person else 1.62, 0.0)
	arm.spring_length = _base_arm_len if third_person else 0.0
	pitch = -0.14 if third_person else 0.0
	arm.rotation.x = pitch


func _unhandled_input(e):
	if not enabled:
		return
	# Touch also emits compatibility mouse events. Only the owned right-hand
	# touch gesture may turn the camera on phones; GUI mouse emulation stays on.
	if touch_mode and e is InputEventMouse:
		return
	if e is InputEventKey and e.pressed and not e.echo:
		if e.keycode == KEY_ESCAPE:
			Input.mouse_mode = Input.MOUSE_MODE_VISIBLE
		if e.keycode == KEY_V:
			toggle_free_camera()
			get_viewport().set_input_as_handled()
		if e.keycode == KEY_TAB and not free_camera:
			toggle_view()
			get_viewport().set_input_as_handled()
		if e.keycode == KEY_F6 and avatar.has_method("cycle_character"):
			avatar.cycle_character(1)
			get_viewport().set_input_as_handled()
	if e is InputEventMouseButton and e.pressed:
		if e.button_index == MOUSE_BUTTON_LEFT:
			Input.mouse_mode = Input.MOUSE_MODE_CAPTURED
		if free_camera and e.button_index in [MOUSE_BUTTON_WHEEL_UP, MOUSE_BUTTON_WHEEL_DOWN]:
			fly_speed = clampf(fly_speed * (1.2 if e.button_index == MOUSE_BUTTON_WHEEL_UP else 1.0 / 1.2), 2.0, 120.0)
		elif third_person and e.button_index in [MOUSE_BUTTON_WHEEL_UP, MOUSE_BUTTON_WHEEL_DOWN]:
			_base_arm_len = clampf(_base_arm_len + (-0.35 if e.button_index == MOUSE_BUTTON_WHEEL_UP else 0.35), 1.6, 6.5)
			arm.spring_length = _base_arm_len
	if e is InputEventMouseMotion and (Input.mouse_mode == Input.MOUSE_MODE_CAPTURED or (OS.has_feature("web") and e.button_mask & MOUSE_BUTTON_MASK_LEFT)):
		var motion: Vector2 = e.screen_relative if Input.mouse_mode == Input.MOUSE_MODE_CAPTURED else e.relative
		if free_camera:
			camera.rotation.y -= motion.x * 0.0021
			camera.rotation.x = clampf(camera.rotation.x - motion.y * 0.0021, -1.5, 1.5)
			return
		orbit.rotation.y -= motion.x * 0.0021
		pitch = clampf(pitch - motion.y * 0.0021, -1.05, 0.65)
		arm.rotation.x = pitch


func _physics_process(dt: float):
	if frozen:
		return
	var active := enabled and (touch_mode or Input.mouse_mode == Input.MOUSE_MODE_CAPTURED)
	# Embedded browsers may deny pointer lock. A focused canvas still accepts controls.
	if enabled and OS.has_feature("web") and not active:
		active = bool(JavaScriptBridge.eval("document.hasFocus() && document.activeElement === document.getElementById('canvas')", true))
	if not enabled:
		clear_touch()
	var input := (Input.get_vector("left", "right", "forward", "back") + (touch_move if touch_mode else Vector2.ZERO)).limit_length() if active else Vector2.ZERO

	if free_camera:
		var flight := camera.global_basis * Vector3(input.x, 0.0, input.y)
		if active and Input.is_action_pressed("up"):
			flight.y += 1.0
		if active and Input.is_action_pressed("down"):
			flight.y -= 1.0
		camera.global_position += flight * dt * fly_speed * (3.5 if active and Input.is_action_pressed("jog") else 1.0)
		return

	var sprinting := active and Input.is_action_pressed("jog")
	var target_speed := RUN_SPEED if sprinting else WALK_SPEED
	var dir := orbit.global_basis * Vector3(input.x, 0.0, input.y)
	dir.y = 0.0
	if dir.length_squared() > 0.0001:
		dir = dir.normalized() * input.length()

	var target_horiz := Vector3(dir.x * target_speed, 0.0, dir.z * target_speed)

	# Second-Order Dynamics horizontal velocity (snappy organic S-curve start & cushioned brake)
	if is_on_floor():
		var smooth_v: Vector3 = vel_spring.update(dt, target_horiz)
		velocity.x = smooth_v.x
		velocity.z = smooth_v.z
	else:
		# Gentler air control while keeping spring state synced
		velocity.x = move_toward(velocity.x, target_horiz.x, 7.5 * dt)
		velocity.z = move_toward(velocity.z, target_horiz.z, 7.5 * dt)
		vel_spring.reset(Vector3(velocity.x, 0.0, velocity.z))

	jump_buffer = maxf(0.0, jump_buffer - dt)
	floor_grace = 0.10 if is_on_floor() else maxf(0.0, floor_grace - dt)
	if active and (touch_jump or Input.is_action_just_pressed("jump")):
		jump_buffer = 0.12
	touch_jump = false
	velocity.y = -0.5 if is_on_floor() else velocity.y - GRAVITY * dt
	if jump_buffer > 0.0 and floor_grace > 0.0:
		velocity.y = JUMP_SPEED
		jump_buffer = 0.0
		floor_grace = 0.0
		jump_count += 1

	var before := global_position
	var grounded := is_on_floor()
	move_and_slide()

	# Retain the existing campus controller's 30 cm bridge/curb step support.
	var horizontal := Vector3(dir.x, 0.0, dir.z) * target_speed * dt
	if grounded and velocity.y <= 0.0 and is_on_wall() and horizontal.length() > 0.001:
		var raised := global_transform.translated(Vector3.UP * 0.30)
		if not test_move(global_transform, Vector3.UP * 0.30) and not test_move(raised, horizontal * 2.0):
			global_position.y += 0.30
			velocity.x = dir.x * target_speed
			velocity.z = dir.z * target_speed
			move_and_slide()

	var disp := global_position - before
	var horiz_step := Vector2(disp.x, disp.z).length()
	travelled += horiz_step
	if is_on_floor():
		last_ground = global_position

	var actual := horiz_step / maxf(dt, 0.0001)
	var yaw_rate := 0.0
	if actual > 0.12:
		var heading := atan2(-disp.x, -disp.z)
		var turn_speed := 10.5 if actual > 5.0 else 13.5
		var next_yaw := lerp_angle(avatar.rotation.y, heading, 1.0 - exp(-dt * turn_speed))
		yaw_rate = wrapf(next_yaw - _prev_heading, -PI, PI) / maxf(dt, 0.0001)
		avatar.rotation.y = next_yaw
		_prev_heading = next_yaw

	# Compute organic forward acceleration lean & turn banking via Second-Order Dynamics
	var fwd_accel := (actual - _prev_speed) / maxf(dt, 0.0001)
	_prev_speed = actual
	var speed_ratio := clampf(actual / RUN_SPEED, 0.0, 1.0)
	var target_pitch := clampf(fwd_accel * 0.006 + speed_ratio * 0.06, -0.09, 0.12)
	var target_bank := clampf(yaw_rate * speed_ratio * 0.035, -0.14, 0.14)
	var dyn_lean: Vector3 = lean_spring.update(dt, Vector3(target_pitch, target_bank, 0.0))

	if avatar.has_method("set_motion_dynamics"):
		avatar.set_motion_dynamics(dyn_lean.x, dyn_lean.y, Vector3(disp.x / maxf(dt, 0.0001), velocity.y, disp.z / maxf(dt, 0.0001)))
	avatar.animate(actual, velocity.y, is_on_floor(), dt)

	# Spring-damped subtle third-person camera lag & dynamic sprint FOV
	if third_person:
		var local_vel := orbit.global_basis.inverse() * Vector3(velocity.x, velocity.y, velocity.z)
		var target_cam_off := Vector3(
			clampf(-local_vel.x * 0.022, -0.18, 0.18),
			clampf(-local_vel.y * 0.015, -0.14, 0.14),
			clampf(speed_ratio * 0.24, 0.0, 0.28)
		)
		var cam_off: Vector3 = cam_lag_spring.update(dt, target_cam_off)
		orbit.position = Vector3(cam_off.x, 1.38 + cam_off.y, 0.0)
		arm.spring_length = _base_arm_len + cam_off.z
		var target_fov := 62.0 + speed_ratio * 6.5
		camera.fov = fov_spring.update_scalar(dt, target_fov)

	if position.y < -4.0:
		set_view(respawn_position, respawn_target)


func _notification(what):
	if what == NOTIFICATION_APPLICATION_FOCUS_OUT:
		clear_touch()
		Input.mouse_mode = Input.MOUSE_MODE_VISIBLE
