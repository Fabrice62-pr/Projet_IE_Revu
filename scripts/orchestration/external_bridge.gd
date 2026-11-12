extends Node
## Pont vers le serveur du poste de commandement (server/ : FastAPI + SQLite, lancé par
## `python -m server`), qui enregistre chaque simulation et alimente le dashboard web.
##
## Envoie (JSON, un message par trame) :
##   {"type":"run_start","uid":..,"seed":..,"scenario":..,"config":{..},"rules_text":..}  à chaque connexion
##   {"type":"map","seed":..,"png":"<base64>","meta":{..}}         carte 2D (après run_start)
##   {"type":"event","t":..,"name":..,"data":{..},"world":{..}}     chaque événement du bus
##   {"type":"log","t":..,"text":..,"level":..}                     chaque ligne du journal
##   {"type":"radio","t":..,"from":..,"to":..,"service":..,"text":..,"priority":..}   messages radio
##   {"type":"telemetry","t":..,"rec":bool,"sim":{..},"units":[..],"people":[..],
##    "fire":{"truth":[[idx,état]..],"known":[[idx,état]..]},"world":{..}}
##        flux temps réel (live_hz fois par seconde RÉELLE) ; "rec" = échantillon à enregistrer
##        (telemetry_hz fois par seconde simulée) ; "fire" = cellules dont l'état a changé,
##        en vérité terrain et telles que vues par les drones et les unités (vue opérationnelle)
##   {"type":"run_end","t":..,"reason":..}                          rechargement du monde ou fermeture
## Reçoit :
##   {"type":"command","action":{..}}    ordre de l'opérateur (dashboard) : le drone visé passe sous
##                                       contrôle manuel ; "sim_pause" / "sim_speed" pilotent la simulation
##   {"type":"radio","service":..,"text":..}   message écrit par l'opérateur
##   {"type":"action","action":{..},"event":{..}} / {"type":"actions",..} / {"type":"rules",..}
##                                       (serveur en mode « décideur » : logique Python ou n8n)
## Configuration : data/config.json -> "external_bridge": {"enabled", "url", "telemetry_hz", "live_hz"}
## Sans serveur, la simulation fonctionne normalement : le pont réessaie toutes les 5 s.

const MapExport := preload("res://scripts/orchestration/map_export.gd")
const MAX_QUEUE := 300          # événements et messages radio émis hors connexion (journal et télémétrie non gardés)
const FIRE_EMPTY := 0           # états des cellules (forest.gd : EMPTY, FUEL, BURNING, BURNT)
const FIRE_FUEL := 1

var ws: WebSocketPeer = null
var enabled := false
var url := "ws://127.0.0.1:8765/sim"
var connected := false
var retry_ms := 0
var queue: Array[String] = []
var run_uid := ""               # identifiant de cette simulation (un monde généré = une simulation)
var telemetry_period := 1.0     # secondes SIMULÉES entre deux échantillons enregistrés
var live_period := 0.2          # secondes RÉELLES entre deux envois du flux temps réel
var live_next_ms := 0
var last_rec_t := -INF
var end_reason := "fin de la simulation"   # précisé par main.gd (nouveau monde) ou à la fermeture
var map_msg := ""               # carte calculée une fois, renvoyée à chaque connexion
var cameras: Node = null        # caméras embarquées (drones/drone_cameras.gd)
var person_ids := {}            # identifiant d'instance -> numéro court des piétons (voir _pid)
const MAX_VIDEO_BACKLOG := 1 << 20   # octets en attente d'envoi au-delà desquels on saute des images

# couche feu : état initial, dernier état envoyé (vérité), état connu du PC et dernier envoyé
var fire_base := PackedInt32Array()
var fire_sent := PackedInt32Array()
var known := PackedInt32Array()
var known_sent := PackedInt32Array()


func _ready() -> void:
	var c = GameState.cfg("external_bridge", {})
	if typeof(c) == TYPE_DICTIONARY:
		enabled = bool(c.get("enabled", false))
		url = str(c.get("url", url))
		var hz := float(c.get("telemetry_hz", 1.0))
		telemetry_period = 1.0 / hz if hz > 0.0 else 0.0
		var lhz := float(c.get("live_hz", 5.0))
		live_period = 1.0 / lhz if lhz > 0.0 else 0.0
	GameState.bridge_status = "désactivé"
	if enabled:
		run_uid = "%d-%d-%d" % [int(Time.get_unix_time_from_system()), GameState.seed_value, Time.get_ticks_usec() % 1000000]
		if GameState.fire:
			fire_base = GameState.fire.state.duplicate()
			known = fire_base.duplicate()
		EventBus.game_event.connect(_on_event)
		EventBus.log_message.connect(_on_log)
		EventBus.radio_message.connect(_on_radio)
		_connect()


func _connect() -> void:
	ws = WebSocketPeer.new()
	ws.outbound_buffer_size = 4 << 20
	ws.inbound_buffer_size = 1 << 20
	var err := ws.connect_to_url(url)
	GameState.bridge_status = "connexion..." if err == OK else "erreur"
	retry_ms = Time.get_ticks_msec() + 5000


func _process(_delta: float) -> void:
	if not enabled or ws == null:
		return
	ws.poll()
	var st := ws.get_ready_state()
	if st == WebSocketPeer.STATE_OPEN:
		if not connected:
			_on_connected()
		while ws.get_available_packet_count() > 0:
			_handle(ws.get_packet().get_string_from_utf8())
		# horloge RÉELLE : le flux continue en pause (le dashboard reste réactif)
		if live_period > 0.0 and Time.get_ticks_msec() >= live_next_ms:
			live_next_ms = Time.get_ticks_msec() + int(live_period * 1000.0)
			ws.send_text(JSON.stringify(_telemetry()))
	elif st == WebSocketPeer.STATE_CLOSED:
		if ws.get_close_code() == 4001:
			# une autre simulation a pris la place auprès du serveur : on ne se reconnecte pas
			connected = false
			enabled = false
			GameState.bridge_status = "remplacé par une autre simulation"
			EventBus.log_msg("Poste de commandement : une autre simulation s'est connectée, ce jeu n'est plus suivi", "warn")
			return
		if connected:
			connected = false
			EventBus.log_msg("Poste de commandement déconnecté", "warn")
		GameState.bridge_status = "hors ligne"
		if Time.get_ticks_msec() >= retry_ms:   # horloge réelle : on réessaie aussi en pause
			_connect()


func _on_connected() -> void:
	# run_start TOUJOURS en premier (avant même le journal ci-dessous) :
	# le serveur rattache tout ce qui suit à cette simulation
	ws.send_text(JSON.stringify(_run_start()))
	if map_msg == "":
		var m := MapExport.build(get_parent())
		map_msg = JSON.stringify({"type": "map", "seed": GameState.seed_value, "png": m["png"], "meta": m["meta"]})
	ws.send_text(map_msg)
	# le serveur repart de la carte initiale : on lui renverra tout ce qui a changé depuis
	fire_sent = fire_base.duplicate()
	known_sent = fire_base.duplicate()
	connected = true
	GameState.bridge_status = "connecté"
	EventBus.log_msg("Poste de commandement connecté (" + url + ")")
	for q in queue:
		ws.send_text(q)
	queue.clear()
	last_rec_t = -INF
	live_next_ms = 0


func _notification(what: int) -> void:
	if what == NOTIFICATION_WM_CLOSE_REQUEST:
		end_reason = "fermeture"


func _exit_tree() -> void:
	# monde regénéré (touche N) ou fenêtre fermée : on clôt la simulation côté serveur
	if ws != null and connected:
		ws.send_text(JSON.stringify({"type": "run_end", "t": _t(), "reason": end_reason}))
		ws.poll()
		ws.close(1000, "fin de simulation")


func _t() -> float:
	return snappedf(GameState.sim_time, 0.01)


func _send(msg: Dictionary, keep_if_offline := false) -> void:
	if connected:
		ws.send_text(JSON.stringify(msg))
	elif keep_if_offline and queue.size() < MAX_QUEUE:
		queue.append(JSON.stringify(msg))


func _on_event(event_name: String, data: Dictionary) -> void:
	if not connected and queue.size() >= MAX_QUEUE:
		return
	_send({"type": "event", "t": _t(), "name": event_name, "data": data,
		"world": GameState.orchestrator.world_state()}, true)


## Image d'une caméra embarquée : trame BINAIRE = longueur de l'en-tête (4 octets, gros-boutiste)
## + en-tête JSON (drone, heure, position, cap, mode...) + image JPEG.
func send_frame(head: Dictionary, jpeg: PackedByteArray) -> void:
	if not connected or ws.get_current_outbound_buffered_amount() > MAX_VIDEO_BACKLOG:
		return   # réseau saturé : on saute cette image plutôt que de retarder tout le reste
	var h := JSON.stringify(head).to_utf8_buffer()
	var pkt := PackedByteArray([(h.size() >> 24) & 255, (h.size() >> 16) & 255, (h.size() >> 8) & 255, h.size() & 255])
	pkt.append_array(h)
	pkt.append_array(jpeg)
	ws.send(pkt, WebSocketPeer.WRITE_MODE_BINARY)


func _on_log(text: String, level: String) -> void:
	_send({"type": "log", "t": _t(), "text": text, "level": level})


func _on_radio(msg: Dictionary) -> void:
	var m := msg.duplicate()
	m["type"] = "radio"
	_send(m, true)


# ------------------------------------------------------------- messages

func _run_start() -> Dictionary:
	var director = get_parent().get_node_or_null("ScenarioDirector")
	var orch = GameState.orchestrator
	return {
		"type": "run_start",
		"uid": run_uid,
		"t": _t(),
		"seed": GameState.seed_value,
		"scenario": str(director.scenario_name) if director else "",
		"scenario_path": str(GameState.cfg("scenario", "")),
		"godot_version": str(Engine.get_version_info().get("string", "")),
		"config": GameState.config,
		"rules_text": str(orch.rules_text) if orch else "",
	}


func _telemetry() -> Dictionary:
	var rec := false
	if telemetry_period > 0.0 and GameState.sim_time - last_rec_t >= telemetry_period - 0.001:
		rec = true
		last_rec_t = GameState.sim_time
	var units: Array = []
	for d in GameState.drones:
		_add_unit(units, d, "drone")
	for t in GameState.fire_trucks:
		_add_unit(units, t, "fire_truck")
	for t in GameState.lumber_trucks:
		_add_unit(units, t, "log_truck")
	for t in GameState.patrol_units:
		_add_unit(units, t, "patrol")
	if GameState.poaching:
		for v in GameState.poaching.active_vans():
			_add_unit(units, v, "poacher_van")
	for a in GameState.ambulances:
		_add_unit(units, a, "ambulance")
	var main := get_parent()
	var parks: Array = []   # visiteurs présents par parc (comptage à l'entrée : connu du PC)
	if GameState.visitors:
		for i in GameState.visitors.entries.size():
			parks.append({"visitors": GameState.visitors.count(i), "evacuating": GameState.visitors.evac.has(i)})
	return {
		"type": "telemetry", "t": _t(), "rec": rec, "parks": parks,
		"sim": {"paused": GameState.paused, "speed": main.speed_factor() if main.has_method("speed_factor") else 1.0,
			"speed_index": main.get("speed_index")},
		"units": units, "people": _people(), "fire": _fire_changes(),
		"casualties": GameState.medical.telemetry() if GameState.medical else [],
		"video": cameras.stats() if cameras else {},
		"world": GameState.orchestrator.world_state(),
	}


## Une unité : position, cap (degrés, 0 = Est/+X, 90 = Sud/+Z, comme le vent), état, batterie/eau.
## "known" : le PC connaît sa position (ses propres moyens oui ; braconniers seulement repérés).
func _add_unit(units: Array, u, kind: String) -> void:
	if not is_instance_valid(u) or not u.is_inside_tree():
		return
	var p: Vector3 = u.global_position
	var e := {
		"id": str(u.get("drone_id")), "kind": kind, "role": str(u.get("role")), "state": str(u.get("state")),
		"x": snappedf(p.x, 0.1), "y": snappedf(p.y, 0.1), "z": snappedf(p.z, 0.1), "known": true,
	}
	var h = u.get("heading")
	if typeof(h) == TYPE_VECTOR2 and h.length_squared() > 0.0001:
		e["heading"] = int(round(fposmod(rad_to_deg(atan2(h.y, h.x)), 360.0)))
	else:
		var f: Vector3 = -u.global_transform.basis.z
		e["heading"] = int(round(fposmod(rad_to_deg(atan2(f.z, f.x)), 360.0)))
	var v = u.get("velocity")
	if typeof(v) == TYPE_VECTOR3:
		e["speed"] = snappedf(v.length(), 0.1)
	var b = u.get("battery")
	if b != null:
		e["battery"] = snappedf(float(b), 0.1)
	var w = u.get("water")
	if w != null:
		e["water"] = w
	match kind:
		"drone":
			e["manual"] = bool(u.manual)
			e["max_water"] = u.max_water
			e["alt"] = snappedf(p.y - GameState.terrain.height_at(p.x, p.z), 0.1)
			if not (u.state in ["IDLE", "CHARGING", "STARTING"]):
				var g: Vector3 = u.goal
				e["goal"] = [snappedf(g.x, 0.1), snappedf(g.z, 0.1)]
		"fire_truck":
			e["max_water"] = u.get("max_water")
		"patrol":
			e["service"] = str(u.service)
		"poacher_van":
			e["known"] = bool(u.detected)
			e["group"] = u.group
		"ambulance":
			e["victim"] = u.cas["id"] if u.cas else ""
	units.append(e)


## Personnes à pied : [x, z, type, connu du PC (1/0), numéro]. Les visiteurs n'ont pas de radio
## (inconnus du PC : le dashboard affiche le nombre par parc) ; les braconniers ne sont connus
## qu'une fois repérés par un drone.
func _people() -> Array:
	var out: Array = []
	if GameState.visitors:
		for v in GameState.visitors.visitors:
			_add_person(out, v.get("p"), "visiteur", false)
	for t in GameState.fire_trucks:
		for m in t.crew:
			_add_person(out, m, "pompier", true)
	for t in GameState.patrol_units:
		for m in t.crew:
			_add_person(out, m, "garde" if t.service == "garde" else "policier", true)
	for t in GameState.lumber_trucks:
		for m in t.crew:
			_add_person(out, m, "bucheron", true)
	for t in GameState.ambulances:
		for m in t.crew:
			_add_person(out, m, "ambulancier", true)
	if GameState.poaching:
		for v in GameState.poaching.active_vans():
			for m in v.crew:
				_add_person(out, m, "braconnier", bool(v.detected))
	return out


func _add_person(out: Array, m, kind: String, is_known: bool) -> void:
	if m == null or not is_instance_valid(m) or not m.is_inside_tree() or bool(m.get("aboard")):
		return
	var p: Vector3 = m.global_position
	out.append([snappedf(p.x, 0.1), snappedf(p.z, 0.1), kind, 1 if is_known else 0, _pid(m)])


## Numéro court et stable d'une personne (5e champ de "people") : le replay de l'historique
## (lot F) suit chaque piéton d'un échantillon à l'autre pour animer son déplacement.
func _pid(m: Node) -> int:
	var k := m.get_instance_id()
	if not person_ids.has(k):
		person_ids[k] = person_ids.size() + 1
	return person_ids[k]


## Cellules de forêt dont l'état a changé depuis le dernier envoi : vérité terrain, et état
## CONNU du PC (mis à jour seulement là où un drone en vol ou une unité au sol voit le terrain).
func _fire_changes() -> Dictionary:
	var forest = GameState.fire
	if forest == null or fire_sent.size() != forest.state.size():
		return {}
	var st: PackedInt32Array = forest.state
	var truth: Array = []
	for i in st.size():
		if st[i] != fire_sent[i]:
			fire_sent[i] = st[i]
			truth.append([i, st[i]])
	# observateurs : drones en vol (rayon de détection, réduit par la météo), unités au sol
	var obs: Array = []
	var sensor := float(Weather.sensor_factor("feu"))
	for d in GameState.drones:
		if not (d.state in ["IDLE", "CHARGING", "STARTING"]):
			obs.append([d.global_position, float(d.detect_radius) * sensor])
	for t in GameState.fire_trucks + GameState.patrol_units + GameState.lumber_trucks:
		if is_instance_valid(t):
			obs.append([t.global_position, 45.0])
	var ox: float = forest.origin.x
	var oz: float = forest.origin.y
	var cs: float = forest.CELL
	var gw: int = forest.gw
	var gh: int = forest.gh
	for o in obs:
		var c: Vector3 = o[0]
		var r: float = o[1]
		var i0 := maxi(0, int((c.x - r - ox) / cs))
		var i1 := mini(gw - 1, int((c.x + r - ox) / cs))
		var j0 := maxi(0, int((c.z - r - oz) / cs))
		var j1 := mini(gh - 1, int((c.z + r - oz) / cs))
		var r2 := r * r
		for j in range(j0, j1 + 1):
			var dz := oz + (j + 0.5) * cs - c.z
			for i in range(i0, i1 + 1):
				var dx := ox + (i + 0.5) * cs - c.x
				if dx * dx + dz * dz <= r2:
					var idx := j * gw + i
					known[idx] = st[idx]
	var seen: Array = []
	for i in known.size():
		if known[i] != known_sent[i]:
			known_sent[i] = known[i]
			seen.append([i, known[i]])
	return {"truth": truth, "known": seen}


# ------------------------------------------------------------- réception

func _handle(text: String) -> void:
	var d = JSON.parse_string(text)
	if typeof(d) != TYPE_DICTIONARY:
		return
	var orch = GameState.orchestrator
	var ev = d.get("event", {})
	if typeof(ev) != TYPE_DICTIONARY:
		ev = {}
	match str(d.get("type", "")):
		"command":
			if typeof(d.get("action")) == TYPE_DICTIONARY:
				_operator_command(d["action"])
		"vision_result":   # boîtes YOLO d'une image (service d'analyse) : géolocalisation, événements
			if cameras and typeof(d.get("det")) == TYPE_ARRAY:
				cameras.on_yolo(str(d.get("drone", "")), float(d.get("t", 0.0)), d["det"])
		"video_config":   # drones regardés dans les dashboards, vignettes de fond
			if cameras:
				var f = d.get("focus", [])
				cameras.set_focus(f if typeof(f) == TYPE_ARRAY else [], bool(d.get("background", false)))
		"radio":
			var radio = get_parent().get_node_or_null("Radio")
			if radio:
				radio.operator_message(str(d.get("service", "pc")), str(d.get("text", "")))
		"action":
			if typeof(d.get("action")) == TYPE_DICTIONARY:
				orch.execute_action(d["action"], ev)
		"actions":
			if typeof(d.get("actions")) == TYPE_ARRAY:
				for a in d["actions"]:
					if typeof(a) == TYPE_DICTIONARY:
						orch.execute_action(a, ev)
		"rules":
			var err: String = orch.set_rules_text(str(d.get("text", "")))
			EventBus.log_msg("Règles reçues du pont externe" if err == "" else err, "info" if err == "" else "warn")


## Ordre de l'opérateur. Les positions cliquées sur la carte arrivent en [x, z] : on y ajoute
## l'altitude du sol. Les drones visés passent sous contrôle manuel (orchestrator.select_drones).
func _operator_command(a: Dictionary) -> void:
	for key in ["target", "position"]:
		var p = a.get(key)
		if typeof(p) == TYPE_ARRAY and p.size() == 2:
			a[key] = [float(p[0]), GameState.terrain.height_at(float(p[0]), float(p[1])), float(p[1])]
	var main := get_parent()
	match str(a.get("type", "")):
		"sim_pause":
			main.set_paused(bool(a.get("paused", not GameState.paused)))
		"sim_speed":
			main.set_speed_index(int(a.get("index", 1)))
		"set_camera":   # nacelle (avant / oblique / verticale) et mode (auto / visible / thermique)
			if cameras:
				cameras.set_camera(str(a.get("drone", "")), str(a.get("pitch", "")), str(a.get("mode", "")))
		_:
			if not a.has("drone"):
				EventBus.log_msg("Ordre de l'opérateur : %s" % str(a.get("type", "")), "cmd")
			GameState.orchestrator.execute_action(a, {"_operator": true})
