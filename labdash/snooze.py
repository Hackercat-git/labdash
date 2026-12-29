"""Signed snooze links: the alert message carries a link that mutes that alert for a few hours.

The link only opens a confirmation page on the dashboard (behind the normal login); nothing happens until the page is
confirmed with a POST. The token is signed, so it cannot be changed to mute something else, and it expires.
"""
import base64
import hashlib
import hmac
import json
import time

DEFAULT_MINUTES = 240
VALID_SECONDS = 86400


def _sig(secret, payload):
    return base64.urlsafe_b64encode(hmac.new(secret.encode(), payload, hashlib.sha256).digest()[:18]).decode()


def make(secret, keys, minutes=DEFAULT_MINUTES, now=None):
    payload = base64.urlsafe_b64encode(json.dumps({"k": list(keys)[:5], "m": int(minutes), "e": int((now or time.time()) + VALID_SECONDS)},
                                                  separators=(",", ":")).encode())
    return payload.decode() + "." + _sig(secret, payload)


def check(secret, token, now=None):
    """The (keys, minutes) a valid, unexpired token stands for, or None."""
    try:
        payload, sig = str(token).rsplit(".", 1)
        if not hmac.compare_digest(sig, _sig(secret, payload.encode())):
            return None
        d = json.loads(base64.urlsafe_b64decode(payload.encode()))
        keys = [str(k)[:120] for k in d["k"]][:5]
        if int(d["e"]) < (now or time.time()) or not keys or not 1 <= int(d["m"]) <= 1440:
            return None
        return keys, int(d["m"])
    except (ValueError, KeyError, TypeError, json.JSONDecodeError):
        return None
