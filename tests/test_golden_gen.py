"""Golden capture generation and headless CLI tests."""

from contextlib import redirect_stdout
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest

from rm_judge_sim.__main__ import main
from rm_judge_sim.golden_gen import generate_golden_capture
from rm_judge_sim.inspector import audit_capture
from rm_judge_sim.protocol import PROTOCOL_VERSION, PROTOCOL_YEAR


SCENARIO = Path(__file__).resolve().parents[1] / "scenarios" / "sentry_posture.json"


class GoldenCaptureTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.out_dir = Path(temporary.name)

    def test_capture_round_trip(self):
        manifest = generate_golden_capture(SCENARIO, self.out_dir)
        path = self.out_dir / "sentry_posture.manifest.json"
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), manifest)
        self.assertEqual(manifest["protocol_year"], PROTOCOL_YEAR)
        self.assertEqual(manifest["protocol_version"], PROTOCOL_VERSION)
        self.assertEqual(manifest["duration_ms"], 7000)
        self.assertGreater(manifest["frame_count"], 0)

        for suffix in ("bin", "jsonl"):
            with self.subTest(suffix=suffix):
                capture = self.out_dir / f"sentry_posture.{suffix}"
                data = capture.read_bytes()
                self.assertEqual(manifest[f"{suffix}_bytes"], len(data))
                self.assertEqual(manifest[f"{suffix}_sha256"], sha256(data).hexdigest())
                report = audit_capture(capture)
                self.assertEqual(report["valid_frames"], manifest["frame_count"])
                for key in ("crc8_errors", "crc16_errors", "truncated_frames", "malformed_records"):
                    self.assertEqual(report[key], 0, key)

        lines = (self.out_dir / "sentry_posture.jsonl").read_bytes().splitlines()
        records = [json.loads(line) for line in lines]
        self.assertEqual(records[0]["timestamp"], 0.0)
        self.assertEqual(records[-1]["timestamp"], 7.0)
        self.assertEqual(records[0]["cmd_id"], 0x0303)
        self.assertEqual(records[0]["values"]["target_position_x"], 10.0)
        self.assertEqual(b"".join(bytes.fromhex(row["hex"]) for row in records),
                         (self.out_dir / "sentry_posture.bin").read_bytes())

    def test_deterministic_captures(self):
        first, second = self.out_dir / "first", self.out_dir / "second"
        self.assertEqual(generate_golden_capture(SCENARIO, first),
                         generate_golden_capture(SCENARIO, second))
        for name in ("sentry_posture.bin", "sentry_posture.jsonl"):
            self.assertEqual((first / name).read_bytes(), (second / name).read_bytes())

    def test_cli_json_and_report(self):
        output = StringIO()
        report = self.out_dir / "report.json"
        with redirect_stdout(output):
            status = main(["--generate-golden", str(SCENARIO), "--out-dir", str(self.out_dir),
                           "--duration-ms", "200", "--json", "--report", str(report)])
        self.assertEqual(status, 0)
        manifest = json.loads(output.getvalue())
        self.assertEqual(manifest["duration_ms"], 200)
        self.assertEqual(manifest, json.loads(report.read_text(encoding="utf-8")))
        self.assertTrue((self.out_dir / "sentry_posture.bin").is_file())

    def test_cli_missing_scenario(self):
        output = StringIO()
        with redirect_stdout(output):
            status = main(["--generate-golden", str(self.out_dir / "missing.json"),
                           "--out-dir", str(self.out_dir), "--json"])
        self.assertEqual(status, 1)
        self.assertFalse(json.loads(output.getvalue())["ok"])


if __name__ == "__main__":
    unittest.main()
