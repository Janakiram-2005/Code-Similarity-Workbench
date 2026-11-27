"""Thread-safe sliding-window rate limiter and response TTL cache to prevent spam & reduce Vertex API billing."""

from __future__ import annotations

import copy
import hashlib
import json
import threading
import time
from collections import deque
from typing import Any


class RateLimitError(Exception):
    """Raised when a caller hits a burst, cooldown, or brute-force rate limit."""

    def __init__(
        self,
        message: str,
        retry_after: int = 5,
        code: str = "RATE_LIMITED",
        limit: int = 0,
        window_seconds: int = 0,
    ) -> None:
        super().__init__(message)
        self.retry_after = max(1, int(retry_after))
        self.code = code
        self.limit = limit
        self.window_seconds = window_seconds


class SlidingWindowRateLimiter:
    """In-memory sliding-window and cooldown limiter keyed by route/user/IP."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._buckets: dict[str, deque[float]] = {}

    def _prune_unlocked(self, key: str, now_ts: float, window_seconds: int) -> deque[float]:
        q = self._buckets.get(key)
        if q is None:
            q = deque()
            self._buckets[key] = q
        cutoff = now_ts - window_seconds
        while q and q[0] <= cutoff:
            q.popleft()
        return q

    def check_and_consume(
        self,
        key: str,
        max_requests: int,
        window_seconds: int,
        min_interval_seconds: int = 0,
        code: str = "RATE_LIMITED",
        action_label: str = "requests",
        consume: bool = True,
    ) -> dict[str, int]:
        """Enforce both per-window count and minimum burst interval; raise RateLimitError if exceeded."""
        now_ts = time.monotonic()
        with self._lock:
            q = self._prune_unlocked(key, now_ts, window_seconds)
            if min_interval_seconds > 0 and q:
                since_last = now_ts - q[-1]
                if since_last < min_interval_seconds:
                    wait_sec = max(1, int(min_interval_seconds - since_last + 0.99))
                    raise RateLimitError(
                        f"Please wait {wait_sec}s before running another {action_label} (cooldown active to protect API billing).",
                        retry_after=wait_sec,
                        code=code,
                        limit=max_requests,
                        window_seconds=window_seconds,
                    )

            if len(q) >= max_requests:
                oldest = q[0]
                wait_sec = max(1, int(window_seconds - (now_ts - oldest) + 0.99))
                raise RateLimitError(
                    f"Rate limit exceeded ({max_requests} {action_label} per {window_seconds}s). Retry in {wait_sec}s.",
                    retry_after=wait_sec,
                    code=code,
                    limit=max_requests,
                    window_seconds=window_seconds,
                )

            if consume:
                q.append(now_ts)

            remaining = max(0, max_requests - len(q))
            return {
                "limit": max_requests,
                "remaining": remaining,
                "window_seconds": window_seconds,
                "cooldown_seconds": min_interval_seconds,
            }

    def peek(
        self,
        key: str,
        max_requests: int,
        window_seconds: int,
        min_interval_seconds: int = 0,
    ) -> dict[str, int]:
        """Inspect remaining quota and active cooldown without consuming a slot."""
        now_ts = time.monotonic()
        with self._lock:
            q = self._prune_unlocked(key, now_ts, window_seconds)
            cooldown_left = 0
            if min_interval_seconds > 0 and q:
                diff = min_interval_seconds - (now_ts - q[-1])
                if diff > 0:
                    cooldown_left = int(diff + 0.99)
            return {
                "limit": max_requests,
                "remaining": max(0, max_requests - len(q)),
                "window_seconds": window_seconds,
                "cooldown_remaining": cooldown_left,
            }

    def reset(self, key: str) -> None:
        """Clear a rate-limit bucket (e.g. after successful login)."""
        with self._lock:
            self._buckets.pop(key, None)


class ResponseTTLCache:
    """Bounded in-memory cache that eliminates duplicate Vertex AI calls for identical inputs."""

    def __init__(self, max_items: int = 128, ttl_seconds: int = 1800) -> None:
        self._lock = threading.Lock()
        self._max_items = max(8, max_items)
        self._ttl_seconds = max(30, ttl_seconds)
        self._entries: dict[str, tuple[float, Any]] = {}

    @staticmethod
    def build_key(namespace: str, payload: Any) -> str:
        serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
        digest = hashlib.sha256(f"{namespace}:{serialized}".encode("utf-8")).hexdigest()
        return digest

    def get(self, key: str) -> Any | None:
        now_ts = time.monotonic()
        with self._lock:
            record = self._entries.get(key)
            if not record:
                return None
            exp_ts, value = record
            if exp_ts <= now_ts:
                self._entries.pop(key, None)
                return None
            return copy.deepcopy(value)

    def set(self, key: str, value: Any) -> None:
        now_ts = time.monotonic()
        exp_ts = now_ts + self._ttl_seconds
        with self._lock:
            # Prune expired entries first
            expired = [k for k, (t, _) in self._entries.items() if t <= now_ts]
            for k in expired:
                self._entries.pop(k, None)
            if len(self._entries) >= self._max_items and key not in self._entries:
                oldest_key = min(self._entries.items(), key=lambda item: item[1][0])[0]
                self._entries.pop(oldest_key, None)
            self._entries[key] = (exp_ts, copy.deepcopy(value))
