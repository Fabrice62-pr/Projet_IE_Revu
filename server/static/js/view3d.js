// Vue monde 3D (CesiumJS) : relief réel du paquet monde, imagerie, drones en 3D à leur altitude réelle,
// feu, fumée, liaisons radio, alertes. Même flux que le dashboard 2D (WebSocket /dashboard).
// Repère de la simulation : x vers l'Est, z vers le Sud (m) ; conversion par meta.geo de la carte.

/* global Cesium */

import { SimClock, Track } from "./playback.js";
import { DroneFeed, DroneCam, tuneRequests, modelUri } from "./dronecam.js";

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const FOLLOW = new URLSearchParams(location.search).get("suivre");

const ROLE_COLOR = { sentinelle: "#a98bf5", eclaireur: "#44c2d8", relais: "#7fd18b", largueur: "#ff9b4a" };
const ROLE_NAME = { sentinelle: "Sentinelle · aile volante", eclaireur: "Éclaireur · avion à décollage vertical", relais: "Relais · LoRa", largueur: "Largueur · avion à décollage vertical" };
const STATES = {
  IDLE: "Au sol", SWAP: "Échange de batterie", STARTING: "Décollage", PATROL: "Patrouille", OBSERVE: "Observation",
  ORBIT: "Orbite", GOTO: "Déplacement", HOLD: "Stationnaire", DROP: "Largage", RELAY: "Relais (vol)",
  RELAY_LANDED: "Relais (posé)", RETURN_BASE: "Retour base", LANDING: "Atterrissage", TRANSPORT: "Transporté (base avancée)",
};
const INC_LABEL = { signale: "alerte", confirme: "confirmé", attaque: "attaque", etabli: "établi" };

// Aucun service Cesium ion n'est utilisé : relief (paquet monde + AWS Terrarium) et imagerie (Esri, OSM) fournis ici.

const viewer = new Cesium.Viewer("cesium", {
  baseLayer: false, baseLayerPicker: false, geocoder: false, homeButton: false, sceneModePicker: false,
  navigationHelpButton: false, animation: false, timeline: false, fullscreenButton: false, infoBox: false,
  selectionIndicator: false, shouldAnimate: false, requestRenderMode: false,
  useBrowserRecommendedResolution: false,   // rendu à la résolution réelle de l'écran (net sur écrans HiDPI)
  msaaSamples: 4,                           // anticrénelage des modèles, lignes et bords du relief
});
const scene = viewer.scene;
scene.globe.depthTestAgainstTerrain = true;
scene.globe.enableLighting = false;         // plein jour comme Google Earth ; case « Soleil réel » : heure simulée
scene.globe.baseColor = Cesium.Color.fromCssColorString("#1d2622");
scene.globe.maximumScreenSpaceError = 1.5;  // tuiles plus fines (2 par défaut)
scene.globe.tileCacheSize = 600;
scene.globe.preloadSiblings = true;         // moins de trous en tournant la caméra
scene.fog.enabled = true;
scene.postProcessStages.fxaa.enabled = true;
viewer.clock.shouldAnimate = false;
const camCtl = scene.screenSpaceCameraController;
camCtl.minimumZoomDistance = 15;            // jusqu'à 15 m du sol
camCtl.maximumZoomDistance = 3000000;       // jusqu'à la vue du pays entier
// Souris façon Google Earth : clic gauche glissé = déplacer, molette = zoom vers le point visé,
// clic droit glissé = zoom, Maj ou Ctrl + glisser (ou clic molette glissé) = incliner et pivoter.
const CET = Cesium.CameraEventType, KEM = Cesium.KeyboardEventModifier;
camCtl.tiltEventTypes = [CET.MIDDLE_DRAG, CET.PINCH,
  { eventType: CET.LEFT_DRAG, modifier: KEM.SHIFT }, { eventType: CET.LEFT_DRAG, modifier: KEM.CTRL },
  { eventType: CET.RIGHT_DRAG, modifier: KEM.CTRL }];
camCtl.lookEventTypes = { eventType: CET.LEFT_DRAG, modifier: KEM.ALT };   // regarder autour : Alt + glisser
camCtl.inertiaZoom = 0.85;                  // zoom à la molette fluide
const clock = new SimClock();               // horloge de lecture de la télémétrie (positions interpolées)

const IMG_KEY = "v3d.fond";
const EXAG_KEY = "v3d.exageration";
const store = {
  get: (k) => { try { return localStorage.getItem(k); } catch { return null; } },
  set: (k, v) => { try { localStorage.setItem(k, v); } catch { /* stockage indisponible */ } },
};
const S = {
  meta: null, geo: null, grid: null, dem: null, seed: null, tele: null, view: "ops",
  layers: { fire: true, smoke: true, trails: true, curtain: false, radio: false, incidents: true, fuel: false, names: true, roads: true, light: false,
    shade: true, contours: true, slopes: true, peaks: true, zones: true },
  exag: Number(store.get(EXAG_KEY)) || 1.5,   // exagération verticale du relief (et de tout ce qui vole dessus)
  drones: new Map(), selected: null, fireTruth: null, fireKnown: null, fireDirty: false,
  imagery: {}, imageryName: store.get(IMG_KEY) || "photo",
  // fond photoréaliste (Google Photorealistic 3D Tiles) : le globe Cesium est masqué ; hOff = écart entre le
  // maillage Google (hauteurs ellipsoïdales) et le relief Copernicus de la simulation (altitudes), mesuré à la base
  photo: false, hOff: 0, tileset: null, googleKey: null,
};
// Clé Google lue par le serveur dans .env (null si absente : fonds Satellite / Relief / Plan seulement)
const CONFIG = fetch("/api/config").then((r) => r.json()).catch(() => ({}));
const GEOID_GUESS = 47;   // écart mesuré à Ifrane (géoïde + couvert), en attendant la mesure sur le maillage
// Table des hauteurs approchées du relief, nécessaire aux objets plaqués au sol (feu, aires de la base, alertes) :
// Cesium ne la charge pas de lui-même quand le globe est masqué (fond photoréaliste).
const GROUND_READY = Cesium.GroundPrimitive.initializeTerrainHeights().catch((err) => console.warn("hauteurs approchées", err));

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
// Altitude affichée : le relief est étiré par Cesium (scene.verticalExaggeration) autour de l'altitude minimale de la
// zone ; drones, trajectoires, feu et fumée suivent la même formule, sinon ils passeraient sous le sol.
const ex = (y) => (S.hmin == null ? y : S.hmin + (y - S.hmin) * S.exag);
const unex = (y) => (S.hmin == null ? y : S.hmin + (y - S.hmin) / S.exag);
const cart = (x, y, z) => { const [lat, lon] = latlon(x, z); return Cesium.Cartesian3.fromDegrees(lon, lat, ex(y) + S.hOff); };
function applyExag() {
  if (S.hmin == null) return;
  scene.verticalExaggeration = S.exag;
  scene.verticalExaggerationRelativeHeight = S.hmin + S.hOff;
  if (S.contourMat) S.contourMat.uniforms.on = S.layers.contours;
  const sh = S.photoShader;
  if (sh) {
    sh.setUniform("u_shade", S.layers.shade ? 1 : 0);
    sh.setUniform("u_slopes", S.layers.slopes ? 1 : 0);
    sh.setUniform("u_contours", S.layers.contours ? 1 : 0);
  }
}
function setExag(k) {
  if (k === S.exag) return;
  const c = viewer.camera.positionCartographic;
  const real = unex(c.height - S.hOff);                // la caméra garde sa place par rapport au relief
  S.exag = k;
  store.set(EXAG_KEY, String(k));
  renderExag();
  if (S.hmin == null) return;
  applyExag();
  rebuildPositions();
  updateWalls();
  if (!viewer.trackedEntity) {
    const { heading, pitch, roll } = viewer.camera;
    viewer.camera.setView({ destination: Cesium.Cartesian3.fromRadians(c.longitude, c.latitude, ex(real) + S.hOff), orientation: { heading, pitch, roll } });
  }
}
function renderExag() {
  document.querySelectorAll("#exag button").forEach((b) => b.classList.toggle("on", Number(b.dataset.k) === S.exag));
}
const inZone = (lat, lon) => S.grid && lat > S.grid.sud && lat < S.grid.nord && lon > S.grid.ouest && lon < S.grid.est;

// ------------------------------------------------------------------ relief et imagerie
// Relief : Copernicus 30 m du paquet monde dans la zone (le même que la simulation) ; tout autour, le relief
// mondial AWS Terrarium (SRTM / GMTED, tuiles PNG publiques, sans compte), fondu sur 600 m au bord de la
// zone. Sans réseau, le bord de la zone est prolongé et rejoint l'altitude minimale à 20 km (comme avant).
const TERRARIUM = "https://s3.amazonaws.com/elevation-tiles-prod/terrarium";
const TERRARIUM_MAX = 15;                   // dernier niveau servi ; au-delà, la tuile parente est rééchantillonnée
const FADE_M = 600;
const terrCache = new Map();                // "z/x/y" -> Promise<Float32Array | null>, du plus ancien au plus récent

function terrariumTile(z, x, y) {
  const key = `${z}/${x}/${y}`;
  let p = terrCache.get(key);
  if (p) { terrCache.delete(key); terrCache.set(key, p); return p; }
  p = fetch(`${TERRARIUM}/${key}.png`)
    .then((r) => (r.ok ? r.blob() : Promise.reject(new Error(`terrarium ${r.status}`))))
    // valeurs brutes des pixels : pas de conversion de couleur, sinon les altitudes seraient faussées
    .then((b) => createImageBitmap(b, { colorSpaceConversion: "none", premultiplyAlpha: "none" }))
    .then((bmp) => {
      const c = new OffscreenCanvas(256, 256);
      const g = c.getContext("2d", { willReadFrequently: true });
      g.drawImage(bmp, 0, 0);
      const d = g.getImageData(0, 0, 256, 256).data;
      const h = new Float32Array(65536);
      // altitude = R * 256 + G + B / 256 - 32768 ; fonds marins ramenés au niveau de la mer
      for (let i = 0; i < 65536; i++) h[i] = Math.max(0, d[4 * i] * 256 + d[4 * i + 1] + d[4 * i + 2] / 256 - 32768);
      return h;
    })
    .catch(() => null);
  terrCache.set(key, p);
  if (terrCache.size > 300) terrCache.delete(terrCache.keys().next().value);
  return p;
}

// Poids du relief Copernicus : 1 dans la zone, 0 à l'extérieur, fondu sur FADE_M au bord.
function demWeight(lat, lon) {
  const g = S.grid;
  const mlat = S.geo.m_par_deg_lat, mlon = S.geo.m_par_deg_lon;
  const d = Math.min((lat - g.sud) * mlat, (g.nord - lat) * mlat, (lon - g.ouest) * mlon, (g.est - lon) * mlon);
  return Math.min(1, Math.max(0, d / FADE_M));
}

// Relief hors ligne hors de la zone : bord prolongé, rejoignant l'altitude minimale à 20 km.
function edgeHeight(lat, lon) {
  const g = S.grid;
  const dLat = Math.max(g.sud - lat, lat - g.nord, 0) * S.geo.m_par_deg_lat;
  const dLon = Math.max(g.ouest - lon, lon - g.est, 0) * S.geo.m_par_deg_lon;
  const d = Math.hypot(dLat, dLon);
  const h = sampleDem(lat, lon);
  return d > 0 ? h + (S.hmin - h) * Math.min(1, d / 20000) : h;
}

function terrainProvider() {
  // tuiles Web Mercator : une tuile Cesium = une tuile Terrarium (mêmes x, y, niveau)
  const tiling = new Cesium.WebMercatorTilingScheme();
  const N = 65;
  return new Cesium.CustomHeightmapTerrainProvider({
    width: N, height: N, tilingScheme: tiling,
    callback: (x, y, level) => {
      const n = 2 ** level;
      const lats = new Float64Array(N), lons = new Float64Array(N);
      for (let k = 0; k < N; k++) {          // lignes régulières en Mercator, comme le maillage de Cesium
        lons[k] = ((x + k / (N - 1)) / n) * 360 - 180;
        lats[k] = Cesium.Math.toDegrees(Math.atan(Math.sinh(Math.PI * (1 - (2 * (y + k / (N - 1))) / n))));
      }
      const fill = (outside) => {
        const out = new Float32Array(N * N);
        for (let j = 0; j < N; j++) {
          for (let i = 0; i < N; i++) {
            const lat = lats[j], lon = lons[i];
            const w = demWeight(lat, lon);
            let h = w > 0 ? sampleDem(lat, lon) : 0;
            if (w < 1) {
              const o = outside ? outside(i / (N - 1), j / (N - 1)) : edgeHeight(lat, lon);
              h = o + (h - o) * w;
            }
            out[j * N + i] = h;
          }
        }
        return out;
      };
      // tuile entièrement dans la zone (bande de fondu exclue) : relief du paquet monde seul, sans réseau
      if (demWeight(lats[0], lons[0]) >= 1 && demWeight(lats[N - 1], lons[N - 1]) >= 1) return fill(null);
      const zt = Math.min(level, TERRARIUM_MAX);
      const sub = 2 ** (level - zt);
      const tx = Math.floor(x / sub), ty = Math.floor(y / sub);
      return terrariumTile(zt, tx, ty).then((h) => fill(h && ((u, v) => {
        // (u, v) dans la tuile Cesium -> pixel de la tuile Terrarium (centres des pixels), bilinéaire
        const px = Math.min(Math.max(((x + u) / sub - tx) * 256 - 0.5, 0), 255);
        const py = Math.min(Math.max(((y + v) / sub - ty) * 256 - 0.5, 0), 255);
        const c0 = Math.min(Math.floor(px), 254), r0 = Math.min(Math.floor(py), 254);
        const tc = px - c0, tr = py - r0;
        const a = h[r0 * 256 + c0] * (1 - tc) + h[r0 * 256 + c0 + 1] * tc;
        const b = h[(r0 + 1) * 256 + c0] * (1 - tc) + h[(r0 + 1) * 256 + c0 + 1] * tc;
        return a * (1 - tr) + b * tr;
      })));
    },
  });
}

const ESRI = "https://server.arcgisonline.com/ArcGIS/rest/services";
async function setupImagery(zone, meta) {
  const g = meta.grille;
  const rect = Cesium.Rectangle.fromDegrees(g.ouest, g.sud, g.est, g.nord);
  const tiles = (url, maximumLevel, credit) => new Cesium.UrlTemplateImageryProvider({ url, maximumLevel, credit });
  S.imagery.sat = [new Cesium.ImageryLayer(tiles(`${ESRI}/World_Imagery/MapServer/tile/{z}/{y}/{x}`, 18,
    "Imagerie © Esri, Maxar, Earthstar Geographics"))];
  S.imagery.osm = [new Cesium.ImageryLayer(tiles("https://tile.openstreetmap.org/{z}/{x}/{y}.png", 19, "© contributeurs OpenStreetMap"))];
  // relief : image hors ligne de la zone, posée sur le relief ombré mondial d'Esri (pas de vide autour)
  S.imagery.relief = [
    new Cesium.ImageryLayer(tiles(`${ESRI}/Elevation/World_Hillshade/MapServer/tile/{z}/{y}/{x}`, 16, "Relief © Esri"),
      { brightness: 0.55, saturation: 0.6 }),
    new Cesium.ImageryLayer(await Cesium.SingleTileImageryProvider.fromUrl(`/api/world/${zone}/render/relief.png`, { rectangle: rect })),
  ];
  S.fuelLayer = new Cesium.ImageryLayer(await Cesium.SingleTileImageryProvider.fromUrl(`/api/world/${zone}/render/combustible.png`, { rectangle: rect }), { alpha: 0.45, show: false });
  // ombrage et fortes pentes (tools/render_relief.py), drapés sur tous les fonds du globe
  const drape = async (key, alpha, show) => {
    const f = meta.fichiers.rendus[key];
    return f ? new Cesium.ImageryLayer(await Cesium.SingleTileImageryProvider.fromUrl(`/api/world/${zone}/${f}`, { rectangle: rect }), { alpha, show }) : null;
  };
  S.reliefLayers = { shade: await drape("ombrage", 0.9, S.layers.shade), slopes: await drape("pentes", 0.85, S.layers.slopes) };
  S.contourMat = contourMaterial();
  scene.globe.material = S.contourMat;
  // noms des lieux et routes drapés sur le relief (vue « hybride » de Google Earth), sur tous les fonds
  S.refLayers = {
    roads: new Cesium.ImageryLayer(tiles(`${ESRI}/Reference/World_Transportation/MapServer/tile/{z}/{y}/{x}`, 19, "Routes © Esri"),
      { alpha: 0.85, show: S.layers.roads }),
    names: new Cesium.ImageryLayer(tiles(`${ESRI}/Reference/World_Boundaries_and_Places/MapServer/tile/{z}/{y}/{x}`, 19, "Noms © Esri"),
      { show: S.layers.names }),
  };
  S.googleKey = (await CONFIG).google_maps_key || null;
  if (S.googleKey) S.imagery.photo = [];            // pas d'imagerie : le maillage Google porte ses textures
  $("img-photo").hidden = !S.googleKey;
  await setImagery(S.imagery[S.imageryName] ? S.imageryName : S.googleKey ? "photo" : "sat");
}

async function setImagery(name) {
  S.imageryName = name;
  store.set(IMG_KEY, name);
  const layers = viewer.imageryLayers;
  layers.removeAll(false);
  for (const l of S.imagery[name]) layers.add(l);
  for (const [k, l] of Object.entries(S.reliefLayers || {})) {
    if (l) { layers.add(l); l.show = S.layers[k] && !(k === "shade" && name === "relief"); }   // fond « Relief » déjà ombré
  }
  if (S.fuelLayer) { layers.add(S.fuelLayer); S.fuelLayer.show = S.layers.fuel; }
  for (const [k, l] of Object.entries(S.refLayers || {})) { layers.add(l); l.show = S.layers[k]; }
  if (typeof fireLayer !== "undefined" && fireLayer) layers.add(fireLayer);   // le feu reste au-dessus du fond
  document.querySelectorAll("#imagery button").forEach((b) => b.classList.toggle("on", b.dataset.img === name));
  await setPhoto(name === "photo");
}

// Courbes de niveau dessinées par la carte graphique sur le globe : tous les 50 m, plus marquées tous les 100 m ;
// les courbes intermédiaires s'effacent quand elles seraient trop serrées à l'écran.
function contourMaterial() {
  return new Cesium.Material({ translucent: true, fabric: { uniforms: { on: true, color: new Cesium.Color(1, 0.91, 0.74, 1) }, source: `
    float contourLine(float h, float dh, float gap, float width) {
      float d = abs(fract(h / gap - 0.5) - 0.5) * gap / dh;
      return (1.0 - smoothstep(width - 0.5, width + 0.5, d)) * smoothstep(5.0, 11.0, gap / dh);
    }
    czm_material czm_getMaterial(czm_materialInput m) {
      czm_material mat = czm_getDefaultMaterial(m);
      float h = m.height;
      float dh = max(fwidth(h), 0.001);
      float a = max(0.4 * contourLine(h, dh, 50.0, 0.5), 0.7 * contourLine(h, dh, 100.0, 0.9));
      mat.diffuse = color.rgb;
      mat.alpha = on ? a : 0.0;
      return mat;
    }` } });
}

// Relief de la simulation lissé (deux passes de moyenne 5 x 5) : courbes de niveau régulières.
function smoothDem() {
  const W = S.grid.colonnes, H = S.grid.lignes;
  let src = Float32Array.from(S.dem);
  const blur = (from, step, n, stride, count) => {
    const to = new Float32Array(from.length);
    for (let k = 0; k < count; k++) {
      for (let i = 0; i < n; i++) {
        let sum = 0;
        for (let j = -2; j <= 2; j++) sum += from[k * stride + Math.min(n - 1, Math.max(0, i + j)) * step];
        to[k * stride + i * step] = sum / 5;
      }
    }
    return to;
  };
  for (let pass = 0; pass < 2; pass++) src = blur(blur(src, 1, W, W, H), W, H, 1, W);
  return { data: src, W, H };
}

// Même relief (ombrage, pentes, courbes) sur le maillage Google, où les calques drapés sont impossibles : chaque
// pixel retrouve sa latitude et sa longitude, et lit les images du paquet monde. Les courbes viennent du relief de
// la simulation, pas du maillage, dont les arbres et les toits les hacheraient.
function photoShader() {
  const g = S.grid, rendus = S.wmeta.fichiers.rendus;
  if (!rendus.pentes) return undefined;                // paquet monde plus ancien
  const rad = Cesium.Math.toRadians;
  const tex = (k) => new Cesium.TextureUniform({ url: `/api/world/${S.geo.zone}/${rendus[k]}`, repeat: false });
  const dem = smoothDem();
  const F = Cesium.UniformType.FLOAT, V2 = Cesium.UniformType.VEC2, T = Cesium.UniformType.SAMPLER_2D;
  return new Cesium.CustomShader({
    uniforms: {
      u_tShade: { type: T, value: tex("ombrage") },
      u_tSlopes: { type: T, value: tex("pentes") },
      u_tDem: { type: T, value: new Cesium.TextureUniform({ typedArray: dem.data, width: dem.W, height: dem.H, repeat: false,
        pixelFormat: Cesium.PixelFormat.RED, pixelDatatype: Cesium.PixelDatatype.FLOAT,
        minificationFilter: Cesium.TextureMinificationFilter.NEAREST, magnificationFilter: Cesium.TextureMagnificationFilter.NEAREST }) },
      u_demSize: { type: V2, value: new Cesium.Cartesian2(dem.W, dem.H) },
      u_min: { type: V2, value: new Cesium.Cartesian2(rad(g.ouest), rad(g.sud)) },
      u_size: { type: V2, value: new Cesium.Cartesian2(rad(g.est - g.ouest), rad(g.nord - g.sud)) },
      u_shade: { type: F, value: 1 }, u_slopes: { type: F, value: 1 }, u_contours: { type: F, value: 1 },
    },
    fragmentShaderText: `
      float contourLine(float h, float dh, float gap, float width) {
        float d = abs(fract(h / gap - 0.5) - 0.5) * gap / dh;
        return (1.0 - smoothstep(width - 0.5, width + 0.5, d)) * smoothstep(5.0, 11.0, gap / dh);
      }
      float demAt(vec2 uv) {                             // interpolation bilinéaire entre les cellules de 30 m
        vec2 c = uv * u_demSize - 0.5, i = floor(c), f = c - i;
        vec2 px = 1.0 / u_demSize, o = (i + 0.5) * px;
        return mix(mix(texture(u_tDem, o).r, texture(u_tDem, o + vec2(px.x, 0.0)).r, f.x),
                   mix(texture(u_tDem, o + vec2(0.0, px.y)).r, texture(u_tDem, o + px).r, f.x), f.y);
      }
      void fragmentMain(FragmentInput fsInput, inout czm_modelMaterial material) {
        vec3 p = fsInput.attributes.positionWC;
        float lat = atan(p.z, length(p.xy) * 0.99330562);
        vec2 uv = (vec2(atan(p.y, p.x), lat) - u_min) / u_size;
        if (uv.x < 0.0 || uv.x > 1.0 || uv.y < 0.0 || uv.y > 1.0) return;
        vec3 col = pow(max(material.diffuse, vec3(0.0)), vec3(1.0 / 2.2));   // mélanges dans l'espace de l'écran
        vec4 s = texture(u_tShade, uv);
        col = mix(col, s.rgb, s.a * 0.7 * u_shade);
        vec4 q = texture(u_tSlopes, uv);
        col = mix(col, q.rgb, q.a * 0.75 * u_slopes);
        float h = demAt(vec2(uv.x, 1.0 - uv.y));        // relief rangé du nord au sud
        float dh = max(fwidth(h), 0.001);
        float a = max(0.4 * contourLine(h, dh, 50.0, 0.5), 0.7 * contourLine(h, dh, 100.0, 0.9));
        col = mix(col, vec3(1.0, 0.91, 0.74), a * u_contours);
        material.diffuse = pow(col, vec3(2.2));
      }`,
  });
}

// ------------------------------------------------------------------ fond photoréaliste (Google)
// Maillage 3D texturé de Google (bâtiments, arbres, relief) à la place du globe Cesium. Les calques d'imagerie
// (feu drapé, noms, routes, combustible) ne se posent que sur le globe : en photoréaliste, le feu est dessiné
// en primitives plaquées sur le maillage (firePrimitive) et les calques Esri sont indisponibles.
async function googleTileset() {
  Cesium.GoogleMaps.defaultApiKey = S.googleKey;
  tuneRequests();   // vue principale + deux vues drone sur le même serveur de tuiles
  const ts = await Cesium.createGooglePhotorealistic3DTileset(undefined, {
    maximumScreenSpaceError: 8,          // un peu plus fin que le réglage par défaut (16) : net à 100 m du sol
    preloadFlightDestinations: true,     // tuiles de destination chargées pendant les vols de caméra
    // en suivi de drone, la caméra ne s'arrête jamais : tuiles fines chargées malgré le mouvement
    cullRequestsWhileMoving: false, foveatedScreenSpaceError: false,
  });
  return ts;
}

async function setPhoto(on) {
  if (on && !S.googleKey) on = false;
  if (on && !S.tileset) {
    try { S.tileset = scene.primitives.add(await googleTileset()); }
    catch (err) { console.warn("Tuiles 3D Google indisponibles :", err); toastMsg("Tuiles 3D Google indisponibles : fond satellite"); await setImagery("sat"); return; }
  }
  const changed = on !== S.photo;
  S.photo = on;
  if (S.tileset) {
    S.tileset.show = on;
    if (on && !S.photoShader && S.wmeta) { S.photoShader = photoShader(); S.tileset.customShader = S.photoShader; applyExag(); }
  }
  scene.globe.show = !on;
  document.body.classList.toggle("photo", on);
  if (!changed) return;
  S.hOff = on ? (S.hOffMeasured ?? GEOID_GUESS) : 0;
  applyExag();
  rebuildPositions();
  if (on && S.hOffMeasured == null) calibrateHeight();
}

// Écart maillage Google / relief Copernicus, mesuré autour de la base (là où les drones se posent).
// Le maillage comprend arbres et bâtiments : on garde le quart le plus bas des mesures.
async function calibrateHeight() {
  const b = S.meta?.drone_base?.center || (S.meta?.places || []).find((p) => p.kind === "base")?.center;
  if (!b || !S.tileset) return;
  const pts = [];
  for (const dx of [-60, -30, 0, 30, 60]) for (const dz of [-60, -30, 0, 30, 60]) pts.push([b[0] + dx, b[1] + dz]);
  try {
    const cartos = pts.map(([x, z]) => { const [lat, lon] = latlon(x, z); return Cesium.Cartographic.fromDegrees(lon, lat); });
    const res = await scene.sampleHeightMostDetailed(cartos, [...S.drones.values()].map((d) => d.entity));
    // hauteurs mesurées sur le maillage étiré : ramenées à la hauteur réelle
    const rel = S.hmin + S.hOff;
    const diffs = res.map((c, i) => (c && Number.isFinite(c.height) ? (c.height - rel) / S.exag + rel - groundAt(...pts[i]) : null))
      .filter((v) => v != null && Math.abs(v - GEOID_GUESS) < 60).sort((a, b) => a - b);
    if (diffs.length < 5) return;
    S.hOffMeasured = Math.round(diffs[Math.floor(diffs.length * 0.25)] * 10) / 10;
    PIP.feed.setHOff(S.hOffMeasured);   // vues drone calées comme la vue principale
    console.info(`Écart maillage Google / relief : ${S.hOffMeasured} m (${diffs.length} mesures)`);
    if (S.photo && Math.abs(S.hOffMeasured - S.hOff) > 0.3) { S.hOff = S.hOffMeasured; applyExag(); rebuildPositions(); }
  } catch (err) { console.warn("calage des hauteurs", err); }
}

// Après un changement de fond (écart de hauteur différent) : objets fixes et traînées replacés.
function rebuildPositions() {
  if (!S.meta) return;
  addPlaces();
  addPeaks();
  buildBase();
  for (const d of S.drones.values()) { d.trail = d.trailXYZ.map((p) => cart(...p)); d.wallDirty = true; }
  S.fireDirty = true;
  for (const id of [...zoneMarks.keys()]) dropZone(id);      // quadrillage redessiné à la bonne hauteur
  if (S.tele) { drawIncidents(S.tele); drawZones(S.tele); }
}

// Point du sol (ou du maillage) sous une position de l'écran.
function pickGround(win) {
  if (S.photo && scene.pickPositionSupported) {
    const p = scene.pickPosition(win);
    if (p) return p;
  }
  return scene.globe.pick(viewer.camera.getPickRay(win), scene);
}

// En photoréaliste, le globe masqué ne retient plus la caméra : elle reste à 20 m au-dessus du relief.
scene.preRender.addEventListener(() => {
  if (!S.photo || !S.dem || viewer.trackedEntity || orbit) return;
  const c = viewer.camera.positionCartographic;
  const lat = Cesium.Math.toDegrees(c.latitude), lon = Cesium.Math.toDegrees(c.longitude);
  if (!inZone(lat, lon)) return;
  const min = ex(sampleDem(lat, lon)) + S.hOff + 20;
  if (c.height < min) viewer.camera.setView({ destination: Cesium.Cartesian3.fromRadians(c.longitude, c.latitude, min) });
});

function toastMsg(text) {
  const t = document.createElement("div");
  t.className = "toast";
  t.textContent = text;
  $("toasts").appendChild(t);
  setTimeout(() => t.remove(), 4000);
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
  PIP.feed.setGeo(S.geo, S.meta);
  const zone = S.geo.zone;
  const wm = await fetch(`/api/world/${zone}/meta.json`).then((x) => x.json());
  S.grid = wm.grille;
  S.hmin = wm.altitude.min;
  S.wmeta = wm;
  S.dem = new Int16Array(await fetch(`/api/world/${zone}/render/dem.bin`).then((x) => x.arrayBuffer()));
  $("zone-name").textContent = `${wm.nom} — relief Copernicus 30 m`;
  $("empty").hidden = true;
  viewer.terrainProvider = terrainProvider();
  applyExag();
  await setupImagery(zone, wm);
  S.peaks = wm.fichiers.rendus.sommets
    ? (await fetch(`/api/world/${zone}/${wm.fichiers.rendus.sommets}`).then((x) => x.json()).catch(() => ({ features: [] }))).features : [];
  const fg = S.meta.fire_grid;
  S.fireTruth = new Uint8Array(fg.w * fg.h);
  S.fireKnown = new Uint8Array(fg.w * fg.h);
  addPlaces();
  addPeaks();
  buildBase();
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
  const built = !!S.meta.drone_base;          // base et postes dessinés en 3D (buildBase) : étiquette seule
  for (const p of S.meta.places || []) {
    if (!p.center || p.kind === "lake") continue;
    const [x, z] = p.center;
    const y = groundAt(x, z);
    const ours = p.kind === "base" || p.kind === "drone_post";
    placeEntities.push(viewer.entities.add({
      position: cart(x, y + (p.kind === "base" ? (built ? 22 : 12) : p.kind === "drone_post" && built ? 7 : 4), z),
      point: built && ours ? undefined : { pixelSize: p.kind === "base" ? 9 : 6,
        color: Cesium.Color.fromCssColorString(ours ? "#44c2d8" : "#d8d0bd"),
        outlineColor: Cesium.Color.BLACK, outlineWidth: 1, disableDepthTestDistance: 3000 },
      label: { text: p.name, font: "12px Segoe UI, sans-serif", fillColor: Cesium.Color.WHITE, showBackground: true,
        backgroundColor: Cesium.Color.fromCssColorString("rgba(12,17,19,.75)"), pixelOffset: new Cesium.Cartesian2(0, built && ours ? 0 : -18),
        scale: 0.9, distanceDisplayCondition: new Cesium.DistanceDisplayCondition(0, 25000), disableDepthTestDistance: 3000 },
    }));
    if (p.kind === "base" && !built) {   // simulation ancienne (sans disposition de la base) : mât seul
      placeEntities.push(viewer.entities.add({
        position: cart(x, y + 5, z), cylinder: { length: 10, topRadius: 0.4, bottomRadius: 0.6, material: Cesium.Color.LIGHTGRAY },
      }));
    }
  }
}

// ------------------------------------------------------------------ base drones et postes de Largueurs
// Comme la base de la version Godot, en réaliste et à l'échelle : aire bétonnée drapée sur le relief, un plot
// (dalle, cercle jaune, H) sous chaque drone à sa place d'origine, bâtiment du poste de commandement au nord de
// l'aire (conteneur d'échange de batteries, panneaux solaires), mât radio de la station sol à sa position réelle,
// manche à air orientée selon le vent. Postes de Largueurs : plot, armoire chargeur + passerelle, panneau, mât.
const MODEL = (name) => `/static/models/${name}.glb`;
// Sommets : altitude réelle (pas l'altitude étirée)
const peakEntities = [];
function addPeaks() {
  for (const e of peakEntities) viewer.entities.remove(e);
  peakEntities.length = 0;
  if (!S.layers.peaks) return;
  for (const f of S.peaks || []) {
    const [lon, lat] = f.geometry.coordinates, { alt, nom } = f.properties;
    peakEntities.push(viewer.entities.add({
      position: Cesium.Cartesian3.fromDegrees(lon, lat, ex(alt + 12) + S.hOff),
      label: { text: `▲ ${nom ? `${nom} · ` : ""}${alt} m`, font: "600 12px Segoe UI, sans-serif", fillColor: Cesium.Color.WHITE,
        outlineColor: Cesium.Color.BLACK, outlineWidth: 3, style: Cesium.LabelStyle.FILL_AND_OUTLINE, scale: 0.95,
        verticalOrigin: Cesium.VerticalOrigin.BOTTOM, disableDepthTestDistance: 2500,
        distanceDisplayCondition: new Cesium.DistanceDisplayCondition(0, 28000) },
    }));
  }
}

const baseEntities = [];
function buildBase() {
  for (const e of baseEntities) viewer.entities.remove(e);
  baseEntities.length = 0;
  const b = S.meta.drone_base;
  if (!b) return;
  const add = (o) => baseEntities.push(viewer.entities.add(o));
  const model = (name, x, z, extra = {}) => add({ position: cart(x, groundAt(x, z), z), ...extra,
    model: { uri: MODEL(name), minimumPixelSize: 0, enableVerticalExaggeration: false, shadows: Cesium.ShadowMode.DISABLED, ...extra.model } });
  const apron = (x0, z0, x1, z1, color) => {
    const [n, w] = latlon(x0, z0), [s, e] = latlon(x1, z1);
    add({ rectangle: { coordinates: Cesium.Rectangle.fromDegrees(w, s, e, n), material: color,
      classificationType: Cesium.ClassificationType.BOTH } });
  };
  const concrete = Cesium.Color.fromCssColorString("#a19f97").withAlpha(0.96);

  if (b.pads.length) {
    const xs = b.pads.map((p) => p[0]), zs = b.pads.map((p) => p[1]);
    const x0 = Math.min(...xs) - 7, x1 = Math.max(...xs) + 7, z0 = Math.min(...zs) - 10, z1 = Math.max(...zs) + 6;
    apron(x0, z0, x1, z1, concrete);
    model("base_pc", (x0 + x1) / 2 - 4, z0 - 4);                 // façade sud (porte) tournée vers l'aire
    const sx = x1 + 4, sz = (z0 + z1) / 2;
    const sockPos = cart(sx, groundAt(sx, sz), sz);
    model("manche_a_air", sx, sz, { orientation: new Cesium.CallbackProperty(() => Cesium.Transforms.headingPitchRollQuaternion(
      sockPos, new Cesium.HeadingPitchRoll(Cesium.Math.toRadians(S.tele?.world?.wind_dir_deg ?? 0), 0, 0)), false) });
  }
  for (const [x, z] of b.pads) model("plot", x, z);
  model("mat_radio", b.center[0], b.center[1], { model: { scale: (b.mast_h || 10) / 10 } });
  for (const p of b.posts || []) {
    apron(p.x - 3, p.z - 4.2, p.x + 3 + 4 * Math.max(0, p.pads.length - 1), p.z + 2.6, concrete);
    model("poste", p.x, p.z);
    for (const [x, z] of p.pads) model("plot", x, z);
  }
}

// ------------------------------------------------------------------ drones
// Modèles à l'échelle réelle (tools/make_drone_models.py) ; agrandis à l'écran quand ils sont loin pour rester
// visibles. Hélices : pales au sol, disque flou en vol. Contour de couleur seulement pour le drone sélectionné.
const PARKED = new Set(["IDLE", "SWAP", "CHARGING", "TRANSPORT", "RELAY_LANDED"]);
const SCALE_ON = new Cesium.Cartesian3(1, 1, 1), SCALE_OFF = new Cesium.Cartesian3(1e-3, 1e-3, 1e-3);
function droneEntity(u) {
  const color = Cesium.Color.fromCssColorString(ROLE_COLOR[u.role] || "#cccccc");
  // [x, y, z, cap] rejoués sur l'horloge de la simulation ; traînée : positions brutes (trailXYZ) et converties
  const d = { track: new Track(3), data: u, trail: [], trailXYZ: [], color };
  d.track.push(clock.latest ?? 0, [u.x, u.y, u.z, u.heading || 0]);
  const pos = new Cesium.CallbackProperty(() => interp(d), false);
  const parked = () => PARKED.has(d.data.state);
  const nodeScale = (visible) => new Cesium.NodeTransformationProperty({
    scale: new Cesium.CallbackProperty(() => (visible() ? SCALE_ON : SCALE_OFF), false) });
  d.entity = viewer.entities.add({
    id: `drone:${u.id}`, position: pos,
    orientation: new Cesium.CallbackProperty(() => {
      const p = interp(d);
      return Cesium.Transforms.headingPitchRollQuaternion(p, new Cesium.HeadingPitchRoll(Cesium.Math.toRadians(heading(d)), 0, 0));
    }, false),
    model: { uri: MODEL(u.role), minimumPixelSize: 30, enableVerticalExaggeration: false, maximumScale: 4000, silhouetteColor: color,
      silhouetteSize: new Cesium.CallbackProperty(() => (S.selected === d.data.id ? 2 : 0), false),
      nodeTransformations: { blades: nodeScale(parked), blur: nodeScale(() => !parked()) } },
    label: { text: u.id, font: "600 12px Consolas, monospace", fillColor: color, showBackground: true,
      backgroundColor: Cesium.Color.fromCssColorString("rgba(8,12,14,.8)"), pixelOffset: new Cesium.Cartesian2(0, -30),
      disableDepthTestDistance: Number.POSITIVE_INFINITY, distanceDisplayCondition: new Cesium.DistanceDisplayCondition(0, 40000),
      // drones posés à la base : pas d'étiquette (elles se superposent), sauf le drone sélectionné
      show: new Cesium.CallbackProperty(() => !["IDLE", "SWAP"].includes(d.data.state) || S.selected === d.data.id, false) },
    viewFrom: new Cesium.Cartesian3(-90, -90, 60),
  });
  // trajectoire façon Google Earth : trait plein, épais, liseré sombre lisible sur n'importe quel fond ;
  // la dernière portion rejoint la position affichée du drone (pas de trou derrière lui)
  d.trailEntity = viewer.entities.add({
    polyline: { positions: new Cesium.CallbackProperty(() => (d.trail.length ? [...d.trail, interp(d)] : d.trail), false), width: 4,
      material: new Cesium.PolylineOutlineMaterialProperty({ color: color.withAlpha(0.95), outlineColor: Cesium.Color.fromCssColorString("#0b1214").withAlpha(0.75), outlineWidth: 1.2 }),
      show: new Cesium.CallbackProperty(() => S.layers.trails && d.trail.length > 0, false) },
  });
  // « rideau » d'altitude sous la trajectoire : se lit comme le profil du vol (reconstruit une fois par seconde)
  d.wallEntity = viewer.entities.add({ show: false, wall: { material: color.withAlpha(0.16), outline: false } });
  d.goalEntity = viewer.entities.add({
    polyline: { positions: new Cesium.CallbackProperty(() => goalLine(d), false), width: 1.5,
      material: new Cesium.PolylineDashMaterialProperty({ color: color.withAlpha(0.7), dashLength: 12 }),
      show: new Cesium.CallbackProperty(() => S.layers.trails && !!d.data.goal, false) },
  });
  return d;
}

function interp(d) {
  const p = d.track.at(clock.now());
  return cart(p[0], p[1], p[2]);
}
function heading(d) {
  return d.track.at(clock.now())[3] ?? 0;
}
function goalLine(d) {
  const g = d.data.goal;
  if (!g) return [];
  return [interp(d), cart(g[0], groundAt(g[0], g[1]) + 5, g[1])];
}

function updateDrones(t) {
  const T = clock.latest ?? 0;
  const seen = new Set();
  for (const u of t.units || []) {
    if (u.kind !== "drone") continue;
    seen.add(u.id);
    let d = S.drones.get(u.id);
    if (!d) { d = droneEntity(u); S.drones.set(u.id, d); }
    d.track.push(T, [u.x, u.y, u.z, u.heading || 0]);
    d.data = u;
    const flying = !["IDLE", "SWAP"].includes(u.state);
    const last = d.trailXYZ[d.trailXYZ.length - 1];
    if (!flying) { if (d.trail.length) { d.trail = []; d.trailXYZ = []; d.wallDirty = true; } }
    else if (!last || Math.hypot(u.x - last[0], u.y - last[1], u.z - last[2]) > 12) {
      d.trailXYZ.push([u.x, u.y, u.z]);
      d.trail.push(cart(u.x, u.y, u.z));
      if (d.trailXYZ.length > 300) { d.trailXYZ.shift(); d.trail.shift(); }
      d.wallDirty = true;
    }
  }
  for (const [id, d] of S.drones) {
    if (!seen.has(id)) {
      for (const e of [d.entity, d.trailEntity, d.goalEntity, d.wallEntity]) viewer.entities.remove(e);
      S.drones.delete(id);
    }
  }
  if (FOLLOW && !S.followed && unit(FOLLOW)) { S.followed = true; select(FOLLOW, true); }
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
const vehColor = (u) => VEH_COLOR[u.kind === "patrol" ? u.service : u.kind] || "#dddddd";
const VEH_NAME = { fire_truck: "Camion-citerne feux de forêt", garde: "4x4 des gardes forestiers", police: "Voiture de police",
  mobile_base: "Base avancée mobile", ambulance: "Ambulance", log_truck: "Grumier", poacher_van: "Camionnette (braconniers)" };
const vehName = (u) => VEH_NAME[u.kind === "patrol" ? u.service : u.kind] || u.kind;
const vehicles = new Map();
const crew = scene.primitives.add(new Cesium.PointPrimitiveCollection());

function updateVehicles(t) {
  const T = clock.latest ?? 0;
  const seen = new Set();
  for (const u of t.units || []) {
    if (u.kind === "drone" || (!u.known && S.view !== "truth")) continue;   // braconniers non repérés
    seen.add(u.id);
    const col = Cesium.Color.fromCssColorString(vehColor(u));
    let v = vehicles.get(u.id);
    if (!v) {
      v = { track: new Track(3), data: u };
      v.entity = viewer.entities.add({
        id: `veh:${u.id}`,
        position: new Cesium.CallbackProperty(() => interp(v), false),
        orientation: new Cesium.CallbackProperty(() => Cesium.Transforms.headingPitchRollQuaternion(interp(v),
          new Cesium.HeadingPitchRoll(Cesium.Math.toRadians(heading(v)), 0, 0)), false),
        model: { uri: modelUri(u), minimumPixelSize: 0, enableVerticalExaggeration: false,
          distanceDisplayCondition: new Cesium.DistanceDisplayCondition(0, 1500) },
        viewFrom: new Cesium.Cartesian3(-55, -55, 45),
        point: { pixelSize: 11, color: col, outlineColor: Cesium.Color.BLACK, outlineWidth: 2, disableDepthTestDistance: 2500,
          distanceDisplayCondition: new Cesium.DistanceDisplayCondition(150, 1e7) },
        label: { text: u.id, font: "600 11px Consolas, monospace", fillColor: col, showBackground: true,
          backgroundColor: Cesium.Color.fromCssColorString("rgba(8,12,14,.8)"), pixelOffset: new Cesium.Cartesian2(0, -20),
          disableDepthTestDistance: Number.POSITIVE_INFINITY, distanceDisplayCondition: new Cesium.DistanceDisplayCondition(0, 30000) },
      });
      vehicles.set(u.id, v);
    }
    v.track.push(T, [u.x, u.y - 1.5, u.z, u.heading || 0]);
    v.data = u;
    const text = `${u.id} · ${VEH_STATES[u.state] || u.state}`;
    if (v.text !== text) { v.entity.label.text = text; v.text = text; }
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
  if (fireBusy || !S.fireTruth || !S.grid) return;     // carte encore en chargement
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
    // photoréaliste (et vue drone) : cellules plaquées sur le maillage ; globe : calque d'imagerie drapé
    const fireOn = any && S.layers.fire;
    await GROUND_READY;
    groundFire(FIRE_PRIM.main, scene, fireOn && S.photo ? src : null);
    // calque drapé : le nouveau est ajouté avant de retirer l'ancien (pas de clignotement)
    if (fireLayerOld) { viewer.imageryLayers.remove(fireLayerOld, true); fireLayerOld = null; }
    if (fireOn && !S.photo) {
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

// Feu plaqué sur le relief ou le maillage 3D : une bande par suite de cellules de même état sur une ligne
// (bien moins d'objets qu'une cellule chacune). La nouvelle primitive remplace l'ancienne une fois prête.
const FIRE_PRIM = { main: { cur: null, next: null } };
const FIRE_COL = { 2: Cesium.Color.fromCssColorString("#ff6a1c").withAlpha(0.7), 3: Cesium.Color.fromCssColorString("#1e140f").withAlpha(0.72) };
function groundFire(slot, sc, src) {
  if (!src) {
    for (const k of ["cur", "next"]) if (slot[k]) { sc.primitives.remove(slot[k]); slot[k] = null; }
    slot.want = undefined;
    return;
  }
  // une primitive est en cours de préparation (géométrie calculée en tâche de fond) : on attend qu'elle soit
  // prête plutôt que de la remplacer, sinon un feu qui évolue sans cesse ne s'afficherait jamais
  if (slot.next) { slot.want = src; return; }
  const fg = S.meta.fire_grid;
  const [ox, oz] = fg.origin;
  const inst = [];
  for (let r = 0; r < fg.h; r++) {
    const row = r * fg.w;
    for (let c = 0; c < fg.w;) {
      const s = src[row + c];
      if (!FIRE_COL[s]) { c++; continue; }
      let e = c;
      while (e + 1 < fg.w && src[row + e + 1] === s) e++;
      const [n, w] = latlon(ox + c * fg.cell, oz + r * fg.cell);
      const [so, ea] = latlon(ox + (e + 1) * fg.cell, oz + (r + 1) * fg.cell);
      inst.push(new Cesium.GeometryInstance({
        geometry: new Cesium.RectangleGeometry({ rectangle: Cesium.Rectangle.fromDegrees(w, so, ea, n) }),
        attributes: { color: Cesium.ColorGeometryInstanceAttribute.fromColor(FIRE_COL[s]) },
      }));
      c = e + 1;
    }
  }
  if (!inst.length) { if (slot.cur) { sc.primitives.remove(slot.cur); slot.cur = null; } return; }
  const prim = new Cesium.GroundPrimitive({
    geometryInstances: inst, classificationType: Cesium.ClassificationType.BOTH,
    appearance: new Cesium.PerInstanceColorAppearance({ flat: true, translucent: true }),
  });
  slot.next = sc.primitives.add(prim);
  const swap = sc.postRender.addEventListener(() => {
    if (slot.next !== prim) { swap(); return; }   // remplacée entre-temps
    if (!prim.ready) return;
    if (slot.cur) sc.primitives.remove(slot.cur);
    slot.cur = prim;
    slot.next = null;
    swap();
    if (slot.want !== undefined) { const w = slot.want; slot.want = undefined; groundFire(slot, sc, w); }
  });
}

function drawSmoke(plumes) {
  smoke.removeAll();
  if (!S.layers.smoke) return;
  const targets = [smoke];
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
      const puff = {
        position: cart(x, g + h, z), image: SMOKE_IMG, sizeInMeters: true, width: size, height: size,
        color: new Cesium.Color(shade, shade, shade * 0.98, 0.55 * (1 - 0.75 * f)),
      };
      for (const c of targets) c.add(puff);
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
          classificationType: Cesium.ClassificationType.BOTH },   // sans hauteur : plaquée sur le relief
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
    // liaisons entre drones (bleu) et demandes d'aide (jaune)
    const line = (a, b, css, alpha, width) => {
      const da = S.drones.get(a), db = S.drones.get(b);
      if (!da || !db) return;
      incEntities.push(viewer.entities.add({ polyline: { positions: [interp(da), interp(db)], width, arcType: Cesium.ArcType.NONE,
        material: new Cesium.PolylineDashMaterialProperty({ color: Cesium.Color.fromCssColorString(css).withAlpha(alpha), dashLength: 10 }) } }));
    };
    for (const [a, b] of t.radio.mesh?.links || []) line(a, b, "#6fd3ff", S.selected === a || S.selected === b ? 0.9 : 0.35, 1);
    for (const r of t.radio.mesh?.requests || []) {
      if (r.status !== "negociation" && r.status !== "acceptee") continue;
      for (const h of r.asking ? [...r.helpers, r.asking] : r.helpers) line(r.by, h, "#ffd24d", 0.95, 2.5);
    }
  }
}

// ------------------------------------------------------------------ quadrillage des patrouilles
// Mailles plaquées sur le relief (vertes une fois vérifiées) et trajectoire prévue, à la hauteur de vol au-dessus du
// relief : partie restante en pointillé blanc, partie parcourue à la couleur du drone.
const zoneMarks = new Map();      // id -> {prim, next, key, ents, lkey, tip}
const ZONE_DONE = Cesium.Color.fromCssColorString("#57d98a").withAlpha(0.28);
function dropZone(id) {
  const m = zoneMarks.get(id);
  if (!m) return;
  for (const k of ["cur", "next"]) if (m[k]) scene.primitives.remove(m[k]);
  for (const e of m.ents) viewer.entities.remove(e);
  zoneMarks.delete(id);
}
function flightLine(pts, agl) {
  const out = [];
  for (let i = 0; i < pts.length; i++) {
    const [x, z] = pts[i];
    if (i) {
      const [px, pz] = pts[i - 1], n = Math.max(1, Math.ceil(Math.hypot(x - px, z - pz) / 90));
      for (let k = 1; k < n; k++) { const a = px + ((x - px) * k) / n, b = pz + ((z - pz) * k) / n; out.push(cart(a, groundAt(a, b) + agl, b)); }
    }
    out.push(cart(x, groundAt(x, z) + agl, z));
  }
  return out;
}
function zoneCells(z, color) {
  const inst = z.cells.map(([x, zz], i) => {
    const h = (z.step / 2) * 0.95, ca = Math.cos(z.angle) * h, sa = Math.sin(z.angle) * h;
    const pts = [[x - ca + sa, zz - sa - ca], [x + ca + sa, zz + sa - ca], [x + ca - sa, zz + sa + ca], [x - ca - sa, zz - sa + ca]];
    const deg = pts.flatMap(([px, pz]) => { const [lat, lon] = latlon(px, pz); return [lon, lat]; });
    return new Cesium.GeometryInstance({
      geometry: new Cesium.PolygonGeometry({ polygonHierarchy: new Cesium.PolygonHierarchy(Cesium.Cartesian3.fromDegreesArray(deg)) }),
      attributes: { color: Cesium.ColorGeometryInstanceAttribute.fromColor(z.done[i] === "1" ? ZONE_DONE : color.withAlpha(0.12)) } });
  });
  return new Cesium.GroundPrimitive({ geometryInstances: inst, classificationType: Cesium.ClassificationType.BOTH,
    appearance: new Cesium.PerInstanceColorAppearance({ flat: true, translucent: true }) });
}
function drawZones(t) {
  if (!S.grid || !S.layers.zones) { for (const id of [...zoneMarks.keys()]) dropZone(id); return; }
  const seen = new Set();
  for (const z of t.patrols || []) {
    seen.add(z.id);
    const d = S.drones.get(z.drone);
    const color = Cesium.Color.fromCssColorString(ROLE_COLOR[d?.data.role] || "#44c2d8");
    let m = zoneMarks.get(z.id);
    const shape = `${z.cells.length}|${z.path.length}|${z.path[0] || ""}`;
    if (m && m.shape !== shape) { dropZone(z.id); m = null; }
    if (!m) { m = { cur: null, next: null, key: null, ents: [], lkey: null, shape }; zoneMarks.set(z.id, m); }
    const key = `${z.done}`;
    if (z.cells.length && m.key !== key && !m.next) {            // nouvelles mailles vérifiées : remplacées une fois prêtes
      m.key = key;
      GROUND_READY.then(() => {
        if (zoneMarks.get(z.id) !== m || m.next) return;
        const prim = m.next = scene.primitives.add(zoneCells(z, color));
        const off = scene.postRender.addEventListener(() => {
          if (m.next !== prim || prim.isDestroyed()) { off(); return; }
          if (!prim.ready) return;
          if (m.cur) scene.primitives.remove(m.cur);
          m.cur = prim;
          m.next = null;
          off();
        });
      });
    }
    const agl = { sentinelle: 120, eclaireur: 80 }[d?.data.role] || 60;
    const n = z.done.split("1").length - 1;
    const lkey = `${z.wp}|${n}|${z.status}|${S.exag}|${S.hOff}`;
    if (m.lkey === lkey) continue;
    m.lkey = lkey;
    for (const e of m.ents) viewer.entities.remove(e);
    m.ents = [];
    const add = (o) => m.ents.push(viewer.entities.add(o));
    const live = z.status === "en cours" && z.phase === "balayage";
    if (z.wp > 0) add({ polyline: { positions: flightLine(z.path.slice(0, z.wp), agl), width: 2, arcType: Cesium.ArcType.NONE, material: color.withAlpha(0.35) } });
    const left = z.path.slice(Math.max(0, z.wp - (live ? 1 : 0)));
    if (left.length > 1) {
      add({ polyline: { positions: flightLine(left, agl), width: 2.5, arcType: Cesium.ArcType.NONE,
        material: new Cesium.PolylineDashMaterialProperty({ color: Cesium.Color.WHITE.withAlpha(live ? 0.9 : 0.4), dashLength: 16 }) } });
    }
    const [cx, cz] = z.cells.length ? z.cells.reduce((s, c) => [s[0] + c[0] / z.cells.length, s[1] + c[1] / z.cells.length], [0, 0]) : z.path[0];
    add({ position: cart(cx, groundAt(cx, cz) + agl + 30, cz), label: {
      text: z.cells.length ? `${z.id} · ${z.drone}${z.mission === "intervention" ? " · intervention" : ""} · ${Math.round((100 * n) / z.cells.length)} %` : `${z.drone} · circuit`,
      font: "600 12px Consolas, monospace", fillColor: color, showBackground: true, backgroundColor: Cesium.Color.fromCssColorString("rgba(8,12,14,.75)"),
      disableDepthTestDistance: 4000, distanceDisplayCondition: new Cesium.DistanceDisplayCondition(0, 30000) } });
  }
  for (const id of [...zoneMarks.keys()]) if (!seen.has(id)) dropZone(id);
}

// ------------------------------------------------------------------ panneau flotte
function renderFleet(t) {
  const drones = (t.units || []).filter((u) => u.kind === "drone");
  $("fleet").innerHTML = drones.map((u) => `<li data-id="${esc(u.id)}" class="${u.id === S.selected ? "sel" : ""} ${u.link === false ? "nolink" : ""}">
    <span class="dot" style="background:${ROLE_COLOR[u.role] || "#ccc"}"></span>
    <span><span class="id">${esc(u.id)}</span><span class="st">${esc(STATES[u.state] || u.state)}${u.mission && u.mission !== "patrol" && u.mission !== "return" ? " · " + esc(u.mission) : ""}</span></span>
    <span class="bat">${Math.round(u.battery)} %</span></li>`).join("");
  const ground = [...vehicles.values()].map((v) => v.data).sort((a, b) => a.id.localeCompare(b.id));
  $("ground").innerHTML = ground.map((u) => `<li data-id="${esc(u.id)}" class="${u.id === S.selected ? "sel" : ""}">
    <span class="dot" style="background:${vehColor(u)}"></span>
    <span><span class="id">${esc(u.id)}</span><span class="st">${esc(VEH_STATES[u.state] || u.state)}${u.mission ? " · " + esc(u.mission) : ""}</span></span>
    <span class="bat">${u.max_water ? `${Math.round((100 * u.water) / u.max_water)} % eau` : ""}</span></li>`).join("");
  renderCard();
}

// unité (drone ou moyen au sol) par identifiant
const unit = (id) => S.drones.get(id) || vehicles.get(id);

function renderCard() {
  const card = $("card");
  const u = S.selected && unit(S.selected)?.data;
  if (!u) { card.hidden = true; return; }
  card.hidden = false;
  const [lat, lon] = latlon(u.x, u.z);
  const following = viewer.trackedEntity === unit(u.id)?.entity;
  if (u.kind !== "drone") {
    card.innerHTML = `<h3>${esc(u.id)}</h3><p>${esc(vehName(u))}</p>
      <dl><dt>État</dt><dd>${esc(VEH_STATES[u.state] || u.state)}</dd>
      <dt>Vitesse</dt><dd>${Math.round(u.speed * 3.6)} km/h</dd>
      ${u.mission ? `<dt>Mission</dt><dd>${esc(u.mission)}</dd>` : ""}
      ${u.max_water ? `<dt>Eau</dt><dd>${u.water} / ${u.max_water} L</dd><dt>Cellules éteintes</dt><dd>${u.cells_out ?? 0}</dd>` : ""}
      ${u.foot ? "<dt>Équipe</dt><dd>à pied</dd>" : ""}
      <dt>Position</dt><dd>${lat.toFixed(5)}, ${lon.toFixed(5)}</dd></dl>
      <div class="row"><button type="button" class="btn" data-act="follow">${following ? "Arrêter le suivi" : "Suivre"}</button>
      <a class="btn" href="/?select=${encodeURIComponent(u.id)}" target="_blank" rel="noopener">Dashboard ↗</a></div>`;
    return;
  }
  card.innerHTML = `<h3>${esc(u.id)}</h3><p>${esc(u.model_name || "")} — ${esc(ROLE_NAME[u.role] || u.role)}</p>
    <dl><dt>État</dt><dd>${esc(STATES[u.state] || u.state)}</dd>
    <dt>Batterie</dt><dd>${Math.round(u.battery)} % · ${Math.round(u.endurance_min ?? 0)} min</dd>
    <dt>Hauteur sol</dt><dd>${Math.round(u.alt)} m</dd>
    <dt>Altitude</dt><dd>${Math.round(u.y)} m</dd>
    <dt>Vitesse</dt><dd>${Math.round(u.speed * 3.6)} km/h</dd>
    <dt>Liaison</dt><dd>${u.link === false ? "PERDUE" : u.rssi != null ? Math.round(u.rssi) + " dBm" : "OK"}</dd>
    <dt>Position</dt><dd>${lat.toFixed(5)}, ${lon.toFixed(5)}</dd>
    ${u.neighbors ? `<dt>Voisins</dt><dd>${u.neighbors.slice(0, 3).map((n) => `${esc(n.id)} ${(n.d / 1000).toFixed(1).replace(".", ",")} km`).join("<br>") || "aucun"}</dd>` : ""}
    ${u.water != null ? `<dt>${esc(u.payload_label || "Charge")}</dt><dd>${u.water} / ${u.max_water}</dd>` : ""}</dl>
    <div class="row"><button type="button" class="btn" data-act="follow">${following ? "Arrêter le suivi" : "Suivre"}</button>
    <a class="btn" href="/?select=${encodeURIComponent(u.id)}" target="_blank" rel="noopener">Dashboard ↗</a></div>`;
}

function select(id, follow = false) {
  S.selected = id;
  const d = unit(id);
  if (d && follow) followDrone(d);
  if (d) pipShow(id);
  renderCard();
  document.querySelectorAll("#fleet li, #ground li").forEach((li) => li.classList.toggle("sel", li.dataset.id === id));
}

// Suivi d'un drone : vol de caméra amorti jusqu'au point de vue de suivi, puis suivi (pas de saut brusque).
const VIEW_FROM = new Cesium.Cartesian3(-90, -90, 60);
function followDrone(d) {
  setOrbit(false);
  viewer.trackedEntity = undefined;
  const p = interp(d);
  const enu = Cesium.Transforms.eastNorthUpToFixedFrame(p);
  const dest = Cesium.Matrix4.multiplyByPoint(enu, d.data.kind === "drone" ? VIEW_FROM : d.entity.viewFrom.getValue(viewer.clock.currentTime), new Cesium.Cartesian3());
  const dir = Cesium.Cartesian3.normalize(Cesium.Cartesian3.subtract(p, dest, new Cesium.Cartesian3()), new Cesium.Cartesian3());
  const upG = Cesium.Ellipsoid.WGS84.geodeticSurfaceNormal(dest, new Cesium.Cartesian3());
  const right = Cesium.Cartesian3.normalize(Cesium.Cartesian3.cross(dir, upG, new Cesium.Cartesian3()), new Cesium.Cartesian3());
  const up = Cesium.Cartesian3.cross(right, dir, new Cesium.Cartesian3());
  viewer.camera.flyTo({
    destination: dest, orientation: { direction: dir, up }, duration: 1.3,
    easingFunction: Cesium.EasingFunction.CUBIC_IN_OUT,
    complete: () => { if (unit(d.data.id) === d) { viewer.trackedEntity = d.entity; renderCard(); } },
  });
}

// Orbite cinématique (comme la vidéo Google Earth) : rotation lente autour du drone suivi, ou du point visé
// au centre de l'écran. S'arrête dès que l'utilisateur reprend la main.
let orbit = null;
function setOrbit(on) {
  const cam = viewer.camera;
  if (on && !orbit) {
    if (viewer.trackedEntity) orbit = { tracked: true };
    else {
      const centre = new Cesium.Cartesian2(scene.canvas.clientWidth / 2, scene.canvas.clientHeight / 2);
      const target = pickGround(centre);
      if (!target) return;
      cam.lookAtTransform(Cesium.Transforms.eastNorthUpToFixedFrame(target));
      orbit = { tracked: false };
    }
    orbit.t = performance.now();
  } else if (!on && orbit) {
    if (!orbit.tracked) cam.lookAtTransform(Cesium.Matrix4.IDENTITY);
    orbit = null;
  }
  $("orbit").classList.toggle("on", !!orbit);
}
scene.preRender.addEventListener(() => {
  if (!orbit) return;
  const now = performance.now();
  const dt = Math.min(0.1, (now - orbit.t) / 1000);
  orbit.t = now;
  if (orbit.tracked && !viewer.trackedEntity) { setOrbit(false); return; }
  viewer.camera.rotateRight(0.1 * dt);      // ≈ 6° par seconde
});
for (const ev of ["pointerdown", "wheel"]) scene.canvas.addEventListener(ev, () => setOrbit(false), { passive: true });

// ------------------------------------------------------------------ vue drone (incrustation)
// Deux caméras 3D côte à côte sur le drone sélectionné (module dronecam.js, commun avec le dashboard 2D) :
// TPV, poursuite derrière et au-dessus du drone (molette : distance), et FPV, ce que voit sa caméra (nacelle
// inclinée comme dans la simulation). Fond photoréaliste Google ; drones, trajectoire, feu et fumée.
const PIP = { open: false, id: null, size: store.get("v3d.pip.size") || "m", feed: new DroneFeed(), cams: null };
PIP.feed.fireSource = () => ({ src: S.fireTruth, grid: S.meta?.fire_grid, on: S.layers.fire });   // une caméra montre le feu réel

function pipEnsure() {
  if (PIP.cams) return;
  PIP.cams = { tpv: new DroneCam($("dc-tpv"), PIP.feed, { mode: "tpv" }), fpv: new DroneCam($("dc-fpv"), PIP.feed, { mode: "fpv" }) };
}

function pipShow(id) {
  PIP.id = id;
  setPip(true);
}

function setPip(open) {
  PIP.open = open && !!S.meta;
  $("dronecam").hidden = !PIP.open;
  document.body.classList.toggle("pip-open", PIP.open);
  if (PIP.open) pipEnsure();
  for (const c of Object.values(PIP.cams || {})) { if (PIP.open) c.setDrone(PIP.id); c.setActive(PIP.open); }
  if (!PIP.open) return;
  $("dronecam").dataset.size = PIP.size;
  renderPipSelect();
  renderPipHud();
}

function renderPipSelect() {
  const sel = $("dc-drone");
  const opts = (ids) => ids.map((id) => `<option value="${esc(id)}"${id === PIP.id ? " selected" : ""}>${esc(id)}</option>`).join("");
  const html = `<optgroup label="Drones">${opts([...S.drones.keys()])}</optgroup><optgroup label="Moyens au sol">${opts([...vehicles.keys()].sort())}</optgroup>`;
  if (sel.dataset.html !== html) { sel.innerHTML = html; sel.dataset.html = html; }
  if (sel.value !== PIP.id && PIP.id) sel.value = PIP.id;
}

// affichage tête haute façon DJI : hauteur, distance à la base, vitesses, batterie, liaison, cap
function renderPipHud() {
  const d = unit(PIP.id);
  if (!PIP.open || !d) return;
  const u = d.data;
  const ground = u.kind !== "drone";
  $("dronecam").classList.toggle("ground", ground);
  $("dc-fpv-tag").textContent = ground ? (u.foot ? "FPV · équipe à pied" : "FPV · conducteur") : "FPV · caméra du drone";
  if (ground) {
    const inc = (S.tele.incidents || []).find((i) => i.id === u.mission);
    $("dc-id").textContent = u.id;
    $("dc-id").style.color = vehColor(u);
    $("dc-state").textContent = (VEH_STATES[u.state] || u.state) + (inc ? ` · ${inc.id} à ${(Math.hypot(inc.x - u.x, inc.z - u.z) / 1000).toFixed(1).replace(".", ",")} km` : "");
    $("dc-gspeed").textContent = Math.round((u.speed ?? 0) * 3.6);
    $("dc-gwater").textContent = u.max_water ? `Eau ${u.water} L` : "";
    $("dc-gimbal").textContent = "";
    $("dc-cap").textContent = `CAP ${String(Math.round((((90 + (u.heading || 0)) % 360) + 360) % 360)).padStart(3, "0")}°`;
    return;
  }
  const b = S.meta.drone_base?.center || (S.meta.places || []).find((p) => p.kind === "base")?.center || [u.x, u.z];
  const dist = Math.hypot(u.x - b[0], u.z - b[1]);
  const prev = d.prevY;
  const vs = prev && S.tele.t > prev.t ? (u.y - prev.y) / (S.tele.t - prev.t) : d.vs ?? 0;
  if (!prev || S.tele.t - prev.t >= 1) { d.prevY = { y: u.y, t: S.tele.t }; d.vs = vs; }
  const bat = Math.round(u.battery ?? 0);
  $("dc-id").textContent = u.id;
  $("dc-id").style.color = ROLE_COLOR[u.role] || "#fff";
  $("dc-state").textContent = STATES[u.state] || u.state;
  $("dc-h").textContent = Math.round(u.alt ?? 0);
  $("dc-d").textContent = dist >= 1000 ? (dist / 1000).toFixed(1).replace(".", ",") : Math.round(dist);
  $("dc-du").textContent = dist >= 1000 ? "km" : "m";
  $("dc-v").textContent = `${(u.speed ?? 0).toFixed(1).replace(".", ",")} m/s`;
  $("dc-vs").textContent = `${vs >= 0 ? "↑" : "↓"} ${Math.abs(vs).toFixed(1).replace(".", ",")} m/s`;
  $("dc-bat").textContent = bat;
  const ring = $("dc-ring");
  ring.style.strokeDashoffset = String(100 - Math.max(0, Math.min(100, bat)));
  ring.style.stroke = bat < 25 ? "var(--bad)" : bat < 50 ? "var(--warn)" : "var(--ok)";
  $("dc-link").textContent = u.link === false ? "LIAISON PERDUE" : u.rssi != null ? `${Math.round(u.rssi)} dBm` : "";
  $("dc-link").classList.toggle("bad", u.link === false);
  $("dc-cap").textContent = `CAP ${String(Math.round((((90 + (u.heading || 0)) % 360) + 360) % 360)).padStart(3, "0")}°`;
  const cam = S.tele?.video?.cams?.[u.id];
  $("dc-gimbal").textContent = cam?.pitch ? `nacelle ${cam.pitch}` : "";
}

$("dc-drone").addEventListener("change", (e) => select(e.target.value));
$("dc-size").addEventListener("click", () => {
  PIP.size = PIP.size === "m" ? "l" : "m";
  store.set("v3d.pip.size", PIP.size);
  $("dronecam").dataset.size = PIP.size;
});
$("dc-close").addEventListener("click", () => setPip(false));
$("pip-open").addEventListener("click", () => {
  if (PIP.open) { setPip(false); return; }
  const id = S.selected && unit(S.selected) ? S.selected
    : [...S.drones.values()].find((d) => !PARKED.has(d.data.state))?.data.id || S.drones.keys().next().value;
  if (id) select(id);
});

// rideaux d'altitude : reconstruits une fois par seconde, seulement s'ils ont changé
function updateWalls() {
  for (const d of S.drones.values()) {
    const on = S.layers.curtain && S.layers.trails && d.trailXYZ.length > 1;
    d.wallEntity.show = on;
    if (!on || !d.wallDirty) continue;
    d.wallDirty = false;
    const pts = d.trailXYZ;
    d.wallEntity.wall.positions = pts.map((p) => cart(...p));
    d.wallEntity.wall.minimumHeights = pts.map((p) => ex(groundAt(p[0], p[2])) + S.hOff);
    d.wallEntity.wall.maximumHeights = pts.map((p) => ex(p[1]) + S.hOff);
  }
}

$("fleet").addEventListener("click", (e) => {
  const li = e.target.closest("li");
  if (li) select(li.dataset.id, true);
});
$("ground").addEventListener("click", (e) => {
  const li = e.target.closest("li");
  if (li) select(li.dataset.id, true);
});
$("card").addEventListener("click", (e) => {
  if (e.target.dataset.act !== "follow") return;
  const d = unit(S.selected);
  if (!d) return;
  if (viewer.trackedEntity === d.entity) viewer.trackedEntity = undefined; else followDrone(d);
  renderCard();
});
new Cesium.ScreenSpaceEventHandler(scene.canvas).setInputAction((m) => {
  const picked = scene.pick(m.position);
  const id = picked?.id?.id;
  if (typeof id === "string" && id.startsWith("drone:")) select(id.slice(6));
  else if (typeof id === "string" && id.startsWith("veh:")) select(id.slice(4));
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
  if (S.refLayers?.[k]) S.refLayers[k].show = e.target.checked;
  if (S.reliefLayers?.[k]) S.reliefLayers[k].show = e.target.checked && !(k === "shade" && S.imageryName === "relief");
  if (["shade", "slopes", "contours"].includes(k)) applyExag();
  if (k === "peaks") addPeaks();
  if (k === "light") scene.globe.enableLighting = e.target.checked;
  if (k === "fire" || k === "smoke") S.fireDirty = true;
  if (k === "curtain" || k === "trails") updateWalls();
  if (S.tele) { drawIncidents(S.tele); drawZones(S.tele); }
});
$("exag").addEventListener("click", (e) => { const b = e.target.closest("button"); if (b) setExag(Number(b.dataset.k)); });
renderExag();
$("orbit").addEventListener("click", () => setOrbit(!orbit));
$("overview").addEventListener("click", () => { setOrbit(false); overview(true); });

// Zoom par boutons ou touches + / - : rapproche ou éloigne la caméra du point visé au centre de l'écran
// (de 45 % de la distance), en un court mouvement. La molette zoome déjà vers le point sous la souris.
function zoom(dir) {
  const cam = viewer.camera;
  let dist;
  if (viewer.trackedEntity) dist = Cesium.Cartesian3.magnitude(cam.position);     // repère du drone suivi
  else {
    const centre = new Cesium.Cartesian2(scene.canvas.clientWidth / 2, scene.canvas.clientHeight / 2);
    const target = pickGround(centre);
    dist = target ? Cesium.Cartesian3.distance(cam.positionWC, target) : cam.positionCartographic.height;
  }
  let amount = dist * 0.45;
  if (dir > 0) amount = Math.min(amount, dist - camCtl.minimumZoomDistance);
  glide(amount, (delta) => (dir > 0 ? cam.zoomIn(delta) : cam.zoomOut(delta)));
}

// Mouvement court et amorti : `move(delta)` reçoit la part de `amount` à parcourir à chaque image.
function glide(amount, move, D = 260) {
  if (!(amount > 0)) return;
  const t0 = performance.now();
  let done = 0;
  const step = (now) => {
    const k = Math.min(1, (now - t0) / D);
    const delta = amount * (1 - (1 - k) ** 3) - done;
    done += delta;
    move(delta);
    if (k < 1) requestAnimationFrame(step);
  };
  requestAnimationFrame(step);
}

// Double-clic (comme Google Earth) : sur un drone, le suivre ; ailleurs, s'approcher de moitié du point cliqué.
const mouse = viewer.cesiumWidget.screenSpaceEventHandler;
mouse.removeInputAction(Cesium.ScreenSpaceEventType.LEFT_DOUBLE_CLICK);   // suivi d'entité par défaut de Cesium
mouse.setInputAction((m) => {
  const id = scene.pick(m.position)?.id?.id;
  if (typeof id === "string" && id.startsWith("drone:")) { select(id.slice(6), true); return; }
  if (typeof id === "string" && id.startsWith("veh:")) { select(id.slice(4), true); return; }
  if (viewer.trackedEntity) { zoom(1); return; }
  const cam = viewer.camera;
  const target = pickGround(m.position);
  if (!target) return;
  const from = Cesium.Cartesian3.clone(cam.positionWC);
  const dist = Cesium.Cartesian3.distance(from, target);
  const dir = Cesium.Cartesian3.normalize(Cesium.Cartesian3.subtract(target, from, new Cesium.Cartesian3()), new Cesium.Cartesian3());
  glide(Math.min(dist * 0.5, dist - camCtl.minimumZoomDistance), (delta) => cam.move(dir, delta), 400);
}, Cesium.ScreenSpaceEventType.LEFT_DOUBLE_CLICK);
$("zoom").addEventListener("click", (e) => { const b = e.target.closest("button"); if (b) zoom(b.dataset.z === "in" ? 1 : -1); });
document.addEventListener("keydown", (e) => {
  if (e.target.closest("input, textarea, select") || e.ctrlKey || e.metaKey || e.altKey) return;
  if (e.key === "+" || e.key === "=") zoom(1);
  else if (e.key === "-" || e.key === "_") zoom(-1);
});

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
  clock.push(t.t, t.sim);
  PIP.feed.push(t);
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
    drawZones(t);
    renderFleet(t);
    updateWalls();
    if (PIP.open) renderPipSelect();
  }
  renderPipHud();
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

globalThis.view3d = { viewer, S, PIP, FIRE_PRIM, select, overview, setOrbit, setPip };   // accès console (débogage, tests)
connect();
