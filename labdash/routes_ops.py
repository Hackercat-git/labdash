"""Routes for the operations features (heartbeats, reminders, sites added from the UI).

Kept apart from ``app.py`` so that file does not keep growing; the pattern is ``register(app, ...)`` with every
dependency passed in explicitly.
"""
from flask import jsonify, request


def register(app, heartbeats, reminders, sites, csrf_ok, history=None, on_ping=None):
    @app.route("/api/heartbeat/<name>", methods=["GET", "POST"])
    def api_heartbeat(name):
        """A scheduled job reports in. Own token (header only), so cron jobs need no login; anything wrong is a 403."""
        if not heartbeats.enabled or not heartbeats.token_ok(request.headers.get("X-Token")):
            return jsonify({"error": "forbidden"}), 403
        fail = request.args.get("status") == "fail"
        if not heartbeats.ping(name, ok=not fail, note=request.args.get("msg", "")):
            return jsonify({"error": "unknown job"}), 404
        if on_ping:
            on_ping(name, not fail, request.args.get("msg", ""))
        return jsonify({"ok": True})

    @app.route("/api/reminders", methods=["GET", "POST"])
    def api_reminders():
        if request.method == "GET":
            return jsonify({"reminders": reminders.list()})
        if not csrf_ok():
            return jsonify({"error": "invalid request"}), 400
        body = request.get_json(silent=True) or {}
        op = body.get("op")
        try:
            if op == "add":
                reminders.add(body.get("text"), body.get("date"))
            elif op == "done":
                reminders.done(str(body.get("id")), body.get("value", True))
                done = next((i for i in reminders.list() if i.get("id") == str(body.get("id"))), None)
                if history and done and body.get("value", True):
                    history.add_event("Reminder done: " + str(done.get("text"))[:120], "", "system")
            elif op == "delete":
                reminders.delete(str(body.get("id")))
            else:
                return jsonify({"error": "unknown op"}), 400
        except ValueError as e:
            return jsonify({"error": str(e)}), 400
        return jsonify({"ok": True, "reminders": reminders.list()})

    @app.route("/api/sites", methods=["POST"])
    def api_sites():
        if not csrf_ok():
            return jsonify({"error": "invalid request"}), 400
        body = request.get_json(silent=True) or {}
        try:
            if body.get("op") == "add":
                sites.add_extra(body.get("name"), body.get("url"), body.get("indexable", True))
            elif body.get("op") == "remove":
                if not sites.remove_extra(str(body.get("name"))):
                    return jsonify({"error": "only sites added here can be removed"}), 404
            else:
                return jsonify({"error": "unknown op"}), 400
        except ValueError as e:
            return jsonify({"error": str(e)}), 400
        return jsonify({"ok": True, "extras": sites.extras})
