"""Shutdown handling for the two long-running service entry points."""
from __future__ import annotations

import os
import signal
import subprocess
import threading
from contextlib import contextmanager, suppress


class ServiceStopping(KeyboardInterrupt):
    pass


@contextmanager
def stop_on_sigterm():
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def stop(_signal, _frame):
        raise ServiceStopping

    previous = signal.signal(signal.SIGTERM, stop)
    try:
        with suppress(ServiceStopping):
            yield
    finally:
        signal.signal(signal.SIGTERM, previous)


def run_child(argv, *, check: bool = False, timeout: float | None = None):
    """Stop the scheduled child and its helpers together on timeout or termination."""
    with subprocess.Popen(argv, start_new_session=True) as child:
        try:
            result = subprocess.CompletedProcess(argv, child.wait(timeout=timeout))
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            with suppress(ProcessLookupError):
                os.killpg(child.pid, signal.SIGTERM)
            with suppress(subprocess.TimeoutExpired):
                child.wait(timeout=2)
            with suppress(ProcessLookupError):
                os.killpg(child.pid, signal.SIGKILL)
            child.wait()
            raise
        if check:
            result.check_returncode()
        return result
