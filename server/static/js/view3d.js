// Vue monde 3D (CesiumJS) : relief réel du paquet monde, imagerie, drones en 3D à leur altitude réelle,
// feu, fumée, liaisons radio, alertes. Même flux que le dashboard 2D (WebSocket /dashboard).
// Repère de la simulation : x vers l'Est, z vers le Sud (m) ; conversion par meta.geo de la carte.

/* global Cesium */

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const FOLLOW = new URLSearchParams(location.search).get("suivre");

const ROLE_COLOR = { sentinelle: "#a98bf5", eclaireur: "#44c2d8", relais: "#7fd18b", largueur: "#ff9b4a" };
const ROLE_NAME = { sentinelle: "Sentinelle · aile volante", eclaireur: "Éclaireur · quadricoptère", relais: "Relais · LoRa", largueur: "Largueur · hexacoptère" };
const STATES = {
  IDLE: "Au sol", SWAP: "Échange de batterie", STARTING: "Décollage", PATROL: "Patrouille", OBSERVE: "Observation",
  ORBIT: "Orbite", GOTO: "Déplacement", HOLD: "Stationnaire", DROP: "Largage", RELAY: "Relais (vol)",
  RELAY_LANDED: "Relais (posé)", RETURN_BASE: "Retour base", LANDING: "Atterrissage", TRANSPORT: "Transporté (base avancée)",
};
const INC_LABEL = { signale: "alerte", confirme: "confirmé", attaque: "attaque", etabli: "établi" };

// Aucun service Cesium ion n'est utilisé : relief (paquet monde) et imagerie (Esri, OSM) fournis ici.

const viewer = new Cesium.Viewer("cesium", {
  baseLayer: false, baseLayerPicker: false, geocoder: false, homeButton: false, sceneModePicker: false,
  navigationHelpButton: false, animation: false, timeline: false, fullscreenButton: false, infoBox: false,
  selectionIndicator: false, shouldAnimate: false, requestRenderMode: false,
});
const scene = viewer.scene;
scene.globe.depthTestAgainstTerrain = true;
scene.globe.enableLighting = true;          // éclairage par le soleil à l'heure simulée
scene.globe.baseColor = Cesium.Color.fromCssColorString("#1d2622");
scene.fog.enabled = true;
viewer.clock.shouldAnimate = false;

const S = {
  meta: null, geo: null, grid: null, dem: null, seed: null, tele: null, view: "ops",
  layers: { fire: true, smoke: true, trails: true, radio: false, incidents: true, fuel: false },
  drones: new Map(), selected: null, fireTruth: null, fireKnown: null, fireDirty: false,
  imagery: {}, imageryName: "sat",
};

// ------------------------------------------------------------------ repère
const latlon = (x, z) => [S.geo.lat0 - z / S.geo.m_par_deg_lat, S.geo.lon0 + x / S.geo.m_par_deg_lon];
function groundAt(x, z) {
  const g = S.grid;
  if (!g || !S.dem) return 1600;
  const [lat, lon] = latlon(x, z);
  return sampleDem(lat, lon);
}
function sampleDem(lat, lon) {
  const g = S.grid;
  const fr = Math.min(Math.max((g.nord - lat) / g.dlat - 0.5, 0), g.lignes - 1.001);
  const fc = Math.min(Math.max((lon - g.ouest) / g.dlon - 0.5, 0), g.colonnes - 1.001);
  const r0 = Math.floor(fr), c0 = Math.floor(fc), tr = fr - r0, tc = fc - c0;
  const W = g.colonnes, d = S.dem;
  const h = (r, c) => d[r * W + c];
  const top = h(r0, c0) * (1 - tc) + h(r0, c0 + 1) * tc;
  const bot = h(r0 + 1, c0) * (1 - tc) + h(r0 + 1, c0 + 1) * tc;
  return top * (1 - tr) + bot * tr;
}
const cart = (x, y, z) => { const [lat, lon] = latlon(x, z); return Cesium.Cartesian3.fromDegrees(lon, lat, y); };

// ------------------------------------------------------------------ relief et imagerie
function terrainProvider() {
  const tiling = new Cesium.GeographicTilingScheme();
  const g = S.grid;
  const N = 33;
  const hmin = S.hmin;
  return new Cesium.CustomHeightmapTerrainProvider({
    width: N, height: N, tilingScheme: tiling,
    callback: (x, y, level) => {
      const rect = tiling.tileXYToRectangle(x, y, level);
      const out = new Float32Array(N * N);
      const n = Cesium.Math.toDegrees(rect.north), s = Cesium.Math.toDegrees(rect.south);
      const w = Cesium.Math.toDegrees(rect.west), e = Cesium.Math.toDegrees(rect.east);
      for (let j = 0; j < N; j++) {
        const lat = n - (n - s) * j / (N - 1);
        for (let i = 0; i < N; i++) {
          const lon = w + (e - w) * i / (N - 1);
          // hors de la zone : bord prolongé, rejoignant l'altitude minimale à 20 km
          const dLat = Math.max(g.sud - lat, lat - g.nord, 0) * 111000;
          const dLon = Math.max(g.ouest - lon, lon - g.est, 0) * 92000;
          const d = Math.hypot(dLat, dLon);
          const h = sampleDem(lat, lon);
          out[j * N + i] = d > 0 ? h + (hmin - h) * Math.min(1, d / 20000) : h;
        }
      }
      return out;
    },
  });
}

async function setupImagery(zone, meta) {
  const g = meta.grille;
  const rect = Cesium.Rectangle.fromDegrees(g.ouest, g.sud, g.est, g.nord);
  S.imagery.sat = new Cesium.UrlTemplateImageryProvider({
    url: "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
    maximumLevel: 18, credit: "Imagerie © Esri, Maxar, Earthstar Geographics",
  });
  S.imagery.osm = new Cesium.UrlTemplateImageryProvider({
    url: "https://tile.openstreetmap.org/{z}/{x}/{y}.png", maximumLevel: 19, credit: "© contributeurs OpenStreetMap",
  });
  S.imagery.relief = await Cesium.SingleTileImageryProvider.fromUrl(`/api/world/${zone}/render/relief.png`, { rectangle: rect });
  S.fuelLayer = new Cesium.ImageryLayer(await Cesium.SingleTileImageryProvider.fromUrl(`/api/world/${zone}/render/combustible.png`, { rectangle: rect }), { alpha: 0.45, show: false });
  setImagery(S.imageryName);
}

function setImagery(name) {
  S.imageryName = name;
  const layers = viewer.imageryLayers;
  layers.removeAll(false);
  layers.addImageryProvider(S.imagery[name]);
  if (S.fuelLayer) { layers.add(S.fuelLayer); S.fuelLayer.show = S.layers.fuel; }
  if (typeof fireLayer !== "undefined" && fireLayer) layers.add(fireLayer);   // le feu reste au-dessus du fond
  document.querySelectorAll("#imagery button").forEach((b) => b.classList.toggle("on", b.dataset.img === name));
}

// ------------------------------------------------------------------ carte (au changement de simulation)
async function loadMap(seed) {
  if (seed == null || seed === S.seed) return;
  const r = await fetch(`/api/maps/${seed}`);
  if (!r.ok) return;
  const data = await r.json();
  if (!data.meta.geo) { $("empty").hidden = false; return; }
  S.seed = seed;
  S.meta = data.meta;
  S.geo = data.meta.geo;
  const zone = S.geo.zone;
  const wm = await fetch(`/api/world/${zone}/meta.json`).then((x) => x.json());
  S.grid = wm.grille;
  S.hmin = wm.altitude.min;
  S.dem = new Int16Array(await fetch(`/api/world/${zone}/render/dem.bin`).then((x) => x.arrayBuffer()));
  $("zone-name").textContent = `${wm.nom} — relief Copernicus 30 m`;
  $("empty").hidden = true;
  viewer.terrainProvider = terrainProvider();
  await setupImagery(zone, wm);
  const fg = S.meta.fire_grid;
  S.fireTruth = new Uint8Array(fg.w * fg.h);
  S.fireKnown = new Uint8Array(fg.w * fg.h);
  addPlaces();
  if (!FOLLOW) overview(false);
}

function overview(animate = true) {
  const [lat, lon] = latlon(S.meta.bounds[0] * 0.15, S.meta.bounds[3] * 0.85);
  const dest = Cesium.Cartesian3.fromDegrees(lon, lat - 0.05, 7500);
  const orient = { heading: Cesium.Math.toRadians(10), pitch: Cesium.Math.toRadians(-28), roll: 0 };
  if (animate) viewer.camera.flyTo({ destination: dest, orientation: orient, duration: 1.5 });
  else viewer.camera.setView({ destination: dest, orientation: orient });
  viewer.trackedEntity = undefined;
}

const placeEntities = [];
function addPlaces() {
  for (const e of placeEntities) viewer.entities.remove(e);
  placeEntities.length = 0;
  for (const p of S.meta.places || []) {
    if (!p.center || p.kind === "lake") continue;
    const [x, z] = p.center;
    const y = groundAt(x, z);
    placeEntities.push(viewer.entities.add({
      position: cart(x, y + (p.kind === "base" ? 12 : 4), z),
      point: { pixelSize: p.kind === "base" ? 9 : 6,
        color: Cesium.Color.fromCssColorString(p.kind === "base" || p.kind === "drone_post" ? "#44c2d8" : "#d8d0bd"),
        outlineColor: Cesium.Color.BLACK, outlineWidth: 1, disableDepthTestDistance: 3000 },
      label: { text: p.name, font: "12px Segoe UI, sans-serif", fillColor: Cesium.Color.WHITE, showBackground: true,
        backgroundColor: Cesium.Color.fromCssColorString("rgba(12,17,19,.75)"), pixelOffset: new Cesium.Cartesian2(0, -18),
        scale: 0.9, distanceDisplayCondition: new Cesium.DistanceDisplayCondition(0, 25000), disableDepthTestDistance: 3000 },
    }));
    if (p.kind === "base") {   // mât de la station sol (10 m)
      placeEntities.push(viewer.entities.add({
        position: cart(x, y + 5, z), cylinder: { length: 10, topRadius: 0.4, bottomRadius: 0.6, material: Cesium.Color.LIGHTGRAY },
      }));
    }
  }
}

// ------------------------------------------------------------------ drones
function droneEntity(u) {
  const color = Cesium.Color.fromCssColorString(ROLE_COLOR[u.role] || "#cccccc");
  const d = { from: [u.x, u.y, u.z], to: [u.x, u.y, u.z], hFrom: u.heading || 0, hTo: u.heading || 0, t0: performance.now(), dur: 0, data: u, trail: [] };
  const pos = new Cesium.CallbackProperty(() => interp(d), false);
  d.entity = viewer.entities.add({
    id: `drone:${u.id}`, position: pos,
    orientation: new Cesium.CallbackProperty(() => {
      const p = interp(d);
      return Cesium.Transforms.headingPitchRollQuaternion(p, new Cesium.HeadingPitchRoll(Cesium.Math.toRadians(heading(d)), 0, 0));
    }, false),
    model: { uri: `/static/models/${u.role}.glb`, minimumPixelSize: 46, maximumScale: 6000, silhouetteColor: color, silhouetteSize: 1.5 },
    label: { text: u.id, font: "600 12px Consolas, monospace", fillColor: color, showBackground: true,
      backgroundColor: Cesium.Color.fromCssColorString("rgba(8,12,14,.8)"), pixelOffset: new Cesium.Cartesian2(0, -30),
      disableDepthTestDistance: Number.POSITIVE_INFINITY, distanceDisplayCondition: new Cesium.DistanceDisplayCondition(0, 40000),
      // drones posés à la base : pas d'étiquette (elles se superposent), sauf le drone sélectionné
      show: new Cesium.CallbackProperty(() => !["IDLE", "SWAP"].includes(d.data.state) || S.selected === d.data.id, false) },
    viewFrom: new Cesium.Cartesian3(-90, -90, 60),
  });
  d.trailEntity = viewer.entities.add({
    polyline: { positions: new Cesium.CallbackProperty(() => d.trail, false), width: 2,
      material: color.withAlpha(0.55), show: new Cesium.CallbackProperty(() => S.layers.trails && d.trail.length > 1, false) },
  });
  d.goalEntity = viewer.entities.add({
    polyline: { positions: new Cesium.CallbackProperty(() => goalLine(d), false), width: 1.5,
      material: new Cesium.PolylineDashMaterialProperty({ color: color.withAlpha(0.7), dashLength: 12 }),
      show: new Cesium.CallbackProperty(() => S.layers.trails && !!d.data.goal, false) },
  });
  return d;
}

function interp(d) {
  const k = d.dur ? Math.min(1, (performance.now() - d.t0) / d.dur) : 1;
  const p = d.from.map((v, i) => v + (d.to[i] - v) * k);
  return cart(p[0], p[1], p[2]);
}
function heading(d) {
  const k = d.dur ? Math.min(1, (performance.now() - d.t0) / d.dur) : 1;
  const dh = ((d.hTo - d.hFrom + 540) % 360) - 180;
  return d.hFrom + dh * k;
}
function goalLine(d) {
  const g = d.data.goal;
  if (!g) return [];
  return [interp(d), cart(g[0], groundAt(g[0], g[1]) + 5, g[1])];
}

function updateDrones(t) {
  const now = performance.now();
  const dur = S.lastTele ? Math.min(600, now - S.lastTele) : 0;
  S.lastTele = now;
  const seen = new Set();
  for (const u of t.units || []) {
    if (u.kind !== "drone") continue;
    seen.add(u.id);
    let d = S.drones.get(u.id);
    if (!d) { d = droneEntity(u); S.drones.set(u.id, d); }
    const k = d.dur ? Math.min(1, (now - d.t0) / d.dur) : 1;
    d.from = d.from.map((v, i) => v + (d.to[i] - v) * k);
    d.hFrom = heading(d);
    d.to = [u.x, u.y, u.z];
    d.hTo = u.heading || 0;
    d.t0 = now;
    d.dur = dur;
    d.data = u;
    const flying = !["IDLE", "SWAP"].includes(u.state);
    const last = d.trail[d.trail.length - 1];
    const p = cart(u.x, u.y, u.z);
    if (!flying) d.trail = [];
    else if (!last || Cesium.Cartesian3.distance(last, p) > 15) {
      d.trail.push(p);
      if (d.trail.length > 240) d.trail.shift();
    }
  }
  for (const [id, d] of S.drones) {
    if (!seen.has(id)) { viewer.entities.remove(d.entity); viewer.entities.remove(d.trailEntity); viewer.entities.remove(d.goalEntity); S.drones.delete(id); }
  }
  if (FOLLOW && !S.followed && S.drones.has(FOLLOW)) { S.followed = true; select(FOLLOW, true); }
}

// ------------------------------------------------------------------ véhicules et équipes au sol
const VEH_COLOR = { fire_truck: "#ef5050", garde: "#4fb35d", police: "#4a8ff7", mobile_base: "#44c2d8",
  ambulance: "#f2f2f2", log_truck: "#c9944f", poacher_van: "#e04aa8" };
const PERSON_COLOR = { pompier: "#ef5050", garde: "#4fb35d", policier: "#4a8ff7", ambulancier: "#f2f2f2",
  bucheron: "#c9944f", braconnier: "#e04aa8", visiteur: "#d8d0bd", voiture: "#9aa3a7" };
const VEH_STATES = {
  BASE: "au poste", ROUTE: "en route", ATTAQUE: "attaque", MARCHE: "à pied, guidés", ATTAQUE_PIED: "attaque à pied",
  RETOUR_PIED: "retour à pied", SUR_PLACE: "sur place", VERS_EAU: "vers l'eau",
  RAVITAILLEMENT: "ravitaillement", RETOUR: "retour", PATROUILLE: "patrouille", INSTALLATION: "installation",
  DEPLOYEE: "déployée", RAPPEL: "rappel", HOPITAL: "à l'hôpital", APPROCHE: "approche à pied", RECHERCHE: "recherche",
  SOINS: "soins", BRANCARDAGE: "brancardage", ATTENTE: "attente", COUPE: "coupe", SCIERIE: "scierie",
  FUITE: "fuite", INTERPELLES: "interpellés", DEPART: "départ",
};
const vehicles = new Map();
const crew = scene.primitives.add(new Cesium.PointPrimitiveCollection());

function updateVehicles(t) {
  const now = performance.now();
  const seen = new Set();
  for (const u of t.units || []) {
    if (u.kind === "drone" || (!u.known && S.view !== "truth")) continue;   // braconniers non repérés
    seen.add(u.id);
    const col = Cesium.Color.fromCssColorString(VEH_COLOR[u.kind === "patrol" ? u.service : u.kind] || "#dddddd");
    let v = vehicles.get(u.id);
    if (!v) {
      v = { from: [u.x, u.y, u.z], to: [u.x, u.y, u.z], t0: now, dur: 0, data: u };
      v.entity = viewer.entities.add({
        id: `veh:${u.id}`,
        position: new Cesium.CallbackProperty(() => interp(v), false),
        point: { pixelSize: 11, color: col, outlineColor: Cesium.Color.BLACK, outlineWidth: 2, disableDepthTestDistance: 2500 },
        label: { text: u.id, font: "600 11px Consolas, monospace", fillColor: col, showBackground: true,
          backgroundColor: Cesium.Color.fromCssColorString("rgba(8,12,14,.8)"), pixelOffset: new Cesium.Cartesian2(0, -20),
          disableDepthTestDistance: Number.POSITIVE_INFINITY, distanceDisplayCondition: new Cesium.DistanceDisplayCondition(0, 30000) },
      });
      vehicles.set(u.id, v);
    }
    const k = v.dur ? Math.min(1, (now - v.t0) / v.dur) : 1;
    v.from = v.from.map((p, i) => p + (v.to[i] - p) * k);
    v.to = [u.x, u.y, u.z];
    v.t0 = now;
    v.dur = S.lastTele ? 400 : 0;
    v.data = u;
    v.entity.label.text = `${u.id} · ${VEH_STATES[u.state] || u.state}`;
  }
  for (const [id, v] of vehicles) if (!seen.has(id)) { viewer.entities.remove(v.entity); vehicles.delete(id); }
  crew.removeAll();
  for (const [x, z, kind, known] of t.people || []) {
    if (!known && S.view !== "truth") continue;     // visiteurs, voitures, braconniers non repérés
    crew.add({ position: cart(x, groundAt(x, z) + 1.5, z), pixelSize: kind === "voiture" ? 6 : 5,
      color: Cesium.Color.fromCssColorString(PERSON_COLOR[kind] || "#cccccc"),
      outlineColor: Cesium.Color.BLACK, outlineWidth: 1, disableDepthTestDistance: 1500 });
  }
}

// ------------------------------------------------------------------ feu, fumée
// Feu : image (un pixel par cellule de 30 m) drapée sur le relief, comme dans le dashboard 2D ;
// petits points lumineux sur les cellules en feu pour les repérer de loin.
// Fumée : bouffées (billboards dimensionnés en mètres) qui montent et dérivent avec le vent.
const firePoints = scene.primitives.add(new Cesium.PointPrimitiveCollection());
const smoke = scene.primitives.add(new Cesium.BillboardCollection());
const FIRE_RGBA = { 2: [255, 104, 28, 165], 3: [30, 20, 15, 195] };   // en feu (semi-transparent), brûlé
const fireCanvas = document.createElement("canvas");
let fireLayer = null, fireLayerOld = null, fireBusy = false;

const SMOKE_IMG = (() => {                          // bouffée de fumée : disque flou
  const c = document.createElement("canvas");
  c.width = c.height = 64;
  const g = c.getContext("2d");
  const grad = g.createRadialGradient(32, 32, 2, 32, 32, 31);
  grad.addColorStop(0, "rgba(255,255,255,0.95)");
  grad.addColorStop(0.55, "rgba(255,255,255,0.45)");
  grad.addColorStop(1, "rgba(255,255,255,0)");
  g.fillStyle = grad;
  g.fillRect(0, 0, 64, 64);
  return c;
})();

function applyFire(fire) {
  if (!S.fireTruth || !fire) return;
  for (const [i, s] of fire.truth || []) S.fireTruth[i] = s;
  for (const [i, s] of fire.known || []) S.fireKnown[i] = s;
  if ((fire.truth && fire.truth.length) || (fire.known && fire.known.length)) S.fireDirty = true;
}

async function drawFire() {
  if (fireBusy) return;
  fireBusy = true;
  S.fireDirty = false;
  try {
    const src = S.view === "truth" ? S.fireTruth : S.fireKnown;
    const fg = S.meta.fire_grid;
    const [ox, oz] = fg.origin;
    fireCanvas.width = fg.w;
    fireCanvas.height = fg.h;
    const ctx = fireCanvas.getContext("2d");
    const img = ctx.createImageData(fg.w, fg.h);
    const clusters = new Map();
    firePoints.removeAll();
    let any = false;
    for (let i = 0; i < src.length; i++) {
      const s = src[i];
      const c = FIRE_RGBA[s];
      if (!c) continue;
      any = true;
      img.data.set(c, i * 4);
      if (s !== 2) continue;
      const r = Math.floor(i / fg.w), col = i % fg.w;
      const x = ox + (col + 0.5) * fg.cell, z = oz + (r + 0.5) * fg.cell;
      if (S.layers.fire) {
        firePoints.add({
          position: cart(x, groundAt(x, z) + 4, z), color: Cesium.Color.fromCssColorString("#ffb347"), pixelSize: 3,
          outlineColor: Cesium.Color.fromCssColorString("#ff5a1f").withAlpha(0.7), outlineWidth: 2,
          scaleByDistance: new Cesium.NearFarScalar(800, 1.3, 25000, 0.6), disableDepthTestDistance: 1500,
        });
      }
      const key = `${Math.floor(r / 20)}:${Math.floor(col / 20)}`;    // panaches : un par pavé de 600 m
      const cl = clusters.get(key) || { x: 0, z: 0, n: 0 };
      cl.x += x; cl.z += z; cl.n += 1;
      clusters.set(key, cl);
    }
    drawSmoke([...clusters.values()].map((c) => ({ x: c.x / c.n, z: c.z / c.n, n: c.n })));
    // calque drapé : le nouveau est ajouté avant de retirer l'ancien (pas de clignotement)
    if (fireLayerOld) { viewer.imageryLayers.remove(fireLayerOld, true); fireLayerOld = null; }
    if (any && S.layers.fire) {
      ctx.putImageData(img, 0, 0);
      const g = S.grid;
      const provider = await Cesium.SingleTileImageryProvider.fromUrl(fireCanvas.toDataURL(), {
        rectangle: Cesium.Rectangle.fromDegrees(g.ouest, g.sud, g.est, g.nord) });
      const layer = new Cesium.ImageryLayer(provider, { minificationFilter: Cesium.TextureMinificationFilter.NEAREST,
        magnificationFilter: Cesium.TextureMagnificationFilter.NEAREST });
      viewer.imageryLayers.add(layer);
      fireLayerOld = fireLayer;
      fireLayer = layer;
    } else if (fireLayer) {
      viewer.imageryLayers.remove(fireLayer, true);
      fireLayer = null;
    }
  } finally {
    fireBusy = false;
  }
}

function drawSmoke(plumes) {
  smoke.removeAll();
  if (!S.layers.smoke) return;
  const w = S.tele?.world || {};
  const a = Cesium.Math.toRadians(w.wind_dir_deg || 0);
  const drift = Math.min(1.5, (w.wind_speed || 0) / 10) * 0.8;
  const shade = w.is_night ? 0.35 : 0.78;
  const t = performance.now() / 1000;
  for (const p of plumes.sort((u, v) => v.n - u.n).slice(0, 10)) {
    const H = Math.min(1500, 60 + 25 * Math.sqrt(p.n));
    const g = groundAt(p.x, p.z);
    const puffs = 10;
    for (let i = 0; i < puffs; i++) {
      const f = (i + 0.5) / puffs;
      const h = H * f;
      const jitter = Math.sin(t * 0.7 + i * 1.9 + p.x) * 0.08 * h;
      const x = p.x + Math.cos(a) * h * drift + jitter, z = p.z + Math.sin(a) * h * drift - jitter;
      const size = 30 + 0.55 * h;
      smoke.add({
        position: cart(x, g + h, z), image: SMOKE_IMG, sizeInMeters: true, width: size, height: size,
        color: new Cesium.Color(shade, shade, shade * 0.98, 0.55 * (1 - 0.75 * f)),
      });
    }
  }
}

// ------------------------------------------------------------------ alertes, radio
const incEntities = [];
function drawIncidents(t) {
  for (const e of incEntities) viewer.entities.remove(e);
  incEntities.length = 0;
  if (S.layers.incidents) {
    for (const i of t.incidents || []) {
      if (!INC_LABEL[i.status]) continue;
      const col = Cesium.Color.fromCssColorString(i.confirmed ? "#ff7a2a" : "#e8b44a");
      const r = Math.max(40, i.precision);
      incEntities.push(viewer.entities.add({
        position: cart(i.x, groundAt(i.x, i.z), i.z),
        ellipse: { semiMajorAxis: r, semiMinorAxis: r, material: col.withAlpha(i.confirmed ? 0.18 : 0.1),
          classificationType: Cesium.ClassificationType.TERRAIN },   // sans hauteur : plaquée sur le relief
        label: { text: `${i.id} · ${INC_LABEL[i.status]}`, font: "600 13px Segoe UI, sans-serif", fillColor: col,
          showBackground: true, backgroundColor: Cesium.Color.fromCssColorString("rgba(8,12,14,.8)"),
          heightReference: Cesium.HeightReference.CLAMP_TO_GROUND, pixelOffset: new Cesium.Cartesian2(0, -24),
          disableDepthTestDistance: Number.POSITIVE_INFINITY },
      }));
    }
  }
  if (S.layers.radio && t.radio) {
    const st = t.radio.station;
    const base = cart(st[0], groundAt(st[0], st[1]) + 10, st[1]);
    for (const [a, b, q] of t.radio.links) {
      const pa = a === "PC" ? base : S.drones.get(a) && interp(S.drones.get(a));
      const pb = S.drones.get(b) && interp(S.drones.get(b));
      if (!pa || !pb) continue;
      incEntities.push(viewer.entities.add({
        polyline: { positions: [pa, pb], width: 1.5,
          material: new Cesium.PolylineDashMaterialProperty({ color: Cesium.Color.fromCssColorString("#7fd18b").withAlpha(0.35 + 0.5 * q), dashLength: 8 }) },
      }));
    }
  }
}

// ------------------------------------------------------------------ panneau flotte
function renderFleet(t) {
  const drones = (t.units || []).filter((u) => u.kind === "drone");
  $("fleet").innerHTML = drones.map((u) => `<li data-id="${esc(u.id)}" class="${u.id === S.selected ? "sel" : ""} ${u.link === false ? "nolink" : ""}">
    <span class="dot" style="background:${ROLE_COLOR[u.role] || "#ccc"}"></span>
    <span><span class="id">${esc(u.id)}</span><span class="st">${esc(STATES[u.state] || u.state)}${u.mission && u.mission !== "patrol" && u.mission !== "return" ? " · " + esc(u.mission) : ""}</span></span>
    <span class="bat">${Math.round(u.battery)} %</span></li>`).join("");
  renderCard();
}

function renderCard() {
  const card = $("card");
  const u = S.selected && S.drones.get(S.selected)?.data;
  if (!u) { card.hidden = true; return; }
  card.hidden = false;
  const [lat, lon] = latlon(u.x, u.z);
  const following = viewer.trackedEntity === S.drones.get(u.id)?.entity;
  card.innerHTML = `<h3>${esc(u.id)}</h3><p>${esc(u.model_name || "")} — ${esc(ROLE_NAME[u.role] || u.role)}</p>
    <dl><dt>État</dt><dd>${esc(STATES[u.state] || u.state)}</dd>
    <dt>Batterie</dt><dd>${Math.round(u.battery)} % · ${Math.round(u.endurance_min ?? 0)} min</dd>
    <dt>Hauteur sol</dt><dd>${Math.round(u.alt)} m</dd>
    <dt>Altitude</dt><dd>${Math.round(u.y)} m</dd>
    <dt>Vitesse</dt><dd>${Math.round(u.speed * 3.6)} km/h</dd>
    <dt>Liaison</dt><dd>${u.link === false ? "PERDUE" : u.rssi != null ? Math.round(u.rssi) + " dBm" : "OK"}</dd>
    <dt>Position</dt><dd>${lat.toFixed(5)}, ${lon.toFixed(5)}</dd>
    ${u.water != null ? `<dt>${esc(u.payload_label || "Charge")}</dt><dd>${u.water} / ${u.max_water}</dd>` : ""}</dl>
    <div class="row"><button type="button" class="btn" data-act="follow">${following ? "Arrêter le suivi" : "Suivre"}</button>
    <a class="btn" href="/?select=${encodeURIComponent(u.id)}" target="_blank" rel="noopener">Dashboard ↗</a></div>`;
}

function select(id, follow = false) {
  S.selected = id;
  const d = S.drones.get(id);
  if (d && follow) {
    viewer.trackedEntity = d.entity;
  }
  renderCard();
  document.querySelectorAll("#fleet li").forEach((li) => li.classList.toggle("sel", li.dataset.id === id));
}

$("fleet").addEventListener("click", (e) => {
  const li = e.target.closest("li");
  if (li) select(li.dataset.id, true);
});
$("card").addEventListener("click", (e) => {
  if (e.target.dataset.act !== "follow") return;
  const d = S.drones.get(S.selected);
  viewer.trackedEntity = viewer.trackedEntity === d?.entity ? undefined : d?.entity;
  renderCard();
});
new Cesium.ScreenSpaceEventHandler(scene.canvas).setInputAction((m) => {
  const picked = scene.pick(m.position);
  const id = picked?.id?.id;
  if (typeof id === "string" && id.startsWith("drone:")) select(id.slice(6));
}, Cesium.ScreenSpaceEventType.LEFT_CLICK);

// ------------------------------------------------------------------ outils
$("imagery").addEventListener("click", (e) => { const b = e.target.closest("button"); if (b && S.imagery[b.dataset.img]) setImagery(b.dataset.img); });
$("view").addEventListener("click", (e) => {
  const b = e.target.closest("button");
  if (!b) return;
  S.view = b.dataset.view;
  document.querySelectorAll("#view button").forEach((x) => x.classList.toggle("on", x === b));
  S.fireDirty = true;
});
$("layers").addEventListener("change", (e) => {
  const k = e.target.dataset.layer;
  S.layers[k] = e.target.checked;
  if (k === "fuel" && S.fuelLayer) S.fuelLayer.show = e.target.checked;
  if (k === "fire" || k === "smoke") S.fireDirty = true;
  if (S.tele) drawIncidents(S.tele);
});
$("overview").addEventListener("click", () => overview(true));

function setClock(w) {
  if (!w.date || w.hour == null) return;
  const h = Math.floor(w.hour), m = Math.floor((w.hour - h) * 60);
  const iso = `${w.date}T${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}:00+01:00`;
  viewer.clock.currentTime = Cesium.JulianDate.fromIso8601(iso);
}

function renderTop(t) {
  const w = t.world || {};
  $("m-clock").textContent = w.clock || "--:--";
  const dirs = ["E", "SE", "S", "SO", "O", "NO", "N", "NE"];
  $("m-wind").textContent = w.wind_speed != null ? `${Math.round(w.wind_speed)} m/s → ${dirs[Math.round(((w.wind_dir_deg || 0) % 360) / 45) % 8]}` : "--";
  $("m-fire").textContent = w.fire_active ? `${w.burning_cells} cellules` : "aucun";
}

// ------------------------------------------------------------------ flux temps réel
let lastSlow = 0, lastFire = 0;
function onTelemetry(t) {
  S.tele = t;
  if (!S.meta) return;
  applyFire(t.fire);
  updateDrones(t);
  updateVehicles(t);
  renderTop(t);
  setClock(t.world || {});
  const now = performance.now();
  if (now - lastSlow > 1000) {          // éléments lourds : une fois par seconde
    lastSlow = now;
    if (S.fireDirty && now - lastFire > 2500) { lastFire = now; drawFire(); }
    drawIncidents(t);
    renderFleet(t);
  }
}

function connect() {
  const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/dashboard`);
  const pill = $("conn");
  ws.onmessage = async (e) => {
    const m = JSON.parse(e.data);
    if (m.type === "hello" || m.type === "status") {
      pill.dataset.state = m.sim_connected ? "live" : "off";
      pill.querySelector("span").textContent = m.sim_connected ? `Simulation n°${m.current_run ?? "?"}` : "Simulation absente";
      if (!m.sim_connected && !S.meta) $("empty").hidden = false;
      if (m.map_seed != null) await loadMap(m.map_seed);
      if (m.type === "hello" && m.fire && S.fireTruth) { applyFire(m.fire); S.fireDirty = true; }
      if (m.type === "hello" && m.telemetry) onTelemetry(m.telemetry);
    } else if (m.type === "map") {
      await loadMap(m.seed);
    } else if (m.type === "run_start") {
      if (S.fireTruth) { S.fireTruth.fill(0); S.fireKnown.fill(0); S.fireDirty = true; }
    } else if (m.type === "telemetry") {
      onTelemetry(m);
    }
  };
  ws.onclose = () => {
    pill.dataset.state = "off";
    pill.querySelector("span").textContent = "Serveur injoignable";
    setTimeout(connect, 2000);
  };
}

globalThis.view3d = { viewer, S, select, overview };   // accès console (débogage, tests)
connect();
