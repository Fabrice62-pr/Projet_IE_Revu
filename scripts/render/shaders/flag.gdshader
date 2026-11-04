// Drapeau au vent : la toile (plan local x de 0 = hampe à length, y vers le haut) pend le long
// du mât par temps calme, se déploie quand le vent forcit, ondule et claque d'autant plus vite
// que le vent est fort. Le nœud parent est orienté dans le sens du vent (render/wind_details.gd).
// Motif : 0 = uni avec emblème carré, 1 = trois bandes verticales, 2 = étoile à cinq branches.
shader_type spatial;
render_mode cull_disabled;

global uniform vec4 wind_state;   // xy = direction, z = vitesse (m/s)
global uniform float sim_clock;
global uniform float wetness;

uniform float length = 1.6;
uniform float height = 1.0;
uniform float deploy_ms = 7.0;
uniform int pattern = 0;
uniform vec3 color_a : source_color = vec3(0.75, 0.06, 0.08);
uniform vec3 color_b : source_color = vec3(0.05, 0.4, 0.15);
uniform vec3 color_c : source_color = vec3(0.95, 0.95, 0.95);

void vertex() {
	float v = wind_state.z;
	float u = clamp(VERTEX.x / length, 0.0, 1.0);
	float lift = smoothstep(0.4, deploy_ms, v);
	// ondulation : vague qui court de la hampe vers le bout, amplitude croissante vers le bout
	float omega = 2.5 + v * 0.9;
	float amp = (0.03 + 0.015 * min(v, 14.0)) * length;
	float wave = sin(u * 7.0 - sim_clock * omega) * amp * u + sin(u * 13.0 - sim_clock * omega * 1.7) * amp * 0.25 * u;
	vec3 p = VERTEX;
	p.z += wave;
	// sans vent, la toile pend : rotation autour du haut de la hampe
	float a = (1.0 - lift) * 1.35;
	float yr = p.y - height * 0.5;
	VERTEX = vec3(p.x * cos(a) + yr * sin(a) * 0.25, height * 0.5 - p.x * sin(a) + yr * cos(a), p.z);
}

float seg_dist(vec2 p, vec2 a, vec2 b) {
	vec2 pa = p - a;
	vec2 ba = b - a;
	return length(pa - ba * clamp(dot(pa, ba) / dot(ba, ba), 0.0, 1.0));
}

void fragment() {
	vec2 q = vec2(UV.x * length, (1.0 - UV.y) * height);   // en mètres, origine en bas côté hampe
	vec3 col = color_a;
	if (pattern == 1) {
		col = UV.x < 0.333 ? color_a : (UV.x < 0.667 ? color_c : color_b);
	} else if (pattern == 2) {
		// pentagramme (étoile à cinq branches entrelacées) au centre
		vec2 c = vec2(length, height) * 0.5;
		float r = height * 0.29;
		float d = 1e3;
		for (int k = 0; k < 5; k++) {
			float a0 = 1.5708 + float(k) * 1.2566;
			float a1 = 1.5708 + float(k + 2) * 1.2566;
			d = min(d, seg_dist(q, c + vec2(cos(a0), sin(a0)) * r, c + vec2(cos(a1), sin(a1)) * r));
		}
		col = mix(col, color_b, 1.0 - smoothstep(0.022, 0.032, d));
	} else {
		vec2 c = vec2(length, height) * 0.5;
		vec2 e = abs(q - c);
		col = mix(col, color_b, step(max(e.x, e.y), height * 0.22));
	}
	ALBEDO = col * mix(1.0, 0.7, wetness);
	ROUGHNESS = mix(0.85, 0.55, wetness);
	BACKLIGHT = col * 0.35;
}
