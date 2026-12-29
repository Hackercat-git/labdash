"""Cron runs with PATH=/usr/bin:/bin, so host scripts that call Proxmox tools must extend PATH themselves."""
import re
import unittest
from pathlib import Path

INSTALL = Path(__file__).resolve().parent.parent / "install"
TOOLS = re.compile(r"(^|[|(;&!]\s*|\$\()\s*(pct|qm|pvesm|pvesh)\s", re.M)


class CronPathTests(unittest.TestCase):
    def test_host_scripts_set_path(self):
        missing = []
        for p in sorted(INSTALL.glob("*.sh")):
            text = p.read_text(encoding="utf-8")
            if p.name != "create-lxc.sh" and TOOLS.search(text) and not re.search(r"^export PATH=.*/usr/sbin", text, re.M):
                missing.append(p.name)
        self.assertEqual(missing, [])
