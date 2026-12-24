"use strict";
const $ = (s, r = document) => r.querySelector(s);
const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

// html`` escapes every value, except results of html`` itself. Names come from Proxmox and are not trusted.
class Safe { constructor(s) { this.s = s; } }
const esc = v => v instanceof Safe ? v.s : Array.isArray(v) ? v.map(esc).join("")
  : v === null || v === undefined || v === false ? "" : String(v).replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`);
const html = (parts, ...values) => new Safe(parts.reduce((out, p, i) => out + esc(values[i - 1]) + p));
const put = (el, content) => { el.innerHTML = esc(content); };

// Light or dark: a choice per browser, else what the system uses.
const dark = () => document.documentElement.classList.contains("dark");
const applyTheme = t => document.documentElement.classList.toggle("dark", t ? t === "dark" : matchMedia("(prefers-color-scheme: dark)").matches);
try { applyTheme(localStorage.getItem("lifeboat.theme")); } catch { applyTheme(); }

let S = null, view = "overview", bell = false, picked = {}, filter = "", timer = null, runInfo = null;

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
const KINDS = { backup: "Backup", restore: "Restore", test: "Restore test", copy: "Cloud copy", fetch: "Download" };
const PROTECTION = { ok: ["Protected", "ok"], stale: ["Backup is old", "warn"], nojob: ["No active job", "warn"], none: ["No backup", "bad"] };
const tag = (map, key) => html`<span class="tag ${map[key][1]}">${map[key][0]}</span>`;
const active = r => r && (r.status === "running" || r.status === "queued");
const serverName = id => S.servers.find(s => s.id === id)?.name || "–";
const keepText = k => ["last", "daily", "weekly", "monthly"].filter(x => k[x]).map(x => `${k[x]} ${x}`).join(", ");
const daysText = d => d.length === 7 ? "Every day" : d.map(x => DAYS[x]).join(", ");
const slug = n => n.replace(/[^A-Za-z0-9._]+/g, "-").replace(/^[-.]+|[-.]+$/g, "") || "vm";
const isHost = (copy, server) => copy.host === slug(server);
const pointKey = p => p.server_id + "|" + p.volid;

// ---------- icons, drawn on a 16 px grid ----------
const ICONS = {
  overview: "M2 2h5v5H2zM9 2h5v5H9zM2 9h5v5H2zM9 9h5v5H9z", jobs: "M2 4h7M2 8h5M2 12h4M14 9a3.5 3.5 0 1 1-1-2.5M14 4.5v2.3h-2.3",
  points: "M8 4.5V8l2.5 1.5M2.6 6.5a5.8 5.8 0 1 1-.3 3M2 3.5v3h3", vms: "M2 3h12v8H2zM5.5 14h5M8 11v3",
  storage: "M2 4c0-1.1 2.7-2 6-2s6 .9 6 2-2.7 2-6 2-6-.9-6-2zM2 4v8c0 1.1 2.7 2 6 2s6-.9 6-2V4M2 8c0 1.1 2.7 2 6 2s6-.9 6-2", servers: "M2 2.5h12v4.5H2zM2 9h12v4.5H2zM4.5 4.8h.1M4.5 11.3h.1",
  clouds: "M4.5 12.5a3 3 0 0 1-.3-6 4 4 0 0 1 7.7 0 3 3 0 0 1-.4 6z",
  history: "M3 2h7l3 3v9H3zM5.5 8h5M5.5 11h5", settings: "M2 4.5h6M12 4.5h2M2 11.5h2M8 11.5h6M10 2.5a2 2 0 1 0 0 4 2 2 0 0 0 0-4zM6 9.5a2 2 0 1 0 0 4 2 2 0 0 0 0-4z",
  sun: "M8 5a3 3 0 1 0 0 6 3 3 0 0 0 0-6zM8 1.5v1.3M8 13.2v1.3M1.5 8h1.3M13.2 8h1.3M3.4 3.4l.9.9M11.7 11.7l.9.9M12.6 3.4l-.9.9M4.3 11.7l-.9.9", moon: "M13 9.6A5.5 5.5 0 0 1 6.4 3a5.5 5.5 0 1 0 6.6 6.6z",
  bell: "M4 11V7a4 4 0 0 1 8 0v4l1 1.5H3zM6.8 14h2.4", out: "M6 2H3v12h3M7 8h7M11 5l3 3-3 3", lxc: "M8 1.8 14 5v6l-6 3.2L2 11V5zM2 5l6 3.2L14 5M8 8.2v6",
  ok: "M8 2a6 6 0 1 0 0 12A6 6 0 0 0 8 2zM5.3 8.2l1.9 1.9 3.5-3.8", warning: "M8 2.2 14.5 13.5h-13zM8 6.5v3M8 11.5h.1", failed: "M8 2a6 6 0 1 0 0 12A6 6 0 0 0 8 2zM5.9 5.9l4.2 4.2M10.1 5.9l-4.2 4.2",
};
const icon = (name, cls = "") => html`<svg class="i ${cls}" viewBox="0 0 16 16" aria-hidden="true"><path d="${ICONS[name]}"/></svg>`;
const NAV = [["Home", ["overview", "jobs", "points"]], ["Infrastructure", ["vms", "storage", "clouds", "servers"]], ["Activity", ["history"]]];

// ---------- overview ----------
function issues() {
  const out = [], add = (level, text, sub, to, key) => out.push({ level, text, sub, to, key });
  if (S.nimbus.problem) add("failed", "No connection to Nimbus", S.nimbus.problem, "servers");
  S.servers.filter(s => s.error).forEach(s => add("failed", `Problem with host ${s.name}`, s.error, "servers", s.id));
  VIEWS.storage.list().forEach(s => {
    if (!s.available) add("failed", `${s.storage} is not available`, `On ${s.server}`, "storage", VIEWS.storage.key(s));
    else if (s.total && s.used / s.total > .9) add("warning", `${s.storage} is almost full`, `${size(s.total - s.used)} free`, "storage", VIEWS.storage.key(s));
  });
  S.jobs.filter(j => j.last && ["failed", "warning"].includes(j.last.status)).forEach(j => add(j.last.status, `Job ${j.name} ${j.last.status === "failed" ? "failed" : "had warnings"}`, when(j.last.finished), "jobs", j.id));
  const copy = S.runs.find(r => r.kind === "copy" && !active(r));
  if (copy && ["failed", "warning"].includes(copy.status)) add(copy.status, `${copy.title} ${copy.status === "failed" ? "failed" : "had warnings"}`, when(copy.finished), "history", copy.id);
  const vm = v => VIEWS.vms.key(v);
  S.vms.filter(v => v.test?.status === "failed").forEach(v => add("failed", `Restore test of ${v.name} failed`, v.test.message, "vms", vm(v)));
  S.vms.filter(v => v.protection === "none").forEach(v => add("failed", `${v.name} has no backup`, v.jobs.length ? `Waiting for ${v.jobs[0]}` : "Not in any job", "vms", vm(v)));
  S.vms.filter(v => v.protection === "stale").forEach(v => add("warning", `Backup of ${v.name} is old`, `From ${when(v.last)}`, "vms", vm(v)));
  S.vms.filter(v => v.protection === "nojob").forEach(v => add("warning", `${v.name} is no longer backed up`, "Not in an active job", "vms", vm(v)));
  S.vms.filter(v => v.last && !v.offhost).forEach(v => add("warning", `${v.name} is only backed up on its own host`, "Lost if the host breaks", "vms", vm(v)));
  return out.sort((a, b) => (a.level === "failed" ? 0 : 1) - (b.level === "failed" ? 0 : 1));
}
const issueRow = i => html`<button class="issue" data-view="${i.to}" data-pick="${i.key ?? ""}">${icon(i.level, i.level)}<span><b>${i.text}</b><small>${i.sub}</small></span></button>`;
const card = (title, body, cls = "", aside = "") => html`<section class="card ${cls}"><h2>${title}${aside}</h2><div class="in">${body}</div></section>`;
const meter = (label, part, total) => { const p = total ? Math.round(part / total * 100) : 0;
  return html`<div class="meter"><div><span>${label}</span><b>${part} of ${total}</b></div><div class="bar"><i style="width:${p}%"></i></div></div>`; };

function donut(parts, total, label) {
  const r = 52, around = 2 * Math.PI * r, live = parts.filter(p => p.n);
  let at = 0;
  return html`<svg class="donut" viewBox="0 0 140 140" role="img" aria-label="${parts.map(p => `${p.name}: ${p.n}`).join(", ")}">
    <circle cx="70" cy="70" r="${r}" style="stroke:var(--track)"/>${live.map(p => { const len = p.n / total * around, gap = live.length > 1 ? 2 : 0;
      const arc = html`<circle cx="70" cy="70" r="${r}" style="stroke:${p.color}" stroke-dasharray="${Math.max(1, len - gap)} ${around}" stroke-dashoffset="${-at}" transform="rotate(-90 70 70)"><title>${p.name}: ${p.n}</title></circle>`; at += len; return arc; })}
    <text x="70" y="70" class="big">${total}</text><text x="70" y="87">${label}</text></svg>`;
}

function columns(days) {
  const top = Math.max(1, ...days.map(d => d.ok + d.warning + d.failed));
  return html`<div class="chart"><div class="axis"><span>${top}</span><span>0</span></div><div class="cols" role="img" aria-label="VM backups per day in the last 14 days">
    ${days.map(d => html`<div class="col" title="${d.day}: ${d.ok} successful, ${d.warning} with warnings, ${d.failed} failed">${["failed", "warning", "ok"].map(k => d[k] ? html`<i class="${k}" style="height:${d[k] / top * 100}%"></i>` : "")}</div>`)}</div>
    <div class="days"><span>${days[0].day}</span><span>${days[7].day}</span><span>Today</span></div></div>`;
}

function setup() {
  const steps = [["Connect Nimbus", "Your Proxmox hosts appear by themselves", S.nimbus.url, "nimbus"],
    ["Connect storage", "A NAS share or a USB disk, not a disk of the host itself", VIEWS.storage.list().length, "add-storage"],
    ["Create a job", "Choose the VMs, the time and how long to keep backups", S.jobs.length, "new-job"],
    ["Run it and test a restore", "Only a tested backup is a backup", S.vms.some(v => v.test), S.points.length ? "go-points" : "go-jobs"]];
  const next = steps.findIndex(s => !s[2]);
  return next < 0 ? "" : card("Getting started", html`<ol class="steps">${steps.map(([t, sub, done, act], i) => html`<li class="${done ? "done" : i === next ? "next" : ""}">
    <span class="nr">${done ? "✓" : i + 1}</span><span><b>${t}</b><small>${sub}</small></span>${i === next ? html`<button class="btn primary" data-act="${act}">${t}</button>` : ""}</li>`)}</ol>`, "wide");
}

function overview() {
  const n = f => S.vms.filter(f).length, total = S.vms.length, ok = n(v => v.protection === "ok"), today = S.runs.filter(r => r.kind === "backup" && r.finished > Date.now() / 1000 - 86400);
  const states = [["ok", "var(--c-ok)"], ["stale", "var(--c-warn)"], ["nojob", "var(--c-idle)"], ["none", "var(--c-bad)"]].map(([k, color]) => ({ name: PROTECTION[k][0], color, n: n(v => v.protection === k) }));
  const todo = issues(), stores = VIEWS.storage.list(), busy = S.runs.filter(active);
  const next = S.jobs.filter(j => j.enabled).sort((a, b) => a.next_run - b.next_run);
  const quiet = text => html`<p class="quiet">${text}</p>`;
  return html`<div class="cards">${setup()}
    ${card("Protection", html`<div class="hero">${total ? Math.round(ok / total * 100) : 0}%<small>of your VMs have a recent backup</small></div>
      <div class="bar thick"><i style="width:${total ? ok / total * 100 : 0}%"></i></div>
      ${meter("In an active job", n(v => v.jobs.length), total)}${meter("Stored away from the host", n(v => v.offhost), total)}${S.clouds.length ? meter("Copy in the cloud", n(v => v.cloud), total) : ""}${meter("Restore test passed", n(v => v.test?.status === "ok"), total)}`)}
    ${card("Virtual machines", html`<div class="split">${donut(states, total, "VMs")}<ul class="legend">${states.map(s => html`<li><button data-view="vms" data-filter="${s.name}"><i style="background:${s.color}"></i><span>${s.name}</span><b>${s.n}</b></button></li>`)}</ul></div>`)}
    ${card("Backup jobs", html`<div class="tiles">${["ok", "warning", "failed"].map(k => html`<div>${icon(k, k)}<span>${STATUS[k][0]}</span><b>${today.filter(r => r.status === k).length}</b></div>`)}</div>
      <h3>VM backups per day</h3>${columns(S.days)}`, "", html`<small>Last 24 hours</small>`)}
    ${card("Needs attention", todo.length ? html`<div class="scroll">${todo.slice(0, 30).map(issueRow)}</div>` : html`<div class="allgood">${icon("ok", "ok")}<p>${total ? "Everything looks good." : "Nothing to report yet."}</p></div>`, "", html`<small>${todo.length || ""}</small>`)}
    ${card(busy.length ? "Running now" : "Next jobs", busy.length ? busy.map(r => html`<button class="line" data-view="history" data-pick="${r.id}"><span><b>${r.title}</b><small>${r.status === "queued" ? "Waiting for another run" : `${r.done} of ${r.total} done, ${took(r)}`}</small></span><span class="bar"><i class="move" style="width:${r.total ? Math.max(5, r.done / r.total * 100) : 5}%"></i></span></button>`)
      : next.length ? html`<div class="scroll">${next.map(j => html`<button class="line" data-view="jobs" data-pick="${j.id}"><span><b>${j.name}</b><small>${j.vmids ? `${j.vmids.length} VMs` : "All VMs"} on ${serverName(j.server_id)}</small></span><span class="at">${when(j.next_run)}</span></button>`)}</div>` : quiet("No scheduled jobs yet."))}
    ${card("Backup storage", stores.length ? html`<div class="scroll">${stores.map(s => html`<button class="store" data-view="storage" data-pick="${s.server_id}|${s.storage}"><span>${icon("storage")}<b>${s.storage}</b><small>${s.server}</small><em>${s.total ? `${size(s.used)} of ${size(s.total)}` : "Not available"}</em></span><span class="bar thick"><i class="${s.used / s.total > .9 ? "full" : ""}" style="width:${s.total ? s.used / s.total * 100 : 0}%"></i></span></button>`)}</div>` : quiet("No backup storage connected yet."))}</div>`;
}

// ---------- views: columns, rows and the actions in the ribbon ----------
const VIEWS = {
  overview: { title: "Overview", list: () => [], page: overview, actions: () => [["new-job", "New job", true, "primary"]] },
  vms: {
    title: "Virtual machines", key: v => v.server_id + "|" + v.vmid, list: () => S.vms, search: v => `${v.name} ${v.vmid} ${v.server} ${PROTECTION[v.protection][0]}`,
    head: ["Name", "ID", "Host", "Status", "Last backup", "Cloud copy", "Last restore test", "Jobs"],
    cells: v => [html`<div class="named">${icon(v.type === "lxc" ? "lxc" : "vms")}<span>${v.name}<div class="sub">${v.type === "lxc" ? "Container" : "VM"}, ${v.status}</div></span></div>`, v.vmid, v.server,
      html`${tag(PROTECTION, v.protection)}${v.last && !v.offhost ? html`<div class="sub">Only on the host itself</div>` : ""}`,
      when(v.last), v.cloud ? when(S.copies.find(c => c.vmid === v.vmid && isHost(c, v.server))?.time) : "–", v.test ? html`${tag(STATUS, v.test.status)}<div class="sub">${when(v.test.finished)}</div>` : "Never", v.jobs.join(", ") || "–"],
    empty: () => S.servers.length ? "There are no VMs on these hosts." : VIEWS.servers.empty(),
    detail: v => { const pts = S.points.filter(p => p.server_id === v.server_id && p.vmid === v.vmid);
      return [v.name, html`${v.test ? html`<p style="padding:0 16px" class="sub">Last restore test: ${v.test.message}</p>` : ""}${pts.length ? html`<table><tr><th>Restore point<th>Storage<th class="num">Size</tr>
        ${pts.map(p => html`<tr><td class="time">${when(p.time)}<td>${p.storage}<td class="num">${size(p.size)}</tr>`)}</table>` : html`<div class="empty">No restore points yet.</div>`}`]; },
    actions: v => [["quick", "Quick backup", v, "primary"], ["new-job", "New job", true], ["to-points", "Show restore points", v]] },
  jobs: {
    title: "Jobs", key: j => j.id, list: () => S.jobs,
    head: ["Name", "Host", "VMs", "Schedule", "Storage", "Keeps", "Last result", "Next run"],
    cells: j => [html`<div class="named">${icon("jobs")}<span>${j.name}</span></div>`, serverName(j.server_id), j.vmids ? j.vmids.length : "All", html`${daysText(j.days)}<div class="sub">${j.time}</div>`,
      html`${j.storage}${j.test_storage ? html`<div class="sub">With restore test</div>` : ""}${j.cloud_id ? html`<div class="sub">Copy to ${S.clouds.find(c => c.id === j.cloud_id)?.name}, keeps ${j.cloud_keep}</div>` : ""}`, keepText(j.keep),
      j.last ? html`${tag(STATUS, j.last.status)}<div class="sub">${when(j.last.finished || j.last.started)}</div>` : "Never run",
      j.enabled ? when(j.next_run) : "Disabled"],
    empty: () => "No jobs yet. A job backs up the VMs you choose, on a schedule.",
    detail: j => j.last && runDetail(j.last.id),
    actions: j => [["new-job", "New job", true, "primary"], ["run-job", "Run now", j && !active(j.last)], ["stop-run", "Stop", j && active(j.last)],
      ["edit-job", "Edit", j && !active(j.last)], ["toggle-job", j && !j.enabled ? "Enable" : "Disable", j && !active(j.last)], ["del-job", "Delete", j && !active(j.last), "danger"]] },
  points: {
    title: "Restore points", key: pointKey, list: () => [...S.points, ...S.copies.map(c => ({ ...c, copy: true, volid: `${c.cloud_id}:${c.path}`, server_id: "cloud", server: c.host, storage: c.cloud }))].sort((a, b) => b.time - a.time), search: p => `${p.name} ${p.vmid} ${p.storage} ${p.server}`,
    head: ["VM", "ID", "Made on", "Size", "Storage", "Host", ""], num: [3],
    cells: p => [html`<div class="named">${icon(p.type === "lxc" ? "lxc" : "vms")}<span>${p.name || "Unknown"}</span></div>`, p.vmid, when(p.time), size(p.size), p.copy ? html`<div class="named">${icon("clouds")}<span>${p.storage}</span></div>` : p.storage, p.server, p.copy ? html`<span class="tag">Encrypted</span>` : p.protected ? html`<span class="tag">Protected</span>` : ""],
    empty: () => "No backups found on the connected storage.",
    actions: p => p?.copy ? [["fetch", "Download to storage", true, "primary"]] : [["restore", "Restore", p, "primary"], ["test", "Test restore", p], ["protect", p?.protected ? "Remove protection" : "Protect", p], ["del-point", "Delete", p && !p.protected, "danger"]] },
  clouds: {
    title: "Cloud", key: c => c.id, list: () => S.clouds, num: [3, 4],
    head: ["Name", "Type", "Location", "Copies", "Size", "Upload limit", "Checked"],
    top: () => html`<p class="intro">Copies are encrypted before they leave your network. Choose the cloud in a job to send copies there.</p>`,
    cells: c => [html`<div class="named">${icon("clouds")}<span>${c.name}</span></div>`, c.type === "google" ? "Google Drive" : "Microsoft 365", c.where, c.files, size(c.size), c.upload_limit ? `${c.upload_limit} Mbit/s` : "None", when(c.synced)],
    empty: () => "No cloud connected. Keep an encrypted second copy in SharePoint, OneDrive or Google Drive, in case your home and NAS are lost.",
    actions: c => [["add-cloud", "Connect cloud", true, "primary"], ["sync-cloud", "Check contents", c], ["cloud-key", "Recovery key", c], ["del-cloud", "Disconnect", c, "danger"]] },
  storage: {
    title: "Storage", key: s => s.server_id + "|" + s.storage,
    list: () => S.servers.flatMap(v => v.storages.filter(s => s.content.includes("backup")).map(s => ({ ...s, server_id: v.id, server: v.name }))),
    head: ["Name", "Type", "Host", "Used", "Free", "Cloud access", ""], num: [4],
    cells: s => [html`<div class="named">${icon("storage")}<span>${s.storage}</span></div>`, s.type.toUpperCase(), s.server,
      s.total ? html`<div class="bar"><i class="${s.used / s.total > .9 ? "full" : ""}" style="width:${Math.round(s.used / s.total * 100)}%"></i></div><div class="sub">${size(s.used)} of ${size(s.total)}</div>` : "–",
      s.total ? size(s.total - s.used) : "–", s.cloud_access || "Not set",
      !s.available ? html`<span class="tag bad">Not available</span>` : s.remote ? html`<span class="tag ok">Separate from host</span>` : html`<span class="tag warn">On the host itself</span>`],
    empty: () => S.servers.length ? "No backup storage yet. Connect a NAS share or a USB disk." : VIEWS.servers.empty(),
    actions: s => [["add-storage", "Connect storage", S.servers.length, "primary"], ["share", "Cloud access", s], ["del-storage", "Disconnect", s, "danger"]] },
  servers: {
    title: "Hosts", key: s => s.id, list: () => S.servers,
    head: ["Name", "Nodes", "VMs", "Connection"],
    top: () => html`<p class="intro">Hosts come from Nimbus at ${S.nimbus.url}. Add or remove them there.</p>`,
    cells: s => [html`<div class="named">${icon("servers")}<span>${s.name}</span></div>`, Object.keys(s.nodes).join(", ") || "–", S.vms.filter(v => v.server_id === s.id).length,
      S.nimbus.problem ? html`<span class="tag">Unknown</span>` : s.error ? html`<span class="tag bad">Problem</span><div class="sub">${s.error}</div>` : html`<span class="tag ok">Connected</span>`],
    empty: () => S.nimbus.url ? "Nimbus has no active Proxmox hosts. Add one in Nimbus first." : null,
    actions: () => [["nimbus", S.nimbus.url ? "Change Nimbus connection" : "Connect Nimbus", true, S.nimbus.url ? "" : "primary"]] },
  history: {
    title: "History", key: r => r.id, list: () => S.runs, search: r => r.title,
    head: ["Name", "Type", "Result", "Started", "Duration", "Progress"],
    cells: r => [r.title, KINDS[r.kind], tag(STATUS, r.status), when(r.started || r.queued), took(r), `${r.done} of ${r.total}`],
    empty: () => "Nothing has run yet.",
    detail: r => runDetail(r.id),
    actions: r => [["stop-run", "Stop", active(r)]] },
  settings: { title: "Settings", list: () => [], actions: () => [] },
};

function runDetail(id) {
  if (runInfo?.id !== id) { loadRun(id); return ["Loading", ""]; }
  const r = runInfo;
  return [html`${r.title} ${tag(STATUS, r.status)}`, html`${r.items.length ? html`<table><tr><th>VM<th>Action<th>Result<th>Duration<th>Message</tr>${r.items.map(i =>
    html`<tr><td>${i.name}<td>${KINDS[i.kind]}<td>${tag(STATUS, i.status)}<td class="time">${took(i)}<td>${i.message}</tr>`)}</table>` : ""}<pre>${r.log || "No log yet."}</pre>`];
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
    put($("#app"), html`<div class="shell"><header class="top"><div class="brand"><img src="icon.svg" alt="">Lifeboat</div><div class="tools"></div></header>
      <aside class="side"><nav aria-label="Main"></nav></aside>
      <main class="main"><div class="ribbon"></div><div class="body"></div><section class="detail" hidden aria-label="Details"></section></main></div>`);
  }
  const v = VIEWS[view], sel = current(), todo = issues();
  const running = S.runs.filter(active).length;
  const counts = { jobs: S.jobs.length, vms: S.vms.length, points: S.points.length, history: running ? `${running} running` : "" };
  put($(".side nav"), NAV.map(([group, keys]) => html`<h2>${group}</h2>${keys.map(k => html`<button data-view="${k}" ${k === view ? new Safe('aria-current="page"') : ""}>${icon(k)}${VIEWS[k].title}<span class="count">${counts[k]}</span></button>`)}`));
  put($(".tools"), html`<button data-act="bell" aria-expanded="${bell}" aria-label="Needs attention: ${todo.length}" title="Needs attention">${icon("bell")}${todo.length ? html`<span class="badge">${todo.length}</span>` : ""}</button>
    <button data-act="theme" aria-label="${dark() ? "Light" : "Dark"} mode" title="${dark() ? "Light" : "Dark"} mode">${icon(dark() ? "sun" : "moon")}</button>
    <button data-view="settings" aria-label="Settings" title="Settings">${icon("settings")}</button><button data-act="logout" aria-label="Sign out" title="Sign out">${icon("out")}</button>
    ${bell ? html`<div class="pop">${todo.length ? todo.slice(0, 30).map(issueRow) : html`<p class="quiet">Everything looks good.</p>`}</div>` : ""}`);

  const focus = document.activeElement?.id === "filter";
  const caret = focus && document.activeElement.selectionStart;
  put($(".ribbon"), html`<h1>${v.title}</h1>${v.actions(sel).map(([act, text, on, cls]) =>
    html`<button class="btn ${cls}" data-act="${act}" ${on ? "" : new Safe("disabled")}>${text}</button>`)}<span class="grow"></span>
    ${v.search ? html`<input id="filter" type="search" placeholder="Search" aria-label="Search" style="width:180px" value="${filter}">` : ""}
    ${view !== "settings" ? html`<button class="btn" data-act="refresh">Refresh</button>` : ""}`);
  if (focus) { $("#filter").focus(); $("#filter").setSelectionRange(caret, caret); }

  if (view === "settings") { if (!$(".settings")) put($(".body"), settingsPage()); $(".detail").hidden = true; return; }

  if (v.page) { $(".detail").hidden = true; const y = $(".body").scrollTop; put($(".body"), v.page()); $(".body").scrollTop = y; return; }

  const items = v.list().filter(x => !filter || !v.search || v.search(x).toLowerCase().includes(filter.toLowerCase()));
  const problems = view === "servers" ? [] : S.servers.filter(s => s.error);
  const none = v.list().length ? "Nothing matches your search." : v.empty();
  const shown = items.slice(0, 500);
  put($(".body"), html`${S.nimbus.problem ? html`<div class="notice bad">${S.nimbus.problem}</div>` : ""}${problems.map(s => html`<div class="notice bad">${s.name}: ${s.error}</div>`)}
    ${v.top && v.list().length ? v.top() : ""}
    ${items.length ? html`<div class="sheet"><table><thead><tr>${v.head.map((h, i) => html`<th class="${v.num?.includes(i) ? "num" : ""}">${h}</th>`)}</tr></thead><tbody>
      ${shown.map(x => html`<tr class="pick" tabindex="0" data-key="${v.key(x)}" aria-selected="${String(v.key(x)) === picked[view]}">${v.cells(x).map((c, i) => html`<td class="${v.num?.includes(i) ? "num" : ""}">${c}</td>`)}</tr>`)}</tbody></table></div>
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
  <form id="mail"><h2>Mail report</h2>
  <div class="row">${field("Mail server", "host", S.mail?.host, "", 'placeholder="mail.smtp2go.com"')}${field("Port", "port", S.mail?.port ?? 587, "", 'type="number" min="1" max="65535"')}</div>
  <div class="row">${select("Security", "security", [["starttls", "STARTTLS"], ["ssl", "TLS"], ["none", "None"]], S.mail?.security)}${select("Send", "when", [["always", "After every run"], ["problems", "Only with problems"]], S.mail?.when)}</div>
  <div class="row">${field("User name", "username", S.mail?.username, "", 'autocomplete="off"')}${field("Password", "password", "", "", `type="password" autocomplete="new-password" placeholder="${S.mail?.username ? "Unchanged" : ""}"`)}</div>
  <div class="row">${field("From", "sender", S.mail?.sender)}${field("To", "to", S.mail?.to)}</div>
  <small class="hint">Saving sends a test message. Empty the mail server to turn reports off.</small><button class="btn">Save and test</button></form>
  <form id="password"><h2>Password</h2><label class="field"><span>Current password</span><input name="current" type="password" autocomplete="current-password" required></label>
  <label class="field"><span>New password</span><input name="new" type="password" autocomplete="new-password" minlength="10" required><small>At least 10 characters. You sign in again afterwards.</small></label><button class="btn">Change password</button></form></div>`;

// ---------- dialogs ----------
function dialog(title, fields, button, submit, danger) {
  const d = $("#dialog");
  d.className = "";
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
    <fieldset><legend>How many backups to keep per VM</legend><div class="row even">${[["last", "Latest"], ["daily", "Daily"], ["weekly", "Weekly"], ["monthly", "Monthly"]].map(([k, t]) => field(t, k, j.keep[k], "", 'type="number" min="0" max="1000" required'))}</div>
      <small class="hint">After each backup, Proxmox deletes older ones of that VM on this storage. That includes backups made outside Lifeboat, unless they are protected.</small></fieldset>
    <div class="row">${select("Mode", "mode", [["snapshot", "Snapshot: VM keeps running"], ["suspend", "Suspend: short pause"], ["stop", "Stop: shut down during backup"]], j.mode)}
    ${select("Compression", "compress", [["zstd", "Zstandard (recommended)"], ["lzo", "LZO"], ["gzip", "Gzip"], ["0", "None"]], j.compress)}</div>
    ${check("Run on this schedule", "enabled", j.enabled)}`, old ? "Save" : "Create job", async f => {
    const all = !!f.get("all");
    await api("jobs" + (old ? "/" + old.id : ""), { name: f.get("name").trim(), server_id: +f.get("server_id"), storage: f.get("storage") || "", vmids: all ? null : f.getAll("vmids").map(Number),
      days: f.getAll("days").map(Number), time: f.get("time").slice(0, 5), keep: Object.fromEntries(["last", "daily", "weekly", "monthly"].map(k => [k, +f.get(k)])),
      mode: f.get("mode"), compress: f.get("compress"), test_storage: f.get("test_storage") || null, cloud_id: +f.get("cloud_id") || null, cloud_keep: +f.get("cloud_keep") || 2, enabled: !!f.get("enabled") }, old ? "PUT" : "POST");
    view = "jobs"; toast(old ? "Job saved" : "Job created");
  });
  $("#dialog").className = "wide";
  const box = $("#dialog"), draw = () => {
    const sid = +$("[name=server_id]", box).value, srv = S.servers.find(s => s.id === sid);
    put($("#vm-list"), S.vms.filter(v => v.server_id === sid).map(v => check(`${v.name} (${v.vmid})`, "vmids", j.server_id === sid && j.vmids?.includes(v.vmid), v.vmid)));
    const targets = srv.storages.filter(s => s.content.includes("backup")).sort((a, b) => b.remote - a.remote);
    put($("#job-storage"), html`${targets.length ? select("Save backups on", "storage", targets.map(s => [s.storage, storageText(s) + (s.remote ? "" : ", on the host itself")]), j.storage, "Choose storage outside the host. If the host breaks, backups on its own disks are gone too.") : html`<div class="notice" style="margin:12px 0 0">This host has no backup storage. Connect one under Storage first.</div>`}
      ${select("Restore test after each run", "test_storage", [["", "No test"], ...vmStorages(sid, "qemu").map(s => [s.storage, `Yes, restore temporarily to ${storageText(s)}`])], j.test_storage || "", "Restores one VM per run to a temporary copy without network, boots it, checks it and removes it. The VMs take turns.")}
      ${S.clouds.length ? html`<div class="row">${select("Encrypted copy to the cloud", "cloud_id", [["", "No copy"], ...S.clouds.map(c => [c.id, c.name])], j.cloud_id || "", "The storage needs cloud access, see Storage.")}${field("Copies to keep per VM", "cloud_keep", j.cloud_keep || 2, "", 'type="number" min="1" max="1000"')}</div>` : ""}`);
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
function quickDialog(v) {
  const targets = S.servers.find(s => s.id === v.server_id).storages.filter(s => s.available && s.content.includes("backup")).sort((a, b) => b.remote - a.remote);
  if (!targets.length) return toast("This host has no backup storage yet. Connect one under Storage.", true);
  dialog(`Quick backup of ${v.name}`, html`${select("Save on", "storage", targets.map(s => [s.storage, storageText(s) + (s.remote ? "" : ", on the host itself")]))}
    <div style="margin-top:12px">${check("Protect it, so that jobs never clean it up", "protect", false)}</div>`, "Back up now", async f => {
    showRun((await api("vms/backup", { server_id: v.server_id, vmid: v.vmid, storage: f.get("storage"), protect: !!f.get("protect") })).run); });
}

async function shareDialog(s) {
  const h = await api(`shares/${s.server_id}/${encodeURIComponent(s.storage)}`);
  dialog(`Cloud access to ${s.storage}`, html`<p class="sub">Proxmox does not hand out backup files. For cloud copies Lifeboat reads them from the NAS itself, over SMB.${h.export ? html` Proxmox uses the NFS export <code>${h.export}</code>; enter the SMB share of the same folder.` : ""}</p>
    <div class="row">${field("Address of the NAS", "host", h.host, "", "required")}${field("Share", "share", h.share, "", "required")}</div>
    ${field("Folder in the share", "folder", h.folder, "The folder that holds the folder 'dump'. Leave empty if 'dump' is directly in the share.")}
    <div class="row">${field("User name", "username", h.username, "", 'required autocomplete="off"')}${field("Password", "password", "", "", 'type="password" required autocomplete="new-password"')}${field("Domain (optional)", "domain", h.domain)}</div>
    <p class="hint">The account must be able to read, and to write if you want to bring copies back. Lifeboat stores this password.</p>`, "Test and save", async f => {
    await api("shares", { ...Object.fromEntries(f), server_id: s.server_id, storage: s.storage }); toast("Lifeboat can read the backups"); });
}

const keyText = key => html`<p>You need this key to open the copies if Lifeboat itself is lost. <b>Without it they are worthless.</b> Keep it outside your homelab, for example in your password manager or on paper.</p><code class="key">${key}</code>`;
function cloudDialog() {
  let google = null;
  const body = () => ({ ...Object.fromEntries(new FormData($("#dialog form"))), upload_limit: +$("#dialog [name=upload_limit]").value || 0 });
  dialog("Connect cloud", html`<div class="row">${select("Where", "type", [["microsoft", "SharePoint or OneDrive for work"], ["google", "Google Drive"]])}${field("Name", "name", "", "", "required maxlength=60")}</div>
    <div id="by-cloud"></div>
    <div class="row">${field("Upload limit in Mbit/s", "upload_limit", 0, "0 means no limit.", 'type="number" min="0"')}${field("Recovery key", "key", "", "Only to open copies made earlier. Empty makes a new key.", 'autocomplete="off"')}</div>`, "Connect", async () => {
    const b = body();
    if (b.type === "google" && !google) {
      google = (await api("clouds/google-url", b)).url;
      put($("#google"), html`<div class="note"><ol><li><a href="${google}" target="_blank" rel="noopener">Sign in to Google and allow access</a></li><li>The browser then shows a page that does not load. That is right.</li><li>Copy the whole address of that page and paste it here.</li></ol></div>${field("Address after signing in", "address", "", "", 'required placeholder="http://localhost:53682/?state=…"')}`);
      return false;
    }
    let made;
    try { made = await api("clouds", b); } catch (e) { if (b.type === "google") { google = null; put($("#google"), ""); } throw e; }
    await refresh(true);
    dialog("Keep this recovery key", html`${keyText(made.key)}${check("I have stored the key somewhere safe", "sure", false)}`, "Done", async f => { if (!f.get("sure")) throw new Error("Store the key first"); });
    return false;
  });
  const draw = () => { google = null; const ms = $("#dialog [name=type]").value === "microsoft";
    put($("#by-cloud"), html`${ms ? field("Address of the site or OneDrive", "site", "", "", 'type="url" required placeholder="https://company.sharepoint.com/sites/backup"') : ""}
      <div class="row">${ms ? field("Tenant ID", "tenant", "", "", 'required autocomplete="off"') : ""}${field("Client ID", "client_id", "", "", 'required autocomplete="off"')}${field("Client secret", "client_secret", "", "", 'type="password" required autocomplete="new-password"')}</div>
      <p class="hint">${ms ? "From an app registration in Entra that may only write to this site. The README has the steps." : "From your own app in the Google Cloud console, type Desktop app. The README has the steps."}</p><div id="google"></div>`); };
  $("#dialog [name=type]").onchange = draw; draw();
}

function fetchDialog(c) {
  const targets = S.servers.flatMap(s => s.storages.filter(x => x.cloud_access && x.available).map(x => [`${s.id}|${x.storage}`, `${x.storage} on ${s.name}, ${size(x.total - x.used)} free`]));
  if (!targets.length) return toast("First give Lifeboat cloud access to a storage, under Storage.", true);
  dialog(`Download backup of ${c.name}`, html`<p>The copy of ${when(c.time)} (${size(c.size)}) is downloaded and decrypted. After that you restore it like any other backup. It is protected, so the next job does not clean it up.</p>${select("Download to", "to", targets)}`, "Download", async f => {
    const [server_id, storage] = f.get("to").split("|");
    showRun((await api("clouds/fetch", { cloud_id: c.cloud_id, path: c.path, server_id: +server_id, storage })).run); });
}
const showRun = id => { view = "history"; filter = ""; picked.history = String(id); runInfo = null; };

// ---------- actions ----------
const ACTIONS = {
  refresh: () => refresh(true), close: () => $("#dialog").close(),
  logout: async () => { await api("logout", {}); showLogin(); },
  theme: () => { const next = dark() ? "light" : "dark"; try { localStorage.setItem("lifeboat.theme", next); } catch { /* only for this visit then */ } applyTheme(next); render(); },
  quick: quickDialog, share: shareDialog, "add-cloud": cloudDialog, fetch: fetchDialog,
  protect: async p => { await api("points/protect", { server_id: p.server_id, volid: p.volid, on: !p.protected }); toast(p.protected ? "Protection removed" : "Protected against clean-up and deletion"); await refresh(true); },
  "sync-cloud": async c => { toast("Checking"); await api(`clouds/${c.id}/sync`, {}); toast("Contents checked"); await refresh(); },
  "cloud-key": c => dialog("Show recovery key", field("Your Lifeboat password", "password", "", "", 'type="password" required autocomplete="current-password"'), "Show", async f => {
    const { key } = await api(`clouds/${c.id}/key`, { password: f.get("password") });
    dialog(`Recovery key of ${c.name}`, keyText(key), "Close", async () => {}); return false; }),
  "del-cloud": c => confirm("Disconnect cloud", `Lifeboat forgets ${c.name} and its recovery key. The copies stay in the cloud, but you can only open them with that key.`, "Disconnect", () => api("clouds/" + c.id, null, "DELETE")),
  nimbus: nimbusDialog, bell: () => { bell = !bell; render(); },
  "go-points": () => { view = "points"; render(); }, "go-jobs": () => { view = "jobs"; render(); },
  "add-storage": () => S.servers.length ? storageDialog() : toast("Nimbus has no active Proxmox hosts yet", true),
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
  if (!b) { if (bell && !e.target.closest(".pop")) { bell = false; render(); } return; }
  if (b.dataset.act !== "bell") bell = false;
  if (b.dataset.view) { view = b.dataset.view; filter = b.dataset.filter || ""; if (b.dataset.pick) picked[view] = b.dataset.pick; $(".body").scrollTop = 0; put($(".body"), ""); return render(); }
  if (b.dataset.key) { picked[view] = b.dataset.key; return render(); }
  try { await ACTIONS[b.dataset.act](current()); } catch (err) { toast(err.message, true); }
});
document.addEventListener("keydown", e => {
  if (e.key === "Enter" && e.target.dataset?.key) { picked[view] = e.target.dataset.key; render(); $(`[data-key="${CSS.escape(picked[view])}"]`)?.focus(); }
});
document.addEventListener("input", e => { if (e.target.id === "filter") { filter = e.target.value; render(); } });
document.addEventListener("submit", async e => {
  const id = e.target.id;
  if (!["login", "webhook", "password", "mail"].includes(id)) return;
  e.preventDefault();
  const body = Object.fromEntries(new FormData(e.target));
  if (id === "mail") body.port = +body.port || 587;
  try {
    await api(id, body);
    if (id === "login") { put($("#app"), html`<div class="empty">Loading servers</div>`); await refresh(); }
    else if (id === "password") { showLogin(); toast("Password changed"); }
    else if (id === "mail") { toast(body.host ? "Saved, a test message is on its way" : "Mail reports are off"); await refresh(); }
    else { S.webhook = body.url; toast("Saved"); }
  } catch (err) { const box = $(".error", e.target); if (box) box.textContent = err.message; else toast(err.message, true); }
});
refresh();
