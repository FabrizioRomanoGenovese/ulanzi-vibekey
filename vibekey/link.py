"""One live connection to the unit: heartbeat, vendor mode, LEDs, standby. Single-threaded: call `step()`."""

from __future__ import annotations

import logging
import time

from .protocol import (HEARTBEAT, KIND, OFF, WORK, Lighting, Q_LIGHTING, Q_ONLINE, host_online, is_frame,
                       parse_event, parse_online, parse_online_notice)
from .transport import DeviceGone, Receiver

log = logging.getLogger("vibekey.link")


class Link:
    """One live connection: heartbeat, vendor mode, LEDs. Single-threaded; call step()."""

    HEARTBEAT_EVERY = 0.8
    STANDBY_POLL = 5.0  # while asleep: how often to ask the dongle whether the key unit is back

    def __init__(self, rx: Receiver, on_event=None, on_state=None):
        self.rx = rx
        self.on_event = on_event or (lambda idx, pressed: None)
        self.on_state = on_state or (lambda state: None)  # "standby" / "awake"
        self.standing_by = False
        self.last_activity = time.monotonic()  # the last key event received from the unit, nothing else
        self._std_mark = 0
        self._seen_offline = False
        self._last_poll = 0.0
        self.key_online = False
        self.lighting: Lighting | None = None
        self.orig: Lighting | None = None
        self.want: list[int | None] = [None] * 4  # desired effect per light; None = leave alone
        self._applied: list[int | None] = [None] * 4
        self._last_hb = 0.0
        self._last_echo = time.monotonic()
        self._last_light_try = 0.0

    # -- startup / shutdown

    def start(self) -> None:
        self.rx.send(HEARTBEAT)
        echo = self.rx.request(HEARTBEAT, lambda f: f[:5] == HEARTBEAT, 1.0)
        if echo is None:
            raise DeviceGone("receiver did not echo the heartbeat")
        f = self.rx.request(Q_ONLINE, lambda f: parse_online(f) is not None, 1.0)
        self.key_online = bool(f and parse_online(f))
        self.rx.send(host_online(True))
        self._last_hb = time.monotonic()
        self._read_lighting()

    def stop(self, restore: bool = True) -> None:
        try:
            if restore and self.orig and self.lighting:
                self._restore_lighting()
            self.rx.send(host_online(False))
        except DeviceGone:
            pass

    # -- standby: let the key unit sleep

    def standby(self) -> None:
        """LEDs dark, heartbeat stopped, control handed back: what the unit does without any software,
        so it can go to sleep on its own. A press, the unit coming online, or it typing wakes us."""
        if self.standing_by:
            return
        if self.key_online and self.lighting:
            self.set_leds([None, OFF, OFF, OFF])
            self._apply_leds()
        self.rx.send(host_online(False))
        self.standing_by = True
        self._std_mark = self.rx.std_reports
        self._seen_offline = not self.key_online
        self._last_poll = time.monotonic()
        log.info("standby: no heartbeat, control handed back")
        self.on_state("standby")

    def resume(self) -> None:
        if not self.standing_by:
            return
        now = time.monotonic()
        self.standing_by = False
        self.last_activity = self._last_echo = now
        self._last_hb = now
        self.key_online = True
        self._applied = [None] * 4  # the LEDs are rewritten
        self.rx.send(HEARTBEAT)
        self.rx.send(host_online(True))
        log.info("awake")
        self.on_state("awake")

    def _standby_step(self, timeout: float) -> None:
        for f in self.rx.pump(timeout):
            self._handle(f)
        if not self.standing_by:
            return
        if self.rx.std_reports != self._std_mark:  # it typed: it is awake
            self.resume()
            return
        now = time.monotonic()
        if getattr(self.rx, "poll_in_standby", True) and now - self._last_poll >= self.STANDBY_POLL:
            self._last_poll = now
            f = self.rx.request(Q_ONLINE, lambda f: parse_online(f) is not None, 0.5)
            online = bool(f and parse_online(f))
            if not online:
                self._seen_offline = True  # it went to sleep
            elif self._seen_offline:  # offline -> online: somebody woke it
                self.resume()

    def _read_lighting(self) -> None:
        self._last_light_try = time.monotonic()
        f = self.rx.request(Q_LIGHTING, lambda f: is_frame(f, 0x01, 0x0B, 0x88, 0x11), 0.6)
        rec = Lighting.from_frame(f) if f else None
        if rec:
            self.lighting = rec
            if self.orig is None:
                self.orig = rec.copy()
            self._applied = [None] * 4

    # -- LEDs (effects only; light 0 never lights in Active mode, so it is not written)

    def set_leds(self, kinds: list[int | None]) -> None:
        self.want = list(kinds)

    def _apply_leds(self) -> None:
        rec = self.lighting
        if not rec or self.want == self._applied:
            return
        frames: list[bytes] = []
        if rec.mode != 2:
            rec.mode = 2
            frames.append(rec.write_frame(0x01, 0))
            self._applied = [None] * 4
        for i, want in enumerate(self.want):
            if want is None or i == 0 or want == self._applied[i]:
                continue
            light = rec.lights[i]
            if want != OFF and light[WORK] != 255:  # keep it lit instead of timing out
                light[WORK] = 255
                frames.append(rec.write_frame(0x08, i))
            light[KIND] = want
            frames.append(rec.write_frame(0x04, i))
        for fr in frames:
            self.rx.send(fr)
            time.sleep(0.02)
        self._applied = list(self.want)

    def _restore_lighting(self) -> None:
        rec, orig = self.lighting, self.orig
        for i in range(1, 4):
            if rec.lights[i][WORK] != orig.lights[i][WORK]:
                rec.lights[i][WORK] = orig.lights[i][WORK]
                self.rx.send(rec.write_frame(0x08, i))
            if rec.lights[i][KIND] != orig.lights[i][KIND]:
                rec.lights[i][KIND] = orig.lights[i][KIND]
                self.rx.send(rec.write_frame(0x04, i))
            time.sleep(0.02)
        if rec.mode != orig.mode:
            rec.mode = orig.mode
            self.rx.send(rec.write_frame(0x01, 0))
        time.sleep(0.05)

    # -- main loop body

    def step(self, timeout: float = 0.1) -> None:
        if self.standing_by:
            self._standby_step(timeout)
            return
        now = time.monotonic()
        if now - self._last_hb >= self.HEARTBEAT_EVERY:
            self.rx.send(HEARTBEAT)
            self._last_hb = now
        for f in self.rx.pump(timeout):
            self._handle(f)
        now = time.monotonic()
        if now - self._last_echo > 10:
            raise DeviceGone("no heartbeat echo for 10 s")
        if self.lighting is None and self.key_online and now - self._last_light_try > 2:
            self._read_lighting()
        if self.key_online:
            self._apply_leds()

    def _handle(self, f: bytes) -> None:
        if f[:5] == HEARTBEAT:
            self._last_echo = time.monotonic()
            return
        ev = parse_event(f)
        if ev:
            self.resume()
            self.last_activity = time.monotonic()
            if not self.key_online:
                self.key_online = True
                self._applied = [None] * 4
            self.on_event(*ev)
            return
        on = parse_online_notice(f)
        if on is not None:
            log.info("key unit %s", "online" if on else "offline")
            self.key_online = on
            self._applied = [None] * 4  # LEDs must be rewritten after it wakes
            if self.standing_by:
                if on and self._seen_offline:
                    self.resume()
                elif not on:
                    self._seen_offline = True
                return
            if on:
                self.rx.send(host_online(True))
            return
        log.debug("frame %s", f[:28].hex())
