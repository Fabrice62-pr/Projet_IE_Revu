extends Node3D
## Service des urgences : blessés et ambulances.
##
## BLESSURES — chacune naît d'une situation de la simulation (jamais d'un tirage sans cause) :
##   - fumée / brûlures      : personne à pied près d'un foyer (visiteurs surtout) ;
##   - chaleur / épuisement  : pompier qui attaque longtemps un foyer à la lance ;
##   - tronçonneuse          : bûcheron ou braconnier en train d'abattre ;
##   - chute d'arbre         : arbre déraciné par la tempête qui tombe sur quelqu'un ;
##   - interpellation        : agent qui chute pendant une poursuite, braconnier blessé à l'arrestation.
## La victime reste au sol avec une gravité (légère, grave, critique) et un état de santé
## (100 -> 0) qui se dégrade tant que personne ne la soigne ; la gravité s'aggrave avec lui.
## Par défaut l'état plafonne à « critique » ; le décès s'active dans data/config.json
## (urgences.deces = true).
##
## ALERTE — le PC ne connaît que les victimes signalées (vue opérationnelle du dashboard) :
##   - par radio par un équipier (pompiers, bûcherons, gardes, police) : position exacte ;
##   - par un drone qui survole une personne à terre (drone_scan) : position exacte ;
##   - par un témoin qui appelle le 15 (visiteurs) : 30 à 90 s plus tard, position approximative.
## Événements : casualty_injured (fait de simulation, non connu du PC), casualty_reported,
## casualty_worsened, casualty_not_found, casualty_care_started, casualty_evacuated,
## casualty_admitted, casualty_died, ambulance_dispatched, ambulance_available, ambulance_unavailable.

const AmbulanceScript := preload("res://scripts/emergency/ambulance.gd")
const PersonScript := preload("res://scripts/people/person.gd")

const SEVERITIES := ["legere", "grave", "critique"]
const SEVERITY_LABEL := {"legere": "légère", "grave": "grave", "critique": "critique"}
const START_HEALTH := {"legere": 80.0, "grave": 55.0, "critique": 30.0}
const CAUSE_LABEL := {
	"fumee": "intoxication par les fumées", "brulure": "brûlures", "chaleur": "coup de chaleur / épuisement",
	"tronconneuse": "blessure par tronçonneuse", "chute_arbre": "chute d'arbre", "interpellation": "chute pendant une interpellation",
	"demonstration": "malaise (démonstration)",
}
const KIND_LABEL := {
	"visiteur": "visiteur", "promeneur": "promeneur", "pompier": "pompier", "bucheron": "bûcheron",
	"braconnier": "braconnier", "garde": "garde forestier", "policier": "policier",
}

var net: Node3D
var city: Node3D
var terrain: Node3D
var forest: Node3D
var rng := RandomNumberGenerator.new()
var units: Array = []           # ambulances
var casualties: Array = []      # victimes (dictionnaires, voir injure)
var next_id := 1
var tick := 0.0
var fighting_t := {}            # pompier -> secondes passées à attaquer un foyer

# réglages (data/config.json -> "urgences")
var deaths := false
var decay := {"legere": 0.6, "grave": 2.0, "critique": 3.5}   # points de santé perdus par minute sans soins
var care_s := {"legere": 15.0, "grave": 30.0, "critique": 45.0}
var rate_burn := 0.06           # /s, à moins de 3 m d'un foyer
var rate_smoke := 0.004         # /s, à moins de 10 m d'un foyer
var protect_firefighter := 0.15 # tenue de feu : risque de brûlure / fumée réduit
var rate_heat := 0.0005         # /s, pompier qui attaque depuis plus de 60 s
var rate_chainsaw := 0.0008     # /s de tronçonnage
var rate_chase_fall := 0.002    # /s de course d'un agent en poursuite
var arrest_injury := 0.12       # probabilité par interpellation
var tree_hit := 0.6             # probabilité d'être touché si l'arbre tombe sur soi
var detect_chance := 0.45       # par balayage de drone (0,5 s) si la victime est dans le champ
var witness_delay := Vector2(30.0, 90.0)


func setup(network: Node3D, c: Node3D, t: Node3D, f: Node3D) -> void:
	net = network
	city = c
	terrain = t
	forest = f
	rng.seed = GameState.seed_value + 4242
	var cfg = GameState.cfg("urgences", {})
	if typeof(cfg) == TYPE_DICTIONARY:
		deaths = bool(cfg.get("deces", deaths))
		for k in SEVERITIES:
			decay[k] = float(cfg.get("degradation_par_minute", {}).get(k, decay[k]))
			care_s[k] = float(cfg.get("soins_s", {}).get(k, care_s[k]))
		var r = cfg.get("risques", {})
		if typeof(r) == TYPE_DICTIONARY:
			rate_burn = float(r.get("brulure_par_s", rate_burn))
			rate_smoke = float(r.get("fumee_par_s", rate_smoke))
			protect_firefighter = float(r.get("protection_pompiers", protect_firefighter))
			rate_heat = float(r.get("chaleur_pompier_par_s", rate_heat))
			rate_chainsaw = float(r.get("tronconneuse_par_s", rate_chainsaw))
			rate_chase_fall = float(r.get("chute_poursuite_par_s", rate_chase_fall))
			arrest_injury = float(r.get("blessure_interpellation", arrest_injury))
			tree_hit = float(r.get("chute_arbre", tree_hit))
		detect_chance = float(cfg.get("detection_drone", detect_chance))
		var wd = cfg.get("delai_temoin_s", [witness_delay.x, witness_delay.y])
		if typeof(wd) == TYPE_ARRAY and wd.size() == 2:
			witness_delay = Vector2(float(wd[0]), float(wd[1]))
	_spawn_ambulances()
	GameState.ambulances = units


func _spawn_ambulances() -> void:
	var lm := city.get_node_or_null("Landmarks")
	if lm == null or not city.landmarks.has("hospital"):
		return
	var key: Vector2i = city.landmarks["hospital"]
	var street_z: float = city.road_zs[key.y + 1]   # rue au sud de l'hôpital (côté cour des urgences)
	var names := ["Camille", "Yanis", "Sofia", "Nabil", "Manon", "Idriss"]
	for k in lm.ambulance_spots.size():
		var p: Vector3 = lm.ambulance_spots[k]
		var leg := Vector2(p.x, street_z)
		var u := AmbulanceScript.new()
		u.drone_id = "AMB-%d" % (k + 1)
		u.name = u.drone_id
		u.net = net
		u.manager = self
		u.home = Vector2(p.x, p.z)
		u.home_leg = [leg]
		u.entry_node = net.nearest_node(leg, ["city"])
		add_child(u)
		u.heading = u.home_heading
		u.place(u.home)
		u.state = "HOPITAL"
		for m in 2:
			var f := PersonScript.new()
			f.outfit = "ambulancier"
			f.role = "agent"
			f.person_name = names[(k * 2 + m) % names.size()]
			f.run_speed = 3.4
			f.truck = u
			add_child(f)
			f.global_position = u.global_position
			f.board()
			u.crew.append(f)
		units.append(u)
	EventBus.log_msg.call_deferred("Hôpital : %d ambulances aux urgences" % units.size())


# ------------------------------------------------------------ personnes exposées

## Personnes à pied (hors véhicule, non blessées) : [nœud, type, véhicule ou null].
func people() -> Array:
	var out: Array = []
	if GameState.visitors:
		for v in GameState.visitors.visitors:
			out.append([v["p"], "visiteur", null])
	for t in GameState.fire_trucks:
		for m in t.crew:
			out.append([m, "pompier", t])
	for t in GameState.lumber_trucks:
		for m in t.crew:
			out.append([m, "bucheron", t])
	for t in GameState.patrol_units:
		for m in t.crew:
			out.append([m, "garde" if t.service == "garde" else "policier", t])
	if GameState.poaching:
		for v in GameState.poaching.active_vans():
			for m in v.crew:
				out.append([m, "braconnier", v])
	return out.filter(func(e): return is_instance_valid(e[0]) and not e[0].aboard and e[0].visible)


## Distance au foyer le plus proche (grille du feu), INF au-delà de `r`.
func _fire_dist(p: Vector3, r: float) -> float:
	if forest == null or forest.burning.is_empty():
		return INF
	var cs: float = forest.CELL
	var i0 := maxi(0, int((p.x - r - forest.origin.x) / cs))
	var i1 := mini(forest.gw - 1, int((p.x + r - forest.origin.x) / cs))
	var j0 := maxi(0, int((p.z - r - forest.origin.y) / cs))
	var j1 := mini(forest.gh - 1, int((p.z + r - forest.origin.y) / cs))
	var best := INF
	for j in range(j0, j1 + 1):
		for i in range(i0, i1 + 1):
			var idx: int = j * forest.gw + i
			if forest.state[idx] == forest.BURNING:
				var c: Vector3 = forest.cell_pos[idx]
				best = minf(best, Vector2(c.x - p.x, c.z - p.z).length())
	return best if best <= r else INF


# ------------------------------------------------------------ simulation

func _process(delta: float) -> void:
	if delta <= 0.0:
		return
	tick += delta
	if tick < 1.0:
		return
	var dt := tick
	tick = 0.0
	_exposure(dt)
	for c in casualties:
		_update_casualty(c, dt)


## Risques liés à l'activité de chacun (feu, tronçonneuse, poursuite), évalués chaque seconde.
func _exposure(dt: float) -> void:
	var heat := 1.0 + maxf(0.0, float(Weather.temperature) - 25.0) * 0.08   # canicule : épuisement plus rapide
	for e in people():
		var p = e[0]
		var kind: String = e[1]
		var pos: Vector3 = p.global_position
		var d := _fire_dist(pos, 10.0)
		var prot := protect_firefighter if kind == "pompier" else 1.0
		if d < 3.0 and rng.randf() < rate_burn * prot * dt:
			injure(p, "brulure", "critique" if rng.randf() < 0.3 else "grave")
			continue
		if d < 10.0 and rng.randf() < rate_smoke * prot * dt:
			injure(p, "fumee", "grave" if rng.randf() < 0.25 else "legere")
			continue
		if kind == "pompier":
			if p.state == "SPRAYING" and d < 18.0:
				fighting_t[p] = fighting_t.get(p, 0.0) + dt
			else:
				fighting_t[p] = maxf(0.0, fighting_t.get(p, 0.0) - dt * 0.5)
			if fighting_t[p] > 60.0 and rng.randf() < rate_heat * heat * dt:
				injure(p, "chaleur", "grave" if rng.randf() < 0.3 else "legere")
				continue
		if p.get("state") == "SAW" and rng.randf() < rate_chainsaw * dt:
			injure(p, "tronconneuse", "grave" if rng.randf() < 0.6 else "legere")
			continue
		if kind in ["garde", "policier"] and p.state == "MOVING" and p.move_speed > 2.5 and e[2] and e[2].state == "PIED" \
				and rng.randf() < rate_chase_fall * dt:
			injure(p, "interpellation", "grave" if rng.randf() < 0.3 else "legere")


## Arbre déraciné qui tombe de a vers b : les personnes à moins de 2,5 m du tronc sont touchées.
func on_tree_fall(a: Vector2, b: Vector2) -> void:
	for e in people():
		var p = e[0]
		var q := Vector2(p.global_position.x, p.global_position.z)
		var ab := b - a
		var k := clampf((q - a).dot(ab) / maxf(ab.length_squared(), 0.01), 0.0, 1.0)
		if q.distance_to(a + ab * k) < 2.5 and rng.randf() < tree_hit:
			injure(p, "chute_arbre", "critique" if rng.randf() < 0.4 else "grave")


## Interpellation : le braconnier (ou, plus rarement, l'agent) peut être blessé.
func on_arrest(unit: Node3D, officer: Node3D, m: Node3D) -> void:
	if rng.randf() >= arrest_injury:
		return
	if rng.randf() < 0.75:
		injure(m, "interpellation", "grave" if rng.randf() < 0.25 else "legere", unit.drone_id)
	else:
		injure(officer, "interpellation", "legere")


# ------------------------------------------------------------ victimes

func _kind_of(p: Node3D) -> String:
	var o = p.get("outfit")
	if o == null:
		return "pompier"
	if o == "visiteur" and p.has_meta("promeneur"):
		return "promeneur"
	return str(o)


## Blesse une personne. reporter : unité qui assiste à la blessure (signalement immédiat).
func injure(p: Node3D, cause: String, severity := "legere", reporter := "") -> Dictionary:
	if p == null or not is_instance_valid(p) or bool(p.get("injured")):
		return {}
	var kind := _kind_of(p)
	var team = p.get("truck")
	var park := -1
	if kind == "visiteur" and GameState.visitors:
		park = GameState.visitors.park_of(p)
		GameState.visitors.detach(p)
	p.injure()
	var c := {
		"id": "VICT-%d" % next_id, "person": p, "kind": kind, "name": str(p.get("person_name")),
		"cause": cause, "severity": severity, "health": START_HEALTH[severity], "t_injured": GameState.sim_time,
		"known": false, "approx": false, "report_pos": Vector3.ZERO, "reporter": "", "t_reported": -1.0,
		"status": "au_sol", "ambulance": "", "witness_t": -1.0, "park": park, "worst": severity,
	}
	next_id += 1
	casualties.append(c)
	EventBus.log_msg("%s (%s) blessé : %s, état %s" % [c["name"], KIND_LABEL.get(kind, kind), CAUSE_LABEL.get(cause, cause), SEVERITY_LABEL[severity]], "warn")
	EventBus.emit_event("casualty_injured", _data(c, true))
	# qui donne l'alerte ?
	if reporter != "":
		_report.call_deferred(c, reporter, p.global_position, false)
	elif team != null and is_instance_valid(team) and kind in ["pompier", "bucheron", "garde", "policier"]:
		_report.call_deferred(c, str(team.drone_id), p.global_position, false)   # l'équipier prévient par radio
		if kind == "bucheron" and team.has_method("on_crew_injured"):
			team.on_crew_injured()
	elif kind == "visiteur" and park >= 0 and GameState.visitors.count(park) > 0:
		c["witness_t"] = rng.randf_range(witness_delay.x, witness_delay.y)   # un témoin appelle le 15
	elif kind == "braconnier" and team != null and is_instance_valid(team) and p == team.crew[0] and team.state == "COUPE":
		team.flee("un des leurs est blessé")   # les autres prennent la fuite sans lui
	return c


## Victime signalée au PC (alerte, ou localisation précise par un drone).
func _report(c: Dictionary, reporter: String, pos: Vector3, approx: bool) -> void:
	if c["status"] in ["admis", "decede"]:
		return
	var first: bool = not c["known"]
	if not first and (approx or not c["approx"]):
		return   # déjà connue avec une position au moins aussi précise
	c["known"] = true
	c["approx"] = approx
	c["report_pos"] = pos
	c["reporter"] = reporter
	if first:
		c["t_reported"] = GameState.sim_time
	var d := _data(c)
	d["first_report"] = first
	EventBus.emit_event("casualty_reported", d)
	if not first and not approx:
		for u in units:   # l'ambulance engagée reçoit la position exacte
			if u.cas == c:
				u.retarget(pos)


func _update_casualty(c: Dictionary, dt: float) -> void:
	var p = c["person"]
	if not is_instance_valid(p):
		if c["status"] != "admis":
			c["status"] = "disparu"
		return
	if c["witness_t"] > 0.0:
		c["witness_t"] -= dt
		if c["witness_t"] <= 0.0 and not c["known"]:
			var a := rng.randf() * TAU
			var off := Vector3(cos(a), 0, sin(a)) * rng.randf_range(25.0, 70.0)   # « près du parc » : imprécis
			_report(c, "Témoin (appel au 15)", p.global_position + off, true)
	if c["status"] in ["admis", "decede", "disparu"]:
		return
	var rate: float = 0.0
	if c["status"] in ["soins", "evacuation", "transport"]:
		rate = -2.0   # prise en charge : l'état se stabilise et s'améliore un peu
	else:
		rate = decay[c["severity"]]
		if _fire_dist(p.global_position, 8.0) < 8.0:
			rate *= 3.0   # le feu gagne la victime
	var floor_h := 0.0 if deaths else 5.0
	c["health"] = clampf(c["health"] - rate * dt / 60.0, floor_h, 100.0)
	var sev: String = c["severity"]
	var now := "critique" if c["health"] < 25.0 else ("grave" if c["health"] < 50.0 else sev)
	if SEVERITIES.find(now) > SEVERITIES.find(sev):
		c["severity"] = now
		c["worst"] = now
		if c["known"]:
			EventBus.emit_event("casualty_worsened", _data(c))
	if deaths and c["health"] <= 0.0:
		c["status"] = "decede"
		EventBus.log_msg("%s : décès de %s" % [c["id"], c["name"]], "warn")
		EventBus.emit_event("casualty_died", _data(c, not c["known"]))


## Données d'une victime pour les événements, les règles et le dashboard.
## truth : position réelle (sinon position signalée au PC).
func _data(c: Dictionary, truth := false) -> Dictionary:
	var p: Vector3 = c["person"].global_position if is_instance_valid(c["person"]) else c["report_pos"]
	var q: Vector3 = p if truth or not c["known"] else c["report_pos"]
	return {
		"victim_id": c["id"], "kind": c["kind"], "name": c["name"], "cause": c["cause"],
		"cause_label": CAUSE_LABEL.get(c["cause"], c["cause"]), "severity": c["severity"],
		"health": int(round(c["health"])), "status": c["status"], "reporter": c["reporter"], "approx": c["approx"],
		"ambulance": c["ambulance"], "position": [snappedf(q.x, 0.1), snappedf(q.y, 0.1), snappedf(q.z, 0.1)],
	}


## Drone en vol : les personnes à terre dans son champ peuvent être repérées (position exacte).
func drone_scan(drone: Node3D, eye: Vector3, r: float) -> void:
	for c in casualties:
		if c["status"] != "au_sol" and c["status"] != "secours_en_route":
			continue
		if c["known"] and not c["approx"]:
			continue
		var p = c["person"]
		if not is_instance_valid(p):
			continue
		var q: Vector3 = p.global_position
		if Vector2(q.x - eye.x, q.z - eye.z).length() <= r and rng.randf() < detect_chance:
			EventBus.log_msg("%s : personne à terre repérée en (%d, %d)" % [drone.drone_id, int(q.x), int(q.z)], "warn")
			_report(c, str(drone.drone_id), q, false)


## Vision (lot E) : une caméra a vu une personne à terre près de `p` -> la victime la plus
## proche non encore localisée précisément est signalée (position exacte, par ce drone).
func report_seen(p: Vector3, drone_id: String) -> void:
	var best = null
	var bd := 15.0
	for c in casualties:
		if not (c["status"] in ["au_sol", "secours_en_route"]) or (c["known"] and not c["approx"]):
			continue
		if not is_instance_valid(c["person"]):
			continue
		var d: float = Vector2(c["person"].global_position.x - p.x, c["person"].global_position.z - p.z).length()
		if d < bd:
			bd = d
			best = c
	if best:
		_report(best, "%s (caméra)" % drone_id, best["person"].global_position, false)


# ------------------------------------------------------------ ambulances

func find(victim_id: String):
	for c in casualties:
		if c["id"] == victim_id:
			return c
	return null


func waiting() -> Array:
	return casualties.filter(func(c): return c["known"] and c["status"] == "au_sol" and c["ambulance"] == "")


## Engage une ambulance. victim : identifiant, ou "auto" (victime signalée en attente la plus
## grave, puis la plus proche de target). Retourne le nombre d'ambulances engagées (0 ou 1).
func dispatch(target: Vector3, victim := "auto") -> int:
	var c = find(victim) if victim != "auto" and victim != "" else null
	if c == null:
		var best = null
		var best_score := INF
		for w in waiting():
			var score: float = -SEVERITIES.find(w["severity"]) * 10000.0 + w["report_pos"].distance_to(target)
			if score < best_score:
				best_score = score
				best = w
		c = best
	if c == null:
		EventBus.log_msg("Aucune victime signalée en attente de secours", "info")
		return 0
	if not c["known"] or c["status"] != "au_sol":
		return 0
	if c["ambulance"] != "":
		return 0   # déjà une ambulance en route
	var cands := units.filter(func(u): return u.is_available())
	var pos: Vector3 = c["report_pos"]
	cands.sort_custom(func(a, b): return a.pos2().distance_to(Vector2(pos.x, pos.z)) < b.pos2().distance_to(Vector2(pos.x, pos.z)))
	if cands.is_empty():
		EventBus.log_msg("Urgences : aucune ambulance disponible pour %s" % c["id"], "warn")
		EventBus.radio("SAMU (régulation)", "PC", "urgences", "Aucune ambulance disponible, %s mise en attente" % c["id"], "haute")
		EventBus.emit_event("ambulance_unavailable", _data(c))
		return 0
	var u = cands[0]
	c["ambulance"] = u.drone_id
	c["status"] = "secours_en_route"
	u.cmd_dispatch(c, pos)
	EventBus.log_msg("%s -> intervention sur %s (%s)" % [u.drone_id, c["id"], SEVERITY_LABEL[c["severity"]]], "cmd")
	EventBus.radio("PC", "SAMU (régulation)", "urgences", "Victime %s, état %s, en (%d ; %d) : demande d'ambulance%s" % [c["id"],
		SEVERITY_LABEL[c["severity"]], int(pos.x), int(pos.z), " (position approximative)" if c["approx"] else ""],
		"urgente" if c["severity"] != "legere" else "haute", {"position": [snappedf(pos.x, 0.1), snappedf(pos.z, 0.1)]})
	EventBus.radio("SAMU (régulation)", u.drone_id, "urgences", "Départ immédiat pour %s" % c["id"], "haute")
	var d := _data(c)
	d["unit_id"] = u.drone_id
	EventBus.emit_event("ambulance_dispatched", d)
	return 1


func recall(unit := "all") -> void:
	for u in units:
		if unit == "all" or unit == u.drone_id:
			u.cmd_recall()


func release(c: Dictionary, _u: Node3D) -> void:
	if c["status"] == "secours_en_route":
		c["status"] = "au_sol"
	c["ambulance"] = ""


func care_time(c: Dictionary) -> float:
	return care_s[c["severity"]]


func on_scene(c: Dictionary, u: Node3D) -> void:
	EventBus.emit_event("ambulance_on_scene", {"unit_id": u.drone_id, "victim_id": c["id"]})


func not_found(c: Dictionary, pos: Vector3) -> void:
	var d := _data(c)
	d["position"] = [snappedf(pos.x, 0.1), snappedf(pos.y, 0.1), snappedf(pos.z, 0.1)]
	EventBus.emit_event("casualty_not_found", d)


func start_care(c: Dictionary, u: Node3D) -> void:
	c["status"] = "soins"
	if not c["known"] or c["approx"]:
		_report(c, u.drone_id, c["person"].global_position, false)
	var d := _data(c)
	d["unit_id"] = u.drone_id
	EventBus.emit_event("casualty_care_started", d)


func evacuating(c: Dictionary, _u: Node3D) -> void:
	c["status"] = "evacuation"


func loaded(c: Dictionary, u: Node3D) -> void:
	c["status"] = "transport"
	var d := _data(c)
	d["unit_id"] = u.drone_id
	EventBus.emit_event("casualty_evacuated", d)


func admitted(c: Dictionary, u: Node3D) -> void:
	c["status"] = "admis"
	c["t_done"] = GameState.sim_time
	var d := _data(c)
	d["unit_id"] = u.drone_id
	EventBus.log_msg("%s : %s admis aux urgences de l'hôpital (état %s)" % [u.drone_id, c["name"], SEVERITY_LABEL[c["severity"]]])
	EventBus.radio(u.drone_id, "PC", "urgences", "Victime %s admise aux urgences de l'hôpital" % c["id"], "normale")
	EventBus.emit_event("casualty_admitted", d)


func ambulance_free(u: Node3D) -> void:
	EventBus.emit_event("ambulance_available", {"unit_id": u.drone_id, "waiting": waiting().size()})


## Panneau « Simulation » : blesse la personne à pied la plus proche du point (sinon, un
## promeneur isolé y fait un malaise : seul un drone pourra le trouver).
func demo_injure(at: Vector3) -> void:
	var best = null
	var bd := 25.0
	for e in people():
		var d: float = Vector2(e[0].global_position.x - at.x, e[0].global_position.z - at.z).length()
		if d < bd:
			bd = d
			best = e[0]
	if best == null:
		var p := PersonScript.new()
		p.outfit = "visiteur"
		p.role = "visiteur"
		p.person_name = "Promeneur %d" % next_id
		p.set_meta("promeneur", true)
		add_child(p)
		p.global_position = Vector3(at.x, terrain.height_at(at.x, at.z), at.z)
		best = p
	injure(best, "demonstration", ["legere", "grave", "critique"][rng.randi() % 3])


# ------------------------------------------------------------ état pour les règles et le dashboard

func state() -> Dictionary:
	var known := casualties.filter(func(c): return c["known"])
	return {
		"casualties_known": known.size(),
		"casualties_waiting": waiting().size(),
		"casualties_in_care": known.filter(func(c): return c["status"] in ["secours_en_route", "soins", "evacuation", "transport"]).size(),
		"casualties_admitted": known.filter(func(c): return c["status"] == "admis").size(),
		"available_ambulances": units.filter(func(u): return u.is_available()).size(),
	}


## Pour le dashboard : toutes les victimes (champ "known" : signalée au PC).
func telemetry() -> Array:
	var out: Array = []
	for c in casualties:
		if c["status"] in ["admis", "disparu"] and GameState.sim_time - c.get("t_done", GameState.sim_time) > 30.0:
			continue
		var d := _data(c, true)
		var p: Vector3 = c["report_pos"]
		d["known"] = c["known"]
		d["reported"] = [snappedf(p.x, 0.1), snappedf(p.z, 0.1)] if c["known"] else null
		d["t_injured"] = snappedf(c["t_injured"], 0.1)
		d["t_reported"] = snappedf(c["t_reported"], 0.1)
		out.append(d)
	return out
