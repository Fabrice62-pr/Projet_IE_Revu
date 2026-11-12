extends "res://scripts/vehicles/vehicle.gd"
## Ambulance du service des urgences (SAMU), basée dans la cour de l'hôpital, avec 2
## ambulanciers et un brancard. Comme les autres moyens, elle EXÉCUTE des ordres
## (cmd_dispatch, cmd_recall) ; c'est l'orchestrateur qui l'engage (règle « victime signalée »).
##
##   HOPITAL -> ROUTE (gyrophares, par les rues et les pistes jusqu'au point carrossable le plus
##   proche de la victime) -> APPROCHE (les ambulanciers finissent à pied avec le brancard)
##   -> SOINS (la victime est stabilisée) -> BRANCARDAGE (retour au véhicule, victime sur le
##   brancard) -> RETOUR (sirène si l'état est grave) -> HOPITAL (victime admise aux urgences).
##   ATTENTE : victime dans la zone en feu, l'équipe attend que les pompiers la sécurisent.
##   RECHERCHE : position signalée approximative (appel d'un témoin) et victime introuvable :
##   l'équipe demande le guidage d'un drone et reprend dès que la position exacte arrive.

const Radio := preload("res://scripts/orchestration/radio.gd")
const SEARCH_SIGHT := 40.0      # m : un ambulancier voit une victime à terre à cette distance
const FIRE_SAFE := 14.0         # m : pas d'intervention si un foyer brûle plus près de la victime
const STRETCHER_GAP := 2.1      # m entre les deux porteurs

var home := Vector2.ZERO
var home_heading := Vector2(0, 1)
var home_leg: Array = []
var entry_node := -1
var manager: Node3D
var cas = null                  # victime prise en charge (dictionnaire de medical.gd)
var target := Vector3.ZERO      # point visé (position signalée, exacte ou approximative)
var care_t := 0.0
var wait_t := 0.0
var announced := {}             # messages radio déjà émis pour cette mission
var stretcher: MeshInstance3D


func _ready() -> void:
	role = "ambulance"
	_build_ambulance()
	stretcher = MeshInstance3D.new()
	var bm := BoxMesh.new()
	bm.size = Vector3(0.62, 0.14, 2.0)
	stretcher.mesh = bm
	stretcher.material_override = Look.plastic(Color(0.95, 0.5, 0.1), 0.5)
	stretcher.top_level = true
	stretcher.visible = false
	add_child(stretcher)


func speed_for(kind: String) -> float:
	return {"city": 15.0, "track": 9.5, "exit": 9.5}.get(kind, 5.0)


func crew_labels_visible() -> bool:
	return state != "HOPITAL"


func info() -> Dictionary:
	return {"unit_id": drone_id, "state": state, "victim_id": cas["id"] if cas else ""}


func is_available() -> bool:
	return state == "HOPITAL" or (state == "RETOUR" and cas == null and all_aboard())


# ------------------------------------------------------------ commandes

## Intervention sur la victime `c` (signalée en `pos`).
func cmd_dispatch(c: Dictionary, pos: Vector3) -> void:
	cas = c
	target = pos
	announced.clear()
	siren = true
	var node: int = _access_node(pos)
	route = _route_from_home(node) if state == "HOPITAL" else path_to_node(node)
	state = "ROUTE"


## Nouvelle position de la victime (un drone l'a localisée précisément).
func retarget(pos: Vector3) -> void:
	target = pos
	if state == "ROUTE":
		route = path_to_node(_access_node(pos))
	elif state == "RECHERCHE" or state == "APPROCHE":
		state = "APPROCHE"
		_walk_to(pos)
		_say("%s : position exacte reçue, nous rejoignons la victime" % drone_id)


func cmd_recall() -> void:
	if state in ["SOINS", "BRANCARDAGE"] or (state == "RETOUR" and cas != null):
		return   # victime déjà prise en charge : on va au bout
	if cas:
		manager.release(cas, self)
		cas = null
	_go_home()


## Point carrossable le plus proche de la victime (rue, route ou piste).
func _access_node(pos: Vector3) -> int:
	return net.nearest_node(Vector2(pos.x, pos.z))


func _route_from_home(to: int) -> Array:
	var r: Array = []
	for p in home_leg:
		r.append([p, "offroad"])
	for id in net.path(entry_node, to):
		r.append([net.nodes[id], net.kinds[id]])
	return r


func _route_home() -> Array:
	var r := path_to_node(entry_node)
	for k in range(home_leg.size() - 1, -1, -1):
		r.append([home_leg[k], "offroad"])
	r.append([home, "offroad"])
	return r


func _go_home() -> void:
	stretcher.visible = false
	route = _route_home()
	state = "RETOUR"
	siren = cas != null and cas["severity"] != "legere"


func _say(msg: String, level := "info") -> void:
	if announced.has(msg):
		return
	announced[msg] = true
	EventBus.log_msg(msg, level)
	Radio.unit_report(msg, "haute" if level == "warn" else "normale")


# ------------------------------------------------------------ simulation

func _physics_process(dt: float) -> void:
	if dt <= 0.0:
		return
	moving = false
	if cas != null and not is_instance_valid(cas["person"]):
		_abort("victime introuvable")
	elif cas != null and cas["status"] == "decede" and state in ["ROUTE", "APPROCHE", "RECHERCHE", "ATTENTE"]:
		_abort("la victime est décédée")
	match state:
		"ROUTE":
			if drive(dt):
				_on_scene()
		"ATTENTE":
			wait_t -= dt
			if wait_t <= 0.0:
				wait_t = 2.0
				if _victim_safe():
					_say("%s : zone sécurisée, nous intervenons" % drone_id)
					_deploy()
		"APPROCHE":
			_approach(dt)
		"RECHERCHE":
			_search(dt)
		"SOINS":
			care_t -= dt
			if care_t <= 0.0:
				_start_carry()
		"BRANCARDAGE":
			_carry(dt)
		"RETOUR":
			if gather_crew(false) and drive(dt):
				_arrive_hospital()
	animate_beacons(dt)
	label.visible = GameState.show_labels and state != "HOPITAL"
	label.text = "%s%s" % [drone_id, (" · %s" % cas["id"]) if cas else ""]


func _abort(why: String) -> void:
	_say("%s : intervention annulée (%s)" % [drone_id, why], "warn")
	cas = null
	for k in crew.size():
		if not crew[k].aboard:
			crew[k].go_to(door(k), false)
	_go_home()


func _victim_safe() -> bool:
	var p: Vector3 = cas["person"].global_position if cas else target
	return GameState.fire == null or GameState.fire.burning_near(p, FIRE_SAFE).is_empty()


func _on_scene() -> void:
	stop()
	manager.on_scene(cas, self)
	if not _victim_safe():
		state = "ATTENTE"
		wait_t = 2.0
		_say("%s : sur place, victime dans la zone en feu, attente de sécurisation par les pompiers" % drone_id, "warn")
		return
	_say("%s : sur place, l'équipe part au contact de la victime" % drone_id)
	_deploy()


func _deploy() -> void:
	for k in crew.size():
		crew[k].alight(door(k))
	state = "APPROCHE"
	_walk_to(target)


func _walk_to(p: Vector3) -> void:
	var run: bool = cas != null and cas["severity"] != "legere"
	var side := Vector3(-heading.y, 0, heading.x) * 0.9
	for k in crew.size():
		crew[k].go_to(p + (side if k == 0 else -side), run)


func _victim_pos() -> Vector3:
	return cas["person"].global_position


## Marche vers le point signalé ; si la position est approximative, on cherche la victime à vue.
func _approach(_dt: float) -> void:
	if cas == null:
		_go_home()
		return
	var lead = crew[0]
	var vp := _victim_pos()
	var lp := Vector2(lead.global_position.x, lead.global_position.z)
	var d := lp.distance_to(Vector2(vp.x, vp.z))
	if d < SEARCH_SIGHT and target.distance_to(vp) > 1.0:
		target = vp   # victime en vue : on va droit sur elle
		_walk_to(vp)
	if d < 2.2:
		_start_care()
	elif lead.arrived() and target.distance_to(vp) > 1.0:
		state = "RECHERCHE"
		wait_t = 0.0
		_say("%s : victime introuvable au point signalé, demande de guidage par drone" % drone_id, "warn")
		manager.not_found(cas, target)


func _search(dt: float) -> void:
	# l'équipe fouille autour du point signalé en attendant la position exacte
	wait_t -= dt
	if wait_t <= 0.0:
		wait_t = 6.0
		var a := randf() * TAU
		var p := target + Vector3(cos(a), 0, sin(a)) * randf_range(8.0, 25.0)
		for k in crew.size():
			crew[k].go_to(p + Vector3(k * 2.0, 0, 0), false)
	var vp := _victim_pos()
	for f in crew:
		if Vector2(f.global_position.x, f.global_position.z).distance_to(Vector2(vp.x, vp.z)) < SEARCH_SIGHT:
			target = vp
			state = "APPROCHE"
			_walk_to(vp)
			return


func _start_care() -> void:
	state = "SOINS"
	var vp := _victim_pos()
	care_t = manager.care_time(cas)
	for k in crew.size():
		crew[k].cuff(vp)   # à genoux / mains vers la victime
	stretcher.global_position = vp + Vector3(1.2, 0.15, 0)
	stretcher.rotation = Vector3.ZERO
	stretcher.visible = true
	manager.start_care(cas, self)
	_say("%s : victime %s prise en charge, soins en cours" % [drone_id, cas["id"]])


func _start_carry() -> void:
	state = "BRANCARDAGE"
	for f in crew:
		f.idle()
	crew[0].go_to(door(0), false)
	manager.evacuating(cas, self)
	_say("%s : victime stabilisée, brancardage vers l'ambulance" % drone_id)


## Les deux porteurs avancent ensemble ; la victime suit, allongée sur le brancard.
func _carry(_dt: float) -> void:
	var a = crew[0]
	var b = crew[1]
	var ap: Vector3 = a.global_position
	var bp: Vector3 = b.global_position
	var dir := Vector2(ap.x - bp.x, ap.z - bp.z)
	if dir.length() < 0.1:
		dir = Vector2(heading.x, heading.y)
	dir = dir.normalized()
	var behind := Vector3(ap.x - dir.x * STRETCHER_GAP, 0.0, ap.z - dir.y * STRETCHER_GAP)
	if Vector2(bp.x - behind.x, bp.z - behind.z).length() > 0.35:
		b.go_to(behind, false)
	var mid: Vector3 = (ap + bp) * 0.5
	var yaw := atan2(-dir.x, -dir.y)
	stretcher.global_position = mid + Vector3(0, 0.78, 0)
	stretcher.rotation = Vector3(0, yaw, 0)
	var v = cas["person"]
	v.global_position = mid + Vector3(0, 0.72, 0)
	v.rotation = Vector3(0, yaw + PI, 0)
	if Vector2(ap.x, ap.z).distance_to(pos2()) < 3.4 and a.arrived():
		# victime chargée : brancard et victime dans la cellule sanitaire
		v.visible = false
		stretcher.visible = false
		manager.loaded(cas, self)
		_say("%s : victime à bord, transport vers l'hôpital" % drone_id)
		_go_home()


func _arrive_hospital() -> void:
	heading = home_heading
	place(home)
	stop()
	state = "HOPITAL"
	siren = false
	if cas:
		manager.admitted(cas, self)
		cas = null
	announced.clear()
	manager.ambulance_free(self)


# ------------------------------------------------------------ visuel

## Fourgon sanitaire blanc : cabine, cellule haute, bandes rouges, gyrophares rouges et bleus.
func _build_ambulance() -> void:
	body = Node3D.new()
	add_child(body)
	var white := Look.paint(Color(0.96, 0.96, 0.95), 0.3, 0.2)
	var red := Look.paint(Color(0.82, 0.08, 0.06), 0.3, 0.2)
	var dark := Look.plastic(Color(0.03, 0.03, 0.035), 0.6)
	var glass := Look.glass()
	box(body, Vector3(2.0, 0.35, 5.6), Vector3(0, 0.55, 0), dark)                       # châssis
	box(body, Vector3(2.0, 1.3, 1.5), Vector3(0, 1.25, -2.0), white)                    # cabine
	box(body, Vector3(1.9, 0.62, 0.05), Vector3(0, 1.55, -2.76), glass)                 # pare-brise
	box(body, Vector3(2.1, 2.2, 3.9), Vector3(0, 1.75, 0.75), white)                    # cellule sanitaire
	for sx in [-1.06, 1.06]:
		box(body, Vector3(0.02, 0.28, 5.2), Vector3(sx, 1.15, -0.05), red)              # bande rouge
		box(body, Vector3(0.03, 0.9, 0.3), Vector3(sx, 2.1, 0.75), red)                 # croix (barre verticale)
		box(body, Vector3(0.03, 0.3, 0.9), Vector3(sx, 2.1, 0.75), red)                 # croix (barre horizontale)
	box(body, Vector3(1.6, 0.12, 0.3), Vector3(0, 2.9, -1.0), dark)                     # rampe lumineuse
	beacons.append(box(body, Vector3(0.5, 0.16, 0.26), Vector3(-0.45, 3.02, -1.0), emissive(Color(1.0, 0.1, 0.08), 9.0)))
	beacons.append(box(body, Vector3(0.5, 0.16, 0.26), Vector3(0.45, 3.02, -1.0), emissive(Color(0.15, 0.35, 1.0), 9.0)))
	for z in [-1.8, 1.8]:
		for x in [-0.9, 0.9]:
			var w := MeshInstance3D.new()
			var wm := CylinderMesh.new()
			wm.top_radius = 0.4
			wm.bottom_radius = 0.4
			wm.height = 0.3
			w.mesh = wm
			w.material_override = dark
			w.position = Vector3(x, 0.4, z)
			w.rotation_degrees.z = 90.0
			body.add_child(w)
	_build_label()
	label.modulate = Color(1.0, 0.75, 0.75)
