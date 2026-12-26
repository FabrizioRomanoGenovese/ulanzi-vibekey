"""Run forever: find the unit (dongle or Bluetooth), connect, hand its events to your code, show your LEDs,
let it sleep when idle, and reconnect when it comes back. This is the loop a service wants."""

from __future__ import annotations

import logging
import signal
import threading
import time
from typing import Callable, Protocol

from .link import Link
from .transport import DeviceGone, find_device, open_device

log = logging.getLogger("vibekey.service")


class Handler(Protocol):
    """What `serve` needs from you. All three are called from the thread that runs `serve`
    (`device_event` from inside `Link.step`), so keep them quick."""

    def device_event(self, idx: int, pressed: bool) -> None:
        """A control moved. `idx` indexes `vibekey.CONTROLS`. The wheel only ever reports steps (pressed=True)."""

    def leds(self) -> list[int | None]:
        """The effect wanted on each of the four lights (`OFF` / `SOLID` / `BREATHE`, or None to leave it).
        Light 0 (key 1) cannot be lit in the mode the unit runs in; it is ignored."""

    def device_lost(self) -> None:
        """The unit went away, or is about to be let go to sleep: forget anything waiting for a release."""


def serve(handler: Handler, *, idle_minutes: float = 10, exit_when_absent: int = 0,
          stop: threading.Event | None = None, on_state: Callable[[str], None] | None = None) -> int:
    """Drive `handler` until `stop` is set (Ctrl-C / SIGTERM if you give none). Returns 0.

    idle_minutes     no key event from the unit for this long: LEDs dark, heartbeat stopped, so the unit can
                     sleep. Any press wakes it. 0 = never.
    exit_when_absent give up (return) after this many seconds without a dongle or Bluetooth link; 0 = wait
                     forever. Pair it with a udev rule that starts the service when the unit appears.
    on_state         called with "standby" / "awake".
    """
    if stop is None:
        stop = threading.Event()
        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, lambda *_: stop.set())
    absent_since: float | None = None
    while not stop.is_set():
        found = find_device()
        if not found:
            absent_since = absent_since or time.monotonic()
            if exit_when_absent and time.monotonic() - absent_since > exit_when_absent:
                log.info("no dongle and no Bluetooth link for %ds, exiting (udev starts me again)", exit_when_absent)
                return 0
            stop.wait(0.5)
            continue
        absent_since = None
        kind, where = found
        try:
            rx = open_device(kind, where)
        except OSError as e:  # Bluetooth: the HID side is up a moment before the serial port answers
            log.warning("cannot open the AU05 over %s (%s): %s", kind, where[1], e)
            stop.wait(2)
            continue
        link = Link(rx, handler.device_event, on_state=on_state)
        idle_s = idle_minutes * 60
        try:
            link.start()
            log.info("connected over %s: key unit %s", kind, "online" if link.key_online else "asleep (press a key)")
            while not stop.is_set():
                if not link.standing_by:
                    if idle_s and time.monotonic() - link.last_activity > idle_s:
                        handler.device_lost()  # drop anything held before sleeping
                        link.standby()
                    else:
                        link.set_leds(handler.leds())
                link.step(0.1)
        except DeviceGone as e:
            log.warning("%s went away: %s", rx.label, e)
        finally:
            handler.device_lost()
            link.stop()
            rx.close()
    return 0
