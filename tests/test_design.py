"""Design refresh: header menu, dialogs, health line, sections and the status page wall mode are present and wired."""
import os
import shutil
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def read(*parts):
    with open(os.path.join(HERE, "labdash", *parts), encoding="utf-8") as f:
        return f.read()


class MarkupTests(unittest.TestCase):
    def client(self):
        from labdash.app import create_app
        d = tempfile.mkdtemp()
        app = create_app({"apps_store": os.path.join(d, "a.json"), "alert_settings_file": os.path.join(d, "s.json"),
                          "schedules_file": os.path.join(d, "r.json"), "reminders_file": os.path.join(d, "rem.json"),
                          "sites_extra_file": os.path.join(d, "x.json")}, history_path=":memory:")
        return app.test_client()

    def test_index_has_the_new_building_blocks(self):
        html = self.client().get("/").get_data(as_text=True)
        for needle in ('id="moreBtn"', 'id="moreMenu"', 'id="dlg"', 'id="health"', 'id="skel"', 'id="accents"', 'id="maintBtn"',
                       'id="theme"', 'id="findBtn"'):
            self.assertIn(needle, html, needle)

    def test_every_menu_item_that_the_old_header_had_still_exists(self):
        html = self.client().get("/").get_data(as_text=True)
        for needle in ("/api/export.md", "/api/export.json", 'id="wallBtn"', 'id="qrBtn"', 'id="pushBtn"', 'id="logout"', 'href="/status"'):
            self.assertIn(needle, html, needle)

    def test_theme_script_supports_auto_and_accent(self):
        html = self.client().get("/").get_data(as_text=True)
        self.assertIn('getItem("theme")||"auto"', html)
        self.assertIn('getItem("accent")', html)

    def test_status_page_has_wall_mode_clock_and_theme(self):
        html = self.client().get("/status").get_data(as_text=True)
        for needle in ("WALL", 'id="clock"', "brightness(.55)", 'data-theme="contrast"', "class=\"compact\""):
            self.assertIn(needle, html, needle)


class ScriptTests(unittest.TestCase):
    def test_no_browser_prompt_dialogs_for_the_new_flows(self):
        js = read("static", "labdash.js")
        tail = js[js.index("design refresh (v2.8)"):]
        self.assertNotIn("prompt(", tail)
        self.assertNotIn("confirm(", tail)

    def test_ask_resolves_through_the_dialog_helper(self):
        js = read("static", "labdash.js")
        for name in ("function ask(", "function item(", "function renderHealth(", "function initSections(", "function updateSections("):
            self.assertIn(name, js, name)

    def test_status_is_never_shown_by_colour_alone(self):
        css = read("static", "labdash.css")
        self.assertIn("clip-path:polygon", css)                    # warning = triangle
        self.assertRegex(css, r"\.dot:not\(\.ok\):not\(\.warn\):not\(\.off\)")   # problem = diamond
        self.assertIn("clip-path", read("templates", "status.html"))

    def test_dialog_closes_with_cancel_and_enter_does_not_hit_cancel(self):
        html = read("templates", "index.html")
        self.assertRegex(html, r'<button type="button" class="btn" id="dlgCancel">')   # cancel must not be the default submit
        self.assertRegex(html, r'<button type="submit" value="ok"')

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_script_parses(self):
        r = subprocess.run(["node", "--check", os.path.join(HERE, "labdash", "static", "labdash.js")], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()
