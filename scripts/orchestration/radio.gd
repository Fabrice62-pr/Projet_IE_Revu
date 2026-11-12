extends Node
## Radio du poste de commandement : traduit les événements de la simulation en messages
## radio structurés (EventBus.radio) entre le PC, les drones et les services, et relaie les
## messages écrits par l'opérateur depuis le dashboard (avec accusé de réception du service).
##
## Les ORDRES du PC aux unités sont émis là où ils sont donnés (caserne, braconnage,
## évacuation des parcs) ; les COMPTES RENDUS des unités le sont ici, à partir des événements,
## ou par les unités elles-mêmes (fourgons, grumiers : leurs messages « ID : texte »).

const ACK_DELAY := 3.0   # s simulées avant l'accusé de réception d'un service


func _ready() -> void:
	EventBus.game_event.connect(_on_event)


## Service d'une unité d'après son identifiant.
static func service_of(unit_id: String) -> String:
	for p in [["FPT", "pompiers"], ["GF", "gardes"], ["POL", "police"], ["BUCH", "bucherons"],
			["AMB", "urgences"], ["ACT", "drones"], ["SURV", "drones"]]:
		if unit_id.begins_with(p[0]):
			return p[1]
	return "pc"


## Message d'une unité au PC à partir d'une ligne « ID : texte » (fourgons, grumiers...).
static func unit_report(line: String, priority := "normale") -> void:
	var k := line.find(" : ")
	if k <= 0:
		return
	var unit := line.substr(0, k)
	EventBus.radio(unit, "PC", service_of(unit), line.substr(k + 3), priority)


static func _pos(p) -> Array:
	if typeof(p) == TYPE_ARRAY and p.size() >= 3:
		return [float(p[0]), float(p[2])]
	return []


static func _where(p) -> String:
	var q := _pos(p)
	return "" if q.is_empty() else " en (%d ; %d)" % [int(q[0]), int(q[1])]


func _on_event(event_name: String, d: Dictionary) -> void:
	var id := str(d.get("drone_id", d.get("unit_id", "")))
	var extra := {"position": _pos(d.get("position"))} if d.has("position") else {}
	match event_name:
		"fire_detected":
			EventBus.radio(id, "PC", "drones", "Départ de feu repéré%s, intensité %s" % [_where(d.get("position")), str(d.get("intensity", "?"))], "haute", extra)
		"fire_lost":
			EventBus.radio(id, "PC", "drones", "Plus aucun foyer visible dans ma zone", "basse")
		"fire_extinguished":
			EventBus.radio("Caserne", "PC", "pompiers", "Feu éteint : %s cellules brûlées, %s éteintes par les lances" % [str(d.get("burnt_cells", "?")), str(d.get("extinguished_cells", "?"))], "haute")
		"fire_trucks_departed":
			EventBus.radio(id, "PC", "pompiers", "Départ en intervention, faisons route", "normale")
		"fire_truck_returned":
			EventBus.radio(id, "PC", "pompiers", "De retour à la caserne, disponible", "basse")
		"poachers_detected":
			EventBus.radio(id, "PC", "drones", "Braconniers repérés%s (groupe %s)" % [_where(d.get("position")), str(d.get("group", "?"))], "haute", extra)
		"poachers_fleeing":
			EventBus.radio("Drones", "PC", "drones", "Les braconniers prennent la fuite %s (%s)" % [str(d.get("mode", "")), str(d.get("reason", ""))], "haute")
		"poacher_arrested":
			EventBus.radio(id, "PC", service_of(id), "Un braconnier interpellé%s" % _where(d.get("position")), "normale", extra)
		"poacher_escaped":
			EventBus.radio("Drones", "PC", "drones", "Un braconnier du groupe %s a quitté la zone, il s'est échappé" % str(d.get("group", "?")), "normale")
		"park_evacuation":
			EventBus.radio("PC", "Gardes forestiers", "gardes", "Feu à %s m du parc de loisirs n°%d : %s visiteur(s) à évacuer" % [str(d.get("distance", "?")), int(d.get("park", 0)) + 1, str(d.get("visitors", "?"))], "urgente", extra)
		"park_evacuated":
			EventBus.radio("Gardes forestiers", "PC", "gardes", "Parc de loisirs n°%d évacué (%s personne(s))" % [int(d.get("park", 0)) + 1, str(d.get("evacuated", "?"))], "normale")
		"track_blocked":
			EventBus.radio("PC", "Bûcherons", "bucherons", "Piste barrée par un arbre tombé%s, dégagement demandé" % _where(d.get("position")), "normale", extra)
		"track_cleared":
			EventBus.radio("Bûcherons", "PC", "bucherons", "Piste dégagée, circulation rétablie", "basse")
		"battery_low":
			EventBus.radio(id, "PC", "drones", "Batterie faible (%s %%)" % str(d.get("battery", "?")), "normale")
		"drone_weather_return":
			EventBus.radio(id, "PC", "drones", "Vol interdit (%s), retour automatique à la base" % str(d.get("reason", "")), "haute")
		"casualty_reported":
			var who := str(d.get("reporter", "?"))
			var svc := "urgences" if who.begins_with("Témoin") else service_of(who)
			var sev := str(d.get("severity", ""))
			if d.get("first_report", true):
				EventBus.radio(who, "PC", svc, "Personne blessée (%s, état %s)%s%s" % [str(d.get("cause_label", "")), sev,
					_where(d.get("position")), " — position approximative" if d.get("approx", false) else ""],
					"urgente" if sev != "legere" else "haute", extra)
			else:
				EventBus.radio(who, "PC", svc, "Victime %s localisée précisément%s" % [str(d.get("victim_id", "")), _where(d.get("position"))], "haute", extra)
		"casualty_worsened":
			EventBus.radio("SAMU (régulation)", "PC", "urgences", "État de %s aggravé : %s" % [str(d.get("victim_id", "")), str(d.get("severity", ""))], "urgente")
		"casualty_died":
			EventBus.radio("SAMU (régulation)", "PC", "urgences", "Décès de la victime %s" % str(d.get("victim_id", "")), "urgente")
		"lightning_strike":
			EventBus.radio("Météo", "PC", "pc", "Impact de foudre%s : surveiller un éventuel départ de feu" % _where(d.get("position")), "normale", extra)


## Message écrit par l'opérateur dans le dashboard, puis accusé de réception du service.
func operator_message(service: String, text: String) -> void:
	text = text.strip_edges()
	if text == "":
		return
	if not EventBus.SERVICES.has(service):
		service = "pc"
	var to: String = EventBus.SERVICES[service]
	EventBus.radio("PC (opérateur)", to, service, text, "normale", {"operator": true})
	EventBus.log_msg("PC -> %s : %s" % [to, text], "cmd")
	if service != "pc":
		get_tree().create_timer(ACK_DELAY, false).timeout.connect(
			func(): EventBus.radio(to, "PC", service, "Bien reçu, message pris en compte", "basse"))
