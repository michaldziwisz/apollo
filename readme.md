# Apollo NVDA add-on (synth driver)

NVDA synthesizer driver for Dolphin Apollo 2 / PC 2 Card / Juno (serial).

## Version 0.1.109

Kamil Żak corrected Polish number forms such as “dwanaście tysięcy” and the scale names for numbers with 40 to 60 digits. Longer numbers are read digit by digit. Leading zeros are spoken separately and do not count towards the limit.

This version builds on Kamil Żak’s work on USB serial adapters, background connection tests, ROM detection, continuous reading, Polish translation and the device simulator. Keep a working software synthesizer available when setting up Apollo.

## Build (from source)

This repository uses the standard NVDA add-on SCons template.

```bash
python3 -m venv .venv
.venv/bin/pip install -U pip wheel
.venv/bin/pip install scons markdown polib
.venv/bin/scons
```

Install GNU gettext for the Polish catalog and `scons pot`. The build produces `apollo2-<version>.nvda-addon` in the repository root.

To run the tests without NVDA or a device, use `PYTHONPATH=addon/synthDrivers python -m unittest discover -s tests`. The simulator only uses virtual serial ports. `python tests/test_symulator.py` also prints timing measurements.

## Settings mapping

- `Voice` -> `@Vd`
- `Speaker table` -> `@Kb`
- `Voice source/filter` -> `@$o`
- `ROM slot` -> `@=d,`
- `Rate` -> `@Wd`
- `Pitch` -> `@Fh`
- `Volume` -> `@Ah`
- `Inflection` (prosody) -> `@Ro`
- `Punctuation` -> `@Pb`
- `Spell mode` -> `@Sb`
- `Hypermode` -> `@Hb`
- `Phonetic mode` -> `@Xb`
- `Mark-space ratio` -> `@Mhh`
- `Word pause` -> `@Qd`
- `Sentence pause` -> `@Dh`
- `Voicing` -> `@Bd`

Indexing uses Apollo `@I?` and `@I+`. The driver tries the digit `@1?` only after the letter form fails and uses `@1+` if that query succeeds. A voice reply alone does not identify a synthesizer. A complete four-byte indexing reply is required.

Fluent continuous reading is experimental and off by default. It checks progress more often but never sends a completion event just to fetch the next paragraph. An interrupted or partly written utterance is cancelled, not replayed. Give a new speech command after reconnecting.

`BreakCommand` maps to `@Tx` (~100 ms pause).

Serial settings:

- Select Auto to follow a USB adapter if its COM number changes. A manually selected port is the only one tested, even if it is missing. The driver remembers a working port and RTS mode separately from that choice.
- The line speed is 9600 baud. The driver tries native and software RTS switching (including Prolific adapters), and a fixed-high mode. If other devices are connected, choose the correct port manually before testing.

To avoid getting stuck with no speech when the port is misconfigured, the add-on fails fast when Apollo isn't detected during
synth switch/startup. You can configure the serial connection without switching synthesizers via the global command:

- `NVDA+Shift+P`: “Apollo 2: Serial connection…”
  - Use the “Test connection” button to verify the selected port/baud before switching.
- `NVDA+Shift+A`: switch synthesizer to Apollo 2 (only if the device is detected).

## ROM/language detection

The driver requests the language list (`@L` with carriage return) each time it connects. Automatic selection prefers the regional language of NVDA, then the base language. It leaves the device unchanged if there is no match. A manual selection is not migrated to Auto. The driver uses its confirmed base slot and the languages reported by Apollo to resolve NVDA language changes.

With NVDA's automatic language switching enabled, the driver selects a compatible ROM for a tagged fragment. Switching to another ROM requires a known engine version shared with the base ROM. Only ROMs with a supported character set are selected automatically or reported to NVDA. Other ROMs remain available for manual selection. Missing languages fall back to the base ROM, which may omit unsupported characters. Text is encoded for the ROM that reads it. Polish number expansion and digit fixes apply to Polish fragments when their ROM is known.

Once Apollo confirms that Polish is active, the driver automatically restores the digit fixes and, if enabled, number expansion. This can happen between utterances during Say All, without restarting NVDA.

Vulgar fractions such as ½ and 5½ are passed as `1/2` and `5 1/2`. Their pronunciation and Hypermode behavior depend on the language ROM.

## Coexistence with older add-ons

This add-on uses a separate add-on ID (`apollo2`) and registers the synthesizer driver as `apollo2`
(shown as “Dolphin Apollo 2 (modern)”), so it should not overwrite or conflict with older Apollo add-ons.

## Notes

The original Dolphin manual is not included in this repository (copyright).

If your Apollo is connected via a COM port and you don't use a braille display, consider setting NVDA's braille
display to “No braille” (and disabling braille auto-detection). Otherwise, NVDA may repeatedly probe COM ports via
braille display drivers, which can lead to `PermissionError` spam in `nvda.log` and occasional responsiveness issues.

The add-on also provides an unassigned input gesture action to disable braille auto-detection
(switch braille display to “No braille”). Assign it from NVDA’s Input Gestures dialog if you need it.
