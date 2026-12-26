"""Finding the AU05 and talking to it: the 2.4 GHz USB dongle (two hidraw nodes) or the key unit
itself over Bluetooth (RFCOMM serial port). Both give the same plaintext frames, so `Link` does not care.
"""

from __future__ import annotations

import glob
import logging
import os
import select
import socket
import time

from .protocol import PLAIN_LEN, decode_report, encode_request, tea_decrypt_block, tea_encrypt_block

log = logging.getLogger("vibekey.transport")


class DeviceGone(Exception):
    """The unit or its dongle went away (or stopped answering)."""


USB_HID_ID = "HID_ID=0003:0000FFF1:000000DD"  # the 2.4 GHz dongle
BT_HID_ID = "HID_ID=0005:0000FFF1:000000DC"  # the key unit itself, paired over Bluetooth
BT_SPP_CHANNEL = 1  # RFCOMM channel of its "SPP" service (sdptool browse); stdlib has no SDP client


def _hidraw_nodes(hid_id: str):
    """(node, uevent text, report descriptor) of every hidraw device with this HID_ID."""
    for d in sorted(glob.glob("/sys/class/hidraw/hidraw*")):
        try:
            with open(f"{d}/device/uevent") as fh:
                uevent = fh.read()
            if hid_id not in uevent:
                continue
            with open(f"{d}/device/report_descriptor", "rb") as fh:
                desc = fh.read()
        except OSError:
            continue
        yield "/dev/" + os.path.basename(d), uevent, desc


def find_nodes() -> tuple[str | None, str] | None:
    """(interface-2 hidraw, interface-3 vendor hidraw) of the receiver, or None."""
    std = vendor = None
    for node, _, desc in _hidraw_nodes(USB_HID_ID):
        if desc.startswith(b"\x06\xfc\xff"):  # usage page 0xFFFC
            vendor = node
        else:
            std = node
    return (std, vendor) if vendor else None


def find_bt() -> tuple[str, str] | None:
    """(hidraw node, Bluetooth address) of the key unit while it is connected over Bluetooth, or None.

    Over Bluetooth the HID side carries only keyboard / mouse / consumer reports; the vendor protocol
    (the same TEA frames, minus the 0x55 report ID) runs on its serial port instead. BlueZ creates
    the hidraw node when the unit connects and removes it when it sleeps, so it is the presence signal."""
    for node, uevent, _ in _hidraw_nodes(BT_HID_ID):
        for line in uevent.splitlines():
            if line.startswith("HID_UNIQ=") and len(line) == 9 + 17:
                return node, line[9:].upper()
    return None


def bt_addresses() -> list[str]:
    """Bluetooth addresses of the key units connected right now (BlueZ puts them in HID_UNIQ)."""
    return [line[9:].upper() for _, uevent, _ in _hidraw_nodes(BT_HID_ID)
            for line in uevent.splitlines() if line.startswith("HID_UNIQ=")]


def find_device() -> tuple[str, tuple] | None:
    """("bt", (node, addr)) or ("usb", (std, vendor)). Bluetooth wins: when the unit is connected
    over Bluetooth, a dongle that is also plugged in has no key unit behind it."""
    bt = find_bt()
    if bt:
        return "bt", bt
    usb = find_nodes()
    return ("usb", usb) if usb else None


def open_device(kind: str, where: tuple):
    return BtReceiver(*where) if kind == "bt" else Receiver(*where)


class Receiver:
    """The two hidraw nodes. Holding both open also stops the dongle's idle reset loop."""

    label = "receiver"
    poll_in_standby = True  # Q_ONLINE is answered by the dongle, so asking does not wake the unit

    def __init__(self, std: str | None, vendor: str):
        self.vfd = os.open(vendor, os.O_RDWR | os.O_NONBLOCK)
        self.sfd = os.open(std, os.O_RDONLY | os.O_NONBLOCK) if std else None
        self.backlog: list[bytes] = []
        self.std_reports = 0  # reports seen on the plain HID interface: the unit typing on its own

    def close(self) -> None:
        for fd in (self.vfd, self.sfd):
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass

    def send(self, req: bytes) -> None:
        try:
            os.write(self.vfd, encode_request(req))
        except OSError as e:
            raise DeviceGone(str(e)) from e

    def _vendor_data(self, data: bytes) -> list[bytes]:
        try:
            return [decode_report(data)]
        except ValueError:
            log.debug("odd report %s", data.hex())
            return []

    def pump(self, timeout: float) -> list[bytes]:
        """Wait up to `timeout` for frames; returns decrypted plaintexts (backlog first)."""
        out, self.backlog = self.backlog, []
        if out:
            return out
        fds = [self.vfd] + ([self.sfd] if self.sfd is not None else [])
        try:
            ready, _, _ = select.select(fds, [], [], timeout)
            for fd in ready:
                while True:
                    try:
                        data = os.read(fd, 4096 if fd == self.vfd else 128)
                    except (BlockingIOError, InterruptedError):
                        break
                    if not data:
                        raise DeviceGone("EOF")
                    if fd == self.vfd:
                        out.extend(self._vendor_data(data))
                    else:
                        self.std_reports += 1  # drained and dropped: evdev still sees it
        except OSError as e:
            raise DeviceGone(str(e)) from e
        return out

    def request(self, req: bytes, match, timeout: float = 1.0) -> bytes | None:
        """Send and wait for the first frame `match` accepts; others are kept for later."""
        self.send(req)
        deadline = time.monotonic() + timeout
        kept: list[bytes] = []
        try:
            while True:
                left = deadline - time.monotonic()
                if left <= 0:
                    return None
                for f in self.pump(left):
                    if match(f):
                        return f
                    kept.append(f)
        finally:
            self.backlog = kept + self.backlog


def encode_stream(req: bytes) -> bytes:
    """Plaintext request -> the 64 ciphertext bytes the serial port takes (no report ID)."""
    if len(req) > PLAIN_LEN:
        raise ValueError("request too long")
    plain = req.ljust(PLAIN_LEN, b"\0")
    return b"".join(tea_encrypt_block(plain[i:i + 8]) for i in range(0, PLAIN_LEN, 8))


class StreamDecoder:
    """The serial port is a byte stream: cut it into 64-byte frames, decrypt each."""

    def __init__(self):
        self.buf = b""

    def feed(self, data: bytes) -> list[bytes]:
        self.buf += data
        out = []
        while len(self.buf) >= PLAIN_LEN:
            ct, self.buf = self.buf[:PLAIN_LEN], self.buf[PLAIN_LEN:]
            out.append(b"".join(tea_decrypt_block(ct[i:i + 8]) for i in range(0, PLAIN_LEN, 8)))
        return out


class BtReceiver(Receiver):
    """The key unit over Bluetooth: vendor frames on its RFCOMM serial port, the plain HID reports on
    the BlueZ hidraw node (read only to notice it typing; optional, it needs the udev rule).
    The unit answers the receiver's queries itself (heartbeat echo, online, versions), so Link is
    unchanged."""

    label = "key unit (Bluetooth)"
    poll_in_standby = False  # every query would reach the unit itself and keep it awake; when it
    # sleeps BlueZ drops the link (DeviceGone) and the run loop reconnects once it is back

    def __init__(self, node: str | None, addr: str, channel: int = BT_SPP_CHANNEL, connect_timeout: float = 8.0):
        self.backlog = []
        self.std_reports = 0
        self.sfd = None
        self.decoder = StreamDecoder()
        self.sock = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM)
        try:
            self.sock.settimeout(connect_timeout)
            self.sock.connect((addr, channel))
            self.sock.settimeout(2.0)  # non-blocking fd for select/os.read; sendall still waits up to 2 s
        except OSError:
            self.sock.close()
            raise
        self.vfd = self.sock.fileno()
        if node:
            try:
                self.sfd = os.open(node, os.O_RDONLY | os.O_NONBLOCK)
            except OSError as e:
                log.debug("not watching %s for typing: %s", node, e)

    def close(self) -> None:
        if self.sfd is not None:
            try:
                os.close(self.sfd)
            except OSError:
                pass
        self.sock.close()

    def send(self, req: bytes) -> None:
        try:
            self.sock.sendall(encode_stream(req))
        except OSError as e:
            raise DeviceGone(str(e)) from e

    def _vendor_data(self, data: bytes) -> list[bytes]:
        return self.decoder.feed(data)

