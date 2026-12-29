const REFRESH = (parseInt(document.body.dataset.refresh, 10) || 15) * 1000;
let DATA = null, filter = "all", tagFilter = "", sortKey = "id", sortDesc = false, query = "";
const expanded = new Set();
const HIST = {};

const gb = b => (b / 1073741824).toFixed(1);
const pct = (a, b) => b ? Math.min(100, Math.round(a / b * 100)) : 0;
const cls = p => p >= 90 ? "bad" : p >= 75 ? "warn" : "";
function esc(t) { const e = document.createElement("div"); e.textContent = t == null ? "" : t; return e.innerHTML; }
function ipNum(ip) { return ip ? ip.split(".").reduce((a, o) => a * 256 + (parseInt(o, 10) || 0), 0) : -1; }
function uptime(s) {
  if (!s) return "-";
  const d = Math.floor(s / 86400), h = Math.floor(s % 86400 / 3600), m = Math.floor(s % 3600 / 60);
  return d ? d + "d " + h + "h" : h ? h + "h " + m + "m" : m + "m";
}
function age(hours) { return hours < 48 ? Math.round(hours) + "h" : Math.round(hours / 24) + "d"; }
function meter(label, text, p) {
  return '<div class="meter"><div class="lab"><span>' + label + '</span><b>' + text + '</b></div><div class="bar"><span class="' + cls(p) + '" style="width:' + p + '%"></span></div></div>';
}
function mini(p) { return '<div class="mini"><div class="bar"><span class="' + cls(p) + '" style="width:' + p + '%"></span></div><em>' + p + '%</em></div>'; }
function toast(msg) {
  const t = document.getElementById("toast"); t.textContent = msg; t.style.display = "block";
  setTimeout(() => t.style.display = "none", 4000);
}

function spark(points) {
  if (!points || points.length < 2) return '<div class="up">No history yet (one sample is collected every minute)</div>';
  const W = 200, H = 44, t0 = points[0].t, t1 = points[points.length - 1].t || t0 + 1;
  const x = p => ((p.t - t0) / Math.max(1, t1 - t0) * W).toFixed(1);
  const y = v => (H - 2 - Math.min(100, v) / 100 * (H - 4)).toFixed(1);
  const line = (key, color) => '<polyline fill="none" stroke="' + color + '" stroke-width="1.6" points="' + points.map(p => x(p) + "," + y(p[key])).join(" ") + '"/>';
  return '<svg viewBox="0 0 ' + W + ' ' + H + '" preserveAspectRatio="none">' + line("mem", "var(--violet)") + line("cpu", "var(--accent)") + '</svg>' +
         '<div class="legend"><span><i style="background:var(--accent)"></i>CPU</span><span><i style="background:var(--violet)"></i>RAM (24 h)</span></div>';
}
async function loadHist(kind, name) {
  try {
    const r = await fetch("/api/history?kind=" + kind + "&name=" + encodeURIComponent(name) + "&hours=24");
    const d = await r.json();
    HIST[kind + ":" + name] = d.points || [];
  } catch (e) {}
}
async function refreshHist() {
  if (!DATA) return;
  await Promise.all(DATA.nodes.map(n => loadHist("node", n.name)).concat((DATA.hosts || []).map(h => loadHist("host", h.id))).concat([...expanded].map(id => loadHist("guest", id))));
  renderNodes(DATA); renderHosts(DATA); renderGuests(DATA);
}

function renderTiles(d) {
  const nOn = d.nodes.filter(n => n.online).length, gOn = d.guests.filter(g => g.running).length;
  const cpu = d.nodes.length ? (d.nodes.reduce((a, n) => a + n.cpu, 0) / d.nodes.length).toFixed(1) : "0";
  const mu = d.nodes.reduce((a, n) => a + n.mem_used, 0), mt = d.nodes.reduce((a, n) => a + n.mem_total, 0);
  const tile = (k, v, s) => '<div class="tile"><div class="k">' + k + '</div><div class="v">' + v + (s ? ' <small>' + s + '</small>' : '') + '</div></div>';
  let html = tile("Nodes online", nOn, "/ " + d.nodes.length) + tile("Running", gOn, "/ " + d.guests.length) +
             tile("Avg. CPU", cpu + "%", "") + tile("Total RAM", gb(mu), "/ " + gb(mt) + " GB");
  if (d.hosts && d.hosts.length) html += tile("Machines online", d.hosts.filter(h => h.online).length, "/ " + d.hosts.length);
  if (d.backups_available) {
    const old = d.guests.filter(g => !g.backup || (d.now - g.backup.last) / 3600 > d.backup_hours).length;
    html += tile("Outdated backups", '<span class="' + (old ? "warn-t" : "ok-t") + '">' + old + '</span>', "/ " + d.guests.length);
  }
  document.getElementById("tiles").innerHTML = html;
}

let appQuery = "", editing = false;
function bkBadge(d, gid) {
  if (!gid || !d.backups_available) return "";
  const g = d.guests.find(x => x.id === gid);
  if (!g) return "";
  if (!g.backup) return '<span class="bk bad">no backup</span>';
  const h = (d.now - g.backup.last) / 3600;
  return '<span class="bk ' + (h > d.backup_hours ? "warn" : "") + '" title="Last backup">backup ' + age(h) + '</span>';
}

const ACTION_NAMES = { start: "Start", reboot: "Restart", shutdown: "Shut down" };
function canControl(d, gid) {
  return !!gid && (d.actions || []).length > 0 && !(d.protected || []).includes(gid) && d.guests.some(g => g.id === gid);
}
function sharedApps(d, gid) { return (d.apps || []).flatMap(g => g.items).filter(i => i.guest === gid).map(i => i.name); }
async function runAction(act, id, name) {
  const apps = sharedApps(DATA, id);
  const also = apps.length > 1 ? "\nThis affects: " + apps.join(", ") : "";
  if (!confirm(ACTION_NAMES[act] + " " + name + " (" + id + ")?" + also)) return;
  try {
    const r = await fetch("/api/action", { method: "POST", headers: { "Content-Type": "application/json", "X-Labdash": "1" }, body: JSON.stringify({ id: id, action: act }) });
    const d = await r.json();
    toast(d.ok ? "Action sent" : "Failed: " + (d.error || r.status));
    setTimeout(load, 3000);
  } catch (err) { toast("Request failed"); }
}
function allApps(d) { return (d.apps || []).flatMap(g => g.items); }
function muteKeys(i) { return ["app:" + i.id].concat(i.guest ? ["guest:" + i.guest] : []); }
function isMuted(d, i) { const m = (d.alert_settings || {}).mutes || {}; return muteKeys(i).some(k => k in m); }
function muteLabel(key) {
  if (key.startsWith("app:")) { const a = allApps(DATA).find(i => "app:" + i.id === key); return a ? a.name : key.slice(4); }
  if (key.startsWith("guest:")) { const g = DATA.guests.find(x => "guest:" + x.id === key); return (g ? g.name : "guest") + " (" + key.slice(6) + ")"; }
  return key.slice(4);
}
function openMenu(button, itemId) {
  const i = allApps(DATA).find(x => x.id === itemId), m = document.getElementById("menu");
  if (!i) return;
  const mutes = DATA.alert_settings.mutes, btn = (attrs, text) => '<button class="btn" ' + attrs + '>' + text + '</button>';
  let html = '<div class="note" style="margin:0">' + esc(i.name) + (i.guest ? " (" + i.guest + ")" : "") + "</div>";
  if (canControl(DATA, i.guest)) {
    const g = DATA.guests.find(x => x.id === i.guest);
    html += DATA.actions.filter(a => a === "start" ? !g.running : g.running).map(a => btn('data-act="' + a + '" data-id="' + g.id + '" data-name="' + esc(g.name) + '"', ACTION_NAMES[a])).join("");
  }
  html += btn('data-history="' + esc(i.id) + '" data-name="' + esc(i.name) + '"', "Uptime and response");
  const active = muteKeys(i).filter(k => k in mutes);
  if (active.length) html += active.map(k => btn('data-unmute="' + esc(k) + '"', k.startsWith("guest:") ? "End maintenance" : "Unmute app")).join("");
  else {
    html += btn('data-mute="app:' + esc(i.id) + '" data-min="60"', "Mute 1 hour") + btn('data-mute="app:' + esc(i.id) + '" data-min="480"', "Mute 8 hours");
    if (i.guest) html += btn('data-mute="guest:' + i.guest + '" data-min="0"', "Maintenance mode CT");
  }
  m.innerHTML = html;
  m.classList.add("on");
  const r = button.getBoundingClientRect();
  m.style.top = (r.bottom + window.scrollY + 4) + "px";
  m.style.left = Math.max(8, Math.min(r.right + window.scrollX - m.offsetWidth, document.documentElement.clientWidth - m.offsetWidth - 8)) + "px";
}
let settingsDirty = false;
function renderSettings(d) {
  const s = d.alert_settings; if (!s) return;
  if (!settingsDirty) { sQs.value = s.quiet_start; sQe.value = s.quiet_end; sSum.value = s.summary_time; sBundle.checked = s.bundle; }
  const keys = Object.keys(s.mutes);
  document.getElementById("mutewrap").style.display = keys.length ? "block" : "none";
  document.getElementById("mutes").innerHTML = keys.map(k => '<div class="event"><span>&#128277;</span><div><b>' + esc(muteLabel(k)) + '</b><div class="msg">' +
    (k.startsWith("guest:") ? "Maintenance" : "App") + (s.mutes[k] ? " until " + new Date(s.mutes[k] * 1000).toLocaleString() : ", until switched off") +
    '</div></div><button class="btn when" data-unmute="' + esc(k) + '">Unmute</button></div>').join("");
}
async function setAlerts(body, message) {
  try { await post("/api/alert-settings", body); settingsDirty = false; if (message) toast(message); await load(); } catch (err) { toast(err.message); }
}
let TL = [], TLFILTER = "all";
function renderEvents(list) {
  const shown = list.filter(e => TLFILTER === "all" || (TLFILTER === "alert" ? e.kind === "alert" : e.kind !== "alert"));
  const dayName = t => new Date(t * 1000).toLocaleDateString([], { weekday: "long", day: "numeric", month: "long" });
  let last = "";
  document.getElementById("events").innerHTML = shown.map(e => {
    const day = dayName(e.t), head = day !== last ? '<h3 class="tlday">' + esc(day) + "</h3>" : "";
    last = day;
    const tag = e.kind === "action" ? "action" : e.kind === "system" ? "system" : "";
    return head + '<div class="event"><span class="dot ' + (e.level === "ok" ? "ok" : e.level === "bad" ? "" : e.level === "warn" ? "warn" : "info") + '"></span><div><b>' +
      esc(e.title) + "</b>" + (tag ? ' <span class="note">' + tag + "</span>" : "") + '<div class="msg">' + esc(e.text) + '</div></div><span class="when">' + new Date(e.t * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) + "</span></div>";
  }).join("") || '<div class="empty">Nothing yet.</div>';
}
async function loadEvents() {
  try { TL = (await (await fetch("/api/timeline")).json()).items || []; renderEvents(TL); } catch (e) {}
}
document.getElementById("tlchips").addEventListener("click", e => {
  const b = e.target.closest("[data-tl]"); if (!b) return;
  TLFILTER = b.dataset.tl;
  document.querySelectorAll("#tlchips .chip").forEach(c => c.classList.toggle("on", c === b));
  renderEvents(TL);
});
function duration(s) { return s == null ? "running" : s < 90 ? s + " s" : Math.round(s / 60) + " min"; }
function renderBackups(b) {
  const when = t => new Date(t * 1000).toLocaleString();
  box("adv", b.advice.map(a => '<div class="r"><span>' + esc(a) + '</span></div>'));
  box("jobs", (b.jobs || []).map(j => '<div class="r"><span>' + esc(j.id || "job") + ' <span class="note">' + esc(j.schedule) + ' to ' + esc(j.storage) + (j.enabled ? "" : " (disabled)") + '</span></span><span>' + j.guests + ' guests' +
    (j.late.length ? ' · <b class="warn-t">no recent archive: ' + j.late.map(esc).join(", ") + '</b>' : ' · <b class="ok-t">all have a recent archive</b>') + '</span></div>'));
  box("bg", b.rows.map(r => { const h = r.latest ? (b.now - r.latest) / 3600 : null; return '<div class="r"><span>' + esc(r.name) + ' <span class="note">' + r.id + (r.running ? "" : r.expected_stopped ? " off on purpose" : " stopped") + (r.jobs && !r.jobs.length ? ' <b class="warn-t">no job</b>' : "") + '</span></span><span>' +
    (h == null ? '<b class="bad-t">no backup</b>' : '<b class="' + (h > (DATA ? DATA.backup_hours : 48) ? "warn-t" : "ok-t") + '">' + age(h) + ' ago</b> · ' + r.count + 'x · ' + size(r.size) + (r.change != null && Math.abs(r.change) >= 1e8 ? ' <span class="note">latest ' + size(r.last_size) + ', ' + (r.change > 0 ? '+' : '−') + size(Math.abs(r.change)) + '</span>' : '') + ' · ' + esc(r.storages.join(", ")) + (b.offsite_on && r.count ? (r.offsite ? ' · <span class="ok-t">offsite ' + age((b.now - r.offsite) / 3600) + ' old</span>' : ' · <b class="warn-t">no offsite copy</b>') : "")) +
    (b.backup_now ? ' <button class="btn" data-backup="' + r.id + '" data-name="' + esc(r.name) + '">Back up now</button>' : "") + '</span></div>'; }));
  box("run", b.runs.map(r => '<div class="r"><span>' + (r.guest ? "Guest " + r.guest : "Scheduled job") + ' <span class="note">' + esc(r.node) + '</span></span><span>' + when(r.start) + ' · ' + duration(r.seconds) + ' · <b class="' + (r.status === "OK" ? "ok-t" : r.status === "running" ? "" : "bad-t") + '">' + esc(r.status.slice(0, 60)) + '</b></span></div>'));
  const totals = b.totals.map(t => '<div class="r note">' + esc(t.storage + " on " + t.node) + ': ' + t.count + (t.count === 1 ? ' archive, ' : ' archives, ') + size(t.size) + '</div>');
  box("big", b.largest.map(i => '<div class="r"><span>' + esc(i.name) + ' <span class="note">' + i.guest + '</span></span><span>' + size(i.size) + ' · ' + esc(i.storage) + ' · ' + when(i.time) + '</span></div>').concat(totals));
  box("copy", b.copies.map(c => '<div class="r"><span>' + esc(c.name) + '</span><span><b class="' + (c.copied >= c.files ? "ok-t" : "warn-t") + '">' + c.copied + ' of ' + c.files + ' files copied</b> · source ' + size(c.bytes) + '</span></div>')
    .concat(b.copies.length ? ['<div class="r note">Checked ' + when(b.copies_ts) + '</div>'] : []));
  box("test", b.restore_days ? ['<div class="r"><span>' + (b.restore_tested ? "Last restore test: " + when(b.restore_tested) : "No restore test recorded yet") + ' <span class="note">reminder after ' + b.restore_days + ' days</span></span><button class="btn" data-tested="1">I tested a restore today</button></div>'] : []);
}
async function loadBackups() {
  try { renderBackups(await (await fetch("/api/backups")).json()); } catch (e) {}
}
const DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
let CONTROL = null, JOB = null;
function renderControl(c) {
  CONTROL = c;
  const name = id => (c.guests.find(g => g.id === id) || { name: "guest " + id }).name;
  const notes = [];
  if (!c.actions) notes.push('<div class="r note">Actions are disabled in the configuration.</div>');
  else if (!c.helper) notes.push('<div class="r note">Logs, service restarts and updates need the host helper (see README).</div>');
  box("cnote", notes);
  box("cg", c.helper ? c.guests.filter(g => g.type !== "VM" && g.running).map(g => '<div class="r"><span>' + esc(g.name) + ' <span class="note">' + g.id + (g.protected ? " protected" : "") + '</span></span><span>' +
    (g.updates ? '<b class="warn-t">' + g.updates + ' updates</b> ' : "") + '<button class="btn" data-op="units" data-id="' + g.id + '">Services</button>' +
    (g.protected ? "" : ' <button class="btn" data-op="update" data-id="' + g.id + '">Update</button>') + ' <button class="btn" data-op="job" data-id="' + g.id + '">Last update</button></span></div>') : []);
  box("wk", c.wake.map(n => '<div class="r"><span>' + esc(n) + '</span><button class="btn" data-wake="' + esc(n) + '">Wake</button></div>'));
  const form = document.getElementById("schform"), free = c.guests.filter(g => !g.protected);
  document.getElementById("schwrap").style.display = c.reboot ? "" : "none";
  if (!form.contains(document.activeElement)) { const keep = form.guest.value; form.guest.innerHTML = free.map(g => '<option value="' + g.id + '">' + esc(g.name) + '</option>').join(""); if (keep) form.guest.value = keep; }
  document.getElementById("sch").innerHTML = c.schedules.map(s => '<div class="r"><span>' + esc(name(s.guest)) + ' <span class="note">' + (s.day < 0 ? "every day" : DAYS[s.day]) + ' at ' + esc(s.time) + '</span></span><button class="btn" data-unschedule="' + s.id + '">Remove</button></div>').join("");
  box("log", c.log.map(a => '<div class="r"><span>' + esc(a.action) + ' <span class="note">' + esc(a.target) + '</span></span><span class="note">' + new Date(a.ts * 1000).toLocaleString() + ' · ' + esc(a.source) + ' · <b class="' + (a.ok ? "ok-t" : "bad-t") + '">' + (a.ok ? "ok" : "failed") + '</b>' + (a.detail ? " · " + esc(a.detail) : "") + '</span></div>'));
}
async function loadMaintenance() {
  try { renderMaintenance(await (await fetch("/api/maintenance")).json()); } catch (e) {}
}
async function configCall(body) {
  await post("/api/config", body); delete document.getElementById("cfgtext").dataset.touched;
  toast("Saved, restarting..."); setTimeout(() => location.reload(), 6000);
}
async function loadControl() {
  loadMaintenance();
  try { renderControl(await (await fetch("/api/control")).json()); if (JOB) await showJob(JOB); } catch (e) {}
}
function showOutput(title, text) {
  document.getElementById("outwrap").style.display = ""; document.getElementById("outtitle").textContent = title;
  const out = document.getElementById("out"); out.textContent = text || "(empty)"; out.scrollTop = out.scrollHeight;
}
async function helperCall(body) {
  const r = await fetch("/api/helper", { method: "POST", headers: { "Content-Type": "application/json", "X-Labdash": "1" }, body: JSON.stringify(body) });
  const j = await r.json(); if (!r.ok) throw new Error(j.error || r.status); return j;
}
async function showJob(id) {
  const j = await helperCall({ op: "job", id: id });
  showOutput("Update of " + id + ": " + j.state, j.log);
  JOB = j.state === "running" ? id : null;
}
let NEWKEY = "";
function renderMedia(m) {
  const day = t => t ? new Date(t * 1000).toLocaleDateString() : "never";
  const row = (a, b) => '<div class="r"><span>' + a + '</span><span>' + b + '</span></div>';
  const more = (list, n, make) => list.slice(0, n).map(make).concat(list.length > n ? ['<div class="r note">and ' + (list.length - n) + ' more</div>'] : []);
  const notes = m.errors.map(e => '<div class="r"><b class="warn-t">' + esc(e) + '</b></div>');
  if (!m.sources.length) notes.push('<div class="r note">Add a jellyfin, seerr or sonarr widget to fill this tab.</div>');
  box("mnote", notes);
  box("play", m.now ? (m.now.length ? m.now.map(p => row(esc(p.title) + ' <span class="note">' + esc(p.user + " on " + p.device) + (p.transcoding ? " · transcoding" : "") + (p.paused ? " · paused" : "") + '</span>', '<span class="bar"><i style="width:' + p.pct + '%"></i></span> ' + p.pct + '%')) : ['<div class="r note">Nothing is playing.</div>']) : []);
  box("req", m.requests ? (m.requests.length ? m.requests.map(r => row(esc(r.title) + ' <span class="note">' + (r.kind === "tv" ? "series" : "film") + (r.by ? " · " + esc(r.by) : "") + ' · ' + day(r.when) + '</span>',
    m.can_approve ? '<button class="btn" data-op="approve" data-id="' + esc(r.id) + '" data-title="' + esc(r.title) + '">Approve</button> <button class="btn" data-op="decline" data-id="' + esc(r.id) + '" data-title="' + esc(r.title) + '">Decline</button>' : "")) : ['<div class="r note">No requests waiting.</div>']) : []);
  const key = JSON.stringify(m.recent || []);
  document.getElementById("newwrap").style.display = (m.recent || []).length ? "" : "none";
  if (key !== NEWKEY) { NEWKEY = key; document.getElementById("new").innerHTML = (m.recent || []).map(i => '<figure><img loading="lazy" alt="" src="/api/poster/' + encodeURIComponent(i.image) + '">' + esc(i.title) + '<div class="note">' + day(i.added) + '</div></figure>').join(""); }
  box("up", (m.upcoming || []).map(e => row(esc(e.title) + ' <span class="note">' + esc(e.name) + '</span>', new Date(e.when * 1000).toLocaleString([], { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) + (e.have ? ' · <b class="ok-t">downloaded</b>' : ""))));
  const lib = m.library;
  if (lib) {
    const total = lib.unwatched.reduce((n, f) => n + f.size, 0);
    document.getElementById("unwtitle").textContent = "Not watched in " + m.unwatched_days + " days (" + lib.unwatched.length + " of " + lib.films + " films, " + size(total) + ")";
    document.getElementById("substitle").textContent = "Missing subtitles (" + lib.subtitles.length + " of " + lib.films + " films)";
  }
  box("unw", lib ? more(lib.unwatched, 15, f => row(esc(f.title), size(f.size) + ' <span class="note">added ' + day(f.added) + ' · played ' + day(f.last) + '</span>')) : []);
  box("dup", lib ? (lib.duplicates.length ? lib.duplicates.map(d => row(esc(d.title), '<span class="note">' + d.versions.map(v => esc(v.path.split("/").pop()) + " (" + size(v.size) + ")").join("<br>") + '</span>')) : ['<div class="r note">No duplicates found.</div>']) : []);
  box("subs", lib ? more(lib.subtitles, 20, f => row(esc(f.title), '<b class="warn-t">' + esc(f.missing.join(", ")) + '</b>')) : []);
}
async function loadMedia() {
  try { renderMedia(await (await fetch("/api/media")).json()); } catch (e) {}
}
const NOICON = new Set();
let DRAG = null;
document.addEventListener("error", e => { const t = e.target; if (t.dataset && t.dataset.icon) { NOICON.add(t.dataset.icon); t.remove(); } }, true);

// --- order of tiles and widgets
function groupIds(tile) { return [...tile.parentElement.querySelectorAll("[data-tile]")].map(t => t.dataset.tile); }
async function saveOrder(ids) {
  try { await post("/api/apps", { op: "order", ids: ids }); DRAG = null; await load(); } catch (err) { toast(err.message); }
}
function moved(ids, id, to) { const out = ids.filter(x => x !== id); out.splice(Math.max(0, Math.min(to, out.length)), 0, id); return out; }
async function saveWidgets(change) {
  const prefs = DATA.widget_prefs, shown = [...document.querySelectorAll("#widgets [data-wname][data-wmove='1']")].map(b => b.dataset.wname);
  const next = { order: shown, hidden: prefs.hidden.slice() };
  change(next);
  try { await post("/api/apps", { op: "widgets", order: next.order, hidden: next.hidden }); DATA.widget_prefs = next; renderWidgets(DATA); } catch (err) { toast(err.message); }
}

// --- search everything
let HITS = [], SEL = 0;
function findHits(q) {
  const list = [], d = DATA || {};
  const click = id => () => { const b = document.getElementById(id); if (b) b.click(); };
  allApps(d).forEach(i => { if (i.link) list.push({ name: i.name, kind: "app", run: () => window.open(i.link, "_blank", "noopener") }); });
  (d.guests || []).forEach(g => list.push({ name: g.name + " (" + g.id + ")", kind: "container", kw: (g.ip || "") + " ct " + g.id, run: () => { goTab("server"); const box = document.getElementById("q"); box.value = g.name; box.dispatchEvent(new Event("input")); box.scrollIntoView(); } }));
  // every proxy route and machine from the map: type a domain or an IP address
  ((d.atlas && d.atlas.rows) || []).forEach(r => (r.routes || []).forEach(x => list.push({ name: x.domain, kind: "route", kw: r.name + " " + (r.ip || ""), run: () => window.open(x.url, "_blank", "noopener") })));
  ((d.atlas && d.atlas.rows) || []).filter(r => r.ip).forEach(r => list.push({ name: r.name + " " + r.ip, kind: "map", run: () => { goTab("map"); const m = document.getElementById("mapq"); m.value = r.ip; m.dispatchEvent(new Event("input")); } }));
  ((d.atlas && d.atlas.loose) || []).forEach(x => list.push({ name: x.domain, kind: "old route", kw: x.to, run: () => { goTab("map"); } }));
  (d.sites || []).forEach(s => list.push({ name: s.name, kind: "site", run: () => window.open(s.link || s.url, "_blank", "noopener") }));
  (d.widgets || []).forEach(w => list.push({ name: w.name, kind: "widget", run: () => { goTab("home"); const e = document.getElementById("widgets"); if (e) e.scrollIntoView(); } }));
  (d.heartbeats || []).forEach(h => list.push({ name: h.name, kind: "job", kw: "heartbeat cron back-up", run: () => { goTab("home"); const e = document.getElementById("beats"); if (e) e.scrollIntoView(); } }));
  (d.reminders || []).filter(r => !r.done).forEach(r => list.push({ name: r.text, kind: "reminder", run: () => { goTab("home"); const e = document.getElementById("rems"); if (e) e.scrollIntoView(); } }));
  list.push({ name: "Maintenance mode", kind: "action", kw: "onderhoud mute alerts", run: click("maintBtn") });
  list.push({ name: "Wall display", kind: "action", kw: "wandscherm tv", run: click("wallBtn") });
  list.push({ name: "Switch theme", kind: "action", kw: "dark light donker licht contrast", run: click("theme") });
  list.push({ name: "Open on your phone", kind: "action", kw: "qr telefoon", run: click("qrBtn") });
  list.push({ name: "Status board", kind: "page", run: () => { window.location = "/status"; } });
  document.querySelectorAll(".tab").forEach(t => list.push({ name: t.textContent, kind: "page", run: () => goTab(t.dataset.tab) }));
  const words = q.toLowerCase().split(/\s+/).filter(Boolean);
  return list.filter(h => words.every(w => (h.name + " " + h.kind + " " + (h.kw || "")).toLowerCase().includes(w))).slice(0, 12);
}
function drawHits() {
  document.getElementById("hits").innerHTML = HITS.map((h, n) => '<div class="hit' + (n === SEL ? " sel" : "") + '" data-hit="' + n + '"><span>' + esc(h.name) + '</span><span class="note">' + h.kind + '</span></div>').join("") || '<div class="note">Nothing found.</div>';
}
function openFind() { const f = document.getElementById("find"), q = document.getElementById("findq"); f.classList.add("on"); q.value = ""; SEL = 0; HITS = findHits(""); drawHits(); q.focus(); }
function closeOverlays() { document.querySelectorAll(".overlay").forEach(o => o.classList.remove("on")); }
function goTab(name) { history.replaceState(null, "", "#" + name); showTab(name); }
function pick(n) { const h = HITS[n]; if (!h) return; closeOverlays(); h.run(); }

// --- wall display
let WALL = false, LOCK = null, EVENTS = [];
function renderWall() {
  if (!WALL || !DATA) return;
  const apps = allApps(DATA).filter(i => i.ok != null), down = apps.filter(i => !i.ok);
  const card = (t, body) => '<div><h3>' + t + '</h3>' + body + '</div>';
  document.getElementById("wbig").innerHTML = card("Apps", '<b class="' + (down.length ? "bad-t" : "ok-t") + '">' + (apps.length - down.length) + " / " + apps.length + ' online</b>' + down.map(i => '<div class="bad-t">' + esc(i.name) + '</div>').join("")) +
    DATA.nodes.map(n => card(esc(n.name), n.online ? "CPU " + Math.round(n.cpu) + "%<br>RAM " + (n.mem_total ? Math.round(n.mem_used / n.mem_total * 100) : 0) + "%<br>Disk " + (n.disk_total ? Math.round(n.disk_used / n.disk_total * 100) : 0) + "%" + (DATA.temps[n.name] ? "<br>" + DATA.temps[n.name] + " &deg;C" : "") : '<b class="bad-t">offline</b>')).join("") +
    card("Latest events", EVENTS.slice(0, 5).map(e => '<div>' + esc(e.title) + ' <span class="note">' + new Date(e.t * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) + '</span></div>').join("") || "Nothing happened.");
}
function tickWall() {
  if (!WALL) return;
  const now = new Date();
  document.getElementById("wclock").textContent = now.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  document.getElementById("wdate").textContent = now.toLocaleDateString([], { weekday: "long", day: "numeric", month: "long" });
}
async function wallEvents() {
  if (!WALL) return;
  try { EVENTS = (await (await fetch("/api/events")).json()).events; renderWall(); } catch (e) {}
}
async function setWall(on) {
  WALL = on; document.getElementById("wall").classList.toggle("on", on);
  if (!on) { if (LOCK) LOCK.release().catch(() => {}); LOCK = null; if (location.search.includes("wall")) history.replaceState(null, "", "/"); return; }
  tickWall(); renderWall(); wallEvents();
  try { LOCK = await navigator.wakeLock.request("screen"); } catch (e) {}
}

// --- web push
function keyBytes(text) { const b = atob(text.replace(/-/g, "+").replace(/_/g, "/")); return Uint8Array.from(b, c => c.charCodeAt(0)); }
async function enablePush() {
  try {
    if (!("serviceWorker" in navigator) || !("PushManager" in window)) throw new Error("This browser cannot receive push. On iPhone: add to home screen first.");
    if (await Notification.requestPermission() !== "granted") throw new Error("Notifications were not allowed");
    const reg = await navigator.serviceWorker.register("/sw.js"); await navigator.serviceWorker.ready;
    const s = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: keyBytes(DATA.push) });
    await post("/api/push", { op: "subscribe", subscription: s.toJSON() }); await post("/api/push", { op: "test" }); toast("Notifications on for this device");
  } catch (err) { toast(err.message); }
}
let activeTab = "home";
function showTab(name) {
  activeTab = ["home", "server", "map", "media", "backups", "control", "alerts", "outside"].includes(name) ? name : "home";
  document.querySelectorAll(".tab").forEach(t => { const on = t.dataset.tab === activeTab; t.classList.toggle("on", on); t.setAttribute("aria-selected", on); });
  document.querySelectorAll(".pane").forEach(p => p.classList.toggle("on", p.id === "pane-" + activeTab));
  document.getElementById("menu").classList.remove("on");
  try { localStorage.setItem("tab", activeTab); } catch (e) {}
  if (activeTab === "alerts") { loadEvents(); loadLogins(); loadSecurity(); }
  if (activeTab === "backups") loadBackups(); if (activeTab === "media") loadMedia(); if (activeTab === "outside") loadOutside();
  if (activeTab === "control") { loadControl(); pollWindow(); loadConfigCard(); }
}
function linkOrText(i) { return i.url ? '<a href="' + esc(i.url) + '" target="_blank" rel="noopener noreferrer">' + esc(i.title) + "</a>" : esc(i.title); }
function renderOutside(o) {
  const rain = x => x == null ? "?" : x + " mm", t = x => x == null ? "?" : Math.round(x) + " °C", wx = [], sky = [], st = [], note = [];
  if (!o.enabled) note.push('<div class="r note">Add an <b>outside:</b> section with <b>enabled: true</b>, <b>place</b>, <b>lat</b> and <b>lon</b> to the configuration to fill this tab.</div>');
  if (o.weather_error) note.push('<div class="r"><b class="warn-t">Weather unavailable</b><span class="note">' + esc(o.weather_error) + "</span></div>");
  const w = o.weather;
  if (w) {
    const n = w.now || {};
    wx.push('<div class="r"><span>' + esc(o.place || "Now") + ' <span class="note">now</span></span><span><b>' + t(n.temp) + "</b> · feels like " + t(n.feels) + " · " + esc(n.text) + " · wind " + (n.wind == null ? "?" : Math.round(n.wind)) + " km/h</span></div>");
    if (w.rain_soon != null) wx.push('<div class="r"><span>Rain in the next 2 hours</span><span><b class="' + (w.rain_soon > 0 ? "warn-t" : "ok-t") + '">' + (w.rain_soon > 0 ? rain(w.rain_soon) : "dry") + "</b></span></div>");
    if (w.air) {
      const pol = Object.entries(w.air.pollen || {}).map(([k, v]) => esc(k) + " " + Math.round(v)).join(" · ");
      wx.push('<div class="r"><span>Air quality <span class="note">European index</span></span><span><b class="' + (w.air.aqi > 60 ? "warn-t" : "ok-t") + '">' + (w.air.aqi == null ? "?" : w.air.aqi) + "</b> · PM2.5 " + (w.air.pm25 == null ? "?" : w.air.pm25) + (pol ? " · pollen " + pol : "") + "</span></div>");
    }
    (w.days || []).forEach(d => wx.push('<div class="r"><span>' + new Date(d.date + "T12:00").toLocaleDateString(undefined, { weekday: "long", day: "numeric", month: "short" }) + ' <span class="note">' + esc(d.text) + "</span></span><span>" + t(d.min) + " to <b>" + t(d.max) + "</b> · rain " + rain(d.rain) + (d.uv >= 3 ? " · UV " + Math.round(d.uv) : "") + "</span></div>"));
    const d0 = (w.days || [])[0];
    if (d0 && d0.sunrise) sky.push('<div class="r"><span>Sun today</span><span>up ' + esc(d0.sunrise) + " · down " + esc(d0.sunset) + "</span></div>");
  }
  if (o.moon) sky.push('<div class="r"><span>Moon</span><span>' + esc(o.moon.name) + " · " + o.moon.lit + "% lit</span></div>");
  (o.holidays || []).forEach(h => sky.push('<div class="r"><span>' + esc(h.name) + ' <span class="note">' + esc(h.date) + "</span></span><span>" + (h.days === 0 ? "<b>today</b>" : h.days === 1 ? "tomorrow" : "in " + h.days + " days") + "</span></div>"));
  if (o.money && Object.keys(o.money).length) sky.push('<div class="r"><span>Exchange rates <span class="note">1 EUR</span></span><span>' + Object.entries(o.money).map(([k, v]) => esc(k) + " <b>" + v.toFixed(3) + "</b>").join(" · ") + "</span></div>");
  (o.status || []).forEach(s => st.push('<div class="r"><span>' + esc(s.name) + '</span><span><b class="' + (s.indicator === "none" ? "ok-t" : s.indicator === "unknown" ? "" : s.indicator === "minor" || s.indicator === "maintenance" ? "warn-t" : "bad-t") + '">' + (esc(s.text) || "unknown") + "</b>" + (s.error ? ' <span class="note">' + esc(s.error) + "</span>" : "") + "</span></div>"));
  const feed = list => (list || []).flatMap(f => [f.error ? '<div class="r"><span>' + esc(f.name) + '</span><span><b class="warn-t">unavailable</b> <span class="note">' + esc(f.error) + "</span></span></div>" : ""]
    .concat(f.items.map(i => '<div class="r"><span>' + linkOrText(i) + ' <span class="note">' + esc(f.name) + "</span></span><span class=\"note\">" + (i.ts ? new Date(i.ts * 1000).toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : "") + "</span></div>")));
  const when = ts => ts ? new Date(ts * 1000).toLocaleString(undefined, { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : "?";
  const warn = (o.warnings || []).map(w => '<div class="r"><span><b class="' + (w.severity === "Moderate" || w.severity === "Minor" ? "warn-t" : "bad-t") + '">' + esc(w.event) + '</b> <span class="note">' + esc(o.area) + '</span></span><span class="note">' + when(w.from) + " to " + when(w.until) + "</span></div>");
  const agenda = (o.agenda || []).map(a => '<div class="r"><span>' + esc(a.title) + ' <span class="note">' + esc(a.calendar) + "</span></span><span>" + (a.days === 0 ? "<b>today</b>" : a.days === 1 ? "<b>tomorrow</b>" : new Date(a.date + "T12:00").toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short" })) + (a.time ? " " + esc(a.time) : "") + "</span></div>")
    .concat((o.agenda_errors || []).map(n => '<div class="r"><span>' + esc(n) + '</span><span><b class="warn-t">unavailable</b></span></div>'));
  box("owarn", warn); box("oag", agenda); box("oinc", feed(o.incidents));
  box("onote", note); box("owx", wx); box("osky", sky); box("ost", st); box("onews", feed(o.news)); box("osec", feed(o.security));
}
async function loadOutside() {
  try { renderOutside(await (await fetch("/api/outside")).json()); } catch (e) {}
}

function renderApps(d) {
  const groups = d.apps || [];
  const q = appQuery.trim().toLowerCase();
  let on = 0, total = 0;
  groups.forEach(g => g.items.forEach(i => { if (i.ok != null) { total++; if (i.ok) on++; } }));
  const pill = document.getElementById("appsPill");
  document.getElementById("appsOn").textContent = total ? on + " / " + total : "-";
  pill.querySelector("b").className = total && on === total ? "ok-t" : "bad-t";
  document.getElementById("groupList").innerHTML = groups.map(g => '<option value="' + esc(g.group) + '">').join("");
  document.getElementById("appwrap").style.display = groups.length ? "block" : "none";
  const favs = groups.flatMap(g => g.items.filter(i => i.fav));
  const shown = (favs.length ? [{ group: "Favorites", items: favs }] : []).concat(groups.map(g => ({ group: g.group, items: g.items.filter(i => !i.fav) })));
  document.getElementById("apps").innerHTML = shown.map(g => {
    const items = g.items.filter(i => !q || (i.name + " " + i.desc + " " + g.group).toLowerCase().includes(q));
    if (!items.length) return "";
    return '<div class="appgrp"><h2>' + esc(g.group) + '</h2><div class="apps">' + items.map(i => {
      const down = i.ok === false;
      const real = d.app_icons && !NOICON.has(i.id) ? '<img alt="" data-icon="' + esc(i.id) + '" src="/api/icon?id=' + encodeURIComponent(i.id) + '">' : "";
      const inner = '<span class="appico">' + (i.icon ? esc(i.icon) : esc(i.name.slice(0, 1).toUpperCase())) + real + '</span><span class="appmeta"><div class="appname">' + esc(i.name) +
        '</div><div class="appdesc">' + esc(i.desc || (down ? "offline" : i.ms != null ? i.ms + " ms" : "")) + bkBadge(d, i.guest) + spark(d, i.id) + '</div></span>' +
        (i.ok == null ? "" : '<span class="dot ' + (i.ok ? "ok" : "") + '"></span>') +
        '<button class="ibtn star' + (i.fav ? " is" : "") + '" data-fav="' + esc(i.id) + '" data-on="' + (i.fav ? 1 : 0) + '" title="Favorite">' + (i.fav ? "&#9733;" : "&#9734;") + '</button>' +
        (isMuted(d, i) ? '<span title="Alerts muted">&#128277;</span>' : "") +
        '<button class="ibtn more" data-item="' + esc(i.id) + '" title="Actions and mute">&#8943;</button>' +
        '<button class="ibtn mv" data-move="-1" data-mid="' + esc(i.id) + '" title="Move left">&#8249;</button><button class="ibtn mv" data-move="1" data-mid="' + esc(i.id) + '" title="Move right">&#8250;</button>' +
        '<button class="del" data-id="' + esc(i.id) + '" title="Remove">&times;</button>' + upbar((d.uptime || {})[i.id]);
      const drag = ' data-tile="' + esc(i.id) + '"' + (editing ? ' draggable="true"' : "");
      return i.link ? '<a class="app' + (down ? " down" : "") + '"' + drag + ' target="_blank" rel="noopener" href="' + esc(i.link) + '">' + inner + '</a>'
                    : '<div class="app' + (down ? " down" : "") + '"' + drag + '>' + inner + '</div>';
    }).join("") + '</div></div>';
  }).join("") || '<div class="empty">No apps found.</div>';
}

function renderWidgets(d) {
  const prefs = d.widget_prefs || { order: [], hidden: [] }, all = d.widgets || [];
  const place = w => { const n = prefs.order.indexOf(w.name); return n < 0 ? 999 : n; };
  const ws = all.filter(w => !prefs.hidden.includes(w.name)).sort((a, b) => place(a) - place(b));
  document.getElementById("widgetwrap").style.display = ws.length || (editing && all.length) ? "block" : "none";
  document.getElementById("whidden").innerHTML = editing ? all.filter(w => prefs.hidden.includes(w.name)).map(w => '<button class="chip" data-wshow="' + esc(w.name) + '">Show ' + esc(w.name) + '</button>').join("") : "";
  document.getElementById("widgets").innerHTML = ws.map(w => {
    const title = w.link ? '<a target="_blank" rel="noopener" href="' + esc(w.link) + '">' + esc(w.name) + '</a>' : esc(w.name);
    const off = w.off && !w.ok;
    const body = off ? '<div class="empty" style="padding:4px 0">off on purpose</div>' : w.ok ? '<div class="wstats">' + w.stats.map(s => '<div><b>' + esc(s.value) + '</b><span>' + esc(s.label) + '</span></div>').join("") + '</div>' +
        (w.items && w.items.length ? '<div class="witems">' + w.items.map(it => '<div class="witem"><div class="wtt"><span>' + esc(it.title) + '</span><span>' + esc(it.sub) +
          (it.pct != null ? " " + it.pct + "%" : "") + '</span></div>' + (it.pct != null ? '<div class="bar"><span style="width:' + it.pct + '%"></span></div>' : "") + '</div>').join("") + '</div>' : "") +
        ((w.actions || []).length ? '<div class="wact">' + w.actions.map(a => '<button class="btn" data-w="' + esc(w.name) + '" data-a="' + esc(a.id) + '">' + esc(a.label) + '</button>').join("") + '</div>' : "")
      : '<div class="empty" style="padding:4px 0">unreachable</div>';
    const tools = '<button class="btn mv" data-wmove="-1" data-wname="' + esc(w.name) + '">&#8249;</button> <button class="btn mv" data-wmove="1" data-wname="' + esc(w.name) + '">&#8250;</button> <button class="btn mv" data-whide="' + esc(w.name) + '">Hide</button>';
    return '<div class="wcard' + ((w.stats || []).length > 8 ? " wide" : "") + '"><div class="wt"><span class="dot ' + (w.ok ? "ok" : off ? "off" : "") + '"></span>' + title + ' ' + tools + '</div>' + body + '</div>';
  }).join("");
}

function renderResources(d) {
  const rows = d.guests.filter(g => g.running && g.disk_total).map(g => ({ n: g.name, id: g.id, dp: Math.round(g.disk_used / g.disk_total * 100), mp: g.mem_total ? Math.round(g.mem_used / g.mem_total * 100) : 0 }));
  rows.sort((a, b) => b.dp - a.dp);
  const nodeRows = d.nodes.filter(n => n.disk_total).map(n => ({ n: "Node " + n.name + " (storage)", id: "", dp: Math.round(n.disk_used / n.disk_total * 100), mp: Math.round(n.mem_used / n.mem_total * 100) }));
  const all = nodeRows.concat(rows);
  document.getElementById("reswrap").style.display = all.length ? "block" : "none";
  document.getElementById("res").innerHTML = all.map(r => {
    const c = r.dp >= 95 ? "crit" : r.dp >= 85 ? "hot" : "";
    return '<div class="res ' + c + '"><div class="rt"><span>' + esc(r.n) + (r.id ? ' <span class="note">' + r.id + '</span>' : "") + '</span><b>' + r.dp + '%</b></div>' +
      '<div class="bar"><span class="' + cls(r.dp) + '" style="width:' + r.dp + '%"></span></div><div class="note" style="margin:3px 0 0">RAM ' + r.mp + '%</div></div>';
  }).join("");
}

function size(b) { return b >= 1e12 ? (b / 1e12).toFixed(2) + " TB" : (b / 1e9).toFixed(0) + " GB"; }
function smallsize(b) { return b >= 1e9 ? (b / 1e9).toFixed(1) + " GB" : b >= 1e6 ? (b / 1e6).toFixed(1) + " MB" : Math.max(1, Math.round(b / 1e3)) + " kB"; }
function rate(b) { return b >= 1e6 ? (b / 1e6).toFixed(1) + " MB/s" : (b / 1e3).toFixed(0) + " kB/s"; }
function upbar(u) {
  if (!u) return "";
  return '<span class="upbar" title="Uptime 7 days ' + u.d7 + '%, 30 days ' + u.d30 + '%">' + u.days.map(p => '<i class="' + (p == null ? "" : p >= 99.5 ? "g" : p >= 95 ? "y" : "r") + '"></i>').join("") + '</span>';
}
function line(values, color) {
  const max = Math.max(1, ...values), n = Math.max(1, values.length - 1);
  return '<polyline fill="none" stroke="' + color + '" stroke-width="1.5" points="' + values.map((v, k) => (k / n * 230).toFixed(1) + "," + (52 - v / max * 48).toFixed(1)).join(" ") + '"/>';
}
function box(id, rows) {
  document.getElementById(id + "wrap").style.display = rows.length ? "block" : "none";
  document.getElementById(id).innerHTML = rows.join("");
}
function spark(d, id) {
  const l = (d.latency || {})[id];
  if (!l || l.n < 12) return "";
  const pts = l.pts, v = pts.filter(x => x != null);
  if (v.length < 3) return "";
  const max = Math.max(...v), min = Math.min(...v), step = 48 / (pts.length - 1);
  let path = "";
  pts.forEach((p, i) => { if (p == null) return; const y = max === min ? 6 : 11 - (p - min) / (max - min) * 10; path += (path ? "L" : "M") + (i * step).toFixed(1) + " " + y.toFixed(1); });
  return '<svg class="spark" width="48" height="12" viewBox="0 0 48 12" role="img" aria-label="Response time, last 24 hours: ' + min + " to " + max + ' ms"><title>Last 24 h: ' + min + "-" + max + ' ms (week avg ' + l.avg7 + ' ms)</title><path d="' + path + '" fill="none" stroke="currentColor" stroke-width="1.3" opacity=".55"/></svg>';
}
function renderNet(d) {
  const n = d.net || {}, rows = [], ago = n.ts ? Math.round((Date.now() / 1000 - n.ts) / 60) : null;
  (n.docker || []).forEach(c => { const g = (d.guests || []).find(x => String(x.id) === c.ct); const bad = c.state === "restarting" || c.state === "dead" || c.health === "unhealthy";
    rows.push('<div class="r"><span>' + esc(c.name) + ' <span class="note">' + esc(g ? g.name : c.ct) + '</span></span><span><b class="' + (bad ? "warn-t" : "ok-t") + '">' + esc(c.state) + (c.health ? " (" + esc(c.health) + ")" : "") + '</b> · ' + esc(c.status) + (c.restarts ? " · " + c.restarts + " restarts" : "") + ' · <span class="note">' + esc(c.image) + "</span></span></div>"); });
  const lan = n.lan || [], fresh = lan.filter(x => x.new), named = lan.filter(x => !x.new && x.name), rnd = lan.filter(x => x.random).length;
  if (lan.length) rows.push('<div class="r"><span>Devices on the network</span><span>' + lan.length + " seen" + (rnd ? " (" + rnd + " with a random address)" : "") + (fresh.length ? ' · <b class="warn-t">' + fresh.length + " new</b>" : "") + "</span></div>");
  fresh.forEach(x => rows.push('<div class="r"><span><b class="warn-t">New</b> ' + esc(x.ip) + ' <span class="note">' + esc(x.mac) + '</span></span><span><button class="btn" data-accept="' + esc(x.mac) + '">Accept</button></span></div>'));
  named.forEach(x => rows.push('<div class="r"><span>' + esc(x.name) + ' <span class="note">' + esc(x.ip) + "</span></span><span class=\"note\">" + esc(x.mac) + "</span></div>"));
  const lg = n.logs || {}, lrows = Object.entries(lg.ct || {}).map(([id, v]) => ({ name: (((d.guests || []).find(x => String(x.id) === id)) || {}).name || id, v }));
  if (lg.host) lrows.push({ name: "pve (host)", v: lg.host });
  lrows.filter(x => x.v.errors).sort((x, y) => y.v.errors - x.v.errors).slice(0, 6).forEach(x => rows.push('<div class="r"><span>Log errors, last hour: ' + esc(x.name) + '</span><span><b class="' + (x.v.errors >= 100 ? "warn-t" : "") + '">' + x.v.errors + "</b> · " + esc(x.v.top.join(", ")) + "</span></div>"));
  if (lg.ssh_failed) rows.push('<div class="r"><span>Failed SSH logins on the host, last hour</span><span><b class="' + (lg.ssh_failed >= 20 ? "warn-t" : "") + '">' + lg.ssh_failed + "</b></span></div>");
  const a = n.attacks;
  if (a) {
    rows.push('<div class="r"><span>Requests to your sites, last hour</span><span>' + a.requests + " · " + a.e4xx + " client errors · " + a.e5xx + " server errors" + (ago != null ? ' · <span class="note">' + ago + " min ago</span>" : "") + "</span></div>");
    a.scanners.forEach(s => rows.push('<div class="r"><span>' + esc(s.ip) + '</span><span><b class="' + (s.sus >= 10 ? "warn-t" : "") + '">' + s.sus + " suspicious</b> · " + s.hits + " refused · " + esc(s.paths.join(", ")) + "</span></div>"));
  }
  box("net", rows);
}
document.addEventListener("click", async e => {
  const b = e.target.closest("[data-accept]");
  if (!b) return;
  try { await post("/api/lan/accept", { mac: b.dataset.accept }); toast("Device accepted"); load(); } catch (err) { toast(err.message); }
});
function renderSoc(d) {
  const s = d.soc, rows = [];
  if (s) {
    const lv = s.levels || {}, cnt = (a, b) => Object.entries(lv).filter(([k]) => +k >= a && +k <= b).reduce((t, [, v]) => t + v, 0);
    const off = new Set((d.guests || []).filter(g => g.expected_stopped).map(g => g.name));
    const hi = cnt(10, 99), mid = cnt(7, 9), ag = s.agents || {}, down = (ag.down || []).filter(n => !off.has(n)), ago = Math.round((Date.now() / 1000 - s.ts) / 60);
    rows.push('<div class="r"><span>Alerts today <span class="note">Wazuh</span></span><span><b class="' + (hi ? "bad-t" : "ok-t") + '">' + hi + " high</b> · " + mid + " medium · " + cnt(0, 6) + " low" + (ago > 10 ? ' · <span class="note">' + ago + " min ago</span>" : "") + "</span></div>");
    rows.push('<div class="r"><span>Agents</span><span><b class="' + (down.length ? "warn-t" : "ok-t") + '">' + ag.active + " of " + ag.total + " connected</b>" + (down.length ? " · " + esc(down.join(", ")) : "") + "</span></div>");
    if (s.honeypot || s.suricata) rows.push('<div class="r"><span>Honeypot and network intrusion detection today</span><span><b class="' + (s.honeypot ? "warn-t" : "") + '">' + s.honeypot + " honeypot hits</b> · " + s.suricata + " Suricata alerts</span></div>");
    (s.high || []).slice().reverse().forEach(h => rows.push('<div class="r"><span>' + esc(h.text) + ' <span class="note">' + esc(h.agent) + "</span></span><span><b class=\"bad-t\">level " + h.level + '</b> · <span class="note">' + esc(h.ts.replace("T", " ")) + "</span></span></div>"));
    (s.top || []).forEach(t => rows.push('<div class="r"><span>Most frequent: ' + esc(t.text) + '</span><span><span class="note">rule ' + esc(t.rule) + "</span> · " + t.n + "x</span></div>"));
    if ((s.sources || []).length) rows.push('<div class="r"><span>Top sources today <span class="note">honeypot and Suricata</span></span><span>' + s.sources.map(x => esc(x.ip) + ' <span class="note">' + x.kind + "</span> <b>" + x.n + "</b>").join(" · ") + "</span></div>");
    (s.noisy || []).forEach(x => rows.push('<div class="r"><span>Noisy Suricata rule <span class="note">sid ' + esc(x.sid) + "</span> " + esc(x.text) + '</span><span>' + x.n + 'x · ' + (x.disabled ? '<span class="note">already switched off, counts are from before</span>' : '<span class="note" title="Run on the Proxmox host, then: suricata-update && suricatasc -c ruleset-reload-rules">echo ' + esc(x.sid) + " >> /etc/suricata/disable.conf</span>") + "</span></div>"));
    const q = Object.entries(s.queue_full || {});
    if (q.length) rows.push('<div class="r"><span>Wazuh agent queue full <span class="note">events may be lost</span></span><span>' + q.map(([a, n]) => esc(a) + ' <b class="' + (n >= 50 ? "warn-t" : "") + '">' + n + "x</b>").join(" · ") + "</span></div>");
    const lastHigh = (s.high || []).reduce((m, h) => Math.max(m, Date.parse(h.ts) || 0), 0), recent = lastHigh && Date.now() - lastHigh < 3600e3;
    const st = recent ? ["bad-t", "attention: a high alert in the last hour"] : (hi || down.length) ? ["warn-t", down.length ? "check: an agent is disconnected" : "quiet: high alerts earlier today"] : ["ok-t", "all quiet"];
    rows.unshift('<div class="r"><span>Security status</span><span><b class="' + st[0] + '">' + st[1] + "</b></span></div>");
  }
  box("soc", rows);
}
function renderOps(d) {
  const o = d.ops, rows = [], now = Date.now() / 1000;
  if (o) {
    (o.dumps || []).forEach(x => { const h = x.ts ? Math.round((now - x.ts) / 3600) : null, bad = h === null || h > 26;
      rows.push('<div class="r"><span>Database dump ' + esc(x.kind) + '</span><span><b class="' + (bad ? "bad-t" : "ok-t") + '">' + (h === null ? "none found" : h + " h old") + "</b>" + (x.ts ? " · " + smallsize(x.size) + (x.encrypted ? " · encrypted" : ' · <span class="warn-t">not encrypted</span>') : "") + "</span></div>"); });
    const k = o.disk;
    if (k && k.size) { const p = pct(k.used, k.size);
      rows.push('<div class="r"><span>Back-up disk <span class="note">backupnode</span></span><div class="bar"><span class="' + cls(p) + '" style="width:' + p + '%"></span></div><span>' + size(k.used) + " / " + size(k.size) + " (" + p + "%)" + (k.days_left != null ? ' · <b class="' + (k.days_left <= 14 ? "warn-t" : "ok-t") + '" title="Growth over the last weeks">full in ~' + k.days_left + " d</b>" : ' · <span class="note">growth is measured after a week</span>') + "</span></div>"); }
    (o.crons || []).forEach(c => rows.push('<div class="r"><span>Cron ' + esc(c.name) + '</span><span><b class="' + (c.rc ? "bad-t" : "ok-t") + '">' + (c.rc ? "failed (" + c.rc + ")" : "ok") + "</b> · " + new Date(c.ts * 1000).toLocaleString(undefined, { weekday: "short", hour: "2-digit", minute: "2-digit" }) + " · " + c.seconds + " s</span></div>"));
    (o.worlds || []).forEach(w => rows.push('<div class="r"><span>Minecraft world <span class="note">CT ' + esc(w.ct) + "</span></span><span>" + smallsize(w.bytes) + (w.backup_ts ? " · backup " + age(Date.now() / 3600000 - w.backup_ts / 3600) + " ago" : ' · <b class="warn-t">no backup</b>') + "</span></div>"));
    if (o.trash_gb) rows.push('<div class="r"><span>To-be-deleted folder <span class="note">/root/_TE_VERWIJDEREN</span></span><span>' + o.trash_gb + " GB waiting for a decision" + ((o.trash_items || []).length ? " · " + o.trash_items.map(t => esc(t.name) + ' <span class="note">' + t.gb + " GB, " + t.days + " d</span>").join(" · ") : "") + "</span></div>");
    if (o.vw_failed) rows.push('<div class="r"><span>Vaultwarden failed sign-ins <span class="note">24 h</span></span><span><b class="' + (o.vw_failed.n >= 5 ? "warn-t" : "ok-t") + '">' + o.vw_failed.n + "</b>" + (o.vw_failed.ips.length ? " · " + o.vw_failed.ips.map(x => esc(x.ip) + " " + x.n + "x").join(" · ") : "") + "</span></div>");
    if (o.ct_dumps_total) rows.push('<div class="r"><span>Container back-ups on backupnode <span class="note">' + o.ct_dumps_total.n + " files</span></span><span>" + o.ct_dumps_total.gb + " GB · biggest: " + (o.ct_dumps || []).map(c => { const g = (d.guests || []).find(x => String(x.id) === c.id); return esc(g ? g.name : c.id) + " " + c.gb + " GB (" + c.n + "x)"; }).join(" · ") + "</span></div>");
    (o.new_ports || []).forEach(p => rows.push('<div class="r"><span>New open port <span class="note">' + esc(p.name || p.ct) + "</span></span><span><b class=\"warn-t\">" + p.port + '</b> · <span class="note">' + Math.max(0, Math.round((now - p.ts) / 3600)) + " h ago</span></span></div>"));
    const j = Object.entries(o.f2b || {});
    if (j.length) rows.push('<div class="r"><span>fail2ban <span class="note">Proxmox host</span></span><span>' + j.map(([n, v]) => esc(n) + " <b class=\"" + (v.now ? "warn-t" : "ok-t") + '">' + v.now + " banned</b> <span class=\"note\">(" + v.total + " total)</span>").join(" · ") + "</span></div>");
  }
  box("ops", rows);
}
// temperature over the last 24 hours; the scale spans at least 10 degrees so small ripples stay flat
function tempGraph(v, name) {
  if (!v || v.length < 2) return "";
  const lo = Math.min(...v), hi = Math.max(...v), span = Math.max(10, hi - lo);
  const path = v.map((x, i) => (i ? "L" : "M") + (i / (v.length - 1) * 230).toFixed(1) + " " + (50 - (x - lo) / span * 46).toFixed(1)).join("");
  return '<div class="r"><svg class="chart" viewBox="0 0 230 54" preserveAspectRatio="none" style="width:100%" role="img" aria-label="' + esc(name) +
    ' temperature, last 24 hours: ' + Math.round(lo) + ' to ' + Math.round(hi) + ' degrees"><path d="' + path + '" fill="none" stroke="var(--accent)" stroke-width="1.5" vector-effect="non-scaling-stroke"/></svg></div>';
}
function renderHardware(d) {
  const h = d.hw || {}, rows = [], now = Date.now() / 1000;
  Object.entries(h.trend || {}).forEach(([n, t]) => rows.push('<div class="r"><span>' + esc(n) + ' temperature</span><span><b class="' + (t.rising ? "warn-t" : "ok-t") + '">' + Math.round(t.now) + " °C</b> · 24 h avg " + Math.round(t.avg24) + " · max " + Math.round(t.max24) + " · week avg " + Math.round(t.avg7) + (t.rising ? " · hotter than usual" : "") + "</span></div>" + tempGraph((h.temp_graphs || {})[n], n)));
  (h.smart || []).forEach(s => rows.push('<div class="r"><span>' + esc(s.model) + ' <span class="note">' + esc(s.dev) + '</span></span><span>' + (s.temp != null ? s.temp + " °C · " : "") + (s.hours != null ? Math.round(s.hours / 24) + " days on · " : "") + (s.life != null ? '<b class="' + (s.life <= 10 ? "bad-t" : s.life <= 20 ? "warn-t" : "ok-t") + '">' + Math.round(s.life) + "% life left</b>" + (s.written_tb ? " (" + Math.round(s.written_tb) + " TB written)" : "") + (((DATA && DATA.usage || {}).wear || {})[s.dev] != null ? " · about " + Math.max(1, Math.round(DATA.usage.wear[s.dev] / 30)) + " months left at this rate" : "") + " · " : "") +
    '<b class="' + (s.pending ? "bad-t" : s.realloc ? "warn-t" : "ok-t") + '">' + (s.pending ? s.pending + " unreadable" : s.realloc ? s.realloc + " reallocated" : "no bad sectors") + "</b></span></div>"));
  const cpu = Object.entries(h.cpu || {}).filter(([, v]) => v >= 0.05).sort((x, y) => y[1] - x[1]).slice(0, 5);
  if (cpu.length) rows.push('<div class="r"><span>CPU use per container <span class="note">cores, last 5 min</span></span><span>' + cpu.map(([id, v]) => { const g = (d.guests || []).find(x => String(x.id) === id); return esc(g ? g.name : id) + " <b>" + v.toFixed(2) + "</b>"; }).join(" · ") + "</span></div>");
  Object.entries(h.restart || {}).forEach(([id, n]) => { const g = (d.guests || []).find(x => String(x.id) === id); rows.push('<div class="r"><span>' + esc(g ? g.name : id) + '</span><span><b class="warn-t">restart needed</b> · ' + n + " process(es) on old libraries</span></div>"); });
  if (h.kernel_stale) rows.push('<div class="r"><span>Proxmox host</span><span><b class="warn-t">reboot needed</b> · newer kernel installed</span></div>');
  (h.snapshots || []).filter(s => now - s.ts > 30 * 86400).forEach(s => { const g = (d.guests || []).find(x => String(x.id) === s.id); rows.push('<div class="r"><span>' + esc(g ? g.name : s.id) + ' snapshot <span class="note">' + esc(s.name) + '</span></span><span><b class="warn-t">' + Math.round((now - s.ts) / 86400) + " days old</b></span></div>"); });
  (h.safe_updates || []).slice(-5).reverse().forEach(u => rows.push('<div class="r"><span>Update ' + esc(u.name || u.ct) + ' <span class="note">' + new Date(u.ts * 1000).toLocaleString() + '</span></span><span><b class="' + (u.status === "ok" ? "ok-t" : "bad-t") + '">' + (u.status === "ok" ? u.packages + " packages, health check passed" : u.status === "rolled_back" ? "rolled back" : u.status.replace("_", " ")) + "</b>" + (u.reason ? " · " + esc(u.reason) : "") + "</span></div>"));
  const idle = (d.guests || []).filter(g => !g.running && !g.expected_stopped && g.disk_total);
  if (idle.length) rows.push('<div class="r"><span>Stopped containers</span><span>' + idle.map(g => esc(g.name)).join(", ") + " · " + size(idle.reduce((a, g) => a + g.disk_total, 0)) + " of disk reserved</span></div>");
  box("hw", rows);
}
function renderMonitoring(d) {
  box("stor", (d.storages || []).map(s => { const p = pct(s.used, s.total); return '<div class="r"><span>' + esc(s.name) + ' <span class="note">' + esc(s.node) + '</span></span><div class="bar"><span class="' + cls(p) + '" style="width:' + p + '%"></span></div><span>' + (s.online ? size(s.used) + " / " + size(s.total) + " (" + p + "%)" + (s.forecast_days != null ? ' <b class="warn-t" title="Linear trend of the last 14 days">full in ~' + s.forecast_days + ' d</b>' : "") : '<span class="bad-t">offline</span>') + '</span></div>'; }));
  renderSoc(d);
  renderOps(d);
  renderHardware(d);
  renderNet(d);
  box("smart", (d.disks || []).map(x => '<div class="r"><span>' + esc(x.model) + ' <span class="note">' + esc(x.node + " " + x.dev) + '</span></span><span>' + size(x.size) + (x.life != null ? " · life " + x.life + "%" : "") + ' · <b class="' + (x.health === "PASSED" || x.health === "OK" ? "ok-t" : x.health === "UNKNOWN" ? "" : "bad-t") + '">' + esc(x.health) + '</b></span></div>'));
  box("net", d.guests.filter(g => g.net_in != null && g.running).sort((a, b) => (b.net_in + b.net_out) - (a.net_in + a.net_out)).slice(0, 8)
    .map(g => '<div class="r"><span>' + esc(g.name) + ' <span class="note">' + g.id + '</span></span><span>&darr; ' + rate(g.net_in) + ' &nbsp; &uarr; ' + rate(g.net_out) + '</span></div>'));
  const upd = Object.entries(d.updates || {}).filter(e => e[1] > 0).sort((a, b) => b[1] - a[1]).map(e => { const g = d.guests.find(x => String(x.id) === e[0]); return '<div class="r"><span>' + esc(g ? g.name : e[0]) + ' <span class="note">' + (g ? e[0] : "host") + '</span></span><b>' + e[1] + '</b></div>'; });
  const total = Object.values(d.updates || {}).reduce((a, n) => a + (n > 0 ? n : 0), 0);
  if (total) upd.unshift('<div class="r"><span><b>Total pending</b> <span class="note">' + upd.length + ' machines</span></span><b class="warn-t">' + total + '</b></div>');
  if (d.updates_ts) upd.push('<div class="r note">' + (upd.length ? "" : "Everything is up to date. ") + "Checked " + new Date(d.updates_ts * 1000).toLocaleString() + '</div>');
  box("upd", upd);
  box("fail", Object.entries(d.failed_units || {}).map(e => { const g = d.guests.find(x => String(x.id) === e[0]); return '<div class="r"><span>' + esc(g ? g.name : e[0]) + ' <span class="note">' + e[0] + '</span></span><span class="bad-t">' + e[1].map(esc).join(", ") + '</span></div>'; })
    .concat(d.failed_ts ? ['<div class="r note">Checked ' + new Date(d.failed_ts * 1000).toLocaleString() + '</div>'] : []));
  const s = d.speed || {}, last = (s.results || [])[(s.results || []).length - 1];
  box("speed", s.enabled ? ['<div class="r"><span>' + (last ? '<b>&darr; ' + last.down + ' Mbit/s &nbsp; &uarr; ' + last.up + ' Mbit/s</b> &nbsp; ping ' + last.ping + ' ms <span class="note">' + new Date(last.t * 1000).toLocaleString() + '</span>' : "No result yet") + (s.error ? ' <span class="bad-t">' + esc(s.error) + '</span>' : "") +
    '</span><button class="btn" id="speedBtn"' + (s.running ? " disabled" : "") + '>' + (s.running ? "Testing..." : "Test now") + '</button></div>'].concat((s.results || []).length > 1 ? ['<div class="r"><svg class="chart" viewBox="0 0 230 54" preserveAspectRatio="none" style="width:100%">' + line(s.results.map(r => r.down), "var(--accent)") + line(s.results.map(r => r.up), "var(--violet)") + '</svg></div>'] : []) : []);
}
async function showHistory(itemId, name) {
  const m = document.getElementById("menu");
  try {
    const h = await (await fetch("/api/app-history?id=" + encodeURIComponent(itemId))).json(), u = h.uptime || {}, v = h.ms.map(x => x.ms);
    m.innerHTML = '<div class="note" style="margin:0">' + esc(name) + '</div><div>Uptime 7 d: <b>' + (u.d7 == null ? "-" : u.d7 + "%") + '</b><br>Uptime 30 d: <b>' + (u.d30 == null ? "-" : u.d30 + "%") + '</b></div>' +
      (v.length > 1 ? '<svg class="chart" viewBox="0 0 230 54">' + line(v, "var(--accent)") + '</svg><div class="note" style="margin:0">Response time, 24 h: max ' + Math.max(...v) + ' ms, last ' + v[v.length - 1] + ' ms</div>' : '<div class="note" style="margin:0">Response time graph needs a few samples.</div>');
    m.classList.add("on");
    m.style.left = Math.max(8, Math.min(parseFloat(m.style.left) || 8, document.documentElement.clientWidth - m.offsetWidth - 8)) + "px";
  } catch (e) { toast("Could not load history"); }
}

function renderBookmarks(d) {
  document.getElementById("bmwrap").style.display = d.links && d.links.length ? "block" : "none";
  document.getElementById("bm").innerHTML = (d.links || []).map(b => '<a target="_blank" rel="noopener" href="' + esc(b.url) + '">' + esc(b.label) + '</a>').join("");
}

function renderNodes(d) {
  document.getElementById("nodes").innerHTML = d.nodes.map(n => {
    const ipLine = (n.ip ? 'IP <a class="port" target="_blank" rel="noopener" href="https://' + esc(n.ip) + ':8006">' + esc(n.ip) + ':8006</a> ' : "") +
                   (n.tailscale ? 'Tailscale <span class="port">' + esc(n.tailscale) + '</span>' : "");
    return '<div class="card"><div class="top"><div class="name"><span class="dot ' + (n.online ? "ok" : "") + '"></span>' + esc(n.name) +
      '</div><div class="up">' + ((d.temps || {})[n.name] != null ? Math.round(d.temps[n.name]) + " °C · " : "") + (n.cores ? n.cores + " cores · " : "") + uptime(n.uptime) + '</div></div>' +
      (ipLine ? '<div class="up" style="margin-bottom:6px">' + ipLine + '</div>' : "") +
      (n.note ? '<div class="up">' + esc(n.note) + '</div>' : "") +
      meter("CPU", n.cpu + "%", Math.round(n.cpu)) +
      meter("RAM", gb(n.mem_used) + " / " + gb(n.mem_total) + " GB", pct(n.mem_used, n.mem_total)) +
      meter("Storage", gb(n.disk_used) + " / " + gb(n.disk_total) + " GB", pct(n.disk_used, n.disk_total)) +
      ((d.forecasts || {})[n.name] != null ? '<div class="warn-t" style="font-size:12px;margin-top:4px">Full in about ' + d.forecasts[n.name] + ' days at the current growth</div>' : "") +
      '<div class="spark">' + spark(HIST["node:" + n.name]) + '</div></div>';
  }).join("") || '<div class="empty">No nodes found.</div>';
}

function renderHosts(d) {
  const hosts = d.hosts || [];
  document.getElementById("hostwrap").style.display = hosts.length ? "block" : "none";
  document.getElementById("hosts").innerHTML = hosts.map(h => {
    const seen = h.seen ? new Date(h.seen * 1000).toLocaleTimeString() : null;
    const info = [h.ip ? '<span class="port">' + esc(h.ip) + '</span>' : "", h.cores ? h.cores + " cores" : "",
                  h.version ? "agent " + esc(h.version) : "", h.battery ? "battery " + h.battery.percent + "%" + (h.battery.plugged ? " (charging)" : "") : "",
                  h.temp != null ? h.temp + " °C" : ""].filter(Boolean).join(" · ");
    const disks = (h.disks && h.disks.length ? h.disks : []).map(x => meter("Disk " + esc(x.mount), gb(x.used) + " / " + gb(x.total) + " GB", pct(x.used, x.total))).join("") ||
                  (h.disk_total ? meter("Storage", gb(h.disk_used) + " / " + gb(h.disk_total) + " GB", pct(h.disk_used, h.disk_total)) : "");
    const body = h.mem_total || h.cpu ? meter("CPU", h.cpu + "%", Math.round(h.cpu)) +
      meter("RAM", gb(h.mem_used) + " / " + gb(h.mem_total) + " GB", pct(h.mem_used, h.mem_total)) + disks +
      '<div class="spark">' + spark(HIST["host:" + h.id]) + '</div>' : "";
    const head = '<div class="top"><div class="name"><span class="dot ' + (h.online ? "ok" : "") + '"></span>' + esc(h.name) +
      '</div><div class="up">' + (h.os ? '<span class="tag os">' + esc(h.os) + '</span> ' : "") + (h.online ? uptime(h.uptime) : "offline") + '</div></div>';
    const card = '<div class="card' + (h.online ? "" : " off") + '">' + head +
      (info ? '<div class="up" style="margin-bottom:6px">' + info + '</div>' : "") +
      (h.note ? '<div class="up">' + esc(h.note) + '</div>' : "") +
      (!h.online ? '<div class="bad-t" style="font-size:13px;margin:6px 0">' + esc(h.error || "No response") + (seen ? " (last seen " + seen + ")" : "") + '</div>' : "") +
      body + '</div>';
    return h.link ? '<a class="cardlink" target="_blank" rel="noopener" href="' + esc(h.link) + '">' + card + '</a>' : card;
  }).join("");
}

function renderServices(d) {
  document.getElementById("services").innerHTML = d.services.map(s => {
    const inner = '<div class="card svc"><div class="name"><span class="dot ' + (s.ok ? "ok" : "") + '"></span>' + esc(s.name) +
      '</div><span class="ms">' + (s.ok ? s.ms + " ms" : "offline") + '</span></div>';
    return s.link ? '<a class="cardlink" target="_blank" rel="noopener" href="' + esc(s.link) + '">' + inner + '</a>' : inner;
  }).join("") || '<div class="empty">No services configured (see the configuration file).</div>';
}

function renderCerts(d) {
  document.getElementById("certwrap").style.display = d.certs && d.certs.length ? "block" : "none";
  document.getElementById("certs").innerHTML = (d.certs || []).map(c => {
    const state = c.days == null ? "bad" : c.days < 14 ? "warn" : "ok";
    const text = c.days == null ? esc(c.error) : c.days + " days left";
    return '<div class="card svc"><div class="name"><span class="dot ' + (state === "ok" ? "ok" : state) + '"></span>' + esc(c.name) +
           '</div><span class="ms ' + state + '-t">' + text + '</span></div>';
  }).join("");
}


function ago(t) {
  if (!t) return "never";
  const m = Math.round((Date.now() / 1000 - t) / 60);
  return m < 2 ? "just now" : m < 120 ? m + " min ago" : m < 2880 ? Math.round(m / 60) + " h ago" : Math.round(m / 1440) + " d ago";
}





function renderMaintenance(d) {
  const until = (d.alert_settings || {}).maintenance_until || 0, box = document.getElementById("maint"), btn = document.getElementById("maintBtn");
  box.style.display = until ? "block" : "none";
  if (until) box.textContent = "Maintenance mode: alerts are held back until " + new Date(until * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) + ". Messages are still logged.";
  btn.textContent = until ? "End maintenance" : "Maintenance";
}

function renderChips(d) {
  const all = d.guests.length, on = d.guests.filter(g => g.running).length;
  const defs = [["all", "All (" + all + ")"], ["on", "Running (" + on + ")"], ["off", "Stopped (" + (all - on) + ")"], ["CT", "Containers"], ["VM", "VMs"]];
  const box = document.getElementById("chips");
  box.innerHTML = defs.map(x => '<span class="chip ' + (filter === x[0] ? "on" : "") + '" data-f="' + x[0] + '">' + x[1] + '</span>').join("");
  box.querySelectorAll(".chip").forEach(c => c.onclick = () => { filter = c.dataset.f; renderChips(DATA); renderGuests(DATA); });
  const tags = [...new Set(d.guests.flatMap(g => g.tags || []))].sort();
  const sel = document.getElementById("tagSel");
  sel.style.display = tags.length ? "" : "none";
  sel.innerHTML = '<option value="">All tags</option>' + tags.map(t => '<option value="' + esc(t) + '"' + (t === tagFilter ? " selected" : "") + '>' + esc(t) + '</option>').join("");
}

function portHtml(g) {
  const chips = [];
  (g.urls || []).forEach(u => chips.push('<a class="port link" target="_blank" rel="noopener" href="' + esc(u.url) + '">' + esc(u.label) + '</a>'));
  if (g.ip) (g.ports || []).forEach(p => {
    const text = p.port + (p.label ? '<small>' + esc(p.label) + '</small>' : "");
    const closed = p.open === false ? " closed" : "";
    const href = p.url || (p.scheme ? p.scheme + "://" + g.ip + ":" + p.port : null);
    chips.push(href ? '<a class="port' + closed + '" target="_blank" rel="noopener" href="' + esc(href) + '">' + text + '</a>' : '<span class="port' + closed + '">' + text + '</span>');
  });
  return chips.length ? '<div class="ports">' + chips.join("") + '</div>' : "-";
}

function backupCell(g, d) {
  if (!d.backups_available) return "-";
  if (!g.backup) return '<span class="bad-t">none</span>';
  const h = (d.now - g.backup.last) / 3600;
  return '<span class="' + (h > d.backup_hours ? "warn-t" : "ok-t") + '">' + age(h) + '</span>';
}

function detailHtml(g, d) {
  const dp = pct(g.disk_used, g.disk_total);
  let acts = "";
  if (d.actions && d.actions.length && !(d.protected || []).includes(g.id)) {
        acts = '<div><h4>Actions</h4><div class="acts">' + d.actions.filter(a => a === "start" ? !g.running : g.running).map(a =>
      '<button class="btn danger" data-act="' + a + '" data-id="' + g.id + '" data-name="' + esc(g.name) + '">' + ACTION_NAMES[a] + '</button>').join("") + '</div></div>';
  }
  const b = g.backup ? new Date(g.backup.last * 1000).toLocaleString() + " (" + gb(g.backup.size) + " GB)" : (d.backups_available ? "no backup found" : "unknown");
  return '<tr class="detail"><td colspan="11"><div class="dgrid">' +
    '<div><h4>Resources</h4><div class="val">' + (g.cores || "?") + ' cores<br>RAM ' + gb(g.mem_used) + " / " + gb(g.mem_total) + ' GB</div>' + meter("Storage", gb(g.disk_used) + " / " + gb(g.disk_total) + " GB", dp) + '</div>' +
    '<div><h4>Tags</h4><div class="val">' + ((g.tags || []).map(t => '<span class="tag">' + esc(t) + '</span>').join("") || "-") + '</div>' +
    (g.note ? '<h4 style="margin-top:10px">Note</h4><div class="val">' + esc(g.note) + '</div>' : "") + '</div>' +
    '<div><h4>Last backup</h4><div class="val">' + b + '</div></div>' + (g.net_in != null ? '<div><h4>Network</h4><div class="val">&darr; ' + rate(g.net_in) + '<br>&uarr; ' + rate(g.net_out) + '</div></div>' : "") + acts +
    '<div style="grid-column:1/-1"><h4>Trend (24 h)</h4><div class="spark">' + spark(HIST["guest:" + g.id]) + '</div></div>' +
    '</div></td></tr>';
}

function renderGuests(d) {
  let rows = d.guests.map(g => Object.assign({}, g, { ram: pct(g.mem_used, g.mem_total), ipnum: ipNum(g.ip), ports_n: (g.ports || []).length,
    backupAge: g.backup ? (d.now - g.backup.last) : 1e12 }));
  if (filter === "on") rows = rows.filter(g => g.running);
  else if (filter === "off") rows = rows.filter(g => !g.running);
  else if (filter === "CT" || filter === "VM") rows = rows.filter(g => g.type === filter);
  if (tagFilter) rows = rows.filter(g => (g.tags || []).includes(tagFilter));
  if (query) {
    const q = query.toLowerCase();
    rows = rows.filter(g => (g.name || "").toLowerCase().includes(q) || String(g.id).includes(q) || (g.node || "").toLowerCase().includes(q) ||
      (g.ip || "").includes(q) || (g.note || "").toLowerCase().includes(q) || (g.tags || []).some(t => t.toLowerCase().includes(q)) ||
      (g.urls || []).some(u => (u.label || "").toLowerCase().includes(q) || u.url.toLowerCase().includes(q)) ||
      (g.ports || []).some(p => String(p.port).includes(q) || (p.label || "").toLowerCase().includes(q)));
  }
  const key = sortKey === "ip" ? "ipnum" : sortKey === "ports" ? "ports_n" : sortKey;
  rows.sort((a, b) => {
    const x = a[key], y = b[key];
    const r = typeof x === "string" ? x.localeCompare(y) : (x > y ? 1 : x < y ? -1 : 0);
    return sortDesc ? -r : r;
  });
  document.querySelectorAll("th").forEach(th => {
    th.classList.toggle("sorted", th.dataset.k === sortKey);
    th.classList.toggle("desc", th.dataset.k === sortKey && sortDesc);
  });
  document.getElementById("guests").innerHTML = rows.map(g =>
    '<tr class="row ' + (g.running ? "" : "off") + '" data-id="' + g.id + '"><td><span class="dot ' + (g.running ? "ok" : "") + '" role="img" aria-label="' + (g.running ? "running" : "stopped") + '"></span></td>' +
    '<td>' + g.id + '</td><td><b>' + esc(g.name) + '</b>' + (g.expected_stopped ? ' <span class="tag off-purpose" title="Stopped on purpose: no alert">off on purpose</span>' : "") + (g.note ? '<span class="note">' + esc(g.note) + '</span>' : "") + '</td>' +
    '<td><span class="tag ' + g.type.toLowerCase() + '">' + g.type + '</span></td>' +
    '<td>' + (g.ip ? '<span class="ip" title="Click to copy" data-ip="' + esc(g.ip) + '">' + esc(g.ip) + '</span>' : "-") + '</td>' +
    '<td>' + esc(g.node) + '</td><td>' + portHtml(g) + '</td>' +
    '<td>' + (g.running ? mini(Math.round(g.cpu)) : "-") + '</td><td>' + (g.running ? mini(g.ram) : "-") + '</td>' +
    '<td>' + backupCell(g, d) + '</td><td>' + uptime(g.uptime) + '</td></tr>' + (expanded.has(g.id) ? detailHtml(g, d) : "")
  ).join("") || '<tr><td colspan="11" class="empty">Nothing found.</td></tr>';
}

function render() {
  if (!DATA || DRAG) return;
  renderWall(); document.getElementById("pushBtn").style.display = DATA.push ? "" : "none";
  renderTiles(DATA); renderSettings(DATA); renderApps(DATA); renderWidgets(DATA); renderResources(DATA); renderMonitoring(DATA); renderBookmarks(DATA); renderNodes(DATA); renderHosts(DATA); renderServices(DATA); renderCerts(DATA); renderSites(DATA); renderBeats(DATA); renderChecks(DATA); renderReminders(DATA); renderMaintenance(DATA); renderHealth(DATA); renderSince(DATA); renderRamAdvice(DATA); renderUsage(DATA); updateSections(); renderChips(DATA); renderGuests(DATA); renderAtlas(DATA);
}

async function load() {
  const err = document.getElementById("err"), conn = document.getElementById("conn"), ct = document.getElementById("connText");
  try {
    const r = await fetch("/api/status");
    if (r.status === 401) { location.reload(); return; }
    DATA = await r.json();
    err.style.display = DATA.error ? "block" : "none";
    err.textContent = DATA.error || "";
    conn.className = "dot" + (DATA.error ? "" : DATA.loading ? " warn" : " ok");
    ct.textContent = DATA.error ? "Problem" : DATA.loading ? "Loading..." : DATA.proxmox_enabled === false ? "Apps only" : "Connected";
    document.getElementById("logout").style.display = DATA.auth ? "block" : "none";
    document.getElementById("alertText").textContent = DATA.alerts_on ? "on (" + (DATA.alerts_via || []).join(", ") + ")" : "off";
    document.getElementById("updated").textContent = DATA.updated;
    render();
    if (activeTab === "alerts") { loadEvents(); loadLogins(); loadSecurity(); }
    if (activeTab === "backups") loadBackups(); if (activeTab === "media") loadMedia(); if (activeTab === "outside") loadOutside();
    if (activeTab === "control") { loadControl(); pollWindow(); loadConfigCard(); }
  } catch (e) {
    err.style.display = "block"; err.textContent = "Labdash server unreachable";
    conn.className = "dot"; ct.textContent = "Offline";
  }
}


async function post(url, body) {
  const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json", "X-Labdash": "1" }, body: JSON.stringify(body) });
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.error || "failed");
  return j;
}
document.getElementById("appq").addEventListener("input", e => { appQuery = e.target.value; if (DATA) renderApps(DATA); });
document.getElementById("appq").addEventListener("keydown", e => {
  if (e.key === "Enter") { const a = document.querySelector("#apps a.app"); if (a) window.open(a.href, "_blank", "noopener"); }
});
document.getElementById("editBtn").addEventListener("click", () => {
  editing = !editing; document.body.classList.toggle("editing", editing);
  document.getElementById("addForm").classList.toggle("on", editing);
  document.getElementById("editBtn").textContent = editing ? "Done" : "Edit";
  render();
});
document.getElementById("addForm").addEventListener("submit", async e => {
  e.preventDefault();
  try {
    await post("/api/apps", { op: "add", group: aGroup.value, name: aName.value, link: aLink.value, icon: aIcon.value });
    e.target.reset(); toast("App added"); load();
  } catch (err) { toast(err.message); }
});
document.getElementById("restoreBtn").addEventListener("click", async () => { try { await post("/api/apps", { op: "restore" }); toast("Hidden apps restored"); load(); } catch (err) { toast(err.message); } });
document.getElementById("apps").addEventListener("click", async e => {
  const star = e.target.closest(".star"), more = e.target.closest(".more");
  if (star || more) {
    e.preventDefault(); e.stopPropagation();
    if (more) { openMenu(more, more.dataset.item); return; }
    try { await post("/api/apps", { op: star.dataset.on === "1" ? "unfav" : "fav", id: star.dataset.fav }); load(); } catch (err) { toast(err.message); }
    return;
  }
  const b = e.target.closest(".del"); if (!b) return;
  e.preventDefault(); e.stopPropagation();
  try { await post("/api/apps", { op: "remove", id: b.dataset.id }); load(); } catch (err) { toast(err.message); }
});
document.getElementById("widgets").addEventListener("click", async e => {
  const b = e.target.closest("button[data-a]"); if (!b) return;
  if (b.dataset.confirm && !confirm(b.textContent + " - are you sure?")) return;
  try { await post("/api/widget-action", { widget: b.dataset.w, action: b.dataset.a }); toast("Started: " + b.textContent); } catch (err) { toast(err.message); }
});

document.getElementById("q").addEventListener("input", e => { query = e.target.value; if (DATA) renderGuests(DATA); });
document.getElementById("tagSel").addEventListener("change", e => { tagFilter = e.target.value; if (DATA) renderGuests(DATA); });
document.querySelectorAll("th").forEach(th => th.onclick = () => {
  const k = th.dataset.k;
  if (sortKey === k) sortDesc = !sortDesc; else { sortKey = k; sortDesc = false; }
  if (DATA) renderGuests(DATA);
});
document.getElementById("guests").addEventListener("click", async e => {
  const btn = e.target.closest("button[data-act]");
  if (btn) { await runAction(btn.dataset.act, parseInt(btn.dataset.id, 10), btn.dataset.name); return; }
  const ipEl = e.target.closest(".ip");
  if (ipEl) {
    if (navigator.clipboard) navigator.clipboard.writeText(ipEl.dataset.ip);
    const old = ipEl.textContent; ipEl.textContent = "copied"; setTimeout(() => ipEl.textContent = old, 900);
    return;
  }
  if (e.target.closest("a") || e.target.closest(".detail")) return;
  const tr = e.target.closest("tr.row");
  if (!tr) return;
  const id = parseInt(tr.dataset.id, 10);
  if (expanded.has(id)) expanded.delete(id); else { expanded.add(id); await loadHist("guest", id); }
  renderGuests(DATA);
});

document.getElementById("menu").addEventListener("click", e => {
  const b = e.target.closest("button"); if (!b) return;
  if (b.dataset.history) { e.stopPropagation(); showHistory(b.dataset.history, b.dataset.name); return; }
  document.getElementById("menu").classList.remove("on");
  if (b.dataset.act) runAction(b.dataset.act, parseInt(b.dataset.id, 10), b.dataset.name);
  else if (b.dataset.mute) setAlerts({ op: "mute", key: b.dataset.mute, minutes: parseInt(b.dataset.min, 10) }, "Muted");
  else if (b.dataset.unmute) setAlerts({ op: "unmute", key: b.dataset.unmute }, "Unmuted");
});
document.getElementById("speed").addEventListener("click", async e => {
  if (!e.target.closest("#speedBtn")) return;
  try { await post("/api/speedtest", {}); toast("Speed test started"); load(); } catch (err) { toast(err.message); }
});
document.getElementById("pane-backups").addEventListener("click", async e => {
  const b = e.target.closest("button"); if (!b) return;
  try {
    if (b.dataset.tested) { await post("/api/alert-settings", { op: "restore_tested" }); toast("Recorded"); }
    else if (b.dataset.backup && confirm("Start a backup of " + b.dataset.name + " now?")) { await post("/api/backup", { id: parseInt(b.dataset.backup, 10) }); toast("Backup started"); }
    loadBackups();
  } catch (err) { toast(err.message); }
});
document.getElementById("pane-control").addEventListener("click", async e => {
  const b = e.target.closest("button"); if (!b || b.closest("form") || b.dataset.cfg || b.dataset.upgrade) return;
  const id = parseInt(b.dataset.id, 10), op = b.dataset.op;
  const guest = (CONTROL && CONTROL.guests.find(g => g.id === id)) || {};
  try {
    if (b.dataset.wake) { await post("/api/wake", { name: b.dataset.wake }); toast("Wake packet sent"); loadControl(); }
    else if (b.dataset.unschedule) { await post("/api/schedule", { op: "remove", id: parseInt(b.dataset.unschedule, 10) }); loadControl(); }
    else if (op === "units") {
      const j = await helperCall({ op: op, id: id });
      document.getElementById("svtitle").textContent = "Services in " + guest.name;
      box("sv", j.units.map(u => '<div class="r"><span>' + esc(u.name) + ' <span class="note">' + esc(u.state) + '</span></span><span><button class="btn" data-op="logs" data-id="' + id + '" data-unit="' + esc(u.name) + '">Logs</button>' +
        (guest.protected ? "" : ' <button class="btn" data-op="restart" data-id="' + id + '" data-unit="' + esc(u.name) + '">Restart</button>') + '</span></div>'));
      document.getElementById("svwrap").scrollIntoView({ behavior: "smooth" });
    } else if (op === "logs") {
      showOutput("Logs of " + b.dataset.unit + " in " + guest.name, (await helperCall({ op: op, id: id, unit: b.dataset.unit })).text);
      document.getElementById("outwrap").scrollIntoView({ behavior: "smooth" });
    } else if (op === "restart" && confirm("Restart " + b.dataset.unit + " in " + guest.name + "?")) {
      await helperCall({ op: op, id: id, unit: b.dataset.unit }); toast("Restarted"); loadControl();
    } else if (op === "update" && confirm("Update " + guest.name + "? A snapshot or backup is made first; the container may pause briefly. Docker images are not updated.")) {
      await helperCall({ op: op, id: id }); toast("Update started"); await showJob(id); loadControl();
    } else if (op === "job") { await showJob(id); document.getElementById("outwrap").scrollIntoView({ behavior: "smooth" }); }
  } catch (err) { toast(err.message); }
});
document.getElementById("schform").addEventListener("submit", async e => {
  e.preventDefault(); const f = e.target;
  try { await post("/api/schedule", { op: "add", guest: parseInt(f.guest.value, 10), day: parseInt(f.day.value, 10), time: f.elements.time.value }); toast("Planned"); document.activeElement.blur(); loadControl(); }
  catch (err) { toast(err.message); }
});
document.getElementById("pane-media").addEventListener("click", async e => {
  const b = e.target.closest("button"); if (!b) return;
  if (!confirm((b.dataset.op === "approve" ? "Approve " : "Decline ") + b.dataset.title + "?")) return;
  try { await post("/api/media/request", { id: parseInt(b.dataset.id, 10), op: b.dataset.op, title: b.dataset.title }); toast("Done"); loadMedia(); }
  catch (err) { toast(err.message); }
});
document.getElementById("findBtn").addEventListener("click", openFind);
document.getElementById("findq").addEventListener("input", e => { SEL = 0; HITS = findHits(e.target.value); drawHits(); });
document.getElementById("hits").addEventListener("click", e => { const h = e.target.closest("[data-hit]"); if (h) pick(parseInt(h.dataset.hit, 10)); });
document.querySelectorAll(".overlay").forEach(o => o.addEventListener("click", e => { if (e.target === o) closeOverlays(); }));
document.addEventListener("keydown", e => {
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); openFind(); return; }
  if (e.key === "Escape") { closeOverlays(); if (WALL) setWall(false); return; }
  if (!document.getElementById("find").classList.contains("on")) return;
  if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); SEL = (SEL + (e.key === "ArrowDown" ? 1 : HITS.length - 1)) % (HITS.length || 1); drawHits(); }
  else if (e.key === "Enter") { e.preventDefault(); pick(SEL); }
});
document.getElementById("qrBtn").addEventListener("click", () => {
  const url = location.origin + "/";
  document.getElementById("qrimg").src = "/api/qr?text=" + encodeURIComponent(url);
  document.getElementById("qrtext").textContent = url;
  document.getElementById("qr").classList.add("on");
});
document.getElementById("wallBtn").addEventListener("click", () => setWall(true));
document.getElementById("wallOff").addEventListener("click", () => setWall(false));
document.getElementById("pushBtn").addEventListener("click", enablePush);
document.getElementById("apps").addEventListener("click", e => {
  const b = e.target.closest("button[data-move]");
  if (editing && e.target.closest("a.app")) e.preventDefault();
  if (!b) return;
  e.stopImmediatePropagation();
  const tile = b.closest("[data-tile]"), ids = groupIds(tile);
  saveOrder(moved(ids, b.dataset.mid, ids.indexOf(b.dataset.mid) + parseInt(b.dataset.move, 10)));
}, true);
document.getElementById("apps").addEventListener("dragstart", e => { const t = e.target.closest("[data-tile]"); if (!t || !editing) return; DRAG = t; e.dataTransfer.setData("text/plain", t.dataset.tile); e.dataTransfer.effectAllowed = "move"; });
document.getElementById("apps").addEventListener("dragover", e => { const t = e.target.closest("[data-tile]"); if (DRAG && t && t.parentElement === DRAG.parentElement) e.preventDefault(); });
document.getElementById("apps").addEventListener("drop", e => {
  const t = e.target.closest("[data-tile]"); if (!DRAG || !t || t.parentElement !== DRAG.parentElement) return;
  e.preventDefault();
  const ids = groupIds(t);
  saveOrder(moved(ids, DRAG.dataset.tile, ids.indexOf(t.dataset.tile)));
});
document.getElementById("apps").addEventListener("dragend", () => { DRAG = null; });
document.getElementById("widgetwrap").addEventListener("click", e => {
  const b = e.target.closest("button"); if (!b) return;
  if (b.dataset.wmove) saveWidgets(n => { n.order = moved(n.order, b.dataset.wname, n.order.indexOf(b.dataset.wname) + parseInt(b.dataset.wmove, 10)); });
  else if (b.dataset.whide) saveWidgets(n => { n.hidden.push(b.dataset.whide); });
  else if (b.dataset.wshow) saveWidgets(n => { n.hidden = n.hidden.filter(x => x !== b.dataset.wshow); });
});
setInterval(tickWall, 1000); setInterval(wallEvents, 30000);
if (new URLSearchParams(location.search).has("wall")) setWall(true);
document.getElementById("cfgtext").addEventListener("input", e => { e.target.dataset.touched = "1"; });
document.getElementById("cfgfile").addEventListener("change", async e => {
  const file = e.target.files[0]; if (!file) return;
  try {
    const backup = JSON.parse(await file.text());
    if (confirm("Restore this backup? Current settings are replaced and Labdash restarts.")) await configCall({ op: "restore", backup: backup });
  } catch (err) { toast(err.message); }
  e.target.value = "";
});
document.getElementById("pane-control").addEventListener("click", async e => {
  const b = e.target.closest("button[data-cfg], button[data-upgrade]"); if (!b) return;
  try {
    if (b.dataset.upgrade) { if (confirm("Update Labdash to the newest version? It restarts; a failed update is rolled back.")) { await post("/api/upgrade", {}); toast("Update started"); } }
    else if (b.dataset.cfg === "save" && confirm("Save these settings and restart Labdash?")) await configCall({ op: "save", text: document.getElementById("cfgtext").value });
    else if (b.dataset.cfg === "reset" && confirm("Drop the settings edited in the browser and restart?")) await configCall({ op: "reset" });
  } catch (err) { toast(err.message); }
});
document.getElementById("mutes").addEventListener("click", e => { const b = e.target.closest("button[data-unmute]"); if (b) setAlerts({ op: "unmute", key: b.dataset.unmute }, "Unmuted"); });
document.getElementById("setForm").addEventListener("input", () => settingsDirty = true);
document.getElementById("setForm").addEventListener("submit", e => { e.preventDefault(); setAlerts({ op: "save", quiet_start: sQs.value, quiet_end: sQe.value, summary_time: sSum.value, bundle: sBundle.checked }, "Saved"); });
document.addEventListener("click", e => { if (!e.target.closest("#menu")) document.getElementById("menu").classList.remove("on"); });
document.getElementById("tabs").addEventListener("click", e => { const t = e.target.closest(".tab"); if (t) { history.replaceState(null, "", "#" + t.dataset.tab); showTab(t.dataset.tab); } });
window.addEventListener("hashchange", () => showTab(location.hash.slice(1)));
let savedTab = ""; try { savedTab = localStorage.getItem("tab") || ""; } catch (e) {}
showTab(location.hash.slice(1) || savedTab);

const root = document.documentElement;
// the theme is set by a small script in <head> (saved choice, else the system setting)
document.getElementById("theme").setAttribute("aria-label", "Switch between light and dark theme");

load().then(refreshHist);
// A hidden tab does not poll; it refreshes at once when it becomes visible again.
setInterval(() => { if (!document.hidden) load(); }, REFRESH);
setInterval(() => { if (!document.hidden) refreshHist(); }, 60000);
document.addEventListener("visibilitychange", () => { if (!document.hidden) load(); });

// ===== design refresh (v2.8) =====
const $id = id => document.getElementById(id);

// --- dialog helper (replaces the browser input boxes)
function ask(title, fields, { ok = "OK", text = "", danger = false } = {}) {
  return new Promise(resolve => {
    const dlg = $id("dlg"), form = $id("dlgForm");
    $id("dlgTitle").textContent = title;
    $id("dlgBody").innerHTML = (text ? "<p>" + esc(text) + "</p>" : "") + fields.map(f => {
      const v = f.value == null ? "" : f.value;
      if (f.type === "checkbox") return '<label class="cb"><input type="checkbox" name="' + f.name + '"' + (f.value ? " checked" : "") + "> " + esc(f.label) + "</label>";
      if (f.type === "select") return "<label>" + esc(f.label) + '<select name="' + f.name + '">' + f.options.map(o => '<option value="' + esc(o[0]) + '"' + (String(o[0]) === String(v) ? " selected" : "") + ">" + esc(o[1]) + "</option>").join("") + "</select></label>";
      return "<label>" + esc(f.label) + '<input name="' + f.name + '" type="' + (f.type || "text") + '" value="' + esc(v) + '" placeholder="' + esc(f.placeholder || "") + '"' + (f.required === false ? "" : " required") + " autocomplete=\"off\"></label>";
    }).join("");
    const okBtn = $id("dlgOk"); okBtn.textContent = ok; okBtn.classList.toggle("danger", danger);
    $id("dlgCancel").onclick = () => dlg.close("cancel");
    dlg.onclose = () => {
      const data = dlg.returnValue === "ok" ? Object.fromEntries([...new FormData(form).entries()]) : null;
      if (data) form.querySelectorAll("input[type=checkbox]").forEach(c => { data[c.name] = c.checked; });
      resolve(data);
    };
    dlg.returnValue = "";
    dlg.showModal();
    const first = dlg.querySelector("input:not([type=checkbox]),select"); if (first) first.focus();
  });
}
async function opSend(url, body) {
  try { await post(url, body); load(); } catch (err) { toast(err.message); }
}

// --- one card component
function item(state, name, detail, { act = "", extra = "", col = false, link = "" } = {}) {
  const dot = '<span class="dot ' + (state === "ok" ? "ok" : state === "warn" ? "warn" : state === "off" ? "off" : "") + '"></span>';
  const label = link ? '<a href="' + esc(link) + '" target="_blank" rel="noopener" style="color:inherit;text-decoration:none">' + esc(name) + "</a>" : esc(name);
  return '<div class="item s-' + (state === "off" ? "ok" : state) + (col ? " col" : "") + '"><div class="main"><div class="nm">' + dot + label + "</div>" +
    (detail ? '<div class="dt">' + esc(detail) + "</div>" : "") + extra + "</div>" + (act ? '<div class="act">' + act + "</div>" : "") + "</div>";
}
function strip(u) {
  if (!u || !u.days || !u.days.some(p => p != null)) return "";
  return '<div class="strip" title="Last 30 days: ' + u.d30 + '% up">' + u.days.map(p => '<i class="' + (p == null ? "" : p >= 99.5 ? "g" : p >= 95 ? "y" : "r") + '"></i>').join("") + '</div><div class="strip-l"><span>30 days</span><span>' + u.d30 + "% up</span></div>";
}

// --- map: what runs where
const KIND = { node: "Node", ct: "Container", vm: "VM", host: "Machine" };
function renderAtlas(d) {
  const a = d.atlas, el = document.getElementById("atlas");
  if (!a || !el) return;
  const q = (document.getElementById("mapq").value || "").toLowerCase().split(/\s+/).filter(Boolean);
  const text = r => [r.name, r.id, r.ip, r.kind, KIND[r.kind], r.node, r.note, (r.tags || []).join(" "), (r.ports || []).map(p => p.port + " " + (p.label || "")).join(" "),
    (r.routes || []).map(x => x.domain + " " + x.to).join(" ")].join(" ").toLowerCase();
  const rows = a.rows.filter(r => q.every(w => text(r).includes(w)));
  el.innerHTML = rows.map(r => {
    const state = r.online ? "ok" : r.expected_stopped ? "off" : "bad";
    const head = (KIND[r.kind] || r.kind) + (r.kind === "ct" || r.kind === "vm" ? " " + r.id : "") + (r.node ? " on " + r.node : "") + (r.ip ? " \u00b7 " + r.ip : "");
    const routes = (r.routes || []).map(x => '<a class="chip" href="' + esc(x.url) + '" target="_blank" rel="noopener" title="' + esc(x.to) + '">' + esc(x.domain) + "</a>").join(" ");
    const ports = (r.ports || []).length ? '<span class="note">ports ' + r.ports.map(p => p.port + (p.label ? " " + esc(p.label) : "")).join(", ") + "</span>" : "";
    const bits = [r.protected ? '<span class="note">protected</span>' : "", r.updates ? '<span class="note">' + r.updates + " updates</span>" : "", r.note ? '<span class="note">' + esc(r.note) + "</span>" : ""].filter(Boolean).join(" \u00b7 ");
    return item(state, r.name, head, { col: true, act: (r.kind === "ct" || r.kind === "vm" || r.kind === "host") ? '<button class="btn" data-hist="' + esc(r.name) + '">History</button>' : "", extra: (routes || ports || bits) ? '<div class="dt" style="margin-top:6px;display:flex;gap:8px;flex-wrap:wrap;align-items:center">' + [routes, ports, bits].filter(Boolean).join(" ") + "</div>" : "" });
  }).join("") || '<div class="empty">Nothing matches.</div>';
  const loose = a.loose || [];
  document.getElementById("atlasLoose").innerHTML = loose.length ? '<h2>Routes to an unknown machine</h2><div class="note">The proxy points these names to an address that no machine here uses. Often an old rule.</div>' +
    loose.filter(x => q.every(w => (x.domain + " " + x.to).toLowerCase().includes(w))).map(x => item("warn", x.domain, "points to " + x.to)).join("") : "";
}
document.getElementById("mapq").addEventListener("input", () => DATA && renderAtlas(DATA));

// --- history of one service, and the capacity planner
function showInfo(title, html) {
  const dlg = $id("dlg");
  $id("dlgTitle").textContent = title; $id("dlgBody").innerHTML = html;
  $id("dlgOk").textContent = "Close"; $id("dlgCancel").style.display = "none";
  dlg.onclose = () => { $id("dlgCancel").style.display = ""; };
  dlg.returnValue = ""; dlg.showModal();
}
async function showHistory(name) {
  try {
    const items = (await (await fetch("/api/timeline?about=" + encodeURIComponent(name))).json()).items || [];
    showInfo("History: " + name, items.map(e => '<div class="event"><span class="dot ' + (e.level === "ok" ? "ok" : e.level === "bad" ? "" : e.level === "warn" ? "warn" : "info") + '"></span><div><b>' + esc(e.title) +
      '</b><div class="msg">' + esc(e.text) + '</div></div><span class="when">' + new Date(e.t * 1000).toLocaleString([], { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) + "</span></div>").join("") ||
      '<div class="empty">Nothing recorded for this name in the last 30 days.</div>');
  } catch (e) { toast(e.message); }
}
document.getElementById("atlas").addEventListener("click", e => { const b = e.target.closest("[data-hist]"); if (b) showHistory(b.dataset.hist); });
async function checkCapacity() {
  const ram = $id("capRam").value || 2, disk = $id("capDisk").value || 8, out = $id("capOut");
  try {
    const r = await (await fetch("/api/capacity?ram=" + encodeURIComponent(ram) + "&disk=" + encodeURIComponent(disk))).json();
    if (r.error) { out.innerHTML = '<div class="note">' + esc(r.error) + "</div>"; return; }
    out.innerHTML = r.nodes.map(n => item(n.verdict === "ok" ? "ok" : n.verdict === "tight" ? "warn" : "bad", n.node + ": " + (n.verdict === "ok" ? "fits" : n.verdict === "tight" ? "fits, but tight" : "does not fit"),
      n.reasons.join("; ") + (n.ram_free_gb != null ? " \u00b7 RAM free to limit " + n.ram_free_gb + " GB" + (n.disk_free_gb != null ? ", storage " + n.disk_free_gb + " GB" : "") : ""))).join("") || '<div class="note">No node online.</div>';
  } catch (e) { toast(e.message); }
}
$id("capGo").addEventListener("click", checkCapacity);

// --- configuration editor
async function cfgCall(op) {
  const r = await fetch("/api/configfile", { method: "POST", headers: { "Content-Type": "application/json", "X-Labdash": "1" }, body: JSON.stringify({ op: op, text: $id("cfgText").value }) });
  return r.json();
}
function cfgShow(r) {
  const out = $id("cfgOut");
  out.textContent = (r.ok ? "OK. " : "Problems:\n- " + (r.problems || [r.error]).join("\n- ") + "\n\n") + (r.diff ? (r.diff.length ? "Changes:\n" + r.diff : "No changes.") : "");
  return r;
}
async function loadConfigCard() {
  try {
    const r = await (await fetch("/api/configfile")).json();
    $id("cfgwrap").style.display = r.enabled ? "" : "none";
    $id("cfgBack").style.display = r.enabled && r.backup ? "" : "none";
    return r;
  } catch (e) {}
}
$id("cfgOpen").addEventListener("click", async () => {
  const r = await loadConfigCard();
  if (!r || !r.enabled) return;
  $id("cfgText").value = r.text; $id("cfgOut").textContent = ""; $id("cfged").style.display = "";
});
$id("cfgClose").addEventListener("click", () => { $id("cfged").style.display = "none"; });
$id("cfgCheck").addEventListener("click", async () => { cfgShow(await cfgCall("check")); });
$id("cfgSave").addEventListener("click", async () => {
  const c = cfgShow(await cfgCall("check"));
  if (!c.ok) return;
  if (!c.diff) { toast("Nothing changed"); return; }
  const v = await ask("Save the configuration?", [], { ok: "Save and restart", text: "Labdash restarts in a second to apply it. The previous file is kept." });
  if (!v) return;
  const r = await cfgCall("save");
  if (r.saved) { toast("Saved, restarting..."); setTimeout(() => location.reload(), 9000); } else cfgShow(r);
});
$id("cfgBack").addEventListener("click", async () => {
  const v = await ask("Restore the previous configuration?", [], { ok: "Restore and restart", text: "The file from before the last save is put back." });
  if (!v) return;
  const r = await (await fetch("/api/configfile", { method: "POST", headers: { "Content-Type": "application/json", "X-Labdash": "1" }, body: JSON.stringify({ op: "rollback" }) })).json();
  if (r.saved) { toast("Restored, restarting..."); setTimeout(() => location.reload(), 9000); } else toast((r.problems || [r.error || "failed"])[0]);
});

// --- maintenance window
let MWIN_TIMER = null;
function drawWindow(w) {
  const icon = { waiting: "off", restarting: "warn", done: "ok", failed: "bad", skipped: "off" };
  $id("mwin").innerHTML = w.steps.length ? w.steps.map(s => item(icon[s.state] || "off", s.name, s.state + (s.note ? ": " + s.note : ""))).join("") +
    '<div class="note">' + (w.running ? "Running... alerts are held back for " + w.minutes + " minutes." : w.finished ? "Finished " + new Date(w.finished * 1000).toLocaleTimeString() : "") + "</div>" : "";
}
async function pollWindow() {
  try {
    const w = await (await fetch("/api/maintenance-window")).json();
    $id("mwinwrap").style.display = w.enabled ? "" : "none";
    drawWindow(w);
    if (w.running && !MWIN_TIMER) MWIN_TIMER = setInterval(pollWindow, 4000);
    if (!w.running && MWIN_TIMER) { clearInterval(MWIN_TIMER); MWIN_TIMER = null; load(); }
  } catch (e) {}
}
$id("mwinStart").addEventListener("click", async () => {
  const guests = (DATA.guests || []).filter(g => g.running && !(DATA.protected || []).includes(g.id));
  const fields = [{ name: "minutes", label: "Alerts held back for (minutes)", type: "number", value: 30 }].concat(guests.map(g => ({ name: "g" + g.id, label: g.name + " (" + g.id + ")", type: "checkbox", value: false })));
  const v = await ask("Maintenance window", fields, { ok: "Start", text: "Tick the containers to restart, in the order of the list. Protected containers are not offered." });
  if (!v) return;
  const ids = guests.filter(g => v["g" + g.id]).map(g => g.id);
  try { await post("/api/maintenance-window", { ids: ids, minutes: Number(v.minutes) }); toast("Maintenance window started"); pollWindow(); } catch (err) { toast(err.message); }
});

// --- security feed
const SEVSTATE = { critical: "bad", high: "bad", medium: "warn", low: "off" };
function https(u) { return /^https:\/\//.test(u || "") ? u : ""; }
async function loadSecurity() {
  let r;
  try { r = await (await fetch("/api/security")).json(); } catch (e) { return; }
  const notes = r.notes || [], upd = Object.entries(r.security_updates || {});
  const w = r.web || {}, wrows = [];
  (w.domains || []).forEach(d => { const m = d.mail;
    wrows.push(item(!d.ok ? "warn" : d.days != null && d.days <= 30 ? "bad" : d.days != null && d.days <= 60 ? "warn" : "ok", d.domain + (d.days != null ? " - expires in " + d.days + " days" : d.ok ? " - expiry not published" : " - lookup failed"),
      (d.registered ? "registered " + d.registered : "") + (m ? " · mail: " + (m.issues.length ? m.issues.join(", ") : m.mx.length || m.spf ? "SPF/DMARC fine" : "does not use mail") : ""))); });
  if (w.exposure) { const e = w.exposure; wrows.push(item(e.vulns.length ? "bad" : e.ports.length ? "warn" : "ok", "Public address " + e.ip, e.ports.length ? "visible from the internet: ports " + e.ports.join(", ") + (e.vulns.length ? " · CVEs: " + e.vulns.slice(0, 4).join(", ") : "") : "the internet scanners see no open ports")); }
  $id("webrows").innerHTML = wrows.join("");
  $id("secwrap").style.display = r.enabled || notes.length || upd.length || wrows.length ? "" : "none";
  $id("secnote").textContent = r.enabled ? (r.checked ? "Known CVEs for the versions you run (NVD, CISA exploited list, EPSS). Last check " + new Date(r.checked * 1000).toLocaleString([], { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) + "." : "First check is running...") : "";
  const f = r.findings || [];
  $id("secfind").innerHTML = f.slice(0, 15).map(x => item(x.kev ? "bad" : SEVSTATE[x.severity] || "warn", x.app + " " + x.id + (x.kev ? " - ACTIVELY EXPLOITED" : ""),
    x.severity + (x.score ? " " + x.score : "") + " · " + x.version + (x.epss != null ? " · exploit chance " + x.epss + "%" : "") + " · " + x.summary, { link: x.url })).join("") +
    (f.length > 15 ? '<div class="note">+' + (f.length - 15) + " more</div>" : "");
  $id("secapps").innerHTML = (r.apps || []).map(a => item(!a.version ? "off" : !a.ok ? "warn" : a.count ? "warn" : "ok", a.name + (a.version ? " " + a.version : ""),
    !a.version ? "version unknown" : !a.ok ? "lookup failed, will retry" : a.count ? a.count + " known CVE(s)" : "no known CVEs")).join("");
  $id("secupdwrap").style.display = upd.length ? "" : "none";
  $id("secupd").innerHTML = upd.map(([id, n]) => item("warn", (r.names || {})[id] || id, n + " update(s) from the Debian security archive")).join("");
  $id("secnoteswrap").style.display = notes.length ? "" : "none";
  $id("secnotes").innerHTML = notes.map(n => item(n.security ? "warn" : "off", n.name + " " + n.current + " → " + n.latest + (n.security ? " (mentions a security fix)" : ""), n.notes || "no release notes", { link: https(n.url) })).join("");
  const names = (r.certs || {}).names || [];
  $id("seccertwrap").style.display = names.length ? "" : "none";
  $id("seccerts").innerHTML = names.slice(0, 12).map(c => item(c.new ? "warn" : "ok", c.name + (c.new ? " (new)" : ""), "issued " + c.issued + " · " + c.issuer)).join("");
}

// --- sign-ins
async function loadLogins() {
  try {
    const r = await (await fetch("/api/logins")).json();
    $id("loginwrap").style.display = r.auth ? "" : "none";
    $id("logins").innerHTML = (r.logins || []).slice(0, 12).map(l => item(l.ok ? "ok" : "bad", (l.ok ? "Signed in: " : "Failed: ") + (l.who || "?"),
      l.ip + " \u00b7 " + l.via + " \u00b7 " + new Date(l.ts * 1000).toLocaleString([], { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) +
      (l.agent ? " \u00b7 " + l.agent.replace(/\(.*?\)/g, "").slice(0, 60) : ""))).join("") || "";
  } catch (e) {}
}
$id("revokeBtn").addEventListener("click", async () => {
  const v = await ask("Sign out everywhere?", [], { ok: "Sign out everywhere", danger: true, text: "Every browser session, including this one, has to sign in again. Scripts that use the password directly are not affected." });
  if (!v) return;
  try { await post("/api/sessions/revoke", {}); location.href = "/login"; } catch (err) { toast(err.message); }
});

function renderSites(d) {
  document.getElementById("sites").innerHTML = (d.sites || []).map(s => {
    const worst = s.checks.some(c => c.level === "bad") ? "bad" : s.checks.some(c => c.level === "warn") ? "warn" : "ok";
    const rows = s.checks.map(c => '<div class="sitecheck"><span class="dot ' + (c.level === "ok" ? "ok" : c.level) + '"></span>' + esc(c.name) + '<span class="ms ' + c.level + '-t">' + esc(c.detail) + "</span></div>").join("");
    const del = s.removable ? '<button class="btn" data-rmsite="' + esc(s.name) + '" title="Remove this site">Remove</button>' : "";
    return item(worst, s.name, "", { col: true, link: s.link, act: del, extra: rows + strip((d.uptime || {})["site:" + s.name]) });
  }).join("");
}
function renderBeats(d) {
  $id("beatwrap").style.display = d.heartbeats && d.heartbeats.length ? "block" : "none";
  $id("beats").innerHTML = (d.heartbeats || []).map(b => {
    const state = b.state === "ok" ? "ok" : b.state === "waiting" ? "warn" : "bad";
    const text = b.state === "waiting" ? "waiting for first report" : b.state === "failed" ? "failed " + ago(b.last) : b.state === "late" ? "silent since " + ago(b.last) : "reported " + ago(b.last);
    return item(state, b.name, text);
  }).join("");
}
function renderChecks(d) {
  const rows = [];
  (d.app_updates || []).forEach(u => rows.push(item(!u.ok ? "warn" : u.behind ? "warn" : "ok", u.name, u.ok ? (u.behind ? "update " + u.current + " → " + u.latest : u.current + " · current") : "version unknown")));
  (d.dns || []).forEach(x => rows.push(item(x.ok ? "ok" : "bad", x.name, x.ok ? x.ips[0] + " · " + x.ms + " ms" : "failed: " + x.error)));
  if (d.quorum) rows.push(item(d.quorum.quorate ? "ok" : "bad", "Cluster quorum", d.quorum.quorate ? "yes · " + d.quorum.online + "/" + d.quorum.nodes + " nodes" : "NO QUORUM"));
  $id("chkwrap").style.display = rows.length ? "block" : "none";
  $id("chk").innerHTML = rows.join("");
}
function renderReminders(d) {
  $id("rems").innerHTML = (d.reminders || []).map(r => item(r.done ? "off" : r.due ? "bad" : "ok", r.text,
    r.date + (r.done ? " · done" : r.due ? " · due" : ""),
    { act: (r.done ? "" : '<button class="btn" data-remdone="' + r.id + '">Done</button>') + '<button class="btn" data-remdel="' + r.id + '">Delete</button>' })).join("");
}
function renderMaintenance(d) {
  const until = (d.alert_settings || {}).maintenance_until || 0, box = $id("maint");
  box.style.display = until ? "flex" : "none";
  if (until) box.innerHTML = '<span class="dot warn"></span><span>Maintenance mode: alerts are held back until ' + new Date(until * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) + '. Messages are still logged.</span><button class="btn" id="maintEnd">End now</button>';
  $id("maintBtn").textContent = until ? "End maintenance mode" : "Maintenance mode";
}

// --- actions that open dialogs
$id("addSite").onclick = async () => {
  const v = await ask("Add a website check", [{ name: "name", label: "Name", placeholder: "example.com" }, { name: "url", label: "Address", type: "url", placeholder: "https://" },
    { name: "indexable", label: "Search engines should index this site", type: "checkbox", value: true }], { ok: "Add site" });
  if (v) opSend("/api/sites", { op: "add", name: v.name, url: v.url, indexable: v.indexable });
};
$id("addRem").onclick = async () => {
  const v = await ask("Add a reminder", [{ name: "text", label: "Reminder" }, { name: "date", label: "Date", type: "date", value: new Date(Date.now() + 7 * 864e5).toISOString().slice(0, 10) }], { ok: "Add reminder" });
  if (v) opSend("/api/reminders", { op: "add", text: v.text, date: v.date });
};
document.addEventListener("click", async e => {
  const b = e.target.closest("[data-rmsite],[data-remdone],[data-remdel],#maintEnd"); if (!b) return;
  e.preventDefault();
  if (b.id === "maintEnd") { opSend("/api/alert-settings", { op: "maintenance", minutes: 0 }); toast("Maintenance ended"); }
  else if (b.dataset.rmsite) { if (await ask("Remove website check", [], { text: "Remove " + b.dataset.rmsite + " from the website checks?", ok: "Remove", danger: true })) opSend("/api/sites", { op: "remove", name: b.dataset.rmsite }); }
  else if (b.dataset.remdone) opSend("/api/reminders", { op: "done", id: b.dataset.remdone });
  else if (await ask("Delete reminder", [], { text: "Delete this reminder?", ok: "Delete", danger: true })) opSend("/api/reminders", { op: "delete", id: b.dataset.remdel });
});
$id("maintBtn").onclick = async () => {
  closeMore();
  if (((DATA && DATA.alert_settings) || {}).maintenance_until) { opSend("/api/alert-settings", { op: "maintenance", minutes: 0 }); toast("Maintenance ended"); return; }
  const v = await ask("Maintenance mode", [{ name: "minutes", label: "Hold back alerts for", type: "select", value: 60, options: [[30, "30 minutes"], [60, "1 hour"], [120, "2 hours"], [480, "8 hours"]] }],
    { text: "Messages are still logged; you only stop being notified.", ok: "Start" });
  if (v) { await opSend("/api/alert-settings", { op: "maintenance", minutes: +v.minutes }); toast("Maintenance mode on"); }
};

// --- overflow menu, theme, accent
function closeMore() { $id("moreMenu").hidden = true; $id("moreBtn").setAttribute("aria-expanded", "false"); }
$id("moreBtn").onclick = e => { e.stopPropagation(); const h = !$id("moreMenu").hidden; $id("moreMenu").hidden = h; $id("moreBtn").setAttribute("aria-expanded", String(!h)); };
document.addEventListener("click", e => { if (!e.target.closest(".menuwrap")) closeMore(); });
document.addEventListener("keydown", e => { if (e.key === "Escape") closeMore(); });
$id("moreMenu").addEventListener("click", e => { if (e.target.closest(".btn") && e.target.id !== "maintBtn") closeMore(); });

const THEMES = ["auto", "light", "dark", "contrast"];
function themeMode() { try { return localStorage.getItem("theme") || "auto"; } catch (e) { return "auto"; } }
function applyTheme() {
  const mode = themeMode(), eff = mode === "auto" ? (matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark") : mode;
  root.dataset.theme = eff;
  $id("theme").textContent = "Theme: " + mode;
  $id("theme").setAttribute("aria-label", "Theme: " + mode + ". Click to change (auto, light, dark, high contrast)");
}
$id("theme").onclick = () => { const next = THEMES[(THEMES.indexOf(themeMode()) + 1) % THEMES.length]; try { localStorage.setItem("theme", next); } catch (e) {} applyTheme(); };
matchMedia("(prefers-color-scheme: light)").addEventListener("change", () => { if (themeMode() === "auto") applyTheme(); });
applyTheme();
$id("accents").addEventListener("click", e => {
  const b = e.target.closest("[data-accent]"); if (!b) return;
  root.style.setProperty("--accent", b.dataset.accent);
  try { localStorage.setItem("accent", b.dataset.accent); } catch (err) {}
  $id("accents").querySelectorAll("button").forEach(x => x.classList.toggle("on", x === b));
});
(() => { let a = null; try { a = localStorage.getItem("accent"); } catch (e) {} $id("accents").querySelectorAll("button").forEach(x => x.classList.toggle("on", x.dataset.accent === a)); })();

function renderSince(d) {
  const s = d.since, rows = [];
  if (s && (s.total || s.actions)) {
    const c = s.counts, parts = [c.bad && '<b class="bad-t">' + c.bad + " bad</b>", c.warn && '<b class="warn-t">' + c.warn + " warnings</b>", c.ok && '<b class="ok-t">' + c.ok + " solved</b>", c.info && c.info + " info", s.actions && s.actions + " actions"].filter(Boolean);
    rows.push('<div class="r"><span>Last ' + s.hours + ' hours</span><span>' + parts.join(" · ") + "</span></div>");
    s.latest.forEach(e => rows.push('<div class="r"><span class="' + (e.level === "bad" ? "bad-t" : e.level === "warn" ? "warn-t" : "") + '">' + esc(e.title) + '</span><span class="note">' + new Date(e.t * 1000).toLocaleString(undefined, { weekday: "short", hour: "2-digit", minute: "2-digit" }) + "</span></div>"));
  }
  box("since", rows);
}
function renderUsage(d) {
  const u = d.usage || {}, rows = [], dur = s => s < 90 ? Math.round(s) + " s" : s < 5400 ? Math.round(s / 60) + " min" : (s / 3600).toFixed(1) + " h";
  const o = u.outages;
  if (o) rows.push('<div class="r"><span>Internet, last 30 days</span><span>' + (o.n ? '<b class="warn-t">' + o.n + (o.n === 1 ? " outage" : " outages") + "</b> · " + dur(o.seconds) + " · last " + new Date(o.last[0].start * 1000).toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : '<b class="ok-t">no outages</b>') + "</span></div>");
  (u.traffic || []).forEach(t => rows.push('<div class="r"><span>Traffic ' + esc(t.name) + '</span><span>today ' + smallsize(t.today) + " · 7 days <b>" + smallsize(t.week) + "</b></span></div>"));
  (u.growth || []).forEach(g => rows.push('<div class="r"><span>Disk ' + esc(g.name) + ' <span class="note">since ' + esc(g.since) + "</span></span><span><b>" + (g.bytes > 0 ? "+" : "-") + smallsize(Math.abs(g.bytes)) + "</b></span></div>"));
  (u.playtime || []).forEach(p => rows.push('<div class="r"><span>Minecraft ' + esc(p.player) + '</span><span>today ' + dur(p.today) + " · 7 days <b>" + dur(p.week) + "</b></span></div>"));
  box("usage", rows);
}
function renderRamAdvice(d) {
  const gb = n => (n / 1073741824).toFixed(n % 1073741824 ? 2 : 0) + " GB";
  box("ramadv", (d.ram_advice || []).map(a => '<div class="r"><span>' + esc(a.name) + ' <span class="note">' + esc(a.id) + " · average " + a.avg + "%, peak " + a.peak + "%</span></span><span>" +
    (a.kind === "less" ? gb(a.size) + " could be <b>" + gb(a.suggest) + "</b>" : '<b class="warn-t">tight at ' + gb(a.size) + "</b>") + "</span></div>"));
}

// --- health line on Home
function healthItems(d) {
  const out = [], add = (level, text, target) => out.push({ level, text, target });
  if (d.error) add("bad", "Proxmox: " + d.error.slice(0, 60), "pane-home");
  (d.nodes || []).filter(n => !n.online).forEach(n => add("bad", "Node " + n.name + " offline", "nodes"));
  (d.guests || []).filter(g => !g.running && !g.expected_stopped).forEach(g => add("warn", g.name + " stopped", "pane-server"));
  (d.apps || []).forEach(g => g.items.filter(i => i.ok === false).forEach(i => add("bad", i.name + " down", "apps")));
  (d.hosts || []).filter(h => !h.online).forEach(h => add("bad", h.name + " offline", "pane-server"));
  (d.sites || []).forEach(s => { const bad = s.checks.some(c => c.level === "bad"), warn = s.checks.some(c => c.level === "warn"); if (bad || warn) add(bad ? "bad" : "warn", s.name + (bad ? " problem" : " warning"), "sitewrap"); });
  (d.heartbeats || []).filter(b => b.state === "late" || b.state === "failed").forEach(b => add("bad", "Job " + b.name + " " + b.state, "beatwrap"));
  (d.dns || []).filter(x => !x.ok).forEach(x => add("bad", "DNS " + x.name, "chkwrap"));
  if (d.quorum && !d.quorum.quorate) add("bad", "Cluster has no quorum", "chkwrap");
  (d.certs || []).filter(c => c.days != null && c.days < 14).forEach(c => add(c.days < 7 ? "bad" : "warn", "Certificate " + c.name + " (" + Math.max(0, c.days) + " d)", "pane-server"));
  (d.reminders || []).filter(r => r.due).forEach(r => add("warn", "Reminder: " + r.text, "remwrap"));
  return out;
}
function renderHealth(d) {
  const box = $id("health"); if (!box) return;
  $id("skel") && d && !d.loading && $id("skel").remove();
  const items = healthItems(d), bad = items.filter(i => i.level === "bad").length, level = bad ? "bad" : items.length ? "warn" : "ok";
  const n = (d.apps || []).reduce((a, g) => a + g.items.length, 0);
  if (navigator.setAppBadge) (bad ? navigator.setAppBadge(bad) : navigator.clearAppBadge()).catch(() => {});
  box.style.display = "flex"; box.className = "health h-" + level;
  box.innerHTML = '<span class="dot ' + (level === "ok" ? "ok" : level === "warn" ? "warn" : "") + '"></span><b>' +
    (level === "ok" ? "All systems operational" : bad ? bad + (bad === 1 ? " problem" : " problems") + (items.length > bad ? " and " + (items.length - bad) + " warning" + (items.length - bad === 1 ? "" : "s") : "") : items.length + (items.length === 1 ? " warning" : " warnings")) +
    '</b><span class="note">' + n + " apps · " + (d.sites || []).length + " sites · " + (d.nodes || []).length + ' nodes</span>' +
    (items.length ? '<span class="chips">' + items.slice(0, 8).map(i => '<button class="chip ' + i.level + '-t" data-goto="' + i.target + '">' + esc(i.text) + "</button>").join("") + "</span>" : "");
}
document.addEventListener("click", e => {
  const b = e.target.closest("[data-goto]"); if (!b) return;
  const t = $id(b.dataset.goto); if (!t) return;
  const pane = t.closest(".pane"); if (pane) showTab(pane.id.replace("pane-", ""));
  const sec = t.closest(".sec"); if (sec) sec.classList.remove("collapsed");
  t.scrollIntoView({ behavior: "smooth", block: "start" });
});

// --- collapsible sections with a status pill
function secKey(h) { return (h.closest(".pane") || {}).id + ":" + h.firstChild.textContent.trim() || h.textContent.trim(); }
function initSections() {
  let saved = {}; try { saved = JSON.parse(localStorage.getItem("collapsed") || "{}"); } catch (e) {}
  document.querySelectorAll(".pane").forEach(pane => {
    [...pane.querySelectorAll("h2")].forEach(h => {
      if (h.closest(".overlay,dialog,#wall")) return;
      let sec;
      if (h.parentElement === pane) {
        sec = document.createElement("div"); sec.className = "sec";
        pane.insertBefore(sec, h);
        let n = h; while (n && (n === h || (n.tagName !== "H2" && !(n.firstElementChild && n.firstElementChild.tagName === "H2")))) { const next = n.nextElementSibling; sec.appendChild(n); n = next; }
      } else if (h.parentElement.firstElementChild === h) { sec = h.parentElement; sec.classList.add("sec"); }
      else return;
      h.classList.add("sech"); h.tabIndex = 0; h.setAttribute("role", "button");
      const key = secKey(h);
      const car = document.createElement("span"); car.className = "car"; car.textContent = "▼"; h.prepend(car);
      const sp = document.createElement("span"); sp.className = "sp"; h.append(sp);
      const set = c => { sec.classList.toggle("collapsed", c); h.setAttribute("aria-expanded", String(!c)); };
      set(!!saved[key]);
      const toggle = () => { const c = !sec.classList.contains("collapsed"); set(c); try { const s = JSON.parse(localStorage.getItem("collapsed") || "{}"); if (c) s[key] = 1; else delete s[key]; localStorage.setItem("collapsed", JSON.stringify(s)); } catch (e) {} };
      h.addEventListener("click", e => { if (e.target.closest("button,a,input")) return; toggle(); });
      h.addEventListener("keydown", e => { if ((e.key === "Enter" || e.key === " ") && e.target === h) { e.preventDefault(); toggle(); } });
    });
  });
}
function updateSections() {
  document.querySelectorAll(".sec").forEach(sec => {
    const sp = sec.querySelector(":scope > h2 .sp"); if (!sp) return;
    const body = [...sec.children].filter(c => c.tagName !== "H2");
    const q = sel => body.reduce((a, c) => a + [...c.querySelectorAll(sel)].filter(x => !x.closest(".sitecheck")).length, 0);
    const bad = q(".dot:not(.ok):not(.warn):not(.off)"), warn = q(".dot.warn"), ok = q(".dot.ok");
    sp.innerHTML = bad ? '<span class="bad-t">' + bad + (bad === 1 ? " problem" : " problems") + "</span>" : warn ? '<span class="warn-t">' + warn + (warn === 1 ? " warning" : " warnings") + "</span>" : sec.classList.contains("collapsed") && ok ? '<span class="ok-t">' + ok + " ok</span>" : "";
  });
}
initSections();
