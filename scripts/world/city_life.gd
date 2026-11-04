extends Node3D
## Vie urbaine : voitures qui circulent dans les rues et piétons sur les trottoirs.
##
## Voitures : conduite à droite, distance de sécurité, un seul véhicule à la fois
## dans un carrefour, et elles se rangent sur le côté au passage des pompiers.
## Piétons : font le tour des îlots sur les trottoirs, dans les deux sens,
## ralentissent derrière un piéton plus lent et marquent parfois une pause.
## Aux coins de rue, de petits groupes attendent au bord du trottoir pour traverser.
## Niveau de détail : seuls les piétons proches de la caméra sont redessinés à chaque
## image ; les plus lointains sont simulés moins souvent (la foule reste fluide).
## Rendu en MultiMesh (quelques appels de dessin pour des centaines d'éléments).

const LANE := 2.3              # décalage de la voie de droite / axe de la rue
const PULL_OVER := 3.5         # décalage quand on se range pour laisser passer les pompiers
const GAP := 7.5               # distance visée entre deux voitures arrêtées (centre à centre)
const HARD_GAP := 6.0          # jamais moins : les carrosseries (4,3 m) ne se touchent pas
const BRAKE := 8.0             # décélération de freinage (m/s²)
const PEOPLE_SCALE := 1.0      # taille réelle
const NEAR := 230.0            # au-delà (m), piétons simulés 1 pas sur FAR_STEP et non redessinés
const FAR_STEP := 4
const Models := preload("res://scripts/render/models.gd")
# couleurs réalistes (albédo) : carrosseries courantes, vêtements sobres
const CAR_COLORS := [Color(0.78, 0.78, 0.78), Color(0.03, 0.03, 0.035), Color(0.5, 0.51, 0.53), Color(0.22, 0.23, 0.24),
	Color(0.04, 0.07, 0.18), Color(0.42, 0.03, 0.03), Color(0.48, 0.44, 0.36), Color(0.05, 0.12, 0.08), Color(0.78, 0.78, 0.76)]
const CLOTHES := [Color(0.08, 0.1, 0.18), Color(0.04, 0.04, 0.045), Color(0.15, 0.15, 0.16), Color(0.55, 0.48, 0.36),
	Color(0.7, 0.7, 0.68), Color(0.2, 0.24, 0.14), Color(0.3, 0.06, 0.08), Color(0.18, 0.25, 0.38), Color(0.45, 0.3, 0.16),
	Color(0.5, 0.08, 0.06), Color(0.45, 0.55, 0.65)]
const TROUSERS := [Color(0.12, 0.16, 0.26), Color(0.04, 0.04, 0.045), Color(0.22, 0.22, 0.23), Color(0.4, 0.36, 0.26)]
const HAIR := [Color(0.03, 0.025, 0.02), Color(0.08, 0.05, 0.03), Color(0.18, 0.1, 0.05), Color(0.55, 0.42, 0.22), Color(0.45, 0.45, 0.44)]
const SKINS := [Color(0.78, 0.6, 0.5), Color(0.68, 0.5, 0.38), Color(0.45, 0.3, 0.2), Color(0.27, 0.17, 0.11)]

var net: Node3D
var city: Node3D
var rng := RandomNumberGenerator.new()
var cars: Array = []
var peds: Array = []
var reserved := {}             # nœud de carrefour -> voiture qui le traverse
var lanes := {}                # clé de voie (a, b) -> voitures engagées sur cette voie (recalculé à chaque pas)
var car_mm: MultiMesh
var ped_body_mm: MultiMesh
var ped_head_mm: MultiMesh
var ped_hair_mm: MultiMesh
var ped_leg_mm: MultiMesh
var ped_arm_mm: MultiMesh
var peds_by_block := {}        # îlot -> piétons qui en font le tour (fixe après création)
var cam_pos := Vector3.ZERO
var brake := BRAKE              # freinage réel : réduit par une chaussée glissante
var ped_pace := 1.0             # allure des piétons : pressée sous la pluie, prudente sur sol glissant
var umb_mm: MultiMesh           # parapluies
var presence_t := 0.0
var umbrellas_open := false
var wet_level := -1.0           # dernier assombrissement appliqué aux vêtements
const UMB_COLORS := [Color(0.03, 0.03, 0.035), Color(0.05, 0.08, 0.2), Color(0.45, 0.05, 0.06), Color(0.55, 0.48, 0.36),
	Color(0.12, 0.25, 0.15), Color(0.6, 0.6, 0.62)]
var road_speed := 1.0           # facteur de vitesse (Weather.speed_factor)
var tick := 0


class Car:
	var a := 0                 # nœud de départ de la rue
	var b := 0                 # nœud d'arrivée
	var s := 0.0               # avancement sur la voie
	var crossing := false      # en train de traverser le carrefour b
	var next := -1             # rue suivante (b -> next)
	var cross_from := Vector2.ZERO
	var cross_to := Vector2.ZERO
	var cross_t := 0.0
	var speed := 0.0
	var max_speed := 10.0
	var lateral := LANE
	var pos := Vector2.ZERO
	var heading := Vector2.RIGHT
	var color := Color.WHITE


class Ped:
	var rect := Rect2()
	var inset := 0.8
	var dirn := 1.0
	var u := 0.0
	var speed := 1.3
	var cur_speed := 1.3
	var pause_t := 0.0
	var phase := 0.0
	var pos := Vector2.ZERO
	var heading := Vector2.RIGHT
	var clothes := Color.WHITE
	var skin := Color.WHITE
	var trousers := Color.WHITE
	var hair := Color.WHITE
	var height := 1.0
	var block_key := Vector2i.ZERO
	var idle := false          # attend au coin de la rue (immobile)
	var presence := 0.0        # seuil de sortie : dehors si la fréquentation (heure, météo) le dépasse
	var hidden := false        # rentré chez lui (ni simulé ni dessiné)
	var umbrella := false      # possède un parapluie (ouvert sous la pluie)
	var umb_color := Color.BLACK
	var drawn := false
	var lod := 0               # décalage du pas de simulation lointaine


func setup(network: Node3D, c: Node3D, seed_val: int) -> void:
	net = network
	city = c
	rng.seed = seed_val + 555
	_spawn_cars(int(GameState.cfgv("city", "cars", 45)))
	_spawn_peds(int(GameState.cfgv("city", "pedestrians_per_block", 5)))
	_spawn_corner_groups(float(GameState.cfgv("city", "corner_groups", 0.6)))
	for p in peds:
		if p.idle:
			continue
		p.lod = rng.randi() % FAR_STEP
		if not peds_by_block.has(p.block_key):
			peds_by_block[p.block_key] = []
		peds_by_block[p.block_key].append(p)
	_build_visuals()


# ------------------------------------------------------------ voitures

func _lane_len(a: int, b: int) -> float:
	return _np(a).distance_to(_np(b)) - _cut() * 2.0


func _np(i: int) -> Vector2:
	return net.nodes[i]


func _cut() -> float:
	return city.road * 0.5 + 1.0


## Point de la voie a -> b à l'avancement s, décalé latéralement.
func _lane_point(a: int, b: int, s: float, lat: float) -> Vector2:
	var pa := _np(a)
	var dir := (_np(b) - pa).normalized()
	var right := Vector2(-dir.y, dir.x)
	return pa + dir * (_cut() + s) + right * lat


func _car_neighbors(n: int) -> Array:
	var out: Array = []
	for m in net.adj[n]:
		if net.is_car_edge(n, m):
			out.append(m)
	return out


func _spawn_cars(count: int) -> void:
	var city_nodes: Array = []
	for i in net.nodes.size():
		if net.kinds[i] == "city" and not _car_neighbors(i).is_empty():
			city_nodes.append(i)
	var tries := 0
	while cars.size() < count and tries < count * 30:
		tries += 1
		var a: int = city_nodes[rng.randi() % city_nodes.size()]
		var nb := _car_neighbors(a)
		var b: int = nb[rng.randi() % nb.size()]
		var ln := _lane_len(a, b)
		if ln < 4.0:
			continue
		var s := rng.randf_range(0.0, ln)
		var ok := true
		for o in cars:
			if o.a == a and o.b == b and absf(o.s - s) < GAP + 1.0:
				ok = false
				break
		if not ok:
			continue
		var c := Car.new()
		c.a = a
		c.b = b
		c.s = s
		c.max_speed = rng.randf_range(8.0, 13.0)
		c.speed = c.max_speed * 0.5
		c.color = CAR_COLORS[rng.randi() % CAR_COLORS.size()]
		c.pos = _lane_point(a, b, s, LANE)
		c.heading = (_np(b) - _np(a)).normalized()
		cars.append(c)


func _truck_near(p: Vector2, radius: float) -> bool:
	for t in GameState.fire_trucks + GameState.patrol_units:
		if t.moving and t.get("siren") != false and Vector2(t.global_position.x - p.x, t.global_position.z - p.y).length() < radius:
			return true
	return false


func _log_truck_near(p: Vector2, radius: float) -> bool:
	for t in GameState.lumber_trucks:
		if t.on_street and Vector2(t.global_position.x - p.x, t.global_position.z - p.y).length() < radius:
			return true
	return false


func _update_car(c: Car, dt: float) -> void:
	var target := c.max_speed * road_speed   # chaussée mouillée, enneigée ou verglacée, visibilité
	# on se range pour les pompiers, sauf au milieu d'un carrefour : on le libère d'abord
	var yielding := not c.crossing and _truck_near(c.pos, 24.0)
	var want_lat := PULL_OVER if yielding else LANE
	c.lateral = move_toward(c.lateral, want_lat, dt * 1.5)
	if yielding:
		target = 0.0   # on se range et on s'arrête : les pompiers passent
	if not c.crossing and _log_truck_near(c.pos, 12.0):
		target = 0.0   # un grumier traverse la rue (sortie de la scierie) : on attend
	if not c.crossing:
		var ln := _lane_len(c.a, c.b)
		# véhicule devant sur la même voie : vitesse qui permet de s'arrêter à temps
		var gap := _gap_ahead(c, ln)
		if gap < INF:
			target = minf(target, sqrt(2.0 * brake * maxf(gap - GAP, 0.0)))
		# fin de voie : demander le carrefour
		if c.s >= ln - 0.05:
			c.s = ln
			if c.next < 0:
				var nb := _car_neighbors(c.b)
				if nb.size() > 1:
					nb.erase(c.a)
				c.next = nb[rng.randi() % nb.size()]
			if _can_cross(c):
				reserved[c.b] = c
				c.crossing = true
				c.cross_from = _lane_point(c.a, c.b, ln, c.lateral)
				c.cross_to = _lane_point(c.b, c.next, 0.0, LANE)
				c.cross_t = 0.0
			else:
				target = 0.0
		elif c.s > ln - 6.0:
			target = minf(target, 6.0)   # on ralentit à l'approche du carrefour
	c.speed = move_toward(c.speed, target, dt * (brake if target < c.speed else 3.5 * road_speed))
	if c.crossing:
		var seg_len := maxf(c.cross_from.distance_to(c.cross_to), 0.1)
		c.cross_t += c.speed * dt / seg_len
		var np := c.cross_from.lerp(c.cross_to, minf(c.cross_t, 1.0))
		_face(c, np)
		if c.cross_t >= 1.0:
			reserved.erase(c.b)
			c.crossing = false
			c.a = c.b
			c.b = c.next
			c.next = -1
			c.s = 0.0
	elif c.s < _lane_len(c.a, c.b):
		var ln2 := _lane_len(c.a, c.b)
		var ns := minf(c.s + c.speed * dt, ln2)
		var gap2 := _gap_ahead(c, ln2)
		if gap2 < INF and ns > c.s + gap2 - HARD_GAP:
			ns = maxf(c.s, c.s + gap2 - HARD_GAP)   # contrainte stricte : pas de chevauchement
			c.speed = 0.0
		c.s = ns
		_face(c, _lane_point(c.a, c.b, c.s, c.lateral))


func _lane_key(a: int, b: int) -> int:
	return a * 65536 + b


## Distance au véhicule qui précède sur la même voie (INF si personne).
func _gap_ahead(c: Car, ln: float) -> float:
	var gap := INF
	for o in lanes.get(_lane_key(c.a, c.b), []):
		if o == c or o.a != c.a or o.b != c.b:
			continue
		if o.crossing:
			# il tourne dans le carrefour : distance réellement parcourue depuis la fin de voie
			gap = minf(gap, ln - c.s + o.cross_t * o.cross_from.distance_to(o.cross_to))
		elif o.s > c.s or (o.s == c.s and o.get_instance_id() > c.get_instance_id()):
			gap = minf(gap, o.s - c.s)
	return gap


func _can_cross(c: Car) -> bool:
	if reserved.has(c.b) and reserved[c.b] != c:
		return false
	if _truck_near(_np(c.b), 30.0):
		return false
	# la voie suivante doit avoir de la place à son entrée
	for o in lanes.get(_lane_key(c.b, c.next), []):
		if o != c and not o.crossing and o.a == c.b and o.b == c.next and o.s < GAP:
			return false
	return true


func _face(c: Car, np: Vector2) -> void:
	var mv := np - c.pos
	if mv.length() > 0.001:
		c.heading = c.heading.lerp(mv.normalized(), 0.25).normalized()
	c.pos = np


# ------------------------------------------------------------ piétons

func _spawn_peds(per_block: int) -> void:
	for key in city.block_kind:
		var kind: String = city.block_kind[key]
		if kind == "station":
			continue
		var r: Rect2 = city.block_rect(key)
		var count := per_block + rng.randi_range(-2, 2)
		# dans les parcs, des promeneurs suivent en plus l'allée intérieure
		var strollers := per_block / 2 if kind == "park" else 0
		for k in count + strollers:
			var p := Ped.new()
			p.block_key = key
			p.dirn = 1.0 if rng.randf() < 0.5 else -1.0
			# chaque sens a sa file : les piétons se croisent sans se traverser
			if k < count:
				p.inset = 0.7 if p.dirn > 0.0 else 1.5
			else:
				p.inset = 7.0 if p.dirn > 0.0 else 7.8
			p.rect = r.grow(-p.inset)
			p.u = rng.randf_range(0.0, _perimeter(p.rect))
			p.speed = rng.randf_range(1.0, 1.7)
			p.cur_speed = p.speed
			p.phase = rng.randf() * TAU
			_dress(p)
			p.pos = _rect_point(p.rect, p.u)
			peds.append(p)


func _dress(p: Ped) -> void:
	p.clothes = CLOTHES[rng.randi() % CLOTHES.size()] * rng.randf_range(0.85, 1.1)
	p.clothes.a = 1.0
	p.skin = SKINS[rng.randi() % SKINS.size()]
	p.trousers = TROUSERS[rng.randi() % TROUSERS.size()]
	p.hair = HAIR[rng.randi() % HAIR.size()]
	p.height = rng.randf_range(0.92, 1.08)   # 1,60 m à 1,90 m
	p.presence = rng.randf()
	p.umbrella = rng.randf() < float(Weather.val("personnes.parapluie", 0.85))
	p.umb_color = UMB_COLORS[rng.randi() % UMB_COLORS.size()]


## Petits groupes (1 à 3 personnes) qui attendent au bord du trottoir, à l'angle des
## îlots, tournés vers la chaussée : hors des files des marcheurs (retrait >= 0,7 m).
func _spawn_corner_groups(prob: float) -> void:
	for key in city.block_kind:
		if city.block_kind[key] == "station":
			continue
		var r: Rect2 = city.block_rect(key)
		for corner: Vector2 in [Vector2(0, 0), Vector2(1, 0), Vector2(0, 1), Vector2(1, 1)]:
			if rng.randf() > prob:
				continue
			var cpt := r.position + r.size * corner
			var inward := Vector2(1.0 if corner.x == 0.0 else -1.0, 1.0 if corner.y == 0.0 else -1.0)
			# côté de l'angle où l'on attend : le long de x (face à la rue est-ouest) ou de z
			var along_x := rng.randf() < 0.5
			var n := rng.randi_range(1, 3)
			for k in n:
				var p := Ped.new()
				p.idle = true
				p.block_key = key
				p.cur_speed = 0.0
				var along := 1.4 + k * 0.62 + rng.randf_range(-0.1, 0.1)
				var curb := 0.32
				if along_x:
					p.pos = cpt + Vector2(inward.x * along, inward.y * curb)
					p.heading = Vector2(0, -inward.y)   # face à la chaussée
				else:
					p.pos = cpt + Vector2(inward.x * curb, inward.y * along)
					p.heading = Vector2(-inward.x, 0)
				p.heading = p.heading.rotated(rng.randf_range(-0.35, 0.35))
				_dress(p)
				peds.append(p)


func _perimeter(r: Rect2) -> float:
	return 2.0 * (r.size.x + r.size.y)


## Point du contour du rectangle à l'abscisse curviligne u.
func _rect_point(r: Rect2, u: float) -> Vector2:
	u = fposmod(u, _perimeter(r))
	var w := r.size.x
	var h := r.size.y
	if u < w:
		return r.position + Vector2(u, 0.0)
	u -= w
	if u < h:
		return r.position + Vector2(w, u)
	u -= h
	if u < w:
		return r.position + Vector2(w - u, h)
	u -= w
	return r.position + Vector2(0.0, h - u)


func _update_ped(p: Ped, dt: float, same_block: Array) -> void:
	if p.pause_t > 0.0:
		p.pause_t -= dt
		p.cur_speed = 0.0
		return
	if rng.randf() < dt * 0.02:
		p.pause_t = rng.randf_range(2.0, 6.0)   # regarde une vitrine, attend quelqu'un...
	var target := p.speed * ped_pace
	var per := _perimeter(p.rect)
	for o in same_block:
		if o == p or o.dirn != p.dirn or o.inset != p.inset:
			continue
		var ahead := fposmod((o.u - p.u) * p.dirn, per)
		if ahead < 1.6:
			target = minf(target, o.cur_speed if ahead > 0.9 else 0.0)
	p.cur_speed = move_toward(p.cur_speed, target, dt * 2.0)
	p.u += p.cur_speed * p.dirn * dt
	var np := _rect_point(p.rect, p.u)
	var mv := np - p.pos
	if mv.length() > 0.0005:
		p.heading = p.heading.lerp(mv.normalized(), 0.3).normalized()
	p.pos = np
	p.phase += p.cur_speed * dt * 5.0


# ------------------------------------------------------------ boucle

func _physics_process(dt: float) -> void:
	if dt <= 0.0:
		return
	road_speed = Weather.speed_factor("city")
	brake = BRAKE * clampf(Weather.road_grip() / float(Weather.val("routes.adherence.sec", 0.8)), 0.15, 1.0)
	lanes.clear()
	for c in cars:
		var k := _lane_key(c.a, c.b)
		if not lanes.has(k):
			lanes[k] = []
		lanes[k].append(c)
	for c in cars:
		_update_car(c, dt)
	tick += 1
	var near2 := NEAR * NEAR
	for key in peds_by_block:
		var group: Array = peds_by_block[key]
		for p in group:
			if p.hidden:
				continue
			var dx: float = p.pos.x - cam_pos.x
			var dz: float = p.pos.y - cam_pos.z
			if dx * dx + dz * dz < near2:
				_update_ped(p, dt, group)
			elif (tick + p.lod) % FAR_STEP == 0:
				_update_ped(p, dt * FAR_STEP, group)   # loin de la caméra : pas plus grand, moins souvent


func _process(delta: float) -> void:
	var cam := get_viewport().get_camera_3d()
	if cam:
		cam_pos = cam.global_position
	presence_t -= delta
	if presence_t <= 0.0:
		presence_t = 1.0
		_update_presence()
	_draw_cars()
	_draw_peds()


## Fréquentation des trottoirs (heure, météo, data/world_states.json -> personnes) : un piéton
## ne sort ou ne rentre que loin de la caméra, pour ne jamais « apparaître » sous nos yeux.
## Sous la pluie : parapluies ouverts et pas pressé ; sur sol glissant : pas prudent.
func _update_presence() -> void:
	var target := Weather.pedestrian_presence()
	var far2 := 70.0 * 70.0
	var raining: bool = GameState.raining and Weather.rain_mm_h > 0.3
	ped_pace = (float(Weather.val("personnes.allure_pluie", 1.25)) if raining else 1.0) \
		* clampf(sqrt(Weather.road_grip() / float(Weather.val("routes.adherence.sec", 0.8))), float(Weather.val("personnes.allure_glissant_min", 0.6)), 1.0)
	var refresh := raining != umbrellas_open
	umbrellas_open = raining
	for p in peds:
		var out: bool = p.presence < target
		var dx: float = p.pos.x - cam_pos.x
		var dz: float = p.pos.y - cam_pos.z
		if out == p.hidden and dx * dx + dz * dz > far2:
			p.hidden = not out
			p.drawn = false
		if refresh:
			p.drawn = false
	# vêtements assombris par la pluie
	var wet := snappedf(Weather.ground_water if raining or Weather.ground_water > 0.3 else 0.0, 0.25)
	if wet != wet_level:
		wet_level = wet
		var k := 1.0 - float(Weather.val("personnes.vetements_mouilles", 0.3)) * wet
		for i in peds.size():
			var p: Ped = peds[i]
			ped_body_mm.set_instance_color(i, p.clothes * k)
			ped_arm_mm.set_instance_color(i * 2, p.clothes * k)
			ped_arm_mm.set_instance_color(i * 2 + 1, p.clothes * k)
			ped_leg_mm.set_instance_color(i * 2, p.trousers * k)
			ped_leg_mm.set_instance_color(i * 2 + 1, p.trousers * k)


func _basis_from(h: Vector2) -> Basis:
	return Basis(Vector3.UP, atan2(-h.x, -h.y))   # -Z du modèle = sens de marche


func _xf(bas: Basis, size: Vector3, origin: Vector3) -> Transform3D:
	return Transform3D(bas * Basis.from_scale(size), origin)


func _draw_cars() -> void:
	for k in cars.size():
		var c: Car = cars[k]
		car_mm.set_instance_transform(k, Transform3D(_basis_from(c.heading), Vector3(c.pos.x, city.ROAD_TOP, c.pos.y)))


## Silhouette humaine (1,75 m) : jambes et bras articulés, balancement opposé.
func _draw_peds() -> void:
	var near2 := NEAR * NEAR
	var zero := Transform3D(Basis.from_scale(Vector3.ONE * 0.0001), Vector3(0, -100, 0))
	for k in peds.size():
		var p: Ped = peds[k]
		if p.hidden:
			if not p.drawn:   # rentré : instances repliées hors de vue
				p.drawn = true
				for mm in [ped_body_mm, ped_head_mm, ped_hair_mm, umb_mm]:
					mm.set_instance_transform(k, zero)
				for side in 2:
					ped_leg_mm.set_instance_transform(k * 2 + side, zero)
					ped_arm_mm.set_instance_transform(k * 2 + side, zero)
			continue
		if p.drawn:
			if p.idle:
				continue   # immobile : déjà en place
			var dx: float = p.pos.x - cam_pos.x
			var dz: float = p.pos.y - cam_pos.z
			if dx * dx + dz * dz > near2:
				continue   # trop loin pour distinguer le pas : on garde la dernière pose
		p.drawn = true
		var sc := PEOPLE_SCALE * p.height
		var bas := _basis_from(p.heading)
		var o := Vector3(p.pos.x, city.SIDEWALK_TOP, p.pos.y)
		var walking := p.cur_speed > 0.1
		var bob := absf(sin(p.phase)) * 0.035 * sc if walking else 0.0
		var up := Vector3(0, bob, 0)
		ped_body_mm.set_instance_transform(k, _xf(bas, Vector3(0.36, 0.38, 0.22) * sc, o + Vector3(0, 1.2 * sc, 0) + up))
		var head_c := o + Vector3(0, 1.63 * sc, 0) + up
		ped_head_mm.set_instance_transform(k, _xf(bas, Vector3(0.2, 0.2, 0.21) * sc, head_c))
		ped_hair_mm.set_instance_transform(k, _xf(bas, Vector3(0.2, 0.22, 0.21) * sc, head_c + Vector3(0, 0.02 * sc, 0) + bas * Vector3(0, 0, 0.012)))
		var swing := sin(p.phase) * 0.45 if walking else 0.0
		for side in 2:
			var sgn := 1.0 if side == 0 else -1.0
			var lb := bas * Basis(Vector3.RIGHT, swing * sgn)
			var hip := o + Vector3(0, 0.9 * sc, 0) + bas * Vector3(0.09 * sgn * sc, 0, 0) + up
			ped_leg_mm.set_instance_transform(k * 2 + side, _xf(lb, Vector3(0.15, 0.43, 0.15) * sc, hip))
			var ab := bas * Basis(Vector3.RIGHT, -swing * sgn * 0.8) * Basis(Vector3.FORWARD, 0.06 * sgn)
			var holding: bool = umbrellas_open and p.umbrella and side == 0
			if holding:   # bras droit levé : tient le manche du parapluie
				ab = bas * Basis(Vector3.RIGHT, -1.25)
			var shoulder := o + Vector3(0, 1.45 * sc, 0) + bas * Vector3(0.22 * sgn * sc, 0, 0) + up
			ped_arm_mm.set_instance_transform(k * 2 + side, _xf(ab, Vector3(0.1, 0.33, 0.1) * sc, shoulder))
		if umbrellas_open and p.umbrella:
			# parapluie ouvert au-dessus de la tête, un peu incliné face au vent et à la marche
			var w := GameState.wind_vector() * clampf(Weather.gust * 0.02, 0.0, 0.3)
			var tilt := Basis(Vector3(-w.y, 0, w.x).normalized() if w.length() > 0.01 else Vector3.RIGHT, w.length())
			umb_mm.set_instance_transform(k, Transform3D(tilt * bas * Basis.from_scale(Vector3.ONE * sc),
				o + Vector3(0, 1.98 * sc, 0) + up + bas * Vector3(0.12 * sc, 0, -0.12 * sc)))
		else:
			umb_mm.set_instance_transform(k, zero)


# ------------------------------------------------------------ visuel

func _mm(node_name: String, mesh: Mesh, count: int, colors: Array, rough := 0.85) -> MultiMesh:
	var mm := MultiMesh.new()
	mm.transform_format = MultiMesh.TRANSFORM_3D
	mm.use_colors = true
	mm.mesh = mesh
	mm.instance_count = count
	for k in count:
		mm.set_instance_color(k, colors[k] if k < colors.size() else Color(0.1, 0.1, 0.1))
	var mi := MultiMeshInstance3D.new()
	mi.name = node_name
	mi.multimesh = mm
	var m := StandardMaterial3D.new()
	m.vertex_color_use_as_albedo = true
	m.roughness = rough
	mi.material_override = m
	add_child(mi)
	return mm


func _build_visuals() -> void:
	# voitures : un seul MultiMesh, les matériaux sont portés par les surfaces du modèle
	car_mm = MultiMesh.new()
	car_mm.transform_format = MultiMesh.TRANSFORM_3D
	car_mm.use_colors = true
	car_mm.mesh = Models.car_mesh()
	car_mm.instance_count = cars.size()
	for k in cars.size():
		car_mm.set_instance_color(k, cars[k].color)
	var cmi := MultiMeshInstance3D.new()
	cmi.name = "Cars"
	cmi.multimesh = car_mm
	add_child(cmi)

	var clothes: Array = []
	var skins: Array = []
	var hair: Array = []
	var legs: Array = []
	var arms: Array = []
	for p in peds:
		clothes.append(p.clothes)
		skins.append(p.skin)
		hair.append(p.hair)
		legs.append(p.trousers)
		legs.append(p.trousers)
		arms.append(p.clothes)
		arms.append(p.clothes)
	ped_body_mm = _mm("PedBodies", Models.torso_mesh(), peds.size(), clothes)
	ped_head_mm = _mm("PedHeads", Models.head_mesh(), peds.size(), skins, 0.6)
	ped_hair_mm = _mm("PedHair", Models.hair_mesh(), peds.size(), hair, 0.7)
	ped_leg_mm = _mm("PedLegs", Models.limb_mesh(), peds.size() * 2, legs)
	ped_arm_mm = _mm("PedArms", Models.limb_mesh(), peds.size() * 2, arms)
	var umbs: Array = []
	for p in peds:
		umbs.append(p.umb_color)
	umb_mm = _mm("Umbrellas", Models.umbrella_mesh(), peds.size(), umbs, 0.6)
	((get_node("Umbrellas") as MultiMeshInstance3D).material_override as StandardMaterial3D).cull_mode = BaseMaterial3D.CULL_DISABLED   # toile vue de dessous
	var hidden0 := Transform3D(Basis.from_scale(Vector3.ONE * 0.0001), Vector3(0, -100, 0))
	for k in peds.size():
		umb_mm.set_instance_transform(k, hidden0)
	_draw_cars()
	_draw_peds()
