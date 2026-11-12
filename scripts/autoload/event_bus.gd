extends Node
## Bus d'événements global.
## Les drones, la carte et le scénario PUBLIENT des événements ;
## l'orchestrateur (règles), l'interface et le pont externe les ÉCOUTENT.
##
## Canal radio : messages STRUCTURÉS entre le poste de commandement (PC), les drones et les
## services (pompiers, gardes forestiers, police, urgences, bûcherons). Ils alimentent l'onglet
## « Communications » du dashboard et la table `messages` de la base (voir scripts/orchestration/radio.gd).

signal game_event(event_name: String, data: Dictionary)
signal log_message(text: String, level: String)
signal radio_message(msg: Dictionary)

## Services reconnus (clé -> nom affiché).
const SERVICES := {
	"pc": "Poste de commandement",
	"drones": "Flotte de drones",
	"pompiers": "Pompiers",
	"gardes": "Gardes forestiers",
	"police": "Police",
	"urgences": "Urgences (SAMU)",
	"bucherons": "Bûcherons",
}

var radio_seq := 0


func emit_event(event_name: String, data: Dictionary = {}) -> void:
	game_event.emit(event_name, data)


func log_msg(text: String, level: String = "info") -> void:
	print("[%7.1fs][%s] %s" % [GameState.sim_time, level, text])
	log_message.emit(text, level)


## Message radio : émetteur et destinataire (ex. "SURV-2", "PC", "FPT-1"), service concerné,
## texte, priorité (basse | normale | haute | urgente) et champs libres (position, incident...).
func radio(from: String, to: String, service: String, text: String, priority := "normale", extra := {}) -> void:
	radio_seq += 1
	var m := {"id": radio_seq, "t": snappedf(GameState.sim_time, 0.01), "from": from, "to": to,
		"service": service, "text": text, "priority": priority}
	m.merge(extra)
	radio_message.emit(m)
