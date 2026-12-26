"""The Ulanzi Vibe Key AU05's vendor protocol: pure functions, no I/O.

Frames are 64 bytes, each 8-byte block TEA-ECB "encrypted" with one fixed key that every unit shares
(obfuscation, not security). Requests are plain byte strings (`HEARTBEAT`, `Q_BATTERY`, ...); replies
are parsed with the `parse_*` functions. See docs/PROTOCOL.md.
"""

from __future__ import annotations

import struct

REPORT_ID = 0x55
PLAIN_LEN = 64  # plaintext frame length
WIRE_LEN = 64  # report ID + first 63 ciphertext bytes
DECRYPTED_LEN = 56  # only 7 whole blocks of a received frame decrypt

_KEY = struct.unpack("<4I", bytes.fromhex("caba a5ca 6d8a 2abc ba9e 5aca ca8b b89b".replace(" ", "")))
_M = 0xFFFFFFFF
_DELTA = 0x9E3779B9


def _mix_a(v: int, s: int, ka: int, kb: int) -> int:
    return (((v << 4) + ka) & _M) ^ ((v + s) & _M) ^ (((v >> 5) + kb) & _M)


def tea_encrypt_block(block: bytes) -> bytes:
    v0, v1 = struct.unpack("<2I", block)
    k0, k1, k2, k3 = _KEY
    s = 0
    for _ in range(32):
        s = (s + _DELTA) & _M
        v0 = (v0 + _mix_a(v1, s, k0, k1)) & _M
        v1 = (v1 + _mix_a(v0, s, k2, k3)) & _M
    return struct.pack("<2I", v0, v1)


def tea_decrypt_block(block: bytes) -> bytes:
    v0, v1 = struct.unpack("<2I", block)
    k0, k1, k2, k3 = _KEY
    s = (_DELTA * 32) & _M
    for _ in range(32):
        v1 = (v1 - _mix_a(v0, s, k2, k3)) & _M
        v0 = (v0 - _mix_a(v1, s, k0, k1)) & _M
        s = (s - _DELTA) & _M
    return struct.pack("<2I", v0, v1)


def encode_request(req: bytes) -> bytes:
    """Plaintext request (<= 64 bytes, zero padded) -> 64-byte hidraw report."""
    if len(req) > PLAIN_LEN:
        raise ValueError("request too long")
    plain = req.ljust(PLAIN_LEN, b"\0")
    ct = b"".join(tea_encrypt_block(plain[i:i + 8]) for i in range(0, PLAIN_LEN, 8))
    return bytes([REPORT_ID]) + ct[:WIRE_LEN - 1]


def decode_report(wire: bytes) -> bytes:
    """hidraw report (64 B with 0x55, or 63 B without) -> 56 plaintext bytes."""
    if len(wire) == WIRE_LEN and wire[0] == REPORT_ID:
        wire = wire[1:]
    elif len(wire) != WIRE_LEN - 1:
        raise ValueError(f"bad report length {len(wire)}")
    return b"".join(tea_decrypt_block(wire[i:i + 8]) for i in range(0, DECRYPTED_LEN, 8))


HEARTBEAT = bytes([0x06, 0x01, 0x23, 0x00, 0x01])  # the receiver echoes it back
Q_ONLINE = bytes([0x06, 0x03, 0x0A, 0x01])  # receiver: is the key unit online
Q_RECEIVER_VERSION = bytes([0x06, 0x02, 0x03, 0x01])
Q_KEY_VERSION = bytes([0x01, 0x04, 0x04, 0x01])
Q_BATTERY = bytes([0x01, 0x01, 0x02, 0x01])
Q_LIGHTING = bytes([0x01, 0x0B, 0x88, 0x01])


def host_online(on: bool) -> bytes:
    return bytes([0x01, 0x01, 0x10, 0x00, 0x03 if on else 0x00])


def q_key_slot(slot: int) -> bytes:
    return bytes([0x01, 0x06, 0x50, 0x01, slot])


def is_frame(f: bytes, cmd: int, group: int, op: int, access: int) -> bool:
    return len(f) >= 4 and f[0] & 0x1F == cmd and f[1] == group and f[2] == op and f[3] == access


def parse_online(f: bytes) -> bool | None:
    return bool(f[4]) if is_frame(f, 0x06, 0x03, 0x0A, 0x11) and f[4] <= 1 else None


def parse_version(f: bytes) -> str | None:
    return ".".join(str(b) for b in f[10:13]) if len(f) >= 13 and f[3] == 0x11 else None


def parse_battery(f: bytes) -> dict | None:
    if not is_frame(f, 0x01, 0x01, 0x02, 0x11) or len(f) < 11:
        return None
    return {"mv": int.from_bytes(f[4:6], "little"), "pct": int.from_bytes(f[6:8], "little"), "charging": bool(f[10])}


CONTROLS = ("key1", "key2", "key3", "knob", "knob_right", "knob_left")


def parse_event(f: bytes) -> tuple[int, bool] | None:
    """Vendor control event `8b 10 <action> <pressed> <index>` -> (index, pressed)."""
    if len(f) < 5 or f[0] & 0x1F != 0x0B or f[1] != 0x10 or f[3] > 1 or f[4] >= len(CONTROLS):
        return None
    return f[4], bool(f[3])


def parse_online_notice(f: bytes) -> bool | None:
    """Unsolicited `0b 0b <bit0>`: the key unit woke up / went away."""
    return bool(f[2] & 1) if len(f) >= 3 and f[0] & 0x1F == 0x0B and f[1] == 0x0B else None


OFF, SOLID, BREATHE = 0, 1, 2
LED_NAMES = {"off": OFF, "solid": SOLID, "breathe": BREATHE}
KIND, WORK, LEVEL, BREATH_BR, SOLID_BR = range(5)  # per-light fields


class Lighting:
    """The 4-light record (key 1, key 2, key 3, knob). Writes carry the whole record."""

    def __init__(self, mode: int, brightness: int, lights: list[list[int]]):
        self.mode, self.brightness, self.lights = mode, brightness, lights

    @classmethod
    def from_frame(cls, f: bytes) -> Lighting | None:
        if not is_frame(f, 0x01, 0x0B, 0x88, 0x11) or len(f) < 28:
            return None
        return cls(f[6], f[7], [list(f[8 + 5 * i:13 + 5 * i]) for i in range(4)])

    def copy(self) -> Lighting:
        return Lighting(self.mode, self.brightness, [list(light) for light in self.lights])

    def write_frame(self, mask: int, focus: int) -> bytes:
        """mask: 1 mode, 2 brightness, 4 effect, 8 work time, 0x20/0x40 brightnesses."""
        body = bytes([0x01, 0x0B, 0x88, 0x04, mask, focus, self.mode, self.brightness])
        return body + bytes(b for light in self.lights for b in light)

    def describe(self) -> str:
        names = {OFF: "off", SOLID: "solid", BREATHE: "breathe"}
        lights = ", ".join(f"{n}={names.get(light[KIND], light[KIND])}/work{light[WORK]}"
                           for n, light in zip(("key1", "key2", "key3", "knob"), self.lights))
        return f"mode={self.mode} (0 off, 1 on, 2 active) brightness={self.brightness} | {lights}"


