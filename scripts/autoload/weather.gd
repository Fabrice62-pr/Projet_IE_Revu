extends Node
## Environnement : horloge (jour/nuit), soleil et lune, température, humidité de l'air,
## rafales, intensité des précipitations, neige au sol, surfaces mouillées, foudre et
## risque feu. Les paramètres viennent du catalogue des états, data/world_states.json
## (relu à chaque nouvelle simulation, voir GameState.reset_runtime).
##
## Le temps est compressé : 1 h simulée = minutes_per_hour minutes de simulation.
## Les autres systèmes convertissent leur pas de temps avec to_hours().
##
## Lot 2 : état des routes (adhérence, verglas), boue des pistes forestières, visibilité,
## et conditions de vol des drones (rafales, orage, givrage) par type de drone.

signal lightning(pos: Vector3)

const PATH := "res://data/world_states.json"
const USER_PATH := "user://world_states.json"
const KINDS := ["bruine", "pluie", "averse", "orage"]
const DANGER_NAMES := ["faible", "modéré", "sévère", "très sévère", "exceptionnel"]

var db: Dictionary = {}

# horloge et astres
var hour := 10.0                # heure solaire (0..24)
var day := 1
var minutes_per_hour := 1.0
var sun_dir := Vector3.UP       # direction VERS le soleil
var moon_dir := Vector3.DOWN
var sun_elevation := 45.0       # degrés au-dessus de l'horizon
var daylight := 1.0             # 0 = nuit noire, 1 = plein jour
var night := 0.0                # 0..1 : éclairage public, fenêtres, phares
var moon_light := 1.0           # éclairement de la lune selon sa phase
var window_occupancy := 0.0     # fraction des fenêtres allumées

# air
var temperature := 20.0         # °C
var temp_offset := 0.0          # réglage utilisateur (canicule, vague de froid)
var humidity := 50.0            # % (humidité relative)
var gust := 0.0                 # vitesse instantanée du vent (moyenne + rafale), m/s

# précipitations et surfaces
var precip_kind := "pluie"      # intensité utilisée par la pluie / la neige en cours
var rain_mm_h := 0.0            # pluie effective (montée et décrue progressives)
var snow_cm_h := 0.0
var melt_mm_h := 0.0            # eau de fonte de la neige
var snow_depth := 0.0           # cm de neige au sol
var cloud := 0.0                # couverture nuageuse 0..1
var ground_water := 0.0         # 0..1 : sol, routes, toits mouillés
var leaf_water := 0.0           # 0..1 : feuillage mouillé
var bark_water := 0.0           # 0..1 : troncs mouillés

# risque feu (humidité moyenne des combustibles fournie par la forêt)
var fuel_moisture := 0.1
var fire_danger := 0

# routes et pistes
var road_ice := 0.0             # 0..1 : chaussée verglacée
var track_mud := 0.0            # 0..1 : boue des pistes forestières (terre)
var road_state := "sèche"
var track_state := "praticable"

# conditions de vol (par type de drone) : raison de l'interdiction, "" = vol autorisé
var flight_block := {"surveillance": "", "action": ""}
var _calm_h := {"surveillance": 0.0, "action": 0.0}
var _danger_t := 0.0
var _was_night := false
var _ready_done := false


func _ready() -> void:
	reset()
	_ready_done = true


## Nouvelle simulation : catalogue relu, horloge à l'heure de départ, environnement intact.
func reset() -> void:
	var path := USER_PATH if FileAccess.file_exists(USER_PATH) else PATH
	var parsed = JSON.parse_string(FileAccess.get_file_as_string(path)) if FileAccess.file_exists(path) else null
	if typeof(parsed) == TYPE_DICTIONARY:
		db = parsed
	else:
		push_warning("Catalogue des états invalide ou absent : " + path)
		db = {}
	hour = float(val("horloge.heure_depart", 10.0))
	day = 1
	minutes_per_hour = maxf(0.05, float(val("horloge.minutes_reelles_par_heure", 1.0)))
	temp_offset = 0.0
	precip_kind = str(val("precipitations.intensite_par_defaut", "pluie"))
	rain_mm_h = 0.0
	snow_cm_h = 0.0
	melt_mm_h = 0.0
	snow_depth = 0.0
	cloud = 0.0
	ground_water = 0.0
	leaf_water = 0.0
	bark_water = 0.0
	fuel_moisture = float(val("combustible.humidite_initiale.litiere", 0.1))
	road_ice = 0.0
	track_mud = 0.0
	road_state = "sèche"
	track_state = "praticable"
	flight_block = {"surveillance": "", "action": ""}
	_calm_h = {"surveillance": 0.0, "action": 0.0}
	_update_astro()
	temperature = _target_temperature()
	humidity = _target_humidity()
	gust = GameState.wind_speed
	_was_night = night > 0.5
	fire_danger = _compute_danger(-1)


## Valeur du catalogue par chemin pointé : val("combustible.classes.herbe.max", 0.8).
func val(path: String, default_value = null):
	var cur = db
	for part in path.split("."):
		if typeof(cur) == TYPE_DICTIONARY and cur.has(part):
			cur = cur[part]
		else:
			return default_value
	return cur


## Durée simulée (h) correspondant à dt secondes de simulation.
func to_hours(dt: float) -> float:
	return dt / (60.0 * minutes_per_hour)


func kind_info(kind: String = "") -> Dictionary:
	var k := kind if kind != "" else precip_kind
	var d = val("precipitations.intensites." + k, {})
	return d if typeof(d) == TYPE_DICTIONARY else {}


func kind_name(kind: String = "") -> String:
	return str(kind_info(kind).get("nom", kind if kind != "" else precip_kind))


func danger_name() -> String:
	return DANGER_NAMES[clampi(fire_danger, 0, DANGER_NAMES.size() - 1)]


func is_night() -> bool:
	return night > 0.5


func clock_text() -> String:
	var m := int(floor(hour * 60.0)) % (24 * 60)
	return "%02d:%02d" % [int(m / 60.0), m % 60]


func snow_cover() -> float:
	return clampf(snow_depth / maxf(0.1, float(val("surfaces.neige.couverture_complete_cm", 4.0))), 0.0, 1.0)


# ------------------------------------------------------------ réglages

func set_time(h: float) -> void:
	hour = fposmod(h, 24.0)
	_update_astro()
	EventBus.emit_event("time_set", {"hour": snappedf(hour, 0.01)})


func set_minutes_per_hour(m: float) -> void:
	minutes_per_hour = clampf(m, 0.05, 60.0)


func set_temp_offset(c: float) -> void:
	temp_offset = clampf(c, -25.0, 25.0)


func set_precip_kind(kind: String) -> void:
	if kind in KINDS:
		precip_kind = kind
	else:
		EventBus.log_msg("Intensité de précipitation inconnue : « %s » (bruine, pluie, averse, orage)" % kind, "warn")


# ------------------------------------------------------------ évolution

func _process(delta: float) -> void:
	if delta <= 0.0:
		return
	var dh := to_hours(minf(delta, 0.5))
	hour += dh
	if hour >= 24.0:
		hour -= 24.0
		day += 1
	_update_astro()
	_update_wind()
	_update_precipitation(dh)
	_update_air(dh)
	_update_surfaces(dh)
	_update_roads(dh)
	_update_flight(dh)
	_update_lightning(dh)
	_danger_t -= delta
	if _danger_t <= 0.0:
		_danger_t = 2.0
		var lvl := _compute_danger(fire_danger)
		if lvl != fire_danger:
			fire_danger = lvl
			EventBus.emit_event("fire_danger_changed", {"level": lvl, "name": danger_name(),
				"fuel_moisture": snappedf(fuel_moisture * 100.0, 0.1)})
	var n := is_night()
	if n != _was_night:
		_was_night = n
		EventBus.emit_event("nightfall" if n else "daybreak", {"hour": snappedf(hour, 0.01), "day": day})


## Soleil et lune (heure solaire, latitude et jour de l'année du catalogue).
func _update_astro() -> void:
	var lat := deg_to_rad(float(val("horloge.latitude_deg", 33.6)))
	var n := float(val("horloge.jour_de_l_annee", 200))
	var decl := deg_to_rad(23.44 * sin(TAU * (284.0 + n) / 365.0))
	var h_angle := deg_to_rad(15.0 * (hour - 12.0))
	sun_dir = _sky_dir(lat, decl, h_angle)
	sun_elevation = rad_to_deg(asin(clampf(sun_dir.y, -1.0, 1.0)))
	# lune : décalée du soleil selon sa phase (0,5 = pleine lune, à l'opposé du soleil)
	var phase := float(val("horloge.phase_lune", 0.5))
	moon_dir = _sky_dir(lat, decl * cos(TAU * phase), h_angle + TAU * phase)
	moon_light = 0.5 * (1.0 - cos(TAU * phase))
	daylight = smoothstep(-6.0, 10.0, sun_elevation)
	var thr := float(val("nuit.seuil_soleil_deg", 3.0))
	night = 1.0 - smoothstep(thr - 2.5, thr + 2.5, sun_elevation)
	window_occupancy = hour_table("nuit.occupation_fenetres", hour, 0.4) * night


## Direction d'un astre (x = Est, z = Sud, y = haut).
func _sky_dir(lat: float, decl: float, h_angle: float) -> Vector3:
	var up := sin(lat) * sin(decl) + cos(lat) * cos(decl) * cos(h_angle)
	var east := -cos(decl) * sin(h_angle)
	var north := sin(decl) * cos(lat) - cos(decl) * sin(lat) * cos(h_angle)
	return Vector3(east, up, -north).normalized()


## Valeur d'une table horaire du catalogue ({"heure": valeur}), interpolée et cyclique sur 24 h.
func hour_table(path: String, h: float, default_value: float) -> float:
	var table = val(path, {})
	if typeof(table) != TYPE_DICTIONARY or table.is_empty():
		return default_value
	var keys: Array = []
	for k in table:
		keys.append(float(k))
	keys.sort()
	# interpolation circulaire entre les deux heures encadrantes
	for i in keys.size():
		var a: float = keys[i]
		var b: float = keys[(i + 1) % keys.size()]
		var span := fposmod(b - a, 24.0)
		var since := fposmod(h - a, 24.0)
		if since <= span:
			var va := float(table[_key(table, a)])
			var vb := float(table[_key(table, b)])
			return lerpf(va, vb, since / maxf(span, 0.001))
	return default_value


func _key(table: Dictionary, v: float) -> String:
	for k in table:
		if is_equal_approx(float(k), v):
			return k
	return str(int(v))


## Rafales : variation lente et irrégulière autour du vent moyen.
func _update_wind() -> void:
	var t := GameState.sim_time / maxf(1.0, float(val("vent.periode_rafale_s", 8.0)))
	var n := sin(t * 2.1) * 0.5 + sin(t * 3.7 + 1.3) * 0.3 + sin(t * 0.83 + 4.1) * 0.2   # -1..1
	gust = GameState.wind_speed * (1.0 + float(val("vent.rafales", 0.35)) * clampf(n * 0.8 + 0.25, -0.4, 1.0))


func _update_precipitation(dh: float) -> void:
	var info := kind_info()
	var target_rain := float(info.get("mm_h", 4.0)) if GameState.raining else 0.0
	var target_snow := float(info.get("neige_cm_h", 2.0)) if GameState.snowing else 0.0
	# l'averse s'installe et se calme en quelques minutes simulées
	var k := 1.0 - exp(-dh / 0.08)
	rain_mm_h = lerpf(rain_mm_h, target_rain, k)
	snow_cm_h = lerpf(snow_cm_h, target_snow, k)
	if rain_mm_h < 0.01 and not GameState.raining:
		rain_mm_h = 0.0
	if snow_cm_h < 0.01 and not GameState.snowing:
		snow_cm_h = 0.0
	var precip := GameState.raining or GameState.snowing
	var target_cloud := float(info.get("nuages", 0.95)) if precip else 0.0
	cloud = lerpf(cloud, target_cloud, 1.0 - exp(-dh / (0.15 if precip else 0.5)))


func _target_temperature() -> float:
	var tmin := float(val("temperature.min_c", 14.0))
	var tmax := float(val("temperature.max_c", 29.0))
	var hmin := float(val("temperature.heure_min", 6.0))
	var hmax := float(val("temperature.heure_max", 15.0))
	var f := 0.0
	if hour >= hmin and hour <= hmax:
		f = 0.5 - 0.5 * cos(PI * (hour - hmin) / maxf(hmax - hmin, 0.1))
	else:
		var span := 24.0 - (hmax - hmin)
		f = 0.5 + 0.5 * cos(PI * fposmod(hour - hmax, 24.0) / maxf(span, 0.1))
	var amp := lerpf(1.0, float(val("temperature.amplitude_sous_nuages", 0.4)), cloud)
	var t := (tmin + tmax) * 0.5 + (f - 0.5) * (tmax - tmin) * amp
	t -= float(val("temperature.baisse_pluie_c", 3.0)) * clampf(rain_mm_h / 4.0, 0.0, 1.0)
	t += temp_offset
	if GameState.snowing:
		t = minf(t, float(val("temperature.neige_max_c", 0.0)) - 1.5)
	elif snow_depth > 0.5:
		t -= 1.5 * snow_cover()   # la neige au sol refroidit l'air
	return t


## Humidité relative (formule de Magnus) à partir du point de rosée.
func _rh(t: float, td: float) -> float:
	return clampf(100.0 * exp(17.625 * td / (243.04 + td)) / exp(17.625 * t / (243.04 + t)), 5.0, 100.0)


func _target_humidity() -> float:
	var rh := _rh(temperature, minf(float(val("humidite_air.point_de_rosee_c", 8.0)), temperature))
	var precip := clampf(rain_mm_h / 1.0 + snow_cm_h / 0.5, 0.0, 1.0)
	rh = lerpf(rh, float(val("humidite_air.sous_precipitation_pct", 96.0)), precip)
	rh += (100.0 - rh) * 0.35 * ground_water   # évaporation du sol mouillé
	return clampf(rh, 5.0, 100.0)


func _update_air(dh: float) -> void:
	var inertia := float(val("temperature.inertie_h", 0.8))
	if GameState.snowing:
		inertia = minf(inertia, 0.1)   # la masse d'air froid qui apporte la neige s'installe vite
	temperature = lerpf(temperature, _target_temperature(), 1.0 - exp(-dh / maxf(inertia, 0.01)))
	humidity = lerpf(humidity, _target_humidity(), 1.0 - exp(-dh / maxf(float(val("humidite_air.inertie_h", 0.6)), 0.01)))


## Facteur de séchage : soleil, vent, chaleur et air sec accélèrent ; nuit et brouillard ralentissent.
func drying_factor() -> float:
	var sun := 0.3 + 0.7 * daylight * (1.0 - cloud)
	var wind := 1.0 + 0.04 * gust
	var heat := clampf(1.0 + (temperature - 20.0) * 0.03, 0.4, 1.8)
	var dry_air := clampf((100.0 - humidity) / 50.0, 0.1, 1.6)
	return sun * wind * heat * dry_air


func _update_surfaces(dh: float) -> void:
	var mm := rain_mm_h * dh
	# neige : accumulation, puis fonte selon la température, le soleil et la pluie
	snow_depth += snow_cm_h * dh
	melt_mm_h = 0.0
	if snow_depth > 0.0 and temperature > 0.0:
		var melt_cm_h := float(val("surfaces.neige.fonte_cm_h_par_degre", 0.6)) * temperature \
			+ float(val("surfaces.neige.fonte_soleil_cm_h", 0.8)) * daylight * (1.0 - cloud) + rain_mm_h * 0.1
		var melted := minf(snow_depth, melt_cm_h * dh)
		snow_depth -= melted
		melt_mm_h = melted * float(val("surfaces.neige.eau_mm_par_cm", 1.0)) / maxf(dh, 1e-6)
	var water := mm + melt_mm_h * dh
	var dry := drying_factor() * dh
	ground_water = _wet(ground_water, water, "sol", dry)
	leaf_water = _wet(leaf_water, mm, "feuillage", dry)
	bark_water = _wet(bark_water, mm, "ecorce", dry)


func _wet(v: float, mm: float, surface: String, dry: float) -> float:
	var full := maxf(0.01, float(val("surfaces.%s.eau_pour_mouille_mm" % surface, 1.0)))
	var dry_h := maxf(0.01, float(val("surfaces.%s.sechage_h" % surface, 2.0)))
	v += mm / full
	if mm <= 0.0:
		v -= dry / dry_h
	return clampf(v, 0.0, 1.0)


## Foudre pendant un orage : impacts au hasard, de préférence sur la forêt (relief élevé).
func _update_lightning(dh: float) -> void:
	if not GameState.raining or GameState.terrain == null:
		return
	var rate := float(kind_info().get("foudre_par_h", 0.0)) * clampf(rain_mm_h / maxf(float(kind_info().get("mm_h", 1.0)), 0.01), 0.0, 1.0)
	if rate <= 0.0 or randf() >= rate * dh:
		return
	var t: Node3D = GameState.terrain
	var p := Vector2.ZERO
	if randf() < float(val("feu.foudre.part_en_foret", 0.5)):
		var fr: Rect2 = t.forest_rect
		p = Vector2(randf_range(fr.position.x, fr.end.x), randf_range(fr.position.y, fr.end.y))
	else:
		var half: float = t.SIZE * 0.5
		p = Vector2(randf_range(-half, half), randf_range(-half, half))
	var pos := Vector3(p.x, t.height_at(p.x, p.y), p.y)
	lightning.emit(pos)
	EventBus.emit_event("lightning_strike", {"position": [snappedf(pos.x, 0.1), snappedf(pos.y, 0.1), snappedf(pos.z, 0.1)]})


## Indice de risque feu (0 faible .. 4 exceptionnel) : sécheresse des combustibles, vent,
## chaleur et air sec. Hystérésis de 8 % autour des seuils : le niveau ne bascule pas au
## gré de chaque rafale.
func _compute_danger(current: int) -> int:
	var mx := float(val("combustible.seuil_extinction", 0.3))
	var dryness := clampf(1.0 - fuel_moisture / mx, 0.0, 1.0)
	if snow_depth > 0.5:
		dryness = 0.0
	var idx := dryness * (1.0 + gust / 12.0) * (1.0 + maxf(temperature - 20.0, 0.0) / 25.0) \
		* (1.0 + maxf(40.0 - humidity, 0.0) / 60.0)
	var limits := [0.3, 0.7, 1.2, 1.8]
	var lvl := 0
	for l in limits:
		if idx >= l:
			lvl += 1
	if current >= 0 and lvl != current:
		# on ne change de niveau qu'une fois le seuil franchi nettement
		var edge: float = limits[mini(lvl, current)]
		if absf(idx - edge) < edge * 0.08:
			return current
	return lvl


# ------------------------------------------------------------ routes et pistes

## Verglas (chaussée mouillée qui gèle) et boue des pistes ; états annoncés aux règles.
func _update_roads(dh: float) -> void:
	var tmax := float(val("routes.verglas.temp_max_c", 0.5))
	if temperature <= tmax and (ground_water > 0.15 or (GameState.raining and rain_mm_h > 0.1)):
		road_ice = minf(1.0, road_ice + dh / maxf(float(val("routes.verglas.formation_h", 0.4)), 0.01) * maxf(ground_water, 0.3))
	elif temperature > tmax:
		road_ice = maxf(0.0, road_ice - dh / maxf(float(val("routes.verglas.fonte_h", 0.5)), 0.01))
	# boue : les fortes pluies et la fonte détrempent la terre, qui sèche lentement (pas sous la neige)
	var water := (rain_mm_h + melt_mm_h) * dh
	track_mud = minf(1.0, track_mud + water * float(val("routes.boue.eau_par_mm", 0.04)))
	if water <= 0.0 and snow_depth < 0.5:
		track_mud = maxf(0.0, track_mud - drying_factor() * dh / maxf(float(val("routes.boue.sechage_h", 14.0)), 0.01))
	var rs := "sèche"
	if road_ice > 0.3:
		rs = "verglacée"
	elif snow_cover() > 0.3:
		rs = "enneigée"
	elif ground_water > 0.2:
		rs = "mouillée"
	if rs != road_state:
		road_state = rs
		EventBus.emit_event("road_state_changed", {"state": rs, "grip": snappedf(road_grip(), 0.01)})
		if rs == "verglacée":
			EventBus.emit_event("road_icy", {"grip": snappedf(road_grip(), 0.01), "temperature": snappedf(temperature, 0.1)})
	var ts := "praticable"
	if track_mud >= float(val("routes.boue.tres_boueuse", 0.65)):
		ts = "très boueuse"
	elif track_mud >= float(val("routes.boue.boueuse", 0.3)):
		ts = "boueuse"
	if ts != track_state:
		track_state = ts
		EventBus.emit_event("tracks_muddy", {"state": ts, "mud": snappedf(track_mud, 0.01)})


## Coefficient d'adhérence de la chaussée (sec 0,8 … verglas 0,1).
func road_grip() -> float:
	var dry := float(val("routes.adherence.sec", 0.8))
	var g := lerpf(dry, float(val("routes.adherence.mouille", 0.5)), clampf(ground_water * 1.5, 0.0, 1.0))
	g = lerpf(g, minf(g, float(val("routes.adherence.neige", 0.25))), snow_cover())
	return lerpf(g, float(val("routes.adherence.verglas", 0.1)), road_ice)


## Brume : air saturé, surtout au petit matin et la nuit.
func mist() -> float:
	return clampf((humidity - 90.0) / 10.0, 0.0, 1.0) * (1.0 - daylight * 0.6)


## Visibilité pour la conduite (1 = parfaite) : pluie forte, neige, brume, nuit sur les pistes.
func visibility(paved := true) -> float:
	var v := 1.0
	if GameState.raining and precip_kind in ["averse", "orage"]:
		v = minf(v, float(val("routes.visibilite." + precip_kind, 0.8)))
	if GameState.snowing:
		v = minf(v, float(val("routes.visibilite.neige", 0.7)))
	v = minf(v, lerpf(1.0, float(val("routes.visibilite.brume", 0.8)), mist()))
	if not paved:
		v *= lerpf(1.0, float(val("routes.visibilite.nuit_pistes", 0.8)), night)
	return v


## Facteur de vitesse d'un véhicule sur un tronçon (kind) : adhérence (même distance de
## freinage), visibilité, et pour les pistes en terre boue et neige. tough = 4x4 tout-terrain.
func speed_factor(kind: String, tough := false) -> float:
	var paved: bool = not (kind in ["track", "exit", "field", "offroad", "ring"])
	var f := 1.0
	if paved:
		f = sqrt(clampf(road_grip() / float(val("routes.adherence.sec", 0.8)), 0.1, 1.0))
	else:
		f = 1.0 - track_mud * float(val("routes.boue.ralentissement_4x4" if tough else "routes.boue.ralentissement_route", 0.6))
		f *= lerpf(1.0, 0.65 if tough else 0.5, snow_cover())
	return clampf(f * visibility(paved), 0.2, 1.0)


func tracks_impassable() -> bool:
	return track_state == "très boueuse"


# ------------------------------------------------------------ conditions de vol des drones

## Interdictions de vol par type de drone : rafales au-delà de la limite, orage, givrage.
## Reprise après un délai de rafales nettement sous la limite.
func _update_flight(dh: float) -> void:
	for role in flight_block:
		var limit := float(val("drones.limites_rafales_ms." + role, 10.0 if role == "surveillance" else 15.0))
		var why := ""
		if bool(val("drones.orage_interdit", true)) and GameState.raining and precip_kind == "orage" and rain_mm_h > 1.0:
			why = "orage (foudre)"
		elif icing():
			why = "givrage (%.1f °C, air saturé)" % temperature
		elif gust > limit:
			why = "rafales %.0f m/s > %.0f m/s" % [gust, limit]
		var cur: String = flight_block[role]
		if why != "":
			_calm_h[role] = 0.0
			if cur == "":
				flight_block[role] = why
				EventBus.log_msg("Vol interdit aux drones de %s : %s" % [role, why], "warn")
				EventBus.emit_event("flight_restricted", {"role": role, "reason": why, "wind_gust": snappedf(gust, 0.1)})
			else:
				flight_block[role] = why
		elif cur != "":
			# reprise : rafales sous limite x reprise pendant le délai (pas de yo-yo à chaque rafale)
			if gust < limit * float(val("drones.reprise_sous_limite", 0.85)):
				_calm_h[role] += dh
			else:
				_calm_h[role] = 0.0
			if _calm_h[role] >= float(val("drones.reprise_delai_h", 0.3)):
				flight_block[role] = ""
				EventBus.log_msg("Vol de nouveau autorisé aux drones de %s" % role, "info")
				EventBus.emit_event("flight_allowed", {"role": role, "wind_gust": snappedf(gust, 0.1)})


## Givrage des hélices : eau surfondue (pluie, bruine, brume) entre -10 et +2 °C.
func icing() -> bool:
	var tmin := float(val("drones.givrage.temp_min_c", -10.0))
	var tmax := float(val("drones.givrage.temp_max_c", 2.0))
	var wet_air := (GameState.raining and rain_mm_h > 0.05) or humidity >= float(val("drones.givrage.humidite_min_pct", 97.0))
	return temperature >= tmin and temperature <= tmax and wet_air


func flight_reason(role: String) -> String:
	return str(flight_block.get(role, ""))


## Surconsommation de la batterie d'un drone : vent (puissance pour tenir la position / avancer
## contre le vent) et température (capacité réduite par le froid, et un peu par la chaleur).
func battery_factor() -> float:
	var ref := float(val("drones.batterie.vent_reference_ms", 15.0))
	var wind_f := 1.0 + float(val("drones.batterie.surconsommation_vent", 0.9)) * pow(gust / maxf(ref, 0.1), 2.0)
	var cap := 1.0 - float(val("drones.batterie.perte_par_degre_froid", 0.012)) * maxf(0.0, float(val("drones.batterie.temp_reference_c", 15.0)) - temperature)
	cap -= float(val("drones.batterie.perte_par_degre_chaud", 0.01)) * maxf(0.0, temperature - float(val("drones.batterie.temp_chaude_c", 35.0)))
	return wind_f / clampf(cap, float(val("drones.batterie.capacite_min", 0.55)), 1.0)


## Portée relative des capteurs d'un drone : pluie, neige, brume ; la nuit, la caméra thermique
## voit toujours le feu mais repère moins bien les personnes.
func sensor_factor(target: String) -> float:
	var f := 1.0
	if GameState.raining and rain_mm_h > 0.05:
		f = minf(f, float(val("drones.capteurs." + precip_kind, 0.75)))
	if GameState.snowing:
		f = minf(f, float(val("drones.capteurs.neige", 0.55)))
	f = minf(f, lerpf(1.0, float(val("drones.capteurs.brume", 0.7)), mist()))
	f *= lerpf(1.0, float(val("drones.capteurs.nuit_feu" if target == "feu" else "drones.capteurs.nuit_personnes", 1.0)), night)
	return f


# ------------------------------------------------------------ personnes (lot 3)

## Allure d'un piéton selon le sol : prudent sur la chaussée glissante (ville), ralenti par la
## boue et la neige ailleurs.
func walk_factor(x: float, z: float) -> float:
	var lo := float(val("personnes.allure_glissant_min", 0.6))
	var t: Node3D = GameState.terrain
	if t and t.city_rect.has_point(Vector2(x, z)):
		return clampf(sqrt(road_grip() / float(val("routes.adherence.sec", 0.8))), lo, 1.0)
	return clampf((1.0 - 0.35 * track_mud) * (1.0 - 0.3 * snow_cover()), lo, 1.0)


## Facteur météo de présence dehors (piétons, visiteurs) : table « pluie, averse… » du catalogue.
func _weather_presence(path: String) -> float:
	var f := 1.0
	if GameState.raining and rain_mm_h > 0.05:
		f = minf(f, float(val(path + "." + precip_kind, 0.5)))
	if GameState.snowing:
		f = minf(f, float(val(path + ".neige", 0.45)))
	return f


## Fraction des piétons de la ville dehors (heure et météo).
func pedestrian_presence() -> float:
	return hour_table("personnes.pietons_presence", hour, 1.0) * _weather_presence("personnes.pietons_meteo")


## Affluence relative des parcs de loisirs (heure, pluie, vent, chaleur, froid).
func park_affluence() -> float:
	var f := hour_table("visiteurs_parc.affluence", hour, 0.0) * _weather_presence("visiteurs_parc.meteo")
	if gust > float(val("visiteurs_parc.meteo.vent_fort_ms", 12.0)):
		f *= float(val("visiteurs_parc.meteo.vent_fort", 0.3))
	if temperature > float(val("visiteurs_parc.meteo.chaleur_c", 34.0)):
		f *= float(val("visiteurs_parc.meteo.chaleur", 0.6))
	if temperature < float(val("visiteurs_parc.meteo.froid_c", 6.0)):
		f *= float(val("visiteurs_parc.meteo.froid", 0.35))
	return f


## Résumé pour les règles (world.xxx) et le pont externe.
func state() -> Dictionary:
	return {
		"hour": snappedf(hour, 0.01),
		"day": day,
		"clock": clock_text(),
		"is_night": is_night(),
		"sun_elevation": snappedf(sun_elevation, 0.1),
		"temperature": snappedf(temperature, 0.1),
		"humidity": snappedf(humidity, 0.1),
		"wind_gust": snappedf(gust, 0.1),
		"precipitation": precip_kind if (GameState.raining or GameState.snowing) else "aucune",
		"rain_mm_h": snappedf(rain_mm_h, 0.1),
		"snow_depth_cm": snappedf(snow_depth, 0.1),
		"ground_wetness": snappedf(ground_water, 0.01),
		"fuel_moisture": snappedf(fuel_moisture * 100.0, 0.1),
		"fire_danger": fire_danger,
		"fire_danger_name": danger_name(),
		"road_state": road_state,
		"road_grip": snappedf(road_grip(), 0.01),
		"track_state": track_state,
		"track_mud": snappedf(track_mud, 0.01),
		"visibility": snappedf(visibility(), 0.01),
		"flight_allowed_surveillance": flight_block["surveillance"] == "",
		"flight_allowed_action": flight_block["action"] == "",
		"flight_reason_surveillance": flight_block["surveillance"],
		"flight_reason_action": flight_block["action"],
	}
