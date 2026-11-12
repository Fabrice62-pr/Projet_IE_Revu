extends Node3D
## Forêt procédurale + simulation d'incendie par automate cellulaire.
##
## La forêt est une grille de cellules de 5 m. Chaque cellule a une densité de
## végétation (combustible) et un état : VIDE, COMBUSTIBLE, EN_FEU, BRÛLÉE.
## À chaque tick, une cellule en feu peut enflammer ses 8 voisines avec une
## probabilité qui dépend de la densité, du vent, de la pente, de la pluie et de
## l'HUMIDITÉ DES COMBUSTIBLES de la cellule (herbe, litière, sol : voir
## data/world_states.json -> combustible). Une cellule trop humide (après une pluie,
## sous la neige ou à la fonte) ne peut ni s'enflammer ni propager le feu.
## Par vent fort, les feux de cimes projettent des brandons sous le vent ; la foudre
## d'un orage peut allumer une végétation sèche ; une forte pluie éteint des foyers.
##
## Les arbres ont aussi un état face à la tempête : sain, branches cassées (couronne
## éclaircie, penché) ou déraciné (couché au sol, peut bloquer une piste : une équipe
## de bûcherons vient le dégager, voir lumber_camp.gd).
## Deux types d'arrosage :
##  - lances des pompiers (extinction) : éteignent les cellules en feu et empêchent
##    temporairement leur ré-inflammation. Seuls les pompiers éteignent le feu.
##  - largages des drones d'action (confinement) : ne peuvent PAS éteindre. Sur une
##    cellule en feu, ils ralentissent sa combustion et sa propagation (« abattue ») ;
##    sur la végétation, ils la rendent plus difficile à enflammer (« humidifiée »).
##    Les drones contiennent ainsi le front du feu en attendant les pompiers.

enum { EMPTY, FUEL, BURNING, BURNT }
const CELL := 5.0

const COL_BURNING := Color(1.0, 0.36, 0.05)
const COL_BURNT := Color(0.025, 0.022, 0.02)
const COL_WET_TINT := Color(0.04, 0.07, 0.07)
const COL_TRUNK := Color(0.8, 0.72, 0.62)
const COL_TRUNK_BURNT := Color(0.06, 0.05, 0.045)
const Vegetation := preload("res://scripts/render/vegetation.gd")
const FelledTree := preload("res://scripts/lumber/felled_tree.gd")

# état d'un arbre face à la tempête
enum { TREE_OK, TREE_BROKEN, TREE_UPROOTED }
const FALL_TIME := 3.2          # s : chute d'un arbre déraciné

# humidité des combustibles, par cellule (fraction de la masse sèche)
var m_herb := PackedFloat32Array()
var m_litter := PackedFloat32Array()
var m_soil := PackedFloat32Array()
var dry_expo := PackedFloat32Array()    # aptitude au séchage : versant ensoleillé, couvert clair
var moisture_avg := 0.1                 # humidité effective moyenne de la forêt
const MOIST_SLICES := 6                 # l'humidité est mise à jour par sixième de la grille, à tour de rôle
var moist_phase := 0
var slice_sum := PackedFloat32Array()
var slice_cnt := PackedInt32Array()
var fuel := {}                          # réglages lus dans le catalogue (voir _load_fuel_params)
var spot_log_t := 0.0
var lightning_log_t := 0.0
var ignition_log_t := 0.0

# tempête
var tree_damage := PackedInt32Array()   # TREE_OK | TREE_BROKEN | TREE_UPROOTED
var tree_lean := PackedFloat32Array()   # inclinaison permanente (rad)
var tree_lean_dir := PackedFloat32Array()
var fallen: Array = []                  # arbres déracinés couchés : {id, tree, node, fall_t, a, b, edges}
var total_broken := 0
var total_uprooted := 0
var storm_t := 0.0
var storm_budget := 0.0
var storm_report := [0, 0]              # cassés, déracinés depuis le dernier bilan
var storm_report_t := 0.0
var next_blockage_id := 1

var terrain: Node3D
var network: Node3D = null   # réseau routier : pistes forestières (pas d'arbres dessus)
var origin := Vector2.ZERO
var gw := 0
var gh := 0
var state := PackedInt32Array()
var density := PackedFloat32Array()
var burn_t := PackedFloat32Array()
var wet_t := PackedFloat32Array()       # arrosée par les pompiers : ininflammable
var retard_t := PackedFloat32Array()    # humidifiée par un drone : s'enflamme moins facilement
var damp_t := PackedFloat32Array()      # en feu, abattue par un drone : brûle et se propage moins vite
var cell_pos := PackedVector3Array()
var tree_first := PackedInt32Array()
var tree_count := PackedInt32Array()
var tree_colors := PackedColorArray()

var burning := {}   # idx -> true
var wet := {}       # idx -> true
var retarded := {}  # idx -> true
var damped := {}    # idx -> true
var total_burnt := 0
var total_extinguished := 0   # cellules éteintes par les pompiers
var total_contained := 0      # largages de drones sur des cellules en feu (ralenties, pas éteintes)
var total_poached := 0        # arbres du massif abattus illégalement (braconniers)
var was_burning := false
var tick_acc := 0.0
var rng := RandomNumberGenerator.new()
var centroid := Vector3.ZERO

var foliage_xforms: Array = []   # transformations d'origine (un arbre calciné perd son feuillage)
# la forêt est découpée en secteurs de CHUNK m : chaque secteur est un MultiMesh,
# que le moteur n'affiche que s'il est dans le champ de la caméra
const CHUNK := 96.0
var tree_mm: Array = []          # arbre -> MultiMesh de feuillage de son secteur
var tree_local: PackedInt32Array = PackedInt32Array()   # arbre -> indice dans ce MultiMesh
var trunk_xforms: Array = []
var trunk_mm: Array = []         # arbre -> MultiMesh de troncs de son secteur
var trunk_local := PackedInt32Array()
var tree_base := PackedVector3Array()    # pied de chaque arbre
var tree_growth := PackedFloat32Array()  # 1 = adulte, 0 = abattu (arbres de prairie seulement)
# les arbres du massif (cellules de l'incendie) sont rangés en premier : la forêt est une
# zone protégée, seuls les arbres de prairie (indices >= meadow_first) peuvent être abattus
var meadow_first := 0
var flames_mm: MultiMesh
var smoke: CPUParticles3D
var embers: CPUParticles3D
var smoke_column: FogVolume
var fire_light: OmniLight3D
const FLAME_SHADER := preload("res://scripts/render/shaders/flame.gdshader")
const SMOKE_SHADER := preload("res://scripts/render/shaders/smoke.gdshader")
var burn_img: Image          # carte de brûlure lue par le shader du sol (R = brûlé, G = en feu)
var burn_tex: ImageTexture
var burn_dirty := false


func generate(t: Node3D, seed_val: int) -> void:
	terrain = t
	rng.seed = seed_val + 202
	var fr: Rect2 = terrain.forest_rect
	origin = fr.position
	gw = int(fr.size.x / CELL)
	gh = int(fr.size.y / CELL)
	var n := gw * gh
	state.resize(n)
	density.resize(n)
	burn_t.resize(n)
	wet_t.resize(n)
	retard_t.resize(n)
	damp_t.resize(n)
	cell_pos.resize(n)
	tree_first.resize(n)
	tree_count.resize(n)
	m_herb.resize(n)
	m_litter.resize(n)
	m_soil.resize(n)
	dry_expo.resize(n)
	_load_fuel_params()
	m_herb.fill(float(Weather.val("combustible.humidite_initiale.herbe", 0.07)))
	m_litter.fill(float(Weather.val("combustible.humidite_initiale.litiere", 0.1)))
	m_soil.fill(float(Weather.val("combustible.humidite_initiale.sol", 0.12)))
	moisture_avg = float(fuel["w_herb"]) * m_herb[0] + float(fuel["w_litter"]) * m_litter[0]
	slice_sum.resize(MOIST_SLICES)
	slice_cnt.resize(MOIST_SLICES)
	Weather.lightning.connect(_on_lightning)

	var dn := FastNoiseLite.new()
	dn.seed = seed_val + 303
	dn.frequency = 0.018
	dn.fractal_octaves = 3
	var lake: Vector2 = terrain.lake_center2
	var lake_r: float = terrain.lake_radius
	var trunk_xf: Array = []
	var foliage_xf: Array = []

	for j in gh:
		for i in gw:
			var idx := j * gw + i
			var cx := origin.x + (i + 0.5) * CELL
			var cz := origin.y + (j + 0.5) * CELL
			var edge := minf(minf(cx - fr.position.x, fr.end.x - cx), minf(cz - fr.position.y, fr.end.y - cz))
			# lisière irrégulière : la distance au bord est perturbée par un bruit lent
			var edge_n := edge + dn.get_noise_2d(cx * 0.35 + 500.0, cz * 0.35) * 12.0
			# forêt dense jusqu'aux limites (lisière courte et irrégulière)
			var d := (dn.get_noise_2d(cx, cz) * 0.5 + 0.5) * 0.7 + clampf(edge_n / 12.0, -1.0, 1.0) * 0.45 + 0.02
			if Vector2(cx, cz).distance_to(lake) < lake_r * 1.7:
				d = 0.0
			elif terrain.near_basin(cx, cz, 14.0):
				d = 0.0   # clairière du bassin DFCI
			elif terrain.near_ranger(cx, cz, 3.0):
				d = 0.0   # clairière de la maison forestière
			elif terrain.in_park(cx, cz, 4.0):
				d = 0.0   # clairières du parc de loisirs
			elif network and network.distance_to_tracks(Vector2(cx, cz)) < 2.6:
				d = 0.2   # piste : herbe rase, brûle mal, aucun arbre
			d = clampf(d, 0.0, 1.0)
			var gy: float = terrain.height_at(cx, cz)
			cell_pos[idx] = Vector3(cx, gy, cz)
			density[idx] = d
			state[idx] = FUEL if d >= 0.18 else EMPTY
			# versant tourné vers le sud (le sol descend vers +z) : plus ensoleillé, sèche plus vite ;
			# sous un couvert dense, la litière reste à l'ombre et sèche plus lentement
			var south: float = terrain.height_at(cx, cz - 3.0) - terrain.height_at(cx, cz + 3.0)
			dry_expo[idx] = clampf(1.0 + south * 0.08, 0.6, 1.5) * (1.0 - float(fuel.get("shade", 0.4)) * d * 0.6)
			tree_first[idx] = tree_colors.size()
			var count := 0
			if d > 0.4:
				count = 1
			if d > 0.65:
				count = 2
			for k in count:
				var px := cx + rng.randf_range(-2.0, 2.0)
				var pz := cz + rng.randf_range(-2.0, 2.0)
				var py: float = terrain.height_at(px, pz)
				_add_tree(trunk_xf, foliage_xf, Vector3(px, py, pz), rng.randf_range(0.75, 1.35))
			tree_count[idx] = count

	meadow_first = tree_colors.size()
	_scatter_meadow_trees(trunk_xf, foliage_xf)
	_build_visuals(trunk_xf, foliage_xf)
	_init_burn_map()
	_build_far_forests()


func _green() -> Color:
	return Vegetation.needle_color(rng)


## Pin : fût jusque dans la couronne, couronne de 1,6 s à 11,5 s (9 à 16 m de haut).
func _add_tree(trunks: Array, foliages: Array, p: Vector3, s: float) -> void:
	var yaw := Basis(Vector3.UP, rng.randf() * TAU)
	trunks.append(Transform3D(yaw * Basis.from_scale(Vector3(s, s * 9.0, s)), p + Vector3(0, 4.4 * s, 0)))
	var w := 2.2 * s * rng.randf_range(0.85, 1.12)
	foliages.append(Transform3D(yaw * Basis.from_scale(Vector3(w, 9.9 * s, w)), p + Vector3(0, 1.6 * s + 4.95 * s, 0)))
	tree_colors.append(_green())
	tree_base.append(p)
	tree_growth.append(1.0)
	tree_damage.append(TREE_OK)
	tree_lean.append(0.0)
	tree_lean_dir.append(0.0)
	terrain.add_obstacle_disc(Vector2(p.x, p.z), w, p.y + 11.5 * s)   # cime de la couronne


## Arbres décoratifs (non inflammables) dans les prairies autour de la ville.
func _scatter_meadow_trees(trunks: Array, foliages: Array) -> void:
	var half: float = terrain.SIZE * 0.5 - 5.0
	var fr: Rect2 = terrain.forest_rect.grow(6.0)
	var lake: Vector2 = terrain.lake_center2
	var lake_r: float = terrain.lake_radius
	var base: Vector2 = terrain.base_pos2
	for k in int(260.0 * pow(terrain.SIZE / 440.0, 2.0) * 0.4):
		var x := rng.randf_range(-half, half)
		var z := rng.randf_range(-half, half)
		var p2 := Vector2(x, z)
		var cm: float = terrain.city_mask(x, z)
		if cm > 0.0 or fr.has_point(p2) or p2.distance_to(lake) < lake_r * 1.8 or p2.distance_to(base) < 60.0:
			continue
		if network and network.distance_to_tracks(p2) < 9.0:
			continue
		var y: float = terrain.height_at(x, z)
		_add_tree(trunks, foliages, Vector3(x, y, z), rng.randf_range(0.7, 1.2))


## Forêts du paysage environnant (décor, non inflammables) : vrais arbres en 3D
## sur une ceinture de ~500 m autour de la carte, en massifs irréguliers.
func _build_far_forests() -> void:
	var fn := FastNoiseLite.new()
	fn.seed = rng.seed + 9
	fn.frequency = 0.0045
	fn.fractal_octaves = 3
	var inner: float = terrain.SIZE * 0.5 + 8.0
	var outer: float = inner + 340.0
	var step := 9.5
	var xfs: Array = []
	var cols: Array = []
	var x := -outer
	while x <= outer:
		var z := -outer
		while z <= outer:
			var px := x + rng.randf_range(-3.5, 3.5)
			var pz := z + rng.randf_range(-3.5, 3.5)
			if maxf(absf(px), absf(pz)) > inner:
				var dens := fn.get_noise_2d(px, pz)
				if dens > -0.02 and rng.randf() < clampf((dens + 0.02) * 7.0, 0.0, 0.95):
					var s := rng.randf_range(0.8, 1.4)
					var y: float = terrain.far_height(px, pz)
					var w := 2.2 * s * rng.randf_range(0.85, 1.12)
					xfs.append(Transform3D(Basis(Vector3.UP, rng.randf() * TAU) * Basis.from_scale(Vector3(w, 9.9 * s, w)),
						Vector3(px, y + 1.6 * s + 4.95 * s, pz)))
					cols.append(_green())
			z += step
		x += step
	var winds: Array = []
	var pine := Vegetation.flex("pin")
	for xf in xfs:   # couronne : origine à 6,55 s au-dessus du pied, hauteur 9,9 s
		winds.append(Vegetation.wind_data((xf as Transform3D).basis.y.length() * 6.55 / 9.9, pine))
	_chunked(xfs, cols, Vegetation.conifer_mesh(), Vegetation.foliage_material(), "FarForests", 200.0, true, winds)


## Répartit des instances en MultiMesh par secteur (culling par secteur).
## Renvoie, pour chaque instance, [MultiMesh, indice local].
## winds : données de vent par instance (Vegetation.wind_data), vide = aucune.
func _chunked(xfs: Array, cols: Array, mesh: Mesh, mat: Material, prefix: String, size: float, no_shadow := false,
		winds: Array = []) -> Array:
	var groups := {}
	for k in xfs.size():
		var o: Vector3 = (xfs[k] as Transform3D).origin
		var key := Vector2i(floori(o.x / size), floori(o.z / size))
		if not groups.has(key):
			groups[key] = []
		groups[key].append(k)
	var where: Array = []
	where.resize(xfs.size())
	for key in groups:
		var ids: Array = groups[key]
		var mm := MultiMesh.new()
		mm.transform_format = MultiMesh.TRANSFORM_3D
		mm.use_colors = true
		mm.use_custom_data = not winds.is_empty()
		mm.mesh = mesh
		mm.instance_count = ids.size()
		for i in ids.size():
			mm.set_instance_transform(i, xfs[ids[i]])
			mm.set_instance_color(i, cols[ids[i]] if not cols.is_empty() else COL_TRUNK)
			if not winds.is_empty():
				mm.set_instance_custom_data(i, winds[ids[i]])
			where[ids[i]] = [mm, i]
		var mi := MultiMeshInstance3D.new()
		mi.name = "%s_%d_%d" % [prefix, key.x, key.y]
		mi.multimesh = mm
		mi.material_override = mat
		if no_shadow:   # décor lointain : pas d'ombre projetée (gain de performance)
			mi.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
		add_child(mi)
	return where


func _vc_material() -> StandardMaterial3D:
	var m := StandardMaterial3D.new()
	m.vertex_color_use_as_albedo = true
	m.roughness = 0.9
	return m


func _build_visuals(trunk_xf: Array, foliage_xf: Array) -> void:
	trunk_xforms = trunk_xf
	foliage_xforms = foliage_xf
	var twinds: Array = []
	var fwinds: Array = []
	for t in trunk_xf.size():
		twinds.append(_wind(t, true))
		fwinds.append(_wind(t, false))
	var twhere := _chunked(trunk_xf, [], Vegetation.trunk_mesh(), Vegetation.trunk_material(), "Trunks", CHUNK, false, twinds)
	trunk_mm.resize(twhere.size())
	trunk_local.resize(twhere.size())
	for t in twhere.size():
		trunk_mm[t] = twhere[t][0]
		trunk_local[t] = twhere[t][1]
	var cols: Array = []
	for c in tree_colors:
		cols.append(c)
	var where := _chunked(foliage_xf, cols, Vegetation.conifer_mesh(), Vegetation.foliage_material(), "Foliage", CHUNK, false, fwinds)
	tree_mm.resize(where.size())
	tree_local.resize(where.size())
	for t in where.size():
		tree_mm[t] = where[t][0]
		tree_local[t] = where[t][1]

	# Flammes : flamme au sol par cellule en feu + grande flamme de couronne si arbres
	var noise_tex := NoiseTexture2D.new()
	noise_tex.width = 256
	noise_tex.height = 256
	noise_tex.seamless = true
	var fn := FastNoiseLite.new()
	fn.frequency = 0.02
	fn.fractal_octaves = 4
	noise_tex.noise = fn
	var quad_f := QuadMesh.new()
	quad_f.size = Vector2(1, 1)
	quad_f.center_offset = Vector3(0, 0.5, 0)   # bas de la flamme à l'origine
	var fmat := ShaderMaterial.new()
	fmat.shader = FLAME_SHADER
	fmat.set_shader_parameter("noise_tex", noise_tex)
	quad_f.material = fmat
	flames_mm = MultiMesh.new()
	flames_mm.transform_format = MultiMesh.TRANSFORM_3D
	flames_mm.mesh = quad_f
	flames_mm.instance_count = maxi(1, gw * gh * 2)
	flames_mm.visible_instance_count = 0
	var flmi := MultiMeshInstance3D.new()
	flmi.name = "Flames"
	flmi.multimesh = flames_mm
	flmi.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
	flmi.custom_aabb = AABB(Vector3(origin.x, -50, origin.y), Vector3(gw * CELL, 150, gh * CELL))
	add_child(flmi)

	# Fumée : volutes éclairées par le soleil, qui grossissent et dérivent avec le vent
	smoke = CPUParticles3D.new()
	smoke.name = "Smoke"
	smoke.amount = 420
	smoke.lifetime = 16.0
	smoke.emitting = false
	smoke.local_coords = false
	smoke.emission_shape = CPUParticles3D.EMISSION_SHAPE_BOX
	smoke.emission_box_extents = Vector3(5, 2, 5)
	smoke.direction = Vector3(0, 1, 0)
	smoke.spread = 15.0
	smoke.initial_velocity_min = 3.0
	smoke.initial_velocity_max = 6.0
	smoke.gravity = Vector3(0, 0.6, 0)
	smoke.damping_min = 0.2
	smoke.damping_max = 0.4
	smoke.angle_min = -180.0
	smoke.angle_max = 180.0
	smoke.scale_amount_min = 6.0
	smoke.scale_amount_max = 11.0
	var sc := Curve.new()
	sc.add_point(Vector2(0, 0.35))
	sc.add_point(Vector2(1, 2.6))
	smoke.scale_amount_curve = sc
	var grad := Gradient.new()
	grad.set_color(0, Color(0.08, 0.07, 0.06, 0.0))
	grad.set_color(1, Color(0.62, 0.62, 0.64, 0.0))
	grad.add_point(0.06, Color(0.12, 0.11, 0.1, 0.85))
	grad.add_point(0.45, Color(0.34, 0.33, 0.32, 0.6))
	smoke.color_ramp = grad
	var quad := QuadMesh.new()
	quad.size = Vector2(1, 1)
	var smat := ShaderMaterial.new()
	smat.shader = SMOKE_SHADER
	smat.set_shader_parameter("noise_tex", noise_tex)
	quad.material = smat
	smoke.mesh = quad
	add_child(smoke)

	# braises qui s'envolent
	embers = CPUParticles3D.new()
	embers.name = "Embers"
	embers.amount = 160
	embers.lifetime = 3.5
	embers.emitting = false
	embers.local_coords = false
	embers.emission_shape = CPUParticles3D.EMISSION_SHAPE_BOX
	embers.direction = Vector3(0, 1, 0)
	embers.spread = 35.0
	embers.initial_velocity_min = 4.0
	embers.initial_velocity_max = 10.0
	embers.gravity = Vector3(0, 1.5, 0)
	embers.scale_amount_min = 0.06
	embers.scale_amount_max = 0.16
	var eg := Gradient.new()
	eg.set_color(0, Color(1.0, 0.7, 0.3, 1.0))
	eg.set_color(1, Color(0.6, 0.1, 0.0, 0.0))
	embers.color_ramp = eg
	var ebox := BoxMesh.new()
	ebox.size = Vector3.ONE
	var emat := StandardMaterial3D.new()
	emat.shading_mode = BaseMaterial3D.SHADING_MODE_UNSHADED
	emat.vertex_color_use_as_albedo = true
	emat.transparency = BaseMaterial3D.TRANSPARENCY_ALPHA
	emat.albedo_color = Color(4.0, 1.6, 0.4)
	ebox.material = emat
	embers.mesh = ebox
	add_child(embers)

	# colonne de fumée volumétrique (brouillard localisé : ombre portée, rayons de soleil)
	smoke_column = FogVolume.new()
	smoke_column.name = "SmokeColumn"
	smoke_column.shape = RenderingServer.FOG_VOLUME_SHAPE_ELLIPSOID
	var fog := FogMaterial.new()
	fog.density = 0.08
	fog.albedo = Color(0.58, 0.57, 0.56)
	fog.height_falloff = 0.0
	fog.edge_fade = 1.2
	var n3 := NoiseTexture3D.new()
	n3.width = 64
	n3.height = 64
	n3.depth = 64
	n3.seamless = true
	var fn3 := FastNoiseLite.new()
	fn3.frequency = 0.06
	fn3.fractal_octaves = 3
	n3.noise = fn3
	fog.density_texture = n3
	smoke_column.material = fog
	smoke_column.visible = false
	add_child(smoke_column)

	fire_light = OmniLight3D.new()
	fire_light.light_color = Color(1.0, 0.5, 0.15)
	fire_light.omni_range = 45.0
	fire_light.visible = false
	add_child(fire_light)


# ---------------------------------------------------------------- simulation

func _process(delta: float) -> void:
	if gw == 0:
		return
	if burn_dirty:
		burn_dirty = false
		burn_tex.update(burn_img)
	var tick := float(GameState.cfgv("fire", "tick", 0.5))
	tick_acc += delta
	var guard := 0
	while tick_acc >= tick and guard < 8:
		tick_acc -= tick
		guard += 1
		_tick(tick)
	if fire_light.visible and delta > 0.0:
		fire_light.light_energy = clampf(1.0 + burning.size() * 0.08, 1.0, 10.0) * rng.randf_range(0.8, 1.15)
	if delta > 0.0:
		_update_storm(delta)
		_animate_falls(delta)


@warning_ignore("integer_division")
func _tick(dt: float) -> void:
	_update_moisture(dt)
	var spread := float(GameState.cfgv("fire", "spread", 0.07))
	var wind := GameState.wind_vector()
	var ws := Weather.gust
	# pluie en cours : selon son intensité, elle freine la propagation et noie des foyers
	var info := Weather.kind_info()
	var ext := float(info.get("eteint_le_feu", 0.35)) * clampf(Weather.rain_mm_h / maxf(float(info.get("mm_h", 4.0)), 0.01), 0.0, 1.0)
	var rain_f := 1.0 - ext
	var damp := 1.0 + ext * 1.2
	if GameState.snowing:
		rain_f = 0.12   # la neige freine davantage la propagation que la pluie
		damp = 2.0
	var mx: float = fuel["mx"]
	var snowed := snow_covered()
	var retard_f := float(GameState.cfgv("fire", "drone_retard_factor", 0.3))
	var damp_f := float(GameState.cfgv("fire", "drone_damp_factor", 0.25))
	var to_ignite: Array = []
	var to_burnout: Array = []
	var drowned: Array = []
	for idx in burning.keys():
		var abated := damp_t[idx] > 0.0
		# un foyer abattu par les drones couve : il brûle deux fois moins vite (il dure plus longtemps)
		burn_t[idx] -= dt * damp * (0.5 if abated else 1.0)
		if burn_t[idx] <= 0.0:
			to_burnout.append(idx)
			continue
		# forte pluie : le foyer finit noyé
		if ext > 0.0 and rng.randf() < ext * 0.08 * dt:
			drowned.append(idx)
			continue
		if tree_count[idx] > 0:
			_spot_fire(idx, wind, ws, to_ignite)
		var i: int = idx % gw
		var j: int = idx / gw
		for dj in [-1, 0, 1]:
			for di in [-1, 0, 1]:
				if di == 0 and dj == 0:
					continue
				var ni: int = i + di
				var nj: int = j + dj
				if ni < 0 or nj < 0 or ni >= gw or nj >= gh:
					continue
				var nidx := nj * gw + ni
				if state[nidx] != FUEL or wet_t[nidx] > 0.0 or snowed:
					continue
				var r := effective_moisture(nidx) / mx
				if r >= 1.0:
					continue   # combustible trop humide : le front s'arrête
				var dir := Vector2(di, dj).normalized()
				var wf := clampf(1.0 + dir.dot(wind) * ws * 0.15, 0.15, 3.5)
				var dh := cell_pos[nidx].y - cell_pos[idx].y
				var sf := clampf(1.0 + dh * 0.08, 0.5, 1.8)
				var diag := 0.7 if (di != 0 and dj != 0) else 1.0
				var p := spread * density[nidx] * wf * sf * rain_f * diag * moisture_damping(r)
				if abated:
					p *= damp_f
				if retard_t[nidx] > 0.0:
					p *= retard_f
				if rng.randf() < p:
					to_ignite.append(nidx)
	for idx in to_burnout:
		burning.erase(idx)
		state[idx] = BURNT
		total_burnt += 1
		_paint(idx)
	for idx in drowned:
		burning.erase(idx)
		state[idx] = FUEL
		m_herb[idx] = maxf(m_herb[idx], mx * 1.5)
		m_litter[idx] = maxf(m_litter[idx], mx * 1.2)
		_paint(idx)
	for idx in to_ignite:
		if state[idx] == FUEL:
			_ignite_cell(idx)
	for idx in wet.keys():
		wet_t[idx] -= dt
		if wet_t[idx] <= 0.0:
			wet_t[idx] = 0.0
			wet.erase(idx)
			_paint(idx)
	for idx in retarded.keys():
		retard_t[idx] -= dt
		if retard_t[idx] <= 0.0:
			retard_t[idx] = 0.0
			retarded.erase(idx)
			_paint(idx)
	for idx in damped.keys():
		damp_t[idx] -= dt
		if damp_t[idx] <= 0.0 or state[idx] != BURNING:
			damp_t[idx] = 0.0
			damped.erase(idx)
	_update_fire_visuals()
	var count := burning.size()
	if was_burning and count == 0:
		EventBus.emit_event("fire_extinguished", {"burnt_cells": total_burnt, "extinguished_cells": total_extinguished})
	was_burning = count > 0


# ------------------------------------------------------------ humidité des combustibles

func _load_fuel_params() -> void:
	var c := "combustible.classes."
	fuel = {
		"mx": float(Weather.val("combustible.seuil_extinction", 0.3)),
		"shade": float(Weather.val("combustible.couvert_dense_ralentit", 0.4)),
		"intercept": float(Weather.val("combustible.interception_couvert", 0.25)),
		"sun": float(Weather.val("combustible.facteur_soleil", 0.5)),
		"firemen": float(Weather.val("combustible.pompiers_humidite", 0.9)),
		"drones": float(Weather.val("combustible.drones_humidite", 0.15)),
	}
	var defaults := {"herbe": [1.0, 0.3, 0.85, 0.3, 0.45], "litiere": [10.0, 0.18, 1.2, 0.55, 0.55], "sol": [60.0, 0.1, 0.9, 0.0, 0.0]}
	var keys := ["temps_reponse_h", "eau_par_mm", "max", "plancher_sol", "poids"]
	for k in defaults:
		var cls: Array = []
		for n in keys.size():
			cls.append(float(Weather.val(c + k + "." + keys[n], defaults[k][n])))
		fuel[k] = cls
	var wsum: float = fuel["herbe"][4] + fuel["litiere"][4]
	fuel["w_herb"] = fuel["herbe"][4] / maxf(wsum, 0.001)
	fuel["w_litter"] = fuel["litiere"][4] / maxf(wsum, 0.001)


## Humidité d'équilibre des combustibles morts (formules NFDRS, fraction de la masse sèche).
static func equilibrium_moisture(t_c: float, rh: float) -> float:
	var t := t_c * 1.8 + 32.0
	var e := 0.0
	if rh < 10.0:
		e = 0.03229 + 0.281073 * rh - 0.000578 * rh * t
	elif rh < 50.0:
		e = 2.22749 + 0.160107 * rh - 0.01478 * t
	else:
		e = 21.0606 + 0.005565 * rh * rh - 0.00035 * rh * t - 0.483199 * rh
	return clampf(e / 100.0, 0.01, 0.35)


## Chaque classe tend vers son équilibre (relevé par un sol trempé) avec son temps de
## réponse ; la pluie et la fonte de la neige l'humidifient (moins sous un couvert dense).
## Un sixième de la grille par tick (pas de temps multiplié d'autant) : coût réparti.
func _update_moisture(dt: float) -> void:
	moist_phase = (moist_phase + 1) % MOIST_SLICES
	var dh := Weather.to_hours(dt * MOIST_SLICES)
	if dh <= 0.0:
		return
	var sun := Weather.daylight * (1.0 - Weather.cloud)
	var emc := equilibrium_moisture(Weather.temperature, Weather.humidity) * (1.0 - float(fuel["sun"]) * 0.5 * sun)
	var dry := Weather.drying_factor()
	var water := (Weather.rain_mm_h + Weather.melt_mm_h) * dh
	var under_snow := snow_covered()
	var h: Array = fuel["herbe"]
	var l: Array = fuel["litiere"]
	var so: Array = fuel["sol"]
	var intercept: float = fuel["intercept"]
	var wh: float = fuel["w_herb"]
	var wl: float = fuel["w_litter"]
	# classes : [temps de réponse h, eau par mm, max, plancher sous sol trempé, poids]
	var h_tau: float = h[0]
	var h_eau: float = h[1]
	var h_max: float = h[2]
	var h_floor: float = h[3]
	var l_tau: float = l[0]
	var l_eau: float = l[1]
	var l_max: float = l[2]
	var l_floor: float = l[3]
	var s_tau: float = so[0]
	var s_eau: float = so[1]
	var s_max: float = so[2]
	var total := 0.0
	var count := 0
	var n := state.size()
	var idx := moist_phase
	while idx < n:
		if state[idx] != EMPTY:
			var rate := dry * dry_expo[idx]
			var w := water * (1.0 - intercept * density[idx])
			var soil := m_soil[idx]
			var mh := m_herb[idx]
			var ml := m_litter[idx]
			if not under_snow:   # sous la neige, rien ne sèche
				var th := maxf(emc, soil * h_floor)
				var tl := maxf(emc, soil * l_floor)
				mh += (th - mh) * minf(1.0, dh * (rate if mh > th else 1.0) / h_tau)
				ml += (tl - ml) * minf(1.0, dh * (rate if ml > tl else 1.0) / l_tau)
				soil += (emc - soil) * minf(1.0, dh * (rate if soil > emc else 1.0) / s_tau)
			mh = minf(h_max, mh + w * h_eau)
			ml = minf(l_max, ml + w * l_eau)
			m_soil[idx] = minf(s_max, soil + w * s_eau)
			m_herb[idx] = mh
			m_litter[idx] = ml
			if state[idx] == FUEL:
				total += wh * mh + wl * ml
				count += 1
		idx += MOIST_SLICES
	slice_sum[moist_phase] = total
	slice_cnt[moist_phase] = count
	var all_sum := 0.0
	var all_cnt := 0
	for k in MOIST_SLICES:
		all_sum += slice_sum[k]
		all_cnt += slice_cnt[k]
	if all_cnt > 0:
		moisture_avg = all_sum / all_cnt
	Weather.fuel_moisture = moisture_avg


## Humidité effective d'une cellule (moyenne pondérée herbe / litière).
func effective_moisture(idx: int) -> float:
	return float(fuel["w_herb"]) * m_herb[idx] + float(fuel["w_litter"]) * m_litter[idx]


## Amortissement de la propagation par l'humidité (Rothermel), r = humidité / seuil d'extinction.
static func moisture_damping(r: float) -> float:
	if r >= 1.0:
		return 0.0
	return clampf(1.0 - 2.59 * r + 5.11 * r * r - 3.52 * r * r * r, 0.0, 1.0)


func snow_covered() -> bool:
	return Weather.snow_depth > 0.5


## Vrai si la cellule peut prendre feu maintenant (ni trop humide, ni sous la neige, ni arrosée).
func can_burn(idx: int) -> bool:
	return state[idx] == FUEL and wet_t[idx] <= 0.0 and not snow_covered() and effective_moisture(idx) < float(fuel["mx"])


## Pourquoi une cellule combustible ne peut pas s'enflammer ("" si elle le peut).
func burn_refusal(idx: int) -> String:
	if snow_covered():
		return "sol couvert de neige (%.1f cm)" % Weather.snow_depth
	if wet_t[idx] > 0.0:
		return "végétation arrosée par les pompiers"
	var m := effective_moisture(idx)
	if m >= float(fuel["mx"]):
		return "végétation trop humide (%d %% d'eau, seuil %d %%)" % [int(m * 100.0), int(float(fuel["mx"]) * 100.0)]
	return ""


## Brandons : un feu de cimes poussé par un vent fort projette des braises sous le vent.
@warning_ignore("integer_division")
func _spot_fire(idx: int, wind: Vector2, ws: float, to_ignite: Array) -> void:
	var vmin := float(Weather.val("feu.brandons.vent_min_ms", 10.0))
	if ws < vmin:
		return
	if rng.randf() >= float(Weather.val("feu.brandons.probabilite_par_tick", 0.04)) * clampf((ws - vmin) / 8.0 + 0.3, 0.0, 2.0):
		return
	var dmin := float(Weather.val("feu.brandons.distance_min_cellules", 2))
	var dmax := float(Weather.val("feu.brandons.distance_max_cellules", 6))
	var d := rng.randf_range(dmin, lerpf(dmin, dmax, clampf((ws - vmin) / 12.0 + 0.4, 0.0, 1.0)))
	var dir := wind.rotated(rng.randf_range(-0.35, 0.35))
	var i: int = idx % gw + int(round(dir.x * d))
	var j: int = idx / gw + int(round(dir.y * d))
	if i < 0 or j < 0 or i >= gw or j >= gh:
		return
	var nidx := j * gw + i
	if not can_burn(nidx):
		return
	# la braise prend d'autant mieux que la végétation est sèche
	if rng.randf() < moisture_damping(effective_moisture(nidx) / float(fuel["mx"])):
		to_ignite.append(nidx)
		if GameState.sim_time - spot_log_t > 6.0:
			spot_log_t = GameState.sim_time
			var c := cell_pos[nidx]
			EventBus.log_msg("Brandons : saute de feu à %d m sous le vent, en (%d, %d)" % [int(d * CELL), int(c.x), int(c.z)], "warn")
			EventBus.emit_event("spot_fire", {"position": [snappedf(c.x, 0.1), snappedf(c.y, 0.1), snappedf(c.z, 0.1)], "distance": int(d * CELL)})


## Impact de foudre : il allume la cellule touchée si elle est assez sèche.
func _on_lightning(pos: Vector3) -> void:
	var i := int(floor((pos.x - origin.x) / CELL))
	var j := int(floor((pos.z - origin.y) / CELL))
	if i < 0 or j < 0 or i >= gw or j >= gh:
		return
	var idx := j * gw + i
	if state[idx] != FUEL:
		return
	var why := burn_refusal(idx)
	var ok := why == "" and rng.randf() < float(Weather.val("feu.foudre.probabilite_ignition", 0.6)) \
		* moisture_damping(effective_moisture(idx) / float(fuel["mx"]))
	var c := cell_pos[idx]
	if ok:
		_ignite_cell(idx)
		_update_fire_visuals()
		EventBus.log_msg("Foudre : départ de feu en (%d, %d)" % [int(c.x), int(c.z)], "warn")
		EventBus.emit_event("fire_ignited", {"position": [snappedf(c.x, 0.1), snappedf(c.y, 0.1), snappedf(c.z, 0.1)], "cause": "foudre"})
	elif GameState.sim_time - lightning_log_t > 8.0:
		lightning_log_t = GameState.sim_time
		EventBus.log_msg("Foudre en forêt (%d, %d) : pas de départ de feu (%s)" % [int(c.x), int(c.z),
			why if why != "" else "l'étincelle n'a pas pris"])


func _ignite_cell(idx: int) -> void:
	state[idx] = BURNING
	var bt := float(GameState.cfgv("fire", "burn_time", 16.0))
	burn_t[idx] = bt * (0.6 + density[idx] * 0.8)
	burning[idx] = true
	_paint(idx)


@warning_ignore("integer_division")
func _init_burn_map() -> void:
	# R = brûlé, G = en feu, B = densité de végétation (le sol forestier suit les arbres)
	burn_img = Image.create(gw, gh, false, Image.FORMAT_RGB8)
	for idx in gw * gh:
		burn_img.set_pixel(idx % gw, idx / gw, Color(0, 0, density[idx] if state[idx] == FUEL else 0.0))
	burn_tex = ImageTexture.create_from_image(burn_img)
	var m: ShaderMaterial = terrain.get("material")
	if m:
		m.set_shader_parameter("burn_map", burn_tex)
		m.set_shader_parameter("burn_rect", Vector4(origin.x, origin.y, gw * CELL, gh * CELL))


@warning_ignore("integer_division")
func _paint(idx: int) -> void:
	if burn_img:
		var c := Color(0, 0, density[idx] if state[idx] != EMPTY else 0.0)
		if state[idx] == BURNING:
			c.r = 0.55
			c.g = 1.0
		elif state[idx] == BURNT:
			c.r = 1.0
		burn_img.set_pixel(idx % gw, idx / gw, c)
		burn_dirty = true
	var first := tree_first[idx]
	for t in range(first, first + tree_count[idx]):
		if tree_growth[t] <= 0.0:
			continue   # arbre abattu (braconnage) : il ne réapparaît pas
		var c: Color = tree_colors[t]
		match state[idx]:
			BURNING:
				c = COL_BURNING
			BURNT:
				c = COL_BURNT
			_:
				if wet_t[idx] > 0.0 or retard_t[idx] > 0.0:
					c = c.lerp(COL_WET_TINT, 0.4)
		var mm: MultiMesh = tree_mm[t]
		mm.set_instance_color(tree_local[t], c)
		mm.set_instance_transform(tree_local[t], _crown_xform(t, idx))
		(trunk_mm[t] as MultiMesh).set_instance_color(trunk_local[t], COL_TRUNK_BURNT if state[idx] == BURNT else COL_TRUNK)
		_apply_wind(t)


## Couronne d'un arbre selon son état : calcinée (branches noircies, plus maigres),
## branches cassées par la tempête (couronne éclaircie et plus courte).
func _crown_xform(t: int, idx: int) -> Transform3D:
	var xf: Transform3D = foliage_xforms[t]
	if idx >= 0 and state[idx] == BURNT:
		xf.basis = xf.basis * Basis.from_scale(Vector3(0.42, 0.88, 0.42))
	if tree_damage[t] == TREE_BROKEN:
		xf.basis = xf.basis * Basis.from_scale(Vector3(0.72, 0.86, 0.72))
	return xf


## Données de vent d'un arbre (tree_wind.gdshaderinc) : hauteur de l'instance au-dessus
## du pied (réduite pendant la croissance), souplesse, inclinaison permanente.
func _wind(t: int, trunk: bool) -> Color:
	var xf: Transform3D = trunk_xforms[t] if trunk else foliage_xforms[t]
	var k := maxf(tree_growth[t], 0.001) if t < tree_growth.size() else 1.0
	var flex := Vegetation.flex("pin")
	var idx := cell_of(t) if t < tree_growth.size() else -1
	if idx >= 0 and state[idx] == BURNT:
		flex *= 0.4   # chicot calciné : sec et raide
	if tree_damage[t] == TREE_BROKEN:
		flex *= 0.7
	return Vegetation.wind_data((xf.origin.y - tree_base[t].y) * k, flex, tree_lean[t], tree_lean_dir[t])


func _apply_wind(t: int) -> void:
	(tree_mm[t] as MultiMesh).set_instance_custom_data(tree_local[t], _wind(t, false))
	(trunk_mm[t] as MultiMesh).set_instance_custom_data(trunk_local[t], _wind(t, true))


func _update_fire_visuals() -> void:
	var keys := burning.keys()
	var n := 0
	var mn := Vector3(INF, 0, INF)
	var mx := Vector3(-INF, 0, -INF)
	var sum := Vector3.ZERO
	for idx in keys:
		if n + 2 > flames_mm.instance_count:
			break
		var p: Vector3 = cell_pos[idx]
		sum += p
		mn.x = minf(mn.x, p.x)
		mn.z = minf(mn.z, p.z)
		mx.x = maxf(mx.x, p.x)
		mx.z = maxf(mx.z, p.z)
		var j := Vector3(rng.randf_range(-1.5, 1.5), 0, rng.randf_range(-1.5, 1.5))
		# flamme au sol (herbes, broussailles)
		var s := rng.randf_range(0.8, 1.3) * (0.55 if damp_t[idx] > 0.0 else 1.0)
		flames_mm.set_instance_transform(n, Transform3D(Basis.from_scale(Vector3(4.5 * s, 3.2 * s, 1)), p + j))
		n += 1
		# feu de couronne : grandes flammes dans les arbres (bien plus basses si abattu)
		if tree_count[idx] > 0:
			var h := rng.randf_range(9.0, 16.0) * (0.45 if damp_t[idx] > 0.0 else 1.0)
			flames_mm.set_instance_transform(n, Transform3D(Basis.from_scale(Vector3(h * 0.5, h, 1)), p + j * 0.5 + Vector3(0, 2.0, 0)))
			n += 1
	flames_mm.visible_instance_count = n
	var count := keys.size()
	if count > 0:
		centroid = sum / count
		var ext := Vector3(maxf(4.0, (mx.x - mn.x) * 0.5), 2.0, maxf(4.0, (mx.z - mn.z) * 0.5))
		var w := GameState.wind_vector() * GameState.wind_speed
		smoke.global_position = centroid + Vector3(0, 8, 0)
		smoke.emission_box_extents = ext
		smoke.gravity = Vector3(w.x * 0.45, 0.6, w.y * 0.45)
		embers.global_position = centroid + Vector3(0, 6, 0)
		embers.emission_box_extents = ext
		embers.gravity = Vector3(w.x * 0.6, 1.5, w.y * 0.6)
		# colonne : grandit avec le feu et s'incline sous le vent
		var hgt := clampf(50.0 + count * 0.6, 50.0, 160.0)
		smoke_column.size = Vector3(ext.x * 2.0 + 20.0, hgt, ext.z * 2.0 + 20.0)
		var lean := Vector3(w.x, 0, w.y) * 0.08
		var up := (Vector3.UP + lean).normalized()
		var right := up.cross(Vector3.FORWARD).normalized()
		smoke_column.global_transform = Transform3D(Basis(right, up, right.cross(up)), centroid + up * hgt * 0.5 + Vector3(0, 4, 0))
		fire_light.global_position = centroid + Vector3(0, 10, 0)
		fire_light.omni_range = clampf(40.0 + count * 0.5, 40.0, 120.0)
	smoke.emitting = count > 0
	embers.emitting = count > 0
	smoke_column.visible = count > 0
	fire_light.visible = count > 0


# ------------------------------------------------------------------- API

func burning_count() -> int:
	return burning.size()


func burning_near(pos: Vector3, radius: float) -> Array:
	var out: Array = []
	for idx in burning.keys():
		var p: Vector3 = cell_pos[idx]
		if Vector2(p.x - pos.x, p.z - pos.z).length() <= radius:
			out.append(p)
	return out


func centroid_of(list: Array) -> Vector3:
	if list.is_empty():
		return Vector3.ZERO
	var s := Vector3.ZERO
	for p in list:
		s += p
	return s / list.size()


## Cellule en feu la plus proche, en évitant celles déjà ciblées par d'autres drones.
func find_target(from: Vector3, avoid: Array, avoid_radius: float = 22.0):
	var best := -1
	var best_score := INF
	for idx in burning.keys():
		var p: Vector3 = cell_pos[idx]
		var score := Vector2(p.x - from.x, p.z - from.z).length()
		for a in avoid:
			var av: Vector3 = a
			if Vector2(p.x - av.x, p.z - av.z).length() < avoid_radius:
				score += 80.0
		if score < best_score:
			best_score = score
			best = idx
	if best < 0:
		return null
	return cell_pos[best]


## Foyer à traiter par un drone (confinement) : de préférence une cellule du FRONT
## (voisine de végétation encore intacte), pas encore abattue, côté sous le vent,
## et à l'écart des cellules déjà visées par les autres drones.
@warning_ignore("integer_division")
func find_contain_target(from: Vector3, avoid: Array, avoid_radius: float = 22.0):
	var best := -1
	var best_score := INF
	var wind := GameState.wind_vector()
	var ws := GameState.wind_speed
	for idx in burning.keys():
		var p: Vector3 = cell_pos[idx]
		var score := Vector2(p.x - from.x, p.z - from.z).length()
		if damp_t[idx] > 0.0:
			score += 120.0 + damp_t[idx] * 4.0   # déjà abattu : moins prioritaire
		var i: int = idx % gw
		var j: int = idx / gw
		var front := false
		var downwind := 0.0
		for dj in [-1, 0, 1]:
			for di in [-1, 0, 1]:
				var ni: int = i + di
				var nj: int = j + dj
				if (di == 0 and dj == 0) or ni < 0 or nj < 0 or ni >= gw or nj >= gh:
					continue
				var nidx := nj * gw + ni
				if state[nidx] == FUEL and wet_t[nidx] <= 0.0 and retard_t[nidx] <= 0.0:
					front = true
					downwind = maxf(downwind, Vector2(di, dj).normalized().dot(wind))
		if not front:
			score += 60.0
		score -= downwind * ws * 6.0   # le front poussé par le vent d'abord
		for a in avoid:
			var av: Vector3 = a
			if Vector2(p.x - av.x, p.z - av.z).length() < avoid_radius:
				score += 80.0
		if score < best_score:
			best_score = score
			best = idx
	if best < 0:
		return null
	return cell_pos[best]


## Arrose une zone.
##   extinguish = true  (lances des pompiers) : éteint les cellules en feu et rend la
##                      végétation ininflammable un moment. Retourne le nb de cellules éteintes.
##   extinguish = false (largage d'un drone) : n'éteint rien ; abat les foyers (combustion
##                      et propagation ralenties) et humidifie la végétation. Retourne le nb
##                      de foyers abattus.
func apply_water(pos: Vector3, radius: float, extinguish := true) -> int:
	if not extinguish:
		return _apply_drone_water(pos, radius)
	var wet_duration := float(GameState.cfgv("fire", "wet_duration", 45.0))
	var put_out := 0
	var i0 := clampi(int(floor((pos.x - radius - origin.x) / CELL)), 0, gw - 1)
	var i1 := clampi(int(floor((pos.x + radius - origin.x) / CELL)), 0, gw - 1)
	var j0 := clampi(int(floor((pos.z - radius - origin.y) / CELL)), 0, gh - 1)
	var j1 := clampi(int(floor((pos.z + radius - origin.y) / CELL)), 0, gh - 1)
	for j in range(j0, j1 + 1):
		for i in range(i0, i1 + 1):
			var idx := j * gw + i
			if state[idx] == EMPTY or state[idx] == BURNT:
				continue
			var p := cell_pos[idx]
			if Vector2(p.x - pos.x, p.z - pos.z).length() > radius:
				continue
			if state[idx] == BURNING:
				burning.erase(idx)
				state[idx] = FUEL
				put_out += 1
				total_extinguished += 1
			wet_t[idx] = wet_duration
			wet[idx] = true
			m_herb[idx] = maxf(m_herb[idx], float(fuel["firemen"]))
			m_litter[idx] = maxf(m_litter[idx], float(fuel["firemen"]))
			_paint(idx)
	_update_fire_visuals()
	return put_out


func _apply_drone_water(pos: Vector3, radius: float) -> int:
	var damp_duration := float(GameState.cfgv("fire", "drone_damp_duration", 20.0))
	var retard_duration := float(GameState.cfgv("fire", "drone_retard_duration", 35.0))
	var abated := 0
	var i0 := clampi(int(floor((pos.x - radius - origin.x) / CELL)), 0, gw - 1)
	var i1 := clampi(int(floor((pos.x + radius - origin.x) / CELL)), 0, gw - 1)
	var j0 := clampi(int(floor((pos.z - radius - origin.y) / CELL)), 0, gh - 1)
	var j1 := clampi(int(floor((pos.z + radius - origin.y) / CELL)), 0, gh - 1)
	for j in range(j0, j1 + 1):
		for i in range(i0, i1 + 1):
			var idx := j * gw + i
			var p := cell_pos[idx]
			if Vector2(p.x - pos.x, p.z - pos.z).length() > radius:
				continue
			if state[idx] == BURNING:
				damp_t[idx] = damp_duration
				damped[idx] = true
				abated += 1
				total_contained += 1
			elif state[idx] == FUEL:
				retard_t[idx] = retard_duration
				retarded[idx] = true
				m_herb[idx] += float(fuel["drones"])
				m_litter[idx] += float(fuel["drones"]) * 0.6
				_paint(idx)
	_update_fire_visuals()
	return abated


## Allume la cellule combustible la plus proche de pos (rayon 30 m), si elle est assez
## sèche : après une pluie, sous la neige ou à la fonte, le feu ne prend pas.
func ignite_at(pos: Vector3) -> bool:
	var best := -1
	var bd := 30.0
	for idx in state.size():
		if state[idx] != FUEL:
			continue
		var p := cell_pos[idx]
		var d := Vector2(p.x - pos.x, p.z - pos.z).length()
		if d < bd:
			bd = d
			best = idx
	if best < 0:
		EventBus.log_msg("Aucune végétation combustible à cet endroit", "warn")
		return false
	var why := burn_refusal(best)
	if why != "":
		var cp := cell_pos[best]
		if GameState.sim_time - ignition_log_t > 1.0:
			ignition_log_t = GameState.sim_time
			EventBus.log_msg("Le feu ne prend pas en (%d, %d) : %s" % [int(cp.x), int(cp.z), why], "warn")
		EventBus.emit_event("ignition_failed", {"position": [snappedf(cp.x, 0.1), snappedf(cp.y, 0.1), snappedf(cp.z, 0.1)],
			"reason": why, "moisture": snappedf(effective_moisture(best) * 100.0, 0.1)})
		return false
	_ignite_cell(best)
	_update_fire_visuals()
	var c := cell_pos[best]
	EventBus.log_msg("Départ de feu en (%d, %d)" % [int(c.x), int(c.z)], "warn")
	EventBus.emit_event("fire_ignited", {"position": [snappedf(c.x, 0.1), snappedf(c.y, 0.1), snappedf(c.z, 0.1)]})
	return true


func ignite_random() -> bool:
	var candidates: Array = []
	var forest_left := false
	for idx in state.size():
		if state[idx] == FUEL and density[idx] > 0.5 and tree_count[idx] > 0:
			forest_left = true
			if can_burn(idx):
				candidates.append(idx)
	if candidates.is_empty():
		if not forest_left:
			EventBus.log_msg("Plus de végétation à enflammer", "warn")
		else:
			var why := "sol couvert de neige" if snow_covered() else "forêt trop humide (%d %% d'eau en moyenne, seuil %d %%)" \
				% [int(moisture_avg * 100.0), int(float(fuel["mx"]) * 100.0)]
			EventBus.log_msg("Aucun départ de feu possible : " + why, "warn")
			EventBus.emit_event("ignition_failed", {"reason": why, "moisture": snappedf(moisture_avg * 100.0, 0.1)})
		return false
	var idx: int = candidates[rng.randi() % candidates.size()]
	return ignite_at(cell_pos[idx])


# ------------------------------------------------------------ exploitation du bois (bûcherons)

## Indices des arbres de prairie : les seuls que les bûcherons ont le droit d'abattre.
func meadow_trees() -> Array:
	return range(meadow_first, tree_base.size())


## Vrai pour les arbres du massif forestier (zone protégée) : ils ne sont jamais abattus.
func is_protected(t: int) -> bool:
	return t < meadow_first or t >= tree_base.size()


func tree_scale(t: int) -> float:
	return (trunk_xforms[t] as Transform3D).basis.x.length()


func crown_width(t: int) -> float:
	return (foliage_xforms[t] as Transform3D).basis.x.length()


## Croissance d'un arbre de prairie : 0 = abattu (invisible), 1 = adulte.
## Les drones contournent l'arbre à sa taille du moment.
func set_tree_growth(t: int, g: float) -> void:
	if is_protected(t):
		push_warning("Arbre %d du massif forestier : zone protégée, coupe refusée" % t)
		return
	_change_growth(t, g)


func _change_growth(t: int, g: float) -> void:
	var old := tree_growth[t]
	tree_growth[t] = clampf(g, 0.0, 1.0)
	_apply_growth(t)
	var c := Vector2(tree_base[t].x, tree_base[t].z)
	if tree_growth[t] < old:   # arbre retiré : on refait les obstacles de son voisinage
		terrain.clear_obstacle_disc(c, crown_width(t))
		_restore_obstacles_near(c, crown_width(t))
	else:
		_add_tree_obstacle(t)


## Déplace le pied d'un arbre de prairie (jeune plant replanté à côté de la souche).
func move_tree(t: int, p: Vector3) -> void:
	if is_protected(t):
		push_warning("Arbre %d du massif forestier : zone protégée, déplacement refusé" % t)
		return
	var d := p - tree_base[t]
	trunk_xforms[t] = (trunk_xforms[t] as Transform3D).translated(d)
	foliage_xforms[t] = (foliage_xforms[t] as Transform3D).translated(d)
	tree_base[t] = p
	_apply_growth(t)


## Transformations de l'arbre réduites autour de son pied selon sa croissance.
func _apply_growth(t: int) -> void:
	var k := maxf(tree_growth[t], 0.001)
	var p := tree_base[t]
	for part in [[_crown_xform(t, cell_of(t)), tree_mm[t], tree_local[t]], [trunk_xforms[t], trunk_mm[t], trunk_local[t]]]:
		var xf: Transform3D = part[0]
		(part[1] as MultiMesh).set_instance_transform(part[2],
			Transform3D(Basis.from_scale(Vector3.ONE * k) * xf.basis, p + (xf.origin - p) * k))
	_apply_wind(t)


func _add_tree_obstacle(t: int) -> void:
	var g := tree_growth[t]
	if g <= 0.0:
		return
	var p := tree_base[t]
	terrain.add_obstacle_disc(Vector2(p.x, p.z), crown_width(t) * g, p.y + 11.5 * tree_scale(t) * g)


## Ré-enregistre les arbres (prairie et lisière du massif) qui débordent dans un disque vidé.
func _restore_obstacles_near(c: Vector2, r: float) -> void:
	var reach := r + 6.0
	for t in range(meadow_first, tree_base.size()):
		if Vector2(tree_base[t].x, tree_base[t].z).distance_to(c) < reach:
			_add_tree_obstacle(t)
	var i0 := maxi(0, int(floor((c.x - reach - origin.x) / CELL)))
	var i1 := mini(gw - 1, int(floor((c.x + reach - origin.x) / CELL)))
	var j0 := maxi(0, int(floor((c.y - reach - origin.y) / CELL)))
	var j1 := mini(gh - 1, int(floor((c.y + reach - origin.y) / CELL)))
	for j in range(j0, j1 + 1):
		for i in range(i0, i1 + 1):
			var idx := j * gw + i
			for t in range(tree_first[idx], tree_first[idx] + tree_count[idx]):
				_add_tree_obstacle(t)


# ------------------------------------------------------------ braconnage (coupe illégale)

## Cellule de l'incendie qui contient l'arbre t du massif (-1 pour un arbre de prairie).
func cell_of(t: int) -> int:
	if t >= meadow_first:
		return -1
	var b := tree_base[t]
	var i := int(floor((b.x - origin.x) / CELL))
	var j := int(floor((b.z - origin.y) / CELL))
	if i < 0 or j < 0 or i >= gw or j >= gh:
		return -1
	var idx := j * gw + i
	return idx if t >= tree_first[idx] and t < tree_first[idx] + tree_count[idx] else -1


## Arbres adultes du massif, sur une cellule saine (ni en feu ni brûlée), entre r_min et r_max de p.
func forest_trees_near(p: Vector2, r_min: float, r_max: float) -> Array:
	var out: Array = []
	var i0 := maxi(0, int(floor((p.x - r_max - origin.x) / CELL)))
	var i1 := mini(gw - 1, int(floor((p.x + r_max - origin.x) / CELL)))
	var j0 := maxi(0, int(floor((p.y - r_max - origin.y) / CELL)))
	var j1 := mini(gh - 1, int(floor((p.y + r_max - origin.y) / CELL)))
	for j in range(j0, j1 + 1):
		for i in range(i0, i1 + 1):
			var idx := j * gw + i
			if state[idx] != FUEL:
				continue
			for t in range(tree_first[idx], tree_first[idx] + tree_count[idx]):
				var d := Vector2(tree_base[t].x, tree_base[t].z).distance_to(p)
				if tree_growth[t] >= 1.0 and d >= r_min and d <= r_max:
					out.append(t)
	return out


## Coupe illégale d'un arbre du massif protégé (braconniers uniquement) : l'arbre
## disparaît et sa cellule perd du combustible (trouée de déforestation).
func fell_illegally(t: int) -> void:
	if t >= meadow_first or tree_growth[t] <= 0.0:
		return
	_change_growth(t, 0.0)
	total_poached += 1
	var idx := cell_of(t)
	if idx < 0:
		return
	var left := 0
	for k in range(tree_first[idx], tree_first[idx] + tree_count[idx]):
		if tree_growth[k] > 0.0:
			left += 1
	density[idx] *= 0.75 if left > 0 else 0.5
	if state[idx] == FUEL and density[idx] < 0.18:
		state[idx] = EMPTY
	_paint(idx)


# ------------------------------------------------------------ tempête (arbres cassés, déracinés)

## Au-delà des seuils (rafales comprises), chaque arbre risque de perdre des branches ou
## d'être déraciné. Arbres de lisière, isolés, grands ou calcinés : plus fragiles.
func _update_storm(delta: float) -> void:
	storm_report_t -= delta
	if storm_report_t <= 0.0 and (storm_report[0] > 0 or storm_report[1] > 0):
		EventBus.log_msg("Tempête : %d arbre(s) aux branches cassées, %d déraciné(s)" % storm_report, "warn")
		EventBus.emit_event("storm_damage", {"broken": storm_report[0], "uprooted": storm_report[1],
			"total_broken": total_broken, "total_uprooted": total_uprooted, "wind_gust": snappedf(Weather.gust, 0.1)})
		storm_report = [0, 0]
	storm_t += delta
	if storm_t < 1.0:
		return
	var dt := storm_t
	storm_t = 0.0
	var g := Weather.gust
	var t_break := float(Weather.val("arbres.seuils_ms.casse_branches", 20.0))
	var t_uproot := float(Weather.val("arbres.seuils_ms.deracinement", 24.0))
	if g < t_break:
		storm_budget = 0.0
		return
	if storm_report_t <= 0.0:
		storm_report_t = 10.0
	var dh := Weather.to_hours(dt)
	storm_budget = minf(storm_budget + dt * float(Weather.val("arbres.tempete.max_par_minute", 60)) / 60.0, 10.0)
	var p_break := float(Weather.val("arbres.tempete.casse_par_h", 0.06)) * dh * (1.0 + (g - t_break) / 3.0)
	var p_uproot := 0.0
	if g >= t_uproot:
		p_uproot = float(Weather.val("arbres.tempete.deracinement_par_h", 0.02)) * dh * (1.0 + (g - t_uproot) / 2.0)
	var edge_f := float(Weather.val("arbres.tempete.fragilite_lisiere", 2.0))
	var burnt_f := float(Weather.val("arbres.tempete.fragilite_calcine", 3.0))
	var camp = GameState.lumber
	var n := tree_base.size()
	var sample := mini(n, 800)
	var boost := float(n) / float(maxi(sample, 1))
	p_break *= boost
	p_uproot *= boost
	for _s in sample:
		if storm_budget < 1.0:
			break
		var t := rng.randi() % n
		if tree_growth[t] < 1.0 or tree_damage[t] == TREE_UPROOTED:
			continue
		if camp and (camp.reserved.has(t) or camp.growing.has(t)):
			continue   # arbre en cours d'exploitation par les bûcherons
		var idx := cell_of(t)
		var frag := 1.0 + (tree_scale(t) - 1.0) * 0.6
		if idx < 0 or density[idx] < 0.55:
			frag *= edge_f   # arbre isolé ou de lisière : exposé au vent
		if idx >= 0 and state[idx] == BURNT:
			frag *= burnt_f
		var roll := rng.randf()
		if roll < p_uproot * frag:
			_uproot(t, idx)
			storm_budget -= 1.0
		elif tree_damage[t] == TREE_OK and roll < (p_uproot + p_break) * frag:
			_break(t)
			storm_budget -= 1.0


## Branches cassées : couronne éclaircie, l'arbre reste penché dans le sens du vent.
func _break(t: int) -> void:
	tree_damage[t] = TREE_BROKEN
	tree_lean[t] = rng.randf_range(0.03, 0.09)
	var w := GameState.wind_vector()
	tree_lean_dir[t] = atan2(w.y, w.x) + rng.randf_range(-0.3, 0.3)
	_apply_growth(t)
	total_broken += 1
	storm_report[0] += 1


## Déracinement : l'arbre bascule sous le vent avec sa motte et reste couché au sol.
func _uproot(t: int, idx: int) -> void:
	var dir := GameState.wind_vector().rotated(rng.randf_range(-0.4, 0.4))
	var node := FelledTree.new()
	add_child(node)
	node.setup(self, t, dir)
	node.add_root_plate()
	if idx >= 0 and state[idx] == BURNT:
		node.set_burnt()
	tree_damage[t] = TREE_UPROOTED
	_change_growth(t, 0.0)
	total_uprooted += 1
	storm_report[1] += 1
	if idx >= 0:   # bois mort au sol : plus de combustible
		density[idx] = minf(1.0, density[idx] + 0.08)
	var b := Vector2(tree_base[t].x, tree_base[t].z)
	var entry := {"id": next_blockage_id, "tree": t, "node": node, "fall_t": 0.0,
		"a": b, "b": b + dir.normalized() * 11.5 * tree_scale(t), "edges": []}
	next_blockage_id += 1
	fallen.append(entry)
	if GameState.medical:   # quelqu'un sous l'arbre qui tombe ?
		GameState.medical.on_tree_fall(entry["a"], entry["b"])
	if network:
		entry["edges"] = network.block(entry["id"], entry["a"], entry["b"], float(Weather.val("arbres.piste_bloquee_distance_m", 2.6)))
		if not (entry["edges"] as Array).is_empty():
			var c: Vector2 = network.blockage_point(entry["id"])
			EventBus.log_msg("Arbre déraciné en travers de la piste en (%d, %d) : passage bloqué" % [int(c.x), int(c.y)], "warn")
			EventBus.emit_event("track_blocked", {"blockage_id": entry["id"], "position": [snappedf(c.x, 0.1),
				snappedf(terrain.height_at(c.x, c.y), 0.1), snappedf(c.y, 0.1)], "blocked_tracks": network.blockages.size()})


func _animate_falls(delta: float) -> void:
	for e in fallen:
		if e["fall_t"] < FALL_TIME and is_instance_valid(e["node"]):
			e["fall_t"] = minf(FALL_TIME, e["fall_t"] + delta)
			e["node"].set_fall(e["fall_t"] / FALL_TIME)


## Arbre couché qui bloque une piste (pour la mission de dégagement des bûcherons).
func blockage(id: int) -> Dictionary:
	for e in fallen:
		if e["id"] == id:
			return e
	return {}


func blocked_ids() -> Array:
	var out: Array = []
	for e in fallen:
		if not (e["edges"] as Array).is_empty():
			out.append(e["id"])
	return out


## Les bûcherons ont tronçonné et évacué l'arbre : la piste est rouverte.
func clear_blockage(id: int) -> void:
	for e in fallen:
		if e["id"] == id:
			if network:
				network.unblock(id)
			if is_instance_valid(e["node"]):
				e["node"].queue_free()
			fallen.erase(e)
			EventBus.log_msg("Piste dégagée : l'arbre tombé a été évacué", "info")
			EventBus.emit_event("track_cleared", {"blockage_id": id, "blocked_tracks": network.blockages.size() if network else 0})
			return
