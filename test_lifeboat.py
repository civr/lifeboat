"""Run with: python -m unittest test_lifeboat"""
import json
import os
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path

TMP = Path(tempfile.mkdtemp())
os.environ.update(LIFEBOAT_DATA=str(TMP / "data"), LIFEBOAT_POLL="0.02", LIFEBOAT_AGENT_LIMIT="1", TZ="Europe/Amsterdam")

from fastapi.testclient import TestClient  # noqa: E402

import app as web  # noqa: E402
import db  # noqa: E402
import engine  # noqa: E402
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
        for t in ("items", "runs", "jobs", "servers"):
            db.run(f"DELETE FROM {t}")
        engine.forget_cache()
        web.failures.clear()
        db.run("DELETE FROM settings WHERE key LIKE 'nimbus%'")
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

    def test_unreachable_host_is_reported(self):
        self.nimbus.hosts[9] = ("off", None)
        state = self.ok("GET", "state?fresh=true")
        self.assertIn("cannot reach", next(s for s in state["servers"] if s["name"] == "off")["error"])
        self.assertEqual(len(state["vms"]), 4)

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
