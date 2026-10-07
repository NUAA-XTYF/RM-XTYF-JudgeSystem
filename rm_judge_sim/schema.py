"""Message descriptions shared by the encoder, scheduler and desktop editor."""

from dataclasses import dataclass
import math
from typing import Callable, Mapping

Number = int | float


@dataclass(frozen=True)
class FieldSpec:
    name: str
    label: str
    kind: str = "int"
    default: Number = 0
    minimum: Number = 0
    maximum: Number = 65535
    unit: str = ""
    choices: tuple[tuple[int, str], ...] = ()

    def validate(self, value: Number) -> Number:
        if isinstance(value, bool):
            value = int(value)
        if not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError(f"{self.label}必须是有限数值")
        if self.kind == "int" and int(value) != value:
            raise ValueError(f"{self.label}必须是整数")
        if not self.minimum <= value <= self.maximum:
            raise ValueError(f"{self.label}范围为 {self.minimum}～{self.maximum}")
        if self.choices and value not in dict(self.choices):
            raise ValueError(f"{self.label}的选项无效")
        return int(value) if self.kind == "int" else float(value)


@dataclass(frozen=True)
class MessageSpec:
    cmd_id: int
    name: str
    fields: tuple[FieldSpec, ...]
    payload_length: int
    frequency_hz: float | None
    encoder: Callable[[Mapping[str, Number]], bytes]
    recipient: str = "all"
    description: str = ""

    def defaults(self) -> dict[str, Number]:
        return {field.name: field.default for field in self.fields}

    def validate(self, values: Mapping[str, Number]) -> dict[str, Number]:
        known = {field.name for field in self.fields}
        unknown = set(values) - known
        if unknown:
            raise ValueError(f"0x{self.cmd_id:04X}未知字段: {', '.join(sorted(unknown))}")
        return {field.name: field.validate(values.get(field.name, field.default))
                for field in self.fields}

    def encode_payload(self, values: Mapping[str, Number]) -> bytes:
        payload = self.encoder(self.validate(values))
        if len(payload) != self.payload_length:
            raise ValueError(f"0x{self.cmd_id:04X}数据长度不符: {len(payload)} != {self.payload_length}")
        return payload
