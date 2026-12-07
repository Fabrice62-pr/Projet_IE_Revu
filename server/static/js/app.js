// Dashboard du poste de commandement : connexion au serveur (WebSocket /dashboard),
// affichage en direct et ordres de l'opérateur. Aucune étape de compilation : ce fichier
// est exactement ce qu'exécute le navigateur.

import { MapView, unitColor, SEV_COLOR, gridAngle, gridCells, gridSweep, pathLength, polyArea, riskColor, ll, toXZ } from "./map.js";
import { DroneFeed, DroneCam } from "./dronecam.js";

const $ = (s, root = document) => root.querySelector(s);
const $$ = (s, root = document) => [...root.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const mmss = (t) => { t = Math.max(0, t || 0); const h = Math.floor(t / 3600), m = Math.floor((t % 3600) / 60), s = Math.floor(t % 60); return (h ? `${h}:${String(m).padStart(2, "0")}` : `${m}`) + `:${String(s).padStart(2, "0")}`; };
const cap = (s) => (s ? s.charAt(0) + s.slice(1).toLowerCase().replace(/_/g, " ") : "");

// ------------------------------------------------------------------ libellés
const SERVICES = {
  pc: ["Poste de commandement", "#e8b44a"], drones: ["Drones", "#44c2d8"], pompiers: ["Pompiers", "#ef5050"],
  gardes: ["Gardes forestiers", "#4fb35d"], police: ["Police", "#4a8ff7"], urgences: ["Urgences", "#f2f2f2"],
  bucherons: ["Bûcherons", "#c9944f"],
};
const DRONE_STATES = {
  IDLE: "Au sol", CHARGING: "En charge", STARTING: "Mise en route", PATROL: "Patrouille", TRANSIT: "En route vers le feu",
  FIGHTING: "Intervention (largages)", GO_REFILL: "Vers le point d'eau", REFILLING: "Remplissage", RETURN_BASE: "Retour base",
  HOLD: "Stationnaire", OBSERVE: "Observation", ORBIT: "Orbite", GOTO: "Déplacement", TRACK: "Filature",
  // simulation sim/ (drones réels)
  SWAP: "Échange de batterie", LANDING: "Atterrissage", DROP: "Largage", RELAY: "Relais radio (en vol)",
  RELAY_LANDED: "Relais radio (posé)", TRANSPORT: "Transporté (base avancée)",
};
const ROLE_LABEL = {
  sentinelle: "Aile volante de patrouille (détection)", eclaireur: "Avion à décollage vertical de confirmation",
  relais: "Quadricoptère relais radio LoRa", largueur: "Avion à décollage vertical à boules extinctrices",
};
const AMB_STATES = {
  HOPITAL: "À l'hôpital (disponible)", ROUTE: "En route vers la victime", ATTENTE: "Attente : victime en zone de feu",
  APPROCHE: "Équipe à pied vers la victime", RECHERCHE: "Recherche de la victime", SOINS: "Soins sur place",
  BRANCARDAGE: "Brancardage", RETOUR: "Retour à l'hôpital",
};
const KIND_LABEL = {
  fire_truck: "Fourgon pompe-tonne", log_truck: "Grumier (bûcherons)", poacher_van: "Camionnette de braconniers",
  ambulance: "Ambulance (SAMU)", mobile_base: "Base avancée mobile (4x4, drones, relais radio)",
};
// véhicules au sol de la simulation géoréférencée (sim/ground.py)
const VEH_STATES = {
  BASE: "Au poste", ROUTE: "En route", ATTAQUE: "Attaque du feu", MARCHE: "Progression à pied (guidée par drone)",
  ATTAQUE_PIED: "Attaque à pied", RETOUR_PIED: "Retour à pied au véhicule", SUR_PLACE: "Sur place", VERS_EAU: "Vers le point d'eau",
  RAVITAILLEMENT: "Ravitaillement en eau", RETOUR: "Retour", PATROUILLE: "Patrouille des pistes",
  INSTALLATION: "Installation", DEPLOYEE: "Déployée", RAPPEL: "Rappel (attend ses drones)",
  COUPE: "Coupe en cours", SCIERIE: "À la scierie", DEPART: "Départ", FUITE: "En fuite", INTERPELLES: "Interpellés",
  PARTI: "Partis",
};
const SEV_LABEL = { legere: "légère", grave: "grave", critique: "critique" };
const CAS_STATUS = {
  au_sol: "Au sol, en attente de secours", secours_en_route: "Ambulance en route", soins: "Soins en cours",
  evacuation: "Brancardage", transport: "Transport vers l'hôpital", admis: "Admis à l'hôpital", decede: "Décédé", disparu: "—",
};
const PERSON_LABEL = {
  visiteur: "Visiteur du parc", promeneur: "Promeneur", pompier: "Pompier", bucheron: "Bûcheron", braconnier: "Braconnier",
  garde: "Garde forestier", policier: "Policier",
};
const unitLabel = (u) => u.kind === "drone"
  ? (u.model_name ? `${u.model_name} · ${ROLE_LABEL[u.role] || u.role}` : u.role === "surveillance" ? "Drone de surveillance" : "Drone d'action")
  : u.kind === "patrol" ? (u.service === "police" ? "Voiture de police" : "4x4 des gardes forestiers") : (KIND_LABEL[u.kind] || u.kind);
const stateLabel = (u) => (u.kind === "drone" ? DRONE_STATES[u.state] : u.kind === "ambulance" ? AMB_STATES[u.state] : VEH_STATES[u.state]) || cap(u.state);
const compass = (deg) => ["E", "SE", "S", "SO", "O", "NO", "N", "NE"][Math.round(((deg % 360) + 360) % 360 / 45) % 8];

const DRONE_CMDS = [
  { k: "patrol", label: "Patrouille" },
  { k: "goto", label: "Aller ici", pick: "Cliquez sur la carte : destination de" },
  { k: "orbit", label: "Orbiter", pick: "Cliquez sur la carte : centre de l'orbite de" },
  { k: "observe", label: "Observer", pick: "Cliquez sur la carte : point à observer par" },
  { k: "fight", label: "Intervenir", pick: "Cliquez sur la carte : zone d'intervention de", role: "action" },
  { k: "fight", label: "Larguer (boules)", pick: "Cliquez sur la carte : foyer visé par", role: "largueur" },
  { k: "refill", label: "Ravitailler en eau", role: "action" },
  { k: "refill", label: "Recharger à la base", role: "largueur" },
  { k: "track", label: "Filer braconniers", role: "surveillance" },
  { k: "hold", label: "Stationnaire" },
  { k: "return_base", label: "Retour base" },
];

// ------------------------------------------------------------------ état
const S = {
  ws: null, status: {}, tele: null, units: new Map(), casualties: new Map(), selected: null, view: "ops", filter: "all",
  vision: {}, yolo: {}, yoloMetrics: null, boxMode: "det", alerts: [],
  pick: null, req: 0, pending: new Map(), mapSeed: null, counts: { radio: 0, logs: 0, events: 0 },
};

const map = new MapView($("#map"), {
  onSelect: (id) => select(id),
  onPick: (x, z) => finishPick(x, z),
  onMove: (x, z, latlng) => {
    $("#map-coords").textContent = map?.geo && latlng
      ? `${latlng.lat.toFixed(5)}, ${latlng.lng.toFixed(5)} · x ${x.toFixed(0)} · z ${z.toFixed(0)}`
      : `x ${x.toFixed(0)} · z ${z.toFixed(0)}`;
  },
});
globalThis.pcMap = map;   // accès depuis la console du navigateur (débogage, tests)

// ------------------------------------------------------------------ panneaux flottants
// Flotte, détail et communications se replient (état gardé d'une visite à l'autre) ; la carte, en plein écran
// dessous, recadre et recentre dans la zone restée libre.
const PANELS_KEY = "pc.panneaux";
const GAP = 12;
function readPanels() { try { return JSON.parse(localStorage.getItem(PANELS_KEY)) || {}; } catch { return {}; } }
function setPanel(name, open) {
  document.body.classList.toggle(`no-${name}`, !open);
  try { localStorage.setItem(PANELS_KEY, JSON.stringify({ ...readPanels(), [name]: open })); } catch { /* stockage indisponible */ }
  setTimeout(updateInsets, 340);   // après l'animation
  if (name === "detail") camsSync();
}
function updateInsets() {
  const b = document.body.classList;
  const rect = (sel) => $(sel).getBoundingClientRect();
  map.setInsets({
    l: b.contains("no-fleet") ? GAP * 2 + 30 : rect(".fleet").right + GAP,
    t: rect(".topbar").bottom + GAP + 40,                          // + outils de la carte
    r: b.contains("no-detail") ? GAP * 2 + 30 : innerWidth - rect(".detail").left + GAP,
    b: b.contains("no-comms") ? GAP + 44 : innerHeight - rect(".comms").top + GAP + 70,   // + affichage de vol
  });
}
for (const [name, open] of Object.entries(readPanels())) if (!open) document.body.classList.add(`no-${name}`);
$$("[data-collapse]").forEach((b) => b.addEventListener("click", () => setPanel(b.dataset.collapse, false)));
$$("[data-expand]").forEach((b) => b.addEventListener("click", () => setPanel(b.dataset.expand, true)));
addEventListener("resize", () => { clearTimeout(updateInsets.t); updateInsets.t = setTimeout(updateInsets, 150); });
updateInsets();

// ------------------------------------------------------------------ connexion
function connect() {
  const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/dashboard`);
  S.ws = ws;
  setConn("wait", "Connexion…");
  ws.onmessage = (e) => { try { handle(JSON.parse(e.data)); } catch (err) { console.error(err); } };
  ws.onclose = () => { setConn("off", "Serveur injoignable"); setTimeout(connect, 2000); };
}

function send(msg, label) {
  if (!S.ws || S.ws.readyState !== WebSocket.OPEN) { toast("Serveur injoignable", true); return; }
  msg.req = ++S.req;
  S.pending.set(msg.req, label);
  S.ws.send(JSON.stringify(msg));
}

function command(action, label) {
  send({ type: "command", action }, label);
}

function setConn(state, text) {
  const p = $("#conn");
  p.dataset.state = state;
  p.querySelector("span").textContent = text;
}

function handle(m) {
  switch (m.type) {
    case "hello":
      applyStatus(m);
      if (m.map_seed != null) loadMap(m.map_seed, m.fire);
      if (m.telemetry) onTelemetry(m.telemetry, false);
      clearFeeds();
      (m.radio || []).forEach(addRadio);
      (m.logs || []).forEach(addLog);
      (m.events || []).forEach(addEvent);
      setCoverage(m.coverage || null, false);
      break;
    case "status": applyStatus(m); break;
    case "run_start":
      clearFeeds();
      map.resetFire();
      S.status.current_run = m.run_id;
      updateConn();
      break;
    case "map": loadMap(m.seed, null); break;
    case "coverage": setCoverage(m, true); break;
    case "coverage_export": onPlanExport(m); break;
    case "telemetry": onTelemetry(m, true); break;
    case "radio": addRadio(m); break;
    case "log": addLog(m); break;
    case "event": addEvent(m); if (String(m.name).startsWith("vision_")) addAlert(m); break;
    case "vision":
      if (m.source === "yolo") S.yolo[m.drone] = m; else S.vision[m.drone] = m;
      if (m.drone === S.selected) drawBoxes();
      break;
    case "yolo_metrics":
      S.yoloMetrics = m;
      drawMetrics();
      break;
    case "run_end": toast(`Simulation n°${m.run_id} terminée (${m.reason || "fin"})`); break;
    case "ack": {
      const label = S.pending.get(m.req);
      S.pending.delete(m.req);
      if (!m.ok) toast(`Ordre refusé : ${m.error}`, true);
      else if (label) toast(label);
      break;
    }
  }
}

function applyStatus(s) {
  Object.assign(S.status, s);
  updateConn();
  if (s.map_seed != null && s.map_seed !== S.mapSeed) loadMap(s.map_seed, null);
}

// pastille de connexion : n° de la simulation enregistrée ; le mode du serveur en info-bulle
function updateConn() {
  const s = S.status;
  if (s.sim_connected) setConn("live", s.current_run != null ? `Simulation n°${s.current_run} connectée` : "Simulation connectée");
  else setConn("wait", "Serveur OK · simulation absente");
  $("#conn").title = `Serveur en mode ${s.mode === "decideur" ? `décideur (${s.decision_source})` : "observateur"}`
    + " — la simulation est enregistrée dans la base";
}

async function loadMap(seed, fireSnapshot) {
  if (seed === S.mapSeed && !fireSnapshot) return;
  try {
    const r = await fetch(`/api/maps/${seed}`);
    if (!r.ok) return;
    const data = await r.json();
    if (seed !== S.mapSeed) {
      S.mapSeed = seed;
      map.setMap(seed, data.meta, `${data.image}?v=${Date.now()}`);
      CAMS.feed.setGeo(data.meta.geo, data.meta);
      if (S.selected) buildCard();                 // fiche construite avant la carte (lien direct) : caméras ajoutées
    }
    if (fireSnapshot) { map.resetFire(); map.applyFire(fireSnapshot); }
    $("#map-empty").hidden = true;
    if (S.tele) map.update(S.tele, false);
    planOnMap(data.meta);
  } catch (err) { console.error(err); }
}

// ------------------------------------------------------------------ télémétrie
function onTelemetry(t, fresh) {
  S.tele = t;
  CAMS.feed.push(t);
  S.units = new Map((t.units || []).map((u) => [u.id, u]));
  S.casualties = new Map((t.casualties || []).map((c) => [c.victim_id, c]));
  if (URL_SELECT && !S.selected && (S.units.has(URL_SELECT) || S.casualties.has(URL_SELECT))) select(URL_SELECT);
  if (t.fire) map.applyFire(t.fire);
  map.update(t, fresh);
  renderTop(t);
  renderFleet(t);
  planRun(t.coverage_run);
  renderCasualties(t);
  refreshCard();
  renderHud();
}

// ------------------------------------------------------------------ affichage de vol (façon DJI Fly)
// Unité sélectionnée : H (hauteur sol), D (distance à la base), vitesses horizontale et verticale, batterie.
const hudPrev = new Map();     // id -> {y, t, vs} pour la vitesse verticale
function renderHud() {
  const u = S.units.get(S.selected);
  const hud = $("#hud");
  if (!u || u.kind !== "drone") { hud.hidden = true; return; }
  hud.hidden = false;
  hud.style.setProperty("--c", unitColor(u));
  const t = S.tele?.t ?? 0;
  let p = hudPrev.get(u.id);
  if (!p || t < p.t) { p = { y: u.y ?? 0, t, vs: 0 }; hudPrev.set(u.id, p); }
  else if (t - p.t >= 1) { p.vs = ((u.y ?? 0) - p.y) / (t - p.t); p.y = u.y ?? 0; p.t = t; }
  const home = map.home;
  const dist = home ? Math.hypot(u.x - home[0], u.z - home[1]) : null;
  const num = (v, d = 1) => v.toFixed(d).replace(".", ",");
  $("#hud-id").textContent = u.id;
  $("#hud-state").textContent = stateLabel(u);
  $("#hud-h").textContent = Math.round(u.alt ?? 0);
  $("#hud-d").textContent = dist == null ? "--" : dist >= 1000 ? num(dist / 1000) : Math.round(dist);
  $("#hud-du").textContent = dist != null && dist >= 1000 ? "km" : "m";
  $("#hud-v").textContent = `${num(u.speed ?? 0)} m/s`;
  $("#hud-vs").textContent = `${p.vs >= 0 ? "↑" : "↓"} ${num(Math.abs(p.vs))} m/s`;
  const bat = Math.max(0, Math.min(100, Math.round(u.battery ?? 0)));
  $("#hud-bat").textContent = bat;
  const ring = $("#hud-ring");
  ring.style.strokeDashoffset = String(100 - bat);
  ring.style.stroke = bat < 25 ? "var(--bad)" : bat < 50 ? "var(--warn)" : "var(--ok)";
}

// victimes : en vue opérationnelle, seulement celles signalées au PC
function visibleCasualties() {
  const truth = S.view === "truth";
  return [...S.casualties.values()].filter((c) => (c.known || truth) && c.status !== "disparu");
}

function renderCasualties(t) {
  const list = visibleCasualties();
  const order = { critique: 0, grave: 1, legere: 2 };
  const done = (c) => ["admis", "decede"].includes(c.status);
  list.sort((a, b) => (done(a) - done(b)) || (order[a.severity] - order[b.severity]) || (a.t_injured - b.t_injured));
  const ul = $("#fleet-casualties");
  const waiting = list.filter((c) => c.status === "au_sol").length;
  $("#cas-count").textContent = waiting ? `${waiting} en attente` : "";
  if (!list.length) { ul.innerHTML = `<li class="none">Aucune victime signalée</li>`; return; }
  ul.querySelector(".none")?.remove();
  const keep = new Set(list.map((c) => c.victim_id));
  for (const li of [...ul.children]) if (!keep.has(li.dataset.id)) li.remove();
  for (const c of list) {
    let li = ul.querySelector(`[data-id="${CSS.escape(c.victim_id)}"]`);
    if (!li) {
      li = document.createElement("li");
      li.className = "unit cas";
      li.dataset.id = c.victim_id;
      li.innerHTML = `<i class="dot"></i><span class="id"></span><span class="st"></span><span class="side"></span>`;
      li.addEventListener("click", () => select(c.victim_id, true));
    }
    ul.appendChild(li);   // réordonne
    li.style.setProperty("--c", SEV_COLOR[c.severity]);
    li.classList.toggle("done", done(c));
    li.classList.toggle("sel", c.victim_id === S.selected);
    $(".id", li).innerHTML = `${esc(c.victim_id)}<span class="sev" style="--c:${SEV_COLOR[c.severity]}">${SEV_LABEL[c.severity]}</span>${!c.known ? '<span class="tag unknown">NON SIGNALÉE</span>' : ""}`;
    $(".st", li).textContent = `${PERSON_LABEL[c.kind] || c.kind} · ${CAS_STATUS[c.status] || c.status}`;
    $(".side", li).textContent = done(c) ? "" : mmss((S.tele?.t || 0) - c.t_injured);
  }
}

function renderTop(t) {
  const w = t.world || {};
  $("#m-clock").textContent = w.clock || "--:--";
  $("#m-daynight").textContent = w.is_night ? "nuit" : "jour";
  $("#m-simtime").textContent = mmss(t.t);
  const sim = t.sim || {};
  $("#m-speed").textContent = sim.paused ? "en pause" : `x${String(sim.speed ?? 1).replace(".", ",")}`;
  $("#m-temp").textContent = w.temperature != null ? `${Math.round(w.temperature)} °C` : "--";
  $("#m-precip").textContent = w.precipitation && w.precipitation !== "aucune" ? w.precipitation : "sec";
  $("#m-wind").textContent = w.wind_speed != null ? `${Math.round(w.wind_speed)} m/s` : "--";
  $("#m-wind-arrow").style.transform = `rotate(${w.wind_dir_deg || 0}deg)`;
  $("#m-gust").textContent = w.wind_gust != null ? `rafales ${Math.round(w.wind_gust)} · vers ${compass(w.wind_dir_deg || 0)}` : "";
  const dg = $("#m-danger");
  dg.textContent = w.fire_danger_name || "--";
  dg.className = `danger-${Math.min(5, (w.fire_danger ?? 0) + 1)}`;
  $("#m-fire").textContent = w.fire_active ? `${w.burning_cells} foyers` : "aucun feu connu";
  $("#m-means").textContent = `${w.available_action_drones ?? "-"} · ${w.available_fire_trucks ?? "-"} · ${w.available_ambulances ?? "-"}`;
  const cw = w.casualties_waiting || 0, cc = w.casualties_in_care || 0, ca = w.casualties_admitted || 0;
  const mc = $("#m-cas");
  mc.textContent = w.casualties_known || 0;
  mc.style.color = cw ? "var(--sev-critique)" : "";
  $("#m-cas-detail").textContent = (w.casualties_known || 0) ? `${cw} en attente · ${cc} pris en charge · ${ca} admis` : "aucune signalée";
  $("#sim-pause").classList.toggle("on", !!sim.paused);
  $("#sim-pause").textContent = sim.paused ? "Reprendre" : "Pause";
  $$("#sim-speeds button").forEach((b) => b.classList.toggle("on", Number(b.dataset.speed) === sim.speed_index));
}

// liste de la flotte : éléments créés une fois puis mis à jour (pas de clignotement, clics préservés)
function renderFleet(t) {
  const truth = S.view === "truth";
  const drones = [], ground = [];
  for (const u of t.units || []) {
    if (!u.known && !truth) continue;
    (u.kind === "drone" ? drones : ground).push(u);
  }
  syncList($("#fleet-drones"), drones);
  syncList($("#fleet-ground"), ground);
  renderAid(t.radio?.mesh);
  renderDecisions(t);
  renderZones(t);
  const parks = $("#fleet-parks");
  parks.innerHTML = (t.parks || []).map((p, i) =>
    `<li class="park${p.evacuating ? " evac" : ""}"><span>${esc(p.name || `Parc n°${i + 1}`)}${p.evacuating ? " · évacuation" : ""}</span><b>${p.visitors}</b></li>`).join("");
}

// Entraide entre drones : demandes en cours et récentes, avec veto du PC (simulation sim/)
const AID_STATUS = { negociation: "en négociation", acceptee: "en route ou sur place", echec: "sans aide", terminee: "terminée", veto: "annulée par le PC" };
function renderAid(mesh) {
  const box = $("#aid");
  box.hidden = !mesh?.on;
  if (!mesh?.on) return;
  const reqs = [...(mesh.requests || [])].reverse();
  $("#aid-channel").textContent = `canal radio ${String(mesh.channel_pct ?? 0).replace(".", ",")} %`;
  const html = reqs.map((r) => {
    const live = r.status === "negociation" || r.status === "acceptee";
    const who = r.helpers.length ? r.helpers.join(", ") : r.asking ? `${r.asking} interrogé…` : "";
    const no = r.asked.filter((a) => a[1] !== "accepte").map((a) => `${a[0]} : ${a[1]}`).join(" · ");
    return `<li class="aid${live ? "" : " done"}" title="${esc(no)}"><div><b>${esc(r.id)}</b> ${esc(r.label)}${r.incident ? ` ${esc(r.incident)}` : ""}
      <span>${esc(r.by)} → ${esc(who || "personne")} · ${r.veto && live ? "veto transmis" : AID_STATUS[r.status] || esc(r.status)}</span></div>
      ${live && !r.veto ? `<button type="button" class="btn" data-veto="${esc(r.id)}" title="Annuler cette aide : le drone abandonne, le PC reprend la main">Veto</button>` : ""}</li>`;
  }).join("") || '<li class="none">Aucune demande</li>';
  const ul = $("#aid-list");
  if (ul.dataset.html !== html) { ul.innerHTML = html; ul.dataset.html = html; }
}
$("#aid-list").addEventListener("click", (e) => {
  const id = e.target.closest("[data-veto]")?.dataset.veto;
  if (id) command({ type: "v2v_veto", request: id }, `Veto sur ${id}`);
});

// ------------------------------------------------------------------ décision du PC : moyens au sol
// Le seuil thermique confirme un feu ; YOLO donne son avis (score) ; le PC répond oui ou non (sim/judge.py).
const VERDICT = { confirme: "YOLO confirme le feu", non_confirme: "YOLO ne confirme pas", sans_avis: "YOLO n'a pas d'avis" };
function renderDecisions(t) {
  const chip = $("#yolo-chip");
  chip.hidden = !t.yolo?.on;
  chip.classList.toggle("on", !!t.yolo?.model);
  chip.textContent = t.yolo?.model ? "YOLO actif" : "YOLO arrêté";
  chip.title = t.yolo?.model ? `${t.yolo.model} : les moyens au sol attendent la décision du PC`
    : "Analyseur non connecté (python -m server.analyzer) : les moyens au sol partent selon les règles";
  const box = $("#decisions");
  const list = (t.incidents || []).filter((i) => i.sol === "attente" || i.sol === "non");
  const keep = new Set(list.map((i) => i.id));
  for (const el of [...box.children]) if (!keep.has(el.dataset.inc)) el.remove();
  for (const i of list) {
    const y = i.yolo || {}, no = i.sol === "non";
    let el = box.querySelector(`[data-inc="${i.id}"]`);
    if (!el) { el = document.createElement("div"); el.dataset.inc = i.id; box.appendChild(el); }
    el.className = `decision ${esc(y.verdict || "")}${no ? " done" : ""}`;
    const score = y.score == null ? "pas de score" : `score ${y.score} % sur ${y.images} image${y.images > 1 ? "s" : ""}`;
    const html = `<img alt="Image thermique de ${esc(y.drone)}" title="Ouvrir la fiche de ${esc(y.drone)}" data-go="${esc(y.drone)}">
      <h3><b>${esc(i.id)}</b> · ${VERDICT[y.verdict] || "Avis attendu"}</h3>
      <p>${score} · ${i.cells} cellule${i.cells > 1 ? "s" : ""} en feu vue${i.cells > 1 ? "s" : ""} · ${esc(y.drone)}${y.indices?.length ? `<br>${esc(y.indices.join(" · "))}` : ""}</p>
      <div class="acts">${no ? "<p>Moyens au sol non déployés.</p>" : ""}<button type="button" class="btn go" data-yes="${esc(i.id)}">${no ? "Déployer quand même" : "Déployer les moyens au sol"}</button>
      ${no ? "" : `<button type="button" class="btn" data-no="${esc(i.id)}">Ne pas déployer</button>`}<button type="button" class="btn" data-see="${esc(i.id)}">Voir</button></div>`;
    if (el.dataset.html !== html) {
      const src = el.querySelector("img")?.src;
      el.innerHTML = html;
      el.dataset.html = html;
      if (src) el.querySelector("img").src = src;
    }
    const now = Date.now();
    if (now - Number(el.dataset.img || 0) > 2000) {      // dernière image thermique du drone qui voit le feu
      el.dataset.img = now;
      el.querySelector("img").src = `/api/video/${encodeURIComponent(y.drone)}.jpg?${now}`;
    }
  }
}
$("#decisions").addEventListener("click", (e) => {
  const d = e.target.dataset;
  if (d.yes) command({ type: "ground_decision", incident: d.yes, deploy: true }, `${d.yes} : moyens au sol déployés`);
  else if (d.no) command({ type: "ground_decision", incident: d.no, deploy: false }, `${d.no} : moyens au sol non déployés`);
  else if (d.go) select(d.go);
  else if (d.see) { const i = S.tele.incidents.find((x) => x.id === d.see); if (i) map.focus(i.x, i.z); }
});

// ------------------------------------------------------------------ zones quadrillées
// Liste des zones surveillées (avancement), et dessin d'une zone par l'opérateur : patrouille (en boucle) ou
// intervention (une fois, feu traité).
function renderZones(t) {
  const list = t.patrols || [];
  $("#zones-box").hidden = !map.geo || !t.patrols;
  const html = list.map((z) => {
    const n = z.done.split("1").length - 1, tot = z.cells.length;
    const pct = tot ? Math.round((100 * n) / tot) : 0;
    const what = z.kind === "boucle" ? "circuit" : z.mission === "intervention"
      ? { attaque: "attaque du feu", observation: "observation du feu" }[z.phase] || "intervention" : z.kind === "manuel" ? "zone dessinée" : "patrouille";
    const extra = [z.status === "suspendue" ? "en pause" : "", z.passes && z.kind === "manuel" ? `passage ${z.passes + 1}` : "",
      z.adjusted.length ? `ajustée (${z.adjusted.join(", ")})` : ""].filter(Boolean).join(" · ");
    return `<li class="zone" data-drone="${esc(z.drone)}" data-x="${z.cells[0]?.[0] ?? z.path[0]?.[0] ?? 0}" data-z="${z.cells[0]?.[1] ?? z.path[0]?.[1] ?? 0}">
      <div><b>${esc(z.kind === "boucle" ? z.drone : z.id)}</b> ${esc(z.drone)} · ${esc(what)}<span>${tot ? `${n}/${tot} mailles` : ""}${extra ? ` · ${esc(extra)}` : ""}</span></div>
      ${tot ? `<i class="zbar"><i style="width:${pct}%"></i></i>` : ""}
      ${z.kind === "manuel" ? `<button type="button" class="btn" data-zone="${esc(z.id)}" title="Abandonner cette zone : le drone est rendu à l'orchestrateur">Annuler</button>` : ""}</li>`;
  }).join("") || '<li class="none">Aucune zone</li>';
  const ul = $("#zones-list");
  if (ul.dataset.html !== html) { ul.innerHTML = html; ul.dataset.html = html; }
}
$("#zones-list").addEventListener("click", (e) => {
  const id = e.target.closest("[data-zone]")?.dataset.zone;
  if (id) { command({ type: "zone_cancel", zone: id }, `Zone ${id} annulée`); return; }
  const li = e.target.closest("li.zone");
  if (li) { map.reveal(Number(li.dataset.x), Number(li.dataset.z)); if (S.units.has(li.dataset.drone)) select(li.dataset.drone); }
});

const ZONE = { poly: null, drone: "auto", mission: "patrouille", step: null, shape: "poly" };
const SPEED = { sentinelle: 16, eclaireur: 10, relais: 11, largueur: 8 };       // vitesse de croisière (m/s)
const CELL = { sentinelle: 500, largueur: 60 };                                // maille par défaut (m), 120 sinon
const MAX_CELLS = 400;

function drawZone(drone = "auto", shape = ZONE.shape) {
  cancelPick();
  Object.assign(ZONE, { poly: null, drone, step: null, shape });
  $("#zone-form").hidden = true;
  $("#click-text").textContent = shape === "rect"
    ? "Cliquez deux coins opposés de la zone"
    : "Cliquez les sommets de la zone ; double-clic ou Entrée pour fermer, Retour arrière pour corriger";
  $("#click-banner").hidden = false;
  $(".mapzone").classList.add("picking");
  map.startDraw(shape, (poly) => {
    ZONE.poly = poly;
    $("#click-banner").hidden = true;
    $(".mapzone").classList.remove("picking");
    openZoneForm();
  });
}

function openZoneForm() {
  const poly = ZONE.poly;
  const cx = poly.reduce((s, p) => s + p[0], 0) / poly.length, cz = poly.reduce((s, p) => s + p[1], 0) / poly.length;
  const drones = [...S.units.values()].filter((u) => u.kind === "drone")
    .map((u) => ({ u, d: Math.hypot(u.x - cx, u.z - cz) })).sort((a, b) => a.d - b.d);
  const km = (d) => `${(d / 1000).toFixed(1).replace(".", ",")} km`;
  $("#zone-drone").innerHTML = '<option value="auto">Automatique (le plus proche capable)</option>'
    + drones.map(({ u, d }) => `<option value="${esc(u.id)}">${esc(u.id)} · ${esc(stateLabel(u))} · ${km(d)} · ${Math.round(u.battery)} %</option>`).join("");
  $("#zone-drone").value = S.units.has(ZONE.drone) ? ZONE.drone : "auto";
  $("#zone-form").hidden = false;
  updateZoneForm(true);
}

function zoneRole() {
  const u = S.units.get($("#zone-drone").value);
  if (u) return u;
  const area = polyArea(ZONE.poly);
  return { role: ZONE.mission === "intervention" ? "largueur" : area > 6e5 ? "sentinelle" : "eclaireur" };
}

function updateZoneForm(reset = false) {
  if (!ZONE.poly) return;
  const u = zoneRole(), area = polyArea(ZONE.poly);
  // maille du rôle, plus fine pour une petite zone, plus large pour ne pas dépasser 400 mailles
  const def = Math.max(Math.min(CELL[u.role] || 120, Math.max(40, Math.sqrt(area) / 3)), Math.sqrt(area / 320));
  if (reset) ZONE.step = null;
  const step = ZONE.step ?? Math.round(def / 5) * 5;
  $("#zone-step").value = step;
  $("#zone-step-v").textContent = `${step} m`;
  $$("#zone-mission button").forEach((b) => b.classList.toggle("on", b.dataset.m === ZONE.mission));
  const angle = gridAngle(ZONE.poly);
  const cells = gridCells(ZONE.poly, step, angle, MAX_CELLS);
  const start = u.x != null ? [u.x, u.z] : null;
  const path = cells ? gridSweep(cells, start) : [];
  map.showPreview(ZONE.poly, step, angle, cells, path);
  const len = pathLength(path);
  const v = SPEED[u.role] || 10;
  const info = cells
    ? `${(area / 1e4).toFixed(area < 1e5 ? 1 : 0).replace(".", ",")} ha · ${cells.length} mailles · ${(len / 1000).toFixed(1).replace(".", ",")} km, environ ${Math.max(1, Math.round(len / v / 60))} min sur zone`
      + (u.endurance_min && len / v / 60 > u.endurance_min * 0.7 ? " (plusieurs batteries, reprise automatique)" : "")
    : `Plus de ${MAX_CELLS} mailles : élargissez la maille ou réduisez la zone.`;
  $("#zone-info").textContent = info;
  $("#zone-info").classList.toggle("bad", !cells);
  $("#zone-note").textContent = ZONE.mission === "patrouille"
    ? "Patrouille : la zone est parcourue en boucle jusqu'à ce que vous rendiez la main."
    : u.role === "largueur" ? "Intervention : un passage ; tout feu trouvé dans la zone est attaqué aux boules extinctrices."
      : "Intervention : un passage ; tout feu trouvé dans la zone est observé et signalé (pas de boules à bord).";
  $("#zone-go").disabled = !cells;
}

function closeZoneForm() {
  $("#zone-form").hidden = true;
  ZONE.poly = null;
  map.stopDraw();
}

$("#zone-draw").addEventListener("click", () => drawZone("auto", "poly"));
$("#zone-rect").addEventListener("click", () => drawZone("auto", "rect"));
$("#zone-drone").addEventListener("change", () => { ZONE.drone = $("#zone-drone").value; updateZoneForm(true); });
$("#zone-mission").addEventListener("click", (e) => { const b = e.target.closest("button"); if (b) { ZONE.mission = b.dataset.m; updateZoneForm(true); } });
$("#zone-step").addEventListener("input", () => { ZONE.step = Number($("#zone-step").value); updateZoneForm(); });
$("#zone-cancel").addEventListener("click", closeZoneForm);
$("#zone-redo").addEventListener("click", () => { const d = $("#zone-drone").value; closeZoneForm(); drawZone(d); });
$("#zone-go").addEventListener("click", () => {
  const drone = $("#zone-drone").value;
  command({ type: "grid_zone", drone, mission: ZONE.mission, polygon: ZONE.poly, step: Number($("#zone-step").value) },
    `Zone transmise : ${ZONE.mission}${drone === "auto" ? "" : ` par ${drone}`}`);
  closeZoneForm();
});
document.addEventListener("keydown", (e) => {
  if (!map.draw || e.target.closest("input, textarea, select")) return;
  if (e.key === "Enter") map.closeDraw();
  else if (e.key === "Backspace") { e.preventDefault(); map.undoDraw(); }
});

// ------------------------------------------------------------------ planification de la surveillance
// 1. Zone : l'opérateur trace une grande zone, la simulation y repère les massifs forestiers (sim/coverage.py).
// 2. Drones : l'opérateur choisit les drones affectés à la surveillance (les autres restent au sol).
// 3. Plan de vol : secteurs, circuits, durée de cycle, couverture, liaison radio, de jour et de nuit (sim/coverage_plan.py).
const PLAN = { msg: null, step: "zone", mode: "day", pick: new Set(), part: 0.3, waiting: false, busy: false, shown: false, sel: null,
  run: null, runMode: null };   // run : exécution du plan dans la simulation (télémétrie « coverage_run »)
const ROLE_PLURAL = { sentinelle: "Sentinelles", eclaireur: "Éclaireurs", largueur: "Largueurs", relais: "Relais" };
const ROLE_ORDER = ["sentinelle", "eclaireur", "largueur", "relais"];
const nf = (v, d = 0) => Number(v).toLocaleString("fr-FR", { maximumFractionDigits: d, minimumFractionDigits: d });
const surf = (ha) => (ha >= 100 ? `${nf(ha / 100, ha >= 1000 ? 0 : 1)} km²` : `${nf(ha)} ha`);
const dur = (s) => {
  if (s == null) return "–";
  const m = Math.round(s / 60);
  if (m < 90) return `${m} min`;
  const h = Math.floor(m / 60), r = m % 60;
  return h >= 24 ? `${nf(m / 1440, 1)} j` : `${h} h ${String(r).padStart(2, "0")}`;
};

function planOnMap(meta) {
  if (!meta?.geo || PLAN.shown) return;
  PLAN.shown = true;                       // première carte : la planification s'ouvre d'elle-même
  openPlan();
}

function openPlan() {
  $("#plan-card").hidden = false;
  renderPlan();
}

function closePlan() {
  $("#plan-card").hidden = true;
  if (map.draw) cancelPick();
  closeCoords();
}

function showPlanOnMap() {
  map.setCoverage(PLAN.msg, { plan: PLAN.step === "plan", mode: PLAN.mode });
}

function setCoverage(m, fresh) {
  if (PLAN.waiting && !PLAN.coords) map.previewZone(null);   // zone saisie en coordonnées : la réponse remplace l'aperçu
  PLAN.waiting = false;
  if (m?.phase === "erreur") { PLAN.busy = false; toast(`Planification : ${m.error}`, true); renderPlan(); return; }
  const prev = PLAN.msg;
  PLAN.msg = m && (m.phase === "analyse" || m.phase === "plan") ? m : null;
  if (!PLAN.msg) PLAN.step = "zone";
  else if (m.phase === "plan") {
    PLAN.busy = false;
    PLAN.step = "plan";
    PLAN.pick = new Set(m.plan.drones);
    PLAN.part = m.plan.part_thermique;
  } else {
    PLAN.step = "drones";
    if (!prev) PLAN.pick = new Set();
  }
  PLAN.sel = null;
  showPlanOnMap();
  if (fresh && PLAN.msg) { openPlan(); if (m.phase === "analyse") map.fitCoverage(); }
  renderPlan();
}

function renderPlan() {
  const m = PLAN.msg;
  $("#plan-intro").hidden = !!m || PLAN.waiting || PLAN.coords;
  $("#plan-coord").hidden = !PLAN.coords || PLAN.waiting;
  $("#plan-wait").hidden = !PLAN.waiting;
  $("#plan-result").hidden = !m || PLAN.waiting || PLAN.coords;
  const order = ["zone", "drones", "plan"];
  $$("#plan-steps li").forEach((li) => {
    li.classList.toggle("on", li.dataset.step === PLAN.step);
    li.classList.toggle("done", order.indexOf(li.dataset.step) < order.indexOf(PLAN.step));
  });
  if (!m) return;
  const s = m.stats;
  const cell = (label, value, unit = "", title = "") => `<div${title ? ` title="${esc(title)}"` : ""}><dt>${label}</dt><dd>${value}${unit ? `<small>${unit}</small>` : ""}</dd></div>`;
  $("#plan-stats").innerHTML = [
    cell("Zone tracée", nf(s.zone_ha / 100, 1), "km²"),
    cell("Forêt retenue", nf(s.kept_ha / 100, 1), "km²"),
    cell("Part boisée", nf(s.forest_pct), "%"),
    cell("Massifs", s.massifs, `≥ ${nf(s.min_ha)} ha`),
    s.groves?.count ? cell("Bosquets à risque", s.groves.count, surf(s.groves.ha), "Bosquets de moins de 5 ha gardés dans le plan : risque de départ de feu au moins 1,5 fois la moyenne de la forêt")
      : cell("Bosquets écartés", s.small.count, surf(s.small.ha)),
    cell("Altitude", s.alt ? `${nf(s.alt[0])}–${nf(s.alt[1])}` : "–", "m"),
  ].join("");
  $("#plan-count").textContent = `· ${m.massifs.length}`;
  const rv = PLAN.step === "plan" ? m.plan?.revisit || {} : {};
  $("#massif-list").innerHTML = m.massifs.map((x) => {
    const r = rv[x.id];
    const rev = r ? ` · revisite ${dur(PLAN.mode === "day" ? r.guet_s ?? r.thermal_day_s : r.night_s)}` : "";
    return `<li class="massif${x.id === PLAN.sel ? " sel" : ""}" data-id="${esc(x.id)}" style="--c:${riskColor(x.risk_density)}"
      title="Forêt dense ${x.dense_pct} % · altitude ${x.alt[0]}–${x.alt[2]} m · point le plus loin de la base : ${nf(x.far_km, 1)} km">
      <i></i><b>${esc(x.id)}</b><span>${x.bosquet ? "bosquet à risque · " : ""}${surf(x.area_ha)} · risque ${nf(x.risk_pct, 1)} %${rev}</span><em>${nf(x.dist_km, 1)} km</em></li>`;
  }).join("") || '<li class="none">Aucun massif forestier dans cette zone</li>';
  $("#plan-note").textContent = `${nf(s.dense_pct)} % de forêt dense. La zone concentre ${nf(s.risk_share_pct, 1)} % du risque de départ de feu de la carte. `
    + "Couleur : densité du risque (vert faible, rouge fort). Distance : à la base drones.";
  $("#plan-drones").hidden = PLAN.step === "plan";
  $("#plan-out").hidden = PLAN.step !== "plan";
  if (PLAN.step === "plan") renderPlanOut(m); else renderDronePick(m);
}

function renderDronePick(m) {
  const fleet = m.fleet || [];
  $("#drone-pick").innerHTML = ROLE_ORDER.filter((r) => fleet.some((d) => d.role === r)).map((role) => {
    const ds = fleet.filter((d) => d.role === role);
    const n = ds.filter((d) => PLAN.pick.has(d.id)).length;
    const all = n === ds.filter((d) => d.available).length;
    return `<div class="dp-group"><div class="dp-head"><b>${ROLE_PLURAL[role] || role}<span>${n}/${ds.length} · ${esc(ds[0].use)}</span></b>
      <button type="button" data-all="${role}">${all ? "Aucun" : "Tous"}</button></div>`
      + ds.map((d) => `<label class="dp-row${d.available ? "" : " off"}" title="${esc(d.name)} · ${esc(d.base)} · sortie de ${d.endurance_min} min, rayon ${nf(d.reach_km, 1)} km${d.swath_m ? ` · bande thermique ${d.swath_m} m` : ""} · batterie : ${d.swap_min} min entre deux sorties">
        <input type="checkbox" data-id="${esc(d.id)}"${PLAN.pick.has(d.id) ? " checked" : ""}${d.available ? "" : " disabled"}>
        <b>${esc(d.id)}</b><span>${esc(d.base)}</span><em>${d.endurance_min} min · ${nf(d.reach_km, 1)} km</em></label>`).join("")
      + "</div>";
  }).join("");
  $("#plan-part").value = Math.round(PLAN.part * 100);
  $("#plan-part-v").textContent = `${Math.round(PLAN.part * 100)} %`;
  $("#plan-busy").hidden = !PLAN.busy;
  const useful = fleet.some((d) => PLAN.pick.has(d.id) && d.role !== "relais");
  $("#plan-go").disabled = PLAN.busy || !useful;
  $("#plan-go").textContent = PLAN.busy ? "Calcul en cours…" : useful ? `Calculer le plan (${PLAN.pick.size} drone${PLAN.pick.size > 1 ? "s" : ""})` : "Cochez au moins un drone de surveillance";
}

function renderPlanOut(m) {
  const p = m.plan, x = p[PLAN.mode], day = PLAN.mode === "day";
  $$("#plan-mode button").forEach((b) => b.classList.toggle("on", b.dataset.m === PLAN.mode));
  const rot = day && x.guet_s && x.guet_s < x.cycle_s - 60;          // rotation : la forêt est quadrillée en plusieurs cycles de guet
  $("#plan-mode-note").textContent = day ? (rot ? "guet fumée + quadrillage thermique par rotation" : "guet fumée + thermique ciblé") : "thermique seul (pas de fumée visible la nuit)";
  const cell = (label, value, unit = "", title = "") => `<div${title ? ` title="${esc(title)}"` : ""}><dt>${label}</dt><dd>${value}${unit ? `<small>${unit}</small>` : ""}</dd></div>`;
  const r = p.radio;
  const kpis = rot
    ? [cell("Forêt quadrillée en", dur(x.cycle_s), "", "Temps pour balayer toute la forêt de la zone en thermique : chaque cycle de guet balaie le lot de secteurs suivant (drone le plus chargé, batteries comprises)"),
      cell("Guet fumée tous les", dur(x.guet_s), "", "Plus long intervalle entre deux passages d'une Sentinelle sur un même point de guet")]
    : [cell(day ? "Cycle de jour" : "Cycle de nuit", dur(x.cycle_s), "", "Temps pour couvrir toute la forêt de la zone : fixé par le drone le plus chargé, batteries comprises")];
  if (day && p.guet.points.length) kpis.push(cell("Guet fumée", nf(p.guet.coverage_pct), "% forêt", `Part de la forêt où un panache naissant est visible depuis un point de guet (relief compris, moins de ${nf(p.guet.range_m / 1000)} km)`));
  kpis.push(cell("Thermique", nf(x.thermal_forest_pct), "% forêt", rot ? "Part de la forêt balayée en thermique sur une rotation complète" : "Part de la forêt balayée en thermique à chaque cycle"));
  kpis.push(cell("Risque en thermique", nf(x.thermal_risk_pct), "%", "Part du risque de départ de feu de la zone balayée en thermique à chaque cycle"));
  kpis.push(cell("Hors de portée", surf(p.out_of_reach.ha), "", "Forêt qu'aucun drone choisi ne peut atteindre"));
  kpis.push(cell("Liaison radio", nf(r.relays.length ? r.with_relays_pct : r.direct_pct), "% secteurs", r.relays.length
    ? `Directe : ${nf(r.direct_pct)} % ; avec ${r.relays.length} relais posé(s) sur des points hauts : ${nf(r.with_relays_pct)} %` : "Secteurs joints directement par la station de la base"));
  $("#plan-kpi").innerHTML = kpis.join("");
  const order = p.drones;
  const max = Math.max(...x.drones.map((d) => d.cycle_s));
  const live = !!PLAN.run?.active;
  $("#plan-table").innerHTML = `<thead><tr><th>Drone</th><th title="Durée prévue d'un cycle">Cycle</th>${live ? '<th title="Dernier cycle terminé dans la simulation, et avancement du cycle en cours">Mesuré</th>' : ""}<th>Sorties</th>${live ? "" : "<th>km</th>"}<th>${day ? "Guet · secteurs" : "Secteurs"}</th></tr></thead><tbody>`
    + x.drones.map((d) => `<tr data-id="${esc(d.id)}" class="${d.cycle_s === max && d.sorties.length ? "max" : ""}" style="--c:${d.color}"
        title="${d.idle ? `${esc(d.id)} reste au sol : ${esc(d.idle)}` : `${esc(d.id)} : ${d.sorties.length} sortie(s) de ${d.sortie_min} min au plus${d.swath_m ? `, lignes espacées de ${d.swath_m} m` : ""}, ${nf(d.thermal_ha)} ha balayés en thermique${d.lots > 1 ? `, en ${d.lots} cycles de guet (un lot de secteurs par cycle)` : ""}`}">
        <td><i class="${order.indexOf(d.id) >= 8 ? "dash" : ""}"></i>${esc(d.id)}</td><td>${d.sorties.length ? dur(d.cycle_s) : `<span class="idle">${d.idle?.startsWith("hors") ? "hors de portée" : d.idle?.startsWith("pas de caméra") ? "sans caméra" : "au sol"}</span>`}</td>${live ? `<td class="run" data-run="${esc(d.id)}"></td>` : ""}<td>${d.sorties.length}</td>
        ${live ? "" : `<td>${nf(d.km)}</td>`}<td>${day ? `${d.guet}${d.repassages ? `<span class="rep" title="${d.repassages} repassage(s) par cycle sur les points de guet les plus exposés au risque">+${d.repassages}</span>` : ""} · ${d.sectors}` : d.sectors}</td></tr>`).join("")
    + (p.radio.relays || []).map((q) => `<tr><td><i style="--c:#fff"></i>${esc(q.drone)}</td><td colspan="4">relais posé à ${nf(q.alt)} m, ${nf(q.dist_km, 1)} km</td></tr>`).join("")
    + "</tbody>";
  renderRun();
  renderCurve(p);
  $("#plan-warn").innerHTML = (p.warnings || []).map((w) => `<li>${esc(w)}</li>`).join("");
}

// Exécution du plan dans la simulation : état reçu à chaque télémétrie (sim/coverage_exec.py)
const RUN_STATE = { PATROL: "sur son circuit", RETURN_BASE: "retour", LANDING: "atterrit", STARTING: "décolle", SWAP: "batterie",
  IDLE: "au sol", TRANSPORT: "transporté", RELAY: "vers son point", RELAY_LANDED: "posé" };
function planRun(st) {
  const was = !!PLAN.run?.active;
  PLAN.run = st || null;
  $("#plan-hold").hidden = !st?.waiting;
  if (!st) return;
  if (st.active && st.mode !== PLAN.runMode) {           // jour / nuit : la vue suit le plan en cours
    PLAN.runMode = st.mode;
    PLAN.mode = st.mode;
    if (PLAN.step === "plan") { showPlanOnMap(); renderPlan(); return; }
  }
  if (!st.active) PLAN.runMode = null;
  if (was !== !!st.active) { renderPlan(); return; }
  if (PLAN.step === "plan" && !$("#plan-card").hidden) renderRun();
}

function renderRun() {
  const st = PLAN.run, m = PLAN.msg;
  if (!m?.plan) return;
  const live = !!st?.active, same = live && st.plan_t === m.t;
  const box = $("#plan-run-state");
  box.classList.toggle("on", live);
  const single = !!st?.single;
  if (!live) {
    box.innerHTML = "Les drones choisis attendent au sol. Une fois le plan validé, ils suivent leurs circuits"
      + (single ? " <b>une seule fois</b> (passage unique), puis restent au sol. " : " en boucle. ")
      + "Les autres restent au sol jusqu'à un ordre ou une demande d'entraide.";
  } else {
    const ds = st.drones || [];
    const air = ds.filter((d) => !["IDLE", "SWAP", "RELAY_LANDED"].includes(d.state)).length;
    const rv = st.revisit?.[st.mode];
    box.innerHTML = `<b>Plan ${st.mode === "night" ? "de nuit" : "de jour"} en cours</b> depuis ${dur((S.tele?.t ?? 0) - st.started_t)}. `
      + `${air}/${ds.length} drones en l'air.`
      + (rv ? ` Revisite mesurée : ${dur(rv.median_s)} en médiane, ${dur(rv.max_s)} au plus (${rv.n} passages).` : " Revisite mesurée : il faut deux passages au même endroit.")
      + (single ? `<br><b>Passage unique</b> : ${(st.drones || []).filter((d) => d.finished).length}/${(st.drones || []).filter((d) => d.mode).length} drone(s) ont fini leur passage ; le plan s'arrête quand tous sont au sol.` : "")
      + (same ? "" : "<br>Le plan affiché n'est pas celui qui tourne : validez-le pour le remplacer.");
  }
  const one = $("#plan-single");
  one.textContent = single ? "Reprendre la boucle" : "Passage unique";
  one.classList.toggle("on", single);
  one.title = single
    ? "Surveillance continue : les drones refont leur circuit sans fin (échange de batterie entre deux cycles)"
    : "Mission ponctuelle : chaque drone finit son passage en cours (ou en fait un seul), rentre et reste au sol ; le plan s'arrête quand tous ont fini";
  const launch = $("#plan-launch");
  launch.hidden = live && same;
  launch.textContent = live ? "Remplacer par ce plan" : "Valider et lancer le plan";
  $("#plan-stop").hidden = !live;
  if (!live) return;
  const by = new Map((st.drones || []).map((d) => [d.id, d]));
  $$("#plan-table td.run").forEach((td) => {
    const d = by.get(td.dataset.run);
    if (!d || !same) { td.textContent = "–"; return; }
    if (d.mode && d.mode !== PLAN.mode) { td.innerHTML = `–<small>plan ${d.mode === "night" ? "de nuit" : "de jour"}</small>`; return; }
    const what = d.finished && !["PATROL"].includes(d.state) ? (["IDLE", "SWAP"].includes(d.state) ? "passage terminé" : "fin du passage")
      : d.on_plan === false && !["IDLE", "SWAP", "RETURN_BASE", "LANDING", "TRANSPORT"].includes(d.state) ? "dérouté" : RUN_STATE[d.state] || d.state.toLowerCase();
    const p = Math.round(d.progress ?? 0);
    td.title = `${d.cycles ?? 0} cycle(s) terminé(s)${d.current_s != null ? `, cycle en cours depuis ${dur(d.current_s)}` : ""}${d.skipped ? `, ${d.skipped} point(s) hors de portée sautés` : ""}`;
    td.innerHTML = `${d.last_cycle_s ? dur(d.last_cycle_s) : "–"}<small>${p} % · ${esc(what)}</small><span class="bar" style="--p:${p}%"><b></b></span>`;
  });
}

// Deux petits graphiques (jour, nuit), un axe chacun : la durée du cycle selon le nombre de Sentinelles
// (les autres drones choisis inchangés). Point cerclé : la sélection actuelle.
function renderCurve(p) {
  const pts = p.curve || [];
  if (!pts.length) { $("#plan-curve").innerHTML = '<p class="hint">Pas de Sentinelle dans la flotte.</p>'; return; }
  const nSel = (PLAN.msg.fleet || []).filter((d) => d.role === "sentinelle" && p.drones.includes(d.id)).length;
  const panel = (key, title, color) => {
    const W = 170, H = 92, L = 34, R = 6, T = 14, B = 18;
    const data = pts.filter((q) => q[key] > 0);
    if (!data.length) return `<figure><figcaption>${title}</figcaption><p class="hint">–</p></figure>`;
    const xs = data.map((q) => q.sentinelles), ys = data.map((q) => q[key] / 3600);
    const x0 = Math.min(...xs), x1 = Math.max(...xs), y1 = Math.max(...ys) * 1.1;
    const sx = (v) => L + ((v - x0) / Math.max(1, x1 - x0)) * (W - L - R), sy = (v) => T + (1 - v / y1) * (H - T - B);
    const ticks = [0, y1 / 2, y1].map((v) => `<line class="grid" x1="${L}" x2="${W - R}" y1="${sy(v)}" y2="${sy(v)}"/><text class="tick" x="${L - 4}" y="${sy(v) + 3}" text-anchor="end">${v >= 10 ? nf(v) : nf(v, 1)} h</text>`).join("");
    const xt = xs.map((v) => `<text class="tick" x="${sx(v)}" y="${H - 4}" text-anchor="middle">${v}</text>`).join("");
    const line = `<polyline class="line" stroke="${color}" points="${data.map((q) => `${sx(q.sentinelles)},${sy(q[key] / 3600)}`).join(" ")}"/>`;
    const dots = data.map((q) => {
      const cover = key === "night_s" ? q.night_cover : q.day_cover ?? 100;
      const partial = cover < 100;
      const cur = q.sentinelles === nSel;
      const tip = `${q.sentinelles} Sentinelle${q.sentinelles > 1 ? "s" : ""} : cycle ${dur(q[key])}${partial ? ` (ne couvre que ${nf(cover)} % de la forêt)` : ""}`;
      return `<g><title>${esc(tip)}</title><circle class="hit" cx="${sx(q.sentinelles)}" cy="${sy(q[key] / 3600)}" r="9"/>
        <circle class="pt${cur ? " cur" : ""}" cx="${sx(q.sentinelles)}" cy="${sy(q[key] / 3600)}" r="${cur ? 5 : 4}" fill="${partial ? "#141b1e" : color}" stroke="${partial ? color : ""}"/>
        ${cur ? `<text class="val" x="${sx(q.sentinelles)}" y="${sy(q[key] / 3600) - 8}" text-anchor="middle">${dur(q[key])}</text>` : ""}</g>`;
    }).join("");
    return `<figure><figcaption>${title}</figcaption><svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(title)} : ${data.map((q) => `${q.sentinelles} Sentinelles ${dur(q[key])}`).join(", ")}">${ticks}${xt}${line}${dots}</svg></figure>`;
  };
  $("#plan-curve").innerHTML = panel("day_s", "Jour · nombre de Sentinelles", "#2fa8bf") + panel("night_s", "Nuit · nombre de Sentinelles", "#9a6cf0");
}

function drawPlanZone(shape) {
  cancelPick();
  closeCoords();
  if (!$("#zone-form").hidden) closeZoneForm();
  $("#click-text").textContent = shape === "rect"
    ? "Zone à surveiller : cliquez deux coins opposés"
    : "Zone à surveiller : cliquez les sommets ; double-clic ou Entrée pour fermer, Retour arrière pour corriger";
  $("#click-banner").hidden = false;
  $(".mapzone").classList.add("picking");
  map.startDraw(shape, (poly) => {
    $("#click-banner").hidden = true;
    $(".mapzone").classList.remove("picking");
    if (polyArea(poly) < 1e4) { toast("Zone trop petite (1 ha au moins)", true); map.stopDraw(); return; }
    sendPlanZone(poly);
    setTimeout(() => map.stopDraw(), 50);
  });
}

// Zone (repère local [[x, z]…]) transmise à la simulation pour l'analyse des massifs.
function sendPlanZone(poly) {
  PLAN.waiting = true;
  renderPlan();
  command({ type: "coverage_analyse", polygon: poly }, "Zone transmise : analyse des massifs forestiers");
  setTimeout(() => { if (PLAN.waiting) { PLAN.waiting = false; map.previewZone(null); renderPlan(); } }, 15000);   // pas de réponse : on rend la main
}

// ---- zone saisie en coordonnées (latitude, longitude), rectangle par deux coins ou polygone
// Une valeur : « 33,465 N », « 33.465 », « -5.183 », « 5,183 O », « 33°27'54" N », « 33°27,9' N ».
// axis : "lat" (N/S), "lon" (E/O/W) ou null si aucune lettre ; Sud et Ouest comptent en négatif.
const COORD_RE = /([-+−]?)\s*(\d+(?:[.,]\d+)?)(?:\s*°\s*(?:(\d+(?:[.,]\d+)?)\s*['′’]\s*)?(?:(\d+(?:[.,]\d+)?)\s*(?:["″”]|''))?)?(?:\s*(nord|sud|est|ouest|[nseow])\b)?/gi;
const num = (s) => (s ? Number(s.replace(",", ".")) : 0);

function coordTokens(text) {
  const out = [];
  for (const m of String(text).matchAll(COORD_RE)) {
    const [, sign, d, mi, se, hemi] = m;
    let v = num(d) + num(mi) / 60 + num(se) / 3600;
    const h = (hemi || "").toLowerCase()[0];
    if (sign === "-" || sign === "−" || h === "s" || h === "o" || h === "w") v = -v;
    out.push({ v, axis: h === "n" || h === "s" ? "lat" : h ? "lon" : null, dms: !!mi });
  }
  return out;
}

// Un champ du rectangle : une seule valeur, de l'axe attendu.
function coordValue(text, axis) {
  const t = coordTokens(text);
  if (t.length !== 1) throw new Error(text.trim() ? "une seule valeur par case" : "case vide");
  if (t[0].axis && t[0].axis !== axis) throw new Error(axis === "lat" ? "latitude attendue (N ou S)" : "longitude attendue (E, O ou W)");
  return t[0].v;
}

// Une ligne du polygone : latitude puis longitude (ou dans le désordre si les lettres le disent).
function coordLine(text) {
  const t = coordTokens(text);
  if (t.length !== 2) throw new Error("deux valeurs attendues : latitude puis longitude");
  let [a, b] = t;
  if (a.axis === "lon" || b.axis === "lat") [a, b] = [b, a];
  if (a.axis === "lon" || b.axis === "lat") throw new Error("une latitude et une longitude attendues");
  return [a.v, b.v];
}

// Lit le formulaire : { pts: [[lat, lon]…], bad: champ fautif } ; lève une erreur lisible.
function readCoords() {
  const rect = PLAN.coordShape === "rect";
  for (const el of $$("#plan-coord input, #plan-coord textarea")) el.removeAttribute("aria-invalid");
  const field = (id, axis) => {
    try { return coordValue($(id).value, axis); } catch (e) { $(id).setAttribute("aria-invalid", "true"); throw e; }
  };
  let pts;
  if (rect) {
    const la = [field("#coord-sw-lat", "lat"), field("#coord-ne-lat", "lat")];
    const lo = [field("#coord-sw-lon", "lon"), field("#coord-ne-lon", "lon")];
    const [s, n] = [Math.min(...la), Math.max(...la)], [w, e] = [Math.min(...lo), Math.max(...lo)];
    pts = [[s, w], [n, w], [n, e], [s, e]];
  } else {
    const lines = $("#coord-pts").value.split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
    try {
      pts = lines.map((l, i) => { try { return coordLine(l); } catch (e) { throw new Error(`ligne ${i + 1} : ${e.message}`); } });
      const [f, l] = [pts[0], pts[pts.length - 1]];
      if (pts.length > 3 && f[0] === l[0] && f[1] === l[1]) pts.pop();      // polygone refermé sur son premier sommet
      if (pts.length < 3 || pts.length > 40) throw new Error(`${pts.length} sommet(s) : il en faut de 3 à 40`);
    } catch (e) { $("#coord-pts").setAttribute("aria-invalid", "true"); throw e; }
  }
  for (const [la, lo] of pts) {
    if (Math.abs(la) > 90) throw new Error(`latitude ${nf(la, 4)} hors de −90…90`);
    if (Math.abs(lo) > 180) throw new Error(`longitude ${nf(lo, 4)} hors de −180…180`);
  }
  return pts;
}

const toLocal = (pts) => pts.map(([la, lo]) => toXZ(L.latLng(la, lo)).map((v) => Math.round(v * 10) / 10));

// Vérifie la zone saisie, l'affiche sur la carte et renvoie le polygone local (ou null).
function checkCoords(fit = false) {
  const info = $("#coord-info");
  const say = (text, bad) => { info.textContent = text; info.classList.toggle("bad", bad); };
  const filled = PLAN.coordShape === "rect" ? $$("#coord-rect input").some((el) => el.value.trim()) : $("#coord-pts").value.trim();
  let pts;
  try { pts = readCoords(); } catch (e) { map.previewZone(null); say(filled ? e.message : "", true); return null; }
  const wb = map.worldBounds, zb = L.latLngBounds(pts.map(([la, lo]) => L.latLng(la, lo)));
  if (wb && !wb.intersects(zb)) {
    map.previewZone(null);
    const flip = L.latLngBounds(pts.map(([la, lo]) => L.latLng(la, -lo)));
    say(wb.intersects(flip) ? "Zone hors de la carte : longitude à l'ouest ? Ajoutez O ou un signe −." : "Zone hors de la carte simulée.", true);
    return null;
  }
  const poly = toLocal(pts);
  map.previewZone(poly, fit);
  const ha = polyArea(poly) / 1e4;
  if (ha < 1) { say("Zone trop petite (1 ha au moins).", true); return null; }
  if (ha > 1e5) { say(`Zone de ${nf(ha / 100)} km² : 1 000 km² au plus.`, true); return null; }
  const xs = poly.map((p) => p[0]), zs = poly.map((p) => p[1]);
  const size = `${nf((Math.max(...xs) - Math.min(...xs)) / 1000, 1)} × ${nf((Math.max(...zs) - Math.min(...zs)) / 1000, 1)} km`;
  say(`${size} · ${surf(ha)}${wb && !wb.contains(zb) ? " · la partie hors de la carte sera ignorée" : ""}`, false);
  return poly;
}

const fmtLat = (v) => `${nf(Math.abs(v), 4)} ${v >= 0 ? "N" : "S"}`;
const fmtLon = (v) => `${nf(Math.abs(v), 4)} ${v >= 0 ? "E" : "O"}`;

function setCoordShape(s) {
  PLAN.coordShape = s;
  $$("#coord-shape button").forEach((b) => b.classList.toggle("on", b.dataset.s === s));
  $("#coord-rect").hidden = s !== "rect";
  $("#coord-poly").hidden = s !== "poly";
}

// Ouvre la saisie ; si une zone est déjà analysée, ses coordonnées pré-remplissent le formulaire.
function openCoords() {
  cancelPick();
  if (!$("#zone-form").hidden) closeZoneForm();
  const z = PLAN.msg?.zone;
  if (z?.length) {
    const g = z.map((p) => ll(...p));
    const xs = new Set(z.map((p) => p[0])), zs = new Set(z.map((p) => p[1]));
    if (z.length === 4 && xs.size === 2 && zs.size === 2) {               // rectangle aligné nord-sud
      const b = L.latLngBounds(g);
      $("#coord-sw-lat").value = fmtLat(b.getSouth()); $("#coord-sw-lon").value = fmtLon(b.getWest());
      $("#coord-ne-lat").value = fmtLat(b.getNorth()); $("#coord-ne-lon").value = fmtLon(b.getEast());
      setCoordShape("rect");
    } else {
      $("#coord-pts").value = g.map((p) => `${fmtLat(p.lat)}  ${fmtLon(p.lng)}`).join("\n");
      setCoordShape("poly");
    }
  } else setCoordShape(PLAN.coordShape || "rect");
  PLAN.coords = true;
  renderPlan();
  checkCoords(true);
  (PLAN.coordShape === "rect" ? $("#coord-sw-lat") : $("#coord-pts")).focus();
}

function closeCoords() {
  if (!PLAN.coords) return;
  PLAN.coords = false;
  map.previewZone(null);
  renderPlan();
}

$("#plan-coords").addEventListener("click", openCoords);
$("#plan-coords2").addEventListener("click", openCoords);
$("#coord-cancel").addEventListener("click", closeCoords);
$("#coord-shape").addEventListener("click", (e) => {
  const s = e.target.closest("button")?.dataset.s;
  if (!s || s === PLAN.coordShape) return;
  if (s === "poly" && !$("#coord-pts").value.trim()) {                       // le rectangle saisi devient la liste de sommets
    try { if (PLAN.coordShape === "rect") $("#coord-pts").value = readCoords().map(([la, lo]) => `${fmtLat(la)}  ${fmtLon(lo)}`).join("\n"); } catch { /* rectangle incomplet */ }
  }
  setCoordShape(s);
  checkCoords(true);
});
$("#plan-coord").addEventListener("input", () => checkCoords(false));
$("#plan-coord").addEventListener("change", () => checkCoords(true));   // case quittée : la carte se cadre sur la zone
$("#plan-coord").addEventListener("keydown", (e) => { if (e.key === "Escape") { e.stopPropagation(); closeCoords(); } });
$("#plan-coord").addEventListener("submit", (e) => {
  e.preventDefault();
  const poly = checkCoords(true);
  if (!poly) { toast($("#coord-info").textContent || "Coordonnées incomplètes", true); return; }
  PLAN.coords = false;
  sendPlanZone(poly);       // l'aperçu reste affiché jusqu'à la réponse de la simulation
});

$("#plan-open").addEventListener("click", () => ($("#plan-card").hidden ? openPlan() : closePlan()));
$("#plan-close").addEventListener("click", closePlan);
$("#plan-poly").addEventListener("click", () => drawPlanZone("poly"));
$("#plan-rect").addEventListener("click", () => drawPlanZone("rect"));
$("#plan-redo").addEventListener("click", () => drawPlanZone("poly"));
$("#plan-redo2").addEventListener("click", () => drawPlanZone("poly"));
$("#plan-clear").addEventListener("click", () => command({ type: "coverage_clear" }, "Planification effacée"));
$("#drone-pick").addEventListener("change", (e) => {
  const id = e.target.dataset?.id;
  if (!id) return;
  if (e.target.checked) PLAN.pick.add(id); else PLAN.pick.delete(id);
  renderPlan();
});
$("#drone-pick").addEventListener("click", (e) => {
  const role = e.target.dataset?.all;
  if (!role) return;
  const ds = (PLAN.msg?.fleet || []).filter((d) => d.role === role && d.available);
  const all = ds.every((d) => PLAN.pick.has(d.id));
  for (const d of ds) { if (all) PLAN.pick.delete(d.id); else PLAN.pick.add(d.id); }
  renderPlan();
});
$("#plan-part").addEventListener("input", () => {
  PLAN.part = Number($("#plan-part").value) / 100;
  $("#plan-part-v").textContent = `${$("#plan-part").value} %`;
});
$("#plan-go").addEventListener("click", () => {
  if (!PLAN.pick.size) return;
  PLAN.busy = true;
  renderPlan();
  command({ type: "coverage_plan", drones: [...PLAN.pick], part_thermique: PLAN.part }, "Drones transmis : calcul du plan de vol");
  setTimeout(() => { if (PLAN.busy) { PLAN.busy = false; renderPlan(); } }, 60000);
});
$("#plan-edit").addEventListener("click", () => { PLAN.step = "drones"; showPlanOnMap(); renderPlan(); });
$("#plan-export").addEventListener("click", () => {
  PLAN.exportPending = true;
  $("#plan-export").disabled = true;
  $("#plan-export").textContent = "Préparation de l'export…";
  command({ type: "coverage_export" }, "Export QGroundControl demandé");
  setTimeout(() => { if (PLAN.exportPending) onPlanExport(null); }, 20000);
});
function onPlanExport(m) {
  const mine = PLAN.exportPending;
  PLAN.exportPending = false;
  $("#plan-export").disabled = false;
  $("#plan-export").textContent = "Exporter pour QGroundControl (.zip)";
  if (!m) { if (mine) toast("Export QGroundControl : pas de réponse de la simulation", true); return; }
  if (!mine) return;                                       // export demandé depuis un autre poste
  const a = document.createElement("a");
  a.href = `${m.url}?t=${Date.now()}`;
  a.download = m.name;
  document.body.appendChild(a);
  a.click();
  a.remove();
  toast(`Export QGroundControl : ${m.day} sorties de jour, ${m.night} de nuit, ${m.relais} relais (${nf(m.size / 1024)} Ko)`);
}
$("#plan-launch").addEventListener("click", () => command({ type: "coverage_launch" }, "Plan validé : les drones partent sur leurs circuits"));
$("#plan-stop").addEventListener("click", () => command({ type: "coverage_stop" }, "Plan arrêté : les drones du plan rentrent"));
$("#plan-single").addEventListener("click", () => {
  const on = !PLAN.run?.single;
  command({ type: "coverage_single", on }, on ? "Passage unique : les drones finissent leur passage puis restent au sol" : "Surveillance en boucle rétablie");
});
$("#plan-mode").addEventListener("click", (e) => {
  const b = e.target.closest("button");
  if (!b) return;
  PLAN.mode = b.dataset.m;
  showPlanOnMap();
  renderPlan();
});
$("#plan-table").addEventListener("mouseover", (e) => map.highlightPlan(e.target.closest("tr[data-id]")?.dataset.id || null));
$("#plan-table").addEventListener("mouseleave", () => map.highlightPlan(null));
$("#massif-list").addEventListener("click", (e) => {
  const li = e.target.closest("li.massif");
  if (!li) return;
  PLAN.sel = li.dataset.id;
  $$("#massif-list li").forEach((x) => x.classList.toggle("sel", x === li));
  map.focusMassif(li.dataset.id);
});
map.onMassif = (id) => {
  if ($("#plan-card").hidden) openPlan();
  $("#massif-fold").open = true;
  PLAN.sel = id;
  const li = $(`#massif-list li[data-id="${CSS.escape(id)}"]`);
  $$("#massif-list li").forEach((x) => x.classList.toggle("sel", x === li));
  li?.scrollIntoView({ block: "nearest", behavior: "smooth" });
};

function syncList(ul, units) {
  const keep = new Set(units.map((u) => u.id));
  for (const li of [...ul.children]) if (!keep.has(li.dataset.id)) li.remove();
  for (const u of units) {
    let li = ul.querySelector(`[data-id="${CSS.escape(u.id)}"]`);
    if (!li) {
      li = document.createElement("li");
      li.className = "unit";
      li.dataset.id = u.id;
      li.innerHTML = `<i class="dot"></i><span class="id"></span><span class="st"></span><span class="side"></span>`;
      li.addEventListener("click", () => select(u.id, true));
      ul.appendChild(li);
    }
    li.style.setProperty("--c", unitColor(u));
    li.classList.toggle("sel", u.id === S.selected);
    $(".id", li).innerHTML = `${esc(u.id)}${u.manual ? '<span class="tag manual">MANUEL</span>' : ""}${!u.known ? '<span class="tag unknown">NON REPÉRÉ</span>' : ""}${u.link === false ? '<span class="tag unknown">HORS LIAISON</span>' : ""}`;
    $(".st", li).textContent = stateLabel(u);
    const side = $(".side", li);
    if (u.battery != null) {
      const b = Math.round(u.battery);
      side.innerHTML = `${b} %<span class="bar ${b < 25 ? "low" : b < 50 ? "mid" : ""}"><span style="width:${b}%"></span></span>`;
    } else if (u.water != null && u.max_water) {
      side.textContent = `eau ${u.water}/${u.max_water}`;
    } else side.textContent = "";
  }
}

// ------------------------------------------------------------------ fiche de l'unité sélectionnée
function select(id, reveal = false) {
  const changed = id !== S.selected;
  S.selected = id;
  map.select(id);
  $$(".unit").forEach((li) => li.classList.toggle("sel", li.dataset.id === id));
  if (changed && document.body.classList.contains("no-detail")) setPanel("detail", true);
  buildCard();
  if (changed) { const c = $("#unit-card"); c.classList.remove("enter"); void c.offsetWidth; c.classList.add("enter"); }
  renderHud();
  if (reveal) {   // choisie dans une liste : la carte vient doucement sur l'unité
    const u = S.units.get(id), c = S.casualties.get(id);
    const pos = u ? (map.unitPos(id) || [u.x, u.z]) : c ? (S.view === "truth" || !c.reported ? [c.position[0], c.position[2]] : c.reported) : null;
    if (pos) map.reveal(pos[0], pos[1]);
  }
}

// coupe le flux MJPEG de la fiche précédente (sinon le navigateur garde la connexion ouverte
// et le serveur continue de croire que le drone est regardé)
function stopVideo() {
  for (const img of $$("#unit-card img.video")) img.src = "data:,";
}

async function capture(id) {
  try {
    const r = await fetch(`/api/video/${encodeURIComponent(id)}/capture`, { method: "POST" });
    const d = await r.json();
    if (!r.ok) throw new Error(d.detail || r.statusText);
    const t = document.createElement("div");
    t.className = "toast";
    t.innerHTML = `Capture de ${esc(id)} enregistrée — <a href="${esc(d.url)}" target="_blank" rel="noopener">ouvrir</a>`;
    $("#toasts").appendChild(t);
    setTimeout(() => t.remove(), 6000);
  } catch (err) { toast(`Capture impossible : ${err.message}`, true); }
}

function buildCasualtyCard(c) {
  const card = $("#unit-card");
  stopVideo();
  card.dataset.id = c.victim_id;
  card.dataset.kind = "cas";
  card.style.setProperty("--c", SEV_COLOR[c.severity]);
  card.innerHTML = `<div class="uc-head"><span class="swatch"></span><div><h3>${esc(c.victim_id)}</h3><p>${esc(PERSON_LABEL[c.kind] || c.kind)} · ${esc(c.name)}</p></div></div>
    <span class="state-badge" data-f="state"></span><div class="stats" data-f="stats"></div>
    <ol class="timeline" data-f="timeline"></ol>
    <div class="btn-grid" style="margin-top:12px">
      <button type="button" class="btn svc urgences" data-act="cas-amb" style="grid-column:1/3">Envoyer une ambulance sur cette victime</button>
      <button type="button" class="btn" data-act="cas-focus" style="grid-column:1/3">Centrer la carte</button>
    </div>`;
  $("[data-act=cas-amb]", card).addEventListener("click", () => {
    const v = S.casualties.get(S.selected);
    if (v) command({ type: "dispatch_ambulance", victim: v.victim_id, target: v.reported || [v.position[0], v.position[2]] }, `Ambulance demandée pour ${v.victim_id}`);
  });
  $("[data-act=cas-focus]", card).addEventListener("click", () => {
    const v = S.casualties.get(S.selected);
    if (v) { const [x, z] = S.view === "truth" || !v.reported ? [v.position[0], v.position[2]] : v.reported; map.focus(x, z); }
  });
  refreshCasualtyCard(c);
}

function refreshCasualtyCard(c) {
  const card = $("#unit-card");
  $("[data-f=state]", card).textContent = CAS_STATUS[c.status] || c.status;
  const now = S.tele?.t || 0;
  const h = c.health;
  $("[data-f=stats]", card).innerHTML = [
    `<div class="stat"><label>Gravité</label><b style="color:${SEV_COLOR[c.severity]}">${SEV_LABEL[c.severity]}</b></div>`,
    `<div class="stat"><label>État de santé</label><b>${h} / 100</b><div class="gauge ${h < 25 ? "low" : h < 50 ? "mid" : ""}"><span style="width:${h}%"></span></div></div>`,
    `<div class="stat" style="grid-column:1/3"><label>Cause</label><b style="font-family:var(--sans);font-size:13px">${esc(c.cause_label)}</b></div>`,
    `<div class="stat"><label>Signalée par</label><b style="font-family:var(--sans);font-size:12px">${esc(c.reporter || (c.known ? "-" : "personne"))}</b></div>`,
    `<div class="stat"><label>Ambulance</label><b>${esc(c.ambulance || "-")}</b></div>`,
  ].join("");
  const step = (label, t) => `<li class="${t == null || t < 0 ? "todo" : ""}"><span>${label}</span><b>${t == null || t < 0 ? "—" : "+" + mmss(t - c.t_injured)}</b></li>`;
  $("[data-f=timeline]", card).innerHTML = [
    `<li><span>Blessure</span><b>${mmss(c.t_injured)}</b></li>`,
    step("Alerte reçue par le PC", c.t_reported),
    `<li class="${["admis", "decede"].includes(c.status) ? "todo" : ""}"><span>Depuis la blessure</span><b>${mmss(now - c.t_injured)}</b></li>`,
  ].join("");
  const btn = $("[data-act=cas-amb]", card);
  btn.disabled = !c.known || c.status !== "au_sol";
}

function buildCard() {
  const card = $("#unit-card");
  card.dataset.kind = "";
  const cas = S.casualties.get(S.selected);
  if (cas) { buildCasualtyCard(cas); return; }
  const u = S.units.get(S.selected);
  if (!u) { stopVideo(); card.innerHTML = `<p class="empty">Sélectionnez un drone ou un véhicule, dans la liste ou sur la carte.</p>`; card.dataset.id = ""; camsSync(); return; }
  card.dataset.id = u.id;
  card.style.setProperty("--c", unitColor(u));
  let html = `<div class="uc-head"><span class="swatch"></span><div><h3>${esc(u.id)}</h3><p>${esc(unitLabel(u))}</p></div></div>
    <span class="state-badge" data-f="state"></span><div class="stats" data-f="stats"></div>`;
  if (u.kind !== "drone" && map.geo) {          // moyens au sol : vue du conducteur (ou de l'équipe à pied) et poursuite
    html += `<div class="cams" data-f="cams"><div class="cam-slot cam-main" data-slot="0"></div>
        <div class="cam-thumbs"><div class="cam-slot cam-thumb" data-slot="1" title="Afficher en grand"></div></div></div>
      <div class="btn-grid" style="margin-bottom:8px"><a class="btn" style="grid-column:1/-1" href="/vue3d?suivre=${encodeURIComponent(u.id)}" target="_blank" rel="noopener">Suivre en 3D ↗</a></div>`;
  }
  if (u.kind === "drone") {
    // caméras en tête de fiche (visibles sans faire défiler), puis les ordres
    html += `<div class="cams" data-f="cams">
        <div class="cam-slot cam-main" data-slot="0"></div>
        <div class="cam-thumbs">
          <div class="cam-slot cam-thumb" data-slot="1" title="Afficher en grand"></div>
          <div class="cam-slot cam-thumb" data-slot="2" title="Afficher en grand"></div>
        </div>
      </div>
      <div hidden data-f="ir-src"><div class="video-box cam-src" data-src="ir">
        <img class="video" alt="Caméra thermique de ${esc(u.id)}" src="/video/${encodeURIComponent(u.id)}">
        <canvas class="boxes" data-f="boxes"></canvas>
        <div class="video-wait" data-f="vwait">Démarrage de la caméra…</div>
        <div class="osd">
          <span class="osd-tl"><i class="rec"></i>${esc(u.id)} <b data-f="osd-mode">VIS</b></span>
          <span class="osd-tr" data-f="osd-clock"></span>
          <span class="osd-bl" data-f="osd-left"></span>
          <span class="osd-br" data-f="osd-right"></span>
          <span class="osd-cross"></span>
        </div>
        <span class="cam-tag ir">Thermique · capteur</span>
      </div></div>
      <div class="cam-ctrl">
        ${u.role === "sentinelle" && map.geo ? `<div class="seg small" data-f="side" aria-label="Caméra visible affichée en FPV">
          <button type="button" data-side="l" title="Caméra latérale gauche : fixe, tournée de 90° à gauche de la route">Gauche</button><button type="button" data-side="f" title="Caméra avant">Avant</button><button type="button" data-side="r" title="Caméra latérale droite : fixe, tournée de 90° à droite de la route">Droite</button><button type="button" data-side="3" title="Les trois caméras en même temps : avant en grand, gauche et droite dessous">Les 3</button>
        </div>` : ""}
        <div class="seg small" data-f="pitch" aria-label="Orientation de la caméra">
          <button type="button" data-pitch="avant">Avant</button><button type="button" data-pitch="oblique">Oblique</button><button type="button" data-pitch="verticale">Verticale</button>
        </div>
        <div class="seg small" data-f="cmode" aria-label="Mode de la caméra">
          <button type="button" data-cmode="auto" title="Visible le jour, thermique la nuit">Auto</button><button type="button" data-cmode="visible">Visible</button><button type="button" data-cmode="thermique">Thermique</button>
        </div>
        <button type="button" class="btn" data-f="capture">Capture</button>
      </div>
      <div class="btn-grid" style="margin-top:12px">${DRONE_CMDS.filter((c) => !c.role || c.role === u.role)
      .map((c) => `<button type="button" class="btn" data-cmd="${c.k}">${c.label}${c.pick ? '<span class="k">clic</span>' : ""}</button>`).join("")}
      ${map.geo ? '<button type="button" class="btn" data-f="zone">Quadriller une zone<span class="k">dessin</span></button>' : ""}
      <button type="button" class="btn release" data-cmd="release" hidden>Rendre la main à l'orchestrateur</button>
      ${map.geo ? `<a class="btn" href="/vue3d?suivre=${encodeURIComponent(u.id)}" target="_blank" rel="noopener">Suivre en 3D ↗</a>` : ""}</div>
      <p class="hint" data-f="hint"></p>
      <div class="cam-ctrl">
        <span class="sim-label" style="width:auto">Boîtes</span>
        <div class="seg small" data-f="boxmode" aria-label="Boîtes affichées sur la vidéo">
          <button type="button" data-box="det" title="Détecteur à seuil sur l'image thermique : celui qui déclenche les alertes">${map.geo ? "Seuil" : "Simulées"}</button><button type="button" data-box="yolo">YOLO</button><button type="button" data-box="truth">Vérité terrain</button><button type="button" data-box="none">Aucune</button>
        </div>
      </div>
      <p class="hint" data-f="camstats"></p>
      <section class="analysis">
        <h4>Analyse de l'image <span class="src" data-f="vsrc"></span></h4>
        <ul class="det-list" data-f="dets"><li class="none">Aucune détection</li></ul>
        <div class="yolo-metrics" data-f="ymetrics"></div>
      </section>`;
  } else if (u.kind === "fire_truck") {
    html += `<div class="btn-grid"><button type="button" class="btn" data-act="recall-truck">Rappeler à la caserne</button></div>`;
  } else if (u.kind === "patrol") {
    html += `<div class="btn-grid"><button type="button" class="btn" data-act="recall-patrol">Rappeler les ${u.service === "police" ? "voitures de police" : "gardes"}</button></div>`;
  } else if (u.kind === "ambulance") {
    html += `<div class="btn-grid"><button type="button" class="btn" data-act="recall-amb" style="grid-column:1/3">Rappeler à l'hôpital (si la victime n'est pas encore prise en charge)</button></div>`;
  } else if (u.kind === "poacher_van") {
    html += `<div class="btn-grid">
      <button type="button" class="btn svc gardes" data-act="van-rangers">Envoyer les gardes</button>
      <button type="button" class="btn svc police" data-act="van-police">Envoyer la police</button>
      <button type="button" class="btn" data-act="van-track" style="grid-column:1/3">Filer avec un drone de surveillance</button></div>`;
  }
  stopVideo();
  card.innerHTML = html;
  $$("[data-cmd]", card).forEach((b) => b.addEventListener("click", () => droneCommand(b.dataset.cmd, b)));
  $$("[data-pitch]", card).forEach((b) => b.addEventListener("click", () =>
    command({ type: "set_camera", drone: u.id, pitch: b.dataset.pitch }, `Caméra de ${u.id} : ${b.textContent.toLowerCase()}`)));
  $$("[data-cmode]", card).forEach((b) => b.addEventListener("click", () =>
    command({ type: "set_camera", drone: u.id, mode: b.dataset.cmode }, `Caméra de ${u.id} : mode ${b.textContent.toLowerCase()}`)));
  $$("[data-side]", card).forEach((b) => b.addEventListener("click", () => {
    CAMS.side = b.dataset.side;
    try { localStorage.setItem("pc.cam_side", CAMS.side); } catch { /* stockage indisponible */ }
    mountCams(card, S.units.get(u.id) || u);
    camsSync();
    paintFpv();
  }));
  $("[data-f=capture]", card)?.addEventListener("click", () => capture(u.id));
  $("[data-f=zone]", card)?.addEventListener("click", () => drawZone(u.id));
  $$("[data-box]", card).forEach((b) => b.addEventListener("click", () => { S.boxMode = b.dataset.box; drawBoxes(); }));
  const vid = $("img.video", card);
  if (vid) vid.addEventListener("load", () => { const w = $("[data-f=vwait]", card); if (w) w.hidden = true; });
  $$("[data-act]", card).forEach((b) => b.addEventListener("click", () => unitAction(b.dataset.act)));
  mountCams(card, u);
  camsSync();
  refreshCard();
}

// ------------------------------------------------------------------ caméras du drone : FPV, TPV, thermique
// FPV : image visible nette de ce que voit la caméra du drone (rendu 3D sur le maillage photoréaliste Google,
// nacelle orientée par les boutons Avant / Oblique / Verticale) ; TPV : poursuite derrière le drone ;
// thermique : l'image du capteur simulé (MLX90640, 32 × 24 pixels), avec les boîtes de détection.
// Une grande vue et deux vignettes : un clic sur une vignette l'affiche en grand.
const CAMS = { feed: new DroneFeed(), cams: null, els: null, order: null };
CAMS.feed.fireSource = () => ({ src: map.fireTruth, grid: map.fireGrid, on: map.layerOn?.fire !== false });   // une caméra montre le feu réel
try { CAMS.order = JSON.parse(localStorage.getItem("pc.cameras")); } catch { /* stockage indisponible */ }
if (!Array.isArray(CAMS.order) || CAMS.order.length !== 3) CAMS.order = ["fpv", "tpv", "ir"];
// Sentinelle : caméra visible affichée en FPV : gauche (l), avant (f), droite (r) ou les trois (3)
try { CAMS.side = localStorage.getItem("pc.cam_side"); } catch { /* stockage indisponible */ }
if (!["l", "f", "r", "3"].includes(CAMS.side)) CAMS.side = "f";
const SIDE_TAG = { l: "FPV · caméra gauche", f: "FPV · caméra visible", r: "FPV · caméra droite", 3: "FPV · caméra avant" };

function camEls() {
  if (CAMS.els) return CAMS.els;
  const mk = (k, tag) => {
    const el = document.createElement("div");
    el.className = `cam-src cam-3d ${k}`;
    el.dataset.src = k;
    el.innerHTML = `<div class="dcam"></div>${k === "fpv" ? '<div class="dcam side l"></div><div class="dcam side r"></div><canvas class="boxes"></canvas>' : ""}`
      + `<span class="cam-tag">${tag}</span>${k === "fpv" ? '<span class="cam-tag side l">Gauche</span><span class="cam-tag side r">Droite</span><span class="cam-cross"></span>' : ""}`;
    el.cross = el.querySelector(".cam-cross");
    return el;
  };
  CAMS.els = { fpv: mk("fpv", '<i class="rec"></i>FPV · caméra visible'), tpv: mk("tpv", "TPV · poursuite") };
  return CAMS.els;
}

function mountCams(card, u) {
  const box = $("[data-f=cams]", card);
  if (!box) return;
  const els = { ir: $(".video-box.cam-src", card) };          // déjà placée dans une vue après un premier montage
  if (map.geo) Object.assign(els, camEls());
  // Sentinelle : caméras latérales fixes ; « Les 3 » : avant en grand, gauche et droite dessous (vue FPV en grand)
  const side = els.fpv && u.kind === "drone" && u.role === "sentinelle" ? CAMS.side : "f";
  CAMS.tri = side === "3";
  if (CAMS.tri && CAMS.order[0] !== "fpv") CAMS.order = ["fpv", ...CAMS.order.filter((k) => k !== "fpv")];
  if (els.fpv) {                                  // libellé de la vue embarquée selon l'unité
    const drone = u.kind === "drone";
    els.fpv.querySelector(".cam-tag").innerHTML = `<i class="rec"></i>${drone ? SIDE_TAG[side] : "FPV · équipage"}`;
    els.fpv.cross.hidden = !drone;
    els.fpv.classList.toggle("tri", CAMS.tri);
    els.fpv.classList.toggle("lat", side === "l" || side === "r");   // boîtes thermiques : caméra avant seulement
  }
  $$("[data-side]", card).forEach((b) => b.classList.toggle("on", b.dataset.side === side));
  const order = CAMS.order.filter((k) => els[k]);
  const slots = $$(".cam-slot", box);
  order.forEach((k, i) => { if (els[k].parentElement !== slots[i]) slots[i].appendChild(els[k]); });
  slots.forEach((sl, i) => { sl.hidden = i >= order.length; });
  box.classList.toggle("single", order.length === 1);
  if (map.geo && !CAMS.cams) {
    CAMS.cams = { fpv: new DroneCam($(".dcam", els.fpv), CAMS.feed, { mode: "fpv" }),
      tpv: new DroneCam($(".dcam", els.tpv), CAMS.feed, { mode: "tpv" }) };
  }
  for (const [k, c] of Object.entries(CAMS.cams || {})) { c.setDrone(u.id); c.setFps(order[0] === k ? 30 : 12); }
  CAMS.cams?.fpv.setSide(side === "l" ? -90 : side === "r" ? 90 : 0);
  if (CAMS.tri && CAMS.cams && !CAMS.sides) {      // créées au premier usage : chaque vue 3D coûte un rendu de plus
    CAMS.sides = { l: new DroneCam($(".dcam.side.l", els.fpv), CAMS.feed, { mode: "fpv" }),
      r: new DroneCam($(".dcam.side.r", els.fpv), CAMS.feed, { mode: "fpv" }) };
    CAMS.sides.l.setSide(-90);
    CAMS.sides.r.setSide(90);
  }
  if (CAMS.tri) for (const c of Object.values(CAMS.sides || {})) { c.setDrone(u.id); c.setFps(15); }
  paintFpv();                                       // efface les boîtes de l'unité précédente
  slots.slice(1).forEach((sl) => {
    sl.onclick = () => {
      const k = sl.firstElementChild?.dataset.src;
      const main = CAMS.order[0];
      if (!k || k === main) return;
      // la vignette cliquée passe en grand, la grande vue prend sa place
      CAMS.order = CAMS.order.map((x) => (x === k ? main : x === main ? k : x));
      try { localStorage.setItem("pc.cameras", JSON.stringify(CAMS.order)); } catch { /* stockage indisponible */ }
      mountCams(card, u);
      const m = $(".cam-main", box);
      m.classList.remove("swap"); void m.offsetWidth; m.classList.add("swap");
      drawBoxes();
    };
  });
}

// caméras 3D rendues seulement quand elles sont visibles (fiche d'un drone ouverte, panneau déplié)
function camsSync() {
  const on = !!CAMS.cams && map.geo && S.units.has(S.selected) && !document.body.classList.contains("no-detail");
  for (const c of Object.values(CAMS.cams || {})) c.setActive(on);
  for (const c of Object.values(CAMS.sides || {})) c.setActive(on && CAMS.tri);
}

function refreshCard() {
  const card = $("#unit-card");
  if (!S.selected) return;
  const cas = S.casualties.get(S.selected);
  if (cas) {
    if (card.dataset.id !== cas.victim_id || card.dataset.kind !== "cas") buildCasualtyCard(cas);
    else refreshCasualtyCard(cas);
    return;
  }
  const u = S.units.get(S.selected);
  if (!u) {
    if (card.dataset.id) { stopVideo(); card.innerHTML = `<p class="empty">${esc(S.selected)} n'est plus visible.</p>`; card.dataset.id = ""; }
    return;
  }
  if (card.dataset.id !== u.id) { buildCard(); return; }
  $("[data-f=state]", card).textContent = stateLabel(u) + (u.manual ? " · contrôle manuel" : "");
  const stats = [];
  const gauge = (v, max, cls = "") => `<div class="gauge ${cls}"><span style="width:${Math.max(0, Math.min(100, (v / max) * 100))}%"></span></div>`;
  if (u.battery != null) {
    const b = Math.round(u.battery);
    stats.push(`<div class="stat"><label>Batterie</label><b>${b} %</b>${gauge(b, 100, b < 25 ? "low" : b < 50 ? "mid" : "")}</div>`);
  }
  if (u.water != null && u.max_water) stats.push(`<div class="stat"><label>${esc(u.payload_label || "Eau")}</label><b>${u.water} / ${u.max_water}</b>${gauge(u.water, u.max_water, "water")}</div>`);
  if (u.endurance_min != null) stats.push(`<div class="stat"><label>Autonomie</label><b>${Math.round(u.endurance_min)} min</b></div>`);
  if (u.link != null) stats.push(`<div class="stat"><label>Liaison LoRa</label><b class="${u.link ? "" : "bad"}">${u.link ? (u.rssi != null ? `${Math.round(u.rssi)} dBm` : "OK") : "PERDUE"}</b></div>`);
  if (u.alt != null) stats.push(`<div class="stat"><label>Hauteur sol</label><b>${Math.round(u.alt)} m</b></div>`);
  if (u.speed != null) stats.push(`<div class="stat"><label>Vitesse</label><b>${Math.round(u.speed * 3.6)} km/h</b></div>`);
  if (u.power_w) stats.push(`<div class="stat"><label>Puissance</label><b>${u.power_w} W</b></div>`);
  stats.push(`<div class="stat"><label>Cap</label><b>${u.heading ?? "-"}° ${compass(u.heading || 0)}</b></div>`);
  if (map.geo) {
    const [lat, lon] = map.latlon(u.x, u.z);
    stats.push(`<div class="stat"><label>Position</label><b>${lat.toFixed(5)}, ${lon.toFixed(5)}</b></div>`);
  } else stats.push(`<div class="stat"><label>Position</label><b>${Math.round(u.x)} ; ${Math.round(u.z)}</b></div>`);
  const inc = (S.tele?.incidents || []).find((i) => i.id === u.mission);
  if (inc?.yolo?.score != null) stats.push(`<div class="stat"><label>Avis de YOLO sur ${esc(inc.id)}</label><b>${inc.yolo.score} % · ${inc.yolo.images} images</b>${gauge(inc.yolo.score, 100, inc.yolo.score < 30 ? "low" : inc.yolo.score < 60 ? "mid" : "")}</div>`);
  if (u.mission) stats.push(`<div class="stat"><label>Mission</label><b>${esc(u.mission)}${u.failsafe ? ` · retour auto (${esc(u.failsafe)})` : ""}</b></div>`);
  if (u.neighbors) {
    const km = (d) => (d >= 1000 ? `${(d / 1000).toFixed(1).replace(".", ",")} km` : `${d} m`);
    stats.push(`<div class="stat" style="grid-column:1/-1"><label>Drones voisins entendus</label><b>${
      u.neighbors.slice(0, 5).map((n) => `${esc(n.id)} ${km(n.d)}`).join(" · ") || "aucun"}</b></div>`);
  }
  if (u.cells_out != null) stats.push(`<div class="stat"><label>Cellules éteintes</label><b>${u.cells_out}</b></div>`);
  if (u.drones && u.drones.length) stats.push(`<div class="stat"><label>Drones</label><b>${esc(u.drones.join(", "))}</b></div>`);
  if (u.kind === "ambulance") stats.push(`<div class="stat"><label>Victime</label><b>${esc(u.victim || "-")}</b></div>`);
  $("[data-f=stats]", card).innerHTML = stats.join("");
  const rel = $("[data-cmd=release]", card);
  if (rel) rel.hidden = !u.manual;
  const tr = $("[data-cmd=track]", card);
  if (tr) tr.disabled = !nearestVan(u);
  refreshVideo(card, u);
  const hint = $("[data-f=hint]", card);
  if (hint) hint.textContent = u.manual
    ? "Sous votre contrôle : les règles ne réaffectent plus ce drone (sauf batterie faible ou vol interdit)."
    : "Piloté par l'orchestrateur. Un ordre le fait passer sous votre contrôle.";
}

// ------------------------------------------------------------------ vision : boîtes et analyses
const CLS = {
  personne: ["personne", "#5ad1ff"], personne_a_terre: ["personne à terre", "#ff4d4d"], vehicule: ["véhicule", "#ffd24d"],
  feu: ["feu", "#ff8a3d"], fumee: ["fumée", "#d0d0d0"],
};

// rectangles et étiquettes sur un calque ; place(W, H) : boîtes en pixels {cls, conf, temp_c, x, y, w, h}
function paintBoxes(cv, place) {
  const box = cv.parentElement;
  const W = box.clientWidth, H = box.clientHeight;
  if (cv.width !== W || cv.height !== H) { cv.width = W; cv.height = H; }
  const g = cv.getContext("2d");
  g.clearRect(0, 0, W, H);
  const thumb = !!cv.closest(".cam-thumb");            // vignette : rectangles sans texte
  g.lineWidth = 1.5;
  g.font = "600 10px Consolas, monospace";
  for (const d of place(W, H)) {
    const c = (CLS[d.cls] || ["?", "#fff"])[1], bw = Math.max(8, d.w), bh = Math.max(8, d.h);   // toujours visible, même de loin
    const bx = d.x + d.w / 2 - bw / 2, by = d.y + d.h / 2 - bh / 2;
    g.strokeStyle = c;
    g.strokeRect(bx, by, bw, bh);
    if (thumb) continue;
    const label = (CLS[d.cls] || [d.cls])[0] + (d.temp_c != null ? ` ${d.temp_c >= 299 ? "≥ 300" : d.temp_c} °C` : "")
      + (d.conf != null ? " " + Math.round(d.conf * 100) + "%" : "");
    const tw = g.measureText(label).width + 6;
    const ty = by > 13 ? by - 13 : by + bh;
    g.fillStyle = c;
    g.fillRect(bx, ty, tw, 13);
    g.fillStyle = "#081013";
    g.fillText(label, bx + 3, ty + 10);
  }
}

// boîtes sur la vue FPV : la caméra bouge entre deux images thermiques, elles sont replacées en continu
function paintFpv() {
  const cv = CAMS.els?.fpv.querySelector("canvas.boxes");
  if (cv?.isConnected) paintBoxes(cv, () => CAMS.cams?.fpv.screenBoxes() || []);
}
setInterval(() => { if (CAMS.cams?.fpv.boxPts?.length) paintFpv(); }, 66);

function drawBoxes() {
  const card = $("#unit-card");
  const cv = $(".video-box canvas.boxes", card);
  if (!cv) return;
  const speed = S.tele?.sim?.speed || 1, age = (x) => (S.tele?.t ?? x.t) - x.t;
  const live = (x) => (x && age(x) < 10 + 4 * speed ? x : null);      // caméra arrêtée (drone posé) : plus de boîtes
  const sim = live(S.vision[S.selected]), yo = live(S.yolo[S.selected]);
  // fraîcheur : des résultats YOLO trop anciens ne correspondent plus à l'image affichée
  const yoloFresh = yo && sim ? Math.abs((yo.t || 0) - (sim.t || 0)) < Math.max(3, 0.6 * speed) : !!yo;
  const m = S.boxMode === "yolo" ? (yoloFresh ? yo : null) : (sim || yo);
  $$("[data-box]", card).forEach((b) => b.classList.toggle("on", b.dataset.box === S.boxMode));
  const list = !m || S.boxMode === "none" ? [] : (S.boxMode === "truth" ? m.truth : m.det) || [];
  paintBoxes(cv, (W, H) => list.map((d) => ({ ...d, x: d.box[0] * W, y: d.box[1] * H, w: (d.box[2] - d.box[0]) * W, h: (d.box[3] - d.box[1]) * H })));
  CAMS.cams?.fpv.setBoxes(m?.cam, list);               // mêmes boîtes reportées sur la vue FPV
  paintFpv();
  // liste des détections de l'image courante
  const ul = $("[data-f=dets]", card);
  if (!ul) return;
  $("[data-f=vsrc]", card).textContent = m ? (m.source === "yolo" ? "YOLO (" + (m.model || "") + ")" : map.geo ? "seuil thermique" : "détecteur simulé") + " · " + m.mode
    : (S.boxMode === "yolo" ? "YOLO : service d'analyse non lancé ou en attente" : "");
  const dets = (m && m.det ? m.det : []).slice().sort((a, b) => b.conf - a.conf);
  ul.innerHTML = dets.length
    ? dets.map((d) => '<li><i style="background:' + (CLS[d.cls] || ["", "#fff"])[1] + '"></i>' + esc((CLS[d.cls] || [d.cls])[0])
      + (d.temp_c != null ? ` ${d.temp_c >= 299 ? "≥ 300" : d.temp_c} °C` : "") + "<b>" + Math.round(d.conf * 100) + " %</b>" + (d.fp ? "<em>fausse alerte probable</em>" : "") + "</li>").join("")
    : '<li class="none">Aucune détection</li>';
}

// précision / rappel de YOLO face à la vérité terrain, sur les 300 dernières images analysées
function drawMetrics() {
  const el = $("#unit-card [data-f=ymetrics]");
  const m = S.yoloMetrics;
  if (!el || !m) return;
  const pct = (v) => (v == null ? "—" : Math.round(v * 100) + " %");
  const rows = Object.entries(m.classes || {}).map(([c, v]) =>
    "<tr><td>" + esc((CLS[c] || [c])[0]) + "</td><td>" + pct(v.precision) + "</td><td>" + pct(v.recall) + "</td><td>" + (v.tp + v.fn) + "</td></tr>").join("");
  el.innerHTML = '<p class="hint">YOLO ' + esc(m.model || "") + " · " + m.fps + " img/s · " + (m.ms ?? "-") + " ms/image · "
    + m.frames + " images</p>" + (rows ? '<table><tr><th>Classe</th><th>Précision</th><th>Rappel</th><th>Objets</th></tr>' + rows + "</table>" : "");
}

// alertes de la vision (événements vision_*), toutes caméras : dans le fil des communications (filtre « Vision »)
function addAlert(m) {
  const d = m.data || {};
  S.alerts.unshift({ t: m.t, name: m.name, d });
  S.alerts.length = Math.min(S.alerts.length, 50);
  const li = document.createElement("li");
  const what = { vision_person: d.suspect ? "personne SUSPECTE" : "personne", vision_casualty: "personne à terre",
    vision_vehicle: "véhicule", vision_fire: "feu", vision_smoke: "fumée" }[m.name] || m.name;
  const urgent = d.suspect || m.name === "vision_casualty" || m.name === "vision_smoke";
  li.className = "prio-" + (urgent ? "haute" : "basse") + " has-pos";
  li.dataset.service = "vision";
  li.style.setProperty("--c", (CLS[d.class] || ["", "#5ad1ff"])[1]);
  li.hidden = S.filter !== "all" && S.filter !== "vision";
  const extra = (d.zone ? ", " + esc(String(d.zone).replace("_", " ")) : "") + (d.thermal ? ", thermique" : "");
  li.innerHTML = '<span class="t">' + mmss(m.t) + '</span><div><span class="who"><span class="svc">' + esc(d.drone_id)
    + '</span><span class="arrow">·</span>caméra</span> <span class="txt">' + esc(what) + " ("
    + Math.round((d.confidence || 0) * 100) + " %" + extra + ")</span></div>";
  const pos = d.position;
  if (Array.isArray(pos)) li.addEventListener("click", () => map.focus(pos[0], pos[pos.length - 1]));
  prepend($("#radio-list"), li);
}

// affichage tête haute (données de télémétrie, pas incrustées dans l'image) et réglages caméra
function refreshVideo(card, u) {
  if (!$(".video-box", card)) return;
  const v = S.tele?.video || {};
  const cam = (v.cams || {})[u.id] || {};
  const w = S.tele?.world || {};
  $("[data-f=osd-mode]", card).textContent = cam.thermal ? "IR" : "VIS";
  $(".video-box", card).classList.toggle("ir", !!cam.thermal);
  $("[data-f=osd-clock]", card).textContent = `${w.clock || "--:--"} · ${mmss(S.tele?.t)}`;
  $("[data-f=osd-left]", card).textContent = `H ${Math.round(u.alt ?? 0)} m · ${Math.round((u.speed ?? 0) * 3.6)} km/h`;
  $("[data-f=osd-right]", card).textContent = `CAP ${String(u.heading ?? 0).padStart(3, "0")}° · BAT ${Math.round(u.battery ?? 0)} %`;
  $$("[data-pitch]", card).forEach((b) => b.classList.toggle("on", b.dataset.pitch === cam.pitch));
  $$("[data-cmode]", card).forEach((b) => b.classList.toggle("on", b.dataset.cmode === cam.mode));
  const st = $("[data-f=camstats]", card);
  if (v.engine === "sim") st.textContent = cam.model
    ? `Caméra thermique ${cam.model} simulée : ${cam.w}×${cam.h} pixels (affichés en 320×240), ${cam.fps ?? 0} img/s. Pas de caméra visible simulée.`
    : "Ce drone n'a pas de caméra.";
  else if (v.enabled === false) st.textContent = "Caméras désactivées (Godot lancé sans affichage, ou cameras.enabled = false).";
  else st.textContent = `Caméra : ${cam.w || "-"}×${cam.h || "-"} · ${cam.fps ?? 0} img/s`
    + (cam.gpu_ms ? ` · rendu ${cam.gpu_ms} ms GPU` : "")
    + ` — jeu : ${v.engine_fps ?? "-"} img/s (vue principale ${v.main_gpu_ms ?? "-"} ms GPU), ${v.renders_per_s ?? 0} rendus caméra/s`;
  if ((cam.fps || 0) > 0) { const wt = $("[data-f=vwait]", card); if (wt) wt.hidden = true; }
}

function nearestVan(from) {
  let best = null, bd = Infinity;
  for (const v of S.units.values()) {
    if (v.kind !== "poacher_van" || !v.known) continue;
    const d = Math.hypot(v.x - from.x, v.z - from.z);
    if (d < bd) { bd = d; best = v; }
  }
  return best;
}

function droneCommand(k, btn) {
  const u = S.units.get(S.selected);
  if (!u) return;
  const def = DRONE_CMDS.find((c) => c.k === k);
  if (k === "release") { command({ type: "release", drone: u.id }, `${u.id} rendu à l'orchestrateur`); return; }
  if (k === "track") {
    const v = nearestVan(u);
    if (v) command({ type: "track", drone: u.id, group: v.group }, `${u.id} : filature du groupe ${v.group}`);
    return;
  }
  if (def.pick) {
    startPick(`${def.pick} ${u.id}`, btn, (x, z) => command({ type: k, drone: u.id, target: [x, z] }, `${u.id} : ${def.label.toLowerCase()}`));
    return;
  }
  command({ type: k, drone: u.id }, `${u.id} : ${def.label.toLowerCase()}`);
}

function unitAction(act) {
  const u = S.units.get(S.selected);
  if (!u) return;
  if (act === "recall-truck") command({ type: "recall_firefighters", unit: u.id }, `${u.id} rappelé à la caserne`);
  if (act === "recall-amb") command({ type: "recall_ambulances", unit: u.id }, `${u.id} rappelée à l'hôpital`);
  if (act === "recall-patrol") command({ type: u.service === "police" ? "recall_police" : "recall_rangers" }, "Rappel transmis");
  if (act === "van-rangers") command({ type: "dispatch_rangers", target: [u.x, u.z], count: 2 }, "Gardes forestiers engagés");
  if (act === "van-police") command({ type: "dispatch_police", target: [u.x, u.z], count: 2 }, "Police engagée");
  if (act === "van-track") {
    const d = [...S.units.values()].filter((x) => x.kind === "drone" && x.role === "surveillance" && (x.battery ?? 0) > 30)
      .sort((a, b) => Math.hypot(a.x - u.x, a.z - u.z) - Math.hypot(b.x - u.x, b.z - u.z))[0];
    if (!d) { toast("Aucun drone de surveillance disponible", true); return; }
    command({ type: "track", drone: d.id, group: u.group }, `${d.id} : filature du groupe ${u.group}`);
  }
}

// ------------------------------------------------------------------ sélection d'un point sur la carte
function startPick(text, btn, done) {
  cancelPick();
  S.pick = { done, btn };
  btn?.classList.add("picking");
  $("#click-text").textContent = text;
  $("#click-banner").hidden = false;
  $(".mapzone").classList.add("picking");
  map.setPicking(true);
}

function finishPick(x, z) {
  const p = S.pick;
  cancelPick();
  if (p) { p.done(Math.round(x * 10) / 10, Math.round(z * 10) / 10); map.focus(x, z); }
}

function cancelPick() {
  if (map.draw) map.stopDraw();
  S.pick?.btn?.classList.remove("picking");
  S.pick = null;
  $("#click-banner").hidden = true;
  $(".mapzone").classList.remove("picking");
  map.setPicking(false);
}

$("#click-cancel").addEventListener("click", cancelPick);
document.addEventListener("keydown", (e) => { if (e.key === "Escape") { cancelPick(); if (!$("#zone-form").hidden) closeZoneForm(); } });

// ------------------------------------------------------------------ communications, journal, événements
const MAX_FEED = 400;

function clearFeeds() {
  for (const id of ["#radio-list", "#log-list", "#event-list"]) $(id).innerHTML = "";
  S.counts = { radio: 0, logs: 0, events: 0 };
  updateCounts();
}

function updateCounts() {
  $("#n-radio").textContent = S.counts.radio || "";
  $("#n-radio-tab").textContent = S.counts.radio || "";
  $("#n-logs").textContent = S.counts.logs || "";
  $("#n-events").textContent = S.counts.events || "";
}

function prepend(list, li) {
  list.prepend(li);
  while (list.children.length > MAX_FEED) list.lastChild.remove();
}

function addRadio(m) {
  const svc = SERVICES[m.service] || SERVICES.pc;
  const li = document.createElement("li");
  li.dataset.service = m.service || "pc";
  li.className = `prio-${m.priority || "normale"}${m.operator ? " op" : ""}`;
  li.style.setProperty("--c", svc[1]);
  li.hidden = S.filter !== "all" && li.dataset.service !== S.filter;
  li.innerHTML = `<span class="t">${mmss(m.t)}</span><div><span class="who"><span class="svc">${esc(m.from)}</span><span class="arrow">→</span>${esc(m.to)}</span> <span class="txt">${esc(m.text)}</span></div>`;
  if (Array.isArray(m.position) && m.position.length === 2) {
    li.classList.add("has-pos");
    li.title = "Centrer la carte sur ce point";
    li.addEventListener("click", () => map.focus(m.position[0], m.position[1]));
  }
  prepend($("#radio-list"), li);
  S.counts.radio++;
  updateCounts();
}

function addLog(m) {
  const li = document.createElement("li");
  li.className = `lvl-${m.level || "info"}`;
  li.innerHTML = `<span class="t">${mmss(m.t)}</span><span class="txt">${esc(m.text)}</span>`;
  prepend($("#log-list"), li);
  S.counts.logs++;
  updateCounts();
}

function addEvent(m) {
  const li = document.createElement("li");
  const data = m.data ? JSON.stringify(m.data) : "";
  li.innerHTML = `<span class="t">${mmss(m.t)}</span><div><span class="ev">${esc(m.name)}</span> <span class="ev-data" title="${esc(data)}">${esc(data)}</span></div>`;
  prepend($("#event-list"), li);
  S.counts.events++;
  updateCounts();
}

// filtres par service
const filters = $("#radio-filters");
filters.innerHTML = [["all", "Tous", "#44c2d8"], ...["pompiers", "gardes", "police", "urgences", "drones", "bucherons"].map((k) => [k, SERVICES[k][0], SERVICES[k][1]]), ["vision", "Vision", "#5ad1ff"]]
  .map(([k, label, c]) => `<button type="button" class="chip${k === "all" ? " on" : ""}" data-f="${k}" style="--c:${c}">${label}</button>`).join("");
filters.addEventListener("click", (e) => {
  const b = e.target.closest(".chip");
  if (!b) return;
  S.filter = b.dataset.f;
  $$(".chip", filters).forEach((c) => c.classList.toggle("on", c === b));
  $$("#radio-list li").forEach((li) => { li.hidden = S.filter !== "all" && li.dataset.service !== S.filter; });
});

// onglets
$$(".tabs > button").forEach((b) => b.addEventListener("click", () => {
  $$(".tabs > button").forEach((x) => x.classList.toggle("on", x === b));
  $$(".tab-body").forEach((x) => { x.hidden = x.dataset.body !== b.dataset.tab; });
  filters.hidden = b.dataset.tab !== "radio";
}));

// message de l'opérateur
$("#radio-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const text = $("#radio-text").value.trim();
  if (!text) return;
  const service = $("#radio-to").value;
  send({ type: "radio", service, text }, `Message transmis : ${SERVICES[service][0]}`);
  $("#radio-text").value = "";
});

// ------------------------------------------------------------------ engagement des services
$$("[data-svc]").forEach((b) => b.addEventListener("click", () => {
  const kind = b.dataset.svc;
  if (kind === "evacuate_park") {
    command({ type: "evacuate_park", park: Number(b.dataset.park), count: 1 }, `Évacuation du parc ${Number(b.dataset.park) + 1} demandée`);
    return;
  }
  if (kind === "recall_firefighters") { command({ type: "recall_firefighters", unit: "all" }, "Fourgons rappelés"); return; }
  if (kind === "recall_forward_base") { command({ type: "recall_forward_base" }, "Base avancée rappelée"); return; }
  if (kind === "recall_ambulances") { command({ type: "recall_ambulances", unit: "all" }, "Ambulances rappelées"); return; }
  if (kind === "dispatch_ambulance") {
    // la victime signalée en attente la plus proche du clic (sinon : la plus grave)
    startPick("Cliquez sur la carte : la victime à secourir", b, (x, z) => {
      let best = null, bd = 80;
      for (const c of S.casualties.values()) {
        if (!c.known || c.status !== "au_sol" || !c.reported) continue;
        const d = Math.hypot(c.reported[0] - x, c.reported[1] - z);
        if (d < bd) { bd = d; best = c; }
      }
      command({ type: "dispatch_ambulance", victim: best ? best.victim_id : "auto", target: [x, z] },
        best ? `Ambulance demandée pour ${best.victim_id}` : "Ambulance demandée (victime en attente la plus grave)");
    });
    return;
  }
  const what = { dispatch_firefighters: ["le feu à attaquer", "Pompiers engagés"], dispatch_rangers: ["les braconniers à intercepter", "Gardes forestiers engagés"],
    dispatch_police: ["le point à boucler", "Police engagée"], deploy_forward_base: ["le feu à rejoindre", "Base avancée en route"] }[kind];
  startPick(`Cliquez sur la carte : ${what[0]}`, b, (x, z) => command({ type: kind, target: [x, z], count: 2 }, what[1]));
}));

// ------------------------------------------------------------------ panneau Simulation
$("#sim-pause").addEventListener("click", () => command({ type: "sim_pause", paused: !(S.tele?.sim?.paused) }));
$$("#sim-speeds button").forEach((b) => b.addEventListener("click", () => command({ type: "sim_speed", index: Number(b.dataset.speed) })));
const bindOut = (inp, out, fmt) => { const f = () => { $(out).textContent = fmt(Number($(inp).value)); }; $(inp).addEventListener("input", f); f(); };
bindOut("#sim-wind-speed", "#sim-wind-speed-v", (v) => `${v} m/s`);
bindOut("#sim-wind-dir", "#sim-wind-dir-v", (v) => `${v}° ${compass(v)}`);
bindOut("#sim-hour", "#sim-hour-v", (v) => `${String(Math.floor(v)).padStart(2, "0")}:${String(Math.round((v % 1) * 60)).padStart(2, "0")}`);
$$("[data-sim]").forEach((b) => b.addEventListener("click", () => {
  switch (b.dataset.sim) {
    case "ignite-click": startPick("Cliquez sur la carte : point de départ du feu", b, (x, z) => command({ type: "ignite", position: [x, z] }, "Départ de feu déclenché")); break;
    case "dataset": toggleDataset(); break;
    case "fleet-up": command({ type: "patrol", drone: "all" }, "Tous les drones décollent en patrouille"); break;
    case "fleet-release": command({ type: "release", drone: "all" }, "Flotte rendue à l'orchestrateur"); break;
    case "injure-click": startPick("Cliquez sur la carte : lieu de l'accident", b, (x, z) => command({ type: "injure", position: [x, z] }, "Blessé créé (démonstration)")); break;
    case "ignite-random": command({ type: "ignite", position: "random" }, "Départ de feu aléatoire"); break;
    case "poachers-click": startPick("Cliquez sur la carte : zone visée par les braconniers", b, (x, z) => command({ type: "spawn_poachers", position: [x, z] }, "Braconniers en route")); break;
    case "poachers-random": command({ type: "spawn_poachers", position: "random" }, "Braconniers en route"); break;
    case "rain": command({ type: "rain", duration: 90, intensity: $("#sim-rain-kind").value }, "Pluie déclenchée"); break;
    case "stop-rain": command({ type: "stop_rain" }, "Fin de la pluie"); break;
    case "snow": command({ type: "snow", duration: 90 }, "Neige déclenchée"); break;
    case "stop-snow": command({ type: "stop_snow" }, "Fin de la neige"); break;
    case "wind": command({ type: "set_wind", speed: Number($("#sim-wind-speed").value), direction_deg: Number($("#sim-wind-dir").value) }, "Vent modifié"); break;
    case "time": command({ type: "set_time", hour: Number($("#sim-hour").value) }, "Heure modifiée"); break;
  }
}));

// enregistrement du jeu de données synthétique (images + annotations exactes, format YOLO)
let datasetTimer = null;
async function toggleDataset() {
  const st = await (await fetch("/api/dataset")).json();
  const body = st.recording ? { action: "stop" } : { action: "start", name: "synthetique", every: 1 };
  const r = await (await fetch("/api/dataset", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) })).json();
  showDataset(r);
  clearInterval(datasetTimer);
  if (r.recording) datasetTimer = setInterval(async () => showDataset(await (await fetch("/api/dataset")).json()), 2000);
}
function showDataset(st) {
  const b = $('[data-sim="dataset"]');
  b.classList.toggle("picking", st.recording);
  b.textContent = st.recording ? "Arrêter" : "Enregistrer";
  $("#dataset-info").textContent = st.images + " images" + (st.recording ? " — en cours" : "");
}
fetch("/api/dataset").then((r) => r.json()).then(showDataset).catch(() => {});

// ------------------------------------------------------------------ vue et couches de la carte
$$(".seg [data-view]").forEach((b) => b.addEventListener("click", () => {
  S.view = b.dataset.view;
  $$(".seg [data-view]").forEach((x) => x.classList.toggle("on", x === b));
  document.body.classList.toggle("truth", S.view === "truth");
  map.setView(S.view);
  if (S.tele) { renderFleet(S.tele); renderCasualties(S.tele); }
}));
$$("#layers input").forEach((i) => i.addEventListener("change", () => map.setLayer(i.dataset.layer, i.checked)));

// ------------------------------------------------------------------ mur vidéo
// Vignettes (dernière image de chaque drone, rafraîchie chaque seconde) : ne comptent pas comme
// « drone regardé », donc ne font pas monter la cadence ; le clic ouvre la vue détaillée.
let wallTimer = null;

function renderWall() {
  const grid = $("#wall-grid");
  const drones = [...S.units.values()].filter((u) => u.kind === "drone");
  const cams = S.tele?.video?.cams || {};
  const keep = new Set(drones.map((d) => d.id));
  for (const el of [...grid.children]) if (!keep.has(el.dataset.id)) el.remove();
  const ts = Date.now();
  for (const d of drones) {
    let tile = grid.querySelector(`[data-id="${CSS.escape(d.id)}"]`);
    if (!tile) {
      tile = document.createElement("button");
      tile.type = "button";
      tile.className = "tile";
      tile.dataset.id = d.id;
      tile.innerHTML = `<img alt=""><span class="cap"></span><span class="none">au sol</span>`;
      tile.addEventListener("click", () => select(d.id, true));
      $("img", tile).addEventListener("load", (e) => { e.target.hidden = false; });
      $("img", tile).addEventListener("error", (e) => { e.target.hidden = true; });
      grid.appendChild(tile);
    }
    const flying = !["IDLE", "CHARGING", "STARTING"].includes(d.state);
    const img = $("img", tile);
    if (flying) img.src = `/api/video/${encodeURIComponent(d.id)}.jpg?t=${ts}`;
    $(".none", tile).hidden = flying;
    img.hidden = img.hidden || !flying;
    tile.classList.toggle("sel", d.id === S.selected);
    tile.style.setProperty("--c", unitColor(d));
    $(".cap", tile).textContent = `${d.id} · ${stateLabel(d)}${cams[d.id]?.thermal ? " · IR" : ""}`;
  }
}

function setWall(open) {
  $("#video-wall").hidden = !open;
  clearInterval(wallTimer);
  if (open) { renderWall(); wallTimer = setInterval(renderWall, 1000); }
}
$("#wall-open").addEventListener("click", () => setWall($("#video-wall").hidden));
$("#wall-close").addEventListener("click", () => setWall(false));

// ------------------------------------------------------------------ notifications
function toast(text, err = false) {
  const t = document.createElement("div");
  t.className = `toast${err ? " err" : ""}`;
  t.textContent = text;
  $("#toasts").appendChild(t);
  setTimeout(() => t.remove(), err ? 5000 : 2500);
}

// liens directs (démonstration) : /?view=truth&select=SURV-2
const params = new URLSearchParams(location.search);
const URL_SELECT = params.get("select");
if (params.get("view") === "truth") $('.seg [data-view="truth"]').click();
if (["det", "yolo", "truth", "none"].includes(params.get("boxes"))) S.boxMode = params.get("boxes");

connect();
