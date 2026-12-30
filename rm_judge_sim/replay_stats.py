"""Measure command timing and 8N1 bandwidth in UART captures."""

from collections import Counter, defaultdict
import csv
from io import StringIO
from itertools import pairwise
from pathlib import Path
from statistics import median, pstdev, quantiles
from typing import Any

from .inspector import _Audit, _audit_binary, _audit_jsonl, _timestamp_seconds
from .protocol import SERIAL_BAUDRATE


_TIMING = ("avg_hz", "min_dt_ms", "p50_dt_ms", "p95_dt_ms", "max_dt_ms", "jitter_std_ms")
_COLUMNS = ("cmd_id", "count", "wire_bytes", "byte_share_pct", *_TIMING)


class _ReplayStats(_Audit):
    """Collect valid frames using the inspector's decoders and payload sizes."""

    def __init__(self) -> None:
        super().__init__()
        self.counts: Counter[int] = Counter()
        self.timestamps: dict[int, list[float]] = defaultdict(list)

    def record(self, cmd_id: int, payload: bytes, seq: int, *,
               timestamp: Any = None, values: Any = None) -> None:
        if self.expected_lengths.get(cmd_id) != len(payload):
            return
        self.counts[cmd_id] += 1
        seconds = _timestamp_seconds(timestamp)
        if seconds is not None:
            self.timestamps[cmd_id].append(seconds)


def _timing(times: list[float]) -> dict[str, float | None]:
    if len(times) < 2:
        return dict.fromkeys(_TIMING)
    span = times[-1] - times[0]
    intervals = [(end - start) * 1000 for start, end in pairwise(times)]
    p95 = quantiles(intervals, n=20, method="inclusive")[-1] if len(intervals) > 1 else intervals[0]
    return {
        "avg_hz": len(intervals) / span if span else None,
        "min_dt_ms": min(intervals),
        "p50_dt_ms": median(intervals),
        "p95_dt_ms": p95,
        "max_dt_ms": max(intervals),
        "jitter_std_ms": pstdev(intervals),
    }


def analyze_replay_stats(path: Path, *, baud_rate: int = SERIAL_BAUDRATE) -> dict[str, Any]:
    """Measure all valid wire bytes over the span of valid frame timestamps."""
    if baud_rate <= 0:
        raise ValueError("Baud rate must be positive")
    capture = _ReplayStats()
    if path.suffix.lower() == ".bin":
        _audit_binary(path.read_bytes(), capture)
    elif path.suffix.lower() == ".jsonl":
        _audit_jsonl(path, capture)
    else:
        raise ValueError("Expected a .bin or .jsonl capture")

    # Each frame adds a five-byte header, two-byte command and two-byte CRC.
    wire_bytes = {cmd: n * (capture.expected_lengths[cmd] + 9)
                  for cmd, n in capture.counts.items()}
    total = sum(wire_bytes.values())
    groups = capture.timestamps.values()
    for times in groups:
        times.sort()
    duration = max(t[-1] for t in groups) - min(t[0] for t in groups) if groups else None

    per_cmd = {}
    for cmd, size in sorted(wire_bytes.items()):
        per_cmd[f"0x{cmd:04X}"] = {
            "count": capture.counts[cmd],
            "wire_bytes": size,
            "byte_share_pct": size * 100 / total,
            **_timing(capture.timestamps.get(cmd, [])),
        }

    return {
        "baud_rate": baud_rate,
        "total_valid_frames": sum(capture.counts.values()),
        "total_wire_bytes": total,
        "duration_s": duration,
        "avg_bandwidth_bps": total * 10 / duration if duration else None,
        "utilization_pct": total * 10 * 100 / (duration * baud_rate) if duration else None,
        "per_cmd": per_cmd,
    }


def format_replay_stats_csv(stats: dict[str, Any]) -> str:
    """Export one row per command, leaving unavailable measurements blank."""
    output = StringIO()
    writer = csv.DictWriter(output, fieldnames=_COLUMNS, lineterminator="\n")
    writer.writeheader()
    for cmd, row in stats["per_cmd"].items():
        writer.writerow({"cmd_id": cmd, **row})
    return output.getvalue()


def format_replay_stats_markdown(stats: dict[str, Any], *, top_n: int = 3) -> str:
    """Render the capture summary and per-command timing table."""
    def display(value, unit=""):
        return "—" if value is None else f"{value:.3f}{unit}"

    pct = stats["utilization_pct"]
    utilization = display(pct, "%")
    if pct is not None:
        level = "normal" if pct < 50 else "elevated" if pct < 80 else "high"
        utilization += f" ({level})"

    ranked = sorted(stats["per_cmd"].items(), key=lambda item: item[1]["byte_share_pct"], reverse=True)
    top = []
    for cmd, row in ranked[:max(1, int(top_n))]:
        hz = "" if row["avg_hz"] is None else f", {row['avg_hz']:.1f} Hz"
        top.append(f"{cmd} ({row['byte_share_pct']:.1f}%{hz})")

    lines = [
        f"## UART replay statistics · {stats['baud_rate']} bps 8N1",
        f"- **Total frames**: {stats['total_valid_frames']}",
        f"- **Wire bytes**: {stats['total_wire_bytes']}",
        f"- **Duration**: {display(stats['duration_s'], ' s')}",
        f"- **Average bandwidth**: {display(stats['avg_bandwidth_bps'], ' bps')}",
        f"- **Utilization level**: {utilization}",
        f"- **Top bandwidth commands**: {', '.join(top) or '—'}",
        "",
        "| Command | Count | Wire bytes | Byte share | Avg Hz | Min Δt (ms) | "
        "p50 Δt (ms) | p95 Δt (ms) | Max Δt (ms) | Jitter σ (ms) |",
        "|" + "---|" * len(_COLUMNS),
    ]
    for cmd, row in stats["per_cmd"].items():
        timing = " | ".join(display(row[key]) for key in _TIMING)
        lines.append(f"| {cmd} | {row['count']} | {row['wire_bytes']} | "
                     f"{display(row['byte_share_pct'], '%')} | {timing} |")
    return "\n".join(lines)
