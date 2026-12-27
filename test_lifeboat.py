"""Run with: python -m unittest test_lifeboat"""
import base64
import json
import os
import re
import shutil
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from unittest import mock

TMP = Path(tempfile.mkdtemp())
os.environ.update(LIFEBOAT_DATA=str(TMP / "data"), LIFEBOAT_POLL="0.02", LIFEBOAT_AGENT_LIMIT="1", LIFEBOAT_RETRY_WAIT="0", LIFEBOAT_KILL_LIMIT="0.5", TZ="Europe/Amsterdam")

from fastapi.testclient import TestClient  # noqa: E402

import app as web  # noqa: E402
import cloud  # noqa: E402
import db  # noqa: E402
import disk  # noqa: E402
import engine  # noqa: E402
import look  # noqa: E402
import sso  # noqa: E402
import jwt  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import rsa  # noqa: E402
from mock_nimbus import TOKEN, G, Nimbus, Proxmox  # noqa: E402


class Lifeboat(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ctx = TestClient(web.app)
        cls.c = cls.ctx.__enter__()
        db.set_setting("password", web.hash_password("test-password"))

    @classmethod
    def tearDownClass(cls):
        cls.ctx.__exit__(None, None, None)

    def setUp(self):
        for t in ("items", "runs", "jobs", "servers", "clouds", "shares"):
            db.run(f"DELETE FROM {t}")
        engine.forget_cache()
        web.failures.clear()
        db.run("DELETE FROM settings WHERE key<>'password'")
        self.pve = Proxmox()
        self.nimbus = Nimbus({7: ("pve1", self.pve)})
        self.sid = 7
        self.ok("POST", "login", password="test-password")
        self.ok("POST", "nimbus", url=self.nimbus.url, token=TOKEN)
        self.ok("GET", "state?fresh=true")

    def tearDown(self):
        self.nimbus.http.shutdown()
        self.nimbus.http.server_close()

    def req(self, method, path, /, **body):
        return self.c.request(method, "/api/" + path, json=body)

    def ok(self, method, path, /, **body):
        r = self.req(method, path, **body)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def job(self, **over):
        return dict(name="Nightly", server_id=self.sid, storage="nas-backup", vmids=None, days=[0, 1, 2, 3, 4, 5, 6],
                    time="01:30", keep={"daily": 7, "weekly": 4}, **{}) | over

    def wait(self, run_id):
        for _ in range(500):
            r = self.ok("GET", f"runs/{run_id}")
            if r["finished"]:
                return r
            time.sleep(0.02)
        self.fail("run did not finish")

    def run_job(self, **over):
        jid = self.ok("POST", "jobs", **self.job(**over))["id"]
        return self.wait(self.ok("POST", f"jobs/{jid}/run")["run"])

    def test_sign_in_is_required(self):
        self.c.cookies.clear()
        self.assertEqual(self.req("GET", "state").status_code, 401)
        self.assertEqual(self.req("POST", "points/delete").status_code, 401)
        for _ in range(10):
            self.assertEqual(self.req("POST", "login", password="wrong").status_code, 401)
        self.assertEqual(self.req("POST", "login", password="test-password").status_code, 429)

    def test_secrets_are_not_shown_and_form_posts_are_refused(self):
        self.assertNotIn("s3cret-token", self.c.get("/api/state").text)
        self.assertEqual(self.c.post("/api/logout", data={"a": 1}).status_code, 415)

    def test_nimbus_connection(self):
        self.assertEqual(self.req("POST", "nimbus", url="http://127.0.0.1:2").status_code, 422)  # stored token stays home
        self.assertIn("token", self.req("POST", "nimbus", url=self.nimbus.url, token="nbt_wrong").json()["detail"])
        self.assertEqual(self.req("POST", "nimbus", url="ftp://x", token=TOKEN).status_code, 400)
        self.ok("POST", "jobs", **self.job())
        other = Nimbus({7: ("other-machine", Proxmox())})
        self.assertEqual(self.req("POST", "nimbus", url=other.url, token=TOKEN).status_code, 409)
        same = Nimbus({7: ("pve1", self.pve)})
        self.ok("POST", "nimbus", url=same.url, token=TOKEN)

    def test_hosts_follow_nimbus(self):
        self.nimbus.hosts[8] = ("pve2", Proxmox())
        self.assertEqual([s["name"] for s in self.ok("GET", "state?fresh=true")["servers"]], ["pve1", "pve2"])
        self.ok("POST", "jobs", **self.job())
        self.nimbus.hosts.clear()
        left = self.ok("GET", "state?fresh=true")["servers"]
        self.assertEqual([s["name"] for s in left], ["pve1"])  # its job still needs it
        self.assertIn("not in Nimbus", left[0]["error"])

    def test_nimbus_restarting_during_a_backup(self):
        self.pve.task_time = 0.4
        jid = self.ok("POST", "jobs", **self.job(vmids=[100]))["id"]
        run = self.ok("POST", f"jobs/{jid}/run")["run"]
        time.sleep(0.2)
        self.nimbus.down = True
        self.assertIn("not available", self.ok("GET", "state?fresh=true")["nimbus"]["problem"])
        time.sleep(0.4)
        self.nimbus.down = False
        self.assertEqual(self.wait(run)["status"], "ok")

    def test_backup_with_retention(self):
        r = self.run_job()
        self.assertEqual(r["status"], "ok", r["log"])
        dumps = [q for m, p, q in self.pve.calls if p.endswith("/vzdump")]
        self.assertEqual([d["vmid"] for d in dumps], ["100", "101", "102", "110"])
        self.assertEqual(dumps[0]["prune-backups"], "keep-daily=7,keep-weekly=4")
        state = self.ok("GET", "state?fresh=true")
        self.assertTrue(all(v["protection"] == "ok" and v["offhost"] for v in state["vms"]))
        self.assertEqual(len(state["points"]), 4)

    def test_one_failure_does_not_stop_the_rest(self):
        self.pve.fail[("vzdump", 101)] = "job errors"
        r = self.run_job()
        self.assertEqual(r["status"], "failed")
        self.assertEqual([i["status"] for i in r["items"]], ["ok", "failed", "ok", "ok"])
        self.assertIn("job errors", r["log"])
        days = self.ok("GET", "state")["days"]
        self.assertEqual(len(days), 14)
        self.assertEqual((days[-1]["ok"], days[-1]["failed"], days[0]["ok"]), (3, 1, 0))

    def test_missing_vm_and_warnings(self):
        self.pve.fail[("vzdump", 100)] = "WARNINGS: 1"
        self.assertEqual([i["status"] for i in self.run_job(vmids=[100, 555])["items"]], ["warning", "failed"])

    def test_stop(self):
        self.pve.task_time = 30
        jid = self.ok("POST", "jobs", **self.job())["id"]
        run = self.ok("POST", f"jobs/{jid}/run")["run"]
        self.assertEqual(self.req("POST", f"jobs/{jid}/run").status_code, 409)
        time.sleep(0.3)
        self.ok("POST", f"runs/{run}/stop")
        r = self.wait(run)
        self.assertEqual(r["status"], "cancelled")
        self.assertTrue(any(m == "DELETE" and "/tasks/" in p for m, p, _ in self.pve.calls))

    def test_second_try_is_visible(self):
        self.pve.fail[("vzdump", 100)] = "job errors"
        with mock.patch.object(engine, "RETRY_WAIT", 1.5):
            jid = self.ok("POST", "jobs", **self.job(vmids=[100, 101]))["id"]
            run = self.ok("POST", f"jobs/{jid}/run")["run"]
            until = time.time() + 5
            while not (r := self.ok("GET", f"runs/{run}"))["retry_at"] and time.time() < until:
                time.sleep(0.05)
            self.assertEqual([(i["status"], "Second try at" in i["message"]) for i in r["items"]], [("pending", True), ("ok", False)])
            state = self.ok("GET", "state")
            self.assertTrue(state["runs"][0]["retry_at"] and next(j for j in state["jobs"] if j["id"] == jid)["last"]["retry_at"])
            del self.pve.fail[("vzdump", 100)]
            r = self.wait(run)
        self.assertEqual((r["status"], r["retry_at"], r["items"][0]["message"]), ("ok", None, ""))

    def test_leftover_lock(self):
        self.pve.locked = {"100"}
        r = self.run_job(vmids=[100])
        self.assertEqual((r["status"], r["items"][0]["status"], self.pve.locked), ("ok", "ok", set()), r["log"])
        self.assertIn("Unlocked, trying again", r["log"])
        self.pve.locked, self.nimbus.unlock_problem = {"100"}, "Another backup is running on pve1"
        r = self.run_job(vmids=[100], name="again")
        self.assertEqual((r["status"], self.pve.locked), ("failed", {"100"}))
        self.assertIn("Another backup is running", r["items"][0]["message"])

    def test_force_kill(self):
        self.connect_folder()
        self.pve.task_time, self.pve.stuck = 30, True
        half, other = self.pve.dump / "vzdump-qemu-100-2026_12_26-09_56_59.vma.dat", self.pve.dump / "vzdump-qemu-101-2026_12_26-09_56_59.vma.dat"
        for works, says in ((True, "killed on the host"), (False, "cannot be killed")):
            half.parent.mkdir(parents=True, exist_ok=True)
            half.touch(), other.touch()
            self.nimbus.kill_works = works
            jobs = [self.ok("POST", "jobs", **self.job(vmids=[100], name=f"{n} {works}"))["id"] for n in ("stuck", "next", "third")]
            stuck, waiting, third = [self.ok("POST", f"jobs/{j}/run")["run"] for j in jobs]
            time.sleep(0.3)
            self.ok("POST", f"runs/{third}/stop")  # waits for the stuck one, but can be stopped
            self.assertEqual(self.wait(third)["status"], "cancelled")
            self.ok("POST", f"runs/{stuck}/stop")
            time.sleep(0.3)
            r = self.ok("GET", f"runs/{stuck}")
            self.assertEqual((r["status"], r["stopping"]), ("running", True))  # Proxmox does not listen
            self.ok("POST", f"runs/{stuck}/stop", kill=True)
            r = self.wait(stuck)
            self.assertEqual(r["status"], "cancelled")
            self.assertIn(says, r["log"])
            self.assertEqual((half.exists(), other.exists()), (False, True))  # only the half file of this VM
            time.sleep(1.2)
            self.assertEqual(self.ok("GET", f"runs/{waiting}")["status"], "running")  # the next job goes on
            self.ok("POST", f"runs/{waiting}/stop", kill=True)
            self.wait(waiting)
        self.assertFalse(engine.cancelled or engine.killed)

    def test_restore_test_is_isolated_and_cleaned_up(self):
        before = set(self.pve.guests)
        r = self.run_job(vmids=[100], test_storage="local-lvm")
        self.assertEqual(r["status"], "ok", r["log"])
        booted = self.pve.started["seen_at_start"]
        self.assertIn("link_down=1", booted["net0"])
        self.assertNotIn("hostpci0", booted)
        self.assertEqual(booted["onboot"], "0")
        self.assertEqual(set(self.pve.guests), before)
        self.assertEqual(self.pve.guests[100]["status"], "running")

    def test_vms_take_turns_in_the_restore_test(self):
        jid = self.ok("POST", "jobs", **self.job(vmids=[100, 101, 110], test_storage="local-lvm"))["id"]
        seen = []
        for _ in range(3):
            r = self.wait(self.ok("POST", f"jobs/{jid}/run")["run"])
            self.assertEqual(r["status"], "ok", r["log"])
            seen += [i["vmid"] for i in r["items"] if i["kind"] == "test"]
        self.assertEqual(sorted(seen), [100, 101, 110])
        self.assertNotIn("mp0", self.pve.started["seen_at_start"])  # host folder of the container

    def test_restore_test_fails_when_the_guest_does_not_answer(self):
        self.pve.fail["agent"] = True
        before = set(self.pve.guests)
        r = self.run_job(vmids=[100], test_storage="local-lvm")
        self.assertEqual(r["status"], "failed")
        self.assertEqual(set(self.pve.guests), before)

    def test_restore_test_respects_space_and_memory(self):
        self.pve.mem_free = 1 * G
        self.assertIn("memory", self.run_job(vmids=[100], test_storage="local-lvm")["log"])
        self.pve.storages["local-lvm"]["used"] = 880 * G
        self.assertIn("free space", self.run_job(name="B", vmids=[100], test_storage="local-lvm")["log"])
        self.assertFalse(any(m == "POST" and p.endswith("/qemu") for m, p, _ in self.pve.calls))

    def test_clean_up_only_removes_marked_vms(self):
        run = engine.Run(db.run("INSERT INTO runs (kind,title,server_id,status,queued) VALUES ('test','t',?,'ok',0)", self.sid), self.sid)
        temp = {"node": "pve1", "type": "qemu", "vmid": 100, "marker": "lifeboat-x"}
        self.assertIn("not removed", engine.remove_test_vm(run, engine.PVE(engine.server(self.sid)), temp))
        self.assertIn(100, self.pve.guests)
        self.assertEqual(self.pve.guests[100]["status"], "running")

    def test_restore_never_overwrites(self):
        volid = self.pve.add_backup(101, "nas-backup")
        body = dict(server_id=self.sid, volid=volid, node="pve1", storage="local-lvm")
        self.assertEqual(self.req("POST", "points/restore", **body, new_id=101).status_code, 409)
        r = self.wait(self.ok("POST", "points/restore", **body, new_id=200, power_on=True)["run"])
        self.assertEqual(r["status"], "ok", r["log"])
        new = self.pve.guests[200]
        self.assertEqual(new["status"], "running")
        self.assertTrue(new["config"]["net0"].endswith("link_down=1") and new["config"]["net1"].endswith("link_down=1"))
        self.assertNotIn("link_down=0", new["config"]["net1"])
        # Original gone: back on its own ID, with its own MAC address and network.
        del self.pve.guests[101]
        r = self.wait(self.ok("POST", "points/restore", **body, new_id=101, disconnect=False)["run"])
        self.assertEqual(r["status"], "ok", r["log"])
        last = [q for m, p, q in self.pve.calls if m == "POST" and p.endswith("/qemu")][-1]
        self.assertNotIn("unique", last)
        self.assertNotIn("link_down=1", self.pve.guests[101]["config"]["net0"])

    def test_delete_only_accepts_listed_backups(self):
        volid = self.pve.add_backup(101, "nas-backup")
        self.assertEqual(self.req("POST", "points/delete", server_id=self.sid, volid="local-lvm:vm-100-disk-0").status_code, 404)
        self.pve.backups[volid]["protected"] = 1
        self.assertEqual(self.req("POST", "points/delete", server_id=self.sid, volid=volid).status_code, 409)
        del self.pve.backups[volid]["protected"]
        self.ok("POST", "points/delete", server_id=self.sid, volid=volid)
        self.assertEqual(self.pve.backups, {})

    def test_conflicting_jobs_are_refused(self):
        self.ok("POST", "jobs", **self.job())
        self.assertEqual(self.req("POST", "jobs", **self.job(name="B", keep={"last": 1})).status_code, 409)
        self.ok("POST", "jobs", **self.job(name="B"))
        self.nimbus.hosts[8] = ("pve2", Proxmox())
        self.ok("GET", "state?fresh=true")
        sid = 8
        r = self.req("POST", "jobs", **self.job(name="C", server_id=sid))
        self.assertIn("another host", r.json()["detail"])
        self.assertEqual(self.req("POST", "jobs", **self.job(name="D", keep={})).status_code, 422)

    def test_storage(self):
        self.ok("POST", "storages", server_id=self.sid, type="cifs", name="nas2", server="10.0.0.9", path="/backup/", username="u", password="p")
        self.assertEqual(self.pve.storages["nas2"]["share"], "backup")
        self.ok("POST", "storages", server_id=self.sid, type="dir", name="usb", path="/mnt/usb")
        self.assertEqual(self.pve.storages["usb"]["is_mountpoint"], "1")
        self.assertEqual(self.req("DELETE", f"storages/{self.sid}/local").status_code, 409)
        self.ok("DELETE", f"storages/{self.sid}/usb")

    def test_figures_and_file_check(self):
        G = 1024 ** 3
        self.connect_folder()
        jid = self.ok("POST", "jobs", **self.job(vmids=[101, 110], cloud_id=self.cid))["id"]
        go = lambda: self.wait(self.ok("POST", f"jobs/{jid}/run")["run"])
        r = go()
        self.assertEqual([(i["kind"], i["vmid"], i["status"]) for i in r["items"]],
                         [("backup", 101, "ok"), ("backup", 110, "ok"), ("check", 101, "ok"), ("check", 110, "ok")], r["log"])
        vm, ct = r["items"][0], r["items"][1]
        volid = vm["stats"].pop("volid")
        self.assertEqual(vm["stats"], {"read": 32 * G, "seconds": 64, "zero": int(26.36 * G), "size": 12 * G})
        self.assertEqual((vm["message"], ct["stats"]["read"]), ("Not in the backup: scsi1", 7853649920))
        state = self.ok("GET", "state?fresh=true")
        point = next(p for p in state["points"] if p["volid"] == volid)
        self.assertTrue(point["checked"] and not point["damaged"])
        self.assertEqual(next(x["size"] for x in state["runs"] if x["id"] == r["id"]), 24 * G)
        # One changed byte, and half a file.
        file = self.pve.dump / volid.split("/")[-1]
        good = file.read_bytes()
        check = lambda: self.wait(self.ok("POST", "points/check", server_id=7, volid=volid)["run"])
        for bad in (good[:90_000] + bytes([good[90_000] ^ 1]) + good[90_001:], good[:120_000], b""):
            file.write_bytes(bad)
            self.assertEqual(check()["items"][0]["status"], "failed")
        state = self.ok("GET", "state?fresh=true")
        self.assertTrue(next(p for p in state["points"] if p["volid"] == volid)["damaged"])
        self.assertEqual(next(v for v in state["vms"] if v["vmid"] == 101)["protection"], "none")
        file.write_bytes(good)
        self.assertEqual(check()["status"], "ok")
        file.unlink()  # not readable says nothing about the backup itself
        self.assertEqual(check()["status"], "warning")
        self.assertFalse(next(p for p in self.ok("GET", "state?fresh=true")["points"] if p["volid"] == volid)["damaged"])
        # Proxmox says it went well, but there is nothing.
        time.sleep(1.1)
        with mock.patch.object(engine.Run, "sleep", lambda *_: None), mock.patch.object(Proxmox, "log", lambda *_: "INFO: creating vzdump archive '/mnt/pve/nas-backup/dump/vzdump-qemu-1-x.vma.zst'"):
            r = go()
        self.assertEqual(r["status"], "failed")
        self.assertIn("is not on nas-backup", r["items"][0]["message"])

    def test_odd_size(self):
        G = 1024 ** 3
        jid = self.ok("POST", "jobs", **self.job(vmids=[101, 110]))["id"]
        def go(size, small=G // 10):
            self.pve.sizes = {101: size, 110: small}
            r = self.wait(self.ok("POST", f"jobs/{jid}/run")["run"])
            time.sleep(1.1)  # the file is named after the second
            return r
        self.assertEqual(go(12 * G)["status"], "ok")  # nothing to compare with
        self.assertEqual(go(17 * G, G // 2)["status"], "ok")  # normal growth, and a small container that doubles
        r = go(30 * G)
        self.assertEqual((r["status"], [i["status"] for i in r["items"]]), ("warning", ["warning", "ok"]))
        self.assertIn("Much larger than the backup before it: 30.0 GiB, was 17.0 GiB", r["items"][0]["message"])
        self.assertIn("Not in the backup: scsi1", r["items"][0]["message"])
        self.assertIn("WARNING  docker01 (101): Much larger", r["log"])
        self.assertIn("Much smaller", go(15 * G)["items"][0]["message"])
        self.assertEqual(go(15 * G)["status"], "ok")
        # Another compression is not comparable.
        db.run("UPDATE items SET stats=replace(stats,'.zst','.lzo')")
        self.assertEqual(go(40 * G)["status"], "ok")

    def test_progress(self):
        run = engine.Run(db.run("INSERT INTO runs (kind,title,server_id,status,queued) VALUES ('backup','x',7,'ok',1)"), 7)
        item = run.item("backup", 101, "web", "running")
        def shown(*lines, minutes=2):
            pve = mock.Mock(get=lambda *a, **k: [{"n": i, "t": t} for i, t in enumerate(lines)])
            engine.show_progress(run, pve, "pve1", "UPID", item, time.time() - minutes * 60)
            return db.row("SELECT message, stats FROM items WHERE id=?", item)
        shown("INFO: starting new backup job: vzdump 101", "INFO: backup is sparse: 1.0 GiB (93%) total zero data")
        self.assertEqual(shown("INFO: x")["message"], "")
        found = shown("INFO:   1% (330.0 MiB of 32.0 GiB) in 3s, read: 110.0 MiB/s, write: 9.0 MiB/s", "INFO:  25% (8.0 GiB of 32.0 GiB) in 2m, read: 64.0 MiB/s, write: 60.1 MiB/s", "INFO: something else")
        self.assertEqual((found["message"], found["stats"]), ("25% of 32.0 GiB, 64.0 MiB/s, about 6 min left", '{"percent": 25}'))
        self.assertEqual(shown("INFO: 100% (32.0 GiB of 32.0 GiB) in 8m, read: 1.0 GiB/s, write: 0 B/s")["message"], "100% of 32.0 GiB, 1.0 GiB/s")
        self.assertEqual(shown("Progress 27% (3.0 GiB of 12.0 GiB) in 1 m 15 s - 36.79 MiB/s")["message"], "27% of 12.0 GiB, 36.79 MiB/s, about 6 min left")
        self.assertEqual(shown("progress 16% (read 2061631488 bytes, duration 37 sec)")["message"], "16%")

    def test_incremental(self):
        add = dict(server_id=self.sid, type="pbs", name="pbs", server="10.0.0.8", path="main", namespace="pve1", username="lifeboat@pbs",
                   password="hush", fingerprint=":".join(["ab"] * 32))
        self.assertEqual(self.req("POST", "storages", **{**add, "fingerprint": "ab"}).status_code, 422)
        self.assertEqual(self.req("POST", "storages", **{**add, "username": "lifeboat"}).status_code, 422)
        self.ok("POST", "storages", **add)
        self.assertEqual((self.pve.storages["pbs"]["datastore"], self.pve.storages["pbs"]["namespace"]), ("main", "pve1"))
        self.connect_folder()
        cloud_id = self.ok("GET", "state")["clouds"][0]["id"]
        self.assertIn("second job", self.req("POST", "jobs", **self.job(storage="pbs", cloud_id=cloud_id)).json()["detail"])
        jid = self.ok("POST", "jobs", **self.job(storage="pbs", vmids=[100, 110], test_storage="local-lvm"))["id"]
        first = self.wait(self.ok("POST", f"jobs/{jid}/run")["run"])
        self.assertEqual((first["status"], first["items"][0]["message"]), ("ok", ""), first["log"])
        time.sleep(1.1)  # the volume is named after the second
        again = self.wait(self.ok("POST", f"jobs/{jid}/run")["run"])
        self.assertIn("59.41 GiB (99%)", again["items"][0]["message"])
        for b in self.pve.backups.values():
            b["verification"] = {"state": "failed" if b["vmid"] == 110 else "ok"}
        points = [p for p in self.ok("GET", "state?fresh=true")["points"] if p["storage"] == "pbs"]
        self.assertEqual({(p["vmid"], p["type"], p["incremental"], p["damaged"]) for p in points},
                         {(100, "qemu", True, False), (110, "lxc", True, True)})
        volid = next(p["volid"] for p in points if p["vmid"] == 100)
        r = self.wait(self.ok("POST", "points/restore", server_id=self.sid, volid=volid, node="pve1", storage="local-lvm", new_id=300)["run"])
        self.assertEqual(r["status"], "ok", r["log"])
        # Another host in the same namespace would mix up the backups of equal VM IDs.
        self.nimbus.hosts[8] = ("pve2", Proxmox())
        self.nimbus.hosts[8][1].storages["pbs"] = dict(self.pve.storages["pbs"])
        self.ok("GET", "state?fresh=true")
        self.assertIn("namespace", self.req("POST", "jobs", **self.job(name="B", server_id=8, storage="pbs")).json()["detail"])

    def test_own_disk(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(disk, "CONF", Path(folder)):
            body = dict(server_id=self.sid, name="own", server="10.0.0.20")
            self.assertIn("not shared yet", self.req("POST", "storages/own", **body).json()["detail"])
            disk.write("state.json", {"at": time.time(), "problem": "no disk"})
            self.assertIn("no disk", self.req("POST", "storages/own", **body).json()["detail"])
            disk.write("state.json", {"at": time.time() + 60, "shares": ["pve1-7"], "total": 9, "free": 5})
            self.nimbus.share_problem = "No way from Nimbus to 10.0.0.20 on port 445"
            self.assertIn("port 445", self.req("POST", "storages/own", **body).json()["detail"])
            self.assertEqual((disk.read("want.json")["shares"], "own" in self.pve.storages), ([], False))
            self.nimbus.share_problem = None
            self.ok("POST", "storages/own", **body)
            self.assertEqual(self.nimbus.shares["pve1"], "10.0.0.20")
            want = disk.read("want.json")
            self.assertEqual(want["shares"], ["pve1-7"])
            made = self.pve.storages["own"]
            self.assertEqual((made["type"], made["share"], made["server"], made["password"]), ("cifs", "pve1-7", "127.0.0.1", want["password"]))
            self.assertNotIn(want["password"], self.c.get("/api/state").text)
            self.assertEqual(self.req("POST", "storages/own", **{**body, "name": "again"}).status_code, 409)
            self.pve.add_backup(100, "own")
            state = self.ok("GET", "state?fresh=true")
            stored = next(s for s in state["servers"][0]["storages"] if s["storage"] == "own")
            self.assertEqual((stored["own"], stored["remote"], stored["cloud_access"]), (True, False, "disk/pve1-7"))
            self.assertFalse(next(v for v in state["vms"] if v["vmid"] == 100)["offhost"])  # it may be on that same host
            self.ok("DELETE", f"storages/{self.sid}/own")
            self.assertEqual((disk.read("want.json")["shares"], self.nimbus.shares["pve1"]), ([], ""))
            self.pve.fail["x"] = 1
            self.pve.storages["own"] = {"type": "dir", "content": "backup"}
            self.assertGreaterEqual(self.req("POST", "storages/own", **body).status_code, 400)  # the name is taken in Proxmox
            self.assertEqual(disk.read("want.json")["shares"], [])

    def test_unreachable_host_is_reported(self):
        self.nimbus.hosts[9] = ("off", None)
        state = self.ok("GET", "state?fresh=true")
        self.assertIn("cannot reach", next(s for s in state["servers"] if s["name"] == "off")["error"])
        self.assertEqual(len(state["vms"]), 4)

    def connect_folder(self):
        """A folder as cloud and a folder as NAS share, so that the real rclone runs without internet."""
        base = Path(tempfile.mkdtemp())
        self.pve.dump = base / "nas" / "dump"
        settings = json.dumps({"path": str(base / "cloud"), "where": "test"})
        self.cid = db.run("INSERT INTO clouds (name,type,settings,key) VALUES ('Offsite','folder',?,'a-key')", settings)
        db.run("INSERT INTO shares VALUES (7,'nas-backup','',?,'','','','')", str(base / "nas"))
        return base

    @unittest.skipUnless(shutil.which(cloud.RCLONE), "needs rclone")
    def test_cloud_copy_and_back(self):
        base = self.connect_folder()
        old = [self.pve.add_backup(100, "nas-backup", time.time() - d * 86400) for d in (3, 2, 1)]
        jid = self.ok("POST", "jobs", **self.job(vmids=[100], cloud_id=self.cid, cloud_keep=2))["id"]
        for _ in range(3):
            self.wait(self.ok("POST", f"jobs/{jid}/run")["run"])
            r = self.wait(db.row("SELECT MAX(id) id FROM runs WHERE kind='copy'")["id"])
            self.assertEqual(r["status"], "ok", r["log"])
            time.sleep(1)  # backup names have a resolution of one second
        state = self.ok("GET", "state")
        self.assertEqual([c["vmid"] for c in state["copies"]], [100, 100])
        self.assertTrue(next(v for v in state["vms"] if v["vmid"] == 100)["cloud"])
        self.assertNotIn("a-key", json.dumps(state))
        files = [f for f in (base / "cloud").rglob("*") if f.is_file()]
        self.assertEqual(len(files), 2)
        # Encrypted: the content is not that of the original.
        path = state["copies"][0]["path"]
        name = path.rsplit("/", 1)[1]
        original = (self.pve.dump / name).read_bytes()
        self.assertNotIn(original[:1000], files[0].read_bytes() + files[1].read_bytes())
        # The NAS lost it; get it back from the cloud.
        (self.pve.dump / name).unlink()
        half = self.pve.dump / f"{name}.0a1b2c3d.partial"
        half.write_bytes(b"x")
        r = self.wait(self.ok("POST", "clouds/fetch", cloud_id=self.cid, path=path, server_id=7, storage="nas-backup")["run"])
        self.assertEqual(r["status"], "ok", r["log"])
        self.assertEqual((self.pve.dump / name).read_bytes(), original)
        self.assertFalse(half.exists())
        self.assertEqual(self.pve.backups[f"nas-backup:backup/{name}"]["protected"], 1)
        self.assertEqual(self.req("DELETE", f"clouds/{self.cid}").status_code, 409)
        self.assertEqual(len(old), 3)

    @unittest.skipUnless(shutil.which(cloud.RCLONE), "needs rclone")
    def test_failed_copy_keeps_the_older_copies(self):
        base = self.connect_folder()
        jid = self.ok("POST", "jobs", **self.job(vmids=[100], cloud_id=self.cid, cloud_keep=1))["id"]
        self.wait(self.ok("POST", f"jobs/{jid}/run")["run"])
        self.wait(db.row("SELECT MAX(id) id FROM runs WHERE kind='copy'")["id"])
        self.pve.dump = None  # the next backup does not reach the share
        time.sleep(1)
        self.assertEqual(self.wait(self.ok("POST", f"jobs/{jid}/run")["run"])["status"], "warning")  # the check cannot read it there either
        self.assertEqual(self.wait(db.row("SELECT MAX(id) id FROM runs WHERE kind='copy'")["id"])["status"], "failed")
        self.assertEqual(len([f for f in (base / "cloud").rglob("*") if f.is_file()]), 1)

    def test_job_needs_access_for_the_cloud(self):
        cid = db.run("INSERT INTO clouds (name,type,settings,key) VALUES ('x','folder','{}','k')")
        self.assertIn("cloud access", self.req("POST", "jobs", **self.job(cloud_id=cid)).json()["detail"])

    def test_cloud_sign_in(self):
        for bad in ("http://a.sharepoint.com/sites/x", "https://evil.com/sites/x", "https://a.sharepoint.com.evil.com/sites/x"):
            r = self.req("POST", "clouds", name="M", type="microsoft", client_id="a", client_secret="b", tenant="t", site=bad)
            self.assertEqual(r.status_code, 400, bad)
        url = self.ok("POST", "clouds/google-url", name="G", type="google", client_id="a", client_secret="b")["url"]
        self.assertIn("drive.file", url)
        r = self.req("POST", "clouds", name="G", type="google", client_id="a", client_secret="b", address="http://localhost:53682/?state=wrong&code=1")
        self.assertIn("not the address", r.json()["detail"])

    def test_quick_backup_and_protection(self):
        r = self.wait(self.ok("POST", "vms/backup", server_id=7, vmid=101, storage="nas-backup", protect=True)["run"])
        self.assertEqual(r["status"], "ok", r["log"])
        call = next(q for m, p, q in self.pve.calls if p.endswith("/vzdump"))
        self.assertEqual((call["prune-backups"], call["protected"]), ("keep-all=1", "1"))
        volid = next(iter(self.pve.backups))
        self.ok("POST", "points/protect", server_id=7, volid=volid, on=False)
        self.assertEqual(self.pve.backups[volid]["protected"], 0)

    def test_retry_after_a_failure(self):
        self.pve.fail[("vzdump", 101)] = "locked"
        with mock.patch.object(engine.Run, "sleep", lambda *_: self.pve.fail.clear()):
            r = self.run_job(vmids=[100, 101])
        self.assertEqual((r["status"], [i["status"] for i in r["items"]]), ("ok", ["ok", "ok"]), r["log"])
        self.assertEqual(len([1 for m, p, q in self.pve.calls if p.endswith("/vzdump")]), 3)

    def test_mail(self):
        sent = []
        settings = dict(enabled=True, host="smtp.example.com", username="u", password="hush", sender="a@example.com", to="b@example.com", when="always")
        def after_run():
            self.run_job(vmids=[100], name=f"Nightly {time.time()}")
            time.sleep(0.3)
            return len(sent)
        with mock.patch.object(engine, "send_mail", lambda s, subject, body: sent.append((s["password"], subject, body))):
            self.assertEqual(after_run(), 0)  # no settings, no mail
            # Turned off: everything stays filled in, nothing goes out.
            self.ok("POST", "mail", **{**settings, "enabled": False, "host": " smtp.example.com "})
            shown = self.ok("GET", "state")["mail"]
            self.assertEqual({k: shown[k] for k in ("enabled", "host", "sender", "to", "has_password")},
                             {"enabled": False, "host": "smtp.example.com", "sender": "a@example.com", "to": "b@example.com", "has_password": True})
            self.assertNotIn("hush", self.c.get("/api/state").text)
            self.assertEqual(after_run(), 0)
            self.ok("POST", "mail", **{**settings, "password": ""})  # on, with the password of before; saving sends nothing
            self.assertEqual(sent, [])
            self.ok("POST", "mail/test", **{**settings, "password": ""})
            self.assertEqual(sent.pop()[:2], ("hush", "[Lifeboat] Test message"))
            for path in ("mail", "mail/test"):  # the password never goes to another server
                self.assertEqual(self.req("POST", path, **{**settings, "host": "other.example.com", "password": ""}).status_code, 422)
            self.assertEqual(self.req("POST", "mail", **{**settings, "to": ""}).status_code, 422)
            self.assertEqual(after_run(), 1)
            self.assertRegex(sent[-1][1], r"^\[Lifeboat\] Nightly .* successful$")
            self.assertIn("Backup of dc01: successful", sent[-1][2])
            self.ok("POST", "mail", **{**settings, "password": "", "when": "problems"})
            self.assertEqual(after_run(), 1)
        with mock.patch.object(engine, "send_mail", side_effect=OSError("no route")):  # settings that do not work yet are kept as well
            self.assertIn("no route", self.req("POST", "mail/test", **settings).json()["detail"])
            self.ok("POST", "mail", **settings)

    def test_proxmox_sends_no_mail(self):
        for known in (("auto", "legacy-sendmail", "notification-system", "none"), ("auto", "legacy-sendmail", "notification-system"), ()):
            self.pve.quiet = known
            self.assertEqual(self.run_job(vmids=[100], name=f"Job {len(known)}")["items"][0]["status"], "ok")
        self.assertEqual(self.pve.mailed, [False] * 3)

    # ----- single sign-on, against a pretend Keystone -----

    KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ISSUER = "https://keystone.example.com"

    def provider(self, url, data=None, headers=None):
        """Answers like Keystone; self.claims and self.signer are changed by the tests."""
        if url.endswith("/openid-configuration"):
            i = self.ISSUER
            return {"issuer": i, "authorization_endpoint": i + "/authorize", "token_endpoint": i + "/token", "jwks_uri": i + "/jwks",
                    "end_session_endpoint": i + "/logout"}
        if url.endswith("/jwks"):
            return {"keys": [{**json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(self.KEY.public_key())), "kid": "k1", "alg": "RS256"}]}
        self.token_request = (data, headers)
        return {"access_token": "a", "id_token": jwt.encode(self.claims, *self.signer, headers={"kid": "k1"})}

    def sso(self, **claims):
        """A whole sign-in. Returns where the browser ends."""
        settings = dict(provider="keystone", issuer=self.ISSUER, public_url="http://testserver", client_id="lifeboat",
                        client_secret="hush", group="admins", operator_group="operators", viewer_group="family")
        with mock.patch.object(sso, "http_json", self.provider):
            self.ok("POST", "login", password="test-password")
            self.ok("POST", "sso", **settings)
            self.assertNotIn("hush", self.c.get("/api/state").text)
            self.c.cookies.clear()
            to = self.c.get("/api/sso/start", follow_redirects=False).headers["location"]
            q = {k: v[0] for k, v in parse_qs(urlsplit(to).query).items()}
            self.assertEqual((q["redirect_uri"], q["code_challenge_method"]), ("http://testserver/api/sso/callback", "S256"))
            now = int(time.time())
            self.claims = {"iss": self.ISSUER, "aud": "lifeboat", "sub": "1", "iat": now, "exp": now + 60, "nonce": q["nonce"],
                           "name": "Thijs", "groups": ["admins"], **claims}
            self.signer = getattr(self, "signer", None) or (self.KEY, "RS256")
            self.state = q["state"]
            if getattr(self, "stolen", False):
                self.c.cookies.clear()
            r = self.c.get("/api/sso/callback", params={"state": q["state"], "code": "c"}, follow_redirects=False)
            return r.headers["location"]

    def test_sso(self):
        self.assertEqual(self.sso(), "/")
        self.assertEqual(self.ok("GET", "state")["user"], {"name": "Thijs", "sso": True, "role": "admin"})
        self.assertIn("code_verifier", self.token_request[0])
        with mock.patch.object(sso, "http_json", self.provider):
            again = self.c.get("/api/sso/callback", params={"state": self.state, "code": "c"}, follow_redirects=False)
            self.assertIn("error=", again.headers["location"])  # an answer works once
            self.assertTrue(self.ok("POST", "logout")["next"].startswith(self.ISSUER + "/logout?"))
        self.assertEqual(self.req("GET", "state").status_code, 401)
        self.ok("POST", "login", password="test-password")  # the password keeps working

    def test_roles(self):
        volid = self.pve.add_backup(101, "nas-backup")
        job = self.ok("POST", "jobs", **self.job(vmids=[100]))["id"]
        self.ok("POST", "webhook", url="https://hook.example.com/s3cret")
        point = dict(server_id=self.sid, volid=volid)
        reads = {("GET", "/api/state"), ("GET", "/api/runs/{run_id}"), ("POST", "/api/logout")}
        operates = {("POST", p) for p in ("/api/runs/{run_id}/stop", "/api/clouds/{cloud_id}/sync", "/api/clouds/fetch", "/api/jobs/{job_id}/run",
                    "/api/vms/backup", "/api/points/restore", "/api/points/test", "/api/points/check", "/api/points/protect")} | {("GET", "/api/servers/{server_id}/nextid")}
        public = {("POST", "/api/login"), ("GET", "/api/sso"), ("GET", "/api/sso/start"), ("GET", "/api/sso/callback"), ("GET", "/api/look"), ("GET", "/api/look/{name}")}
        every = {(m, r.path) for r in web.app.routes if r.path.startswith("/api/") for m in r.methods if m != "HEAD"} - public
        # Every endpoint, so that a new one is only open to others when it is listed here.
        for groups, role, may in ((["family"], "viewer", reads), (["family", "operators"], "operator", reads | operates)):
            self.assertEqual(self.sso(groups=groups), "/")
            state = self.ok("GET", "state")
            self.assertEqual((state["user"]["role"], state["webhook"], state["sso"]), (role, None, None))
            for method, path in every - may:
                r = self.c.request(method, re.sub(r"{\w+}", "999", path), json={})
                self.assertEqual((r.status_code, "Your role" in r.text), (403, True), (role, method, path))
            for method, path in operates & may:
                self.assertNotEqual(self.c.request(method, re.sub(r"{\w+}", "999", path), json={}).status_code, 403, (method, path))
        self.ok("POST", "points/protect", **point, on=True)
        self.assertEqual(self.req("POST", "points/protect", **point, on=False).status_code, 403)
        self.assertEqual(self.wait(self.ok("POST", f"jobs/{job}/run")["run"])["status"], "ok")
        for claims, role in (({"groups": [], "roles": ["viewer"]}, "viewer"), ({"groups": ["family"], "roles": ["viewer", "admin"]}, "admin"),
                             ({"groups": ["operators"], "roles": []}, "operator")):
            self.assertEqual(self.sso(**claims), "/")
            self.assertEqual(self.ok("GET", "state")["user"]["role"], role)
        for roles in (["reader"], "admin", None):
            self.assertIn("/?error=", self.sso(groups=[], roles=roles))
        self.assertEqual(self.sso(groups=["family", "admins"]), "/")
        self.ok("POST", "points/protect", **point, on=False)

    def test_icon_has_the_accent(self):
        self.ok("POST", "look", accent="#0a7a3f")
        self.assertIn('<link rel="icon" href="icon.svg?c=0a7a3f">', self.c.get("/").text)
        self.assertIn("#0a7a3f", self.c.get("/icon.svg").text)
        self.assertIn("#bf3989", self.c.get("/icon.svg?c=bf3989").text)  # a preview, not saved yet
        self.assertNotIn("script", self.c.get('/icon.svg?c="><script>').text)

    def test_house_style(self):
        png, svg = b"\x89PNG\r\n\x1a\n" + b"x" * 50, b'<svg xmlns="http://www.w3.org/2000/svg"/>'
        away = "https://elsewhere.example.com/x.png"
        bastion = {"/api/branding": json.dumps({"accent": "#57990d", "logoUrl": "/logo", "backgroundUrl": "https://b.example.com/photo"}).encode(),
                   "/logo": svg, "/photo": png}
        nimbus = {"/api/settings/public": json.dumps({"org_name": "HQ", "logo_base64": "data:image/png;base64," + base64.b64encode(png).decode()}).encode()}
        asked = []

        def serve(pages):
            def download(url, limit):
                asked.append(url)
                return pages.get(urlsplit(url).path)
            return mock.patch.object(look, "download", download)
        with serve(bastion):
            style = self.ok("POST", "look/copy", url="https://b.example.com/?choose")
        self.assertEqual(style["accent"], "#57990d")
        self.c.cookies.clear()  # the sign-in page shows it, so nobody has to be signed in
        self.assertEqual((self.c.get(style["logo"]).content, self.c.get(style["photo"]).headers["content-type"]), (svg, "image/png"))
        page = self.c.get("/").text
        self.assertIn("--primary:#57990d", page)
        self.assertEqual(page.count(f"?v={web.ASSETS}"), 3)  # the icon has its colour there instead
        self.assertIn("#57990d", self.c.get("/icon.svg").text)
        self.ok("POST", "login", password="test-password")
        bastion["/api/branding"] = json.dumps({"accent": "red;}", "logoUrl": away, "backgroundUrl": ""}).encode()
        asked.clear()
        with serve(bastion):
            self.assertEqual(self.ok("POST", "look/copy", url="https://b.example.com"), {**look.PLAIN, "logo": None, "icon": None, "photo": None})
        self.assertNotIn(away, asked)
        with serve(nimbus):
            self.assertTrue(self.ok("POST", "look/copy", url="https://n.example.com")["logo"])
        with serve({}):
            self.assertIn("no Bastion", self.req("POST", "look/copy", url="https://x.example.com").json()["detail"])
        bad = "data:image/png;base64," + base64.b64encode(b"<html>").decode()
        self.assertEqual(self.req("POST", "look", accent="#112233", logo=bad).status_code, 400)
        self.assertEqual(self.req("POST", "look", accent="red").status_code, 400)
        self.assertTrue(self.ok("POST", "look", accent="#112233")["logo"])  # not sent means unchanged
        self.assertIsNone(self.ok("POST", "look", accent="#112233", logo="")["logo"])
        self.assertEqual(self.ok("POST", "look", title="Backups", claim="<b>", page="#f7f6f2")["accent"], "#112233")
        page = self.c.get("/").text
        self.assertIn("--bg:#f7f6f2", page)
        self.assertNotIn("<b>", page)
        self.assertEqual(self.req("POST", "look", page="x}").status_code, 400)
        self.assertEqual(self.ok("POST", "look", page="", title="")["title"], "")
        ico = "data:image/x-icon;base64," + base64.b64encode(b"\0\0\1\0rest").decode()
        self.assertTrue(self.ok("POST", "look", icon=ico)["icon"])
        self.assertEqual(self.req("POST", "look", photo=ico).status_code, 400)

    def test_sso_refuses(self):
        other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        now = int(time.time())
        for claims, signer in (({"groups": ["friends"]}, None), ({"groups": None}, None), ({"aud": "other-app"}, None),
                               ({"iss": "https://evil.example.com"}, None), ({"nonce": "x"}, None), ({"exp": now - 90}, None),
                               ({}, (other, "RS256")), ({}, ("hush" * 10, "HS256")), ({}, (None, "none"))):
            self.signer = signer
            self.assertIn("/?error=", self.sso(**claims), (claims, signer))
            self.assertEqual(self.req("GET", "state").status_code, 401)

    def test_sso_answer_in_another_browser(self):
        self.stolen = True
        self.assertIn("another%20browser", self.sso())

    def test_sso_secret_stays_with_its_provider(self):
        self.sso()
        with mock.patch.object(sso, "http_json", self.provider):
            r = self.req("POST", "sso", provider="keystone", issuer="https://evil.example.com", public_url="http://testserver", client_id="lifeboat", group="admins")
            self.assertEqual(r.status_code, 422)
            self.assertTrue(self.c.get("/api/sso").json()["direct"])
            self.ok("POST", "sso", provider="keystone", enabled=False, issuer=self.ISSUER, client_id="lifeboat", group="new-group")
        self.assertEqual(self.c.get("/api/sso").json(), {"name": None, "direct": False})
        kept = self.ok("GET", "state")["sso"]  # turned off, but not forgotten
        self.assertEqual((kept["enabled"], kept["client_id"], kept["group"], kept["has_secret"]), (False, "lifeboat", "new-group", True))

    def test_schedule_and_daylight_saving(self):
        ts = lambda *a: datetime(*a, tzinfo=engine.TZ).timestamp()  # noqa: E731
        self.assertEqual(engine.next_run([3], "01:30", ts(2026, 12, 24, 1, 0)), ts(2026, 12, 24, 1, 30))
        self.assertEqual(engine.next_run([3], "01:30", ts(2026, 12, 24, 1, 30)), ts(2026, 12, 31, 1, 30))
        self.assertEqual(engine.next_run(list(range(7)), "04:00", ts(2027, 3, 27, 5, 0)), ts(2027, 3, 28, 4, 0))

    def test_restart_closes_interrupted_runs(self):
        run = db.run("INSERT INTO runs (kind,title,server_id,status,queued) VALUES ('backup','x',?,'running',0)", self.sid)
        engine.begin()
        self.assertEqual(self.ok("GET", f"runs/{run}")["status"], "failed")


if __name__ == "__main__":
    unittest.main()
