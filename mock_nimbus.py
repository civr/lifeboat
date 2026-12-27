"""Imitates Nimbus with Proxmox hosts behind it, as far as Lifeboat uses them. For tests only."""
import json
import os
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

G = 1024 ** 3
TOKEN = "nbt_s3cret-token"


class Proxmox:
    def __init__(self, task_time=0.05):
        self.task_time, self.calls, self.tasks, self.fail = task_time, [], {}, {}
        self.mem_free = 40 * G
        self.dump = None
        self.guests = {
            100: self.vm("qemu", "dc01", agent="1", net0="virtio=AA:BB:CC:00:00:01,bridge=vmbr0,tag=20", scsi0="local-lvm:vm-100-disk-0,size=60G", onboot="1", hostpci0="0000:01:00"),
            101: self.vm("qemu", "docker01", agent="enabled=1,fstrim_cloned_disks=1", net0="virtio=AA:BB:CC:00:00:02,bridge=vmbr0", net1="virtio=AA:BB:CC:00:00:03,bridge=vmbr1,link_down=0", scsi0="local-lvm:vm-101-disk-0,size=80G", scsi1="local-lvm:vm-101-disk-1,backup=0,size=4T"),
            102: self.vm("qemu", "media<b>3", net0="virtio=AA:BB:CC:00:00:04,bridge=vmbr0", scsi0="local-lvm:vm-102-disk-0,size=32G"),
            110: self.vm("lxc", "proxy", net0="name=eth0,bridge=vmbr0,ip=dhcp", rootfs="local-lvm:vm-110-disk-0,size=8G", mp0="/tank/media,mp=/media", hostname="proxy"),
        }
        self.storages = {
            "local": dict(type="dir", content="iso,vztmpl", path="/var/lib/vz", total=94 * G, used=20 * G),
            "local-lvm": dict(type="lvmthin", content="images,rootdir", total=900 * G, used=300 * G),
            "nas-backup": dict(type="nfs", content="backup", server="10.0.0.9", export="/volume1/pve", total=8000 * G, used=1200 * G),
        }
        self.backups = {}
        self.stuck = False  # tasks do not react to stop
        self.locked = set()  # VMs with the lock of a backup
        self.sizes = {}  # VM ID: size of its next backup, else 12 GiB
        self.quiet, self.mailed = ("auto", "legacy-sendmail", "notification-system", "none"), []
    @staticmethod
    def vm(kind, name, **config):
        return {"type": kind, "name": name, "status": "running", "config": {"memory": "4096", **config}}

    def task(self, kind, vmid, work=None):
        upid = f"UPID:pve1:{len(self.tasks):08X}:0:0:{kind}:{vmid}:lifeboat@pve!backup:"
        error = self.fail.get((kind, vmid))
        self.tasks[upid] = {"kind": kind, "end": time.time() + self.task_time, "exit": error or "OK", "work": None if error else work}
        return upid

    def answer(self, method, p, q):
        if p == ["cluster", "resources"]:
            out = [{"type": "node", "node": "pve1", "status": "online", "maxmem": 64 * G, "mem": 64 * G - self.mem_free}]
            out += [{"type": g["type"], "vmid": i, "name": g["name"], "node": "pve1", "status": g["status"]} for i, g in self.guests.items()]
            out += [{"type": "storage", "storage": n, "node": "pve1", "status": "available", "plugintype": s["type"],
                     "shared": int(s["type"] in ("nfs", "pbs")), "content": s["content"], "disk": s.get("used", 0), "maxdisk": s.get("total", 0)}
                    for n, s in self.storages.items()]
            return out
        if p == ["cluster", "nextid"]:
            return str(next(i for i in range(100, 999) if i not in self.guests))
        if p[0] == "storage":
            if method == "POST":
                if q["storage"] in self.storages:
                    raise Exception(f"storage ID '{q['storage']}' already defined")
                self.storages[q["storage"]] = {**q, "total": 1000 * G, "used": 0}
                return None
            if method == "DELETE":
                return self.storages.pop(p[1]) and None
            return {k: v for k, v in self.storages[p[1]].items() if k not in ("total", "used", "password")}
        assert p[:2] == ["nodes", "pve1"], p
        p = p[2:]
        if p[0] == "tasks":
            t = self.tasks[p[1]]
            if method == "DELETE" and not self.stuck:
                t.update(end=0, exit="interrupted by signal", work=None)
            if method == "DELETE":
                return None
            if p[2] == "log":
                if time.time() < t["end"] and t["kind"] in ("vzdump", "qmrestore"):
                    part = int(100 * (1 - (t["end"] - time.time()) / self.task_time))
                    line = f"INFO: {part:3d}% ({32 * part / 100:.1f} GiB of 32.0 GiB) in {part}s, read: 512.0 MiB/s, write: 61.0 MiB/s"
                    return [{"n": 1, "t": "INFO:   0% (0.0 B of 32.0 GiB) in 0s, read: 0 B/s, write: 0 B/s"}, {"n": 2, "t": line}]
                text = t["log"]() if t.get("log") and "error" not in t["exit"] else t.get("reason") or f"ERROR: {t['exit']}"
                return [{"n": i, "t": line} for i, line in enumerate(text.split("\n"), 1)]
            if time.time() < t["end"]:
                return {"status": "running"}
            if t["work"]:
                t.pop("work")()
                t["work"] = None
            return {"status": "stopped", "exitstatus": t["exit"]}
        if p == ["vzdump"]:
            assert set(q) <= {"vmid", "storage", "mode", "compress", "prune-backups", "notes-template", "protected", "notification-mode"}, q
            modes = self.quiet  # what this version of Proxmox knows
            if "notification-mode" in q and q["notification-mode"] not in modes:
                raise ValueError("notification-mode")
            self.mailed.append(bool(modes) and q.get("notification-mode") not in ("none", "legacy-sendmail"))
            vmid = int(q["vmid"])
            earlier = any(b["vmid"] == vmid and b["volid"].startswith(q["storage"] + ":") for b in self.backups.values())
            upid = self.task("vzdump", vmid, lambda: self.add_backup(vmid, q["storage"], size=self.sizes.get(vmid), protected=int(q.get("protected", 0))))
            self.tasks[upid]["log"] = lambda: self.log(vmid, q["storage"], earlier)
            if q["vmid"] in self.locked:
                self.tasks[upid].update(exit="job errors", work=None, reason=f"ERROR: Backup of VM {vmid} failed - VM is locked (backup)")
            return upid
        if p == ["vzdump", "extractconfig"]:
            return self.backups[q["volume"]]["config"] + "\n[snap1]\nmemory: 999999\n"
        if p[0] == "storage":
            if method == "PUT":
                return self.backups[p[3]].update(protected=int(q["protected"]))
            if method == "DELETE":
                return self.backups.pop(p[3]) and None
            return [{k: v for k, v in b.items() if k != "config"} for b in self.backups.values() if b["volid"].startswith(p[1] + ":")]
        kind = p[0]
        if len(p) == 1:  # create = restore
            vmid = int(q["vmid"])
            if vmid in self.guests:
                raise Exception(f"unable to restore VM {vmid} - VM {vmid} already exists on node 'pve1'")
            backup = self.backups[q.get("archive") or q["ostemplate"]]
            old = backup["vmid"]

            def create():
                config = {}
                for line in backup["config"].splitlines():
                    k, v = line.split(": ", 1)
                    if "backup=0" not in v:
                        config[k] = v.replace(f"local-lvm:vm-{old}-", f"{q['storage']}:vm-{vmid}-")
                self.guests[vmid] = {"type": kind, "name": f"copy{old}", "status": "stopped", "config": config}
            return self.task("qmrestore", old, create)
        vmid, p = int(p[1]), p[2:]
        if vmid not in self.guests or self.guests[vmid]["type"] != kind:
            raise Exception(f"Configuration file 'nodes/pve1/{kind}/{vmid}.conf' does not exist")
        guest = self.guests[vmid]
        if not p:
            assert method == "DELETE" and guest["status"] == "stopped"
            return self.task("qmdestroy", vmid, lambda: self.guests.pop(vmid))
        if p == ["config"]:
            if method == "PUT":
                for k in filter(None, q.pop("delete", "").split(",")):
                    guest["config"].pop(k)
                guest["config"].update(q)
                guest["name"] = q.get("name") or q.get("hostname") or guest["name"]
                return None
            return {**guest["config"], "digest": "x"}
        if p == ["status", "current"]:
            return {"status": guest["status"]}
        if p == ["status", "start"]:
            guest["seen_at_start"] = dict(guest["config"])
            self.started = guest
            return self.task("qmstart", vmid, lambda: guest.update(status="running"))
        if p == ["status", "stop"]:
            return self.task("qmstop", vmid, lambda: guest.update(status="stopped"))
        if p == ["agent", "ping"]:
            if self.fail.get("agent"):
                raise Exception("QEMU guest agent is not running")
            return {}
        raise Exception(f"mock: unknown call {method} {p}")

    def log(self, vmid, storage, earlier):
        """What vzdump writes, as far as Lifeboat reads it."""
        name = next((v for v in reversed(self.backups) if v.startswith(storage + ":") and self.backups[v]["vmid"] == vmid), "").split(":backup/", 1)[-1]
        if not name:
            return "INFO: nothing"
        if self.storages[storage]["type"] == "pbs":
            return f"INFO: creating Proxmox Backup Server archive '{name}'" + ("\nINFO: backup was done incrementally, reused 59.41 GiB (99%)" if earlier else "")
        config, lines = self.guests[vmid]["config"], [f"INFO: creating vzdump archive '/mnt/pve/{storage}/dump/{name}'"]
        if self.guests[vmid]["type"] == "lxc":
            return "\n".join(lines + ["INFO: Total bytes written: 7853649920 (7.4GiB, 69MiB/s)"])
        lines += [f"INFO: exclude disk '{k}' '{v.split(',')[0]}' (backup=no)" for k, v in config.items() if "backup=0" in v]
        return "\n".join(lines + ["INFO: backup is sparse: 26.36 GiB (82%) total zero data", "INFO: transferred 32.00 GiB in 64 seconds (512.0 MiB/s)",
                                  "INFO: archive file size: 1.97GB"])

    def add_backup(self, vmid, storage, at=None, size=None, protected=0):
        at = at or time.time()
        g = self.guests[vmid]
        ext = "tar.zst" if g["type"] == "lxc" else "vma.zst"
        volid = f"{storage}:backup/vzdump-{g['type']}-{vmid}-{time.strftime('%Y_%m_%d-%H_%M_%S', time.gmtime(at))}.{ext}"
        if self.storages.get(storage, {}).get("type") == "pbs":
            volid = f"{storage}:backup/{'ct' if g['type'] == 'lxc' else 'vm'}/{vmid}/{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(at))}"
        self.backups[volid] = {"volid": volid, "vmid": vmid, "ctime": int(at), "size": size or 12 * G, "notes": g["name"], "protected": protected,
                               "config": "\n".join(f"{k}: {v}" for k, v in g["config"].items())}
        if self.dump and "/vzdump-" in volid:  # the same files as Lifeboat sees them over the share
            self.dump.mkdir(parents=True, exist_ok=True)
            (self.dump / volid.rsplit("/", 1)[1]).write_bytes(subprocess.run(["zstd", "-qc"], input=os.urandom(200_000), capture_output=True, check=True).stdout)
        return volid


class Nimbus:
    """hosts: {id: (name, Proxmox)}"""

    def __init__(self, hosts, port=0):
        self.hosts, self.down = hosts, False
        self.shares, self.share_problem = {}, None  # the disks Nimbus carries backups to
        self.killed, self.kill_works, self.unlock_problem = [], True, None
        nimbus = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.handle_call(None)

            def do_POST(self):
                self.handle_call(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))

            do_PUT = do_POST

            def handle_call(self, body):
                url = urlsplit(self.path)
                if nimbus.down:
                    return self.reply(502, {})
                if self.headers.get("Authorization") != f"Bearer {TOKEN}":
                    return self.reply(401, {"detail": "Could not validate credentials"})
                if url.path == "/api/backup/hosts":
                    return self.reply(200, [{"id": i, "name": n} for i, (n, _) in nimbus.hosts.items()])
                host = nimbus.hosts.get(int(url.path.split("/")[4]))
                if not host:
                    return self.reply(404, {"detail": "This Proxmox host is not in Nimbus"})
                if host[1] is None:
                    return self.reply(502, {"detail": f"Nimbus cannot reach {host[0]}"})
                if self.command == "PUT" and url.path.endswith("/share"):
                    if body["address"] and nimbus.share_problem:
                        return self.reply(409, {"detail": nimbus.share_problem})
                    nimbus.shares[host[0]] = body["address"]
                    return self.reply(200, {})
                if self.command == "POST" and url.path.endswith("/kill"):
                    nimbus.killed.append(body["upid"])
                    if nimbus.kill_works:
                        host[1].tasks[body["upid"]].update(end=0, exit="unexpected status", work=None)
                    return self.reply(200, {"gone": nimbus.kill_works})
                if self.command == "POST" and url.path.endswith("/unlock"):
                    if nimbus.unlock_problem:
                        return self.reply(409, {"detail": nimbus.unlock_problem})
                    host[1].locked.discard(str(body["vmid"]))
                    return self.reply(200, {})
                call = body or {"method": "GET", **json.loads(parse_qs(url.query)["q"][0])}
                params = {k: str(v) for k, v in call["params"].items()}  # Proxmox gets a form, so only text
                host[1].calls.append((call["method"], "/".join(call["path"]), params))
                try:
                    answer = {"status": 200, "data": host[1].answer(call["method"], call["path"], params)}
                except ValueError as e:
                    answer = {"status": 400, "data": None, "message": "Parameter verification failed.", "errors": {str(e): "value does not have a value in the enumeration"}}
                except Exception as e:
                    answer = {"status": 500, "data": None, "message": str(e)}
                self.reply(200, answer)

            def reply(self, code, data):
                raw = json.dumps(data).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *a):
                pass

        self.http = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.url = f"http://127.0.0.1:{self.http.server_port}"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
