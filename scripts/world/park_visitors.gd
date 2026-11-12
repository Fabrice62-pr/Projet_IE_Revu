extends Node3D
## Visiteurs des parcs de loisirs en forêt (data/world_states.json -> visiteurs_parc).
##  - Affluence selon l'heure et la météo (Weather.park_affluence) : des familles arrivent par
##    l'allée (piste pare-feu), occupent une place (balançoire, aire de jeux, banc, table, nappe,
##    transat, hamac, ponton), restent un moment puis repartent ; sous la pluie ou à la nuit
##    tombante, ils écourtent leur visite.
##  - Incendie à moins de rayon_alerte_m : événement park_evacuation. Une partie des visiteurs
##    part d'elle-même en voyant la fumée ; les gardes forestiers (règle par défaut :
##    action evacuate_park) font évacuer les autres à leur arrivée. Un visiteur à moins de
##    rayon_fuite_m d'un foyer s'enfuit en courant. Parc vide : park_evacuated.

const PersonScript := preload("res://scripts/people/person.gd")
const FIRST_NAMES := ["Yasmine", "Omar", "Lina", "Adam", "Salma", "Youssef", "Inès", "Rayan", "Nora", "Ilyes",
	"Léa", "Hugo", "Sara", "Mehdi", "Chloé", "Amine", "Jade", "Karim", "Aya", "Noah"]

var park: Node3D                # world/forest_park.gd
var terrain: Node3D
var entries: Array = []         # par parc : point d'arrivée / de départ sur l'allée
var visitors: Array = []        # {p, park, spot, phase (ARRIVE, STAY, LEAVE), stay_h, child, run}
var evac := {}                  # parc -> {"rangers": bool, "done": bool, "out": nombre évacués}
var evacuated_total := 0
var rng := RandomNumberGenerator.new()
var _t := 0.0
var _serial := 0


func setup(fp: Node3D, t: Node3D, net: Node3D) -> void:
	park = fp
	terrain = t
	rng.seed = GameState.seed_value + 313
	for i in terrain.park_origins.size():
		var c: Vector3 = park.park_center(i)
		var node: int = net.nearest_node(Vector2(c.x, c.z), ["track"])
		var e: Vector2 = net.nodes[node]
		entries.append(Vector3(e.x, terrain.height_at(e.x, e.y), e.y))


func count(i: int) -> int:
	var n := 0
	for v in visitors:
		if v["park"] == i:
			n += 1
	return n


func total() -> int:
	return visitors.size()


func park_center(i: int) -> Vector3:
	return park.park_center(i)


func evacuating() -> int:
	var n := 0
	for i in evac:
		if not evac[i]["done"]:
			n += 1
	return n


func _process(delta: float) -> void:
	if delta <= 0.0 or park == null:
		return
	_t += delta
	if _t < 0.5:
		return
	var dt := _t
	_t = 0.0
	for i in entries.size():
		_check_fire(i)
		_populate(i, dt)
	for v in visitors.duplicate():
		_update(v, dt)


# ------------------------------------------------------------ affluence

func _populate(i: int, dt: float) -> void:
	if evac.has(i):
		return   # parc fermé tant que l'incendie menace
	var target := int(round(float(Weather.val("visiteurs_parc.max_par_parc", 14)) * Weather.park_affluence()))
	var n := count(i)
	if n < target and rng.randf() < 0.3 * dt:
		_spawn_group(i, mini(rng.randi_range(1, 4), target - n))
	elif n > target and rng.randf() < 0.25 * dt:
		# pluie, nuit qui tombe, vent fort : les visiteurs écourtent leur visite
		var staying := visitors.filter(func(v): return v["park"] == i and v["phase"] != "LEAVE")
		if not staying.is_empty():
			_leave(staying[rng.randi() % staying.size()], GameState.raining)


## Une famille ou un groupe d'amis : au moins un adulte, parfois des enfants.
func _spawn_group(i: int, size: int) -> void:
	var kids_share := float(Weather.val("visiteurs_parc.part_enfants", 0.35))
	for k in size:
		var child := k > 0 and rng.randf() < kids_share * 1.6
		var spot := _free_spot(i, ["swing", "play"] if child else ["bench", "picnic", "blanket", "deckchair", "hammock", "view"])
		if spot.is_empty():
			return
		var p := PersonScript.new()
		_serial += 1
		p.person_name = "%s %d" % [FIRST_NAMES[rng.randi() % FIRST_NAMES.size()], _serial]
		p.outfit = "visiteur"
		p.role = "visiteur"
		p.child = child
		add_child(p)
		var e: Vector3 = entries[i] + Vector3(rng.randf_range(-3, 3), 0, rng.randf_range(-3, 3))
		p.global_position = e
		p.go_to(_approach(spot), child and rng.randf() < 0.5)
		spot["busy"] = p
		visitors.append({"p": p, "park": i, "spot": spot, "phase": "ARRIVE", "child": child,
			"stay_h": rng.randf_range(float(Weather.val("visiteurs_parc.sejour_h", [0.75, 2.5])[0]),
				float(Weather.val("visiteurs_parc.sejour_h", [0.75, 2.5])[1]))})


func _free_spot(i: int, kinds: Array) -> Dictionary:
	var free: Array = park.spots.filter(func(s): return s["park"] == i and s["busy"] == null and s["kind"] in kinds)
	return free[rng.randi() % free.size()] if not free.is_empty() else {}


## Point au sol où l'on se rend pour occuper la place.
func _approach(spot: Dictionary) -> Vector3:
	var pos: Vector3 = spot["pos"]
	return Vector3(pos.x, 0.0, pos.z)


# ------------------------------------------------------------ visite

func _update(v: Dictionary, dt: float) -> void:
	var p = v["p"]
	if not is_instance_valid(p):
		visitors.erase(v)
		return
	# un foyer tout proche : on s'enfuit en courant
	if v["phase"] != "LEAVE" or not v.get("run", false):
		var flee := float(Weather.val("visiteurs_parc.evacuation.rayon_fuite_m", 45.0))
		if not GameState.fire.burning_near(p.global_position, flee).is_empty():
			if v["phase"] != "LEAVE":
				EventBus.log_msg("Parc : des visiteurs fuient un feu tout proche", "warn")
			_leave(v, true)
			return
	match v["phase"]:
		"ARRIVE":
			if p.arrived() or p.state == "IDLE":
				_settle(v)
		"STAY":
			v["stay_h"] -= Weather.to_hours(dt)
			var spot: Dictionary = v["spot"]
			if spot["kind"] == "play" and p.state == "IDLE" and rng.randf() < 0.25 * dt:
				# les enfants courent d'un jeu à l'autre
				var c: Vector3 = spot["pos"]
				p.go_to(c + Vector3(rng.randf_range(-6, 6), 0, rng.randf_range(-6, 6)), true)
			if v["stay_h"] <= 0.0 or Weather.night > 0.6:
				_leave(v, false)
		"LEAVE":
			if p.arrived() or p.state == "IDLE":
				if evac.has(v["park"]):
					evac[v["park"]]["out"] += 1
					evacuated_total += 1
				p.queue_free()
				visitors.erase(v)


## Arrivé à sa place : il s'assoit, s'allonge, se balance, joue ou regarde l'étang.
func _settle(v: Dictionary) -> void:
	var p = v["p"]
	var spot: Dictionary = v["spot"]
	var pos: Vector3 = spot["pos"]
	match spot["kind"]:
		"bench", "picnic", "deckchair", "blanket":
			p.sit(pos, spot["yaw"], spot["seat"])
		"hammock":
			p.lie_on(spot["node"], Transform3D(Basis(Vector3.UP, PI * 0.5), Vector3(-0.8, -0.93, 0)))
		"swing":
			p.sit_on(spot["node"], Transform3D(Basis.IDENTITY, Vector3(0, -1.9, 0)), 0.0)
			(spot["node"] as Node3D).set_meta("occupied", true)
		"view":
			p.global_position = pos
			p.rotation.y = spot["yaw"]
			p.idle()
		_:
			p.idle()
	v["phase"] = "STAY"


## Visiteur blessé (emergency/medical.gd) : il quitte le groupe des visiteurs (place libérée,
## remis au sol s'il était assis ou dans un hamac) ; les secours le prennent en charge.
func detach(p: Node3D) -> void:
	for v in visitors:
		if v["p"] != p:
			continue
		var spot: Dictionary = v["spot"]
		if spot.get("busy") == p:
			spot["busy"] = null
		if spot.get("node") is Node3D:
			(spot["node"] as Node3D).set_meta("occupied", false)
		if p.ride != null or p.state in ["SIT", "LIE"]:
			var ground: Vector3 = spot["pos"]
			p.stand()
			p.global_position = Vector3(ground.x, terrain.height_at(ground.x, ground.z), ground.z) + Vector3(0.6, 0, 0.6)
		visitors.erase(v)
		return


## Le parc où se trouve (ou d'où vient) ce visiteur, -1 sinon.
func park_of(p: Node3D) -> int:
	for v in visitors:
		if v["p"] == p:
			return v["park"]
	return -1


func _leave(v: Dictionary, run: bool) -> void:
	var p = v["p"]
	var spot: Dictionary = v["spot"]
	if spot.get("busy") == p:
		spot["busy"] = null
	if spot.get("node") is Node3D:
		(spot["node"] as Node3D).set_meta("occupied", false)
	if p.ride != null or p.state in ["SIT", "LIE"]:
		var ground: Vector3 = spot["pos"]
		p.stand()
		p.global_position = Vector3(ground.x, terrain.height_at(ground.x, ground.z), ground.z) + Vector3(0.6, 0, 0.6)
	v["phase"] = "LEAVE"
	v["run"] = run
	var e: Vector3 = entries[v["park"]]
	p.go_to(e + Vector3(rng.randf_range(-3, 3), 0, rng.randf_range(-3, 3)), run)


# ------------------------------------------------------------ incendie et évacuation

func _check_fire(i: int) -> void:
	var c: Vector3 = park.park_center(i)
	var alert := float(Weather.val("visiteurs_parc.evacuation.rayon_alerte_m", 350.0))
	var near: Array = GameState.fire.burning_near(c, alert)
	if not near.is_empty() and not evac.has(i):
		var d := INF
		for q in near:
			d = minf(d, Vector2(q.x - c.x, q.z - c.z).length())
		evac[i] = {"rangers": false, "done": false, "out": 0}
		var n := count(i)
		var e: Vector3 = entries[i]
		EventBus.log_msg("Incendie à %d m du parc de loisirs n°%d : %d visiteur(s) à évacuer" % [int(d), i + 1, n], "warn")
		EventBus.emit_event("park_evacuation", {"park": i, "visitors": n, "distance": int(d),
			"position": [snappedf(e.x, 0.1), snappedf(e.y, 0.1), snappedf(e.z, 0.1)]})
		# ceux qui voient la fumée partent d'eux-mêmes, sans courir
		var share := float(Weather.val("visiteurs_parc.evacuation.part_autonome", 0.4))
		for v in visitors.duplicate():
			if v["park"] == i and v["phase"] != "LEAVE" and rng.randf() < share:
				_leave(v, false)
	elif evac.has(i):
		var st: Dictionary = evac[i]
		if not st["done"] and count(i) == 0:
			st["done"] = true
			EventBus.log_msg("Parc de loisirs n°%d évacué (%d personne(s))" % [i + 1, st["out"]])
			EventBus.emit_event("park_evacuated", {"park": i, "evacuated": st["out"]})
		elif st["done"] and GameState.fire.burning_near(c, alert * 1.2).is_empty():
			evac.erase(i)
			EventBus.log_msg("Parc de loisirs n°%d rouvert au public" % (i + 1))
			EventBus.emit_event("park_reopened", {"park": i})


## Les gardes forestiers sont sur place : tout le monde est guidé vers la sortie, au pas de course.
func on_rangers_arrived(i: int) -> void:
	if evac.has(i):
		evac[i]["rangers"] = true
	var n := 0
	for v in visitors.duplicate():
		if v["park"] == i and (v["phase"] != "LEAVE" or not v.get("run", false)):
			_leave(v, true)
			n += 1
	EventBus.log_msg("Gardes forestiers au parc n°%d : évacuation de %d visiteur(s)" % [i + 1, n], "warn")


func state() -> Dictionary:
	return {"park_visitors": total(), "parks_evacuating": evacuating(), "visitors_evacuated": evacuated_total}
