"""Browser smoke test: every tab opens and the page logs no JavaScript error. Skipped without Playwright."""
import os
import tempfile
import threading
import unittest

try:
    from playwright.sync_api import sync_playwright
except ImportError:          # optional: pip install playwright && playwright install chromium
    sync_playwright = None

from labdash.app import create_app


@unittest.skipIf(sync_playwright is None, "playwright is not installed")
class UiSmokeTests(unittest.TestCase):
    def test_every_tab_opens_without_errors(self):
        from werkzeug.serving import make_server
        d = tempfile.mkdtemp()
        app = create_app({"proxmox": {"host": "127.0.0.1", "port": 1, "token_id": "a@pve!b", "token_secret": "x",
                                      "timeout": 1},
                          "apps_store": os.path.join(d, "a.json"), "alert_settings_file": os.path.join(d, "s.json"),
                          "schedules_file": os.path.join(d, "r.json")}, history_path=":memory:")
        server = make_server("127.0.0.1", 0, app, threaded=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        errors = []
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch()
                page = browser.new_page()
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.goto(f"http://127.0.0.1:{server.server_port}/")
                for tab in ("home", "server", "media", "backups", "control", "alerts", "outside"):
                    page.click(f'.tab[data-tab="{tab}"]')
                    self.assertEqual(page.get_attribute(f'.tab[data-tab="{tab}"]', "aria-selected"), "true")
                    # shown = not display:none (an empty pane has no height, so is_visible() would say no)
                    self.assertTrue(page.eval_on_selector(f"#pane-{tab}", "e => getComputedStyle(e).display !== 'none'"), tab)
                    for other in ("home", "server", "media", "backups", "control", "alerts", "outside"):
                        if other != tab:
                            self.assertFalse(page.eval_on_selector(f"#pane-{other}", "e => getComputedStyle(e).display !== 'none'"), other)
                # overflow menu opens and closes, the add-site dialog opens in a real <dialog>
                page.click("#moreBtn")
                self.assertTrue(page.is_visible("#moreMenu"))
                page.keyboard.press("Escape")
                self.assertFalse(page.is_visible("#moreMenu"))
                page.click('.tab[data-tab="server"]')
                page.click("#addSite")
                self.assertTrue(page.eval_on_selector("#dlg", "d => d.open"))
                page.click("#dlgCancel")
                self.assertFalse(page.eval_on_selector("#dlg", "d => d.open"))
                browser.close()
        finally:
            server.shutdown()
        self.assertEqual(errors, [])
