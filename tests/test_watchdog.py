"""install/labdash-watchdog.sh: down after N failures, one message, one recovery message (fake curl)."""
import os
import shutil
import stat
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(HERE, "install", "labdash-watchdog.sh")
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


@unittest.skipUnless(BASH and os.name != "nt", "bash on Linux/macOS needed (the script runs on the Proxmox host; a fake curl does not shadow curl.exe on Windows)")
class WatchdogTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.bin = os.path.join(self.dir, "bin")
        os.makedirs(self.bin)
        self.up = os.path.join(self.dir, "up")
        self.sent = os.path.join(self.dir, "sent")
        fake = os.path.join(self.bin, "curl")
        with open(fake, "w", newline="\n") as f:
            f.write('#!/bin/bash\ncase "$*" in\n  *discord.example*) echo "$*" >> "%s"; exit 0;;\nesac\n[ -e "%s" ]\n' % (posix(self.sent), posix(self.up)))
        os.chmod(fake, os.stat(fake).st_mode | stat.S_IEXEC)
        with open(os.path.join(self.bin, "logger"), "w", newline="\n") as f:
            f.write("#!/bin/bash\nexit 0\n")
        os.chmod(os.path.join(self.bin, "logger"), 0o755)
        self.set_up(True)

    def set_up(self, up):
        if up:
            open(self.up, "w").close()
        elif os.path.exists(self.up):
            os.remove(self.up)

    def run_once(self, **extra):
        env = dict(os.environ, PATH=posix(self.bin) + ":" + os.environ["PATH"], WATCHDOG_STATE_DIR=posix(os.path.join(self.dir, "st")),
                   WATCHDOG_ENV_FILE=posix(os.path.join(self.dir, "none")), DISCORD_WEBHOOK="https://discord.example/hook",
                   LABDASH_MAINTENANCE_FILE=posix(os.path.join(self.dir, "maint")), **extra)
        subprocess.run([BASH, posix(SCRIPT)], env=env, capture_output=True, text=True, timeout=60)

    def messages(self):
        if not os.path.exists(self.sent):
            return 0
        with open(self.sent) as f:
            return len(f.read().strip().splitlines())

    def test_one_message_after_three_failures_and_one_when_back(self):
        self.set_up(False)
        self.run_once(); self.run_once()
        self.assertEqual(self.messages(), 0)                  # below the threshold
        self.run_once()
        self.assertEqual(self.messages(), 1)                  # down
        self.run_once(); self.run_once()
        self.assertEqual(self.messages(), 1)                  # no repeats while it stays down
        self.set_up(True)
        self.run_once()
        self.assertEqual(self.messages(), 2)                  # back
        self.run_once()
        self.assertEqual(self.messages(), 2)

    def test_single_blip_is_silent(self):
        self.set_up(False)
        self.run_once()
        self.set_up(True)
        self.run_once()
        self.assertEqual(self.messages(), 0)

    def test_maintenance_file_silences_it(self):
        open(os.path.join(self.dir, "maint"), "w").close()
        self.set_up(False)
        for _ in range(5):
            self.run_once()
        self.assertEqual(self.messages(), 0)


if __name__ == "__main__":
    unittest.main()
