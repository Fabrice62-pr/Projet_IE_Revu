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
const OVERLAY_DEFAULT = { [LABELS]: false, [ESRI_ROADS]: false };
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
    this.units = L.layerGroup().addTo(this.map);
    this.layersControl = null;
    this.geoLayers = [];
    this._resetDynamic();
    this.map.on("click", (e) => { if (this.picking) this.onPick(...toXZ(e.latlng)); });
    this.map.on("mousemove", (e) => this.onMove(...toXZ(e.latlng), e.latlng));
    // fond retenu seulement quand l'opérateur le choisit dans le sélecteur (Leaflet signale aussi les ajouts du code)
    this.map.on("baselayerchange", (e) => { if (this.layersControl?._handlingClick) { this.geoBaseName = e.name; saveBase(e.name); } });
    this.map.on("overlayadd", (e) => saveOverlay(e.name, true));
    this.map.on("overlayremove", (e) => saveOverlay(e.name, false));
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
  }

  get geo() { return this.mode === "geo"; }

  // ------------------------------------------------------------- fond de carte
  setMap(seed, meta, imageUrl) {
    const gm = meta.geo;
    PROJ = gm ? { lat0: gm.lat0, lon0: gm.lon0, mlat: gm.m_par_deg_lat, mlon: gm.m_par_deg_lon } : null;
    const mode = gm ? "geo" : "plan";
    document.body.classList.toggle("geo", !!gm);
    if (mode !== this.mode) this._createMap(mode);
    for (const g of [this.base, this.goals, this.units, this.people, this.casualties, this.trailsGroup]) g.clearLayers();
    this._resetDynamic();
    // le sélecteur de calques d'abord : retirer ensuite les calques n'efface pas les choix enregistrés
    if (this.layersControl) { this.layersControl.remove(); this.layersControl = null; }
    for (const l of this.geoLayers) l.remove();
    this.geoLayers = [];
    const [x0, z0, x1, z1] = meta.bounds;
    const bounds = L.latLngBounds(ll(x0, z1), ll(x1, z0));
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
    if (c.ombrage) overlays["Ombrage du relief"] = L.imageOverlay(c.ombrage, bounds, { opacity: 0.5, interactive: false });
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
    const group = { units: this.units, people: this.people, goals: this.goals, fire: this.fireLayer, casualties: this.casualties, trails: this.trailsGroup }[name];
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
          if (this.picking) this.onPick(...toXZ(marker.getLatLng()));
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
          drawn: 0,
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

  _drawTrails(T) {
    for (const [id, tr] of this.trails) {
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

  // Liaisons radio LoRa actives (simulation sim/) : station sol -> drones, relais -> drones.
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
      for (const [a, b, q] of r.links) {
        const pa = pos(a), pb = pos(b);
        if (!pa || !pb) continue;
        const key = `${a}|${b}`;
        seen.add(key);
        const pts = [ll(...pa), ll(...pb)];
        const op = Math.round((0.25 + 0.5 * q) * 20) / 20;
        const line = this.radioLines.get(key);
        if (!line) {
          this.radioLines.set(key, L.polyline(pts, {
            renderer: this.vector, color: "#7fd18b", weight: 1, opacity: op, dashArray: "1 5", interactive: false,
          }).addTo(this.goals));
        } else {
          line.setLatLngs(pts);
          if (line.options.opacity !== op) line.setStyle({ opacity: op });
        }
      }
    }
    for (const [k, line] of this.radioLines) if (!seen.has(k)) { this.goals.removeLayer(line); this.radioLines.delete(k); }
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
