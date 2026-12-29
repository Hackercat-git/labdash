"""Maintenance window: mute alerts and restart the chosen containers one after another, checking each one first.

The restarts go through the normal power-action path (``run_power``), so they use the same token, the same protected
list, the same rate limit and the same action log as a click on a single container.
"""
import threading
import time

MAX_GUESTS = 8


class Window:
    def __init__(self, run_power, guests, settings, history, protected=(), step_timeout=240, poll=5,
                 sleep=time.sleep, clock=time.time, threaded=True):
        self.run_power = run_power            # (guest id, action, source) -> (error or None, http status)
        self.guests = guests                  # () -> list of guest dicts: id, name, running, uptime
        self.settings, self.history = settings, history
        self.protected = {int(x) for x in protected}
        self.step_timeout, self.poll = step_timeout, poll
        self.sleep, self.clock, self.threaded = sleep, clock, threaded
        self._lock = threading.Lock()
        self.state = {"running": False, "steps": [], "started": None, "finished": None, "minutes": 0}

    def status(self):
        with self._lock:
            return {**self.state, "steps": [dict(s) for s in self.state["steps"]]}

    def start(self, ids, minutes):
        """Begin a window. Returns an error text, or None when it started."""
        try:
            ids = [int(i) for i in ids]
            minutes = int(minutes)
        except (TypeError, ValueError):
            return "invalid input"
        if not ids or len(ids) > MAX_GUESTS or len(set(ids)) != len(ids):
            return f"choose 1 to {MAX_GUESTS} different guests"
        if not 5 <= minutes <= 240:
            return "minutes must be between 5 and 240"
        known = {g["id"]: g for g in self.guests()}
        for i in ids:
            if i not in known:
                return f"unknown guest {i}"
            if i in self.protected:
                return f"{known[i]['name']} ({i}) is protected"
            if not known[i]["running"]:
                return f"{known[i]['name']} ({i}) is not running"
        with self._lock:
            if self.state["running"]:
                return "a maintenance window is already running"
            self.state = {"running": True, "started": int(self.clock()), "finished": None, "minutes": minutes,
                          "steps": [{"id": i, "name": known[i]["name"], "state": "waiting", "note": ""} for i in ids]}
        if self.threaded:
            threading.Thread(target=self._run, args=(minutes,), daemon=True).start()
        else:
            self._run(minutes)
        return None

    def _set(self, index, state, note=""):
        with self._lock:
            self.state["steps"][index].update(state=state, note=note)

    def _run(self, minutes):
        names = ", ".join(s["name"] for s in self.state["steps"])
        self.settings.set_maintenance(minutes)
        self.history.add_event("Maintenance window started", f"Alerts held back for {minutes} min. Restarting in turn: {names}.", "system")
        failed = None
        for n, step in enumerate(self.state["steps"]):
            if failed:
                self._set(n, "skipped", f"stopped after {failed}")
                continue
            self._set(n, "restarting")
            problem = self._restart(step["id"])
            if problem:
                failed = step["name"]
                self._set(n, "failed", problem)
            else:
                self._set(n, "done")
        with self._lock:
            self.state.update(running=False, finished=int(self.clock()))
        self.history.add_event("Maintenance window " + ("stopped: " + failed + " did not come back" if failed else "finished"),
                               "All restarts succeeded." if not failed else "The remaining restarts were skipped.",
                               "system")

    def _restart(self, gid):
        before = next((g for g in self.guests() if g["id"] == gid), None)
        t0 = self.clock()
        error, _status = self.run_power(gid, "reboot", "maintenance window")
        if error:
            return error
        deadline = t0 + self.step_timeout
        while self.clock() < deadline:
            self.sleep(self.poll)
            now = next((g for g in self.guests() if g["id"] == gid), None)
            # back when it runs and its uptime is shorter than the time since the command (so it really restarted)
            if now and now["running"] and now.get("uptime") is not None and now["uptime"] < (self.clock() - t0) + 20 and \
                    (before is None or now["uptime"] < (before.get("uptime") or 0) or not before.get("uptime")):
                return None
        return "did not come back within " + str(int(self.step_timeout)) + " s"
