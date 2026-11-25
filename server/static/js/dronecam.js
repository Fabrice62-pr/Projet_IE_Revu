// Caméras 3D attachées à un drone, communes au dashboard 2D et à la vue 3D :
//  - TPV (troisième personne) : poursuite derrière et au-dessus du drone, qui reste visible ;
//  - FPV (première personne) : ce que voit la caméra du drone, nacelle inclinée comme dans la simulation.
// Fond : maillage photoréaliste de Google (clé lue par le serveur dans .env). Chaque caméra est une petite
// vue CesiumJS ; un « flux » (DroneFeed) partagé reçoit la télémétrie et rejoue les positions sur l'horloge
// de la simulation, comme la carte 2D (playback.js).

/* global Cesium */

import { SimClock, Track } from "./playback.js";

const CESIUM_URL = "https://cdn.jsdelivr.net/npm/cesium@1.123.0/Build/Cesium/";
const PARKED = new Set(["IDLE", "SWAP", "CHARGING", "STARTING", "TRANSPORT", "RELAY_LANDED"]);
const ROLE_COLOR = { sentinelle: "#a98bf5", eclaireur: "#44c2d8", relais: "#7fd18b", largueur: "#ff9b4a" };
// distance de poursuite par défaut selon la taille du drone (aile de 1,5 m, quadricoptères de 45 cm…)
export const CHASE_RANGE = { sentinelle: 11, eclaireur: 5, relais: 5, largueur: 7 };
const GIMBAL = { avant: -8, oblique: -35, verticale: -89 };   // inclinaison de la nacelle (degrés)
const H_GUESS = 50;   // écart maillage Google / relief de la simulation à Ifrane (géoïde + couvert), avant mesure

// Chargement de CesiumJS à la demande (le dashboard 2D ne le charge que si une caméra 3D est ouverte).
let cesiumP = null;
export function loadCesium() {
  if (globalThis.Cesium) return Promise.resolve(globalThis.Cesium);
  if (!cesiumP) {
    cesiumP = new Promise((resolve, reject) => {
      globalThis.CESIUM_BASE_URL = CESIUM_URL;
      const css = document.createElement("link");
      css.rel = "stylesheet";
      css.href = `${CESIUM_URL}Widgets/widgets.css`;
      document.head.appendChild(css);
      const s = document.createElement("script");
      s.src = `${CESIUM_URL}Cesium.js`;
      s.onload = () => resolve(globalThis.Cesium);
      s.onerror = () => { cesiumP = null; reject(new Error("CesiumJS injoignable")); };
      document.head.appendChild(s);
    });
  }
  return cesiumP;
}

// Cesium limite à 18 les requêtes simultanées vers un même serveur, pour toutes les vues 3D de la page : avec la
// vue principale et deux caméras drone, la dernière ouverte n'obtenait aucune tuile. Les serveurs de Google
// (HTTP/2) acceptent bien davantage.
export function tuneRequests() {
  const R = Cesium.RequestScheduler;
  R.maximumRequests = Math.max(R.maximumRequests, 120);
  R.requestsByServer["tile.googleapis.com:443"] = 60;
}

let keyP = null;
const googleKey = () => (keyP ||= fetch("/api/config").then((r) => r.json()).then((c) => c.google_maps_key || null).catch(() => null));
let groundP = null;   // table des hauteurs approchées, nécessaire aux objets plaqués au sol (feu)
const groundReady = () => (groundP ||= Cesium.GroundPrimitive.initializeTerrainHeights().catch(() => {}));

// ------------------------------------------------------------------ flux partagé
export class DroneFeed {
  constructor() {
    this.clock = new SimClock();
    this.drones = new Map();       // id -> {id, track, trail: [[x, y, z]…], data}
    this.proj = null;
    this.meta = null;
    this.hOff = H_GUESS;
    this.fixedHOff = false;
    this.samples = [];
    this.tele = null;
    this.cams = new Set();
    this.fireSource = null;        // () => {src, grid, on} : cellules du feu à afficher (état 2 en feu, 3 brûlé)
  }

  get geo() { return this.proj !== null; }

  setGeo(geo, meta) {
    this.meta = meta;
    this.proj = geo ? { lat0: geo.lat0, lon0: geo.lon0, mlat: geo.m_par_deg_lat, mlon: geo.m_par_deg_lon } : null;
  }

  // Écart déjà mesuré ailleurs (vue 3D principale) : les caméras l'utilisent tel quel.
  setHOff(v) {
    if (v == null) return;
    this.hOff = v;
    this.fixedHOff = true;
  }

  push(tele) {
    this.tele = tele;
    this.clock.push(tele.t, tele.sim);
    const T = this.clock.latest ?? 0;
    const seen = new Set();
    for (const u of tele.units || []) {
      if (u.kind !== "drone") continue;
      seen.add(u.id);
      let d = this.drones.get(u.id);
      if (!d) { d = { id: u.id, track: new Track(3), trail: [], data: u }; this.drones.set(u.id, d); }
      d.track.push(T, [u.x, u.y, u.z, u.heading || 0]);
      d.data = u;
      if (PARKED.has(u.state)) d.trail.length = 0;
      else {
        const l = d.trail[d.trail.length - 1];
        if (!l || Math.hypot(u.x - l[0], u.y - l[1], u.z - l[2]) > 12) {
          d.trail.push([u.x, u.y, u.z]);
          if (d.trail.length > 300) d.trail.shift();
        }
      }
    }
    for (const id of [...this.drones.keys()]) if (!seen.has(id)) this.drones.delete(id);
    for (const c of this.cams) c._sync();
  }

  latlon(x, z) { const p = this.proj; return [p.lat0 - z / p.mlat, p.lon0 + x / p.mlon]; }
  cart(x, y, z) { const [lat, lon] = this.latlon(x, z); return Cesium.Cartesian3.fromDegrees(lon, lat, y + this.hOff); }
  state(d) { return d.track.at(this.clock.now()) || [d.data.x, d.data.y, d.data.z, d.data.heading || 0]; }
  pos(d) { const s = this.state(d); return this.cart(s[0], s[1], s[2]); }
}

// ------------------------------------------------------------------ une caméra
export class DroneCam {
  constructor(el, feed, { mode = "tpv" } = {}) {
    this.el = el;
    this.feed = feed;
    this.mode = mode;
    this.id = null;
    this.range = 8;
    this.hdg = null;
    this.active = false;
    this.ents = new Map();
    this.fire = { cur: null, next: null, want: undefined, key: null };
    feed.cams.add(this);
    this.ready = this._init().catch((err) => { console.warn("caméra 3D", err); this._message("Vue 3D indisponible"); });
  }

  async _init() {
    await loadCesium();
    tuneRequests();
    const key = await googleKey();
    const v = new Cesium.Viewer(this.el, {
      baseLayer: false, baseLayerPicker: false, geocoder: false, homeButton: false, sceneModePicker: false,
      navigationHelpButton: false, animation: false, timeline: false, fullscreenButton: false, infoBox: false,
      selectionIndicator: false, shouldAnimate: false, msaaSamples: 2, useDefaultRenderLoop: this.active,
    });
    this.viewer = v;
    if (this.fps) v.targetFrameRate = this.fps;
    const sc = v.scene;
    sc.screenSpaceCameraController.enableInputs = false;
    sc.globe.show = false;
    sc.fog.enabled = true;
    sc.postProcessStages.fxaa.enabled = true;
    v.camera.frustum.fov = Cesium.Math.toRadians(this.mode === "fpv" ? 72 : 60);
    if (!key) { this._message("Clé Google absente (.env) : vue 3D indisponible"); return; }
    Cesium.GoogleMaps.defaultApiKey = key;
    // caméra toujours en mouvement (elle suit le drone) : Cesium ne doit pas attendre qu'elle s'arrête pour charger
    // les tuiles fines (requêtes annulées « en mouvement », tuiles périphériques différées), sinon l'image reste floue
    this.tileset = sc.primitives.add(await Cesium.createGooglePhotorealistic3DTileset(undefined, {
      maximumScreenSpaceError: 8, cullRequestsWhileMoving: false, foveatedScreenSpaceError: false }));
    this.smoke = sc.primitives.add(new Cesium.BillboardCollection({ scene: sc }));
    this.trailEnt = v.entities.add({ polyline: { width: 3,
      positions: new Cesium.CallbackProperty(() => this._trail(), false),
      material: new Cesium.ColorMaterialProperty(new Cesium.CallbackProperty(() => this._color().withAlpha(0.92), false)) } });
    sc.preRender.addEventListener(() => this._camera());
    this.el.addEventListener("wheel", (e) => {
      if (this.mode !== "tpv") return;
      e.preventDefault();
      this.range = Math.min(400, Math.max(3, this.range * (e.deltaY > 0 ? 1.12 : 1 / 1.12)));
    }, { passive: false });
    this._sync();
    this._timer = setInterval(() => { if (this.active) { this._drawFire(); this._calibrate(); } }, 2500);
  }

  _message(text) {
    let m = this.el.querySelector(".dcam-msg");
    if (!m) { m = document.createElement("div"); m.className = "dcam-msg"; this.el.appendChild(m); }
    m.textContent = text;
  }

  setDrone(id) {
    if (id === this.id) return;
    this.id = id;
    this.range = CHASE_RANGE[this.feed.drones.get(id)?.data.role] ?? 8;
    this.hdg = null;
    this.fire.key = null;
    if (this.active) this._drawFire();
  }

  setMode(mode) {
    this.mode = mode;
    if (this.viewer) this.viewer.camera.frustum.fov = Cesium.Math.toRadians(mode === "fpv" ? 72 : 60);
  }

  setActive(on) {
    this.active = on;
    if (this.viewer) this.viewer.useDefaultRenderLoop = on;
    if (on) { this.fire.key = null; this._drawFire(); }
  }

  // cadence d'affichage (images/s) : une vignette n'a pas besoin de la fluidité de la grande vue
  setFps(fps) {
    this.fps = fps;
    if (this.viewer) this.viewer.targetFrameRate = fps;
  }

  // modèles 3D des drones (mêmes fichiers que la vue 3D), positions rejouées sur l'horloge du flux
  _sync() {
    const v = this.viewer;
    if (!v || !this.tileset) return;
    for (const d of this.feed.drones.values()) {
      if (this.ents.has(d.id)) continue;
      const parked = () => PARKED.has(d.data.state);
      const scale = (vis) => new Cesium.NodeTransformationProperty({ scale: new Cesium.CallbackProperty(() =>
        (vis() ? new Cesium.Cartesian3(1, 1, 1) : new Cesium.Cartesian3(1e-3, 1e-3, 1e-3)), false) });
      this.ents.set(d.id, v.entities.add({
        position: new Cesium.CallbackProperty(() => this.feed.pos(d), false),
        orientation: new Cesium.CallbackProperty(() => {
          const s = this.feed.state(d);
          return Cesium.Transforms.headingPitchRollQuaternion(this.feed.cart(s[0], s[1], s[2]),
            new Cesium.HeadingPitchRoll(Cesium.Math.toRadians(s[3]), 0, 0));
        }, false),
        model: { uri: `/static/models/${d.data.role}.glb`, minimumPixelSize: 22, maximumScale: 4000,
          nodeTransformations: { blades: scale(parked), blur: scale(() => !parked()) },
          // en FPV, le drone porteur de la caméra n'est pas dessiné (la caméra est dedans) ; les drones à moins de
          // 5 m du drone observé non plus (à la base, posés côte à côte, ils boucheraient toute l'image)
          show: new Cesium.CallbackProperty(() => (this.id === d.id ? this.mode !== "fpv" : !this._near(d)), false) },
      }));
    }
    for (const [id, e] of this.ents) if (!this.feed.drones.has(id)) { v.entities.remove(e); this.ents.delete(id); }
  }

  _near(d) {
    const t = this.feed.drones.get(this.id);
    if (!t) return false;
    const a = this.feed.state(d), b = this.feed.state(t);
    return Math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2]) < 5;
  }

  _color() { return Cesium.Color.fromCssColorString(ROLE_COLOR[this.feed.drones.get(this.id)?.data.role] || "#ffffff"); }

  _trail() {
    const d = this.feed.drones.get(this.id);
    if (!d || !d.trail.length) return [];
    const key = `${d.id}|${d.trail.length}|${d.trail[0][0]}|${this.feed.hOff}`;
    if (key !== this._trailKey) { this._trailKey = key; this._trailPts = d.trail.map((p) => this.feed.cart(...p)); }
    return [...this._trailPts, this.feed.pos(d)];
  }

  _camera() {
    const d = this.feed.drones.get(this.id);
    if (!this.active || !d || !this.feed.geo) return;
    const cam = this.viewer.camera;
    const s = this.feed.state(d);
    const p = this.feed.cart(s[0], s[1], s[2]);
    const bearing = Cesium.Math.toRadians(90 + s[3]);   // cap simulation : 0 = Est, sens horaire ; caméra : 0 = Nord
    if (this.hdg == null) this.hdg = bearing;
    else this.hdg += Cesium.Math.negativePiToPi(bearing - this.hdg) * 0.06;   // virages lissés
    if (this.mode === "tpv") {
      cam.lookAt(p, new Cesium.HeadingPitchRange(this.hdg, Cesium.Math.toRadians(-16), this.range));
    } else {
      const pitch = GIMBAL[this.feed.tele?.video?.cams?.[d.id]?.pitch] ?? -30;
      cam.lookAtTransform(Cesium.Matrix4.IDENTITY);
      cam.setView({ destination: p, orientation: { heading: this.hdg, pitch: Cesium.Math.toRadians(pitch), roll: 0 } });
    }
  }

  // Écart maillage / relief : hauteur du maillage autour du drone (le point le plus bas, hors arbres) moins
  // l'altitude du sol sous le drone (altitude - hauteur sol, données de la simulation). Médiane de 7 mesures.
  async _calibrate() {
    const f = this.feed;
    if (f.fixedHOff || f.samples.length >= 7 || this._calBusy || !this.tileset) return;
    const u = f.drones.get(this.id)?.data;
    if (!u || u.alt == null || !f.geo) return;
    this._calBusy = true;
    try {
      const cartos = [[0, 0], [20, 0], [-20, 0], [0, 20], [0, -20]].map(([dx, dz]) => {
        const [lat, lon] = f.latlon(u.x + dx, u.z + dz);
        return Cesium.Cartographic.fromDegrees(lon, lat);
      });
      const res = await this.viewer.scene.sampleHeightMostDetailed(cartos, [...this.ents.values(), this.trailEnt]);
      const hs = res.map((c) => c?.height).filter(Number.isFinite);
      if (hs.length >= 3) {
        const off = Math.min(...hs) - (u.y - u.alt);
        if (Math.abs(off - H_GUESS) < 60 && !f.fixedHOff) {
          f.samples.push(off);
          const sorted = [...f.samples].sort((a, b) => a - b);
          f.hOff = Math.round(sorted[Math.floor(sorted.length / 2)] * 10) / 10;
        }
      }
    } catch { /* nouvel essai au prochain passage */ } finally { this._calBusy = false; }
  }

  // Feu plaqué sur le maillage (bandes de cellules de même état) et panaches de fumée, reconstruits
  // seulement quand le feu change. La nouvelle primitive remplace l'ancienne une fois prête.
  async _drawFire() {
    const v = this.viewer;
    const fs = this.feed.fireSource?.();
    if (!v || !this.tileset || !this.feed.geo) return;
    const sc = v.scene, slot = this.fire;
    if (!fs || !fs.on || !fs.src || !fs.grid) { this._clearFire(); return; }
    const { src, grid: g } = fs;
    let key = 0;
    for (let i = 0; i < src.length; i++) if (src[i] === 2 || src[i] === 3) key = (key * 31 + i * src[i]) | 0;
    if (key === slot.key) return;
    slot.key = key;
    await groundReady();
    if (slot.next) { slot.want = true; return; }
    const [ox, oz] = g.origin;
    const col = { 2: Cesium.Color.fromCssColorString("#ff6a1c").withAlpha(0.7), 3: Cesium.Color.fromCssColorString("#1e140f").withAlpha(0.72) };
    const inst = [], clusters = new Map();
    for (let r = 0; r < g.h; r++) {
      const row = r * g.w;
      for (let c = 0; c < g.w;) {
        const s = src[row + c];
        if (!col[s]) { c++; continue; }
        let e = c;
        while (e + 1 < g.w && src[row + e + 1] === s) e++;
        const [n, w] = this.feed.latlon(ox + c * g.cell, oz + r * g.cell);
        const [so, ea] = this.feed.latlon(ox + (e + 1) * g.cell, oz + (r + 1) * g.cell);
        inst.push(new Cesium.GeometryInstance({
          geometry: new Cesium.RectangleGeometry({ rectangle: Cesium.Rectangle.fromDegrees(w, so, ea, n) }),
          attributes: { color: Cesium.ColorGeometryInstanceAttribute.fromColor(col[s]) } }));
        if (s === 2) {
          const k = `${Math.floor(r / 20)}:${Math.floor(c / 20)}`;
          const cl = clusters.get(k) || { x: 0, z: 0, n: 0 };
          const len = e - c + 1;
          cl.x += (ox + ((c + e + 1) / 2) * g.cell) * len;
          cl.z += (oz + (r + 0.5) * g.cell) * len;
          cl.n += len;
          clusters.set(k, cl);
        }
        c = e + 1;
      }
    }
    this._smoke([...clusters.values()].map((c) => ({ x: c.x / c.n, z: c.z / c.n, n: c.n })));
    if (!inst.length) { this._clearFire(); return; }
    const prim = new Cesium.GroundPrimitive({ geometryInstances: inst, classificationType: Cesium.ClassificationType.BOTH,
      appearance: new Cesium.PerInstanceColorAppearance({ flat: true, translucent: true }) });
    slot.next = sc.primitives.add(prim);
    const off = sc.postRender.addEventListener(() => {
      if (slot.next !== prim) { off(); return; }
      if (!prim.ready) return;
      if (slot.cur) sc.primitives.remove(slot.cur);
      slot.cur = prim;
      slot.next = null;
      off();
      if (slot.want) { slot.want = undefined; slot.key = null; this._drawFire(); }
    });
  }

  _clearFire() {
    const sc = this.viewer.scene, slot = this.fire;
    for (const k of ["cur", "next"]) if (slot[k]) { sc.primitives.remove(slot[k]); slot[k] = null; }
    this.smoke?.removeAll();
  }

  // panaches : bouffées posées par rapport au sol (le maillage), qui montent et dérivent avec le vent
  _smoke(plumes) {
    const b = this.smoke;
    if (!b) return;
    b.removeAll();
    const w = this.feed.tele?.world || {};
    const a = Cesium.Math.toRadians(w.wind_dir_deg || 0);
    const drift = Math.min(1.5, (w.wind_speed || 0) / 10) * 0.8;
    const shade = w.is_night ? 0.35 : 0.78;
    for (const p of plumes.sort((u, v) => v.n - u.n).slice(0, 8)) {
      const H = Math.min(1500, 60 + 25 * Math.sqrt(p.n));
      for (let i = 0; i < 9; i++) {
        const f = (i + 0.5) / 9, h = H * f;
        const [lat, lon] = this.feed.latlon(p.x + Math.cos(a) * h * drift, p.z + Math.sin(a) * h * drift);
        const size = 30 + 0.55 * h;
        b.add({ position: Cesium.Cartesian3.fromDegrees(lon, lat, h), heightReference: Cesium.HeightReference.RELATIVE_TO_GROUND,
          image: SMOKE_IMG(), sizeInMeters: true, width: size, height: size,
          color: new Cesium.Color(shade, shade, shade * 0.98, 0.55 * (1 - 0.75 * f)) });
      }
    }
  }
}

let smokeImg = null;
function SMOKE_IMG() {
  if (smokeImg) return smokeImg;
  const c = document.createElement("canvas");
  c.width = c.height = 64;
  const g = c.getContext("2d");
  const grad = g.createRadialGradient(32, 32, 2, 32, 32, 31);
  grad.addColorStop(0, "rgba(255,255,255,0.95)");
  grad.addColorStop(0.55, "rgba(255,255,255,0.45)");
  grad.addColorStop(1, "rgba(255,255,255,0)");
  g.fillStyle = grad;
  g.fillRect(0, 0, 64, 64);
  return (smokeImg = c);
}
