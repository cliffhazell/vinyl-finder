"use strict";

const $ = (sel, el = document) => el.querySelector(sel);
const $$ = (sel, el = document) => [...el.querySelectorAll(sel)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const state = { tab: "candidates", candidates: [], selected: new Map(), status: null, polling: false };

async function api(path, body) {
  const opts = body === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
  const res = await fetch(path, opts);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || `Request failed (${res.status})`);
  return data;
}

function toast(msg, ms = 4000) {
  const t = $("#toast");
  t.textContent = msg;
  t.hidden = false;
  clearTimeout(toast._t);
  toast._t = setTimeout(() => (t.hidden = true), ms);
}

async function run(fn) {
  try { return await fn(); } catch (e) { toast(e.message, 6000); }
}

const money = (v, cur) => (v == null ? "–" : `${Math.round(v).toLocaleString("sv-SE")} ${cur || ""}`.trim());

// ---------------------------------------------------------------- tabs
// Albums and Singles share one view; the tab only changes which candidates show.
function showTab(name) {
  state.tab = name;
  const section = name === "singles" ? "candidates" : name;
  $$("nav button").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
  $$(".tab").forEach((t) => t.classList.toggle("active", t.id === `tab-${section}`));
  ({ candidates: loadCandidates, singles: loadCandidates, japan: loadJapan, wantlist: loadWantlist, merges: loadMerges, settings: loadSettings, setup: loadSetup }[name])();
}
$$("nav button").forEach((b) => b.addEventListener("click", () => showTab(b.dataset.tab)));

// ---------------------------------------------------------------- status & jobs
async function refreshStatus() {
  const s = await api("/api/status");
  state.status = s;
  const parts = [];
  if (s.scrobbles) parts.push(`${s.scrobbles.toLocaleString()} plays${s.first ? ` since ${s.first.slice(0, 4)}` : ""}`);
  if (s.discogs_synced_at) parts.push(`${s.collection} owned · ${s.wants} wanted`);
  $("#status-line").textContent = parts.join(" · ");
  renderJobs(s.jobs);
  return s;
}

const JOB_NAMES = { lastfm: "Last.fm", discogs: "Discogs account", match: "Discogs matching", market: "Prices", japan: "Japanese pressings" };
function renderJobs(jobs) {
  const now = Date.now() / 1000;
  $("#jobs").innerHTML = Object.entries(jobs)
    .filter(([, j]) => j.running || j.error || now - (j.finished || 0) < 8)
    .map(([name, j]) => {
      const pct = j.total ? Math.min(100, (100 * j.done) / j.total) : j.running ? 5 : 100;
      let text = esc(j.error || j.message);
      let bad = Boolean(j.error);
      if ("queue" in j) {  // queued work: Discogs matching, prices
        const waiting = j.queue.length;
        const failed = j.failed ? ` · ${j.failed} failed (${esc(j.error)})` : "";
        text = j.running
          ? `${esc(j.message)} · ${Math.min(j.done + 1, j.total)} of ${j.total}${waiting ? ` · ${waiting} waiting` : ""}${failed}`
          : `Finished ${j.done - (j.failed || 0)} of ${j.total}${failed}`;
        bad = !j.running && j.failed > 0;
      }
      return `<div class="job ${bad ? "error" : ""}"><b>${JOB_NAMES[name] || name}:</b> ${text}
        ${j.running ? `<div class="bar"><div style="width:${pct}%"></div></div>` : ""}</div>`;
    })
    .join("");
}

async function startJob(path, body = {}) {
  await run(async () => {
    const r = await api(path, body);
    if (r && r.started === false) toast(r.added ? `Added to the queue (${r.waiting} waiting)` : "Already in the queue");
    await refreshStatus();
    refreshPendingCards();
    poll();
  });
}

const onCandidates = () => state.tab === "candidates" || state.tab === "singles";

// While jobs run: keep the progress bar current, show results card by card as
// each Discogs match finishes, and refresh the current tab when everything is done.
async function poll() {
  if (state.polling) return;
  state.polling = true;
  let wasRunning = true;
  let progress = "";
  while (wasRunning) {
    await new Promise((r) => setTimeout(r, 1200));
    const s = await refreshStatus().catch(() => null);
    if (!s) continue;
    wasRunning = Object.values(s.jobs).some((j) => j.running);
    const now = ["match", "market", "japan"].map((n) => s.jobs[n]?.done ?? 0).join(",");
    if (state.tab === "japan" && now !== progress) await loadJapan();
    if (onCandidates()) {
      if (now !== progress) await refreshCandidatesInPlace();
      else refreshPendingCards();
    }
    progress = now;
  }
  state.polling = false;
  if (onCandidates()) await refreshCandidatesInPlace();
  else showTab(state.tab);
  setTimeout(refreshStatus, 9000);
}

// Re-render only the cards whose Discogs data changed, so open tracklists and
// scroll position stay put.
async function refreshCandidatesInPlace() {
  const data = await api(`/api/candidates?show_hidden=${$("#f-hidden").checked}`).catch(() => null);
  if (!data) return;
  const fresh = new Map(data.items.map((c) => [c.id, c]));
  const sig = (c) => JSON.stringify([c.discogs, c.market, c.chosen_release_id, c.tracklist_status, c.wanted]);
  const old = new Map(state.candidates.map((c) => [c.id, c]));
  state.candidates = data.items;
  state.settings = data.settings;
  for (const el of $$("#cand-list .cand")) {
    const c = fresh.get(el.dataset.id);
    if (c && sig(c) !== sig(old.get(c.id) || {})) el.replaceWith(candidateCard(c));
  }
  renderSummary(filteredCandidates());
  refreshPendingCards();
}

function refreshPendingCards() {
  for (const c of state.candidates) {
    if (c.discogs) continue;
    const box = $(`#cand-list .cand[data-id="${CSS.escape(c.id)}"] .discogs`);
    if (box) renderDiscogs(box, c);
  }
}

$("#btn-sync-lastfm").addEventListener("click", () => startJob("/api/sync/lastfm"));
$("#btn-sync-discogs").addEventListener("click", () => startJob("/api/sync/discogs"));

// ---------------------------------------------------------------- candidates
async function loadCandidates() {
  const data = await run(() => api(`/api/candidates?show_hidden=${$("#f-hidden").checked}`));
  if (!data) return;
  state.candidates = data.items;
  state.settings = data.settings;
  renderCandidates();
}

function filteredCandidates() {
  const q = $("#f-search").value.trim().toLowerCase();
  return state.candidates.filter((c) => {
    if ($("#f-forgotten").checked && !c.forgotten) return false;
    if ((state.tab === "singles") !== Boolean(c.single_track)) return false;
    if (!$("#f-wanted").checked && c.wanted) return false;
    if (q && !`${c.artist} ${c.title}`.toLowerCase().includes(q)) return false;
    return true;
  });
}

function renderCandidates() {
  const list = $("#cand-list");
  const items = filteredCandidates();
  const s = state.status || {};
  if (!s.scrobbles) {
    list.innerHTML = `<div class="empty">No listening history yet. Add your Last.fm details in <b>Setup</b>, then click <b>Sync Last.fm</b>.</div>`;
    $("#cand-summary").textContent = "";
    return;
  }
  renderSummary(items);
  const singles = state.tab === "singles";
  list.innerHTML = "";
  if (!items.length) list.innerHTML = `<div class="empty">${singles && state.settings && !state.settings.track_rule_alone
      ? "Singles are switched off. Turn them on in the <b>Rules</b> tab."
      : "Nothing matches these rules. Try changing them in the <b>Rules</b> tab."}</div>`;
  for (const c of items) list.appendChild(candidateCard(c));
  updateSelectedButton();
}

function renderSummary(items) {
  const singles = state.tab === "singles";
  const matched = items.filter((c) => c.discogs).length;
  $("#n-albums").textContent = state.candidates.filter((c) => !c.single_track).length || "";
  $("#n-singles").textContent = state.candidates.filter((c) => c.single_track).length || "";
  $("#cand-summary").textContent = singles
    ? `${items.length} record${items.length === 1 ? "" : "s"} with a single track you played ${state.settings?.track_min_plays ?? 60}+ times, but not most of the album · ${matched} checked on Discogs`
    : `${items.length} album${items.length === 1 ? "" : "s"} · ${matched} checked on Discogs · ranked by coverage, plays and how "forgotten" they are`;
}

function candidateCard(c) {
  const el = $("#tpl-candidate").content.firstElementChild.cloneNode(true);
  el.dataset.id = c.id;
  $(".artist", el).textContent = c.artist;
  $(".album", el).textContent = c.title;
  if (c.discogs?.cover) $(".cover", el).src = c.discogs.cover;
  const badges = [];
  if (c.forgotten) badges.push(`<span class="badge forgot">Forgotten</span>`);
  if (c.love) badges.push(`<span class="badge love">Clearly loved</span>`);
  if (c.album_rule) badges.push(`<span class="badge">Most of the album</span>`);
  if (c.track_rule && !c.single_track) badges.push(`<span class="badge">Loved track</span>`);
  if (c.wanted) badges.push(`<span class="badge wanted">In wantlist</span>`);
  if (c.owned) badges.push(`<span class="badge wanted">Owned</span>`);
  if (c.dismissed) badges.push(`<span class="badge">Dismissed</span>`);
  if (c.variants.length > 1) badges.push(`<span class="badge" title="${esc(c.variants.join("\n"))}">${c.variants.length} editions merged</span>`);
  $(".badges", el).innerHTML = badges.join("");
  $(".reasons", el).innerHTML = c.reasons.map((r) => `<li>${esc(r)}</li>`).join("");
  const tl = {
    found: "",
    not_checked: " · tracklist not looked up yet (Sync Last.fm, or Find on Discogs)",
    not_found: " · no tracklist on Last.fm or Discogs, so only played tracks are shown",
  }[c.tracklist_status];
  $(".stats", el).textContent =
    `${c.window_plays} plays in window · ${c.all_time_plays} all time · peak ${c.peak_year} · last played ${c.last_played}` + tl;
  $(".strip", el).innerHTML = trackStrip(c);
  $(".history", el).innerHTML = historyChart(c);

  $(".btn-tracks", el).addEventListener("click", () => toggleTracks(c, el));
  const dis = $(".btn-dismiss", el);
  dis.textContent = c.dismissed ? "Restore" : "Not interested";
  dis.addEventListener("click", () =>
    run(async () => {
      await api("/api/dismiss", { id: c.id, undo: c.dismissed });
      loadCandidates();
    })
  );

  const pick = $(".pick", el);
  const rid = c.chosen_release_id;
  pick.disabled = !rid || c.wanted || c.owned;
  pick.title = c.wanted ? "Already in your wantlist" : rid ? "Select to add to wantlist" : "Find it on Discogs first";
  pick.checked = state.selected.has(c.id);
  el.classList.toggle("is-selected", pick.checked);
  pick.addEventListener("change", () => {
    if (pick.checked) state.selected.set(c.id, { release_id: c.chosen_release_id, notes: `Vinyl Finder: ${c.reasons[0] || ""}` });
    else state.selected.delete(c.id);
    el.classList.toggle("is-selected", pick.checked);
    updateSelectedButton();
  });

  renderDiscogs($(".discogs", el), c);
  return el;
}

function versionPrice(c, v) {
  const m = c.market?.[v.release_id];
  if (m) return { lowest: m.lowest, currency: m.currency, num_for_sale: m.num_for_sale, checked: true };
  if (v.price_checked) return { lowest: v.lowest, currency: v.currency, num_for_sale: v.num_for_sale, checked: true };
  return { checked: false };
}

function renderDiscogs(box, c) {
  const d = c.discogs;
  const search = `https://www.discogs.com/search/?q=${encodeURIComponent(`${c.artist} ${c.title}`)}&type=all&format_exact=Vinyl`;
  if (!d) {
    const job = state.status?.jobs?.match;
    if (job?.running && job.current === c.id) {
      box.innerHTML = `<div><span class="spin"></span>Checking Discogs…</div>`;
      return;
    }
    const pos = job?.running ? job.queue.indexOf(c.id) : -1;
    if (pos >= 0) {
      box.innerHTML = `<div class="queued">${pos ? `In the Discogs queue · ${pos} ahead of it` : "Next in the Discogs queue"}</div>`;
      return;
    }
    box.innerHTML = `<div class="muted">Not checked on Discogs yet.</div><button class="secondary btn-find">Find on Discogs</button>`;
    $(".btn-find", box).addEventListener("click", () => startJob("/api/match", { ids: [c.id] }));
    return;
  }
  if (d.status !== "ok") {
    const msg = d.status === "no_vinyl" ? "No vinyl versions on Discogs." : "No match found on Discogs.";
    box.innerHTML = `<div class="muted">${msg}</div><div class="links"><a href="${search}" target="_blank" rel="noopener">Search Discogs</a>
      ${d.master_id ? `<a href="https://www.discogs.com/master/${d.master_id}" target="_blank" rel="noopener">Master release</a>` : ""}
      <button class="link btn-find">Try again</button></div>`;
    $(".btn-find", box).addEventListener("click", () => startJob("/api/match", { ids: [c.id] }));
    return;
  }
  const all = [...d.priced, ...d.others];
  const chosen = all.find((v) => v.release_id === c.chosen_release_id) || d.priced[0] || all[0];
  const label = (v) => {
    const p = versionPrice(c, v);
    const price = p.checked ? (p.num_for_sale ? `${money(p.lowest, p.currency)}, ${p.num_for_sale} for sale` : "none for sale") : "price not checked";
    return `${v.year || "????"} · ${v.country || "?"} · ${v.format} · ${v.label} — ${price}${v.release_id === d.suggested ? " ★" : ""}`;
  };
  const p = versionPrice(c, chosen);
  box.innerHTML = `
    <div class="muted">${d.vinyl_versions} vinyl version${d.vinyl_versions === 1 ? "" : "s"} on Discogs</div>
    <select class="ver">${all.map((v) => `<option value="${v.release_id}" ${v === chosen ? "selected" : ""}>${esc(label(v))}</option>`).join("")}</select>
    <div><b>${esc(chosen.format)}</b>${chosen.special.length ? ` <span class="badge love">${esc(chosen.special.join(", "))}</span>` : ""}</div>
    <div class="muted">${esc([chosen.label, chosen.catno, chosen.country, chosen.year].filter(Boolean).join(" · "))}</div>
    <div>${p.checked
      ? p.num_for_sale ? `<span class="price">${money(p.lowest, p.currency)}</span> lowest · ${p.num_for_sale} for sale` : "None for sale right now"
      : `<button class="link btn-price">Check price</button>`}</div>
    ${chosen.release_id === d.suggested ? `<div class="muted why">Suggested: ${esc(d.suggest_reason)}</div>` : d.suggested ? "" : `<div class="muted why">${esc(d.suggest_reason)}</div>`}
    <div class="links">
      <a href="${chosen.url}" target="_blank" rel="noopener">Release</a>
      <a href="${chosen.sell_url}" target="_blank" rel="noopener">Buy</a>
      <a href="${chosen.history_url}" target="_blank" rel="noopener">Sales history</a>
      ${d.master_url ? `<a href="${d.master_url}" target="_blank" rel="noopener">All versions</a>` : ""}
    </div>`;
  $(".ver", box).addEventListener("change", (e) =>
    run(async () => {
      const rid = Number(e.target.value);
      await api("/api/choose", { id: c.id, release_id: rid });
      c.chosen_release_id = rid;
      if (state.selected.has(c.id)) state.selected.get(c.id).release_id = rid;
      renderDiscogs(box, c);
    })
  );
  $(".btn-price", box)?.addEventListener("click", () => startJob("/api/market/refresh", { release_ids: [chosen.release_id] }));
}

// One bar per track, in album order. Bars at or above the "most of the album"
// threshold are solid; below it, a light tint; unplayed tracks are a short stub.
function trackStrip(c) {
  const rule = state.settings?.album_min_track_plays ?? 10;
  const tracks = c.tracklist || [];
  if (!tracks.length) return "";
  const max = Math.max(rule * 1.5, ...tracks.map((t) => t.plays));
  const official = tracks.filter((t) => !t.extra);
  const hit = official.filter((t) => t.plays >= rule).length;
  const bars = tracks.map((t, i) => {
    const h = t.plays ? Math.max(3, (t.plays / max) * 100) : 0;
    const cls = !t.plays ? "zero" : t.plays >= rule ? "hit" : "low";
    const tip = `${t.extra ? "Not on the album tracklist" : `Track ${i + 1}`}: ${t.title}\n${t.plays} plays in window · ${t.all_time} all time`;
    return `<div class="tb ${cls} ${t.extra ? "extra" : ""}" data-tip="${esc(tip)}"><i style="height:${h}%"></i></div>`;
  }).join("");
  const known = c.tracklist_status === "found";
  return `<div class="strip-head muted">${known
      ? `Played <b>${c.tracks_played}</b> of ${official.length} tracks · <b>${hit}</b> with ${rule}+ plays`
      : `${tracks.length} tracks played · <b>${hit}</b> with ${rule}+ plays`} · <span title="Bars reaching the dashed line count toward 'most of the album'">dashed line = ${rule} plays</span></div>
    <div class="bars" style="--rule:${(rule / max) * 100}%">${bars}</div>`;
}

// Plays per month, quarter or year since the album first appeared in your history.
// Periods before the rules' time window are grey.
function historyChart(c) {
  const h = c.history;
  if (!h || !h.bins.length) return "";
  const max = Math.max(1, ...h.bins.map((b) => b[1]));
  const per = { month: "month", quarter: "quarter", year: "year" }[h.unit];
  const bars = h.bins.map(([label, n, inWindow]) => {
    const pct = n ? Math.max(4, (n / max) * 100) : 0;
    const cls = !n ? "zero" : inWindow ? "hit" : "out";
    return `<div class="tb ${cls}" data-tip="${esc(`${label}: ${n} play${n === 1 ? "" : "s"}${inWindow ? "" : " (before the time window)"}`)}"><i style="height:${pct}%"></i></div>`;
  }).join("");
  return `<div class="strip-head muted">Listening history · plays per ${per}</div>
    <div class="bars">${bars}</div>
    <div class="axis"><span>${esc(h.bins[0][0])}</span><span>now</span></div>`;
}

const tip = $("#tip");
document.addEventListener("mouseover", (e) => {
  const t = e.target.closest("[data-tip]");
  if (!t) return (tip.hidden = true);
  tip.textContent = t.dataset.tip;
  tip.hidden = false;
});
document.addEventListener("mousemove", (e) => {
  if (tip.hidden) return;
  tip.style.left = `${Math.min(e.clientX + 14, innerWidth - tip.offsetWidth - 8)}px`;
  tip.style.top = `${e.clientY + 16}px`;
});

function toggleTracks(c, el) {
  const box = $(".tracks", el);
  if (!box.hidden) return (box.hidden = true);
  const rule = state.settings?.album_min_track_plays ?? 10;
  const max = Math.max(1, ...c.tracklist.map((t) => t.plays));
  box.innerHTML = `<table><thead><tr><th>#</th><th>Track</th><th>Plays in window</th><th>All time</th></tr></thead><tbody>
    ${c.tracklist.map((t, i) => `<tr class="${t.extra ? "muted" : ""}">
      <td>${t.extra ? "" : i + 1}</td>
      <td>${esc(t.title)}${t.extra ? " <span class=\"muted\">(not on album tracklist)</span>" : ""}</td>
      <td><span class="hbar ${t.plays >= rule ? "hit" : "low"}" style="width:${(t.plays / max) * 120}px"></span> ${t.plays}</td>
      <td>${t.all_time}</td></tr>`).join("")}
    </tbody></table>`;
  box.hidden = false;
}

function updateSelectedButton() {
  const n = state.selected.size;
  const b = $("#btn-add-selected");
  b.disabled = !n;
  b.textContent = n ? `Add ${n} to Discogs wantlist` : "Add selected to wantlist";
}

$("#btn-add-selected").addEventListener("click", () =>
  run(async () => {
    const items = [...state.selected.values()];
    if (!confirm(`Add ${items.length} release(s) to your Discogs wantlist?`)) return;
    const res = await api("/api/wantlist/add", { items });
    const failed = res.results.filter((r) => !r.ok);
    toast(failed.length ? `Added ${items.length - failed.length}; failed: ${failed.map((f) => f.error).join("; ")}` : `Added ${items.length} to your wantlist.`);
    state.selected.clear();
    loadCandidates();
    refreshStatus();
  })
);
// Matches the top 20 not yet checked, from the tab you're on.
$("#btn-match-top").addEventListener("click", () => {
  const ids = filteredCandidates().filter((c) => !c.discogs).slice(0, 20).map((c) => c.id);
  if (!ids.length) return toast("Everything shown here has already been checked on Discogs.");
  startJob("/api/match", { ids });
});
["#f-forgotten", "#f-wanted"].forEach((s) => $(s).addEventListener("change", renderCandidates));
$("#f-hidden").addEventListener("change", loadCandidates);
$("#f-search").addEventListener("input", renderCandidates);

// ---------------------------------------------------------------- wantlist
async function loadWantlist() {
  const data = await run(() => api("/api/wantlist"));
  if (!data) return;
  state.wantlist = data;
  renderWantlist();
}

function renderWantlist() {
  const data = state.wantlist;
  const prio = data.items.filter((w) => w.priority);
  $("#prio-count").textContent = `${prio.length} / ${data.priority_max}`;
  $("#want-count").textContent = data.synced_at ? `${data.items.length} releases` : "";
  $("#prio-list").innerHTML = prio.length
    ? prio.map((w) => `
      <div class="prio-card">
        ${w.thumb ? `<img src="${esc(w.thumb)}" alt="">` : ""}
        <div class="t">${esc(w.artist)} – ${esc(w.title)}</div>
        <div class="muted">${esc(w.format)}${w.year ? ` · ${w.year}` : ""}</div>
        <div>${w.market ? (w.market.num_for_sale ? `<span class="price">${money(w.market.lowest, w.market.currency)}</span> · ${w.market.num_for_sale} for sale` : "None for sale") : `<span class="muted">Price not checked</span>`}</div>
        <div class="links"><a href="${w.sell_url}" target="_blank" rel="noopener">Buy</a> · <a href="${w.history_url}" target="_blank" rel="noopener">Sales history</a> · <button class="link" data-unstar="${w.release_id}">Remove</button></div>
        <input placeholder="Note, e.g. max 400 kr, want the 2016 pressing" data-note="${w.release_id}" value="${esc(w.priority_note)}">
      </div>`).join("")
    : `<div class="empty">No priority records yet. Star up to ${data.priority_max} items in your wantlist below.</div>`;

  const q = $("#w-search").value.trim().toLowerCase();
  const rows = data.items.filter((w) => !q || `${w.artist} ${w.title}`.toLowerCase().includes(q));
  $("#want-table tbody").innerHTML = data.synced_at
    ? rows.map((w) => `<tr>
        <td><button class="star ${w.priority ? "on" : ""}" data-star="${w.release_id}" title="Priority">${w.priority ? "★" : "☆"}</button></td>
        <td style="display:flex;gap:.6rem;align-items:center">${w.thumb ? `<img src="${esc(w.thumb)}" alt="">` : ""}<div><b>${esc(w.artist)}</b><br>${esc(w.title)}</div></td>
        <td>${esc(w.format)}${w.year ? `<br><span class="muted">${w.year}</span>` : ""}</td>
        <td>${w.market ? money(w.market.lowest, w.market.currency) : "–"}</td>
        <td>${w.market ? w.market.num_for_sale : "–"}</td>
        <td class="muted">${esc((w.date_added || "").slice(0, 10))}</td>
        <td><a href="${w.sell_url}" target="_blank" rel="noopener">Buy</a> · <a href="${w.history_url}" target="_blank" rel="noopener">History</a></td>
      </tr>`).join("")
    : `<tr><td colspan="7" class="muted">Click <b>Sync Discogs</b> to load your wantlist and collection.</td></tr>`;
}

document.addEventListener("click", (e) => {
  const star = e.target.closest("[data-star]");
  const unstar = e.target.closest("[data-unstar]");
  const el = star || unstar;
  if (!el) return;
  const rid = Number(el.dataset.star || el.dataset.unstar);
  const on = star ? !star.classList.contains("on") : false;
  run(async () => {
    const r = await api("/api/priority", { release_id: rid, on });
    if (!r.ok) return toast(r.error);
    if (on) api("/api/market/refresh", { release_ids: [rid] }).then(poll).catch(() => {});
    loadWantlist();
  });
});
document.addEventListener("change", (e) => {
  const note = e.target.closest("[data-note]");
  if (note) run(() => api("/api/priority", { release_id: Number(note.dataset.note), on: true, note: note.value }));
});
$("#w-search").addEventListener("input", renderWantlist);
$("#btn-prices-prio").addEventListener("click", () => {
  const ids = (state.wantlist?.items || []).filter((w) => w.priority).map((w) => w.release_id);
  if (!ids.length) return toast("No priority items yet.");
  startJob("/api/market/refresh", { release_ids: ids });
});

// ---------------------------------------------------------------- Japanese pressings
const JP_STATUS = {
  available: "",
  not_scanned: "Not checked yet.",
  already_wanted: "A Japanese pressing is already on your wantlist.",
  own_japanese: "You already own a Japanese pressing.",
  none_exist: "No Japanese vinyl pressing on Discogs.",
};
state.jpChoice = {};

async function loadJapan() {
  const data = await run(() => api("/api/japan"));
  if (!data) return;
  state.japan = data;
  renderJapan();
}

function renderJapan() {
  const d = state.japan;
  const avail = d.items.filter((g) => g.status === "available");
  $("#n-japan").textContent = avail.length || "";
  if (!d.synced_at) {
    $("#jp-summary").textContent = "";
    $("#jp-list").innerHTML = `<div class="empty">Click <b>Sync Discogs</b> first to load your wantlist.</div>`;
    return;
  }
  const scanned = d.items.filter((g) => g.status !== "not_scanned").length;
  $("#jp-summary").textContent =
    `${scanned} of ${d.items.length} wantlist albums checked · ${avail.length} with a Japanese pressing you don't have` +
    (d.no_master ? ` · ${d.no_master} wantlist item${d.no_master === 1 ? "" : "s"} not linked to an album on Discogs, so ${d.no_master === 1 ? "it" : "they"} can't be checked` : "");
  $("#btn-jp-scan").textContent = d.to_scan ? `Scan wantlist (${d.to_scan} to check)` : "Scan wantlist";
  $("#btn-jp-scan").disabled = !d.to_scan;
  const q = $("#j-search").value.trim().toLowerCase();
  const items = d.items.filter((g) =>
    ($("#j-filter").value === "all" || g.status === "available") &&
    (!q || `${g.artist} ${g.title}`.toLowerCase().includes(q)));
  $("#jp-list").innerHTML = items.length ? "" : `<div class="empty">${
    scanned ? "Nothing to show with this filter." : "Click <b>Scan wantlist</b> to look for Japanese pressings."}</div>`;
  for (const g of items) $("#jp-list").appendChild(japanCard(g));
}

function japanCard(g) {
  const el = document.createElement("article");
  el.className = "cand jp";
  const job = state.status?.jobs?.japan;
  const queued = job?.running && (job.current === g.master_id || job.queue.includes(g.master_id));
  const wants = g.wants.map((w) => `<li>${esc(w.format || "")}${w.year ? ` · ${w.year}` : ""}
      ${w.is_japanese ? `<span class="badge wanted">Japanese</span>` : ""}${w.priority ? ` <span class="badge love">Priority</span>` : ""}
      · <a href="https://www.discogs.com/release/${w.release_id}" target="_blank" rel="noopener">release</a></li>`).join("");
  el.innerHTML = `
    <img class="cover" alt="" ${g.thumb ? `src="${esc(g.thumb)}"` : ""}>
    <div class="info">
      <div class="title"><b>${esc(g.artist)}</b> – ${esc(g.title)}</div>
      <div class="muted">On your wantlist:</div>
      <ul class="reasons">${wants}</ul>
      <div class="actions"><button class="link btn-rescan">${g.status === "not_scanned" ? "Check now" : "Check again"}</button>
        <a href="https://www.discogs.com/master/${g.master_id}" target="_blank" rel="noopener">All versions</a></div>
    </div>
    <div class="discogs"></div>`;
  $(".btn-rescan", el).addEventListener("click", () => startJob("/api/japan/scan", { master_ids: [g.master_id], force: true }));
  const box = $(".discogs", el);
  if (queued) {
    box.innerHTML = job.current === g.master_id ? `<div><span class="spin"></span>Checking Discogs…</div>` : `<div class="queued">In the queue</div>`;
    return el;
  }
  if (g.status !== "available") {
    box.innerHTML = `<div class="muted">${JP_STATUS[g.status]}</div>` +
      (g.japanese.length ? `<div class="muted">${g.japanese.length} Japanese pressing${g.japanese.length === 1 ? "" : "s"} on Discogs.</div>` : "");
    return el;
  }
  renderJapanChoice(box, g);
  return el;
}

function renderJapanChoice(box, g) {
  const chosenId = state.jpChoice[g.master_id] || g.suggested;
  const v = g.japanese.find((x) => x.release_id === chosenId) || g.japanese[0];
  const price = (x) => x.price_checked == null ? "price not checked"
    : x.num_for_sale ? `${money(x.lowest, x.currency)}, ${x.num_for_sale} for sale` : "none for sale";
  const replaceable = g.wants.filter((w) => !w.is_japanese);
  box.innerHTML = `
    <div class="muted">${g.japanese.length} Japanese vinyl pressing${g.japanese.length === 1 ? "" : "s"}</div>
    <select class="ver">${g.japanese.map((x) => `<option value="${x.release_id}" ${x === v ? "selected" : ""}>${esc(
      `${x.year || "????"} · ${x.label} ${x.catno} · ${x.format} — ${price(x)}${x.release_id === g.suggested ? " ★" : ""}`)}</option>`).join("")}</select>
    <div><b>${esc(v.format)}</b>${v.special.length ? ` <span class="badge love">${esc(v.special.join(", "))}</span>` : ""}</div>
    <div class="muted">${esc([v.label, v.catno, v.year].filter(Boolean).join(" · "))}</div>
    <div>${v.price_checked == null ? `<button class="link btn-price">Check price</button>`
      : v.num_for_sale ? `<span class="price">${money(v.lowest, v.currency)}</span> lowest · ${v.num_for_sale} for sale` : "None for sale right now"}</div>
    <div class="links">
      <a href="${v.url}" target="_blank" rel="noopener">Release</a>
      <a href="${v.sell_url}" target="_blank" rel="noopener">Buy</a>
      <a href="${v.history_url}" target="_blank" rel="noopener">Sales history</a>
    </div>
    <div class="jp-actions">
      <button class="btn-add">Add to wantlist</button>
      ${replaceable.length ? `<button class="secondary btn-replace">Replace ${replaceable.length === 1 ? "current want" : `${replaceable.length} current wants`}</button>` : ""}
    </div>`;
  $(".ver", box).addEventListener("change", (e) => {
    state.jpChoice[g.master_id] = Number(e.target.value);
    renderJapanChoice(box, g);
  });
  $(".btn-price", box)?.addEventListener("click", () => startJob("/api/market/refresh", { release_ids: [v.release_id] }));
  const label = `${g.artist} – ${g.title} (${v.year || "?"} Japanese ${v.format})`;
  $(".btn-add", box).addEventListener("click", () => japanAdd(v.release_id, [], `Add ${label} to your Discogs wantlist?`));
  $(".btn-replace", box)?.addEventListener("click", () => japanAdd(v.release_id, replaceable.map((w) => w.release_id),
    `Add ${label} to your Discogs wantlist and remove:\n${replaceable.map((w) => `• ${w.format}${w.year ? `, ${w.year}` : ""}`).join("\n")}` +
    (replaceable.some((w) => w.priority) ? "\n\nIts place on your priority list moves to the Japanese pressing." : "")));
}

function japanAdd(releaseId, replace, question) {
  if (!confirm(question)) return;
  run(async () => {
    const r = await api("/api/japan/add", { release_id: releaseId, replace });
    toast(r.ok ? (replace.length ? "Japanese pressing added; the old want was removed." : "Japanese pressing added to your wantlist.")
      : `Added, but couldn't remove: ${r.errors.join("; ")}`, 6000);
    loadJapan();
    refreshStatus();
  });
}

$("#j-filter").addEventListener("change", renderJapan);
$("#j-search").addEventListener("input", renderJapan);
$("#btn-jp-scan").addEventListener("click", () => startJob("/api/japan/scan", {}));
$("#btn-jp-rescan").addEventListener("click", () => {
  if (confirm("Check every wantlist album again? This can take a while for a big wantlist.")) startJob("/api/japan/scan", { force: true });
});

// ---------------------------------------------------------------- merges
async function loadMerges() {
  const d = await run(() => api("/api/merges"));
  if (!d) return;
  const block = (kind, items, nameKey) =>
    items.length
      ? items.map((m) => `<div class="merge"><div class="muted">${esc(m.artist || m.artist_n)} · ${m.plays} plays</div>
          ${m.variants.map((v) => `<div class="v"><span>${esc(v.name)} <span class="muted">(${v.plays})</span></span>
            <button class="link" data-sep="${kind}" data-artist="${esc(m.artist_n)}" data-raw="${esc(v.name)}">Separate</button></div>`).join("")}</div>`).join("")
      : `<div class="empty">Nothing merged yet.</div>`;
  $("#merge-albums").innerHTML = block("album", d.albums);
  $("#merge-tracks").innerHTML = block("track", d.tracks);
  $("#merge-overrides").innerHTML = d.overrides.length
    ? d.overrides.map((o) => `<div class="merge v"><span>${esc(o.kind)}: <b>${esc(o.raw_n)}</b> (${esc(o.artist_n)}) kept separate</span>
        <button class="link" data-undo="${esc(o.kind)}" data-artist="${esc(o.artist_n)}" data-raw="${esc(o.raw_n)}">Undo</button></div>`).join("")
    : `<div class="muted">None.</div>`;
}
document.addEventListener("click", (e) => {
  const sep = e.target.closest("[data-sep]");
  const undo = e.target.closest("[data-undo]");
  const el = sep || undo;
  if (!el) return;
  run(async () => {
    await api("/api/overrides", {
      kind: el.dataset.sep || el.dataset.undo,
      artist_n: el.dataset.artist,
      raw_name: el.dataset.raw,
      target: sep ? "__separate__" : null,
    });
    toast(sep ? "Kept separate. Candidates are recalculated." : "Correction removed.");
    loadMerges();
  });
});

// ---------------------------------------------------------------- settings
async function loadSettings() {
  const s = await run(() => api("/api/settings"));
  if (!s) return;
  const f = $("#settings-form");
  for (const [k, v] of Object.entries(s)) {
    const input = f.elements[k];
    if (!input) continue;
    if (input.type === "checkbox") input.checked = v;
    else input.value = v;
  }
}
$("#settings-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const f = e.target;
  const body = {};
  for (const el of f.elements) {
    if (!el.name) continue;
    body[el.name] = el.type === "checkbox" ? el.checked : el.value;
  }
  run(async () => {
    await api("/api/settings", body);
    toast("Rules saved.");
    if (state.status?.scrobbles) api("/api/sync/tracklists", {}).then(poll).catch(() => {});
  });
});
$("#btn-reset").addEventListener("click", () =>
  run(async () => {
    const defaults = {
      window_years: 10, window_start: "", window_end: "", track_min_plays: 60, track_min_months: 6, track_rule_alone: true,
      album_min_track_pct: 50, album_min_track_plays: 10, album_min_months: 3, album_min_tracks: 5,
      forgotten_peak_years_ago: 3, forgotten_recent_max: 5, love_track_pct: 80, love_track_plays: 10,
      love_total_plays: 150, include_compilations: false, priority_max: 5,
    };
    await api("/api/settings", defaults);
    loadSettings();
    toast("Rules reset to defaults.");
  })
);

// ---------------------------------------------------------------- setup
async function loadSetup() {
  const s = await refreshStatus();
  const c = s.credentials;
  const f = $("#creds-form");
  f.elements.lastfm_user.value = c.lastfm_user;
  f.elements.discogs_user.value = c.discogs_user;
  f.elements.currency.value = c.currency || "SEK";
  f.elements.lastfm_api_key.placeholder = c.has_lastfm_key ? "saved (leave blank to keep)" : "";
  f.elements.discogs_token.placeholder = c.has_discogs_token ? "saved (leave blank to keep)" : "";
  $("#setup-status").innerHTML = `<p class="muted">Last.fm: ${c.has_lastfm_key && c.lastfm_user ? "ready" : "not set up"} ·
    Discogs: ${c.has_discogs_token && c.discogs_user ? "ready" : "not set up"} ·
    History: ${s.scrobbles.toLocaleString()} plays${s.first ? ` (${s.first} → ${s.last})` : ""}${s.scrobbles && !s.history_complete ? ", still downloading older plays" : ""}</p>`;
}
$("#creds-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const f = e.target;
  const body = Object.fromEntries([...f.elements].filter((el) => el.name).map((el) => [el.name, el.value]));
  run(async () => {
    await api("/api/credentials", body);
    f.elements.lastfm_api_key.value = "";
    f.elements.discogs_token.value = "";
    toast("Saved. Now click Sync Last.fm (and Sync Discogs).");
    loadSetup();
  });
});

// ---------------------------------------------------------------- boot
(async () => {
  const s = await run(refreshStatus);
  if (s && !s.credentials.has_lastfm_key && !s.scrobbles) showTab("setup");
  else showTab("candidates");
  if (s && Object.values(s.jobs).some((j) => j.running)) poll();
})();
