// Écorce des troncs (pins, feuillus, palmiers) : texture photo, flexion au vent solidaire
// de la couronne (tree_wind.gdshaderinc), tronc mouillé (assombri, satiné, coulures de
// ruissellement, côté exposé à la pluie plus trempé), neige plaquée côté vent.
// Couleur d'instance = teinte de l'écorce ; quasi noire = tronc calciné.
shader_type spatial;
render_mode specular_schlick_ggx, world_vertex_coords;

#include "res://scripts/render/shaders/tree_wind.gdshaderinc"

global uniform float bark_wetness;
global uniform float snow_cover;

uniform sampler2D bark_d : source_color, filter_linear_mipmap_anisotropic, repeat_enable;
uniform sampler2D bark_n : hint_normal, filter_linear_mipmap_anisotropic, repeat_enable;
uniform sampler2D bark_a : filter_linear_mipmap_anisotropic, repeat_enable;
uniform float scale_m = 1.2;
uniform vec3 tint = vec3(0.85, 0.8, 0.75);

varying vec2 buv;
varying vec3 rest_nrm;
varying float trunk_h;

float hash(vec2 p) {
	return fract(sin(dot(p, vec2(127.1, 311.7))) * 43758.5453);
}

float vnoise(vec2 p) {
	vec2 i = floor(p);
	vec2 f = fract(p);
	f = f * f * (3.0 - 2.0 * f);
	return mix(mix(hash(i), hash(i + vec2(1, 0)), f.x), mix(hash(i + vec2(0, 1)), hash(i + vec2(1, 1)), f.x), f.y);
}

void vertex() {
	// UV du cylindre ramenés en mètres : la texture garde ses proportions quelle que soit l'échelle
	float sx = length(MODEL_MATRIX[0].xyz);
	trunk_h = length(MODEL_MATRIX[1].xyz);
	buv = vec2(UV.x * max(sx * 1.4, 0.6), UV.y * trunk_h) / scale_m;
	rest_nrm = normalize(NORMAL);
	VERTEX = tree_bend(VERTEX, MODEL_MATRIX[3].xyz, INSTANCE_CUSTOM);
}

void fragment() {
	vec3 alb = texture(bark_d, buv).rgb * tint * (COLOR.rgb / vec3(0.8, 0.72, 0.62));
	float rough = texture(bark_a, buv).g;
	float charred = 1.0 - smoothstep(0.05, 0.2, COLOR.r);
	// côté exposé à la pluie poussée par le vent : plus trempé, et la neige s'y plaque
	float windward = clamp(dot(normalize(rest_nrm.xz + vec2(1e-4)), -wind_state.xy) * 0.5 + 0.5, 0.0, 1.0);
	// coulures : filets d'eau verticaux qui suivent les sillons de l'écorce
	float streak = smoothstep(0.55, 0.85, vnoise(vec2(buv.x * 9.0, buv.y * 0.35)));
	float wet = clamp(bark_wetness * (0.65 + 0.35 * windward) + streak * bark_wetness * 0.35, 0.0, 1.0);
	alb *= mix(1.0, 0.48, wet);
	rough = mix(rough, 0.22, wet);
	float snow = smoothstep(0.1, 0.6, snow_cover) * smoothstep(0.55, 0.9, windward) * 0.6 * (1.0 - charred);
	alb = mix(alb, vec3(0.86, 0.88, 0.92), snow);
	ALBEDO = alb;
	ROUGHNESS = mix(rough, 0.8, snow);
	NORMAL_MAP = texture(bark_n, buv).rgb;
	NORMAL_MAP_DEPTH = mix(1.0, 0.6, wet);
	SPECULAR = mix(0.4, 0.6, wet);
}
