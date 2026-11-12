extends RefCounted
## Vision par ordinateur SIMULÉE (lot E1) : pour chaque image d'une caméra embarquée, calcule
##   - la VÉRITÉ TERRAIN : boîtes exactes des objets réellement visibles (annotations du jeu de
##     données synthétique, référence pour évaluer YOLO au lot E2) ;
##   - les DÉTECTIONS d'un détecteur réaliste : confiance selon la taille à l'écran, la distance,
##     l'occultation par la canopée, la météo, la nuit et le mode (thermique : personnes et feu
##     mieux vus, fumée invisible) ; boîtes un peu décalées, oublis, rares fausses alertes.
## Classes : personne, personne_a_terre, vehicule, feu, fumee.
## Boîtes en coordonnées normalisées [x0, y0, x1, y1] (0..1, origine en haut à gauche).
## Les détections assez sûres produisent des événements vision_* (au plus un par objet et par
## intervalle) : vision_person (avec le contexte : zone, nuit, « suspect »), vision_casualty,
## vision_vehicle, vision_fire, vision_smoke.

const CLASSES := ["personne", "personne_a_terre", "vehicule", "feu", "fumee"]
const BASE_CONF := {"personne": 0.88, "personne_a_terre": 0.8, "vehicule": 0.93, "feu": 0.93, "fumee": 0.85}
const MIN_PX := {"personne": 5.0, "personne_a_terre": 5.0, "vehicule": 6.0, "feu": 5.0, "fumee": 10.0}
const CROWN_LOW := 2.5          # m : bas des couronnes (sous ce niveau on voit entre les troncs)
const CROWN_HIGH := 16.0        # m : haut des pins

var rng := RandomNumberGenerator.new()
var alert_threshold := 0.6      # confiance minimale d'un événement vision_*
var event_interval := 20.0      # s simulées entre deux événements pour le même objet
var last_event := {}            # objet -> instant du dernier événement
var false_positive_rate := 0.015   # par image
var events_source := "simulee"   # vision.events_source : simulee | yolo | both (qui produit les événements vision_*)


func _init() -> void:
	rng.seed = GameState.seed_value + 777
	alert_threshold = float(GameState.cfgv("vision", "alert_threshold", alert_threshold))
	event_interval = float(GameState.cfgv("vision", "event_interval_s", event_interval))
	false_positive_rate = float(GameState.cfgv("vision", "false_positive_rate", false_positive_rate))
	events_source = str(GameState.cfgv("vision", "events_source", events_source))


# ------------------------------------------------------------ objets de la scène

## Objets candidats : [classe, identifiant, coins 3D du volume, point visé (occultation), position au sol, contexte]
func _objects(thermal: bool) -> Array:
	var out: Array = []
	var med = GameState.medical
	if med:
		for e in med.people():
			var p: Vector3 = e[0].global_position
			out.append(["personne", "p%d" % e[0].get_instance_id(), _box_pts(p, Vector3(0.35, 0.0, 0.35), 1.8),
				p + Vector3(0, 1.0, 0), p, {"kind": e[1], "staff": e[2] != null and e[1] != "braconnier"}])
		for c in med.casualties:
			if not (c["status"] in ["au_sol", "secours_en_route", "soins", "evacuation"]) or not is_instance_valid(c["person"]):
				continue
			var q: Vector3 = c["person"].global_position
			out.append(["personne_a_terre", str(c["id"]), _box_pts(q, Vector3(0.95, 0.0, 0.95), 0.45),
				q + Vector3(0, 0.3, 0), q, {"kind": c["kind"], "victim": c["id"]}])
		for a in GameState.ambulances:
			for m in a.crew:
				if is_instance_valid(m) and not m.aboard and m.visible:
					var r: Vector3 = m.global_position
					out.append(["personne", "p%d" % m.get_instance_id(), _box_pts(r, Vector3(0.35, 0.0, 0.35), 1.8),
						r + Vector3(0, 1.0, 0), r, {"kind": "ambulancier", "staff": true}])
	var vehicles: Array = GameState.fire_trucks + GameState.lumber_trucks + GameState.patrol_units + GameState.ambulances
	if GameState.poaching:
		vehicles += GameState.poaching.active_vans()
	for v in vehicles:
		if not is_instance_valid(v) or not v.is_inside_tree():
			continue
		var xf: Transform3D = v.global_transform
		var pts: Array = []
		for sx in [-1.1, 1.1]:
			for sy in [0.0, 2.6]:
				for sz in [-2.8, 2.8]:
					pts.append(xf * Vector3(sx, sy, sz))
		out.append(["vehicule", str(v.drone_id), pts, xf.origin + Vector3(0, 1.3, 0), xf.origin,
			{"unit": str(v.drone_id), "staff": v.get("role") != "poachers"}])
	for f in _fire_clusters():
		var c: Vector3 = f["center"]
		var half: Vector2 = f["half"]
		out.append(["feu", "feu@%d,%d" % [int(c.x / 40.0), int(c.z / 40.0)],
			_rect_pts(c, half, 0.0, CROWN_HIGH), c + Vector3(0, CROWN_HIGH * 0.7, 0), c, {"cells": f["n"]}])
		if not thermal and f["n"] >= 2:   # la caméra thermique voit à travers la fumée
			var w := GameState.wind_vector() * clampf(GameState.wind_speed * 2.5, 4.0, 30.0)
			var top := c + Vector3(w.x, 0, w.y)
			var s := half + Vector2(6, 6)
			var pts2: Array = _rect_pts(c, s, CROWN_HIGH, CROWN_HIGH + 12.0) + _rect_pts(top, s * 1.6, CROWN_HIGH + 12.0, CROWN_HIGH + 40.0)
			out.append(["fumee", "fumee@%d,%d" % [int(c.x / 40.0), int(c.z / 40.0)], pts2,
				c + Vector3(w.x * 0.5, CROWN_HIGH + 18.0, w.y * 0.5), c, {"cells": f["n"]}])
	return out


func _box_pts(base: Vector3, half: Vector3, height: float) -> Array:
	var pts: Array = []
	for sx in [-half.x, half.x]:
		for sz in [-half.z, half.z]:
			pts.append(base + Vector3(sx, 0.0, sz))
			pts.append(base + Vector3(sx, height, sz))
	return pts


func _rect_pts(c: Vector3, half: Vector2, y0: float, y1: float) -> Array:
	var pts: Array = []
	for sx in [-half.x, half.x]:
		for sz in [-half.y, half.y]:
			pts.append(c + Vector3(sx, y0, sz))
			pts.append(c + Vector3(sx, y1, sz))
	return pts


## Foyers regroupés en zones connexes (cellules en feu voisines) : une boîte par zone.
func _fire_clusters() -> Array:
	var forest = GameState.fire
	if forest == null or forest.burning.is_empty():
		return []
	var gw: int = forest.gw
	var seen := {}
	var out: Array = []
	for start in forest.burning.keys():
		if seen.has(start):
			continue
		var stack: Array = [start]
		seen[start] = true
		var lo := Vector2(INF, INF)
		var hi := Vector2(-INF, -INF)
		var ysum := 0.0
		var n := 0
		while not stack.is_empty():
			var i: int = stack.pop_back()
			var p: Vector3 = forest.cell_pos[i]
			lo = Vector2(minf(lo.x, p.x), minf(lo.y, p.z))
			hi = Vector2(maxf(hi.x, p.x), maxf(hi.y, p.z))
			ysum += p.y
			n += 1
			for d in [-1, 1, -gw, gw, -gw - 1, -gw + 1, gw - 1, gw + 1]:
				var j: int = i + d
				if forest.burning.has(j) and not seen.has(j):
					seen[j] = true
					stack.append(j)
		var cs: float = forest.CELL
		out.append({"center": Vector3((lo.x + hi.x) * 0.5, ysum / n, (lo.y + hi.y) * 0.5),
			"half": (hi - lo) * 0.5 + Vector2(cs * 0.6, cs * 0.6), "n": n})
	return out


# ------------------------------------------------------------ visibilité

## Part de la ligne de visée qui traverse des couronnes d'arbres (densité de la forêt).
func _visibility(from: Vector3, to: Vector3, ground_y: float) -> float:
	var forest = GameState.fire
	if forest == null:
		return 1.0
	var occl := 0.0
	var steps := 14
	var seg := from.distance_to(to)
	# on n'échantillonne que la fin du trajet, là où le rayon passe sous le haut des arbres
	# fraction du trajet où le rayon descend sous le haut des arbres : from.y + (to.y - from.y) k = sol + CROWN_HIGH
	var k0 := 0.0
	if from.y - to.y > 0.1:
		k0 = clampf((from.y - ground_y - CROWN_HIGH - 1.0) / (from.y - to.y), 0.0, 1.0)
	for s in range(1, steps + 1):
		var k := lerpf(k0, 1.0, float(s) / (steps + 1))
		var p := from.lerp(to, k)
		var h := p.y - ground_y
		if h < CROWN_LOW or h > CROWN_HIGH:
			continue
		var i := int((p.x - forest.origin.x) / forest.CELL)
		var j := int((p.z - forest.origin.y) / forest.CELL)
		if i < 0 or j < 0 or i >= forest.gw or j >= forest.gh:
			continue
		var idx: int = j * forest.gw + i
		if forest.state[idx] == forest.FUEL or forest.state[idx] == forest.BURNING:
			occl += float(forest.density[idx]) * seg * (1.0 - k0) / (steps + 1)
	return exp(-occl * 0.32)


func _project(cam: Camera3D, pts: Array, size: Vector2i):
	var lo := Vector2(INF, INF)
	var hi := Vector2(-INF, -INF)
	var front := 0
	for p in pts:
		if cam.is_position_behind(p):
			continue
		front += 1
		var s := cam.unproject_position(p)
		lo = Vector2(minf(lo.x, s.x), minf(lo.y, s.y))
		hi = Vector2(maxf(hi.x, s.x), maxf(hi.y, s.y))
	if front < 2:
		return null
	# dans l'image ?
	if hi.x < 0 or hi.y < 0 or lo.x > size.x or lo.y > size.y:
		return null
	var full := (hi - lo)
	lo = Vector2(clampf(lo.x, 0, size.x), clampf(lo.y, 0, size.y))
	hi = Vector2(clampf(hi.x, 0, size.x), clampf(hi.y, 0, size.y))
	var inside := ((hi - lo).x * (hi - lo).y) / maxf(full.x * full.y, 0.01)
	return [lo, hi, inside]


# ------------------------------------------------------------ analyse d'une image

## cam : caméra placée pour cette image ; drone : porteur ; thermal : mode de rendu.
func analyze(cam: Camera3D, size: Vector2i, thermal: bool, drone: Node3D) -> Dictionary:
	var truth: Array = []
	var det: Array = []
	var eye := cam.global_position
	var night := Weather.is_night()
	var w_people := float(Weather.sensor_factor("personnes"))
	var w_fire := float(Weather.sensor_factor("feu"))
	for o in _objects(thermal):
		var cls: String = o[0]
		var pr = _project(cam, o[2], size)
		if pr == null:
			continue
		var lo: Vector2 = pr[0]
		var hi: Vector2 = pr[1]
		var hpx := maxf(hi.x - lo.x, hi.y - lo.y)
		var ground: Vector3 = o[4]
		var vis := 1.0 if cls == "fumee" else _visibility(eye, o[3], ground.y)
		var box := [snappedf(lo.x / size.x, 0.0001), snappedf(lo.y / size.y, 0.0001), snappedf(hi.x / size.x, 0.0001), snappedf(hi.y / size.y, 0.0001)]
		# vérité terrain : objet assez dégagé, assez grand (4 px) et au moins au quart dans l'image ;
		# le détecteur ne peut voir que ces objets-là (les fausses alertes sont tirées à part)
		if vis < 0.3 or hpx < 4.0 or pr[2] < 0.25:
			continue
		truth.append({"cls": cls, "box": box, "id": o[1], "vis": snappedf(vis, 0.01),
			"world": [snappedf(ground.x, 0.1), snappedf(ground.z, 0.1)]})
		# détecteur : confiance, puis tirage (oubli possible)
		var size_k := clampf((hpx - MIN_PX[cls]) / 18.0, 0.0, 1.0)
		if size_k <= 0.0:
			continue
		var conf: float = BASE_CONF[cls] * sqrt(size_k) * vis * minf(1.0, pr[2] * 1.5)
		match cls:
			"personne", "personne_a_terre":
				conf *= w_people
				if thermal:
					conf = minf(1.0, conf * 1.15)
				elif night:
					conf *= 0.3
			"vehicule":
				if night and not thermal:
					conf *= 0.5
			"feu":
				conf = minf(1.0, conf * w_fire * (1.1 if thermal or night else 1.0))
			"fumee":
				conf *= (0.4 if night else 1.0) * w_fire
		if conf < 0.15 or rng.randf() > minf(1.0, conf * 1.25):
			continue
		var jit := (hi - lo) * 0.06
		var jlo := lo + Vector2(rng.randf_range(-jit.x, jit.x), rng.randf_range(-jit.y, jit.y))
		var jhi := hi + Vector2(rng.randf_range(-jit.x, jit.x), rng.randf_range(-jit.y, jit.y))
		var d := {"cls": cls, "conf": snappedf(clampf(conf + rng.randf_range(-0.07, 0.07), 0.05, 0.99), 0.01),
			"box": [snappedf(clampf(jlo.x / size.x, 0, 1), 0.0001), snappedf(clampf(jlo.y / size.y, 0, 1), 0.0001),
				snappedf(clampf(jhi.x / size.x, 0, 1), 0.0001), snappedf(clampf(jhi.y / size.y, 0, 1), 0.0001)],
			"id": o[1], "world": [snappedf(ground.x + rng.randf_range(-4, 4), 0.1), snappedf(ground.z + rng.randf_range(-4, 4), 0.1)]}
		det.append(d)
		if events_source != "yolo":
			_maybe_event(d, o[5], drone, thermal)
	# rare fausse alerte (reflet, souche, rocher pris pour une personne)
	if rng.randf() < false_positive_rate:
		var cx := rng.randf_range(0.1, 0.9)
		var cy := rng.randf_range(0.3, 0.9)
		det.append({"cls": "personne", "conf": snappedf(rng.randf_range(0.25, 0.5), 0.01), "box": [cx - 0.008, cy - 0.02, cx + 0.008, cy + 0.02],
			"id": "fp", "fp": true})
	return {"det": det, "truth": truth}


# ------------------------------------------------------------ événements pour les règles

func zone_of(p: Vector3) -> String:
	var t = GameState.terrain
	var q := Vector2(p.x, p.z)
	if t.city_rect.has_point(q):
		return "ville"
	for zones in t.park_zones:
		for k in zones:
			if q.distance_to(zones[k][0]) < zones[k][1] * 1.15:
				return "parc"
	if t.forest_rect.has_point(q):
		var net = GameState.fire.network if GameState.fire else null
		if net and net.distance_to_tracks(q) < 12.0:
			return "piste"
		return "foret_protegee"
	return "prairie"


## Boîte YOLO déjà géolocalisée (drone_cameras.on_yolo) : même traitement que le détecteur
## simulé, mais l'objet n'est pas identifié (clé = classe + case de 25 m) et le « personnel du PC »
## se déduit des positions connues (GPS) des équipes au voisinage.
func emit_yolo(drone: Node3D, d: Dictionary, pos: Vector3, thermal: bool) -> void:
	if events_source == "simulee":
		return
	var cls := str(d.get("cls", ""))
	if not (cls in CLASSES):
		return
	var dd := {"cls": cls, "conf": float(d.get("conf", 0.0)), "id": "%s@%d,%d" % [cls, int(pos.x / 25.0), int(pos.z / 25.0)],
		"world": [snappedf(pos.x, 0.1), snappedf(pos.z, 0.1)]}
	_maybe_event(dd, {"staff": _staff_near(pos, 15.0)}, drone, thermal, "yolo")


func _staff_near(p: Vector3, r: float) -> bool:
	var q := Vector2(p.x, p.z)
	if GameState.medical:
		for e in GameState.medical.people():
			if e[2] != null and e[1] != "braconnier" and q.distance_to(Vector2(e[0].global_position.x, e[0].global_position.z)) < r:
				return true
	for v in GameState.fire_trucks + GameState.lumber_trucks + GameState.patrol_units + GameState.ambulances:
		if is_instance_valid(v) and q.distance_to(Vector2(v.global_position.x, v.global_position.z)) < r:
			return true
	return false


func _maybe_event(d: Dictionary, ctx: Dictionary, drone: Node3D, thermal: bool, source := "simulee") -> void:
	if d["conf"] < alert_threshold:
		return
	var key: String = d["id"]
	var now := GameState.sim_time
	if now - float(last_event.get(key, -INF)) < event_interval:
		return
	last_event[key] = now
	var wp: Array = d["world"]
	var pos := [wp[0], GameState.terrain.height_at(wp[0], wp[1]), wp[1]]
	var data := {"drone_id": str(drone.drone_id), "class": d["cls"], "confidence": d["conf"], "position": pos,
		"object_id": key, "thermal": thermal, "source": source}
	match d["cls"]:
		"personne":
			var zone := zone_of(Vector3(wp[0], 0, wp[1]))
			var night := Weather.is_night()
			var staff: bool = ctx.get("staff", false)   # personnel du PC (position connue par GPS)
			data["zone"] = zone
			data["night"] = night
			data["staff"] = staff
			data["suspect"] = not staff and (zone == "foret_protegee" or (night and zone in ["piste", "parc"]))
			EventBus.emit_event("vision_person", data)
		"personne_a_terre":
			EventBus.emit_event("vision_casualty", data)
		"vehicule":
			data["staff"] = ctx.get("staff", false)
			EventBus.emit_event("vision_vehicle", data)
		"feu":
			EventBus.emit_event("vision_fire", data)
		"fumee":
			EventBus.emit_event("vision_smoke", data)
