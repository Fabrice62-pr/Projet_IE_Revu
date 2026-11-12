extends RefCounted
## Carte 2D du monde pour le dashboard : calculée à partir des DONNÉES de la génération
## (pas une capture d'écran), donc identique pour une même graine et disponible même sans
## affichage (mode headless).
##
##  - fond raster PNG (relief ombré, prairie, forêt selon sa densité, eau, ville) ;
##  - couches vectorielles : îlots et rues, routes et pistes, lieux (base des drones, caserne,
##    hôpital, commissariat, maison forestière, scierie, lac, bassin DFCI, parcs) ;
##  - grille de la forêt (origine, taille des cellules) pour la couche « feu » du dashboard.
##
## Repère : x vers l'Est, z vers le Sud (comme dans la scène 3D), en mètres.

const HALF := 600.0        # la carte jouable fait 1200 m de côté, centrée sur l'origine
const RES := 400           # pixels de côté du fond raster (3 m par pixel)

const C_MEADOW := Color(0.155, 0.190, 0.150)
const C_FOREST_LIGHT := Color(0.105, 0.175, 0.115)
const C_FOREST_DENSE := Color(0.045, 0.105, 0.065)
const C_WATER := Color(0.105, 0.215, 0.300)
const C_CITY := Color(0.255, 0.265, 0.275)   # rues : les îlots (couche vectorielle) sont plus sombres
const C_BASE := Color(0.185, 0.195, 0.185)


static func _v2(p: Vector2) -> Array:
	return [snappedf(p.x, 0.1), snappedf(p.y, 0.1)]


static func _rect(r: Rect2) -> Array:
	return [snappedf(r.position.x, 0.1), snappedf(r.position.y, 0.1), snappedf(r.size.x, 0.1), snappedf(r.size.y, 0.1)]


static func build(main: Node) -> Dictionary:
	var t0 := Time.get_ticks_msec()
	var terrain: Node3D = GameState.terrain
	var forest: Node3D = GameState.fire
	var city: Node3D = main.get_node_or_null("City")
	var network: Node3D = main.get_node_or_null("RoadNetwork")
	var meta := {"bounds": [-HALF, -HALF, HALF, HALF], "seed": GameState.seed_value, "res": RES}
	var png := _raster(terrain, forest)

	# --- ville : îlots (type d'occupation) et rues
	if city:
		var blocks: Array = []
		for ci in city.cols:
			for ri in city.rows:
				var k := Vector2i(ci, ri)
				blocks.append(_rect(city.block_rect(k)) + [str(city.block_kind.get(k, "buildings"))])
		meta["blocks"] = blocks
		var streets: Array = []
		var xs: Array = city.road_xs
		var zs: Array = city.road_zs
		for x in xs:
			streets.append([snappedf(x, 0.1), snappedf(zs[0], 0.1), snappedf(x, 0.1), snappedf(zs[zs.size() - 1], 0.1)])
		for z in zs:
			streets.append([snappedf(xs[0], 0.1), snappedf(z, 0.1), snappedf(xs[xs.size() - 1], 0.1), snappedf(z, 0.1)])
		meta["streets"] = streets
		meta["street_width"] = city.road

	# --- routes hors ville et pistes forestières
	if network:
		var segs: Array = []
		for s in network.segments:
			segs.append(_v2(s[0]) + _v2(s[1]) + [str(s[2])])
		meta["segments"] = segs

	# --- lieux
	var places: Array = []
	places.append({"kind": "base", "name": "Base des drones", "center": _v2(terrain.base_pos2), "radius": terrain.base_radius})
	if city:
		places.append({"kind": "fire_station", "name": "Caserne des pompiers", "rect": _rect(city.station_rect)})
		var lm: Dictionary = city.landmarks
		if lm.has("hospital"):
			places.append({"kind": "hospital", "name": "Hôpital", "rect": _rect(city.lot_rect(lm["hospital"]))})
		if lm.has("police"):
			places.append({"kind": "police", "name": "Commissariat", "rect": _rect(city.lot_rect(lm["police"]))})
	places.append({"kind": "rangers", "name": "Maison forestière", "rect": _rect(Rect2(terrain.ranger_center - terrain.ranger_size * 0.5, terrain.ranger_size))})
	if GameState.lumber:
		places.append({"kind": "sawmill", "name": "Scierie", "rect": _rect(GameState.lumber.lot)})
	places.append({"kind": "lake", "name": "Lac", "center": _v2(terrain.lake_center2), "radius": terrain.lake_radius})
	places.append({"kind": "basin", "name": "Bassin DFCI", "rect": _rect(Rect2(terrain.basin_center - Vector2.ONE * terrain.basin_size * 0.5, Vector2.ONE * terrain.basin_size))})
	for i in terrain.park_zones.size():
		var zones: Array = []
		var c := Vector2.ZERO
		for k in terrain.park_zones[i]:
			var z: Array = terrain.park_zones[i][k]
			zones.append({"zone": str(k), "center": _v2(z[0]), "radius": z[1]})
			c += z[0]
		c /= maxf(1.0, float(zones.size()))
		places.append({"kind": "park", "index": i, "name": "Parc de loisirs n°%d" % (i + 1), "center": _v2(c), "zones": zones})
	meta["places"] = places
	meta["forest_rect"] = _rect(terrain.forest_rect)
	meta["city_rect"] = _rect(terrain.city_rect)

	# --- grille de la forêt (couche feu)
	if forest:
		meta["fire_grid"] = {"origin": _v2(forest.origin), "cell": forest.CELL, "w": forest.gw, "h": forest.gh}
	meta["build_ms"] = Time.get_ticks_msec() - t0
	return {"png": Marshalls.raw_to_base64(png), "meta": meta}


## Fond de carte : occupation du sol + relief ombré (lumière du nord-ouest).
static func _raster(terrain: Node3D, forest: Node3D) -> PackedByteArray:
	var n := RES
	var px := 2.0 * HALF / n
	var h := PackedFloat32Array()
	h.resize(n * n)
	for j in n:
		var z := -HALF + (j + 0.5) * px
		for i in n:
			h[j * n + i] = terrain.height_at(-HALF + (i + 0.5) * px, z)
	var ponds: Array = []
	for i in terrain.park_zones.size():
		if terrain.park_zones[i].has("pond"):
			ponds.append(terrain.park_zones[i]["pond"][0])
	var basin_half: float = terrain.basin_size * 0.5
	var img := Image.create(n, n, false, Image.FORMAT_RGB8)
	for j in n:
		var z := -HALF + (j + 0.5) * px
		for i in n:
			var x := -HALF + (i + 0.5) * px
			var p := Vector2(x, z)
			var col := C_MEADOW
			if terrain.city_rect.has_point(p):
				col = C_CITY
			elif p.distance_to(terrain.base_pos2) < terrain.base_radius:
				col = C_BASE
			elif forest and terrain.forest_rect.has_point(p):
				var fi := int((x - forest.origin.x) / forest.CELL)
				var fj := int((z - forest.origin.y) / forest.CELL)
				if fi >= 0 and fj >= 0 and fi < forest.gw and fj < forest.gh:
					var d: float = forest.density[fj * forest.gw + fi]
					if d > 0.05:
						col = C_FOREST_LIGHT.lerp(C_FOREST_DENSE, clampf(d, 0.0, 1.0))
			var water: bool = p.distance_to(terrain.lake_center2) < terrain.lake_radius \
				or (absf(x - terrain.basin_center.x) < basin_half and absf(z - terrain.basin_center.y) < basin_half)
			if not water:
				for c in ponds:
					if p.distance_to(c) < terrain.pond_radius:
						water = true
						break
			if water:
				col = C_WATER
			else:
				# ombrage : pente vers la lumière (nord-ouest) éclaircie, versants opposés assombris
				var i0 := maxi(i - 1, 0)
				var i1 := mini(i + 1, n - 1)
				var j0 := maxi(j - 1, 0)
				var j1 := mini(j + 1, n - 1)
				var dx := (h[j * n + i1] - h[j * n + i0]) / (px * (i1 - i0))
				var dz := (h[j1 * n + i] - h[j0 * n + i]) / (px * (j1 - j0))
				var shade := clampf(1.0 - (dx + dz) * 1.6, 0.55, 1.45)
				col = Color(col.r * shade, col.g * shade, col.b * shade)
			img.set_pixel(i, j, col)
	return img.save_png_to_buffer()
