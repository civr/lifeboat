"""Proxmox calls, made through Nimbus: the hosts themselves only answer Nimbus."""
import http.client
import json
from urllib.parse import urlencode, urlsplit

from db import setting

BUSY = (429, 502, 503, 504)  # Nimbus or its proxy is restarting, or cannot reach the host right now


class PVEError(Exception):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status  # None means there was no answer from Proxmox


def parse_url(url):
    try:
        parts = urlsplit(url)
        good = parts.scheme in ("http", "https") and parts.hostname and parts.path in ("", "/") and not parts.query
        return parts.scheme, parts.hostname, parts.port, bool(good)
    except ValueError:
        return None, None, None, False


def nimbus(method, path, body=None, timeout=30, url=None, token=None):
    url, token = url or setting("nimbus_url"), token or setting("nimbus_token")
    if not url:
        raise PVEError("Lifeboat is not connected to Nimbus yet")
    scheme, host, port, good = parse_url(url)
    if not good:
        raise PVEError("Enter the address of Nimbus like https://nimbus.example.com", 400)
    kind = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
    conn = kind(host, port, timeout=8)
    try:
        conn.connect()
        conn.sock.settimeout(timeout)
        # http.client does not follow redirects, so the token never goes to another address.
        conn.request(method, "/api/backup/" + path, json.dumps(body) if body else None,
                     {"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        res = conn.getresponse()
        status, data = res.status, res.read()
    except (OSError, http.client.HTTPException) as e:
        raise PVEError(f"Cannot reach Nimbus at {url}: {e}")
    finally:
        conn.close()
    try:
        parsed = json.loads(data)
    except ValueError:
        parsed = None
    if status == 200 and parsed is not None:
        return parsed
    detail = parsed.get("detail") if isinstance(parsed, dict) else None
    if status in BUSY:
        raise PVEError(detail if isinstance(detail, str) else f"Nimbus is not available right now ({status})")
    if status == 401:
        raise PVEError("Nimbus does not accept this token. It is wrong, expired or removed.", 401)
    if 300 <= status < 400:
        raise PVEError("Nimbus sends this address on to another one. Enter the final address, usually with https.", 400)
    if parsed is None or detail == "Not Found":
        raise PVEError("There is no Nimbus with backup support at this address. Update Nimbus or check the address.", 400)
    raise PVEError(f"Nimbus: {detail or status}", status)


class PVE:
    def __init__(self, server):
        self.base = f"hosts/{int(server['id'])}/pve"

    @staticmethod
    def answer(result):
        """Nimbus passes on Proxmox's own answer, with its status."""
        if result["status"] < 400:
            return result["data"]
        errors = result.get("errors")
        detail = "; ".join(f"{k}: {v}" for k, v in errors.items()) if isinstance(errors, dict) else ""
        raise PVEError(f"Proxmox: {result.get('message') or 'error'}" + (f" ({detail})" if detail else ""), result["status"])

    def get(self, *path, **params):
        q = json.dumps({"path": [str(p) for p in path], "params": params})
        return self.answer(nimbus("GET", self.base + "?" + urlencode({"q": q})))

    def write(self, method, path, params):
        return self.answer(nimbus("POST", self.base, {
            "method": method, "path": [str(p) for p in path],
            "params": {k: v for k, v in params.items() if v is not None}}, timeout=130))

    def post(self, *path, **params):
        return self.write("POST", path, params)

    def put(self, *path, **params):
        return self.write("PUT", path, params)

    def delete(self, *path, **params):
        return self.write("DELETE", path, params)
