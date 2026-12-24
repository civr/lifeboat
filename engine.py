"""Runs backups, restores and restore tests. Proxmox does the actual work; the orders go through Nimbus."""
import json
import os
import re
import secrets
import threading
import time
import urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from db import db, row, rows, run as execute, setting
from pve import PVE, PVEError, nimbus

TZ = ZoneInfo(os.environ.get("TZ") or "Europe/Amsterdam")
POLL = float(os.environ.get("LIFEBOAT_POLL", "3"))
OFFLINE_LIMIT = 600  # seconds a host may be unreachable before a running task counts as failed
AGENT_LIMIT = float(os.environ.get("LIFEBOAT_AGENT_LIMIT", "300"))
TEST_PREFIX = "restore-test-"
REMOTE_TYPES = {"nfs", "cifs", "pbs", "cephfs", "glusterfs"}
DISK = re.compile(r"^(scsi|virtio|sata|ide|efidisk|tpmstate|rootfs|mp)\d*$")

server_locks = defaultdict(threading.Lock)  # one run per server at a time
cancelled = set()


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
    for s in storages.values():
        s["remote"] = s["type"] in REMOTE_TYPES
    return {"vms": sorted(vms, key=lambda v: v["vmid"]), "nodes": nodes,
            "storages": sorted(storages.values(), key=lambda s: s["storage"])}


def restore_points(srv, inv=None):
    """Every backup on every backup storage of a server, newest first."""
    pve, inv = PVE(srv), inv or inventory(srv)
    names = {v["vmid"]: v["name"] for v in inv["vms"]}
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
                    points.append({
                        "server_id": srv["id"], "server": srv["name"], "node": node, "shared": s["shared"],
                        "storage": s["storage"], "volid": c["volid"], "vmid": vmid, "type": kind,
                        "name": note or names.get(vmid, ""), "time": c.get("ctime", 0),
                        "size": c.get("size", 0), "protected": bool(c.get("protected"))})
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
        execute("UPDATE items SET status='running', started=? WHERE id=?", time.time(), item)

    def end(self, item, status, message=""):
        execute("UPDATE items SET status=?, message=?, finished=? WHERE id=?", status, message, time.time(), item)

    def check(self):
        if self.id in cancelled:
            raise Cancelled()

    def sleep(self, seconds):
        until = time.time() + seconds
        while time.time() < until:
            self.check()
            time.sleep(min(1, max(0, until - time.time())))


def start(kind, title, server_id, work, *args, job_id=None):
    run_id = execute("INSERT INTO runs (kind,title,job_id,server_id,status,queued) VALUES (?,?,?,?,'queued',?)",
                     kind, title, job_id, server_id, time.time())
    threading.Thread(target=_run, args=(Run(run_id, server_id), title, work, args), daemon=True).start()
    return run_id


def _run(run, title, work, args):
    status = "failed"
    with server_locks[run.server_id]:
        try:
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
            left = "cancelled" if status == "cancelled" else "failed"
            execute("UPDATE items SET status=?, finished=? WHERE run_id=? AND status IN ('pending','running')",
                    left, time.time(), run.id)
            execute("UPDATE runs SET status=?, finished=? WHERE id=?", status, time.time(), run.id)
            forget_cache()
    if status in ("failed", "warning"):
        notify(run.id, title, status)


def notify(run_id, title, status):
    url = setting("webhook")
    if not url:
        return
    bad = rows("SELECT name,kind,message FROM items WHERE run_id=? AND status NOT IN ('ok','cancelled')", run_id)
    text = f"Lifeboat: {title} {status}. " + "; ".join(f"{b['name']} ({b['kind']}): {b['message']}" for b in bad)
    try:
        body = json.dumps({"title": title, "status": status, "message": text}).encode()
        urllib.request.urlopen(urllib.request.Request(url, body, {"Content-Type": "application/json"}), timeout=15).close()
    except Exception as e:
        execute("UPDATE runs SET log=log||? WHERE id=?", f"Notification could not be sent: {e}\n", run_id)


def wait_task(run, pve, node, upid, cancellable=True):
    """Waits for a Proxmox task. Returns True when clean, False when it finished with warnings."""
    offline_since, stopping = None, False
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
        if cancellable and not stopping and run.id in cancelled:
            pve.delete("nodes", node, "tasks", upid)
            stopping = True
        time.sleep(POLL)
    if stopping:
        raise Cancelled()
    result = state.get("exitstatus") or "unknown error"
    if result == "OK":
        return True
    try:
        lines = pve.get("nodes", node, "tasks", upid, "log", limit=5000) or []
        for line in [x.get("t", "") for x in lines][-12:]:
            run.log(f"    {line}")
    except PVEError:
        pass
    if result.startswith("WARNINGS"):
        return False
    raise PVEError(result, 500)


# ---------- backup ----------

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
    results, good = [], []
    run.log(f"Backing up {len(todo)} VM(s) to {job['storage']}")
    for vmid, item in todo:
        run.check()
        run.begin(item)
        vm = vms.get(vmid)
        try:
            if not vm:
                raise PVEError("This VM no longer exists on the host", 404)
            run.log(f"{vm['name']} ({vmid}): backup started")
            upid = pve.post("nodes", vm["node"], "vzdump", **{
                "vmid": vmid, "storage": job["storage"], "mode": job["mode"], "compress": job["compress"],
                "prune-backups": prune, "notes-template": "{{guestname}}"})
            clean = wait_task(run, pve, vm["node"], upid)
            results.append("ok" if clean else "warning")
            good.append(vm)
            run.end(item, results[-1], "" if clean else "Finished with warnings, see the log")
            run.log(f"{vm['name']} ({vmid}): backup finished")
        except PVEError as e:
            results.append("failed")
            run.end(item, "failed", str(e))
            run.log(f"ERROR  VM {vmid}: {e}")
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


def restore_vm(run, pve, point, node, new_id, storage, cancellable=True):
    params = {"vmid": new_id, "storage": storage}
    if point["type"] == "lxc":
        params.update(ostemplate=point["volid"], restore=1)
    else:
        params.update(archive=point["volid"])
    if new_id != point["vmid"]:
        params["unique"] = 1  # new MAC addresses for a copy
    # No "force": Proxmox then refuses when the ID is in use, so nothing is ever overwritten.
    return wait_task(run, pve, node, pve.post("nodes", node, point["type"], **params), cancellable)


def restore(run, point, node, new_id, storage, disconnect, power_on):
    pve = PVE(server(run.server_id))
    item = run.item("restore", point["vmid"], point["name"] or f"VM {point['vmid']}")
    run.begin(item)
    try:
        run.log(f"Restoring {point['volid']} as VM {new_id} on {node}, storage {storage}")
        clean = restore_vm(run, pve, point, node, new_id, storage)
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
        restore_vm(run, pve, point, node, temp["vmid"], storage)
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
