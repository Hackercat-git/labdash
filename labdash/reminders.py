"""Dated reminders (for example "check the first backup of CT 133"), kept in a small JSON file.

A reminder is due from its date until it is marked done; the first time it is due an alert is sent.
"""
import json
import os
import re
import threading
import time
import uuid

DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
LIMIT = 200


class Reminders:
    def __init__(self, path=None):
        self.path = path
        self._lock = threading.Lock()
        self.items = []
        if path:
            try:
                with open(path, encoding="utf-8") as f:
                    self.items = [i for i in json.load(f) if isinstance(i, dict) and i.get("id") and i.get("text")]
            except (OSError, ValueError, TypeError):
                pass

    def _save(self):
        if not self.path:
            return
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.items, f, indent=1)
        os.replace(tmp, self.path)

    def add(self, text, date):
        text = str(text or "").strip()
        if not 1 <= len(text) <= 200:
            raise ValueError("text must be 1-200 characters")
        if not DATE.match(str(date or "")) or not _real_date(date):
            raise ValueError("date must look like 2027-01-16")
        with self._lock:
            if len(self.items) >= LIMIT:
                raise ValueError("too many reminders")
            item = {"id": uuid.uuid4().hex[:10], "text": text, "date": date, "done": False}
            self.items.append(item)
            self._save()
            return item

    def done(self, rid, value=True):
        return self._change(rid, lambda i: i.update(done=bool(value)))

    def delete(self, rid):
        return self._change(rid, lambda i: self.items.remove(i))

    def _change(self, rid, fn):
        with self._lock:
            for i in self.items:
                if i["id"] == rid:
                    fn(i)
                    self._save()
                    return True
        return False

    def list(self, today=None):
        today = today or time.strftime("%Y-%m-%d")
        with self._lock:
            return sorted(({**i, "due": not i["done"] and i["date"] <= today} for i in self.items),
                          key=lambda i: (i["done"], i["date"]))

    def due(self, today=None):
        return [i for i in self.list(today) if i["due"]]


def _real_date(value):
    try:
        time.strptime(value, "%Y-%m-%d")
        return True
    except ValueError:
        return False
