"""Network helpers: a decorator whose argument is evaluated at import time,
and the classic `is not None` vs truthiness fault."""
import functools

from shop.config import DEFAULT_TIMEOUT


def retry(times):
    def deco(fn):
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            last = None
            for _ in range(times):
                try:
                    return fn(*args, **kwargs)
                except ConnectionError as exc:
                    last = exc
            raise last

        return wrapper

    return deco


@retry(times=3)
def fetch_rate(source):
    """Call `source`, retrying on ConnectionError."""
    return source()


def connect(timeout=None):
    """Return the socket timeout that would be applied (0 means non-blocking)."""
    if timeout is not None:
        return timeout
    return DEFAULT_TIMEOUT
