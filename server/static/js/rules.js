// Page « Règles » : lecture et modification en direct des règles de la simulation (sim/orchestrator.py).
// GET /api/rules : règles en vigueur ; POST /api/rules : appliquées par la simulation et enregistrées
// dans data/sim/rules.json.

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

const EVENTS = [
  ["simulation_started", "zone, seed — au lancement"],
  ["fire_danger_changed", "level (0 à 4), name"],
  ["incident_update", "point de situation d'une alerte, à chaque changement et toutes les 30 s : incident, status (signale, confirme, attaque, etabli), confirmed, cells, area_ha, position, latlon, precision_m, distance_km (de la base), age_s, observers, droppers, relays, unlinked, unlinked_drone"],
  ["vision_smoke", "fumée vue par une caméra : drone, incident, position, latlon, bearing_deg, distance_m, precision_m, confidence, distance_base_km"],
  ["vision_fire", "point chaud thermique : drone, incident, position, latlon, temp_c, pixels, precision_m"],
  ["fire_detected", "feu confirmé en thermique : drone, incident, position, latlon, temp_c, precision_m, cells, delay_s, distance_base_km"],
  ["ground_decision_requested", "avis de YOLO rendu, le PC doit décider des moyens au sol : champs d'incident_update + verdict (confirme, non_confirme, sans_avis), score (%), images, indices, drone"],
  ["ground_approved, ground_refused", "réponse du PC : champs d'incident_update + score, verdict, delay_s ; event.sol vaut auto (YOLO arrêté), yolo (avis attendu), attente, oui ou non"],
  ["fire_established", "feu au-delà du seuil d'attaque (orchestration.seuil_feu_etabli_cellules) : champs d'incident_update"],
  ["fire_extinguished, alert_lifted", "fin d'incident : champs d'incident_update + duration_s, duration_min"],
  ["ball_dropped", "drone, incident, success, fire_age_s, payload_left"],
  ["drone_takeoff, drone_landed, drone_ready", "drone, role, battery (drone_ready : batterie échangée, prêt)"],
  ["battery_low, flight_restricted, link_failsafe", "retours automatiques à bord : drone, role, reason, battery"],
  ["link_lost, link_restored", "drone, role, incident"],
  ["help_requested, help_accepted, help_failed, help_vetoed", "entraide entre drones : request, kind (confirmer, attaquer, relayer, remplacer), drone (demandeur), helper, incident"],
  ["zone_assigned, zone_completed", "quadrillage : zone, drone, mission (patrouille, intervention), cells (mailles), passes, duration_min"],
  ["relay_landed", "drone posé en relais sur un point haut"],
  ["fire_started, fire_spot", "départ de feu, saute de feu : position (vérité terrain, pour les démonstrations)"],
  ["wind_changed, nightfall, daybreak, rules_changed", "météo et horloge, règles modifiées"],
  ["(on_none)", "événement choisi par une action qui ne trouve aucun drone (ex. observer_unavailable) : données de l'événement d'origine + action, selector, target"],
];
const ACTIONS = [
  ["patrol", "drone ; target et radius facultatifs (sinon : secteur de la Sentinelle, boucle de 1 km autour du drone pour les autres)"],
  ["observe", "drone, target (event.position) : orbite d'observation, caméra thermique vers le centre ; plus large en recherche si l'alerte est imprécise"],
  ["drop", "drone, target : largage des boules sur la cellule en feu connue la plus proche (Largueurs)"],
  ["relay", "drone, for (drone à relayer, ex. event.unlinked_drone) : point haut voyant la station sol et ce drone ; se pose si le terrain est dégagé"],
  ["return_base, hold, goto", "drone ; goto : target, altitude"],
  ["end_mission", "incident (event.incident) : les Sentinelles reprennent la patrouille, les autres rentrent"],
  ["release", "drone : rend à l'orchestrateur un drone piloté par l'opérateur"],
  ["log", "message, level (info, warn, rule, ok)"],
  ["radio", "text, from (PC), to, service (drones), priority (normale, haute)"],
  ["emit", "event, data : événement personnalisé (chaîner des règles)"],
  ["set_param", "section (orchestration), param, value — ex. seuil_feu_etabli_cellules"],
  ["ignite, set_wind, rain, stop_rain, snow, stop_snow, set_time", "simulation (démonstrations, scénarios)"],
];
const SELECTORS = [
  ["SEN-1", "un drone précis (ou event.drone)"],
  ["eclaireur, role:eclaireur", "tous les drones d'un rôle : sentinelle, eclaireur, relais, largueur"],
  ["available:largueur", "au sol, prêts, non pilotés par l'opérateur"],
  ["patrolling:sentinelle", "en patrouille"],
  ["state:OBSERVE, state:OBSERVE:eclaireur", "dans un état donné"],
  ["incident:{incident}:largueur", "engagés sur un incident (rôle facultatif)"],
  ["all", "tous"],
  ["count, reach, loiter_s", "les N plus proches de la cible ; seulement ceux qui peuvent l'atteindre, y rester loiter_s secondes et revenir (vent compris)"],
  ["on_none", "événement émis si aucun drone ne convient (règle de repli)"],
];
const SYNTAX = [
  ["conditions", 'liste de { "field", "op", "value" } ; op : == != > >= < <= contains in'],
  ["event.xxx, world.xxx", "données de l'événement, état du monde (fire_danger, wind_speed, is_night, burning_cells, available_eclaireur, flying_sentinelle, incidents_active, …)"],
  ["{xxx}, {world.xxx}", "dans les textes ; après une action qui engage des drones : {assigned}, {assigned_count}"],
  ["conditions (sur une action)", "l'action n'est exécutée que si elles sont vraies"],
  ["delay", "délai en secondes de simulation avant l'action"],
  ["once_per", 'règle déclenchée au plus une fois par valeur, ex. "event.incident"'],
  ["enabled", "false : règle désactivée"],
];

let current = "";          // texte en vigueur dans la simulation
let dirty = false;

function fillRef(id, rows) {
  $(id).innerHTML = rows.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join("");
}

function toast(text, bad = false) {
  const t = $("toast");
  t.textContent = text;
  t.className = `toast${bad ? " bad" : ""}`;
  t.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => { t.hidden = true; }, 4000);
}

function parse(text) {
  try {
    const data = JSON.parse(text);
    if (!data || !Array.isArray(data.rules)) return { error: 'le texte doit être un objet { "rules": [ ... ] }' };
    const bad = data.rules.findIndex((r) => !r || typeof r !== "object" || !("on" in r));
    if (bad >= 0) return { error: `règle n°${bad + 1} : champ "on" manquant` };
    return { data };
  } catch (e) {
    return { error: e.message };
  }
}

function validate() {
  const text = $("text").value;
  const st = $("status");
  const r = parse(text);
  dirty = text !== current;
  st.classList.toggle("dirty", dirty);
  if (r.error) {
    st.className = `status bad${dirty ? " dirty" : ""}`;
    st.textContent = `JSON invalide : ${r.error}`;
    $("apply").disabled = true;
    return null;
  }
  st.className = `status ok${dirty ? " dirty" : ""}`;
  st.textContent = `JSON valide · ${r.data.rules.length} règles`;
  $("apply").disabled = !dirty;
  renderList(r.data.rules);
  return r.data;
}

function renderList(rules) {
  $("count").textContent = `${rules.filter((r) => r.enabled !== false).length} / ${rules.length} actives`;
  $("rules").innerHTML = rules.map((r, i) => {
    const on = Array.isArray(r.on) ? r.on.join(", ") : r.on;
    const nc = (r.conditions || []).length, na = (r.actions || []).length;
    return `<li data-i="${i}" class="${r.enabled === false ? "off" : ""}">
      <label class="switch" title="Activer / désactiver"><input type="checkbox" data-toggle="${i}" ${r.enabled === false ? "" : "checked"}><span></span></label>
      <div><span class="name">${esc(r.name || "sans nom")}</span>
      <span class="meta"><code>${esc(on)}</code> · ${nc} condition${nc > 1 ? "s" : ""} · ${na} action${na > 1 ? "s" : ""}</span></div></li>`;
  }).join("");
}

async function load() {
  try {
    const r = await fetch("/api/rules").then((x) => x.json());
    const pill = $("conn");
    pill.dataset.state = r.sim_connected ? "live" : "off";
    pill.querySelector("span").textContent = r.sim_connected ? `Simulation n°${r.run_id ?? "?"} connectée` : "Simulation absente";
    if (r.text != null && (!dirty || r.text === $("text").value)) {
      current = r.text;
      $("text").value = r.text;
      validate();
    } else if (r.text == null && !$("text").value) {
      $("status").textContent = "Aucune règle reçue : lancez la simulation (python -m sim).";
    }
  } catch (e) {
    toast(`Serveur injoignable : ${e.message}`, true);
  }
}

async function apply(text) {
  $("apply").disabled = true;
  try {
    const res = await fetch("/api/rules", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text }),
    });
    const r = await res.json();
    if (!res.ok || !r.ok) throw new Error(r.detail || r.error || res.statusText);
    current = text;
    $("text").value = text;
    validate();
    toast(`Règles appliquées à la simulation (${r.count} règles) et enregistrées.`);
  } catch (e) {
    toast(`Règles refusées : ${e.message}`, true);
    validate();
  }
}

$("text").addEventListener("input", () => { clearTimeout(validate.t); validate.t = setTimeout(validate, 250); });
$("text").addEventListener("keydown", (e) => {
  if (e.key === "Tab") {                              // indentation dans l'éditeur
    e.preventDefault();
    const ta = e.target, s = ta.selectionStart;
    ta.setRangeText("  ", s, ta.selectionEnd, "end");
  } else if ((e.ctrlKey || e.metaKey) && e.key === "s") {
    e.preventDefault();
    if (!$("apply").disabled) apply($("text").value);
  }
});
$("apply").addEventListener("click", () => apply($("text").value));
$("reload").addEventListener("click", () => { dirty = false; load(); });
$("rules").addEventListener("change", (e) => {
  const i = e.target.dataset.toggle;
  if (i == null) return;
  const r = parse($("text").value);
  if (r.error) { toast("Corrigez d'abord le JSON.", true); e.target.checked = !e.target.checked; return; }
  r.data.rules[i].enabled = e.target.checked;
  if (e.target.checked) delete r.data.rules[i].enabled;
  apply(JSON.stringify(r.data, null, 2));
});
$("rules").addEventListener("click", (e) => {
  if (e.target.closest(".switch")) return;
  const li = e.target.closest("li");
  if (!li) return;
  const r = parse($("text").value);
  const name = r.data?.rules[li.dataset.i]?.name;
  const ta = $("text");
  const pos = name ? ta.value.indexOf(JSON.stringify(name)) : -1;
  if (pos < 0) return;
  ta.focus();
  ta.setSelectionRange(pos, pos + JSON.stringify(name).length);
  const line = ta.value.slice(0, pos).split("\n").length;
  ta.scrollTop = Math.max(0, (line - 4) * parseFloat(getComputedStyle(ta).lineHeight));
});
window.addEventListener("beforeunload", (e) => { if (dirty) e.preventDefault(); });

fillRef("ref-events", EVENTS);
fillRef("ref-actions", ACTIONS);
fillRef("ref-selectors", SELECTORS);
fillRef("ref-syntax", SYNTAX);
load();
setInterval(() => { if (!dirty) load(); }, 5000);
