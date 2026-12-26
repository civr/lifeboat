"""Encrypted copies of backups in SharePoint, OneDrive or Google Drive. rclone moves the data.

Proxmox gives no access to backup files through its API, so Lifeboat reads them from the NAS over SMB.
Files are encrypted before they leave; their names (VM ID, date) stay readable to find them back."""
import base64
import hashlib
import json
import os
import re
import secrets
import subprocess
import time
import urllib.error
import urllib.request
from datetime import datetime
from urllib.parse import parse_qs, quote, urlencode, urlsplit

import db
from pve import PVEError

RCLONE = os.environ.get("LIFEBOAT_RCLONE", "rclone")
FOLDER = "Lifeboat"
MICROSOFT_MAX = 250 * 1024 ** 3
GOOGLE_REDIRECT = "http://localhost:53682/"  # nothing listens there: the person copies the address from the browser
FILE = re.compile(r"^([^/]+)/(\d+)-([^/]*)/(vzdump-(qemu|lxc)-\d+-(\d{4}_\d\d_\d\d-\d\d_\d\d_\d\d)\.(?:vma|tar)(?:\.\w+)?)$")


def slug(name):
    return re.sub(r"[^A-Za-z0-9._]+", "-", name).strip("-.") or "vm"


def http_json(url, data=None, token=None):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        with urllib.request.urlopen(urllib.request.Request(url, urlencode(data).encode() if data else None, headers), timeout=20) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        try:
            error = json.load(e)
        except ValueError:
            error = {}
        inner = error.get("error")
        text = error.get("error_description") or (inner.get("message") if isinstance(inner, dict) else inner) or str(e)
        raise PVEError(str(text).split("\r\n")[0], 400)
    except (OSError, ValueError) as e:
        raise PVEError(f"Cannot reach {urlsplit(url).hostname}: {e}", 400)


# ---------- connecting ----------

def microsoft(tenant, client_id, client_secret, site):
    """Finds the document library behind the address of a SharePoint site or a OneDrive."""
    parts = urlsplit(site)
    # /sites/name, /teams/name or /personal/name; the rest of a copied address is not part of the site
    path = re.match(r"^/(sites|teams|personal)/[^/]+", parts.path)
    if parts.scheme != "https" or not (parts.hostname or "").endswith(".sharepoint.com") or (parts.path.strip("/") and not path):
        raise PVEError("Enter an address like https://company.sharepoint.com/sites/backup, or the address of a OneDrive "
                       "(https://company-my.sharepoint.com/personal/name)", 400)
    token = http_json(f"https://login.microsoftonline.com/{quote(tenant)}/oauth2/v2.0/token", {
        "client_id": client_id, "client_secret": client_secret, "grant_type": "client_credentials",
        "scope": "https://graph.microsoft.com/.default"})["access_token"]
    found = http_json(f"https://graph.microsoft.com/v1.0/sites/{parts.hostname}" + (f":{path[0]}" if path else ""), token=token)
    drive = http_json(f"https://graph.microsoft.com/v1.0/sites/{found['id']}/drive", token=token)
    return {"tenant": tenant, "client_id": client_id, "client_secret": client_secret, "drive_id": drive["id"],
            "drive_type": drive.get("driveType", "documentLibrary"), "where": found.get("webUrl", site)}


pending = {}  # Google sign-ins that are under way: state -> PKCE verifier


def google_url(client_id):
    state, verifier = secrets.token_urlsafe(16), secrets.token_urlsafe(48)
    pending.clear()
    pending[state] = verifier
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode({
        "client_id": client_id, "redirect_uri": GOOGLE_REDIRECT, "response_type": "code", "access_type": "offline",
        "prompt": "consent", "scope": "https://www.googleapis.com/auth/drive.file", "state": state,
        "code_challenge": challenge, "code_challenge_method": "S256"})


def google(client_id, client_secret, address):
    answer = {k: v[0] for k, v in parse_qs(urlsplit(address.strip()).query).items()}
    verifier = pending.pop(answer.get("state"), None)
    if answer.get("error"):
        raise PVEError(f"Google says: {answer['error']}", 400)
    if not verifier or not answer.get("code"):
        raise PVEError("That is not the address of this sign-in. Start again and copy the whole address after you allow access.", 400)
    token = http_json("https://oauth2.googleapis.com/token", {
        "client_id": client_id, "client_secret": client_secret, "code": answer["code"], "code_verifier": verifier,
        "grant_type": "authorization_code", "redirect_uri": GOOGLE_REDIRECT})
    if not token.get("refresh_token"):
        raise PVEError("Google gave no lasting access. Remove Lifeboat from your Google account's connections and try again.", 400)
    return {"client_id": client_id, "client_secret": client_secret, "where": "Google Drive", "token": json.dumps({
        "access_token": token["access_token"], "token_type": "Bearer", "refresh_token": token["refresh_token"],
        "expiry": "2000-01-01T00:00:00Z"})}


# ---------- rclone ----------

def obscure(password):
    try:
        return subprocess.run([RCLONE, "obscure", "-"], input=password, capture_output=True, text=True, timeout=20, check=True).stdout.strip()
    except (OSError, subprocess.SubprocessError) as e:
        raise PVEError(f"rclone does not work: {e}", 500)


def remote(name, **options):
    return {f"RCLONE_CONFIG_{name}_{k.upper()}": str(v) for k, v in options.items() if v not in (None, "")}


def cloud_env(cloud):
    """The cloud as remote 'dst:', encrypted. The remote below it has a name of its own per cloud, because rclone
    keeps the access token it received under that name in its settings file."""
    s, raw = json.loads(cloud["settings"]), f"RAW{cloud['id']}"
    if cloud["type"] == "microsoft":
        base = remote(raw, type="onedrive", client_credentials="true", tenant=s["tenant"], client_id=s["client_id"],
                      client_secret=s["client_secret"], drive_id=s["drive_id"], drive_type=s["drive_type"], chunk_size="50Mi",
                      hard_delete="true",   # the recycle bin counts towards the storage limit for 93 days
                      no_versions="true")   # setting the file date makes a second version, which would double the size
    elif cloud["type"] == "google":
        base = remote(raw, type="drive", client_id=s["client_id"], client_secret=s["client_secret"], token=s["token"],
                      scope="drive.file", use_trash="false", chunk_size="64Mi")
    else:
        base = remote(raw, type="alias", remote=s["path"])  # a folder; only the tests make this kind
    return base | remote("DST", type="crypt", remote=f"{raw}:{FOLDER}", password=obscure(cloud["key"]),
                         filename_encryption="off", directory_name_encryption="false")


def share_env(share):
    if share["host"] == "":
        return remote("SRC", type="alias", remote="/")  # tests
    return remote("SRC", type="smb", host=share["host"], user=share["username"], domain=share["domain"],
                  **{"pass": obscure(share["password"]) if share["password"] else ""})


def share_path(share, name=""):
    return "src:" + "/".join(p.strip("/") for p in (share["share"], share["folder"], "dump", name) if p.strip("/"))


def command(*args):
    # The caller's options come last, because rclone lets the last one win.
    return [RCLONE, "--config", str(db.DATA / "rclone.conf"), "--use-json-log", "--stats", "3s", "--stats-log-level", "NOTICE",
            "--retries", "3", "--low-level-retries", "20", *args]


def problem(lines, code):
    errors = [x["msg"] for x in lines if x.get("level") in ("error", "critical", "fatal")]
    return PVEError((errors[-1] if errors else f"rclone stopped with code {code}")[:400], 500)


def parse_lines(text):
    out = []
    for line in text.splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out


def ask(env, *args, timeout=180):
    """A short rclone command; returns what it prints."""
    try:
        r = subprocess.run(command(*args), env={**os.environ, **env}, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise PVEError("No answer in time", 500)
    except (OSError, subprocess.SubprocessError) as e:
        raise PVEError(f"rclone does not work: {e}", 500)
    if r.returncode:
        raise problem(parse_lines(r.stderr), r.returncode)
    return r.stdout


def transfer(env, source, target, progress, stopped, limit=0):
    """Copies one file. progress(done, total, speed) is called every few seconds; stopped() ends it."""
    args = ["copyto", source, target, "--transfers", "1"] + (["--bwlimit", f"{limit / 8 * 1000 / 1024 * 1000:.0f}k:off"] if limit else [])
    process = subprocess.Popen(command(*args), env={**os.environ, **env}, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    code, lines = follow(process, progress, stopped)
    if code and not stopped():
        raise problem(lines, code)


CHECKERS = {".zst": ["zstd", "-tq"], ".gz": ["gzip", "-tq"], ".lzo": ["lzop", "-tq"]}


def intact(env, path, progress, stopped):
    """Reads a whole backup file and compares it with the checksums inside it. False means damaged."""
    with subprocess.Popen(CHECKERS[os.path.splitext(path)[1]], stdin=subprocess.PIPE, stderr=subprocess.DEVNULL) as checker:
        # No retries: a second try would send the file from the start again, behind what was already sent.
        process = subprocess.Popen(command("cat", path, "--retries", "1"), env={**os.environ, **env}, stdout=checker.stdin,
                                   stderr=subprocess.PIPE, text=True)
        checker.stdin.close()
        code, lines = follow(process, progress, stopped)
        good = checker.wait() == 0
    if code > 0 and not stopped() and not any("broken pipe" in x["msg"] for x in lines if "msg" in x):
        raise problem(lines, code)  # it could not be read, which says nothing about the file
    return good and not code


def follow(process, progress, stopped):
    """Waits for rclone and passes its progress on. Returns its exit code and what else it said."""
    lines = []
    try:
        for text in process.stderr:
            for line in parse_lines(text):
                stats = line.get("stats")
                if stats:
                    progress(stats.get("bytes", 0), stats.get("totalBytes", 0), stats.get("speed", 0))
                else:
                    lines.append(line)
            if stopped():
                process.terminate()
                break
        return process.wait(timeout=60), lines
    finally:
        if process.poll() is None:
            process.kill()


# ---------- what is in the cloud ----------

def sync(cloud, tz):
    """Reads which backups are in the cloud and remembers them, so that the console does not have to ask each time."""
    env = cloud_env(cloud)
    try:
        listing = json.loads(ask(env, "lsjson", "dst:", "-R", "--files-only", "--no-modtime", "--no-mimetype") or "[]")
    except PVEError as e:
        if "directory not found" not in str(e):
            raise
        listing = []  # nothing copied yet
    found = []
    for f in listing:
        m = FILE.match(f["Path"])
        if m:
            made = datetime.strptime(m[6], "%Y_%m_%d-%H_%M_%S").replace(tzinfo=tz).timestamp()
            found.append((cloud["id"], f["Path"], m[1], int(m[2]), m[3], m[5], made, f["Size"]))
    with db.db() as con:
        con.execute("DELETE FROM cloud_files WHERE cloud_id=?", (cloud["id"],))
        con.executemany("INSERT INTO cloud_files (cloud_id,path,host,vmid,name,type,time,size) VALUES (?,?,?,?,?,?,?,?)", found)
        con.execute("UPDATE clouds SET synced=? WHERE id=?", (time.time(), cloud["id"]))


def check_share(share):
    """Lifeboat must see the folder with backups, or copies would only fail at night."""
    try:
        ask(share_env(share), "lsjson", share_path(share), "--files-only", "--max-depth", "1", "--no-modtime",
            "--retries", "1", "--low-level-retries", "1",  # a wrong password must not lock the account
            "--contimeout", "10s", "--timeout", "20s", timeout=60)
    except PVEError as e:
        if "directory not found" in str(e):
            raise PVEError("Signed in, but there is no folder 'dump' there. Check the share and folder; Proxmox makes 'dump' "
                           "with the first backup.", 400)
        raise PVEError(f"Cannot open the share: {e}", 400)
