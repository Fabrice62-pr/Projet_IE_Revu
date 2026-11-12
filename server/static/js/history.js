// Historique des simulations (lot F) : liste, bilan chiffré, replay sur la carte, comparaison.
// Navigation par l'adresse : #/  ·  #/run/ID  ·  #/replay/ID  ·  #/compare/1,2,3

/* global uPlot */
import { MapView, unitColor } from "./map.js";

const $ = (s, root = document) => root.querySelector(s);
const $$ = (s, root = document) => [...root.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const mmss = (t) => { t = Math.max(0, t || 0); const h = Math.floor(t / 3600), m = Math.floor((t % 3600) / 60), s = Math.floor(t % 60); return (h ? `${h}:${String(m).padStart(2, "0")}` : `${m}`) + `:${String(s).padStart(2, "0")}`; };
const num = (v, d = 0) => (v == null ? "—" : Number(v).toLocaleString("fr-FR", { maximumFractionDigits: d, minimumFractionDigits: 0 }));
const delay = (s) => (s == null ? "—" : s < 90 ? `${num(s)} s` : s < 5400 ? `${num(s / 60, 1)} min` : `${num(s / 3600, 1)} h`);
const dur = (s) => (s == null ? "—" : s < 3600 ? `${Math.round(s / 60)} min` : `${Math.floor(s / 3600)} h ${String(Math.round((s % 3600) / 60)).padStart(2, "0")}`);
const pct = (v) => (v == null ? "—" : `${num(v)} %`);
const dateFr = (iso) => (iso ? new Date(iso).toLocaleString("fr-FR", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" }) : "—");

// couleurs des courbes (history.css : --s1..--s5, vérifiées pour le daltonisme sur fond sombre)
const SERIES_COLORS = ["#3987e5", "#d95926", "#199e70", "#c98500", "#d55181"];
const INK = { muted: "#8b9894", grid: "#243034" };

const SERVICES = {
  pc: ["Poste de commandement", "#e8b44a"], drones: ["Drones", "#44c2d8"], pompiers: ["Pompiers", "#ef5050"],
  gardes: ["Gardes forestiers", "#4fb35d"], police: ["Police", "#4a8ff7"], urgences: ["Urgences", "#f2f2f2"],
  bucherons: ["Bûcherons", "#c9944f"],
};
const DRONE_STATES = {
  IDLE: "Au sol", CHARGING: "En charge", STARTING: "Mise en route", PATROL: "Patrouille", TRANSIT: "En route vers le feu",
  FIGHTING: "Intervention (largages)", GO_REFILL: "Vers le point d'eau", REFILLING: "Remplissage", RETURN_BASE: "Retour base",
  HOLD: "Stationnaire", OBSERVE: "Observation", ORBIT: "Orbite", GOTO: "Déplacement", TRACK: "Filature",
};
const KIND_LABEL = {
  fire_truck: "Fourgon pompe-tonne", log_truck: "Grumier (bûcherons)", poacher_van: "Camionnette de braconniers",
  ambulance: "Ambulance (SAMU)",
};
const PERSON = { visiteur: "visiteur", promeneur: "promeneur", pompier: "pompier", bucheron: "bûcheron", braconnier: "braconnier", garde: "garde", policier: "policier" };
const SEV = { legere: "légère", grave: "grave", critique: "critique" };
const unitLabel = (u) => u.kind === "drone" ? (u.role === "surveillance" ? "Drone de surveillance" : "Drone d'action")
  : u.kind === "patrol" ? (u.service === "police" ? "Voiture de police" : "4x4 des gardes forestiers") : (KIND_LABEL[u.kind] || u.kind);
const cap = (s) => (s ? s.charAt(0) + s.slice(1).toLowerCase().replace(/_/g, " ") : "");
const stateLabel = (u) => (u.kind === "drone" ? DRONE_STATES[u.state] : null) || cap(u.state);

// événements marqués sur la frise du replay
const MARKS = {
  fire_ignited: ["var(--fire)", "Départ de feu"], casualty_injured: ["var(--sev-critique)", "Blessé"],
  poachers_detected: ["var(--braconniers)", "Braconniers repérés"], fire_over: ["var(--gardes)", "Feu éteint"],
  poacher_arrested: ["var(--gardes)", "Interpellation"],
};

async function api(path, opts) {
  const r = await fetch(path, opts);
  if (!r.ok) {
    let msg = `${r.status}`;
    try { msg = (await r.json()).detail || msg; } catch { /* corps non JSON */ }
    throw new Error(msg);
  }
  return r.json();
}

function toast(text, err = false) {
  const t = document.createElement("div");
  t.className = `toast${err ? " err" : ""}`;
  t.textContent = text;
  $("#toasts").append(t);
  setTimeout(() => t.remove(), 4500);
}

// ======================================================================= courbes (uPlot)
let charts = [];

function destroyCharts() {
  for (const c of charts) { c.ro.disconnect(); c.u.destroy(); }
  charts = [];
}

// Une courbe = un seul axe vertical (jamais deux échelles) ; légende vivante = lecture au survol.
function lineChart(el, title, xs, series, { unit = "", height = 170, digits = 1 } = {}) {
  el.className = "chart";
  el.innerHTML = `<h3>${esc(title)}</h3><div class="plot"></div>`;
  const box = $(".plot", el);
  if (!xs.length || series.every((s) => s.values.every((v) => v == null))) {
    box.innerHTML = `<p class="nodata">Pas de données enregistrées</p>`;
    return null;
  }
  const fmt = (v) => (v == null ? "—" : num(v, digits) + (unit ? ` ${unit}` : ""));
  const opts = {
    width: Math.max(200, box.clientWidth), height,
    scales: { x: { time: false } },
    cursor: { points: { size: 8, width: 2 }, drag: { x: true, y: false, setScale: true } },
    legend: { live: true },
    axes: [
      { stroke: INK.muted, grid: { stroke: INK.grid, width: 1 }, ticks: { stroke: INK.grid, width: 1, size: 4 }, values: (u, v) => v.map(mmss), font: "11px Segoe UI, system-ui" },
      { stroke: INK.muted, grid: { stroke: INK.grid, width: 1 }, ticks: { show: false }, size: 48, values: (u, v) => v.map((x) => num(x, 1)), font: "11px Segoe UI, system-ui" },
    ],
    series: [
      { label: "Temps", value: (u, v) => (v == null ? "—" : mmss(v)) },
      ...series.map((s) => ({ label: s.label, stroke: s.color, width: 2, points: { show: false }, spanGaps: true, value: (u, v) => fmt(v) })),
    ],
  };
  const u = new uPlot(opts, [xs, ...series.map((s) => s.values)], box);
  const ro = new ResizeObserver(() => { if (box.clientWidth > 0) u.setSize({ width: box.clientWidth, height }); });
  ro.observe(box);
  charts.push({ u, ro });
  return u;
}

// ======================================================================= navigation
const VIEWS = ["list", "run", "replay", "compare"];
const NAV = { run: null, replay: null, compare: null };   // dernière cible de chaque section
let compareSel = loadSel();

function loadSel() {
  try { return JSON.parse(localStorage.getItem("hist.compare") || "[]").filter(Number.isInteger).slice(0, 5); } catch { return []; }
}
function saveSel() {
  try { localStorage.setItem("hist.compare", JSON.stringify(compareSel)); } catch { /* stockage indisponible */ }
}

function show(view) {
  for (const v of VIEWS) $(`#view-${v}`).hidden = v !== view;
  for (const a of $$(".hnav a")) {
    const k = a.dataset.nav;
    a.classList.toggle("on", k === view);
    const target = k === "list" ? "#/" : NAV[k];
    a.classList.toggle("dis", !target);
    a.href = target || "#/";
  }
}

async function route() {
  const [, kind, arg] = (location.hash.replace(/^#\/?/, "#/").match(/^#\/(\w+)?\/?(.*)$/) || []);
  if (kind !== "replay") stopReplay();
  destroyCharts();
  try {
    if (kind === "run" && arg) { NAV.run = `#/run/${arg}`; NAV.replay = `#/replay/${arg}`; show("run"); await showRun(Number(arg)); }
    else if (kind === "replay" && arg) {
      const [rid, rt] = arg.split("/");          // #/replay/ID/T : ouvre le replay à l'instant T (s)
      NAV.replay = `#/replay/${rid}`; NAV.run = `#/run/${rid}`; show("replay");
      await showReplay(Number(rid), rt ? Number(rt) : null);
    }
    else if (kind === "compare" && arg) { NAV.compare = `#/compare/${arg}`; show("compare"); await showCompare(arg.split(",").map(Number)); }
    else { show("list"); await showList(); }
  } catch (e) {
    toast(`Erreur : ${e.message}`, true);
  }
}
window.addEventListener("hashchange", route);

// ======================================================================= liste
async function showList() {
  $("#h-run").textContent = "";
  const tbody = $("#runs-table tbody");
  tbody.innerHTML = `<tr class="empty-row"><td colspan="12">Calcul des bilans…</td></tr>`;
  const runs = await api("/api/runs?summary=true&limit=200");
  $("#list-sub").textContent = runs.length ? `${runs.length} simulation${runs.length > 1 ? "s" : ""} dans la base` : "";
  if (!runs.length) {
    tbody.innerHTML = `<tr class="empty-row"><td colspan="12">Aucune simulation enregistrée. Lancez le serveur puis le jeu dans Godot : chaque monde généré est enregistré.</td></tr>`;
    return;
  }
  compareSel = compareSel.filter((id) => runs.some((r) => r.id === id));
  tbody.innerHTML = runs.map((r) => {
    const s = r.summary || {};
    const cas = s.casualties ? `${s.casualties}<span class="sub">${s.admitted} admises${s.died ? ` · ${s.died} décès` : ""}</span>` : "0";
    const poach = s.poacher_groups ? `${s.poacher_groups} gr.<span class="sub">${s.poachers_arrested} interpellés${s.poachers_escaped ? ` · ${s.poachers_escaped} enfuis` : ""}</span>` : "0";
    return `<tr data-id="${r.id}">
      <td><input type="checkbox" aria-label="Comparer la simulation ${r.id}" ${compareSel.includes(r.id) ? "checked" : ""}></td>
      <td class="num">${r.id}${r.live ? `<span class="live-tag">EN COURS</span>` : ""}</td>
      <td>${dateFr(r.started_at)}<span class="sub">${esc(r.end_reason || (r.live ? "en cours" : ""))}</span></td>
      <td class="num">${dur(r.last_sim_time)}</td>
      <td>${esc(r.scenario || "—")}<span class="sub">graine ${esc(r.seed ?? "—")}</span></td>
      <td class="muted">${esc(r.decision || "—")}${r.events_source && r.events_source !== "simulee" ? `<span class="sub">alertes vision : ${esc(r.events_source)}</span>` : ""}</td>
      <td class="num">${s.fires ?? "—"}</td>
      <td class="num">${s.burnt_ha != null ? `${num(s.burnt_ha, 2)} ha` : "—"}</td>
      <td class="num">${cas}</td>
      <td class="num">${poach}</td>
      <td class="num">${s.drone_flight_h != null ? `${num(s.drone_flight_h, 1)} h` : "—"}</td>
      <td class="acts">
        <a class="btn" href="#/run/${r.id}">Bilan</a>
        <a class="btn" href="#/replay/${r.id}">Replay</a>
        <a class="btn" href="/api/runs/${r.id}/export.zip" download title="Toutes les données (CSV + bilan JSON)">ZIP</a>
        <button type="button" class="btn danger" data-del="${r.id}" ${r.live ? "disabled title=\"Simulation en cours\"" : ""}>Supprimer</button>
      </td></tr>`;
  }).join("");
  updateCmpButton();
}

function updateCmpButton() {
  const n = compareSel.length;
  $("#cmp-go").disabled = n < 2;
  $("#cmp-go").textContent = n ? `Comparer (${n})` : "Comparer";
  $("#cmp-hint").textContent = n >= 5 ? "5 simulations au plus." : "Cochez de 2 à 5 simulations pour les comparer.";
}

$("#runs-table").addEventListener("change", (e) => {
  if (e.target.type !== "checkbox") return;
  const id = Number(e.target.closest("tr").dataset.id);
  if (e.target.checked) {
    if (compareSel.length >= 5) { e.target.checked = false; toast("5 simulations au plus dans une comparaison", true); return; }
    compareSel.push(id);
  } else compareSel = compareSel.filter((x) => x !== id);
  saveSel();
  updateCmpButton();
});
$("#runs-table").addEventListener("click", async (e) => {
  const b = e.target.closest("[data-del]");
  if (b) await deleteRun(Number(b.dataset.del));
});
$("#cmp-go").addEventListener("click", () => { location.hash = `#/compare/${compareSel.join(",")}`; });

async function deleteRun(id) {
  if (!confirm(`Supprimer définitivement la simulation n°${id} ?\nToutes ses données et ses images capturées seront effacées.`)) return;
  try {
    await api(`/api/runs/${id}`, { method: "DELETE" });
    compareSel = compareSel.filter((x) => x !== id);
    saveSel();
    toast(`Simulation n°${id} supprimée`);
    if (location.hash === "#/" || location.hash === "") await showList(); else location.hash = "#/";
  } catch (e) {
    toast(`Suppression impossible : ${e.message}`, true);
  }
}

// ======================================================================= bilan
const tile = (label, value, note = "") => `<div class="kpi"><label>${esc(label)}</label><b>${value}</b><em>${esc(note)}</em></div>`;
const facts = (pairs) => `<p class="facts">${pairs.map(([k, v]) => `<span>${esc(k)} <b>${v}</b></span>`).join("")}</p>`;
const table = (head, rows, numCols = []) => rows.length
  ? `<table class="htable"><thead><tr>${head.map((h, i) => `<th scope="col"${numCols.includes(i) ? ' class="num"' : ""}>${esc(h)}</th>`).join("")}</tr></thead><tbody>${rows.map((r) => `<tr>${r.map((c, i) => `<td${numCols.includes(i) ? ' class="num"' : ""}>${c}</td>`).join("")}</tr>`).join("")}</tbody></table>`
  : `<p class="hint">Aucun.</p>`;
const bars = (obj, colors = {}) => {
  const entries = Object.entries(obj || {});
  if (!entries.length) return `<p class="hint">Aucun.</p>`;
  const max = Math.max(...entries.map(([, v]) => v), 1);
  return `<ul class="bars">${entries.map(([k, v]) => `<li><span>${esc(colors[k]?.[0] || k)}</span><span class="bar"><span style="width:${(100 * v / max).toFixed(1)}%;${colors[k] ? `--c:${colors[k][1]}` : ""}"></span></span><b>${num(v)}</b></li>`).join("")}</ul>`;
};

async function showRun(id) {
  const [st, se] = await Promise.all([api(`/api/runs/${id}/stats`), api(`/api/runs/${id}/series`)]);
  const r = st.run, s = st.summary, f = st.fire, re = st.rescue, p = st.poaching, d = st.drones, v = st.vision, c = st.comms, w = st.weather;
  $("#h-run").textContent = `Simulation n°${id}`;
  $("#run-title").textContent = `Simulation n°${id} — ${r.scenario || "sans scénario"}`;
  $("#run-sub").textContent = `Début ${dateFr(r.started_at)} · durée simulée ${dur(r.last_sim_time)} · graine ${r.seed ?? "—"} · décisions : ${r.decision}`
    + (r.events_source ? ` · alertes vision : ${r.events_source}` : "") + (r.end_reason ? ` · fin : ${r.end_reason}` : "");
  $("#run-replay").href = `#/replay/${id}`;
  $("#run-export").href = `/api/runs/${id}/export.zip`;
  $("#run-cmp").onclick = () => {
    if (!compareSel.includes(id)) { if (compareSel.length >= 5) { toast("5 simulations au plus", true); return; } compareSel.push(id); saveSel(); }
    toast(`Simulation n°${id} ajoutée à la comparaison (${compareSel.length} sélectionnée${compareSel.length > 1 ? "s" : ""})`);
    if (compareSel.length >= 2) location.hash = `#/compare/${compareSel.join(",")}`;
  };
  $("#run-del").onclick = () => deleteRun(id);

  $("#run-kpis").innerHTML = [
    tile("Détection du feu", delay(s.fire_detect_med_s), `médiane sur ${s.fires} feu${s.fires > 1 ? "x" : ""}`),
    tile("Surface brûlée", `${num(s.burnt_ha, 2)} ha`, `${num(f.burnt_cells)} cellules`),
    tile("Victimes admises", `${s.admitted} / ${s.casualties}`, s.died ? `${s.died} décès` : "aucun décès"),
    tile("Arrivée de l'ambulance", delay(s.on_scene_med_s), "médiane après la blessure"),
    tile("Victimes signalées par drone", pct(s.reported_by_drone_pct), "parmi les victimes signalées"),
    tile("Braconniers interpellés", `${s.poachers_arrested}`, `${s.poacher_groups} groupe${s.poacher_groups > 1 ? "s" : ""}${s.poachers_escaped ? ` · ${s.poachers_escaped} enfuis` : ""}`),
    tile("Vol des drones", `${num(s.drone_flight_h, 1)} h`, `${num(s.drone_km, 1)} km parcourus`),
    tile("Précision de la vision", pct(s.vision_precision_pct), `${num(s.detections)} détections (simulée)`),
  ].join("");

  // courbes : une grandeur (une unité) par graphique
  const box = $("#run-charts");
  box.innerHTML = "";
  const add = () => { const el = document.createElement("div"); box.append(el); return el; };
  const S = (k, i) => ({ label: se.labels[k], values: se[k] || [], color: SERIES_COLORS[i] });
  lineChart(add(), "Feu : cellules en feu", se.t, [S("burning_cells", 1)], { digits: 0 });
  lineChart(add(), "Moyens disponibles et drones en vol", se.t, [S("flying_drones", 0), S("available_action_drones", 2), S("available_fire_trucks", 1), S("available_ambulances", 3)], { digits: 0 });
  lineChart(add(), "Victimes", se.t, [S("casualties_waiting", 4), S("casualties_in_care", 3), S("casualties_admitted", 2)], { digits: 0 });
  lineChart(add(), "Vent", se.t, [S("wind_speed", 0), S("wind_gust", 1)], { unit: "m/s" });
  lineChart(add(), "Humidité de l'air et de la végétation", se.t, [S("humidity", 0), S("fuel_moisture", 2)], { unit: "%", digits: 0 });
  lineChart(add(), "Visiteurs dans les parcs", se.t, [S("park_visitors", 0)], { digits: 0 });

  // blocs thématiques
  const fireRows = f.episodes.map((e, i) => [i + 1, mmss(e.t_start), e.foci + (e.spots ? ` + ${e.spots} sautes` : ""),
    delay(e.detect_s), esc(e.detect_kind ? `${e.detect_kind} · ${e.detected_by || "?"}` : "—"), delay(e.trucks_s), delay(e.duration_s),
    e.burnt_ha != null ? `${num(e.burnt_ha, 2)} ha` : "—"]);
  const vicRows = re.victims.map((x) => [esc(x.victim_id), esc(`${x.name || ""}`) + `<span class="sub">${esc(PERSON[x.kind] || x.kind || "")}</span>`,
    esc(x.cause || "—"), esc(SEV[x.severity_max] || x.severity_max || "—"), esc(x.reporter || "—"),
    delay(x.alert_s), delay(x.on_scene_s), delay(x.admission_s), esc(x.outcome || "—")]);
  const poRows = p.groups.map((g) => [esc(g.unit_id), mmss(g.t_arrival), g.t_detected != null ? `${mmss(g.t_detected)} (${delay(g.detect_s)})` : "non repérés",
    esc(g.detected_by || "—"), g.over ? `${g.arrested} interpellés${g.escaped ? `, ${g.escaped} enfuis` : ""}` : "—"]);
  const drRows = d.drones.map((x) => [`<span class="run-key" style="--c:${unitColor({ kind: "drone", role: x.role })}"></span>${esc(x.id)}`,
    `${num(x.flight_s / 60, 0)} min`, `${num(x.distance_m / 1000, 1)} km`, `${num(x.observe_s / 60, 1)} min`, x.takeoffs, x.battery_returns, x.weather_returns, `${x.battery_min} %`]);
  const viRows = v.by_class.map((x) => [esc(x.cls.replace(/_/g, " ")), esc(x.source), num(x.count), x.false == null ? "—" : num(x.false),
    pct(x.precision_pct), num(x.conf_mean, 2), num(x.thermal)]);
  const svcColors = Object.fromEntries(Object.entries(SERVICES).map(([k, [l, col]]) => [k, [l, col]]));

  $("#run-blocks").innerHTML = `
    <section class="block"><h2>Feux</h2>
      ${facts([["épisodes", f.episodes.length], ["foyers", s.fire_foci], ["allumages ratés (trop humide)", f.ignition_failed], ["pic", `${num(f.peak_burning)} cellules en feu`], ["cellule", `${f.cell_m2} m²`]])}
      ${table(["N°", "Début", "Foyers", "Détection", "Détecté par", "Pompiers sur place", "Durée", "Brûlé"], fireRows, [0, 3, 5, 6, 7])}</section>
    <section class="block"><h2>Secours aux victimes</h2>
      ${facts([["victimes", re.count], ["admises", re.admitted], ["en cours", re.in_progress], ["décès", re.died], ["ambulance indisponible", `${re.ambulance_unavailable} fois`],
        ["alerte", delay(re.alert_med_s)], ["départ", delay(re.dispatch_med_s)], ["arrivée", delay(re.on_scene_med_s)], ["admission", delay(re.admission_med_s)]])}
      <p class="hint">Délais médians comptés depuis la blessure.</p>
      ${table(["Victime", "Nom", "Cause", "Gravité max", "Signalée par", "Alerte", "Ambulance", "Admission", "Issue"], vicRows, [5, 6, 7])}
      <h2>Qui a signalé les victimes</h2>${bars(re.by_reporter)}</section>
    <section class="block"><h2>Braconnage</h2>
      ${facts([["groupes", p.count], ["repérés", p.detected], ["interpellés", p.arrested], ["enfuis", p.escaped], ["repérage (médiane)", delay(p.detect_med_s)]])}
      ${table(["Groupe", "Arrivée", "Repérés à", "Par", "Issue"], poRows)}</section>
    <section class="block"><h2>Drones</h2>
      ${facts([["vol cumulé", `${num(d.flight_h, 2)} h`], ["distance", `${num(d.km, 1)} km`], ["observation", `${num(d.observe_min, 1)} min`], ["décollages", d.takeoffs], ["retours batterie", d.battery_returns], ["retours météo", d.weather_returns]])}
      ${table(["Drone", "Vol", "Distance", "Observation", "Décollages", "Batterie faible", "Météo", "Batterie min"], drRows, [1, 2, 3, 4, 5, 6, 7])}</section>
    <section class="block"><h2>Vision embarquée</h2>
      ${facts([["détections", num(v.count)], ["précision (simulée)", pct(v.precision_pct)], ["images archivées", num(v.images.detection || 0)], ["captures", num(v.images.capture || 0)]])}
      ${table(["Classe", "Source", "Détections", "Fausses", "Précision", "Confiance moy.", "Thermique"], viRows, [2, 3, 4, 5, 6])}
      <p class="hint">YOLO n'identifie pas l'objet réel : sa précision se mesure en direct (lot E2), pas ici.</p>
      <h2>Par drone</h2>${bars(v.by_drone)}</section>
    <section class="block"><h2>Communications et ordres</h2>
      ${facts([["messages radio", c.messages], ["écrits par l'opérateur", c.operator_messages], ["ordres de l'opérateur", c.operator_commands]])}
      <h2>Messages par service</h2>${bars(c.by_service, svcColors)}
      <h2>Ordres par type</h2>${bars(c.commands_by_type)}</section>
    <section class="block"><h2>Météo</h2>
      ${facts([["vent moyen", `${num(w.wind_mean, 1)} m/s`], ["rafale max", `${num(w.gust_max, 1)} m/s`], ["humidité min", pct(w.humidity_min)], ["température max", `${num(w.temperature_max, 1)} °C`], ["pluie", `${pct(w.rain_pct)} du temps`], ["pluie max", `${num(w.rain_max_mm_h, 1)} mm/h`]])}</section>`;
}

// ======================================================================= comparaison
let cmpData = null;

async function showCompare(ids) {
  ids = ids.filter(Number.isInteger).slice(0, 5);
  compareSel = ids.slice();
  saveSel();
  $("#h-run").textContent = "";
  const cmp = await api(`/api/compare?ids=${ids.join(",")}`);
  const series = await Promise.all(cmp.runs.map((r) => api(`/api/runs/${r.run.id}/series?points=800`)));
  cmpData = { cmp, series };
  $("#cmp-sub").textContent = cmp.runs.length < 2 ? "Choisissez au moins 2 simulations dans la liste." : `${cmp.runs.length} simulations`;
  $("#cmp-csv").href = `/api/compare.csv?ids=${ids.join(",")}`;

  const runs = cmp.runs;
  const head = `<thead><tr><th scope="col">Indicateur</th>${runs.map((r, i) => `<th scope="col" class="num"><span class="run-key" style="--c:${SERIES_COLORS[i]}"></span><a class="link" href="#/run/${r.run.id}">N°${r.run.id}</a></th>`).join("")}</tr></thead>`;
  const info = [["Scénario", (r) => esc(r.run.scenario || "—")], ["Graine", (r) => esc(r.run.seed ?? "—")], ["Début", (r) => dateFr(r.run.started_at)],
    ["Décisions", (r) => esc(r.run.decision)], ["Alertes vision", (r) => esc(r.run.events_source || "simulee")]];
  let body = info.map(([label, fn]) => `<tr><td>${label}</td>${runs.map((r) => `<td class="num">${fn(r)}</td>`).join("")}</tr>`).join("");
  for (const [key, fdef] of Object.entries(cmp.fields)) {
    const vals = runs.map((r) => r.summary[key]);
    const valid = vals.filter((x) => x != null);
    let best = null;
    if (fdef.better && valid.length > 1 && new Set(valid).size > 1) best = fdef.better > 0 ? Math.max(...valid) : Math.min(...valid);
    const fmt = (x) => (x == null ? "—" : fdef.unit === "s" ? delay(x) : `${num(x, 2)}${fdef.unit ? ` ${fdef.unit}` : ""}`);
    body += `<tr><td>${esc(fdef.label)}</td>${vals.map((x) => `<td class="num${best != null && x === best ? " best" : ""}">${fmt(x)}</td>`).join("")}</tr>`;
  }
  $("#cmp-table").innerHTML = head + `<tbody>${body}</tbody>`;

  const sel = $("#cmp-series");
  const labels = series[0]?.labels || {};
  if (!sel.options.length) {
    sel.innerHTML = Object.entries(labels).map(([k, l]) => `<option value="${k}">${esc(l)}</option>`).join("");
    sel.value = "burning_cells";
    sel.addEventListener("change", drawCompare);
  }
  drawCompare();
}

function drawCompare() {
  if (!cmpData) return;
  for (const c of charts) { c.ro.disconnect(); c.u.destroy(); }
  charts = [];
  const key = $("#cmp-series").value;
  const { cmp, series } = cmpData;
  if (!series.length) return;
  // chaque simulation garde sa couleur (ordre de la sélection), quelle que soit la courbe choisie
  const joined = uPlot.join(series.map((s) => [s.t, s[key] || []]));
  const el = $("#cmp-plot");
  lineChart(el, `${series[0].labels[key]} — temps simulé depuis le début`, Array.from(joined[0]),
    cmp.runs.map((r, i) => ({ label: `N°${r.run.id}`, values: Array.from(joined[i + 1]), color: SERIES_COLORS[i] })), { height: 240 });
}

// ======================================================================= replay
const CHUNK = 300;                 // secondes simulées par tranche de positions téléchargée
const R = { id: null, map: null, idx: null, chunks: new Map(), loading: new Map(), t: 0, playing: false, speed: 10,
  last: 0, lastDraw: 0, fireI: 0, fireT: -1, feed: "radio", feedN: -1, sel: null, units: [], raf: 0, casEvents: null };

function ensureMap() {
  if (R.map) return;
  R.map = new MapView($("#rp-map"), {
    onSelect: (id) => { R.sel = id; R.map.select(id); renderSel(); },
    onPick: () => {},
    onMove: (x, z) => { $("#rp-coords").textContent = `x ${x.toFixed(0)} · z ${z.toFixed(0)}`; },
  });
  if (new URLSearchParams(location.search).get("view") === "truth") $('#view-replay [data-view="truth"]').click();
}

async function showReplay(id, at = null) {
  ensureMap();
  $("#h-run").textContent = `Simulation n°${id}`;
  if (R.id !== id) {
    R.id = id; R.idx = null; R.chunks.clear(); R.loading.clear(); R.t = 0; R.sel = null; R.casEvents = null; R._ev = null;
    R.fireI = 0; R.fireT = -1;
    $("#rp-wait").hidden = false;
    $("#rp-wait").textContent = "Chargement du replay…";
    const idx = await api(`/api/runs/${id}/replay`);
    if (R.id !== id) return;
    R.idx = idx;
    const seed = idx.run.seed;
    let meta = null;
    try { meta = await api(`/api/maps/${seed}`); } catch { /* carte absente */ }
    if (!meta) { $("#rp-wait").textContent = `Carte de la graine ${seed} introuvable (server/data/maps).`; return; }
    R.map.setMap(seed, meta.meta, meta.image);
    if (!idx.people_samples) buildCasualtyFallback();
    const slider = $("#rp-slider");
    slider.min = idx.t_min; slider.max = idx.t_max; slider.value = idx.t_min;
    $("#rp-end").textContent = mmss(idx.t_max);
    R.t = idx.t_min;
    drawMarks();
    $("#rp-wait").hidden = true;
    R.feedN = -1;
    await seek(at ?? R.t);
  } else {
    R.map.map.invalidateSize();
    if (at != null) await seek(at);
  }
  if (!R.raf) R.raf = requestAnimationFrame(tick);
}

function stopReplay() {
  setPlaying(false);
}

// Anciennes simulations (avant le schéma v6) : pas de piétons enregistrés ; les victimes sont
// reconstituées à partir de leurs événements (position, gravité, état).
function buildCasualtyFallback() {
  const by = new Map();
  for (const [t, name, d] of R.idx.events) {
    if (!d || !d.victim_id || !d.status) continue;
    if (!by.has(d.victim_id)) by.set(d.victim_id, []);
    by.get(d.victim_id).push([t, name, d]);
  }
  R.casEvents = by;
}

function casualtiesAt(t) {
  const out = [];
  for (const [vid, list] of R.casEvents || []) {
    if (list[0][0] > t) continue;
    let last = list[0], reported = null;
    for (const e of list) { if (e[0] > t) break; last = e; if (e[1] === "casualty_reported" && reported == null) reported = e[0]; }
    const d = last[2];
    const known = reported != null;
    out.push({ victim_id: vid, status: d.status, severity: d.severity, position: d.position, approx: d.approx, known,
      reported: known ? [d.position[0], d.position[2]] : null });
  }
  return out;
}

function drawMarks() {
  const box = $("#rp-marks");
  const { t_min: a, t_max: b } = R.idx;
  const span = Math.max(1, b - a);
  box.innerHTML = R.idx.events.filter(([, n]) => MARKS[n]).map(([t, n, d]) => {
    const [c, label] = MARKS[n];
    const extra = d?.victim_id ? ` ${d.victim_id}` : d?.unit_id ? ` (${d.unit_id})` : "";
    return `<button type="button" style="left:${(100 * (t - a) / span).toFixed(2)}%;--c:${c}" data-t="${t}" title="${esc(`${mmss(t)} · ${label}${extra}`)}" aria-label="${esc(`${label} à ${mmss(t)}`)}"></button>`;
  }).join("");
}
$("#rp-marks").addEventListener("click", (e) => {
  const b = e.target.closest("button[data-t]");
  if (b) seek(Math.max(R.idx.t_min, Number(b.dataset.t) - 5));
});

function loadChunk(k) {
  if (k < 0 || R.chunks.has(k)) return Promise.resolve(R.chunks.get(k));
  if (R.loading.has(k)) return R.loading.get(k);
  const id = R.id;
  const p = api(`/api/runs/${id}/replay/chunk?t0=${k * CHUNK}&t1=${(k + 1) * CHUNK}`).then((c) => {
    if (R.id === id) R.chunks.set(k, c);
    R.loading.delete(k);
    return c;
  }).catch((e) => { R.loading.delete(k); toast(`Replay : ${e.message}`, true); });
  R.loading.set(k, p);
  return p;
}

// l'élément de « list » (trié par .t) juste avant t, et celui juste après
function around(list, t) {
  if (!list.length) return [null, null];
  if (t < list[0].t) return [null, list[0]];
  let lo = 0, hi = list.length - 1;
  if (t >= list[hi].t) return [list[hi], null];
  while (hi - lo > 1) { const m = (lo + hi) >> 1; if (list[m].t <= t) lo = m; else hi = m; }
  return [list[lo], list[hi]];
}

function lerp(a, b, k) { return a + (b - a) * k; }

function stateAt(t) {
  const k = Math.floor(t / CHUNK);
  const c0 = R.chunks.get(k);
  if (!c0) return null;
  const c1 = R.chunks.get(k + 1);
  const frames = c1 ? c0.frames.concat(c1.frames) : c0.frames;
  const people = c1 ? c0.people.concat(c1.people) : c0.people;
  let [fa, fb] = around(frames, t);
  if (!fa) fa = fb;
  if (!fa) return { units: [], people: [], casualties: [], world: null };
  // unités : interpolation linéaire entre deux échantillons (1 s), sauf trou de télémétrie
  let units = fa.units;
  if (fb && fb.t - fa.t <= 5 && t > fa.t) {
    const kk = (t - fa.t) / (fb.t - fa.t);
    const next = new Map(fb.units.map((u) => [u.id, u]));
    units = fa.units.map((u) => {
      const v = next.get(u.id);
      return v ? { ...u, x: lerp(u.x, v.x, kk), z: lerp(u.z, v.z, kk) } : u;
    });
  }
  // piétons : interpolation par numéro de personne (5e champ), échantillons ~2 s
  let pp = [], cas = [], parks = null;
  let [pa, pb] = around(people, t);
  if (!pa && pb && pb.t - t < 3) pa = pb;
  if (pa) {
    cas = pa.c || [];
    parks = pa.parks;
    pp = pa.p || [];
    if (pb && pb.t - pa.t <= 6 && t > pa.t) {
      const kk = (t - pa.t) / (pb.t - pa.t);
      const next = new Map((pb.p || []).filter((q) => q[4] != null).map((q) => [q[4], q]));
      pp = pp.map((q) => { const n = q[4] != null ? next.get(q[4]) : null; return n ? [lerp(q[0], n[0], kk), lerp(q[1], n[1], kk), q[2], q[3], q[4]] : q; });
    }
  }
  if (R.casEvents) cas = casualtiesAt(t);
  return { units, people: pp, casualties: cas, parks, world: fa.world };
}

function applyFireTo(t) {
  const fire = R.idx.fire;
  if (t < R.fireT) { R.map.resetFire(); R.fireI = 0; }
  const truth = [], known = [];
  while (R.fireI < fire.length && fire[R.fireI][0] <= t) {
    const [, cell, st, kn] = fire[R.fireI++];
    (kn ? known : truth).push([cell, st]);
  }
  if (truth.length || known.length) R.map.applyFire({ truth, known });
  R.fireT = t;
}

async function seek(t) {
  if (!R.idx) return;
  R.t = Math.min(R.idx.t_max, Math.max(R.idx.t_min, t));
  const k = Math.floor(R.t / CHUNK);
  await loadChunk(k);
  if (R.t - k * CHUNK > CHUNK - 8) await loadChunk(k + 1);
  draw(false);
}

function draw(fresh) {
  const st = stateAt(R.t);
  $("#rp-time").textContent = mmss(R.t);
  const slider = $("#rp-slider");
  if (document.activeElement !== slider || R.playing) slider.value = R.t;
  if (!st) { loadChunk(Math.floor(R.t / CHUNK)); return; }
  applyFireTo(R.t);
  R.units = st.units;
  R.map.update({ units: st.units, people: st.people, casualties: st.casualties, parks: st.parks }, fresh);
  renderHud(st.world);
  renderFeed();
  renderImage();
  renderSel();
  // tranche suivante téléchargée à l'avance
  const k = Math.floor(R.t / CHUNK);
  if (R.t - k * CHUNK > CHUNK - 90) loadChunk(k + 1);
}

function tick(now) {
  R.raf = requestAnimationFrame(tick);
  if (!R.idx || $("#view-replay").hidden) { R.last = now; return; }
  if (R.playing) {
    const dt = Math.min(0.25, (now - (R.last || now)) / 1000);
    R.t += dt * R.speed;
    if (R.t >= R.idx.t_max) { R.t = R.idx.t_max; setPlaying(false); }
    if (!R.chunks.has(Math.floor(R.t / CHUNK))) { R.t -= dt * R.speed; loadChunk(Math.floor((R.t + 1) / CHUNK)); }
    $("#rp-time").textContent = mmss(R.t);
    $("#rp-slider").value = R.t;
    if (now - R.lastDraw > 100) { R.lastDraw = now; draw(true); }   // carte : 10 rafraîchissements/s
  }
  R.last = now;
}

function setPlaying(on) {
  R.playing = on && !!R.idx;
  const b = $("#rp-play");
  b.classList.toggle("on", R.playing);
  b.textContent = R.playing ? "❚❚" : "▶";
  b.setAttribute("aria-label", R.playing ? "Pause" : "Lecture");
  if (R.playing && R.idx && R.t >= R.idx.t_max - 0.5) seek(R.idx.t_min);
}

$("#rp-play").addEventListener("click", () => setPlaying(!R.playing));
$("#rp-slider").addEventListener("input", (e) => { seek(Number(e.target.value)); });
$("#rp-speeds").addEventListener("click", (e) => {
  const b = e.target.closest("button[data-speed]");
  if (!b) return;
  R.speed = Number(b.dataset.speed);
  for (const x of $$("#rp-speeds button")) x.classList.toggle("on", x === b);
});
document.addEventListener("keydown", (e) => {
  if ($("#view-replay").hidden || e.target.matches("input[type=text], select, textarea")) return;
  if (e.code === "Space") { e.preventDefault(); setPlaying(!R.playing); }
  else if (e.code === "ArrowRight") seek(R.t + (e.shiftKey ? 60 : 10));
  else if (e.code === "ArrowLeft") seek(R.t - (e.shiftKey ? 60 : 10));
});
for (const b of $$("#view-replay [data-view]")) {
  b.addEventListener("click", () => {
    for (const x of $$("#view-replay [data-view]")) x.classList.toggle("on", x === b);
    document.body.classList.toggle("truth", b.dataset.view === "truth");
    R.map.setView(b.dataset.view);
  });
}
$("#rp-layers").addEventListener("change", (e) => {
  const l = e.target.dataset.layer;
  if (l && R.map) R.map.setLayer(l, e.target.checked);
});

function renderHud(w) {
  if (!w) { $("#rp-hud").innerHTML = ""; return; }
  const cell = (l, v) => `<div><label>${l}</label><b>${v}</b></div>`;
  $("#rp-hud").innerHTML = [
    cell("Heure", `${esc(w.clock || "--:--")}${w.is_night ? " ☾" : ""}`),
    cell("Vent", `${num(w.wind_speed, 1)} m/s`),
    cell("Temp.", `${num(w.temperature, 1)} °C`),
    cell("Humidité", `${num(w.humidity)} %`),
    cell("Pluie", esc(w.precipitation || "—")),
    cell("En feu", num(w.burning_cells)),
    cell("Victimes en attente", num(w.casualties_waiting)),
    cell("Disponibles", `${num(w.available_action_drones)} dr · ${num(w.available_fire_trucks)} fg · ${num(w.available_ambulances)} amb`),
  ].join("");
}

// fil de messages / journal / événements jusqu'à l'instant courant (le plus récent en haut)
function countUpTo(list, t) {
  let lo = 0, hi = list.length;
  while (lo < hi) { const m = (lo + hi) >> 1; if (list[m].t <= t) lo = m + 1; else hi = m; }
  return lo;
}
const evList = () => (R._ev ||= R.idx.events.map(([t, name, data]) => ({ t, name, data })));
function feedSource() {
  if (R.feed === "radio") return R.idx.messages;
  if (R.feed === "logs") return R.idx.logs;
  return evList();
}

function renderFeed() {
  const counts = { radio: countUpTo(R.idx.messages, R.t), logs: countUpTo(R.idx.logs, R.t), events: countUpTo(evList(), R.t) };
  for (const k of Object.keys(counts)) $(`#rp-n-${k}`).textContent = counts[k] || "";
  const n = counts[R.feed];
  if (n === R.feedN) return;
  R.feedN = n;
  const src = feedSource();
  const items = src.slice(Math.max(0, n - 150), n).reverse();
  $("#rp-feed").innerHTML = items.map((m) => {
    if (R.feed === "radio") {
      const svc = SERVICES[m.service] || SERVICES.pc;
      return `<li class="prio-${esc(m.priority || "normale")}${m.operator ? " op" : ""}" style="--c:${svc[1]}"><span class="t">${mmss(m.t)}</span><div><span class="who"><span class="svc">${esc(m.from)}</span><span class="arrow">→</span>${esc(m.to)}</span> <span class="txt">${esc(m.text)}</span></div></li>`;
    }
    if (R.feed === "logs") return `<li class="lvl-${esc(m.level || "info")}"><span class="t">${mmss(m.t)}</span><span class="txt">${esc(m.text)}</span></li>`;
    const data = m.data ? JSON.stringify(m.data) : "";
    return `<li><span class="t">${mmss(m.t)}</span><div><span class="ev">${esc(m.name)}</span> <span class="ev-data" title="${esc(data)}">${esc(data)}</span></div></li>`;
  }).join("") || `<li><span class="t"></span><span class="txt muted">Rien encore à cet instant.</span></li>`;
}
for (const b of $$("#view-replay .tabs button")) {
  b.addEventListener("click", () => {
    R.feed = b.dataset.tab;
    for (const x of $$("#view-replay .tabs button")) x.classList.toggle("on", x === b);
    R.feedN = -1;
    if (R.idx) renderFeed();
  });
}

// image d'une caméra prise dans les 20 dernières secondes simulées
function renderImage() {
  const imgs = R.idx.images;
  const n = countUpTo(imgs, R.t);
  const fig = $("#rp-image");
  const im = n ? imgs[n - 1] : null;
  if (!im || R.t - im.t > 20) { fig.hidden = true; return; }
  fig.hidden = false;
  const img = $("img", fig);
  if (img.getAttribute("src") !== im.url) {
    img.src = im.url;
    img.alt = `Image de ${im.drone}`;
    $("figcaption", fig).textContent = `${im.drone} · ${im.mode || "visible"} · ${im.kind === "capture" ? "capture" : "détection"} à ${mmss(im.t)}`;
  }
}

function renderSel() {
  const box = $("#rp-sel");
  if (!R.sel) return;
  const u = R.units.find((x) => x.id === R.sel);
  if (!u) { box.innerHTML = `<p class="empty">${esc(R.sel)} : absent à cet instant.</p>`; return; }
  const stat = (l, v) => `<div class="stat"><label>${l}</label><b>${v}</b></div>`;
  box.innerHTML = `<div class="uc-head"><span class="swatch" style="--c:${unitColor(u)}"></span><div><h3>${esc(u.id)}</h3><p>${esc(unitLabel(u))}</p></div></div>
    <span class="state-badge">${esc(stateLabel(u))}${u.manual ? " · contrôle manuel" : ""}</span>
    <div class="stats">${[
      u.battery != null ? stat("Batterie", `${num(u.battery)} %`) : "",
      u.water != null && u.max_water ? stat("Eau", `${num(u.water)} / ${num(u.max_water)}`) : "",
      u.alt != null ? stat("Altitude", `${num(u.alt)} m`) : "",
      u.speed != null ? stat("Vitesse", `${num(u.speed, 1)} m/s`) : "",
      stat("Position", `${num(u.x)} · ${num(u.z)}`),
    ].join("")}</div>`;
}

// ======================================================================= démarrage
route();
