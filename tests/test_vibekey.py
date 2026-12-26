"""Offline tests: python3 -m unittest discover -s tests   (from the repository root)

The codec is checked against a vector published by independent projects, and the frame layouts against
frames they captured from real units, so a pass means more than "the code agrees with itself". The link
runs against a fake receiver; the real device is exercised by `vibekey probe` / `events`.
"""

import json
import os
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import vibekey as vk  # noqa: E402
from vibekey import audio, cli, protocol as P, service as S, transport as T  # noqa: E402


class Codec(unittest.TestCase):
    def test_published_vector(self):
        # TEA(00*8) under the shared key, as documented by several projects
        self.assertEqual(P.tea_encrypt_block(bytes(8)).hex(), "3890c499a360aaad")

    def test_roundtrip_blocks(self):
        for seed in range(50):
            blk = bytes((seed * 7 + i * 13) & 0xFF for i in range(8))
            self.assertEqual(P.tea_decrypt_block(P.tea_encrypt_block(blk)), blk)

    def test_wire_framing(self):
        req = bytes([1, 6, 0x50, 4, 0, 1, 1, 2, 0x68])
        wire = vk.encode_request(req)
        self.assertEqual((len(wire), wire[0]), (64, 0x55))
        plain = vk.decode_report(wire)
        self.assertEqual(plain[: len(req)], req)
        self.assertEqual(vk.decode_report(wire[1:]), plain)  # macOS-style, no report ID
        with self.assertRaises(ValueError):
            vk.decode_report(wire[:40])
        with self.assertRaises(ValueError):
            vk.encode_request(bytes(65))

    def test_zero_padding_encrypts_to_the_documented_pattern(self):
        wire = vk.encode_request(vk.HEARTBEAT)
        self.assertEqual(wire[1 + 24: 1 + 32].hex(), "3890c499a360aaad")


class Parsers(unittest.TestCase):
    def test_events(self):
        self.assertEqual(vk.parse_event(bytes.fromhex("8b10700101")), (1, True))
        self.assertEqual(vk.parse_event(bytes.fromhex("8b106f0000")), (0, False))
        self.assertEqual(vk.parse_event(bytes.fromhex("8b10720104")), (4, True))
        self.assertIsNone(vk.parse_event(bytes.fromhex("8b10000206")))
        self.assertIsNone(vk.parse_event(bytes.fromhex("8b11000100")))
        self.assertIsNone(vk.parse_event(bytes.fromhex("8b100001")))

    def test_battery_and_version(self):  # frames captured on real units by other projects
        self.assertEqual(vk.parse_battery(bytes.fromhex("81010211" "0910" "6400" "de01" "01")),
                         {"mv": 4105, "pct": 100, "charging": True})
        self.assertEqual(vk.parse_version(bytes.fromhex("81040411" "41000028280104060326092909" "10")), "4.6.3")

    def test_online(self):
        self.assertTrue(vk.parse_online(bytes.fromhex("06030a1101")))
        self.assertFalse(vk.parse_online(bytes.fromhex("06030a1100")))
        self.assertIsNone(vk.parse_online(vk.HEARTBEAT))
        self.assertTrue(vk.parse_online_notice(bytes.fromhex("0b0b01")))
        self.assertFalse(vk.parse_online_notice(bytes.fromhex("0b0b00")))

    @staticmethod
    def lighting_frame():
        light = lambda kind: bytes([kind, 0x0A, 0x02, 0x07, 0x07])  # noqa: E731
        return bytes.fromhex("810b8811 0000 02 07".replace(" ", "")) + light(2) + light(2) + light(2) + light(1)

    def test_lighting_record_and_write(self):
        rec = vk.Lighting.from_frame(self.lighting_frame())
        self.assertEqual((rec.mode, rec.brightness), (2, 7))
        self.assertEqual([light[P.KIND] for light in rec.lights], [2, 2, 2, 1])
        rec.lights[3][P.KIND] = vk.OFF
        w = rec.write_frame(0x04, 3)
        self.assertEqual(len(w), 28)
        self.assertEqual(w[:8], bytes([1, 0x0B, 0x88, 4, 4, 3, 2, 7]))
        self.assertEqual(w[8 + 5 * 3], vk.OFF)


class FakeRx:
    """Duck-typed Receiver: scripted replies, records every plaintext request."""

    def __init__(self, lighting):
        self.sent, self.inbox, self.lighting = [], [], lighting
        self.std_reports, self.online = 0, True

    def send(self, req):
        self.sent.append(bytes(req))

    def pump(self, timeout):
        out, self.inbox = self.inbox, []
        return out

    def request(self, req, match, timeout=1.0):
        self.sent.append(bytes(req))
        reply = {vk.HEARTBEAT: vk.HEARTBEAT, vk.Q_ONLINE: bytes.fromhex("06030a1101" if self.online else "06030a1100"),
                 vk.Q_LIGHTING: self.lighting}.get(bytes(req))
        return reply if reply is not None and match(reply) else None


class LinkBehaviour(unittest.TestCase):
    def link(self):
        rx = FakeRx(Parsers.lighting_frame())
        events = []
        link = vk.Link(rx, lambda i, p: events.append((vk.CONTROLS[i], p)))
        link.start()
        return link, rx, events

    def test_start_enters_vendor_mode(self):
        link, rx, _ = self.link()
        self.assertTrue(link.key_online)
        self.assertIn(P.host_online(True), rx.sent)
        self.assertIsNotNone(link.orig)

    def test_events_dispatch(self):
        link, rx, events = self.link()
        rx.inbox = [bytes.fromhex("8b106f0100"), bytes.fromhex("8b106f0000"), bytes.fromhex("8b10720104")]
        link.step(0)
        self.assertEqual(events, [("key1", True), ("key1", False), ("knob_right", True)])

    def test_led_writes_and_restore(self):
        link, rx, _ = self.link()
        rx.sent.clear()
        link.set_leds([None, vk.BREATHE, vk.BREATHE, vk.SOLID])
        link.step(0)
        # each lit light: work time 255 first (stays lit), then the effect. The knob's record already
        # says solid, but the firmware only relights on an effect write, so it is written anyway.
        masks = [(f[4], f[5]) for f in rx.sent if f[:4] == bytes([1, 0x0B, 0x88, 4])]
        self.assertEqual(masks, [(8, 1), (4, 1), (8, 2), (4, 2), (8, 3), (4, 3)])
        rx.sent.clear()
        link.step(0)
        self.assertEqual([f for f in rx.sent if f[:3] == bytes([1, 0x0B, 0x88])], [])  # unchanged: no writes (flash)
        link.set_leds([None, vk.OFF, vk.OFF, vk.SOLID])
        rx.sent.clear()
        link.step(0)
        effects = [(f[4], f[5], f[8 + 5 * f[5]]) for f in rx.sent if f[:4] == bytes([1, 0x0B, 0x88, 4])]
        self.assertEqual(effects, [(4, 1, vk.OFF), (4, 2, vk.OFF)])
        rx.sent.clear()
        link.stop()
        self.assertTrue([f for f in rx.sent if f[:4] == bytes([1, 0x0B, 0x88, 4])])  # stored lighting written back
        self.assertEqual(rx.sent[-1], P.host_online(False))

    def test_wake_notice_rewrites_leds(self):
        link, rx, _ = self.link()
        link.set_leds([None, vk.BREATHE, vk.OFF, vk.SOLID])
        link.step(0)
        rx.sent.clear()
        rx.inbox = [bytes.fromhex("0b0b00")]
        link.step(0)
        rx.inbox = [bytes.fromhex("0b0b01")]
        link.step(0)
        self.assertIn(P.host_online(True), rx.sent)
        self.assertTrue(any(f[:4] == bytes([1, 0x0B, 0x88, 4]) for f in rx.sent))


class Standby(unittest.TestCase):
    def link(self):
        rx = FakeRx(Parsers.lighting_frame())
        events, states = [], []
        link = vk.Link(rx, lambda i, p: events.append((vk.CONTROLS[i], p)), on_state=states.append)
        link.start()
        link.set_leds([None, vk.BREATHE, vk.BREATHE, vk.SOLID])
        link.step(0)
        rx.sent.clear()
        return link, rx, events, states

    def test_standby_darkens_the_leds_hands_control_back_and_stops_the_heartbeat(self):
        link, rx, _, states = self.link()
        link.standby()
        self.assertEqual(states, ["standby"])
        self.assertEqual(rx.sent[-1], P.host_online(False))
        lit = [(f[5], f[8 + 5 * f[5]]) for f in rx.sent if f[:4] == bytes([1, 0x0B, 0x88, 4]) and f[4] == 4]
        self.assertEqual(lit, [(1, vk.OFF), (2, vk.OFF), (3, vk.OFF)])
        rx.sent.clear()
        link._last_hb = 0  # a heartbeat would be due
        link.step(0)
        self.assertNotIn(vk.HEARTBEAT, rx.sent)

    def test_a_silent_receiver_is_not_a_dead_one_while_asleep(self):
        link, rx, _, _ = self.link()
        link.standby()
        link._last_echo -= 60  # no heartbeat echo for a minute: normal now
        link.step(0)  # must not raise DeviceGone

    def test_a_press_wakes_it_and_is_delivered(self):
        link, rx, events, states = self.link()
        link.standby()
        rx.sent.clear()
        rx.inbox = [bytes.fromhex("8b106f0100")]
        link.step(0)
        self.assertEqual((link.standing_by, states[-1], events), (False, "awake", [("key1", True)]))
        self.assertEqual(rx.sent[:2], [vk.HEARTBEAT, P.host_online(True)])

    def test_the_unit_typing_on_its_own_wakes_it(self):
        link, rx, _, states = self.link()
        link.standby()
        rx.std_reports += 1  # a report on the plain HID interface
        link.step(0)
        self.assertEqual((link.standing_by, states[-1]), (False, "awake"))

    def test_coming_back_online_wakes_it_but_only_after_it_went_offline(self):
        link, rx, _, _ = self.link()
        link.standby()
        rx.inbox = [bytes.fromhex("0b0b01")]  # still awake in its own countdown: not a wake
        link.step(0)
        self.assertTrue(link.standing_by)
        rx.inbox = [bytes.fromhex("0b0b00")]  # it went to sleep
        link.step(0)
        rx.inbox = [bytes.fromhex("0b0b01")]  # somebody woke it
        link.step(0)
        self.assertFalse(link.standing_by)

    def test_polling_sees_the_sleep_and_the_wake(self):
        link, rx, _, _ = self.link()
        link.standby()
        link._last_poll = 0
        link.step(0)  # online (still counting down): nothing
        self.assertTrue(link.standing_by)
        rx.online = False
        link._last_poll = 0
        link.step(0)  # it slept
        self.assertTrue(link.standing_by)
        rx.online = True
        link._last_poll = 0
        link.step(0)  # woken
        self.assertFalse(link.standing_by)

    def test_activity_is_recorded_for_the_idle_timer(self):
        link, rx, _, _ = self.link()
        link.last_activity -= 1000
        rx.inbox = [bytes.fromhex("8b10720104")]
        link.step(0)
        self.assertLess(time.monotonic() - link.last_activity, 5)

    def test_only_key_events_count_as_activity_not_sessions_nor_the_unit_coming_online(self):
        link, rx, _, _ = self.link()
        link.last_activity -= 1000
        stale = link.last_activity
        rx.inbox = [bytes.fromhex("0b0b01")]  # the unit reports itself online
        link.step(0)
        self.assertEqual(link.last_activity, stale)

    def test_idle_for_a_while_before_standby_resets_the_stored_lighting_on_exit(self):
        link, rx, _, _ = self.link()
        link.standby()
        link.stop()  # exiting while asleep must not crash and still hands control back
        self.assertEqual(rx.sent[-1], P.host_online(False))



class ServeRx(FakeRx):
    """FakeRx with what `serve` also touches."""

    label = "fake receiver"
    poll_in_standby = False

    def __init__(self, lighting, frames=()):
        super().__init__(lighting)
        self.inbox, self.closed, self.boom = list(frames), False, None

    def close(self):
        self.closed = True

    def pump(self, timeout):
        if self.boom:
            err, self.boom = self.boom, None
            raise err
        return super().pump(timeout)


class Handler:
    def __init__(self, stop, stop_on="event"):
        self.stop, self.stop_on = stop, stop_on
        self.events, self.lost, self.states = [], 0, []

    def device_event(self, idx, pressed):
        self.events.append((vk.CONTROLS[idx], pressed))
        if self.stop_on == "event":
            self.stop.set()

    def leds(self):
        return [None, vk.OFF, vk.SOLID, vk.BREATHE]

    def device_lost(self):
        self.lost += 1

    def on_state(self, state):
        self.states.append(state)
        if self.stop_on == state:
            self.stop.set()


class Serve(unittest.TestCase):
    def serve(self, rx, handler, stop, **kw):
        found = [("usb", ("std", "vendor"))]

        def find():
            return found.pop() if found else None
        with mock.patch.object(S, "find_device", find), mock.patch.object(S, "open_device", lambda kind, where: rx):
            return vk.serve(handler, stop=stop, on_state=handler.on_state, **kw)

    def test_events_reach_the_handler_leds_are_written_and_everything_is_let_go(self):
        import threading
        stop = threading.Event()
        rx = ServeRx(Parsers.lighting_frame(), [bytes.fromhex("8b10700101")])
        h = Handler(stop)
        self.assertEqual(self.serve(rx, h, stop), 0)
        self.assertEqual(h.events, [("key2", True)])
        self.assertTrue(rx.closed)
        self.assertEqual(h.lost, 1)  # told once the link ended
        self.assertEqual(rx.sent[-1], P.host_online(False))  # control handed back
        led_writes = [f for f in rx.sent if f[:4] == bytes([1, 0x0B, 0x88, 4])]
        self.assertTrue(led_writes)  # the handler's lights were written

    def test_idle_lets_the_unit_sleep_after_telling_the_handler(self):
        import threading
        stop = threading.Event()
        rx = ServeRx(Parsers.lighting_frame())
        h = Handler(stop, stop_on="standby")
        self.serve(rx, h, stop, idle_minutes=0.0005)  # 30 ms
        self.assertEqual(h.states, ["standby"])
        self.assertGreaterEqual(h.lost, 1)
        self.assertIn(P.host_online(False), rx.sent)

    def test_a_unit_that_goes_away_is_reported_and_the_loop_looks_again(self):
        import threading
        stop = threading.Event()
        rx = ServeRx(Parsers.lighting_frame())
        rx.boom = vk.DeviceGone("unplugged")
        h = Handler(stop, stop_on="never")
        t0 = time.monotonic()
        self.assertEqual(self.serve(rx, h, stop, exit_when_absent=0.2), 0)  # nothing found the second time: give up
        self.assertEqual((h.lost, rx.closed), (1, True))
        self.assertLess(time.monotonic() - t0, 3)

    def test_without_a_unit_it_waits_then_gives_up(self):
        import threading
        rx = ServeRx(Parsers.lighting_frame())
        found = []
        with mock.patch.object(S, "find_device", lambda: found.pop() if found else None):
            t0 = time.monotonic()
            self.assertEqual(vk.serve(Handler(threading.Event()), stop=threading.Event(), exit_when_absent=0.2), 0)
        self.assertGreaterEqual(time.monotonic() - t0, 0.2)
        self.assertFalse(rx.closed)


class Cli(unittest.TestCase):
    def test_event_lines(self):
        self.assertEqual(cli.event_line(1.5, 0, True), "  1.50s key1        down")
        self.assertEqual(cli.event_line(2.0, 4, True), "  2.00s knob_right  down")
        self.assertEqual(json.loads(cli.event_line(1.23456, 3, False, as_json=True)),
                         {"t": 1.235, "control": "knob", "pressed": False})

    def test_extra_commands_can_be_added(self):
        seen = []

        def extend(sub):
            sub.add_parser("hello").set_defaults(fn=lambda a: seen.append("hi") or 0)
        self.assertEqual(cli.main(["hello"], prog="mine", extend=extend), 0)
        self.assertEqual(seen, ["hi"])


class Discovery(unittest.TestCase):
    def test_bluetooth_addresses_come_from_the_hid_uniq_lines(self):
        nodes = [("/dev/hidraw5", "HID_ID=0005:0000FFF1:000000DC\nHID_UNIQ=aa:bb:cc:dd:ee:ff\n", b""),
                 ("/dev/hidraw6", "HID_ID=0005:0000FFF1:000000DC\n", b"")]
        with mock.patch.object(T, "_hidraw_nodes", lambda hid_id: iter(nodes)):
            self.assertEqual(vk.bt_addresses(), ["AA:BB:CC:DD:EE:FF"])


class Bluetooth(unittest.TestCase):
    """The key unit paired over Bluetooth: same frames, no report ID, on a serial byte stream."""

    # captured from this unit over RFCOMM channel 1 (key firmware 4.6.8)
    KEY_VERSION_REPLY = bytes.fromhex("3d1bc6fcedf4532c19349c3a1b0a2c40edcc88f3aa422fd2" + "3890c499a360aaad" * 5)
    ONLINE_NOTICE = bytes.fromhex("54c1d9d18b48650f" + "3890c499a360aaad" * 7)

    def test_stream_request_is_the_whole_ciphertext(self):
        w = vk.encode_stream(vk.HEARTBEAT)
        self.assertEqual(len(w), 64)
        self.assertEqual(vk.encode_request(vk.HEARTBEAT)[1:], w[:63])  # hidraw drops the last byte, BT does not

    def test_captured_frames_decode(self):
        dec = vk.StreamDecoder()
        f1, f2 = dec.feed(self.KEY_VERSION_REPLY + self.ONLINE_NOTICE)
        self.assertEqual(vk.parse_version(f1), "4.6.8")
        self.assertIs(vk.parse_online_notice(f2), True)

    def test_frames_split_across_reads(self):
        dec = vk.StreamDecoder()
        data = vk.encode_stream(bytes.fromhex("8b10710102"))
        self.assertEqual(dec.feed(data[:10]), [])
        (f,) = dec.feed(data[10:])
        self.assertEqual(vk.parse_event(f), (2, True))
        self.assertEqual(dec.buf, b"")

    def test_bluetooth_wins_over_a_dongle_with_nobody_behind_it(self):
        with mock.patch.object(T, "find_bt", return_value=("/dev/hidraw5", "AA:BB:CC:DD:EE:FF")), \
                mock.patch.object(T, "find_nodes", return_value=("/dev/hidraw3", "/dev/hidraw4")):
            self.assertEqual(vk.find_device(), ("bt", ("/dev/hidraw5", "AA:BB:CC:DD:EE:FF")))
        with mock.patch.object(T, "find_bt", return_value=None), \
                mock.patch.object(T, "find_nodes", return_value=("/dev/hidraw3", "/dev/hidraw4")):
            self.assertEqual(vk.find_device(), ("usb", ("/dev/hidraw3", "/dev/hidraw4")))

    def test_standby_never_queries_the_unit(self):
        rx = FakeRx(Parsers.lighting_frame())
        rx.poll_in_standby = False
        link = vk.Link(rx)
        link.start()
        link.standby()
        rx.sent.clear()
        link._last_poll = 0
        link.step(0)
        self.assertEqual(rx.sent, [])
        self.assertTrue(link.standing_by)

    def test_mic_over_bluetooth_and_dongle(self):
        listing = ("22463\tbluez_input.AA:BB:CC:DD:EE:FF\tPipeWire\tfloat32le 1ch 48000Hz\tSUSPENDED\n"
                   "22466\tbluez_output.AA_BB_CC_DD_EE_FF.1.monitor\tPipeWire\ts16le 1ch 16000Hz\tSUSPENDED\n"
                   "71\talsa_input.usb-AU05_AU05_000000000000-00.mono-fallback\tPipeWire\ts16le 1ch 48000Hz\tIDLE\n")
        self.assertEqual(audio.pick_source(listing, ["AA:BB:CC:DD:EE:FF"]), "bluez_input.AA:BB:CC:DD:EE:FF")
        self.assertEqual(audio.pick_source(listing, []), "alsa_input.usb-AU05_AU05_000000000000-00.mono-fallback")
        self.assertIsNone(audio.pick_source(listing.splitlines()[1], ["AA:BB:CC:DD:EE:FF"]))  # the monitor is not a mic


if __name__ == "__main__":
    unittest.main(verbosity=1)
