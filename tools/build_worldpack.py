"""Construit le « paquet monde » d'une zone réelle à partir de données géographiques libres.

    python tools/build_worldpack.py ifrane            (zone décrite dans data/world/ifrane/zone.json)
    python tools/build_worldpack.py ifrane --refresh   (retélécharge aussi OpenStreetMap)

Sources (lecture à distance, seule l'emprise de la zone est téléchargée) :
  - relief      : Copernicus GLO-30 (DSM 30 m), © DLR / Airbus, licence Copernicus
  - occupation  : ESA WorldCover 2021 v200 (10 m), CC BY 4.0
  - vecteurs    : OpenStreetMap via Overpass, ODbL (© contributeurs OpenStreetMap)

Grille : régulière en latitude / longitude (WGS84), cellules d'environ `cellule_m` mètres, ligne 0 au nord.
Sur une vingtaine de km, l'écart avec des distances métriques exactes reste sous 0,3 %.

Sorties dans data/world/<zone>/ :
  meta.json            grille, origine du repère local, conversions, statistiques, sources
  grids.npz            dem (m), landcover (classes WorldCover), treecover (%), fuel (classes de combustible)
  places.json          lieux clés (OSM ou placés à la main), points d'eau, sites de visiteurs, localités
  osm/*.geojson        routes, eau, occupation du sol, bâtiments, points d'intérêt
  render/*.png         relief ombré (fond), ombrage (calque), combustible (calque)
  render/dem.bin       altitudes int16 (m) pour la lecture au curseur dans le navigateur
  render/fuel.bin      combustible uint8
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import struct
import sys
import time
import zlib
from pathlib import Path

import numpy as np
import rasterio
import requests
from rasterio.transform import from_origin
from rasterio.warp import Resampling, reproject
from rasterio.windows import Window, from_bounds
from shapely.geometry import LineString, Point, Polygon, box, mapping, shape
from shapely.ops import linemerge, polygonize, unary_union

ROOT = Path(__file__).resolve().parent.parent
USER_AGENT = "drone-sim-worldpack/0.1"

DEM_URL = ("https://copernicus-dem-30m.s3.amazonaws.com/Copernicus_DSM_COG_10_{t}_DEM/"
           "Copernicus_DSM_COG_10_{t}_DEM.tif")
WC_URL = ("https://esa-worldcover.s3.eu-central-1.amazonaws.com/v200/2021/map/"
          "ESA_WorldCover_10m_2021_v200_{t}_Map.tif")
OVERPASS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
]

# ---------------------------------------------------------------- combustible
# Classes WorldCover : 10 arbres, 20 arbustes, 30 prairie, 40 cultures, 50 bâti, 60 sol nu,
# 70 neige, 80 eau, 90 zone humide, 95 mangrove, 100 mousses et lichens.
FUEL = {
    0: ("non combustible", None),
    1: ("herbe, prairie", (201, 192, 106)),
    2: ("cultures", (217, 168, 91)),
    3: ("maquis, broussailles", (154, 138, 58)),
    4: ("forêt claire", (79, 138, 60)),
    5: ("forêt dense", (31, 94, 44)),
}

ROAD_CLASS = {
    "motorway": "principale", "trunk": "principale", "primary": "principale",
    "motorway_link": "principale", "trunk_link": "principale", "primary_link": "principale",
    "secondary": "secondaire", "secondary_link": "secondaire",
    "tertiary": "tertiaire", "tertiary_link": "tertiaire", "unclassified": "tertiaire",
    "residential": "urbaine", "living_street": "urbaine", "service": "urbaine", "pedestrian": "urbaine",
    "track": "piste",
    "path": "sentier", "footway": "sentier", "bridleway": "sentier", "steps": "sentier", "cycleway": "sentier",
}
AREA_KEYS = ("building", "landuse", "leisure", "amenity", "aeroway", "tourism", "office", "industrial")
AREA_NATURAL = {"water", "wood", "scrub", "grassland", "wetland", "heath", "bare_rock", "scree", "sand"}
POI_KEYS = ("amenity", "tourism", "place", "aeroway", "office", "industrial", "leisure")


# ======================================================================= géodésie

def meters_per_degree(lat: float) -> tuple[float, float]:
    """Mètres par degré (latitude, longitude) sur l'ellipsoïde WGS84."""
    a, e2 = 6378137.0, 6.69437999014e-3
    s = math.sin(math.radians(lat))
    w = 1.0 - e2 * s * s
    m = a * (1 - e2) / w ** 1.5        # rayon de courbure méridien
    n = a / math.sqrt(w)               # grande normale
    k = math.pi / 180.0
    return m * k, n * math.cos(math.radians(lat)) * k


def make_grid(zone: dict) -> dict:
    e = zone["emprise"]
    cell = float(zone.get("cellule_m", 30))
    lat_mid = (e["sud"] + e["nord"]) / 2
    m_lat, m_lon = meters_per_degree(lat_mid)
    dlat, dlon = cell / m_lat, cell / m_lon
    rows = round((e["nord"] - e["sud"]) / dlat)
    cols = round((e["est"] - e["ouest"]) / dlon)
    return {
        "sud": e["sud"], "ouest": e["ouest"],
        "nord": e["sud"] + rows * dlat, "est": e["ouest"] + cols * dlon,
        "lignes": rows, "colonnes": cols, "dlat": dlat, "dlon": dlon,
        "cellule_m": cell, "m_par_deg_lat": m_lat, "m_par_deg_lon": m_lon,
    }


def grid_transform(g: dict):
    return from_origin(g["ouest"], g["nord"], g["dlon"], g["dlat"])


def tiles(g: dict, step: int) -> list[tuple[int, int]]:
    """Coins sud-ouest (lat, lon) des tuiles de `step` degrés qui couvrent la grille."""
    out = []
    lat = math.floor(g["sud"] / step) * step
    while lat < g["nord"]:
        lon = math.floor(g["ouest"] / step) * step
        while lon < g["est"]:
            out.append((lat, lon))
            lon += step
        lat += step
    return out


def tile_name(lat: int, lon: int, sep: str) -> str:
    ns = f"{'N' if lat >= 0 else 'S'}{abs(lat):02d}"
    ew = f"{'E' if lon >= 0 else 'W'}{abs(lon):03d}"
    return f"{ns}{sep}{ew}"


# ======================================================================= rasters

def warp_remote(urls: list[str], g: dict, resampling, dtype, src_fn=None) -> np.ndarray:
    """Rééchantillonne une ou plusieurs tuiles distantes (COG) sur la grille, en ne lisant que l'emprise."""
    dst = np.full((g["lignes"], g["colonnes"]), np.nan, np.float32)
    margin = 0.01
    for url in urls:
        with rasterio.open(url) as ds:
            win = from_bounds(g["ouest"] - margin, g["sud"] - margin, g["est"] + margin, g["nord"] + margin,
                              ds.transform).round_offsets().round_lengths()
            win = win.intersection(Window(0, 0, ds.width, ds.height))
            src = ds.read(1, window=win)
            if src_fn is not None:
                src = src_fn(src)
            src = src.astype(np.float32)
            if ds.nodata is not None and src_fn is None:
                src[src == ds.nodata] = np.nan
            tmp = np.full_like(dst, np.nan)
            reproject(src, tmp, src_transform=ds.window_transform(win), src_crs=ds.crs, src_nodata=np.nan,
                      dst_transform=grid_transform(g), dst_crs="EPSG:4326", dst_nodata=np.nan,
                      resampling=resampling)
            dst = np.where(np.isnan(dst), tmp, dst)
        print(f"   {url.rsplit('/', 1)[-1]} : ok")
    if np.isnan(dst).any():
        n = int(np.isnan(dst).sum())
        print(f"   attention : {n} cellules sans donnée, comblées par la valeur voisine")
        dst = fill_nan(dst)
    return dst.astype(dtype)


def fill_nan(a: np.ndarray) -> np.ndarray:
    a = a.copy()
    for _ in range(50):
        m = np.isnan(a)
        if not m.any():
            break
        p = np.pad(a, 1, mode="edge")
        nb = np.stack([p[:-2, 1:-1], p[2:, 1:-1], p[1:-1, :-2], p[1:-1, 2:]])
        a[m] = np.nanmean(nb, axis=0)[m]
    return np.nan_to_num(a)


def fuel_from_cover(lc: np.ndarray, tc: np.ndarray) -> np.ndarray:
    f = np.zeros(lc.shape, np.uint8)
    f[np.isin(lc, (30, 90, 100))] = 1
    f[lc == 40] = 2
    f[lc == 20] = 3
    f[lc == 10] = 4
    trees = tc >= 25
    f[trees] = 4
    f[tc >= 60] = 5
    # eau, bâti, sol nu, neige : non combustibles sauf couvert arboré majoritaire (parcs, jardins boisés)
    hard = np.isin(lc, (50, 60, 70, 80)) & (tc < 50)
    f[hard] = 0
    return f


def hillshade(dem: np.ndarray, g: dict, z: float = 1.6) -> np.ndarray:
    """Ombrage multidirectionnel, valeurs 0..1 (lumière principale au nord-ouest)."""
    gy, gx = np.gradient(dem.astype(np.float64), g["cellule_m"])
    dzdx, dzdn = gx * z, -gy * z                     # ligne 0 au nord : d/dnord = -d/dligne
    norm = np.sqrt(dzdx ** 2 + dzdn ** 2 + 1.0)
    nx, ny, nz = -dzdx / norm, -dzdn / norm, 1.0 / norm
    out = np.zeros_like(dem, np.float64)
    for az, alt, w in ((315, 45, 0.6), (270, 50, 0.2), (360, 50, 0.2)):
        a, h = math.radians(az), math.radians(alt)
        lx, ly, lz = math.sin(a) * math.cos(h), math.cos(a) * math.cos(h), math.sin(h)
        out += w * np.clip(nx * lx + ny * ly + nz * lz, 0, 1)
    return out


def hypsometric(dem: np.ndarray) -> np.ndarray:
    """Teinte d'altitude sombre (adaptée au thème du poste de commandement)."""
    lo, hi = np.percentile(dem, 1), np.percentile(dem, 99)
    t = np.clip((dem - lo) / max(hi - lo, 1), 0, 1)[..., None]
    stops = np.array([[38, 54, 44], [52, 62, 46], [74, 70, 54], [96, 90, 78]], np.float64)
    pos = t * (len(stops) - 1)
    i = np.clip(pos.astype(int), 0, len(stops) - 2)
    f = pos - i
    return stops[i[..., 0]] * (1 - f) + stops[i[..., 0] + 1] * f


def write_png(path: Path, rgba: np.ndarray) -> None:
    """PNG RGBA 8 bits sans dépendance externe."""
    h, w, _ = rgba.shape
    raw = b"".join(b"\x00" + rgba[y].tobytes() for y in range(h))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
    png += chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")
    path.write_bytes(png)


# ======================================================================= OpenStreetMap

def overpass_query(g: dict) -> str:
    bb = f"{g['sud']:.5f},{g['ouest']:.5f},{g['nord']:.5f},{g['est']:.5f}"
    return f"""[out:json][timeout:180];
(
 way["highway"]({bb});
 nwr["natural"="water"]({bb}); way["waterway"]({bb});
 way["landuse"]({bb}); relation["landuse"]({bb});
 way["natural"~"^(wood|scrub|grassland|wetland|heath|bare_rock|scree)$"]({bb});
 relation["natural"~"^(wood|scrub|grassland)$"]({bb});
 way["building"]({bb});
 nwr["amenity"~"^(fire_station|hospital|clinic|police|school|university|townhall|ranger_station)$"]({bb});
 nwr["leisure"~"^(park|nature_reserve|picnic_table)$"]({bb}); nwr["tourism"]({bb});
 node["place"]({bb}); node["natural"="peak"]({bb});
 nwr["aeroway"]({bb}); nwr["office"="forestry"]({bb}); nwr["industrial"="sawmill"]({bb});
);
out tags geom;"""


def fetch_osm(g: dict, cache: Path, refresh: bool) -> dict:
    if cache.exists() and not refresh:
        print(f"   cache : {cache.relative_to(ROOT)}")
        return json.loads(cache.read_text(encoding="utf-8"))
    q = overpass_query(g)
    last = None
    for attempt in range(2):
        for ep in OVERPASS:
            try:
                t0 = time.time()
                r = requests.post(ep, data={"data": q}, headers={"User-Agent": USER_AGENT}, timeout=300)
                if r.ok and r.text.lstrip().startswith("{"):
                    data = r.json()
                    if data.get("elements"):
                        cache.parent.mkdir(parents=True, exist_ok=True)
                        cache.write_text(r.text, encoding="utf-8")
                        print(f"   {ep} : {len(r.content) // 1024} Ko en {time.time() - t0:.0f} s")
                        return data
                last = f"{ep} : HTTP {r.status_code}"
            except (requests.RequestException, ValueError) as exc:
                last = f"{ep} : {type(exc).__name__}"
            print(f"   échec {last}, serveur suivant")
        time.sleep(10)
    sys.exit(f"OpenStreetMap indisponible ({last}). Réessayer plus tard.")


def _coords(geom_list) -> list[tuple[float, float]]:
    return [(p["lon"], p["lat"]) for p in geom_list if p]


def _is_area(tags: dict) -> bool:
    if tags.get("area") == "yes":
        return True
    if tags.get("area") == "no" or "highway" in tags or "waterway" in tags and tags.get("waterway") != "riverbank":
        return False
    return any(k in tags for k in AREA_KEYS) or tags.get("natural") in AREA_NATURAL


def element_geometry(e: dict):
    if e["type"] == "node":
        return Point(e["lon"], e["lat"])
    if e["type"] == "way":
        c = _coords(e.get("geometry", []))
        if len(c) < 2:
            return None
        if len(c) >= 4 and c[0] == c[-1] and _is_area(e.get("tags", {})):
            return Polygon(c)
        return LineString(c)
    outers, inners = [], []
    for m in e.get("members", []):
        if m.get("type") != "way" or not m.get("geometry"):
            continue
        c = _coords(m["geometry"])
        if len(c) >= 2:
            (inners if m.get("role") == "inner" else outers).append(LineString(c))
    if not outers:
        return None
    outer = unary_union(list(polygonize(linemerge(outers))))
    if outer.is_empty:
        return None
    if inners:
        hole = unary_union(list(polygonize(linemerge(inners))))
        if not hole.is_empty:
            outer = outer.difference(hole)
    return outer


def _round(obj):
    if isinstance(obj, float):
        return round(obj, 6)
    if isinstance(obj, (list, tuple)):
        return [_round(x) for x in obj]
    return obj


def feature(geom, props: dict) -> dict:
    gj = mapping(geom)
    gj = {"type": gj["type"], "coordinates": _round(gj["coordinates"])}
    return {"type": "Feature", "geometry": gj, "properties": {k: v for k, v in props.items() if v not in (None, "")}}


def name_of(t: dict) -> str | None:
    return t.get("name:fr") or t.get("name") or t.get("name:ar")


def classify_osm(data: dict, g: dict) -> dict[str, list]:
    clip = box(g["ouest"], g["sud"], g["est"], g["nord"])
    layers = {"routes": [], "eau": [], "occupation": [], "batiments": [], "pois": []}
    for e in data.get("elements", []):
        t = e.get("tags", {})
        geom = element_geometry(e)
        if geom is None or geom.is_empty:
            continue
        if not geom.is_valid:
            geom = geom.buffer(0)
        geom = geom.intersection(clip)
        if geom.is_empty:
            continue
        base = {"osm": f"{e['type'][0]}{e['id']}", "nom": name_of(t)}
        if "building" in t:
            if geom.geom_type in ("Polygon", "MultiPolygon"):
                layers["batiments"].append(feature(geom, {**base, "type": t["building"]}))
        elif "highway" in t:
            cls = ROAD_CLASS.get(t["highway"])
            if cls and geom.geom_type in ("LineString", "MultiLineString"):
                layers["routes"].append(feature(geom, {
                    **base, "classe": cls, "highway": t["highway"], "surface": t.get("surface"),
                    "tracktype": t.get("tracktype"), "sens_unique": t.get("oneway") == "yes",
                    "vmax": t.get("maxspeed"),
                }))
        elif t.get("natural") == "water" or "waterway" in t or t.get("landuse") in ("reservoir", "basin"):
            kind = t.get("waterway") or t.get("water") or t.get("landuse") or "eau"
            layers["eau"].append(feature(geom, {**base, "type": kind}))
        elif "landuse" in t or t.get("natural") in AREA_NATURAL or t.get("leisure") in ("park", "nature_reserve"):
            if geom.geom_type in ("Polygon", "MultiPolygon"):
                kind = t.get("landuse") or t.get("natural") or t.get("leisure")
                layers["occupation"].append(feature(geom, {**base, "type": kind}))
        if any(k in t for k in POI_KEYS) or t.get("natural") == "peak":
            k = next((k for k in POI_KEYS if k in t), "natural")
            p = geom if geom.geom_type == "Point" else geom.representative_point()
            props = {**base, "cle": k, "valeur": t.get(k)}
            if "ele" in t:
                props["ele"] = t["ele"]
            layers["pois"].append(feature(p, props))
    return layers


# ======================================================================= lieux

class Sampler:
    def __init__(self, g: dict, dem: np.ndarray):
        self.g, self.dem = g, dem

    def rc(self, lat: float, lon: float) -> tuple[int, int]:
        g = self.g
        r = int((g["nord"] - lat) / g["dlat"])
        c = int((lon - g["ouest"]) / g["dlon"])
        return min(max(r, 0), g["lignes"] - 1), min(max(c, 0), g["colonnes"] - 1)

    def alt(self, lat: float, lon: float) -> float:
        return round(float(self.dem[self.rc(lat, lon)]), 1)

    def dist_m(self, a: tuple[float, float], b: tuple[float, float]) -> float:
        return math.hypot((a[0] - b[0]) * self.g["m_par_deg_lat"], (a[1] - b[1]) * self.g["m_par_deg_lon"])

    def offset(self, lat: float, lon: float, east_m: float, north_m: float) -> tuple[float, float]:
        return lat + north_m / self.g["m_par_deg_lat"], lon + east_m / self.g["m_par_deg_lon"]


def poi_matches(f: dict, osm_tags: dict) -> bool:
    p = f["properties"]
    for k, v in osm_tags.items():
        if p.get("cle") != k or (v != "*" and p.get("valeur") != v):
            return False
    return True


def build_places(zone: dict, layers: dict, g: dict, s: Sampler) -> dict:
    pois = layers["pois"]
    pt = lambda f: (f["geometry"]["coordinates"][1], f["geometry"]["coordinates"][0])  # noqa: E731

    # origine du repère local : donnée, sinon le nœud « ville » du nom de la zone, sinon le centre
    if zone.get("origine"):
        origin, origin_src = (zone["origine"]["lat"], zone["origine"]["lon"]), "zone.json"
    else:
        towns = [f for f in pois if f["properties"].get("cle") == "place"
                 and f["properties"].get("valeur") in ("town", "city")]
        named = [f for f in towns if zone["nom"].lower() in (f["properties"].get("nom") or "").lower()]
        if named or towns:
            origin, origin_src = pt((named or towns)[0]), "osm"
        else:
            origin, origin_src = ((g["sud"] + g["nord"]) / 2, (g["ouest"] + g["est"]) / 2), "centre"

    specs = zone.get("lieux", [])
    resolved: dict[str, dict] = {}
    missing = []
    # 1) coordonnées données à la main, sinon objet OSM le plus proche de l'origine
    for spec in specs:
        entry = {k: spec[k] for k in ("id", "nom", "type")}
        if spec.get("lat") is not None and spec.get("lon") is not None:
            entry.update(lat=spec["lat"], lon=spec["lon"], source="manuel")
        else:
            cands = [f for f in pois if spec.get("osm") and poi_matches(f, spec["osm"])]
            if not cands:
                missing.append(spec)
                continue
            best = min(cands, key=lambda f: s.dist_m(pt(f), origin))
            lat, lon = pt(best)
            entry.update(lat=lat, lon=lon, source="osm", osm=best["properties"]["osm"])
            if best["properties"].get("nom"):
                entry["nom_osm"] = best["properties"]["nom"]
        resolved[spec["id"]] = entry
    # 2) lieux introuvables : à côté du lieu de rattachement (« pres_de »), sinon répartis sur un
    #    cercle de 300 m autour de l'origine. Marqués « à vérifier » : à corriger dans zone.json.
    free = [sp for sp in missing if sp.get("pres_de") not in resolved]
    for spec in missing:
        entry = {k: spec[k] for k in ("id", "nom", "type")}
        anchor = resolved.get(spec.get("pres_de"))
        if anchor:
            lat, lon = s.offset(anchor["lat"], anchor["lon"], 80, 0)
        else:
            a = 2 * math.pi * free.index(spec) / max(len(free), 1)
            lat, lon = s.offset(*origin, 300 * math.cos(a), 300 * math.sin(a))
        entry.update(lat=lat, lon=lon, source="provisoire")
        resolved[spec["id"]] = entry
    lieux = []
    for spec in specs:
        e = resolved[spec["id"]]
        e.update(lat=round(e["lat"], 6), lon=round(e["lon"], 6), alt=s.alt(e["lat"], e["lon"]),
                 a_verifier=e["source"] == "provisoire" or bool(spec.get("a_verifier")))
        if "portee_m" in spec:                 # postes de Largueurs (tools/implantation.py)
            e["portee_m"] = spec["portee_m"]
        lieux.append(e)

    points_eau = []
    for f in layers["eau"]:
        geom = shape(f["geometry"])
        if geom.geom_type not in ("Polygon", "MultiPolygon"):
            continue
        area = geom.area * g["m_par_deg_lat"] * g["m_par_deg_lon"]
        if area < 3000:
            continue
        c = geom.representative_point()
        points_eau.append({"nom": f["properties"].get("nom") or "Plan d'eau", "osm": f["properties"]["osm"],
                           "lat": round(c.y, 6), "lon": round(c.x, 6), "alt": s.alt(c.y, c.x),
                           "superficie_m2": round(area)})
    points_eau.sort(key=lambda p: -p["superficie_m2"])

    sites, localites = [], []
    for f in pois:
        p = f["properties"]
        lat, lon = pt(f)
        if (p.get("cle"), p.get("valeur")) in {("tourism", "camp_site"), ("tourism", "picnic_site"),
                                               ("tourism", "viewpoint"), ("tourism", "attraction"),
                                               ("leisure", "park"), ("leisure", "nature_reserve")}:
            sites.append({"nom": p.get("nom") or p["valeur"], "type": p["valeur"], "osm": p["osm"],
                          "lat": lat, "lon": lon, "alt": s.alt(lat, lon)})
        elif p.get("cle") == "place":
            localites.append({"nom": p.get("nom"), "type": p["valeur"], "lat": lat, "lon": lon,
                              "alt": s.alt(lat, lon)})

    return {
        "origine": {"lat": round(origin[0], 6), "lon": round(origin[1], 6), "alt": s.alt(*origin),
                    "source": origin_src},
        "lieux": lieux, "points_eau": points_eau, "sites_visiteurs": sites, "localites": localites,
    }


# ======================================================================= principal

def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("zone", help="nom du dossier dans data/world/")
    ap.add_argument("--refresh", action="store_true", help="retélécharger OpenStreetMap (sinon cache)")
    args = ap.parse_args()

    out = ROOT / "data" / "world" / args.zone
    zone = json.loads((out / "zone.json").read_text(encoding="utf-8"))
    g = make_grid(zone)
    print(f"Zone {zone['nom']} : {g['lignes']} x {g['colonnes']} cellules de {g['cellule_m']:.0f} m "
          f"({g['colonnes'] * g['cellule_m'] / 1000:.1f} x {g['lignes'] * g['cellule_m'] / 1000:.1f} km)")

    print("Relief (Copernicus GLO-30)")
    dem_urls = [DEM_URL.format(t=tile_name(la, lo, "_00_") + "_00") for la, lo in tiles(g, 1)]
    dem = warp_remote(dem_urls, g, Resampling.bilinear, np.float32)

    print("Occupation du sol (ESA WorldCover 2021)")
    wc_urls = [WC_URL.format(t=tile_name(la, lo, "")) for la, lo in tiles(g, 3)]
    landcover = warp_remote(wc_urls, g, Resampling.mode, np.float32)
    landcover = np.rint(landcover).astype(np.uint8)
    treecover = warp_remote(wc_urls, g, Resampling.average, np.float32,
                            src_fn=lambda a: (a == 10).astype(np.float32) * 100)
    treecover = np.clip(np.rint(treecover), 0, 100).astype(np.uint8)
    fuel = fuel_from_cover(landcover, treecover)

    print("OpenStreetMap (Overpass)")
    osm = fetch_osm(g, out / "_cache" / "osm.json", args.refresh)
    layers = classify_osm(osm, g)
    (out / "osm").mkdir(parents=True, exist_ok=True)
    for name, feats in layers.items():
        fc = {"type": "FeatureCollection", "features": feats}
        (out / "osm" / f"{name}.geojson").write_text(json.dumps(fc, ensure_ascii=False, separators=(",", ":")),
                                                     encoding="utf-8")
        print(f"   {name} : {len(feats)} objets")

    s = Sampler(g, dem)
    places = build_places(zone, layers, g, s)
    (out / "places.json").write_text(json.dumps(places, ensure_ascii=False, indent=2), encoding="utf-8")

    print("Rendus")
    (out / "render").mkdir(exist_ok=True)
    hs = hillshade(dem, g)
    relief = hypsometric(dem) * (0.35 + 0.9 * hs[..., None])
    alpha = np.full(dem.shape + (1,), 255.0)
    write_png(out / "render" / "relief.png", np.clip(np.concatenate([relief, alpha], -1), 0, 255).astype(np.uint8))
    shade = np.zeros(dem.shape + (4,), np.uint8)
    shade[..., 3] = np.clip((1.0 - hs) * 200, 0, 200).astype(np.uint8)
    write_png(out / "render" / "ombrage.png", shade)
    fuel_rgba = np.zeros(dem.shape + (4,), np.uint8)
    for code, (_, col) in FUEL.items():
        if col:
            fuel_rgba[fuel == code] = (*col, 255)
    write_png(out / "render" / "combustible.png", fuel_rgba)
    np.rint(dem).astype("<i2").tofile(out / "render" / "dem.bin")
    fuel.tofile(out / "render" / "fuel.bin")

    np.savez_compressed(out / "grids.npz", dem=dem, landcover=landcover, treecover=treecover, fuel=fuel)

    counts = np.bincount(fuel.ravel(), minlength=len(FUEL))
    meta = {
        "zone": args.zone, "nom": zone["nom"], "description": zone.get("description"),
        "construit_le": dt.datetime.now().isoformat(timespec="seconds"),
        "grille": {k: (round(v, 9) if isinstance(v, float) else v) for k, v in g.items()},
        "origine": places["origine"],
        "altitude": {"min": round(float(dem.min()), 1), "max": round(float(dem.max()), 1),
                     "moyenne": round(float(dem.mean()), 1)},
        "combustible": {str(k): {"nom": FUEL[k][0], "couleur": FUEL[k][1], "part": round(float(counts[k]) / fuel.size, 4)}
                        for k in FUEL},
        "couvert_arbore_moyen": round(float(treecover.mean()), 1),
        "fichiers": {"grilles": "grids.npz", "lieux": "places.json",
                     "osm": {k: f"osm/{k}.geojson" for k in layers},
                     "rendus": {"relief": "render/relief.png", "ombrage": "render/ombrage.png",
                                "combustible": "render/combustible.png", "dem": "render/dem.bin",
                                "fuel": "render/fuel.bin"}},
        "sources": [
            {"nom": "Copernicus GLO-30 DEM", "licence": "Copernicus DEM licence", "attribution": "© DLR e.V. 2010-2014 et © Airbus Defence and Space GmbH 2014-2018, fourni par l'ESA (Copernicus)", "tuiles": dem_urls},
            {"nom": "ESA WorldCover 2021 v200", "licence": "CC BY 4.0", "attribution": "© ESA WorldCover project 2021 / Contains modified Copernicus Sentinel data (2021)", "tuiles": wc_urls},
            {"nom": "OpenStreetMap", "licence": "ODbL 1.0", "attribution": "© contributeurs OpenStreetMap",
             "date_donnees": osm.get("osm3s", {}).get("timestamp_osm_base")},
        ],
    }
    (out / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"Altitude {meta['altitude']['min']:.0f} à {meta['altitude']['max']:.0f} m, "
          f"couvert arboré moyen {meta['couvert_arbore_moyen']} %")
    for p in places["lieux"]:
        flag = "  <- À VÉRIFIER (placé provisoirement)" if p["a_verifier"] else ""
        print(f"   {p['id']:<18} {p['lat']:.5f}, {p['lon']:.5f}  {p['alt']:.0f} m  [{p['source']}]{flag}")
    print(f"Paquet monde écrit dans {out.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
