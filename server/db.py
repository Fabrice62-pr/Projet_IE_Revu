"""Base de données SQLite des simulations.

Une seule connexion d'ÉCRITURE (celle du serveur, dans la boucle asyncio) ; les lectures
(API REST, outil `python -m server.inspect`) ouvrent leurs propres connexions : le mode WAL
permet de lire pendant que la simulation écrit.

Les écritures sont regroupées : `commit()` est appelé périodiquement par le serveur
(toutes les secondes) et à chaque fin de simulation, pas à chaque message.

Schéma versionné : chaque entrée de MIGRATIONS fait passer la base à la version suivante.
Les lots suivants (dashboard, ambulances, vision) AJOUTENT des migrations, sans toucher
aux précédentes.
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

DEFAULT_PATH = Path(__file__).resolve().parent / "data" / "simulations.db"

MIGRATIONS: list[str] = [
    # --- version 1 : simulations, événements, journal, télémétrie, commandes ---
    """
    CREATE TABLE runs (
        id             INTEGER PRIMARY KEY AUTOINCREMENT,
        uid            TEXT    NOT NULL UNIQUE,      -- identifiant fourni par Godot
        started_at     TEXT    NOT NULL,             -- heure réelle (ISO)
        ended_at       TEXT,
        end_reason     TEXT,
        seed           INTEGER,
        scenario       TEXT,
        scenario_path  TEXT,
        godot_version  TEXT,
        config_json    TEXT,
        rules_text     TEXT,
        last_sim_time  REAL    NOT NULL DEFAULT 0
    );

    CREATE TABLE events (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        run_id     INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
        sim_time   REAL    NOT NULL,
        name       TEXT    NOT NULL,
        data_json  TEXT,
        world_json TEXT
    );
    CREATE INDEX idx_events_run_time ON events(run_id, sim_time);
    CREATE INDEX idx_events_run_name ON events(run_id, name);

    -- journal affiché dans l'interface (messages radio des unités, décisions...)
    CREATE TABLE logs (
        id       INTEGER PRIMARY KEY AUTOINCREMENT,
        run_id   INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
        sim_time REAL    NOT NULL,
        level    TEXT,
        text     TEXT    NOT NULL
    );
    CREATE INDEX idx_logs_run_time ON logs(run_id, sim_time);

    -- positions et états des unités (drones, camions, véhicules), échantillonnés
    CREATE TABLE telemetry (
        run_id     INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
        sim_time   REAL    NOT NULL,
        unit_id    TEXT    NOT NULL,
        kind       TEXT,
        role       TEXT,
        state      TEXT,
        x REAL, y REAL, z REAL,
        heading    REAL,
        battery    REAL,
        water      REAL,
        extra_json TEXT
    );
    CREATE INDEX idx_telemetry_run_unit_time ON telemetry(run_id, unit_id, sim_time);
    CREATE INDEX idx_telemetry_run_time ON telemetry(run_id, sim_time);

    -- état global du monde (vent, météo, feu, moyens disponibles...) à chaque échantillon
    CREATE TABLE world_snapshots (
        run_id     INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
        sim_time   REAL    NOT NULL,
        world_json TEXT    NOT NULL
    );
    CREATE INDEX idx_world_run_time ON world_snapshots(run_id, sim_time);

    -- ordres envoyés à la simulation par le serveur : politique Python, n8n,
    -- puis (lot B) opérateur du dashboard
    CREATE TABLE commands (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        run_id      INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
        sim_time    REAL    NOT NULL,
        source      TEXT    NOT NULL,    -- politique | n8n | operateur
        action_json TEXT    NOT NULL
    );
    CREATE INDEX idx_commands_run_time ON commands(run_id, sim_time);
    """,
    # --- version 2 (lot B) : messages radio, historique de la couche feu ---
    """
    CREATE TABLE messages (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        run_id     INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
        sim_time   REAL    NOT NULL,
        sender     TEXT    NOT NULL,
        recipient  TEXT    NOT NULL,
        service    TEXT,              -- pc | drones | pompiers | gardes | police | urgences | bucherons
        priority   TEXT,              -- basse | normale | haute | urgente
        text       TEXT    NOT NULL,
        operator   INTEGER NOT NULL DEFAULT 0,   -- 1 : écrit par l'opérateur du dashboard
        extra_json TEXT
    );
    CREATE INDEX idx_messages_run_time ON messages(run_id, sim_time);

    -- changements d'état des cellules de forêt (2 = en feu, 3 = brûlée...) ;
    -- known = 0 : vérité terrain, 1 : état connu du PC (vu par les drones / unités)
    CREATE TABLE fire_changes (
        run_id   INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
        sim_time REAL    NOT NULL,
        cell     INTEGER NOT NULL,
        state    INTEGER NOT NULL,
        known    INTEGER NOT NULL
    );
    CREATE INDEX idx_fire_run_time ON fire_changes(run_id, sim_time);
    """,
    # --- version 3 (lot C) : victimes et chaîne de secours (délais = indicateurs clés) ---
    """
    CREATE TABLE casualties (
        run_id         INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
        victim_id      TEXT    NOT NULL,
        name           TEXT,
        kind           TEXT,          -- visiteur | pompier | bucheron | braconnier | garde | policier | promeneur
        cause          TEXT,
        severity_init  TEXT,
        severity_max   TEXT,
        t_injured      REAL,          -- temps simulé de la blessure
        t_reported     REAL,          -- alerte reçue par le PC
        reporter       TEXT,          -- équipier, drone, témoin (appel au 15)
        approx         INTEGER,       -- 1 : première position approximative
        t_located      REAL,          -- position exacte connue (si l'alerte était approximative)
        ambulance      TEXT,
        t_dispatched   REAL,
        t_on_scene     REAL,
        t_care         REAL,
        t_evacuated    REAL,
        t_admitted     REAL,
        t_died         REAL,
        health_final   INTEGER,
        outcome        TEXT,          -- en cours | admis | décédé
        PRIMARY KEY (run_id, victim_id)
    );
    """,
    # --- version 4 (lot D) : images des caméras embarquées (captures ; lot E : détections) ---
    """
    CREATE TABLE images (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        run_id     INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
        sim_time   REAL    NOT NULL,
        drone      TEXT    NOT NULL,
        url        TEXT    NOT NULL,      -- chemin servi par le serveur (/captures/run_N/...)
        kind       TEXT    NOT NULL,      -- capture (opérateur) | detection (lot E)
        mode       TEXT,                  -- visible | thermique
        pitch      TEXT,
        x REAL, y REAL, z REAL,
        heading    REAL,
        extra_json TEXT
    );
    CREATE INDEX idx_images_run_time ON images(run_id, sim_time);
    """,
    # --- version 5 (lot E) : détections de la vision (événements vision_*) ---
    """
    CREATE TABLE detections (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        run_id     INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
        sim_time   REAL    NOT NULL,
        drone      TEXT,
        cls        TEXT    NOT NULL,     -- personne | personne_a_terre | vehicule | feu | fumee
        confidence REAL,
        x REAL, z REAL,                  -- position estimée au sol
        source     TEXT,                 -- simulee (lot E1) | yolo (lot E2)
        thermal    INTEGER,
        zone       TEXT,                 -- personnes : ville | parc | piste | foret_protegee | prairie
        suspect    INTEGER,
        object_id  TEXT,                 -- objet réel (évaluation) ; inconnu du PC en exploitation
        extra_json TEXT
    );
    CREATE INDEX idx_detections_run_time ON detections(run_id, sim_time);
    """,
    # --- version 6 (lot F) : piétons et victimes pour le replay (un échantillon toutes les ~2 s) ---
    """
    CREATE TABLE people_snapshots (
        run_id    INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
        sim_time  REAL    NOT NULL,
        -- {"p": [[x, z, type, connu, numéro]..], "c": [victimes telles qu'envoyées en direct], "parks": [..]}
        data_json TEXT    NOT NULL
    );
    CREATE INDEX idx_people_run_time ON people_snapshots(run_id, sim_time);
    """,
]

# événement -> (colonne de temps renseignée au premier passage, autres colonnes à reprendre des données)
CASUALTY_EVENTS = {
    "casualty_injured": ("t_injured", {}),
    "ambulance_dispatched": ("t_dispatched", {"ambulance": "unit_id"}),
    "ambulance_on_scene": ("t_on_scene", {}),
    "casualty_care_started": ("t_care", {}),
    "casualty_evacuated": ("t_evacuated", {}),
    "casualty_admitted": ("t_admitted", {"health_final": "health"}),
    "casualty_died": ("t_died", {"health_final": "health"}),
}
SEVERITY_ORDER = {"legere": 0, "grave": 1, "critique": 2}


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _dumps(value) -> str | None:
    if value is None:
        return None
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _num(value) -> float | None:
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


def connect(path: Path | str = DEFAULT_PATH, readonly: bool = False) -> sqlite3.Connection:
    """readonly : connexion de lecture (on ne fait que des SELECT ; pas de « mode=ro » d'URI,
    qui échoue sur une base WAL quand les fichiers -wal/-shm n'existent pas)."""
    path = Path(path)
    if not readonly:
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=5.0)
    if not readonly:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def migrate(conn: sqlite3.Connection) -> int:
    conn.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
    row = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    version = int(row[0]) if row else 0
    for i in range(version, len(MIGRATIONS)):
        conn.executescript(MIGRATIONS[i])
        conn.execute(
            "INSERT INTO meta(key, value) VALUES('schema_version', ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (str(i + 1),),
        )
        conn.commit()
    return len(MIGRATIONS)


@contextmanager
def reader(path: Path | str = DEFAULT_PATH):
    """Connexion de lecture courte (API REST, outil de consultation)."""
    conn = connect(path, readonly=True)
    try:
        yield conn
    finally:
        conn.close()


class Database:
    """Écrivain unique de la base (utilisé depuis la boucle asyncio du serveur)."""

    def __init__(self, path: Path | str = DEFAULT_PATH):
        self.path = Path(path)
        self.conn = connect(self.path)
        self.version = migrate(self.conn)
        self.dirty = False
        # simulations restées « ouvertes » (serveur arrêté brutalement) : on les clôt
        self.conn.execute(
            "UPDATE runs SET ended_at=?, end_reason='serveur interrompu' WHERE ended_at IS NULL",
            (now_iso(),),
        )
        self.conn.commit()

    # ------------------------------------------------------------- simulations

    def start_run(self, msg: dict) -> int:
        """Crée la simulation, ou la rouvre si Godot se reconnecte avec le même uid."""
        uid = str(msg.get("uid") or f"inconnu-{now_iso()}")
        row = self.conn.execute("SELECT id FROM runs WHERE uid=?", (uid,)).fetchone()
        if row:
            self.conn.execute("UPDATE runs SET ended_at=NULL, end_reason=NULL WHERE id=?", (row["id"],))
            self.dirty = True
            return int(row["id"])
        cur = self.conn.execute(
            """INSERT INTO runs(uid, started_at, seed, scenario, scenario_path, godot_version,
                                config_json, rules_text, last_sim_time)
               VALUES(?,?,?,?,?,?,?,?,?)""",
            (
                uid,
                now_iso(),
                msg.get("seed"),
                msg.get("scenario"),
                msg.get("scenario_path"),
                msg.get("godot_version"),
                _dumps(msg.get("config")),
                msg.get("rules_text"),
                _num(msg.get("t")) or 0.0,
            ),
        )
        self.dirty = True
        return int(cur.lastrowid)

    def end_run(self, run_id: int, sim_time, reason: str, only_if_open: bool = False) -> None:
        sql = "UPDATE runs SET ended_at=?, end_reason=?, last_sim_time=MAX(last_sim_time, ?) WHERE id=?"
        if only_if_open:
            sql += " AND ended_at IS NULL"
        self.conn.execute(sql, (now_iso(), reason, _num(sim_time) or 0.0, run_id))
        self.commit()

    def touch(self, run_id: int, sim_time) -> None:
        t = _num(sim_time)
        if t is not None:
            self.conn.execute("UPDATE runs SET last_sim_time=MAX(last_sim_time, ?) WHERE id=?", (t, run_id))

    # ------------------------------------------------------------- flux

    def add_event(self, run_id: int, msg: dict) -> None:
        world = msg.get("world") or {}
        t = _num(msg.get("t"))
        if t is None:
            t = _num(world.get("time")) or 0.0
        self.conn.execute(
            "INSERT INTO events(run_id, sim_time, name, data_json, world_json) VALUES(?,?,?,?,?)",
            (run_id, t, str(msg.get("name", "")), _dumps(msg.get("data")), _dumps(world)),
        )
        self.touch(run_id, t)
        self.dirty = True

    def add_log(self, run_id: int, msg: dict) -> None:
        self.conn.execute(
            "INSERT INTO logs(run_id, sim_time, level, text) VALUES(?,?,?,?)",
            (run_id, _num(msg.get("t")) or 0.0, msg.get("level"), str(msg.get("text", ""))),
        )
        self.dirty = True

    def add_telemetry(self, run_id: int, msg: dict) -> None:
        t = _num(msg.get("t")) or 0.0
        known = {"id", "kind", "role", "state", "x", "y", "z", "heading", "battery", "water"}
        rows = []
        for u in msg.get("units") or []:
            if not isinstance(u, dict) or "id" not in u:
                continue
            extra = {k: v for k, v in u.items() if k not in known}
            rows.append((
                run_id, t, str(u["id"]), u.get("kind"), u.get("role"), u.get("state"),
                _num(u.get("x")), _num(u.get("y")), _num(u.get("z")), _num(u.get("heading")),
                _num(u.get("battery")), _num(u.get("water")), _dumps(extra) if extra else None,
            ))
        if rows:
            self.conn.executemany(
                """INSERT INTO telemetry(run_id, sim_time, unit_id, kind, role, state, x, y, z,
                                         heading, battery, water, extra_json)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                rows,
            )
        if isinstance(msg.get("world"), dict):
            self.conn.execute(
                "INSERT INTO world_snapshots(run_id, sim_time, world_json) VALUES(?,?,?)",
                (run_id, t, _dumps(msg["world"])),
            )
        self.touch(run_id, t)
        self.dirty = True

    def add_people(self, run_id: int, msg: dict) -> None:
        """Piétons (visiteurs, équipes à pied, braconniers), victimes et fréquentation des parcs."""
        data = {"p": msg.get("people") or [], "c": msg.get("casualties") or [], "parks": msg.get("parks") or []}
        self.conn.execute("INSERT INTO people_snapshots(run_id, sim_time, data_json) VALUES(?,?,?)",
                          (run_id, _num(msg.get("t")) or 0.0, _dumps(data)))
        self.dirty = True

    def delete_run(self, run_id: int) -> bool:
        """Supprime une simulation et toutes ses données (cascade) ; False si elle n'existe pas."""
        cur = self.conn.execute("DELETE FROM runs WHERE id=?", (run_id,))
        self.commit()
        return cur.rowcount > 0

    def add_message(self, run_id: int, msg: dict) -> None:
        known = {"type", "t", "id", "from", "to", "service", "priority", "text", "operator", "run_id"}
        extra = {k: v for k, v in msg.items() if k not in known}
        self.conn.execute(
            """INSERT INTO messages(run_id, sim_time, sender, recipient, service, priority, text, operator, extra_json)
               VALUES(?,?,?,?,?,?,?,?,?)""",
            (run_id, _num(msg.get("t")) or 0.0, str(msg.get("from", "?")), str(msg.get("to", "?")),
             msg.get("service"), msg.get("priority"), str(msg.get("text", "")),
             1 if msg.get("operator") else 0, _dumps(extra) if extra else None),
        )
        self.dirty = True

    def add_fire_changes(self, run_id: int, sim_time, fire: dict) -> None:
        t = _num(sim_time) or 0.0
        rows = [(run_id, t, int(c[0]), int(c[1]), 0) for c in fire.get("truth") or [] if len(c) == 2]
        rows += [(run_id, t, int(c[0]), int(c[1]), 1) for c in fire.get("known") or [] if len(c) == 2]
        if rows:
            self.conn.executemany(
                "INSERT INTO fire_changes(run_id, sim_time, cell, state, known) VALUES(?,?,?,?,?)", rows)
            self.dirty = True

    def casualty_event(self, run_id: int, name: str, sim_time, data: dict) -> None:
        """Met à jour la fiche d'une victime à partir d'un événement casualty_* / ambulance_*."""
        vid = data.get("victim_id")
        if not vid:
            return
        t = _num(sim_time) or 0.0
        sev = data.get("severity")
        self.conn.execute(
            """INSERT OR IGNORE INTO casualties(run_id, victim_id, name, kind, cause, severity_init, severity_max, outcome)
               VALUES(?,?,?,?,?,?,?,'en cours')""",
            (run_id, vid, data.get("name"), data.get("kind"), data.get("cause"), sev, sev),
        )
        sets: dict = {}
        if name in CASUALTY_EVENTS:
            col, extra = CASUALTY_EVENTS[name]
            sets[col] = t
            for c, key in extra.items():
                sets[c] = data.get(key)
        if name == "casualty_reported":
            if data.get("first_report", True):
                sets.update({"t_reported": t, "reporter": data.get("reporter"), "approx": 1 if data.get("approx") else 0})
            if not data.get("approx"):
                sets["t_located"] = t
        if name == "casualty_admitted":
            sets["outcome"] = "admis"
        if name == "casualty_died":
            sets["outcome"] = "décédé"
        for col, val in sets.items():
            # les instants ne sont retenus qu'au premier passage (une victime localisée deux fois...)
            only_first = col.startswith("t_") or col in ("reporter", "approx", "ambulance")
            self.conn.execute(
                f"UPDATE casualties SET {col}=? WHERE run_id=? AND victim_id=?" + (f" AND {col} IS NULL" if only_first else ""),
                (val, run_id, vid))
        if sev in SEVERITY_ORDER:
            row = self.conn.execute("SELECT severity_max FROM casualties WHERE run_id=? AND victim_id=?", (run_id, vid)).fetchone()
            if row and SEVERITY_ORDER.get(row[0], -1) < SEVERITY_ORDER[sev]:
                self.conn.execute("UPDATE casualties SET severity_max=? WHERE run_id=? AND victim_id=?", (sev, run_id, vid))
        self.dirty = True

    def add_image(self, run_id: int, sim_time, drone: str, url: str, kind: str, head: dict) -> None:
        self.conn.execute(
            """INSERT INTO images(run_id, sim_time, drone, url, kind, mode, pitch, x, y, z, heading, extra_json)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
            (run_id, _num(sim_time) or 0.0, drone, url, kind, head.get("mode"), head.get("pitch"),
             _num(head.get("x")), _num(head.get("y")), _num(head.get("z")), _num(head.get("heading")),
             _dumps({k: head.get(k) for k in ("w", "h", "focus", "det", "source") if head.get(k) is not None})),
        )
        self.commit()

    def add_detection(self, run_id: int, sim_time, d: dict) -> None:
        pos = d.get("position") or [None, None, None]
        known = {"drone_id", "class", "confidence", "position", "source", "thermal", "zone", "suspect", "object_id"}
        extra = {k: v for k, v in d.items() if k not in known}
        self.conn.execute(
            """INSERT INTO detections(run_id, sim_time, drone, cls, confidence, x, z, source, thermal, zone, suspect,
                                        object_id, extra_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (run_id, _num(sim_time) or 0.0, d.get("drone_id"), str(d.get("class", "?")), _num(d.get("confidence")),
             _num(pos[0]), _num(pos[-1]), d.get("source"), 1 if d.get("thermal") else 0, d.get("zone"),
             None if d.get("suspect") is None else (1 if d.get("suspect") else 0), d.get("object_id"),
             _dumps(extra) if extra else None),
        )
        self.dirty = True

    def add_command(self, run_id: int, sim_time, source: str, action: dict) -> None:
        self.conn.execute(
            "INSERT INTO commands(run_id, sim_time, source, action_json) VALUES(?,?,?,?)",
            (run_id, _num(sim_time) or 0.0, source, _dumps(action)),
        )
        self.dirty = True

    # ------------------------------------------------------------- divers

    def commit(self) -> None:
        self.conn.commit()
        self.dirty = False

    def close(self) -> None:
        self.conn.commit()
        self.conn.close()
