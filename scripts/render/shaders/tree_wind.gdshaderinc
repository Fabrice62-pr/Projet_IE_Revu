// Vent dans les arbres (partagé par le feuillage et l'écorce, en coordonnées monde) :
// tout l'arbre fléchit autour de son pied, comme une poutre encastrée (déplacement ∝ h²).
//   - inclinaison moyenne ∝ v² (traînée aérodynamique) : imperceptible en brise, l'arbre
//     entier ploie au-delà de ~14 m/s ;
//   - oscillation propre (~0,35 Hz) et balancement latéral, dont l'amplitude croît avec le vent ;
//   - rafales : ondes qui parcourent la forêt dans le sens du vent ;
//   - inclinaison permanente d'un arbre endommagé par la tempête.
// Le tronc et la couronne d'un même arbre partagent le même pied : ils restent solidaires.
//
// Données d'instance (MultiMesh.custom_data) :
//   r = hauteur de l'origine de l'instance au-dessus du pied de l'arbre (m)
//   g = souplesse (pin 0,9 · feuillu 1 · palmier 1,6 · 0 = rigide, arbre couché)
//   b = inclinaison permanente (rad), a = sa direction (fraction de tour, 0 = +X)

global uniform vec4 wind_state;   // xy = direction vers laquelle souffle le vent, z = m/s, w = rafales
global uniform float sim_clock;

float tree_gust(vec2 foot) {
	vec2 wd = wind_state.xy;
	float v = max(wind_state.z, 0.5);
	float along = dot(foot, wd);
	float across = dot(foot, vec2(-wd.y, wd.x));
	float g1 = sin((along - v * sim_clock * 0.9) * 0.035 + across * 0.012);
	float g2 = sin((along * 0.6 - v * sim_clock * 0.55) * 0.052 - across * 0.02 + 1.7);
	return clamp(0.55 * g1 + 0.45 * g2, -1.0, 1.0);
}

vec3 tree_bend(vec3 wp, vec3 origin, vec4 custom) {
	float h = max(wp.y - (origin.y - custom.r), 0.0);
	vec2 foot = origin.xz;
	vec2 wd = wind_state.xy;
	float flex = custom.g;
	float ve = wind_state.z * (1.0 + wind_state.w * (tree_gust(foot) * 0.8 + 0.2));
	float lean = flex * 0.00035 * ve * ve;
	float ph = foot.x * 0.37 + foot.y * 0.23;
	float sway = sin(sim_clock * 2.3 + ph) * 0.65 + sin(sim_clock * 1.05 + ph * 1.7) * 0.35;
	float amp = flex * (0.0008 + 0.003 * ve + 0.00008 * ve * ve);
	vec2 side = vec2(-wd.y, wd.x) * sin(sim_clock * 1.8 + ph * 1.3) * 0.3 * amp;
	float pa = custom.a * 6.2831853;
	vec2 ang = wd * (lean + sway * amp) + side + vec2(cos(pa), sin(pa)) * custom.b;
	vec2 d = ang * h * h / 12.0;
	wp.xz += d;
	wp.y -= 0.5 * dot(d, d) / max(h, 0.5);   // la cime décrit un arc : elle s'abaisse
	return wp;
}
