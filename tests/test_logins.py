import os
import tempfile
import unittest

from werkzeug.security import generate_password_hash

from labdash.app import create_app
from labdash.history import History


class HistoryLoginTests(unittest.TestCase):
    def test_first_success_per_address_is_new(self):
        h = History(path=":memory:")
        self.assertFalse(h.add_login(False, "x", "1.1.1.1", "ua", "form"))     # failures are never "new"
        self.assertTrue(h.add_login(True, "admin", "1.1.1.1", "ua", "form"))
        self.assertFalse(h.add_login(True, "admin", "1.1.1.1", "ua", "form"))
        self.assertTrue(h.add_login(True, "admin", "2.2.2.2", "ua", "form"))
        rows = h.logins()
        self.assertEqual([r["ip"] for r in rows], ["2.2.2.2", "1.1.1.1", "1.1.1.1", "1.1.1.1"])
        self.assertEqual(rows[-1]["ok"], 0)


class LoginFlowTests(unittest.TestCase):
    def app(self):
        d = tempfile.mkdtemp()
        j = lambda n: os.path.join(d, n)
        cfg = {"apps_store": j("a.json"), "alert_settings_file": j("s.json"), "schedules_file": j("r.json"),
               "reminders_file": j("rem.json"), "sites_extra_file": j("x.json"), "ui_config_file": j("ui.yaml"),
               "auth": {"username": "admin", "password_hash": generate_password_hash("adm"), "session_secret": "k",
                        "session_epoch_file": j("epoch")}}
        return create_app(cfg, history_path=":memory:")

    def sign_in(self, c, password="adm"):
        return c.post("/login", data={"username": "admin", "password": password}, environ_overrides={"REMOTE_ADDR": "9.9.9.9"})

    def test_logins_are_listed_and_failures_too(self):
        c = self.app().test_client()
        self.assertEqual(self.sign_in(c, "wrong").status_code, 401)
        self.assertEqual(self.sign_in(c).status_code, 302)
        r = c.get("/api/logins").get_json()
        self.assertTrue(r["auth"])
        self.assertEqual([(x["ok"], x["who"], x["ip"]) for x in r["logins"]], [(1, "admin", "9.9.9.9"), (0, "admin", "9.9.9.9")])

    def test_sign_out_everywhere_ends_every_session(self):
        app = self.app()
        a, b = app.test_client(), app.test_client()
        self.sign_in(a)
        self.sign_in(b)
        self.assertEqual(a.get("/api/logins").status_code, 200)
        self.assertEqual(b.get("/api/logins").status_code, 200)
        r = a.post("/api/sessions/revoke", json={}, headers={"X-Labdash": "1"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(a.get("/api/logins").status_code, 401)
        self.assertEqual(b.get("/api/logins").status_code, 401)
        self.sign_in(a)                                           # signing in again works
        self.assertEqual(a.get("/api/logins").status_code, 200)

    def test_revoke_needs_the_csrf_header(self):
        app = self.app()
        c = app.test_client()
        self.sign_in(c)
        self.assertEqual(c.post("/api/sessions/revoke", json={}).status_code, 400)
        self.assertEqual(c.get("/api/logins").status_code, 200)

    def test_epoch_is_stored_in_a_file_so_it_survives_a_restart(self):
        cfg_dir = tempfile.mkdtemp()
        j = lambda n: os.path.join(cfg_dir, n)
        cfg = {"apps_store": j("a.json"), "alert_settings_file": j("s.json"), "schedules_file": j("r.json"),
               "reminders_file": j("rem.json"), "sites_extra_file": j("x.json"),
               "auth": {"username": "admin", "password_hash": generate_password_hash("adm"), "session_secret": "k",
                        "session_epoch_file": j("epoch")}}
        old = create_app(cfg, history_path=":memory:").test_client()
        self.sign_in(old)
        keep = create_app(cfg, history_path=":memory:").test_client()   # a second start before the revoke
        keep.set_cookie("labdash_session", old.get_cookie("labdash_session").value)
        self.assertEqual(keep.get("/api/logins").status_code, 200)
        old.post("/api/sessions/revoke", json={}, headers={"X-Labdash": "1"})
        restarted = create_app(cfg, history_path=":memory:").test_client()   # a new process reads the epoch file
        restarted.set_cookie("labdash_session", keep.get_cookie("labdash_session").value)
        self.assertEqual(restarted.get("/api/logins").status_code, 401)


class NoAuthTests(unittest.TestCase):
    def test_without_login_revoking_is_refused(self):
        d = tempfile.mkdtemp()
        cfg = {"apps_store": os.path.join(d, "a.json"), "alert_settings_file": os.path.join(d, "s.json"),
               "schedules_file": os.path.join(d, "r.json"), "reminders_file": os.path.join(d, "rem.json"),
               "sites_extra_file": os.path.join(d, "x.json")}
        c = create_app(cfg, history_path=":memory:").test_client()
        self.assertEqual(c.post("/api/sessions/revoke", json={}, headers={"X-Labdash": "1"}).status_code, 403)
        self.assertFalse(c.get("/api/logins").get_json()["auth"])


if __name__ == "__main__":
    unittest.main()
