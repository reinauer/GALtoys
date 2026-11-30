# GALdurino-T76

Experimental standalone reader for 5 V GAL16V8 and GAL20V8 devices using
the XGecu T76 programmer. It implements the protected-read technique
documented by [Matthias Heinrichs' Galdurino project](https://gitlab.com/MHeinrichs/galdurino):
apply the EDIT voltage before VCC, then read the fuse columns. Some GALs
require voltage or delay tuning. The original security fuse is not erased.

The reader uses the T76 power and pin controls from the MACH support in
[minipro](https://gitlab.com/reinauer/minipro). It runs independently of
minipro and includes the TestGND FPGA image needed by that interface.

**Physical GAL readback is not yet validated.** Offline tests check the
software and file formats; start with the empty-socket measurements below,
then a spare unprotected GAL containing a known fuse map.

## Supported devices

- Lattice, National Semiconductor and ST 5 V GAL16V8/GAL20V8 families.
- DIP20 16V8 and DIP24 20V8, bottom-aligned in the T76's 48-pin ZIF socket,
  with the notch toward the lever.
- T76 firmware 00.1.17 and 00.1.19 are accepted.

ATF, PALCE, classic PAL, 3.3 V devices and other package mappings are not
supported. Do not insert these parts. Galdurino's ordinary 22V10 reader
does not establish a protected-22V10 bypass; this utility does not implement
22V10 reading. Check the chip marking before use: the PES identity check
happens after power is applied.

## Requirements and files

Use Python 3 with the system libusb-1.0 library installed. No additional
Python packages are needed. Connect one T76 and close other software that
uses it.

- `t76_gal.py`: standalone reader.
- `TestGnd.bin`: expanded XGecu TestGND FPGA image.
- `tests/test_t76_gal.py`: offline tests, not needed to run the reader.
- `COPYING`: GNU GPL version 3 for the Python source.

The script and bitstream can be copied elsewhere. Pass the bitstream path
with `--fpga`; there is no dependency on this repository's other tools.

## Empty-socket check

Run these commands from the `GALdurino-T76` directory. Display the pin map
without accessing USB:

```sh
python3 t76_gal.py --device GAL16V8 --describe
```

Remove all chips and adapters, then run:

```sh
python3 t76_gal.py --device GAL16V8 --empty-socket \
  --fpga TestGnd.bin --output empty-01
```

Use a new output directory for each run. Type `EMPTY` at the prompt.
Initialization briefly uses the existing SRAM power setup, so the socket
must be empty even when preparing to read a GAL.

| Signal | GAL16V8 ZIF pin | GAL20V8 ZIF pin |
| --- | --- | --- |
| GND | 24 | 24 |
| VCC | 34 | 36 |
| EDIT | 16 | 14 |
| SCLK | 22 | 22 |

With the black meter lead at ZIF24:

1. During the 10-second EDIT-only phase, measure EDIT near 12.2 V and VCC
   near zero.
2. During the three 10-second SCLK LOW/HIGH/LOW phases, check that EDIT
   stays near 12.2 V, VCC stays near 5 V, and SCLK changes accordingly.
3. After completion, confirm both socket rails return near zero.

Repeat with a new output directory to measure each point. The internal
ADC and digital readback checks do not replace socket measurements. Use a
scope or logic analyzer to check edge order, signal release and timing
under load before testing a valuable protected GAL.

## Reading a GAL

After electrical checks, first compare a spare, unprotected GAL's output
against its known JEDEC image and a conventional read:

```sh
python3 t76_gal.py --device GAL16V8 --read \
  --fpga TestGnd.bin --output read-01
```

Start with the socket empty. After the `EMPTY` prompt and initialization,
the utility parks all selected package pins LOW and prompts `INSERTED`.
Insert the GAL using the printed placement, then type `INSERTED`.
Use `--device GAL20V8` for DIP24 20V8 parts.

Each column is read with EDIT applied before VCC. P/V stays LOW, and SDOUT
is released for sampling. The utility reads the PES, fuse array, UES and
configuration twice, checking the family and manufacturer from PES.

The output directory contains:

- `capture.json`: completed raw columns, internal rail measurements,
  firmware, requested settings and any errors. Partial captures are kept
  on failure or interruption.
- `read.jed`: created only when both captures match and the fuse array
  is neither uniformly zero nor uniformly one. It contains 2194 or 2706
  fuses and both JEDEC checksums.

Configuration order is selected from PES. GAL20V8 mode bits 2704/2705 are
preserved as read. The exported `G0` requests an unprotected replacement;
it does not describe or change the original security fuse. Matching reads
establish repeatability, not that protection was bypassed or that a
replacement will work in its circuit.

The utility attempts to disconnect both rails, end the session and reset
pin drivers on errors and interrupts. It has no chip erase, program or
security-write operation.

## Voltage and timing adjustments

The default uses the reset VPP rail, expected near 12.2 V. To tune it, use
`--vpp-code N --expect-vpp-mv M`: a raw T76 DAC code and the expected
settled voltage. Both options must be provided together. Codes are 0..63;
the expected voltage range is 9000..19000 mV. The internal reading must
agree within 500 mV before the rail is connected to EDIT.

These codes are not Galdurino potentiometer values. Validate each new
setting in empty-socket mode first; no calibrated code-to-voltage formula
or automatic voltage sweep is assumed.

`--entry-ms` adjusts the EDIT-to-VCC delay from 0..1000 ms, default 0.
`--settle-ms` adjusts settling after VCC from 100..2000 ms, default 100.
USB latency and host scheduling make individual signal transitions slower
and more variable than Galdurino's Arduino timing. Compatibility with the
selected chip must be checked on hardware.

## Tests

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover \
  -s tests -p test_t76_gal.py -v
```

Tests run without opening USB. They cover pin maps, power order, read
controls, fuse mapping, JEDEC checksums, FPGA upload framing, USB startup,
short transfers, rail faults, cleanup and interrupted capture retention.
The fault tests inject a failure at each transfer in a configuration read
and at each cleanup step. Generated JEDEC files have also been checked
with minipro's parser using synthetic fuse maps.

## Credits and bitstream provenance

The protected-read technique is from
[Galdurino](https://gitlab.com/MHeinrichs/galdurino), by Matthias Heinrichs,
inspected at commit `9f6212eb141b086ac0de12b5b61cc23891d6db55`.
GAL pin assignments and fuse numbering were checked against the GALblast
programming document included with that project. This is an independent
implementation; no Galdurino source code is incorporated.

The Python source and tests are licensed under GPL-3.0-or-later; see
[COPYING](COPYING). T76 transport details come from the MACH backend in
[minipro](https://gitlab.com/reinauer/minipro).

`TestGnd.bin` is XGecu's vendor TestGND FPGA resource, expanded from the
Xgpro T76 algorithm data. It is a separate vendor binary, not Python
source covered by the GPL notice above. It is uploaded into the FPGA for
the session; this utility does not update programmer firmware.

| Property | Value |
| --- | --- |
| Expanded size | 701145 bytes |
| CRC32 | `6b3594e5` |
| SHA-256 | `529461f8b7fbf6b272ba3c1d412ef173ec7001a49300096837154f1dcea25fe4` |

The reader checks size and CRC before opening USB and rejects a different
image or a compressed `.alg` container.
