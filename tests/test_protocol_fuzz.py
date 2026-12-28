import random
import tempfile
import unittest
from pathlib import Path

from rm_judge_sim import inspector, protocol


class RecordingAudit(inspector._Audit):
    """Keep the decoded frames alongside the inspector's normal counters."""

    def __init__(self):
        super().__init__()
        self.frames = []

    def record(self, cmd_id, payload, seq, **kwargs):
        self.frames.append((cmd_id, payload, seq))
        super().record(cmd_id, payload, seq, **kwargs)


def flip_bit(frame, index):
    damaged = bytearray(frame)
    damaged[index] ^= 1
    return bytes(damaged)


class ProtocolFuzzTests(unittest.TestCase):
    def test_single_byte_and_random_chunk_slicing(self):
        expected = [
            (0x0002, b"\x01", 254),
            (0x0104, b"\x02\x03\x01", 255),
            (0x0001, b"\x44\xa5\x00" + bytes(8), 0),
            (0x0203, bytes(12), 1),
        ]
        wire = b"".join(protocol.encode_frame(*frame) for frame in expected)
        rng = random.Random(2027)
        for mode in ("single", "random"):
            with self.subTest(mode=mode):
                audit = RecordingAudit()
                pending = bytearray()
                offset = 0
                while offset < len(wire):
                    size = 1 if mode == "single" else rng.randint(1, 17)
                    pending.extend(wire[offset:offset + size])
                    offset += size
                    # The binary inspector treats an incomplete tail as EOF.
                    while len(pending) >= 5:
                        length = 9 + int.from_bytes(pending[1:3], "little")
                        if len(pending) < length:
                            break
                        inspector._audit_binary(bytes(pending[:length]), audit)
                        del pending[:length]

                self.assertFalse(pending)
                self.assertEqual(audit.frames, expected)
                self.assertEqual(audit.report["valid_frames"], len(expected))
                self.assertEqual(audit.report["seq_wraps"], 1)
                for key in ("crc8_errors", "crc16_errors", "truncated_frames",
                            "garbage_bytes", "seq_gaps", "seq_duplicates"):
                    self.assertEqual(audit.report[key], 0, key)

    def test_garbage_with_false_sof_0xa5_between_valid_frames(self):
        rng = random.Random(2027)
        expected = [(0x0002, bytes([seq % 3]), seq) for seq in range(8)]
        wire = bytearray()
        garbage = 0
        for frame in expected:
            encoded = protocol.encode_frame(*frame)
            if wire:
                # Control the SOF positions so every false candidate is countable.
                noise = rng.randbytes(rng.randint(6, 30)).replace(b"\xa5", b"\x00")
                false_header = flip_bit(encoded[:5], 4)
                gap = noise[:3] + false_header + noise[3:] + encoded[:3]
                wire.extend(gap)
                garbage += len(gap) - 2  # Each rejected SOF counts as a CRC8 error.
            wire.extend(encoded)

        audit = RecordingAudit()
        inspector._audit_binary(bytes(wire), audit)
        self.assertEqual(audit.frames, expected)
        self.assertEqual(audit.report["valid_frames"], len(expected))
        self.assertEqual(audit.report["crc8_errors"], 2 * (len(expected) - 1))
        self.assertEqual(audit.report["garbage_bytes"], garbage)
        self.assertEqual(audit.report["crc16_errors"], 0)
        self.assertEqual(audit.report["truncated_frames"], 0)

    def test_corrupted_crc8_header_and_crc16_payload(self):
        frames = [(0x0002, b"\x01", seq) for seq in range(5)]
        encoded = [protocol.encode_frame(*frame) for frame in frames]
        encoded[1] = flip_bit(encoded[1], 4)
        encoded[3] = flip_bit(encoded[3], -1)
        with self.assertRaisesRegex(ValueError, "CRC8"):
            protocol.decode_frame(encoded[1])
        with self.assertRaisesRegex(ValueError, "CRC16"):
            protocol.decode_frame(encoded[3])

        audit = RecordingAudit()
        inspector._audit_binary(b"".join(encoded), audit)
        self.assertEqual(audit.frames, frames[::2])
        self.assertEqual(audit.report["crc8_errors"], 1)
        self.assertEqual(audit.report["crc16_errors"], 1)
        self.assertEqual(audit.report["truncated_frames"], 0)

    def test_inspector_reports_corrupt_capture_accurately(self):
        first = protocol.encode_frame(0x0002, b"\x00", 0)
        damaged = flip_bit(protocol.encode_frame(0x0002, b"\x01", 1), -1)
        last = protocol.encode_frame(0x0104, b"\x02\x03\x01", 2)
        truncated = protocol.encode_frame(0x0002, b"\x02", 3)[:-2]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "capture.bin"
            path.write_bytes(first + damaged + last + truncated)
            report = inspector.audit_capture(path)

        self.assertEqual(report["valid_frames"], 2)
        self.assertEqual(report["per_cmd_counts"], {"0x0002": 1, "0x0104": 1})
        self.assertEqual(report["crc16_errors"], 1)
        self.assertEqual(report["truncated_frames"], 1)


if __name__ == "__main__":
    unittest.main()
