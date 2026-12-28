import json
import tempfile
import unittest
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path

from rm_judge_sim import protocol
from rm_judge_sim.__main__ import main
from rm_judge_sim.inspector import audit_capture


class InspectorTests(unittest.TestCase):
    def _default_frame(self, cmd_id: int, seq: int, **overrides) -> tuple[bytes, dict]:
        spec = protocol.MESSAGE_SPECS[cmd_id]
        values = {f.name: f.default for f in spec.fields}
        values.update(overrides)
        payload = spec.encoder(values)
        return protocol.encode_frame(cmd_id, payload, seq), values

    def test_valid_bin_and_jsonl_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            f1, v1 = self._default_frame(0x0206, 0, hit_sequence=1)
            f2, v2 = self._default_frame(0x0206, 1, hit_sequence=2)
            f3, v3 = self._default_frame(0x0303, 2)
            f4, v4 = self._default_frame(0x0303, 3)

            bin_path = Path(tmp) / "cap.bin"
            bin_path.write_bytes(f1 + f2 + f3 + f4)
            rep_bin = audit_capture(bin_path)
            self.assertEqual(rep_bin["valid_frames"], 4)
            self.assertEqual(rep_bin["crc8_errors"], 0)
            self.assertEqual(rep_bin["crc16_errors"], 0)
            self.assertEqual(rep_bin["length_mismatches"], [])
            self.assertEqual(rep_bin["non_monotonic_hits"], 0)
            self.assertEqual(subprocess.run([sys.executable, '-m', 'rm_judge_sim.inspector', str(bin_path)], capture_output=True).returncode, 0)

            jl_path = Path(tmp) / "cap.jsonl"
            rows = [
                {"timestamp": 1.0, "cmd": "0x0206", "seq": 0, "hex": f1.hex(), "values": v1},
                {"timestamp": 1.1, "cmd": "0x0206", "seq": 1, "hex": f2.hex(), "values": v2},
                {"timestamp": 2.0, "cmd": "0x0303", "seq": 2, "hex": f3.hex(), "values": v3},
                {"timestamp": 2.1, "cmd": "0x0303", "seq": 3, "hex": f4.hex(), "values": v4},
            ]
            jl_path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
            rep_jl = audit_capture(jl_path)
            self.assertEqual(rep_jl["valid_frames"], 4)
            self.assertEqual(rep_jl["non_monotonic_hits"], 0)
            self.assertEqual(subprocess.run([sys.executable, '-m', 'rm_judge_sim.inspector', str(jl_path)], capture_output=True).returncode, 0)

    def test_corrupted_crc_and_bad_length_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            good, _ = self._default_frame(0x0201, 5)
            bad_crc = bytearray(good)
            bad_crc[-1] ^= 0xFF
            bad_len = protocol.encode_frame(0x0206, b"\x01\x02", 6)

            bin_path = Path(tmp) / "bad.bin"
            bin_path.write_bytes(good + bytes(bad_crc) + bad_len)
            rep = audit_capture(bin_path)
            self.assertGreaterEqual(rep["crc16_errors"], 1)
            self.assertEqual(len(rep["length_mismatches"]), 1)
            self.assertEqual(subprocess.run([sys.executable, '-m', 'rm_judge_sim.inspector', str(bin_path)], capture_output=True).returncode, 1)

    def test_hit_sequence_non_monotonicity_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            f1, _ = self._default_frame(0x0206, 0, hit_sequence=5)
            f2, _ = self._default_frame(0x0206, 1, hit_sequence=3)
            bin_path = Path(tmp) / "hits.bin"
            bin_path.write_bytes(f1 + f2)
            rep = audit_capture(bin_path)
            self.assertEqual(rep["non_monotonic_hits"], 1)

    def test_inspect_jsonl_markdown_and_json_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            frame, _ = self._default_frame(0x0201, 0)
            capture = Path(tmp) / "valid.jsonl"
            capture.write_text(json.dumps({"hex": frame.hex()}) + "\n", encoding="utf-8")
            with redirect_stdout(StringIO()) as stdout:
                self.assertEqual(main(["--inspect", str(capture)]), 0)
            self.assertTrue(stdout.getvalue().startswith("## UART capture audit"))
            self.assertIn("Frames valid / total — 1 / 1", stdout.getvalue())

            output = Path(tmp) / "reports" / "out.json"
            with redirect_stdout(StringIO()) as stdout:
                self.assertEqual(main(["--inspect", str(capture), "--json", "--report", str(output)]), 0)
            self.assertEqual(json.loads(stdout.getvalue()), audit_capture(capture))
            self.assertEqual(output.read_text(encoding="utf-8"), stdout.getvalue())

    def test_inspect_corrupted_bin(self):
        with tempfile.TemporaryDirectory() as tmp:
            frame, _ = self._default_frame(0x0201, 0)
            corrupted = bytearray(frame)
            corrupted[-1] ^= 0xFF
            capture = Path(tmp) / "corrupted.bin"
            capture.write_bytes(corrupted)
            with redirect_stdout(StringIO()) as stdout:
                self.assertEqual(main(["--inspect", str(capture), "--json"]), 1)
            self.assertGreaterEqual(json.loads(stdout.getvalue())["crc16_errors"], 1)

    def test_inspect_missing_capture(self):
        with tempfile.TemporaryDirectory() as tmp:
            capture = Path(tmp) / "missing.jsonl"
            with redirect_stderr(StringIO()) as stderr:
                self.assertEqual(main(["--inspect", str(capture)]), 1)
            self.assertIn(capture.name, stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
