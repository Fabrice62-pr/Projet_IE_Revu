// Carte 2D du poste de commandement (Leaflet). Repère de la simulation : x vers l'Est, z vers le Sud, en mètres.
// Deux modes, choisis par la carte reçue :
//  - « plan »  (monde procédural Godot) : CRS.Simple, lat = -z, lng = x ;
//  - « geo »   (monde réel, simulation sim/) : carte géographique ; la carte fournit meta.geo
//    (origine lat0/lon0, mètres par degré) et lat = lat0 - z / m_lat, lng = lon0 + x / m_lon.

/* global L */

let PROJ = null;   // null en mode plan
export const ll = (x, z) => (PROJ ? L.latLng(PROJ.lat0 - z / PROJ.mlat, PROJ.lon0 + x / PROJ.mlon) : L.latLng(-z, x));
export const toXZ = (latlng) => (PROJ
  ? [(latlng.lng - PROJ.lon0) * PROJ.mlon, (PROJ.lat0 - latlng.lat) * PROJ.mlat]
  : [latlng.lng, -latlng.lat]);
export const isGeo = () => PROJ !== null;

const GEO_TILES = {
  "Topographique (OpenTopoMap)": ["https://{s}.tile.opentopomap.org/{z}/{x}/{y}.png",
    { maxZoom: 17, subdomains: "abc", attribution: '© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>, SRTM · style © <a href="https://opentopomap.org">OpenTopoMap</a> (CC-BY-SA)' }],
  "Satellite (Esri)": ["https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
    { maxZoom: 18, attribution: "Imagerie © Esri, Maxar, Earthstar Geographics" }],
  "Plan (OpenStreetMap)": ["https://tile.openstreetmap.org/{z}/{x}/{y}.png",
    { maxZoom: 19, attribution: '© <a href="https://www.openstreetmap.org/copyright">contributeurs OpenStreetMap</a>' }],
};
const RELIEF_BASE = "Relief (hors ligne)";
const ROAD_STYLE = {
  principale: { color: "#e8b44a", weight: 3 }, secondaire: { color: "#d9cfa8", weight: 2.4 },
  tertiaire: { color: "#b9b39b", weight: 1.8 }, urbaine: { color: "#8f978f", weight: 1.1 },
  piste: { color: "#b48a55", weight: 1.3, dashArray: "5 4" }, sentier: { color: "#8b9894", weight: 0.9, dashArray: "1 4" },
};

export const COLORS = {
  action: "#44c2d8", surveillance: "#a98bf5", sentinelle: "#a98bf5", eclaireur: "#44c2d8", relais: "#7fd18b", largueur: "#ff9b4a", mobile_base: "#44c2d8", voiture: "#9aa3a7", fire_truck: "#ef5050", garde: "#4fb35d", police: "#4a8ff7",
  log_truck: "#c9944f", poacher_van: "#e04aa8", ambulance: "#f2f2f2",
  visiteur: "#d8d0bd", pompier: "#ef5050", policier: "#4a8ff7", bucheron: "#c9944f", braconnier: "#e04aa8",
  ambulancier: "#f2f2f2",
};
export const SEV_COLOR = { legere: "#e8c547", grave: "#ff8a3d", critique: "#ef4040" };
const CARE_STATUS = ["soins", "evacuation", "transport", "admis"];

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
    const ring = u.role === "surveillance" ? `<circle r="10" fill="none" stroke="${color}" stroke-width="1.3" opacity=".7"/>` : "";
    return `<svg width="24" height="24" viewBox="-12 -12 24 24">${ring}<path d="M9 0 L-6.5 -6.5 L-3 0 L-6.5 6.5 Z" fill="${color}" stroke="${dark}" stroke-width="1.2" stroke-linejoin="round"/></svg>`;
  }
  return `<svg width="22" height="22" viewBox="-11 -11 22 22"><rect x="-8" y="-4.5" width="16" height="9" rx="2" fill="${color}" stroke="${dark}" stroke-width="1.2"/><path d="M8.2 0 L3.5 -3 V3 Z" fill="${dark}"/></svg>`;
}

export class MapView {
  constructor(el, { onSelect, onPick, onMove }) {
    this.el = el;
    this.onSelect = onSelect;
    this.onPick = onPick;
    this.onMove = onMove;
    this.markers = new Map();                           // id -> {marker, from, to, t0, dur, data}
    this.casMarkers = new Map();                        // id victime -> {marker, area}
    this.parkLabels = [];
    this.view = "ops";
    this.selected = null;
    this.picking = false;
    this.lastTele = 0;
    this.geoLayers = [];                                // fonds et calques du mode géographique
    this.geoBaseName = RELIEF_BASE;
    this._createMap("plan");
    requestAnimationFrame((t) => this._animate(t));
  }

  // Carte Leaflet du mode demandé (le repère ne peut pas changer sur une carte existante).
  _createMap(mode) {
    if (this.map) this.map.remove();
    this.mode = mode;
    const geo = mode === "geo";
    this.map = L.map(this.el, geo
      ? { zoomSnap: 0.25, zoomDelta: 0.5, minZoom: 10, maxZoom: 18, zoomControl: false }
      : { crs: L.CRS.Simple, minZoom: -2, maxZoom: 3, zoomSnap: 0.1, zoomDelta: 0.5, attributionControl: false, zoomControl: false });
    if (geo) this.map.attributionControl.setPrefix(false);
    L.control.zoom({ position: "topright", zoomInTitle: "Zoom avant", zoomOutTitle: "Zoom arrière" }).addTo(this.map);
    if (!geo) this.map.setView(ll(0, 0), -0.5);
    else L.control.scale({ imperial: false, position: "bottomleft" }).addTo(this.map);
    // fond hors ligne sous les calques, feu au-dessus des routes et sous les marqueurs
    this.map.createPane("relief").style.zIndex = 250;
    this.map.createPane("fire").style.zIndex = 450;
    this.map.getPane("fire").style.pointerEvents = "none";
    this.vector = L.canvas({ padding: 0.3 });
    this.base = L.layerGroup().addTo(this.map);        // fond raster + lieux
    this.fireLayer = null;
    this.goals = L.layerGroup().addTo(this.map);
    this.people = L.layerGroup().addTo(this.map);
    this.casualties = L.layerGroup().addTo(this.map);
    this.units = L.layerGroup().addTo(this.map);
    this.layersControl = null;
    this.geoLayers = [];
    this.markers.clear();
    this.casMarkers.clear();
    this.map.on("click", (e) => { if (this.picking) this.onPick(...toXZ(e.latlng)); });
    this.map.on("mousemove", (e) => this.onMove(...toXZ(e.latlng), e.latlng));
    this.map.on("baselayerchange", (e) => { this.geoBaseName = e.name; });
    for (const [name, on] of Object.entries(this.layerOn || {})) if (!on) this.setLayer(name, false);
  }

  get geo() { return this.mode === "geo"; }

  // ------------------------------------------------------------- fond de carte
  setMap(seed, meta, imageUrl) {
    const gm = meta.geo;
    PROJ = gm ? { lat0: gm.lat0, lon0: gm.lon0, mlat: gm.m_par_deg_lat, mlon: gm.m_par_deg_lon } : null;
    const mode = gm ? "geo" : "plan";
    document.body.classList.toggle("geo", !!gm);
    if (mode !== this.mode) this._createMap(mode);
    this.base.clearLayers();
    this.goals.clearLayers();
    this.units.clearLayers();
    this.people.clearLayers();
    this.casualties.clearLayers();
    this.markers.clear();
    this.casMarkers.clear();
    for (const l of this.geoLayers) l.remove();
    this.geoLayers = [];
    if (this.layersControl) { this.layersControl.remove(); this.layersControl = null; }
    const [x0, z0, x1, z1] = meta.bounds;
    const bounds = L.latLngBounds(ll(x0, z1), ll(x1, z0));
    const raster = L.imageOverlay(imageUrl, bounds, { className: "base-raster", pane: gm ? "relief" : "overlayPane" });
    if (gm) this._geoBase(gm, bounds, raster);
    else raster.addTo(this.base);
    this.map.setMaxBounds(bounds.pad(gm ? 0.5 : 0.25));

    for (const b of meta.blocks || []) {
      const [x, z, w, h, kind] = b;
      L.rectangle(L.latLngBounds(ll(x, z + h), ll(x + w, z)), {
        renderer: this.vector, stroke: false, fillColor: BLOCK_FILL[kind] || BLOCK_FILL.default, fillOpacity: 0.95, interactive: false,
      }).addTo(this.base);
    }
    for (const s of meta.segments || []) {
      const [ax, az, bx, bz, kind] = s;
      L.polyline([ll(ax, az), ll(bx, bz)], kind === "track"
        ? { renderer: this.vector, color: "#8a7656", weight: 1.6, opacity: 0.8, dashArray: "5 4", interactive: false }
        : { renderer: this.vector, color: "#9aa19c", weight: 3, opacity: 0.75, interactive: false }).addTo(this.base);
    }
    const fr = meta.forest_rect;
    if (fr) {
      L.rectangle(L.latLngBounds(ll(fr[0], fr[1] + fr[3]), ll(fr[0] + fr[2], fr[1])), {
        renderer: this.vector, color: "#3f6b45", weight: 1, dashArray: "2 6", fill: false, interactive: false,
      }).addTo(this.base);
    }
    this.parkLabels = [];
    for (const p of meta.places || []) this._place(p);

    // couche feu : une image d'un pixel par cellule de forêt
    const g = meta.fire_grid;
    this.fireGrid = g || null;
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
      if (this.fireLayer) this.fireLayer.remove();
      this.fireLayer = L.imageOverlay(this.fireCanvas.toDataURL(), fb, { className: "fire-layer", interactive: false, pane: "fire" });
      if (this.layerOn?.fire !== false) this.fireLayer.addTo(this.map);
      this.fireDirty = true;
    }
    // cadrage instantané : une animation laisserait un instant le fond et les marqueurs à deux échelles
    this.map.invalidateSize();
    this.map.fitBounds(bounds, { padding: [6, 6], animate: false });
  }

  // Mode géographique : fonds au choix (relief du paquet monde hors ligne, topographique, satellite,
  // plan OSM) et calques du paquet monde (ombrage, combustible, routes et pistes, eau, bâtiments).
  _geoBase(g, bounds, relief) {
    const bases = { [RELIEF_BASE]: relief };
    for (const [name, [url, opts]] of Object.entries(GEO_TILES)) bases[name] = L.tileLayer(url, opts);
    (bases[this.geoBaseName] || relief).addTo(this.map);

    const c = g.couches || {};
    const overlays = {};
    if (c.ombrage) overlays["Ombrage du relief"] = L.imageOverlay(c.ombrage, bounds, { opacity: 0.5, interactive: false });
    if (c.combustible) overlays["Combustible"] = L.imageOverlay(c.combustible, bounds, { opacity: 0.45, interactive: false });
    const roads = L.layerGroup();
    const water = L.layerGroup();
    const buildings = L.layerGroup();
    overlays["Routes et pistes"] = roads;
    overlays["Eau"] = water;
    overlays["Bâtiments"] = buildings;
    water.addTo(this.map);
    roads.addTo(this.map);
    const load = (url, group, style) => url && fetch(url).then((r) => r.json()).then((gj) => {
      // lignes et surfaces seulement (les nœuds OSM donneraient des marqueurs Leaflet par défaut)
      L.geoJSON(gj, { renderer: this.vector, interactive: false, style, filter: (f) => f.geometry.type !== "Point" }).addTo(group);
    }).catch((err) => console.warn("calque", url, err));
    load(c.routes, roads, (f) => ({ ...(ROAD_STYLE[f.properties.classe] || ROAD_STYLE.urbaine), opacity: 0.85 }));
    load(c.eau, water, (f) => (f.geometry.type.includes("Polygon")
      ? { color: "#4f9ec4", weight: 1, fillColor: "#2b6f94", fillOpacity: 0.75 }
      : { color: "#4f9ec4", weight: 1.1, opacity: 0.8 }));
    load(c.batiments, buildings, { color: "#c7c2b6", weight: 0.5, fillColor: "#a9a397", fillOpacity: 0.5 });

    this.geoLayers = [...Object.values(bases), ...Object.values(overlays)];
    this.layersControl = L.control.layers(bases, overlays, { position: "topright", collapsed: true }).addTo(this.map);
  }

  latlon(x, z) {
    const p = ll(x, z);
    return [p.lat, p.lng];
  }

  _place(p) {
    const label = (latlng, text) => L.tooltip({ permanent: true, direction: "center", className: "place-label", interactive: false })
      .setLatLng(latlng).setContent(text).addTo(this.base);
    const rect = (r) => L.latLngBounds(ll(r[0], r[1] + r[3]), ll(r[0] + r[2], r[1]));
    const style = {
      base: ["#44c2d8", 0.08], fire_station: ["#ef5050", 0.25], hospital: ["#f2f2f2", 0.18], police: ["#4a8ff7", 0.25],
      rangers: ["#4fb35d", 0.25], sawmill: ["#c9944f", 0.2], basin: ["#4aa8e8", 0], lake: ["#4aa8e8", 0],
      drone_post: ["#44c2d8", 0.5],
    }[p.kind] || ["#9aa19c", 0.1];
    const opts = { renderer: this.vector, color: style[0], weight: 1.4, fillColor: style[0], fillOpacity: style[1], interactive: false };
    if (p.kind === "park") {
      for (const z of p.zones) L.circle(ll(...z.center), { ...opts, color: "#6fbf73", weight: 1, dashArray: "3 3", fillOpacity: 0.06, fillColor: "#6fbf73", radius: z.radius }).addTo(this.base);
      const t = label(ll(p.center[0], p.center[1] - 60), p.name);
      this.parkLabels[p.index] = { tooltip: t, name: p.name };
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

  setParks(parks) {
    (parks || []).forEach((p, i) => {
      const l = this.parkLabels[i];
      if (l) l.tooltip.setContent(`${l.name} · ${p.visitors} visiteur${p.visitors > 1 ? "s" : ""}${p.evacuating ? " · ÉVACUATION" : ""}`);
    });
  }

  // ------------------------------------------------------------- couches
  setLayer(name, on) {
    this.layerOn = { ...(this.layerOn || {}), [name]: on };
    const group = { units: this.units, people: this.people, goals: this.goals, fire: this.fireLayer, casualties: this.casualties }[name];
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
    this.fireLayer.setUrl(this.fireCanvas.toDataURL());
    this.fireDirty = false;
  }

  // ------------------------------------------------------------- unités et personnes
  update(tele, fresh = true) {
    this.lastData = tele;
    const now = performance.now();
    const dur = fresh && this.lastTele ? Math.min(600, now - this.lastTele) : 0;
    if (fresh) this.lastTele = now;
    const truth = this.view === "truth";
    const seen = new Set();
    this.goals.clearLayers();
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
        m = { marker, from: [u.x, u.z], to: [u.x, u.z], t0: now, dur: 0 };
        this.markers.set(u.id, m);
      } else {
        m.from = this._pos(m, now);
        m.to = [u.x, u.z];
        m.t0 = now;
        m.dur = dur;
      }
      m.data = u;
      const el = m.marker.getElement();
      if (el) {
        const svg = el.querySelector("svg");
        if (svg) svg.style.setProperty("--rot", `${u.heading || 0}deg`);
        el.classList.toggle("sel", u.id === this.selected);
        el.classList.toggle("manual", !!u.manual);
        el.classList.toggle("ghost", !u.known);
        el.classList.toggle("nolink", u.link === false);
        // drones posés à la base : pas de nom (ils sont serrés), sauf celui sélectionné
        el.classList.toggle("parked", u.kind === "drone" && ["IDLE", "CHARGING", "STARTING", "SWAP"].includes(u.state));
      }
      if (u.goal && u.kind === "drone") {
        L.polyline([ll(u.x, u.z), ll(u.goal[0], u.goal[1])], {
          renderer: this.vector, color, weight: 1.2, opacity: 0.55, dashArray: "4 5", interactive: false,
        }).addTo(this.goals);
      }
    }
    for (const [id, m] of this.markers) {
      if (!seen.has(id)) { m.marker.remove(); this.markers.delete(id); }
    }
    this._drawRadio(tele);
    this._drawIncidents(tele, truth);

    this.people.clearLayers();
    for (const [x, z, kind, known] of tele.people || []) {
      if (!known && !truth) continue;
      L.circleMarker(ll(x, z), {
        renderer: this.vector, radius: kind === "visiteur" ? 2.2 : 2.8, stroke: !known, color: "#000", weight: 0.6,
        fillColor: COLORS[kind] || "#ccc", fillOpacity: known ? 0.95 : 0.6, interactive: false,
      }).addTo(this.people);
    }
    if (tele.parks) this.setParks(tele.parks);
    this._updateCasualties(tele.casualties || [], truth);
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
      } else if (!approx && m.area) { m.area.remove(); m.area = null; }
      if (m.area) m.area.setLatLng(ll(x, z));
    }
    for (const [id, m] of this.casMarkers) {
      if (!seen.has(id)) { m.marker.remove(); m.area?.remove(); this.casMarkers.delete(id); }
    }
  }

  // Liaisons radio LoRa actives (simulation sim/) : station sol -> drones, relais -> drones.
  _drawRadio(tele) {
    const r = tele.radio;
    if (!r || !r.links) return;
    const pos = (id) => {
      if (id === "PC") return r.station;
      const u = (tele.units || []).find((x) => x.id === id);
      return u ? [u.x, u.z] : null;
    };
    for (const [a, b, q] of r.links) {
      const pa = pos(a), pb = pos(b);
      if (!pa || !pb) continue;
      L.polyline([ll(...pa), ll(...pb)], {
        renderer: this.vector, color: "#7fd18b", weight: 1, opacity: 0.25 + 0.5 * q, dashArray: "1 5", interactive: false,
      }).addTo(this.goals);
    }
  }

  // Alertes feu (simulation sim/) : cercle d'imprécision de la position, plein une fois confirmées.
  _drawIncidents(tele, truth) {
    const COL = { signale: "#e8b44a", confirme: "#ff7a2a", attaque: "#ff7a2a", etabli: "#ef4040" };
    for (const i of tele.incidents || []) {
      const col = COL[i.status];
      if (!col) continue;
      L.circle(ll(i.x, i.z), {
        renderer: this.vector, radius: Math.max(40, i.precision), color: col, weight: 1.5,
        dashArray: i.confirmed ? null : "6 5", fillColor: col, fillOpacity: i.confirmed ? 0.08 : 0.04, interactive: false,
      }).addTo(this.goals);
      L.tooltip({ permanent: true, direction: "top", className: "place-label inc-label", interactive: false })
        .setLatLng(ll(i.x, i.z)).setContent(`${i.id} · ${{ signale: "alerte", confirme: "confirmé", attaque: "attaque", etabli: "établi" }[i.status]}`)
        .addTo(this.goals);
    }
  }

  _pos(m, now) {
    if (!m.dur) return m.to;
    const k = Math.min(1, (now - m.t0) / m.dur);
    return [m.from[0] + (m.to[0] - m.from[0]) * k, m.from[1] + (m.to[1] - m.from[1]) * k];
  }

  _animate(now) {
    for (const m of this.markers.values()) {
      if (m.dur && now - m.t0 <= m.dur + 20) m.marker.setLatLng(ll(...this._pos(m, now)));
    }
    if (this.fireDirty && this.fireLayer && (!this.fireDrawn || now - this.fireDrawn > 250)) {
      this.fireDrawn = now;
      this._drawFire();
    }
    requestAnimationFrame((t) => this._animate(t));
  }

  select(id) {
    this.selected = id;
    for (const [uid, m] of this.markers) m.marker.getElement()?.classList.toggle("sel", uid === id);
    for (const [vid, m] of this.casMarkers) m.marker.getElement()?.classList.toggle("sel", vid === id);
  }

  unitPos(id) {
    const m = this.markers.get(id);
    return m ? m.to : null;
  }

  setPicking(on) {
    this.picking = on;
  }

  focus(x, z) {
    this.map.flyTo(ll(x, z), Math.max(this.map.getZoom(), this.geo ? 15 : 0.5), { duration: 0.6 });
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
