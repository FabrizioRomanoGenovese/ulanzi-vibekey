"""The AU05's microphone, for push-to-talk dictation: which PulseAudio / PipeWire source is it, and
making it the default source for a while. Needs `pactl` (pulseaudio, or pipewire-pulse)."""

from __future__ import annotations

import subprocess

from .transport import bt_addresses


def pactl(*args: str) -> str:
    """Run `pactl`; its stdout, or "" if it is missing or hangs."""
    try:
        return subprocess.run(["pactl", *args], capture_output=True, text=True, timeout=3).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def pick_source(listing: str, bt_addrs: list[str]) -> str | None:
    """The AU05 mic in `pactl list short sources`: the dongle's UAC1 source ("AU05" in its name), or,
    over Bluetooth, the Handsfree input named after the unit's address (bluez_input.AA:BB:CC:...).
    Bluetooth first: when the unit is paired, a plugged-in dongle hears nothing."""
    names = [cols[1] for cols in (line.split("\t") for line in listing.splitlines())
             if len(cols) > 1 and "monitor" not in cols[1]]
    for addr in bt_addrs:
        for name in names:
            if name.startswith("bluez_input.") and (addr in name.upper() or addr.replace(":", "_") in name.upper()):
                return name
    return next((name for name in names if "AU05" in name), None)


def mic_source() -> str | None:
    """Name of the AU05's microphone source right now, or None."""
    return pick_source(pactl("list", "short", "sources"), bt_addresses())


def default_source() -> str:
    return pactl("get-default-source").strip()


def set_default_source(name: str) -> None:
    pactl("set-default-source", name)
