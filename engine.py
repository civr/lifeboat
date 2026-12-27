"""Runs backups, restores and restore tests. Proxmox does the actual work; the orders go through Nimbus."""
import json
import os
import re
import secrets
import smtplib
import ssl
import threading
import time
import urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from email.message import EmailMessage
from zoneinfo import ZoneInfo

import cloud as clouds
from db import db, row, rows, run as execute, setting
from pve import PVE, PVEError, nimbus

TZ = ZoneInfo(os.environ.get("TZ") or "Europe/Amsterdam")
POLL = float(os.environ.get("LIFEBOAT_POLL", "3"))
OFFLINE_LIMIT = 600  # seconds a host may be unreachable before a running task counts as failed
KILL_LIMIT = float(os.environ.get("LIFEBOAT_KILL_LIMIT", "60"))
AGENT_LIMIT = float(os.environ.get("LIFEBOAT_AGENT_LIMIT", "300"))
TEST_PREFIX = "restore-test-"
RETRY_WAIT = float(os.environ.get("LIFEBOAT_RETRY_WAIT", "600"))
REMOTE_TYPES = {"nfs", "cifs", "pbs", "cephfs", "glusterfs"}
DISK = re.compile(r"^(scsi|virtio|sata|ide|efidisk|tpmstate|rootfs|mp)\d*$")

locks = defaultdict(threading.Lock)  # one run at a time per server, and one copy at a time per cloud
cancelled = set()  # runs that must stop
retry_at = {}  # runs that wait for a second try, and until when
killed = set()  # and those of which the task in Proxmox does not listen to that


def waits(run_id):
    """What a running run is waiting for, beyond the work itself."""
    return {"stopping": run_id in cancelled, "retry_at": retry_at.get(run_id)}


class Cancelled(Exception):
    pass


def server(server_id):
    found = row("SELECT * FROM servers WHERE id=?", server_id)
    if not found:
        raise PVEError("This host is no longer in Nimbus", 404)
    return found


# ---------- reading from Proxmox ----------

def sync_hosts():
    """Hosts are managed in Nimbus; keep the same list here. One that a job still uses stays, with its error."""
    hosts = nimbus("GET", "hosts")
    with db() as con:
        for h in hosts:
            con.execute("INSERT INTO servers (id,name) VALUES (?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name",
                        (h["id"], h["name"]))
        marks = ",".join("?" * len(hosts))
        con.execute(f"DELETE FROM servers WHERE id NOT IN ({marks}) AND id NOT IN (SELECT server_id FROM jobs)",
                    [h["id"] for h in hosts])


def own_disks():
    """Storages on a disk of the machine that runs Lifeboat: is it outside the Proxmox host that uses it?"""
    return json.loads(setting("own_disks", "{}"))


def inventory(srv):
    """VMs, storages and nodes of one server (or cluster)."""
    vms, storages, nodes = [], {}, {}
    for r in PVE(srv).get("cluster", "resources") or []:
        if r["type"] in ("qemu", "lxc"):
            vms.append({"vmid": r["vmid"], "name": r.get("name") or str(r["vmid"]), "type": r["type"],
                        "node": r["node"], "status": r.get("status", "unknown"), "template": bool(r.get("template"))})
        elif r["type"] == "node":
            nodes[r["node"]] = {"online": r.get("status") == "online",
                                "mem_free": (r.get("maxmem") or 0) - (r.get("mem") or 0)}
        elif r["type"] == "storage":
            s = storages.setdefault(r["storage"], {
                "storage": r["storage"], "type": r.get("plugintype", ""), "nodes": [], "available": False,
                "shared": bool(r.get("shared")), "content": (r.get("content") or "").split(","),
                "used": 0, "total": 0})
            s["nodes"].append(r["node"])
            if r.get("status") == "available":
                s["available"] = True
                s["used"], s["total"] = r.get("disk") or 0, r.get("maxdisk") or 0
    own = own_disks()
    for s in storages.values():
        outside = own.get(f"{srv['id']}|{s['storage']}")
        s["own"] = outside is not None
        s["remote"] = outside if s["own"] else s["type"] in REMOTE_TYPES
    return {"vms": sorted(vms, key=lambda v: v["vmid"]), "nodes": nodes,
            "storages": sorted(storages.values(), key=lambda s: s["storage"])}


def restore_points(srv, inv=None):
    """Every backup on every backup storage of a server, newest first."""
    pve, inv = PVE(srv), inv or inventory(srv)
    names = {v["vmid"]: v["name"] for v in inv["vms"]}
    checks = {r["volid"]: r for r in rows(
        "SELECT json_extract(stats,'$.volid') volid, status, finished, MAX(id) FROM items "
        "WHERE kind='check' AND status IN ('ok','failed') AND server_id=? GROUP BY volid", srv["id"])}
    points, errors = [], []
    for s in inv["storages"]:
        if "backup" not in s["content"] or not s["available"]:
            continue
        nodes = [n for n in s["nodes"] if inv["nodes"].get(n, {}).get("online")]
        for node in nodes[:1] if s["shared"] else nodes:
            try:
                content = pve.get("nodes", node, "storage", s["storage"], "content", content="backup") or []
            except PVEError as e:
                errors.append(f"{s['storage']}: {e}")
                continue
            for c in content:
                kind = c.get("subtype") or ("lxc" if re.search(r"vzdump-lxc-|backup/ct/", c["volid"]) else "qemu")
                if c.get("vmid") and kind in ("qemu", "lxc"):
                    vmid = int(c["vmid"])
                    note = (c.get("notes") or "").split("\n")[0]
                    check = checks.get(c["volid"], {})
                    points.append({
                        "server_id": srv["id"], "server": srv["name"], "node": node, "shared": s["shared"],
                        "storage": s["storage"], "volid": c["volid"], "vmid": vmid, "type": kind,
                        "name": note or names.get(vmid, ""), "time": c.get("ctime", 0),
                        "size": c.get("size", 0), "protected": bool(c.get("protected")),
                        "incremental": s["type"] == "pbs",
                        "damaged": "failed" in ((c.get("verification") or {}).get("state"), check.get("status")),
                        "checked": check.get("finished") if check.get("status") == "ok" else None})
    return sorted(points, key=lambda p: -p["time"]), errors


_cache, _cache_lock = {}, threading.Lock()


def overview(max_age=20):
    """Everything known about all hosts. One unreachable server does not hide the others."""
    with _cache_lock:
        cached = _cache.get("overview")
        if cached and time.time() - cached[0] < max_age:
            return cached[1]

        def load(srv):
            base = {"id": srv["id"], "name": srv["name"], "vms": [], "storages": [], "nodes": {}, "points": [], "error": None}
            try:
                base.update(inventory(srv))
                base["points"], errors = restore_points(srv, base)
                base["error"] = "; ".join(errors) or None
            except PVEError as e:
                base["error"] = str(e)
            return base

        problem = None
        try:
            if setting("nimbus_url"):
                sync_hosts()
        except PVEError as e:
            problem = str(e)
        servers = rows("SELECT * FROM servers ORDER BY name")
        if problem:  # asking for every host would only repeat the same error
            hosts = [{**s, "vms": [], "storages": [], "nodes": {}, "points": [], "error": None} for s in servers]
        else:
            with ThreadPoolExecutor(8) as pool:
                hosts = list(pool.map(load, servers))
        data = {"hosts": hosts, "problem": problem}
        _cache["overview"] = (time.time(), data)
        return data


def forget_cache():
    _cache.clear()


def storage_ref(srv, storage):
    """Identifies the physical location, so two hosts using the same share are recognised."""
    c = PVE(srv).get("storage", storage)
    if c.get("type") in ("nfs", "cifs", "pbs"):
        where = [c.get(k, "") for k in ("type", "server", "export", "share", "datastore", "namespace", "subdir")]
        return "|".join(str(w).strip("/").lower() for w in where)
    return f"{srv['id']}:{storage}"


# ---------- schedule ----------

def next_run(days, at, after=None):
    """days: list of 0 (Monday) to 6. Local wall-clock time, so daylight saving is handled."""
    now = datetime.fromtimestamp(after if after is not None else time.time(), TZ)
    hour, minute = map(int, at.split(":"))
    for offset in range(8):
        day = (now + timedelta(days=offset)).date()
        moment = datetime(day.year, day.month, day.day, hour, minute, tzinfo=TZ)
        if day.weekday() in days and moment.timestamp() > now.timestamp():
            return moment.timestamp()


def backups_per_day(days=14):
    """Results of VM backups per local day, oldest first, days without backups included."""
    today = datetime.now(TZ).date()
    out = {today - timedelta(days=n): {"ok": 0, "warning": 0, "failed": 0} for n in reversed(range(days))}
    for r in rows("SELECT status, finished FROM items WHERE kind='backup' AND finished>?", time.time() - (days + 1) * 86400):
        day = datetime.fromtimestamp(r["finished"], TZ).date()
        if day in out and r["status"] in out[day]:
            out[day][r["status"]] += 1
    return [{"day": d.strftime("%a %-d %b"), **n} for d, n in out.items()]


def scheduler():
    while True:
        try:
            for job in rows("SELECT * FROM jobs WHERE enabled=1 AND next_run<=?", time.time()):
                execute("UPDATE jobs SET next_run=? WHERE id=?",
                        next_run(json.loads(job["days"]), job["time"]), job["id"])
                if not row("SELECT 1 FROM runs WHERE job_id=? AND status IN ('queued','running')", job["id"]):
                    start("backup", job["name"], job["server_id"], backup_job, job["id"], job_id=job["id"])
        except Exception as e:  # the scheduler must survive anything
            print("scheduler:", repr(e), flush=True)
        time.sleep(15)


# ---------- runs ----------

class Run:
    def __init__(self, run_id, server_id):
        self.id, self.server_id = run_id, server_id

    def log(self, text):
        stamp = datetime.now(TZ).strftime("%H:%M:%S")
        execute("UPDATE runs SET log=log||? WHERE id=?", f"{stamp}  {text}\n", self.id)

    def item(self, kind, vmid, name, status="pending"):
        return execute("INSERT INTO items (run_id,kind,server_id,vmid,name,status) VALUES (?,?,?,?,?,?)",
                       self.id, kind, self.server_id, vmid, name, status)

    def begin(self, item):
        execute("UPDATE items SET status='running', message='', started=? WHERE id=?", time.time(), item)

    def end(self, item, status, message=""):
        execute("UPDATE items SET status=?, message=?, finished=? WHERE id=?", status, message, time.time(), item)

    def progress(self, item, percent, message):
        execute("UPDATE items SET message=?, stats=? WHERE id=?", message, json.dumps({"percent": percent}), item)

    def stats(self, item, **found):
        execute("UPDATE items SET stats=? WHERE id=?", json.dumps(found), item)

    def check(self):
        if self.id in cancelled:
            raise Cancelled()

    def sleep(self, seconds):
        until = time.time() + seconds
        while time.time() < until:
            self.check()
            time.sleep(min(1, max(0, until - time.time())))


def start(kind, title, server_id, work, *args, job_id=None, lock=None):
    run_id = execute("INSERT INTO runs (kind,title,job_id,server_id,status,queued) VALUES (?,?,?,?,'queued',?)",
                     kind, title, job_id, server_id, time.time())
    threading.Thread(target=_run, args=(Run(run_id, server_id), title, work, args, lock or server_id), daemon=True).start()
    return run_id


def _run(run, title, work, args, lock):
    status, held = "failed", False
    try:
        while not (held := locks[lock].acquire(timeout=1)):
            run.check()  # a waiting run can be stopped too, also when the one before it is stuck
        run.check()
        execute("UPDATE runs SET status='running', started=? WHERE id=?", time.time(), run.id)
        status = work(run, *args)
    except Cancelled:
        status = "cancelled"
        run.log("Stopped by user")
    except PVEError as e:
        run.log(f"ERROR  {e}")
    except Exception as e:
        run.log(f"ERROR  Unexpected problem in Lifeboat: {e!r}")
    finally:
        cancelled.discard(run.id)
        killed.discard(run.id)
        left = "cancelled" if status == "cancelled" else "failed"
        execute("UPDATE items SET status=?, finished=? WHERE run_id=? AND status IN ('pending','running')",
                left, time.time(), run.id)
        execute("UPDATE runs SET status=?, finished=? WHERE id=?", status, time.time(), run.id)
        forget_cache()
        if held:
            locks[lock].release()
    if status != "cancelled":
        notify(run.id, title, status)


KINDS = {"backup": "Backup", "check": "Check", "restore": "Restore", "test": "Restore test", "copy": "Cloud copy", "fetch": "Download"}
RESULTS = {"ok": "successful", "warning": "finished with warnings", "failed": "failed"}


def send_mail(settings, subject, body):
    message = EmailMessage()
    message["Subject"], message["From"], message["To"] = subject, settings["sender"], settings["to"]
    message.set_content(body)
    kind = smtplib.SMTP_SSL if settings["security"] == "ssl" else smtplib.SMTP
    with kind(settings["host"], settings["port"], timeout=20) as smtp:
        if settings["security"] == "starttls":
            smtp.starttls(context=ssl.create_default_context())
        if settings["username"]:
            smtp.login(settings["username"], settings["password"])
        smtp.send_message(message)


def mail_report(run_id, title, status):
    settings = json.loads(setting("mail", "null"))
    if not settings or not settings["host"] or not settings.get("enabled", True) or (status == "ok" and settings["when"] != "always"):
        return
    items = rows("SELECT * FROM items WHERE run_id=? ORDER BY id", run_id)
    lines = [f"{title}: {RESULTS[status]}", ""]
    for i in items:
        took = f", {(i['finished'] - i['started']) / 60:.0f} min" if i["finished"] and i["started"] else ""
        size = json.loads(i["stats"]).get("size") if i["kind"] == "backup" else None
        lines.append(f"- {KINDS[i['kind']]} of {i['name']}: {RESULTS.get(i['status'], i['status'])}{took}"
                     + (f", {gib(size)}" if size else "")
                     + (f". {i['message']}" if i["message"] else ""))
    if status != "ok":
        lines += ["", "Log:", row("SELECT log FROM runs WHERE id=?", run_id)["log"][-4000:]]
    try:
        send_mail(settings, f"[Lifeboat] {title} {RESULTS[status]}", "\n".join(lines))
    except (OSError, smtplib.SMTPException) as e:
        execute("UPDATE runs SET log=log||? WHERE id=?", f"Mail could not be sent: {e}\n", run_id)


def notify(run_id, title, status):
    mail_report(run_id, title, status)
    url = setting("webhook")
    if not url or status == "ok":
        return
    bad = rows("SELECT name,kind,message FROM items WHERE run_id=? AND status NOT IN ('ok','cancelled')", run_id)
    text = f"Lifeboat: {title} {status}. " + "; ".join(f"{b['name']} ({b['kind']}): {b['message']}" for b in bad)
    try:
        body = json.dumps({"title": title, "status": status, "message": text}).encode()
        urllib.request.urlopen(urllib.request.Request(url, body, {"Content-Type": "application/json"}), timeout=15).close()
    except Exception as e:
        execute("UPDATE runs SET log=log||? WHERE id=?", f"Notification could not be sent: {e}\n", run_id)


PROGRESS = re.compile(r"(\d+)% \((?:([\d.]+) ([KMGT]?)i?B of ([\d.]+) ([KMGT]?)i?B\).*?([\d.]+ [KMGT]?i?B/s))?")


def show_progress(run, pve, node, upid, item, began):
    """The last percentage in the log of Proxmox. A container has none."""
    try:
        lines = pve.get("nodes", node, "tasks", upid, "log", limit=5000) or []
    except PVEError:
        return  # the next round may work
    m = next((m for x in reversed(lines) if (m := PROGRESS.search(x.get("t", "")))), None)
    if not m:
        return
    percent, text = int(m[1]), f"{m[1]}%"
    if m[2]:
        done, total = to_bytes(m[2] + m[3]), to_bytes(m[4] + m[5])
        text += f" of {gib(total)}, {m[6]}"
        if done and percent < 100:
            text += f", about {max(1, round((time.time() - began) * (total - done) / done / 60))} min left"
    run.progress(item, percent, text)


def wait_task(run, pve, node, upid, cancellable=True, item=None):
    """Waits for a Proxmox task. Returns True when clean, False when it finished with warnings."""
    offline_since, stopping, began, let_go = None, False, time.time(), None
    while True:
        try:
            state = pve.get("nodes", node, "tasks", upid, "status")
            offline_since = None
            if state["status"] == "stopped":
                break
        except PVEError as e:
            if e.status is not None and e.status < 500:
                raise
            offline_since = offline_since or time.time()
            if time.time() - offline_since > OFFLINE_LIMIT:
                raise
        if item:
            show_progress(run, pve, node, upid, item, began)
        if cancellable and not stopping and run.id in cancelled:
            stopping = True
            try:
                pve.delete("nodes", node, "tasks", upid)
            except PVEError as e:
                run.log(f"WARNING  Proxmox did not stop the task: {e}")
        if stopping and not let_go and run.id in killed:
            kill(run, node, upid)
            let_go = time.time() + KILL_LIMIT
        if let_go and time.time() > let_go:
            run.log("WARNING  Proxmox still shows the task as running. Lifeboat no longer waits for it")
            break
        time.sleep(POLL)
    if item:
        execute("UPDATE items SET message='', stats='{}' WHERE id=?", item)  # whatever follows is not at 100%
    if stopping:
        raise Cancelled()
    result = state.get("exitstatus") or "unknown error"
    if result == "OK":
        return True
    try:
        lines = [x.get("t", "") for x in pve.get("nodes", node, "tasks", upid, "log", limit=5000) or []]
        for line in lines[-12:]:
            run.log(f"    {line}")
        # "job errors" says nothing; the reason is a few lines up.
        result = next((m[1] for x in lines if (m := re.search(r"ERROR: Backup of VM \d+ failed - (.+)", x))), result)
    except PVEError:
        pass
    if result.startswith("WARNINGS"):
        return False
    raise PVEError(result, 500)


def kill(run, node, upid):
    """Nimbus ends the process on the host itself, and unlocks the VM."""
    try:
        gone = nimbus("POST", f"hosts/{run.server_id}/kill", {"node": node, "upid": upid}, timeout=150)["gone"]
        run.log("The task was killed on the host" if gone else
                "WARNING  The task cannot be killed: it waits for a disk or a share that does not answer. Look at that storage, or restart the host")
    except PVEError as e:
        run.log(f"WARNING  {e}")


# ---------- backup ----------

def start_vzdump(pve, node, params):
    """Unless told not to, Proxmox itself mails its administrator about every backup. Older versions do not know
    "none", but send nothing in the old way without an address; those before 8.1 have no such setting and no such mail."""
    for quiet in ({"notification-mode": "none"}, {"notification-mode": "legacy-sendmail"}, {}):
        try:
            return pve.post("nodes", node, "vzdump", **params, **quiet)
        except PVEError as e:
            if not quiet or e.status != 400 or "notification-mode" not in str(e):
                raise


def backup_vm(run, pve, vm, vmid, item, storage, mode, compress, prune, **extra):
    """One VM; returns its result and never raises for a failed backup."""
    run.check()
    run.begin(item)
    try:
        if not vm:
            raise PVEError("This VM no longer exists on the host", 404)
        run.log(f"{vm['name']} ({vmid}): backup started")
        def once():
            upid = start_vzdump(pve, vm["node"], {
                "vmid": vmid, "storage": storage, "mode": mode, "compress": compress,
                "prune-backups": prune, "notes-template": "{{guestname}}", **extra})
            if vm["type"] == "lxc":
                execute("UPDATE items SET message='Proxmox gives no percentage for a container' WHERE id=?", item)
            return upid, wait_task(run, pve, vm["node"], upid, item=item)
        try:
            upid, clean = once()
        except PVEError as e:
            if "is locked (backup)" not in str(e):
                raise
            # Left by a backup that was broken off. Nimbus refuses while another one runs.
            nimbus("POST", f"hosts/{run.server_id}/unlock", {"node": vm["node"], "vmid": vmid}, timeout=90)
            run.log(f"{vm['name']} ({vmid}): was still locked by an earlier backup that was broken off. Unlocked, trying again")
            upid, clean = once()
        stats, message = facts(pve, vm["node"], upid, storage)
        run.stats(item, **stats)
        odd = odd_size(run, vmid, item, stats)
        if odd:
            run.log(f"WARNING  {vm['name']} ({vmid}): {odd}")
        run.end(item, "ok" if clean and not odd else "warning",
                ". ".join(filter(None, [odd, message if clean else "Finished with warnings, see the log"])))
        run.log(f"{vm['name']} ({vmid}): backup finished" + (f", {gib(stats['size'])}" if stats.get("size") else ""))
        return "ok" if clean and not odd else "warning"
    except PVEError as e:
        run.end(item, "failed", str(e))
        run.log(f"ERROR  VM {vmid}: {e}")
        return "failed"
    except Cancelled:
        share = run.id in killed and row("SELECT * FROM shares WHERE server_id=? AND storage=?", run.server_id, storage)
        if share:
            # Proxmox removes its half file itself, but not when it was killed.
            try:
                clouds.ask(clouds.share_env(share), "delete", clouds.share_path(share), "--include", f"vzdump-*-{vmid}-*.dat", timeout=60)
            except (PVEError, OSError) as e:
                run.log(f"WARNING  A half backup file may be left on {storage}: {e}")
        raise


def odd_size(run, vmid, item, stats):
    """Says so when a backup is at least half larger or smaller than the one before it: encrypted data does not
    compress, and lost data leaves a small file. Not for a backup server, which gives no size per backup."""
    if not stats.get("size"):
        return ""
    # Only the same kind of file: another compression gives another size.
    before = row("SELECT json_extract(stats,'$.size') size FROM items WHERE kind='backup' AND server_id=? AND vmid=? AND id<>? "
                 "AND status IN ('ok','warning') AND json_extract(stats,'$.size')>0 AND json_extract(stats,'$.volid') LIKE ? "
                 "ORDER BY id DESC LIMIT 1", run.server_id, vmid, item, "%" + os.path.splitext(stats["volid"])[1])
    now, was = stats["size"], before["size"] if before else 0
    if not was or abs(now - was) < 1024 ** 3 or was / 2 < now < was * 1.5:
        return ""
    return (f"Much {'larger' if now > was else 'smaller'} than the backup before it: {gib(now)}, was {gib(was)}. "
            "If you did not expect this, protect an older backup and check the VM")


def facts(pve, node, upid, storage):
    """The figures of a finished backup, from the log of Proxmox and the list of the storage, and what is worth
    mentioning. A backup that is not on the storage did not succeed, whatever Proxmox says."""
    try:
        text = "\n".join(x.get("t", "") for x in pve.get("nodes", node, "tasks", upid, "log", limit=5000) or [])
        content = pve.get("nodes", node, "storage", storage, "content", content="backup") or []
    except PVEError:
        return {}, ""  # nice to know, no reason to fail a good backup
    stats, notes = {}, []
    # VMs: "transferred 32.00 GiB in 237 seconds"; containers: "Total bytes written: 1385953280 (1.3GiB, 27MiB/s)"
    if m := re.search(r"transferred ([\d.]+) ([KMGT]?)i?B in (\d+) seconds", text):
        stats.update(read=to_bytes(m[1] + m[2]), seconds=int(m[3]))
    elif m := re.search(r"Total bytes written: (\d+)", text):
        stats.update(read=int(m[1]))
    if m := re.search(r"backup is sparse: ([\d.]+) ([KMGT]?)i?B", text):
        stats.update(zero=to_bytes(m[1] + m[2]))
    if m := re.search(r"reused ([\d.]+ \w+ \(\d+%\))", text):
        notes.append(f"Incremental, {m[1]} was already there")
    elif m := re.search(r"root\.\w+\.didx: had to backup ([\d.]+ \w+ of [\d.]+ \w+)", text):
        notes.append(f"Incremental, {m[1]} was new")
    if left := re.findall(r"exclud(?:e disk '|ing \w+ mount point )(\w+)", text):
        notes.append(f"Not in the backup: {', '.join(left)}")
    if m := re.search(r"creating (?:vzdump|Proxmox Backup Server) archive '([^']+)'", text):
        name = m[1] if "Proxmox Backup Server" in m[0] else file_name(m[1])
        made = next((c for c in content if c["volid"].endswith("/" + name)), None)
        if not made:
            raise PVEError(f"Proxmox reported success, but {name} is not on {storage}", 500)
        stats["volid"] = made["volid"]
        if name.startswith("vzdump-"):  # a backup server gives the size of the disks instead
            stats["size"] = made.get("size", 0)
            if not stats["size"]:
                raise PVEError(f"Proxmox reported success, but {name} is empty", 500)
    return stats, ". ".join(notes)


def check_file(run, vmid, name, volid):
    """Reads a backup back from the storage, to know that it is whole. Returns None when that is not possible."""
    storage, file = volid.split(":")[0], file_name(volid)
    share = row("SELECT * FROM shares WHERE server_id=? AND storage=?", run.server_id, storage)
    why = ("a backup server checks its own backups" if not file.startswith("vzdump-") else
           "a backup without compression has no checksum" if os.path.splitext(file)[1] not in clouds.CHECKERS else
           f"Lifeboat cannot read {storage}. Give it access under Storage" if not share else "")
    if why:
        run.log(f"{name}: file not checked, {why}")
        return None
    run.check()
    item = run.item("check", vmid, name)
    run.begin(item)
    try:
        good = clouds.intact(clouds.share_env(share), clouds.share_path(share, file), moving(run, item), lambda: run.id in cancelled)
    except PVEError as e:
        run.end(item, "warning", f"The file could not be read: {e}")
        run.log(f"WARNING  {name}: {file} could not be read: {e}")
        return "warning"
    run.check()
    run.stats(item, volid=volid)
    run.end(item, "ok" if good else "failed", "Read completely, every checksum is right" if good else "The file is damaged. Make a new backup")
    run.log(f"{name}: {file} is whole" if good else f"ERROR  {name}: {file} is damaged")
    return "ok" if good else "failed"


def check_run(run, point):
    result = check_file(run, point["vmid"], point["name"] or f"VM {point['vmid']}", point["volid"])
    return result or "failed"


def made(item):
    return json.loads(row("SELECT stats FROM items WHERE id=?", item)["stats"]).get("volid")


def quick_backup(run, vmid, storage, protect):
    """Outside any job. Deletes nothing: keep-all."""
    srv = server(run.server_id)
    vm = next((v for v in inventory(srv)["vms"] if v["vmid"] == vmid), None)
    item = run.item("backup", vmid, vm["name"] if vm else f"VM {vmid}")
    result = backup_vm(run, PVE(srv), vm, vmid, item, storage, "snapshot", "zstd", "keep-all=1", **({"protected": 1} if protect else {}))
    checked = check_file(run, vmid, vm["name"], made(item)) if made(item) else None
    return checked if checked in ("failed", "warning") else result


def backup_job(run, job_id):
    job = row("SELECT * FROM jobs WHERE id=?", job_id)
    srv = server(job["server_id"])
    pve, inv = PVE(srv), inventory(srv)
    vms = {v["vmid"]: v for v in inv["vms"] if not v["name"].startswith(TEST_PREFIX)}
    wanted = json.loads(job["vmids"]) if job["vmids"] else list(vms)
    if not wanted:
        run.log("There are no VMs to back up")
        return "failed"
    keep = json.loads(job["keep"])
    prune = ",".join(f"keep-{k}={n}" for k, n in keep.items() if n)
    todo = [(v, run.item("backup", v, vms[v]["name"] if v in vms else f"VM {v}")) for v in wanted]
    items = dict(todo)
    run.log(f"Backing up {len(todo)} VM(s) to {job['storage']}")
    outcome = {}
    for attempt in (1, 2):
        for vmid, item in todo:
            outcome[vmid] = backup_vm(run, pve, vms.get(vmid), vmid, item, job["storage"], job["mode"], job["compress"], prune)
        todo = [(v, item) for v, item in todo if outcome[v] == "failed" and v in vms]
        if attempt == 2 or not todo:
            break
        run.log(f"{len(todo)} VM(s) failed. Trying again in {RETRY_WAIT / 60:.0f} minutes")
        retry_at[run.id] = time.time() + RETRY_WAIT
        at = datetime.fromtimestamp(retry_at[run.id], TZ).strftime("%H:%M")
        for _, item in todo:
            execute("UPDATE items SET status='pending', message=message||?, started=NULL, finished=NULL WHERE id=?", f". Second try at {at}", item)
        try:
            run.sleep(RETRY_WAIT)
        finally:
            retry_at.pop(run.id, None)
    results = list(outcome.values())
    # After all backups, so that a long check does not delay the next VM. A damaged file goes no further.
    for vmid in [v for v, result in outcome.items() if result != "failed" and made(items[v])]:
        results.append(check_file(run, vmid, vms[vmid]["name"], made(items[vmid])))
        if results[-1] == "failed":
            outcome[vmid] = "failed"
    good = [vms[v] for v, result in outcome.items() if result != "failed"]
    if job["cloud_id"] and good:
        start("copy", f"{job['name']} to cloud", srv["id"], copy_run, dict(job), good, lock=f"cloud{job['cloud_id']}")
        run.log("The copy to the cloud runs separately, see History")
    if job["test_storage"] and good:
        good = [v for v in good if not v["template"]]
        # Test one VM per run: the one whose last test is the longest ago.
        tested = {r["vmid"]: r["t"] for r in rows(
            "SELECT vmid, MAX(finished) t FROM items WHERE kind='test' AND server_id=? GROUP BY vmid", srv["id"])}
        if good:
            vm = min(good, key=lambda v: tested.get(v["vmid"]) or 0)
            points = [p for p in restore_points(srv)[0] if p["vmid"] == vm["vmid"] and p["storage"] == job["storage"]]
            if points:
                results.append(test_point(run, srv, points[0], job["test_storage"]))
            else:
                run.log(f"ERROR  No restore point found for {vm['name']} after its backup")
                results.append("failed")
    return "failed" if "failed" in results else "warning" if "warning" in results else "ok"


# ---------- cloud ----------

def get_cloud(cloud_id):
    found = row("SELECT * FROM clouds WHERE id=?", cloud_id)
    if not found:
        raise PVEError("This cloud is no longer connected", 404)
    return found


def get_share(server_id, storage):
    found = row("SELECT * FROM shares WHERE server_id=? AND storage=?", server_id, storage)
    if not found:
        raise PVEError(f"Lifeboat cannot read {storage} yet. Set its cloud access under Storage.", 400)
    return found


def file_name(volid):
    return volid.rsplit("/", 1)[-1]


def moving(run, item):
    """Shows the progress of a transfer on its line."""
    def show(done, total, speed):
        if total:
            left = f", {(total - done) / speed / 60:.0f} min left" if speed else ""
            run.progress(item, int(done / total * 100), f"{done / total * 100:.0f}% of {gib(total)}, {speed * 8 / 1e6:.0f} Mbit/s{left}")
    return show


def copy_run(run, job, vms):
    """Copies the newest backup of each VM to the cloud, then removes copies above the number to keep."""
    srv, cloud = server(job["server_id"]), get_cloud(job["cloud_id"])
    todo = [(v, run.item("copy", v["vmid"], v["name"])) for v in vms]
    share = get_share(srv["id"], job["storage"])
    env = {**clouds.cloud_env(cloud), **clouds.share_env(share)}
    points = [p for p in restore_points(srv)[0] if p["storage"] == job["storage"]]
    host, results = clouds.slug(srv["name"]), []
    for vm, item in todo:
        run.check()
        run.begin(item)
        try:
            point = next((p for p in points if p["vmid"] == vm["vmid"]), None)
            if not point:
                raise PVEError("There is no backup to copy", 404)
            if cloud["type"] == "microsoft" and point["size"] > clouds.MICROSOFT_MAX:
                raise PVEError(f"This backup is {gib(point['size'])}; Microsoft accepts files up to 250 GB", 400)
            name = file_name(point["volid"])
            run.log(f"{vm['name']}: copying {name} ({gib(point['size'])}) to {cloud['name']}")
            clouds.transfer(env, clouds.share_path(share, name), f"dst:{host}/{vm['vmid']}-{clouds.slug(vm['name'])}/{name}",
                            moving(run, item), lambda: run.id in cancelled, cloud["upload_limit"])
            run.check()
            results.append("ok")
            run.end(item, "ok", gib(point["size"]))
            run.log(f"{vm['name']}: copied")
        except PVEError as e:
            results.append("failed")
            run.end(item, "failed", str(e))
            run.log(f"ERROR  {vm['name']}: {e}")
    clouds.sync(cloud, TZ)
    for vm in [v for (v, _), result in zip(todo, results) if result == "ok"]:
        old = rows("SELECT path FROM cloud_files WHERE cloud_id=? AND host=? AND vmid=? ORDER BY time DESC",
                   cloud["id"], host, vm["vmid"])[max(1, job["cloud_keep"] or 1):]
        for f in old:
            try:
                clouds.ask(env, "deletefile", f"dst:{f['path']}")
                execute("DELETE FROM cloud_files WHERE cloud_id=? AND path=?", cloud["id"], f["path"])
                run.log(f"Removed old copy {f['path']}")
            except PVEError as e:
                results.append("warning")
                run.log(f"WARNING  Old copy {f['path']} could not be removed: {e}")
    return "failed" if "failed" in results else "warning" if "warning" in results else "ok"


def fetch_run(run, cloud_id, path, storage):
    """Brings a copy back to a backup storage, where it is an ordinary restore point again."""
    cloud, srv = get_cloud(cloud_id), server(run.server_id)
    f = row("SELECT * FROM cloud_files WHERE cloud_id=? AND path=?", cloud_id, path)
    if not f:
        raise PVEError("This copy is no longer in the cloud", 404)
    item = run.item("fetch", f["vmid"], f["name"])
    run.begin(item)
    share, name = get_share(srv["id"], storage), file_name(path)
    env = {**clouds.cloud_env(cloud), **clouds.share_env(share)}
    try:
        run.log(f"Downloading {name} ({gib(f['size'])}) to {storage}")
        clouds.transfer(env, f"dst:{path}", clouds.share_path(share, name), moving(run, item), lambda: run.id in cancelled)
        run.check()
        point = next((p for p in restore_points(srv)[0] if p["storage"] == storage and file_name(p["volid"]) == name), None)
        if not point:
            raise PVEError(f"The file is on the share, but Proxmox does not see it on {storage}. Is it the same folder?", 400)
        # An old backup would otherwise be the first that the next job cleans up.
        protect(srv, point, True)
    except PVEError as e:
        run.end(item, "failed", str(e))
        raise
    finally:
        try:  # half a file that a stopped or failed download leaves behind
            clouds.ask(env, "delete", clouds.share_path(share), "--include", f"{name}.*.partial")
        except PVEError as e:
            run.log(f"WARNING  Could not check for a half file on {storage}: {e}")
    run.end(item, "ok", f"On {storage}, protected")
    run.log("Ready to restore under Restore points")
    return "ok"


def protect(srv, point, on):
    PVE(srv).put("nodes", point["node"], "storage", point["storage"], "content", point["volid"], protected=int(on))


# ---------- restore ----------

def parse_config(text):
    """Main section of a Proxmox guest config; snapshots are ignored."""
    config = {}
    for line in (text or "").splitlines():
        if line.startswith("["):
            break
        key, sep, value = line.partition(":")
        if sep and not line.startswith("#"):
            config[key.strip()] = value.strip()
    return config


def to_bytes(size):
    m = re.fullmatch(r"([\d.]+)([KMGT]?)", size)
    return int(float(m[1]) * 1024 ** " KMGT".index(m[2] or " ")) if m else 0


def disk_bytes(config):
    return sum(to_bytes(m[1]) for k, v in config.items()
               if DISK.match(k) and "backup=0" not in v and "media=cdrom" not in v
               for m in [re.search(r"\bsize=([\d.]+[KMGT]?)", v)] if m)


def unplug(config):
    """Settings that disconnect every network card."""
    return {k: re.sub(r",link_down=\d", "", v) + ",link_down=1"
            for k, v in config.items() if re.fullmatch(r"net\d+", k)}


def restore_vm(run, pve, point, node, new_id, storage, item, cancellable=True):
    params = {"vmid": new_id, "storage": storage}
    if point["type"] == "lxc":
        params.update(ostemplate=point["volid"], restore=1)
    else:
        params.update(archive=point["volid"])
    if new_id != point["vmid"]:
        params["unique"] = 1  # new MAC addresses for a copy
    # No "force": Proxmox then refuses when the ID is in use, so nothing is ever overwritten.
    return wait_task(run, pve, node, pve.post("nodes", node, point["type"], **params), cancellable, item)


def restore(run, point, node, new_id, storage, disconnect, power_on):
    pve = PVE(server(run.server_id))
    item = run.item("restore", point["vmid"], point["name"] or f"VM {point['vmid']}")
    run.begin(item)
    try:
        run.log(f"Restoring {point['volid']} as VM {new_id} on {node}, storage {storage}")
        clean = restore_vm(run, pve, point, node, new_id, storage, item)
        guest = ("nodes", node, point["type"], new_id)
        changes = unplug(pve.get(*guest, "config")) if disconnect else {}
        if new_id != point["vmid"]:
            changes["onboot"] = 0
        if changes:
            pve.put(*guest, "config", **changes)
        if disconnect:
            run.log("Network cards are disconnected")
        if power_on:
            wait_task(run, pve, node, pve.post(*guest, "status", "start"))
            run.log("VM started")
    except PVEError as e:
        run.end(item, "failed", str(e))
        raise
    status = "ok" if clean else "warning"
    run.end(item, status, f"Restored as VM {new_id}")
    run.log("Restore finished")
    return status


# ---------- restore test ----------

def test_run(run, point, storage):
    return test_point(run, server(run.server_id), point, storage)


def test_point(run, srv, point, storage):
    """Restores to a temporary VM without network, boots it, checks it and removes it again."""
    pve, node, kind = PVE(srv), point["node"], point["type"]
    item = run.item("test", point["vmid"], point["name"] or f"VM {point['vmid']}")
    run.begin(item)
    status, message, temp = "failed", "", None
    try:
        run.log(f"Restore test of {point['volid']}")
        inv = inventory(srv)
        source = parse_config(pve.get("nodes", node, "vzdump", "extractconfig", volume=point["volid"]))
        target = next((s for s in inv["storages"] if s["storage"] == storage and node in s["nodes"]), None)
        if not target or not target["available"]:
            raise PVEError(f"Storage {storage} is not available on {node}", 400)
        # Filling the disk or memory of the host would hit production VMs, so check first.
        need, free = disk_bytes(source) * 1.1, target["total"] - target["used"]
        if need > free:
            raise PVEError(f"Not enough free space on {storage} for a test: needs {gib(need)}, has {gib(free)}", 400)
        memory = int(re.match(r"(?:current=)?(\d+)", source.get("memory", "512"))[1]) * 1024 ** 2
        if memory * 1.1 > inv["nodes"][node]["mem_free"]:
            raise PVEError(f"Not enough free memory on {node} to boot a test VM ({gib(memory)})", 400)

        temp = {"node": node, "type": kind, "vmid": int(pve.get("cluster", "nextid")),
                "marker": "restore-test:" + secrets.token_hex(8)}
        execute("UPDATE runs SET test_vm=? WHERE id=?", json.dumps(temp), run.id)
        guest = ("nodes", node, kind, temp["vmid"])
        run.log(f"Restoring to temporary VM {temp['vmid']}")
        restore_vm(run, pve, point, node, temp["vmid"], storage, item)
        config = pve.get(*guest, "config")
        changes = unplug(config)
        # Never let the copy touch hardware or host folders that the original uses.
        drop = [k for k in config if re.fullmatch(r"(hostpci|usb|serial|parallel|dev)\d+", k)
                or (re.fullmatch(r"mp\d+", k) and config[k].startswith("/"))]
        name_key = "hostname" if kind == "lxc" else "name"
        changes.update({"onboot": 0, "protection": 0, name_key: f"{TEST_PREFIX}{point['vmid']}",
                        "description": temp["marker"]})
        if drop:
            changes["delete"] = ",".join(drop)
        pve.put(*guest, "config", **changes)
        config = pve.get(*guest, "config")
        for key, value in config.items():
            if DISK.match(key) and "media=cdrom" not in value and value.split(",")[0] != "none" \
                    and not re.search(rf"\b{temp['vmid']}\b", value.split(",")[0].partition(":")[2]):
                raise PVEError(f"Not started: disk {key} is not a restored copy ({value.split(',')[0]})", 400)
        if any("link_down=1" not in v for k, v in config.items() if re.fullmatch(r"net\d+", k)):
            raise PVEError("Not started: the network could not be disconnected", 400)

        run.log("Starting the temporary VM without network")
        wait_task(run, pve, node, pve.post(*guest, "status", "start"))
        status, message = check_boot(run, pve, guest, kind, config)
        run.log(message)
    except PVEError as e:
        message = str(e)
        run.log(f"ERROR  {e}")
    finally:
        if temp:
            left = remove_test_vm(run, pve, temp)
            if left:
                status, message = ("failed" if status == "failed" else "warning"), f"{message} {left}".strip()
        run.end(item, "cancelled" if run.id in cancelled else status, message)
    return status


def check_boot(run, pve, guest, kind, config):
    agent = kind == "qemu" and re.match(r"(enabled=)?1", str(config.get("agent", "")))
    deadline = time.time() + (AGENT_LIMIT if agent else min(30, AGENT_LIMIT))
    while time.time() < deadline:
        run.sleep(min(5, POLL * 2))
        if pve.get(*guest, "status", "current")["status"] != "running":
            return "failed", "The VM stopped again after starting"
        if agent:
            try:
                pve.post(*guest, "agent", "ping")
                return "ok", "Booted, and the operating system responded through the guest agent"
            except PVEError as e:
                if e.status is None or e.status in (401, 403):
                    raise
    if agent:
        return "failed", f"No answer from the guest agent within {AGENT_LIMIT / 60:.0f} minutes"
    if kind == "lxc":
        return "ok", "The container started and kept running"
    return "warning", "The VM powered on, but without a guest agent Lifeboat cannot see if the OS booted"


def remove_test_vm(run, pve, temp):
    """Deletes the temporary VM, but only if it carries this test's marker. Returns a problem or None."""
    guest = ("nodes", temp["node"], temp["type"], temp["vmid"])
    try:
        try:
            config = pve.get(*guest, "config")
        except PVEError as e:
            if e.status is None or "does not exist" not in str(e):
                raise
            config = None  # the restore never got that far
        if config is not None:
            if temp["marker"] not in (config.get("description") or ""):
                raise PVEError("it does not carry Lifeboat's marker", 400)
            if pve.get(*guest, "status", "current")["status"] == "running":
                wait_task(run, pve, temp["node"], pve.post(*guest, "status", "stop"), cancellable=False)
            wait_task(run, pve, temp["node"], pve.delete(*guest, purge=1), cancellable=False)
            run.log(f"Temporary VM {temp['vmid']} removed")
        execute("UPDATE runs SET test_vm=NULL WHERE id=?", run.id)
    except PVEError as e:
        problem = f"Temporary VM {temp['vmid']} was not removed, check it in Proxmox: {e}"
        run.log(f"WARNING  {problem}")
        return problem


def gib(n):
    return f"{n / 1024 ** 3:.1f} GiB"


# ---------- start-up ----------

def begin():
    """Closes runs that a restart interrupted, removes test VMs they left behind, starts the scheduler."""
    interrupted = rows("SELECT * FROM runs WHERE status IN ('queued','running')")
    leftovers = rows("SELECT * FROM runs WHERE test_vm IS NOT NULL")
    for r in interrupted:
        Run(r["id"], r["server_id"]).log(
            "Lifeboat was restarted during this run. A backup task may still have finished in Proxmox.")
        execute("UPDATE items SET status='failed', message='Interrupted by a restart', finished=? "
                "WHERE run_id=? AND status IN ('pending','running')", time.time(), r["id"])
        execute("UPDATE runs SET status='failed', finished=? WHERE id=?", time.time(), r["id"])

    def background():
        for r in interrupted:
            notify(r["id"], r["title"], "failed")
        for r in leftovers:
            try:
                remove_test_vm(Run(r["id"], r["server_id"]), PVE(server(r["server_id"])), json.loads(r["test_vm"]))
            except Exception as e:
                print("clean-up:", repr(e), flush=True)
        scheduler()

    threading.Thread(target=background, daemon=True).start()
