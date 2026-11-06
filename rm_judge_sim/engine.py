"""Synchronous simulator runtime, driven by a GUI worker or a test clock."""

from collections import deque
from collections.abc import Callable, Iterable, Mapping
from copy import deepcopy
from dataclasses import dataclass
import json
import math
from pathlib import Path
import time

from .scenario import Scenario, command_id
from .schema import MessageSpec
from .protocol import PROTOCOL_YEAR, PROTOCOL_VERSION
from .transport import MemoryTransport, TransportError


@dataclass(frozen=True)
class PacketRecord:
    timestamp: float
    cmd_id: int
    seq: int
    frame: bytes
    values: dict


@dataclass(frozen=True)
class MapRepeatPolicy:
    """2027 V1.0.0 map routing: five copies at 100 ms, plus an independent 1 Hz stream."""

    source_mode: str = "gimbal"

    def __post_init__(self) -> None:
        if self.source_mode not in {"gimbal", "semiautomatic"}:
            raise ValueError("地图操作来源必须是 gimbal 或 semiautomatic")

    @property
    def minimum_trigger_interval(self) -> float:
        return 0.5 if self.source_mode == "gimbal" else 3.0


class Simulator:
    def __init__(self, transport=None, clock: Callable[[], float] = time.monotonic,
                 *, specs: Mapping[int, MessageSpec] | None = None,
                 encoder: Callable[[int, bytes, int], bytes] | None = None,
                 map_repeat_policy: MapRepeatPolicy | None = None) -> None:
        if specs is None or encoder is None:
            from .protocol import MESSAGE_SPECS, encode_frame
            if specs is None:
                specs = MESSAGE_SPECS
            if encoder is None:
                encoder = encode_frame
        self.specs = dict(specs)
        self.encoder = encoder
        self.transport = transport if transport is not None else MemoryTransport()
        self.clock = clock
        self._origin = clock()
        self.values = {cmd_id: spec.defaults() for cmd_id, spec in self.specs.items()}
        self.records: deque[PacketRecord] = deque(maxlen=5000)
        self.seq = 0
        self.running = False
        self.enabled_ids: set[int] = set()
        self._next_due: dict[int, float] = {}
        self._transport_open = False
        self.map_repeat_policy = map_repeat_policy or MapRepeatPolicy()
        self._map_data: dict | None = None
        self._map_burst_next = 0.0
        self._map_burst_remaining = 0
        self._map_regular_next = 0.0
        self._map_last_trigger: float | None = None
        self.rfid_enabled: bool | None = None
        self.scenario: Scenario | None = None
        self._scenario_initial_state: dict[int, dict] | None = None
        self._scenario_cursor = 0
        self._scenario_elapsed = 0.0
        self._scenario_started_at = 0.0
        self.scenario_running = False
        self.scenario_paused = False

    @property
    def scenario_elapsed(self) -> float:
        if self.scenario_running:
            return self._scenario_elapsed + max(0.0, self.clock() - self._scenario_started_at)
        return self._scenario_elapsed

    def snapshot(self) -> dict[int, dict]:
        return deepcopy(self.values)

    def set_transport(self, transport) -> None:
        self.stop()
        self._transport_open = False
        try:
            self.transport.close()
        finally:
            self.transport = transport

    @staticmethod
    def _selected_hp_field(values: Mapping[int, Mapping]) -> str | None:
        robot_id = values.get(0x0201, {}).get("robot_id", 7)
        role = int(robot_id) % 100
        return f"ally_{role}_robot_hp" if role in {1, 3, 4, 7} else None

    def _prepare_updates(self, baseline: Mapping[int, Mapping], updates: Mapping[int, Mapping],
                         *, identity: bool = False) -> dict[int, dict]:
        candidate = deepcopy(dict(baseline))
        for key, partial in updates.items():
            cmd_id = command_id(key, self.specs)
            if not isinstance(partial, Mapping):
                raise ValueError(f"0x{cmd_id:04X}字段必须是对象")
            merged = dict(candidate[cmd_id])
            merged.update(partial)
            candidate[cmd_id] = self.specs[cmd_id].validate(merged)
        robot = candidate.get(0x0201, {})
        hp_field = self._selected_hp_field(candidate)
        team = candidate.get(0x0003, {})
        if "current_hp" in robot and hp_field in team:
            robot_changed = "current_hp" in updates.get(0x0201, {})
            team_changed = hp_field in updates.get(0x0003, {})
            identity_changed = identity or "robot_id" in updates.get(0x0201, {})
            if robot_changed and team_changed and robot["current_hp"] != team[hp_field]:
                raise ValueError("当前机器人血量与己方血量表冲突")
            if robot_changed:
                team[hp_field] = robot["current_hp"]
                candidate[0x0003] = self.specs[0x0003].validate(team)
            elif team_changed or identity_changed:
                robot["current_hp"] = team[hp_field]
                candidate[0x0201] = self.specs[0x0201].validate(robot)
        robot = candidate.get(0x0201, {})
        if "current_hp" in robot and "maximum_hp" in robot and robot["current_hp"] > robot["maximum_hp"]:
            raise ValueError("当前机器人血量不能大于血量上限")
        for cmd_id, values in candidate.items():
            # Encoders also enforce cross-field rules that individual fields cannot express.
            self.specs[cmd_id].encode_payload(values)
        return candidate

    def _commit_values(self, candidate: dict[int, dict]) -> None:
        old_identity = self.values.get(0x0201, {}).get("robot_id", 7)
        if candidate.get(0x0201, {}).get("robot_id", 7) != old_identity:
            self._clear_map()
        self.values = candidate

    def set_values(self, cmd_id: int, partial: Mapping) -> None:
        self._commit_values(self._prepare_updates(self.values, {cmd_id: partial}))

    def set_identity(self, robot_id: int, game_type: int) -> None:
        updates: dict[int, dict] = {}
        if 0x0201 in self.specs and "robot_id" in self.values[0x0201]:
            updates[0x0201] = {"robot_id": robot_id}
        if 0x0001 in self.specs and "game_type" in self.values[0x0001]:
            updates[0x0001] = {"game_type": game_type}
        self._commit_values(self._prepare_updates(self.values, updates, identity=True))

    def set_rfid_enabled(self, enabled: bool | None) -> None:
        if enabled is not None and not isinstance(enabled, bool):
            raise ValueError("RFID 配备状态必须是布尔值")
        self.rfid_enabled = enabled

    def _eligible(self, cmd_id: int) -> bool:
        role = int(self.values.get(0x0201, {}).get("robot_id", 7)) % 100
        recipient = self.specs[cmd_id].recipient
        roles = {"sentry": {7}, "rfid": {1, 3, 4, 5, 7}, "armed": {1, 3, 4, 5, 7}}
        if recipient == "rfid" and self.rfid_enabled is not None:
            return self.rfid_enabled
        return recipient == "all" or role in roles.get(recipient, set())

    def _ensure_open(self) -> None:
        if not self._transport_open:
            self.transport.open()
            self._transport_open = True

    def _abort_transport(self) -> None:
        self.stop()
        self._transport_open = False
        try:
            self.transport.close()
        except Exception:
            pass

    def _send(self, cmd_id: int, values: Mapping | None = None) -> PacketRecord:
        cmd_id = command_id(cmd_id, self.specs)
        data = self.specs[cmd_id].validate(self.values[cmd_id] if values is None else values)
        frame = self.encoder(cmd_id, self.specs[cmd_id].encode_payload(data), self.seq)
        try:
            self._ensure_open()
            count = self.transport.write(frame)
            if count is not None and count != len(frame):
                raise TransportError("端口未完整写入帧")
        except Exception:
            self._abort_transport()
            raise
        now = self.clock()
        record = PacketRecord(max(0.0, now - self._origin), cmd_id, self.seq, bytes(frame), deepcopy(data))
        self.seq = (self.seq + 1) & 0xFF
        self.records.append(record)
        return record

    def send_once(self, cmd_id: int) -> PacketRecord:
        if cmd_id == 0x0303:
            return self.trigger_map()
        return self._send(cmd_id)

    @property
    def map_active(self) -> bool:
        return self._map_data is not None

    def _clear_map(self) -> None:
        self._map_data = None
        self._map_burst_remaining = 0
        self._map_last_trigger = None

    def trigger_map(self, receiver_robot_id: int | None = None,
                    source_mode: str | None = None) -> PacketRecord | None:
        """Route one map operation to this simulated robot, then retain its exact content.

        receiver_robot_id is routing metadata, separate from payload target_robot_id,
        which means an enemy target (or zero in coordinate mode).
        """
        selected_robot = self.values.get(0x0201, {}).get("robot_id", 7)
        if receiver_robot_id is not None:
            if not isinstance(receiver_robot_id, int) or isinstance(receiver_robot_id, bool):
                raise ValueError("地图接收机器人 ID 必须是整数")
            if receiver_robot_id != selected_robot:
                return None
        policy = self.map_repeat_policy if source_mode is None else MapRepeatPolicy(source_mode)
        now = self.clock()
        if self._map_last_trigger is not None and now - self._map_last_trigger + 1e-9 < policy.minimum_trigger_interval:
            raise ValueError(f"地图操作两次触发间隔至少 {policy.minimum_trigger_interval:g} 秒")
        record = self._send(0x0303)
        if self._map_data is None:
            self._map_regular_next = now + 1.0
        self._map_data = deepcopy(record.values)
        self._map_burst_next = now + 0.1
        self._map_burst_remaining = 4
        self._map_last_trigger = now
        return record

    def start(self, enabled_ids: Iterable[int] | None = None) -> None:
        enabled = set(self.specs if enabled_ids is None else enabled_ids)
        for cmd_id in enabled:
            command_id(cmd_id, self.specs)
        try:
            self._ensure_open()
        except Exception:
            self._abort_transport()
            raise
        self.enabled_ids = enabled
        now = self.clock()
        self._next_due = {cmd_id: now for cmd_id in enabled
                          if self.specs[cmd_id].frequency_hz is not None
                          and self.specs[cmd_id].frequency_hz > 0 and cmd_id != 0x0303}
        self.running = True

    def stop(self) -> None:
        if self.scenario_running:
            self.pause_scenario()
        self.running = False
        self._next_due.clear()
        self._clear_map()

    def tick(self) -> list[PacketRecord]:
        if not self.running and not self.map_active:
            return []
        now = self.clock()
        result: list[PacketRecord] = []
        if self.scenario_running and self.scenario is not None:
            elapsed_ms = (self._scenario_elapsed + max(0.0, now - self._scenario_started_at)) * 1000
            while self._scenario_cursor < len(self.scenario.events):
                event = self.scenario.events[self._scenario_cursor]
                if event.at_ms > elapsed_ms + 1e-7:
                    break
                self._commit_values(self._prepare_updates(self.values, event.updates))
                self._scenario_cursor += 1
                for cmd_id in event.emit:
                    result.append(self.send_once(cmd_id))
            if self._scenario_cursor == len(self.scenario.events):
                self._scenario_elapsed = elapsed_ms / 1000
                self.scenario_running = False
                self.scenario_paused = False
        if self._map_data is not None:
            # A delayed worker sends one due burst copy, never a backlog in one tick.
            if self._map_burst_remaining and now + 1e-9 >= self._map_burst_next:
                result.append(self._send(0x0303, self._map_data))
                self._map_burst_remaining -= 1
                self._map_burst_next = now + 0.1
            if now + 1e-9 >= self._map_regular_next:
                result.append(self._send(0x0303, self._map_data))
                skipped = max(1, math.floor(now - self._map_regular_next + 1e-9) + 1)
                self._map_regular_next += skipped
        for cmd_id in sorted(self._next_due):
            due = self._next_due[cmd_id]
            if now + 1e-9 >= due:
                frequency = self.specs[cmd_id].frequency_hz
                period = 1.0 / frequency
                skipped = max(1, math.floor((now - due + 1e-9) / period) + 1)
                self._next_due[cmd_id] = due + skipped * period
                if self._eligible(cmd_id):
                    result.append(self._send(cmd_id))
        return result

    def load_scenario(self, scenario: Scenario) -> None:
        scenario = Scenario.from_dict(scenario.to_dict(), self.specs)
        initial = self._prepare_updates(self.values, scenario.initial)
        candidate = initial
        last_map_ms: int | None = None
        for event in scenario.events:
            candidate = self._prepare_updates(candidate, event.updates)
            for cmd_id in event.emit:
                if cmd_id == 0x0303:
                    if last_map_ms is not None and event.at_ms - last_map_ms < self.map_repeat_policy.minimum_trigger_interval * 1000:
                        raise ValueError("场景中的地图操作触发间隔过短")
                    last_map_ms = event.at_ms
        self.pause_scenario()
        self.scenario = scenario
        self._scenario_initial_state = deepcopy(initial)
        self.reset_scenario()

    def start_scenario(self) -> None:
        if self.scenario is None:
            raise ValueError("请先加载场景")
        self.reset_scenario()
        if not self.running:
            self.start()
        self._scenario_started_at = self.clock()
        self.scenario_running = True
        self.scenario_paused = False

    def pause_scenario(self) -> None:
        if self.scenario_running:
            self._scenario_elapsed = self.scenario_elapsed
            self.scenario_running = False
            self.scenario_paused = True

    def resume_scenario(self) -> None:
        if self.scenario is None:
            raise ValueError("请先加载场景")
        if not self.scenario_paused:
            return
        if not self.running:
            self.start()
        self._scenario_started_at = self.clock()
        self.scenario_running = True
        self.scenario_paused = False

    def reset_scenario(self) -> None:
        self.scenario_running = False
        self.scenario_paused = False
        self._scenario_elapsed = 0.0
        self._scenario_cursor = 0
        self._clear_map()
        if self._scenario_initial_state is not None:
            self.values = deepcopy(self._scenario_initial_state)

    def clear_records(self) -> None:
        self.records.clear()

    def export_records(self, path: str | Path) -> None:
        path = Path(path)
        if path.suffix.lower() == ".bin":
            path.write_bytes(b"".join(record.frame for record in self.records))
            return
        with path.open("w", encoding="utf-8", newline="\n") as stream:
            for record in self.records:
                stream.write(json.dumps({"protocol_year": PROTOCOL_YEAR, "protocol_version": PROTOCOL_VERSION, "timestamp": record.timestamp, "cmd": f"0x{record.cmd_id:04X}",
                                         "seq": record.seq, "hex": record.frame.hex(),
                                         "values": record.values}, ensure_ascii=False) + "\n")
