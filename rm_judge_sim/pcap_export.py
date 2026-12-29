"""Export decoded UART captures and render individual frames as hex dumps."""

import csv
import json
from pathlib import Path
import struct
from typing import Any

from .inspector import _timestamp_seconds
from .protocol import (
    EVENT_FIELDS, EVENT_FIELDS_2, MESSAGE_SPECS, SENTRY_BITS, SENTRY_BITS_2,
    SENTRY_BITS_3, crc8, decode_frame,
)


_COLUMNS = ("index", "timestamp", "cmd_id", "cmd_name", "seq", "payload_bytes",
            "frame_bytes", "values_json", "hex")

# Mirror the little-endian encoders in protocol.py, including reserved bytes.
_FORMATS = {
    0x0001: "BHQ", 0x0002: "B", 0x0003: "H2xHHhHHHHHHH",
    0x0101: "II", 0x0104: "BBB",
    0x0201: "BBHHHHHfB", 0x0202: "8xHHH", 0x0203: "fff", 0x0204: "BHBBH",
    0x0206: "BHhh", 0x0207: "BBBf", 0x0208: "HHHH", 0x0209: "IH",
    0x020B: "2f8x4f8x", 0x020D: "IHQ", 0x0303: "ffBBH",
}


def _decode_values(cmd_id: int, payload: bytes) -> dict[str, int | float]:
    values = struct.unpack("<" + _FORMATS[cmd_id], payload)
    if cmd_id in (0x0001, 0x0206):
        values = (values[0] & 15, values[0] >> 4, *values[1:])
    elif cmd_id == 0x0201:
        values = (*values[:-1], *(values[-1] >> bit & 1 for bit in range(3)))
    elif cmd_id == 0x0101:
        return {
            name: word >> offset & ((1 << maximum.bit_length()) - 1)
            for word, fields in zip(values, (EVENT_FIELDS, EVENT_FIELDS_2))
            for name, _, offset, maximum in fields
        }
    elif cmd_id == 0x020D:
        groups = ((SENTRY_BITS, (11, 4, 4, 1, 1, 10)),
                  (SENTRY_BITS_2, (1, 11, 2, 1, 1)),
                  (SENTRY_BITS_3, (8, 8, 8, 8, 8, 8)))
        return {
            name: word >> offset & ((1 << width) - 1)
            for word, (fields, widths) in zip(values, groups)
            for (name, offset), width in zip(fields, widths)
        }
    return dict(zip((field.name for field in MESSAGE_SPECS[cmd_id].fields), values, strict=True))


def _binary_frames(data: bytes):
    pos = 0
    invalid_end = 0
    while (start := data.find(b"\xa5", pos)) != -1:
        header = data[start:start + 5]
        end = start + 9 + int.from_bytes(header[1:3], "little")
        frame = data[start:end]
        try:
            decoded = decode_frame(frame)
        except ValueError:
            # Resync inside a damaged frame without counting stray SOF bytes
            # in its payload as additional failures.
            if start >= invalid_end or (len(header) == 5 and crc8(header[:4]) == header[4]):
                yield None
                invalid_end = end
            pos = start + 1
            continue
        yield None, frame, decoded
        pos = end
        invalid_end = end


def _jsonl_frames(source):
    for line in source:
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
            frame = bytes.fromhex(entry["hex"])
            decoded = decode_frame(frame)
        except (ValueError, TypeError, KeyError):
            yield None
            continue
        yield _timestamp_seconds(entry.get("timestamp")), frame, decoded


def export_capture_csv(capture_path: Path, out_csv: Path) -> dict[str, Any]:
    """Write valid frames with zero-based source indices and timestamps in seconds."""
    suffix = capture_path.suffix.lower()
    if suffix not in (".bin", ".jsonl"):
        raise ValueError("Expected a .bin or .jsonl capture")
    if out_csv.exists() and capture_path.samefile(out_csv):
        raise ValueError("CSV output must differ from the capture")

    exported = skipped = 0
    with capture_path.open("rb") as source:
        frames = _binary_frames(source.read()) if suffix == ".bin" else _jsonl_frames(source)
        out_csv.parent.mkdir(parents=True, exist_ok=True)
        with out_csv.open("w", encoding="utf-8", newline="") as target:
            writer = csv.writer(target)
            writer.writerow(_COLUMNS)
            for index, record in enumerate(frames):
                if record is None:
                    skipped += 1
                    continue
                timestamp, frame, (cmd_id, payload, seq) = record
                try:
                    values = _decode_values(cmd_id, payload)
                    encoded = json.dumps(values, ensure_ascii=False, allow_nan=False)
                except (ValueError, KeyError, struct.error):
                    skipped += 1
                    continue
                writer.writerow((index, timestamp, f"0x{cmd_id:04X}", MESSAGE_SPECS[cmd_id].name,
                                 seq, len(payload), len(frame), encoded, frame.hex(" ").upper()))
                exported += 1
    return {"ok": True, "input": str(capture_path), "output": str(out_csv),
            "exported_frames": exported, "skipped_invalid": skipped}


def format_hex_dump(frame: bytes, *, width: int = 16) -> str:
    """Render offsets, padded hexadecimal bytes and printable ASCII."""
    if width <= 0:
        raise ValueError("width must be positive")
    lines = []
    for offset in range(0, len(frame), width):
        chunk = frame[offset:offset + width]
        hex_bytes = chunk.hex(" ").upper()
        ascii_text = "".join(chr(byte) if 32 <= byte < 127 else "." for byte in chunk)
        lines.append(f"{offset:08X}  {hex_bytes:<{3 * width - 1}}  |{ascii_text}|")
    return "\n".join(lines)
