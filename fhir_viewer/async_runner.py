"""Run slow work in background threads and deliver results on the caller's thread.

No GUI code lives here, so it can be tested without a window. The GUI calls `drain()` from
its own main loop; callbacks therefore always run on the main thread, where touching widgets
is safe.

Stale answers: work can be tagged with a token from a named *channel*. Starting newer work on
a channel (`next_token(channel)`) makes older answers on THAT channel get dropped when they
arrive. Channels are independent, so a newer search replaces an older search but does not
cancel a patient record the user asked for in the meantime.
"""
from __future__ import annotations

import queue
import threading
from typing import Callable

DEFAULT_CHANNEL = "default"


class AsyncRunner:
    def __init__(self):
        self._results: queue.Queue = queue.Queue()
        self._tokens: dict[str, int] = {}

    def next_token(self, channel: str = DEFAULT_CHANNEL) -> int:
        """Call when the user moves on: older answers on this channel become stale."""
        self._tokens[channel] = self._tokens.get(channel, 0) + 1
        return self._tokens[channel]

    def current_token(self, channel: str = DEFAULT_CHANNEL) -> int:
        return self._tokens.get(channel, 0)

    @property
    def token(self) -> int:
        return self.current_token()

    def submit(self, work: Callable, on_ok: Callable, on_error: Callable,
               token: int | None = None, *, channel: str = DEFAULT_CHANNEL) -> None:
        def worker():
            try:
                outcome = (True, work())
            except Exception as error:  # reported to the main thread, never swallowed
                outcome = (False, error)
            self._results.put((channel, token, outcome, on_ok, on_error))

        threading.Thread(target=worker, daemon=True).start()

    def drain(self) -> int:
        """Deliver every finished result (call from the main thread). Returns how many
        callbacks ran; stale answers are dropped."""
        delivered = 0
        while True:
            try:
                channel, token, (ok, value), on_ok, on_error = self._results.get_nowait()
            except queue.Empty:
                return delivered
            if token is not None and token != self._tokens.get(channel, 0):
                continue
            (on_ok if ok else on_error)(value)
            delivered += 1
