"""Generate the UART protocol reference from the registered message specs."""

from typing import Any

from .protocol import MESSAGE_SPECS, PROTOCOL_VERSION, PROTOCOL_YEAR, encode_frame


def build_protocol_schema() -> dict[str, Any]:
    """Return JSON-ready field metadata and measured wire lengths."""
    messages = []
    for cmd_id, spec in sorted(MESSAGE_SPECS.items()):
        payload = spec.encode_payload(spec.defaults())
        frame_bytes = len(encode_frame(cmd_id, payload, 0))
        if frame_bytes != len(payload) + 9:
            raise ValueError(f"0x{cmd_id:04X} 帧长度与协议定义不符")

        fields = []
        for field in spec.fields:
            item = {
                "name": field.name,
                "label": field.label,
                "kind": field.kind,
                "default": field.default,
                "minimum": field.minimum,
                "maximum": field.maximum,
                "unit": field.unit,
                "choices": [list(pair) for pair in field.choices],
            }
            for key in ("notes", "note", "description"):
                if getattr(field, key, None):
                    item[key] = getattr(field, key)
            fields.append(item)
        messages.append({
            "cmd_id": f"0x{cmd_id:04X}",
            "name": spec.name,
            "description": spec.description,
            "payload_bytes": len(payload),
            "frame_bytes": frame_bytes,
            "field_count": len(fields),
            "fields": fields,
        })
    return {
        "protocol_year": PROTOCOL_YEAR,
        "protocol_version": PROTOCOL_VERSION,
        "messages": messages,
    }


def _cell(value: Any) -> str:
    return str(value).replace("|", r"\|").replace("\n", "<br>")


def render_protocol_markdown(schema: dict[str, Any] | None = None) -> str:
    """Render the overview and field tables in command ID order."""
    if schema is None:
        schema = build_protocol_schema()
    lines = [
        f"# RoboMaster {schema['protocol_year']} V{schema['protocol_version']} 裁判协议",
        "",
        "## 命令总览",
        "",
        "| cmd_id | name | payload_bytes | frame_bytes | field_count |",
        "| --- | --- | ---: | ---: | ---: |",
    ]
    for message in schema["messages"]:
        lines.append(
            f"| {message['cmd_id']} | {_cell(message['name'])} | {message['payload_bytes']} "
            f"| {message['frame_bytes']} | {message['field_count']} |"
        )

    for message in schema["messages"]:
        lines.extend(["", f"## {message['cmd_id']} {message['name']}", ""])
        if message["description"]:
            lines.extend([message["description"], ""])
        lines.extend([
            "| name | label | kind | default | minimum | maximum | unit | notes |",
            "| --- | --- | --- | ---: | ---: | ---: | --- | --- |",
        ])
        for field in message["fields"]:
            notes = [f"{value} = {label}" for value, label in field["choices"]]
            notes.extend(field[key] for key in ("notes", "note", "description") if field.get(key))
            cells = [field[key] for key in ("name", "label", "kind", "default", "minimum", "maximum", "unit")]
            cells.append("；".join(notes))
            lines.append("| " + " | ".join(map(_cell, cells)) + " |")
    return "\n".join(lines) + "\n"
