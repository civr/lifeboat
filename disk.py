"""A disk of the machine that runs Lifeboat, as backup storage.

Proxmox writes the backups itself, so it must be able to reach that disk: this shares it over SMB. The sharing runs in a
container of its own (service "disk" in compose.yaml), because it needs root and port 445. The two containers talk through
a small volume: Lifeboat writes want.json, the other one state.json."""
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
from pathlib import Path

CONF = Path(os.environ.get("LIFEBOAT_DISK_CONF", "/disk"))
BACKUP = Path(os.environ.get("LIFEBOAT_DISK_PATH", "/backup"))
USER = "lifeboat"
HOST = "disk"  # the name of the other container, for Lifeboat itself


def write(name, content):
    """At once, so that the other side never reads half a file."""
    temp = CONF / f".{name}"
    temp.touch(0o600)
    temp.write_text(json.dumps(content))
    temp.replace(CONF / name)


def read(name):
    try:
        return json.loads((CONF / name).read_text())
    except (OSError, ValueError):
        return {}


# ---------- in Lifeboat ----------

def state():
    """What the other container last said; nothing when it is not running."""
    found = read("state.json")
    return found if found.get("at", 0) > time.time() - 30 else {}


def share(names, wait=20):
    """Asks for exactly these shares and waits until they are there. Returns the password."""
    password = read("want.json").get("password") or secrets.token_urlsafe(24)
    write("want.json", {"password": password, "shares": sorted(names)})
    end = time.time() + wait
    while time.time() < end:
        if set(names) <= set(state().get("shares", [])):
            return password
        time.sleep(0.3)
    return None


# ---------- in the container that shares the disk ----------

def smb_conf(names):
    shares = "".join(f"\n[{n}]\npath = {BACKUP / n}\nvalid users = {USER}\nread only = no\n" for n in names)
    return ("[global]\nserver role = standalone server\nserver min protocol = SMB3\nmap to guest = never\nload printers = no\n"
            f"printing = bsd\nprintcap name = /dev/null\ndisable spoolss = yes\nlog file = /dev/stdout\nlog level = 1\n{shares}")


def serve(conf="/etc/samba/smb.conf", port=445):
    done, smbd = None, None
    while True:
        # Without its own disk here, backups would quietly fill the system disk of this machine.
        if os.stat(BACKUP).st_dev == os.stat(CONF).st_dev:
            problem = "There is no separate disk mounted on this folder. Mount the disk on the host first."
            print(problem, flush=True)
            write("state.json", {"at": time.time(), "problem": problem})
            time.sleep(10)
            sys.exit(1)  # Docker starts this again, and only then sees a disk that was mounted meanwhile
        want = read("want.json")
        names = [n for n in want.get("shares", []) if re.fullmatch(r"[A-Za-z0-9._-]+", n) and n not in (".", "..")]
        if want != done and want.get("password"):
            for n in names:
                (BACKUP / n).mkdir(exist_ok=True)
                shutil.chown(BACKUP / n, USER, USER)
            Path(conf).write_text(smb_conf(names))
            subprocess.run(["smbpasswd", "-c", conf, "-s", "-a", USER], input=f"{want['password']}\n" * 2, text=True, check=True)
            if smbd:
                subprocess.run(["smbcontrol", "-s", conf, "smbd", "reload-config"], check=False)
            else:
                smbd = subprocess.Popen(["smbd", "--foreground", "--no-process-group", f"--port={port}", f"--configfile={conf}"],
                                        stdin=subprocess.DEVNULL)  # with a socket there, smbd serves only that one
                time.sleep(1)
            done = want
        if smbd and smbd.poll() is not None:
            sys.exit("smbd stopped")
        space = shutil.disk_usage(BACKUP)
        write("state.json", {"at": time.time(), "shares": names if smbd else [], "total": space.total, "free": space.free})
        os.chmod(CONF / "state.json", 0o644)
        time.sleep(1)


if __name__ == "__main__":
    serve()
