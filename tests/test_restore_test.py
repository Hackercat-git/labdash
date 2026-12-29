"""install/restore-test.sh and install/labdash-ping.sh with fake pct, pvesm and curl."""
import os
import shutil
import stat
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RESTORE = os.path.join(HERE, "install", "restore-test.sh")
PING = os.path.join(HERE, "install", "labdash-ping.sh")
posix = lambda p: p.replace("\\", "/")


def find_bash():
    for cand in (shutil.which("bash"), r"C:\Program Files\Git\bin\bash.exe", r"C:\Program Files\Git\usr\bin\bash.exe"):
        if cand and os.path.exists(cand):
            try:
                r = subprocess.run([cand, "-c", "echo ok"], capture_output=True, text=True, timeout=20)
            except (OSError, subprocess.SubprocessError):
                continue
            if r.stdout.strip() == "ok":
                return cand
    return None


BASH = find_bash()
RUNNABLE = bool(BASH) and os.environ.get("RUNNER_OS") != "Windows"

LIST = """Volid Format Type Size VMID
backupnode-backup:backup/vzdump-lxc-102-2026_12_19-04_00_01.tar.zst tar.zst backup 2000000000 102
backupnode-backup:backup/vzdump-lxc-102-2026_12_12-04_00_01.tar.zst tar.zst backup 2000000000 102
backupnode-backup:backup/vzdump-lxc-118-2026_12_19-04_00_01.tar.zst tar.zst backup 500000000 118
backupnode-backup:backup/vzdump-lxc-105-2026_12_19-04_00_01.tar.zst tar.zst backup 90000000000 105
backupnode-backup:backup/vzdump-qemu-200-2026_12_19-04_00_01.vma.zst vma.zst backup 1000 200
"""


@unittest.skipUnless(RUNNABLE, "needs bash on Linux/macOS or Git Bash")
class RestoreTestScript(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.bin = os.path.join(self.dir, "bin")
        os.makedirs(self.bin)
        self.log = os.path.join(self.dir, "calls.log")
        self.exists = os.path.join(self.dir, "ct-exists")
        self.write("pvesm", 'echo "$LIST_OUT"')
        self.write("nice", 'shift 2; exec "$@"')
        self.write("pct", '''echo "pct $*" >> "%s"
case "$1" in
  config) if [ -e "%s" ]; then echo "description: $(cat "%s")"; exit 0; else exit 1; fi ;;
  restore) [ "${PCT_RESTORE_FAIL:-0}" = 1 ] && exit 1; echo labdash-restore-test > "%s"; touch "%s" ;;
  set) ;;
  start) [ "${PCT_START_FAIL:-0}" = 1 ] && exit 1; exit 0 ;;
  exec) [ "${PCT_EXEC_FAIL:-0}" = 1 ] && exit 1; echo running ;;
  stop) exit 0 ;;
  destroy) rm -f "%s" ;;
esac
exit 0
''' % tuple(posix(x) for x in (self.log, self.exists, self.exists, self.exists, self.exists, self.exists)))
        self.write("fakeping", 'echo "ping $*" >> "%s"' % posix(self.log))
        self.state = os.path.join(self.dir, "state")

    def write(self, name, body):
        p = os.path.join(self.bin, name)
        with open(p, "w", newline="\n") as f:
            f.write("#!/bin/bash\n" + body + "\n")
        os.chmod(p, os.stat(p).st_mode | stat.S_IEXEC)

    def run_script(self, **env):
        e = dict(os.environ, PATH=posix(self.bin) + ":" + os.environ["PATH"], LIST_OUT=LIST, RESTORE_STATE=posix(self.state),
                 RESTORE_ENV_FILE=posix(os.path.join(self.dir, "none")), RESTORE_PING=posix(os.path.join(self.bin, "fakeping")),
                 RESTORE_TRIES="2", RESTORE_SLEEP="0")
        e.update(env)
        r = subprocess.run([BASH, posix(RESTORE)], env=e, capture_output=True, text=True, timeout=60)
        log = ""
        if os.path.exists(self.log):
            with open(self.log) as f:
                log = f.read()
        return r, log

    def test_success_restores_the_newest_archive_without_network_and_cleans_up(self):
        r, log = self.run_script()
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("pct restore 9990 backupnode-backup:backup/vzdump-lxc-102-2026_12_19", log)   # newest of 102, rotation starts there
        self.assertIn("--delete net0", log)
        self.assertIn("pct destroy 9990 --purge", log)
        self.assertIn("ping restore-test container 102 ok", log)
        self.assertFalse(os.path.exists(self.exists))

    def test_rotation_moves_to_the_next_container_and_skips_big_archives(self):
        self.run_script()
        _, log = self.run_script()
        self.assertIn("vzdump-lxc-118-2026_12_19", log)
        self.assertNotIn("vzdump-lxc-105", log)                # 90 GB: over the limit
        self.assertNotIn("qemu", log)

    def test_restore_failure_is_reported_and_cleaned(self):
        r, log = self.run_script(PCT_RESTORE_FAIL="1")
        self.assertEqual(r.returncode, 1)
        self.assertIn("ping restore-test fail restore of 102", log)

    def test_container_that_does_not_respond_fails(self):
        r, log = self.run_script(PCT_EXEC_FAIL="1")
        self.assertEqual(r.returncode, 1)
        self.assertIn("does not respond", log)
        self.assertIn("pct destroy 9990 --purge", log)

    def test_foreign_guest_on_the_temporary_id_is_never_touched(self):
        with open(self.exists, "w") as f:
            f.write("my production container")
        r, log = self.run_script()
        self.assertEqual(r.returncode, 1)
        self.assertIn("used by another guest", log)
        self.assertNotIn("destroy", log)
        self.assertNotIn("restore 9990", log)

    def test_no_archives_is_a_failure_report(self):
        r, log = self.run_script(LIST_OUT="Volid Format Type Size VMID")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no lxc archives", log)


@unittest.skipUnless(RUNNABLE, "needs bash on Linux/macOS or Git Bash")
class PingScript(unittest.TestCase):
    def run_ping(self, *args):
        d = tempfile.mkdtemp()
        out = os.path.join(d, "args")
        p = os.path.join(d, "curl")
        with open(p, "w", newline="\n") as f:
            f.write('#!/bin/bash\nprintf "%%s\\n" "$@" > "%s"\n' % posix(out))
        os.chmod(p, 0o755)
        tok = os.path.join(d, "token")
        with open(tok, "w") as f:
            f.write("sekret\n")
        env = dict(os.environ, PATH=posix(d) + ":" + os.environ["PATH"], LABDASH_TOKEN_FILE=posix(tok), LABDASH_URL="http://x:1")
        r = subprocess.run([BASH, posix(PING), *args], env=env, capture_output=True, text=True, timeout=30)
        with open(out) as f:
            return r, f.read().split("\n")

    def test_ok_note_and_fail(self):
        r, a = self.run_ping("backup", "done")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("status=ok", a)
        self.assertIn("msg=done", a)
        self.assertIn("http://x:1/api/heartbeat/backup", a)
        self.assertIn("X-Token: sekret", a)
        self.assertFalse(any("sekret" in x and "X-Token" not in x for x in a))      # the token never appears in the URL
        _, a = self.run_ping("backup", "fail", "disk full")
        self.assertIn("status=fail", a)
        self.assertIn("msg=disk full", a)


if __name__ == "__main__":
    unittest.main()
