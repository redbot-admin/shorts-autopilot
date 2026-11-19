"use strict";
/* Shorts dashboard. Reads three files written by stats.py:
     data.json     {built, channels: [{key, name, color, public:{subs,views,videos}, posted:{public,scheduled},
                    daily:[[date, views, net_subs, minutes]], views90, net_subs90, analytics_through,
                    shorts:[{id, name, title, t, style, seconds, hook, layout, views, likes, comments, v48, age_h}], errors:[]}]}
     learn.json    {channel_key: clipper.cmd_learn output}
     analyst.json  OPTIONAL, written by analyst.py:
                   {channel_key: {headline, updated, sections:[{title, items:[{text, conf:"measured"|"pattern"|"guess"}]}],
                                  levers:[{lever, state, arms:[{arm, n, median, share}]}]}}
   Every number on the page comes from those files; nothing is estimated here. */
const $ = (s, el = document) => el.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const full = (n) => (n == null ? "-" : Math.round(Number(n)).toLocaleString("en-US"));
function short(n) {
  if (n == null) return "-";
  const a = Math.abs(n);
  if (a >= 1e9) return (n / 1e9).toFixed(1).replace(/\.0$/, "") + "B";
  if (a >= 1e6) return (n / 1e6).toFixed(a >= 1e7 ? 0 : 1).replace(/\.0$/, "") + "M";
  if (a >= 1e4) return Math.round(n / 1e3) + "K";
  if (a >= 1e3) return (n / 1e3).toFixed(1).replace(/\.0$/, "") + "K";
  return String(Math.round(n));
}
const dmy = (iso) => new Date(iso.length <= 10 ? iso + "T12:00:00" : iso).toLocaleString("en-US", { month: "short", day: "numeric" });
const when = (iso) => new Date(iso).toLocaleString("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
const median = (a) => { const s = a.filter((x) => x != null).sort((x, y) => x - y); if (!s.length) return null; const m = s.length >> 1; return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2; };
const label = (s) => String(s ?? "").replace(/_/g, " ");

/* tooltip */
const tip = $("#tip");
document.addEventListener("pointermove", (e) => {
  const t = e.target.closest && e.target.closest("[data-tip]");
  if (!t) { tip.hidden = true; return; }
  tip.innerHTML = t.dataset.tip;
  tip.hidden = false;
  const w = tip.offsetWidth, h = tip.offsetHeight;
  tip.style.left = Math.max(8, Math.min(innerWidth - w - 8, e.clientX + 14)) + "px";
  tip.style.top = Math.max(8, e.clientY - h - 12) + "px";
});

/* charts */
function niceStep(raw) {
  const p = Math.pow(10, Math.floor(Math.log10(Math.max(raw, 1e-9)))), f = raw / p;
  return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 5 ? 5 : 10) * p;
}
function chartWidth() {
  const m = $("#main");
  return Math.max(280, Math.min(1100, m.clientWidth - 48));
}
/* bars: [{v, tip}] ; labels: [[index, text]] */
function colChart({ bars, W, H = 200, labels = [], color = "var(--accent)", aria = "" }) {
  const L = 46, R = 10, T = 12, B = 24;
  if (!bars.length) return `<p class="note">No data yet.</p>`;
  const mx = Math.max(1, ...bars.map((b) => b.v));
  const step = niceStep(mx / 4), top = Math.ceil(mx / step) * step;
  const bw = (W - L - R) / bars.length;
  const Y = (v) => T + (H - T - B) * (1 - v / top);
  let s = `<svg class="chart" viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(aria)}"><g class="grid">`;
  for (let v = 0; v <= top + 1e-9; v += step) s += `<line x1="${L}" x2="${W - R}" y1="${Y(v).toFixed(1)}" y2="${Y(v).toFixed(1)}"/><text x="${L - 6}" y="${(Y(v) + 4).toFixed(1)}" text-anchor="end">${esc(short(v))}</text>`;
  labels.forEach(([i, t]) => { s += `<text x="${(L + bw * (i + 0.5)).toFixed(1)}" y="${H - 6}" text-anchor="middle">${esc(t)}</text>`; });
  s += `</g>`;
  bars.forEach((b, i) => {
    const x = L + bw * i + Math.min(2, bw * 0.15), w = Math.max(1, bw - Math.min(4, bw * 0.3)), y = Y(b.v);
    s += `<rect class="bar" x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${w.toFixed(1)}" height="${Math.max(0, Y(0) - y).toFixed(1)}" rx="2" style="fill:${color}"/>`;
    s += `<rect class="hit" x="${(L + bw * i).toFixed(1)}" y="${T}" width="${bw.toFixed(1)}" height="${H - T - B}" data-tip="${esc(b.tip)}"/>`;
  });
  return s + `</svg>`;
}
function hbars(rows, fmt = (r) => `${Math.round(r.share * 100)}%`) {
  const mx = Math.max(0.01, ...rows.map((r) => r.share || 0));
  return `<div class="hbars">${rows.map((r) => `<div class="br"${r.tip ? ` data-tip="${esc(r.tip)}"` : ""}>
    <span class="bl">${esc(r.label)}</span><span class="bt"><span class="b" style="width:${(((r.share || 0) / mx) * 100).toFixed(1)}%"></span></span>
    <span class="bv">${fmt(r)}</span></div>`).join("")}</div>`;
}

/* data */
let DATA = null, LEARN = {}, ANALYST = {};
async function getJSON(path, fallback) {
  try { const r = await fetch(path, { cache: "no-store" }); return r.ok ? await r.json() : fallback; } catch { return fallback; }
}
async function load() {
  [DATA, LEARN, ANALYST] = await Promise.all([getJSON("data.json", null), getJSON("learn.json", {}), getJSON("analyst.json", {})]);
  if (!DATA) { $("#main").innerHTML = `<div class="card"><h2>No data yet</h2><p class="note">Run <code>python stats.py build</code> to create web/site/data.json.</p></div>`; return; }
  $("#built").textContent = "Updated " + when(DATA.built);
  route();
}
const chanOf = (k) => (DATA.channels || []).find((c) => c.key === k);

/* overview */
function overview() {
  const cs = DATA.channels || [];
  const card = (c) => {
    const P = c.public || {}, sh = c.shorts || [];
    const typ = median(sh.map((s) => s.v48));
    return `<a class="card ch" href="#${esc(c.key)}" style="--c:${esc(c.color)}">
      <div class="kicker"><i class="sw"></i>${esc(c.name)}</div>
      <div class="kpis"><div><b>${full(P.subs)}</b><span>subscribers</span></div><div><b>${short(P.views)}</b><span>channel views</span></div>
      <div><b>${full(c.posted && c.posted.public)}</b><span>Shorts public</span></div><div><b>${full(c.posted && c.posted.scheduled)}</b><span>scheduled</span></div></div>
      <p class="note">${typ != null ? `Typical Short: ${full(typ)} views at 48 h.` : "No Short is 48 h old yet."}${c.views90 != null ? ` ${short(c.views90)} views in the last 90 days.` : ""}</p>
      ${(c.errors || []).length ? `<p class="warn">${esc(c.errors[0])}</p>` : ""}</a>`;
  };
  const rows = cs.filter((c) => c.views90 != null).sort((a, b) => b.views90 - a.views90);
  const mx = Math.max(1, ...rows.map((c) => c.views90));
  return `<section class="grid2">${cs.map(card).join("") || `<div class="card"><p class="note">No channels yet. Add one (docs/NEW-CHANNEL.md).</p></div>`}</section>
    ${rows.length ? `<div class="card"><div class="kicker">All channels</div><h2>Views in the last 90 days</h2>${hbars(rows.map((c) => ({ label: c.name, share: c.views90 / mx, v: c.views90 })), (r) => short(r.v))}
    <p class="note">From YouTube Analytics, which runs 1 to 2 days behind.</p></div>` : ""}`;
}

/* one channel */
function dailyChart(c) {
  const d = c.daily || [];
  if (!d.length) return `<p class="note">${(c.errors || []).find((e) => e.startsWith("Analytics")) ? esc(c.errors.find((e) => e.startsWith("Analytics"))) : "No YouTube Analytics yet. Run <code>python stats.py login " + esc(c.key) + "</code> once."}</p>`;
  const W = chartWidth(), every = Math.ceil(d.length / Math.max(3, Math.floor(W / 84)));
  return colChart({ W, color: c.color, aria: "Views per day, last 90 days",
    labels: d.map((x, i) => [i, dmy(x[0])]).filter(([i]) => i % every === 0),
    bars: d.map((x) => ({ v: x[1], tip: `<b>${dmy(x[0])}</b><br>${full(x[1])} views<br>${x[2] >= 0 ? "+" : ""}${full(x[2])} subscribers` })) });
}
function shortsTable(c) {
  const sh = c.shorts || [];
  if (!sh.length) return `<p class="note">Nothing public yet.</p>`;
  return `<div class="table-wrap"><table><thead><tr><th>Short</th><th>Public since</th><th>Kind</th><th class="r">Views</th><th class="r">At 48 h</th><th class="r">Likes</th></tr></thead><tbody>
    ${sh.map((s) => `<tr><td><a href="https://youtube.com/shorts/${esc(s.id)}" target="_blank" rel="noopener">${esc(s.title || s.name)}</a></td>
      <td>${esc(when(s.t))}</td><td>${esc(label(s.style))}${s.seconds ? ` · ${Math.round(s.seconds)} s` : ""}</td>
      <td class="r">${full(s.views)}</td><td class="r">${s.v48 != null ? full(s.v48) : `<span class="dim">${s.age_h < 48 ? "too new" : "-"}</span>`}</td><td class="r">${full(s.likes)}</td></tr>`).join("")}
    </tbody></table></div>`;
}
function groupTable(title, rows, key) {
  if (!rows || !rows.length) return "";
  const lab = (v) => (key === "hook" || key === "captions" ? (v ? "With" : "Without") : esc(label(v)));
  return `<div class="table-wrap"><table><thead><tr><th>${esc(title)}</th><th class="r">Shorts</th><th class="r">Typical views at 48 h</th></tr></thead><tbody>
    ${rows.map((r) => `<tr><td>${lab(r[key])}</td><td class="r">${r.n}</td><td class="r">${full(r.median_views_48h)}</td></tr>`).join("")}</tbody></table></div>`;
}
function learnCard(c) {
  const L = LEARN[c.key];
  if (!L) return `<div class="card"><div class="kicker">Daily study</div><h2>Starts after the first Shorts go public</h2>
    <p class="note">Every day the study compares Shorts that are 48 hours old and shifts tomorrow's mix toward what worked.</p></div>`;
  const n = L.n_scored || 0;
  const mix = (L.by_style || []).map((r) => ({ label: label(r.style), share: r.share_next || 0,
    tip: `<b>${esc(label(r.style))}</b><br>${r.n} scored${r.median_views_48h != null ? `<br>typical ${full(r.median_views_48h)} at 48 h` : ""}` }));
  const arms = Object.keys(L.length_shares || {});
  const len = arms.map((a) => ({ label: `${label(a)}${L.length_arms && L.length_arms[a] ? `, ${L.length_arms[a]} s` : ""}`, share: L.length_shares[a] }));
  return `<div class="card"><div class="kicker">Daily study</div>
    <h2>${n >= 10 ? `${n} Shorts scored, typical ${full(L.median_views_48h)} views at 48 h` : `${n} of 10 Shorts scored so far`}</h2>
    <p class="note">${L.updated ? "Last study: " + esc(when(L.updated)) + ". " : ""}Every kind keeps a share so it keeps being tested.</p>
    ${mix.length ? `<h3>Tomorrow's mix</h3>${hbars(mix)}` : ""}${len.length ? `<h3>Length test</h3>${hbars(len)}` : ""}
    ${(L.notes || []).length ? `<ul class="notes">${L.notes.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>` : ""}
    ${groupTable("Hook line", L.by_hook, "hook")}${groupTable("Captions", L.by_captions, "captions")}${groupTable("Layout", L.by_layout, "layout")}${groupTable("Posting time", L.by_hour, "hour")}</div>`;
}
const CONF = { measured: ["Measured", "m"], pattern: ["Pattern, not proof", "pt"], guess: ["Guess", "g"] };
function renderAnalyst(c) {
  const A = ANALYST && ANALYST[c.key];
  if (!A) return `<div class="card"><div class="kicker">Analyst</div><h2>No analyst report yet</h2>
    <p class="note">When analyst.py is installed, its daily report for this channel shows here: what worked, what didn't, why (with how sure it is), and what it is testing next.</p></div>`;
  const sec = (A.sections || []).map((s) => `<h3>${esc(s.title)}</h3><ul class="notes">${(s.items || []).map((it) => {
    const [t, cls] = CONF[it.conf] || ["", ""];
    return `<li>${t ? `<span class="chip ${cls}">${esc(t)}</span> ` : ""}${esc(it.text)}</li>`; }).join("")}</ul>`).join("");
  const lev = (A.levers || []).map((l) => `<h3>${esc(label(l.lever))} <span class="dim">· ${esc(l.state || "")}</span></h3>${hbars((l.arms || []).map((a) => ({
    label: label(a.arm), share: a.share || 0, tip: `<b>${esc(label(a.arm))}</b><br>${a.n} scored${a.median != null ? `<br>typical ${full(a.median)} at 48 h` : ""}` })))}`).join("");
  return `<div class="card"><div class="kicker">Analyst${A.updated ? " · " + esc(when(A.updated)) : ""}</div><h2>${esc(A.headline || "")}</h2>${sec}${lev ? `<h3 class="sep">Tests running</h3>${lev}` : ""}</div>`;
}
function channelView(c) {
  const P = c.public || {};
  return `<div class="card" style="--c:${esc(c.color)}"><div class="kicker"><i class="sw"></i>${esc(c.name)}</div>
      <div class="kpis"><div><b>${full(P.subs)}</b><span>subscribers</span></div><div><b>${short(P.views)}</b><span>channel views</span></div>
      <div><b>${full(c.posted && c.posted.public)}</b><span>Shorts public</span></div><div><b>${full(c.posted && c.posted.scheduled)}</b><span>scheduled</span></div></div>
      ${(c.errors || []).map((e) => `<p class="warn">${esc(e)}</p>`).join("")}</div>
    ${renderAnalyst(c)}
    <div class="card"><div class="kicker">YouTube Analytics</div><h2>Views per day</h2>${dailyChart(c)}</div>
    ${learnCard(c)}
    <div class="card"><div class="kicker">Every public Short</div><h2>Newest first</h2>${shortsTable(c)}</div>`;
}

/* routing */
function nav(active) {
  const cs = DATA.channels || [];
  $("#chans").innerHTML = [`<a href="#" class="${!active ? "on" : ""}">All channels</a>`]
    .concat(cs.map((c) => `<a href="#${esc(c.key)}" class="${active === c.key ? "on" : ""}" style="--c:${esc(c.color)}"><i class="sw"></i>${esc(c.name)}</a>`)).join("");
}
function route() {
  const k = decodeURIComponent(location.hash.slice(1));
  const c = k && chanOf(k);
  nav(c ? c.key : "");
  $("#main").innerHTML = c ? channelView(c) : overview();
}
addEventListener("hashchange", route);
let rs = 0;
addEventListener("resize", () => { clearTimeout(rs); rs = setTimeout(() => DATA && route(), 200); });
load();
