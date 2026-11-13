// Bilan des simulations : campagnes comparatives (tools/campagne.py) et simulations en direct.
// Graphiques : un graphique par indicateur, une ligne par variante (nommée sur l'axe), un point par graine,
// la médiane en trait plein ; info-bulle au survol ; tableau complet en dessous.

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const num = (v, d = 1) => (v == null ? "—" : Number(v).toLocaleString("fr-FR", { maximumFractionDigits: d }));
const SVGNS = "http://www.w3.org/2000/svg";

// indicateurs mis en graphique (s'ils ont des valeurs)
const CHARTS = ["delai_alerte_min", "delai_confirmation_min", "delai_premiere_boule_min", "delai_attaque_sol_min",
  "surface_brulee_ha", "boules_larguees", "heures_vol",
  "retours_auto", "pertes_liaison", "delai_admission_min", "cellules_eteintes_pompiers"];

async function api(path) {
  const r = await fetch(path);
  if (!r.ok) throw new Error(`${path} : ${r.status}`);
  return r.json();
}

async function loadList() {
  const items = await api("/api/bilans");
  const camp = items.filter((i) => i.type === "campagne");
  const sims = items.filter((i) => i.type !== "campagne").slice(0, 30);
  $("campagnes").innerHTML = camp.map((i) => `<li data-f="${esc(i.fichier)}"><b>${esc(i.nom)}</b>
    <span>${esc(i.date)} · ${i.variantes} variantes × ${i.graines} graines · ${i.duree_min} min</span></li>`).join("")
    || `<li class="none"><span>Aucune campagne. Lancez tools/campagne.py.</span></li>`;
  $("simulations").innerHTML = sims.map((i) => `<li data-f="${esc(i.fichier)}"><b>${esc(i.date)}</b>
    <span>graine ${esc(i.graine)} · ${num(i.duree_min)} min simulées</span></li>`).join("")
    || `<li class="none"><span>Aucune (python -m sim les écrit toutes les 10 min simulées).</span></li>`;
  const first = new URLSearchParams(location.search).get("f") || camp[0]?.fichier || sims[0]?.fichier;
  if (first) open(first);
}

document.querySelector(".list").addEventListener("click", (e) => {
  const li = e.target.closest("li[data-f]");
  if (li) open(li.dataset.f);
});

async function open(file) {
  document.querySelectorAll(".list li").forEach((li) => li.classList.toggle("sel", li.dataset.f === file));
  history.replaceState(null, "", `?f=${encodeURIComponent(file)}`);
  const d = await api(`/api/bilans/${encodeURIComponent(file)}`);
  if (d.type === "campagne") renderCampaign(d); else renderSimulation(d);
}

// ------------------------------------------------------------------ campagne
function renderCampaign(d) {
  const meta = d.indicateurs;
  const V = d.variantes;
  const html = [];
  html.push(`<h1>${esc(d.nom)}</h1><p class="lead">${esc(d.description)}</p>
    <div class="meta"><span>Date <b>${esc(d.date)}</b></span><span>Durée simulée <b>${d.duree_min} min</b></span>
    <span>Graines <b>${d.graines.join(", ")}</b></span><span>Simulations <b>${V.reduce((n, v) => n + v.runs.length, 0)}</b></span></div>`);
  html.push(`<div class="variants">${V.map((v) => `<div class="variant"><b>${esc(v.nom)}</b><p>${esc(v.description || "")}</p>
    ${Object.entries(v.modifs || {}).map(([k, x]) => `<span class="chip">${esc(k)} = ${esc(JSON.stringify(x))}</span>`).join("") || '<span class="chip">configuration de référence</span>'}</div>`).join("")}</div>`);
  html.push(`<div class="legend"><span><i class="ldot"></i>une simulation (graine)</span><span><i class="lmed"></i>médiane</span></div>`);
  html.push(`<div class="charts" id="charts"></div>`);
  html.push(tableHtml(d));
  html.push(`<p class="note">${d.graines.length} graines par variante : un écart entre médianes plus petit que l'étendue des points
    n'est pas significatif. À graine égale, le départ de feu est le même dans toutes les variantes (flux aléatoire propre au feu) :
    comparez les points d'une même graine d'une ligne à l'autre (info-bulle). Les indicateurs « info » décrivent l'activité sans
    meilleure valeur. Délais mesurés depuis l'instant réel du départ de feu (vérité terrain).</p>`);
  $("main").innerHTML = html.join("");
  const charts = $("charts");
  for (const k of CHARTS) {
    if (!V.some((v) => v.runs.some((r) => r.indicateurs[k] != null))) continue;
    charts.appendChild(dotPlot(k, meta[k], V));
  }
}

function tableHtml(d) {
  const V = d.variantes;
  const rows = [];
  let fam = null;
  for (const [k, m] of Object.entries(d.indicateurs)) {
    if (!V.some((v) => v.synthese[k]?.n)) continue;
    if (m.famille !== fam) {
      fam = m.famille;
      rows.push(`<tr class="fam"><td colspan="${V.length + 2}">${esc(fam)}</td></tr>`);
    }
    const meds = V.map((v) => v.synthese[k]?.mediane);
    const valid = meds.filter((x) => x != null);
    let best = null;
    if (m.sens !== "info" && valid.length > 1 && new Set(valid).size > 1) {
      best = m.sens === "bas" ? Math.min(...valid) : Math.max(...valid);
    }
    rows.push(`<tr><td>${esc(m.libelle)}${m.sens === "info" ? ' <span class="best" title="sans meilleure valeur">info</span>' : ""}</td>
      <td class="unit">${esc(m.unite)}</td>${V.map((v, i) => {
        const s = v.synthese[k];
        if (!s || s.mediane == null) return "<td>—</td>";
        const isBest = best != null && s.mediane === best;
        return `<td><span class="num">${num(s.mediane, 2)}</span>${isBest ? '<span class="best">★ meilleur</span>' : ""}
          <span class="rng">${num(s.min, 2)} – ${num(s.max, 2)} (n = ${s.n})</span></td>`;
      }).join("")}</tr>`);
  }
  return `<table><thead><tr><th>Indicateur (médiane, étendue)</th><th>Unité</th>${V.map((v) => `<th>${esc(v.nom)}</th>`).join("")}</tr></thead>
    <tbody>${rows.join("")}</tbody></table>`;
}

function niceMax(v) {
  if (v <= 0) return 1;
  const p = 10 ** Math.floor(Math.log10(v));
  return [1, 2, 2.5, 5, 10].map((m) => m * p).find((m) => m >= v);
}

function dotPlot(key, m, V) {
  const box = document.createElement("div");
  box.className = "chart";
  box.innerHTML = `<h3>${esc(m.libelle)}</h3><p class="sub">${esc(m.unite || "nombre")} · ${m.sens === "bas" ? "plus bas = meilleur" : m.sens === "haut" ? "plus haut = meilleur" : "activité"}</p>`;
  const W = 560, L = 150, R = 64, rowH = 34, top = 6, H = top + V.length * rowH + 22;
  const all = V.flatMap((v) => v.runs.map((r) => r.indicateurs[key]).filter((x) => x != null));
  const xmax = niceMax(Math.max(...all, 0) * 1.05);
  const X = (v) => L + (v / xmax) * (W - L - R);
  const svg = document.createElementNS(SVGNS, "svg");
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  svg.setAttribute("role", "img");
  svg.setAttribute("aria-label", `${m.libelle} par variante`);
  const add = (tag, attrs, text) => {
    const el = document.createElementNS(SVGNS, tag);
    for (const [a, b] of Object.entries(attrs)) el.setAttribute(a, b);
    if (text != null) el.textContent = text;
    svg.appendChild(el);
    return el;
  };
  const yAxis = top + V.length * rowH;
  for (let i = 0; i <= 4; i++) {                     // grille discrète et graduations
    const v = (xmax * i) / 4, x = X(v);
    add("line", { x1: x, x2: x, y1: top, y2: yAxis, class: "grid" });
    add("text", { x, y: yAxis + 15, "text-anchor": "middle" }, num(v, 2));
  }
  add("line", { x1: L, x2: W - R, y1: yAxis, y2: yAxis, class: "axis" });
  V.forEach((v, i) => {
    const cy = top + i * rowH + rowH / 2;
    add("text", { x: L - 10, y: cy + 4, "text-anchor": "end", class: "lbl" }, v.nom);
    const runs = v.runs.filter((r) => r.indicateurs[key] != null);
    runs.forEach((r, j) => {
      const x = X(r.indicateurs[key]);
      const y = cy + ((j % 3) - 1) * 5;              // léger décalage vertical : points superposés visibles
      const tip = `${esc(v.nom)} · graine ${r.graine}<br><b>${num(r.indicateurs[key], 2)} ${esc(m.unite)}</b>`;
      const hit = add("circle", { cx: x, cy: y, r: 9, class: "hit" });
      add("circle", { cx: x, cy: y, r: 4.5, class: "dot" });
      hit.addEventListener("mousemove", (e) => showTip(e, tip));
      hit.addEventListener("mouseleave", hideTip);
    });
    const s = v.synthese[key];
    if (s && s.mediane != null) {
      const x = X(s.mediane);
      const med = add("line", { x1: x, x2: x, y1: cy - 11, y2: cy + 11, class: "med" });
      med.addEventListener("mousemove", (e) => showTip(e, `${esc(v.nom)} · médiane<br><b>${num(s.mediane, 2)} ${esc(m.unite)}</b>`));
      med.addEventListener("mouseleave", hideTip);
      add("text", { x: W - R + 8, y: cy + 4, class: "val" }, num(s.mediane, 1));
    }
  });
  box.appendChild(svg);
  return box;
}

function showTip(e, html) {
  const t = $("tip");
  t.innerHTML = html;
  t.hidden = false;
  const x = Math.min(e.clientX + 14, innerWidth - t.offsetWidth - 8);
  t.style.left = `${x}px`;
  t.style.top = `${e.clientY + 14}px`;
}
function hideTip() { $("tip").hidden = true; }

// ------------------------------------------------------------------ simulation en direct
function renderSimulation(d) {
  const ind = d.indicateurs;
  const rows = Object.entries(ind).map(([k, v]) => `<tr><td>${esc(k.replace(/_/g, " "))}</td><td><span class="num">${num(v, 2)}</span></td></tr>`).join("");
  const fires = (d.departs_de_feu || []).map((f) => `<tr><td>T+${num(f.t_min)} min (${esc(f.source)})</td>
    <td>${f.alerte_min == null ? "non détecté" : `alerte ${num(f.alerte_min)} min`}</td>
    <td>${f.confirme_min == null ? "—" : `confirmé ${num(f.confirme_min)} min (${esc(f.confirme_par)})`}</td><td>${esc(f.incident || "")}</td></tr>`).join("");
  $("main").innerHTML = `<h1>Simulation du ${esc(d.date)}</h1>
    <p class="lead">${esc(d.scenario)} — graine ${esc(d.graine)}, ${num(d.duree_simulee_min)} min simulées, zone ${esc(d.zone)}.</p>
    <h2>Départs de feu</h2><table><thead><tr><th>Départ</th><th>Alerte</th><th>Confirmation</th><th>Incident</th></tr></thead><tbody>${fires || '<tr><td colspan="4">Aucun</td></tr>'}</tbody></table>
    <h2>Indicateurs</h2><table><thead><tr><th>Indicateur</th><th>Valeur</th></tr></thead><tbody>${rows}</tbody></table>`;
}

loadList().catch((e) => { $("main").innerHTML = `<p class="empty">Erreur : ${esc(e.message)}</p>`; });
