import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace

from labdash.alerts import Alerts
from labdash.alertsettings import AlertSettings
from labdash.monitoring import _safe_updates, load_facts

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def make():
    sent = []
    n = SimpleNamespace(send=lambda title, text="", *a, **k: sent.append((title, text)), enabled=True, notify_start=False)
    a = Alerts(n, {}, None, AlertSettings(None))
    return a, sent


def res(ts, status="ok", name="docker", packages=5, reason=""):
    return {"ts": ts, "ct": "107", "name": name, "status": status, "packages": packages, "reason": reason}


class ParseTests(unittest.TestCase):
    def test_cleaning(self):
        got = _safe_updates([res(5), {"x": 1}, res(6, "weird"), "junk", res(7, "rolled_back")] + [res(100 + i) for i in range(20)])
        self.assertEqual(len(got), 10)
        self.assertEqual({r["status"] for r in got}, {"ok"})
        self.assertEqual(_safe_updates(None), [])

    def test_in_facts(self):
        d = tempfile.mkdtemp()
        p = os.path.join(d, "facts.json")
        json.dump({"ts": 1, "safe_updates": [res(5, "rolled_back", reason="x")]}, open(p, "w"))
        self.assertEqual(load_facts(p)["safe_updates"][0]["status"], "rolled_back")
        self.assertEqual(load_facts(None)["safe_updates"], [])


class AlertTests(unittest.TestCase):
    def test_baseline_then_each_result_once(self):
        a, sent = make()
        a.evaluate_safe_updates([res(100)])
        self.assertEqual(sent, [])
        a.evaluate_safe_updates([res(100), res(200, "rolled_back", reason="url does not answer")])
        self.assertEqual([t for t, _ in sent], ["Update of docker rolled back"])
        a.evaluate_safe_updates([res(100), res(200, "rolled_back")])
        self.assertEqual(len(sent), 1)
        a.evaluate_safe_updates([res(300), ])
        self.assertEqual(sent[-1][0], "Updated docker: 5 packages")

    def test_failures(self):
        a, sent = make()
        a.evaluate_safe_updates([])
        a.evaluate_safe_updates([res(1, "rollback_failed", reason="disk in /x"), res(2, "failed", reason="no space")])
        self.assertEqual([t for t, _ in sent], ["Update of docker failed and the rollback failed too", "Update of docker skipped"])


@unittest.skipIf(sys.platform == "win32", "needs bash")
class ScriptTests(unittest.TestCase):
    def test_usage_and_missing_config(self):
        sh = os.path.join(ROOT, "install", "labdash-safe-update.sh")
        r = subprocess.run(["bash", sh, "--bogus"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)

    def _containers_back(self, running_after, start_works):
        """Run containers_back() from the script with a fake pct: 'docker ps' lists a file, 'docker start' (maybe) adds to it."""
        sh = open(os.path.join(ROOT, "install", "labdash-safe-update.sh"), encoding="utf-8").read().replace("\r\n", "\n")
        funcs = re.search(r"^containers\(\).*?^healthy\(\)", sh, re.S | re.M).group(0).rsplit("healthy()", 1)[0]
        d = tempfile.mkdtemp()
        ps = os.path.join(d, "ps").replace("\\", "/")
        open(ps, "w", newline="\n").write("\n".join(running_after) + ("\n" if running_after else ""))
        script = f"""
sleep() {{ :; }}
pct() {{
    case "$*" in
        *"docker start"*) {'for n in ${@:6}; do echo "$n" >> ' + ps + '; done' if start_works else ':'} ;;
        *) sort {ps} ;;
    esac
}}
{funcs}
CBEFORE=$'db\\nproxy\\nweb'
NOTE=""
REASON=""
containers_back 107; rc=$?
echo "rc=$rc"; echo "note=$NOTE"; echo "reason=$REASON"
"""
        r = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
        return r.stdout

    def test_containers_all_back(self):
        out = self._containers_back(["web", "db", "proxy"], True)
        self.assertIn("rc=0", out)
        self.assertIn("note=\n", out)

    def test_containers_missing_are_started_once(self):
        out = self._containers_back(["web"], True)
        self.assertIn("rc=0", out)
        self.assertIn("started again: db proxy", out)

    def test_containers_that_stay_down_fail_the_check(self):
        out = self._containers_back(["web"], False)
        self.assertIn("rc=1", out)
        self.assertIn("docker containers not running: db proxy", out)

    def test_no_docker_means_nothing_to_check(self):
        sh = open(os.path.join(ROOT, "install", "labdash-safe-update.sh"), encoding="utf-8").read()
        self.assertIn("containers_back", sh)
        self.assertIn('[ -n "$CBEFORE" ] || return 0', sh.replace("\r\n", "\n"))

    def test_facts_script_hands_over_the_log(self):
        s = open(os.path.join(ROOT, "install", "pve-host-facts.sh"), encoding="utf-8").read()
        self.assertTrue(re.search(r'safe-update\.jsonl', s) and '"safe_updates": [%s]' in s)


if __name__ == "__main__":
    unittest.main()
