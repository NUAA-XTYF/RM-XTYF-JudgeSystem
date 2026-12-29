"""Tests for UART replay measurements and command-line exports."""

from contextlib import redirect_stdout
import csv
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest

from rm_judge_sim.__main__ import main
from rm_judge_sim.protocol import encode_frame
from rm_judge_sim.replay_stats import (
    analyze_replay_stats, format_replay_stats_csv, format_replay_stats_markdown,
)


class ReplayStatsTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def capture(self, timestamps):
        path = self.root / "capture.jsonl"
        with path.open("w", encoding="utf-8") as output:
            for seq, timestamp in enumerate(timestamps):
                frame = encode_frame(0x0002, b"\x01", seq)
                print(json.dumps({"timestamp": timestamp, "hex": frame.hex()}), file=output)
        return path

    def test_periodic_stream(self):
        stats = analyze_replay_stats(self.capture([i / 10 for i in range(11)]))
        self.assertEqual(stats["total_valid_frames"], 11)
        self.assertEqual(stats["total_wire_bytes"], 110)
        self.assertEqual(stats["duration_s"], 1)
        self.assertEqual(stats["avg_bandwidth_bps"], 1100)
        self.assertAlmostEqual(stats["utilization_pct"], 1100 * 100 / 115200)
        row = stats["per_cmd"]["0x0002"]
        self.assertEqual(row["avg_hz"], 10)
        for field in ("min_dt_ms", "p50_dt_ms", "p95_dt_ms", "max_dt_ms"):
            self.assertAlmostEqual(row[field], 100)
        self.assertAlmostEqual(row["jitter_std_ms"], 0)

    def test_irregular_intervals(self):
        stats = analyze_replay_stats(self.capture([0, 0.125, 0.5]))
        row = stats["per_cmd"]["0x0002"]
        self.assertEqual(row["avg_hz"], 4)
        self.assertEqual(row["p50_dt_ms"], 250)
        self.assertEqual(row["p95_dt_ms"], 362.5)
        self.assertEqual(row["jitter_std_ms"], 125)

    def test_binary_counts_only_valid_frames(self):
        path = self.root / "capture.bin"
        status = encode_frame(0x0001, bytes(11), 0)
        result = encode_frame(0x0002, b"\x01", 1)
        corrupt = result[:-1] + bytes([result[-1] ^ 1])
        path.write_bytes(b"noise" + status + corrupt + encode_frame(0x0002, b"", 2) + result + result)
        stats = analyze_replay_stats(path)
        self.assertEqual(stats["total_valid_frames"], 3)
        self.assertEqual(stats["total_wire_bytes"], 40)
        for field in ("duration_s", "avg_bandwidth_bps", "utilization_pct"):
            self.assertIsNone(stats[field])
        self.assertEqual(stats["per_cmd"]["0x0001"]["count"], 1)
        row = stats["per_cmd"]["0x0002"]
        self.assertEqual(row["count"], 2)
        self.assertEqual(row["wire_bytes"], 20)
        self.assertEqual(row["byte_share_pct"], 50)
        self.assertIsNone(row["avg_hz"])
        self.assertIsNone(row["jitter_std_ms"])

    def test_formatters(self):
        stats = analyze_replay_stats(self.capture(["2026-01-01T00:00:00Z", "2026-01-01T00:00:01Z"]))
        markdown = format_replay_stats_markdown(stats)
        self.assertIn("115200 bps 8N1", markdown)
        self.assertIn("| 0x0002 | 2 | 20 | 100.000% | 1.000 |", markdown)
        text = format_replay_stats_csv(stats)
        self.assertEqual(text.splitlines()[0], "cmd_id,count,wire_bytes,byte_share_pct,avg_hz,"
                         "min_dt_ms,p50_dt_ms,p95_dt_ms,max_dt_ms,jitter_std_ms")
        row, = csv.DictReader(StringIO(text))
        self.assertEqual(row["cmd_id"], "0x0002")
        self.assertEqual(float(row["p95_dt_ms"]), 1000)

    def test_cli_exports(self):
        path = self.capture([0, 1])
        report = self.root / "report.json"
        table = self.root / "tables" / "stats.csv"
        with redirect_stdout(StringIO()) as output:
            code = main(["--replay-stats", str(path), "--baud-rate", "57600", "--json",
                         "--report", str(report), "--csv-out", str(table)])
        self.assertEqual(code, 0)
        stats = json.loads(output.getvalue())
        self.assertEqual(stats, json.loads(report.read_text(encoding="utf-8")))
        self.assertAlmostEqual(stats["utilization_pct"], 200 * 100 / 57600)
        self.assertEqual(table.read_text(encoding="utf-8"), format_replay_stats_csv(stats))

    def test_cli_missing_file(self):
        with redirect_stdout(StringIO()) as output:
            code = main(["--replay-stats", str(self.root / "missing.bin"), "--json"])
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(output.getvalue())["ok"])


if __name__ == "__main__":
    unittest.main()
