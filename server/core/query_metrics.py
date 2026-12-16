"""Record slow SQL call sites without retaining statements or parameters."""
import sqlite3
import sys
import time
from collections import deque
from pathlib import Path
from threading import Lock

from flask import has_request_context, request

SLOW_MS = 100
_lock = Lock()
_events = deque(maxlen=100)


def recent_queries():
    cutoff = time.monotonic() - 900
    with _lock:
        return [row for row in reversed(_events) if row["at"] >= cutoff]


class TimedCursor(sqlite3.Cursor):
    def execute(self, sql, parameters=(), /):
        start = time.monotonic()
        try:
            return super().execute(sql, parameters)
        finally:
            end = time.monotonic()
            ms = (end - start) * 1000
            if ms >= SLOW_MS:
                frame = sys._getframe(1)
                if frame.f_code is TimedConnection.execute.__code__:
                    frame = frame.f_back
                site = f"{Path(frame.f_code.co_filename).name}:{frame.f_lineno}"
                rule = request.url_rule if has_request_context() else None
                with _lock:
                    _events.append(dict(at=end, ms=round(ms, 1), site=site,
                                        route=rule.rule if rule else "后台任务"))


class TimedConnection(sqlite3.Connection):
    def cursor(self, factory=TimedCursor):
        return super().cursor(factory)

    def execute(self, sql, parameters=(), /):
        return self.cursor().execute(sql, parameters)
