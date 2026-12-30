"""Audit raw UART captures and simulator JSONL exports."""

import argparse
from collections import Counter
import csv
from datetime import datetime
from io import StringIO
import json
import math
from pathlib import Path
import struct
from typing import Any

from .protocol import MESSAGE_SPECS, PROTOCOL_VERSION, PROTOCOL_YEAR, crc8, crc16, decode_frame


def _timestamp_seconds(value: Any) -> float | None:
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    if isinstance(value, (int, float)) and math.isfinite(value):
        return value
    return None


class _Audit:
    def __init__(self) -> None:
        self.expected_lengths = {
            cmd_id: len(spec.encoder({f.name: f.default for f in spec.fields}))
            for cmd_id, spec in MESSAGE_SPECS.items()
        }
        self.prev_seq: int | None = None
        self.prev_hit: int | None = None
        self.prev_marker: float | None = None
        self.report: dict[str, Any] = {
            "protocol_year": PROTOCOL_YEAR,
            "protocol_version": PROTOCOL_VERSION,
            "time_span": {"first_s": None, "last_s": None, "duration_s": None},
            "total_frames": 0,
            "valid_frames": 0,
            "crc8_errors": 0,
            "crc16_errors": 0,
            "truncated_frames": 0,
            "garbage_bytes": 0,
            "malformed_records": 0,
            "unknown_cmd_ids": Counter(),
            "length_mismatches": [],
            "per_cmd_counts": Counter(),
            "seq_gaps": 0,
            "seq_duplicates": 0,
            "seq_wraps": 0,
            "non_monotonic_hits": 0,
            "map_marker_intervals": {"min_ms": None, "max_ms": None, "count": 0},
        }

    def record(self, cmd_id: int, payload: bytes, seq: int, *,
               timestamp: Any = None, values: Any = None) -> None:
        report = self.report
        current = _timestamp_seconds(timestamp) if timestamp is not None else None
        if current is not None:
            span = report["time_span"]
            if span["first_s"] is None:
                span["first_s"] = span["last_s"] = current
            else:
                span["first_s"] = min(span["first_s"], current)
                span["last_s"] = max(span["last_s"], current)
            span["duration_s"] = round(span["last_s"] - span["first_s"], 6)

        cmd = f"0x{cmd_id:04X}"
        report["per_cmd_counts"][cmd] += 1
        expected = self.expected_lengths.get(cmd_id)
        if expected is None:
            report["unknown_cmd_ids"][cmd] += 1
            return
        if len(payload) != expected:
            report["length_mismatches"].append({
                "cmd": cmd, "expected": expected, "actual": len(payload),
                "index": report["total_frames"] - 1,
            })
            return

        report["valid_frames"] += 1
        if self.prev_seq is not None:
            delta = (seq - self.prev_seq) % 256
            if delta == 0:
                report["seq_duplicates"] += 1
            elif delta > 1:
                report["seq_gaps"] += delta - 1
            if seq < self.prev_seq:
                report["seq_wraps"] += 1
        self.prev_seq = seq

        if cmd_id == 0x0206:
            hit = values.get("hit_sequence") if isinstance(values, dict) else None
            if not isinstance(hit, int):
                hit = struct.unpack_from("<H", payload, 1)[0]
            if self.prev_hit is not None and hit < self.prev_hit:
                report["non_monotonic_hits"] += 1
            self.prev_hit = hit
        elif cmd_id == 0x0303:
            if current is not None and self.prev_marker is not None:
                ms = round((current - self.prev_marker) * 1000, 6)
                stats = report["map_marker_intervals"]
                if stats["count"] == 0:
                    stats["min_ms"] = stats["max_ms"] = ms
                else:
                    stats["min_ms"] = min(stats["min_ms"], ms)
                    stats["max_ms"] = max(stats["max_ms"], ms)
                stats["count"] += 1
            self.prev_marker = current


def _audit_binary(data: bytes, audit: _Audit) -> None:
    report = audit.report
    pos = 0
    while pos < len(data):
        start = data.find(b"\xa5", pos)
        if start == -1:
            report["garbage_bytes"] += len(data) - pos
            break
        report["garbage_bytes"] += start - pos
        report["total_frames"] += 1
        header = data[start:start + 5]
        if len(header) < 5:
            report["truncated_frames"] += 1
            break
        if crc8(header[:4]) != header[4]:
            report["crc8_errors"] += 1
            pos = start + 1
            continue
        total_len = struct.unpack_from("<H", header, 1)[0] + 9
        if start + total_len > len(data):
            report["truncated_frames"] += 1
            break
        frame = data[start:start + total_len]
        if crc16(frame[:-2]) != struct.unpack_from("<H", frame, total_len - 2)[0]:
            report["crc16_errors"] += 1
            pos = start + 1
            continue
        audit.record(*decode_frame(frame))
        pos = start + total_len


def _audit_jsonl(path: Path, audit: _Audit) -> None:
    report = audit.report
    with path.open("rb") as source:
        for line in source:
            if not line.strip():
                continue
            report["total_frames"] += 1
            try:
                entry = json.loads(line)
                frame = bytes.fromhex(entry["hex"])
            except (ValueError, KeyError, TypeError):
                report["malformed_records"] += 1
                continue
            try:
                decoded = decode_frame(frame)
            except ValueError as exc:
                if str(exc).startswith("CRC8"):
                    report["crc8_errors"] += 1
                elif str(exc).startswith("CRC16"):
                    report["crc16_errors"] += 1
                else:
                    report["malformed_records"] += 1
                continue
            audit.record(*decoded, timestamp=entry.get("timestamp"), values=entry.get("values"))


def audit_capture(path: Path) -> dict[str, Any]:
    """Count each binary SOF candidate or nonblank JSONL record, indexed from zero.

    Command counts include all decoded frames. Only known commands with the
    expected payload length contribute to valid_frames and sequence metrics.
    """
    audit = _Audit()
    if path.suffix.lower() == ".bin":
        _audit_binary(path.read_bytes(), audit)
    elif path.suffix.lower() == ".jsonl":
        _audit_jsonl(path, audit)
    else:
        raise ValueError("Expected a .bin or .jsonl capture")
    return audit.report


def format_audit_csv(report: dict[str, Any]) -> str:
    """Summarize the audit as CSV, counting each frame with an unknown command."""
    output = StringIO()
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(("section", "name", "value"))
    for name in (
        "total_frames", "valid_frames", "crc8_errors", "crc16_errors",
        "truncated_frames", "malformed_records", "length_mismatches",
        "unknown_cmd_ids", "seq_gaps", "seq_duplicates", "non_monotonic_hits",
    ):
        value = report[name]
        if name == "length_mismatches":
            value = len(value)
        elif name == "unknown_cmd_ids":
            value = sum(value.values())
        writer.writerow(("metric", name, value))

    duration = report["time_span"]["duration_s"]
    if duration is not None:
        writer.writerow(("time_span", "duration_s", duration))
    for cmd, count in sorted(report["per_cmd_counts"].items()):
        writer.writerow(("cmd_count", cmd, count))
    return output.getvalue()


def format_report(report: dict[str, Any]) -> str:
    """Render a compact Markdown summary of an audit."""
    r = report
    commands = ", ".join(f"{cmd} × {n}" for cmd, n in sorted(r["per_cmd_counts"].items()))
    unknown = ", ".join(f"{cmd} × {n}" for cmd, n in sorted(r["unknown_cmd_ids"].items()))
    stats = r["map_marker_intervals"]
    intervals = f"{stats['count']} intervals"
    if stats["count"]:
        intervals += f", min {stats['min_ms']} ms, max {stats['max_ms']} ms"
    lines = [
        f"## UART capture audit · {r['protocol_year']} v{r['protocol_version']}",
        f"- Frames valid / total — {r['valid_frames']} / {r['total_frames']}",
        f"- CRC8 errors {r['crc8_errors']}, CRC16 errors {r['crc16_errors']}, "
        f"truncated frames {r['truncated_frames']}",
        f"- Malformed records {r['malformed_records']}, garbage bytes {r['garbage_bytes']}",
        f"- Commands — {commands or 'none'}",
        f"- Unknown commands — {unknown or 'none'}",
        f"- Payload length mismatches {len(r['length_mismatches'])}",
        f"- Sequence gaps {r['seq_gaps']}, duplicates {r['seq_duplicates']}, wraps {r['seq_wraps']}",
        f"- 0x0206 hit sequence decreases (including wraps) {r['non_monotonic_hits']}",
        f"- 0x0303 map markers — {intervals}",
    ]
    duration = r["time_span"]["duration_s"]
    if duration is not None:
        lines.append(f"- Capture duration — {duration:.3f} s")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path, help="Capture file (.bin or .jsonl)")
    parser.add_argument("--json-out", type=Path, help="Write the full audit as JSON")
    args = parser.parse_args()
    try:
        report = audit_capture(args.path)
        if args.json_out is not None:
            output = json.dumps(report, indent=2, ensure_ascii=False)
            args.json_out.write_text(output + "\n", encoding="utf-8")
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(format_report(report))
    errors = ("crc8_errors", "crc16_errors", "truncated_frames", "malformed_records",
              "length_mismatches", "unknown_cmd_ids")
    return int(any(report[key] for key in errors))


if __name__ == "__main__":
    raise SystemExit(main())
