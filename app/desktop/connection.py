"""One watch on the line to the Site Server, shared by the whole window.

Every request reports whether the server answered. The watch alone decides:
one missed answer makes it look at once, a second one in a row says the server
cannot be reached. Page timers rest meanwhile, and when the server is back the
open page is read once.
"""

from __future__ import annotations

import time

from PySide6.QtCore import QObject, QTimer, Signal

CONNECTED, RECONNECTING, OFFLINE = "connected", "reconnecting", "offline"
EVERY_MS = 5000                          # while all is well
AGAIN_SECONDS = (2, 3, 5, 10, 15)        # after a miss: soon, then less often, never longer than this
LOOK_SECONDS = 3                         # how long one look may take

_current: "ConnectionMonitor | None" = None


def current() -> "ConnectionMonitor | None":
    return _current


def resting() -> bool:
    """True while pages should not ask the server anything by themselves."""
    return _current is not None and _current.resting


class ConnectionMonitor(QObject):
    changed = Signal(str)           # the new state
    answered = Signal(object)       # what /health/live said
    returned = Signal()             # the server answers again
    signed_out = Signal()           # this sign-in has ended (told once)
    _missed = Signal()
    _refused = Signal(str)

    def __init__(self, look, parent=None, *, now=time.monotonic):
        """``look(done, failed)`` asks the server once, off the screen thread."""
        super().__init__(parent)
        self._look, self._now = look, now
        self.state, self.misses, self.ended = CONNECTED, 0, False
        self.next_look = 0.0
        self._looking = False
        self._ended_token = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.look)
        # Requests report from their own threads; these signals bring it to the screen thread.
        self._missed.connect(self._on_missed)
        self._refused.connect(self._on_refused)

    # ---- told by the API client, from any thread ----
    def request_missed(self) -> None:
        self._missed.emit()

    def session_refused(self, token: str) -> None:
        self._refused.emit(token)

    # ---- the watch ----
    def start(self) -> None:
        global _current
        _current = self
        self._timer.start(0)

    def stop(self) -> None:
        global _current
        self._timer.stop()
        if _current is self:
            _current = None

    @property
    def resting(self) -> bool:
        return self.ended or self.state != CONNECTED

    def look(self) -> None:
        if self._looking:
            return
        self._timer.stop()
        self._looking = True
        self._look(self._yes, self._no)

    def seconds_to_next(self) -> int:
        return max(0, round(self.next_look - self._now()))

    def _again(self, seconds: float) -> None:
        self.next_look = self._now() + seconds
        self._timer.start(int(seconds * 1000))

    def _yes(self, live) -> None:
        self._looking = False
        back = self.state != CONNECTED
        self.misses, self.state = 0, CONNECTED
        self._again(EVERY_MS / 1000)
        self.answered.emit(live)
        if back:
            self.changed.emit(CONNECTED)
            if not self.ended:
                self.returned.emit()

    def _no(self, *_reason) -> None:
        self._looking = False
        self._again(AGAIN_SECONDS[min(self.misses, len(AGAIN_SECONDS) - 1)])
        self.misses += 1
        self.state = OFFLINE if self.misses > 1 else RECONNECTING
        self.changed.emit(self.state)

    def _on_missed(self) -> None:
        if self.state == CONNECTED:
            self.look()                 # one slow answer is not an outage: look before saying so

    def _on_refused(self, token: str) -> None:
        if token == self._ended_token:
            return                      # three pages found out at once: one sign-in
        self._ended_token, self.ended = token, True
        self.signed_out.emit()

    def signed_in(self) -> None:
        self.ended = False


class PageTimer(QTimer):
    """A page's own repeat. It rests while the server cannot be reached or nobody is signed in."""

    def __init__(self, parent, every_ms: int, work):
        super().__init__(parent)
        self.setInterval(every_ms)
        self._work = work
        self.timeout.connect(self._tick)

    def _tick(self) -> None:
        if not resting():
            self._work()
