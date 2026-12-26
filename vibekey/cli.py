"""The `vibekey` command: probe, events, leds, calibrate. Other programs can add their own subcommands
(`main(extend=...)`), e.g. a service that adds `run`."""

from __future__ import annotations

import argparse
import json
import logging
import sys
import threading
import time
from typing import Callable

from . import __version__
from .link import Link
from .protocol import (CONTROLS, HEARTBEAT, LED_NAMES, Lighting, Q_BATTERY, Q_KEY_VERSION, Q_LIGHTING, Q_ONLINE,
                       Q_RECEIVER_VERSION, is_frame, parse_battery, parse_online, parse_version)
from .transport import BtReceiver, Receiver, find_device, open_device


def open_or_exit() -> Receiver:
    found = find_device()
    if not found:
        sys.exit("no AU05 found: neither the dongle nor the key unit over Bluetooth (is it on and paired?)")
    kind, where = found
    try:
        return open_device(kind, where)
    except PermissionError:
        sys.exit(f"no permission on {where[1]}: the udev uaccess rule is not active (see README.md)")
    except OSError as e:
        sys.exit(f"cannot open the AU05 over {kind}: {e}")


def cmd_probe(args) -> int:
    rx = open_or_exit()
    try:
        rx.send(HEARTBEAT)

        def ask(label, req, match, fmt):
            f = rx.request(req, match, 1.0)
            print(f"{label:<22} {fmt(f) if f else 'no reply (key unit asleep or off?)'}")

        ask("heartbeat echo", HEARTBEAT, lambda f: f[:5] == HEARTBEAT, lambda f: "ok")
        ask("key unit online", Q_ONLINE, lambda f: parse_online(f) is not None, lambda f: str(parse_online(f)))
        if isinstance(rx, BtReceiver):
            print(f"{'link':<22} Bluetooth (serial port)")
        ask("receiver firmware", Q_RECEIVER_VERSION, lambda f: is_frame(f, 0x06, 0x02, 0x03, 0x11), parse_version)
        ask("key unit firmware", Q_KEY_VERSION, lambda f: is_frame(f, 0x01, 0x04, 0x04, 0x11), parse_version)
        ask("battery", Q_BATTERY, lambda f: is_frame(f, 0x01, 0x01, 0x02, 0x11), lambda f: str(parse_battery(f)))
        ask("lighting", Q_LIGHTING, lambda f: Lighting.from_frame(f) is not None, lambda f: Lighting.from_frame(f).describe())
    finally:
        rx.close()
    return 0


def event_line(t: float, idx: int, pressed: bool, as_json: bool = False) -> str:
    if as_json:
        return json.dumps({"t": round(t, 3), "control": CONTROLS[idx], "pressed": pressed})
    return f"{t:6.2f}s {CONTROLS[idx]:<11} {'down' if pressed else 'up'}"


def _with_link(args, body: Callable[[Link], None]) -> int:
    rx = open_or_exit()
    t0 = time.monotonic()
    link = Link(rx, lambda i, p: print(event_line(time.monotonic() - t0, i, p, getattr(args, "json", False)), flush=True))
    try:
        link.start()
        print(f"vendor mode on; key unit online={link.key_online}; Ctrl-C to hand control back", file=sys.stderr)
        body(link)
        end = time.monotonic() + args.seconds if args.seconds else None
        while end is None or time.monotonic() < end:
            link.step(0.1)
    except KeyboardInterrupt:
        pass
    finally:
        link.stop(restore=not getattr(args, "keep", False))
        rx.close()
    return 0


def cmd_events(args) -> int:
    return _with_link(args, lambda link: None)


def cmd_leds(args) -> int:
    kinds = [None] + [LED_NAMES[n] for n in args.kinds]
    return _with_link(args, lambda link: link.set_leds(kinds))


def cmd_calibrate(args) -> int:
    """How many wheel frames does one click send? Turn 5 clicks one way, then press the wheel."""
    rx = open_or_exit()
    frames: dict[int, int] = {}
    done = threading.Event()

    def on_event(idx: int, pressed: bool) -> None:
        if idx in (4, 5):
            frames[idx] = frames.get(idx, 0) + 1
        elif idx == 3 and pressed:
            done.set()

    link = Link(rx, on_event)
    try:
        link.start()
        print("Turn the wheel exactly 5 clicks in ONE direction, then press the wheel.", file=sys.stderr)
        while not done.is_set():
            link.step(0.1)
    except KeyboardInterrupt:
        return 1
    finally:
        link.stop(restore=False)
        rx.close()
    total = sum(frames.values())
    print(f"{total} frames for 5 clicks = {total / 5:.1f} per click -> {max(1, round(total / 5))} wheel frames per detent")
    return 0


def add_commands(sub) -> None:
    sub.add_parser("probe", help="read-only device report").set_defaults(fn=cmd_probe)
    e = sub.add_parser("events", help="print control events (hands control back on exit)")
    e.add_argument("--seconds", type=float, default=0)
    e.add_argument("--json", action="store_true", help="one JSON object per line: {t, control, pressed}")
    e.set_defaults(fn=cmd_events)
    le = sub.add_parser("leds", help="set key2 key3 knob effects, e.g. off solid breathe")
    le.add_argument("kinds", nargs=3, choices=sorted(LED_NAMES))
    le.add_argument("--seconds", type=float, default=0)
    le.add_argument("--keep", action="store_true", help="do not restore the stored lighting on exit")
    le.set_defaults(fn=cmd_leds)
    sub.add_parser("calibrate", help="measure wheel frames per click").set_defaults(fn=cmd_calibrate)


def main(argv: list[str] | None = None, *, prog: str = "vibekey", description: str | None = None,
         extend: Callable | None = None) -> int:
    p = argparse.ArgumentParser(prog=prog, description=description or "Ulanzi Vibe Key AU05: probe, events, LEDs")
    p.add_argument("-v", "--verbose", action="store_true")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)
    add_commands(sub)
    if extend:
        extend(sub)
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO, format="%(levelname)s %(message)s")
    return args.fn(args)
