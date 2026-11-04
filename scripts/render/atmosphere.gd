extends Node3D
## Atmosphère réaliste et cycle jour/nuit : ciel calculé (dégradé, aube et crépuscule,
## soleil, lune, étoiles) avec les nuages de la photo HDRI, soleil et lune qui se lèvent
## et se couchent (heure, latitude et date du catalogue, voir autoload/weather.gd),
## illumination globale (SDFGI), occlusion ambiante, réflexions, perspective aérienne,
## brouillard volumétrique et adaptation de l'œil la nuit.
##
## Gère aussi les transitions météo visibles : ciel couvert sous la pluie/neige, surfaces
## qui se mouillent puis sèchent, neige qui s'accumule puis fond, brume matinale, éclairs.

const Look := preload("res://scripts/render/look.gd")
const SKY_PATH := "res://assets/sky/sky.hdr"

const SKY_SHADER := """
shader_type sky;
// Ciel calculé : il suit le soleil et la lune (jour, aube, crépuscule, nuit étoilée).
// La photo HDRI ne fournit plus que les nuages : pixels peu saturés (blancs / gris),
// soleil de la photo retiré, éclairés selon l'heure.
uniform sampler2D hdri : filter_linear, repeat_enable;
uniform float has_hdri = 1.0;
uniform vec3 sun_dir = vec3(0.0, 1.0, 0.0);
uniform vec3 moon_dir = vec3(0.0, -1.0, 0.0);
uniform vec3 photo_sun = vec3(0.37, 0.75, -0.55);
uniform float photo_norm = 1.0;
uniform float cloud_shift = 0.0;
uniform float overcast = 0.0;
uniform float moon_light = 1.0;
uniform float flash = 0.0;
uniform float energy = 1.0;

float hash(vec2 p) {
	return fract(sin(dot(p, vec2(127.1, 311.7))) * 43758.5453);
}

void sky() {
	vec3 d = EYEDIR;
	float se = sun_dir.y;
	float day = smoothstep(-0.1, 0.2, se);
	float dusk = smoothstep(-0.2, -0.01, se) * (1.0 - smoothstep(0.03, 0.32, se));
	float nightv = 1.0 - smoothstep(-0.22, -0.1, se);   // étoiles après le crépuscule nautique
	float up = max(d.y, 0.0);
	// dégradé horizon -> zénith : bleu le jour, bleu nuit la nuit
	vec3 zen = mix(vec3(0.0035, 0.006, 0.016), vec3(0.13, 0.32, 0.75), day);
	vec3 hor = mix(vec3(0.012, 0.018, 0.035), vec3(0.66, 0.78, 0.92), day);
	vec3 c = mix(hor, zen, pow(up, 0.45));
	// aube et crépuscule : bande orangée côté soleil, mauve à l'opposé
	vec2 sh = normalize(sun_dir.xz + vec2(1e-4, 0.0));
	vec2 dh = normalize(d.xz + vec2(1e-4, 0.0));
	float toward = dot(sh, dh) * 0.5 + 0.5;
	c += vec3(1.0, 0.38, 0.1) * dusk * exp(-up * 7.0) * (0.25 + 1.3 * pow(toward, 4.0));
	c += vec3(0.28, 0.16, 0.3) * dusk * exp(-up * 3.0) * 0.35 * (1.0 - toward);
	// soleil : halo (diffusion de Mie) ; le disque est ajouté après les nuages
	float cs = dot(d, sun_dir);
	vec3 sun_col = mix(vec3(1.0, 0.42, 0.12), vec3(1.0, 0.96, 0.9), smoothstep(0.0, 0.35, se));
	float above = smoothstep(-0.03, 0.02, se);
	c += sun_col * (pow(max(cs, 0.0), 300.0) * 1.4 + pow(max(cs, 0.0), 12.0) * 0.12) * above;
	// étoiles
	if (nightv > 0.0 && d.y > 0.0) {
		vec2 suv = vec2(atan(d.x, d.z), asin(d.y)) * 140.0;
		vec2 cell = floor(suv);
		float h = hash(cell);
		if (h > 0.985) {
			vec2 sp = cell + 0.5 + (vec2(hash(cell + 7.1), hash(cell + 3.3)) - 0.5) * 0.6;
			float star = smoothstep(0.35, 0.0, length(suv - sp)) * (h - 0.985) / 0.015;
			c += vec3(0.9, 0.93, 1.0) * star * nightv * smoothstep(0.0, 0.15, d.y);
		}
	}
	// lune : halo, le disque est ajouté après les nuages
	float cm = dot(d, moon_dir);
	float moon_up = smoothstep(-0.03, 0.03, moon_dir.y);
	c += vec3(0.08, 0.1, 0.16) * pow(max(cm, 0.0), 40.0) * moon_light * moon_up * nightv;
	// nuages de la photo, qui dérivent avec le vent
	float cloud = 0.0;
	vec3 cloud_col = vec3(0.0);
	if (has_hdri > 0.5 && d.y > -0.02) {
		float u = atan(d.x, -d.z) / (2.0 * PI) + 0.5 + cloud_shift;
		vec2 uv = vec2(u, acos(clamp(d.y, -1.0, 1.0)) / PI);
		vec3 ph = texture(hdri, uv).rgb;
		float mxc = max(max(ph.r, ph.g), ph.b);
		float sat = (mxc - min(min(ph.r, ph.g), ph.b)) / max(mxc, 1e-4);
		float lum = dot(ph, vec3(0.3, 0.59, 0.11)) * photo_norm;
		float az = (fract(u) - 0.5) * 2.0 * PI;
		float r = sqrt(max(1.0 - d.y * d.y, 0.0));
		vec3 pd = vec3(sin(az) * r, d.y, -cos(az) * r);
		cloud = smoothstep(0.24, 0.07, sat) * smoothstep(0.995, 0.96, dot(pd, photo_sun)) * smoothstep(-0.02, 0.1, d.y);
		vec3 lit = mix(vec3(0.02, 0.025, 0.04) + vec3(0.05, 0.06, 0.09) * moon_light * moon_up, sun_col * 0.95 + vec3(0.1), day);
		lit += vec3(1.0, 0.45, 0.2) * dusk * (0.3 + 0.7 * pow(toward, 3.0)) * 0.7;
		cloud_col = lit * clamp(lum, 0.35, 1.25);
	}
	c = mix(c, cloud_col, cloud * (1.0 - overcast));
	float veil = (1.0 - cloud * 0.9) * (1.0 - overcast);
	c += sun_col * smoothstep(0.99975, 0.9999, cs) * above * 30.0 * veil;
	c += vec3(0.95, 0.96, 1.0) * smoothstep(0.99985, 0.99993, cm) * moon_up * 3.0 * moon_light * veil;
	// ciel couvert : couche nuageuse uniforme, éclairée selon l'heure
	vec3 ov_day = vec3(0.52, 0.55, 0.6) * (0.55 + 0.45 * clamp(d.y * 1.6 + 0.2, 0.0, 1.0));
	vec3 ov = ov_day * mix(0.03, 1.0, day) + vec3(0.25, 0.12, 0.06) * dusk * 0.5;
	c = mix(c, ov, overcast);
	// sous l'horizon (ciel « pur » sans sol) : brume de la couleur de l'horizon
	c = mix(c, mix(hor, ov, overcast) * 0.6, smoothstep(0.0, -0.06, d.y));
	// éclair : le ciel s'illumine
	c += vec3(0.75, 0.8, 1.0) * flash;
	COLOR = c * energy;
}
"""

var env: Environment
var sun: DirectionalLight3D
var sky_mat: ShaderMaterial
var sun_energy := 2.6
var overcast := 0.0
var haze := 0.0               # épaisseur du brouillard (0 = beau temps, 1 = neige)
var cloud_shift := 0.0
var sky_t := 0.0              # mise à jour du ciel (son rayonnement éclaire la scène) : 4 fois par seconde
var flash := 0.0              # éclair en cours (1 -> 0)
var flash_light: OmniLight3D
var bolt: MeshInstance3D
var bolt_t := 0.0
var _last_ms := 0


func setup() -> void:
	Look.init_globals()
	env = Environment.new()
	env.background_mode = Environment.BG_SKY
	var sky := Sky.new()
	sky_mat = Look.shader_material(SKY_SHADER)
	var hdri: Texture2D = load(SKY_PATH) if ResourceLoader.exists(SKY_PATH) else null
	sky_mat.set_shader_parameter("hdri", hdri)
	sky_mat.set_shader_parameter("has_hdri", 1.0 if hdri else 0.0)
	sky_mat.set_shader_parameter("photo_norm", _photo_norm(hdri))
	sky.sky_material = sky_mat
	sky.radiance_size = Sky.RADIANCE_SIZE_256
	sky.process_mode = Sky.PROCESS_MODE_INCREMENTAL   # le ciel change avec l'heure : mise à jour étalée
	env.sky = sky
	# lumière ambiante et reflets issus du ciel
	env.ambient_light_source = Environment.AMBIENT_SOURCE_SKY
	env.reflected_light_source = Environment.REFLECTION_SOURCE_SKY
	env.ambient_light_energy = 1.0
	env.ambient_light_color = Color(0.05, 0.07, 0.12)   # plancher nocturne (lune, halo de la ville)
	# rendu « caméra » : tonemapping AgX (couleurs naturelles, hautes lumières douces)
	env.tonemap_mode = Environment.TONE_MAPPER_AGX
	env.tonemap_exposure = 1.0
	# illumination globale : la lumière rebondit sur le sol, les façades, la forêt
	env.sdfgi_enabled = true
	env.sdfgi_use_occlusion = true
	env.sdfgi_cascades = 6
	env.sdfgi_min_cell_size = 0.4
	env.sdfgi_energy = 1.0
	env.ssao_enabled = true
	env.ssao_radius = 1.4
	env.ssao_intensity = 1.8
	env.ssil_enabled = true
	env.ssr_enabled = true
	env.ssr_max_steps = 48
	env.glow_enabled = true
	env.glow_intensity = 0.35
	env.glow_hdr_threshold = 1.4
	env.glow_bloom = 0.03
	# perspective aérienne : le lointain se fond dans la couleur du ciel
	env.fog_enabled = true
	env.fog_mode = Environment.FOG_MODE_EXPONENTIAL
	env.fog_density = 0.00032
	env.fog_aerial_perspective = 0.85
	env.fog_sky_affect = 0.0
	env.fog_light_color = Color(0.72, 0.78, 0.86)
	# brouillard volumétrique léger : rayons de soleil, fumées éclairées
	env.volumetric_fog_enabled = true
	env.volumetric_fog_density = 0.0003
	env.volumetric_fog_albedo = Color(0.9, 0.92, 0.95)
	env.volumetric_fog_anisotropy = 0.55
	env.volumetric_fog_length = 260.0
	env.volumetric_fog_detail_spread = 2.0
	env.volumetric_fog_sky_affect = 0.0
	env.adjustment_enabled = true
	env.adjustment_saturation = 1.06
	env.adjustment_contrast = 1.04
	var we := WorldEnvironment.new()
	we.environment = env
	add_child(we)

	# une seule lumière directionnelle, portée par le soleil le jour et par la lune la nuit
	sun = DirectionalLight3D.new()
	sun.name = "Sun"
	sun.light_energy = sun_energy
	sun.light_color = Color(1.0, 0.96, 0.9)
	sun.shadow_enabled = true
	sun.directional_shadow_mode = DirectionalLight3D.SHADOW_PARALLEL_4_SPLITS
	sun.directional_shadow_max_distance = 650.0
	sun.directional_shadow_blend_splits = true
	sun.light_angular_distance = 0.4   # ombres à pénombre douce, comme le vrai soleil
	sun.shadow_bias = 0.03
	sun.light_volumetric_fog_energy = 1.2
	add_child(sun)
	sky_mat.set_shader_parameter("photo_sun", _photo_sun_dir())

	# éclairs d'orage : lueur dans les nuages et trait de foudre jusqu'au sol
	flash_light = OmniLight3D.new()
	flash_light.light_color = Color(0.8, 0.85, 1.0)
	flash_light.omni_range = 600.0
	flash_light.omni_attenuation = 0.6
	flash_light.visible = false
	add_child(flash_light)
	Weather.lightning.connect(_on_lightning)
	_update_sky()


## Direction du soleil de la photo (calculée par tools/compute_sun.gd -> assets/sky/sun.json) :
## le ciel la retire des nuages, puisque le vrai soleil suit désormais l'heure.
func _photo_sun_dir() -> Vector3:
	var dir := Vector3(0.37, 0.75, -0.55).normalized()
	if FileAccess.file_exists("res://assets/sky/sun.json"):
		var d = JSON.parse_string(FileAccess.get_file_as_string("res://assets/sky/sun.json"))
		if typeof(d) == TYPE_DICTIONARY and typeof(d.get("direction")) == TYPE_ARRAY:
			var a: Array = d["direction"]
			dir = Vector3(float(a[0]), float(a[1]), float(a[2])).normalized()
	return dir


## Luminance moyenne du ciel de la photo : normalise l'éclairage des nuages.
func _photo_norm(hdri: Texture2D) -> float:
	if hdri == null:
		return 1.0
	var img := hdri.get_image()
	if img == null:
		return 1.0
	if img.is_compressed() and img.decompress() != OK:
		return 1.0
	var total := 0.0
	var n := 0
	for j in 16:
		for i in 64:
			var c := img.get_pixel(int((i + 0.5) / 64.0 * img.get_width()), int((j + 0.5) / 16.0 * img.get_height() * 0.45))
			var l := c.r * 0.3 + c.g * 0.59 + c.b * 0.11
			if l < 20.0:   # le disque solaire ne compte pas
				total += l
				n += 1
	return 1.0 / maxf(total / maxf(n, 1.0), 0.01)


func _on_lightning(pos: Vector3) -> void:
	flash = 1.0
	flash_light.global_position = pos + Vector3(0, 120, 0)
	if bolt:
		bolt.queue_free()
	bolt = _make_bolt(pos)
	bolt_t = 0.22


## Trait de foudre : segments brisés du nuage (≈ 180 m) jusqu'au point d'impact.
func _make_bolt(to: Vector3) -> MeshInstance3D:
	var st := SurfaceTool.new()
	st.begin(Mesh.PRIMITIVE_TRIANGLES)
	var p := to + Vector3(randf_range(-30, 30), 180.0, randf_range(-30, 30))
	var steps := 14
	for k in steps:
		var u := float(k + 1) / steps
		var q := p.lerp(to, 1.0 / (steps - k)) + Vector3(randf_range(-6, 6), 0, randf_range(-6, 6)) * (1.0 - u)
		if k == steps - 1:
			q = to
		var w := lerpf(0.9, 0.35, u)
		var side := (q - p).cross(Vector3.FORWARD).normalized() * w
		for v in [p - side, p + side, q + side, p - side, q + side, q - side]:
			st.add_vertex(v)
		p = q
	var mi := MeshInstance3D.new()
	mi.mesh = st.commit()
	var m := StandardMaterial3D.new()
	m.shading_mode = BaseMaterial3D.SHADING_MODE_UNSHADED
	m.cull_mode = BaseMaterial3D.CULL_DISABLED
	m.albedo_color = Color(0.85, 0.9, 1.0)
	m.emission_enabled = true
	m.emission = Color(0.8, 0.86, 1.0)
	m.emission_energy_multiplier = 12.0
	mi.material_override = m
	mi.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
	add_child(mi)
	return mi


func _process(delta: float) -> void:
	var dt := clampf(delta, 0.0, 0.5)
	var now := Time.get_ticks_msec()
	var real_dt := clampf((now - _last_ms) / 1000.0, 0.0, 0.1) if _last_ms > 0 else 0.016
	_last_ms = now
	# surfaces mouillées / enneigées, vent dans la végétation (voir autoload/weather.gd)
	Look.set_weather(Weather.ground_water, Weather.snow_cover(), Weather.leaf_water, Weather.bark_water)
	Look.set_wind(GameState.wind_vector(), GameState.wind_speed, float(Weather.val("vent.rafales", 0.35)), GameState.sim_time)
	Look.set_roads(clampf(Weather.rain_mm_h / 20.0, 0.0, 1.0), Weather.road_ice)
	overcast = Weather.cloud
	cloud_shift = fposmod(cloud_shift + dt * GameState.wind_speed * 0.00003, 1.0)
	# éclair : lueur qui vacille puis s'éteint (en temps réel, même en pause)
	if flash > 0.0:
		flash = maxf(0.0, flash - real_dt * 3.2)
		var flick := flash * (0.6 + 0.4 * sin(flash * 40.0))
		flash_light.visible = flash > 0.02
		flash_light.light_energy = 22.0 * flick
		sky_mat.set_shader_parameter("flash", flick * 0.9)
	if bolt:
		bolt_t -= real_dt
		if bolt_t <= 0.0:
			bolt.queue_free()
			bolt = null
	sky_t -= dt
	if sky_t <= 0.0:
		sky_t = 0.25
		_update_sky()
	# brouillard : léger sous la pluie (on voit loin), épais seulement sous la neige,
	# brume au petit matin quand l'air est saturé
	var mist := clampf((Weather.humidity - 90.0) / 10.0, 0.0, 1.0) * 0.35 * (1.0 - Weather.daylight * 0.6)
	var target_haze := 1.0 if GameState.snowing else (0.06 if GameState.raining else 0.0)
	haze = move_toward(haze, maxf(target_haze, mist), dt / 10.0)
	env.fog_density = lerpf(0.00032, 0.0028, haze)
	env.volumetric_fog_density = lerpf(0.0003, 0.006, haze)


## Soleil, lune, ciel, exposition et couleur du brouillard selon l'heure et la météo.
func _update_sky() -> void:
	var sd: Vector3 = Weather.sun_dir
	var md: Vector3 = Weather.moon_dir
	sky_mat.set_shader_parameter("sun_dir", sd)
	sky_mat.set_shader_parameter("moon_dir", md)
	sky_mat.set_shader_parameter("moon_light", Weather.moon_light)
	sky_mat.set_shader_parameter("overcast", overcast)
	sky_mat.set_shader_parameter("cloud_shift", cloud_shift)
	sky_mat.set_shader_parameter("energy", lerpf(1.0, 0.55, overcast))
	if flash <= 0.0:
		sky_mat.set_shader_parameter("flash", 0.0)
	# soleil bas : lumière dorée et affaiblie (épaisseur d'atmosphère traversée)
	var sun_e := sun_energy * smoothstep(-0.02, 0.25, sd.y) * lerpf(1.0, 0.12, overcast)
	var moon_e := 0.14 * Weather.moon_light * smoothstep(-0.02, 0.12, md.y) * lerpf(1.0, 0.2, overcast)
	var dir := sd
	if sd.y > -0.03:
		sun.light_energy = sun_e
		sun.light_color = Color(1.0, 0.55, 0.3).lerp(Color(1.0, 0.96, 0.9), smoothstep(0.0, 0.4, sd.y))
	else:
		dir = md
		sun.light_energy = moon_e
		sun.light_color = Color(0.62, 0.72, 1.0)
	if dir.y < 0.02:   # astre sous l'horizon : on garde une direction plausible pour les ombres
		dir = Vector3(dir.x, 0.02, dir.z).normalized()
	sun.global_transform.basis = Basis.looking_at(-dir, Vector3.UP if absf(dir.y) < 0.99 else Vector3.FORWARD)
	# l'œil s'adapte à la nuit ; plancher d'ambiance (lune, halo des lumières de la ville)
	var day := Weather.daylight
	env.tonemap_exposure = lerpf(float(Weather.val("nuit.exposition_nuit", 2.6)), 1.0, day)
	env.ambient_light_sky_contribution = lerpf(0.55, 1.0, day)
	var dusk := smoothstep(-0.2, -0.01, sd.y) * (1.0 - smoothstep(0.03, 0.32, sd.y))
	env.fog_light_color = Color(0.03, 0.04, 0.07).lerp(Color(0.72, 0.78, 0.86), day).lerp(Color(0.9, 0.55, 0.35), dusk * 0.4)
	sun.light_volumetric_fog_energy = lerpf(0.3, 1.2, day)
	sun.shadow_opacity = lerpf(1.0, 0.35, overcast)   # ciel couvert : lumière diffuse, ombres estompées
