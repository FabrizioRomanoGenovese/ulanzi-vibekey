# vibekey

A driver for the **Ulanzi Vibe Key AU05** (the 3-key-and-a-wheel AI voice keypad), for Linux: control events,
LEDs, battery, and a service loop that survives the unit sleeping and reconnecting. It talks to the dongle
**or** to the key unit directly over **Bluetooth**. Python, standard library only, no Ulanzi software.

Unofficial; not affiliated with Ulanzi.

- **Events.** Three keys, the wheel turning left and right, the wheel click, as callbacks (or JSON lines).
- **LEDs.** Off, solid or breathing on key 2, key 3 and the wheel; your lighting is restored on exit.
- **Both transports.** The 2.4 GHz USB dongle, or the unit paired over Bluetooth (key firmware 4.6.8 or later).
- **Sleeps properly.** After an idle time the LEDs go dark and the heartbeat stops, so the unit can sleep; any
  press wakes it.
- **A loop for services.** `vibekey.serve(handler)` finds the unit, connects, reconnects when it comes back.
- **Nix.** A flake with the package, an overlay and a NixOS module (udev rules included).

## Try it

With Nix:

    nix run github:FabrizioRomanoGenovese/vibekey -- probe

Without:

    pip install .
    sudo cp contrib/70-vibekey.rules /etc/udev/rules.d/ && sudo udevadm control --reload && sudo udevadm trigger
    vibekey probe

`probe` is read-only: it prints the firmware versions, battery and lighting. If it says "no permission", the udev
rule is not active (replug the dongle). If it says "Device or resource busy", another program holds the unit
(only one can).

### Commands

| Command | What it does |
| --- | --- |
| `vibekey probe` | Read-only report: heartbeat, online, firmware, battery, lighting. |
| `vibekey events [--json]` | Print control events until Ctrl-C, then hand control back. `--json`: one `{t, control, pressed}` object per line, for scripts. |
| `vibekey leds off solid breathe` | Set key 2, key 3 and wheel effects. The stored lighting is restored on exit unless `--keep`. |
| `vibekey calibrate` | Wheel frames per click (about 2 on this unit): turn 5 clicks one way, press the wheel. |

### NixOS

    inputs.vibekey.url = "github:FabrizioRomanoGenovese/vibekey";
    # in your NixOS configuration:
    imports = [ inputs.vibekey.nixosModules.default ];
    hardware.vibekey.enable = true;                      # uaccess on the hidraw nodes + the `vibekey` command
    hardware.vibekey.wantedUserUnits = [ "my.service" ]; # optional: udev starts this user unit when the unit appears

To use the library from your own Python, add the overlay and take it from `python3.withPackages`:

    pkgs.extend inputs.vibekey.overlays.default   # gives python3Packages.vibekey and pkgs.vibekey

## From Python

```python
import vibekey

class Mine:
    def device_event(self, idx, pressed):      # idx indexes vibekey.CONTROLS
        print(vibekey.CONTROLS[idx], "down" if pressed else "up")

    def leds(self):                            # asked every loop; light 0 (key 1) is ignored
        return [None, vibekey.OFF, vibekey.SOLID, vibekey.BREATHE]

    def device_lost(self):                     # the unit went away or is about to sleep:
        pass                                   # forget anything waiting for a release

vibekey.serve(Mine(), idle_minutes=10)
```

`serve` also takes `exit_when_absent=N` (give up after N seconds without a unit, so a udev-started service ends by
itself), `stop=<threading.Event>` and `on_state=<fn("standby" | "awake")>`. Below it: `Link` (heartbeat, vendor
mode, LEDs, standby, one connection, you call `step()`), `Receiver` / `BtReceiver` (the transports) and the frame
builders and parsers in `vibekey.protocol`. `vibekey.audio` finds the unit's microphone for dictation
(`mic_source()`, needs `pactl`).

An example of what sits on top: a program that turns the keys into approve / deny for terminal AI agents, shows
their state on the LEDs, and uses the wheel to scroll and navigate. That mapping is specific to its author's
setup and lives outside this repository.

## The hardware

| Question | Answer |
| --- | --- |
| Bluetooth? | Yes, from key firmware 4.6.8 (this unit is the silver, dongle-only model; Ulanzi's docs say that firmware adds it). Press POWER twice to switch modes; each mode has its own pairing. |
| What does the host see over the dongle? | USB composite: UAC1 mic (48 kHz), HID keyboard/mouse/consumer (interface 2), vendor HID (interface 3). The dongle is a proprietary 2.4 GHz radio to the unit; nothing in the Bluetooth stack. |
| What does the host see over Bluetooth? | Three HID devices (`0005:FFF1:00DC`: keyboard, mouse, consumer; no vendor page), an SPP serial port (RFCOMM channel 1), a Handsfree mic (`bluez_input.<address>`, 16 kHz mono). |
| Where is the control channel? | Dongle: interface 3, usage page `0xFFFC`, report ID `0x55`. Bluetooth: the SPP port, the same frames and cipher without the report ID. Each frame is TEA-ECB "encrypted" with one key shared by every unit (obfuscation, not security). Details: [docs/PROTOCOL.md](docs/PROTOCOL.md). |
| Why did the dongle reconnect every ~4 s? | It resets itself while nothing holds its hidraw nodes open. Holding both open stops it; the driver does. |

## Controls and LEDs

Six inputs: `key1 key2 key3 knob knob_right knob_left`. A heartbeat every 0.8 s puts the unit in vendor mode:
the controls stop typing and arrive as events. Without a driver they fall back to their normal keystrokes.

Three lights are usable (key 1 cannot be lit in the mode the driver uses). Each can be off, solid or breathing;
there is no colour field in the protocol, so a mode has to be told by pattern.

## Standby

`idle_minutes` after the last key event from the unit, the LEDs go dark, the heartbeat stops and host control is
handed back, which is what lets the unit sleep. Only the unit's own presses and wheel turns restart the clock.
Any press wakes it: the first press is delivered, then the LEDs come back. The unit cannot be woken from the
host. How long the unit takes to fall asleep after the hand-back is unmeasured.

## Known limits

- Standby and wake over Bluetooth for long periods are untested; so is a wheel lag seen once over Bluetooth
  (about 40 events delivered 1.6 s late during a fast spin).
- One byte per light (`level`, 2 on this unit) is undecoded: breathing speed or a palette index.
- Wheel frames per click are assumed to be 2 (other people's captures on firmware 4.4.x, not measured on this
  unit); if one click moves two items or none, run `vibekey calibrate`.
- Only one unit and one firmware family were available. Linux only (hidraw, BlueZ).

## Related projects

None of these is a dependency; they overlap in what they decode. The protocol facts here (frame layout, cipher,
event and lighting records) follow what these projects published; only facts were used, no code was copied.

| Project | What it is |
| --- | --- |
| [OmiroAI/ulanzi-vibekey](https://github.com/OmiroAI/ulanzi-vibekey) (was `kubja/ulanzi-vibekey`) | Python driver and voice-typing assistant, Linux / macOS / Windows. MIT. |
| [jiangzhuo/halokey](https://github.com/jiangzhuo/halokey) | Rust and Tauri control centre: remap keys and wheel, radial menu, lighting and mic settings. MIT. |
| [jacob-huang/agentally](https://github.com/jacob-huang/agentally) | Rust: agent state on the LEDs, the wheel to the agent that needs you, local dictation (Linux, macOS). MIT. |
| [henrycondon/vibekey-linux](https://github.com/henrycondon/vibekey-linux) | Python remapper that works on the keyboard side, per-application profiles (X11). MIT. |

What this one is for: a small stdlib-only Python library with callbacks, the Bluetooth transport, standby
handling, and Nix packaging.

## Tests

    python3 -m unittest discover -s tests

Offline: the codec is checked against a published vector and frames other projects captured; the link and the
service loop run against a fake receiver.

## License

[MIT](LICENSE).
