"""Optional progress observer scoped to a single synchronous HMG operation."""

from contextlib import contextmanager
from contextvars import ContextVar


_observer = ContextVar("hmg_job_progress", default=None)
_log = ContextVar("hmg_job_log", default=None)


def log_event(message):
    callback = _log.get()
    if callback is not None:
        callback(message)


@contextmanager
def observe(callback, log=None):
    token = _observer.set(callback)
    log_token = _log.set(log)
    try:
        yield
    finally:
        _log.reset(log_token)
        _observer.reset(token)


def report(phase="", done=0, total=0, detail=""):
    """An empty phase only pumps progress during a long operation."""
    callback = _observer.get()
    if callback is not None:
        callback(phase, done, total, detail)


def translation_options():
    # Enable GDAL progress only for interactive imports. Never cancel inside a
    # GDAL callback: master transactions finish before the next input starts.
    if _observer.get() is None:
        return {}

    def update(fraction, message, data):
        report("マスターへ書き込み", int(fraction * 100), 100)
        return 1

    return {"callback": update}
