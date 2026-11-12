// Aperçu d'un paquet monde (tools/build_worldpack.py) sur une carte réelle Leaflet.
// Fonds en ligne (OSM, topographique, satellite) ou relief du paquet (hors ligne) ;
// calques : ombrage, combustible, routes, eau, bâtiments, lieux clés (déplaçables).

/* global L */

const ZONE = new URLSearchParams(location.search).get("zone") || "ifrane";
const API = `/api/world/${ZONE}`;

const PLACE_COLOR = {
  drone_base: "#44c2d8", fire_station: "#ef5050", hospital: "#f2f2f2", police: "#4a8ff7",
  ranger_station: "#4fb35d", sawmill: "#c9944f", aerodrome: "#a98bf5",
};
const ROAD_STYLE = {
  principale: { color: "#e8b44a", weight: 3.2 },
  secondaire: { color: "#e0d3a6", weight: 2.6 },
  tertiaire: { color: "#bdb69c", weight: 2 },
  urbaine: { color: "#8f978f", weight: 1.3 },
  piste: { color: "#c9944f", weight: 1.4, dashArray: "5 4" },
  sentier: { color: "#9aa59f", weight: 1, dashArray: "1 4" },
};

const $ = (id) => document.getElementById(id);
const fmt = (n, d = 0) => n.toLocaleString("fr-FR", { maximumFractionDigits: d, minimumFractionDigits: d });
const getJSON = (p) => fetch(`${API}/${p}`).then((r) => { if (!r.ok) throw new Error(`${p} : ${r.status}`); return r.json(); });
const getBin = (p) => fetch(`${API}/${p}`).then((r) => r.arrayBuffer());

async function main() {
  const meta = await getJSON("meta.json");
  const g = meta.grille;
  const bounds = L.latLngBounds([g.sud, g.ouest], [g.nord, g.est]);

  const map = L.map("map", { zoomSnap: 0.25, maxBounds: bounds.pad(0.6), minZoom: 11, maxZoom: 18 });
  map.fitBounds(bounds);
  map.attributionControl.setPrefix(false);

  // --------------------------------------------------------------- fonds
  const canvas = L.canvas({ padding: 0.4 });
  const relief = L.imageOverlay(`${API}/${meta.fichiers.rendus.relief}`, bounds, { className: "relief-layer" });
  const bases = {
    "Relief du paquet (hors ligne)": L.layerGroup([relief]),
    "Topographique (OpenTopoMap)": L.tileLayer("https://{s}.tile.opentopomap.org/{z}/{x}/{y}.png", {
      maxZoom: 17, subdomains: "abc",
      attribution: '© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>, SRTM | style © <a href="https://opentopomap.org">OpenTopoMap</a> (CC-BY-SA)',
    }),
    "Plan (OpenStreetMap)": L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
      maxZoom: 19, attribution: '© <a href="https://www.openstreetmap.org/copyright">contributeurs OpenStreetMap</a>',
    }),
    "Satellite (Esri)": L.tileLayer("https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}", {
      maxZoom: 18, attribution: "Imagerie © Esri, Maxar, Earthstar Geographics",
    }),
  };
  bases["Relief du paquet (hors ligne)"].addTo(map);

  // --------------------------------------------------------------- calques
  const ombrage = L.imageOverlay(`${API}/${meta.fichiers.rendus.ombrage}`, bounds, { opacity: 0.55, className: "relief-layer" });
  const fuel = L.imageOverlay(`${API}/${meta.fichiers.rendus.combustible}`, bounds, { opacity: 0.5, className: "fuel-layer" });
  const outline = L.rectangle(bounds, { color: "#44c2d8", weight: 1.2, fill: false, dashArray: "6 5", interactive: false });

  const [routes, eau, occupation, batiments, places] = await Promise.all([
    getJSON(meta.fichiers.osm.routes), getJSON(meta.fichiers.osm.eau), getJSON(meta.fichiers.osm.occupation),
    getJSON(meta.fichiers.osm.batiments), getJSON(meta.fichiers.lieux),
  ]);

  const roadsLayer = L.geoJSON(routes, {
    renderer: canvas,
    style: (f) => ({ ...(ROAD_STYLE[f.properties.classe] || ROAD_STYLE.urbaine), opacity: 0.9 }),
    onEachFeature: (f, l) => l.bindTooltip(`${f.properties.nom || f.properties.highway} <span style="opacity:.6">(${f.properties.classe})</span>`, { sticky: true }),
  });
  const waterLayer = L.geoJSON(eau, {
    renderer: canvas,
    style: (f) => (f.geometry.type.includes("Polygon")
      ? { color: "#4f9ec4", weight: 1, fillColor: "#2b6f94", fillOpacity: 0.75 }
      : { color: "#4f9ec4", weight: f.properties.type === "river" ? 2 : 1.1, opacity: 0.85 }),
    onEachFeature: (f, l) => f.properties.nom && l.bindTooltip(f.properties.nom, { sticky: true }),
  });
  const landLayer = L.geoJSON(occupation, {
    renderer: canvas,
    style: (f) => {
      const t = f.properties.type;
      const col = t === "forest" || t === "wood" ? "#2f7a3c" : t === "residential" ? "#7a7f86" : t === "farmland" || t === "orchard" ? "#b9934f" : "#7d9a5b";
      return { color: col, weight: 0.8, fillColor: col, fillOpacity: 0.12, opacity: 0.6 };
    },
    onEachFeature: (f, l) => l.bindTooltip(`${f.properties.nom ? f.properties.nom + " — " : ""}${f.properties.type}`, { sticky: true }),
  });
  const buildingsLayer = L.geoJSON(batiments, {
    renderer: canvas, style: { color: "#c7c2b6", weight: 0.5, fillColor: "#a9a397", fillOpacity: 0.55 },
  });

  const placesLayer = L.layerGroup();
  const waterPoints = L.layerGroup();
  const visitorSites = L.layerGroup();

  const overlays = {
    "Ombrage du relief": ombrage,
    "Combustible (WorldCover)": fuel,
    "Occupation du sol (OSM)": landLayer,
    "Eau": waterLayer,
    "Routes et pistes": roadsLayer,
    "Bâtiments": buildingsLayer,
    "Lieux clés": placesLayer,
    "Points d'eau": waterPoints,
    "Sites de visiteurs": visitorSites,
    "Emprise": outline,
  };
  [waterLayer, roadsLayer, placesLayer, waterPoints, outline].forEach((l) => l.addTo(map));
  L.control.layers(bases, overlays, { collapsed: false, position: "topright" }).addTo(map);
  L.control.scale({ imperial: false, position: "bottomleft" }).addTo(map);

  fillPanel(meta, places);
  addPlaces(map, places, placesLayer);
  addWaterPoints(places, waterPoints);
  addVisitorSites(places, visitorSites);
  await setupCursor(map, meta);
}

// ------------------------------------------------------------------- panneau

function fillPanel(meta, places) {
  const g = meta.grille;
  $("w-name").textContent = `Monde réel — ${meta.nom}`;
  $("w-desc").textContent = meta.description || meta.zone;
  document.title = `Monde réel — ${meta.nom}`;
  $("w-size").textContent = `${fmt(g.colonnes * g.cellule_m / 1000, 1)} × ${fmt(g.lignes * g.cellule_m / 1000, 1)} km`;
  $("w-grid").textContent = `${g.colonnes} × ${g.lignes} · ${g.cellule_m} m`;
  $("w-alt").textContent = `${fmt(meta.altitude.min)} – ${fmt(meta.altitude.max)} m`;
  $("w-trees").textContent = `${fmt(meta.couvert_arbore_moyen, 1)} %`;

  $("fuel-legend").innerHTML = Object.entries(meta.combustible).map(([, c]) => {
    const col = c.couleur ? `rgb(${c.couleur.join(",")})` : "transparent";
    return `<li><i style="background:${col}"></i><span>${c.nom}</span><em>${fmt(c.part * 100, 1)} %</em></li>`;
  }).join("");

  $("sources").innerHTML = meta.sources.map((s) => `<p><b>${s.nom}</b> — ${s.attribution} (${s.licence})</p>`).join("")
    + `<p>Construit le ${new Date(meta.construit_le).toLocaleString("fr-FR")}</p>`;
}

function placeIcon(color, warn) {
  const ring = warn ? `<circle r="11" fill="none" stroke="#e8b44a" stroke-width="1.6" stroke-dasharray="3 2"/>` : "";
  return L.divIcon({
    className: "", iconSize: [24, 24], iconAnchor: [12, 12],
    html: `<svg width="24" height="24" viewBox="-12 -12 24 24">${ring}<circle r="6.5" fill="${color}" stroke="#071014" stroke-width="2"/></svg>`,
  });
}

function addPlaces(map, places, layer) {
  const list = $("places");
  list.innerHTML = "";
  for (const p of places.lieux) {
    const color = PLACE_COLOR[p.type] || "#cccccc";
    const m = L.marker([p.lat, p.lon], { icon: placeIcon(color, p.a_verifier), draggable: true, title: p.nom })
      .bindTooltip(p.nom, { permanent: true, direction: "right", offset: [10, 0], className: "place-label" })
      .addTo(layer);
    const popup = () => {
      const { lat, lng } = m.getLatLng();
      const snippet = `"lat": ${lat.toFixed(6)}, "lon": ${lng.toFixed(6)}`;
      const src = p.source === "osm" ? `OSM ${p.osm}${p.nom_osm ? " — " + p.nom_osm : ""}` : p.source;
      return `<b>${p.nom}</b><br><span style="color:#8b9894">${src} · ${fmt(p.alt)} m</span>`
        + `<pre>${snippet}</pre><button type="button" data-copy='${snippet}'>Copier pour zone.json</button>`;
    };
    m.bindPopup(popup);
    m.on("dragend", () => { m.setPopupContent(popup()); m.openPopup(); });
    const li = document.createElement("li");
    li.innerHTML = `<span class="dot" style="background:${color}"></span>`
      + `<span class="name">${p.nom}<small>${p.nom_osm || p.source}</small></span>`
      + (p.a_verifier ? `<span class="tag warn">à vérifier</span>` : `<span class="meta">${fmt(p.alt)} m</span>`);
    li.onclick = () => { map.flyTo(m.getLatLng(), 16, { duration: 0.8 }); m.openPopup(); };
    list.appendChild(li);
  }
  document.addEventListener("click", (e) => {
    const t = e.target.closest("button[data-copy]");
    if (!t) return;
    navigator.clipboard?.writeText(t.dataset.copy).then(() => { t.textContent = "Copié"; }, () => { t.textContent = "Copie impossible"; });
  });
}

function addWaterPoints(places, layer) {
  const list = $("waters");
  list.innerHTML = "";
  for (const w of places.points_eau.slice(0, 8)) {
    L.circleMarker([w.lat, w.lon], { radius: 5, color: "#071014", weight: 1.5, fillColor: "#4f9ec4", fillOpacity: 1 })
      .bindTooltip(`${w.nom} · ${fmt(w.superficie_m2 / 10000, 1)} ha · ${fmt(w.alt)} m`).addTo(layer);
    const li = document.createElement("li");
    li.innerHTML = `<span class="dot" style="background:#4f9ec4"></span><span class="name">${w.nom}</span>`
      + `<span class="meta">${fmt(w.superficie_m2 / 10000, 1)} ha</span>`;
    li.onclick = () => layer._map?.flyTo([w.lat, w.lon], 15, { duration: 0.8 });
    list.appendChild(li);
  }
}

function addVisitorSites(places, layer) {
  for (const s of places.sites_visiteurs) {
    L.circleMarker([s.lat, s.lon], { radius: 4, color: "#071014", weight: 1.2, fillColor: "#d8d0bd", fillOpacity: 1 })
      .bindTooltip(`${s.nom} (${s.type})`).addTo(layer);
  }
}

// ------------------------------------------------------------------- lecture au curseur

async function setupCursor(map, meta) {
  const g = meta.grille;
  const [demBuf, fuelBuf] = await Promise.all([getBin(meta.fichiers.rendus.dem), getBin(meta.fichiers.rendus.fuel)]);
  const dem = new Int16Array(demBuf);
  const fuel = new Uint8Array(fuelBuf);
  map.on("mousemove", (e) => {
    const { lat, lng } = e.latlng;
    const r = Math.floor((g.nord - lat) / g.dlat);
    const c = Math.floor((lng - g.ouest) / g.dlon);
    $("c-pos").textContent = `${lat.toFixed(5)}, ${lng.toFixed(5)}`;
    if (r < 0 || c < 0 || r >= g.lignes || c >= g.colonnes) {
      $("c-alt").textContent = "hors zone";
      $("c-fuel").textContent = "–";
      return;
    }
    const i = r * g.colonnes + c;
    $("c-alt").textContent = `${fmt(dem[i])} m`;
    $("c-fuel").textContent = meta.combustible[fuel[i]]?.nom ?? "–";
  });
}

main().catch((err) => {
  document.getElementById("map").innerHTML = `<p style="padding:24px;color:#ef5050">Impossible de charger le paquet monde « ${ZONE} » : ${err.message}<br>`
    + `Construire le paquet : <code>python tools/build_worldpack.py ${ZONE}</code></p>`;
  console.error(err);
});
