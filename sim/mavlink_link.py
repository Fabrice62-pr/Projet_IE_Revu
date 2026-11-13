"""Passerelles MAVLink (protocole des autopilotes ArduPilot / PX4) : vers le prototype réel.

1) Exportateur (MavlinkExporter) : chaque drone SIMULÉ est présenté comme un véhicule ArduPilot
   (identifiant système 1, 2, ... dans l'ordre de la flotte) sur une liaison UDP. QGroundControl ou
   Mission Planner (port 14550 par défaut) affichent alors la flotte simulée comme de vrais drones :
   position, altitude, cap, vitesse, batterie, mode, alertes (STATUSTEXT). Ordres acceptés : aller à
   un point (« Go to location », DO_REPOSITION, consigne de position), retour au lancement (RTL),
   atterrissage, stationnaire (LOITER), changement de mode. Ils passent sous contrôle manuel, comme
   un ordre du poste de commandement.

2) Véhicule externe (MavlinkVehicle) : un drone de la simulation est piloté par un VRAI autopilote
   (Pixhawk + télémétrie, ou ArduPilot SITL) : sa position, sa batterie et son mode viennent de la
   télémétrie MAVLink, et les tâches que lui donnent les règles sont traduites en commandes MAVLink
   (mode GUIDED, décollage, consignes de position, orbite par points successifs, RTL). Le reste de la
   simulation (feu, capteurs simulés, règles, poste de commandement) est inchangé.

Configuration (data/sim/config.json, section « mavlink ») :
    "exportateur": {"actif": true, "url": "udpout:127.0.0.1:14550", "hz": 4}
    "vehicules":   [{"drone": "ECL-1", "url": "udpin:0.0.0.0:14560"}]
Repères : MAVLink compte le cap depuis le Nord (sens horaire) ; la simulation depuis l'Est.
"""
from __future__ import annotations

import math
import os
import time

os.environ.setdefault("MAVLINK20", "1")
from pymavlink import mavutil  # noqa: E402

MAV = mavutil.mavlink
COPTER = {"IDLE": 0, "SWAP": 0, "TRANSPORT": 0, "STARTING": 4, "PATROL": 3, "OBSERVE": 4, "ORBIT": 4, "GOTO": 4,
          "HOLD": 5, "DROP": 4, "RELAY": 4, "RELAY_LANDED": 0, "RETURN_BASE": 6, "LANDING": 9}   # STABILIZE, GUIDED, AUTO, LOITER, RTL, LAND
PLANE = {"IDLE": 0, "SWAP": 0, "TRANSPORT": 0, "STARTING": 13, "PATROL": 10, "OBSERVE": 15, "ORBIT": 15, "GOTO": 15,
         "HOLD": 12, "DROP": 15, "RELAY": 15, "RELAY_LANDED": 0, "RETURN_BASE": 11, "LANDING": 11}  # MANUAL, TAKEOFF, AUTO, GUIDED, LOITER, RTL


def open_link(url: str, sysid: int, compid: int):
    """Connexion MAVLink. « udpout:hôte:port » : envoi vers un poste sol depuis un port local libre
    (pymavlink sous Windows lie sinon le MÊME numéro de port en local, en conflit avec un poste sol
    sur la même machine) ; le poste sol répond à ce port, comme à un autopilote."""
    if url.startswith("udpout:"):
        host, port = url[7:].rsplit(":", 1)
        conn = mavutil.mavlink_connection("udpin:0.0.0.0:0", source_system=sysid, source_component=compid)
        addr = (host, int(port))
        conn.clients.add(addr)                         # en mode serveur, pymavlink écrit à ses clients
        conn.clients_last_alive[addr] = time.time()
        conn.last_address = addr
        return conn
    return mavutil.mavlink_connection(url, source_system=sysid, source_component=compid)


def nav_heading(course_deg: float) -> float:
    """Cap de la simulation (0 = Est) -> cap aéronautique (0 = Nord)."""
    return (course_deg + 90.0) % 360.0


class MavlinkExporter:
    def __init__(self, sim, url: str, hz: float = 4.0, copies: list[str] | None = None):
        self.sim = sim
        self.conn = open_link(url, 1, 1)
        for c in copies or []:                        # autres destinataires (code embarqué, 2e poste sol)
            host, port = c.rsplit(":", 1)
            self.conn.clients.add((host, int(port)))
            self.conn.clients_last_alive[(host, int(port))] = time.time()
        self.period = 1.0 / max(hz, 0.5)
        self._next = 0.0
        self._home_next = 0.0
        self.sysid = {d.id: i + 1 for i, d in enumerate(sim.fleet.drones)}
        self.by_sysid = {v: k for k, v in self.sysid.items()}
        self.boot = time.monotonic()
        sim.log(f"MAVLink : flotte exportée sur {url} (" + ", ".join(f"{k}={v}" for k, v in self.sysid.items()) + ")")

    # ------------------------------------------------------------- émission
    def _ms(self) -> int:
        return int((time.monotonic() - self.boot) * 1000) & 0xFFFFFFFF

    def _send(self, sysid: int, fn, *args) -> None:
        self.conn.mav.srcSystem = sysid
        try:
            fn(*args)
        except OSError:
            pass                                     # aucun client à l'écoute : sans importance

    def poll(self) -> None:
        now = time.monotonic()
        self._receive()
        if now < self._next:
            return
        self._next = now + self.period
        home_due = now >= self._home_next
        if home_due:
            self._home_next = now + 5.0
        for d in self.sim.fleet.drones:
            self._telemetry(d, home_due)

    def _telemetry(self, d, home: bool) -> None:
        sid = self.sysid[d.id]
        mav = self.conn.mav
        w = self.sim.world
        fw = d.m.fixed_wing
        vtype = MAV.MAV_TYPE_FIXED_WING if fw else (MAV.MAV_TYPE_HEXAROTOR if d.m.role == "largueur" else MAV.MAV_TYPE_QUADROTOR)
        armed = d.flying
        base = MAV.MAV_MODE_FLAG_CUSTOM_MODE_ENABLED | (MAV.MAV_MODE_FLAG_SAFETY_ARMED if armed else 0)
        mode = (PLANE if fw else COPTER).get(d.state, 0)
        status = MAV.MAV_STATE_ACTIVE if armed else MAV.MAV_STATE_STANDBY
        if d.failsafe:
            status = MAV.MAV_STATE_CRITICAL
        self._send(sid, mav.heartbeat_send, vtype, MAV.MAV_AUTOPILOT_ARDUPILOTMEGA, base, mode, status)
        lat, lon = w.frame.to_latlon(d.x, d.z)
        ground = w.height_at(d.x, d.z)
        hdg = nav_heading(d.camera_yaw())             # cap du nez (la caméra est fixée à l'avant)
        # vitesses NED (cm/s) : Nord = -z, Est = +x
        vn, ve, vd = -d.vz, d.vx, -d.vy
        self._send(sid, mav.global_position_int_send, self._ms(), int(lat * 1e7), int(lon * 1e7), int(d.y * 1000),
                   int((d.y - ground) * 1000), int(vn * 100), int(ve * 100), int(vd * 100), int(hdg * 100))
        self._send(sid, mav.attitude_send, self._ms(), 0.0, 0.0, math.radians(hdg if hdg <= 180 else hdg - 360), 0.0, 0.0, 0.0)
        gs = math.hypot(d.vx, d.vz)
        thr = int(min(100, d.power_w / max(1.0, d.m.power(d.mass, 0.0, 1.0)) * 50)) if armed else 0
        self._send(sid, mav.vfr_hud_send, float(d.airspeed), float(gs), int(hdg), thr, float(d.y), float(d.vy))
        cells = 6 if d.m.role == "largueur" else 4
        volt = int(cells * (3.5 + 0.7 * d.battery_pct / 100) * 1000)
        self._send(sid, mav.sys_status_send, 0, 0, 0, 500, volt, int(d.power_w / max(volt / 1000, 1) * 100), int(d.battery_pct),
                   0, 0, 0, 0, 0, 0)
        self._send(sid, mav.gps_raw_int_send, self._ms() * 1000, 3, int(lat * 1e7), int(lon * 1e7), int(d.y * 1000),
                   80, 120, int(gs * 100), int(hdg * 100), 14)
        self._send(sid, mav.terrain_report_send, int(lat * 1e7), int(lon * 1e7), 100, ground, d.y - ground, 0, 0)
        if home:
            hlat, hlon = w.frame.to_latlon(*d.home)
            hy = w.height_at(*d.home)
            self._send(sid, mav.home_position_send, int(hlat * 1e7), int(hlon * 1e7), int(hy * 1000), 0, 0, 0, [1, 0, 0, 0], 0, 0, 0)

    def statustext(self, drone_id: str, text: str, severity: int = MAV.MAV_SEVERITY_WARNING) -> None:
        sid = self.sysid.get(drone_id)
        if sid:
            raw = text.encode("utf-8")[:50]
            raw = raw.decode("utf-8", "ignore").encode("utf-8")   # sans caractère coupé en deux
            self._send(sid, self.conn.mav.statustext_send, severity, raw)

    # ------------------------------------------------------------- réception (ordres du sol)
    def _receive(self) -> None:
        for _ in range(50):
            try:
                m = self.conn.recv_match(blocking=False)
            except (OSError, ConnectionError):
                return
            if m is None:
                return
            t = m.get_type()
            if t in ("HEARTBEAT", "BAD_DATA"):
                continue
            if t == "STATUSTEXT" and m.get_srcComponent() == MAV.MAV_COMP_ID_ONBOARD_COMPUTER:
                self._onboard_alert(m)
                continue
            target = getattr(m, "target_system", 0)
            if target in self.by_sysid:
                ids = [self.by_sysid[target]]
            elif target == 0 and t in ("PARAM_REQUEST_LIST", "MISSION_REQUEST_LIST"):
                ids = list(self.sysid)                # diffusion : seulement les demandes d'information
            else:
                ids = []
            for did in ids:
                self._handle(did, m, t)

    def _onboard_alert(self, m) -> None:
        """Alerte du calculateur de bord (onboard/) : « FEU lat lon T°C d<distance> »."""
        did = self.by_sysid.get(m.get_srcSystem())
        if did is None:
            return
        d = self.sim.fleet.by_id[did]
        self.sim.radio(did, "PC", "drones", f"[IA embarquée] {m.text}")
        parts = m.text.split()
        if len(parts) >= 3 and parts[0] in ("FUMEE", "FEUV"):        # vision visible (YOLO) du calculateur de bord
            try:
                lat, lon = float(parts[1]), float(parts[2])
                conf = float(parts[3].lstrip("c")) if len(parts) > 3 else 0.5
                dist = float(parts[4].lstrip("d")) if len(parts) > 4 else 500.0
            except ValueError:
                return
            x, z = self.sim.world.frame.to_xz(lat, lon)
            bearing = round(math.degrees(math.atan2(z - d.z, x - d.x)) % 360)
            det = {"x": x, "z": z, "bearing_deg": bearing, "distance_m": round(dist),
                   "precision_m": round(50 + 0.1 * dist), "confidence": conf}
            self.sim.fleet._report(d, "fumee", det, self.sim.t)
            return
        if len(parts) >= 3 and parts[0] == "FEU":
            try:
                lat, lon = float(parts[1]), float(parts[2])
                temp = float(parts[3].rstrip("C")) if len(parts) > 3 else 300.0
                dist = float(parts[4].lstrip("d")) if len(parts) > 4 else 200.0
            except ValueError:
                return
            x, z = self.sim.world.frame.to_xz(lat, lon)
            det = {"x": x, "z": z, "temp_c": temp, "pixels": 1, "distance_m": round(dist),
                   "precision_m": round(5 + 0.03 * dist, 1), "confidence": 0.8}
            self.sim.fleet._report(d, "chaud", det, self.sim.t)

    def _ack(self, did: str, cmd: int, ok: bool) -> None:
        res = MAV.MAV_RESULT_ACCEPTED if ok else MAV.MAV_RESULT_UNSUPPORTED
        self._send(self.sysid[did], self.conn.mav.command_ack_send, cmd, res)

    def _order(self, did: str, a: dict, why: str, quiet: bool = False) -> None:
        a["drone"] = did
        a["_quiet"] = quiet
        self.sim.command(a)
        if not quiet:
            self.sim.log(f"MAVLink : {did} ← {why}", "cmd")

    def _goto(self, did: str, lat: float, lon: float, alt: float | None, why: str, quiet: bool = False) -> None:
        x, z = self.sim.world.frame.to_xz(lat, lon)
        a = {"type": "goto", "target": [x, z]}
        if alt and 5 <= alt <= 150:
            a["altitude"] = alt
        self._order(did, a, f"{why} ({lat:.5f}, {lon:.5f})", quiet)

    def _mode(self, did: str, mode: int) -> bool:
        d = self.sim.fleet.by_id[did]
        rtl = 11 if d.m.fixed_wing else 6
        land = 11 if d.m.fixed_wing else 9
        loiter = 12 if d.m.fixed_wing else 5
        auto = 10 if d.m.fixed_wing else 3
        if mode in (rtl, land):
            self._order(did, {"type": "return_base"}, "RTL")
        elif mode == loiter:
            self._order(did, {"type": "hold"}, "LOITER")
        elif mode == auto:
            self._order(did, {"type": "patrol"}, "AUTO (patrouille)")
        elif mode in (4, 15):                         # GUIDED : rien à faire, en attente d'une consigne
            pass
        else:
            return False
        return True

    def _handle(self, did: str, m, t: str) -> None:
        sid = self.sysid[did]
        mav = self.conn.mav
        if t in ("PARAM_REQUEST_LIST", "PARAM_REQUEST_READ"):
            self._send(sid, mav.param_value_send, b"SYSID_THISMAV", float(sid), MAV.MAV_PARAM_TYPE_INT32, 1, 0)
        elif t == "MISSION_REQUEST_LIST":
            self._send(sid, mav.mission_count_send, m.get_srcSystem(), m.get_srcComponent(), 0,
                       getattr(m, "mission_type", 0))
        elif t == "SET_MODE":
            self._mode(did, m.custom_mode)
        elif t in ("MISSION_ITEM_INT", "MISSION_ITEM") and m.current == 2:      # « aller ici » (GUIDED)
            lat, lon = (m.x / 1e7, m.y / 1e7) if t == "MISSION_ITEM_INT" else (m.x, m.y)
            self._goto(did, lat, lon, m.z, "aller ici")
            self._send(sid, mav.mission_ack_send, m.get_srcSystem(), m.get_srcComponent(), MAV.MAV_MISSION_ACCEPTED)
        elif t == "SET_POSITION_TARGET_GLOBAL_INT":
            self._goto(did, m.lat_int / 1e7, m.lon_int / 1e7, m.alt, "consigne de position", quiet=True)
        elif t in ("COMMAND_LONG", "COMMAND_INT"):
            c = m.command
            p = [getattr(m, f"param{i}", 0.0) for i in range(1, 8)] if t == "COMMAND_LONG" else \
                [m.param1, m.param2, m.param3, m.param4, m.x / 1e7, m.y / 1e7, m.z]
            ok = True
            if c in (MAV.MAV_CMD_NAV_RETURN_TO_LAUNCH, MAV.MAV_CMD_NAV_LAND):
                self._order(did, {"type": "return_base"}, "RTL" if c == MAV.MAV_CMD_NAV_RETURN_TO_LAUNCH else "atterrissage (base)")
            elif c == MAV.MAV_CMD_NAV_LOITER_UNLIM:
                self._order(did, {"type": "hold"}, "stationnaire")
            elif c == MAV.MAV_CMD_NAV_TAKEOFF:
                d = self.sim.fleet.by_id[did]
                self._order(did, {"type": "goto", "target": [d.x, d.z], "altitude": max(20.0, min(120.0, p[6] or 40.0))}, "décollage")
            elif c == MAV.MAV_CMD_DO_REPOSITION and p[4] and p[5]:
                self._goto(did, p[4], p[5], p[6], "repositionnement")
            elif c == MAV.MAV_CMD_DO_SET_MODE:
                ok = self._mode(did, int(p[1]))
            elif c == MAV.MAV_CMD_COMPONENT_ARM_DISARM:
                d = self.sim.fleet.by_id[did]
                if p[0] >= 1 and not d.flying:         # armement : le drone décolle et tient sa position
                    self._order(did, {"type": "goto", "target": [d.x, d.z], "altitude": 30.0}, "armement / décollage")
            elif c in (MAV.MAV_CMD_REQUEST_AUTOPILOT_CAPABILITIES, MAV.MAV_CMD_REQUEST_MESSAGE):
                caps = (MAV.MAV_PROTOCOL_CAPABILITY_MAVLINK2 | MAV.MAV_PROTOCOL_CAPABILITY_COMMAND_INT
                        | MAV.MAV_PROTOCOL_CAPABILITY_MISSION_INT)
                self._send(sid, mav.autopilot_version_send, caps, 0, 0, 0, 0, b"\0" * 8, b"\0" * 8, b"\0" * 8, 0, 0, 0)
            else:
                ok = False
            self._ack(did, c, ok)


class MavlinkVehicle:
    """Lie un drone de la simulation à un autopilote réel ou SITL (télémétrie -> drone ; tâches -> commandes)."""

    def __init__(self, sim, drone_id: str, url: str, timeout_s: float = 3.0, sysid: int | None = None):
        self.sim = sim
        self.d = sim.fleet.by_id[drone_id]
        self.d.external = self
        self.conn = open_link(url, 255, 190)
        self.url = url
        self.timeout = timeout_s
        self.want_sys = sysid                       # identifiant système de l'autopilote (None : le premier vu)
        self.target_sys = None
        self.last_hb = 0.0
        self.armed = False
        self.mode = 0
        self.rel_alt = 0.0
        self.sent_task = None
        self._next_cmd = 0.0
        self._orbit_a = 0.0
        self.linked = False
        sim.log(f"MAVLink : {drone_id} piloté par un autopilote externe ({url})")

    # ------------------------------------------------------------- télémétrie -> drone
    def poll(self) -> None:
        d, w = self.d, self.sim.world
        for _ in range(100):
            try:
                m = self.conn.recv_match(blocking=False)
            except OSError:                           # liaison perdue : le heartbeat manquant le signalera
                break
            if m is None:
                break
            t = m.get_type()
            if t == "HEARTBEAT" and m.autopilot != MAV.MAV_AUTOPILOT_INVALID:
                if self.want_sys is not None and m.get_srcSystem() != self.want_sys:
                    continue
                if self.target_sys is None:
                    self.want_sys = self.want_sys or m.get_srcSystem()
                self.target_sys = m.get_srcSystem()
                self.last_hb = time.monotonic()
                self.armed = bool(m.base_mode & MAV.MAV_MODE_FLAG_SAFETY_ARMED)
                self.mode = m.custom_mode
            elif t == "GLOBAL_POSITION_INT" and m.get_srcSystem() == self.target_sys:
                x, z = w.frame.to_xz(m.lat / 1e7, m.lon / 1e7)
                d.x, d.z, d.y = x, z, m.alt / 1000.0
                d.vx, d.vz, d.vy = m.vy / 100.0, -m.vx / 100.0, -m.vz / 100.0
                d.course = math.radians((m.hdg / 100.0 - 90.0) % 360.0) if m.hdg != 65535 else d.course
                self.rel_alt = m.relative_alt / 1000.0
            elif t == "SYS_STATUS" and m.get_srcSystem() == self.target_sys and m.battery_remaining >= 0:
                d.energy = d.capacity * m.battery_remaining / 100.0
            elif t == "STATUSTEXT" and m.get_srcSystem() == self.target_sys:
                self.sim.radio(d.id, "PC", "drones", f"[autopilote] {m.text}")
        linked = time.monotonic() - self.last_hb < self.timeout
        if linked != self.linked:
            self.linked = linked
            self.sim.log(f"MAVLink : {d.id} {'relié' if linked else 'sans heartbeat'} ({self.url})", "info" if linked else "warn")
        if linked:
            try:
                self._command()
            except OSError:
                pass

    def state(self) -> str:
        """État de la simulation déduit du mode et de l'armement de l'autopilote."""
        d = self.d
        if not self.armed:
            return "IDLE" if d.state != "SWAP" else "SWAP"
        if self.mode in (6, 11):
            return "RETURN_BASE"
        if self.mode == 9:
            return "LANDING"
        return d._task_state() if d.task else "HOLD"

    # ------------------------------------------------------------- tâches -> commandes
    def _command(self) -> None:
        d = self.d
        now = time.monotonic()
        task = d.task
        if task is None or now < self._next_cmd:
            return
        self._next_cmd = now + 1.0
        mav, ts = self.conn.mav, self.target_sys
        k = task.get("type")
        new = task is not self.sent_task
        self.sent_task = task
        if k == "return":
            if new or self.mode not in (6, 11):
                mav.set_mode_send(ts, MAV.MAV_MODE_FLAG_CUSTOM_MODE_ENABLED, 11 if d.m.fixed_wing else 6)
            return
        guided = 15 if d.m.fixed_wing else 4
        if self.mode != guided:
            mav.set_mode_send(ts, MAV.MAV_MODE_FLAG_CUSTOM_MODE_ENABLED, guided)
        agl = float(task.get("agl") or d.m.mission_agl)
        if not self.armed:
            mav.command_long_send(ts, 1, MAV.MAV_CMD_COMPONENT_ARM_DISARM, 0, 1, 0, 0, 0, 0, 0, 0)
            return
        if not d.m.fixed_wing and self.rel_alt < 5:
            mav.command_long_send(ts, 1, MAV.MAV_CMD_NAV_TAKEOFF, 0, 0, 0, 0, 0, 0, 0, agl)
            return
        # point visé : patrouille (point courant), orbite (point suivant sur le cercle), sinon la cible
        if k == "patrol":
            pts = task["points"]
            p = pts[d.wp % len(pts)]
            if math.hypot(p[0] - d.x, p[1] - d.z) < 40:
                d.wp += 1
                p = pts[d.wp % len(pts)]
            tx, tz = p
        elif k in ("observe", "orbit") and not d.m.fixed_wing:
            cx, cz = task["target"]
            r = float(task.get("radius") or d.m.orbit_r)
            self._orbit_a += 0.35
            tx, tz = cx + r * math.cos(self._orbit_a), cz + r * math.sin(self._orbit_a)
        else:
            tx, tz = task.get("target") or (d.x, d.z)
        lat, lon = self.sim.world.frame.to_latlon(tx, tz)
        ground_home = self.sim.world.height_at(*d.home)
        alt_rel = self.sim.world.height_at(tx, tz) + agl - ground_home     # consigne relative au point de décollage
        mav.set_position_target_global_int_send(
            0, ts, 1, MAV.MAV_FRAME_GLOBAL_RELATIVE_ALT_INT, 0b0000111111111000,
            int(lat * 1e7), int(lon * 1e7), alt_rel, 0, 0, 0, 0, 0, 0, 0, 0)


def setup(sim) -> list:
    """Crée les passerelles MAVLink décrites dans la configuration. Retourne la liste à interroger."""
    cfg = sim.cfg.get("mavlink", {})
    links = []
    for v in cfg.get("vehicules", []):
        if v.get("actif", True) and v.get("drone") in sim.fleet.by_id:
            links.append(MavlinkVehicle(sim, v["drone"], v["url"], float(v.get("timeout_s", 3.0)), v.get("sysid")))
    e = cfg.get("exportateur", {})
    if e.get("actif"):
        exp = MavlinkExporter(sim, e.get("url", "udpout:127.0.0.1:14550"), float(e.get("hz", 4)), e.get("copies", []))
        links.append(exp)
        sim.mavlink_exporter = exp
    return links
