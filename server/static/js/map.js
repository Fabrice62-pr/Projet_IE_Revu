// Carte 2D du poste de commandement (Leaflet). Repère de la simulation : x vers l'Est, z vers le Sud, en mètres.
// Deux modes, choisis par la carte reçue :
//  - « plan »  (monde procédural Godot) : CRS.Simple, lat = -z, lng = x ;
//  - « geo »   (monde réel, simulation sim/) : carte géographique ; la carte fournit meta.geo
//    (origine lat0/lon0, mètres par degré) et lat = lat0 - z / m_lat, lng = lon0 + x / m_lon.
//
// Fluidité : ce qui ne bouge pas (routes, bâtiments, eau, lieux) est dessiné sur son propre canvas,
// ce qui bouge (trajets, liaisons radio, alertes, personnes) sur un autre, et les objets sont mis à jour
// plutôt que recréés à chaque message. Les unités sont rejouées sur l'horloge de la simulation (playback.js).

/* global L */

import { SimClock, Track } from "./playback.js";

let PROJ = null;   // null en mode plan
export const ll = (x, z) => (PROJ ? L.latLng(PROJ.lat0 - z / PROJ.mlat, PROJ.lon0 + x / PROJ.mlon) : L.latLng(-z, x));
export const toXZ = (latlng) => (PROJ
  ? [(latlng.lng - PROJ.lon0) * PROJ.mlon, (PROJ.lat0 - latlng.lat) * PROJ.mlat]
  : [latlng.lng, -latlng.lat]);
export const isGeo = () => PROJ !== null;

const ESRI = "https://server.arcgisonline.com/ArcGIS/rest/services";
const ESRI_ATTR = "Imagerie © Esri, Maxar, Earthstar Geographics";
const SAT_BASE = "Satellite (Esri)";
const GOOGLE_BASE = "Satellite (Google)";
const RELIEF_BASE = "Relief (hors ligne)";

// Satellite Google (Map Tiles API) : clé lue par le serveur dans .env, session créée une fois par page.
// Sans clé (ou si Google refuse), le fond satellite Esri reste le défaut.
const GOOGLE = fetch("/api/config").then((r) => r.json()).then(async ({ google_maps_key: key }) => {
  if (!key) return null;
  const r = await fetch(`https://tile.googleapis.com/v1/createSession?key=${encodeURIComponent(key)}`, {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ mapType: "satellite", language: "fr-FR", region: "MA" }),
  });
  if (!r.ok) throw new Error(`session Google ${r.status}`);
  const s = await r.json();
  return { key, session: s.session };
}).catch((err) => { console.warn("Satellite Google indisponible :", err); return null; });
// maxNativeZoom : dernier niveau de tuiles réellement servi ; au-delà, Leaflet agrandit ces tuiles
const GEO_TILES = {
  [SAT_BASE]: [`${ESRI}/World_Imagery/MapServer/tile/{z}/{y}/{x}`,
    { maxNativeZoom: 18, maxZoom: 21, attribution: ESRI_ATTR }],
  "Topographique (OpenTopoMap)": ["https://{s}.tile.opentopomap.org/{z}/{x}/{y}.png",
    { maxNativeZoom: 17, maxZoom: 21, subdomains: "abc", attribution: '© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>, SRTM · style © <a href="https://opentopomap.org">OpenTopoMap</a> (CC-BY-SA)' }],
  "Plan (OpenStreetMap)": ["https://tile.openstreetmap.org/{z}/{x}/{y}.png",
    { maxNativeZoom: 19, maxZoom: 21, attribution: '© <a href="https://www.openstreetmap.org/copyright">contributeurs OpenStreetMap</a>' }],
};
const BASE_KEY = "pc.fond2d";
const OVERLAY_KEY = "pc.calques2d";
// Calques par défaut, façon Google Earth « hybride » : photo satellite nue + noms des lieux et routes ;
// les calques du paquet monde (routes OSM colorées, eau…) masqueraient la photo, ils sont au choix.
const LABELS = "Noms des lieux";
const ESRI_ROADS = "Routes et noms de rues";
// photo satellite nue par défaut, comme DJI Fly (noms et routes Esri au choix dans le sélecteur de calques)
// relief bien visible par défaut : ombrage, courbes de niveau, sommets, fortes pentes
const SHADE = "Relief ombré", CONTOURS = "Courbes de niveau", PEAKS = "Sommets", SLOPES = "Fortes pentes";
const OVERLAY_DEFAULT = { [LABELS]: false, [ESRI_ROADS]: false, [SHADE]: true, [CONTOURS]: true, [PEAKS]: true, [SLOPES]: true };
const PARKED_STATES = new Set(["IDLE", "CHARGING", "STARTING", "SWAP", "TRANSPORT", "RELAY_LANDED"]);
const TRAIL_MAX = 400;          // points gardés par trace (≈ 4 km à 10 m d'écart)
const ROAD_STYLE = {
  principale: { color: "#e8b44a", weight: 3 }, secondaire: { color: "#d9cfa8", weight: 2.4 },
  tertiaire: { color: "#b9b39b", weight: 1.8 }, urbaine: { color: "#8f978f", weight: 1.1 },
  piste: { color: "#b48a55", weight: 1.3, dashArray: "5 4" }, sentier: { color: "#8b9894", weight: 0.9, dashArray: "1 4" },
};
// en vue éloignée, seuls ces lieux gardent leur nom (les autres se chevauchent)
const MAJOR_PLACES = new Set(["base", "fire_station", "hospital"]);
const FAR_ZOOM = 12.5;

export const COLORS = {
  action: "#44c2d8", surveillance: "#a98bf5", sentinelle: "#a98bf5", eclaireur: "#44c2d8", relais: "#7fd18b", largueur: "#ff9b4a", mobile_base: "#44c2d8", voiture: "#9aa3a7", fire_truck: "#ef5050", garde: "#4fb35d", police: "#4a8ff7",
  log_truck: "#c9944f", poacher_van: "#e04aa8", ambulance: "#f2f2f2",
  visiteur: "#d8d0bd", pompier: "#ef5050", policier: "#4a8ff7", bucheron: "#c9944f", braconnier: "#e04aa8",
  ambulancier: "#f2f2f2",
};
export const SEV_COLOR = { legere: "#e8c547", grave: "#ff8a3d", critique: "#ef4040" };
const CARE_STATUS = ["soins", "evacuation", "transport", "admis"];
const INC_COLOR = { signale: "#e8b44a", confirme: "#ff7a2a", attaque: "#ff7a2a", etabli: "#ef4040" };
const INC_LABEL = { signale: "alerte", confirme: "confirmé", attaque: "attaque", etabli: "établi" };

function casualtySvg(c) {
  const col = SEV_COLOR[c.severity] || "#ef4040";
  const done = CARE_STATUS.includes(c.status) || c.status === "decede";
  const halo = !done ? `<circle class="halo" r="11" fill="none" stroke="${col}" stroke-width="2"/>` : "";
  const ring = c.status === "soins" || c.status === "evacuation" ? `<circle r="10.5" fill="none" stroke="#4fb35d" stroke-width="2"/>` : "";
  return `<svg width="22" height="22" viewBox="-11 -11 22 22">${halo}${ring}<circle r="8" fill="${done ? "#2a3236" : "#0c1113"}" stroke="${col}" stroke-width="1.6"/>`
    + `<path d="M-1.6 -5h3.2v3.4h3.4v3.2h-3.4v3.4h-3.2v-3.4h-3.4v-3.2h3.4z" fill="${col}"/></svg>`;
}

export function unitColor(u) {
  if (u.kind === "drone") return COLORS[u.role] || COLORS.action;
  if (u.kind === "patrol") return u.service === "police" ? COLORS.police : COLORS.garde;
  return COLORS[u.kind] || "#cccccc";
}

// îlots plus sombres que les rues (fond « ville » du raster) : la trame des rues se lit
const BLOCK_FILL = {
  buildings: "#1b2024", villas: "#1d241f", medina: "#29241d", park: "#18291c", station: "#35201f",
  plaza: "#26261f", default: "#1b2024",
};
const FIRE_RGBA = { 2: [255, 122, 42, 245], 3: [44, 30, 24, 220] };   // en feu, brûlée

function unitSvg(u, color) {
  const dark = "#071014";
  if (u.kind === "drone") {
    // flèche pleine à liseré blanc et cône de vue dégradé vers l'avant (le cap 0 pointe vers +x, l'Est)
    const gid = `cone${color.replace(/[^0-9a-f]/gi, "")}`;
    return `<svg width="64" height="64" viewBox="-32 -32 64 64">
      <defs><radialGradient id="${gid}" cx="0" cy="0" r="30" gradientUnits="userSpaceOnUse">
        <stop offset="0" stop-color="${color}" stop-opacity=".75"/><stop offset="1" stop-color="${color}" stop-opacity="0"/></radialGradient></defs>
      <path class="cone" d="M0 0 L27 -13 A30 30 0 0 1 27 13 Z" fill="url(#${gid})"/>
      <path d="M11 0 L-7.5 -8.5 L-3.2 0 L-7.5 8.5 Z" fill="${color}" stroke="#fff" stroke-width="1.8" stroke-linejoin="round"/></svg>`;
  }
  return `<svg width="22" height="22" viewBox="-11 -11 22 22"><rect x="-8" y="-4.5" width="16" height="9" rx="2" fill="${color}" stroke="${dark}" stroke-width="1.2"/><path d="M8.2 0 L3.5 -3 V3 Z" fill="${dark}"/></svg>`;
}

// Calque image dont la source est un canvas : le feu est redessiné directement (putImageData),
// sans réencoder un PNG de 820 × 906 pixels à chaque changement.
const CanvasOverlay = L.ImageOverlay.extend({
  _initImage() {
    const el = this._image = this._url;
    L.DomUtil.addClass(el, "leaflet-image-layer");
    if (this._zoomAnimated) L.DomUtil.addClass(el, "leaflet-zoom-animated");
    if (this.options.className) L.DomUtil.addClass(el, this.options.className);
    el.onselectstart = L.Util.falseFn;
    el.onmousemove = L.Util.falseFn;
  },
});

// Nouvelle présentation (satellite Google, photo nue) : les choix enregistrés par l'ancienne version, qui les
// mémorisait aussi sans action de l'opérateur, sont oubliés une fois.
try {
  if (!localStorage.getItem("pc.carte.v2")) {
    localStorage.removeItem(BASE_KEY);
    localStorage.removeItem(OVERLAY_KEY);
    localStorage.setItem("pc.carte.v2", "1");
  }
} catch { /* stockage indisponible */ }
const readBase = () => { try { return localStorage.getItem(BASE_KEY); } catch { return null; } };
const saveBase = (name) => { try { localStorage.setItem(BASE_KEY, name); } catch { /* stockage indisponible */ } };
const readOverlays = () => { try { return JSON.parse(localStorage.getItem(OVERLAY_KEY)) || {}; } catch { return {}; } };
const saveOverlay = (name, on) => {
  try { localStorage.setItem(OVERLAY_KEY, JSON.stringify({ ...readOverlays(), [name]: on })); } catch { /* stockage indisponible */ }
};

// ------------------------------------------------------------------ quadrillage (même découpage que sim/patrol.py)
const fmt1 = (v) => (Math.round(v * 10) / 10).toLocaleString("fr-FR");
// densité de risque relative à la moyenne de la forêt de la carte (1 = moyenne) : vert, jaune, orange, rouge
export function riskColor(d) {
  return d < 0.5 ? "#57d98a" : d < 1.2 ? "#b9d25a" : d < 2 ? "#e8c547" : d < 3 ? "#ff8a3d" : "#ef4040";
}

export function polyArea(poly) {
  return Math.abs(poly.reduce((s, [x, z], i) => { const [x2, z2] = poly[(i + 1) % poly.length]; return s + x * z2 - x2 * z; }, 0)) / 2;
}
function insidePoly(poly, x, z) {
  let hit = false;
  for (let i = 0; i < poly.length; i++) {
    const [xa, za] = poly[i], [xb, zb] = poly[(i + 1) % poly.length];
    if ((za > z) !== (zb > z) && x < ((xb - xa) * (z - za)) / (zb - za) + xa) hit = !hit;
  }
  return hit;
}
export function gridAngle(poly) {
  let best = -1, ang = 0;
  poly.forEach(([xa, za], i) => {
    const [xb, zb] = poly[(i + 1) % poly.length], d = Math.hypot(xb - xa, zb - za);
    if (d > best + 1e-6) { best = d; ang = Math.atan2(zb - za, xb - xa); }
  });
  return ang;
}
// mailles [x, z, ligne, colonne] (au plus `max` : au-delà, null)
export function gridCells(poly, step, angle, max = 4000) {
  const ca = Math.cos(angle), sa = Math.sin(angle);
  const us = poly.map(([x, z]) => x * ca + z * sa), vs = poly.map(([x, z]) => -x * sa + z * ca);
  const u1 = Math.max(...us), u0 = Math.min(...us), v1 = Math.max(...vs), v0 = Math.min(...vs);
  const nu = Math.max(1, Math.ceil((u1 - u0) / step - 1e-6)), nv = Math.max(1, Math.ceil((v1 - v0) / step - 1e-6));
  if (nu * nv > max * 4) return null;
  const ou = (u0 + u1) / 2 - (nu * step) / 2, ov = (v0 + v1) / 2 - (nv * step) / 2;
  const out = [];
  for (let r = 0; r < nv; r++) {
    for (let c = 0; c < nu; c++) {
      const u = ou + (c + 0.5) * step, v = ov + (r + 0.5) * step;
      const x = u * ca - v * sa, z = u * sa + v * ca;
      if (insidePoly(poly, x, z)) out.push([x, z, r, c]);
    }
  }
  if (!out.length) out.push([poly.reduce((s, p) => s + p[0], 0) / poly.length, poly.reduce((s, p) => s + p[1], 0) / poly.length, 0, 0]);
  return out.length > max ? null : out;
}
export const pathLength = (pts) => pts.reduce((s, p, i) => (i ? s + Math.hypot(p[0] - pts[i - 1][0], p[1] - pts[i - 1][1]) : 0), 0);
// trajectoire en lignes aller-retour : le sens (parmi quatre) qui raccourcit le trajet depuis `start`
export function gridSweep(cells, start) {
  const rows = new Map();
  for (const c of cells) { if (!rows.has(c[2])) rows.set(c[2], []); rows.get(c[2]).push(c); }
  let best = [], bl = Infinity;
  for (const desc of [false, true]) {
    for (const flip of [false, true]) {
      const pts = [];
      let rev = flip;
      for (const r of [...rows.keys()].sort((a, b) => (desc ? b - a : a - b))) {
        const row = [...rows.get(r)].sort((a, b) => (rev ? b[3] - a[3] : a[3] - b[3]));
        let run = [row[0]];
        for (const c of [...row.slice(1), null]) {
          if (c && Math.abs(c[3] - run[run.length - 1][3]) === 1) { run.push(c); continue; }
          pts.push(run[0].slice(0, 2));
          if (run.length > 1) pts.push(run[run.length - 1].slice(0, 2));
          run = [c];
        }
        rev = !rev;
      }
      const len = pathLength(start ? [start, ...pts] : pts);
      if (len < bl) { bl = len; best = pts; }
    }
  }
  return best;
}
export function cellCorners([x, z], step, angle, k = 0.97) {
  const h = (step / 2) * k, ca = Math.cos(angle) * h, sa = Math.sin(angle) * h;
  return [[x - ca + sa, z - sa - ca], [x + ca + sa, z + sa - ca], [x + ca - sa, z + sa + ca], [x - ca - sa, z - sa + ca]];
}
const ZONE_DONE = "#57d98a";

export class MapView {
  constructor(el, { onSelect, onPick, onMove }) {
    this.el = el;
    this.onSelect = onSelect;
    this.onPick = onPick;
    this.onMove = onMove;
    this.markers = new Map();                           // id -> {marker, track, data}
    this.casMarkers = new Map();                        // id victime -> {marker, area}
    this.clock = new SimClock();
    this.parkLabels = [];
    this.view = "ops";
    this.selected = null;
    this.picking = false;
    this.geoLayers = [];                                // fonds et calques du mode géographique
    this.geoBaseName = readBase() || GOOGLE_BASE;
    this.google = null;
    this._createMap("plan");
    GOOGLE.then((g) => { this.google = g; this._addGoogleLate(); });
    requestAnimationFrame((t) => this._animate(t));
  }

  // Carte Leaflet du mode demandé (le repère ne peut pas changer sur une carte existante).
  _createMap(mode) {
    if (this.layersControl) { this.layersControl.remove(); this.layersControl = null; }   // avant les calques : pas d'« overlayremove » enregistré
    if (this.map) this.map.remove();
    this.mode = mode;
    const geo = mode === "geo";
    // molette : zoom progressif vers le point sous la souris (pas d'un quart de niveau) ; double-clic : zoom avant
    this.map = L.map(this.el, geo
      ? { zoomSnap: 0.25, zoomDelta: 0.5, wheelPxPerZoomLevel: 70, wheelDebounceTime: 20, minZoom: 3, maxZoom: 21, zoomControl: false }
      : { crs: L.CRS.Simple, minZoom: -2, maxZoom: 3, zoomSnap: 0.1, zoomDelta: 0.5, attributionControl: false, zoomControl: false });
    if (geo) this.map.attributionControl.setPrefix(false);
    L.control.zoom({ position: "topright", zoomInTitle: "Zoom avant", zoomOutTitle: "Zoom arrière" }).addTo(this.map);
    if (!geo) this.map.setView(ll(0, 0), -0.5);
    else L.control.scale({ imperial: false, position: "bottomleft" }).addTo(this.map);
    // fond hors ligne au-dessus des tuiles, puis calques fixes, feu, calques mobiles, marqueurs
    this.map.createPane("relief").style.zIndex = 250;
    this.map.createPane("shade").style.zIndex = 300;    // ombrage et pentes : sur la photo, sous tout le reste
    this.map.getPane("shade").style.pointerEvents = "none";
    this.map.createPane("statics").style.zIndex = 390;
    this.map.createPane("fire").style.zIndex = 450;
    this.map.getPane("fire").style.pointerEvents = "none";
    this.map.createPane("labels").style.zIndex = 460;   // noms et routes Esri : lisibles au-dessus du feu
    this.map.getPane("labels").style.pointerEvents = "none";
    this.staticVector = L.canvas({ padding: 0.5, pane: "statics" });   // routes, bâtiments, lieux : redessinés au zoom seulement
    this.vector = L.canvas({ padding: 0.3 });                            // trajets, radio, alertes, personnes
    this.base = L.layerGroup().addTo(this.map);        // fond raster + lieux
    this.fireLayer = null;
    this.trailsGroup = L.layerGroup().addTo(this.map); // traces de vol des drones
    this.goals = L.layerGroup().addTo(this.map);
    this.people = L.layerGroup().addTo(this.map);
    this.casualties = L.layerGroup().addTo(this.map);
    this.coverage = L.layerGroup().addTo(this.map);    // planification : zone à surveiller, massifs forestiers
    this.zones = L.layerGroup().addTo(this.map);       // quadrillage des patrouilles
    this.drawGroup = L.layerGroup().addTo(this.map);   // zone en cours de dessin
    this.draw = null;
    this.units = L.layerGroup().addTo(this.map);
    this.layersControl = null;
    this.geoLayers = [];
    this._resetDynamic();
    this.map.on("click", (e) => { if (this.draw) this._drawClick(e.latlng); else if (this.picking) this.onPick(...toXZ(e.latlng)); });
    this.map.on("dblclick", () => { if (this.draw) this.closeDraw(); });
    this.map.on("mousemove", (e) => { this.onMove(...toXZ(e.latlng), e.latlng); if (this.draw) this._drawMove(e.latlng); });
    // fond retenu seulement quand l'opérateur le choisit dans le sélecteur (Leaflet signale aussi les ajouts du code)
    this.map.on("baselayerchange", (e) => { if (this.layersControl?._handlingClick) { this.geoBaseName = e.name; saveBase(e.name); } });
    this.map.on("overlayadd", (e) => saveOverlay(e.name, true));
    this.map.on("overlayremove", (e) => saveOverlay(e.name, false));
    this.map.on("layeradd layerremove", (e) => { if (this.reliefWatch?.has(e.layer)) this._reliefChanged(); });
    this.map.on("zoomend", () => this._declutter());
    this.map.on("moveend", () => this._googleCopyright());
    for (const [name, on] of Object.entries(this.layerOn || {})) if (!on) this.setLayer(name, false);
  }

  _resetDynamic() {
    this.markers.clear();
    this.casMarkers.clear();
    this.goalLines = new Map();                         // id drone -> ligne vers l'objectif
    this.radioLines = new Map();                        // "a|b" -> liaison radio
    this.incMarks = new Map();                          // id incident -> {circle, tip, key, label}
    this.trails = new Map();                            // id drone -> {pts: [{t, x, z}], line, under}
    this.peoplePool = [];
    this.zoneMarks = new Map();                         // id zone -> {cells, path, left, outline, tip, key, dkey}
  }

  // Marges occupées par les panneaux flottants (px) : cadrages et recentrages dans la zone libre.
  setInsets(insets) {
    this.insets = insets;
  }

  _pad() {
    const i = this.insets || { l: 20, t: 20, r: 20, b: 20 };
    return { paddingTopLeft: [i.l, i.t], paddingBottomRight: [i.r, i.b] };
  }

  // Centre de la zone libre de la carte, en coordonnées du conteneur.
  _freeCenter() {
    const s = this.map.getSize(), i = this.insets || { l: 0, t: 0, r: 0, b: 0 };
    return L.point((i.l + s.x - i.r) / 2, (i.t + s.y - i.b) / 2);
  }

  // Amène un point au centre de la zone libre, en douceur (s'il n'y est pas déjà).
  reveal(x, z, zoom) {
    const p = ll(x, z);
    const z0 = zoom ?? this.map.getZoom();
    const s = this.map.getSize(), i = this.insets || { l: 0, t: 0, r: 0, b: 0 };
    const pt = this.map.latLngToContainerPoint(p);
    const inside = pt.x > i.l + 40 && pt.x < s.x - i.r - 40 && pt.y > i.t + 40 && pt.y < s.y - i.b - 40;
    if (inside && z0 === this.map.getZoom()) return;
    // centre de carte tel que le point tombe au centre de la zone libre
    const off = this._freeCenter().subtract(s.divideBy(2));
    const target = this.map.unproject(this.map.project(p, z0).subtract(off), z0);
    this.map.flyTo(target, z0, { duration: 0.7, easeLinearity: 0.2 });
  }

  // Noms des lieux secondaires masqués en vue éloignée (ils se superposent).
  _declutter() {
    const far = this.geo && this.map.getZoom() < FAR_ZOOM;
    this.el.classList.toggle("map-far", far);
    if (this.minorContours) {                          // vue éloignée : courbes maîtresses seulement
      const on = this.contours.hasLayer(this.minorContours);
      if (far && on) this.contours.removeLayer(this.minorContours);
      else if (!far && !on) this.contours.addLayer(this.minorContours);
    }
  }

  // Fond « Relief » déjà ombré : le calque d'ombrage est masqué dessous ; légende des calques affichés.
  _reliefChanged() {
    const on = (l) => !!l && this.map.hasLayer(l);
    const R = this.reliefLayers || {};
    this.el.classList.toggle("base-relief", on(R.base));
    if (!this.legend) return;
    const rows = [];
    if (on(R.base) && R.meta?.teintes) {
      const t = R.meta.teintes.map((c) => `rgb(${c})`).join(",");
      rows.push(`<div class="lg-ramp"><span>${R.meta.altitude_min} m</span><i style="background:linear-gradient(90deg,${t})"></i><span>${R.meta.altitude_max} m</span></div>`);
    }
    if (on(R.contours)) rows.push('<div><i class="lg-line"></i>Courbes 50 m, cotées tous les 100 m</div>');
    if (on(R.slopes)) rows.push('<div><i class="lg-sw s1"></i>20° <i class="lg-sw s2"></i>25° <i class="lg-sw s3"></i>30° et plus</div>');
    if (on(R.peaks)) rows.push('<div><b class="lg-peak">▲</b>Sommet, altitude</div>');
    this.legend.innerHTML = rows.join("");
    this.legend.hidden = !rows.length;
  }

  // Courbes de niveau (lignes) et altitude des courbes maîtresses, posée le long de la ligne.
  _loadContours(url) {
    fetch(url).then((r) => r.json()).then((gj) => {
      const style = (maitre) => ({ renderer: this.staticVector, interactive: false, color: "#ffe9bd",
        weight: maitre ? 1.3 : 0.7, opacity: maitre ? 0.7 : 0.4 });
      const pick = (m) => ({ type: "FeatureCollection", features: gj.features.filter((f) => f.properties.maitre === m) });
      L.geoJSON(pick(true), { style: style(true), interactive: false }).addTo(this.contours);
      this.minorContours = L.geoJSON(pick(false), { style: style(false), interactive: false });
      this.minorContours.addTo(this.contours);
      const k = PROJ, labels = L.layerGroup();
      for (const f of pick(true).features) {
        const pts = f.geometry.coordinates.map(([lon, lat]) => [lon * k.mlon, lat * k.mlat]);
        let run = 0, next = 1200;                        // une cote à 1,2 km du début, puis tous les 5 km
        for (let i = 1; i < pts.length; i++) {
          const dx = pts[i][0] - pts[i - 1][0], dy = pts[i][1] - pts[i - 1][1];
          run += Math.hypot(dx, dy);
          if (run < next) continue;
          next = run + 5000;
          let a = -Math.atan2(dy, dx) * 180 / Math.PI;
          if (a > 90) a -= 180; else if (a < -90) a += 180;
          const [lon, lat] = f.geometry.coordinates[i];
          L.marker([lat, lon], { interactive: false, keyboard: false, pane: "statics", icon: L.divIcon({ className: "contour-label",
            iconSize: [0, 0], html: `<span style="transform:translate(-50%,-50%) rotate(${a.toFixed(0)}deg)">${f.properties.alt}</span>` }) }).addTo(labels);
        }
      }
      labels.addTo(this.contours);
      this._declutter();
    }).catch((err) => console.warn("courbes de niveau", err));
  }

  _loadPeaks(url, group) {
    fetch(url).then((r) => r.json()).then((gj) => {
      for (const f of gj.features) {
        const [lon, lat] = f.geometry.coordinates, { alt, nom } = f.properties;
        L.marker([lat, lon], { interactive: false, keyboard: false, zIndexOffset: -2000, icon: L.divIcon({ className: "peak-label",
          iconSize: [0, 0], html: `<i>▲</i><span>${nom ? `${nom.replace(/[&<>"]/g, "")} · ` : ""}${alt} m</span>` }) }).addTo(group);
      }
    }).catch((err) => console.warn("sommets", err));
  }

  get geo() { return this.mode === "geo"; }

  // ------------------------------------------------------------- fond de carte
  setMap(seed, meta, imageUrl) {
    const gm = meta.geo;
    PROJ = gm ? { lat0: gm.lat0, lon0: gm.lon0, mlat: gm.m_par_deg_lat, mlon: gm.m_par_deg_lon } : null;
    const mode = gm ? "geo" : "plan";
    document.body.classList.toggle("geo", !!gm);
    if (mode !== this.mode) this._createMap(mode);
    for (const g of [this.base, this.goals, this.units, this.people, this.casualties, this.trailsGroup, this.zones, this.drawGroup]) g.clearLayers();
    this._resetDynamic();
    this._renderCoverage();
    // le sélecteur de calques d'abord : retirer ensuite les calques n'efface pas les choix enregistrés
    if (this.layersControl) { this.layersControl.remove(); this.layersControl = null; }
    for (const l of this.geoLayers) l.remove();
    this.geoLayers = [];
    const [x0, z0, x1, z1] = meta.bounds;
    const bounds = L.latLngBounds(ll(x0, z1), ll(x1, z0));
    this.worldBounds = gm ? bounds : null;             // emprise de la carte simulée (saisie de coordonnées)
    const raster = L.imageOverlay(imageUrl, bounds, { className: "base-raster", pane: gm ? "relief" : "overlayPane" });
    if (gm) {
      this._geoBase(gm, bounds, raster);
      this.map.setMaxBounds(null);                     // le monde entier reste visible autour de la zone
      L.rectangle(bounds, {                            // limite de la zone simulée
        renderer: this.staticVector, color: "#f2ead2", weight: 1.2, opacity: 0.7, dashArray: "8 6", fill: false, interactive: false,
      }).addTo(this.base);
    } else {
      raster.addTo(this.base);
      this.map.setMaxBounds(bounds.pad(0.25));
    }

    for (const b of meta.blocks || []) {
      const [x, z, w, h, kind] = b;
      L.rectangle(L.latLngBounds(ll(x, z + h), ll(x + w, z)), {
        renderer: this.staticVector, stroke: false, fillColor: BLOCK_FILL[kind] || BLOCK_FILL.default, fillOpacity: 0.95, interactive: false,
      }).addTo(this.base);
    }
    for (const s of meta.segments || []) {
      const [ax, az, bx, bz, kind] = s;
      L.polyline([ll(ax, az), ll(bx, bz)], kind === "track"
        ? { renderer: this.staticVector, color: "#8a7656", weight: 1.6, opacity: 0.8, dashArray: "5 4", interactive: false }
        : { renderer: this.staticVector, color: "#9aa19c", weight: 3, opacity: 0.75, interactive: false }).addTo(this.base);
    }
    const fr = meta.forest_rect;
    if (fr) {
      L.rectangle(L.latLngBounds(ll(fr[0], fr[1] + fr[3]), ll(fr[0] + fr[2], fr[1])), {
        renderer: this.staticVector, color: "#3f6b45", weight: 1, dashArray: "2 6", fill: false, interactive: false,
      }).addTo(this.base);
    }
    this.parkLabels = [];
    for (const p of meta.places || []) this._place(p);
    this._homeMarks(meta);

    // couche feu : un pixel par cellule de forêt, dessiné directement dans un canvas
    const g = meta.fire_grid;
    this.fireGrid = g || null;
    if (this.fireLayer) { this.fireLayer.remove(); this.fireLayer = null; }
    if (g) {
      this.fireCanvas = document.createElement("canvas");
      this.fireCanvas.width = g.w;
      this.fireCanvas.height = g.h;
      this.fireCtx = this.fireCanvas.getContext("2d");
      this.fireImg = this.fireCtx.createImageData(g.w, g.h);
      this.fireTruth = new Uint8Array(g.w * g.h);
      this.fireKnown = new Uint8Array(g.w * g.h);
      const [ox, oz] = g.origin;
      const fb = L.latLngBounds(ll(ox, oz + g.h * g.cell), ll(ox + g.w * g.cell, oz));
      this.fireLayer = new CanvasOverlay(this.fireCanvas, fb, { className: "fire-layer", interactive: false, pane: "fire" });
      if (this.layerOn?.fire !== false) this.fireLayer.addTo(this.map);
      this.fireDirty = true;
    }
    // cadrage instantané : une animation laisserait un instant le fond et les marqueurs à deux échelles
    this.map.invalidateSize();
    this.map.fitBounds(bounds, { ...this._pad(), animate: false });
    this._declutter();
  }

  // Mode géographique : fonds au choix (satellite par défaut, topographique, plan OSM, relief du paquet
  // monde hors ligne) et calques du paquet monde (ombrage, combustible, routes et pistes, eau, bâtiments).
  _geoBase(g, bounds, relief) {
    const bases = {};
    if (this.google) bases[GOOGLE_BASE] = this._googleLayer();
    for (const [name, [url, opts]] of Object.entries(GEO_TILES)) bases[name] = L.tileLayer(url, opts);
    // relief hors ligne : image de la zone, posée sur un relief ombré mondial (en ligne) pour qu'il n'y ait pas
    // de vide autour ; sans réseau, seule la zone s'affiche
    bases[RELIEF_BASE] = L.layerGroup([
      L.tileLayer(`${ESRI}/Elevation/World_Hillshade/MapServer/tile/{z}/{y}/{x}`,
        { maxNativeZoom: 16, maxZoom: 21, className: "hillshade-dark", attribution: "Relief © Esri" }),
      relief,
    ]);
    const start = bases[this.geoBaseName] || bases[GOOGLE_BASE] || bases[SAT_BASE];
    start.addTo(this.map);
    this.geoBases = bases;
    this._offlineFallback(bases[SAT_BASE], bases[RELIEF_BASE]);

    const c = g.couches || {};
    const overlays = {};
    overlays[LABELS] = L.tileLayer(`${ESRI}/Reference/World_Boundaries_and_Places/MapServer/tile/{z}/{y}/{x}`,
      { maxNativeZoom: 19, maxZoom: 21, pane: "labels", attribution: "Noms © Esri" });
    overlays[ESRI_ROADS] = L.tileLayer(`${ESRI}/Reference/World_Transportation/MapServer/tile/{z}/{y}/{x}`,
      { maxNativeZoom: 19, maxZoom: 21, pane: "labels", opacity: 0.85, attribution: "Routes © Esri" });
    const shade = (url, opacity, className) => L.imageOverlay(url, bounds, { opacity, pane: "shade", className, interactive: false });
    this.contours = L.layerGroup();
    this.minorContours = null;
    const peaks = L.layerGroup();
    if (c.ombrage) overlays[SHADE] = shade(c.ombrage, 0.85, "shade-img");
    if (c.pentes) overlays[SLOPES] = shade(c.pentes, 0.8, "slope-img");
    if (c.courbes) { overlays[CONTOURS] = this.contours; this._loadContours(c.courbes); }
    if (c.sommets) { overlays[PEAKS] = peaks; this._loadPeaks(c.sommets, peaks); }
    this.reliefLayers = { base: bases[RELIEF_BASE], contours: this.contours, slopes: overlays[SLOPES], peaks, meta: g.relief };
    this.reliefWatch = new Set([bases[RELIEF_BASE], this.contours, overlays[SLOPES], peaks]);
    if (!this.legendCtl) {
      this.legendCtl = L.control({ position: "bottomright" });
      this.legendCtl.onAdd = () => { this.legend = L.DomUtil.create("div", "relief-legend"); this.legend.hidden = true; return this.legend; };
    }
    this.legendCtl.remove();
    this.legendCtl.addTo(this.map);
    if (c.combustible) overlays["Combustible"] = L.imageOverlay(c.combustible, bounds, { opacity: 0.45, interactive: false });
    const roads = L.layerGroup();
    const water = L.layerGroup();
    const buildings = L.layerGroup();
    overlays["Routes et pistes"] = roads;
    overlays["Eau"] = water;
    overlays["Bâtiments"] = buildings;
    const load = (url, group, style) => url && fetch(url).then((r) => r.json()).then((gj) => {
      // lignes et surfaces seulement (les nœuds OSM donneraient des marqueurs Leaflet par défaut)
      L.geoJSON(gj, { renderer: this.staticVector, interactive: false, style, filter: (f) => f.geometry.type !== "Point" }).addTo(group);
    }).catch((err) => console.warn("calque", url, err));
    load(c.routes, roads, (f) => ({ ...(ROAD_STYLE[f.properties.classe] || ROAD_STYLE.urbaine), opacity: 0.85 }));
    load(c.eau, water, (f) => (f.geometry.type.includes("Polygon")
      ? { color: "#4f9ec4", weight: 1, fillColor: "#2b6f94", fillOpacity: 0.75 }
      : { color: "#4f9ec4", weight: 1.1, opacity: 0.8 }));
    load(c.batiments, buildings, { color: "#c7c2b6", weight: 0.5, fillColor: "#a9a397", fillOpacity: 0.5 });

    const saved = readOverlays();
    for (const [name, layer] of Object.entries(overlays)) if (saved[name] ?? OVERLAY_DEFAULT[name]) layer.addTo(this.map);

    this.geoLayers = [...Object.values(bases), ...Object.values(overlays)];
    this.layersControl = L.control.layers(bases, overlays, { position: "topright", collapsed: true }).addTo(this.map);
    this._reliefChanged();
  }

  // Tuiles satellite Google ; la mention des fournisseurs d'imagerie (obligatoire) suit la vue affichée.
  _googleLayer() {
    const g = this.google;
    const layer = L.tileLayer(`https://tile.googleapis.com/v1/2dtiles/{z}/{x}/{y}?session=${encodeURIComponent(g.session)}&key=${encodeURIComponent(g.key)}`,
      { maxNativeZoom: 20, maxZoom: 21, attribution: "", className: "google-tiles" });
    layer.on("add", () => this._googleCopyright());
    layer.on("remove", () => { if (this._gcText) { this.map.attributionControl.removeAttribution(this._gcText); this._gcText = null; } });
    this.googleLayer = layer;
    return layer;
  }

  _googleCopyright() {
    const layer = this.googleLayer;
    if (!this.google || !layer || !this.map.hasLayer(layer)) return;
    clearTimeout(this._gcTimer);
    this._gcTimer = setTimeout(async () => {
      const b = this.map.getBounds();
      const q = new URLSearchParams({ session: this.google.session, key: this.google.key, zoom: Math.round(this.map.getZoom()),
        north: Math.min(85, b.getNorth()), south: Math.max(-85, b.getSouth()), east: Math.min(180, b.getEast()), west: Math.max(-180, b.getWest()) });
      try {
        const d = await (await fetch(`https://tile.googleapis.com/tile/v1/viewport?${q}`)).json();
        const text = `Google${d.copyright ? ` · ${d.copyright}` : ""}`;
        if (text === this._gcText || !this.map.hasLayer(layer)) return;
        if (this._gcText) this.map.attributionControl.removeAttribution(this._gcText);
        this.map.attributionControl.addAttribution(text);
        this._gcText = text;
      } catch { /* mention inchangée */ }
    }, 500);
  }

  // Clé Google arrivée après l'affichage de la carte : fond ajouté au sélecteur, et choisi par défaut.
  _addGoogleLate() {
    if (!this.google || !this.geo || !this.layersControl || this.googleLayer) return;
    const layer = this._googleLayer();
    this.layersControl.addBaseLayer(layer, GOOGLE_BASE);
    this.geoLayers.push(layer);
    if (this.geoBases) this.geoBases[GOOGLE_BASE] = layer;
    if (!readBase() || readBase() === GOOGLE_BASE) {
      for (const l of Object.values(this.geoBases || {})) if (this.map.hasLayer(l)) l.remove();
      layer.addTo(this.map);
    }
  }

  // Sans Internet, les tuiles satellite échouent toutes : on bascule sur le relief hors ligne.
  _offlineFallback(sat, relief) {
    let ok = 0, err = 0;
    sat.on("tileload", () => { ok += 1; });
    sat.on("tileerror", () => {
      err += 1;
      if (ok === 0 && err === 6 && this.map.hasLayer(sat)) {
        sat.remove();
        relief.addTo(this.map);
        this.geoBaseName = RELIEF_BASE;
        console.warn("Tuiles satellite injoignables : fond « Relief (hors ligne) »");
      }
    });
  }

  latlon(x, z) {
    const p = ll(x, z);
    return [p.lat, p.lng];
  }

  _place(p) {
    const minor = MAJOR_PLACES.has(p.kind) ? "" : " minor";
    const label = (latlng, text) => L.tooltip({ permanent: true, direction: "center", className: `place-label${minor}`, interactive: false })
      .setLatLng(latlng).setContent(text).addTo(this.base);
    const rect = (r) => L.latLngBounds(ll(r[0], r[1] + r[3]), ll(r[0] + r[2], r[1]));
    const style = {
      base: ["#44c2d8", 0.08], fire_station: ["#ef5050", 0.25], hospital: ["#f2f2f2", 0.18], police: ["#4a8ff7", 0.25],
      rangers: ["#4fb35d", 0.25], sawmill: ["#c9944f", 0.2], basin: ["#4aa8e8", 0], lake: ["#4aa8e8", 0],
      drone_post: ["#44c2d8", 0.5],
    }[p.kind] || ["#9aa19c", 0.1];
    const opts = { renderer: this.staticVector, color: style[0], weight: 1.4, fillColor: style[0], fillOpacity: style[1], interactive: false };
    if (p.kind === "park") {
      for (const z of p.zones) L.circle(ll(...z.center), { ...opts, color: "#6fbf73", weight: 1, dashArray: "3 3", fillOpacity: 0.06, fillColor: "#6fbf73", radius: z.radius }).addTo(this.base);
      const t = label(ll(p.center[0], p.center[1] - 60), p.name);
      this.parkLabels[p.index] = { tooltip: t, name: p.name, text: p.name };
      return;
    }
    if (p.rect) {
      L.rectangle(rect(p.rect), opts).addTo(this.base);
      label(ll(p.rect[0] + p.rect[2] / 2, p.rect[1] + p.rect[3] + 7), p.name);
    } else if (p.center) {
      if (p.kind === "base" || p.kind === "drone_post") L.circle(ll(...p.center), { ...opts, radius: p.radius }).addTo(this.base);
      if (p.kind === "drone_post" && p.range) {        // rayon d'action du Largueur du poste
        L.circle(ll(...p.center), { ...opts, radius: p.range, weight: 1, dashArray: "4 5", fillOpacity: 0.03 }).addTo(this.base);
      }
      label(ll(p.center[0], p.center[1] + (p.radius || 0) + 9), p.name);
    }
  }

  // Point de départ « H » de la base drones (pastille jaune, comme le point de retour de DJI Fly)
  // et petits « H » orange des postes de Largueurs.
  _homeMarks(meta) {
    const b = meta.drone_base;
    const home = b?.center || (meta.places || []).find((p) => p.kind === "base")?.center;
    const mark = (x, z, cls, title) => L.marker(ll(x, z), {
      icon: L.divIcon({ className: `home-mark ${cls}`, html: "<span>H</span>", iconSize: [0, 0] }),
      interactive: false, keyboard: false, zIndexOffset: -500, title,
    }).addTo(this.base);
    if (home) { mark(home[0], home[1], "", "Base drones"); this.home = home; } else this.home = null;
    for (const p of b?.posts || []) mark(p.x, p.z, "post", "Poste de Largueurs");
  }

  setParks(parks) {
    (parks || []).forEach((p, i) => {
      const l = this.parkLabels[i];
      if (!l) return;
      const text = `${l.name} · ${p.visitors} visiteur${p.visitors > 1 ? "s" : ""}${p.evacuating ? " · ÉVACUATION" : ""}`;
      if (text !== l.text) { l.tooltip.setContent(text); l.text = text; }
    });
  }

  // ------------------------------------------------------------- couches
  setLayer(name, on) {
    this.layerOn = { ...(this.layerOn || {}), [name]: on };
    const group = { units: this.units, people: this.people, goals: this.goals, fire: this.fireLayer, casualties: this.casualties, trails: this.trailsGroup, zones: this.zones, coverage: this.coverage }[name];
    if (name === "labels") document.body.classList.toggle("no-labels", !on);
    if (!group) return;
    if (on) group.addTo(this.map); else group.remove();
  }

  setView(view) {
    this.view = view;
    this.fireDirty = true;
    if (this.lastData) this.update(this.lastData, false);
  }

  // ------------------------------------------------------------- feu
  resetFire() {
    if (!this.fireGrid) return;
    this.fireTruth.fill(0);
    this.fireKnown.fill(0);
    this.fireDirty = true;
  }

  applyFire(fire) {
    if (!this.fireGrid || !fire) return;
    for (const [i, s] of fire.truth || []) this.fireTruth[i] = s;
    for (const [i, s] of fire.known || []) this.fireKnown[i] = s;
    if ((fire.truth && fire.truth.length) || (fire.known && fire.known.length)) this.fireDirty = true;
  }

  _drawFire() {
    const src = this.view === "truth" ? this.fireTruth : this.fireKnown;
    const d = this.fireImg.data;
    for (let i = 0; i < src.length; i++) {
      const c = FIRE_RGBA[src[i]];
      const k = i * 4;
      if (c) { d[k] = c[0]; d[k + 1] = c[1]; d[k + 2] = c[2]; d[k + 3] = c[3]; } else d[k + 3] = 0;
    }
    this.fireCtx.putImageData(this.fireImg, 0, 0);
    this.fireDirty = false;
  }

  // ------------------------------------------------------------- unités et personnes
  update(tele, fresh = true) {
    this.lastData = tele;
    if (fresh) this.clock.push(tele.t, tele.sim);
    const T = this.clock.latest ?? 0;
    const truth = this.view === "truth";
    const seen = new Set();
    for (const u of tele.units || []) {
      if (!u.known && !truth) continue;
      seen.add(u.id);
      const color = unitColor(u);
      let m = this.markers.get(u.id);
      if (!m) {
        const marker = L.marker(ll(u.x, u.z), {
          icon: L.divIcon({ className: "u-mark", html: `${unitSvg(u, color)}<span class="lbl">${u.id}</span>`, iconSize: [0, 0] }),
          zIndexOffset: u.kind === "drone" ? 1000 : 0, keyboard: false,
        });
        marker.on("click", (e) => {
          L.DomEvent.stopPropagation(e);
          if (this.draw) this._drawClick(marker.getLatLng());
          else if (this.picking) this.onPick(...toXZ(marker.getLatLng()));
          else this.onSelect(u.id);
        });
        marker.addTo(this.units);
        m = { marker, track: new Track(), shown: null, cls: "" };
        this.markers.set(u.id, m);
      }
      m.track.push(T, [u.x, u.z]);
      m.data = u;
      const el = m.marker.getElement();
      if (el) {
        const rot = `${Math.round(u.heading || 0)}deg`;
        if (m.rot !== rot) { el.querySelector("svg")?.style.setProperty("--rot", rot); m.rot = rot; }
        // drone du plan affiché : son nom est souligné de la couleur de ses secteurs (comme sa trace)
        const pc = u.kind === "drone" ? this._trailColor(u.id, "") : "";
        if (m.pc !== pc) { el.querySelector(".lbl")?.style.setProperty("--plan", pc || "transparent"); el.classList.toggle("in-plan", !!pc); m.pc = pc; }
        // drones posés à la base : pas de nom (ils sont serrés), sauf celui sélectionné
        const parked = u.kind === "drone" && PARKED_STATES.has(u.state);
        const cls = `${u.id === this.selected}|${!!u.manual}|${!u.known}|${u.link === false}|${parked}`;
        if (m.cls !== cls) {
          el.classList.toggle("sel", u.id === this.selected);
          el.classList.toggle("manual", !!u.manual);
          el.classList.toggle("ghost", !u.known);
          el.classList.toggle("nolink", u.link === false);
          el.classList.toggle("parked", parked);
          m.cls = cls;
        }
      }
    }
    for (const [id, m] of this.markers) {
      if (!seen.has(id)) { this.units.removeLayer(m.marker); this.markers.delete(id); }
    }
    this._recordTrails(tele, T, seen);
    this._drawGoals(tele, truth);
    this._drawRadio(tele);
    this._drawIncidents(tele);
    this._drawZones(tele);
    this._drawPeople(tele.people || [], truth);
    if (tele.parks) this.setParks(tele.parks);
    this._updateCasualties(tele.casualties || [], truth);
  }

  // Traces de vol (comme la trajectoire bleue de DJI Fly) : positions horodatées, dessinées jusqu'à la
  // position affichée du drone (rejouée avec un léger retard), effacées quand il se pose.
  _recordTrails(tele, T, seen) {
    for (const u of tele.units || []) {
      if (u.kind !== "drone" || !seen.has(u.id)) continue;
      let tr = this.trails.get(u.id);
      if (!tr) {
        const color = unitColor(u);
        tr = {
          pts: [],
          under: L.polyline([], { renderer: this.vector, color: "#05090b", weight: 6.5, opacity: 0.45, interactive: false, lineCap: "round", lineJoin: "round" }).addTo(this.trailsGroup),
          line: L.polyline([], { renderer: this.vector, color, weight: 3.2, opacity: 0.95, interactive: false, lineCap: "round", lineJoin: "round" }).addTo(this.trailsGroup),
          drawn: 0, base: color, color,
        };
        this.trails.set(u.id, tr);
      }
      if (PARKED_STATES.has(u.state)) { if (tr.pts.length) { tr.pts = []; tr.drawn = -1; } continue; }
      const last = tr.pts[tr.pts.length - 1];
      if (!last || Math.hypot(u.x - last.x, u.z - last.z) > 10) {
        tr.pts.push({ t: T, x: u.x, z: u.z });
        if (tr.pts.length > TRAIL_MAX) tr.pts.shift();
      }
    }
    for (const [id, tr] of this.trails) {
      if (!seen.has(id)) { this.trailsGroup.removeLayer(tr.line); this.trailsGroup.removeLayer(tr.under); this.trails.delete(id); }
    }
  }

  // Plan de surveillance affiché : la trace d'un drone du plan prend la couleur de ses secteurs et de son circuit
  // (sinon la couleur de son type : une trace orange de Largueur au-dessus de secteurs orange d'un autre drone).
  _trailColor(id, base) {
    const plan = this.coverageOpts?.plan ? this.coverageMsg?.plan : null;
    return plan?.colors?.[id] || base;
  }

  _drawTrails(T) {
    for (const [id, tr] of this.trails) {
      const want = this._trailColor(id, tr.base);
      if (want !== tr.color) { tr.color = want; tr.line.setStyle({ color: want }); }
      const m = this.markers.get(id);
      const pts = [];
      for (const p of tr.pts) { if (p.t > T) break; pts.push(ll(p.x, p.z)); }
      if (pts.length && m?.shown) pts.push(ll(m.shown[0], m.shown[1]));
      const key = pts.length ? `${pts.length}|${pts[pts.length - 1].lat.toFixed(6)}|${pts[pts.length - 1].lng.toFixed(6)}` : "";
      if (key === tr.key) continue;
      tr.key = key;
      tr.line.setLatLngs(pts);
      tr.under.setLatLngs(pts);
    }
  }

  // Ligne pointillée de chaque drone vers son objectif (mise à jour, pas recréée).
  _drawGoals(tele, truth) {
    const seen = new Set();
    for (const u of tele.units || []) {
      if (u.kind !== "drone" || !u.goal || (!u.known && !truth)) continue;
      seen.add(u.id);
      const pts = [ll(u.x, u.z), ll(u.goal[0], u.goal[1])];
      const line = this.goalLines.get(u.id);
      if (line) line.setLatLngs(pts);
      else {
        this.goalLines.set(u.id, L.polyline(pts, {
          renderer: this.vector, color: unitColor(u), weight: 1.2, opacity: 0.55, dashArray: "4 5", interactive: false,
        }).addTo(this.goals));
      }
    }
    for (const [id, line] of this.goalLines) if (!seen.has(id)) { this.goals.removeLayer(line); this.goalLines.delete(id); }
  }

  // Personnes : un réservoir de points réutilisés (déplacés), plutôt que des centaines recréés 5 fois par seconde.
  _drawPeople(list, truth) {
    const pool = this.peoplePool;
    let n = 0;
    for (const [x, z, kind, known] of list) {
      if (!known && !truth) continue;
      const key = `${kind}|${known}`;
      let c = pool[n];
      if (!c) {
        c = L.circleMarker(ll(x, z), { renderer: this.vector, interactive: false }).addTo(this.people);
        pool.push(c);
      } else c.setLatLng(ll(x, z));
      if (c.key !== key) {
        c.setRadius(kind === "visiteur" ? 2.2 : 2.8);
        c.setStyle({ stroke: !known, color: "#000", weight: 0.6, fillColor: COLORS[kind] || "#ccc", fillOpacity: known ? 0.95 : 0.6 });
        c.key = key;
      }
      n += 1;
    }
    for (let i = n; i < pool.length; i++) this.people.removeLayer(pool[i]);
    pool.length = n;
  }

  // Victimes : en vue opérationnelle, seulement celles signalées, à la position signalée
  // (cercle d'incertitude si l'alerte est approximative) ; en vérité terrain, toutes, à leur place.
  _updateCasualties(list, truth) {
    const seen = new Set();
    for (const c of list) {
      if (!c.known && !truth) continue;
      if (c.status === "transport" || c.status === "admis" || c.status === "disparu") continue;   // dans l'ambulance
      seen.add(c.victim_id);
      const [x, z] = truth || !c.reported ? [c.position[0], c.position[2]] : c.reported;
      let m = this.casMarkers.get(c.victim_id);
      if (!m) {
        const marker = L.marker(ll(x, z), {
          icon: L.divIcon({ className: "cas-mark", html: "", iconSize: [0, 0] }), zIndexOffset: 2000, keyboard: false,
        });
        marker.on("click", (e) => {
          L.DomEvent.stopPropagation(e);
          if (this.picking) this.onPick(...toXZ(marker.getLatLng()));
          else this.onSelect(c.victim_id);
        });
        marker.addTo(this.casualties);
        m = { marker, area: null, key: "" };
        this.casMarkers.set(c.victim_id, m);
      }
      m.marker.setLatLng(ll(x, z));
      const key = `${c.severity}|${c.status}|${c.known}`;
      const el = m.marker.getElement();
      if (el && m.key !== key) {
        el.innerHTML = `${casualtySvg(c)}<span class="lbl">${c.victim_id}</span>`;
        m.key = key;
      }
      if (el) {
        el.classList.toggle("pulse", c.status === "au_sol" || c.status === "secours_en_route");
        el.classList.toggle("sel", c.victim_id === this.selected);
        el.classList.toggle("ghost", !c.known);
      }
      const approx = !truth && c.approx && c.reported;
      if (approx && !m.area) {
        m.area = L.circle(ll(x, z), { radius: 40, color: SEV_COLOR[c.severity], weight: 1.2, dashArray: "4 4", fillOpacity: 0.06, interactive: false }).addTo(this.casualties);
      } else if (!approx && m.area) { this.casualties.removeLayer(m.area); m.area = null; }
      if (m.area) m.area.setLatLng(ll(x, z));
    }
    for (const [id, m] of this.casMarkers) {
      if (!seen.has(id)) {
        this.casualties.removeLayer(m.marker);
        if (m.area) this.casualties.removeLayer(m.area);
        this.casMarkers.delete(id);
      }
    }
  }

  // Liaisons radio LoRa actives (simulation sim/) : station sol -> drones, relais -> drones ; entre drones voisins
  // (bleu) ; demandes d'aide en cours (jaune : demandeur vers le drone interrogé ou parti l'aider).
  _drawRadio(tele) {
    const r = tele.radio;
    const seen = new Set();
    if (r && r.links) {
      const units = new Map((tele.units || []).map((u) => [u.id, u]));
      const pos = (id) => {
        if (id === "PC") return r.station;
        const u = units.get(id);
        return u ? [u.x, u.z] : null;
      };
      const draw = (kind, a, b, op, style) => {
        const pa = pos(a), pb = pos(b);
        if (!pa || !pb) return;
        const key = `${kind}${a}|${b}`;
        seen.add(key);
        const pts = [ll(...pa), ll(...pb)];
        const line = this.radioLines.get(key);
        if (!line) {
          this.radioLines.set(key, L.polyline(pts, { renderer: this.vector, opacity: op, interactive: false, ...style }).addTo(this.goals));
        } else {
          line.setLatLngs(pts);
          if (line.options.opacity !== op) line.setStyle({ opacity: op });
        }
      };
      for (const [a, b, q] of r.links) draw("", a, b, Math.round((0.25 + 0.5 * q) * 20) / 20, { color: "#7fd18b", weight: 1, dashArray: "1 5" });
      const mesh = r.mesh || {};
      for (const [a, b] of mesh.links || []) {
        draw("m", a, b, this.selected === a || this.selected === b ? 0.85 : 0.3, { color: "#6fd3ff", weight: 1, dashArray: "2 7" });
      }
      for (const q of mesh.requests || []) {
        if (q.status !== "negociation" && q.status !== "acceptee") continue;
        for (const h of q.asking ? [...q.helpers, q.asking] : q.helpers) draw("d", q.by, h, 0.9, { color: "#ffd24d", weight: 2, dashArray: "7 6" });
      }
    }
    for (const [k, line] of this.radioLines) if (!seen.has(k)) { this.goals.removeLayer(line); this.radioLines.delete(k); }
  }

  // Quadrillage des patrouilles : mailles (vérifiées en vert), trajectoire prévue (parcourue : atténuée), nom et avancement.
  _drawZones(tele) {
    const seen = new Set();
    for (const z of tele.patrols || []) {
      seen.add(z.id);
      const role = (tele.units || []).find((u) => u.id === z.drone)?.role;
      const color = COLORS[role] || COLORS.action;
      let m = this.zoneMarks.get(z.id);
      const key = `${z.cells.length}|${z.path.length}|${z.path[0] || ""}|${z.path[z.path.length - 1] || ""}|${z.status}`;
      if (!m || m.key !== key) {
        this._dropZone(z.id);
        const g = L.layerGroup().addTo(this.zones);
        const r = { renderer: this.staticVector, interactive: false };
        const off = z.status !== "en cours";
        m = { g, key, dkey: "", lkey: "", tkey: "", text: "", cells: [] };
        if (z.poly.length) {
          L.polygon(z.poly.map((p) => ll(...p)), { ...r, color, weight: z.kind === "manuel" ? 2.4 : 1.6, opacity: off ? 0.45 : 0.9,
            dashArray: z.kind === "manuel" ? null : "7 5", fill: false }).addTo(g);
        }
        for (const c of z.cells) {
          m.cells.push(L.polygon(cellCorners(c, z.step, z.angle).map((p) => ll(...p)), { ...r, color, weight: 0.7, opacity: off ? 0.2 : 0.5,
            fillColor: color, fillOpacity: 0.04 }).addTo(g));
        }
        m.flown = L.polyline([], { renderer: this.vector, interactive: false, color, weight: 1.5, opacity: 0.28 }).addTo(g);
        m.left = L.polyline([], { renderer: this.vector, interactive: false, color: "#fff", weight: 1.7, opacity: off ? 0.3 : 0.85, dashArray: "8 6" }).addTo(g);
        const cx = z.cells.length ? Math.min(...z.cells.map((c) => c[0])) : z.path[0]?.[0], cz = z.cells.length ? Math.min(...z.cells.map((c) => c[1])) : z.path[0]?.[1];
        m.tip = L.tooltip({ permanent: true, direction: "right", className: "place-label zone-label", interactive: false, offset: [2, -4] })
          .setLatLng(ll(cx - z.step / 2, cz - z.step / 2)).setContent("").addTo(g);
        this.zoneMarks.set(z.id, m);
      }
      if (m.dkey !== z.done) {
        m.cells.forEach((c, i) => {
          const d = z.done[i] === "1";
          if (c.done === d) return;
          c.done = d;
          c.setStyle({ fillColor: d ? ZONE_DONE : color, fillOpacity: d ? 0.2 : 0.04, color: d ? ZONE_DONE : color });
        });
        m.dkey = z.done;
      }
      const u = (tele.units || []).find((x) => x.id === z.drone);
      const lkey = `${z.wp}|${z.status === "en cours" && u ? `${Math.round(u.x / 15)},${Math.round(u.z / 15)}` : ""}`;
      if (m.lkey !== lkey) {
        m.lkey = lkey;
        const pts = z.path.map((p) => ll(...p));
        m.flown.setLatLngs(pts.slice(0, z.wp + 1));
        m.left.setLatLngs(u && z.status === "en cours" && z.phase === "balayage" ? [ll(u.x, u.z), ...pts.slice(z.wp)] : pts.slice(z.wp));
      }
      const n = z.done.split("1").length - 1;
      const text = z.cells.length
        ? `${z.id} · ${z.drone}${z.mission === "intervention" ? " · intervention" : ""} · ${Math.round((100 * n) / z.cells.length)} %${z.status === "suspendue" ? " (en pause)" : ""}`
        : `${z.drone} · circuit`;
      if (m.text !== text) { m.tip.setContent(text); m.text = text; }
    }
    for (const id of [...this.zoneMarks.keys()]) if (!seen.has(id)) this._dropZone(id);
  }

  _dropZone(id) {
    const m = this.zoneMarks.get(id);
    if (!m) return;
    this.zones.removeLayer(m.g);
    this.zoneMarks.delete(id);
  }

  // Dessin d'une zone : clics = sommets (ou deux coins opposés d'un rectangle), double-clic ou clic sur le premier
  // sommet = fermer. onDone(polygone [[x, z]…]).
  startDraw(shape, onDone) {
    this.stopDraw();
    this.draw = { shape, pts: [], onDone };
    this.map.doubleClickZoom.disable();
    this.el.classList.add("drawing");
  }

  stopDraw() {
    if (this.draw) { this.map.doubleClickZoom.enable(); this.el.classList.remove("drawing"); }
    this.draw = null;
    this.drawGroup.clearLayers();
    this.preview = null;
  }

  undoDraw() {
    if (!this.draw?.pts.length) return;
    this.draw.pts.pop();
    this._drawMove(null);
  }

  _drawClick(latlng) {
    const d = this.draw, p = toXZ(latlng);
    const last = d.pts[d.pts.length - 1];
    const px = (a, b) => this.map.latLngToContainerPoint(ll(...a)).distanceTo(this.map.latLngToContainerPoint(ll(...b)));
    if (last && px(last, p) < 5) return;                         // second clic d'un double-clic
    if (d.pts.length >= 3 && px(d.pts[0], p) < 12) { this.closeDraw(); return; }
    if (d.pts.length >= 40) return;
    d.pts.push(p);
    if (d.shape === "rect" && d.pts.length === 2) this.closeDraw();
    else this._drawMove(null);
  }

  _shape(extra) {
    const { shape, pts } = this.draw;
    const all = extra ? [...pts, extra] : pts;
    if (shape !== "rect" || all.length < 2) return all;
    const [a, b] = [all[0], all[all.length - 1]];
    return [[a[0], a[1]], [b[0], a[1]], [b[0], b[1]], [a[0], b[1]]];
  }

  _drawMove(latlng) {
    const pts = this._shape(latlng ? toXZ(latlng) : null).map((p) => ll(...p));
    this.drawGroup.clearLayers();
    const r = { renderer: this.vector, interactive: false };
    if (pts.length > 1) L.polygon(pts, { ...r, color: "#ffd24d", weight: 2, dashArray: "6 5", fillColor: "#ffd24d", fillOpacity: 0.08 }).addTo(this.drawGroup);
    for (const p of this.draw.pts) L.circleMarker(ll(...p), { ...r, radius: 4, color: "#ffd24d", weight: 2, fillColor: "#0b1214", fillOpacity: 1 }).addTo(this.drawGroup);
  }

  closeDraw() {
    const d = this.draw;
    if (!d) return;
    const poly = this._shape(null);
    if (poly.length < 3 || polyArea(poly) < 400) return;
    this.map.doubleClickZoom.enable();
    this.el.classList.remove("drawing");
    this.draw = null;
    d.onDone(poly.map(([x, z]) => [Math.round(x * 10) / 10, Math.round(z * 10) / 10]));
  }

  // ------------------------------------------------------------- planification de la surveillance
  // Zone tracée par l'opérateur, massifs forestiers et plan de couverture (sim/coverage.py).
  // opts : { plan: afficher le plan, mode: "day" | "night" }
  setCoverage(msg, opts = {}) {
    this.coverageMsg = msg && (msg.phase === "analyse" || msg.phase === "plan") ? msg : null;
    this.coverageOpts = opts;
    this._renderCoverage();
  }

  _renderCoverage() {
    if (!this.coverage) return;
    this.coverage.clearLayers();
    this.massifLayers = new Map();
    this.planLayers = new Map();                       // id drone -> [lignes]
    const m = this.coverageMsg;
    if (!m || !PROJ) return;
    const o = this.coverageOpts || {};
    const plan = o.plan && m.plan ? m.plan : null;
    const r = { renderer: this.staticVector };
    L.polygon(m.zone.map((p) => ll(...p)), { ...r, interactive: false, color: "#7fe3f2", weight: 2, dashArray: "8 6", fill: false }).addTo(this.coverage);
    for (const s of m.massifs) {
      const c = riskColor(s.risk_density);
      const poly = L.polygon(s.polys.map((part) => part.map((ring) => ring.map((p) => ll(...p)))),
        { ...r, color: c, weight: plan ? 0.8 : 1.4, opacity: plan ? 0.6 : 0.95, fillColor: c, fillOpacity: plan ? 0.06 : 0.22, interactive: !plan });
      const km2 = s.area_ha >= 100 ? `${fmt1(s.area_ha / 100)} km²` : `${Math.round(s.area_ha)} ha`;
      if (!plan) {
        poly.bindTooltip(`<b>${s.id}</b> · ${km2}<br>Forêt dense ${s.dense_pct} % · altitude ${s.alt[0]}–${s.alt[2]} m<br>`
          + `Risque : ${fmt1(s.risk_pct)} % de la zone (densité ×${fmt1(s.risk_density)})<br>Base drones : ${fmt1(s.dist_km)} km (point le plus loin ${fmt1(s.far_km)} km)`,
        { sticky: true, className: "massif-tip" });
        poly.on("click", () => this.onMassif?.(s.id));
      }
      poly.addTo(this.coverage);
      if (s.area_ha >= 100 && !plan) {
        L.marker(ll(...s.center), { interactive: false, keyboard: false, icon: L.divIcon({ className: "massif-label", html: `${s.id}<small>${km2}</small>`, iconSize: null }) }).addTo(this.coverage);
      }
      this.massifLayers.set(s.id, poly);
    }
    if (plan) this._renderPlan(plan, o.mode === "night" ? "night" : "day", r);
  }

  _renderPlan(plan, mode, r) {
    const colors = plan.colors || {};
    const order = plan.drones || [];
    const dash = (id) => (order.indexOf(id) >= 8 ? "6 5" : null);          // au-delà de 8 drones : trait pointillé
    const LINK = { direct: "liaison directe", relais: "liaison par relais", masque: "liaison masquée par le relief" };
    for (const s of plan.sectors) {
      const own = mode === "day" ? s.day : s.night;
      const c = own ? colors[own] : null;
      const lost = mode === "night" && !own;
      // secteur balayé : seule sa partie boisée est dessinée (un secteur de lisière n'apparaît pas comme un carré plein) ;
      // de jour, la forêt laissée au guet fumée prend une teinte légère de la Sentinelle qui la surveille
      const watch = mode === "day" && !own && s.guet ? colors[s.guet] : null;
      const st = c ? { color: c, weight: 1, opacity: 0.9, fillColor: c, fillOpacity: 0.22, dashArray: dash(own) }
        : lost ? { color: "#ef4040", weight: 1, opacity: 0.8, dashArray: "3 3", fillColor: "#ef4040", fillOpacity: 0.08 }
          : watch ? { stroke: false, fillColor: watch, fillOpacity: 0.07 }
            : { color: "#ffffff", weight: 0.6, opacity: 0.28, fill: true, fillOpacity: 0 };
      const shaped = (c || watch) && s.shape?.length;
      const p = L.polygon(shaped ? s.shape.map((ring) => [ring.map((q) => ll(...q))]) : s.poly.map((q) => ll(...q)), { ...r, ...st });
      const what = mode === "day"
        ? (s.day ? `thermique : ${s.day}` : "pas de thermique de jour") + (s.guet ? ` · guet fumée : ${s.guet}` : "")
        : (s.night ? `thermique : ${s.night}` : "hors de portée");
      p.bindTooltip(`<b>${s.id}</b> · ${s.massif} · ${fmt1(s.ha)} ha de forêt<br>Risque ×${fmt1(s.rd)} · ${what}${s.link ? `<br>${LINK[s.link]}` : ""}`,
        { sticky: true, className: "massif-tip" });
      p.addTo(this.coverage);
    }
    const routes = plan[mode]?.drones || [];
    for (const d of routes) {
      const lines = [];
      for (const s of d.sorties || []) {
        // trajets base -> premier point et dernier point -> base : fins, en pointillé ; le travail sur zone en trait plein
        const work = s.length > 3 ? s.slice(1, -1) : s;
        if (s.length > 3) {
          for (const leg of [[s[0], s[1]], [s[s.length - 2], s[s.length - 1]]]) {
            L.polyline(leg.map((q) => ll(...q)), { ...r, interactive: false, color: d.color, weight: 0.8, opacity: 0.45, dashArray: "2 5" }).addTo(this.coverage);
          }
        }
        const l = L.polyline(work.map((q) => ll(...q)), { ...r, interactive: false, color: d.color, weight: mode === "night" ? 1.1 : 1.8, opacity: 0.9, dashArray: dash(d.id) });
        l.addTo(this.coverage);
        lines.push(l);
        for (const q of work) {                        // point de guet : orbite d'un tour (tour d'horizon de la caméra fumée)
          if (q.length < 3 || !(q[2] > 0)) continue;
          const o = L.circle(ll(q[0], q[1]), { ...r, interactive: false, radius: q[2], color: d.color, weight: 1.2, opacity: 0.9, fill: false, dashArray: dash(d.id) });
          o.addTo(this.coverage);
          lines.push(o);
        }
      }
      this.planLayers.set(d.id, lines);
    }
    if (mode === "day") {
      (plan.guet?.points || []).forEach((p, k) => {
        const n = plan.guet.visits?.[k] || 1, rk = plan.guet.risk_pct?.[k];
        const tip = "Point de guet fumée (120 m) : orbite d'un tour pour balayer tout l'horizon"
          + (rk != null ? `<br>surveille ${fmt1(rk)} % du risque de départ de feu de la zone` : "")
          + (n > 1 ? `<br><b>${n} passages par cycle</b> : point exposé, repassé pour raccourcir l'attente` : "");
        L.circleMarker(ll(...p), { ...r, radius: n > 1 ? 5 : 4, color: "#0b1214", weight: 2, fillColor: n > 1 ? "#ffd166" : "#ffffff", fillOpacity: 1 })
          .bindTooltip(tip, { className: "massif-tip" }).addTo(this.coverage);
      });
    }
    for (const q of plan.radio?.relays || []) {
      L.marker(ll(q.x, q.z), { keyboard: false, icon: L.divIcon({ className: "relay-mark", html: `<i></i><span>${q.drone}</span>`, iconSize: null }) })
        .bindTooltip(`<b>${q.drone}</b> posé sur un point haut · ${q.alt} m · ${fmt1(q.dist_km)} km de la base<br>relie ${q.links} secteur(s) ou point(s) masqué(s)`, { className: "massif-tip" })
        .addTo(this.coverage);
    }
  }

  // Circuits d'un drone mis en avant (survol du tableau du plan) ; null : tous à égalité.
  highlightPlan(id) {
    for (const [k, lines] of this.planLayers || []) {
      for (const l of lines) {
        l.setStyle({ opacity: id && k !== id ? 0.15 : 0.9, weight: id && k === id ? 3 : this.coverageOpts?.mode === "night" ? 1.1 : 1.8 });
        if (id && k === id) l.bringToFront();
      }
    }
  }

  // Massif choisi dans la liste : cadré et mis en évidence.
  focusMassif(id) {
    const l = this.massifLayers?.get(id);
    if (!l) return;
    for (const [k, p] of this.massifLayers) p.setStyle({ weight: k === id ? 3 : 1.4, fillOpacity: k === id ? 0.4 : 0.22 });
    this.map.flyToBounds(l.getBounds(), { ...this._pad(), maxZoom: 15, duration: 0.6 });
  }

  fitCoverage() {
    const m = this.coverageMsg;
    if (m && PROJ) this.map.flyToBounds(L.latLngBounds(m.zone.map((p) => ll(...p))), { ...this._pad(), duration: 0.6 });
  }

  // Aperçu d'une zone saisie en coordonnées (même trait que le dessin à la souris) ; null efface.
  previewZone(poly, fit = false) {
    if (this.draw) return;
    this.drawGroup.clearLayers();
    if (!poly) return;
    const pts = poly.map((p) => ll(...p));
    const r = { renderer: this.vector, interactive: false };
    L.polygon(pts, { ...r, color: "#ffd24d", weight: 2, dashArray: "6 5", fillColor: "#ffd24d", fillOpacity: 0.08 }).addTo(this.drawGroup);
    for (const p of pts) L.circleMarker(p, { ...r, radius: 4, color: "#ffd24d", weight: 2, fillColor: "#0b1214", fillOpacity: 1 }).addTo(this.drawGroup);
    if (fit) this.map.flyToBounds(L.latLngBounds(pts), { ...this._pad(), duration: 0.6 });
  }

  // Aperçu de la zone dessinée : mailles et trajectoire, avant l'envoi.
  showPreview(poly, step, angle, cells, path) {
    this.drawGroup.clearLayers();
    const r = { renderer: this.vector, interactive: false };
    L.polygon(poly.map((p) => ll(...p)), { ...r, color: "#ffd24d", weight: 2.4, fillOpacity: 0.05, fillColor: "#ffd24d" }).addTo(this.drawGroup);
    for (const c of cells || []) {
      L.polygon(cellCorners(c, step, angle).map((p) => ll(...p)), { ...r, color: "#ffd24d", weight: 0.6, opacity: 0.5, fill: false }).addTo(this.drawGroup);
    }
    if (path?.length) {
      L.polyline(path.map((p) => ll(...p)), { ...r, color: "#fff", weight: 1.8, opacity: 0.9, dashArray: "8 6" }).addTo(this.drawGroup);
      L.circleMarker(ll(...path[0]), { ...r, radius: 5, color: "#fff", weight: 2, fillColor: "#57d98a", fillOpacity: 1 }).addTo(this.drawGroup);
    }
  }

  // Alertes feu (simulation sim/) : cercle d'imprécision de la position, plein une fois confirmées.
  _drawIncidents(tele) {
    const seen = new Set();
    for (const i of tele.incidents || []) {
      const col = INC_COLOR[i.status];
      if (!col) continue;
      seen.add(i.id);
      const pos = ll(i.x, i.z);
      const radius = Math.max(40, i.precision);
      const key = `${i.status}|${!!i.confirmed}`;
      const label = `${i.id} · ${INC_LABEL[i.status]}`;
      let m = this.incMarks.get(i.id);
      if (!m) {
        m = {
          circle: L.circle(pos, { renderer: this.vector, radius, weight: 1.5, interactive: false }).addTo(this.goals),
          tip: L.tooltip({ permanent: true, direction: "top", className: "place-label inc-label", interactive: false })
            .setLatLng(pos).setContent(label).addTo(this.goals),
          key: "", label,
        };
        this.incMarks.set(i.id, m);
      } else {
        m.circle.setLatLng(pos);
        if (m.circle.getRadius() !== radius) m.circle.setRadius(radius);
        m.tip.setLatLng(pos);
        if (m.label !== label) { m.tip.setContent(label); m.label = label; }
      }
      if (m.key !== key) {
        m.circle.setStyle({ color: col, dashArray: i.confirmed ? null : "6 5", fillColor: col, fillOpacity: i.confirmed ? 0.08 : 0.04 });
        m.key = key;
      }
    }
    for (const [id, m] of this.incMarks) {
      if (!seen.has(id)) { this.goals.removeLayer(m.circle); this.goals.removeLayer(m.tip); this.incMarks.delete(id); }
    }
  }

  _animate(now) {
    const T = this.clock.now(now);
    for (const m of this.markers.values()) {
      const p = m.track.at(T);
      if (p && (!m.shown || p[0] !== m.shown[0] || p[1] !== m.shown[1])) {
        m.marker.setLatLng(ll(p[0], p[1]));
        m.shown = p;
      }
    }
    if (!this.trailsDrawn || now - this.trailsDrawn > 120) {   // ≈ 8 fois par seconde : fluide sans surcharger le canvas
      this.trailsDrawn = now;
      if (this.map.hasLayer(this.trailsGroup)) this._drawTrails(T);
    }
    if (this.fireDirty && this.fireLayer && (!this.fireDrawn || now - this.fireDrawn > 250)) {
      this.fireDrawn = now;
      this._drawFire();
    }
    requestAnimationFrame((t) => this._animate(t));
  }

  select(id) {
    this.selected = id;
    for (const [uid, m] of this.markers) { m.marker.getElement()?.classList.toggle("sel", uid === id); m.cls = ""; }
    for (const [vid, m] of this.casMarkers) m.marker.getElement()?.classList.toggle("sel", vid === id);
  }

  unitPos(id) {
    const m = this.markers.get(id);
    return m ? m.track.last() : null;
  }

  setPicking(on) {
    this.picking = on;
  }

  focus(x, z) {
    this.reveal(x, z, Math.max(this.map.getZoom(), this.geo ? 15 : 0.5));
    const c = L.circleMarker(ll(x, z), { radius: 6, color: "#e8b44a", weight: 2, fill: false, interactive: false }).addTo(this.map);
    let r = 6;
    const grow = setInterval(() => {
      r += 2;
      c.setRadius(r);
      c.setStyle({ opacity: Math.max(0, 1 - r / 40) });
      if (r > 40) { clearInterval(grow); c.remove(); }
    }, 30);
  }
}
