"""The lane decision loop: barrier decisions run beside the main event loop.

An entry or exit decision reads and writes the site database many times (the
visitor's entitlement, look-alike plates, the visit, the receipt, the command
claim, the access decision) between its awaits for the printer and the barrier.
Those database calls are synchronous. On the Site Service's main event loop,
which also serves live video, the screens and the API, a slow answer froze all
of them: on an Edge Node the database is across the network, and a lock wait
lasts up to the 15 s statement timeout.

Decisions therefore run on their own event loop in one background thread. The
caller keeps its Session and rows and simply awaits; it must not touch that
Session until the decision returns (awaiting guarantees it, the same rule as
``app.db.run_db``). Decisions still interleave with each other exactly as they
did on the main loop: one thread, so their synchronous steps never overlap.

Nothing on the decision path may use an asyncio object that belongs to the main
loop (a lock, an event, a future, a cached async client). The barrier, LED,
board and camera-host clients open their connections per loop.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging
import threading
import time
from typing import Any, Awaitable

from app.services import metrics

log = logging.getLogger("smartpark.decision_loop")

_lock = threading.Lock()
_loop: asyncio.AbstractEventLoop | None = None
_thread: threading.Thread | None = None


def _run(loop: asyncio.AbstractEventLoop, ready: threading.Event) -> None:
    asyncio.set_event_loop(loop)
    ready.set()
    try:
        loop.run_forever()
    finally:
        try:
            pending = asyncio.all_tasks(loop)
            for task in pending:
                task.cancel()
            if pending:
                loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
        finally:
            loop.close()


def decision_loop() -> asyncio.AbstractEventLoop:
    """The running decision loop, started on first use."""
    global _loop, _thread
    with _lock:
        if _loop is not None and _thread is not None and _thread.is_alive() and not _loop.is_closed():
            return _loop
        loop = asyncio.new_event_loop()
        ready = threading.Event()
        thread = threading.Thread(target=_run, args=(loop, ready), name="zirp-lane-decisions", daemon=True)
        thread.start()
        ready.wait(5.0)
        _loop, _thread = loop, thread
        return loop


def running() -> bool:
    return _loop is not None and _thread is not None and _thread.is_alive() and not _loop.is_closed()


def on_decision_thread() -> bool:
    return _thread is not None and threading.current_thread() is _thread


async def decide(coro: Awaitable[Any]) -> Any:
    """Run one lane decision on the decision loop and return its result.

    Cancelling the caller cancels the decision, and the caller waits until the
    decision task has really finished (not merely been asked to stop), so the
    shared Session is never used by both threads.
    """
    if on_decision_thread():
        return await coro                     # already there (nested call)
    main = asyncio.get_running_loop()
    loop = decision_loop()
    context = contextvars.copy_context()      # the caller's log and trace fields
    outcome: asyncio.Future = main.create_future()
    holder: dict[str, asyncio.Task] = {}
    started = time.monotonic()

    def deliver(task: asyncio.Task) -> None:  # on the main loop
        if outcome.done():
            return
        if task.cancelled():
            outcome.cancel()
        elif task.exception() is not None:
            outcome.set_exception(task.exception())
        else:
            outcome.set_result(task.result())

    def finished(task: asyncio.Task) -> None:  # on the decision loop
        metrics.decision_ended(time.monotonic() - started, ok=not task.cancelled() and task.exception() is None)
        with contextlib.suppress(RuntimeError):  # main loop already closed
            main.call_soon_threadsafe(deliver, task)

    def start() -> None:                       # on the decision loop
        metrics.decision_started()
        task = loop.create_task(coro, context=context)
        holder["task"] = task
        task.add_done_callback(finished)

    def cancel() -> None:                      # on the decision loop, always after start()
        task = holder.get("task")
        if task is not None:
            task.cancel()

    loop.call_soon_threadsafe(start)
    try:
        return await asyncio.shield(outcome)
    except asyncio.CancelledError:
        if outcome.done():
            raise                              # the decision itself was cancelled
        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(cancel)
        with contextlib.suppress(BaseException):
            await asyncio.shield(outcome)
        raise


def stop(timeout: float = 5.0) -> None:
    """Stop the decision loop (Site Service shutdown); in-flight decisions are cancelled."""
    global _loop, _thread
    with _lock:
        loop, thread = _loop, _thread
        _loop = _thread = None
    if loop is None or thread is None:
        return
    with contextlib.suppress(RuntimeError):
        loop.call_soon_threadsafe(loop.stop)
    thread.join(timeout)
    if thread.is_alive():
        log.warning("lane decision loop did not stop within %.0f s", timeout)


def runs_on_decision_loop(method):
    """Decorator for an ``async def`` that makes a lane decision: it runs on the decision loop."""
    from functools import wraps

    @wraps(method)
    async def wrapper(*args, **kwargs):
        return await decide(method(*args, **kwargs))

    wrapper.__runs_on_decision_loop__ = True
    return wrapper
