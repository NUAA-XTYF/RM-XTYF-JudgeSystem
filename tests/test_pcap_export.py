"""Tests for capture CSV export and hex dumps."""

import csv
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from rm_judge_sim.pcap_export import export_capture_csv, format_hex_dump
from rm_judge_sim.protocol import MESSAGE_SPECS, encode_frame


COLUMNS = ["index", "timestamp", "cmd_id", "cmd_name", "seq", "payload_bytes",
           "frame_bytes", "values_json", "hex"]


class CaptureExportTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.output = self.root / "nested" / "frames.csv"
        self.frame = encode_frame(0x0002, b"\x02", 17)
        self.corrupt = self.frame[:-1] + bytes([self.frame[-1] ^ 1])

    def read_rows(self):
        with self.output.open(encoding="utf-8", newline="") as source:
            reader = csv.DictReader(source)
            self.assertEqual(reader.fieldnames, COLUMNS)
            return list(reader)

    def test_jsonl_export(self):
        capture = self.root / "input.jsonl"
        entry = {"timestamp": "1970-01-01T00:00:01.250Z", "hex": self.frame.hex(" "),
                 "values": {"winner": 0}}
        capture.write_text(json.dumps(entry) + "\n", encoding="utf-8")
        self.assertEqual(export_capture_csv(capture, self.output), {
            "ok": True, "input": str(capture), "output": str(self.output),
            "exported_frames": 1, "skipped_invalid": 0,
        })
        row, = self.read_rows()
        self.assertEqual(json.loads(row.pop("values_json")), {"winner": 2})
        self.assertEqual(row, {
            "index": "0", "timestamp": "1.25", "cmd_id": "0x0002", "cmd_name": "比赛结果",
            "seq": "17", "payload_bytes": "1", "frame_bytes": "10",
            "hex": self.frame.hex(" ").upper(),
        })

    def test_binary_decodes_registered_payloads(self):
        capture = self.root / "input.bin"
        frames = []
        for seq, (cmd_id, spec) in enumerate(MESSAGE_SPECS.items()):
            frames.append(encode_frame(cmd_id, spec.encode_payload(spec.defaults()), seq))
        capture.write_bytes(b"".join(frames))
        report = export_capture_csv(capture, self.output)
        self.assertEqual(report["exported_frames"], len(frames))
        self.assertEqual(report["skipped_invalid"], 0)
        rows = self.read_rows()
        self.assertEqual(len(rows), len(frames))
        for index, (cmd_id, spec) in enumerate(MESSAGE_SPECS.items()):
            with self.subTest(cmd_id=cmd_id):
                row = rows[index]
                self.assertEqual(row["timestamp"], "")
                self.assertEqual(row["cmd_id"], f"0x{cmd_id:04X}")
                self.assertEqual(json.loads(row["values_json"]), spec.defaults())
                self.assertEqual(bytes.fromhex(row["hex"]), frames[index])

    def test_invalid_jsonl_records(self):
        capture = self.root / "input.jsonl"
        records = ["", "bad json", "{}", '{"hex":"zz"}', json.dumps({"hex": self.corrupt.hex()}),
                   json.dumps({"hex": self.frame.hex(), "timestamp": 0})]
        capture.write_text("\n".join(records), encoding="utf-8")
        report = export_capture_csv(capture, self.output)
        self.assertEqual(report["skipped_invalid"], 4)
        row, = self.read_rows()
        self.assertEqual((row["index"], row["timestamp"]), ("4", "0"))

    def test_invalid_binary_frames(self):
        capture = self.root / "input.bin"
        bad_header = self.frame[:4] + bytes([self.frame[4] ^ 1]) + self.frame[5:]
        unknown = encode_frame(0xFFFF, b"", 18)
        wrong_length = encode_frame(0x0002, b"\x01\x02", 19)
        capture.write_bytes(b"noise" + bad_header + self.corrupt + unknown + wrong_length
                            + self.frame + self.frame[:3])
        report = export_capture_csv(capture, self.output)
        self.assertEqual(report["skipped_invalid"], 5)
        self.assertEqual(report["exported_frames"], 1)
        row, = self.read_rows()
        self.assertEqual(row["index"], "4")
        self.assertEqual(json.loads(row["values_json"]), {"winner": 2})

    def test_binary_resync_after_truncated_frame(self):
        capture = self.root / "input.bin"
        capture.write_bytes(self.frame[:-1] + self.frame)
        report = export_capture_csv(capture, self.output)
        self.assertEqual(report["skipped_invalid"], 1)
        row, = self.read_rows()
        self.assertEqual(row["index"], "1")

    def test_hex_dump(self):
        self.assertEqual(format_hex_dump(b""), "")
        self.assertEqual(format_hex_dump(b"A\x00~\xff!", width=4),
                         "00000000  41 00 7E FF  |A.~.|\n"
                         "00000004  21           |!|")
        self.assertIn("\n00000010  ", format_hex_dump(bytes(range(17))))
        with self.assertRaises(ValueError):
            format_hex_dump(self.frame, width=0)

    def run_cli(self, capture):
        return subprocess.run(
            [sys.executable, "-m", "rm_judge_sim", "--export-csv", str(capture),
             "--csv-out", str(self.output), "--json"],
            cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True,
        )

    def test_cli_export(self):
        capture = self.root / "input.bin"
        capture.write_bytes(self.frame + self.corrupt)
        result = self.run_cli(capture)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {
            "ok": True, "input": str(capture), "output": str(self.output),
            "exported_frames": 1, "skipped_invalid": 1,
        })
        self.assertEqual(len(self.read_rows()), 1)

    def test_cli_missing_file(self):
        result = self.run_cli(self.root / "missing.bin")
        self.assertEqual(result.returncode, 1, result.stderr)
        report = json.loads(result.stdout)
        self.assertFalse(report["ok"])
        self.assertIn("missing.bin", report["error"])
        self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
