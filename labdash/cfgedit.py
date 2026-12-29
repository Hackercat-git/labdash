"""Edit config.yaml from the dashboard without ever showing a secret.

* ``mask`` replaces the value of every secret-looking key with ``«hidden:N»`` (the N-th secret of the file).
* ``unmask`` puts the original values back where a placeholder is still present, so a secret is never lost or changed
  by an edit. A placeholder that no longer exists simply means the line was removed.
* ``check`` parses the new text, runs the same validation as the start-up and builds the whole app once in memory, so a
  mistake is found before anything is written.
Comments and layout are kept, because the text itself is edited rather than a re-dumped structure.
"""
import copy
import difflib
import os
import re
import time

import yaml

PLACEHOLDER = re.compile(r"«hidden:(\d+)»")
SECRET = re.compile(
    r"""(?P<pre>(?:\b[\w.-]*(?:secret|token|password|hash|api_?key|webhook(?:_url)?|private)[\w.-]*|(?<![\w.-])key)"?\s*:\s*)"""
    r"""(?P<val>"[^"\n]*"|'[^'\n]*'|[^\s,}\]#][^,}\]#\n]*)""", re.I)
NOT_SECRET = re.compile(r"^(true|false|null|~|\[\]|\{\}|)$", re.I)
KEEP_NAMES = re.compile(r"(?:_env|_file|_path|_url_env|token_id|token_name|heartbeat_token_env)\b", re.I)


def mask(text):
    """(masked text, [original value, ...]); the index in a placeholder points into that list."""
    secrets = []

    def hide(m):
        key = m.group("pre")
        val = m.group("val")
        if KEEP_NAMES.search(key) or NOT_SECRET.match(val.strip().strip("\"'")):
            return m.group(0)
        secrets.append(val)
        return f"{key}«hidden:{len(secrets) - 1}»"
    return "\n".join(SECRET.sub(hide, line) for line in text.split("\n")), secrets


def unmask(text, secrets):
    """Restore secrets. Returns (text, error): an unknown placeholder number is an error."""
    bad = []

    def back(m):
        i = int(m.group(1))
        if i >= len(secrets):
            bad.append(i)
            return m.group(0)
        return secrets[i]
    out = PLACEHOLDER.sub(back, text)
    return out, ("unknown placeholder in the text" if bad else None)


def diff(old, new, context=2):
    return "\n".join(difflib.unified_diff(old.split("\n"), new.split("\n"), "current", "new", lineterm="", n=context))


def check(text, build=None):
    """Problems with a candidate config text; an empty list means it is safe to write.

    ``build`` is a function that receives the parsed config and raises when the app cannot be built from it.
    """
    from labdash import auth, hosts
    try:
        cfg = yaml.safe_load(text)
    except yaml.YAMLError as e:
        return [f"not valid YAML: {str(e).splitlines()[0] if str(e) else e}"]
    if not isinstance(cfg, dict):
        return ["the file must be a mapping of settings"]
    problems = []
    px = cfg.get("proxmox") or {}
    missing = [k for k in ("host", "token_id", "token_secret") if not px.get(k)]
    if px and missing:
        problems.append("missing keys under 'proxmox': " + ", ".join(missing))
    if cfg.get("hosts"):
        problems += hosts.validate(cfg["hosts"])
    host = (cfg.get("listen") or {}).get("host", "127.0.0.1")
    if host not in auth.LOOPBACK and not auth.enabled(cfg) and not cfg.get("allow_insecure"):
        problems.append("listening on the network needs auth.username and auth.password_hash")
    if not problems and build:
        try:
            build(copy.deepcopy(cfg))
        except Exception as e:      # any failure to build means the service would not start
            problems.append(f"the app does not start with this config: {e.__class__.__name__}: {str(e)[:200]}")
    return problems


def write(path, text, keep=5):
    """Write atomically after saving the old file next to it; returns the backup path."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup = f"{path}.bak-ui-{stamp}"
    with open(path, encoding="utf-8") as f:
        old = f.read()
    with open(backup, "w", encoding="utf-8") as f:
        f.write(old)
    os.chmod(backup, 0o600)
    tmp = path + ".new"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text if text.endswith("\n") else text + "\n")
    try:
        os.chmod(tmp, os.stat(path).st_mode & 0o777)
    except OSError:
        pass
    os.replace(tmp, path)
    old_backups = sorted(p for p in os.listdir(os.path.dirname(os.path.abspath(path))) if p.startswith(os.path.basename(path) + ".bak-ui-"))
    for p in old_backups[:-keep]:
        try:
            os.remove(os.path.join(os.path.dirname(os.path.abspath(path)), p))
        except OSError:
            pass
    return backup


def latest_backup(path):
    d = os.path.dirname(os.path.abspath(path))
    found = sorted(p for p in os.listdir(d) if p.startswith(os.path.basename(path) + ".bak-ui-"))
    return os.path.join(d, found[-1]) if found else None
