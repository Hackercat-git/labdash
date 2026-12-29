"""Per-service TLS verification.

A service or widget may set ``tls`` to choose how its certificate is checked:

* omitted / ``false``  - not verified (the old behaviour, fine for plain LAN services)
* ``true``             - verified against the system certificate store
* ``"/path/ca.pem"``   - verified against this CA bundle or certificate
* ``"AA:BB:..."``      - a SHA-256 fingerprint: only that exact certificate is accepted (certificate pinning)
"""
import os
import threading

import requests
import urllib3

from labdash.proxmox import _PinAdapter, normalize_pin

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

_sessions = {}
_lock = threading.Lock()


def parse(spec):
    """Return ``(verify, pin)`` for a ``tls`` setting; ValueError when it is not understood."""
    if spec in (None, False, "", "false", "off"):
        return False, None
    if spec is True or str(spec).lower() in ("true", "on", "system"):
        return True, None
    text = str(spec)
    if os.path.sep in text or "/" in text or text.lower().endswith((".pem", ".crt", ".cer")):
        return text, None
    return False, normalize_pin(text)


def session(spec=None):
    """A requests session configured for ``spec``; sessions are cached per setting."""
    verify, pin = parse(spec)
    key = (verify, pin)
    with _lock:
        s = _sessions.get(key)
        if s is None:
            s = requests.Session()
            if pin:
                s.mount("https://", _PinAdapter(pin))
            _sessions[key] = s
    return s, (False if pin else verify)


def request(method, url, spec=None, **kw):
    s, verify = session(spec)
    return s.request(method, url, verify=verify, **kw)
