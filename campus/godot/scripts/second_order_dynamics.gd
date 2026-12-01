extends RefCounted
## Second-Order Dynamical System (Critically Damped / Underdamped Spring Solver)
## Replaces robotic linear interpolation with organic AAA acceleration, inertia,
## follow-through, and overshoot:
##   y + k1 * y' + k2 * y'' = x + k3 * x'
## where:
##   f = natural frequency (Hz) — responsiveness
##   z = damping ratio (zeta) — <1 lively overshoot, 1.0 critical, >1 silky heavy
##   r = initial response — 0 smooth ease-in, 1 snappy, >1 anticipation overshoot

var _xp: Vector3 = Vector3.ZERO
var _y: Vector3 = Vector3.ZERO
var _yd: Vector3 = Vector3.ZERO
var _k1: float = 0.0
var _k2: float = 0.0
var _k3: float = 0.0
var _w: float = 0.0
var _z: float = 1.0
var _d: float = 0.0

func _init(f: float = 2.5, z: float = 0.85, r: float = 0.5, initial: Vector3 = Vector3.ZERO) -> void:
	configure(f, z, r)
	reset(initial)

func configure(f: float, z: float, r: float) -> void:
	var freq := maxf(0.05, f)
	_w = TAU * freq
	_z = maxf(0.05, z)
	_d = _w * sqrt(absf(_z * _z - 1.0))
	_k1 = _z / (PI * freq)
	_k2 = 1.0 / (_w * _w)
	_k3 = r * _z / _w

func reset(value: Vector3) -> void:
	_xp = value
	_y = value
	_yd = Vector3.ZERO

func value() -> Vector3:
	return _y

func velocity() -> Vector3:
	return _yd

func update(dt: float, x: Vector3) -> Vector3:
	if dt <= 0.00001:
		return _y
	var safe_dt := minf(dt, 0.05)
	var xd := (x - _xp) / safe_dt
	_xp = x

	# Pole-matched stability clamp so high frame times never explode
	var k1_stable: float
	var k2_stable: float
	if _w * safe_dt < _z:
		k1_stable = _k1
		k2_stable = maxf(_k2, maxf(safe_dt * safe_dt * 0.5 + safe_dt * _k1 * 0.5, safe_dt * _k1))
	else:
		var t1 := exp(-_z * _w * safe_dt)
		var alpha := 2.0 * t1 * (cos(safe_dt * _d) if _z <= 1.0 else cosh(safe_dt * _d))
		var beta := t1 * t1
		var t2 := safe_dt / maxf(1.0 + beta - alpha, 0.0001)
		k1_stable = (1.0 - beta) * t2
		k2_stable = safe_dt * t2

	_y += safe_dt * _yd
	_yd += safe_dt * (x + _k3 * xd - _y - k1_stable * _yd) / maxf(k2_stable, 0.0001)
	return _y

func update_scalar(dt: float, x: float) -> float:
	return update(dt, Vector3(x, 0.0, 0.0)).x
