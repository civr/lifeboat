"use strict";
const $ = (s, r = document) => r.querySelector(s);
const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

// html`` escapes every value, except results of html`` itself. Names come from Proxmox and are not trusted.
class Safe { constructor(s) { this.s = s; } }
const esc = v => v instanceof Safe ? v.s : Array.isArray(v) ? v.map(esc).join("")
  : v === null || v === undefined || v === false ? "" : String(v).replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`);
const html = (parts, ...values) => new Safe(parts.reduce((out, p, i) => out + esc(values[i - 1]) + p));
const put = (el, content) => { el.innerHTML = esc(content); };

let S = null, view = "vms", picked = {}, filter = "", timer = null, runInfo = null;

async function api(path, body, method) {
  const res = await fetch("/api/" + path, {
    method: method || (body ? "POST" : "GET"),
    headers: { "Content-Type": "application/json" }, body: body ? JSON.stringify(body) : undefined });
  const data = await res.json().catch(() => ({}));
  if (res.ok) return data;
  if (res.status === 401 && path !== "login") showLogin();
  const d = data.detail;
  throw new Error(Array.isArray(d) ? d.map(e => `${e.loc.at(-1)}: ${e.msg}`).join("; ") : d || `Error ${res.status}`);
}

function toast(text, bad) {
  const t = $("#toast");
  t.textContent = text; t.className = bad ? "bad" : "";
  clearTimeout(toast.t); toast.t = setTimeout(() => { t.textContent = ""; }, bad ? 9000 : 4000);
}

// ---------- formatting ----------
const when = t => t ? new Date(t * 1000).toLocaleString("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit",
  year: new Date(t * 1000).getFullYear() === new Date().getFullYear() ? undefined : "numeric" }) : "–";
const size = n => { let u = 0; while (n >= 1024 && u < 4) { n /= 1024; u++; } return `${n.toFixed(n < 10 && u ? 1 : 0)} ${["B", "KiB", "MiB", "GiB", "TiB"][u]}`; };
const took = r => { if (!r.started) return "–"; const s = Math.round((r.finished || Date.now() / 1000) - r.started);
  return s < 60 ? `${s} s` : s < 3600 ? `${Math.floor(s / 60)} min` : `${Math.floor(s / 3600)} h ${Math.floor(s % 3600 / 60)} min`; };
const STATUS = { ok: ["Success", "ok"], warning: ["Warning", "warn"], failed: ["Failed", "bad"], cancelled: ["Stopped", ""],
  running: ["Running", "run"], queued: ["Waiting", "run"], pending: ["Waiting", ""] };
const PROTECTION = { ok: ["Protected", "ok"], stale: ["Backup is old", "warn"], nojob: ["No active job", "warn"], none: ["No backup", "bad"] };
const tag = (map, key) => html`<span class="tag ${map[key][1]}">${map[key][0]}</span>`;
const active = r => r && (r.status === "running" || r.status === "queued");
const serverName = id => S.servers.find(s => s.id === id)?.name || "–";
const keepText = k => ["last", "daily", "weekly", "monthly"].filter(x => k[x]).map(x => `${k[x]} ${x}`).join(", ");
const daysText = d => d.length === 7 ? "Every day" : d.map(x => DAYS[x]).join(", ");
const pointKey = p => p.server_id + "|" + p.volid;

// ---------- views: columns, rows and the actions in the ribbon ----------
const VIEWS = {
  vms: {
    title: "Virtual machines", key: v => v.server_id + "|" + v.vmid, list: () => S.vms, search: v => `${v.name} ${v.vmid} ${v.server}`,
    top: () => { const n = f => S.vms.filter(f).length; const none = n(v => v.protection === "none");
      return html`<div class="sum"><div><b>${n(v => v.protection === "ok")}</b> of ${S.vms.length} protected</div>
        <div class="${none ? "bad" : ""}"><b>${none}</b> without a backup</div>
        <div><b>${n(v => v.last && !v.offhost)}</b> with backups only on the host itself</div>
        <div><b>${n(v => v.test?.status === "ok")}</b> passed a restore test</div></div>`; },
    head: ["Name", "ID", "Host", "Status", "Last backup", "Last restore test", "Jobs"],
    cells: v => [html`${v.name}<div class="sub">${v.type === "lxc" ? "Container" : "VM"}, ${v.status}</div>`, v.vmid, v.server,
      html`${tag(PROTECTION, v.protection)}${v.last && !v.offhost ? html`<div class="sub">Only on the host itself</div>` : ""}`,
      when(v.last), v.test ? html`${tag(STATUS, v.test.status)}<div class="sub">${when(v.test.finished)}</div>` : "Never", v.jobs.join(", ") || "–"],
    empty: () => S.servers.length ? "There are no VMs on these hosts." : VIEWS.servers.empty(),
    detail: v => { const pts = S.points.filter(p => p.server_id === v.server_id && p.vmid === v.vmid);
      return [v.name, html`${v.test ? html`<p style="padding:0 16px" class="sub">Last restore test: ${v.test.message}</p>` : ""}${pts.length ? html`<table><tr><th>Restore point<th>Storage<th class="num">Size</tr>
        ${pts.map(p => html`<tr><td class="time">${when(p.time)}<td>${p.storage}<td class="num">${size(p.size)}</tr>`)}</table>` : html`<div class="empty">No restore points yet.</div>`}`]; },
    actions: v => [["new-job", "Back up with a new job", true, "primary"], ["to-points", "Show restore points", v]] },
  jobs: {
    title: "Jobs", key: j => j.id, list: () => S.jobs,
    head: ["Name", "Host", "VMs", "Schedule", "Storage", "Keeps", "Last result", "Next run"],
    cells: j => [j.name, serverName(j.server_id), j.vmids ? j.vmids.length : "All", html`${daysText(j.days)}<div class="sub">${j.time}</div>`,
      html`${j.storage}${j.test_storage ? html`<div class="sub">With restore test</div>` : ""}`, keepText(j.keep),
      j.last ? html`${tag(STATUS, j.last.status)}<div class="sub">${when(j.last.finished || j.last.started)}</div>` : "Never run",
      j.enabled ? when(j.next_run) : "Disabled"],
    empty: () => "No jobs yet. A job backs up the VMs you choose, on a schedule.",
    detail: j => j.last && runDetail(j.last.id),
    actions: j => [["new-job", "New job", true, "primary"], ["run-job", "Run now", j && !active(j.last)], ["stop-run", "Stop", j && active(j.last)],
      ["edit-job", "Edit", j && !active(j.last)], ["toggle-job", j && !j.enabled ? "Enable" : "Disable", j && !active(j.last)], ["del-job", "Delete", j && !active(j.last), "danger"]] },
  points: {
    title: "Restore points", key: pointKey, list: () => S.points, search: p => `${p.name} ${p.vmid} ${p.storage} ${p.server}`,
    head: ["VM", "ID", "Made on", "Size", "Storage", "Host", ""], num: [3],
    cells: p => [p.name || "Unknown", p.vmid, when(p.time), size(p.size), p.storage, p.server, p.protected ? html`<span class="tag">Protected</span>` : ""],
    empty: () => "No backups found on the connected storage.",
    actions: p => [["restore", "Restore", p, "primary"], ["test", "Test restore", p], ["del-point", "Delete", p && !p.protected, "danger"]] },
  storage: {
    title: "Storage", key: s => s.server_id + "|" + s.storage,
    list: () => S.servers.flatMap(v => v.storages.filter(s => s.content.includes("backup")).map(s => ({ ...s, server_id: v.id, server: v.name }))),
    head: ["Name", "Type", "Host", "Used", "Free", ""], num: [4],
    cells: s => [s.storage, s.type.toUpperCase(), s.server,
      s.total ? html`<div class="bar"><i class="${s.used / s.total > .9 ? "full" : ""}" style="width:${Math.round(s.used / s.total * 100)}%"></i></div><div class="sub">${size(s.used)} of ${size(s.total)}</div>` : "–",
      s.total ? size(s.total - s.used) : "–",
      !s.available ? html`<span class="tag bad">Not available</span>` : s.remote ? html`<span class="tag ok">Separate from host</span>` : html`<span class="tag warn">On the host itself</span>`],
    empty: () => S.servers.length ? "No backup storage yet. Connect a NAS share or a USB disk." : VIEWS.servers.empty(),
    actions: s => [["add-storage", "Connect storage", S.servers.length, "primary"], ["del-storage", "Disconnect", s, "danger"]] },
  servers: {
    title: "Hosts", key: s => s.id, list: () => S.servers,
    head: ["Name", "Nodes", "VMs", "Connection"],
    top: () => html`<div class="sum"><div>Hosts come from Nimbus at ${S.nimbus.url}. Add or remove them there.</div></div>`,
    cells: s => [s.name, Object.keys(s.nodes).join(", ") || "–", S.vms.filter(v => v.server_id === s.id).length,
      S.nimbus.problem ? html`<span class="tag">Unknown</span>` : s.error ? html`<span class="tag bad">Problem</span><div class="sub">${s.error}</div>` : html`<span class="tag ok">Connected</span>`],
    empty: () => S.nimbus.url ? "Nimbus has no active Proxmox hosts. Add one in Nimbus first." : null,
    actions: () => [["nimbus", S.nimbus.url ? "Change Nimbus connection" : "Connect Nimbus", true, S.nimbus.url ? "" : "primary"]] },
  history: {
    title: "History", key: r => r.id, list: () => S.runs, search: r => r.title,
    head: ["Name", "Type", "Result", "Started", "Duration", "Progress"],
    cells: r => [r.title, { backup: "Backup", restore: "Restore", test: "Restore test" }[r.kind], tag(STATUS, r.status), when(r.started || r.queued), took(r), `${r.done} of ${r.total}`],
    empty: () => "Nothing has run yet.",
    detail: r => runDetail(r.id),
    actions: r => [["stop-run", "Stop", active(r)]] },
  settings: { title: "Settings", list: () => [], actions: () => [] },
};

function runDetail(id) {
  if (runInfo?.id !== id) { loadRun(id); return ["Loading", ""]; }
  const r = runInfo;
  return [html`${r.title} ${tag(STATUS, r.status)}`, html`${r.items.length ? html`<table><tr><th>VM<th>Action<th>Result<th>Duration<th>Message</tr>${r.items.map(i =>
    html`<tr><td>${i.name}<td>${{ backup: "Backup", restore: "Restore", test: "Restore test" }[i.kind]}<td>${tag(STATUS, i.status)}<td class="time">${took(i)}<td>${i.message}</tr>`)}</table>` : ""}<pre>${r.log || "No log yet."}</pre>`];
}
async function loadRun(id) {
  if (loadRun.busy === id) return;
  loadRun.busy = id;
  try { runInfo = await api("runs/" + id); render(); } catch (e) { toast(e.message, true); } finally { loadRun.busy = null; }
}

const current = () => { const v = VIEWS[view]; return v.key && v.list().find(x => String(v.key(x)) === picked[view]); };

function render() {
  if (!S) return;
  if (!$(".shell")) {
    put($("#app"), html`<div class="shell"><aside class="side"><div class="brand"><img src="icon.svg" alt=""><span>Lifeboat</span></div>
      <nav aria-label="Main"></nav><div class="foot"><button data-act="logout">Sign out</button></div></aside>
      <main class="main"><div class="ribbon"></div><div class="body"></div><section class="detail" hidden aria-label="Details"></section></main></div>`);
  }
  const v = VIEWS[view], sel = current();
  const running = S.runs.filter(active).length;
  const counts = { jobs: S.jobs.length, vms: S.vms.length, points: S.points.length, history: running ? `${running} running` : "" };
  put($(".side nav"), Object.entries(VIEWS).map(([k, x]) => html`<button data-view="${k}" ${k === view ? new Safe('aria-current="page"') : ""}>${x.title}<span class="count">${counts[k]}</span></button>`));

  const focus = document.activeElement?.id === "filter";
  const caret = focus && document.activeElement.selectionStart;
  put($(".ribbon"), html`<h1>${v.title}</h1>${v.actions(sel).map(([act, text, on, cls]) =>
    html`<button class="btn ${cls}" data-act="${act}" ${on ? "" : new Safe("disabled")}>${text}</button>`)}<span class="grow"></span>
    ${v.search ? html`<input id="filter" type="search" placeholder="Search" aria-label="Search" style="width:180px" value="${filter}">` : ""}
    ${view !== "settings" ? html`<button class="btn" data-act="refresh">Refresh</button>` : ""}`);
  if (focus) { $("#filter").focus(); $("#filter").setSelectionRange(caret, caret); }

  if (view === "settings") { if (!$(".settings")) put($(".body"), settingsPage()); $(".detail").hidden = true; return; }

  const items = v.list().filter(x => !filter || !v.search || v.search(x).toLowerCase().includes(filter.toLowerCase()));
  const problems = view === "servers" ? [] : S.servers.filter(s => s.error);
  const none = v.list().length ? "Nothing matches your search." : v.empty();
  const shown = items.slice(0, 500);
  put($(".body"), html`${S.nimbus.problem ? html`<div class="notice bad">${S.nimbus.problem}</div>` : ""}${problems.map(s => html`<div class="notice bad">${s.name}: ${s.error}</div>`)}
    ${v.top && v.list().length ? v.top() : ""}
    ${items.length ? html`<table><thead><tr>${v.head.map((h, i) => html`<th class="${v.num?.includes(i) ? "num" : ""}">${h}</th>`)}</tr></thead><tbody>
      ${shown.map(x => html`<tr class="pick" tabindex="0" data-key="${v.key(x)}" aria-selected="${String(v.key(x)) === picked[view]}">${v.cells(x).map((c, i) => html`<td class="${v.num?.includes(i) ? "num" : ""}">${c}</td>`)}</tr>`)}</tbody></table>
      ${items.length > 500 ? html`<div class="empty">Showing the newest 500 of ${items.length}. Search to narrow it down.</div>` : ""}`
      : html`<div class="empty">${none ? html`<p>${none}</p>` : html`<p>Connect Lifeboat to Nimbus to see your Proxmox hosts and make backups.</p><button class="btn primary" data-act="nimbus">Connect Nimbus</button>`}</div>`}`);
  const d = sel && v.detail?.(sel), box = $(".detail");
  box.hidden = !d;
  if (d) { const y = box.scrollTop; put(box, html`<header><strong>${d[0]}</strong></header>${d[1]}`); box.scrollTop = y; }
}

async function refresh(fresh) {
  clearTimeout(timer);
  try {
    S = await api("state" + (fresh ? "?fresh=true" : ""));
    if (runInfo) runInfo = await api("runs/" + runInfo.id).catch(() => null);
    render();
  } catch (e) { if (S) toast(e.message, true); if (!S) return; }
  timer = setTimeout(refresh, S.runs.some(active) ? 3000 : 20000);
}

function showLogin() {
  clearTimeout(timer); S = null; $("#dialog").close();
  put($("#app"), html`<div class="login"><form id="login"><div class="brand"><img src="icon.svg" alt="">Lifeboat</div>
    <label class="field"><span>Password</span><input name="password" type="password" autocomplete="current-password" required autofocus>
    <small>The first password is in the container log: docker compose logs lifeboat</small></label>
    <div class="error" role="alert"></div><button class="btn primary">Sign in</button></form></div>`);
}

const settingsPage = () => html`<div class="settings">
  <form id="webhook"><h2>Notifications</h2><label class="field"><span>Webhook address</span><input name="url" type="url" value="${S.webhook}" placeholder="http://homeassistant:8123/api/webhook/…">
  <small>Lifeboat sends title, status and message here when a run fails or has warnings. A Home Assistant webhook works. Leave empty to turn it off.</small></label><button class="btn">Save</button></form>
  <form id="password"><h2>Password</h2><label class="field"><span>Current password</span><input name="current" type="password" autocomplete="current-password" required></label>
  <label class="field"><span>New password</span><input name="new" type="password" autocomplete="new-password" minlength="10" required><small>At least 10 characters. You sign in again afterwards.</small></label><button class="btn">Change password</button></form></div>`;

// ---------- dialogs ----------
function dialog(title, fields, button, submit, danger) {
  const d = $("#dialog");
  put(d, html`<form><header>${title}</header><div class="fields">${fields}<div class="error" role="alert"></div></div>
    <footer><button type="button" class="btn" data-act="close">Cancel</button><button class="btn ${danger ? "danger" : "primary"}">${button}</button></footer></form>`);
  $("form", d).onsubmit = async e => {
    e.preventDefault();
    const go = e.submitter || $("footer .btn:last-child", d); go.disabled = true; $(".error", d).textContent = "";
    try { if (await submit(new FormData(e.target), e.target) !== false) { d.close(); await refresh(true); } }
    catch (err) { $(".error", d).textContent = err.message; $(".error", d).scrollIntoView({ block: "nearest" }); }
    go.disabled = false;
  };
  if (!d.open) d.showModal();
}
const field = (label, name, value = "", hint, attrs = "") => html`<label class="field"><span>${label}</span><input name="${name}" value="${value}" ${new Safe(attrs)}>${hint ? html`<small>${hint}</small>` : ""}</label>`;
const select = (label, name, options, value, hint) => html`<label class="field"><span>${label}</span><select name="${name}">${options.map(([v, t]) =>
  html`<option value="${v}" ${String(v) === String(value) ? new Safe("selected") : ""}>${t}</option>`)}</select>${hint ? html`<small>${hint}</small>` : ""}</label>`;
const check = (label, name, on, value = "1", type = "checkbox") => html`<label class="check"><input type="${type}" name="${name}" value="${value}" ${on ? new Safe("checked") : ""}><span>${label}</span></label>`;
const confirm = (title, text, button, go) => dialog(title, html`<p>${text}</p>`, button, go, true);
const serverOptions = () => S.servers.map(s => [s.id, s.name]);
const vmStorages = (sid, type, node) => S.servers.find(s => s.id === sid).storages.filter(s => s.available && s.content.includes(type === "lxc" ? "rootdir" : "images") && (!node || s.nodes.includes(node)));
const storageText = s => `${s.storage} (${size(s.total - s.used)} free)`;

function nimbusDialog() {
  const url = S.nimbus.url;
  dialog(url ? "Change Nimbus connection" : "Connect Nimbus", html`
    ${field("Address of Nimbus", "url", url, "", 'type="url" required placeholder="https://nimbus.example.com"')}
    ${field("API token", "token", "", html`${url ? "Leave empty to keep the current token. " : ""}Make it in Nimbus under Settings > API Tokens, with access "Backups only".`, `type="password" autocomplete="off" placeholder="nbt_…" ${url ? "" : "required"}`)}`,
    url ? "Save" : "Connect", async f => {
    const { hosts } = await api("nimbus", { url: f.get("url").trim(), token: f.get("token").trim() });
    toast(hosts === 1 ? "Connected, 1 host found" : `Connected, ${hosts} hosts found`);
  });
}

function storageDialog() {
  dialog("Connect storage", html`${select("Host", "server_id", serverOptions())}
    ${select("Type", "type", [["nfs", "NFS export on a NAS"], ["cifs", "SMB share on a NAS or Windows"], ["dir", "Disk mounted on the Proxmox host, such as USB"]])}
    ${field("Name", "name", "", "Letters, numbers, dots and dashes. This name also shows up in Proxmox.", "required")}<div id="by-type"></div>
    <p class="hint">Proxmox writes to the storage directly. Lifeboat passes on the password but does not keep it.</p>`, "Connect", async f => {
    await api("storages", { ...Object.fromEntries(f), server_id: +f.get("server_id") }); toast("Storage connected");
  });
  const draw = () => { const t = $("#dialog [name=type]").value;
    put($("#by-type"), t === "dir" ? field("Folder", "path", "", "This must be the mount point itself. If the disk is missing, backups fail instead of filling the system disk.", 'required placeholder="/mnt/backup"')
      : html`${field("Address of the NAS", "server", "", "", "required")}${t === "nfs" ? field("Export", "path", "", "", 'required placeholder="/volume1/backup"')
        : html`${field("Share", "path", "", "Only the share name, without slashes.", "required")}<div class="row">${field("User name", "username", "", "", 'autocomplete="off"')}${field("Password", "password", "", "", 'type="password" autocomplete="off"')}</div>${field("Domain (optional)", "domain")}`}`); };
  $("#dialog [name=type]").onchange = draw; draw();
}

function jobDialog(old, preset) {
  if (!S.servers.length) return S.nimbus.url ? toast("There are no Proxmox hosts to back up yet", true) : nimbusDialog();
  const j = old || { name: "", server_id: preset?.server_id || S.servers[0].id, vmids: preset ? [preset.vmid] : null, days: [0, 1, 2, 3, 4, 5, 6], time: "01:30",
    keep: { last: 0, daily: 7, weekly: 4, monthly: 3 }, mode: "snapshot", compress: "zstd", enabled: true };
  dialog(old ? "Edit job" : "New backup job", html`${field("Name", "name", j.name, "", "required maxlength=60")}
    ${select("Host", "server_id", serverOptions(), j.server_id)}
    <fieldset><legend>What to back up</legend>${check("Every VM on this host, including new ones", "all", !j.vmids, "1", "radio")}${check("Only the VMs I choose", "all", !!j.vmids, "", "radio")}
      <div class="list" id="vm-list"></div><small class="hint">To skip one disk of a VM, such as a media disk, turn off Backup on that disk in Proxmox.</small></fieldset>
    <div id="job-storage"></div>
    <fieldset><legend>Schedule</legend><div class="checks">${DAYS.map((d, i) => check(d, "days", j.days.includes(i), i))}</div>
      <input type="time" name="time" value="${j.time}" required aria-label="Time" style="width:130px;margin-top:6px"></fieldset>
    <fieldset><legend>How many backups to keep per VM</legend><div class="row">${[["last", "Latest"], ["daily", "Daily"], ["weekly", "Weekly"], ["monthly", "Monthly"]].map(([k, t]) => field(t, k, j.keep[k], "", 'type="number" min="0" max="1000" required'))}</div>
      <small class="hint">After each backup, Proxmox deletes older ones of that VM on this storage. That includes backups made outside Lifeboat, unless they are protected.</small></fieldset>
    <div class="row">${select("Mode", "mode", [["snapshot", "Snapshot: VM keeps running"], ["suspend", "Suspend: short pause"], ["stop", "Stop: shut down during backup"]], j.mode)}
    ${select("Compression", "compress", [["zstd", "Zstandard (recommended)"], ["lzo", "LZO"], ["gzip", "Gzip"], ["0", "None"]], j.compress)}</div>
    ${check("Run on this schedule", "enabled", j.enabled)}`, old ? "Save" : "Create job", async f => {
    const all = !!f.get("all");
    await api("jobs" + (old ? "/" + old.id : ""), { name: f.get("name").trim(), server_id: +f.get("server_id"), storage: f.get("storage") || "", vmids: all ? null : f.getAll("vmids").map(Number),
      days: f.getAll("days").map(Number), time: f.get("time").slice(0, 5), keep: Object.fromEntries(["last", "daily", "weekly", "monthly"].map(k => [k, +f.get(k)])),
      mode: f.get("mode"), compress: f.get("compress"), test_storage: f.get("test_storage") || null, enabled: !!f.get("enabled") }, old ? "PUT" : "POST");
    view = "jobs"; toast(old ? "Job saved" : "Job created");
  });
  const box = $("#dialog"), draw = () => {
    const sid = +$("[name=server_id]", box).value, srv = S.servers.find(s => s.id === sid);
    put($("#vm-list"), S.vms.filter(v => v.server_id === sid).map(v => check(`${v.name} (${v.vmid})`, "vmids", j.server_id === sid && j.vmids?.includes(v.vmid), v.vmid)));
    const targets = srv.storages.filter(s => s.content.includes("backup")).sort((a, b) => b.remote - a.remote);
    put($("#job-storage"), html`${targets.length ? select("Save backups on", "storage", targets.map(s => [s.storage, storageText(s) + (s.remote ? "" : ", on the host itself")]), j.storage, "Choose storage outside the host. If the host breaks, backups on its own disks are gone too.") : html`<div class="notice" style="margin:12px 0 0">This host has no backup storage. Connect one under Storage first.</div>`}
      ${select("Restore test after each run", "test_storage", [["", "No test"], ...vmStorages(sid, "qemu").map(s => [s.storage, `Yes, restore temporarily to ${storageText(s)}`])], j.test_storage || "", "Restores one VM per run to a temporary copy without network, boots it, checks it and removes it. The VMs take turns.")}`);
    pick();
  }, pick = () => { $("#vm-list").hidden = $("[name=all]", box).checked; };
  $("[name=server_id]", box).onchange = draw; box.querySelectorAll("[name=all]").forEach(r => { r.onchange = pick; }); draw();
}

async function restoreDialog(p) {
  const { id } = await api(`servers/${p.server_id}/nextid`), srv = S.servers.find(s => s.id === p.server_id);
  const free = !S.vms.some(v => v.server_id === p.server_id && v.vmid === p.vmid);
  const nodes = p.shared ? Object.keys(srv.nodes).filter(n => srv.nodes[n].online) : [p.node];
  dialog(`Restore ${p.name || "VM " + p.vmid}`, html`<p class="sub">Backup of ${when(p.time)}, ${size(p.size)}. It is restored as a new VM. Existing VMs are never overwritten.</p>
    ${field("VM ID", "new_id", free ? p.vmid : id, free ? "The original ID is free, so it is filled in." : `The original VM ${p.vmid} still exists, so this is the next free ID.`, 'type="number" min="100" required')}
    ${select("Node", "node", nodes.map(n => [n, n]), p.node)}
    ${select("Restore to storage", "storage", vmStorages(p.server_id, p.type).map(s => [s.storage, storageText(s)]))}
    <div style="margin-top:12px">${check("Disconnect the network. Keep this on while the original is running, otherwise both use the same IP address.", "disconnect", !free)}${check("Start the VM after the restore", "power_on", false)}</div>`, "Restore", async f => {
    const { run } = await api("points/restore", { server_id: p.server_id, volid: p.volid, node: f.get("node"), new_id: +f.get("new_id"), storage: f.get("storage") || "", disconnect: !!f.get("disconnect"), power_on: !!f.get("power_on") });
    showRun(run);
  });
}
const showRun = id => { view = "history"; filter = ""; picked.history = String(id); runInfo = null; };

// ---------- actions ----------
const ACTIONS = {
  refresh: () => refresh(true), close: () => $("#dialog").close(),
  logout: async () => { await api("logout", {}); showLogin(); },
  nimbus: nimbusDialog,
  "add-storage": storageDialog,
  "del-storage": s => confirm("Disconnect storage", `${s.storage} is disconnected from Proxmox on ${s.server}. The files on it stay.`, "Disconnect", () => api(`storages/${s.server_id}/${encodeURIComponent(s.storage)}`, null, "DELETE")),
  "new-job": s => jobDialog(null, view === "vms" ? s : null), "edit-job": j => jobDialog(j),
  "run-job": async j => { await api(`jobs/${j.id}/run`, {}); await refresh(); },
  "toggle-job": async j => { const { id, last, next_run, storage_ref, ...body } = j; await api("jobs/" + id, { ...body, enabled: !j.enabled }, "PUT"); await refresh(); },
  "del-job": j => confirm("Delete job", `${j.name} stops running. Backups it already made stay.`, "Delete", () => api("jobs/" + j.id, null, "DELETE")),
  "stop-run": async x => { await api(`runs/${view === "jobs" ? x.last.id : x.id}/stop`, {}); toast("Stopping"); },
  "to-points": v => { view = "points"; filter = v.name; render(); },
  restore: restoreDialog,
  test: p => { const targets = vmStorages(p.server_id, p.type, p.node);
    dialog(`Test restore of ${p.name || "VM " + p.vmid}`, html`<p>Lifeboat restores this backup to a temporary VM without network, boots it, checks it and removes it again. The original VM is not touched.</p>${select("Temporary storage", "storage", targets.map(s => [s.storage, storageText(s)]))}`, "Start test", async f => {
      showRun((await api("points/test", { server_id: p.server_id, volid: p.volid, storage: f.get("storage") || "" })).run); }); },
  "del-point": p => confirm("Delete restore point", `The backup of ${p.name || "VM " + p.vmid} made on ${when(p.time)} is deleted for good. This cannot be undone.`, "Delete", () => api("points/delete", { server_id: p.server_id, volid: p.volid })),
};

document.addEventListener("click", async e => {
  const b = e.target.closest("[data-act],[data-view],[data-key]");
  if (!b) return;
  if (b.dataset.view) { view = b.dataset.view; filter = ""; $(".body").scrollTop = 0; put($(".body"), ""); return render(); }
  if (b.dataset.key) { picked[view] = b.dataset.key; return render(); }
  try { await ACTIONS[b.dataset.act](current()); } catch (err) { toast(err.message, true); }
});
document.addEventListener("keydown", e => {
  if (e.key === "Enter" && e.target.dataset?.key) { picked[view] = e.target.dataset.key; render(); $(`[data-key="${CSS.escape(picked[view])}"]`)?.focus(); }
});
document.addEventListener("input", e => { if (e.target.id === "filter") { filter = e.target.value; render(); } });
document.addEventListener("submit", async e => {
  const id = e.target.id;
  if (!["login", "webhook", "password"].includes(id)) return;
  e.preventDefault();
  const body = Object.fromEntries(new FormData(e.target));
  try {
    await api(id, body);
    if (id === "login") { put($("#app"), html`<div class="empty">Loading servers</div>`); await refresh(); }
    else if (id === "password") { showLogin(); toast("Password changed"); }
    else { S.webhook = body.url; toast("Saved"); }
  } catch (err) { const box = $(".error", e.target); if (box) box.textContent = err.message; else toast(err.message, true); }
});
refresh();
