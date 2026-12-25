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
LIMITS = {"logo": 1024 ** 2, "icon": 512 * 1024, "photo": 8 * 1024 ** 2}
TYPES = {"logo": "a PNG, SVG, JPEG or WebP image", "icon": "a PNG, SVG or ICO image", "photo": "a JPEG, PNG or WebP photo"}
PLAIN = {"accent": ACCENT, "page": "", "title": "", "claim": "", "text": ""}  # empty means the standard one
COLOUR = re.compile(r"#[0-9a-fA-F]{6}")


def kind_of(data):
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith(b"\0\0\1\0"):
        return "image/x-icon"
    if re.match(rb"\s*(<\?xml[^>]*>\s*)?(<!--.*?-->\s*)*<svg[\s>]", data[:2000], re.S):
        return "image/svg+xml"
    return None


def get():
    return {**PLAIN, **dict.fromkeys(LIMITS), **(json.loads(db.setting("look", "null")) or {})}


def public():
    """For the page itself: colours and words, and the addresses of the pictures."""
    look = get()
    return {**{k: look[k] for k in PLAIN}, **{k: look[k] and f"/api/look/{k}?v={look[k]['v']}" for k in LIMITS}}


def picture(name):
    found = get().get(name)
    return found and ((db.DATA / f"look-{name}").read_bytes(), found["type"])


def save(pictures=None, **words):
    """Pictures: bytes to set, b"" to remove, None to leave as it is. The same goes for the colours and words."""
    look, pictures = get(), pictures or {}
    for name, value in words.items():
        if value is None:
            continue
        if name in ("accent", "page") and not COLOUR.fullmatch(value) and (name == "accent" or value):
            raise PVEError("Enter a colour like #0078d4", 400)
        look[name] = value.strip()
    checked = {}
    for name, data in pictures.items():
        if data:
            kind = kind_of(data)
            word = {"image/svg+xml": "SVG", "image/x-icon": "ICO", "image/png": "PNG", "image/jpeg": "JPEG", "image/webp": "WebP"}.get(kind)
            if not word or word not in TYPES[name]:
                raise PVEError(f"Choose {TYPES[name]} for the {name}", 400)
            if len(data) > LIMITS[name]:
                raise PVEError(f"The {name} may be at most {LIMITS[name] // 1024} kB", 400)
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
    """Takes over the house style of a Bastion or a Nimbus. Not their name and welcome: those are about that app."""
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
        accent, page = (str(found.get(k) or "") for k in ("accent", "pageColor"))
        return save({"logo": fetch("logoUrl", "logo"), "icon": fetch("faviconUrl", "icon"), "photo": fetch("backgroundUrl", "photo")},
                    accent=accent if COLOUR.fullmatch(accent) else ACCENT, page=page if COLOUR.fullmatch(page) else "")
    found = read("/api/settings/public")
    if "org_name" in found:  # Nimbus, which always uses the standard accent
        return save({"logo": from_data_url(found.get("logo_dark_base64") or found.get("logo_base64") or ""),
                     "icon": from_data_url(found.get("logo_mark_base64") or ""),
                     "photo": from_data_url("" if found.get("login_hide_bg") else found.get("login_bg_base64") or "")}, accent=ACCENT, page="")
    raise PVEError(f"There is no Bastion or Nimbus at {base}, or Lifeboat cannot reach it", 400)


def from_nimbus():
    """The first time, the look of the Nimbus that Lifeboat is connected to anyway."""
    if db.setting("nimbus_url") and not db.setting("look"):
        try:
            copy(db.setting("nimbus_url"))
        except PVEError as e:
            print("house style:", e, flush=True)
