"""Check scenario JSON and compare UART capture audits without starting the GUI."""

import csv
import io
import json
from pathlib import Path
import struct
from typing import Any

from .inspector import audit_capture
from .protocol import MESSAGE_SPECS, PROTOCOL_VERSION, SERIAL_BAUDRATE, encode_frame
from .scenario import command_id


def lint_scenario(path: Path) -> dict[str, Any]:
    """Collect independent findings so a single run can diagnose multiple events."""
    findings = []
    name = ""
    events = []

    def finding(severity, code, message):
        findings.append({"severity": severity, "code": code, "message": message})

    def result():
        errors = sum(item["severity"] == "error" for item in findings)
        return {"ok": errors == 0, "path": str(path), "name": name, "event_count": len(events),
                "error_count": errors, "warning_count": len(findings) - errors, "findings": findings}

    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except OSError as exc:
        finding("error", "read_error", str(exc))
        return result()
    except ValueError as exc:
        finding("error", "invalid_json", str(exc))
        return result()
    if not isinstance(data, dict):
        finding("error", "invalid_root", "Scenario must be a JSON object")
        return result()

    version = data.get("protocol_version")
    if version != PROTOCOL_VERSION:
        finding("warning", "protocol_version", f"Expected protocol_version {PROTOCOL_VERSION}, got {version!r}")
    if isinstance(data.get("name"), str) and data["name"].strip():
        name = data["name"]
    else:
        finding("error", "invalid_name", "name must be a nonempty string")

    def resolve(key, location):
        try:
            return command_id(key, MESSAGE_SPECS)
        except ValueError as exc:
            finding("error", "unknown_cmd_id", f"{location} [{key!r}] — {exc}")
            return None

    def check_updates(updates, location):
        if not isinstance(updates, dict):
            finding("error", "invalid_updates", f"{location} must be an object")
            return
        seen = set()
        for key, fields in updates.items():
            cmd_id = resolve(key, location)
            if cmd_id is None:
                continue
            label = f"{location} 0x{cmd_id:04X}"
            if cmd_id in seen:
                finding("error", "duplicate_cmd_id", f"{label} occurs more than once")
            seen.add(cmd_id)
            if not isinstance(fields, dict):
                finding("error", "invalid_fields", f"{label} fields must be an object")
                continue
            spec = MESSAGE_SPECS[cmd_id]
            try:
                spec.encode_payload({**spec.defaults(), **fields})
            except (ValueError, TypeError, OverflowError, KeyError, struct.error) as exc:
                finding("error", "encoding_error", f"{label} — {exc}")

    check_updates(data.get("initial", {}), "initial")
    events = data.get("events", [])
    if not isinstance(events, list):
        events = []
        finding("error", "invalid_events", "events must be an array")
        return result()

    previous_ms = -1
    seen_times = set()
    frame_sizes = {}
    for index, event in enumerate(events):
        location = f"events[{index}]"
        if not isinstance(event, dict):
            finding("error", "invalid_event", f"{location} must be an object")
            continue
        at_ms = event.get("at_ms")
        if type(at_ms) is not int or at_ms < 0:
            finding("error", "invalid_at_ms", f"{location}.at_ms must be a non-negative integer")
        else:
            if at_ms < previous_ms:
                finding("warning", "out_of_order", f"{location}.at_ms {at_ms} is earlier than {previous_ms}")
            if at_ms in seen_times:
                finding("warning", "duplicate_at_ms", f"{location}.at_ms repeats {at_ms}")
            seen_times.add(at_ms)
            previous_ms = at_ms

        check_updates(event.get("updates", {}), f"{location}.updates")
        emit = event.get("emit", [])
        if not isinstance(emit, list):
            finding("error", "invalid_emit", f"{location}.emit must be an array")
            continue
        burst_bytes = 0
        for offset, key in enumerate(emit):
            cmd_id = resolve(key, f"{location}.emit[{offset}]")
            if cmd_id is None:
                continue
            if cmd_id not in frame_sizes:
                spec = MESSAGE_SPECS[cmd_id]
                frame_sizes[cmd_id] = len(encode_frame(cmd_id, spec.encode_payload(spec.defaults()), 0))
            burst_bytes += frame_sizes[cmd_id]
        wire_ms = burst_bytes * 10 * 1000 / SERIAL_BAUDRATE  # 8N1
        if wire_ms > 50:
            finding("warning", "uart_burst", f"{location}.emit sends {burst_bytes} bytes in {wire_ms:.2f} ms")
    return result()


def diff_captures(path_a: Path, path_b: Path) -> dict[str, Any]:
    """Compare audit metrics and command counts using signed B minus A deltas."""
    a, b = audit_capture(path_a), audit_capture(path_b)
    metrics = ("total_frames", "valid_frames", "crc8_errors", "crc16_errors",
               "truncated_frames", "malformed_records", "seq_gaps", "seq_duplicates",
               "non_monotonic_hits")
    deltas = {key: b[key] - a[key] for key in metrics}
    a_dur, b_dur = a["time_span"]["duration_s"], b["time_span"]["duration_s"]
    duration_delta = b_dur - a_dur if a_dur is not None and b_dur is not None else None
    before, after = a["per_cmd_counts"], b["per_cmd_counts"]
    commands = {"added": {}, "removed": {}, "changed": {}}
    for cmd in sorted(before.keys() | after.keys()):
        delta = after.get(cmd, 0) - before.get(cmd, 0)
        if delta:
            group = "added" if cmd not in before else "removed" if cmd not in after else "changed"
            commands[group][cmd] = delta
    return {"path_a": str(path_a), "path_b": str(path_b), "metric_deltas": deltas,
            "duration_delta_s": duration_delta,
            "per_cmd_deltas": commands, "identical": not any(deltas.values()) and not any(commands.values())}


def format_lint_report(result: dict[str, Any]) -> str:
    lines = [
        f"## Scenario lint · {result['name'] or result['path']}",
        f"- {result['event_count']} events, {result['error_count']} errors, {result['warning_count']} warnings",
    ]
    for item in result["findings"]:
        lines.append(f"- **{item['severity']}** [{item['code']}] {item['message']}")
    return "\n".join(lines)


def format_lint_csv(result: dict[str, Any]) -> str:
    output = io.StringIO()
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(("severity", "code", "message"))
    for item in result["findings"]:
        writer.writerow((item["severity"], item["code"], item["message"]))
    return output.getvalue()


def format_diff_report(result: dict[str, Any]) -> str:
    lines = ["## UART capture diff (B − A)", f"- A — {result['path_a']}", f"- B — {result['path_b']}"]
    if result["identical"]:
        lines.append("- Identical metrics and command counts")
    deltas = result["metric_deltas"]
    if any(deltas.values()):
        lines.extend(["", "| metric | delta (B − A) |", "| --- | ---: |"])
        lines.extend(f"| {key} | {delta:+d} |" for key, delta in deltas.items() if delta)
        errors = ("crc8_errors", "crc16_errors", "truncated_frames", "malformed_records")
        error_delta = sum(deltas[key] for key in errors)
        lines.extend(["", f"- Error delta {error_delta:+d} (CRC, truncated frames, malformed records)"])
    for group, counts in result["per_cmd_deltas"].items():
        if counts:
            changes = ", ".join(f"{cmd} {delta:+d}" for cmd, delta in counts.items())
            lines.append(f"- Commands {group} — {changes}")
    duration_delta = result["duration_delta_s"]
    if duration_delta is not None:
        lines.append(f"- Duration delta {duration_delta:+.3f} s")
    return "\n".join(lines)


def format_diff_csv(result: dict[str, Any]) -> str:
    output = io.StringIO()
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(("section", "name", "delta"))
    for key, delta in result["metric_deltas"].items():
        writer.writerow(("metric", key, delta))
    if result["duration_delta_s"] is not None:
        writer.writerow(("duration", "duration_delta_s", f"{result['duration_delta_s']:.6f}"))
    for group in ("added", "removed", "changed"):
        for cmd, delta in result["per_cmd_deltas"][group].items():
            writer.writerow((f"cmd_{group}", cmd, delta))
    return output.getvalue()
