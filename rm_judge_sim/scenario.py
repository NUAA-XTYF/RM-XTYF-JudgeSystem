"""Validated, portable scenarios containing partial updates and event emissions."""

from collections.abc import Mapping
from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any

from .schema import MessageSpec

from .protocol import PROTOCOL_YEAR, PROTOCOL_VERSION


def _specs_or_default(specs: Mapping[int, MessageSpec] | None) -> Mapping[int, MessageSpec]:
    if specs is None:
        from .protocol import MESSAGE_SPECS
        return MESSAGE_SPECS
    return specs


def command_id(value: Any, specs: Mapping[int, MessageSpec]) -> int:
    if isinstance(value, bool):
        raise ValueError("命令码必须是整数或十六进制字符串")
    if isinstance(value, str):
        try:
            value = int(value, 0)
        except ValueError as exc:
            raise ValueError(f"命令码无效: {value}") from exc
    if not isinstance(value, int) or value not in specs:
        raise ValueError(f"未知命令码: {value}")
    return value


def _updates(raw: Any, specs: Mapping[int, MessageSpec]) -> dict[int, dict]:
    if not isinstance(raw, Mapping):
        raise ValueError("updates / initial 必须是消息到字段的对象")
    result: dict[int, dict] = {}
    for key, fields in raw.items():
        cmd_id = command_id(key, specs)
        if cmd_id in result:
            raise ValueError(f"命令码重复: 0x{cmd_id:04X}")
        if not isinstance(fields, Mapping):
            raise ValueError(f"0x{cmd_id:04X}的字段必须是对象")
        validated = specs[cmd_id].validate(fields)
        result[cmd_id] = {name: validated[name] for name in fields}
    return result


@dataclass(frozen=True)
class ScenarioEvent:
    at_ms: int
    updates: dict[int, dict]
    emit: tuple[int, ...] = ()


@dataclass(frozen=True)
class Scenario:
    name: str
    description: str
    initial: dict[int, dict]
    events: tuple[ScenarioEvent, ...]
    protocol_version: str = PROTOCOL_VERSION
    protocol_year: int = PROTOCOL_YEAR

    @classmethod
    def from_dict(cls, data: Mapping, specs: Mapping[int, MessageSpec] | None = None) -> "Scenario":
        specs = _specs_or_default(specs)
        if not isinstance(data, Mapping):
            raise ValueError("场景根节点必须是对象")
        if type(data.get("protocol_year")) is not int or data.get("protocol_year") != PROTOCOL_YEAR or data.get("protocol_version") != PROTOCOL_VERSION:
            raise ValueError(f"场景必须使用 {PROTOCOL_YEAR} V{PROTOCOL_VERSION}；旧2026场景不兼容，请使用新版预设")
        name = data.get("name", "未命名场景")
        description = data.get("description", "")
        if not isinstance(name, str) or not name.strip() or not isinstance(description, str):
            raise ValueError("场景名称必须是非空字符串，描述必须是字符串")
        raw_events = data.get("events", [])
        if not isinstance(raw_events, list):
            raise ValueError("events 必须是数组")
        events: list[ScenarioEvent] = []
        previous_ms = -1
        for raw in raw_events:
            if not isinstance(raw, Mapping):
                raise ValueError("每个场景事件必须是对象")
            at_ms = raw.get("at_ms")
            if not isinstance(at_ms, int) or isinstance(at_ms, bool) or at_ms < 0:
                raise ValueError("at_ms 必须是非负整数")
            if at_ms < previous_ms:
                raise ValueError("场景事件必须按 at_ms 升序排列")
            previous_ms = at_ms
            emit = raw.get("emit", [])
            if not isinstance(emit, list):
                raise ValueError("emit 必须是命令码数组")
            events.append(ScenarioEvent(at_ms, _updates(raw.get("updates", {}), specs),
                                        tuple(command_id(key, specs) for key in emit)))
        return cls(name, description, _updates(data.get("initial", {}), specs), tuple(events))

    @classmethod
    def from_file(cls, path: str | Path, specs: Mapping[int, MessageSpec] | None = None) -> "Scenario":
        with Path(path).open("r", encoding="utf-8-sig") as stream:
            return cls.from_dict(json.load(stream), specs)

    def to_dict(self) -> dict:
        def stringify(updates: Mapping[int, Mapping]) -> dict:
            return {f"0x{cmd_id:04X}": dict(fields) for cmd_id, fields in updates.items()}
        return {
            "protocol_year": self.protocol_year,
            "protocol_version": self.protocol_version,
            "name": self.name,
            "description": self.description,
            "initial": stringify(self.initial),
            "events": [{"at_ms": event.at_ms, "updates": stringify(event.updates),
                        "emit": [f"0x{cmd_id:04X}" for cmd_id in event.emit]}
                       for event in self.events],
        }
