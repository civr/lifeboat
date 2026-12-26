"""Lifeboat: web console and API."""
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import smtplib
import sys
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
from urllib.parse import quote

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field, field_validator

import cloud as clouds
import db
import disk
import engine
import look
import sso
from pve import PVE, PVEError, nimbus

VERSION = os.environ.get("LIFEBOAT_VERSION") or "own build"
# In the addresses of the scripts and styles, so that no browser or proxy keeps showing those of an older version.
ASSETS = hashlib.sha256(b"".join(f.read_bytes() for f in sorted((Path(__file__).parent / "static").iterdir()))).hexdigest()[:12]
SESSION_HOURS = 12
ROLES = ["viewer", "operator", "admin"]  # each may also do what the ones before it may
sessions = {}  # hashed cookie -> who, which role and until when; a restart signs everyone out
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
    session = sessions.get(digest(request.cookies.get("lifeboat", "")))
    if not session or session["until"] < time.time():
        raise HTTPException(401, "Please sign in")
    # Together with SameSite=Strict this keeps other websites from sending commands.
    if request.method != "GET" and "application/json" not in request.headers.get("content-type", ""):
        raise HTTPException(415, "Expected JSON")
    return session


def at_least(role):
    def check(session: dict = Depends(signed_in)):
        if ROLES.index(session["role"]) < ROLES.index(role):
            raise HTTPException(403, f"Your role ({session['role']}) may not do this")
        return session
    return [Depends(check)]


def open_session(request: Request, response: Response, name, role, id_token=None):
    for key in [k for k, s in list(sessions.items()) if s["until"] < time.time()]:
        sessions.pop(key, None)
    token = secrets.token_urlsafe(32)
    sessions[digest(token)] = {"until": time.time() + SESSION_HOURS * 3600, "name": name, "role": role, "id_token": id_token}
    https = request.headers.get("x-forwarded-proto", request.url.scheme) == "https"
    response.set_cookie("lifeboat", token, httponly=True, samesite="strict", secure=https, max_age=SESSION_HOURS * 3600)


@asynccontextmanager
async def lifespan(_):
    db.init()
    if not db.setting("password"):
        new_password()
    engine.begin()
    threading.Thread(target=look.from_nimbus, daemon=True).start()
    yield


app = FastAPI(title="Lifeboat", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
viewer, operator, admin = map(at_least, ROLES)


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
    open_session(request, response, "admin", "admin")
    return {}


@app.post("/api/logout", dependencies=viewer)
def logout(request: Request):
    session = sessions.pop(digest(request.cookies["lifeboat"]), None)
    return {"next": sso.logout_url(session["id_token"]) if session and session["id_token"] else None}


# ---------- single sign-on ----------

@app.get("/api/sso")
def sso_public():
    """For the sign-in page, so without a session."""
    c = sso.config()
    return {"name": c and c["name"], "direct": bool(c and c.get("direct", True))}


@app.get("/api/sso/start")
def sso_start(request: Request):
    try:
        url, browser = sso.start()
    except PVEError as e:
        return RedirectResponse("/?error=" + quote(str(e)), 303)
    response = RedirectResponse(url, 303)
    # Lax, because the browser comes back from another site. It ties the answer to the browser that asked.
    response.set_cookie("lifeboat_sso", browser, httponly=True, samesite="lax", max_age=sso.WAIT, path="/api/sso",
                        secure=request.headers.get("x-forwarded-proto", request.url.scheme) == "https")
    return response


@app.get("/api/sso/callback")
def sso_callback(request: Request, state: str = "", code: str = "", error: str = "", error_description: str = ""):
    try:
        if error:
            sso.pending.pop(state, None)
            raise PVEError(f"The sign-in provider answered: {(error_description or error)[:200]}", 400)
        person = sso.finish(state, code, request.cookies.get("lifeboat_sso"))
    except PVEError as e:
        response = RedirectResponse("/?error=" + quote(str(e)), 303)
    else:
        response = RedirectResponse("/", 303)
        open_session(request, response, person["name"], person["role"], person["id_token"])
    response.delete_cookie("lifeboat_sso", path="/api/sso")
    return response


class SsoIn(BaseModel):
    enabled: bool = True
    direct: bool = True  # opening Lifeboat goes straight on to the provider
    provider: Literal["", "keystone", "oidc"]
    name: str = Field(default="", max_length=60)
    issuer: str = Field(default="", max_length=300)
    public_url: str = Field(default="", max_length=300)
    client_id: str = Field(default="", max_length=300)
    client_secret: str = Field(default="", max_length=500)
    group: str = Field(default="", max_length=200)  # administrators
    operator_group: str = Field(default="", max_length=200)
    viewer_group: str = Field(default="", max_length=200)
    claim: str = Field(default="groups", pattern=r"^[\w:./-]+$", max_length=100)
    scope: str = Field(default="openid profile email", pattern=r"^openid( [\w:./-]+)*$", max_length=300)


def keep_secret(new, old, secret, *owner):
    """An empty field leaves the stored secret as it is, but never for a server it was not entered for."""
    if not new[secret] and all(new[k] == old.get(k) for k in owner):
        new[secret] = old.get(secret, "")


@app.post("/api/sso", dependencies=admin)
def save_sso(body: SsoIn):
    old = sso.saved() or {}
    if not body.provider:
        db.set_setting("sso", json.dumps({**old, "enabled": False} if old else None))
        return {}
    c = body.model_dump()
    for key in ("name", "issuer", "public_url", "client_id", "client_secret", "group", "operator_group", "viewer_group"):
        c[key] = c[key].strip()
    c["issuer"], c["public_url"] = c["issuer"].rstrip("/"), c["public_url"].rstrip("/")
    c["name"] = c["name"] or ("Keystone" if body.provider == "keystone" else "single sign-on")
    if body.provider == "keystone":
        c["claim"] = "groups"
    keep_secret(c, old, "client_secret", "issuer", "client_id")
    if not body.enabled:  # everything is kept, for when it is turned on
        db.set_setting("sso", json.dumps(c))
        return {}
    for key, label in (("issuer", "the address of the provider"), ("public_url", "the address of Lifeboat")):
        if not re.match(r"^https?://[^/\s?#]+(/[^\s?#]*)?$", c[key]):
            raise HTTPException(422, f"Enter {label}, starting with https://")
    if not c["client_id"] or not c["group"]:
        raise HTTPException(422, "Enter the client ID and the group of the administrators")
    if not c["client_secret"]:
        raise HTTPException(422, "Enter the client secret")
    c["issuer"] = sso.discover(c["issuer"])["issuer"]
    db.set_setting("sso", json.dumps(c))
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
        if j["last"]:
            j["last"]["stopping"] = j["last"]["id"] in engine.cancelled
    return jobs


def sso_settings():
    c = sso.saved()
    return c and {"enabled": True, "direct": True, **{k: v for k, v in c.items() if k != "client_secret"}, "has_secret": bool(c.get("client_secret"))}


def mail_settings():
    settings = json.loads(db.setting("mail", "null"))
    return settings and {**{k: v for k, v in settings.items() if k != "password"}, "has_password": bool(settings.get("password"))}


def cloud_details(c):
    """What the console may know; the secrets in the settings stay here."""
    used = db.row("SELECT COUNT(*) files, COALESCE(SUM(size),0) size FROM cloud_files WHERE cloud_id=?", c["id"])
    return {"settings": None, "where": json.loads(c["settings"]).get("where", ""), **used}


@app.get("/api/state", dependencies=viewer)
def state(fresh: bool = False, session: dict = Depends(signed_in)):
    jobs, data = load_jobs(), engine.overview(0 if fresh else 20)
    manages = session["role"] == "admin"  # the settings, such as a webhook address, are not for the others
    tests = {(t["server_id"], t["vmid"]): t for t in db.rows(
        "SELECT server_id,vmid,status,message,finished,run_id,MAX(id) FROM items "
        "WHERE kind='test' AND status NOT IN ('pending','running','cancelled') GROUP BY server_id,vmid")}
    copies = db.rows("SELECT f.*, c.name cloud FROM cloud_files f JOIN clouds c ON c.id=f.cloud_id ORDER BY f.time DESC")
    copied = {(f["host"], f["vmid"]) for f in copies}
    shares = {(s["server_id"], s["storage"]): s["host"] + "/" + s["share"] for s in db.rows("SELECT * FROM shares")}
    vms, points, servers = [], [], []
    for s in data["hosts"]:
        points += s["points"]
        remote = {x["storage"] for x in s["storages"] if x["remote"]}
        newest = {}
        for p in s["points"]:
            if not p["damaged"]:
                newest.setdefault(p["vmid"], p)
        for v in s["vms"]:
            if v["name"].startswith(engine.TEST_PREFIX):
                continue
            mine = [j for j in jobs if j["enabled"] and j["server_id"] == s["id"]
                    and (j["vmids"] is None or v["vmid"] in j["vmids"])]
            p = newest.get(v["vmid"])
            in_cloud = (clouds.slug(s["name"]), v["vmid"]) in copied
            offhost = in_cloud or any(q["vmid"] == v["vmid"] and q["storage"] in remote for q in s["points"])
            vms.append({**v, "server_id": s["id"], "server": s["name"], "last": p and p["time"], "offhost": offhost,
                        "cloud": in_cloud,
                        "jobs": [j["name"] for j in mine], "protection": vm_status(p, mine),
                        "test": tests.get((s["id"], v["vmid"]))})
        for x in s["storages"]:
            x["cloud_access"] = shares.get((s["id"], x["storage"]))
        servers.append({k: v for k, v in s.items() if k not in ("points", "vms")})
    runs = db.rows("SELECT r.id,r.kind,r.title,r.job_id,r.status,r.queued,r.started,r.finished,"
                   "(SELECT COUNT(*) FROM items i WHERE i.run_id=r.id) total,"
                   "(SELECT MAX(json_extract(i.stats,'$.percent')) FROM items i WHERE i.run_id=r.id AND i.status='running') percent,"
                   "(SELECT SUM(json_extract(i.stats,'$.size')) FROM items i WHERE i.run_id=r.id) size,"
                   "(SELECT COUNT(*) FROM items i WHERE i.run_id=r.id AND i.status NOT IN ('pending','running')) done "
                   "FROM runs r ORDER BY r.id DESC LIMIT 200")
    return {"servers": servers, "vms": vms, "points": points, "jobs": jobs,
            "runs": [{**r, "stopping": r["id"] in engine.cancelled} for r in runs],
            "user": {"name": session["name"], "sso": bool(session["id_token"]), "role": session["role"]},
            "sso": sso_settings() if manages else None, "webhook": db.setting("webhook") if manages else None,
            "mail": mail_settings() if manages else None, "copies": copies,
            "clouds": [{**c, **cloud_details(c)} for c in db.rows("SELECT id,name,type,settings,upload_limit,synced FROM clouds ORDER BY name")],
            "today": time.time(), "disk": disk.state(), "days": engine.backups_per_day(),
            "nimbus": {"url": db.setting("nimbus_url"), "problem": data["problem"]}}


@app.get("/api/runs/{run_id}", dependencies=viewer)
def run_detail(run_id: int):
    found = db.row("SELECT * FROM runs WHERE id=?", run_id)
    if not found:
        raise HTTPException(404, "This run no longer exists")
    found.pop("test_vm")
    items = db.rows("SELECT * FROM items WHERE run_id=? ORDER BY id", run_id)
    return {**found, "stopping": run_id in engine.cancelled, "items": [{**i, "stats": json.loads(i["stats"])} for i in items]}


class StopIn(BaseModel):
    kill: bool = False  # when stopping did not work


@app.post("/api/runs/{run_id}/stop", dependencies=operator)
def stop_run(run_id: int, body: StopIn = StopIn()):
    if not db.row("SELECT 1 FROM runs WHERE id=? AND status IN ('queued','running')", run_id):
        raise HTTPException(409, "This run has already finished")
    if body.kill:
        engine.killed.add(run_id)
    engine.cancelled.add(run_id)
    return {}


# ---------- connection to Nimbus ----------

class NimbusIn(BaseModel):
    url: str = Field(min_length=1, max_length=200)
    token: str = Field(default="", pattern=r"^(nbt_[\w-]+)?$", max_length=200)


@app.post("/api/nimbus", dependencies=admin)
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
    threading.Thread(target=look.from_nimbus, daemon=True).start()
    return {"hosts": len(hosts)}


# ---------- storage ----------

class StorageIn(BaseModel):
    server_id: int
    type: Literal["nfs", "cifs", "dir", "pbs"]
    name: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9._-]*[A-Za-z0-9]$", max_length=60)
    server: str = Field(default="", pattern=r"^[\w.:-]*$", max_length=200)
    path: str = Field(min_length=1, max_length=400)  # export, share, folder or datastore
    username: str = Field(default="", max_length=200)
    password: str = Field(default="", max_length=200)
    domain: str = Field(default="", max_length=200)
    namespace: str = Field(default="", pattern=r"^([\w-][\w./-]*)?$", max_length=250)
    fingerprint: str = Field(default="", pattern=r"^(([A-Fa-f0-9]{2}:){31}[A-Fa-f0-9]{2})?$")


@app.post("/api/storages", dependencies=admin)
def add_storage(body: StorageIn):
    params = {"storage": body.name, "type": body.type, "content": "backup"}
    if body.type == "dir":
        if not body.path.startswith("/"):
            raise HTTPException(422, "Enter the full path of the folder, such as /mnt/backup")
        # is_mountpoint: when the USB disk is missing, do not silently fill the system disk.
        params.update(path=body.path, is_mountpoint=1)
    else:
        if not body.server:
            raise HTTPException(422, "Enter the address")
        params["server"] = body.server
        if body.type == "pbs":
            if "@" not in body.username or not body.password:
                raise HTTPException(422, "Enter the user name with its realm, such as lifeboat@pbs, and the password")
            params.update(datastore=body.path, namespace=body.namespace or None, username=body.username,
                          password=body.password, fingerprint=body.fingerprint or None)
        elif body.type == "nfs":
            params["export"] = body.path
        else:
            params.update(share=body.path.strip("/\\"), username=body.username or None,
                          password=body.password or None, domain=body.domain or None)
    PVE(engine.server(body.server_id)).post("storage", **params)
    engine.forget_cache()
    return {}


@app.delete("/api/storages/{server_id}/{name}", dependencies=admin)
def remove_storage(server_id: int, name: str):
    pve = PVE(engine.server(server_id))
    if db.row("SELECT 1 FROM jobs WHERE server_id=? AND storage=?", server_id, name):
        raise HTTPException(409, "A job still uses this storage")
    if pve.get("storage", name).get("content") != "backup":
        raise HTTPException(409, "This storage is also used for other things than backups. Remove it in Proxmox.")
    pve.delete("storage", name)
    db.run("DELETE FROM shares WHERE server_id=? AND storage=?", server_id, name)
    own = engine.own_disks()
    if own.pop(f"{server_id}|{name}", None) is not None:
        db.set_setting("own_disks", json.dumps(own))
        carry(server_id, "", strict=False)
        disk.share(own_shares(), wait=0)  # the files stay on the disk
    engine.forget_cache()
    return {}


def carry(server_id, address, strict=True):
    """Proxmox is closed and cannot reach this disk itself: Nimbus offers it on the host, as 127.0.0.1."""
    try:
        nimbus("PUT", f"hosts/{server_id}/share", {"address": address}, timeout=60)
    except PVEError:
        if strict:
            raise


def own_shares():
    return [r["share"] for r in db.rows("SELECT share FROM shares WHERE host=?", disk.HOST)]


class OwnDisk(BaseModel):
    server_id: int
    name: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9._-]*[A-Za-z0-9]$", max_length=60)
    server: str = Field(pattern=r"^[A-Za-z0-9][\w.-]*$", max_length=200)  # this machine, as Nimbus reaches it
    outside: bool = False  # not on that Proxmox host, so it survives when the host breaks


@app.post("/api/storages/own", dependencies=admin)
def add_own_disk(body: OwnDisk):
    host, now = engine.server(body.server_id), disk.state()
    if not now or now.get("problem"):
        raise HTTPException(409, now.get("problem") or "The disk is not shared yet. Follow the steps above first.")
    # A folder per host: two hosts in one folder would mix up VMs with the same ID.
    share = f"{clouds.slug(host['name'])}-{host['id']}"
    if share in own_shares():
        raise HTTPException(409, "This host already uses the disk")
    password = disk.share([*own_shares(), share])
    if not password:
        raise HTTPException(502, "The disk could not be shared. See: docker compose logs disk")
    try:
        carry(host["id"], body.server)
        PVE(host).post("storage", storage=body.name, type="cifs", content="backup", server="127.0.0.1", share=share,
                       username=disk.USER, password=password)
    except PVEError:
        carry(host["id"], "", strict=False)
        disk.share(own_shares(), wait=0)
        raise
    db.run("INSERT OR REPLACE INTO shares (server_id,storage,host,share,folder,username,password,domain) VALUES (?,?,?,?,'',?,?,'')",
           host["id"], body.name, disk.HOST, share, disk.USER, password)
    db.set_setting("own_disks", json.dumps({**engine.own_disks(), f"{host['id']}|{body.name}": body.outside}))
    engine.forget_cache()
    return {}


class ShareIn(BaseModel):
    server_id: int
    storage: str = Field(max_length=100)
    host: str = Field(pattern=r"^[\w.-]+$", max_length=200)
    share: str = Field(pattern=r"^[^/\\\r\n]+$", max_length=200)
    folder: str = Field(default="", max_length=400)
    username: str = Field(max_length=200)
    password: str = Field(max_length=200)
    domain: str = Field(default="", max_length=200)


@app.get("/api/shares/{server_id}/{storage}", dependencies=admin)
def share_hint(server_id: int, storage: str):
    """Fills in what is already known: the earlier access, or else what Proxmox uses."""
    known = db.row("SELECT host,share,folder,username,domain FROM shares WHERE server_id=? AND storage=?", server_id, storage)
    if known:
        return known
    c = PVE(engine.server(server_id)).get("storage", storage)
    return {"host": c.get("server", ""), "share": c.get("share", ""), "folder": (c.get("subdir") or "").strip("/"),
            "username": c.get("username", ""), "domain": c.get("domain", ""), "export": c.get("export", "")}


@app.post("/api/shares", dependencies=admin)
def save_share(body: ShareIn):
    if ".." in body.folder.split("/"):
        raise HTTPException(422, "Enter the folder without ..")
    share = body.model_dump()
    clouds.check_share(share)
    db.run("INSERT OR REPLACE INTO shares (server_id,storage,host,share,folder,username,password,domain) VALUES (?,?,?,?,?,?,?,?)",
           *(share[k] for k in ("server_id", "storage", "host", "share", "folder", "username", "password", "domain")))
    return {}


# ---------- clouds ----------

class CloudIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    type: Literal["microsoft", "google"]
    client_id: str = Field(pattern=r"^[\w.-]+$", max_length=200)
    client_secret: str = Field(pattern=r"^\S+$", max_length=300)
    tenant: str = Field(default="", pattern=r"^[\w.-]*$", max_length=100)
    site: str = Field(default="", max_length=400)
    address: str = Field(default="", max_length=4000)  # Google: the address the browser ended on
    key: str = Field(default="", max_length=200)       # an earlier recovery key, to open copies that are already there
    upload_limit: int = Field(default=0, ge=0, le=100000)


@app.post("/api/clouds/google-url", dependencies=admin)
def google_url(body: CloudIn):
    return {"url": clouds.google_url(body.client_id)}


@app.post("/api/clouds", dependencies=admin)
def add_cloud(body: CloudIn):
    if db.row("SELECT 1 FROM clouds WHERE name=?", body.name):
        raise HTTPException(409, "There is already a cloud with this name")
    if body.type == "microsoft":
        settings = clouds.microsoft(body.tenant, body.client_id, body.client_secret, body.site.strip())
    else:
        settings = clouds.google(body.client_id, body.client_secret, body.address)
    key = body.key.strip() or "-".join(secrets.token_hex(4) for _ in range(6))
    cloud_id = db.run("INSERT INTO clouds (name,type,settings,key,upload_limit) VALUES (?,?,?,?,?)",
                      body.name, body.type, json.dumps(settings), key, body.upload_limit)
    try:  # writing is what will be needed at night, so try that now
        c = engine.get_cloud(cloud_id)
        clouds.ask(clouds.cloud_env(c), "mkdir", "dst:")
        clouds.sync(c, engine.TZ)
    except PVEError:
        db.run("DELETE FROM clouds WHERE id=?", cloud_id)
        raise
    return {"key": key}


class Password(BaseModel):
    password: str = Field(max_length=200)


@app.post("/api/clouds/{cloud_id}/key", dependencies=admin)
def cloud_key(cloud_id: int, body: Password):
    if not password_ok(body.password):
        raise HTTPException(403, "That password is not correct")
    return {"key": engine.get_cloud(cloud_id)["key"]}


@app.post("/api/clouds/{cloud_id}/sync", dependencies=operator)
def sync_cloud(cloud_id: int):
    clouds.sync(engine.get_cloud(cloud_id), engine.TZ)
    return {}


@app.delete("/api/clouds/{cloud_id}", dependencies=admin)
def remove_cloud(cloud_id: int):
    if db.row("SELECT 1 FROM jobs WHERE cloud_id=?", cloud_id):
        raise HTTPException(409, "A job still copies to this cloud")
    if engine.locks[f"cloud{cloud_id}"].locked():
        raise HTTPException(409, "A copy to this cloud is running")
    db.run("DELETE FROM clouds WHERE id=?", cloud_id)
    return {}


class FetchIn(BaseModel):
    cloud_id: int
    path: str = Field(max_length=500)
    server_id: int
    storage: str = Field(max_length=100)


@app.post("/api/clouds/fetch", dependencies=operator)
def fetch_copy(body: FetchIn):
    f = db.row("SELECT * FROM cloud_files WHERE cloud_id=? AND path=?", body.cloud_id, body.path)
    if not f:
        raise HTTPException(404, "This copy is no longer in the cloud")
    engine.get_share(body.server_id, body.storage)
    return {"run": engine.start("fetch", f"Download {f['name']}", body.server_id, engine.fetch_run, body.cloud_id, body.path,
                                body.storage, lock=f"cloud{body.cloud_id}")}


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
    cloud_id: int | None = None
    cloud_keep: int = Field(default=2, ge=1, le=1000)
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
    if body.cloud_id:
        if ref.startswith("pbs|"):
            raise HTTPException(422, "Incremental backups are not files, so they cannot be copied to a cloud. "
                                     "Make a second job to a NAS for that, for example every week.")
        engine.get_cloud(body.cloud_id)
        engine.get_share(body.server_id, body.storage)
    # Proxmox cleans up per VM ID and storage, so two jobs there would delete each other's backups.
    for other in db.rows("SELECT * FROM jobs WHERE storage_ref=? AND id IS NOT ?", ref, job_id):
        theirs = json.loads(other["vmids"]) if other["vmids"] else None
        overlap = body.vmids is None or theirs is None or set(body.vmids) & set(theirs)
        if overlap and other["server_id"] != body.server_id:
            raise HTTPException(409, f"Job \"{other['name']}\" on another host uses the same share, and VM IDs can clash. "
                                     "Give each host its own share, export or namespace.")
        if overlap and json.loads(other["keep"]) != keep:
            raise HTTPException(409, f"Job \"{other['name']}\" keeps a different number of backups of the same VMs on this "
                                     "storage. Use the same retention or another storage.")
    days = json.dumps(body.days)
    values = [body.name, body.server_id, body.storage, ref, json.dumps(sorted(set(body.vmids))) if body.vmids else None,
              days, body.time, json.dumps(keep), body.mode, body.compress, body.test_storage or None, body.cloud_id, body.cloud_keep,
              int(body.enabled), engine.next_run(body.days, body.time)]
    cols = ["name", "server_id", "storage", "storage_ref", "vmids", "days", "time", "keep", "mode", "compress",
            "test_storage", "cloud_id", "cloud_keep", "enabled", "next_run"]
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


@app.post("/api/jobs", dependencies=admin)
def add_job(body: JobIn):
    return save_job(body)


@app.put("/api/jobs/{job_id}", dependencies=admin)
def edit_job(job_id: int, body: JobIn):
    job_or_404(job_id)
    not_running(job_id)
    return save_job(body, job_id)


@app.delete("/api/jobs/{job_id}", dependencies=admin)
def remove_job(job_id: int):
    not_running(job_id)
    db.run("DELETE FROM jobs WHERE id=?", job_id)
    return {}


@app.post("/api/jobs/{job_id}/run", dependencies=operator)
def run_job(job_id: int):
    job = job_or_404(job_id)
    not_running(job_id)
    return {"run": engine.start("backup", job["name"], job["server_id"], engine.backup_job, job_id, job_id=job_id)}


class QuickIn(BaseModel):
    server_id: int
    vmid: int
    storage: str = Field(max_length=100)
    protect: bool = False


@app.post("/api/vms/backup", dependencies=operator)
def quick_backup(body: QuickIn):
    vm = next((v for v in engine.inventory(engine.server(body.server_id))["vms"] if v["vmid"] == body.vmid), None)
    if not vm:
        raise HTTPException(404, "This VM no longer exists")
    return {"run": engine.start("backup", f"Quick backup {vm['name']}", body.server_id, engine.quick_backup,
                                body.vmid, body.storage, body.protect)}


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


@app.get("/api/servers/{server_id}/nextid", dependencies=operator)
def next_id(server_id: int):
    return {"id": int(PVE(engine.server(server_id)).get("cluster", "nextid"))}


@app.post("/api/points/restore", dependencies=operator)
def restore_point(body: RestoreIn):
    point, inv = find_point(body), engine.inventory(engine.server(body.server_id))
    if any(v["vmid"] == body.new_id for v in inv["vms"]):
        raise HTTPException(409, f"VM ID {body.new_id} is in use. Lifeboat never overwrites a VM; choose a free ID.")
    if body.node not in inv["nodes"] or (body.node != point["node"] and not point["shared"]):
        raise HTTPException(422, "This backup is not reachable from that node")
    return {"run": engine.start("restore", f"Restore {label(point)}", body.server_id, engine.restore, point,
                                body.node, body.new_id, body.storage, body.disconnect, body.power_on)}


@app.post("/api/points/test", dependencies=operator)
def test_point(body: TestIn):
    point = find_point(body)
    return {"run": engine.start("test", f"Test {label(point)}", body.server_id, engine.test_run, point, body.storage)}


@app.post("/api/points/check", dependencies=operator)
def check_point(body: PointIn):
    point = find_point(body)
    if not point["incremental"]:
        engine.get_share(body.server_id, point["storage"])  # says what to do when there is no access
    return {"run": engine.start("check", f"Check {label(point)}", body.server_id, engine.check_run, point)}


class ProtectIn(PointIn):
    on: bool


@app.post("/api/points/protect", dependencies=operator)
def protect_point(body: ProtectIn, session: dict = Depends(signed_in)):
    if not body.on and session["role"] != "admin":
        raise HTTPException(403, "Only an administrator may remove the protection, because the backup can then be deleted")
    engine.protect(engine.server(body.server_id), find_point(body), body.on)
    engine.forget_cache()
    return {}


@app.post("/api/points/delete", dependencies=admin)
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


@app.post("/api/password", dependencies=admin)
def change_password(body: PasswordIn):
    if not password_ok(body.current):
        raise HTTPException(403, "The current password is not correct")
    db.set_setting("password", hash_password(body.new))
    sessions.clear()
    return {}


class MailIn(BaseModel):
    enabled: bool = True
    host: str = Field(default="", pattern=r"^[\w.-]*$", max_length=200)
    port: int = Field(default=587, ge=1, le=65535)
    security: Literal["starttls", "ssl", "none"] = "starttls"
    username: str = Field(default="", max_length=200)
    password: str = Field(default="", max_length=300)
    sender: str = Field(default="", pattern=r"^[^\r\n]*$", max_length=200)
    to: str = Field(default="", pattern=r"^[^\r\n]*$", max_length=500)
    when: Literal["always", "problems"] = "always"

    @field_validator("host", "username", "sender", "to", mode="before")
    @classmethod
    def trim(cls, value):
        return value.strip() if isinstance(value, str) else value


def mail_from(body):
    settings = body.model_dump()
    if body.username:
        keep_secret(settings, json.loads(db.setting("mail", "null")) or {}, "password", "host", "username")
    if body.enabled:
        for key, label in (("host", "the SMTP host"), ("sender", "the sender address"), ("to", "a recipient")):
            if not settings[key]:
                raise HTTPException(422, f"Enter {label}")
        if body.username and not settings["password"]:
            raise HTTPException(422, "Enter the password")
    return settings


@app.post("/api/mail", dependencies=admin)
def save_mail(body: MailIn):
    """Only stores them. Nothing is sent, and while it is turned off nothing ever is."""
    db.set_setting("mail", json.dumps(mail_from(body)))
    return {}


@app.post("/api/mail/test", dependencies=admin)
def test_mail(body: MailIn):
    try:
        engine.send_mail(mail_from(body), "[Lifeboat] Test message", "Mail from Lifeboat works.")
    except (OSError, smtplib.SMTPException, ValueError) as e:
        raise HTTPException(400, f"The test message could not be sent: {e}")
    return {}


class WebhookIn(BaseModel):
    url: str = Field(max_length=500)


@app.post("/api/webhook", dependencies=admin)
def save_webhook(body: WebhookIn):
    if body.url and not re.match(r"https?://", body.url):
        raise HTTPException(422, "The address must start with http:// or https://")
    db.set_setting("webhook", body.url)
    return {}


# ---------- house style ----------

class LookIn(BaseModel):
    # For all of these: null leaves it as it is, "" goes back to the standard one. Pictures are data: addresses.
    accent: str | None = Field(default=None, max_length=7)
    page: str | None = Field(default=None, max_length=7)
    title: str | None = Field(default=None, max_length=40)
    claim: str | None = Field(default=None, max_length=120)
    text: str | None = Field(default=None, max_length=300)
    logo: str | None = Field(default=None, max_length=2 * 1024 ** 2)
    icon: str | None = Field(default=None, max_length=1024 ** 2)
    photo: str | None = Field(default=None, max_length=12 * 1024 ** 2)


class CopyLook(BaseModel):
    url: str = Field(max_length=300)


@app.get("/api/look")
def get_look():
    """For the sign-in page, so without a session, like the pictures."""
    return look.public()


@app.get("/api/look/{name}")
def look_picture(name: str):
    found = look.picture(name) if name in look.LIMITS else None
    if not found:
        raise HTTPException(404)
    return Response(found[0], media_type=found[1])


@app.post("/api/look", dependencies=admin)
def save_look(body: LookIn):
    given = body.model_dump()
    look.save({k: v if v is None else look.from_data_url(v) for k, v in given.items() if k in look.LIMITS},
              **{k: v for k, v in given.items() if k in look.PLAIN})
    return look.public()


@app.post("/api/look/copy", dependencies=admin)
def copy_look(body: CopyLook):
    look.copy(body.url)
    return look.public()


def look_css(style):
    """Also in app.js, for the preview. A page colour is for the light theme only."""
    page = f"html:not(.dark){{--bg:{style['page']};--nav:{style['page']}}}" if style["page"] else ""
    return f":root{{--primary:{style['accent']}}}{page}"


@app.get("/{name}")
@app.get("/")
def page(name: str = "index.html", c: str = ""):
    if name not in ("index.html", "app.js", "icons.js", "style.css", "icon.svg"):
        raise HTTPException(404)
    file = Path(__file__).parent / "static" / name
    if name == "icon.svg":
        # The colour is in the address, so that a preview shows it and no browser keeps the icon in an old one.
        accent = f"#{c}" if look.COLOUR.fullmatch(f"#{c}") else look.get()["accent"]
        return Response(file.read_text().replace(look.ACCENT, accent), media_type="image/svg+xml")
    if name == "index.html":  # with the house style in it, so that nothing changes colour while loading
        style = {**look.public(), "version": VERSION}
        text = re.sub(r'"((?:app|icons)\.js|style\.css|icon\.svg)"', rf'"\1?v={ASSETS}"', file.read_text())
        text = text.replace(f"icon.svg?v={ASSETS}", style["icon"] or f"icon.svg?c={style['accent'][1:]}")
        return Response(text.replace("</head>", f'<style id="house-style">{look_css(style)}</style>\n</head>')
                        .replace("<body>", f'<body data-look="{html.escape(json.dumps(style))}">'), media_type="text/html")
    return FileResponse(file)


if __name__ == "__main__":
    if sys.argv[1:] == ["reset-password"]:
        db.init()
        new_password()
    else:
        import uvicorn
        uvicorn.run(app, host="0.0.0.0", port=8080, access_log=False, server_header=False)
