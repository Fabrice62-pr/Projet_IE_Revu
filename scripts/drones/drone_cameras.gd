extends Node
## Caméras embarquées des drones : une caméra par drone, rendue À LA DEMANDE dans un
## SubViewport, image relue sur le GPU sans bloquer le rendu (lecture asynchrone), compressée
## en JPEG dans un fil de travail, puis envoyée au poste de commandement (external_bridge.gd).
##
## Cadence (data/config.json -> "cameras") :
##   - drone regardé dans le dashboard : 640×360, focus_fps images/s ;
##   - arrière-plan (au moins un dashboard ouvert) : chaque drone EN VOL, 320×180, 1 image/s ;
##   - au plus max_per_frame caméras rendues par image du jeu (à tour de rôle).
## Rendu allégé : pas de SDFGI / SSIL / SSR / SSAO / brouillard volumétrique / MSAA, pas d'ombres
## des lampes ; ciel, brouillard et lumière suivent l'atmosphère de la scène principale.
##
## Caméra thermique simulée (mode « thermique », ou « auto » la nuit) : la scène est rendue
## très sombre et en niveaux de gris, puis colorée en fausses couleurs (palette « fer chaud ») ;
## les personnes, les moteurs, le feu et les lampes portent des signatures de chaleur (couche
## THERMAL, voir render/render_layers.gd) et ressortent en clair ; la fumée devient transparente.
## Nacelle : « avant » (-10°), « oblique » (-45°, défaut) ou « verticale » (-90°).

const Layers := preload("res://scripts/render/render_layers.gd")
const VisionSim := preload("res://scripts/drones/vision_sim.gd")
const PITCH := {"avant": -10.0, "oblique": -45.0, "verticale": -90.0}
const MODES := ["auto", "visible", "thermique"]
const SYNC_ENV := ["fog_density", "fog_light_color", "fog_light_energy", "fog_sun_scatter", "fog_sky_affect",
	"tonemap_exposure", "tonemap_mode", "tonemap_white", "ambient_light_sky_contribution", "ambient_light_energy",
	"ambient_light_color", "ambient_light_source", "background_energy_multiplier", "sky", "sky_rotation", "background_mode"]

var focus_size := Vector2i(640, 360)
var bg_size := Vector2i(320, 180)
var focus_fps := 8.0
var bg_fps := 1.0
var max_per_frame := 2
var quality_focus := 0.72
var quality_bg := 0.6

var enabled := true
var bridge: Node = null
var rigs := {}                  # drone_id -> {drone, index, vp, cam, pitch, mode, due, busy, sent, fps, size, gpu_ms}
var focus: Array = []           # drones regardés (envoyé par le serveur)
var background := false         # au moins un dashboard ouvert : vignettes de tous les drones en vol
var pending: Array = []         # caméras rendues cette image, à relire après le dessin
var rd: RenderingDevice = null
var env_visible: Environment
var env_thermal: Environment
var main_env: Environment
var heat_mat := {}              # niveau de chaleur -> matériau
var fire_mm: MultiMeshInstance3D
var vision = null              # vision simulée (lot E1) : détections + vérité terrain de chaque image
var geo_errs: Array = []        # auto-contrôle : écart (m) entre la géolocalisation d'une boîte exacte et la vraie position
var heat_actors := 0           # personnes et véhicules portant une signature de chaleur
var fire_t := 0.0
var stat_ms := 0
var tasks: Array = []           # identifiants des tâches de compression JPEG en cours
var renders := 0
var renders_per_s := 0.0
var gpu_sum := 0.0
var gpu_n := 0
var gpu_avg := 0.0


func _ready() -> void:
	var c = GameState.cfg("cameras", {})
	if typeof(c) == TYPE_DICTIONARY:
		focus_fps = float(c.get("focus_fps", focus_fps))
		bg_fps = float(c.get("background_fps", bg_fps))
		max_per_frame = int(c.get("max_per_frame", max_per_frame))
		var fs = c.get("focus_size", [focus_size.x, focus_size.y])
		var bs = c.get("background_size", [bg_size.x, bg_size.y])
		focus_size = Vector2i(int(fs[0]), int(fs[1]))
		bg_size = Vector2i(int(bs[0]), int(bs[1]))
		quality_focus = float(c.get("jpeg_quality_focus", quality_focus))
		quality_bg = float(c.get("jpeg_quality_background", quality_bg))
	# sans affichage (--headless), rien n'est rendu : les caméras restent éteintes
	enabled = DisplayServer.get_name() != "headless" and bool(GameState.cfgv("cameras", "enabled", true))
	if not enabled:
		return
	rd = RenderingServer.get_rendering_device()
	RenderingServer.frame_post_draw.connect(_on_post_draw)
	get_tree().node_added.connect(_on_node_added)


## Appelé par main.gd une fois le monde construit.
func setup(bridge_node: Node) -> void:
	bridge = bridge_node
	if not enabled:
		return
	var we := get_tree().root.find_children("*", "WorldEnvironment", true, false)
	if not we.is_empty():
		main_env = (we[0] as WorldEnvironment).environment
	_build_environments()
	vision = VisionSim.new()
	RenderingServer.viewport_set_measure_render_time(get_viewport().get_viewport_rid(), true)
	# couches : étiquettes et aides jamais filmées, fumée, personnages, signatures de chaleur
	_tag_tree(get_tree().current_scene if get_tree().current_scene else get_parent())
	for i in GameState.drones.size():
		var d = GameState.drones[i]
		Layers.set_layers(d.body, Layers.drone_bit(i))
		for aid in [d.get("beam"), d.get("ring"), d.get("label")]:
			if aid is VisualInstance3D:
				(aid as VisualInstance3D).layers = Layers.AIDS
		_add_heat(d.body, SphereMesh.new(), Vector3(0, 0.3, 0), 0.55, 0.45)
		_make_rig(d, i)
	if GameState.fire and GameState.fire.get("smoke") is VisualInstance3D:
		(GameState.fire.smoke as VisualInstance3D).layers = Layers.SMOKE
	_build_fire_heat()


# ------------------------------------------------------------ environnements

func _build_environments() -> void:
	env_visible = main_env.duplicate(false) if main_env else Environment.new()
	env_visible.sdfgi_enabled = false
	env_visible.ssil_enabled = false
	env_visible.ssr_enabled = false
	env_visible.ssao_enabled = false
	env_visible.volumetric_fog_enabled = false
	env_thermal = Environment.new()
	env_thermal.background_mode = Environment.BG_COLOR
	env_thermal.background_color = Color(0, 0, 0)
	env_thermal.ambient_light_source = Environment.AMBIENT_SOURCE_COLOR
	env_thermal.ambient_light_color = Color(0.5, 0.5, 0.5)
	env_thermal.ambient_light_energy = 0.6
	env_thermal.tonemap_mode = Environment.TONE_MAPPER_LINEAR
	env_thermal.tonemap_exposure = 0.3
	env_thermal.glow_enabled = true
	env_thermal.glow_intensity = 0.35
	env_thermal.glow_bloom = 0.05
	env_thermal.adjustment_enabled = true
	env_thermal.adjustment_saturation = 0.0
	env_thermal.adjustment_contrast = 1.15
	# palette « fer chaud » : froid = noir/violet, chaud = orange/jaune/blanc
	var g := Gradient.new()
	g.offsets = PackedFloat32Array([0.0, 0.22, 0.45, 0.65, 0.85, 1.0])
	g.colors = PackedColorArray([Color(0.02, 0.0, 0.05), Color(0.22, 0.03, 0.42), Color(0.72, 0.08, 0.32),
		Color(0.96, 0.42, 0.06), Color(1.0, 0.82, 0.2), Color(1.0, 1.0, 0.92)])
	var gt := GradientTexture1D.new()
	gt.gradient = g
	gt.width = 256
	env_thermal.adjustment_color_correction = gt


func _sync_visible_env() -> void:
	if main_env == null:
		return
	for p in SYNC_ENV:
		env_visible.set(p, main_env.get(p))


func is_thermal(rig: Dictionary) -> bool:
	return rig["mode"] == "thermique" or (rig["mode"] == "auto" and Weather.is_night())


# ------------------------------------------------------------ signatures de chaleur

func _heat_material(level: float) -> StandardMaterial3D:
	if heat_mat.has(level):
		return heat_mat[level]
	var m := StandardMaterial3D.new()
	m.albedo_color = Color(0, 0, 0)
	m.roughness = 1.0
	m.metallic_specular = 0.0
	m.emission_enabled = true
	m.emission = Color(1, 1, 1)
	m.emission_energy_multiplier = 9.0 * level
	heat_mat[level] = m
	return m


func _add_heat(parent: Node3D, mesh: PrimitiveMesh, pos: Vector3, size: float, level: float, scale3 := Vector3.ONE) -> void:
	if parent == null:
		return
	if mesh is SphereMesh:
		(mesh as SphereMesh).radius = size
		(mesh as SphereMesh).height = size * 2.0
	var mi := MeshInstance3D.new()
	mi.mesh = mesh
	mi.material_override = _heat_material(level)
	mi.position = pos
	mi.scale = scale3
	mi.layers = Layers.THERMAL
	mi.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
	parent.add_child(mi)


func _on_node_added(n: Node) -> void:
	if n is Label3D:
		(n as Label3D).layers = Layers.AIDS
	elif n.get_script() != null and n is Node3D and ("outfit" in n or "hose_on" in n or ("crew" in n and "drone_id" in n)):
		if not n.is_node_ready():
			n.ready.connect(_tag_actor.bind(n), CONNECT_ONE_SHOT)


func _tag_tree(root: Node) -> void:
	if root == null:
		return
	for n in root.find_children("*", "Label3D", true, false):
		(n as Label3D).layers = Layers.AIDS
	for n in root.find_children("*", "Node3D", true, false):
		if n.get_script() != null and ("outfit" in n or "hose_on" in n or ("crew" in n and "drone_id" in n)):
			_tag_actor(n)


## Personnage : silhouette chaude (capsule) qui suit sa pose ; véhicule : moteur chaud.
func _tag_actor(n: Node) -> void:
	if not is_instance_valid(n) or n.has_meta("heat_tagged") or n in GameState.drones:
		return
	var body = n.get("body")
	if not (body is Node3D):
		return
	n.set_meta("heat_tagged", true)
	heat_actors += 1
	if "outfit" in n or "hose_on" in n:
		Layers.set_layers(body, Layers.PEOPLE)
		var cap := CapsuleMesh.new()
		cap.radius = 0.3
		cap.height = 1.8
		_add_heat(body, cap, Vector3(0, 0.9, 0), 0.0, 0.85)
	else:
		_add_heat(body, BoxMesh.new(), Vector3(0, 1.0, -1.9), 0.0, 0.6, Vector3(1.95, 0.95, 1.3))


## Foyers : une dalle très chaude par cellule de forêt en feu (mise à jour toutes les 0,5 s).
func _build_fire_heat() -> void:
	if GameState.fire == null:
		return
	fire_mm = MultiMeshInstance3D.new()
	var mm := MultiMesh.new()
	mm.transform_format = MultiMesh.TRANSFORM_3D
	var box := BoxMesh.new()
	box.size = Vector3(4.6, 18.0, 4.6)   # toute la hauteur des pins (jusqu'à ~16 m) : un feu de cimes se voit au-dessus de la canopée
	mm.mesh = box
	mm.instance_count = 0
	fire_mm.multimesh = mm
	fire_mm.material_override = _heat_material(1.0)
	fire_mm.layers = Layers.THERMAL
	fire_mm.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
	# boîte englobante fixe (toute la forêt) : sinon, calculée quand il n'y a encore aucun foyer,
	# elle reste vide et le moteur ne dessine jamais ces signatures (comme les flammes de forest.gd)
	var f = GameState.fire
	fire_mm.custom_aabb = AABB(Vector3(f.origin.x, -60, f.origin.y), Vector3(f.gw * f.CELL, 200, f.gh * f.CELL))
	add_child(fire_mm)


func _update_fire_heat() -> void:
	if fire_mm == null:
		return
	var cells: Array = GameState.fire.burning.keys()
	var mm := fire_mm.multimesh
	mm.instance_count = cells.size()
	for k in cells.size():
		var p: Vector3 = GameState.fire.cell_pos[cells[k]]
		mm.set_instance_transform(k, Transform3D(Basis.IDENTITY, p + Vector3(0, 8.5, 0)))


# ------------------------------------------------------------ caméras

func _make_rig(d: Node3D, index: int) -> void:
	var vp := SubViewport.new()
	vp.size = bg_size
	vp.render_target_update_mode = SubViewport.UPDATE_DISABLED
	vp.msaa_3d = Viewport.MSAA_DISABLED
	vp.screen_space_aa = Viewport.SCREEN_SPACE_AA_DISABLED
	vp.use_taa = false
	vp.positional_shadow_atlas_size = 0
	vp.mesh_lod_threshold = 4.0
	vp.name = "Cam_" + str(d.drone_id)
	add_child(vp)
	RenderingServer.viewport_set_measure_render_time(vp.get_viewport_rid(), true)
	var cam := Camera3D.new()
	cam.fov = 70.0
	cam.near = 0.3
	cam.far = 900.0    # au-delà, le brouillard masque le paysage : inutile de le rendre
	vp.add_child(cam)
	cam.current = true
	rigs[d.drone_id] = {"drone": d, "index": index, "vp": vp, "cam": cam, "pitch": "oblique", "mode": "auto",
		"due": 0, "busy": false, "sent": 0, "fps": 0.0, "size": bg_size, "gpu_ms": 0.0, "thermal": false}


func set_focus(drones: Array, bg: bool) -> void:
	focus = drones
	background = bg


func set_camera(drone_id: String, pitch: String, mode: String) -> void:
	if not rigs.has(drone_id):
		return
	var r: Dictionary = rigs[drone_id]
	if PITCH.has(pitch):
		r["pitch"] = pitch
	if mode in MODES:
		r["mode"] = mode
	r["due"] = 0   # nouvelle image tout de suite
	EventBus.log_msg("Caméra de %s : nacelle %s, mode %s" % [drone_id, r["pitch"], r["mode"]], "cmd")


func _in_flight(d) -> bool:
	return not (d.state in ["IDLE", "CHARGING", "STARTING"])


func _process(delta: float) -> void:
	if not enabled:
		return
	fire_t -= delta
	if fire_t <= 0.0 and fire_mm:
		fire_t = 0.5
		_update_fire_heat()
	var now := Time.get_ticks_msec()
	if now - stat_ms >= 1000:
		_stats_tick(now)
	# tâches de compression terminées : on les « attend » (libère leurs ressources, sans bloquer)
	for id in tasks.duplicate():
		if WorkerThreadPool.is_task_completed(id):
			WorkerThreadPool.wait_for_task_completion(id)
			tasks.erase(id)
	if bridge == null or not bridge.connected:
		return
	var due: Array = []
	for id in rigs:
		var r: Dictionary = rigs[id]
		if r["busy"] or not is_instance_valid(r["drone"]):
			continue
		var focused: bool = id in focus
		if not focused and not (background and _in_flight(r["drone"])):
			continue
		if now >= r["due"]:
			due.append(r)
	due.sort_custom(func(a, b): return a["due"] < b["due"])
	for k in mini(max_per_frame, due.size()):
		_render(due[k], due[k]["drone"].drone_id in focus, now)


func _render(r: Dictionary, focused: bool, now: int) -> void:
	var size: Vector2i = focus_size if focused else bg_size
	var vp: SubViewport = r["vp"]
	if vp.size != size:
		vp.size = size
	r["size"] = size
	# coût du rendu précédent de cette caméra (les mesures GPU arrivent avec une image de retard)
	var vrid := vp.get_viewport_rid()
	var g := RenderingServer.viewport_get_measured_render_time_gpu(vrid)
	if g > 0.0:
		r["gpu_ms"] = g
		gpu_sum += g
		gpu_n += 1
	r["cpu_ms"] = RenderingServer.viewport_get_measured_render_time_cpu(vrid)
	# échéance suivante calée sur la précédente (pas de dérive), sans rattrapage en rafale
	var period := int(1000.0 / (focus_fps if focused else bg_fps))
	r["due"] = maxi(r["due"] + period, now + period / 2)
	r["busy"] = true
	r["focused"] = focused
	var d: Node3D = r["drone"]
	var cam: Camera3D = r["cam"]
	var yaw: float = d.rotation.y
	var basis := Basis(Vector3.UP, yaw) * Basis(Vector3.RIGHT, deg_to_rad(PITCH[r["pitch"]]))
	cam.global_transform = Transform3D(basis, d.global_position + Vector3(0, -0.35, 0) + Basis(Vector3.UP, yaw) * Vector3(0, 0, -0.6))
	var thermal := is_thermal(r)
	r["thermal"] = thermal
	if thermal:
		cam.environment = env_thermal
	else:
		_sync_visible_env()
		cam.environment = env_visible
	cam.cull_mask = Layers.drone_camera_mask(r["index"], thermal)
	r["pose"] = {"x": snappedf(d.global_position.x, 0.1), "y": snappedf(d.global_position.y, 0.1),
		"z": snappedf(d.global_position.z, 0.1), "heading": int(round(fposmod(rad_to_deg(atan2(-cos(yaw), -sin(yaw))), 360.0)))}
	r["t"] = snappedf(GameState.sim_time, 0.01)
	# analyse de l'image (caméra déjà placée) : détections simulées et annotations exactes
	r["vision"] = vision.analyze(cam, size, thermal, d) if vision else {}
	# pose de la caméra pour cette image : sert à géolocaliser les boîtes que YOLO renverra
	var hist: Array = r.get("hist", [])
	hist.append([r["t"], cam.global_transform, size, thermal])
	if hist.size() > 40:
		hist.pop_front()
	r["hist"] = hist
	# auto-contrôle de la géolocalisation (même calcul que pour YOLO) sur les boîtes EXACTES des véhicules
	for b in r["vision"].get("truth", []):
		if b["cls"] == "vehicule" and b.has("world"):
			var gp = box_ground(cam.global_transform, size, cam.fov, b["box"], "vehicule")
			if gp != null:
				geo_errs.append(Vector2(gp.x, gp.z).distance_to(Vector2(b["world"][0], b["world"][1])))
				if geo_errs.size() > 300:
					geo_errs.pop_front()
	vp.render_target_update_mode = SubViewport.UPDATE_ONCE
	pending.append(r)
	renders += 1


## Après le dessin de l'image : les caméras demandées sont rendues, on relit leur texture.
func _on_post_draw() -> void:
	if pending.is_empty():
		return
	var batch := pending
	pending = []
	for r in batch:
		var vp: SubViewport = r["vp"]
		var size: Vector2i = r["size"]
		if rd:
			var tex := RenderingServer.texture_get_rd_texture(vp.get_texture().get_rid())
			if tex.is_valid():
				rd.texture_get_data_async(tex, 0, _on_pixels.bind(r, size))
				continue
		# moteur sans RenderingDevice (rendu Compatibility) : lecture synchrone
		_encode.call_deferred(r, size, vp.get_texture().get_image())


func _on_pixels(data: PackedByteArray, r: Dictionary, size: Vector2i) -> void:
	var n := size.x * size.y
	var fmt := -1
	if data.size() == n * 4:
		fmt = Image.FORMAT_RGBA8
	elif data.size() == n * 8:
		fmt = Image.FORMAT_RGBAH
	if fmt < 0:
		r["busy"] = false
		return
	tasks.append(WorkerThreadPool.add_task(_encode_task.bind(r, size, data, fmt), false, "jpeg"))


func _encode(r: Dictionary, size: Vector2i, img: Image) -> void:
	if img == null:
		r["busy"] = false
		return
	tasks.append(WorkerThreadPool.add_task(_encode_task.bind(r, size, img.get_data(), img.get_format()), false, "jpeg"))


## Fil de travail : conversion et compression JPEG (n'occupe pas le fil principal).
func _encode_task(r: Dictionary, size: Vector2i, data: PackedByteArray, fmt: int) -> void:
	var img := Image.create_from_data(size.x, size.y, false, fmt, data)
	if fmt != Image.FORMAT_RGB8:
		img.convert(Image.FORMAT_RGB8)
	var jpg := img.save_jpg_to_buffer(quality_focus if r.get("focused", false) else quality_bg)
	_deliver.call_deferred(r, jpg)


func _deliver(r: Dictionary, jpg: PackedByteArray) -> void:
	r["busy"] = false
	r["sent"] += 1
	if bridge == null or not is_instance_valid(r["drone"]):
		return
	var head := {"type": "frame", "drone": str(r["drone"].drone_id), "t": r["t"], "w": r["size"].x, "h": r["size"].y,
		"mode": "thermique" if r["thermal"] else "visible", "pitch": r["pitch"], "focus": r.get("focused", false)}
	head.merge(r["pose"])
	head.merge(r.get("vision", {}))
	bridge.send_frame(head, jpg)


func _stats_tick(now: int) -> void:
	var s := (now - stat_ms) / 1000.0
	stat_ms = now
	for id in rigs:
		var r: Dictionary = rigs[id]
		r["fps"] = r["sent"] / s
		r["sent"] = 0
	renders_per_s = renders / s
	renders = 0
	gpu_avg = gpu_sum / gpu_n if gpu_n > 0 else 0.0
	gpu_sum = 0.0
	gpu_n = 0


## Résultat de YOLO (service d'analyse) pour une image : chaque boîte est ramenée au sol
## (rayon depuis la pose de la caméra à l'instant de l'image) puis confiée à la vision pour
## produire les événements vision_* (source « yolo »).
func on_yolo(drone_id: String, t: float, det: Array) -> void:
	if vision == null or not rigs.has(drone_id):
		return
	var r: Dictionary = rigs[drone_id]
	var best = null
	for h in r.get("hist", []):
		if best == null or absf(float(h[0]) - t) < absf(float(best[0]) - t):
			best = h
	if best == null or absf(float(best[0]) - t) > 2.0:
		return
	for d in det:
		var b: Array = d.get("box", [])
		if b.size() != 4:
			continue
		var hit = box_ground(best[1], best[2], r["cam"].fov, b, str(d.get("cls", "")))
		if hit != null:
			vision.emit_yolo(r["drone"], d, hit, bool(best[3]))


## Point au sol d'une boîte [x0, y0, x1, y1] vue par une caméra (pose xf, image size, champ fov) :
## rayon passant par le bas de la boîte (personnes, véhicules, fumée) ou son centre (feu).
func box_ground(xf: Transform3D, size: Vector2i, fov: float, b: Array, cls: String):
	var tan_half := tan(deg_to_rad(fov * 0.5))
	var aspect := float(size.x) / float(size.y)
	var u := (float(b[0]) + float(b[2])) * 0.5
	var v := float(b[3]) if cls != "feu" else (float(b[1]) + float(b[3])) * 0.5
	var dir := (xf.basis * Vector3((2.0 * u - 1.0) * tan_half * aspect, (1.0 - 2.0 * v) * tan_half, -1.0)).normalized()
	return _ground_hit(xf.origin, dir)


static func _median(a: Array) -> float:
	if a.is_empty():
		return -1.0
	var s := a.duplicate()
	s.sort()
	return snappedf(float(s[s.size() >> 1]), 0.1)


## Intersection d'un rayon avec le terrain (marche par pas de 2 m puis dichotomie), null si aucune.
func _ground_hit(o: Vector3, dir: Vector3):
	var terrain = GameState.terrain
	var prev := o
	var s := 2.0
	while s < 1200.0:
		var p := o + dir * s
		if p.y <= terrain.height_at(p.x, p.z):
			var a := prev
			var b := p
			for k in 8:
				var m := (a + b) * 0.5
				if m.y <= terrain.height_at(m.x, m.z):
					b = m
				else:
					a = m
			return b
		prev = p
		s += 2.0
	return null


## Pour la télémétrie (dashboard) : réglages et cadence réelle de chaque caméra.
func stats() -> Dictionary:
	var cams := {}
	for id in rigs:
		var r: Dictionary = rigs[id]
		cams[id] = {"pitch": r["pitch"], "mode": r["mode"], "thermal": is_thermal(r), "fps": snappedf(r["fps"], 0.1),
			"w": r["size"].x, "h": r["size"].y, "gpu_ms": snappedf(r["gpu_ms"], 0.01), "cpu_ms": snappedf(r.get("cpu_ms", 0.0), 0.01)}
	var main_rid := get_viewport().get_viewport_rid()
	return {"enabled": enabled, "engine_fps": Engine.get_frames_per_second(),
		"main_gpu_ms": snappedf(RenderingServer.viewport_get_measured_render_time_gpu(main_rid), 0.01),
		"main_cpu_ms": snappedf(RenderingServer.viewport_get_measured_render_time_cpu(main_rid), 0.01),
		"frame_ms": snappedf(Performance.get_monitor(Performance.TIME_PROCESS) * 1000.0, 0.01),
		"fire_heat": fire_mm.multimesh.instance_count if fire_mm else 0,
		"heat_actors": heat_actors,
		"geo_err_median_m": _median(geo_errs), "geo_err_samples": geo_errs.size(),
		"renders_per_s": snappedf(renders_per_s, 0.1),
		"gpu_ms_avg": snappedf(gpu_avg, 0.01), "focus": focus, "background": background, "cams": cams}
