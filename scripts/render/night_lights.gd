extends Node3D
## Éclairage nocturne de la ville (allumé quand le soleil passe sous l'horizon, voir
## Weather.night) :
##  - lampadaires le long des rues : poteau, crosse et tête lumineuse (MultiMesh), avec un
##    groupe de vraies lumières qui éclairent la chaussée autour de la caméra ;
##  - fenêtres allumées selon l'heure (shader des façades, uniformes night_lights et
##    window_occupancy) ;
##  - phares et feux des voitures de la ville, phares des véhicules de service.

const Look := preload("res://scripts/render/look.gd")
const Models := preload("res://scripts/render/models.gd")
const POOL := 40               # lumières réelles (les plus proches de la caméra)
const POLE_H := 6.5
const ARM := 1.3
const PARKED := ["CASERNE", "REMPLISSAGE", "SCIERIE", "ATTENTE", "DECHARGEMENT", "POSTE"]

var heads: Array = []          # positions des têtes de lampadaires
var head_mat: StandardMaterial3D
var pool: Array[OmniLight3D] = []
var pool_t := 0.0
var veh_t := 0.0
var last_cam := Vector3(INF, 0, INF)
var last_level := -1.0
var last_cars := -1.0


func setup(city: Node3D) -> void:
	var poles: Array = []
	var arms: Array = []
	var off: float = city.road * 0.5 + 0.35
	var span: float = city.block
	var y: float = city.SIDEWALK_TOP
	# rues nord-sud : deux lampadaires par îlot, en quinconce (à mi-distance des palmiers)
	for x in city.road_xs:
		for k in city.road_zs.size() - 1:
			var z0: float = city.road_zs[k] + city.road * 0.5
			for pair in [[9.0, 1.0], [27.0, -1.0]]:
				_lamp(Vector3(x + off * pair[1], y, z0 + pair[0]), Vector3(-pair[1], 0, 0), poles, arms)
	# rues est-ouest
	for z in city.road_zs:
		for k in city.road_xs.size() - 1:
			var x0: float = city.road_xs[k] + city.road * 0.5
			for pair in [[9.0, 1.0], [27.0, -1.0]]:
				_lamp(Vector3(x0 + pair[0], y, z + off * pair[1]), Vector3(0, 0, -pair[1]), poles, arms)
	var metal := Look.metal(Color(0.2, 0.21, 0.22), 0.45)
	_mm("LampPoles", poles, _cyl(0.07, 0.11, 1.0), metal)
	_mm("LampArms", arms, _box(Vector3(1, 0.08, 0.08)), metal)
	head_mat = Look.emissive(Color(1.0, 0.86, 0.62), 0.0)
	var hd: Array = []
	for h in heads:
		hd.append(Transform3D(Basis.IDENTITY, h))
	_mm("LampHeads", hd, _box(Vector3(0.55, 0.14, 0.3)), head_mat)
	for k in POOL:
		var l := OmniLight3D.new()
		l.light_color = Color(1.0, 0.84, 0.6)
		l.omni_range = 17.0
		l.omni_attenuation = 1.2
		l.light_energy = 0.0
		l.visible = false
		l.shadow_enabled = false
		add_child(l)
		pool.append(l)


## Lampadaire au bord du trottoir, crosse tournée vers la chaussée (dir).
func _lamp(foot: Vector3, dir: Vector3, poles: Array, arms: Array) -> void:
	poles.append(Transform3D(Basis.from_scale(Vector3(1, POLE_H, 1)), foot + Vector3(0, POLE_H * 0.5, 0)))
	var yaw := atan2(-dir.z, dir.x)
	arms.append(Transform3D(Basis(Vector3.UP, yaw) * Basis.from_scale(Vector3(ARM, 1, 1)), foot + Vector3(0, POLE_H, 0) + dir * ARM * 0.5))
	heads.append(foot + Vector3(0, POLE_H - 0.1, 0) + dir * ARM)


func _process(delta: float) -> void:
	var n := Weather.night
	Look.set_night(n, Weather.window_occupancy)
	var car_lights := maxf(n, 0.6 if Weather.visibility() < 0.9 else 0.0)   # feux allumés par mauvais temps
	if absf(n - last_level) > 0.01 or absf(car_lights - last_cars) > 0.01:
		last_level = n
		last_cars = car_lights
		head_mat.emission_energy_multiplier = 7.0 * n
		Models.set_lights(car_lights)
	pool_t -= delta
	var cam := get_viewport().get_camera_3d()
	if cam and pool_t <= 0.0:
		pool_t = 0.3
		_place_pool(cam.global_position, n)
	veh_t -= delta
	if veh_t <= 0.0:
		veh_t = 0.5
		_vehicle_lights(n)


## Les vraies lumières suivent la caméra : elles éclairent les lampadaires les plus proches.
func _place_pool(cam: Vector3, n: float) -> void:
	if n <= 0.02:
		for l in pool:
			l.visible = false
		return
	if cam.distance_to(last_cam) > 6.0 or not pool[0].visible:
		last_cam = cam
		var near: Array = heads.duplicate()
		near.sort_custom(func(a, b): return cam.distance_squared_to(a) < cam.distance_squared_to(b))
		for k in pool.size():
			if k < near.size() and cam.distance_to(near[k]) < 260.0:
				pool[k].global_position = near[k] - Vector3(0, 0.3, 0)
				pool[k].visible = true
			else:
				pool[k].visible = false
	for l in pool:
		l.light_energy = 2.2 * n


## Phares des véhicules de service : allumés la nuit, sauf garés à la base.
func _vehicle_lights(n: float) -> void:
	var units: Array = GameState.fire_trucks + GameState.lumber_trucks + GameState.patrol_units
	if GameState.poaching:
		units += GameState.poaching.active_vans()
	for v in units:
		if not is_instance_valid(v) or v.get("body") == null:
			continue
		if not v.has_meta("headlights"):
			if n <= 0.05 and Weather.visibility() >= 0.9:
				continue
			v.set_meta("headlights", Models.add_headlights(v.body))
		# phares la nuit, et de jour sous la pluie forte, la neige ou dans la brume
		var on: bool = (n > 0.3 or Weather.visibility() < 0.9) and not (str(v.get("state")) in PARKED)
		(v.get_meta("headlights") as SpotLight3D).visible = on


func _mm(node_name: String, xfs: Array, mesh: Mesh, mat: Material) -> void:
	var mm := MultiMesh.new()
	mm.transform_format = MultiMesh.TRANSFORM_3D
	mm.mesh = mesh
	mm.instance_count = xfs.size()
	for k in xfs.size():
		mm.set_instance_transform(k, xfs[k])
	var mi := MultiMeshInstance3D.new()
	mi.name = node_name
	mi.multimesh = mm
	mi.material_override = mat
	add_child(mi)


func _cyl(r_top: float, r_bottom: float, h: float) -> CylinderMesh:
	var c := CylinderMesh.new()
	c.top_radius = r_top
	c.bottom_radius = r_bottom
	c.height = h
	c.radial_segments = 6
	c.rings = 1
	return c


func _box(sz: Vector3) -> BoxMesh:
	var b := BoxMesh.new()
	b.size = sz
	return b
