#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Experimental GAL16V8/20V8 reader using the T76 MACH power interface.

T76 power/control protocol: the MACH backend in minipro.
EDIT-before-VCC technique: Matthias Heinrichs' Galdurino project.
https://gitlab.com/MHeinrichs/galdurino
GAL pin assignments and fuse numbering: GAL programming algorithms (GALblast).
This is an independent implementation; no Galdurino code is incorporated.
See README.md for usage and electrical validation limits.
"""

import argparse
import ctypes as C
import ctypes.util
from dataclasses import dataclass
import json
from pathlib import Path
import signal
import struct
import sys
import time
import zlib


@dataclass(frozen=True)
class Profile:
    name: str
    count: int
    columns: int
    pv: int
    stb: int
    clk: int
    sdo: int
    ra: tuple
    ids: tuple

    def bit(self, pin):
        if not 1 <= pin <= self.count:
            raise ValueError("Invalid package pin")
        return 1 << (pin + (48 - self.count) // 2 - 1)

    @property
    def mask(self):
        return ((1 << self.count) - 1) << ((48 - self.count) // 2)

    @property
    def vcc(self):
        return self.bit(self.count)

    @property
    def gnd(self):
        return self.bit(self.count // 2)

    @property
    def edit(self):
        return self.bit(2)

    @property
    def low(self):
        # P/V and SDIN stay LOW. SDOUT is always released for sampling.
        return self.mask & ~(self.vcc | self.gnd | self.edit |
                             self.bit(self.sdo) | self.bit(self.stb))


PROFILES = {
    "GAL16V8": Profile("GAL16V8", 20, 32, 19, 11, 8, 12,
                        (18, 3, 4, 5, 6, 7), (0x00, 0x1a, 0x1b)),
    "GAL20V8": Profile("GAL20V8", 24, 40, 22, 13, 10, 15,
                        (21, 3, 4, 5, 8, 9), (0x20, 0x3a)),
}
VENDORS = {0xa1: "Lattice", 0x8f: "National Semiconductor", 0x20: "ST"}


class USB:
    """Small libusb binding; requires the system libusb, no Python packages."""

    def __init__(self):
        library = ctypes.util.find_library("usb-1.0")
        if not library:
            raise RuntimeError("libusb-1.0 is not installed")
        self.lib = C.CDLL(library)
        signatures = {
            "libusb_init": (C.c_int, [C.POINTER(C.c_void_p)]),
            "libusb_exit": (None, [C.c_void_p]),
            "libusb_open_device_with_vid_pid":
                (C.c_void_p, [C.c_void_p, C.c_uint16, C.c_uint16]),
            "libusb_claim_interface": (C.c_int, [C.c_void_p, C.c_int]),
            "libusb_get_configuration": (C.c_int, [C.c_void_p, C.POINTER(C.c_int)]),
            "libusb_set_configuration": (C.c_int, [C.c_void_p, C.c_int]),
            "libusb_release_interface": (C.c_int, [C.c_void_p, C.c_int]),
            "libusb_close": (None, [C.c_void_p]),
            "libusb_error_name": (C.c_char_p, [C.c_int]),
            "libusb_bulk_transfer": (C.c_int, [C.c_void_p, C.c_ubyte,
                C.c_void_p, C.c_int, C.POINTER(C.c_int), C.c_uint]),
        }
        for name, (result, args) in signatures.items():
            fn = getattr(self.lib, name)
            fn.restype, fn.argtypes = result, args
        self.context = C.c_void_p()
        self.handle = None
        self.claimed = False
        self.check(self.lib.libusb_init(C.byref(self.context)))
        try:
            self.handle = self.lib.libusb_open_device_with_vid_pid(
                self.context, 0xa466, 0x1a86)
            if not self.handle:
                raise RuntimeError("Cannot open T76 (a466:1a86)")
            configuration = C.c_int()
            self.check(self.lib.libusb_get_configuration(self.handle, C.byref(configuration)))
            if configuration.value == 0:
                self.check(self.lib.libusb_set_configuration(self.handle, 1))
                time.sleep(3)
            self.check(self.lib.libusb_claim_interface(self.handle, 0))
            self.claimed = True
        except BaseException:
            self.close()
            raise

    def check(self, result):
        if result:
            raise RuntimeError(self.lib.libusb_error_name(result).decode())

    def transfer(self, endpoint, data, minimum=None):
        buf = C.create_string_buffer(bytes(data), len(data))
        count = C.c_int()
        self.check(self.lib.libusb_bulk_transfer(
            self.handle, endpoint, buf, len(data), C.byref(count), 3000))
        if not (len(data) if minimum is None else minimum) <= count.value <= len(data):
            raise RuntimeError(f"Short USB transfer: {count.value}/{len(data)}")
        return buf.raw[:count.value]

    def send(self, data):
        self.transfer(0x01, data)

    def receive(self, length, minimum=None):
        return self.transfer(0x81, bytes(length), minimum)

    def close(self):
        if self.claimed:
            self.lib.libusb_release_interface(self.handle, 0)
            self.claimed = False
        if self.handle:
            self.lib.libusb_close(self.handle)
            self.handle = None
        if self.context:
            self.lib.libusb_exit(self.context)
            self.context = C.c_void_p()


def command(opcode, length=8):
    return bytearray([opcode]) + bytearray(length - 1)


def load_image(path):
    image = path.read_bytes()
    if len(image) != 701145 or zlib.crc32(image) != 0x6b3594e5:
        raise ValueError("Expected reviewed, expanded TestGnd.bin (701145 bytes)")
    return image


class T76:
    def __init__(self, usb, profile, sleep=time.sleep):
        self.usb, self.profile, self.sleep = usb, profile, sleep
        self.active = False
        self.touched = False
        self.low = 0
        self.target_mv = 12200
        self.entry_ms = 0
        self.settle_ms = 100
        self.adc_log = []

    def identity(self):
        self.usb.send(bytes(8))
        reply = self.usb.receive(80, minimum=64)
        version = reply[4] | reply[5] << 8
        if reply[6] != 8 or version not in (0x111, 0x113):
            raise RuntimeError("Requires T76 firmware 00.1.17 or 00.1.19")
        return f"00.{reply[5]}.{reply[4]}"

    def route(self, opcode, mask):
        if opcode not in (0x2e, 0x2f, 0x30, 0x36) or mask >> 48:
            raise ValueError("Invalid routing request")
        packet = command(opcode, 32)
        packet[8], packet[10] = 1, 1
        struct.pack_into("<Q", packet, 16, mask)
        self.usb.send(packet)

    def adc(self):
        packet = command(0x33, 16)
        packet[8], packet[10] = 1, 1
        self.usb.send(packet)
        reply = self.usb.receive(24)
        if reply[1]:
            raise RuntimeError("T76 ADC status fault")
        values = struct.unpack_from("<4I", reply, 8)
        self.adc_log.append(values)
        return values

    def check_rails(self):
        vpp, _, vcc, _ = self.adc()
        if not 4750 <= vcc <= 5250:
            raise RuntimeError(f"VCC outside 4.75..5.25 V: {vcc} mV")
        if abs(vpp - self.target_mv) > 500:
            raise RuntimeError(f"EDIT rail {vpp} mV, expected {self.target_mv} +/-500")

    def pins(self):
        self.usb.send(command(0x35))
        reply = self.usb.receive(40)
        if any(reply[1:4]):
            raise RuntimeError("T76 pin-read status/overcurrent fault")
        return struct.unpack_from("<Q", reply, 16)[0] & ((1 << 48) - 1)

    def upload(self, image):
        packet = command(0x26)
        packet[3] = 0x20
        struct.pack_into("<I", packet, 4, len(image))
        self.usb.send(packet)
        if self.usb.receive(8)[1]:
            raise RuntimeError("FPGA upload refused")
        size = 0
        for offset in range(0, len(image), 504):
            block = image[offset:offset + 504]
            size = len(block)
            self.usb.send(struct.pack("<BBHI", 0x26, 1, size, 0) + block)
        self.usb.send(struct.pack("<BBHI", 0x26, 2, size, 0))
        if self.usb.receive(8)[1]:
            raise RuntimeError("FPGA upload failed")

    def park(self):
        # Release signal drivers before leaving EDIT mode; keep P/V LOW
        # until VCC is disconnected. STB is released HIGH, never strobed.
        self.route(0x36, self.profile.bit(self.profile.pv))
        self.route(0x2f, 0)
        self.route(0x2e, 0)
        self.route(0x36, 0)
        # Clamp all package pins to ground while waiting for insertion.
        self.route(0x30, self.profile.mask)
        self.low = 0
        self.sleep(0.1)
        if self.pins() & self.profile.mask:
            raise RuntimeError("Package pins did not read LOW in parked state")

    def prepare(self, image, vpp_code=None):
        # Socket MUST be empty: this is the MACH backend's SRAM bootstrap.
        self.touched = True
        self.usb.send(command(0x2d))
        self.upload(image)
        self.usb.send(command(0x2d))
        begin = command(3, 128)
        begin[1] = 0x27
        struct.pack_into("<I", begin, 16, 0x800)
        struct.pack_into("<I", begin, 40, 0x18000000)
        struct.pack_into("<I", begin, 44, 128)
        begin[63] = 0x43
        struct.pack_into("<I", begin, 96, 0x13114a0e)
        begin[101] = 3
        self.active = True
        self.usb.send(begin)
        status = begin[:8]
        status[0] = 0x39
        self.usb.send(status)
        reply = self.usb.receive(32)
        if reply[0] or reply[12] & 1:
            raise RuntimeError("T76 BEGIN status/overcurrent fault")
        self.park()
        if vpp_code is not None:
            if not 0 <= vpp_code <= 63:
                raise ValueError("VPP code must be 0..63")
            packet = command(0x2f, 32)
            packet[1], packet[8] = 1, vpp_code
            self.usb.send(packet)
        self.sleep(2)
        self.check_rails()

    def drive(self, mask):
        p = self.profile
        allowed = p.mask & ~(p.edit | p.vcc | p.gnd | p.bit(p.sdo))
        if mask & ~allowed or not mask & p.bit(p.pv):
            raise ValueError("Read requires P/V LOW and power/SDOUT released")
        self.route(0x36, mask)
        self.low = mask

    def set_pin(self, pin, high):
        bit = self.profile.bit(pin)
        self.drive(self.low & ~bit if high else self.low | bit)
        # USB latency dominates this minimum; no microsecond timing claim.
        self.sleep(0.000005)

    def enter(self, address, edit_hold=0):
        p = self.profile
        if address not in (*range(p.columns + 1), 58, 60):
            raise ValueError("Not a supported read address")
        self.park()
        self.check_rails()
        self.route(0x30, p.gnd | p.vcc)
        self.drive(p.low)
        self.route(0x2f, p.edit)
        if edit_hold:
            print("EDIT on, VCC held LOW: 10 seconds. Measure both rails.", flush=True)
            for _ in range(edit_hold):
                self.check_rails()
                pins = self.pins()
                if not pins & p.edit or pins & (p.vcc | p.gnd | p.bit(p.pv)):
                    raise RuntimeError("Unexpected EDIT-only pin levels")
                self.sleep(1)
        self.sleep(self.entry_ms / 1000)
        self.route(0x30, p.gnd)
        self.route(0x2e, p.vcc)
        self.sleep(self.settle_ms / 1000)
        self.check_rails()
        mask = p.low
        for index, pin in enumerate(p.ra):
            if address & (1 << index):
                mask &= ~p.bit(pin)
        self.drive(mask)
        self.sleep(0.000005)

    def read_column(self, address, count):
        expected = 82 if address == 60 else 64
        if count != expected:
            raise ValueError("Incorrect read length")
        self.enter(address)
        self.set_pin(self.profile.stb, False)
        self.set_pin(self.profile.stb, True)
        bits = []
        for _ in range(count):
            bits.append(int(bool(self.pins() & self.profile.bit(self.profile.sdo))))
            self.set_pin(self.profile.clk, True)
            self.set_pin(self.profile.clk, False)
        self.park()
        return bits

    def cleanup(self):
        if not self.touched:
            return
        errors = []
        # Attempt every disconnection even after a failed transfer.
        for opcode, mask in ((0x36, self.profile.bit(self.profile.pv)),
                             (0x2f, 0), (0x2e, 0), (0x36, 0), (0x30, 0)):
            try:
                self.route(opcode, mask)
            except Exception as error:
                errors.append(str(error))
        if self.active:
            try:
                self.usb.send(command(4))
            except Exception as error:
                errors.append(str(error))
        try:
            self.usb.send(command(0x2d))
        except Exception as error:
            errors.append(str(error))
        self.active = False
        if errors:
            raise RuntimeError("Cleanup failed; unplug T76: " + "; ".join(errors))


def bit_byte(bits):
    return sum(bit << i for i, bit in enumerate(bits))


def identify_pes(profile, bits):
    chip, vendor = bit_byte(bits[16:24]), bit_byte(bits[24:32])
    if chip not in profile.ids or vendor not in VENDORS or bits[12]:
        raise ValueError(f"Unsupported PES: type={chip:02x}, vendor={vendor:02x}, "
                         f"low-voltage={bits[12]}")
    return chip, vendor


def config_indices(profile, chip):
    base = profile.columns * 64
    if chip in (0x00, 0x20):
        relative = [*range(80, 112), *range(4), 145, *range(72, 80),
                    144, *range(4, 8), *range(112, 144)]
    else:
        relative = [*range(4), 145, *range(72, 76), *range(80, 144),
                    *range(76, 80), 144, *range(4, 8)]
    return [base + value for value in relative]


def decode(profile, capture):
    for address, bits in capture.items():
        expected = 82 if address == 60 else 64
        if len(bits) != expected or any(bit not in (0, 1) for bit in bits):
            raise ValueError("Malformed captured column")
    expected = set(range(profile.columns + 1)) | {58, 60}
    if set(capture) != expected:
        raise ValueError("Incomplete capture")
    chip, _ = identify_pes(profile, capture[58])
    base = profile.columns * 64
    fuses = [None] * (base + 146)
    for address in range(profile.columns):
        for bit, value in enumerate(capture[address]):
            fuses[address + bit * profile.columns] = value
    fuses[base + 8:base + 72] = capture[profile.columns]
    for index, value in zip(config_indices(profile, chip), capture[60]):
        fuses[index] = value
    if any(value is None for value in fuses):
        raise ValueError("Incomplete fuse mapping")
    return fuses


def jedec(profile, fuses):
    if len(fuses) != profile.columns * 64 + 146 or any(x not in (0, 1) for x in fuses):
        raise ValueError("Invalid fuse map")
    checksum = sum(bit_byte(fuses[i:i + 8]) for i in range(0, len(fuses), 8)) & 0xffff
    text = f"\x02T76 experimental {profile.name} read\n*\n"
    text += f"QP{profile.count}*\nQF{len(fuses)}*\nF0*\nG0*\n"
    for offset in range(0, len(fuses), 64):
        text += f"L{offset:04d} " + "".join(map(str, fuses[offset:offset + 64])) + "*\n"
    text += f"C{checksum:04X}*\n\x03"
    payload = text.encode("ascii")
    return payload + f"{sum(payload) & 0xffff:04X}\n".encode("ascii")


def read_pass(reader, capture):
    p = reader.profile
    for address in (58, *range(p.columns), p.columns, 60):
        print(f"Reading column {address}", flush=True)
        capture[address] = reader.read_column(address, 82 if address == 60 else 64)
        if address == 58:
            chip, vendor = identify_pes(p, capture[address])
            print(f"PES: {VENDORS[vendor]}, type 0x{chip:02x}", flush=True)


def confirm(word, message):
    print(message, flush=True)
    if input(f"Type {word} to continue: ").strip() != word:
        raise RuntimeError("Cancelled")


def interrupted(signum, frame):
    raise KeyboardInterrupt


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--device", choices=PROFILES, required=True)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--describe", action="store_true", help="pin map; no USB")
    action.add_argument("--empty-socket", action="store_true", help="bounded meter test")
    action.add_argument("--read", action="store_true", help="two reads and JEDEC export")
    parser.add_argument("--fpga", type=Path, help="expanded TestGnd.bin")
    parser.add_argument("--output", type=Path, help="new directory for raw data and JEDEC")
    parser.add_argument("--vpp-code", type=int, choices=range(64), metavar="0..63")
    parser.add_argument("--expect-vpp-mv", type=int, help="required with --vpp-code")
    parser.add_argument("--entry-ms", type=int, default=0, help="EDIT-to-VCC delay, 0..1000")
    parser.add_argument("--settle-ms", type=int, default=100, help="VCC settling, 100..2000")
    args = parser.parse_args(argv)
    p = PROFILES[args.device]
    print(f"{p.name}: DIP{p.count}, bottom-aligned in DIP48 ZIF; notch toward lever.")
    for label, pin in (("GND", p.count // 2), ("VCC", p.count), ("EDIT", 2),
                       ("P/V", p.pv), ("STB", p.stb), ("SCLK", p.clk), ("SDOUT", p.sdo)):
        print(f"  {label:6s}: chip {pin:2d}, ZIF {pin + (48-p.count)//2:2d}")
    if args.describe:
        print("Sequence per column: EDIT on -> VCC on -> strobe/read -> rails off.")
        return 0
    if not args.fpga or not args.output:
        parser.error("--fpga and --output are required for hardware operations")
    if (args.vpp_code is None) != (args.expect_vpp_mv is None):
        parser.error("--vpp-code and --expect-vpp-mv must be specified together")
    if args.expect_vpp_mv is not None and not 9000 <= args.expect_vpp_mv <= 19000:
        parser.error("Expected EDIT voltage must be 9000..19000 mV")
    if not 0 <= args.entry_ms <= 1000 or not 100 <= args.settle_ms <= 2000:
        parser.error("Entry/settling delay outside supported range")
    image = load_image(args.fpga)
    # Exclusively create a run directory before contacting the programmer.
    args.output.mkdir()
    log = {"device": p.name, "experimental": True, "hardware_validated": False,
           "vpp_code": args.vpp_code, "expect_vpp_mv": args.expect_vpp_mv or 12200,
           "entry_ms": args.entry_ms, "settle_ms": args.settle_ms, "passes": []}
    usb = reader = None
    result = 1
    saved_handlers = {}
    try:
        confirm("EMPTY", "Remove all chips and adapters. Initialization briefly uses SRAM routing.")
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            saved_handlers[sig] = signal.signal(sig, interrupted)
        usb = USB()
        reader = T76(usb, p)
        reader.target_mv = log["expect_vpp_mv"]
        reader.entry_ms, reader.settle_ms = args.entry_ms, args.settle_ms
        log["firmware"] = reader.identity()
        print("T76 firmware", log["firmware"], flush=True)
        reader.prepare(image, args.vpp_code)
        if args.empty_socket:
            print("Keep socket empty. Black meter lead: ZIF24.", flush=True)
            reader.enter(0, edit_hold=10)
            for high in (False, True, False):
                reader.set_pin(p.clk, high)
                print(f"SCLK {'HIGH/released' if high else 'LOW'}: 10 seconds. "
                      "Measure EDIT, VCC and SCLK at the listed pins.", flush=True)
                for _ in range(10):
                    reader.check_rails()
                    pins = reader.pins()
                    expected = p.vcc | p.edit | p.bit(p.stb)
                    if high:
                        expected |= p.bit(p.clk)
                    watched = expected | p.gnd | p.bit(p.pv) | p.bit(p.clk)
                    if pins & watched != expected:
                        raise RuntimeError("Unexpected empty-socket pin levels")
                    reader.sleep(1)
            reader.park()
            result = 0
        else:
            confirm("INSERTED", "All package pins are parked LOW. Insert the selected 5 V "
                    "Lattice/ST/National GAL, using the printed DIP placement. "
                    "ATF, PALCE, PAL, 3.3 V parts and other package mappings are unsupported.")
            for _ in range(2):
                capture = {}
                log["passes"].append(capture)
                read_pass(reader, capture)
            first, second = log["passes"]
            if first != second:
                raise RuntimeError("Repeated reads differ; raw captures retained, no JEDEC")
            fuses = decode(p, first)
            array = fuses[:p.columns * 64]
            if all(x == array[0] for x in array):
                raise RuntimeError("Uniform fuse array: protection/blank/stuck data; no JEDEC")
            with (args.output / "read.jed").open("xb") as out:
                out.write(jedec(p, fuses))
            log["repeatable"] = True
            result = 0
    except (Exception, KeyboardInterrupt) as error:
        log["error"] = str(error) or "Interrupted"
        print(log["error"], file=sys.stderr)
    finally:
        # A second Ctrl-C must not interrupt the disconnection attempts.
        for sig in saved_handlers:
            signal.signal(sig, signal.SIG_IGN)
        if reader:
            try:
                reader.cleanup()
            except Exception as error:
                log["cleanup_error"] = str(error)
                print(error, file=sys.stderr)
                result = 1
            log["adc_mv"] = reader.adc_log
        if usb:
            usb.close()
        for sig, handler in saved_handlers.items():
            signal.signal(sig, handler)
        (args.output / "capture.json").write_text(json.dumps(log, indent=2) + "\n")
    if result == 0:
        print("Finished; drivers reset. Confirm socket rails return to 0 V.")
        print(f"Results: {args.output}. Repeatability does not prove fuse correctness.")
    return result


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, RuntimeError) as error:
        print(error, file=sys.stderr)
        sys.exit(1)
