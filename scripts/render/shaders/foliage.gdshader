// Feuillage : aiguilles/feuilles texturées, flexion de l'arbre et frémissement des feuilles
// au vent réel, translucidité à contre-jour, feuilles mouillées (plus sombres, brillantes,
// gouttes), neige sur les branches, et état du feu porté par la couleur d'instance :
//   orangé = en feu (rougeoie et scintille), quasi noir = calciné.
shader_type spatial;
render_mode cull_disabled, specular_schlick_ggx, world_vertex_coords;

#include "res://scripts/render/shaders/tree_wind.gdshaderinc"

global uniform float snow_cover;
global uniform float leaf_wetness;

uniform sampler2D detail : filter_linear_mipmap, repeat_enable;

varying vec3 wnrm;
varying float height01;

void vertex() {
	vec3 origin = MODEL_MATRIX[3].xyz;
	float sy = max(length(MODEL_MATRIX[1].xyz), 0.001);
	height01 = clamp((VERTEX.y - origin.y) / sy + 0.5, 0.0, 1.0);
	vec3 wp = tree_bend(VERTEX, origin, INSTANCE_CUSTOM);
	// frémissement : chaque touffe vibre à sa propre phase, plus fort en bout de branche
	float v = wind_state.z;
	float hsh = fract(sin(dot(floor(VERTEX.xz * 3.0), vec2(12.9898, 78.233))) * 43758.5453);
	float reach = clamp(length(VERTEX.xz - origin.xz) / max(length(MODEL_MATRIX[0].xyz), 0.001), 0.0, 1.0);
	float flutter = (0.006 + 0.007 * v) * INSTANCE_CUSTOM.g * (0.3 + 0.7 * reach);
	wp += NORMAL * sin(sim_clock * (8.0 + v * 0.35) + hsh * 6.2831) * flutter;
	VERTEX = wp;
	wnrm = normalize(NORMAL);
}

void fragment() {
	vec3 c = COLOR.rgb;
	float burning = clamp((c.r - c.g * 1.6) * 4.0, 0.0, 1.0);
	float n = texture(detail, UV).r;
	float n2 = texture(detail, UV * 3.7 + 0.31).r;
	vec3 alb = c * (0.55 + 0.9 * n * n2 * 1.6);
	// neige posée sur les branches orientées vers le ciel
	float snow = smoothstep(0.05, 0.45, wnrm.y) * smoothstep(0.05, 0.5, snow_cover * 1.3 - n * 0.35) * (1.0 - burning);
	alb = mix(alb, vec3(0.85, 0.88, 0.92), snow);
	// feuilles mouillées : film d'eau (plus sombres et brillantes) et gouttes qui scintillent
	float wet = leaf_wetness * (1.0 - snow) * (1.0 - burning);
	alb *= mix(1.0, 0.8, wet);
	float drops = step(0.9, fract(n * 31.7 + n2 * 17.3)) * wet;
	alb = mix(alb, vec3(0.03, 0.02, 0.015), burning);   // branches carbonisées
	ALBEDO = alb;
	ROUGHNESS = mix(mix(0.85, 0.5, wet), 0.08, drops);
	SPECULAR = mix(0.25, 0.45, wet);
	BACKLIGHT = alb * 0.55 * (1.0 - snow) * (1.0 - burning) * (1.0 - 0.4 * wet);
	// flammes dans la couronne : lueur vacillante
	float flick = 0.6 + 0.4 * sin(TIME * 13.0 + n * 20.0) * sin(TIME * 7.3 + height01 * 9.0);
	// incandescence par plaques (les flammes elles-mêmes sont des billboards séparés)
	float glow = smoothstep(0.45, 0.75, n * n2 * 2.2 + (1.0 - height01) * 0.25);
	EMISSION = vec3(1.0, 0.28, 0.03) * burning * flick * glow * 2.2;
	AO = mix(0.45, 1.0, height01) * COLOR.a;
	AO_LIGHT_AFFECT = 0.6;
}
