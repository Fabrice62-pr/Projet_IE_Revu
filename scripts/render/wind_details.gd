extends Node3D
## Détails animés par le vent (data/world_states.json -> details) :
##  - drapeaux (flag.gdshader) : orientés dans le sens du vent, ils pendent par calme et se
##    déploient en claquant quand il forcit ;
##  - manche à air de la base des drones : tourne avec le vent, se gonfle de la position pendante
##    à l'horizontale (entièrement gonflée vers 8 m/s) ;
##  - balançoires et hamacs des parcs : légère oscillation au vent, franche quand quelqu'un s'y
##    balance ;
##  - jets des fontaines emportés par le vent.

const FLAG_SHADER := preload("res://scripts/render/shaders/flag.gdshader")

var windsock: Node3D = null
var _yaw := 0.0


## Drapeau en haut d'un mât : top = haut de la hampe. pattern 0 = uni + emblème carré,
## 1 = trois bandes verticales (a, c, b), 2 = étoile à cinq branches (b sur a).
static func make_flag(parent: Node3D, top: Vector3, length: float, height: float, pattern: int,
		a: Color, b: Color, c := Color(0.95, 0.95, 0.95)) -> Node3D:
	var pivot := Node3D.new()
	pivot.name = "FlagPivot"
	pivot.position = top - Vector3(0, height * 0.5, 0)
	pivot.add_to_group("wind_flags")
	parent.add_child(pivot)
	var pm := PlaneMesh.new()
	pm.orientation = PlaneMesh.FACE_Z
	pm.size = Vector2(length, height)
	pm.center_offset = Vector3(length * 0.5, 0, 0)
	pm.subdivide_width = 18
	pm.subdivide_depth = 4
	var m := ShaderMaterial.new()
	m.shader = FLAG_SHADER
	m.set_shader_parameter("length", length)
	m.set_shader_parameter("height", height)
	m.set_shader_parameter("pattern", pattern)
	m.set_shader_parameter("color_a", a)
	m.set_shader_parameter("color_b", b)
	m.set_shader_parameter("color_c", c)
	m.set_shader_parameter("deploy_ms", float(Weather.val("details.drapeau_deploye_ms", 7.0)))
	var mi := MeshInstance3D.new()
	mi.mesh = pm
	mi.material_override = m
	mi.extra_cull_margin = length
	pivot.add_child(mi)
	return pivot


## Manche à air (bandes orange et blanches) sur un mât de 6 m au point p.
func build_windsock(p: Vector3) -> void:
	var pole := MeshInstance3D.new()
	var cm := CylinderMesh.new()
	cm.top_radius = 0.05
	cm.bottom_radius = 0.08
	cm.height = 6.0
	pole.mesh = cm
	pole.material_override = _mat(Color(0.85, 0.85, 0.85), 0.35)
	pole.position = p + Vector3(0, 3.0, 0)
	add_child(pole)
	windsock = Node3D.new()
	windsock.name = "Windsock"
	windsock.position = p + Vector3(0, 5.9, 0)
	add_child(windsock)
	# cinq tronçons coniques le long de +x : de 0,35 m de rayon (anneau) à 0,15 m (bout)
	for k in 5:
		var seg := MeshInstance3D.new()
		var sm := CylinderMesh.new()
		sm.bottom_radius = lerpf(0.35, 0.17, k / 5.0)
		sm.top_radius = lerpf(0.35, 0.17, (k + 1) / 5.0)
		sm.height = 0.5
		sm.radial_segments = 12
		sm.rings = 1
		seg.mesh = sm
		seg.material_override = _mat(Color(1.0, 0.42, 0.05) if k % 2 == 0 else Color(0.95, 0.95, 0.95), 0.8)
		seg.rotation.z = -PI * 0.5
		seg.position = Vector3(0.25 + k * 0.5, 0, 0)
		windsock.add_child(seg)


func _mat(c: Color, rough: float) -> StandardMaterial3D:
	var m := StandardMaterial3D.new()
	m.albedo_color = c
	m.roughness = rough
	m.cull_mode = BaseMaterial3D.CULL_DISABLED
	return m


func _process(delta: float) -> void:
	var w := GameState.wind_vector()
	var v := Weather.gust
	var t := GameState.sim_time
	# cap vers lequel souffle le vent : +x local des drapeaux et de la manche à air
	_yaw = lerp_angle(_yaw, atan2(-w.y, w.x), clampf(delta * 1.5, 0.0, 1.0))
	for f in get_tree().get_nodes_in_group("wind_flags"):
		(f as Node3D).rotation.y = _yaw + sin(t * 1.3 + (f as Node3D).position.x) * 0.06 * clampf(v / 6.0, 0.2, 1.0)
	if windsock:
		var lift := smoothstep(0.3, float(Weather.val("details.manche_deployee_ms", 8.0)), v)
		windsock.rotation = Vector3(0, _yaw + sin(t * 2.1) * 0.08 * lift, -(1.0 - lift) * 1.25 + sin(t * 3.7) * 0.04 * lift)
	# balançoires (pendule ~0,35 Hz) et hamacs : au vent, et franchement s'ils sont occupés
	for s in get_tree().get_nodes_in_group("park_swings"):
		var ph: float = s.get_meta("phase", 0.0)
		var amp := clampf(0.01 + v * 0.006, 0.0, 0.2) + (0.5 if s.get_meta("occupied", false) else 0.0)
		(s as Node3D).rotation.x = sin(t * 2.27 + ph) * amp
	for h in get_tree().get_nodes_in_group("park_hammocks"):
		var ph2: float = h.get_meta("phase", 0.0)
		(h as Node3D).rotation.x = sin(t * 1.4 + ph2) * clampf(0.02 + v * 0.005, 0.0, 0.15)
	for j in get_tree().get_nodes_in_group("fountain_jets"):
		(j as CPUParticles3D).gravity = Vector3(w.x * v * 0.35, -9.8, w.y * v * 0.35)
