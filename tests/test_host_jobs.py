import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

INSTALL = Path(__file__).resolve().parent.parent / "install"
def run(script, env):
    return subprocess.run(["sh", str(INSTALL / script)], env={**os.environ, **env}, capture_output=True, text=True, timeout=30)


@unittest.skipIf(sys.platform == "win32" or not shutil.which("sh"), "needs a POSIX shell")
class HostJobTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.tmp = Path(d.name)

    def test_mc_backup_keeps_newest_and_skips_unchanged(self):
        tmp_path = self.tmp
        (tmp_path / "mc" / "world").mkdir(parents=True)
        (tmp_path / "mc" / "world" / "level.dat").write_text("x")
        out = tmp_path / "out"
        env = {"MC_DIR": str(tmp_path / "mc"), "MC_BACKUP_DIR": str(out), "MC_FIFO": str(tmp_path / "none"),
               "MC_FLUSH_WAIT": "0", "MC_KEEP": "2"}
        assert run("labdash-mc-backup.sh", env).returncode == 0
        assert run("labdash-mc-backup.sh", env).returncode == 0
        assert len(list(out.iterdir())) == 1


    def test_ports_reports_only_new_ones(self):
        tmp_path = self.tmp
        (tmp_path / "pct").write_text('#!/bin/sh\n[ "$1" = list ] && { echo H; echo "100 running x"; exit; }\ncat "$PORTS_FAKE"\n')
        (tmp_path / "ping").write_text('#!/bin/sh\necho "$@" >> "$PINGS"\n')
        for f in ("pct", "ping"):
            (tmp_path / f).chmod(0o755)
        fake = tmp_path / "ss"
        fake.write_text("LISTEN 0 1 0.0.0.0:22 *:*\nLISTEN 0 1 127.0.0.1:5432 *:*\n")
        env = {"PATH": f"{tmp_path}:{os.environ['PATH']}", "PORTS_PING": str(tmp_path / "ping"),
               "PORTS_STATE": str(tmp_path / "state"), "PORTS_FAKE": str(fake), "PINGS": str(tmp_path / "pings")}
        run("labdash-ports.sh", env)
        fake.write_text("LISTEN 0 1 0.0.0.0:22 *:*\nLISTEN 0 1 [::]:4444 *:*\n")
        assert "new ports: 100:4444" in run("labdash-ports.sh", env).stdout
