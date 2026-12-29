"""install/update.sh: health check after an update, automatic rollback, and labdash-rollback (fake repo, fake commands)."""
import os
import shutil
import subprocess
import shlex
import tempfile
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(HERE, "install", "update.sh")


def find_bash():
    """A real bash (on Windows ``bash`` may be the WSL launcher, which does not work here)."""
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
posix = lambda p: p.replace("\\", "/")


@unittest.skipUnless(BASH and shutil.which("git"), "bash and git are needed")
class UpdateScriptTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.app = os.path.join(self.dir, "app")
        os.makedirs(self.app)
        self.git("init", "-q")
        self.git("config", "user.email", "t@example.com")
        self.git("config", "user.name", "t")
        self.commit("A")
        self.state = os.path.join(self.dir, "state")           # "ok" or "bad": what the health check answers
        self.log = os.path.join(self.dir, "log")
        self.set_health("ok")

    def git(self, *args):
        return subprocess.run(["git", "-C", self.app, *args], capture_output=True, text=True, check=True).stdout.strip()

    def commit(self, name):
        with open(os.path.join(self.app, "VERSION"), "w") as f:
            f.write(name)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", name)

    def set_health(self, value):
        with open(self.state, "w") as f:
            f.write(value)

    def version(self):
        with open(os.path.join(self.app, "VERSION")) as f:
            return f.read()

    def run_script(self, *args, name="labdash-update", broken_update=False, noop=False):
        q, app, state, log = shlex.quote, posix(self.app), posix(self.state), posix(self.log)
        # the fake "install" step advances the repo to commit B and (when asked) makes the new version unhealthy
        bump = f"cd {q(app)} && printf B > VERSION && git add -A && git -c user.email=t@example.com -c user.name=t commit -q -m B"
        if broken_update:
            bump += f"; printf bad > {q(state)}"
        if noop:
            bump = "true"
        env = dict(os.environ, LABDASH_TEST="1", APP_DIR=app, CONF_DIR=posix(self.dir),
                   LABDASH_INSTALL_CMD=bump,
                   LABDASH_HEALTH_CMD=f'[ "$(cat {q(state)})" = ok ]',
                   # rolling back must also restore the healthy state, as a real reinstall would
                   LABDASH_REINSTALL_CMD=f"echo reinstall >> {q(log)}; printf ok > {q(state)}")
        link = os.path.join(self.dir, name)
        shutil.copy(SCRIPT, link)
        return subprocess.run([BASH, posix(link), *args], capture_output=True, text=True, env=env, cwd=self.dir)

    def test_healthy_update_stays_and_remembers_the_previous_release(self):
        r = self.run_script()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.version(), "B")
        self.assertEqual(self.git("show", "previous-release:VERSION"), "A")

    def test_a_second_update_without_changes_keeps_the_older_previous_release(self):
        self.run_script()
        self.assertEqual(self.git("show", "previous-release:VERSION"), "A")
        r = self.run_script(noop=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.git("show", "previous-release:VERSION"), "A")

    def test_unhealthy_update_rolls_back_and_fails(self):
        r = self.run_script(broken_update=True)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(self.version(), "A")
        self.assertIn("Rolled back", r.stderr)
        self.assertTrue(os.path.exists(self.log))                # the old version was reinstalled

    def test_no_rollback_flag_keeps_the_broken_version(self):
        r = self.run_script("--no-rollback", broken_update=True)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(self.version(), "B")

    def test_labdash_rollback_goes_back_to_the_previous_release(self):
        self.run_script()
        self.assertEqual(self.version(), "B")
        r = self.run_script(name="labdash-rollback")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.version(), "A")

    def test_rollback_without_a_previous_release_says_so(self):
        r = self.run_script("--rollback")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no previous release", r.stderr)

    def test_unknown_option_is_refused(self):
        self.assertEqual(self.run_script("--wat").returncode, 2)

    def test_the_script_is_one_function_so_replacing_the_file_mid_run_is_safe(self):
        with open(SCRIPT) as f:
            text = f.read()
        self.assertTrue(text.replace("\r\n", "\n").rstrip().endswith('exit $?'))
        self.assertIn('main "$@"', text)


if __name__ == "__main__":
    unittest.main()
