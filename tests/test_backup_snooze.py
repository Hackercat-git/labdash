import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from types import SimpleNamespace

from labdash import runbooks, snooze
from labdash.alerts import Alerts
from labdash.alertsettings import AlertSettings
from labdash.app import create_app

ROOT = os.path.join(os.path.dirname(__file__), "..")


class SnoozeTokenTests(unittest.TestCase):
    def test_round_trip(self):
        t = snooze.make("s3cret", ["app:Media|Jellyfin", "guest:102"], 240, now=1000)
        self.assertEqual(snooze.check("s3cret", t, now=1001), (["app:Media|Jellyfin", "guest:102"], 240))

    def test_expiry_wrong_secret_and_tampering(self):
        t = snooze.make("s3cret", ["site:x"], 60, now=1000)
        self.assertIsNone(snooze.check("s3cret", t, now=1000 + 86401))
        self.assertIsNone(snooze.check("other", t, now=1001))
        payload, sig = t.rsplit(".", 1)
        self.assertIsNone(snooze.check("s3cret", payload[:-2] + "AA." + sig, now=1001))
        for junk in ("", "abc", "a.b", None):
            self.assertIsNone(snooze.check("s3cret", junk))


class RunbookTests(unittest.TestCase):
    def test_defaults_and_custom_first(self):
        self.assertIn("restart", runbooks.lookup("App down: Jellyfin").lower())
        self.assertIsNone(runbooks.lookup("Something unrelated"))
        self.assertEqual(runbooks.lookup("App down: x", [{"match": "app down", "text": "call Alex"}]), "call Alex")


def make(cfg=None):
    sent = []
    events = []
    notifier = SimpleNamespace(send=lambda title, text, *a, **k: sent.append((title, text)), enabled=True, notify_start=False)
    history = SimpleNamespace(add_event=lambda t, text="", level="info": events.append((t, text)))
    a = Alerts(notifier, cfg or {}, history, AlertSettings(None))
    return a, sent, events


class SendTests(unittest.TestCase):
    def test_hint_and_snooze_link(self):
        a, sent, events = make({"runbooks": [{"match": "special", "text": "do the special thing"}]})
        a.snooze_url, a.snooze_secret = "https://dash.lan/", "k"
        a.send("App down: Jellyfin", "502", "bad", keys=("app:Media|Jellyfin",))
        text = sent[0][1]
        self.assertIn("What now:", text)
        self.assertIn("Snooze 4 h: https://dash.lan/snooze?t=", text)
        self.assertNotIn("snooze?t=", events[0][1])            # the signed link is not stored in the timeline
        self.assertIn("What now:", events[0][1])

    def test_no_link_for_info_or_without_keys(self):
        a, sent, _ = make()
        a.snooze_url, a.snooze_secret = "https://dash.lan", "k"
        a.send("Update available: x", "", "info", keys=("upd:x",))
        a.send("Backup failed: x", "", "bad")
        self.assertTrue(all("snooze" not in s[1] for s in sent))

    def test_custom_rule(self):
        a, sent, _ = make({"runbooks": [{"match": "special", "text": "do the special thing"}]})
        a.send("Something special", "", "warn")
        self.assertIn("do the special thing", sent[0][1])


class SnoozeRouteTests(unittest.TestCase):
    def client(self, public=True):
        d = tempfile.mkdtemp()
        j = lambda n: os.path.join(d, n)
        cfg = {"apps_store": j("a.json"), "alert_settings_file": j("s.json"), "schedules_file": j("r.json"),
               "reminders_file": j("rem.json"), "sites_extra_file": j("x.json")}
        if public:
            cfg["public_url"] = "https://dash.lan"
        app = create_app(cfg, history_path=":memory:")
        return app, app.test_client()

    def test_confirm_then_mute(self):
        app, c = self.client()
        lab = app.labdash
        token = snooze.make(lab.alerts.snooze_secret, ["guest:102"], 120)
        page = c.get("/snooze?t=" + token)
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"Snooze this alert?", page.data)
        self.assertFalse(lab.settings.muted(("guest:102",)))              # opening the link changes nothing
        done = c.post("/snooze", data={"t": token})
        self.assertIn(b"Snoozed", done.data)
        self.assertTrue(lab.settings.muted(("guest:102",)))
        self.assertEqual(c.get("/snooze?t=bad").status_code, 400)
        self.assertEqual(c.post("/snooze", data={"t": "bad"}).status_code, 400)

    def test_disabled_without_public_url(self):
        _, c = self.client(public=False)
        self.assertEqual(c.get("/snooze?t=x").status_code, 400)


@unittest.skipIf(os.name == "nt" or shutil.which("openssl") is None, "needs Linux tools")
class BackupScriptTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.bin = os.path.join(self.d, "bin")
        os.mkdir(self.bin)
        src = os.path.join(self.d, "src", "etc", "labdash")
        os.makedirs(src)
        with open(os.path.join(src, "config.yaml"), "w") as f:
            f.write("proxmox: {}\n")
        self.log = os.path.join(self.d, "ping.log")
        self.write("pct", f'#!/bin/bash\n[ -n "$FAKE_PCT_FAIL" ] && exit 1\nexec tar -C {self.d}/src -czf - etc\n')
        self.write("fakeping", f'#!/bin/bash\necho "$@" >> {self.log}\n')
        with open(os.path.join(self.d, "key"), "w") as f:
            f.write("a-long-test-key\n")
        self.env = {**os.environ, "PATH": self.bin + os.pathsep + os.environ["PATH"], "BACKUP_DEST": os.path.join(self.d, "dest"),
                    "BACKUP_KEY": os.path.join(self.d, "key"), "BACKUP_PING": os.path.join(self.bin, "fakeping"), "BACKUP_KEEP": "2"}

    def write(self, name, body):
        p = os.path.join(self.bin, name)
        with open(p, "w") as f:
            f.write(body)
        os.chmod(p, os.stat(p).st_mode | stat.S_IEXEC)

    def run_script(self, **extra):
        return subprocess.run(["bash", os.path.join(ROOT, "install", "labdash-backup.sh")], env={**self.env, **extra},
                              capture_output=True, text=True, timeout=60)

    def files(self):
        dest = os.path.join(self.d, "dest")
        return sorted(os.listdir(dest)) if os.path.isdir(dest) else []

    def test_writes_a_readable_encrypted_archive_and_reports(self):
        r = self.run_script()
        self.assertEqual(r.returncode, 0, r.stderr)
        files = self.files()
        self.assertEqual(len(files), 1)
        dec = subprocess.run(f'openssl enc -d -aes-256-cbc -pbkdf2 -pass file:{self.d}/key -in {self.d}/dest/{files[0]} | tar tz',
                             shell=True, capture_output=True, text=True)
        self.assertIn("etc/labdash/config.yaml", dec.stdout)
        self.assertEqual(open(self.log).read().strip(), "labdash-backup")

    def test_failure_leaves_no_file_and_pings_fail(self):
        r = self.run_script(FAKE_PCT_FAIL="1")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(self.files(), [])
        self.assertIn("labdash-backup fail", open(self.log).read())

    def test_missing_key(self):
        os.remove(os.path.join(self.d, "key"))
        self.assertEqual(self.run_script().returncode, 1)

    def test_prunes_old_copies(self):
        dest = os.path.join(self.d, "dest")
        os.makedirs(dest)
        for i in range(4):
            p = os.path.join(dest, f"labdash-2020010{i}-0000.tar.gz.enc")
            open(p, "w").close()
            os.utime(p, (1000 + i, 1000 + i))
        self.assertEqual(self.run_script().returncode, 0)
        self.assertEqual(len(self.files()), 2)


if __name__ == "__main__":
    unittest.main()
