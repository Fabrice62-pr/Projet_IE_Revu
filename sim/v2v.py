"""Communication entre drones (entraide) : balises de position, tables de voisins, demandes d'aide.

Chaque drone en vol diffuse une balise LoRa (position, rôle, disponibilité, batterie, boules) ; ceux qui
l'entendent la rangent dans leur table de voisins. Les drones posés sont représentés par la passerelle de leur
base ou de leur poste : les passerelles, reliées entre elles en 4G, diffusent un résumé de ce qu'elles savent.

Demande d'aide, de drone à drone (le poste de commandement n'est pas dans la boucle) :
    1. le demandeur classe les drones de sa table, capables et annoncés libres, par temps d'arrivée estimé
       (pour confirmer un feu, s'il est lui-même libre et le plus rapide, il y va sans rien demander) ;
    2. il interroge le premier ; celui-ci vérifie lui-même qu'il est libre, qu'il a l'énergie (aller, temps sur
       zone, retour) et la charge utile, puis accepte (et part) ou refuse ;
    3. refus ou silence (« delai_reponse_s », une répétition) : demande au suivant ; liste épuisée : le PC reprend
       la main (ses règles ne sont suspendues que pendant la négociation).
Libre = posé et prêt, en patrouille ou en retour ; jamais en pilotage manuel ni en retour automatique (batterie,
vent, liaison). Le PC est informé dès qu'un message peut l'atteindre et peut annuler une aide (veto).

Les messages courts passent de drone en drone (tous les drones retransmettent, « sauts_max » au plus), alors que
la télémétrie complète ne passe que par les Relais (sim/comms.py) : une alerte sort donc d'une vallée masquée
dès qu'un voisin est relié. Les tirages aléatoires (messages perdus) ont leur propre flux.
"""
from __future__ import annotations

import math
from collections import deque

import numpy as np

from .drones.drone import ground_speed
from .drones.physics import air_density

NET = "PC"                                   # réseau sol : PC, postes, bases avancées (reliés entre eux en 4G)
KINDS = {"confirmer": "confirmation", "attaquer": "attaque", "relayer": "relais radio", "remplacer": "relève"}
LOITER = {"confirmer": 300.0, "attaquer": 90.0, "relayer": 600.0, "remplacer": 300.0}
ROLES = {"confirmer": ("eclaireur", "sentinelle"), "attaquer": ("largueur",), "relayer": ("relais",)}
CLOSED = {"eteint", "leve", "fusionne"}


def lora_airtime_s(payload: int, sf: int = 9, bw_hz: float = 125e3, preamble: int = 8) -> float:
    """Durée d'émission d'un paquet LoRa (formule Semtech, codage 4/5, en-tête explicite, CRC)."""
    ts = 2 ** sf / bw_hz
    de = 1 if ts > 0.016 else 0
    n = 8 + max(math.ceil((8 * payload - 4 * sf + 28 + 16) / (4 * (sf - 2 * de))) * 5, 0)
    return (preamble + 4.25 + n) * ts


class Mesh:
    def __init__(self, fleet, cfg: dict):
        self.fleet = fleet
        self.sim = fleet.sim
        self.on = bool(cfg.get("actif", True))
        self.kinds = [k for k in KINDS if k in cfg.get("demandes", list(KINDS))]
        self.beacon_s = float(cfg.get("balise_s", 10))
        self.ground_s = float(cfg.get("balise_sol_s", 30))
        self.forget_s = float(cfg.get("oubli_s", 60))
        self.timeout_s = float(cfg.get("delai_reponse_s", 3))
        self.hop_s = float(cfg.get("latence_saut_s", 0.5))
        self.max_hops = int(cfg.get("sauts_max", 4))
        self.loss = float(cfg.get("perte_max", 0.10))       # perte d'un message en limite de portée
        self.retry_s = float(cfg.get("nouvel_essai_s", 60))
        self.lead_s = float(cfg.get("releve_avance_s", 240))
        self.sf = int(cfg.get("facteur_etalement", 9))
        self.air_beacon = lora_airtime_s(int(cfg.get("balise_octets", 30)), self.sf)
        self.air_msg = lora_airtime_s(int(cfg.get("message_octets", 24)), self.sf)
        self.rng = np.random.default_rng([self.sim.seed, 7])
        self.graph: dict[str, dict[str, float]] = {}        # liaisons directes : {a: {b: qualité}}
        self.tables: dict[str, dict[str, dict]] = {}        # {drone: {autre drone: dernière balise entendue}}
        self.net: dict[str, dict] = {}                      # balises entendues par les passerelles
        self._graph_acc = 1e9
        self._ground_acc = 1e9
        self._want_acc = 0.0
        self._next_beacon: dict[str, float] = {}
        self._air: deque = deque()                          # (instant, durée d'émission) sur 60 s
        self.requests: list[dict] = []
        self._mail: list[tuple] = []                        # messages en transit : (arrivée, n°, effet)
        self._seq = 0
        self._cool: dict[tuple, float] = {}
        self._refused: dict[tuple, float] = {}              # (demande, drone) : pas réinterrogé avant cet instant
        self._news: list[tuple] = []                        # comptes rendus en attente d'un chemin vers le PC
        self._relayed_t: dict[str, float] = {}
        self.stats = {"demandes": 0, "acceptees": 0, "delais": [], "alertes_relayees": 0, "refus": 0, "veto": 0, "soi_meme": 0}

    # ------------------------------------------------------------- liaisons
    @staticmethod
    def airborne(d) -> bool:
        return d.flying or d.state == "RELAY_LANDED"

    def _update_graph(self, stations) -> None:
        radio = self.fleet.radio
        ok = radio.sens + radio.margin
        air = [d for d in self.fleet.drones if self.airborne(d)]
        pos = {d.id: (d.x, d.y + (1.5 if d.state == "RELAY_LANDED" else 0.0), d.z) for d in air}
        g: dict[str, dict[str, float]] = {d.id: {} for d in air}
        g[NET] = {}

        def link(a, pa, ga, b, pb, gb):
            if radio.free_rssi(pa, pb, ga, gb) < ok:        # hors de portée même en vue directe
                return
            r = radio.link_rssi(pa, pb, ga, gb)
            if r >= ok:
                g[a][b] = g[b][a] = max(radio.quality(r), g[a].get(b, 0.0))
        for i, a in enumerate(air):
            for b in air[i + 1:]:
                link(a.id, pos[a.id], a.m.radio_gain, b.id, pos[b.id], b.m.radio_gain)
            for _sid, sp in stations:
                link(a.id, pos[a.id], a.m.radio_gain, NET, sp, radio.g_default)
        self.graph = g

    def route(self, src: str, dst: str) -> list[str] | None:
        """Chemin le plus court (en sauts) entre deux drones, ou vers le réseau sol ; None si aucun. Un drone posé,
        ou qui vient de décoller (pas encore dans le graphe), est joint par la passerelle de sa base."""
        def node(i):
            d = self.fleet.by_id.get(i)
            return NET if d is not None and (i not in self.graph or not self.airborne(d)) else i
        a, b = node(src), node(dst)
        if a == b:
            return [a]
        if a not in self.graph or b not in self.graph:
            return None
        prev = {a: None}
        q = deque([(a, 0)])
        while q:
            n, h = q.popleft()
            if h >= self.max_hops:
                continue
            for m in self.graph[n]:
                if m in prev:
                    continue
                prev[m] = n
                if m == b:
                    path = [b]
                    while prev[path[-1]] is not None:
                        path.append(prev[path[-1]])
                    return path[::-1]
                q.append((m, h + 1))
        return None

    def linked(self, did: str) -> bool:
        """Un message court du drone peut-il atteindre le PC (directement, par un Relais ou par des voisins) ?"""
        return self.fleet.by_id[did].connected or self.route(did, NET) is not None

    def _lost(self, q: float) -> bool:
        return bool(self.rng.random() < self.loss * (1.0 - q))

    def _tx(self, t: float, dur: float) -> None:
        self._air.append((t, dur))

    def channel_pct(self) -> float:
        """Occupation du canal LoRa sur la dernière minute (créneaux calés sur l'heure GPS, sans collision)."""
        while self._air and self._air[0][0] < self.sim.t - 60.0:
            self._air.popleft()
        return round(100.0 * sum(x for _, x in self._air) / 60.0, 1)

    def _send(self, src: str, dst: str, t: float, fn) -> None:
        """Message court, de proche en proche ; perdu s'il n'y a pas de chemin ou si un saut échoue."""
        path = self.route(src, dst)
        if path is None:
            return
        for a, b in zip(path, path[1:]):
            self._tx(t, self.air_msg)
            if self._lost(self.graph[a].get(b, 0.0)):
                return
        self._seq += 1
        self._mail.append((t + self.hop_s * max(1, len(path) - 1), self._seq, fn))
        self._mail.sort(key=lambda m: m[:2])

    # ------------------------------------------------------------- balises et tables de voisins
    def free(self, d) -> bool:
        """Libre pour aider : posé et prêt, en patrouille, ou en retour sans cause (fin de mission)."""
        if d.manual or d.failsafe or (d.m.payload and d.payload <= 0):
            return False
        if d.state == "RETURN_BASE":
            return not (d.task or {}).get("reason")
        return d.state in ("IDLE", "PATROL")

    def _snapshot(self, d, t: float) -> dict:
        return {"id": d.id, "role": d.m.role, "x": d.x, "y": d.y, "z": d.z, "free": self.free(d), "payload": d.payload,
                "battery": round(d.battery_pct), "parked": not self.airborne(d), "t": t}

    def _beacons(self, dt: float, t: float) -> None:
        n = len(self.fleet.drones)
        for k, d in enumerate(self.fleet.drones):
            if not self.airborne(d):
                self._next_beacon.pop(d.id, None)
                self.tables.pop(d.id, None)                 # moteurs coupés : table vide au prochain décollage
                continue
            due = self._next_beacon.get(d.id, t)            # première balise au décollage, puis créneau fixe
            if t < due:
                continue
            slot = self.beacon_s * k / n
            self._next_beacon[d.id] = (math.floor((t - slot) / self.beacon_s) + 1) * self.beacon_s + slot
            self._tx(t, self.air_beacon)
            snap = self._snapshot(d, t)
            for m, q in self.graph.get(d.id, {}).items():
                if self._lost(q):
                    continue
                if m == NET:
                    self.net[d.id] = dict(snap)
                else:
                    self.tables.setdefault(m, {})[d.id] = dict(snap, direct=True)
        self._ground_acc += dt
        if self._ground_acc >= self.ground_s:               # résumé diffusé par les passerelles
            self._ground_acc = 0.0
            for d in self.fleet.drones:
                if d.state in ("IDLE", "SWAP"):
                    self.net[d.id] = self._snapshot(d, t)
                elif d.state == "TRANSPORT":
                    self.net.pop(d.id, None)
            fresh = [s for s in self.net.values() if s["parked"] or t - s["t"] < self.forget_s]
            heard = [d for d in self.fleet.drones
                     if self.airborne(d) and (NET in self.graph.get(d.id, {}) or d.connected)]
            if heard and fresh:
                self._tx(t, lora_airtime_s(min(220, 6 + 9 * len(fresh)), self.sf))
            for d in heard:
                tab = self.tables.setdefault(d.id, {})
                for s in fresh:
                    old = tab.get(s["id"])
                    if s["id"] != d.id and (old is None or s["t"] > old["t"]):
                        tab[s["id"]] = dict(s, direct=False)
        for tab in self.tables.values():
            for i in [i for i, s in tab.items() if t - s["t"] > (300.0 if s["parked"] else self.forget_s)]:
                del tab[i]

    def neighbors(self, d, t: float) -> list[dict]:
        """Drones en vol entendus directement, du plus proche au plus lointain."""
        out = [{"id": s["id"], "d": round(math.hypot(s["x"] - d.x, s["z"] - d.z)), "age": round(t - s["t"]), "free": s["free"]}
               for s in self.tables.get(d.id, {}).values() if s["direct"] and not s["parked"]]
        return sorted(out, key=lambda s: s["d"])

    # ------------------------------------------------------------- pas de simulation
    def step(self, dt: float, t: float, stations) -> None:
        if not self.on:
            return
        self._graph_acc += dt
        if self._graph_acc >= max(5.0, 0.25 * self.sim.speed):
            self._graph_acc = 0.0
            self._update_graph(stations)
        self._beacons(dt, t)
        while self._mail and self._mail[0][0] <= t:
            self._mail.pop(0)[2](t)
        for r in self.requests:
            if r["status"] == "negociation" and t >= r["deadline"]:
                self._no_answer(r, t)
        self._want_acc += dt
        if self._want_acc >= 2.0:
            self._want_acc = 0.0
            self._needs(t)
            self._follow_up(t)
            self._flush_news()

    # ------------------------------------------------------------- besoins d'aide
    def on_detection(self, d, kind: str, det: dict, t: float, reported: bool) -> None:
        """Après une détection : demander une confirmation, ou des Largueurs si le feu est confirmé.
        reported : le PC a reçu l'alerte (l'incident existe) ; sinon le drone est isolé avec ses voisins."""
        if not self.on or d.manual:
            return
        fleet = self.fleet
        inc = None
        if reported:
            inc = fleet.incident((d.task or {}).get("incident"))
            if inc is None or inc["status"] in CLOSED:
                inc = fleet._find(det["x"], det["z"], 600 if kind == "chaud" else 2500, det["precision_m"])
            if inc is None:
                return
            if inc["confirmed"]:
                self._want_attack(d, inc, t)
                return
            if fleet.assigned(inc, "observe"):
                return
        x, z, prec = (inc["x"], inc["z"], inc["precision"]) if inc else (det["x"], det["z"], det["precision_m"])
        self.ask("confirmer", d, t, inc, x, z, prec)

    def _want_attack(self, d, inc: dict, t: float) -> None:
        if self.fleet._known_burning(inc) == 0:
            return
        engaged = sum(1 for a in self.fleet.assigned(inc) if a.m.role == "largueur")
        need = self.fleet.droppers_wanted(inc) - engaged
        if need > 0:
            self.ask("attaquer", d, t, inc, inc["x"], inc["z"], inc["precision"], need=need)

    def _needs(self, t: float) -> None:
        fleet = self.fleet
        for d in fleet.drones:
            if d.manual or not d.flying or d.state in ("STARTING", "LANDING", "RETURN_BASE"):
                continue
            task = d.task or {}
            inc = fleet.incident(task.get("incident"))
            if inc is None or inc["status"] in CLOSED:
                continue
            # liaison perdue en mission : relais demandé par un voisin encore à portée
            if not d.connected and d.lost_since is not None and t - d.lost_since > 4 \
                    and task["type"] in ("observe", "drop") and not fleet.assigned(inc, "relay"):
                if any(s["role"] == "relais" and s["free"] for s in self.tables.get(d.id, {}).values()):
                    self.ask("relayer", d, t, inc, d.x, d.z, 0.0)
            # relève avant le retour automatique pour batterie (drones en observation, relais en vol)
            if d.state in ("OBSERVE", "RELAY") and task["type"] in ("observe", "relay") and d.power_w > 0 and not d.relieved_by:
                left = (d.energy - d.rtl_need_wh(self.sim.weather)) / d.power_w * 3600.0
                if left < self.lead_s:
                    tx, tz = task["target"]
                    self.ask("remplacer", d, t, inc, tx, tz, 0.0)

    # ------------------------------------------------------------- négociation
    def pending(self, inc: dict, kind: str) -> int:
        """Demandes en cours de négociation pour un incident (les règles du PC les comptent comme engagées)."""
        return sum(1 for r in self.requests
                   if r["status"] == "negociation" and r["kind"] == kind and r["incident"] == inc["id"])

    def _eta(self, s: dict, x: float, z: float) -> float:
        m = self.fleet.by_id[s["id"]].m
        w = self.sim.weather
        dist = math.hypot(x - s["x"], z - s["z"])
        if dist < 1:
            return 0.0
        wx, wz = w.wind_vector()
        gs, _ = ground_speed(m, air_density(s["y"], w.temperature), wx, wz, (x - s["x"]) / dist, (z - s["z"]) / dist)
        return dist / gs + (30.0 if s["parked"] else 0.0)   # posé : démarrage et montée

    def candidates(self, kind: str, d, x: float, z: float) -> list[dict]:
        """Drones de la table capables et annoncés libres, par temps d'arrivée estimé."""
        if kind != "remplacer":
            roles = ROLES[kind]
        else:
            roles = ROLES["confirmer"] if d.m.role in ROLES["confirmer"] else (d.m.role,)
        out = []
        for s in self.tables.get(d.id, {}).values():
            if not s["free"] or s["role"] not in roles or (kind == "attaquer" and s["payload"] <= 0):
                continue
            if self.route(d.id, s["id"]) is None:           # connu, mais aucun voisin ne peut lui transmettre
                continue
            if math.hypot(x - s["x"], z - s["z"]) > 1300.0 * self.fleet.range_km(s["role"], LOITER[kind]):
                continue                                    # manifestement hors de portée : message inutile
            out.append(dict(s, eta=round(self._eta(s, x, z))))
        return sorted(out, key=lambda s: s["eta"])

    def ask(self, kind: str, d, t: float, inc: dict | None, x: float, z: float, prec: float, need: int = 1) -> None:
        """Nouvelle demande d'aide, sauf si une demande équivalente est en cours, récente ou refusée par le PC."""
        if not self.on or kind not in self.kinds:
            return
        iid = inc["id"] if inc else None
        key = (kind, iid or d.id, d.id if kind in ("relayer", "remplacer") else "")
        if self._cool.get(key, -1.0) > t or (inc and kind in inc.get("veto", ())):
            return
        for r in self.requests:
            if r["kind"] != kind or r["status"] not in ("negociation", "acceptee"):
                continue
            if r["key"] == key and not (r["status"] == "acceptee" and kind == "attaquer"):
                return
            if iid is None and math.hypot(r["x"] - x, r["z"] - z) < 1500.0:      # autre drone isolé, même foyer
                return
        pt = None
        if kind == "relayer":                               # point haut voyant la station sol et le drone masqué
            self._cool[key] = t + self.retry_s              # (calcul coûteux : une fois par essai)
            pt = self.fleet.relay_point(self.fleet.relay_targets(d))
            x, z = pt[0], pt[1]
        cands = [c for c in self.candidates(kind, d, x, z) if self._refused.get((key, c["id"]), -1.0) <= t]
        if kind == "confirmer" and self._go_myself(d, t, inc, x, z, prec, cands):
            return
        if not cands:                                       # personne à interroger : le PC décide, comme avant
            return
        self._cool[key] = t + self.retry_s
        r = {"id": f"D{len(self.requests) + 1}", "kind": kind, "by": d.id, "incident": iid, "x": x, "z": z,
             "precision": prec, "t": t, "status": "negociation", "cands": cands, "k": -1, "tries": 0, "need": need,
             "helpers": [], "deadline": t, "asked": [], "key": key, "pt": pt, "t_end": None, "veto": False}
        self.requests.append(r)
        self.stats["demandes"] += 1
        others = ", ".join(c["id"] for c in cands[1:4])
        what = KINDS[kind] + (f" {iid}" if iid else "")
        self._report(d.id, "drones", "help_requested", r,
                     f"demande d'aide {r['id']} ({what}) : j'interroge {cands[0]['id']}" + (f", puis {others}." if others else "."))
        self._next(r, t)

    def _go_myself(self, d, t: float, inc: dict | None, x: float, z: float, prec: float, cands: list[dict]) -> bool:
        """Le drone qui a vu le feu y va lui-même s'il est libre, capable et plus rapide que ses voisins (sans
        voisin : seulement si le PC ne peut pas décider à sa place, liaison perdue)."""
        if d.m.role not in ROLES["confirmer"] or not self.free(d) or not d.flying:
            return False
        if (not cands and inc is not None) or (cands and cands[0]["eta"] < self._eta(self._snapshot(d, t), x, z)):
            return False
        if not self.fleet.can_reach(d, x, z, LOITER["confirmer"]):
            return False
        d.assign(self.fleet.observe_task(inc or {"id": None, "x": x, "z": z, "precision": prec, "confirmed": False}, d), t)
        self.stats["soi_meme"] += 1
        if self.linked(d.id):
            self.sim.radio(d.id, NET, "drones", f"je vais confirmer {inc['id'] if inc else 'ce foyer'} moi-même : aucun voisin libre n'est plus proche.")
        return True

    def _next(self, r: dict, t: float) -> None:
        r["k"] += 1
        r["tries"] = 0
        if len(r["helpers"]) >= r["need"] or r["k"] >= len(r["cands"]):
            self._finish(r, t)
            return
        self._ask_current(r, t)

    def _ask_current(self, r: dict, t: float) -> None:
        k = r["k"]
        who = r["cands"][k]["id"]
        r["tries"] += 1
        hops = len(self.route(r["by"], who) or [0, 0]) - 1
        r["deadline"] = t + self.timeout_s + 2 * self.hop_s * max(0, hops - 1)
        self._send(r["by"], who, t, lambda tt: self._receive(r, k, who, tt))

    def _no_answer(self, r: dict, t: float) -> None:
        if r["tries"] < 2:
            self._ask_current(r, t)
            return
        r["asked"].append([r["cands"][r["k"]]["id"], "sans réponse"])
        self._next(r, t)

    def _receive(self, r: dict, k: int, who: str, t: float) -> None:
        """Chez le drone sollicité : décision avec SES données réelles, puis réponse."""
        if r["veto"]:
            return
        h = self.fleet.by_id[who]
        reason = None
        if who not in r["helpers"]:                         # sinon : acceptation perdue en route, il la répète
            reason = self.refusal(r, h)
            if reason is None and not self._engage(r, h, t):
                reason = "mission déjà couverte"
        self._send(who, r["by"], t, lambda tt: self._answer(r, k, who, reason, tt))

    def refusal(self, r: dict, h) -> str | None:
        if h.manual:
            return "pilotage manuel"
        if not self.free(h):
            return "mission en cours"
        w = self.sim.weather
        if w.wind_speed > h.m.wind_max or w.gust_now > 1.5 * h.m.wind_max:
            return "vent trop fort"
        loiter = 60.0 if r["pt"] and r["pt"][2] else LOITER[r["kind"]]    # relais posé : moteurs coupés
        if not self.fleet.can_reach(h, r["x"], r["z"], loiter):
            return "batterie insuffisante"
        return None

    def _engage(self, r: dict, h, t: float) -> bool:
        """Le drone sollicité se donne la tâche demandée."""
        fleet, kind = self.fleet, r["kind"]
        by = fleet.by_id[r["by"]]
        inc = fleet.incident(r["incident"])
        if inc is not None and inc["status"] in CLOSED:
            return False
        if kind == "confirmer":
            task = fleet.observe_task(inc or {"id": None, "x": r["x"], "z": r["z"], "precision": r["precision"],
                                              "confirmed": False}, h)
        elif kind == "attaquer":
            if inc is None or (inc["status"] == "etabli" and not fleet.braking):
                return False
            task = fleet.drop_task(inc, h)
        elif kind == "relayer":
            px, pz, landed = r["pt"]
            task = {"type": "relay", "target": (px, pz), "agl": 100.0, "land": landed, "incident": r["incident"]}
        else:
            old = by.task or {}
            if old.get("type") == "observe" and inc is not None:
                task = fleet.observe_task(inc, h)
            elif old.get("type") == "relay":
                task = {k: v for k, v in old.items() if not k.startswith("_") and k not in ("since", "v2v")}
            else:
                return False
            by.relieved_by = h.id
        task["v2v"] = r["id"]
        r["helpers"].append(h.id)
        h.assign(task, t)
        return True

    def _answer(self, r: dict, k: int, who: str, reason: str | None, t: float) -> None:
        if r["status"] != "negociation" or r["k"] != k:     # réponse tardive : déjà passé au suivant
            return
        r["asked"].append([who, reason or "accepte"])
        if reason is None:
            self.stats["acceptees"] += 1
            self.stats["delais"].append(t - r["t"])
            what = KINDS[r["kind"]] + (f" {r['incident']}" if r["incident"] else "")
            mins = max(1, round(r["cands"][k]["eta"] / 60))
            self._report(who, r["by"], "help_accepted", r, f"{r['id']} acceptée, je pars : {what} (environ {mins} min).", who)
        else:
            self.stats["refus"] += 1
            if reason == "batterie insuffisante":           # vrai aussi dans une minute : inutile d'insister
                self._refused[(r["key"], who)] = t + 180.0
        self._next(r, t)

    def _finish(self, r: dict, t: float) -> None:
        r["t_end"] = t
        if r["helpers"]:
            r["status"] = "acceptee"
            return
        r["status"] = "echec"
        inc = self.fleet.incident(r["incident"])
        if inc is not None:
            inc["last_update"] = -1e9                       # les règles du PC reprennent la main tout de suite
        why = ", ".join(f"{i} ({a})" for i, a in r["asked"])
        self._report(r["by"], NET, "help_failed", r, f"{r['id']} ({KINDS[r['kind']]}) sans aide : {why}. Le PC est prévenu.")

    # ------------------------------------------------------------- suivi
    def _on_request(self, r: dict) -> list:
        return [h for h in (self.fleet.by_id[i] for i in r["helpers"]) if (h.task or {}).get("v2v") == r["id"]]

    def _follow_up(self, t: float) -> None:
        fleet = self.fleet
        for r in self.requests:
            if r["status"] != "acceptee":
                continue
            by = fleet.by_id[r["by"]]
            if r["veto"]:
                for h in self._on_request(r):
                    if not h.manual and (h.connected or self.route(NET, h.id) is not None):
                        fleet.release_drone(h, t)
                if not self._on_request(r):
                    r["status"], r["t_end"] = "veto", t
                    if by.relieved_by in r["helpers"]:
                        by.relieved_by = None
                continue
            team = self._on_request(r)
            if not team:
                r["status"] = "terminee"
                if by.relieved_by in r["helpers"]:
                    by.relieved_by = None
                continue
            if r["kind"] == "remplacer":                    # relève sur place : le demandeur rentre
                for h in team:
                    tx, tz = h.task.get("target") or (r["x"], r["z"])
                    near = max(400.0, 1.5 * float(h.task.get("radius") or 0.0))
                    if math.hypot(h.x - tx, h.z - tz) < near and by.state in ("OBSERVE", "RELAY") and not by.manual \
                            and by.relieved_by == h.id:
                        by.assign({"type": "return"}, t)
            elif r["incident"] is None:                     # aide donnée sans PC : rattachée à l'incident dès qu'il existe
                inc = fleet._find(r["x"], r["z"], 1000, r["precision"])
                if inc is not None:
                    r["incident"] = inc["id"]
                    for h in team:
                        h.task["incident"] = inc["id"]
                elif t - r["t"] > 900.0:
                    for h in team:
                        if not h.manual:
                            fleet.release_drone(h, t)
        for d in fleet.drones:
            if d.relieved_by and not self.airborne(d):
                d.relieved_by = None

    # ------------------------------------------------------------- comptes rendus au PC, veto
    def _report(self, frm: str, to: str, event: str, r: dict, text: str, helper: str | None = None) -> None:
        self._news.append((frm, to, event, {"request": r["id"], "kind": r["kind"], "drone": r["by"], "helper": helper,
                                            "incident": r["incident"]}, text))
        self._flush_news()

    def _flush_news(self) -> None:
        news, self._news = self._news, []
        for n in news:
            frm, to, event, data, text = n
            if not self.linked(frm):                        # le PC l'apprendra quand le drone (ou un voisin) sera relié
                self._news.append(n)
                continue
            self.sim.radio(frm, to, "drones", text, "haute" if event == "help_failed" else "normale")
            d = self.fleet.by_id[frm]
            self.sim.emit(event, dict(data, role=d.m.role, position=[round(d.x, 1), round(d.y, 1), round(d.z, 1)]))

    def veto(self, rid: str, t: float) -> str:
        r = next((r for r in self.requests if r["id"] == rid), None)
        if r is None or r["status"] not in ("negociation", "acceptee") or r["veto"]:
            return f"Demande {rid} : rien à annuler"
        r["veto"] = True
        self.stats["veto"] += 1
        inc = self.fleet.incident(r["incident"])
        if inc is not None:
            inc.setdefault("veto", []).append(r["kind"])    # les drones ne redemandent pas la même aide pour ce feu
        if r["status"] == "negociation":
            r["status"], r["t_end"] = "acceptee" if r["helpers"] else "veto", t
        self._follow_up(t)
        away = [h.id for h in self._on_request(r)]
        self.sim.emit("help_vetoed", {"request": rid, "kind": r["kind"], "drone": r["by"], "incident": r["incident"]})
        return f"Veto du PC sur {rid} ({KINDS[r['kind']]})" + \
            (f" : {', '.join(away)} injoignable(s), ordre transmis dès que possible" if away else "")

    def relayed_alert(self, d, t: float) -> None:
        """Alerte d'un drone sans liaison, arrivée au PC de voisin en voisin (journal : une fois par 2 min)."""
        if t - self._relayed_t.get(d.id, -1e9) <= 120.0:
            return
        self._relayed_t[d.id] = t
        self.stats["alertes_relayees"] += 1
        via = ", ".join((self.route(d.id, NET) or [])[1:-1])
        self.sim.radio(d.id, "PC", "drones",
                       "sans liaison directe, alerte transmise de voisin en voisin" + (f" ({via})." if via else "."), "haute")

    # ------------------------------------------------------------- télémétrie
    def state(self, t: float) -> dict:
        if not self.on:
            return {"on": False}
        links = [[a, b, round(q, 2)] for a, nb in self.graph.items() for b, q in nb.items() if a < b and NET not in (a, b)]
        waiting = {n[3]["request"] for n in self._news}     # demandes dont le PC n'a pas encore reçu de nouvelles
        recent = [r for r in self.requests if r["id"] not in waiting
                  and (r["status"] in ("negociation", "acceptee") or t - (r["t_end"] or r["t"]) < 300.0)]
        return {"on": True, "links": links, "channel_pct": self.channel_pct(),
                "requests": [{"id": r["id"], "kind": r["kind"], "label": KINDS[r["kind"]], "by": r["by"],
                              "incident": r["incident"], "helpers": list(r["helpers"]), "status": r["status"],
                              "asked": r["asked"][-6:], "age": round(t - r["t"]), "veto": r["veto"],
                              "asking": r["cands"][r["k"]]["id"]
                              if r["status"] == "negociation" and r["k"] < len(r["cands"]) else None}
                             for r in recent[-12:]]}
