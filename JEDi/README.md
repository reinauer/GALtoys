# JEDi - JED Interpreter

Convert non-standard JED files to JEDEC variants that strict programmers can
load, including minipro-style output for Wellon/G540 inputs and GALEP-compatible
output for "universal programmer" dumps.

## Problem

Some programmers export JED files that don't conform to the JEDEC standard,
causing minipro to reject them with "JED file format error!". JEDi converts
these non-standard files to proper JEDEC format.

## Supported Formats

### Wellon Programmer

Identified by `MODEL: Wellon` header.

| Issue | Standard | Wellon |
|-------|----------|--------|
| STX marker | Required (0x02) | Present |
| ETX marker | Required (0x03) | **Missing** |
| File checksum | After ETX | **Missing** |
| Token format | `*QF2194` | `QF0000*` |
| QF value | Actual fuse count | Often incorrect (0) |

### G540 Programmer

Identified by `TITL:` header.

| Issue | Standard | G540 |
|-------|----------|------|
| STX/ETX markers | Required | **Missing** |
| Token format | `*QF2194` | `QF2194*` |
| Fuse data | `*L00000 1111...` per row | `L0000` then data on separate lines |

### Universal Programmer

Identified by an `STX` byte plus a `Fuse map produced by universal...` or
`Fuse map universal device programmer` header.

| Issue | GALEP-Compatible | Universal Programmer |
|-------|------------------|----------------------|
| `QF` token | Required by GALEP import | **Missing** |
| `L` row widths | Device-specific | Present but must be preserved |
| Fuse checksum | Must match inserted `QF` span | Often triggers `Fuse CRC!` |

### Other Generators

Files from Galdurino, LabTool-48, Lattice paltogal, GALer, MACHXL and similar
tools are usually valid JEDEC fields but lack STX/ETX, a device name, or `QP`.
JEDi reads their `QF`, `QP`, `F`, `L` and `NOTE` fields, honours the default
fuse state (`F0`/`F1`), keeps their `NOTE` fields, and keeps the original
header as `NOTE Original header:` lines.

### GALEP Export

Identified by `GALEP Jedec-File` header. These files are treated as already
valid and are left untouched.

## Building

```sh
gcc -Wall -Wextra -o jedi jedi.c
```

Or `make`, and `make test` to run the regression checks.

Or add to minipro build:

```sh
make jedi
```

## Usage

```
jedi [-d device] <input.jed> [output.jed]
```

If output filename is omitted, writes to `<input>_fixed.jed`.

### Device name

The `Device:` line is taken from, in order:

1. `-d device` (e.g. `-d GAL16V8`, `-d PAL20L8`).
2. The input header: `TYPE:` (Wellon), `TITL:` (G540), a `Device` line
   (GALer, paltogal, CUPL), or the first header line (universal programmer).
3. The fuse count, for counts that only one GAL type uses:

   | QF | Device |
   | --- | --- |
   | 2194 | GAL16V8 |
   | 2706 | GAL20V8 |
   | 3274 | GAL20RA10 |
   | 5892 | GAL22V10 |
   | 8294 | GAL6001 |

   A header name that disagrees with such a count (paltogal's `G16V8`, or
   `PAL16L8` on a 2194-fuse map) is replaced by the GAL name, and a `NOTE`
   records what the header said. ATF and PALCE parts with these counts use
   the same fuse layout.

PAL fuse counts (2048, 2560, ...) are shared by several architectures, so JEDi
does not guess those; it warns, writes no `Device:` line, and `-d` names the
part. A `-d` that contradicts the fuse count is used but warned about.

`QP` is copied from the input; otherwise it comes from the device name or the
fuse count, and it is left out rather than guessed when neither gives it.

### Examples

```sh
# Convert with auto-generated output name
./jedi U212.jed
# Output: U212_fixed.jed

# Specify output filename
./jedi U212.jed U212_std.jed

# Then use with minipro
./minipro -p GAL16V8 -w U212_fixed.jed
```

### Sample Output

```
$ ./jedi U212.jed
Format: Wellon
Device: GAL16V8B
Pins: 20
Fuses: 2194
Checksum: 7741
Wrote: U212_fixed.jed
```

## What JEDi Fixes

1. **Adds STX/ETX markers** - Required framing bytes (0x02/0x03)
2. **Fixes token format** - Converts `QF2194*` to `*QF2194`
3. **Corrects QF value** - Determines actual fuse count from L token data
4. **Calculates checksums** - Proper fuse checksum (C) and file checksum
5. **Terminates the final record** - Emits the trailing `*` before ETX for strict JEDEC parsers
6. **Extracts metadata** - Device name from the header, `-d`, or the fuse count; pin count from QP, the device or the fuse count
7. **Preserves original row layout** - Universal programmer rows keep their original addresses and widths
8. **Keeps the original header** - As `NOTE` fields, along with the input's own `NOTE` fields

For universal programmer inputs, JEDi emits a GALEP-compatible suffix-`*`
layout with inserted `QF/F0/G0` records instead of converting to the minipro
prefix-`*` dialect. The header follows GALEP's own exports: a banner line, the
device line, and `*` before `QF`. minipro reads this too; a header that starts
with e.g. `16L8` would otherwise look like an `L` field to it.

## Output Format

For Wellon, G540 and other inputs, JEDi produces standard JEDEC files:

```
<STX>
Device: GAL16V8B

NOTE: Converted from Wellon format by JEDi

*NOTE Original header: MODEL: Wellon programmer
*NOTE Original header: TYPE:GAL16V8B
*QP20
*QF2194
*F0
*G0

*L00000 11111111111111111111111111111111
*L00032 11111111111111111111011011111111
...
*C7741
*<ETX>2BAB
```

## Adding Support for New Formats

To add support for another non-standard format:

1. Add format enum in `jed_format_t`
2. Add detection in `detect_format()`
3. Add device name extraction in `extract_device_name()`
4. Add fuse parsing function if format differs significantly
5. Update `format_name()` and usage text

## See Also

- [minipro](https://gitlab.com/DavidGriffith/minipro) - Open source TL866 programmer software
- [JEDEC Standard JESD3-C](https://www.jedec.org/) - Standard Test Data Format for PLDs
