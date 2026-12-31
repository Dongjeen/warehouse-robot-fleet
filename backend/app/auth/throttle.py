"""Login throttling: after 5 wrong passwords for one user name (or 30 from one client address,
for any names) within 15 minutes, further attempts get 429 until the window passes. Kept in memory: fine for one backend
process; with several replicas this would move to Redis or the database."""

from __future__ import annotations

import time
from collections import defaultdict, deque


class LoginThrottle:
    def __init__(self, max_failures: int, window_s: int, clock=time.monotonic,
                 client_max_failures: int | None = None) -> None:
        self.max_failures = max_failures
        self.client_max_failures = client_max_failures or max_failures
        self.window_s = window_s
        self.clock = clock
        self._fails: dict[str, deque[float]] = defaultdict(deque)

    def _trim(self, key: str) -> deque[float]:
        q = self._fails[key]
        cutoff = self.clock() - self.window_s
        while q and q[0] < cutoff:
            q.popleft()
        return q

    def retry_after(self, *keys: str) -> int:
        """Seconds to wait (0 = may try now)."""
        wait = 0.0
        for key in keys:
            q = self._trim(key)
            limit = self.client_max_failures if key.startswith("client:") else self.max_failures
            if len(q) >= limit:
                wait = max(wait, q[0] + self.window_s - self.clock())
        return int(wait) + 1 if wait > 0 else 0

    def failed(self, *keys: str) -> None:
        now = self.clock()
        for key in keys:
            self._trim(key).append(now)

    def succeeded(self, username_key: str) -> None:
        self._fails.pop(username_key, None)
