"""Ulanzi Vibe Key AU05 (USB dongle or Bluetooth): driver, LEDs and a service loop. Standard library only.

    import vibekey

    class Mine:
        def device_event(self, idx, pressed): print(vibekey.CONTROLS[idx], pressed)
        def leds(self): return [None, vibekey.OFF, vibekey.SOLID, vibekey.BREATHE]
        def device_lost(self): pass

    vibekey.serve(Mine())

The lower layers (`Receiver`, `Link`, the frame builders and parsers) are public too.
"""

from .link import Link
from .protocol import (BREATHE, CONTROLS, HEARTBEAT, LED_NAMES, OFF, SOLID, Lighting, Q_BATTERY, Q_KEY_VERSION,
                       Q_LIGHTING, Q_ONLINE, Q_RECEIVER_VERSION, decode_report, encode_request, parse_battery,
                       parse_event, parse_online, parse_online_notice, parse_version)
from .service import Handler, serve
from .transport import (BtReceiver, DeviceGone, Receiver, StreamDecoder, bt_addresses, encode_stream, find_device,
                        open_device)

__version__ = "0.1.0"

__all__ = [
    "BREATHE", "BtReceiver", "CONTROLS", "DeviceGone", "HEARTBEAT", "Handler", "LED_NAMES", "Lighting", "Link", "OFF",
    "Q_BATTERY", "Q_KEY_VERSION", "Q_LIGHTING", "Q_ONLINE", "Q_RECEIVER_VERSION", "Receiver", "SOLID",
    "StreamDecoder", "bt_addresses", "decode_report", "encode_request", "encode_stream", "find_device",
    "open_device", "parse_battery", "parse_event", "parse_online", "parse_online_notice", "parse_version", "serve",
]
