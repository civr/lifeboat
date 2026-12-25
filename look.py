"""The house style: accent, logo and the photo behind the sign-in page, the same as in Bastion and Nimbus.
Both show theirs to anyone, because their sign-in pages need it, so Lifeboat can copy it from there."""
import base64
import hashlib
import json
import re
import urllib.request
from urllib.parse import urljoin, urlsplit

import db
import sso
from pve import PVEError

ACCENT = "#0078d4"
LIMITS = {"logo": 1024 ** 2, "photo": 8 * 1024 ** 2}
COLOUR = re.compile(r"#[0-9a-fA-F]{6}")


def kind_of(data):
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if re.match(rb"\s*(<\?xml[^>]*>\s*)?(<!--.*?-->\s*)*<svg[\s>]", data[:2000], re.S):
        return "image/svg+xml"
    return None


def get():
    return json.loads(db.setting("look", "null")) or {"accent": ACCENT, "logo": None, "photo": None}


def public():
    """For the page itself: the accent, and the addresses of the pictures."""
    look = get()
    return {"accent": look["accent"], **{k: look[k] and f"/api/look/{k}?v={look[k]['v']}" for k in LIMITS}}


def picture(name):
    found = get().get(name)
    return found and ((db.DATA / f"look-{name}").read_bytes(), found["type"])


def save(accent=None, **pictures):
    """logo and photo: bytes to set, b"" to remove, None to leave as it is."""
    look = get()
    if accent is not None:
        if not COLOUR.fullmatch(accent):
            raise PVEError("Enter a colour like #0078d4", 400)
        look["accent"] = accent
    checked = {}
    for name, data in pictures.items():
        if data:
            kind = kind_of(data)
            if not kind or (name == "photo" and kind == "image/svg+xml"):
                raise PVEError(f"The {name} must be a PNG, JPEG or WebP image" + (", or SVG" if name == "logo" else ""), 400)
            if len(data) > LIMITS[name]:
                raise PVEError(f"The {name} may be at most {LIMITS[name] // 1024 ** 2} MB", 400)
            checked[name] = {"type": kind, "v": hashlib.sha256(data).hexdigest()[:12]}
    for name, data in pictures.items():
        if data:
            (db.DATA / f"look-{name}").write_bytes(data)
        if data is not None:
            look[name] = checked.get(name)
    db.set_setting("look", json.dumps(look))


def from_data_url(text):
    """What a page sends for a picture: data:image/png;base64,… or nothing."""
    try:
        return base64.b64decode(text.partition(",")[2] or b"", validate=True)
    except ValueError:
        raise PVEError("That picture could not be read", 400)


def download(url, limit):
    try:
        with sso.opener.open(urllib.request.Request(url), timeout=15) as r:
            return r.read(limit + 1)
    except (OSError, ValueError):
        return None


def copy(url):
    """Takes over the house style of a Bastion or a Nimbus."""
    parts = urlsplit(url.strip())
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise PVEError("Enter the address of Bastion or Nimbus, starting with https://", 400)
    base = f"{parts.scheme}://{parts.netloc}"

    def read(path):
        try:
            found = json.loads(download(base + path, 40 * 1024 ** 2) or b"")
        except ValueError:
            return {}
        return found if isinstance(found, dict) else {}
    found = read("/api/branding")
    if "accent" in found and "logoUrl" in found:  # Bastion
        def fetch(key, name):
            target = urljoin(base, str(found.get(key) or ""))
            # Only from that same app: the answer may not send Lifeboat somewhere else.
            return download(target, LIMITS[name]) or b"" if found.get(key) and urlsplit(target)[:2] == parts[:2] else b""
        return save(found["accent"] if COLOUR.fullmatch(str(found["accent"])) else ACCENT,
                    logo=fetch("logoUrl", "logo"), photo=fetch("backgroundUrl", "photo"))
    found = read("/api/settings/public")
    if "org_name" in found:  # Nimbus, which always uses the standard accent
        return save(ACCENT, logo=from_data_url(found.get("logo_dark_base64") or found.get("logo_base64") or ""),
                    photo=from_data_url("" if found.get("login_hide_bg") else found.get("login_bg_base64") or ""))
    raise PVEError(f"There is no Bastion or Nimbus at {base}, or Lifeboat cannot reach it", 400)


def from_nimbus():
    """The first time, the look of the Nimbus that Lifeboat is connected to anyway."""
    if db.setting("nimbus_url") and not db.setting("look"):
        try:
            copy(db.setting("nimbus_url"))
        except PVEError as e:
            print("house style:", e, flush=True)
