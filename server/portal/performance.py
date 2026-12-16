"""Bounded recent measurements. Keep route templates only, never raw URLs."""
import math
import threading
import time
from collections import deque

from flask import g, request

WINDOW = 900
LIMIT = 30000


class Measurements:
    def __init__(self):
        self.rows = deque(maxlen=LIMIT)
        self.lock = threading.Lock()

    def install(self, app):
        @app.before_request
        def start_measurement():
            g.api_start = time.monotonic()

        @app.after_request
        def measure(response):
            start = g.get("api_start")
            if start is not None and request.endpoint != "static":
                rule = request.url_rule.rule if request.url_rule else "(unmatched)"
                method = request.method if request.url_rule else "HTTP"
                now = time.monotonic()
                with self.lock:
                    self.rows.append((now, method + " " + rule, (now-start)*1000, response.status_code))
            return response

    def summary(self):
        cutoff = time.monotonic() - WINDOW
        with self.lock:
            while self.rows and self.rows[0][0] < cutoff:
                self.rows.popleft()
            rows = list(self.rows)
        groups = {}
        for _, name, ms, code in rows:
            groups.setdefault(name, []).append((ms,code))
        results = []
        for name, values in groups.items():
            values.sort()
            n = len(values)
            results.append(dict(name=name, count=n, p50=values[(n-1)//2][0],
                                p95=values[math.ceil(n*.95)-1][0], peak=values[-1][0],
                                client=sum(400<=c<500 for _,c in values),
                                errors=sum(c>=500 for _,c in values),
                                slow=sum(v>=500 for v,_ in values)))
        return sorted(results,key=lambda r:r["p95"],reverse=True)


measurements = Measurements()
