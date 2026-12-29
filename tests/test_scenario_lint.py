"""Scenario lint and capture comparison tests using local JSON fixtures."""

from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest

from rm_judge_sim.__main__ import main
from rm_judge_sim.protocol import MESSAGE_SPECS, PROTOCOL_VERSION, encode_frame
from rm_judge_sim.scenario_lint import diff_captures, lint_scenario


class ScenarioLintTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.scene = self.root / "scene.json"

    def write_scene(self, **changes):
        data = {"name": "Example", "protocol_version": PROTOCOL_VERSION,
                "initial": {}, "events": [], **changes}
        self.scene.write_text(json.dumps(data), encoding="utf-8")

    def test_repository_scenarios(self):
        paths = sorted((Path(__file__).resolve().parents[1] / "scenarios").glob("*.json"))
        self.assertTrue(paths)
        for path in paths:
            with self.subTest(path=path):
                report = lint_scenario(path)
                self.assertTrue(report["ok"], report["findings"])

    def test_missing_invalid_json_and_non_object(self):
        for content, code in [(None, "read_error"), ("{", "invalid_json"), ("[]", "invalid_root")]:
            with self.subTest(content=content):
                if content is not None:
                    self.scene.write_text(content, encoding="utf-8")
                report = lint_scenario(self.scene)
                self.assertFalse(report["ok"])
                self.assertEqual(report["findings"][0]["code"], code)

    def test_invalid_shapes(self):
        self.write_scene(name=None, initial=[], events={})
        self.assertEqual(lint_scenario(self.scene)["error_count"], 3)
        self.write_scene(events=[None, {"at_ms": 0, "updates": [], "emit": "0x0001"},
                                 {"at_ms": 1, "updates": {"0x0001": []}}])
        self.assertEqual(lint_scenario(self.scene)["error_count"], 4)

    def test_unknown_commands_and_encoding_failures(self):
        self.write_scene(initial={"0xFFFF": {}, "0x0002": {"winner": 999}},
                         events=[{"at_ms": 0, "updates": {"0xFFFF": {}, "0x0001": {"game_type": -1}},
                                  "emit": ["0xFFFF"]}])
        report = lint_scenario(self.scene)
        self.assertFalse(report["ok"])
        self.assertEqual(report["error_count"], 5)
        unknown = [f for f in report["findings"] if f["code"] == "unknown_cmd_id"]
        self.assertEqual(len(unknown), 3)
        errors = [f["message"] for f in report["findings"] if f["code"] == "encoding_error"]
        self.assertIn("initial 0x0002", errors[0])
        self.assertIn("events[0].updates 0x0001", errors[1])

    def test_invalid_timestamps(self):
        self.write_scene(events=[{"at_ms": value} for value in (-1, True, 1.5, None)])
        report = lint_scenario(self.scene)
        self.assertFalse(report["ok"])
        self.assertEqual(report["error_count"], 4)

    def test_version_and_timing_warnings(self):
        self.write_scene(protocol_version="old", events=[{"at_ms": t} for t in (10, 5, 5)])
        report = lint_scenario(self.scene)
        self.assertTrue(report["ok"])
        self.assertEqual(report["warning_count"], 3)
        self.assertCountEqual([f["code"] for f in report["findings"]],
                              ["protocol_version", "out_of_order", "duplicate_at_ms"])

    def test_burst_includes_frame_overhead_and_repeated_commands(self):
        # Each 0x0002 frame is 10 bytes. At 115200 8N1, 576 bytes take 50 ms.
        self.write_scene(events=[{"at_ms": 0, "emit": [2] * 57},
                                 {"at_ms": 1, "emit": ["0x0002"] * 58}])
        report = lint_scenario(self.scene)
        self.assertTrue(report["ok"])
        self.assertEqual(report["warning_count"], 1)
        self.assertIn("580 bytes", report["findings"][0]["message"])

    def capture(self, name, commands):
        path = self.root / name
        with path.open("w", encoding="utf-8") as stream:
            for seq, cmd_id in enumerate(commands):
                spec = MESSAGE_SPECS[cmd_id]
                frame = encode_frame(cmd_id, spec.encode_payload(spec.defaults()), seq)
                stream.write(json.dumps({"hex": frame.hex()}) + "\n")
        return path

    def test_identical_captures(self):
        a = self.capture("a.jsonl", [1, 2])
        b = self.capture("b.jsonl", [1, 2])
        report = diff_captures(a, b)
        self.assertTrue(report["identical"])
        self.assertFalse(any(report["metric_deltas"].values()))
        self.assertEqual(report["per_cmd_deltas"], {"added": {}, "removed": {}, "changed": {}})

    def test_modified_captures(self):
        a = self.capture("a.jsonl", [1, 2])
        b = self.capture("b.jsonl", [2, 2, 3])
        with b.open("a", encoding="utf-8") as stream:
            stream.write("broken record\n")
        report = diff_captures(a, b)
        self.assertFalse(report["identical"])
        self.assertEqual(report["metric_deltas"], {
            "total_frames": 2, "valid_frames": 1, "malformed_records": 1,
            "crc8_errors": 0, "crc16_errors": 0, "truncated_frames": 0,
            "seq_gaps": 0, "seq_duplicates": 0, "non_monotonic_hits": 0,
        })
        self.assertEqual(report["per_cmd_deltas"], {
            "added": {"0x0003": 1}, "removed": {"0x0001": -1}, "changed": {"0x0002": 1},
        })

    def run_cli(self, *args, status=0):
        output = StringIO()
        with redirect_stdout(output):
            self.assertEqual(main(list(map(str, args))), status)
        return output.getvalue()

    def test_lint_cli(self):
        self.write_scene()
        report = self.root / "reports" / "lint.json"
        output = self.run_cli("--lint-scenario", self.scene, "--report", report)
        self.assertIn("## Scenario lint", output)
        self.assertTrue(json.loads(report.read_text(encoding="utf-8"))["ok"])
        self.write_scene(events=[{"at_ms": -1}])
        output = self.run_cli("--lint-scenario", self.scene, "--json", status=1)
        self.assertFalse(json.loads(output)["ok"])

    def test_diff_cli(self):
        a = self.capture("a.jsonl", [1])
        b = self.capture("b.jsonl", [2])
        report = self.root / "diff.json"
        output = self.run_cli("--diff-captures", a, b, "--json", "--report", report)
        self.assertEqual(json.loads(output), json.loads(report.read_text(encoding="utf-8")))
        self.assertFalse(json.loads(output)["identical"])
        self.assertIn("0x0002 +1", self.run_cli("--diff-captures", a, b))
        output = self.run_cli("--diff-captures", a, self.root / "missing.jsonl", "--json", status=1)
        self.assertIn("error", json.loads(output))


if __name__ == "__main__":
    unittest.main()
