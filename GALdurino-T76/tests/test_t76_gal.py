# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline T76/GAL state-machine tests. No USB device is opened."""

import contextlib
import importlib.util
import io
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

PATH = Path(__file__).resolve().parents[1] / "t76_gal.py"
SPEC = importlib.util.spec_from_file_location("t76_gal", PATH)
gal = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = gal
SPEC.loader.exec_module(gal)


def signature(chip=0x1a, vendor=0xa1):
    data = bytes((0, 0, chip, vendor, 0, 0, 0, 0))
    return [(byte >> bit) & 1 for byte in data for bit in range(8)]


class FakeUSB:
    def __init__(self, profile, fail_at=0):
        self.p = profile
        self.events = []
        self.routes = dict.fromkeys((0x2e, 0x2f, 0x30, 0x36), 0)
        self.pending = None
        self.transfers = 0
        self.fail_at = fail_at
        self.failed = False
        self.adc_fault = False
        self.status_fault = False
        self.reset_fault = False
        self.index = 0
        self.address = 0
        self.bitstream = bytearray()
        self.upload_size = 0
        self.final_size = None
        self.samples = {}
        self.closed = False

    def transfer(self):
        self.transfers += 1
        if self.transfers == self.fail_at:
            self.failed = True
            raise RuntimeError("Injected USB failure")

    def send(self, packet):
        packet = bytes(packet)
        self.events.append(packet)
        self.transfer()
        op = packet[0]
        if op in (0, 0x33, 0x35, 0x39):
            self.pending = op
        elif op == 0x26:
            if packet[1] == 0:
                self.upload_size = struct.unpack_from("<I", packet, 4)[0]
                self.pending = op
            elif packet[1] == 1:
                size = struct.unpack_from("<H", packet, 2)[0]
                assert len(packet) == size + 8
                self.bitstream.extend(packet[8:])
            else:
                self.final_size = struct.unpack_from("<H", packet, 2)[0]
                self.pending = op
        elif op == 0x2d:
            if self.reset_fault:
                raise RuntimeError("Reset failure")
            self.routes = dict.fromkeys(self.routes, 0)
        elif op in self.routes:
            assert len(packet) == 32
            if op == 0x2f and packet[1] == 1:
                assert not struct.unpack_from("<Q", packet, 16)[0]
                return
            assert packet[8] == packet[10] == 1
            value = struct.unpack_from("<Q", packet, 16)[0]
            if op in (0x2e, 0x2f):
                assert not value & self.routes[0x30], "Power shorted to ground"
            if op == 0x30:
                assert not value & (self.routes[0x2e] | self.routes[0x2f])
            if op == 0x2e and value:
                assert self.routes[0x2f] == self.p.edit, "VCC preceded EDIT"
                assert self.routes[0x36] & self.p.bit(self.p.pv)
            if op == 0x36 and self.routes[0x2e] and value:
                assert value & self.p.bit(self.p.pv), "P/V left read state"
                assert not value & self.p.bit(self.p.sdo), "SDOUT driven"
                old = self.routes[0x36]
                if old & self.p.bit(self.p.stb) and not value & self.p.bit(self.p.stb):
                    self.address = sum((not value & self.p.bit(pin)) << i
                                       for i, pin in enumerate(self.p.ra))
                    self.index = 0
                if old & self.p.bit(self.p.clk) and not value & self.p.bit(self.p.clk):
                    self.index += 1
            self.routes[op] = value
        elif op == 3:
            assert len(packet) == 128
            assert packet[1] == 0x27 and packet[43] == 0x18 and packet[63] == 0x43
        elif op == 4:
            pass
        else:
            raise AssertionError(f"Unexpected command {op:02x}")

    def receive(self, count, minimum=None):
        self.transfer()
        reply = bytearray(count)
        op, self.pending = self.pending, None
        if op == 0:
            assert count == 80 and minimum == 64
            reply[4:7] = bytes((19, 1, 8))
        elif op == 0x33:
            assert count == 24
            struct.pack_into("<4I", reply, 8, 12234, 5140,
                             5600 if self.adc_fault else 5177, 3300)
        elif op == 0x35:
            assert count == 40
            pins = ((1 << 48) - 1) & ~(self.routes[0x30] | self.routes[0x36])
            if self.routes[0x2e] and self.address in self.samples:
                value = self.samples[self.address][self.index]
                if not value:
                    pins &= ~self.p.bit(self.p.sdo)
            struct.pack_into("<Q", reply, 16, pins)
        elif op == 0x39:
            assert count == 32
            reply[12] = int(self.status_fault)
        elif op == 0x26:
            assert count == 8
        else:
            raise AssertionError(f"Unexpected receive {op}")
        return bytes(reply)

    def close(self):
        self.closed = True


class ReaderTests(unittest.TestCase):
    def setup_reader(self, profile=None, fail_at=0):
        profile = profile or gal.PROFILES["GAL16V8"]
        usb = FakeUSB(profile, fail_at)
        reader = gal.T76(usb, profile, sleep=lambda _: None)
        return reader, usb

    def test_pin_maps(self):
        p16, p20 = gal.PROFILES.values()
        self.assertEqual(p16.gnd, 1 << 23)
        self.assertEqual(p20.gnd, 1 << 23)
        self.assertEqual(p16.edit, 1 << 15)
        self.assertEqual(p20.edit, 1 << 13)
        self.assertEqual(p16.vcc, 1 << 33)
        self.assertEqual(p20.vcc, 1 << 35)
        self.assertEqual(p16.bit(p16.sdo), 1 << 25)
        self.assertEqual(p20.bit(p20.sdo), 1 << 26)

    def test_upload_and_identity(self):
        reader, usb = self.setup_reader()
        self.assertEqual(reader.identity(), "00.1.19")
        image = bytes(range(256)) * 4 + b"x"
        reader.prepare(image)
        self.assertEqual(bytes(usb.bitstream), image)
        self.assertEqual(usb.upload_size, len(image))
        self.assertEqual(usb.final_size, 17)
        self.assertEqual(usb.routes[0x30], reader.profile.mask)
        reader.cleanup()
        self.assertFalse(any(usb.routes.values()))

    def test_column_sequence_and_first_bit(self):
        for profile in gal.PROFILES.values():
            with self.subTest(profile=profile.name):
                reader, usb = self.setup_reader(profile)
                reader.prepare(b"image")
                # Non-periodic data catches shifted/duplicated/missing bits.
                expected = [int(i % 7 in (0, 1, 4)) for i in range(64)]
                usb.samples[7] = expected
                self.assertEqual(reader.read_column(7, 64), expected)
                self.assertEqual(usb.address, 7)
                # Releasing SCLK for shutdown adds one unused rising edge.
                self.assertEqual(usb.index, 65)
                self.assertEqual(usb.routes[0x30], profile.mask)
                self.assertFalse(usb.routes[0x2e] | usb.routes[0x2f])
                reader.cleanup()

    def test_every_transfer_failure_attempts_cleanup(self):
        reader, usb = self.setup_reader()
        reader.prepare(b"image")
        reader.read_column(60, 82)
        transfers = usb.transfers
        for fail_at in range(1, transfers + 1):
            with self.subTest(transfer=fail_at):
                reader, usb = self.setup_reader(fail_at=fail_at)
                with self.assertRaises(RuntimeError):
                    try:
                        reader.prepare(b"image")
                        reader.read_column(60, 82)
                    finally:
                        reader.cleanup()
                self.assertTrue(usb.failed)
                self.assertFalse(any(usb.routes.values()))
                self.assertEqual(usb.events[-1][0], 0x2d)

    def test_each_cleanup_failure_still_resets(self):
        for position in range(1, 8):
            reader, usb = self.setup_reader()
            reader.prepare(b"image")
            reader.enter(0)
            usb.fail_at = usb.transfers + position
            with self.assertRaisesRegex(RuntimeError, "Cleanup failed"):
                reader.cleanup()
            self.assertEqual([p[0] for p in usb.events[-7:]],
                             [0x36, 0x2f, 0x2e, 0x36, 0x30, 4, 0x2d])

    def test_bad_rails_and_overcurrent_stop_before_edit(self):
        for kind in ("adc_fault", "status_fault"):
            reader, usb = self.setup_reader()
            setattr(usb, kind, True)
            with self.assertRaises(RuntimeError):
                try:
                    reader.prepare(b"image")
                finally:
                    reader.cleanup()
            self.assertFalse(any(p[0] == 0x2f and any(p[16:24]) for p in usb.events))

    def test_reject_program_controls_and_addresses(self):
        reader, usb = self.setup_reader()
        p = reader.profile
        for mask in (p.low & ~p.bit(p.pv), p.low | p.bit(p.sdo), p.low | p.edit):
            with self.assertRaises(ValueError):
                reader.drive(mask)
        for address in (54, 57, 61, 62, 63):
            with self.assertRaises(ValueError):
                reader.read_column(address, 64)
        self.assertEqual(usb.events, [])

    def test_edit_only_hold(self):
        reader, usb = self.setup_reader()
        reader.prepare(b"image")
        with contextlib.redirect_stdout(io.StringIO()):
            reader.enter(0, edit_hold=2)
        reader.cleanup()

    def test_describe_never_opens_usb(self):
        with patch.object(gal, "USB", side_effect=AssertionError("USB opened")):
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(gal.main(["--device", "GAL16V8", "--describe"]), 0)

    def test_wrong_image_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / "wrong.bin"
            image.write_bytes(bytes(701145))
            with self.assertRaises(ValueError):
                gal.load_image(image)

    def test_complete_cli_read_and_interruption(self):
        for interrupted in (False, True):
            p = gal.PROFILES["GAL16V8"]
            usb = FakeUSB(p)
            usb.samples = {i: [int((i+j) % 7 in (0, 1, 4)) for j in range(64)]
                           for i in range(p.columns + 1)}
            usb.samples[58] = signature()
            usb.samples[60] = [i & 1 for i in range(82)]
            sleeps = 0

            def pause(_):
                nonlocal sleeps
                sleeps += 1
                if interrupted and sleeps == 500:
                    raise KeyboardInterrupt

            original_reader = gal.T76

            def make_reader(device, profile):
                return original_reader(device, profile, sleep=pause)

            with tempfile.TemporaryDirectory() as directory:
                output = Path(directory) / "result"
                with patch.object(gal, "USB", return_value=usb), \
                     patch.object(gal, "T76", side_effect=make_reader), \
                     patch.object(gal, "load_image", return_value=b"image"), \
                     patch.object(gal, "confirm"), \
                     contextlib.redirect_stdout(io.StringIO()), \
                     contextlib.redirect_stderr(io.StringIO()):
                    result = gal.main(["--device", p.name, "--read", "--fpga", "unused",
                                       "--output", str(output)])
                self.assertEqual(result, int(interrupted))
                self.assertTrue(usb.closed)
                self.assertFalse(any(usb.routes.values()))
                log = gal.json.loads((output / "capture.json").read_text())
                self.assertTrue(log["passes"][0])
                self.assertEqual((output / "read.jed").exists(), not interrupted)
                if interrupted:
                    self.assertEqual(log["error"], "Interrupted")
                else:
                    self.assertTrue(log["repeatable"])
                    expected = gal.jedec(p, gal.decode(p, usb.samples))
                    self.assertEqual((output / "read.jed").read_bytes(), expected)


class TransportTests(unittest.TestCase):
    def test_configuration_and_open_failure_cleanup(self):
        C = gal.C
        for configuration in (0, 1, -1):
            lib = MagicMock()
            for name in ("libusb_claim_interface", "libusb_release_interface",
                         "libusb_set_configuration"):
                getattr(lib, name).return_value = 0

            def initialize(ptr):
                C.cast(ptr, C.POINTER(C.c_void_p))[0] = 123
                return 0

            def get_config(handle, ptr):
                C.cast(ptr, C.POINTER(C.c_int))[0] = configuration
                return -1 if configuration == -1 else 0

            lib.libusb_init.side_effect = initialize
            lib.libusb_get_configuration.side_effect = get_config
            lib.libusb_open_device_with_vid_pid.return_value = 456
            lib.libusb_error_name.return_value = b"USB error"
            with patch.object(gal.ctypes.util, "find_library", return_value="fake"), \
                 patch.object(C, "CDLL", return_value=lib), \
                 patch.object(gal.time, "sleep") as pause:
                if configuration == -1:
                    with self.assertRaises(RuntimeError):
                        gal.USB()
                    lib.libusb_claim_interface.assert_not_called()
                else:
                    usb = gal.USB()
                    lib.libusb_claim_interface.assert_called_once_with(456, 0)
                    usb.close()
                if configuration == 0:
                    lib.libusb_set_configuration.assert_called_once_with(456, 1)
                    pause.assert_called_once_with(3)
                else:
                    lib.libusb_set_configuration.assert_not_called()
                    pause.assert_not_called()
                lib.libusb_close.assert_called_once_with(456)
                lib.libusb_exit.assert_called_once()

    def test_transfer_lengths(self):
        C = gal.C
        usb = gal.USB.__new__(gal.USB)
        usb.lib = MagicMock()
        usb.handle = 1
        for requested, actual, minimum, accepted in (
            (80, 64, 64, True), (80, 80, 64, True), (80, 63, 64, False),
            (40, 39, None, False), (40, 40, None, True), (24, 23, None, False)
        ):
            def bulk(handle, endpoint, buffer, size, count, timeout):
                self.assertEqual(timeout, 3000)
                C.cast(count, C.POINTER(C.c_int))[0] = actual
                return 0
            usb.lib.libusb_bulk_transfer.side_effect = bulk
            if accepted:
                self.assertEqual(len(usb.receive(requested, minimum)), actual)
            else:
                with self.assertRaises(RuntimeError):
                    usb.receive(requested, minimum)


class MappingTests(unittest.TestCase):
    def test_mapping_covers_all_fuses_and_preserves_modes(self):
        for p in gal.PROFILES.values():
            for chip in p.ids:
                with self.subTest(device=p.name, chip=chip):
                    base = p.columns * 64
                    mapping = gal.config_indices(p, chip)
                    self.assertEqual(len(mapping), 82)
                    self.assertEqual(len(set(mapping)), 82)
                    self.assertEqual(set(mapping) | set(range(base + 8, base + 72)),
                                     set(range(base, base + 146)))
                    capture = {i: [((i * 3 + j) % 7) & 1 for j in range(64)]
                               for i in range(p.columns + 1)}
                    capture[58] = signature(chip)
                    capture[60] = [0] * 82
                    fuses = gal.decode(p, capture)
                    self.assertEqual(fuses[base + 144:base + 146], [0, 0])
                    self.assertEqual(fuses[:p.columns], [capture[i][0] for i in range(p.columns)])
                    self.assertEqual(fuses[p.columns:2*p.columns], [capture[i][1] for i in range(p.columns)])
                    for bit, fuse in enumerate(mapping):
                        capture[60] = [int(i == bit) for i in range(82)]
                        converted = gal.decode(p, capture)
                        self.assertEqual([i for i in mapping if converted[i]], [fuse])

    def test_known_config_positions(self):
        p = gal.PROFILES["GAL16V8"]
        old, new = gal.config_indices(p, 0), gal.config_indices(p, 0x1a)
        self.assertEqual(old[:4], [2128, 2129, 2130, 2131])
        self.assertEqual(old[36], 2193)
        self.assertEqual(old[45], 2192)
        self.assertEqual(new[:5], [2048, 2049, 2050, 2051, 2193])
        self.assertEqual(new[77], 2192)

    def test_jedec_checksums_and_tail_bits(self):
        for p in gal.PROFILES.values():
            fuses = [1] * (p.columns * 64 + 146)
            data = gal.jedec(p, fuses)
            end = data.index(b"\x03")
            self.assertEqual(int(data[end+1:end+5], 16), sum(data[:end+1]) & 65535)
            self.assertIn(f"C{(len(fuses)//8*255+3)&65535:04X}*".encode(), data)
            decoded = []
            for line in data.decode().splitlines():
                if line.startswith("L"):
                    address, bits = line[:-1].split()
                    self.assertEqual(int(address[1:]), len(decoded))
                    decoded.extend(map(int, bits))
            self.assertEqual(decoded, fuses)

    def test_pes_family_vendor_and_low_voltage_rejection(self):
        p = gal.PROFILES["GAL16V8"]
        for bits in (signature(0x3a), signature(vendor=0xff), [1] * 64):
            with self.assertRaises(ValueError):
                gal.identify_pes(p, bits)
        bits = signature()
        bits[12] = 1
        with self.assertRaises(ValueError):
            gal.identify_pes(p, bits)


if __name__ == "__main__":
    unittest.main()
