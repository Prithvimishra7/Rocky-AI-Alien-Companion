extends Node3D
## rig_controller.gd  -  attach to the ROOT node of MAIN.tscn (Godot 4)
## For the model made of separate parts:
##   Torso / LimbN_Shoulder / LimbN_Elbow  (Limb1 also has Limb1_Elbow_Open)
##
## WHY THE OLD VERSION LOOKED LIKE A STIFF STATUE:
##   every limb was rotated around its own X axis. The limbs point in 5 different
##   directions, so for most of them X runs ALONG the limb -> it only twisted in place.
##   Now each limb gets its own "lift" axis, worked out from the direction it points,
##   so every limb swings UP and DOWN.
##
## TEST KEYS (click the game window first):
##   Hold 1-5 -> that limb swings + bends      H -> open / closed hand
##   F (after holding a number) -> flip that limb if it goes DOWN instead of up

const PORT := 4242

# +1 = positive angle lifts the limb up. If a limb goes down, set it to -1 (or press F).
var FLIP := {"limb1": 1.0, "limb2": 1.0, "limb3": 1.0, "limb4": 1.0, "limb5": 1.0}

@export var stiffness := 70.0             # higher = follows you faster
@export var damping := 10.0               # lower = more wobble
@export var body_x_range := 0.4
@export var motion_scale := 2.0           # how far the body slides / bounces
@export var max_lean_deg := 25.0
@export var idle_sway_deg := 5.0
@export var elbow_out_when_straight := 60.0   # lower part swings out this much when your arm is straight
@export var dance_lift_deg := 22.0        # how high the other limbs kick when you dance
@export var lower_stiffness := 40.0       # NEW: lower part follows a bit later = natural follow-through
@export var lower_damping := 7.0
@export var max_lift_deg := 130.0         # how high a limb can go (130 = up above the body)
@export var arch := 0.15                  # lower part counter-bends a little when the limb lifts (natural curve)
@export var swing_max_deg := 80.0         # ACCURACY: forward reach range (was 40)
@export var reach_sign := 1.0             # ACCURACY: if reaching toward the camera turns a limb AWAY, set -1
@export var mirror_stiffness := 110.0     # ACCURACY: your arm-limbs follow faster in Mirror (less lag)
@export var curl_max_deg := 70.0          # UPGRADE: fully bent elbow -> lower part curls this far inward / down
@export var crouch_depth := 0.25          # UPGRADE: how low the body goes when you squat (metres)
@export var crouch_leg_lift := 25.0       # UPGRADE: other limbs splay out when crouching...
@export var crouch_leg_curl := 45.0       # ...and their lower parts fold in
@export var leg_lean_gain := 0.8          # UPGRADE: lean -> limbs on one side lift (set negative to flip)
@export var clap_sign := 1.0              # MOVES: if the clap moves the limbs APART instead of together, set -1
@export var move_strength := 1.0          # MOVES: 1 = normal, 1.5 = even bigger reactions
@export var dance_strength := 1.0         # MODE 5: size of the song-dance moves
@export var dance_stiffness := 180.0      # MODE 5: springs are much faster while dancing = hits the beat

var rig: Node3D
var base_transform: Transform3D
var udp := PacketPeerUDP.new()
var shoulders := {}      # limb -> Node3D
var elbows := {}         # limb -> Array[Node3D]
var lift_axis := {}      # limb -> Vector3 (in the shoulder's parent space)
var limb_side := {}      # limb -> -1 (left), 0 (middle), +1 (right)
var rest_basis := {}     # Node3D -> Basis
var springs := {}
var data := {}
var last_packet := -10.0
var last_react_id := -1
var react_name := ""
var react_start := -10.0
var test_limb := ""
var hand_open := false
var t := 0.0

var title_label: Label
var msg_label: Label
var sub_label: Label

const TEST_KEYS := [KEY_1, KEY_2, KEY_3, KEY_4, KEY_5]
const REACT_TIME := {"bounce": 0.8, "jump": 0.6, "shake": 0.7, "spin": 0.9, "wave": 1.2, "look": 1.0,
	"nod": 1.2, "headshake": 1.3, "bump": 1.2, "point": 1.6, "vee": 1.6, "cheer": 1.8, "wiggle": 1.6,
	"clap": 1.8, "dab": 1.8, "flex": 1.8, "starjump": 1.4, "dance": 3.0, "pose": 2.2, "bow": 1.6,
	"glitch": 3.0}


func _ready() -> void:
	var torso := find_child("Torso", true, false) as Node3D
	if torso == null:
		push_error("No 'Torso' node found under " + name)
		return
	rig = torso.get_parent() as Node3D
	base_transform = rig.transform

	for n in range(1, 6):
		var limb := "limb%d" % n
		var sh := find_child("Limb%d_Shoulder" % n, true, false) as Node3D
		if sh == null:
			push_warning("Missing Limb%d_Shoulder" % n)
			continue
		shoulders[limb] = sh
		rest_basis[sh] = sh.basis
		var list: Array = []
		for e in sh.get_children():
			if e is Node3D and str(e.name).begins_with("Limb%d_Elbow" % n):
				list.append(e)
				rest_basis[e] = (e as Node3D).basis
		elbows[limb] = list

		# direction the limb points (shoulder pivot -> elbow), flattened to the ground
		var dir: Vector3 = list[0].position if list.size() > 0 else sh.position
		dir.y = 0.0
		if dir.length() < 0.0001:
			dir = Vector3.RIGHT
		lift_axis[limb] = (rest_basis[sh] * dir).normalized().cross(Vector3.UP).normalized()
		limb_side[limb] = signf(dir.x) if absf(dir.x) > 0.05 else 0.0
		print("%s points %s -> lift axis %s" % [limb, str(dir.normalized()), str(lift_axis[limb])])

	_apply_hand()
	if udp.bind(PORT, "127.0.0.1") != OK:
		push_error("Could not bind UDP port %d" % PORT)
	_make_hud()


func _process(delta: float) -> void:
	if rig == null:
		return
	delta = min(delta, 0.05)
	t += delta
	_read_udp()
	var connected := t - last_packet < 1.0

	var react_id: int = int(data.get("react_id", -1))
	if react_id != last_react_id:
		last_react_id = react_id
		react_name = str(data.get("react", ""))
		react_start = t
	var rp := _react_progress()
	var mood := str(data.get("mood", "neutral")) if connected else "neutral"

	if connected and data.has("hand_open") and bool(data["hand_open"]) != hand_open:
		hand_open = bool(data["hand_open"])
		_apply_hand()

	_update_limbs(delta, rp, mood)
	_update_body(delta, rp, mood)
	_update_hud(connected)


func _read_udp() -> void:
	while udp.get_available_packet_count() > 0:
		var txt := udp.get_packet().get_string_from_utf8()
		var parsed = JSON.parse_string(txt)
		if parsed is Dictionary:
			data = parsed
			last_packet = t


# ---------------------------------------------------------------- limbs
func _update_limbs(delta: float, rp: float, mood: String) -> void:
	var limbs: Dictionary = data.get("limbs", {})
	var arm_limbs: Array = data.get("arm_limbs", ["limb1", "limb5"])
	var wave_limb: String = str(arm_limbs[0]) if arm_limbs.size() > 0 else "limb1"
	var body: Dictionary = data.get("body", {})
	var bounce := float(body.get("bounce", 0.0))
	var crouch := clampf(float(body.get("crouch", 0.0)), 0.0, 1.0)
	var lean_deg := clampf(float(body.get("lean", 0.0)), -max_lean_deg, max_lean_deg)
	var dancing := mood == "excited" or bounce > 0.15

	for n in range(1, 6):
		var limb := "limb%d" % n
		if not shoulders.has(limb):
			continue

		# 1) idle: gentle sway, lower part at rest
		var up := sin(t * 1.5 + n) * idle_sway_deg
		var elbow := 0.0
		var swing := sin(t * 0.9 + n * 2.0) * 3.0                # tiny idle drift

		# 2) mood
		if mood == "sleep":
			up = -8.0 + sin(t * 0.8 + n) * 2.0
		elif dancing and not limbs.has(limb):
			# limbs that are NOT your arms kick in turn to the beat
			up = dance_lift_deg * maxf(0.0, sin(t * 8.0 + n * 1.3)) + bounce * 15.0
			elbow = 15.0 * maxf(0.0, sin(t * 8.0 + n * 1.3 + 0.6))

		# 2b) UPGRADE: the limbs that are not your arms follow your BODY
		if not limbs.has(limb):
			up += crouch * crouch_leg_lift                      # squat -> limbs splay out...
			elbow -= crouch * crouch_leg_curl                   # ...and fold in
			up += -lean_deg * float(limb_side.get(limb, 0.0)) * leg_lean_gain   # lean -> one side lifts

		# 3) your arms (Mirror) or the demo pose (Challenge)
		if limbs.has(limb):
			var v: Array = limbs[limb]
			up = float(v[0])
			var bend := clampf(float(v[1]) / 90.0, 0.0, 1.0)      # 0 = straight arm, 1 = fully bent
			# UPGRADE: straight arm -> lower part swings OUT, bent arm -> it CURLS in / down
			elbow = lerpf(elbow_out_when_straight, -curl_max_deg, bend)
			if v.size() > 2:
				# ACCURACY FIX: "toward the camera" is a different turn direction for left and right limbs
				var sd_: float = float(limb_side.get(limb, 0.0))
				if sd_ == 0.0:
					sd_ = 1.0
				swing = clampf(-sd_ * reach_sign * float(v[2]), -swing_max_deg, swing_max_deg)

		# 4) reactions
		if rp >= 0.0:
			match react_name:
				"wave":
					if limb == wave_limb:
						up = 55.0 + sin(t * 12.0) * 20.0
						elbow = 30.0 + sin(t * 12.0 + 1.0) * 20.0
				"jump":
					up += 30.0 * sin(rp * PI)
				"spin":
					up += 20.0 * sin(rp * PI)
				"shake":
					up += sin(t * 30.0 + n) * 12.0 * (1.0 - rp)
				"bounce":
					up += abs(sin(rp * PI * 3.0)) * 15.0 * (1.0 - rp)
				# ---- hand-sign reactions + cool moves (mode 1) ----
				_:
					var g := _gesture_limb(react_name, rp, limb, n, up, elbow, swing, arm_limbs, wave_limb)
					up = g.x
					elbow = g.y
					swing = g.z

		# 4b) MODE 5: song dance - moves are a function of the BEAT, so they stay in sync
		var dance: Dictionary = data.get("dance", {})
		if not dance.is_empty():
			var dv := _dance_limb(dance, limb, n, arm_limbs, wave_limb)
			up = dv.x
			elbow = dv.y
			swing = dv.z

		# 5) test keys
		if Input.is_key_pressed(TEST_KEYS[n - 1]):
			test_limb = limb
			up = sin(t * 4.0) * 40.0
			elbow = 30.0 + sin(t * 4.0 + 1.0) * 30.0

		up = clampf(up, -30.0, max_lift_deg)
		elbow -= maxf(up, 0.0) * arch                          # natural curve instead of a straight stick
		var dancing_now := not (data.get("dance", {}) as Dictionary).is_empty()
		var mirroring := limbs.has(limb) and not dancing_now
		var ks := dance_stiffness if dancing_now else (mirror_stiffness if mirroring else stiffness)
		var kd := 2.0 * sqrt(ks) * 0.75 if (dancing_now or mirroring) else damping
		var u := _spring(limb + "_u", up, delta, ks, kd)
		var fast := dancing_now or mirroring
		var e := _spring(limb + "_e", elbow, delta, ks if fast else lower_stiffness, kd if fast else lower_damping)
		var w := _spring(limb + "_w", swing, delta, ks if fast else lower_stiffness, kd if fast else lower_damping)
		var axis: Vector3 = lift_axis[limb]
		var sgn: float = FLIP[limb]
		var sh: Node3D = shoulders[limb]
		sh.basis = Basis(Vector3.UP, deg_to_rad(w)) * Basis(axis, deg_to_rad(u * sgn)) * rest_basis[sh]
		for node in elbows[limb]:
			_rotate_part(node, axis, e * sgn)


func _ease_in(rp: float, speed: float = 3.0) -> float:
	# 0 -> 1 quickly at the start of a move, then holds
	return sin(minf(rp * speed, 1.0) * PI * 0.5)


func _gesture_limb(r: String, rp: float, limb: String, n: int, up: float, elbow: float,
		swing: float, arm_limbs: Array, wave_limb: String) -> Vector3:
	# returns (lift, lower bend, swing) for one limb during a move. Bigger = more fun.
	var s := move_strength
	var is_arm := arm_limbs.has(limb)
	var side: float = float(limb_side.get(limb, 0.0))
	var k := _ease_in(rp)
	var fade := 1.0 - maxf(0.0, rp - 0.8) * 5.0                  # relax in the last 20 %
	match r:
		"nod":                                 # YES: big happy lifts with each nod
			up += 35.0 * s * maxf(0.0, sin(rp * TAU * 2.0))
			elbow += 20.0 * s * maxf(0.0, sin(rp * TAU * 2.0))
		"headshake":                           # NO: limbs pull in tight, grumpy
			up = -15.0 * s * sin(rp * PI)
			elbow = -55.0 * s * sin(rp * PI)
		"bump":                                # knuckle bump: punch toward you, twice
			if limb == wave_limb:
				var p := absf(sin(rp * PI * 2.0))
				up = 55.0 * s * p
				elbow = 55.0 * p
				swing = 40.0 * p
			elif not is_arm:
				up += 10.0 * k
		"point":                               # point up: one limb shoots high, others brace
			if limb == wave_limb:
				up = 125.0 * k * fade
				elbow = 45.0
			else:
				up += 12.0 * k
		"vee":                                 # two arm-limbs up in a big V
			if is_arm:
				up = 115.0 * s * k * fade
				elbow = 50.0
				swing = 15.0 * side * k
			else:
				up += 15.0 * k
		"cheer":                               # everything up, wiggling
			up = 85.0 * s * k + sin(t * 14.0 + n) * 18.0
			elbow = 25.0 + sin(t * 14.0 + n + 1.0) * 25.0
		"wiggle":                              # jazz: every limb shakes fast
			up += sin(t * 20.0 + n * 1.7) * 40.0 * s * fade
			elbow += sin(t * 20.0 + n) * 35.0 * fade
		"clap":                                # the two arm-limbs swing together, 4 claps
			if is_arm:
				var c := absf(sin(rp * PI * 4.0))
				up = 60.0 * k
				elbow = 35.0
				swing = -side * clap_sign * 45.0 * s * c
			else:
				up += 10.0 * absf(sin(rp * PI * 4.0))
		"dab":                                 # DAB: one limb high + out, the other curled across
			if limb == wave_limb:
				up = 120.0 * k * fade
				elbow = 55.0
				swing = 25.0 * side * k
			elif is_arm:
				up = 45.0 * k * fade
				elbow = -75.0 * k
				swing = -35.0 * side * k
			else:
				up += 8.0 * k
		"flex":                                # muscles: arm-limbs up and curled, pulsing
			if is_arm:
				var pulse := 0.85 + 0.15 * sin(rp * PI * 6.0)
				up = 75.0 * s * k * pulse * fade
				elbow = -80.0 * k * pulse
			else:
				up += 15.0 * k
		"starjump":                            # star jump: ALL limbs fly out, twice
			var j := absf(sin(rp * PI * 2.0))
			up = 80.0 * s * j
			elbow = 50.0 * j
		"dance":                               # little dance: limbs pump in turn
			var beat := t * 9.0 + n * 1.4
			up = 30.0 * s + 40.0 * s * maxf(0.0, sin(beat)) * fade
			elbow = 30.0 * sin(beat + 0.8)
			swing = 20.0 * sin(t * 4.5 + n)
		"pose":                                # hero pose: wide and proud, then hold
			up = (65.0 if is_arm else 40.0) * s * k * fade
			elbow = (45.0 if is_arm else -30.0) * k
			swing = 15.0 * side * k
		"bow":                                 # polite bow: limbs spread low
			up = -10.0 * k * fade
			elbow = 40.0 * k * fade
		"glitch":                              # ERROR: limbs twitch in jerky steps, freeze, twitch again
			var step := floorf(t * 12.0)                          # changes 12x per second = robotic
			var on := 1.0 if fmod(floorf(t * 3.0), 3.0) != 1.0 else 0.0   # short freezes
			up += on * 35.0 * s * sin(step * 7.3 + n * 4.1) * fade
			elbow += on * 40.0 * sin(step * 3.7 + n * 2.3) * fade
			swing = on * 20.0 * sin(step * 5.1 + n) * fade
	return Vector3(up, elbow, swing)


func _hit(p: float) -> float:
	# 1 exactly on the beat, falling fast after it (punchy)
	return pow(1.0 - p, 3.0)


func _dance_limb(d: Dictionary, limb: String, n: int, arm_limbs: Array, wave_limb: String) -> Vector3:
	# (lift, lower bend, swing) for one limb, from the song's beat position
	var mv: String = str(d.get("move", "sway"))
	var p: float = float(d.get("phase", 0.0))
	var b: int = int(d.get("beat", 0))
	var en: float = float(d.get("energy", 0.5))
	var a := dance_strength * (0.6 + 0.6 * en)                  # louder part of the song = bigger moves
	var is_arm := arm_limbs.has(limb)
	var other_arm := str(arm_limbs[1]) if arm_limbs.size() > 1 else ""
	var side: float = float(limb_side.get(limb, 0.0))
	var h := _hit(p)
	var up := 10.0 + 12.0 * h * a
	var el := 0.0
	var sw := 0.0
	match mv:
		"bounce":
			up = 15.0 + 25.0 * h * a
			el = 15.0 * h
		"sway":
			var x := float(b % 2) + p                              # one sway every 2 beats
			up = 20.0 + 30.0 * a * side * sin(PI * x)
			el = 10.0 * sin(PI * x)
		"nodbeat":
			up = 12.0 + 18.0 * h * a
			el = -20.0 * h
		"clap":
			if is_arm:
				var c := pow(clampf(1.0 - p * 2.0, 0.0, 1.0), 2.0)   # together ON the beat
				up = 55.0 * a
				el = 35.0
				sw = -side * clap_sign * 45.0 * c * a
			else:
				up = 12.0 + 15.0 * h * a
		"pump":
			var even := b % 2 == 0
			var mine := (limb == wave_limb) if even else (limb == other_arm)
			if not is_arm:
				mine = (n % 2 == 0) == even
			up = (30.0 + 80.0 * h * a) if mine else 25.0
			el = 40.0 * h if mine else 0.0
		"point":
			var on := (limb == wave_limb and b % 2 == 0) or (limb == other_arm and b % 2 == 1)
			up = 115.0 * a * (0.4 + 0.6 * h) if on else 20.0
			el = 45.0 if on else 0.0
			sw = 20.0 * side if on else 0.0
		"starjump":
			var j := sin(PI * p) if b % 2 == 0 else 0.0              # jump on beats 1 and 3
			up = 15.0 + 75.0 * j * a
			el = 50.0 * j
		"dab":
			var right := b < 2                                     # dab one way, then the other
			var high := wave_limb if right else other_arm
			var low := other_arm if right else wave_limb
			if limb == high:
				up = 115.0 * a
				el = 55.0
				sw = 25.0 * side
			elif limb == low:
				up = 45.0 * a
				el = -75.0
				sw = -35.0 * side
			else:
				up = 15.0 + 10.0 * h
		"spin":
			up = 55.0 * a + 10.0 * h
			el = 30.0
		"wiggle":
			up = 30.0 + sin(TAU * 2.0 * (float(b) + p) + n) * 35.0 * a
			el = sin(TAU * 2.0 * (float(b) + p) + n + 1.0) * 30.0
		"pose":
			up = (70.0 if is_arm else 45.0) * a
			el = 45.0 if is_arm else -30.0
			sw = 15.0 * side
	return Vector3(up, el, sw)


func _dance_body(d: Dictionary) -> Vector4:
	# (y, lean, spin, tilt) for the body, from the beat position
	var mv: String = str(d.get("move", "sway"))
	var p: float = float(d.get("phase", 0.0))
	var b: int = int(d.get("beat", 0))
	var en: float = float(d.get("energy", 0.5))
	var a := dance_strength * (0.6 + 0.6 * en)
	var h := _hit(p)
	var y := 0.05 * h * a                                         # every beat: a little bounce
	var lean := 0.0
	var spin := 0.0
	var tilt := 0.0
	match mv:
		"bounce":
			y = 0.12 * h * a
		"sway":
			lean = 0.22 * a * sin(PI * (float(b % 2) + p))
		"nodbeat":
			tilt = 0.25 * h * a
		"clap":
			y = 0.06 * h * a
		"pump":
			lean = 0.12 * a * (1.0 if b % 2 == 0 else -1.0) * h
		"point":
			tilt = -0.2 * a
		"starjump":
			y = 0.32 * a * sin(PI * p) if b % 2 == 0 else 0.0
		"dab":
			tilt = 0.35 * a
			lean = 0.25 * a * (1.0 if b < 2 else -1.0)
		"spin":
			spin = TAU * (float(b) + p) / 4.0                    # one full turn per bar
		"wiggle":
			lean = 0.15 * a * sin(TAU * 2.0 * (float(b) + p))
		"pose":
			y = -0.12
			tilt = -0.12
	return Vector4(y, lean, spin, tilt)


func _rotate_part(node: Node3D, axis: Vector3, deg: float) -> void:
	node.basis = Basis(axis, deg_to_rad(deg)) * rest_basis[node]


func _apply_hand() -> void:
	var fist := find_child("Limb1_Elbow", true, false) as Node3D
	var open := find_child("Limb1_Elbow_Open", true, false) as Node3D
	if fist:
		fist.visible = not hand_open
	if open:
		open.visible = hand_open


# ---------------------------------------------------------------- body
func _update_body(delta: float, rp: float, mood: String) -> void:
	var body: Dictionary = data.get("body", {})
	var x := _spring("x", float(body.get("x", 0.0)) * body_x_range * motion_scale, delta)
	var lean_deg := clampf(float(body.get("lean", 0.0)), -max_lean_deg, max_lean_deg)
	var lean := _spring("lean", deg_to_rad(lean_deg), delta)
	var crouch := _spring("crouch", clampf(float(body.get("crouch", 0.0)), 0.0, 1.0), delta)
	var y := _spring("y", float(body.get("bounce", 0.0)) * 0.15 * motion_scale, delta)
	y -= crouch * crouch_depth                                # UPGRADE: squat -> body goes down

	var bob_speed := 2.0
	var bob_size := 0.01
	if mood == "sleep":
		bob_speed = 0.8
	elif mood == "excited":
		bob_speed = 6.0
		bob_size = 0.03
	y += sin(t * bob_speed) * bob_size
	var breathe := sin(t * 1.2) * 0.02                       # NEW: slow breathing tilt

	var spin := 0.0
	var tilt := 0.0
	if rp >= 0.0:
		match react_name:
			"bounce":
				y += abs(sin(rp * PI * 3.0)) * 0.08 * (1.0 - rp)
			"jump":
				y += sin(rp * PI) * 0.3
			"shake":
				lean += sin(t * 40.0) * 0.15 * (1.0 - rp)
			"spin":
				spin = TAU * ease(rp, -2.0)
			"look":
				tilt = -0.3 * sin(rp * PI)
			"nod":
				tilt = 0.35 * sin(rp * TAU * 2.0) * (1.0 - rp * 0.3)    # YES = big nods
			"headshake":
				spin = 0.6 * sin(rp * TAU * 2.0) * (1.0 - rp)            # NO = turn left / right
			"bump":
				tilt = 0.3 * absf(sin(rp * PI * 2.0))                    # lean in for each bump
				y += 0.06 * absf(sin(rp * PI * 2.0))
			"point":
				tilt = -0.35 * sin(rp * PI)                              # look up where it points
			"vee", "cheer":
				y += absf(sin(rp * PI * 3.0)) * 0.18 * (1.0 - rp)
			"wiggle":
				lean += sin(t * 22.0) * 0.18 * (1.0 - rp)
				y += absf(sin(t * 11.0)) * 0.08
			"clap":
				y += absf(sin(rp * PI * 4.0)) * 0.05
			"dab":
				tilt = 0.4 * _ease_in(rp) * (1.0 - maxf(0.0, rp - 0.8) * 5.0)   # duck the head into the dab
				lean += 0.3 * _ease_in(rp) * (1.0 - maxf(0.0, rp - 0.8) * 5.0)
			"flex":
				y += 0.04 * sin(rp * PI * 6.0)
				tilt = -0.15 * _ease_in(rp)
			"starjump":
				y += absf(sin(rp * PI * 2.0)) * 0.4                      # two big jumps
			"dance":
				lean += sin(t * 4.5) * 0.25 * (1.0 - maxf(0.0, rp - 0.8) * 5.0)
				spin = sin(t * 2.25) * 0.4 * (1.0 - maxf(0.0, rp - 0.8) * 5.0)
				y += absf(sin(t * 9.0)) * 0.08
			"pose":
				y -= 0.12 * _ease_in(rp)                                 # crouch into the pose
				tilt = -0.12 * _ease_in(rp)
			"bow":
				tilt = 0.6 * sin(rp * PI)                                # deep bow
			"glitch":
				var gstep := floorf(t * 12.0)                            # jerky body jitter
				var gfade := 1.0 - maxf(0.0, rp - 0.8) * 5.0
				lean += 0.12 * sin(gstep * 9.1) * gfade
				spin = 0.15 * sin(gstep * 4.3) * gfade
				x += 0.04 * sin(gstep * 6.7) * gfade

	var dance: Dictionary = data.get("dance", {})
	if not dance.is_empty():
		var db := _dance_body(dance)
		y += db.x
		lean += db.y
		spin += db.z
		tilt += db.w

	var offset := Transform3D(
		Basis(Vector3.UP, spin) * Basis(Vector3.RIGHT, tilt + breathe + crouch * 0.25) * Basis(Vector3.BACK, lean),
		Vector3(x, y, 0))
	rig.transform = offset * base_transform


func _react_progress() -> float:
	if not REACT_TIME.has(react_name):
		return -1.0
	var p: float = (t - react_start) / REACT_TIME[react_name]
	return p if p <= 1.0 else -1.0


func _spring(key: String, target: float, delta: float, k: float = -1.0, d: float = -1.0) -> float:
	if k < 0.0:
		k = stiffness
	if d < 0.0:
		d = damping
	if not springs.has(key):
		springs[key] = [target, 0.0]
	var s: Array = springs[key]
	var accel: float = (target - s[0]) * k - s[1] * d
	s[1] += accel * delta
	s[0] += s[1] * delta
	return s[0]


# ---------------------------------------------------------------- keys
func _unhandled_input(event: InputEvent) -> void:
	if not (event is InputEventKey and event.pressed and not event.echo):
		return
	if event.keycode == KEY_H:
		hand_open = not hand_open
		_apply_hand()
	elif event.keycode == KEY_F and test_limb != "":
		FLIP[test_limb] = -FLIP[test_limb]
		print('FLIP: "%s": %.1f   (copy into FLIP at the top)' % [test_limb, FLIP[test_limb]])


# ---------------------------------------------------------------- HUD
func _make_hud() -> void:
	var layer := CanvasLayer.new()
	add_child(layer)
	title_label = _label(layer, 28)
	title_label.position = Vector2(20, 16)
	msg_label = _label(layer, 44)
	msg_label.set_anchors_preset(Control.PRESET_TOP_WIDE)
	msg_label.offset_top = 60
	msg_label.offset_bottom = 130
	msg_label.horizontal_alignment = HORIZONTAL_ALIGNMENT_CENTER
	sub_label = _label(layer, 24)
	sub_label.set_anchors_preset(Control.PRESET_BOTTOM_WIDE)
	sub_label.offset_top = -50
	sub_label.horizontal_alignment = HORIZONTAL_ALIGNMENT_CENTER


func _label(parent: Node, size: int) -> Label:
	var l := Label.new()
	l.add_theme_font_size_override("font_size", size)
	l.add_theme_constant_override("outline_size", 8)
	l.add_theme_color_override("font_outline_color", Color.BLACK)
	parent.add_child(l)
	return l


func _update_hud(connected: bool) -> void:
	if not connected:
		title_label.text = "Waiting for brain.py ..."
		msg_label.text = ""
		sub_label.text = "Hold 1-5 to test limbs   F = flip   H = hand"
	else:
		title_label.text = "MODE %d: %s" % [int(data.get("mode", 0)), str(data.get("title", ""))]
		msg_label.text = str(data.get("msg", ""))
		sub_label.text = str(data.get("sub", ""))
		if bool(data.get("held", false)):
			title_label.text += "   [POSE HELD - P to release]"
