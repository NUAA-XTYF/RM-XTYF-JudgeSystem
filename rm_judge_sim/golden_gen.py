"""Generate reproducible UART captures using the simulator's virtual clock."""

from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
from typing import Any

from .engine import Simulator
from .protocol import PROTOCOL_VERSION, PROTOCOL_YEAR
from .scenario import Scenario


class _GoldenReport(dict[str, Any]):
    """Keep display-only counts outside the serialized manifest."""

    command_counts: Counter[int]


def generate_golden_capture(
    scenario_path: Path, out_dir: Path, *, duration_ms: int | None = None, step_ms: int = 10
) -> dict[str, Any]:
    """Run through the inclusive end time and write both captures and their manifest."""
    scenario = Scenario.from_file(scenario_path)
    if duration_ms is None:
        duration_ms = (scenario.events[-1].at_ms if scenario.events else 0) + 1000
    if type(duration_ms) is not int or duration_ms < 0:
        raise ValueError("duration_ms 必须是非负整数")
    if type(step_ms) is not int or step_ms <= 0:
        raise ValueError("step_ms 必须是正整数")

    now_ms = 0
    simulator = Simulator(clock=lambda: now_ms / 1000)
    simulator.load_scenario(scenario)
    simulator.start_scenario()

    out_dir.mkdir(parents=True, exist_ok=True)
    stem = scenario_path.stem
    bin_path = out_dir / f"{stem}.bin"
    jsonl_path = out_dir / f"{stem}.jsonl"
    bin_hash, jsonl_hash = sha256(), sha256()
    command_counts: Counter[int] = Counter()
    with bin_path.open("wb") as binary, jsonl_path.open("wb") as jsonl:
        while True:
            # Consume each tick directly because the simulator's history is bounded.
            for record in simulator.tick():
                entry = {
                    "protocol_year": PROTOCOL_YEAR,
                    "protocol_version": PROTOCOL_VERSION,
                    "timestamp": record.timestamp,
                    "cmd_id": record.cmd_id,
                    "cmd": f"0x{record.cmd_id:04X}",
                    "seq": record.seq,
                    "hex": record.frame.hex(),
                    "values": record.values,
                }
                line = (json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
                binary.write(record.frame)
                bin_hash.update(record.frame)
                jsonl.write(line)
                jsonl_hash.update(line)
                command_counts[record.cmd_id] += 1
            if now_ms == duration_ms:
                break
            now_ms = min(now_ms + step_ms, duration_ms)

    manifest = {
        "ok": True,
        "scenario": scenario_path.name,
        "protocol_year": PROTOCOL_YEAR,
        "protocol_version": PROTOCOL_VERSION,
        "duration_ms": duration_ms,
        "step_ms": step_ms,
        "frame_count": sum(command_counts.values()),
        "bin_bytes": bin_path.stat().st_size,
        "jsonl_bytes": jsonl_path.stat().st_size,
        "bin_sha256": bin_hash.hexdigest(),
        "jsonl_sha256": jsonl_hash.hexdigest(),
    }
    (out_dir / f"{stem}.manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    report = _GoldenReport(manifest)
    report.command_counts = command_counts
    return report


def format_golden_report(manifest: dict[str, Any]) -> str:
    lines = [
        f"已生成 {manifest['scenario']} 的基准抓包，共 {manifest['frame_count']} 帧，"
        f"BIN {manifest['bin_bytes']} 字节，JSONL {manifest['jsonl_bytes']} 字节"
    ]
    if isinstance(manifest, _GoldenReport):
        commands = ", ".join(
            f"0x{cmd_id:04X} × {count}"
            for cmd_id, count in sorted(manifest.command_counts.items())
        )
        lines.append(f"Commands — {commands or 'none'}")
    else:
        lines.append("Commands — unavailable")
    duration_ms = manifest["duration_ms"]
    if duration_ms > 0:
        avg_rate_bps = manifest["bin_bytes"] * 1000 / duration_ms
        lines.append(f"avg_rate_bps — {avg_rate_bps:.2f} bytes/s")
    return "\n".join(lines)
