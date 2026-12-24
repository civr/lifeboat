"""Lifeboat: web console and API."""
import hashlib
import hmac
import json
import re
import secrets
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field, field_validator

import db
import engine
from pve import PVE, PVEError, nimbus

SESSION_HOURS = 12
sessions = {}  # hashed cookie -> expiry; a restart signs everyone out
failures = {}  # client address -> times of failed sign-ins


# ---------- password and sessions ----------

def hash_password(password, salt=None):
    salt = salt or secrets.token_hex(16)
    return salt + "$" + hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2 ** 14, r=8, p=1).hex()


def password_ok(password):
    stored = db.setting("password")
    return hmac.compare_digest(hash_password(password, stored.split("$")[0]), stored)


def new_password():
    password = secrets.token_urlsafe(12)
    db.set_setting("password", hash_password(password))
    print(f"\n  Lifeboat password: {password}\n  Sign in and change it under Settings.\n", flush=True)


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def signed_in(request: Request):
    if sessions.get(digest(request.cookies.get("lifeboat", "")), 0) < time.time():
        raise HTTPException(401, "Please sign in")
    # Together with SameSite=Strict this keeps other websites from sending commands.
    if request.method != "GET" and "application/json" not in request.headers.get("content-type", ""):
        raise HTTPException(415, "Expected JSON")


@asynccontextmanager
async def lifespan(_):
    db.init()
    if not db.setting("password"):
        new_password()
    engine.begin()
    yield


app = FastAPI(title="Lifeboat", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
auth = [Depends(signed_in)]


@app.exception_handler(PVEError)
def pve_error(_, e):
    return JSONResponse({"detail": str(e)}, 502 if e.status is None or e.status >= 500 or e.status == 401 else 400)


@app.middleware("http")
async def headers(request, call_next):
    response = await call_next(request)
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'")
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Cache-Control"] = "no-store" if request.url.path.startswith("/api") else "no-cache"
    return response


class Login(BaseModel):
    password: str = Field(max_length=200)


@app.post("/api/login")
def login(body: Login, request: Request, response: Response):
    client = request.client.host if request.client else ""
    recent = [t for t in failures.get(client, []) if t > time.time() - 300]
    if len(recent) >= 10:
        raise HTTPException(429, "Too many attempts. Try again in 5 minutes.")
    if not password_ok(body.password):
        failures[client] = recent + [time.time()]
        raise HTTPException(401, "That password is not correct")
    failures.pop(client, None)
    for key in [k for k, t in sessions.items() if t < time.time()]:
        sessions.pop(key, None)
    token = secrets.token_urlsafe(32)
    sessions[digest(token)] = time.time() + SESSION_HOURS * 3600
    https = request.headers.get("x-forwarded-proto", request.url.scheme) == "https"
    response.set_cookie("lifeboat", token, httponly=True, samesite="strict", secure=https, max_age=SESSION_HOURS * 3600)
    return {}


@app.post("/api/logout", dependencies=auth)
def logout(request: Request):
    sessions.pop(digest(request.cookies["lifeboat"]), None)
    return {}


# ---------- overview ----------

def vm_status(point, jobs):
    if not point:
        return "none"
    if not jobs:
        return "nojob"

    def longest_gap(days):
        return max((b - a) for a, b in zip(days, days[1:] + [days[0] + 7]))
    allowed = min(longest_gap(j["days"]) for j in jobs) + 1
    return "ok" if time.time() - point["time"] < allowed * 86400 else "stale"


def load_jobs():
    jobs = db.rows("SELECT * FROM jobs ORDER BY name")
    for j in jobs:
        j["vmids"] = json.loads(j["vmids"]) if j["vmids"] else None
        j["days"], j["keep"], j["enabled"] = json.loads(j["days"]), json.loads(j["keep"]), bool(j["enabled"])
        j["last"] = db.row("SELECT id,status,started,finished FROM runs WHERE job_id=? ORDER BY id DESC", j["id"])
    return jobs


@app.get("/api/state", dependencies=auth)
def state(fresh: bool = False):
    jobs, data = load_jobs(), engine.overview(0 if fresh else 20)
    tests = {(t["server_id"], t["vmid"]): t for t in db.rows(
        "SELECT server_id,vmid,status,message,finished,run_id,MAX(id) FROM items "
        "WHERE kind='test' AND status NOT IN ('pending','running','cancelled') GROUP BY server_id,vmid")}
    vms, points, servers = [], [], []
    for s in data["hosts"]:
        points += s["points"]
        remote = {x["storage"] for x in s["storages"] if x["remote"]}
        newest = {}
        for p in s["points"]:
            newest.setdefault(p["vmid"], p)
        for v in s["vms"]:
            if v["name"].startswith(engine.TEST_PREFIX):
                continue
            mine = [j for j in jobs if j["enabled"] and j["server_id"] == s["id"]
                    and (j["vmids"] is None or v["vmid"] in j["vmids"])]
            p = newest.get(v["vmid"])
            offhost = any(q["vmid"] == v["vmid"] and q["storage"] in remote for q in s["points"])
            vms.append({**v, "server_id": s["id"], "server": s["name"], "last": p and p["time"], "offhost": offhost,
                        "jobs": [j["name"] for j in mine], "protection": vm_status(p, mine),
                        "test": tests.get((s["id"], v["vmid"]))})
        servers.append({k: v for k, v in s.items() if k not in ("points", "vms")})
    runs = db.rows("SELECT r.id,r.kind,r.title,r.job_id,r.status,r.queued,r.started,r.finished,"
                   "(SELECT COUNT(*) FROM items i WHERE i.run_id=r.id) total,"
                   "(SELECT COUNT(*) FROM items i WHERE i.run_id=r.id AND i.status NOT IN ('pending','running')) done "
                   "FROM runs r ORDER BY r.id DESC LIMIT 200")
    return {"servers": servers, "vms": vms, "points": points, "jobs": jobs, "runs": runs,
            "webhook": db.setting("webhook"),
            "nimbus": {"url": db.setting("nimbus_url"), "problem": data["problem"]}}


@app.get("/api/runs/{run_id}", dependencies=auth)
def run_detail(run_id: int):
    found = db.row("SELECT * FROM runs WHERE id=?", run_id)
    if not found:
        raise HTTPException(404, "This run no longer exists")
    found.pop("test_vm")
    return {**found, "items": db.rows("SELECT * FROM items WHERE run_id=? ORDER BY id", run_id)}


@app.post("/api/runs/{run_id}/stop", dependencies=auth)
def stop_run(run_id: int):
    if not db.row("SELECT 1 FROM runs WHERE id=? AND status IN ('queued','running')", run_id):
        raise HTTPException(409, "This run has already finished")
    engine.cancelled.add(run_id)
    return {}


# ---------- connection to Nimbus ----------

class NimbusIn(BaseModel):
    url: str = Field(min_length=1, max_length=200)
    token: str = Field(default="", pattern=r"^(nbt_[\w-]+)?$", max_length=200)


@app.post("/api/nimbus", dependencies=auth)
def connect_nimbus(body: NimbusIn):
    url, old = body.url.strip().rstrip("/"), db.setting("nimbus_url")
    if not body.token and url != old:
        # Never send the stored token to an address it was not entered for.
        raise HTTPException(422, "Enter the token again when you change the address" if old else "Enter the token")
    token = body.token or db.setting("nimbus_token")
    hosts = {h["id"]: h["name"] for h in nimbus("GET", "hosts", url=url, token=token)}
    # Jobs refer to a host by its ID in Nimbus. In another Nimbus that ID may be another machine.
    for s in db.rows("SELECT DISTINCT s.id, s.name FROM servers s JOIN jobs j ON j.server_id=s.id"):
        if url != old and hosts.get(s["id"]) != s["name"]:
            raise HTTPException(409, f"This looks like another Nimbus: host {s['name']} is not the same there. "
                                     "Delete the jobs of that host first.")
    db.set_setting("nimbus_url", url)
    db.set_setting("nimbus_token", token)
    engine.forget_cache()
    return {"hosts": len(hosts)}


# ---------- storage ----------

class StorageIn(BaseModel):
    server_id: int
    type: Literal["nfs", "cifs", "dir"]
    name: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9._-]*[A-Za-z0-9]$", max_length=60)
    server: str = Field(default="", pattern=r"^[\w.:-]*$", max_length=200)
    path: str = Field(min_length=1, max_length=400)  # export, share or folder
    username: str = Field(default="", max_length=200)
    password: str = Field(default="", max_length=200)
    domain: str = Field(default="", max_length=200)


@app.post("/api/storages", dependencies=auth)
def add_storage(body: StorageIn):
    params = {"storage": body.name, "type": body.type, "content": "backup"}
    if body.type == "dir":
        if not body.path.startswith("/"):
            raise HTTPException(422, "Enter the full path of the folder, such as /mnt/backup")
        # is_mountpoint: when the USB disk is missing, do not silently fill the system disk.
        params.update(path=body.path, is_mountpoint=1)
    else:
        if not body.server:
            raise HTTPException(422, "Enter the address of the NAS")
        params["server"] = body.server
        if body.type == "nfs":
            params["export"] = body.path
        else:
            params.update(share=body.path.strip("/\\"), username=body.username or None,
                          password=body.password or None, domain=body.domain or None)
    PVE(engine.server(body.server_id)).post("storage", **params)
    engine.forget_cache()
    return {}


@app.delete("/api/storages/{server_id}/{name}", dependencies=auth)
def remove_storage(server_id: int, name: str):
    pve = PVE(engine.server(server_id))
    if db.row("SELECT 1 FROM jobs WHERE server_id=? AND storage=?", server_id, name):
        raise HTTPException(409, "A job still uses this storage")
    if pve.get("storage", name).get("content") != "backup":
        raise HTTPException(409, "This storage is also used for other things than backups. Remove it in Proxmox.")
    pve.delete("storage", name)
    engine.forget_cache()
    return {}


# ---------- jobs ----------

class Keep(BaseModel):
    last: int = Field(0, ge=0, le=1000)
    daily: int = Field(0, ge=0, le=1000)
    weekly: int = Field(0, ge=0, le=1000)
    monthly: int = Field(0, ge=0, le=1000)


class JobIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    server_id: int
    storage: str = Field(min_length=1, max_length=100)
    vmids: list[int] | None = None
    days: list[int] = Field(min_length=1)
    time: str = Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    keep: Keep
    mode: Literal["snapshot", "suspend", "stop"] = "snapshot"
    compress: Literal["zstd", "lzo", "gzip", "0"] = "zstd"
    test_storage: str | None = None
    enabled: bool = True

    @field_validator("days")
    @classmethod
    def valid_days(cls, days):
        if not set(days) <= set(range(7)):
            raise ValueError("unknown day")
        return sorted(set(days))


def save_job(body: JobIn, job_id=None):
    if db.row("SELECT 1 FROM jobs WHERE name=? AND id IS NOT ?", body.name, job_id):
        raise HTTPException(409, "There is already a job with this name")
    if body.vmids == []:
        raise HTTPException(422, "Choose at least one VM")
    keep = body.keep.model_dump()
    if not any(keep.values()):
        raise HTTPException(422, "Choose how many backups to keep")
    ref = engine.storage_ref(engine.server(body.server_id), body.storage)
    # Proxmox cleans up per VM ID and storage, so two jobs there would delete each other's backups.
    for other in db.rows("SELECT * FROM jobs WHERE storage_ref=? AND id IS NOT ?", ref, job_id):
        theirs = json.loads(other["vmids"]) if other["vmids"] else None
        overlap = body.vmids is None or theirs is None or set(body.vmids) & set(theirs)
        if overlap and other["server_id"] != body.server_id:
            raise HTTPException(409, f"Job \"{other['name']}\" on another host uses the same share, and VM IDs can clash. "
                                     "Give each host its own share or export.")
        if overlap and json.loads(other["keep"]) != keep:
            raise HTTPException(409, f"Job \"{other['name']}\" keeps a different number of backups of the same VMs on this "
                                     "storage. Use the same retention or another storage.")
    days = json.dumps(body.days)
    values = [body.name, body.server_id, body.storage, ref, json.dumps(sorted(set(body.vmids))) if body.vmids else None,
              days, body.time, json.dumps(keep), body.mode, body.compress, body.test_storage or None,
              int(body.enabled), engine.next_run(body.days, body.time)]
    cols = ["name", "server_id", "storage", "storage_ref", "vmids", "days", "time", "keep", "mode", "compress",
            "test_storage", "enabled", "next_run"]
    if job_id:
        db.run(f"UPDATE jobs SET {','.join(c + '=?' for c in cols)} WHERE id=?", *values, job_id)
    else:
        job_id = db.run(f"INSERT INTO jobs ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})", *values)
    return {"id": job_id}


def job_or_404(job_id):
    job = db.row("SELECT * FROM jobs WHERE id=?", job_id)
    if not job:
        raise HTTPException(404, "This job no longer exists")
    return job


def not_running(job_id):
    if db.row("SELECT 1 FROM runs WHERE job_id=? AND status IN ('queued','running')", job_id):
        raise HTTPException(409, "This job is running")


@app.post("/api/jobs", dependencies=auth)
def add_job(body: JobIn):
    return save_job(body)


@app.put("/api/jobs/{job_id}", dependencies=auth)
def edit_job(job_id: int, body: JobIn):
    job_or_404(job_id)
    not_running(job_id)
    return save_job(body, job_id)


@app.delete("/api/jobs/{job_id}", dependencies=auth)
def remove_job(job_id: int):
    not_running(job_id)
    db.run("DELETE FROM jobs WHERE id=?", job_id)
    return {}


@app.post("/api/jobs/{job_id}/run", dependencies=auth)
def run_job(job_id: int):
    job = job_or_404(job_id)
    not_running(job_id)
    return {"run": engine.start("backup", job["name"], job["server_id"], engine.backup_job, job_id, job_id=job_id)}


# ---------- restore points ----------

class PointIn(BaseModel):
    server_id: int
    volid: str = Field(max_length=500)


class RestoreIn(PointIn):
    node: str
    new_id: int = Field(ge=100, le=999999999)
    storage: str
    disconnect: bool = True
    power_on: bool = False


class TestIn(PointIn):
    storage: str


def find_point(body: PointIn):
    """Only volumes that Proxmox itself lists as backups are accepted."""
    points, _ = engine.restore_points(engine.server(body.server_id))
    for p in points:
        if p["volid"] == body.volid:
            return p
    raise HTTPException(404, "This restore point no longer exists")


def label(p):
    return p["name"] or f"VM {p['vmid']}"


@app.get("/api/servers/{server_id}/nextid", dependencies=auth)
def next_id(server_id: int):
    return {"id": int(PVE(engine.server(server_id)).get("cluster", "nextid"))}


@app.post("/api/points/restore", dependencies=auth)
def restore_point(body: RestoreIn):
    point, inv = find_point(body), engine.inventory(engine.server(body.server_id))
    if any(v["vmid"] == body.new_id for v in inv["vms"]):
        raise HTTPException(409, f"VM ID {body.new_id} is in use. Lifeboat never overwrites a VM; choose a free ID.")
    if body.node not in inv["nodes"] or (body.node != point["node"] and not point["shared"]):
        raise HTTPException(422, "This backup is not reachable from that node")
    return {"run": engine.start("restore", f"Restore {label(point)}", body.server_id, engine.restore, point,
                                body.node, body.new_id, body.storage, body.disconnect, body.power_on)}


@app.post("/api/points/test", dependencies=auth)
def test_point(body: TestIn):
    point = find_point(body)
    return {"run": engine.start("test", f"Test {label(point)}", body.server_id, engine.test_run, point, body.storage)}


@app.post("/api/points/delete", dependencies=auth)
def delete_point(body: PointIn):
    point = find_point(body)
    if point["protected"]:
        raise HTTPException(409, "This backup is protected in Proxmox")
    PVE(engine.server(body.server_id)).delete("nodes", point["node"], "storage", point["storage"], "content", point["volid"])
    engine.forget_cache()
    return {}


# ---------- settings ----------

class PasswordIn(BaseModel):
    current: str = Field(max_length=200)
    new: str = Field(min_length=10, max_length=200)


@app.post("/api/password", dependencies=auth)
def change_password(body: PasswordIn):
    if not password_ok(body.current):
        raise HTTPException(403, "The current password is not correct")
    db.set_setting("password", hash_password(body.new))
    sessions.clear()
    return {}


class WebhookIn(BaseModel):
    url: str = Field(max_length=500)


@app.post("/api/webhook", dependencies=auth)
def save_webhook(body: WebhookIn):
    if body.url and not re.match(r"https?://", body.url):
        raise HTTPException(422, "The address must start with http:// or https://")
    db.set_setting("webhook", body.url)
    return {}


@app.get("/{name}")
@app.get("/")
def page(name: str = "index.html"):
    if name not in ("index.html", "app.js", "style.css", "icon.svg"):
        raise HTTPException(404)
    return FileResponse(Path(__file__).parent / "static" / name)


if __name__ == "__main__":
    if sys.argv[1:] == ["reset-password"]:
        db.init()
        new_password()
    else:
        import uvicorn
        uvicorn.run(app, host="0.0.0.0", port=8080, access_log=False, server_header=False)
