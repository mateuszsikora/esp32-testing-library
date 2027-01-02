"""`LogForwarder`, the process that copies the runner's log to pytest-embedded's queue, one for each
run of the `esp32sim` backend.

A module of its own, because the process imports the module of its target as it starts. This one
imports the standard library only, and `esp32tl/__init__.py` and `esp32tl/backends/__init__.py`,
which run first, import no other module of the package, so the process does not pay for the backend
or the Bluetooth stack at every power-on. When pytest was started by its script, `pytest`, `spawn`
also runs that script again as the process's main module, which imports part of pytest; for
`python -m pytest`, and in a pytest-xdist worker, it does not."""

import contextlib
import multiprocessing.connection
import multiprocessing.managers
import os
import signal
import time
from multiprocessing import get_context
from multiprocessing.context import SpawnProcess
from multiprocessing.synchronize import Event as ProcessEvent
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pytest_embedded.log import MessageQueue

# How long the forwarder of the runner's log sleeps, in wall seconds, when it finds nothing new in
# the file. pytest-embedded's own forwarder reads it again at once, and every empty read is a round
# trip to the process that holds `msg_queue`: the two of them took more CPU than the runner.
LOG_POLL_SECONDS = 0.02


def _forward_log(
    msg_queue: "MessageQueue",
    logfile: str,
    ready: ProcessEvent | None = None,
    parent: int | None = None,
) -> None:
    """The body of `LogForwarder`: puts what the runner adds to `logfile` on `msg_queue`, and
    sleeps `LOG_POLL_SECONDS` whenever there is nothing new, never putting an empty read. After
    `SIGTERM`, within `LOG_POLL_SECONDS`, it reads the file once more, puts what it finds, and
    returns, even if something still writes to the file. The handler only sets a flag: one that
    took a lock could find it held by the interrupted code and wait for ever. The file is read in
    binary, as pytest-embedded's forwarder reads it: a UTF-8 sequence may straddle the end of what
    has been written so far. `ready` is set once the handler is in place: a `SIGTERM` before that
    would end the process without the last read.

    `parent` is the pid of the process that started it, pytest's. A read that finds nothing new
    also compares it with `os.getppid()`: once they differ the parent has died without its
    teardown, and nobody will send `SIGTERM`. The forwarder then reads the file once more, puts what
    it finds, ends the `MessageQueueManager` that holds `msg_queue` (`end_manager`) and returns."""
    stopping = False
    orphaned = False

    def stop(_signum: int, _frame: object) -> None:
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    if ready is not None:
        ready.set()

    def put(data: bytes) -> bool:
        try:
            msg_queue.put(data)  # type: ignore[no-untyped-call]
        except Exception:  # the queue is closed
            return False
        return True

    with open(logfile, "rb") as log:
        while not stopping:
            data = log.read()
            if data:
                if not put(data):
                    return
            elif parent is not None and os.getppid() != parent:
                orphaned = True
                break
            else:
                time.sleep(LOG_POLL_SECONDS)
        data = log.read()
        if data:
            put(data)
    if orphaned:
        end_manager(msg_queue)


def end_manager(msg_queue: "MessageQueue") -> None:
    """Asks the server process of the `MessageQueueManager` that `msg_queue` is a proxy of to shut
    down, as `BaseManager.shutdown` does in the process that started it. pytest-embedded starts one
    for the session (its `_mp_manager` fixture) and shuts it down at the end of the session; a
    pytest that died before then leaves it, and the dut's listener blocked on its queue, for good.
    The proxy's `_token` and `_authkey` are where `multiprocessing` keeps the server's address and
    key; without them, or without a server to answer, this does nothing."""
    token = getattr(msg_queue, "_token", None)
    authkey = getattr(msg_queue, "_authkey", None)
    if token is None:
        return
    with contextlib.suppress(Exception):
        connection = multiprocessing.connection.Client(token.address, authkey=authkey)
        try:
            multiprocessing.managers.dispatch(connection, None, "shutdown")  # type: ignore[attr-defined]
        finally:
            connection.close()


class LogForwarder(SpawnProcess):
    """The process that copies the runner's log file to `msg_queue`, in place of pytest-embedded's
    `_PopenRedirectProcess`, which reads the file in a loop without a pause. `ready` is set once
    its `SIGTERM` handler is in place, after the process's imports. It ends by itself when the
    process that made it dies (`_forward_log`)."""

    def __init__(self, msg_queue: "MessageQueue", logfile: str) -> None:
        self.ready = get_context("spawn").Event()
        super().__init__(
            target=_forward_log, args=(msg_queue, logfile, self.ready, os.getpid()), daemon=True
        )
