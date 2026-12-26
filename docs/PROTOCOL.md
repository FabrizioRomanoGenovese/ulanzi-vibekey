# The AU05's vendor protocol, as this driver uses it

What the code in `vibekey/protocol.py` and `vibekey/transport.py` does, and what was measured to get there.
"Measured" means observed on one unit (silver, dongle plus Bluetooth, key firmware 4.6.8). The USB framing
and the cipher follow what other projects published (see the README); the Bluetooth transport and the standby
behaviour below were measured on that unit.

## Transports

| | USB dongle | Bluetooth |
| --- | --- | --- |
| Identity | `HID_ID=0003:0000FFF1:000000DD`; USB `fff1:00dd` | `HID_ID=0005:0000FFF1:000000DC` (the key unit itself) |
| Control channel | hidraw node of interface 3 (usage page `0xFFFC`), output/input report ID `0x55`, 64 bytes | RFCOMM channel 1 (the unit's "SPP" service), a byte stream |
| Frame on the wire | `0x55` + first 63 ciphertext bytes (the 64th is dropped by hidraw) | all 64 ciphertext bytes, no report ID, frames back to back |
| What answers queries | the dongle (online / receiver version) and the unit | the unit itself (heartbeat echo, online, versions, battery, lighting) |
| Presence signal | the hidraw nodes exist | BlueZ creates a uhid hidraw node (`HID_UNIQ` = the Bluetooth address) while connected and removes it when the unit sleeps |
| Plain HID | interface 2: keyboard / mouse / consumer | three HID devices: keyboard / mouse / consumer; no vendor page |
| Microphone | UAC1 source, 48 kHz (`AU05` in its name) | Handsfree source `bluez_input.<address>`, 16 kHz mono |

Python's `socket` can open the RFCOMM channel directly (`AF_BLUETOOTH`, `BTPROTO_RFCOMM`); the standard library
has no SDP client, so channel 1 is a constant (found with `sdptool browse`).

The dongle resets itself every ~4 s (14 re-enumerations a minute measured) while nothing holds its hidraw
nodes open. Holding both open stops it, which `Receiver` does.

## Frames

Plaintext frames are up to 64 bytes, zero padded, split into eight 8-byte blocks. Each block is encrypted
on its own (ECB) with **TEA**: 32 rounds, delta `0x9E3779B9`, little-endian words, one fixed 128-bit key that
every unit shares (the key is in `protocol.py`). It is obfuscation, not security. Test vector: encrypting
eight zero bytes gives `3890c499a360aaad`, which is why a zero-padded request always ends in that pattern.

Replies arrive as 64-byte reports of which only the first seven whole blocks (56 bytes) decrypt.

## Plaintext layout

`byte0` low 5 bits = command class (the top bits vary: `01` and `81` both occur), `byte1` = group, `byte2` =
operation, `byte3` = access: `01` in queries, `04` in the lighting write, `11` in replies; the heartbeat and
"host online" use `00`. This is how `is_frame()` matches; the meaning of the other bits is not known.

| Request | Bytes | Reply |
| --- | --- | --- |
| Heartbeat | `06 01 23 00 01` | the receiver echoes it back |
| Receiver online? | `06 03 0A 01` | `06 03 0A 11 <0/1>` |
| Receiver version | `06 02 03 01` | `... 11`, version in bytes 10..12 |
| Key unit version | `01 04 04 01` | `81 04 04 11 ...`, version in bytes 10..12 (`4.6.8`) |
| Battery | `01 01 02 01` | `81 01 02 11 <mV u16> <percent u16> .. .. <charging>` (little endian) |
| Lighting | `01 0B 88 01` | `81 0B 88 11 .. .. <mode> <brightness>` + four 5-byte light records |
| Host online / offline | `01 01 10 00 03` / `... 00` | none |

Unsolicited from the unit: `0B 0B <bit0>`, the unit woke up (1) or went away (0).

### Vendor mode and control events

While a heartbeat is sent (about every 0.8 s) and "host online" was sent, the controls stop typing and arrive
as events instead; without them they fall back to their normal keystrokes. An event is

    8B 10 <action> <pressed> <index>

with `index` 0..5 = `key1 key2 key3 knob knob_right knob_left`. The wheel only ever reports steps (pressed = 1),
about two frames per click on this unit (`vibekey calibrate` measures it). If no echo of the heartbeat comes for
10 s the link is considered gone.

### Lighting

Four lights (key 1, key 2, key 3, the wheel). The record is `mode` (0 off, 1 on, 2 active), `brightness`, and
per light five bytes: `kind` (0 off, 1 solid, 2 breathe), `work` (time on; 255 = stay lit), `level` (undecoded,
2 on this unit: breathing speed or a palette index), `breath brightness`, `solid brightness`. There is no colour
field. A write carries the whole record plus a mask saying what changed (1 mode, 2 brightness, 4 effect,
8 work time, 0x20 / 0x40 the two brightnesses) and the light it is about:

    01 0B 88 04 <mask> <light> <mode> <brightness> <4 x 5 bytes>

Key 1's light cannot be lit in active mode, so the driver never writes it. `Link` reads the stored record on
start, writes only what changed, and restores the stored record on exit.

## Standby

To let the unit sleep (and save its battery) the driver switches the LEDs off, stops the heartbeat and sends
"host online = 0": what the unit sees with no software running. Coming back:

- any control event wakes it (the first press is delivered), or the plain HID side typing, or the online notice;
- over the dongle `Q_ONLINE` is answered by the dongle, so polling it does not wake the unit (every 5 s);
- over Bluetooth every query would reach the unit and keep it awake, so the driver does not poll; BlueZ drops
  the link when the unit sleeps, and `serve` reconnects when it is back.

## Not verified

- Standby and wake over Bluetooth for long periods.
- A wheel lag seen once over Bluetooth (about 40 events delivered 1.6 s late during a fast spin).
- The `level` byte of the light record.
- Other firmware versions and the black model (only the silver, dongle-plus-Bluetooth unit was available).
