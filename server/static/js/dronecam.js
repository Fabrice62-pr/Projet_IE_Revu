// Caméras 3D attachées à un drone ou à un moyen au sol, communes au dashboard 2D et à la vue 3D :
//  - TPV (troisième personne) : poursuite derrière et au-dessus de l'unité, qui reste visible ; quand elle observe ou
//    attaque un point, la caméra se place à l'opposé pour garder ce point dans l'image ;
//  - FPV (première personne) : drone, ce que voit sa caméra, visée (cap et inclinaison) de la simulation ; moyen au sol,
//    vue du conducteur, ou de l'équipe à pied quand elle a quitté le véhicule.
// Les caméras montrent la réalité (feu réel, même pas encore signalé au PC), comme une vraie caméra embarquée.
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
// caméras latérales fixes de la Sentinelle (data/drones/sentinelle.json) : Camera Module 3 Wide, 102° de champ,
// inclinées de 15° vers le bas, tournées de 90° à gauche ou à droite de la route
const SIDE_CAM = { fov: 102, pitch: -15 };
// moyens au sol : modèle 3D, distance de poursuite, hauteur des yeux, couleur
const GROUND = {
  fire_truck: { model: "fourgon", range: 17, eye: 2.4, color: "#ef5050" }, garde: { model: "garde", range: 12, eye: 1.6, color: "#4fb35d" },
  police: { model: "police", range: 12, eye: 1.6, color: "#4a8ff7" }, ambulance: { model: "ambulance", range: 14, eye: 1.9, color: "#f2f2f2" },
  mobile_base: { model: "base_avancee", range: 17, eye: 1.6, color: "#44c2d8" }, log_truck: { model: "grumier", range: 20, eye: 2.4, color: "#c9944f" },
  poacher_van: { model: "camionnette", range: 14, eye: 1.8, color: "#e04aa8" },
};
const groundKind = (u) => GROUND[u.kind === "patrol" ? (u.service || u.role) : u.kind];
const PERSON_MODEL = { pompier: "pompier", garde: "agent_garde", policier: "agent_police", ambulancier: "secouriste" };
const PEOPLE_M = 250, FLAME_M = 3500, FLAMES_MAX = 220;   // personnes et flammes dessinées autour de l'unité
export const modelUri = (u) => `/static/models/${u.kind === "drone" ? u.role : groundKind(u)?.model || "garde"}.glb`;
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
    this.units = new Map();        // id -> {id, ground, track, foot, trail: [[x, y, z]…], data} (drones et moyens au sol)
    this.dem = null;               // relief de la simulation (altitude du sol)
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
    if (geo) this._loadDem(geo.zone);
  }

  async _loadDem(zone) {
    try {
      const m = await fetch(`/api/world/${zone}/meta.json`).then((r) => r.json());
      const z = new Int16Array(await fetch(`/api/world/${zone}/render/dem.bin`).then((r) => r.arrayBuffer()));
      this.dem = { g: m.grille, z };
      for (const c of this.cams) c.fire.key = null;
    } catch (err) { console.warn("relief des caméras", err); }
  }

  // altitude du sol de la simulation (interpolation bilinéaire)
  ground(x, z) {
    if (!this.dem) return this.tele?.units?.[0] ? this.tele.units[0].y : 1600;
    const { g, z: d } = this.dem;
    const [lat, lon] = this.latlon(x, z);
    const fr = Math.min(Math.max((g.nord - lat) / g.dlat - 0.5, 0), g.lignes - 1.001);
    const fc = Math.min(Math.max((lon - g.ouest) / g.dlon - 0.5, 0), g.colonnes - 1.001);
    const r = Math.floor(fr), c = Math.floor(fc), tr = fr - r, tc = fc - c, W = g.colonnes;
    return (d[r * W + c] * (1 - tc) + d[r * W + c + 1] * tc) * (1 - tr) + (d[(r + 1) * W + c] * (1 - tc) + d[(r + 1) * W + c + 1] * tc) * tr;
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
      const ground = u.kind !== "drone";
      if (ground && (!groundKind(u) || !u.known)) continue;
      seen.add(u.id);
      let d = this.units.get(u.id);
      if (!d) { d = { id: u.id, ground, track: new Track(3), foot: null, trail: [], data: u }; this.units.set(u.id, d); }
      d.track.push(T, [u.x, u.y, u.z, u.heading || 0]);
      d.data = u;
      if (u.foot) { d.foot ||= new Track(); d.foot.push(T, [u.foot[0], u.foot[1]]); } else d.foot = null;
      if (ground) continue;
      if (PARKED.has(u.state)) d.trail.length = 0;
      else {
        const l = d.trail[d.trail.length - 1];
        if (!l || Math.hypot(u.x - l[0], u.y - l[1], u.z - l[2]) > 12) {
          d.trail.push([u.x, u.y, u.z]);
          if (d.trail.length > 300) d.trail.shift();
        }
      }
    }
    for (const id of [...this.units.keys()]) if (!seen.has(id)) this.units.delete(id);
    for (const c of this.cams) c._sync();
  }

  latlon(x, z) { const p = this.proj; return [p.lat0 - z / p.mlat, p.lon0 + x / p.mlon]; }
  cart(x, y, z, off = this.hOff) { const [lat, lon] = this.latlon(x, z); return Cesium.Cartesian3.fromDegrees(lon, lat, y + off); }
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
    this.people = [];              // personnages affichés (réservoir)
    this.off = null;               // moyen au sol : écart maillage / relief mesuré sous l'unité
    this.tilt = 0;                 // poursuite d'un moyen au sol : caméra relevée au-dessus des arbres
    this.side = 0;                 // FPV d'une caméra latérale fixe : -90 à gauche, +90 à droite de la route
    this.flames = [];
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
    v.camera.frustum.fov = Cesium.Math.toRadians(this._fov());
    if (!key) { this._message("Clé Google absente (.env) : vue 3D indisponible"); return; }
    Cesium.GoogleMaps.defaultApiKey = key;
    // caméra toujours en mouvement (elle suit le drone) : Cesium ne doit pas attendre qu'elle s'arrête pour charger
    // les tuiles fines (requêtes annulées « en mouvement », tuiles périphériques différées), sinon l'image reste floue
    this.tileset = sc.primitives.add(await Cesium.createGooglePhotorealistic3DTileset(undefined, {
      maximumScreenSpaceError: 8, cullRequestsWhileMoving: false, foveatedScreenSpaceError: false }));
    this.smoke = sc.primitives.add(new Cesium.BillboardCollection());
    this.flameSet = sc.primitives.add(new Cesium.BillboardCollection());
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
    this._slow = setInterval(() => { if (this.active) { this._measureGround(); this._drawPeople(); } }, 1000);
  }

  _message(text) {
    let m = this.el.querySelector(".dcam-msg");
    if (!m) { m = document.createElement("div"); m.className = "dcam-msg"; this.el.appendChild(m); }
    m.textContent = text;
  }

  setDrone(id) {
    if (id === this.id) return;
    this.id = id;
    const u = this.feed.units.get(id)?.data;
    this.boxPts = [];
    this.range = (u && (u.kind === "drone" ? CHASE_RANGE[u.role] : groundKind(u)?.range)) ?? 8;
    this.hdg = this.pit = null;
    this.off = null;
    this.tilt = 0;
    this.fire.key = null;
    if (this.active) this._drawFire();
  }

  _fov() { return this.mode === "fpv" ? (this.side ? SIDE_CAM.fov : 72) : 60; }

  setMode(mode) {
    this.mode = mode;
    if (this.viewer) this.viewer.camera.frustum.fov = Cesium.Math.toRadians(this._fov());
  }

  // FPV : caméra avant (0) ou caméra latérale fixe (-90 gauche, +90 droite)
  setSide(side) {
    if (side === this.side) return;
    this.side = side;
    this.hdg = this.pit = null;                     // la vue saute d'une caméra à l'autre, sans pivoter
    if (this.viewer) this.viewer.camera.frustum.fov = Cesium.Math.toRadians(this._fov());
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
    for (const d of this.feed.units.values()) {
      if (this.ents.has(d.id)) continue;
      if (d.ground) { this.ents.set(d.id, this._vehicle(d)); continue; }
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
    for (const [id, e] of this.ents) if (!this.feed.units.has(id)) { v.entities.remove(e); this.ents.delete(id); }
  }

  // écart de hauteur d'un objet au sol : celui mesuré sous l'unité suivie s'il en est proche, sinon l'écart moyen
  _offAt(x, z) {
    const t = this.feed.units.get(this.id);
    if (this.off == null || !t?.ground) return this.feed.hOff;
    const s = this.feed.state(t);
    return Math.hypot(s[0] - x, s[2] - z) < 400 ? this.off : this.feed.hOff;
  }

  _vehicle(d) {
    const f = this.feed;
    const pos = () => { const s = f.state(d); return f.cart(s[0], f.ground(s[0], s[2]), s[2], this._offAt(s[0], s[2])); };
    return this.viewer.entities.add({
      position: new Cesium.CallbackProperty(pos, false),
      orientation: new Cesium.CallbackProperty(() => Cesium.Transforms.headingPitchRollQuaternion(pos(),
        new Cesium.HeadingPitchRoll(Cesium.Math.toRadians(f.state(d)[3]), 0, 0)), false),
      model: { uri: modelUri(d.data), minimumPixelSize: 14, maximumScale: 60,
        // à la place du conducteur : ni son véhicule, ni celui garé contre lui
        show: new Cesium.CallbackProperty(() => this.mode !== "fpv" || !!this.feed.units.get(this.id)?.foot
          || !(this.id === d.id || this._near(d, 7, true)), false) },
    });
  }

  // Personnes proches de l'unité suivie (équipiers, visiteurs connus) : petits personnages à l'échelle
  _drawPeople() {
    const t = this.feed.units.get(this.id), v = this.viewer;
    if (!v || !this.tileset || !t || !this.feed.geo) return;
    const s = this.feed.state(t), eye = t.foot ? t.foot.last() : null;
    let n = 0;
    for (const [x, z, kind, known] of this.feed.tele?.people || []) {
      if (!known || kind === "voiture" || n >= 30) continue;
      if (Math.hypot(x - s[0], z - s[2]) > (t.foot ? 1800 : PEOPLE_M)) continue;
      if (this.mode === "fpv" && eye && Math.hypot(x - eye[0], z - eye[1]) < 1.5) continue;   // le porteur de la caméra
      let p = this.people[n];
      if (!p) {
        p = { pos: new Cesium.ConstantPositionProperty(), ent: null };
        p.ent = v.entities.add({ position: p.pos, model: { uri: "/static/models/civil.glb", minimumPixelSize: 8, maximumScale: 6 } });
        this.people.push(p);
      }
      const uri = `/static/models/${PERSON_MODEL[kind] || "civil"}.glb`;
      if (p.uri !== uri) { p.ent.model.uri = uri; p.uri = uri; }
      p.pos.setValue(this.feed.cart(x, this.feed.ground(x, z), z, this._offAt(s[0], s[2])));
      p.ent.show = true;
      n += 1;
    }
    for (let i = n; i < this.people.length; i++) this.people[i].ent.show = false;
  }

  // Moyen au sol : hauteur du maillage sous l'unité (le point le plus bas autour d'elle, pour passer sous les arbres
  // quand c'est possible) ; en poursuite, caméra relevée si elle se trouve dans le maillage (arbres, talus).
  _measureGround() {
    const t = this.feed.units.get(this.id), sc = this.viewer?.scene;
    if (!t?.ground || !this.tileset || !sc.sampleHeightSupported || !this.feed.geo) return;
    const [x, z] = this._groundXZ(t);
    // chaque mesure coûte un rendu : une seule caméra mesure (poursuite), l'autre reprend sa valeur
    if (this.mode === "fpv") {
      const o = [...this.feed.cams].find((c) => c !== this && c.active && c.id === this.id && c.off != null);
      if (o) { this.off = o.off; return; }
    }
    const skip = [...this.ents.values(), ...this.people.map((p) => p.ent), this.trailEnt];
    const at = (px, pz) => {
      const [lat, lon] = this.feed.latlon(px, pz);
      return sc.sampleHeight(Cesium.Cartographic.fromDegrees(lon, lat), skip);
    };
    const k = (this._probe = ((this._probe || 0) + 1) % 2);      // points alternés autour de l'unité
    const hs = (k ? [[0, 0], [5, 0], [-5, 0]] : [[0, 0], [0, 5], [0, -5]]).map(([dx, dz]) => at(x + dx, z + dz)).filter(Number.isFinite);
    if (hs.length) {
      const off = Math.min(...hs) - this.feed.ground(x, z);
      if (Math.abs(off - this.feed.hOff) < 60) this.off = this.off == null ? off : this.off + (off - this.off) * 0.5;
    }
    if (this.mode !== "tpv") return;
    const c = this.viewer.camera.positionCartographic;
    const top = sc.sampleHeight(c, skip);
    if (Number.isFinite(top) && c.height < top + 1.5) this.tilt = Math.min(62, this.tilt + 14);
    else if (!Number.isFinite(top) || c.height > top + 6) this.tilt = Math.max(0, this.tilt - 4);
  }

  _groundXZ(t) {
    if (t.foot) { const p = t.foot.at(this.feed.clock.now()); if (p) return p; }
    const s = this.feed.state(t);
    return [s[0], s[2]];
  }

  _near(d, dist = 5, ground = false) {
    const t = this.feed.units.get(this.id);
    if (!t || t.ground !== ground) return false;
    const a = this.feed.state(d), b = this.feed.state(t);
    return Math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2]) < dist;
  }

  _color() { return Cesium.Color.fromCssColorString(ROLE_COLOR[this.feed.units.get(this.id)?.data.role] || "#ffffff"); }

  _trail() {
    const d = this.feed.units.get(this.id);
    if (!d || !d.trail.length) return [];
    const key = `${d.id}|${d.trail.length}|${d.trail[0][0]}|${this.feed.hOff}`;
    if (key !== this._trailKey) { this._trailKey = key; this._trailPts = d.trail.map((p) => this.feed.cart(...p)); }
    return [...this._trailPts, this.feed.pos(d)];
  }

  _camera() {
    const d = this.feed.units.get(this.id);
    if (!this.active || !d || !this.feed.geo) return;
    this._flicker();
    if (d.ground) { this._groundCamera(d); return; }
    const u = d.data;
    const s = this.feed.state(d);
    const p = this.feed.cart(s[0], s[1], s[2]);
    const fpv = this.mode === "fpv";
    if (fpv && this.side) {                         // caméra latérale : fixée au fuselage, elle suit la route
      this._turn(s[3] + this.side, SIDE_CAM.pitch, 0.06);
      this._place(p, null);
      return;
    }
    // visée : point observé ou attaqué (suivi en continu) ; sinon visée de la caméra du drone (FPV) ou cap (TPV)
    const at = u.look ? this._aim(s[0], s[1], s[2], u.look) : null;
    const yaw = at ? at.yaw : fpv && u.cam_yaw != null ? u.cam_yaw : s[3];
    const pitch = fpv ? Math.max(-89, u.cam_pitch ?? -30) : at ? Math.max(-60, Math.min(-8, at.pitch + 7)) : -16;
    // caméra verticale d'un Largueur : visée propre ; les autres caméras d'observation visent le point
    this._turn(yaw, fpv && at && pitch > -80 ? Math.max(-89, at.pitch) : pitch, at ? 0.15 : 0.06);
    this._place(p, fpv ? null : this.range);
  }

  // Boîtes de la caméra thermique reportées sur la vue FPV. boxes : [{box: [x0, y0, x1, y1]}] dans l'image dont la pose
  // est « cam » ; le centre de la boîte est projeté sur le relief, ses coins à la même distance. Les points sont ancrés au
  // sol (la boîte reste sur le feu quand le drone bouge) ; screenBoxes() les replace dans l'image courante.
  setBoxes(cam, boxes) {
    this.boxPts = [];
    if (!cam || !this.feed.geo || !this.feed.dem) return;
    const rad = Math.PI / 180, yaw = cam.yaw * rad, p = cam.pitch * rad;
    const f = [Math.cos(yaw) * Math.cos(p), Math.sin(p), Math.sin(yaw) * Math.cos(p)];
    const r = [-Math.sin(yaw), 0, Math.cos(yaw)];
    const up = [-Math.cos(yaw) * Math.sin(p), Math.cos(p), -Math.sin(yaw) * Math.sin(p)];
    const dir = (u, v) => {
      const a = Math.tan((u - 0.5) * cam.fov[0] * rad), b = Math.tan((0.5 - v) * cam.fov[1] * rad);
      const d = [0, 1, 2].map((k) => f[k] + a * r[k] + b * up[k]);
      const n = Math.hypot(...d);
      return d.map((x) => x / n);
    };
    for (const b of boxes) {
      const [x0, y0, x1, y1] = b.box, c = dir((x0 + x1) / 2, (y0 + y1) / 2);
      let t = 0;
      while (t < 4500 && cam.y + c[1] * t > this.feed.ground(cam.x + c[0] * t, cam.z + c[2] * t)) t += 10;
      if (t >= 4500) continue;                         // rayon qui ne touche pas le sol
      const pts = [[x0, y0], [x1, y0], [x1, y1], [x0, y1]].map(([u, v]) => {
        const d = dir(u, v);
        return [cam.x + d[0] * t, cam.y + d[1] * t, cam.z + d[2] * t];
      });
      this.boxPts.push({ ...b, pts });
    }
  }

  // Boîtes en pixels de la vue : [{…, x, y, w, h}] ; celles qui sortent du champ ou passent derrière la caméra sont omises.
  screenBoxes() {
    const sc = this.viewer?.scene;
    if (!sc || this.mode !== "fpv" || !this.boxPts?.length) return [];
    const W = this.el.clientWidth, H = this.el.clientHeight, out = [];
    const cp = sc.camera.positionWC, cd = sc.camera.directionWC;
    for (const b of this.boxPts) {
      const px = [];
      for (const q of b.pts) {
        const c = this.feed.cart(q[0], q[1], q[2]);
        if (Cesium.Cartesian3.dot(Cesium.Cartesian3.subtract(c, cp, new Cesium.Cartesian3()), cd) < 1) break;
        const w = Cesium.SceneTransforms.worldToWindowCoordinates(sc, c);
        if (!w) break;
        px.push(w);
      }
      if (px.length < 4) continue;
      const x0 = Math.min(...px.map((w) => w.x)), x1 = Math.max(...px.map((w) => w.x));
      const y0 = Math.min(...px.map((w) => w.y)), y1 = Math.max(...px.map((w) => w.y));
      if (x1 < 0 || y1 < 0 || x0 > W || y0 > H) continue;
      out.push({ ...b, x: x0, y: y0, w: x1 - x0, h: y1 - y0 });
    }
    return out;
  }

  // Cap et inclinaison (degrés) du point (x, y, z) vers un point du sol.
  _aim(x, y, z, look) {
    const dx = look[0] - x, dz = look[1] - z, dist = Math.hypot(dx, dz);
    if (dist < 3) return { yaw: this.feed.state(this.feed.units.get(this.id))[3], pitch: -80, dist };
    return { yaw: (Math.atan2(dz, dx) * 180) / Math.PI, pitch: (-Math.atan2(y - this.feed.ground(look[0], look[1]), dist) * 180) / Math.PI, dist };
  }

  // cap simulation : 0 = Est, sens horaire ; caméra : 0 = Nord ; mouvements lissés
  _turn(yawDeg, pitchDeg, k) {
    const h = Cesium.Math.toRadians(90 + yawDeg), q = Cesium.Math.toRadians(pitchDeg);
    if (this.hdg == null) { this.hdg = h; this.pit = q; return; }
    this.hdg += Cesium.Math.negativePiToPi(h - this.hdg) * k;
    this.pit += (q - this.pit) * 0.15;
  }

  _place(p, range) {
    const cam = this.viewer.camera;
    if (range != null) { cam.lookAt(p, new Cesium.HeadingPitchRange(this.hdg, this.pit, range)); return; }
    cam.lookAtTransform(Cesium.Matrix4.IDENTITY);
    cam.setView({ destination: p, orientation: { heading: this.hdg, pitch: this.pit, roll: 0 } });
  }

  // Moyen au sol : conducteur ou poursuite ; équipe à pied suivie quand elle a quitté le véhicule.
  _groundCamera(d) {
    const u = d.data, k = groundKind(u) || GROUND.garde;
    const s = this.feed.state(d);
    const foot = d.foot?.at(this.feed.clock.now());
    const [x, z] = foot || [s[0], s[2]];
    const g = this.feed.ground(x, z), off = this.off ?? this.feed.hOff;
    const eye = foot ? 1.7 : k.eye;
    const at = u.look ? this._aim(x, g + eye, z, u.look) : null;
    const yaw = at && at.dist > 3 ? at.yaw : s[3];
    if (this.mode === "fpv") {
      this._turn(yaw, at ? Math.max(-25, Math.min(25, at.pitch + 2)) : -3, 0.1);
      this._place(this.feed.cart(x, g + eye, z, off), null);
    } else {
      this._turn(yaw, -14 - this.tilt, 0.08);
      this._place(this.feed.cart(x, g + 1.4, z, off), foot ? Math.min(this.range, 9) : this.range);
    }
  }

  // Écart maillage / relief : hauteur du maillage autour du drone (le point le plus bas, hors arbres) moins
  // l'altitude du sol sous le drone (altitude - hauteur sol, données de la simulation). Médiane de 7 mesures.
  async _calibrate() {
    const f = this.feed;
    if (f.fixedHOff || f.samples.length >= 7 || this._calBusy || !this.tileset) return;
    const t = f.units.get(this.id), u = t?.data;
    if (!u || t.ground || u.alt == null || !f.geo) return;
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
    this._drawFlames(src, g);
    let key = this.feed.dem ? 1 : 0;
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
    this.flameSet?.removeAll();
    this.flames = [];
  }

  // Flammes dressées sur les cellules en feu proches de l'unité (les plus proches d'abord) : la couleur au sol seule
  // se voit mal sous le couvert, ou de loin.
  _drawFlames(src, g) {
    const t = this.feed.units.get(this.id);
    this.flameSet.removeAll();
    this.flames = [];
    if (!t) return;
    const [ux, uz] = t.ground ? this._groundXZ(t) : [t.data.x, t.data.z];
    const [ox, oz] = g.origin;
    const near = [];
    const c0 = Math.max(0, Math.floor((ux - FLAME_M - ox) / g.cell)), c1 = Math.min(g.w - 1, Math.floor((ux + FLAME_M - ox) / g.cell));
    const r0 = Math.max(0, Math.floor((uz - FLAME_M - oz) / g.cell)), r1 = Math.min(g.h - 1, Math.floor((uz + FLAME_M - oz) / g.cell));
    for (let r = r0; r <= r1; r++) {
      for (let c = c0; c <= c1; c++) {
        if (src[r * g.w + c] !== 2) continue;
        const x = ox + (c + 0.5) * g.cell, z = oz + (r + 0.5) * g.cell;
        near.push([Math.hypot(x - ux, z - uz), x, z, r * g.w + c]);
      }
    }
    near.sort((a, b) => a[0] - b[0]);
    const per = near.length < 25 ? 5 : near.length < 70 ? 3 : 1;      // petit feu : plusieurs flammes par cellule
    for (const [, x, z, i] of near.slice(0, Math.floor(FLAMES_MAX / per))) {
      for (let k = 0; k < per; k++) {
        const a = (i * 13.7 + k * 2.4) % 6.283, d = per === 1 ? 0 : k === 0 ? 2 : 9.5;
        const px = x + d * Math.cos(a), pz = z + d * Math.sin(a), h = 17 + ((i * 7 + k * 5) % 12);
        const b = this.flameSet.add({ position: this.feed.cart(px, this.feed.ground(px, pz) - 1, pz, this._offAt(px, pz)),
          image: FLAME_IMG((i + k) % 2), sizeInMeters: true, width: h * 0.7, height: h, verticalOrigin: Cesium.VerticalOrigin.BOTTOM });
        this.flames.push({ b, h, ph: (i + k * 37) % 100 });
      }
    }
  }

  _flicker() {
    const t = performance.now() / 1000;
    for (const f of this.flames) f.b.height = f.h * (1 + 0.16 * Math.sin(t * 7 + f.ph) + 0.08 * Math.sin(t * 17 + f.ph * 2));
  }

  // panaches : bouffées placées au-dessus du relief de la simulation, qui montent et dérivent avec le vent
  _smoke(plumes) {
    const b = this.smoke;
    if (!b) return;
    b.removeAll();
    const w = this.feed.tele?.world || {};
    const a = Cesium.Math.toRadians(w.wind_dir_deg || 0);
    const drift = Math.min(1.5, (w.wind_speed || 0) / 10) * 0.8;
    const shade = w.is_night ? 0.35 : 0.78;
    for (const p of plumes.sort((u, v) => v.n - u.n).slice(0, 8)) {
      const H = Math.min(1500, 60 + 25 * Math.sqrt(p.n)), g0 = this.feed.ground(p.x, p.z) + 6;
      for (let i = 0; i < 9; i++) {
        const f = (i + 0.5) / 9, h = H * f;
        const size = 30 + 0.55 * h;
        b.add({ position: this.feed.cart(p.x + Math.cos(a) * h * drift, g0 + h, p.z + Math.sin(a) * h * drift),
          image: SMOKE_IMG(), sizeInMeters: true, width: size, height: size,
          color: new Cesium.Color(shade, shade, shade * 0.98, 0.55 * (1 - 0.75 * f)) });
      }
    }
  }
}

// Flammes : langues superposées en lumière additive, bords doux, deux variantes
const flameImgs = [];
function FLAME_IMG(k = 0) {
  if (flameImgs[k]) return flameImgs[k];
  const c = document.createElement("canvas");
  c.width = 96;
  c.height = 128;
  const g = c.getContext("2d");
  g.globalCompositeOperation = "lighter";
  let seed = 7 + k * 31;
  const rnd = () => { seed = (seed * 16807) % 2147483647; return seed / 2147483647; };
  const tongue = (x, w, h, sway, stops) => {
    g.beginPath();
    g.moveTo(x - w, 126);
    g.bezierCurveTo(x - w * 1.3, 126 - h * 0.4, x - w * 0.3 + sway, 126 - h * 0.62, x + sway, 126 - h);
    g.bezierCurveTo(x + w * 0.2 + sway, 126 - h * 0.6, x + w * 1.35, 126 - h * 0.4, x + w, 126);
    g.closePath();
    const gr = g.createLinearGradient(0, 126, 0, 126 - h);
    stops.forEach((s, i) => gr.addColorStop(i / (stops.length - 1), s));
    g.fillStyle = gr;
    g.fill();
  };
  g.filter = "blur(2.5px)";
  for (let i = 0; i < 9; i++) {
    tongue(16 + rnd() * 64, 6 + rnd() * 9, 45 + rnd() * 70, (rnd() - 0.5) * 26,
      ["rgba(255,120,20,0.55)", "rgba(235,70,8,0.5)", "rgba(170,25,0,0)"]);
  }
  g.filter = "blur(1.5px)";
  for (let i = 0; i < 5; i++) {
    tongue(28 + rnd() * 40, 4 + rnd() * 6, 28 + rnd() * 45, (rnd() - 0.5) * 14, ["rgba(255,225,130,0.75)", "rgba(255,165,40,0.5)", "rgba(255,90,0,0)"]);
  }
  return (flameImgs[k] = c);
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
