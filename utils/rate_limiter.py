import time
import threading
from config import API_CALLS_PER_MINUTE, RETRY_MAX, RETRY_DELAY_BASE


class RateLimiter:
    """Token bucket: allows up to API_CALLS_PER_MINUTE calls per 60 seconds."""

    def __init__(self, calls_per_minute: int = API_CALLS_PER_MINUTE):
        self._lock = threading.Lock()
        self._calls: list[float] = []
        self._limit = calls_per_minute

    def wait(self) -> None:
        with self._lock:
            now = time.time()
            self._calls = [t for t in self._calls if now - t < 60]
            if len(self._calls) >= self._limit:
                sleep_for = 60 - (now - self._calls[0]) + 0.5
                if sleep_for > 0:
                    time.sleep(sleep_for)
            self._calls.append(time.time())


_global_limiter = RateLimiter()


def with_retry(fn, *args, **kwargs):
    """Call fn with exponential backoff on errors."""
    last_exc = None
    for attempt in range(RETRY_MAX):
        try:
            _global_limiter.wait()
            return fn(*args, **kwargs)
        except Exception as e:
            last_exc = e
            if attempt < RETRY_MAX - 1:
                delay = RETRY_DELAY_BASE ** (attempt + 1)
                time.sleep(delay)
    raise last_exc
