extends Node
## États des plans d'eau (data/world_states.json -> eau) : lac, bassin DFCI, étangs des
## parcs et fontaines de la ville.
##  - température de l'eau : suit l'air avec une inertie propre à chaque plan d'eau ;
##  - glace : se forme quand l'eau est à 0 °C et l'air sous 0 °C, fond au-dessus ; au-delà
##    de glace_bloquante_cm, les drones ne peuvent plus y puiser ;
##  - bassin DFCI : son niveau baisse à chaque remplissage de drone et remonte avec la pluie ;
##  - fontaines : jets coupés quand elles gèlent.
## Les indices 0..3 suivent terrain.water_points() : lac, bassin, étang 1, étang 2 ; 4 = fontaines.

const NAMES := ["le lac", "le bassin DFCI", "l'étang du parc nord", "l'étang du parc sud", "les fontaines"]
const KINDS := ["lac", "bassin", "etang", "etang", "fontaine"]
const LAKE := 0
const BASIN := 1
const FOUNTAINS := 4

var terrain: Node3D
var temp: Array = []            # °C de l'eau
var ice: Array = []             # cm de glace
var basin_level := 1.0          # remplissage du bassin DFCI (0..1)
var _blocked: Array = []        # dernier état « gelé » annoncé
var _low_sent := false
var _empty_sent := false
var _t := 0.0


func setup(t: Node3D) -> void:
	terrain = t
	for k in KINDS.size():
		temp.append(float(Weather.val("eau.plans_d_eau.%s.temp_initiale_c" % KINDS[k], 18.0)))
		ice.append(0.0)
		_blocked.append(false)
	_apply()


## Les drones peuvent-ils puiser dans le point d'eau i (ni gelé, ni bassin vide) ?
func usable(i: int) -> bool:
	if i < 0 or i >= 4:
		return false
	if ice[i] >= float(Weather.val("eau.gel.glace_bloquante_cm", 3.0)):
		return false
	return i != BASIN or basin_level > float(Weather.val("eau.bassin_dfci.niveau_minimal", 0.05))


## Un drone a rempli fraction de son réservoir au point d'eau i.
func draw(i: int, fraction: float) -> void:
	if i != BASIN:
		return
	var cap := maxf(1.0, float(Weather.val("eau.bassin_dfci.capacite_m3", 25.0)))
	basin_level = maxf(0.0, basin_level - fraction * float(Weather.val("eau.bassin_dfci.reservoir_drone_m3", 0.4)) / cap)
	_check_basin()


func _process(delta: float) -> void:
	if delta <= 0.0 or terrain == null:
		return
	_t += delta
	if _t < 0.5:
		return
	var dh := Weather.to_hours(_t)
	_t = 0.0
	var air := Weather.temperature
	var sun := Weather.daylight * (1.0 - Weather.cloud)
	var grow := float(Weather.val("eau.gel.croissance_cm_h_par_degre", 0.25))
	var melt := float(Weather.val("eau.gel.fonte_cm_h_par_degre", 0.4))
	var melt_sun := float(Weather.val("eau.gel.fonte_soleil_cm_h", 0.5))
	for k in KINDS.size():
		var tau := maxf(0.1, float(Weather.val("eau.plans_d_eau.%s.inertie_h" % KINDS[k], 12.0)))
		# l'eau ne descend pas sous 0 °C : au-delà, le froid fait de la glace
		temp[k] = maxf(0.0, temp[k] + (air - temp[k]) * minf(1.0, dh / tau))
		if air < 0.0 and temp[k] <= 0.3:
			ice[k] += grow * -air * dh / (1.0 + ice[k] / 5.0)   # la glace isole : elle épaissit de moins en moins vite
		elif ice[k] > 0.0 and air > 0.0:
			ice[k] = maxf(0.0, ice[k] - (melt * air + melt_sun * sun) * dh)
		var blocked: bool = ice[k] >= float(Weather.val("eau.gel.glace_bloquante_cm", 3.0))
		if blocked != _blocked[k]:
			_blocked[k] = blocked
			if blocked:
				EventBus.log_msg("Gel : %s est pris par la glace (%.1f cm)" % [NAMES[k], ice[k]], "warn")
				EventBus.emit_event("water_frozen", {"water": KINDS[k], "index": k, "ice_cm": snappedf(ice[k], 0.1),
					"usable_points": usable_count()})
			else:
				EventBus.log_msg("Dégel : %s est de nouveau libre" % NAMES[k])
				EventBus.emit_event("water_thawed", {"water": KINDS[k], "index": k, "usable_points": usable_count()})
	# bassin DFCI : pluie captée par la plateforme, évaporation au soleil
	var cap := maxf(1.0, float(Weather.val("eau.bassin_dfci.capacite_m3", 25.0)))
	var gain := (Weather.rain_mm_h + Weather.melt_mm_h) * dh / 1000.0 * float(Weather.val("eau.bassin_dfci.surface_captage_m2", 900.0))
	var loss: float = float(Weather.val("eau.bassin_dfci.evaporation_mm_h", 0.15)) * sun * dh / 1000.0 * terrain.basin_size * terrain.basin_size
	basin_level = clampf(basin_level + (gain - loss) / cap, 0.0, 1.0)
	_check_basin()
	_apply()


func _check_basin() -> void:
	var alert := float(Weather.val("eau.bassin_dfci.niveau_alerte", 0.25))
	if basin_level < alert and not _low_sent:
		_low_sent = true
		EventBus.log_msg("Bassin DFCI bas : %d %% de sa capacité" % int(basin_level * 100.0), "warn")
		EventBus.emit_event("basin_low", {"level_pct": int(basin_level * 100.0)})
	elif basin_level > alert + 0.05 and _low_sent:
		_low_sent = false
		EventBus.log_msg("Bassin DFCI rempli à %d %%" % int(basin_level * 100.0))
		EventBus.emit_event("basin_refilled", {"level_pct": int(basin_level * 100.0)})
	var empty: bool = not usable(BASIN) and ice[BASIN] < float(Weather.val("eau.gel.glace_bloquante_cm", 3.0))
	if empty and not _empty_sent:
		EventBus.log_msg("Bassin DFCI vide : les drones doivent puiser ailleurs", "warn")
		EventBus.emit_event("basin_empty", {"usable_points": usable_count()})
	_empty_sent = empty


## Glace sur les matériaux de l'eau, niveau du bassin, jets des fontaines.
func _apply() -> void:
	var full := maxf(0.1, float(Weather.val("eau.gel.couverture_complete_cm", 2.0)))
	var mats := [terrain.lake_material, terrain.basin_material, terrain.pond_materials[0] if terrain.pond_materials.size() > 0 else null,
		terrain.pond_materials[1] if terrain.pond_materials.size() > 1 else null, terrain.fountain_material]
	for k in mats.size():
		if mats[k]:
			(mats[k] as ShaderMaterial).set_shader_parameter("ice", clampf(ice[k] / full, 0.0, 1.0))
	terrain.set_basin_level(basin_level)
	var jets_on: bool = ice[FOUNTAINS] <= 0.0 and Weather.temperature > 0.5
	for j in get_tree().get_nodes_in_group("fountain_jets"):
		(j as CPUParticles3D).emitting = jets_on


func usable_count() -> int:
	var n := 0
	for i in 4:
		if usable(i):
			n += 1
	return n


func state() -> Dictionary:
	return {
		"lake_ice_cm": snappedf(ice[LAKE], 0.1),
		"basin_ice_cm": snappedf(ice[BASIN], 0.1),
		"basin_level_pct": int(basin_level * 100.0),
		"usable_water_points": usable_count(),
	}
