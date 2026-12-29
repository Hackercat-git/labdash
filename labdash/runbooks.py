"""'What now?' hints under an alert: the first thing to look at, per kind of alert.

Built-in defaults cover the common alerts; ``runbooks: [{match: "text in the title", text: "..."}]`` in the config adds
your own (they win over the defaults).
"""
DEFAULTS = [
    ("app down", "Open the app's guest in the Control tab and restart it; if it stays down check `journalctl -u <service>` inside the guest."),
    ("website problem", "Open the site yourself. 5xx: restart its container; certificate or DNS: see the Server tab."),
    ("backup failed", "Check the task log in Proxmox (Backups tab shows the reason); free space on the backup storage is the usual cause."),
    ("disk problem", "Back up what matters now, then replace the disk; do not wait for the next alert."),
    ("disk is reallocating", "The disk is starting to fail. Make sure its back-up is recent and plan a replacement."),
    ("disk has unreadable", "Back up what matters now. Replace the disk."),
    ("is hot", "Check fans and dust, and what is using CPU (Server tab). Move heavy jobs away for now."),
    ("hotter than usual", "Something changed in the last hours: a fan, dust, room temperature or a new heavy job."),
    ("restart needed", "Restart the guest (Control tab) in a quiet moment so the update takes effect."),
    ("reboot needed", "Plan a reboot of the host: use the maintenance window in the Control tab for the guests first."),
    ("security updates waiting", "Run the updates inside the guest (apt-get upgrade); then restart it if Labdash says so."),
    ("exploited vulnerability", "Update the app today or take it off the network; it is being attacked in the wild."),
    ("new vulnerability", "Open the Security section (Alerts tab), read the CVE and update the app when a fixed version exists."),
    ("new certificate", "Check that the name is one of your own sites; if not, someone obtained a certificate for your domain."),
    ("not reporting", "The job did not check in. Run it by hand on its host and look at its log."),
    ("is down", "Check that the guest runs (Control tab) and that the network and storage are fine."),
    ("quorum", "A cluster node is unreachable. Do not make cluster changes until quorum is back."),
    ("failed sign-ins", "Someone is guessing the password. If it was not you, check the sign-in log in the Alerts tab and sign out everywhere."),
    ("new sign-in address", "If this was not you: Alerts tab > Sign out everywhere, then change the password."),
]


def lookup(title, custom=None):
    low = str(title).lower()
    for r in list(custom or []) + [{"match": m, "text": t} for m, t in DEFAULTS]:
        if isinstance(r, dict) and str(r.get("match", "")).lower() and str(r["match"]).lower() in low:
            return str(r.get("text", ""))[:300] or None
    return None
