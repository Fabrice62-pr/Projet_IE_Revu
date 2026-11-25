// Lecture différée de la télémétrie, commune à la carte 2D et à la vue 3D.
//
// Les positions arrivent environ 5 fois par seconde, à intervalles irréguliers, et la simulation avance
// par pas de dt (0,5 s simulée). Plutôt que de faire glisser chaque marqueur sur la durée écoulée depuis le
// message précédent (vitesse affichée qui dépend de la gigue du réseau), on rejoue les positions sur
// l'horloge de la simulation (champ « t » de la télémétrie), avec un léger retard : l'affichage est
// toujours entre deux positions connues, à vitesse constante.

export class SimClock {
  constructor(margin = 0.3) {
    this.margin = margin;     // retard en secondes réelles, en plus d'un intervalle entre messages
    this.T0 = null;           // temps simulé affiché à l'instant w0
    this.w0 = 0;
    this.rate = 1;            // secondes simulées par seconde réelle (0 en pause)
    this.corr = 0;            // correction de vitesse pour rejoindre la cible en douceur
    this.latest = null;       // dernier temps simulé reçu
    this.step = 0.5;          // avance moyenne du temps simulé entre deux messages
    this.lastT = -Infinity;
  }

  // À chaque message de télémétrie : t = temps simulé, sim = bloc « sim » (vitesse, pause).
  // Renvoie true si l'horloge repart de zéro (nouvelle simulation, saut dans le temps).
  push(t, sim) {
    const w = performance.now();
    if (typeof t !== "number") t = w / 1000;        // source sans horloge : temps réel
    const rate = !sim ? 1 : sim.paused ? 0 : Number(sim.speed ?? 1);
    const prev = this.latest;
    if (prev == null || t < prev || t - prev > 60 + 5 * rate) {
      this.latest = t;
      this.rate = rate;
      this.T0 = t;
      this.w0 = w;
      this.corr = 0;
      this.lastT = -Infinity;
      return true;
    }
    if (t > prev) this.step = this.step * 0.8 + (t - prev) * 0.2;
    const cur = this.now(w);
    this.latest = t;
    this.rate = rate;
    const target = t - (this.step + this.margin * rate);
    const err = target - cur;
    if (Math.abs(err) > Math.max(2, 3 * rate)) { this.T0 = target; this.corr = 0; }   // trop loin : on recale
    else { this.T0 = cur; this.corr = err / 2.5; }        // sinon on rejoint en douceur (vitesse affichée ±10 %)
    this.w0 = w;
    return false;
  }

  // Temps simulé à afficher maintenant (croissant, jamais au-delà de la dernière position reçue).
  now(w = performance.now()) {
    if (this.T0 == null) return 0;
    const v = Math.max(0, this.rate + this.corr);
    const T = Math.min(this.T0 + ((w - this.w0) / 1000) * v, this.latest);
    if (T > this.lastT) this.lastT = T;
    return this.lastT;
  }
}

// Positions successives d'un objet, interpolées au temps simulé demandé. v = [x, z] ou [x, y, z, cap] ;
// angle = indice de la composante angulaire (degrés, interpolée par le plus court chemin), -1 si aucune.
export class Track {
  constructor(angle = -1) {
    this.s = [];
    this.angle = angle;
  }

  push(t, v) {
    const s = this.s;
    if (s.length && t < s[s.length - 1].t) s.length = 0;          // nouvelle simulation
    const last = s[s.length - 1];
    if (last && t === last.t) { last.v = v; return; }
    s.push({ t, v });
    if (s.length > 8) s.shift();
  }

  last() {
    return this.s.length ? this.s[this.s.length - 1].v : null;
  }

  at(T) {
    const s = this.s;
    const n = s.length;
    if (!n) return null;
    if (T <= s[0].t) return s[0].v;
    if (T >= s[n - 1].t) return s[n - 1].v;
    let i = n - 1;
    while (s[i - 1].t > T) i--;
    const a = s[i - 1], b = s[i];
    const k = (T - a.t) / (b.t - a.t);
    return a.v.map((x, j) => (j === this.angle
      ? x + ((((b.v[j] - x) % 360) + 540) % 360 - 180) * k
      : x + (b.v[j] - x) * k));
  }
}
