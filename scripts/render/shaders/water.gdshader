// Eau de lac : vagues animées (2 cartes de relief qui défilent), couleur selon la
// profondeur, transparence et réfraction près du bord, écume sur les berges,
// reflets du ciel (Fresnel) et gouttes de pluie.
// Vagues pilotées par le vent réel (clapot qui grossit, moutons d'écume au-delà de ~8 m/s),
// impacts de pluie selon son intensité, glace (gagne depuis les berges, mate et blanchâtre).
shader_type spatial;
render_mode cull_back, specular_schlick_ggx;

global uniform vec4 wind_state;      // xy = direction, z = vitesse (m/s)
global uniform float rain_intensity; // 0..1

uniform sampler2D wave_a : hint_normal, filter_linear_mipmap, repeat_enable;
uniform sampler2D wave_b : hint_normal, filter_linear_mipmap, repeat_enable;
uniform sampler2D screen_tex : hint_screen_texture, filter_linear_mipmap;
uniform sampler2D depth_tex : hint_depth_texture, filter_linear;
uniform vec3 shallow_color : source_color = vec3(0.16, 0.30, 0.28);
uniform vec3 deep_color : source_color = vec3(0.02, 0.07, 0.10);
uniform float clarity = 3.5;
uniform float ice = 0.0;             // 0 = eau libre, 1 = entièrement gelé
uniform float whitecaps_ms = 8.0;

varying vec3 wpos;

void vertex() {
	wpos = (MODEL_MATRIX * vec4(VERTEX, 1.0)).xyz;
}

void fragment() {
	vec2 p = wpos.xz;
	vec2 wd = wind_state.xy;
	float v = wind_state.z;
	// les vagues avancent dans le sens du vent, plus vite et plus creusées quand il forcit
	vec2 flow = wd * TIME * (0.008 + v * 0.0022);
	vec3 n1 = texture(wave_a, p / 14.0 + flow).rgb;
	vec3 n2 = texture(wave_b, p / 6.0 + vec2(-wd.y, wd.x) * TIME * 0.006 + flow * 1.7).rgb;
	vec3 n = normalize(mix(n1, n2, 0.5) * 2.0 - 1.0);
	// impacts de pluie : petites ondes, d'autant plus serrées que la pluie est forte
	float rain = rain_intensity * (0.5 + 0.5 * sin(TIME * 9.0 + texture(wave_b, p * 0.9).r * 40.0));
	n.xy += (texture(wave_a, p * 0.8 + TIME * 0.3).rg - 0.5) * rain * 0.9;
	vec3 nm = normalize(n) * 0.5 + 0.5;
	NORMAL_MAP_DEPTH = clamp(0.25 + v * 0.07, 0.25, 2.0);

	// profondeur d'eau sous ce pixel
	float scene_depth = texture(depth_tex, SCREEN_UV).r;
	vec4 world = INV_VIEW_MATRIX * INV_PROJECTION_MATRIX * vec4(SCREEN_UV * 2.0 - 1.0, scene_depth, 1.0);
	world.xyz /= world.w;
	float water_depth = clamp(wpos.y - world.y, 0.0, 50.0);
	float t = 1.0 - exp(-water_depth / clarity);

	// réfraction : le fond est vu légèrement déformé
	vec2 ruv = SCREEN_UV + n.xy * 0.025 * (1.0 - t);
	vec3 refr = textureLod(screen_tex, ruv, 0.0).rgb;
	vec3 col = mix(refr * shallow_color * 2.2, deep_color, t);
	col = mix(col, shallow_color, 0.15 * (1.0 - t));

	// écume le long des berges
	float foam = (1.0 - smoothstep(0.0, 0.18, water_depth)) * 0.6;
	foam *= smoothstep(0.45, 0.7, texture(wave_b, p / 2.0 + TIME * 0.05).r + 0.2);
	// moutons : crêtes d'écume au large par vent soutenu
	float caps = smoothstep(whitecaps_ms, whitecaps_ms + 8.0, v) * smoothstep(0.6, 0.74, texture(wave_a, p / 5.0 + flow * 1.5).r);
	foam = max(foam, caps * 0.9);

	vec3 alb = mix(col, vec3(0.85, 0.88, 0.9), foam * 0.8);
	float rough = mix(0.03, 0.4, foam);
	// glace : prend d'abord sur les berges (peu profond), blanchâtre et mate, sans vagues
	// motif de la glace : relief des cartes de vagues figé (plaques, bulles, fissures)
	float frost = clamp(length(texture(wave_a, p / 7.0).rg - 0.5) * 3.0 + length(texture(wave_b, p / 2.0).rg - 0.5) * 1.5, 0.0, 1.0);
	float cover = clamp(ice * 1.6 - water_depth * 0.08 + (frost - 0.5) * 0.3, 0.0, 1.0) * step(0.001, ice);
	vec3 ice_col = mix(vec3(0.32, 0.4, 0.46), vec3(0.72, 0.78, 0.83), smoothstep(0.15, 0.7, frost)) * (0.85 + 0.15 * ice);
	alb = mix(alb, ice_col, cover);
	rough = mix(rough, mix(0.12, 0.45, frost), cover);
	NORMAL_MAP = mix(nm, vec3(0.5, 0.5, 1.0), cover * 0.9);
	ALBEDO = alb;
	ROUGHNESS = rough;
	METALLIC = 0.0;
	SPECULAR = mix(0.6, 0.4, cover);
}
