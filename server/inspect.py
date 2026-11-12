"""Consultation rapide de la base en ligne de commande.

    python -m server.inspect            liste des simulations enregistrées
    python -m server.inspect 3          détail de la simulation n°3
    python -m server.inspect 3 --logs   ... avec son journal complet
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import db as dbmod


def _utf8_output() -> None:
    """Accents corrects même quand la sortie est redirigée (fichier, tube) sous Windows."""
    if sys.stdout.isatty():
        sys.stdout.reconfigure(errors="replace")
    else:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def _dur(t: float | None) -> str:
    t = float(t or 0)
    return f"{int(t // 60)}:{int(t % 60):02d}"


def list_runs(conn) -> None:
    rows = conn.execute(
        """SELECT r.id, r.started_at, r.ended_at, r.end_reason, r.seed, r.scenario, r.last_sim_time,
                  (SELECT COUNT(*) FROM events e WHERE e.run_id = r.id) AS events,
                  (SELECT COUNT(*) FROM logs l WHERE l.run_id = r.id) AS logs,
                  (SELECT COUNT(DISTINCT sim_time) FROM telemetry t WHERE t.run_id = r.id) AS samples
           FROM runs r ORDER BY r.id"""
    ).fetchall()
    if not rows:
        print("Aucune simulation enregistrée.")
        return
    print(f"{'n°':>4}  {'début':<19}  {'durée':>6}  {'graine':>6}  {'évén.':>6}  {'journal':>7}  {'échant.':>7}  scénario / fin")
    for r in rows:
        fin = r["end_reason"] or "EN COURS"
        print(f"{r['id']:>4}  {r['started_at']:<19}  {_dur(r['last_sim_time']):>6}  {r['seed'] or '-':>6}  "
              f"{r['events']:>6}  {r['logs']:>7}  {r['samples']:>7}  {r['scenario'] or '-'} / {fin}")


def show_run(conn, run_id: int, full_logs: bool) -> None:
    r = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    if not r:
        print(f"Simulation {run_id} inconnue.")
        return
    print(f"Simulation n°{r['id']}  (uid {r['uid']})")
    print(f"  début {r['started_at']}  fin {r['ended_at'] or '-'} ({r['end_reason'] or 'en cours'})")
    print(f"  scénario {r['scenario'] or '-'}  graine {r['seed']}  durée simulée {_dur(r['last_sim_time'])}"
          f"  Godot {r['godot_version'] or '?'}")

    print("\nÉvénements par type :")
    for e in conn.execute("SELECT name, COUNT(*) AS n FROM events WHERE run_id=? GROUP BY name ORDER BY n DESC",
                          (run_id,)):
        print(f"  {e['n']:>5}  {e['name']}")

    print("\nUnités suivies (télémétrie) :")
    for u in conn.execute(
            """SELECT unit_id, kind, COUNT(*) AS n, MIN(sim_time) AS a, MAX(sim_time) AS b
               FROM telemetry WHERE run_id=? GROUP BY unit_id ORDER BY kind, unit_id""", (run_id,)):
        last = conn.execute(
            "SELECT state, x, z, battery FROM telemetry WHERE run_id=? AND unit_id=? ORDER BY sim_time DESC LIMIT 1",
            (run_id, u["unit_id"])).fetchone()
        bat = f"  batterie {last['battery']:.0f} %" if last["battery"] is not None else ""
        print(f"  {u['unit_id']:<10} {u['kind'] or '':<12} {u['n']:>5} points  {_dur(u['a'])}-{_dur(u['b'])}"
              f"  dernier état {last['state']} ({last['x']:.0f}, {last['z']:.0f}){bat}")

    print("\nOrdres envoyés à la simulation :")
    for c in conn.execute("SELECT source, COUNT(*) AS n FROM commands WHERE run_id=? GROUP BY source", (run_id,)):
        print(f"  {c['n']:>5}  {c['source']}")

    has_v2 = conn.execute("SELECT 1 FROM sqlite_master WHERE name='messages'").fetchone()
    if has_v2:
        print("\nMessages radio par service :")
        for m in conn.execute("SELECT service, COUNT(*) AS n FROM messages WHERE run_id=? GROUP BY service ORDER BY n DESC",
                              (run_id,)):
            print(f"  {m['n']:>5}  {m['service']}")
        burnt = conn.execute("SELECT COUNT(DISTINCT cell) FROM fire_changes WHERE run_id=? AND known=0 AND state=3",
                             (run_id,)).fetchone()[0]
        print(f"Cellules de forêt brûlées : {burnt}")

    if conn.execute("SELECT 1 FROM sqlite_master WHERE name='casualties'").fetchone():
        rows = conn.execute("SELECT * FROM casualties WHERE run_id=? ORDER BY t_injured", (run_id,)).fetchall()
        if rows:
            print("\nVictimes (délais depuis la blessure : alerte / arrivée des secours / admission) :")
            d = lambda r, col: f"{r[col] - r['t_injured']:5.0f}s" if r[col] is not None and r["t_injured"] is not None else "    -"
            for r in rows:
                print(f"  {r['victim_id']:<8} {r['kind'] or '':<10} {r['cause'] or '':<15} {r['severity_init'] or '':>8}->{r['severity_max'] or '':<8}"
                      f" alerte {d(r, 't_reported')} ({r['reporter'] or 'non signalée'})  secours {d(r, 't_on_scene')}"
                      f"  admission {d(r, 't_admitted')}  {r['outcome']}")

    limit = -1 if full_logs else 15
    logs = conn.execute(
        "SELECT * FROM (SELECT sim_time, level, text, id FROM logs WHERE run_id=? ORDER BY sim_time DESC, id DESC LIMIT ?)"
        " ORDER BY sim_time, id", (run_id, limit)).fetchall()
    print("\nJournal" + ("" if full_logs else " (15 dernières lignes, --logs pour tout)") + " :")
    for l in logs:
        print(f"  [{l['sim_time']:7.1f}s][{l['level']}] {l['text']}")

    w = conn.execute("SELECT world_json FROM world_snapshots WHERE run_id=? ORDER BY sim_time DESC LIMIT 1",
                     (run_id,)).fetchone()
    if w:
        world = json.loads(w[0])
        keys = ["time", "fire_active", "burning_cells", "burnt_cells", "wind_speed", "available_action_drones",
                "available_fire_trucks"]
        print("\nDernier état du monde : " + ", ".join(f"{k}={world.get(k)}" for k in keys if k in world))


def main() -> None:
    p = argparse.ArgumentParser(prog="python -m server.inspect")
    p.add_argument("run", nargs="?", type=int, help="numéro de simulation à détailler")
    p.add_argument("--logs", action="store_true", help="afficher tout le journal")
    p.add_argument("--db", type=Path, default=dbmod.DEFAULT_PATH)
    args = p.parse_args()
    _utf8_output()
    if not args.db.exists():
        print(f"Pas encore de base : {args.db}\nLancez le serveur (python -m server) puis une simulation.")
        return
    with dbmod.reader(args.db) as conn:
        if args.run is None:
            list_runs(conn)
        else:
            show_run(conn, args.run, args.logs)


if __name__ == "__main__":
    main()
