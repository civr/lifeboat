"use strict";
const $ = (s, r = document) => r.querySelector(s);
const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

// html`` escapes every value, except results of html`` itself. Names come from Proxmox and are not trusted.
class Safe { constructor(s) { this.s = s; } }
const esc = v => v instanceof Safe ? v.s : Array.isArray(v) ? v.map(esc).join("")
  : v === null || v === undefined || v === false ? "" : String(v).replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`);
const html = (parts, ...values) => new Safe(parts.reduce((out, p, i) => out + esc(values[i - 1]) + p));
const put = (el, content) => { el.innerHTML = esc(content); };
/** Like put, but leaves the element alone when nothing changed, so that its animations do not start again. */
const swap = (el, content) => { const now = esc(content); if (el.now !== now) { el.now = now; el.innerHTML = now; } };

// Light or dark: a choice per browser, else what the system uses.
const dark = () => document.documentElement.classList.contains("dark");
let L = JSON.parse(document.body.dataset.look || "{}"), saved = L;  // the house style as shown, and as saved; the server puts it in the page
const appName = () => L.title || "Lifeboat";
const applyTheme = t => document.documentElement.classList.toggle("dark", t ? t === "dark" : matchMedia("(prefers-color-scheme: dark)").matches);
try { applyTheme(localStorage.getItem("lifeboat.theme")); } catch { applyTheme(); }

let S = null, view = "overview", open = "", picked = {}, filter = "", timer = null, runInfo = null;

async function api(path, body, method) {
  const res = await fetch("/api/" + path, {
    method: method || (body ? "POST" : "GET"),
    headers: { "Content-Type": "application/json" }, body: body ? JSON.stringify(body) : undefined,
    signal: body || method ? undefined : AbortSignal.timeout(90000),  // one lost answer would otherwise freeze the screen for good
  }).catch(() => { throw new Error("Lifeboat does not answer"); });
  const data = await res.json().catch(() => ({}));
  if (res.ok) return data;
  if (res.status === 401 && path !== "login") showLogin();
  const d = data.detail;
  throw new Error(Array.isArray(d) ? d.map(e => `${e.loc.at(-1)}: ${e.msg}`).join("; ") : d || `Error ${res.status}`);
}

// ---------- notifications ----------
const NOTICE = { ok: "ok", info: "info", warning: "warning", failed: "failed" };
let notes = [];  // what went wrong during this visit; finished runs come from the server
const mine = { get: k => { try { return +localStorage.getItem("lifeboat." + k) || 0; } catch { return 0; } },
  set: (k, v) => { try { localStorage.setItem("lifeboat." + k, v); } catch { /* only for this visit then */ } } };
if (!mine.get("seen")) mine.set("seen", Date.now() / 1000);

/** A note in the corner. kind: ok, info, warning or failed (true also means failed). */
function toast(text, kind = "ok", title = "") {
  if (kind === true) { kind = "failed"; notes = [{ at: Date.now() / 1000, kind, title, text }, ...notes].slice(0, 20); }
  const t = document.createElement("div");
  t.className = `toast ${kind}`; t.setAttribute("role", kind === "failed" ? "alert" : "status");
  put(t, html`${icon(NOTICE[kind], kind)}<span>${title ? html`<b>${title}</b>` : ""}<span>${text}</span></span>`);
  $("#toast").append(t);
  while ($("#toast").children.length > 4) $("#toast").firstChild.remove();
  setTimeout(() => { t.classList.add("leaving"); setTimeout(() => t.remove(), 200); }, { ok: 2600, info: 4000, warning: 7000, failed: 9000 }[kind]);
}
const runText = r => `${KINDS[r.kind]} ${{ ok: "finished", warning: "finished with warnings", failed: "failed" }[r.status]}`;
/** Under the bell: finished runs and errors, newest first. */
const notices = () => [...S.runs.filter(r => r.finished && r.status !== "cancelled").map(r => ({ at: r.finished, kind: r.status, title: r.title, text: `${runText(r)}, ${took(r)}`, run: r.id })), ...notes]
  .filter(n => n.at > mine.get("cleared")).sort((a, b) => b.at - a.at).slice(0, 30);
const ago = t => { const s = Date.now() / 1000 - t; return s < 60 ? "just now" : s < 3600 ? `${Math.round(s / 60)} min ago` : s < 86400 ? `${Math.round(s / 3600)} h ago` : when(t); };
/** Says what changed since the last look at the server. */
function tell(before) {
  if (!before) return;
  for (const r of S.runs) if (r.finished && r.status !== "cancelled" && before.runs.some(x => x.id === r.id ? !x.finished : false) || r.finished && r.status !== "cancelled" && r.id > (before.runs[0]?.id || 0))
    toast(`${runText(r)}, ${took(r)}`, r.status, r.title);
  if (S.nimbus.problem && !before.nimbus.problem) toast(S.nimbus.problem, "failed", "No connection to Nimbus");
  if (!S.nimbus.problem && before.nimbus.problem) toast("Lifeboat can reach Nimbus again", "ok");
}

// ---------- formatting ----------
const clock = t => new Date(t * 1000).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" });
const when = t => t ? new Date(t * 1000).toLocaleString("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit",
  year: new Date(t * 1000).getFullYear() === new Date().getFullYear() ? undefined : "numeric" }) : "–";
const size = n => { let u = 0; while (n >= 1024 && u < 4) { n /= 1024; u++; } return `${n.toFixed(n < 10 && u ? 1 : 0)} ${["B", "KiB", "MiB", "GiB", "TiB"][u]}`; };
const took = r => { if (!r.started) return "–"; const s = Math.round((r.finished || Date.now() / 1000) - r.started);
  return s < 60 ? `${s} s` : s < 3600 ? `${Math.floor(s / 60)} min` : `${Math.floor(s / 3600)} h ${Math.floor(s % 3600 / 60)} min`; };
const STATUS = { ok: ["Success", "ok"], warning: ["Warning", "warn"], failed: ["Failed", "bad"], cancelled: ["Stopped", ""],
  stopping: ["Stopping", "warn"], running: ["Running", "run"], queued: ["Waiting", "run"], pending: ["Waiting", ""] };
const KINDS = { backup: "Backup", check: "File check", restore: "Restore", test: "Restore test", copy: "Cloud copy", fetch: "Download" };
const PROTECTION = { ok: ["Protected", "ok"], stale: ["Backup is old", "warn"], nojob: ["No active job", "warn"], none: ["No backup", "bad"] };
const result = r => r.retry_at && !r.stopping ? html`<span class="tag warn">Second try at ${clock(r.retry_at)}</span>` : tag(STATUS, r.stopping && active(r) ? "stopping" : r.status);
const stopButton = r => ["stop-run", r?.stopping ? "Force kill" : "Stop", r && active(r), r?.stopping ? "danger" : ""];
const tag = (map, key) => html`<span class="tag ${map[key][1]}">${map[key][0]}</span>`;
const active = r => r && ["running", "queued", "pending"].includes(r.status);
const serverName = id => S.servers.find(s => s.id === id)?.name || "–";
const keepText = k => ["last", "daily", "weekly", "monthly"].filter(x => k[x]).map(x => `${k[x]} ${x}`).join(", ");
const daysText = d => d.length === 7 ? "Every day" : d.map(x => DAYS[x]).join(", ");
const slug = n => n.replace(/[^A-Za-z0-9._]+/g, "-").replace(/^[-.]+|[-.]+$/g, "") || "vm";
const isHost = (copy, server) => copy.host === slug(server);
const pointKey = p => p.server_id + "|" + p.volid;

// ---------- icons ----------
const icon = (name, cls = "", px = 16) => html`<svg class="i ${cls}" viewBox="0 0 36 36" width="${px}" height="${px}" aria-hidden="true">${new Safe(SHAPES[name])}</svg>`;
const NAV = [["Manage", ["overview", "jobs", "points"]], ["Infrastructure", ["vms", "storage", "clouds", "servers"]], ["Operate", ["history"]], ["", ["settings"]]];

// What each role may do. The server decides; this only hides what would be refused.
const ROLE = { admin: "Administrator", operator: "Operator", viewer: "Viewer" };
const OPERATES = ["quick", "run-job", "stop-run", "restore", "test", "protect", "fetch", "sync-cloud"], LOOKS = ["to-points"];
const isAdmin = () => S.user.role === "admin";
const may = (act, x) => isAdmin() || LOOKS.includes(act) || S.user.role === "operator" && OPERATES.includes(act) && !(act === "protect" && x?.protected);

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
  S.points.filter(p => p.damaged).forEach(p => add("failed", `Backup of ${p.name || p.vmid} is damaged`, `From ${when(p.time)}, on ${p.storage}`, "points", pointKey(p)));
  S.vms.filter(v => v.protection === "none").forEach(v => add("failed", `${v.name} has no backup`, v.jobs.length ? `Waiting for ${v.jobs[0]}` : "Not in any job", "vms", vm(v)));
  S.vms.filter(v => v.protection === "stale").forEach(v => add("warning", `Backup of ${v.name} is old`, `From ${when(v.last)}`, "vms", vm(v)));
  S.vms.filter(v => v.protection === "nojob").forEach(v => add("warning", `${v.name} is no longer backed up`, "Not in an active job", "vms", vm(v)));
  S.vms.filter(v => v.last && !v.offhost).forEach(v => add("warning", `${v.name} is only backed up on its own host`, "Lost if the host breaks", "vms", vm(v)));
  return out.sort((a, b) => (a.level === "failed" ? 0 : 1) - (b.level === "failed" ? 0 : 1));
}
const issueRow = i => html`<button class="issue" data-view="${i.to}" data-pick="${i.key ?? ""}">${icon(i.level, i.level)}<span><b>${i.text}</b><small>${i.sub}</small></span></button>`;
const metric = (name, label, value, sub, to) => html`<button class="metric" data-view="${to}"><span class="box">${icon(name, "", 18)}</span><span><small>${label}</small><b>${value}</b> <em>${sub}</em></span></button>`;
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
  return next < 0 || !isAdmin() ? "" : card("Set up Lifeboat", html`<ol class="steps">${steps.map(([t, sub, done, act], i) => html`<li class="${done ? "done" : i === next ? "next" : ""}">
    <span class="nr">${done ? icon("check", "", 12) : i + 1}</span><span><b>${t}</b><small>${sub}</small></span>${i === next ? html`<button class="btn sm primary" data-act="${act}">${t}</button>` : ""}</li>`)}</ol>`, "wide", html`<small>${steps.filter(x => x[2]).length} of ${steps.length} done</small>`);
}

function overview() {
  const n = f => S.vms.filter(f).length, total = S.vms.length, ok = n(v => v.protection === "ok"), today = S.runs.filter(r => r.kind === "backup" && r.finished > Date.now() / 1000 - 86400);
  const states = [["ok", "var(--c-ok)"], ["stale", "var(--c-warn)"], ["nojob", "var(--c-idle)"], ["none", "var(--c-bad)"]].map(([k, color]) => ({ name: PROTECTION[k][0], color, n: n(v => v.protection === k) }));
  const todo = issues(), stores = VIEWS.storage.list(), busy = S.runs.filter(active);
  const next = S.jobs.filter(j => j.enabled).sort((a, b) => a.next_run - b.next_run);
  const quiet = text => html`<p class="quiet">${text}</p>`;
  return html`<div class="metrics">${metric("shield", "Protected VMs", ok, `of ${total}`, "vms")}${metric("points", "Restore points", S.points.length, `of ${new Set(S.points.map(p => p.server_id + "|" + p.vmid)).size} VMs`, "points")}
      ${metric("clouds", "Copies in the cloud", S.copies.length, `${n(v => v.cloud)} VMs`, "clouds")}${metric("warning", "Needs attention", todo.length, "", "overview")}</div>
    <div class="cards">${setup()}
    ${card("Virtual machines", html`<div class="split">${donut(states, total, "VMs")}<ul class="legend">${states.map(s => html`<li><button data-view="vms" data-filter="${s.name}"><i style="background:${s.color}"></i><span>${s.name}</span><b>${s.n}</b></button></li>`)}</ul></div>`, "", html`<a data-view="vms" href="#">View all</a>`)}
    ${card("Backup jobs", html`<div class="tiles">${["ok", "warning", "failed"].map(k => html`<div>${icon(k, k)}<span>${STATUS[k][0]}</span><b>${today.filter(r => r.status === k).length}</b></div>`)}</div>
      <h3>VM backups per day</h3>${columns(S.days)}`, "", html`<small>Last 24 hours</small>`)}
    ${card("Needs attention", todo.length ? html`<div class="scroll">${todo.slice(0, 30).map(issueRow)}</div>` : html`<div class="allgood">${icon("ok", "ok")}<p>${total ? "Everything looks good." : "Nothing to report yet."}</p></div>`, "", todo.length ? html`<small>${todo.length}</small>` : "")}
    ${card("Protection", html`${meter("Recent backup", ok, total)}${meter("In an active job", n(v => v.jobs.length), total)}${meter("Stored away from the host", n(v => v.offhost), total)}${S.clouds.length ? meter("Copy in the cloud", n(v => v.cloud), total) : ""}${meter("Restore test passed", n(v => v.test?.status === "ok"), total)}`)}
    ${card(busy.length ? "Running now" : "Next jobs", busy.length ? busy.map(r => html`<button class="line" data-view="history" data-pick="${r.id}"><span><b>${r.title}</b><small>${r.status === "queued" ? "Waiting for another run" : `${r.done} of ${r.total} done, ${r.percent == null ? "" : `now at ${r.percent}%, `}${took(r)}`}</small></span><span class="bar"><i class="move" style="width:${r.total ? Math.max(5, (r.done + (r.percent || 0) / 100) / r.total * 100) : 5}%"></i></span></button>`)
      : next.length ? html`<div class="scroll">${next.map(j => html`<button class="line" data-view="jobs" data-pick="${j.id}"><span><b>${j.name}</b><small>${j.vmids ? `${j.vmids.length} VMs` : "All VMs"} on ${serverName(j.server_id)}</small></span><span class="at">${when(j.next_run)}</span></button>`)}</div>` : quiet("No scheduled jobs yet."))}
    ${card("Backup storage", stores.length ? html`<div class="scroll">${stores.map(s => html`<button class="store" data-view="storage" data-pick="${s.server_id}|${s.storage}"><span>${icon("storage")}<b>${s.storage}</b><small>${s.server}</small><em>${s.total ? `${size(s.used)} of ${size(s.total)}` : "Not available"}</em></span><span class="bar thick"><i class="${s.used / s.total > .9 ? "full" : ""}" style="width:${s.total ? s.used / s.total * 100 : 0}%"></i></span></button>`)}</div>` : quiet("No backup storage connected yet."))}</div>`;
}

// ---------- views: columns, rows and the actions in the ribbon ----------
const VIEWS = {
  overview: { title: "Backups", nav: "Overview", sub: () => `${S.servers.length} host${S.servers.length === 1 ? "" : "s"} · ${S.jobs.length} job${S.jobs.length === 1 ? "" : "s"}`, list: () => [], page: overview, actions: () => [["new-job", "New job", true, "primary"]] },
  vms: {
    title: "Virtual machines", sub: () => "Everything on your Proxmox hosts", key: v => v.server_id + "|" + v.vmid, list: () => S.vms, search: v => `${v.name} ${v.vmid} ${v.server} ${PROTECTION[v.protection][0]}`,
    head: ["Name", "ID", "Host", "Status", "Last backup", "Cloud copy", "Last restore test", "Jobs"],
    cells: v => [html`<div class="named">${icon(v.type === "lxc" ? "lxc" : "vms")}<span>${v.name}<div class="sub">${v.type === "lxc" ? "Container" : "VM"}, ${v.status}</div></span></div>`, v.vmid, v.server,
      html`${tag(PROTECTION, v.protection)}${v.last && !v.offhost ? html`<div class="sub">Only on the host itself</div>` : ""}`,
      when(v.last), v.cloud ? when(S.copies.find(c => c.vmid === v.vmid && isHost(c, v.server))?.time) : "–", v.test ? html`${tag(STATUS, v.test.status)}<div class="sub">${when(v.test.finished)}</div>` : "Never", v.jobs.join(", ") || "–"],
    empty: () => S.servers.length ? "There are no VMs on these hosts." : VIEWS.servers.empty(),
    detail: v => { const pts = S.points.filter(p => p.server_id === v.server_id && p.vmid === v.vmid);
      return [v.name, html`${v.test ? html`<p class="lead">Last restore test: ${v.test.message}</p>` : ""}${pts.length ? html`<table><tr><th>Restore point<th>Storage<th class="num">Size</tr>
        ${pts.map(p => html`<tr><td class="time">${when(p.time)}<td>${p.storage}<td class="num">${size(p.size)}</tr>`)}</table>` : html`<div class="empty">No restore points yet.</div>`}`]; },
    actions: v => [["quick", "Quick backup", v, "primary"], ["new-job", "New job", true], ["to-points", "Show restore points", v]] },
  jobs: {
    title: "Jobs", sub: () => "Backups on a schedule", key: j => j.id, list: () => S.jobs,
    head: ["Name", "Host", "VMs", "Schedule", "Storage", "Keeps", "Last result", "Next run"],
    cells: j => [html`<div class="named">${icon("jobs")}<span>${j.name}</span></div>`, serverName(j.server_id), j.vmids ? j.vmids.length : "All", html`${daysText(j.days)}<div class="sub">${j.time}</div>`,
      html`${j.storage}${j.test_storage ? html`<div class="sub">With restore test</div>` : ""}${j.cloud_id ? html`<div class="sub">Copy to ${S.clouds.find(c => c.id === j.cloud_id)?.name}, keeps ${j.cloud_keep}</div>` : ""}`, keepText(j.keep),
      j.last ? html`${result(j.last)}<div class="sub">${when(j.last.finished || j.last.started)}</div>` : "Never run",
      j.enabled ? when(j.next_run) : "Disabled"],
    empty: () => "No jobs yet. A job backs up the VMs you choose, on a schedule.",
    detail: j => j.last && runDetail(j.last.id),
    actions: j => [["new-job", "New job", true, "primary"], ["run-job", "Run now", j && !active(j.last)], stopButton(j?.last),
      ["edit-job", "Edit", j && !active(j.last)], ["toggle-job", j && !j.enabled ? "Enable" : "Disable", j && !active(j.last)], ["del-job", "Delete", j && !active(j.last), "danger"]] },
  points: {
    title: "Restore points", sub: () => "Backups you can restore", key: pointKey, list: () => [...S.points, ...S.copies.map(c => ({ ...c, copy: true, volid: `${c.cloud_id}:${c.path}`, server_id: "cloud", server: c.host, storage: c.cloud }))].sort((a, b) => b.time - a.time), search: p => `${p.name} ${p.vmid} ${p.storage} ${p.server}`,
    head: ["VM", "ID", "Made on", "Size", "Storage", "Host", ""], num: [3],
    cells: p => [html`<div class="named">${icon(p.type === "lxc" ? "lxc" : "vms")}<span>${p.name || "Unknown"}</span></div>`, p.vmid, when(p.time), size(p.size), p.copy ? html`<div class="named">${icon("clouds")}<span>${p.storage}</span></div>` : p.storage, p.server, p.copy ? html`<span class="tag">Encrypted</span>` : html`${p.damaged ? html`<span class="tag bad">Damaged</span> ` : p.checked ? html`<span class="tag ok" title="Read back completely on ${when(p.checked)}">Checked</span> ` : ""}${p.protected ? html`<span class="tag">Protected</span> ` : ""}${p.incremental ? html`<span class="tag">Incremental</span>` : ""}`],
    empty: () => "No backups found on the connected storage.",
    actions: p => p?.copy ? [["fetch", "Download to storage", true, "primary"]] : [["restore", "Restore", p, "primary"], ["test", "Test restore", p], ["check", "Check file", p && !p.incremental], ["protect", p?.protected ? "Remove protection" : "Protect", p], ["del-point", "Delete", p && !p.protected, "danger"]] },
  clouds: {
    title: "Cloud", sub: () => "Encrypted copies outside your network", key: c => c.id, list: () => S.clouds, num: [3, 4],
    head: ["Name", "Type", "Location", "Copies", "Size", "Upload limit", "Checked"],
    cells: c => [html`<div class="named">${icon("clouds")}<span>${c.name}</span></div>`, c.type === "google" ? "Google Drive" : "Microsoft 365", c.where, c.files, size(c.size), c.upload_limit ? `${c.upload_limit} Mbit/s` : "None", when(c.synced)],
    empty: () => "No cloud connected. Keep an encrypted second copy in SharePoint, OneDrive or Google Drive, in case your home and NAS are lost.",
    actions: c => [["add-cloud", "Connect cloud", true, "primary"], ["sync-cloud", "Check contents", c], ["cloud-key", "Recovery key", c], ["del-cloud", "Disconnect", c, "danger"]] },
  storage: {
    title: "Storage", sub: () => "Where Proxmox writes the backups", key: s => s.server_id + "|" + s.storage,
    list: () => S.servers.flatMap(v => v.storages.filter(s => s.content.includes("backup")).map(s => ({ ...s, server_id: v.id, server: v.name }))),
    head: ["Name", "Type", "Host", "Used", "Free", "Cloud access", ""], num: [4],
    cells: s => [html`<div class="named">${icon("storage")}<span>${s.storage}</span></div>`, s.type.toUpperCase(), s.server,
      s.total ? html`<div class="bar"><i class="${s.used / s.total > .9 ? "full" : ""}" style="width:${Math.round(s.used / s.total * 100)}%"></i></div><div class="sub">${size(s.used)} of ${size(s.total)}</div>` : "–",
      s.total ? size(s.total - s.used) : "–", s.cloud_access || "Not set",
      !s.available ? html`<span class="tag bad">Not available</span>` : s.type === "pbs" ? html`<span class="tag ok">Incremental</span>` : s.own && !s.remote ? html`<span class="tag warn">Disk of Lifeboat</span>` : s.remote ? html`<span class="tag ok">Separate from host</span>` : html`<span class="tag warn">On the host itself</span>`],
    empty: () => S.servers.length ? "No backup storage yet. Connect a NAS share or a USB disk." : VIEWS.servers.empty(),
    actions: s => [["add-storage", "Connect storage", S.servers.length, "primary"], ["share", "Cloud access", s && s.type !== "pbs"], ["del-storage", "Disconnect", s, "danger"]] },
  servers: {
    title: "Hosts", sub: () => S.nimbus.url && `From Nimbus at ${S.nimbus.url}. Add or remove them there.`, key: s => s.id, list: () => S.servers,
    head: ["Name", "Nodes", "VMs", "Connection"],
    cells: s => [html`<div class="named">${icon("servers")}<span>${s.name}</span></div>`, Object.keys(s.nodes).join(", ") || "–", S.vms.filter(v => v.server_id === s.id).length,
      S.nimbus.problem ? html`<span class="tag">Unknown</span>` : s.error ? html`<span class="tag bad">Problem</span><div class="sub">${s.error}</div>` : html`<span class="tag ok">Connected</span>`],
    empty: () => S.nimbus.url ? "Nimbus has no active Proxmox hosts. Add one in Nimbus first." : null,
    actions: () => [["nimbus", S.nimbus.url ? "Change Nimbus connection" : "Connect Nimbus", true, S.nimbus.url ? "" : "primary"]] },
  history: {
    title: "History", sub: () => "Backups, restores, tests and copies", key: r => r.id, list: () => S.runs, search: r => r.title,
    head: ["Name", "Type", "Result", "Started", "Duration", "Size", "Progress"], num: [5],
    cells: r => [r.title, KINDS[r.kind], result(r), when(r.started || r.queued), took(r), r.size ? size(r.size) : "–", r.percent == null ? `${r.done} of ${r.total}` : `${r.done} of ${r.total}, now at ${r.percent}%`],
    empty: () => "Nothing has run yet.",
    detail: r => runDetail(r.id),
    actions: r => [stopButton(r)] },
  settings: { title: "Settings", list: () => [], actions: () => [] },
};

function runDetail(id) {
  if (runInfo?.id !== id) { loadRun(id); return ["Loading", ""]; }
  const r = runInfo;
  const data = r.items.some(i => i.stats.read || i.stats.size);
  return [html`${r.title} ${result(r)}`, html`${data ? figures(r.items) : ""}${r.items.length ? html`<table><tr><th>VM<th>Action<th>Result<th>Duration${data ? html`<th class="num">Read<th class="num">Speed<th class="num">Size` : ""}<th>Message</tr>${r.items.map(({ stats: s, ...i }) =>
    html`<tr><td>${i.name}<td>${KINDS[i.kind]}<td>${tag(STATUS, i.status)}<td class="time">${took(i)}${data ? html`<td class="num">${s.read ? size(s.read) : ""}<td class="num">${s.read && s.seconds ? `${size(s.read / s.seconds)}/s` : ""}<td class="num">${s.size ? size(s.size) : ""}` : ""}<td>${i.status === "running" && s.percent != null ? html`<span class="bar"><i class="move" style="width:${s.percent}%"></i></span>` : ""}${i.message}</tr>`)}</table>` : ""}<pre>${r.log || "No log yet."}</pre>`];
}
/** What a backup run moved, and whether the files were read back. */
function figures(items) {
  const all = items.filter(i => i.kind === "backup"), checks = items.filter(i => i.kind === "check"), sum = (list, k) => list.reduce((n, i) => n + (i.stats[k] || 0), 0);
  const read = sum(all, "read"), stored = sum(all, "size"), empty = sum(all, "zero"), timed = all.filter(i => i.stats.seconds), seconds = sum(timed, "seconds"), good = checks.filter(i => i.status === "ok").length;
  const box = (label, value, note) => html`<div><small>${label}</small><b>${value}</b><em>${note}</em></div>`;
  return html`<div class="figures">${box("Backed up", `${all.filter(i => ["ok", "warning"].includes(i.status)).length} of ${all.length}`, all.length === 1 ? "VM" : "VMs")}
    ${box("Read from disks", read ? size(read) : "–", empty ? `${size(empty)} of it empty` : "")}${box("Stored", stored ? size(stored) : "–", stored && read ? `${Math.max(1, Math.round(stored / read * 100))}% of what was read` : "")}
    ${box("Speed", seconds ? `${size(sum(timed, "read") / seconds)}/s` : "–", seconds ? "while reading" : "")}${box("Files checked", checks.length ? `${good} of ${checks.length}` : all.some(active) ? "–" : "None", checks.length ? good === checks.length ? "read back and whole" : checks.some(active) ? "busy" : "see the messages" : all.some(active) ? "after the last VM" : "see the log")}</div>`;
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
    put($("#app"), html`<div class="shell"><header class="topbar"><button class="topbar-btn burger" data-act="menu" aria-label="Menu">${icon("menu", "", 18)}</button>
        <a class="brand" href="#" data-view="overview">${brandName(36)}</a><div class="page-title"></div>
        <label class="topbar-search">${icon("search")}<input id="filter" type="search" placeholder="Search…" aria-label="Search" autocomplete="off"><kbd>Ctrl K</kbd></label><div class="tools"></div></header>
      <aside class="aside"><nav aria-label="Primary"></nav><button class="nav-foot" data-act="collapse">${icon("left", "", 12)}<span>Collapse</span></button></aside>
      <main class="main"><div class="pagehead"></div><div class="body"></div><section class="detail" hidden aria-label="Details"></section></main>
      <footer class="app-footer"></footer></div>`);
    try { $(".shell").classList.toggle("collapsed", localStorage.getItem("lifeboat.menu") === "icons"); } catch { /* the wide menu then */ }
  }
  const v = VIEWS[view], sel = current(), name = x => x.nav || x.title;
  document.title = `${appName()} - ${name(v)}`;
  $(".page-title").textContent = name(v);
  if ($("#filter").value !== filter) $("#filter").value = filter;
  swap($(".aside nav"), NAV.map(([group, keys]) => html`<div class="nav-cat">${group ? html`<div class="nav-group">${group}</div>` : ""}${keys.filter(k => k !== "settings" || isAdmin()).map(k =>
    html`<button class="nav-link" data-view="${k}" title="${name(VIEWS[k])}" ${k === view ? new Safe('aria-current="page"') : ""}>${icon(k)}<span>${name(VIEWS[k])}</span></button>`)}</div>`));
  const list = notices(), fresh = list.filter(n => n.at > mine.get("seen")).length, still = open && open === render.open ? "still" : "";
  render.open = open;
  swap($(".tools"), html`<button class="topbar-btn bell" data-act="bell" aria-haspopup="dialog" aria-expanded="${open === "bell"}" aria-label="${fresh ? `Notifications, ${fresh} new` : "Notifications"}" title="Notifications">${icon("bell", "", 20)}${fresh ? html`<span class="count">${fresh > 9 ? "9+" : fresh}</span>` : ""}</button>
    ${open === "bell" ? html`<div class="notices ${still}" role="dialog" aria-label="Notifications"><header><b>Notifications</b>${list.length ? html`<button class="link" data-act="clear-notices">Clear all</button>` : ""}</header>${list.length ? html`<ul>${list.map(n =>
      html`<li><button class="${n.at > render.seen ? "new" : ""}" ${n.run ? new Safe(`data-view="history" data-pick="${+n.run}"`) : ""}><span class="dot">${icon(NOTICE[n.kind], n.kind)}</span><span>${n.title ? html`<b>${n.title}</b>` : ""}<span>${n.text}</span><time>${ago(n.at)}</time></span></button></li>`)}</ul>` : html`<div class="none">${icon("bell", "", 24)}<p>Nothing new.</p></div>`}</div>` : ""}
    <button class="topbar-btn" data-act="theme" aria-label="Switch to ${dark() ? "light" : "dark"} mode" title="${dark() ? "Light" : "Dark"} mode">${SUN_MOON()}</button>
    <button class="topbar-menu" data-act="user" aria-haspopup="menu" aria-expanded="${open === "user"}"><span class="avatar" aria-hidden="true">${initials(S.user.name)}</span><span class="who"><b>${S.user.name}</b><small>${ROLE[S.user.role]}</small></span>${icon("down", "", 12)}</button>
    ${open === "user" ? html`<div class="menu ${still}" role="menu">${isAdmin() ? html`<button role="menuitem" data-view="settings">${icon("settings", "", 14)}Settings</button><hr>` : ""}<button role="menuitem" class="red" data-act="logout">${icon("out", "", 14)}Sign out</button></div>` : ""}`);
  swap($(".app-footer"), html`<small>${L.version} · Powered by Willems Consultancy</small>`);

  if (render.view !== view) {  // a page that opens moves in; one that is only refreshed stays still
    render.view = view; $(".main").classList.remove("arrive"); void $(".main").offsetWidth; $(".main").classList.add("arrive");
    clearTimeout(render.t); render.t = setTimeout(() => $(".main")?.classList.remove("arrive"), 900);
  }
  swap($(".pagehead"), html`<h1>${v.title}</h1><p>${v.sub?.()}</p><div class="acts">${v.actions(sel).filter(a => may(a[0], sel)).filter(a => a[2] || a[3] !== "primary" || !v.list().length || sel).map(([act, text, on, cls]) =>
    html`<button class="btn sm ${cls}" data-act="${act}" ${on ? "" : new Safe("disabled")}>${act.startsWith("add") || act.startsWith("new") ? icon("plus", "", 13) : ""}${text}</button>`)}${v.head ? html`<button class="btn sm icon" data-act="refresh" aria-label="Refresh" title="Refresh">${icon("refresh", "", 14)}</button>` : ""}</div>`);

  $(".pagehead").hidden = view === "settings";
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
      : html`<div class="empty">${none ? html`<p>${none}</p>` : html`<p>Connect Lifeboat to Nimbus to see your Proxmox hosts and make backups.</p>${isAdmin() ? html`<button class="btn primary" data-act="nimbus">Connect Nimbus</button>` : ""}`}</div>`}`);
  const d = sel && v.detail?.(sel), box = $(".detail");
  box.hidden = !d;
  if (d) { const y = box.scrollTop; put(box, html`<header><strong>${d[0]}</strong></header>${d[1]}`); box.scrollTop = y; }
}

async function refresh(fresh) {
  clearTimeout(timer);
  try {
    const before = S;
    S = await api("state" + (fresh ? "?fresh=true" : ""));
    tell(before);
    if (runInfo) runInfo = await api("runs/" + runInfo.id).catch(() => null);
    render();
  } catch (e) { if (S) toast(e.message, true); if (!S) return; }
  timer = setTimeout(refresh, S.runs.some(active) ? 3000 : 20000);
}

const mark = px => html`<img class="mark" src="${L.icon || "icon.svg?c=" + L.accent?.slice(1)}" alt="" width="${px}" height="${px}">`;
/** The logo of the house style, or else Lifeboat's own mark. A wide logo carries the name itself. */
const brandName = px => L.logo ? html`<span class="logo"><img src="${L.logo}" alt="${appName()}" data-logo></span><span>${appName()}</span>` : html`${mark(px)}<span>${appName()}</span>`;
/** As Bastion does: is the logo wide, and is it all white or all dark? Then the style sheet can keep it visible. */
document.addEventListener("load", e => {
  const img = e.target;
  if (!img.dataset || !("logo" in img.dataset)) return;
  const w = 48, h = Math.max(1, Math.round(48 * img.naturalHeight / Math.max(1, img.naturalWidth))), c = Object.assign(document.createElement("canvas"), { width: w, height: h }), x = c.getContext("2d");
  x.drawImage(img, 0, 0, w, h);
  const d = x.getImageData(0, 0, w, h).data;
  let sum = 0, n = 0, colour = 0;
  for (let i = 0; i < d.length; i += 4) if (d[i + 3] >= 128) { n++; sum += .2126 * d[i] + .7152 * d[i + 1] + .0722 * d[i + 2]; colour += Math.max(d[i], d[i + 1], d[i + 2]) - Math.min(d[i], d[i + 1], d[i + 2]) > 60; }
  const tone = !n || n > w * h * .9 || colour > n * .15 ? "" : sum / n > 220 ? "white" : sum / n < 40 ? "dark" : "";
  img.parentElement.className = `logo ${img.naturalWidth > img.naturalHeight * 2 ? "wide" : ""} ${tone}`;
}, true);
/** Shows a house style, saved or not. The same style sheet as look_css in app.py. */
function wear(look) {
  L = { ...L, ...look };
  $("#house-style").textContent = `:root{--primary:${L.accent}}` + (L.page ? `html:not(.dark){--bg:${L.page};--nav:${L.page}}` : "");
  if ($(".brand")) swap($(".brand"), brandName(36));
  $("link[rel=icon]").href = L.icon || "icon.svg?c=" + L.accent.slice(1);
  if ($(".shell")) document.title = `${appName()} - ${VIEWS[view].nav || VIEWS[view].title}`;
}

const initials = n => { const p = n.split(/[^\p{L}\p{N}]+/u).filter(Boolean); return (p.length > 1 ? p[0][0] + p[1][0] : (p[0] || "?").slice(0, 2)).toUpperCase(); };
const SUN_MOON = () => new Safe(`<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${dark()
  ? '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>' : '<path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"/>'}</svg>`);

const WELCOME = "Here you back up your virtual machines and get them back when something breaks. Sign in to see how they are doing.";
/** Straight on to the provider, but only when Lifeboat is opened: not after signing out, an error, a reload or /?choose. */
const mayGoOn = () => { const q = new URLSearchParams(location.search), out = sessionStorage.getItem("lifeboat.out"); sessionStorage.removeItem("lifeboat.out");
  return !out && !q.has("error") && !q.has("choose") && performance.getEntriesByType("navigation")[0]?.type === "navigate"; };
let opened = false;
async function showLogin() {
  clearTimeout(timer); S = null; view = "overview"; $("#dialog").close();
  if (!opened) {
    opened = true;
    if (mayGoOn() && (await api("sso").catch(() => ({}))).direct) return location.replace("/api/sso/start");
  }
  const error = new URLSearchParams(location.search).get("error");
  if (error) history.replaceState(null, "", "/");
  notes = []; wear(saved);
  put($("#app"), html`<main class="signin" ${L.photo ? new Safe(`style="background-image:url('${esc(L.photo)}')"`) : ""}><div class="signin-box">
    <section class="intro"><div class="signin-brand">${brandName(28)}</div><h1>${L.claim || `Welcome to ${appName()}`}</h1><p>${L.text || WELCOME}</p></section>
    <section class="signin-panel"></section></div><span class="powered">Powered by Willems Consultancy · ${L.version}</span></main>`);
  api("sso").catch(() => ({})).then(({ name }) => {
    const panel = $(".signin-panel");
    if (!panel) return;
    const go = html`<span class="go" aria-hidden="true">${icon("right", "", 14)}</span>`, note = error ? html`<div class="error" role="alert">${error}</div>` : "";
    const form = () => { put(panel, html`<div class="signin-card"><h2>Sign in</h2><form id="login">${name ? "" : note}<div class="error" role="alert"></div>
      <label class="field"><span>Password</span><input name="password" type="password" autocomplete="current-password" required><small>The first password is in the log: docker compose logs lifeboat</small></label>
      <div class="signin-acts">${name ? html`<button type="button" class="btn" data-back>Back</button>` : ""}<button class="btn primary">Sign in</button></div></form></div>`);
      $("[name=password]").focus(); if (name) $("[data-back]").onclick = choose; };
    const choose = () => { put(panel, html`<div class="signin-card"><h2>Sign in</h2>${note}<ul class="ways">
      <li><button data-form>${icon("user", "", 20)}<span>Sign in with the Lifeboat password</span>${go}</button></li>
      <li><a href="/api/sso/start">${icon("key", "", 20)}<span>Sign in with ${name}</span>${go}</a></li></ul></div>`); $("[data-form]").onclick = form; };
    if (name) choose(); else form();
  });
}

// ---------- settings: built like those of Nimbus, with the branding of Bastion ----------
const GROUPS = [
  { id: "security", label: "Security", icon: "shield", tabs: [["signin", "Single sign-on"], ["password", "Password"]] },
  { id: "appearance", label: "Appearance", icon: "grid", tabs: [["branding", "Branding"], ["signinpage", "Sign-in page"]] },
  { id: "notifications", label: "Notifications", icon: "bell", tabs: [["mail", "Email / SMTP"], ["webhook", "Webhook"]] },
  { id: "system", label: "System", icon: "settings", tabs: [["nimbus", "Connection"]] },
];
let tab = "signin", pics = {}, clean = "";  // pics: pictures that are chosen or removed, but not saved yet
const ACCENTS = ["#0078d4", "#0a7a3f", "#5e5ce6", "#bf3989", "#d70015", "#c2410c", "#0e7490", "#1d1d1f"], PAGES = ["", "#ffffff", "#f7f6f2", "#f2f6f3", "#f1f4f9", "#f7f3f6"];
const PICTURES = { logo: ["logo", "image/png,image/jpeg,image/webp,image/svg+xml", 1024, "PNG, SVG, JPEG or WebP, up to 1 MB. A white logo gets a dark plate on light places."],
  icon: ["icon", "image/png,image/svg+xml,image/x-icon,.ico", 512, "The browser tab, and the top bar without a logo. Square PNG, SVG or ICO, up to 512 kB."],
  photo: ["photo", "image/jpeg,image/png,image/webp", 8192, "JPEG, PNG or WebP, up to 8 MB; a wide photo works best. Without one the page is a calm gradient in the accent colour."] };
const part = (title, lead, body, aside = "") => html`<section class="panel"><header><div><h2>${title}</h2>${lead ? html`<p class="lead">${lead}</p>` : ""}</div>${aside}</header>${body}</section>`;
const toggle = (label, name, on, hint) => html`<label class="toggle"><span><b>${label}</b>${hint ? html`<small>${hint}</small>` : ""}</span><input type="checkbox" role="switch" name="${name}" ${on ? new Safe("checked") : ""}></label>`;
const copyField = (label, key) => html`<div class="field"><span>${label}</span><div class="copy"><input readonly data-address="${key}" aria-label="${label}"><button type="button" class="btn" data-act="copy-value">Copy</button></div></div>`;
const colour = (label, name, value, presets, hint) => html`<div class="field"><span>${label}</span><div class="colour"><input name="${name}" value="${value}" placeholder="Standard" maxlength="7" pattern="#[0-9a-fA-F]{6}" ${name === "accent" ? "required" : ""} aria-label="${label}"><label class="well" title="Choose a colour"><input type="color" data-well="${name}" value="${value || "#fafafa"}" aria-label="Choose: ${label}"></label></div>
  <div class="swatches">${presets.map(c => html`<button type="button" data-act="swatch" data-name="${name}" data-c="${c}" style="--c:${c || "#fafafa"}" title="${c || "Standard"}" aria-label="${c || "Standard"}"></button>`)}</div><small>${hint}</small></div>`;
const picture = (key, label, preview) => html`<div class="field"><span>${label}</span>${preview}<div class="picks"><label class="btn sm">${icon("upload", "", 12)}${L[key] ? "Replace" : "Upload"} ${PICTURES[key][0]}<input type="file" data-pic="${key}" accept="${PICTURES[key][1]}"></label>${L[key] ? html`<button type="button" class="btn sm" data-act="drop-pic" data-pic="${key}">Remove</button>` : ""}</div><small>${PICTURES[key][3]}</small></div>`;
const logoShown = () => picture("logo", "Logo", html`<div class="pv-logo"><div class="on-bar">${L.logo ? html`<span class="logo"><img src="${L.logo}" alt="Logo on the top bar" data-logo></span>` : "No logo"}</div><div class="on-page">${L.logo ? html`<span class="logo"><img src="${L.logo}" alt="Logo on the sign-in page" data-logo></span>` : "No logo"}</div></div>`);
const iconShown = () => picture("icon", "Icon", html`<div class="pv-icon"><span class="on-tab">${mark(16)}<span>${appName()}</span></span><span class="on-bar">${mark(28)}</span></div>`);
const photoShown = () => picture("photo", "Background photo", "");
const pageShown = () => html`<div class="pv-page signin" ${L.photo ? new Safe(`style="background-image:url('${esc(L.photo)}')"`) : ""}><div class="signin-box"><div class="intro"><div class="signin-brand">${brandName(16)}</div><b>${L.claim || `Welcome to ${appName()}`}</b><p>${L.text || WELCOME}</p></div><div class="signin-panel"><b>Sign in</b><i></i><i></i><i class="go"></i></div></div></div>`;

const TABS = {
  signin: () => { const c = S.sso || {}; return html`<form id="sso-form">${part("Single sign-on", "Sign in with Keystone or any other OpenID Connect provider. The Lifeboat password keeps working, for when that is down.", html`
    <div class="toggles">${toggle("Enable single sign-on", "enabled", c.enabled, "People can sign in through the provider")}${toggle("Go straight to the provider", "direct", c.direct !== false, html`Without a click. For the password: <code>/?choose</code>`)}</div>
    <div class="grid four">${select("Identity provider", "provider", [["keystone", "Keystone"], ["oidc", "Another OpenID Connect provider"]], c.provider || "keystone")}
      ${field("Address of the provider", "issuer", c.issuer, "", 'type="url" placeholder="https://keystone.example.com"')}${field("Address of Lifeboat", "public_url", c.public_url || location.origin, "", 'type="url"')}
      ${field("Client ID", "client_id", c.client_id, "", 'autocomplete="off"')}${field("Client secret", "client_secret", "", "", `type="password" autocomplete="new-password" placeholder="${c.has_secret ? "Unchanged" : ""}"`)}
      <div class="other">${field("Name on the button", "name", c.provider === "oidc" ? c.name : "")}</div><div class="other">${field("Claim with the groups", "claim", c.claim || "groups")}</div><div class="other">${field("Scopes", "scope", c.scope || "openid profile email")}</div>
      ${field("Group of administrators", "group", c.group ?? "admins", "Can do everything")}${field("Group of operators", "operator_group", c.operator_group, "Run, restore and test, not delete", 'placeholder="None"')}${field("Group of viewers", "viewer_group", c.viewer_group, "Can only look", 'placeholder="None"')}</div>
    <h3>Enter these at the provider<span class="ks">, in Keystone under Admin › Applications › Add › My own app</span></h3>
    <div class="grid">${copyField("Redirect URI", "/api/sso/callback")}${copyField("After signing out", "/")}${copyField("Tile address", "/api/sso/start")}</div>`)}</form>`; },
  password: () => html`<form id="password">${part("Password", "The password of Lifeboat itself, at least 10 characters. Everyone signs in again afterwards.", html`<div class="grid">${field("Current password", "current", "", "", 'type="password" autocomplete="current-password" required')}${field("New password", "new", "", "", 'type="password" autocomplete="new-password" minlength="10" required')}</div>`)}</form>`,
  branding: () => html`<form id="look">${part("Branding", "Shown in the top bar, in the browser tab and on the sign-in page. Changes preview straight away.", html`<div class="grid">
      ${field("Title", "title", L.title, "The name of this app", 'maxlength="40" placeholder="Lifeboat"')}<div id="pv-logo">${logoShown()}</div><div id="pv-icon">${iconShown()}</div>
      ${colour("Accent colour", "accent", L.accent, ACCENTS, "Buttons, links and the current menu item")}${colour("Background", "page", L.page, PAGES, "Behind the panels, in the light theme")}</div>`, html`<button type="button" class="btn sm" data-act="plain-look">Use standard</button>`)}</form>
    <form id="copy-look">${part("Take over from Bastion or Nimbus", "Copies the colours, logo, icon and sign-in photo, so that Lifeboat looks the same. Copy again after a change there.", html`<div class="copy wide-copy"><input name="url" type="url" required placeholder="https://bastion.example.com" aria-label="Address of Bastion or Nimbus"><button class="btn primary">Copy</button></div>`)}</form>`,
  signinpage: () => html`<form id="look">${part("Sign-in page", "What people see before they sign in.", html`<div class="halves"><div><div id="pv-photo">${photoShown()}</div>
      ${field("Welcome title", "claim", L.claim, "", `maxlength="120" placeholder="Welcome to ${esc(appName())}"`)}
      <label class="field"><span>Welcome text</span><textarea name="text" maxlength="300" rows="4" placeholder="${WELCOME}">${L.text}</textarea></label></div>
    <div class="field"><span>Preview</span><div id="pv-page">${pageShown()}</div></div></div>`)}</form>`,
  mail: () => { const m = S.mail || {}; return html`<form id="mail">${part("Email reports", "What happened in each run. Lifeboat only sends mail when this is on.", html`
    <div class="toggles">${toggle("Send email reports", "enabled", S.mail && m.enabled !== false, "Runs with warnings or failures")}${toggle("Successful runs too", "always", m.when !== "problems", "A report after every run")}</div>
    <div class="grid">${field("SMTP host", "host", m.host, "", 'placeholder="mail.smtp2go.com"')}${field("Port", "port", m.port ?? 587, "", 'type="number" min="1" max="65535"')}${select("Security", "security", [["starttls", "STARTTLS"], ["ssl", "TLS"], ["none", "None"]], m.security)}
      ${field("User name", "username", m.username, "", 'autocomplete="off"')}${field("Password", "password", "", "", `type="password" autocomplete="new-password" placeholder="${m.has_password ? "Unchanged" : ""}"`)}${field("Sender address", "sender", m.sender, "", 'placeholder="lifeboat@example.com"')}
      ${field("Recipients", "to", m.to, "Separate addresses with a comma", 'placeholder="you@example.com"')}</div>`, html`<button type="button" class="btn sm" data-act="test-mail">Send test message</button>`)}</form>`; },
  webhook: () => html`<form id="webhook">${part("Webhook", "Lifeboat sends title, status and message here as JSON when a run fails or has warnings. A Home Assistant webhook works. Leave empty to turn it off.", field("Address", "url", S.webhook, "", 'type="url" placeholder="http://homeassistant:8123/api/webhook/…"'))}</form>`,
  nimbus: () => html`${part("Nimbus", "Lifeboat reaches Proxmox only through Nimbus.", html`<dl><dt>Status</dt><dd>${S.nimbus.problem ? html`<span class="tag bad">Problem</span> ${S.nimbus.problem}` : S.nimbus.url ? html`<span class="tag ok">Connected</span>` : html`<span class="tag">Not connected</span>`}</dd><dt>Address</dt><dd>${S.nimbus.url || "–"}</dd><dt>Hosts</dt><dd>${S.servers.map(x => x.name).join(", ") || "–"}</dd></dl>`,
      html`<button class="btn sm" data-act="nimbus">${S.nimbus.url ? "Change connection" : "Connect Nimbus"}</button>`)}${part("About", "", html`<dl><dt>Version</dt><dd><code>${L.version}</code></dd></dl>`)}`,
};
const mainForm = () => $(".pane form:not(#copy-look)");
const values = f => JSON.stringify([...new FormData(f)].filter(([, v]) => typeof v === "string"));
const dirty = () => { const f = mainForm(); return !!f && (values(f) !== clean || Object.keys(pics).length > 0); };
function settingsPage() {
  const group = GROUPS.find(g => g.tabs.some(([id]) => id === tab));
  pics = {}; wear(saved); setTimeout(() => { const f = mainForm(); ssoFields(); clean = f ? values(f) : ""; settingsState(); });
  return html`<div class="settings"><div class="subnav"><h3>Settings</h3><div>${GROUPS.map(g => html`<button class="subnav-item" data-act="tab" data-tab="${g.tabs[0][0]}" ${g === group ? new Safe('aria-current="page"') : ""}>${icon(g.icon, "", 14)}${g.label}</button>`)}</div></div>
    <div class="pane"><h1>${group.label}</h1>${group.tabs.length > 1 ? html`<div class="tabrow"><div role="tablist" aria-label="${group.label}">${group.tabs.map(([id, t]) => html`<button role="tab" data-act="tab" data-tab="${id}" aria-selected="${id === tab}">${t}</button>`)}</div><div class="tabacts"></div></div>` : ""}${TABS[tab]()}</div></div>`;
}
/** Save and Reset, which only work when something changed. */
function settingsState() {
  const f = mainForm();
  if ($(".tabacts")) swap($(".tabacts"), f ? html`<span class="error" role="alert"></span>${dirty() ? html`<button type="button" class="btn sm" data-act="reset">${icon("undo", "", 12)}Reset</button>` : ""}<button class="btn sm primary" form="${f.id}" ${dirty() ? "" : "disabled"}>${tab === "password" ? "Change password" : "Save"}</button>` : "");
}
/** Shows what is filled in for the house style, before it is saved. */
function previewLook(redraw) {
  const f = mainForm(), v = Object.fromEntries(new FormData(f)), good = /^#[0-9a-fA-F]{6}$/;
  if ("accent" in v && !good.test(v.accent)) v.accent = L.accent;
  if ("page" in v && v.page && !good.test(v.page)) v.page = L.page;
  wear({ ...v, ...pics });
  for (const w of f.querySelectorAll("[data-well]")) w.value = L[w.dataset.well] || "#fafafa";
  if ($("#pv-page")) swap($("#pv-page"), pageShown());
  if ($("#pv-icon")) swap($("#pv-icon"), iconShown());
  if (redraw && $("#pv-logo")) swap($("#pv-logo"), logoShown());
  if (redraw && $("#pv-photo")) swap($("#pv-photo"), photoShown());
}
/** Shows what belongs to the chosen provider. */
function ssoFields() {
  const f = $("#sso-form");
  if (!f) return;
  const other = f.provider.value === "oidc", base = f.public_url.value.trim().replace(/\/+$/, "") || location.origin;
  f.querySelectorAll(".other").forEach(e => { e.hidden = !other; });
  $(".ks", f).hidden = other;
  f.querySelectorAll("[data-address]").forEach(e => { e.value = base + e.dataset.address; });
}
function mailBody(b) { b.port = +b.port || 587; b.enabled = !!b.enabled; b.when = b.always ? "always" : "problems"; delete b.always; return b; }
const asData = file => new Promise((ok, no) => { const r = new FileReader(); r.onload = () => ok(r.result); r.onerror = () => no(new Error("That file could not be read")); r.readAsDataURL(file); });

// ---------- dialogs ----------
function dialog(title, fields, button, submit, danger) {
  const d = $("#dialog");
  d.className = "";
  put(d, html`<form><header>${title}</header><div class="fields">${fields}<div class="error" role="alert"></div></div>
    <footer><button type="button" class="btn" data-act="close">Cancel</button><button class="btn ${danger ? "danger" : "primary"}">${button}</button></footer></form>`);
  $("form", d).onsubmit = async e => {
    e.preventDefault();
    const go = e.submitter || $("footer .btn:last-child", d); go.disabled = true; go.classList.add("busy"); $(".error", d).textContent = "";
    try { if (await submit(new FormData(e.target), e.target) !== false) { d.close(); await refresh(true); } }
    catch (err) { $(".error", d).textContent = err.message; $(".error", d).scrollIntoView({ block: "nearest" }); }
    go.disabled = false; go.classList.remove("busy");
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
    ${select("Type", "type", [["nfs", "NFS export on a NAS"], ["cifs", "SMB share on a NAS or Windows"], ["dir", "Disk mounted on the Proxmox host, such as USB"], ["pbs", "Proxmox Backup Server, for incremental backups"], ["own", "Disk of the machine that runs Lifeboat"]], S.disk.total ? "own" : "")}
    ${field("Name", "name", "", "Letters, numbers, dots and dashes. This name also shows up in Proxmox.", "required")}<div id="by-type"></div>
    <p class="hint" id="pass-hint">Proxmox writes to the storage directly. Lifeboat passes on the password but does not keep it.</p>`, "Connect", async f => {
    if (f.get("type") === "own") await api("storages/own", { server_id: +f.get("server_id"), name: f.get("name"), server: f.get("server") || "", outside: !!f.get("outside") });
    else await api("storages", { ...Object.fromEntries(f), server_id: +f.get("server_id") }); toast("Storage connected");
  });
  const draw = () => { const t = $("#dialog [name=type]").value; $("#pass-hint").hidden = t === "own";
    put($("#by-type"), t === "own" ? S.disk.total ? html`${field("Address of this machine", "server", /^[\d.]+$/.test(location.hostname) ? location.hostname : "", `As Nimbus reaches it, on port 445. Proxmox itself needs no way to it. The disk has ${size(S.disk.free)} free of ${size(S.disk.total)}.`, 'required placeholder="10.0.0.20"')}
        <div style="margin-top:12px">${check("This machine and its disk are not on the Proxmox host above, so the backups survive when that host breaks", "outside", false)}</div>`
      : html`<div class="note">${S.disk.problem || "The disk is not shared yet."} On the machine that runs Lifeboat, mount the disk on <code>/mnt/backup</code>. Then, in the folder with compose.yaml:<br><code>echo COMPOSE_PROFILES=disk >> .env</code><br><code>docker compose up -d</code><br>After that, close this window and open it again.</div>` : t === "pbs" ? html`<div class="row">${field("Address", "server", "", "", 'required placeholder="10.0.0.8"')}${field("Datastore", "path", "", "", "required")}${field("Namespace", "namespace", "", "", 'placeholder="None"')}</div>
        <div class="row">${field("User name", "username", "", "", 'required autocomplete="off" placeholder="lifeboat@pbs"')}${field("Password", "password", "", "", 'type="password" required autocomplete="off"')}</div>
        ${field("Fingerprint of the certificate", "fingerprint", "", "On its dashboard under Show Fingerprint. Leave empty for a certificate that Proxmox already trusts.", 'autocomplete="off"')}
        <p class="hint">Give each host its own namespace. Keep the datastore on disks outside this host, or its backups are lost with it.</p>` : t === "dir" ? field("Folder", "path", "", "This must be the mount point itself. If the disk is missing, backups fail instead of filling the system disk.", 'required placeholder="/mnt/backup"')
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
      mode: f.get("mode"), compress: f.get("compress") || "zstd", test_storage: f.get("test_storage") || null, cloud_id: +f.get("cloud_id") || null, cloud_keep: +f.get("cloud_keep") || 2, enabled: !!f.get("enabled") }, old ? "PUT" : "POST");
    view = "jobs"; toast(old ? "Job saved" : "Job created");
  });
  $("#dialog").className = "wide";
  const box = $("#dialog"), draw = () => {
    const sid = +$("[name=server_id]", box).value, srv = S.servers.find(s => s.id === sid);
    put($("#vm-list"), S.vms.filter(v => v.server_id === sid).map(v => check(`${v.name} (${v.vmid})`, "vmids", j.server_id === sid && j.vmids?.includes(v.vmid), v.vmid)));
    const targets = srv.storages.filter(s => s.content.includes("backup")).sort((a, b) => b.remote - a.remote);
    put($("#job-storage"), html`${targets.length ? select("Save backups on", "storage", targets.map(s => [s.storage, storageText(s) + (s.type === "pbs" ? ", incremental" : s.remote ? "" : ", on the host itself")]), j.storage, html`<span id="storage-hint"></span>`) : html`<div class="notice" style="margin:12px 0 0">This host has no backup storage. Connect one under Storage first.</div>`}
      ${select("Restore test after each run", "test_storage", [["", "No test"], ...vmStorages(sid, "qemu").map(s => [s.storage, `Yes, restore temporarily to ${storageText(s)}`])], j.test_storage || "", "Restores one VM per run to a temporary copy without network, boots it, checks it and removes it. The VMs take turns.")}
      ${S.clouds.length ? html`<div class="row">${select("Encrypted copy to the cloud", "cloud_id", [["", "No copy"], ...S.clouds.map(c => [c.id, c.name])], j.cloud_id || "", "The storage needs cloud access, see Storage.")}${field("Copies to keep per VM", "cloud_keep", j.cloud_keep || 2, "", 'type="number" min="1" max="1000"')}</div>` : ""}`);
    hint(); if (targets.length) $("[name=storage]", box).onchange = hint;
    pick();
  }, hint = () => { if (!$("#storage-hint")) return;
    const pbs = S.servers.find(s => s.id === +$("[name=server_id]", box).value).storages.find(s => s.storage === $("[name=storage]", box).value)?.type === "pbs";
    const own = S.servers.find(s => s.id === +$("[name=server_id]", box).value).storages.find(s => s.storage === $("[name=storage]", box).value)?.own;
    $("#storage-hint").textContent = own ? "Are Lifeboat or Nimbus VMs on this host? Then choose the VMs and leave those out: these backups pass through them, and both can hang." : pbs ? "Is the backup server itself a VM on this host? Then choose the VMs and leave that one out: it cannot back up itself." : "Choose storage outside the host. If the host breaks, backups on its own disks are gone too.";
    const cloud = $("[name=cloud_id]", box); if (cloud) { cloud.disabled = pbs; if (pbs) cloud.value = ""; }
    $("[name=compress]", box).disabled = pbs;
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
  logout: async () => { const { next } = await api("logout", {}); sessionStorage.setItem("lifeboat.out", "1"); if (next) location.href = next; else showLogin(); },
  user: () => { open = open === "user" ? "" : "user"; render(); }, menu: () => $(".shell").classList.toggle("menu-open"),
  collapse: () => { const icons = $(".shell").classList.toggle("collapsed"); try { localStorage.setItem("lifeboat.menu", icons ? "icons" : ""); } catch { /* only for this visit then */ } },
  tab: (_, b) => { tab = b.dataset.tab; put($(".body"), settingsPage()); },
  reset: () => put($(".body"), settingsPage()),
  swatch: (_, b) => { mainForm()[b.dataset.name].value = b.dataset.c; previewLook(); settingsState(); },
  "drop-pic": (_, b) => { pics[b.dataset.pic] = ""; previewLook(true); settingsState(); },
  "copy-value": (_, b) => { const i = b.previousElementSibling; i.select(); document.execCommand("copy"); toast("Copied"); },  // also works without https
  bell: () => { open = open === "bell" ? "" : "bell"; render.seen = mine.get("seen"); mine.set("seen", Date.now() / 1000); $("#toast").replaceChildren(); render(); },
  "clear-notices": () => { mine.set("cleared", Date.now() / 1000); notes = []; render(); },
  "test-mail": async () => { const b = mailBody(Object.fromEntries(new FormData($("#mail")))); await api("mail/test", { ...b, enabled: true }); toast(`Test message sent to ${b.to}`); },
  "plain-look": () => { const f = mainForm(); f.title.value = f.page.value = ""; f.accent.value = "#0078d4"; pics = { logo: "", icon: "" }; previewLook(true); settingsState(); },
  theme: () => { document.documentElement.classList.add("theme-change"); setTimeout(() => document.documentElement.classList.remove("theme-change"), 320);
    const next = dark() ? "light" : "dark"; try { localStorage.setItem("lifeboat.theme", next); } catch { /* only for this visit then */ } applyTheme(next); render(); },
  quick: quickDialog, share: shareDialog, "add-cloud": cloudDialog, fetch: fetchDialog,
  protect: async p => { await api("points/protect", { server_id: p.server_id, volid: p.volid, on: !p.protected }); toast(p.protected ? "Protection removed" : "Protected against clean-up and deletion"); await refresh(true); },
  "sync-cloud": async c => { toast("Checking"); await api(`clouds/${c.id}/sync`, {}); toast("Contents checked"); await refresh(); },
  "cloud-key": c => dialog("Show recovery key", field("Your Lifeboat password", "password", "", "", 'type="password" required autocomplete="current-password"'), "Show", async f => {
    const { key } = await api(`clouds/${c.id}/key`, { password: f.get("password") });
    dialog(`Recovery key of ${c.name}`, keyText(key), "Close", async () => {}); return false; }),
  "del-cloud": c => confirm("Disconnect cloud", `Lifeboat forgets ${c.name} and its recovery key. The copies stay in the cloud, but you can only open them with that key.`, "Disconnect", () => api("clouds/" + c.id, null, "DELETE")),
  nimbus: nimbusDialog,
  "go-points": () => { view = "points"; render(); }, "go-jobs": () => { view = "jobs"; render(); },
  "add-storage": () => S.servers.length ? storageDialog() : toast("Nimbus has no active Proxmox hosts yet", true),
  "del-storage": s => confirm("Disconnect storage", `${s.storage} is disconnected from Proxmox on ${s.server}. The files on it stay.`, "Disconnect", () => api(`storages/${s.server_id}/${encodeURIComponent(s.storage)}`, null, "DELETE")),
  "new-job": s => jobDialog(null, view === "vms" ? s : null), "edit-job": j => jobDialog(j),
  "run-job": async j => { await api(`jobs/${j.id}/run`, {}); toast("The backup has started", "info", j.name); await refresh(); },
  "toggle-job": async j => { const { id, last, next_run, storage_ref, ...body } = j; await api("jobs/" + id, { ...body, enabled: !j.enabled }, "PUT"); await refresh(); },
  "del-job": j => confirm("Delete job", `${j.name} stops running. Backups it already made stay.`, "Delete", () => api("jobs/" + j.id, null, "DELETE")),
  "stop-run": async x => {
    const r = view === "jobs" ? x.last : x;
    if (r.stopping) return confirm("Force kill", `Use this when ${r.title} does not react to Stop. The task is killed on the Proxmox host itself, the VM is unlocked and the other jobs go on. What this run was making is lost.`, "Force kill", () => api(`runs/${r.id}/stop`, { kill: true }));
    await api(`runs/${r.id}/stop`, {}); toast("Stopping. If that does not help, use Force kill"); await refresh();
  },
  "to-points": v => { view = "points"; filter = v.name; render(); },
  restore: restoreDialog,
  test: p => { const targets = vmStorages(p.server_id, p.type, p.node);
    dialog(`Test restore of ${p.name || "VM " + p.vmid}`, html`<p>Lifeboat restores this backup to a temporary VM without network, boots it, checks it and removes it again. The original VM is not touched.</p>${select("Temporary storage", "storage", targets.map(s => [s.storage, storageText(s)]))}`, "Start test", async f => {
      showRun((await api("points/test", { server_id: p.server_id, volid: p.volid, storage: f.get("storage") || "" })).run); }); },
  check: async p => { showRun((await api("points/check", { server_id: p.server_id, volid: p.volid })).run); await refresh(); },
  "del-point": p => confirm("Delete restore point", `The backup of ${p.name || "VM " + p.vmid} made on ${when(p.time)} is deleted for good. This cannot be undone.`, "Delete", () => api("points/delete", { server_id: p.server_id, volid: p.volid })),
};

/** Opens the page that a button names, with its search and selection. */
function visit(b) { view = b.dataset.view; filter = b.dataset.filter || ""; if (b.dataset.pick) picked[view] = b.dataset.pick; $(".shell").classList.remove("menu-open"); $(".body").scrollTop = 0; put($(".body"), ""); wear(saved); render(); }
document.addEventListener("click", async e => {
  const b = e.target.closest("[data-act],[data-view],[data-key]");
  const was = open;
  if (!["user", "bell"].includes(b?.dataset.act) && !(open === "bell" && e.target.closest(".notices") && !b)) open = "";
  if (!b) { if (was !== open) render(); return; }
  if (b.tagName === "A") e.preventDefault();
  if (view === "settings" && dirty() && (b.dataset.view || b.dataset.act === "tab")) {
    return confirm("Discard your changes?", "What you changed on this page is not saved yet.", "Discard", async () => { wear(saved); if (b.dataset.view) visit(b); else ACTIONS.tab(null, b); });
  }
  if (b.dataset.view) return visit(b);
  if (b.dataset.key) { picked[view] = b.dataset.key; return render(); }
  try { await ACTIONS[b.dataset.act](current(), b); if (was && !open && S) render(); } catch (err) { toast(err.message, true); }
});
document.addEventListener("keydown", e => {
  if ((e.ctrlKey || e.metaKey) && e.key === "k" && $("#filter")) { e.preventDefault(); $("#filter").focus(); }
  if (e.key === "Enter" && e.target.dataset?.key) { picked[view] = e.target.dataset.key; render(); $(`[data-key="${CSS.escape(picked[view])}"]`)?.focus(); }
});
document.addEventListener("input", e => {
  if (e.target.id === "filter") { filter = e.target.value; if (!VIEWS[view].search && filter) { view = "vms"; put($(".body"), ""); } render(); }
  const f = e.target.form;
  if (view !== "settings" || !f || f !== mainForm() || e.target.type === "file") return;  // a file has "change" below; redrawing here would lose it
  if (e.target.dataset.well) f[e.target.dataset.well].value = e.target.value;
  if (f.id === "sso-form") ssoFields();
  if (f.id === "look") previewLook();
  settingsState();
});
document.addEventListener("change", async e => {
  const key = e.target.dataset?.pic, file = key && e.target.files?.[0];
  if (!file) return;
  const [name, , max] = PICTURES[key];
  if (file.size > max * 1024) return toast(`The ${name} may be at most ${max < 1024 ? max + " kB" : max / 1024 + " MB"}`, true);
  try { pics[key] = await asData(file); previewLook(true); settingsState(); } catch (err) { toast(err.message, true); }
});
document.addEventListener("submit", async e => {
  const id = e.target.id;
  if (!["login", "webhook", "password", "mail", "sso-form", "look", "copy-look"].includes(id)) return;
  e.preventDefault();
  const body = Object.fromEntries(new FormData(e.target));
  if (id === "mail") mailBody(body);
  if (id === "sso-form") { body.enabled = !!body.enabled; body.direct = !!body.direct; }
  if (id === "look") Object.assign(body, pics);
  const go = e.submitter || $(".btn.primary", e.target), text = go.textContent;
  go.disabled = true; go.classList.add("busy");
  if (id === "login") go.textContent = "Signing in…";
  try {
    const box = $(".error", e.target) || $(".tabacts .error");
    if (box) box.textContent = "";
    const answer = await api({ "sso-form": "sso", "copy-look": "look/copy" }[id] || id, body);
    if (id === "login") { opened = true; put($("#app"), html`<div class="loading"><i></i><p>Loading your backups</p></div>`); render.view = null; await refresh(); }
    else if (id === "password") { showLogin(); toast("Password changed"); }
    else {
      if (id === "look" || id === "copy-look") saved = { ...saved, ...answer };
      await refresh(); put($(".body"), settingsPage());
      toast({ "copy-look": "Lifeboat now looks the same", "sso-form": body.enabled ? "Saved. Sign out to try it" : "Saved. Single sign-on is off", mail: body.enabled ? "Saved. Email reports are on" : "Saved. Email reports are off" }[id] || "Saved");
    }
  } catch (err) { const box = $(".error", e.target) || (id !== "copy-look" && $(".tabacts .error")); if (box) box.textContent = err.message; else toast(err.message, true); }
  go.disabled = false; go.classList.remove("busy"); go.textContent = text;
});
put($("#app"), html`<div class="loading"><i></i></div>`);
refresh();
