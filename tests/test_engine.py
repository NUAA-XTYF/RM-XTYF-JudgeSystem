import json
from pathlib import Path
import struct
import tempfile
import unittest

from rm_judge_sim.engine import MapRepeatPolicy, Simulator
from rm_judge_sim.scenario import Scenario
from rm_judge_sim.schema import FieldSpec, MessageSpec
from rm_judge_sim.transport import MemoryTransport, TransportError


class Clock:
    def __init__(self):
        self.now = 10.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


def make_specs():
    def spec(cmd, fields, hz=1.0, recipient="all"):
        return MessageSpec(cmd, f"message {cmd}", tuple(fields), len(fields) * 2, hz,
                           lambda values: struct.pack("<" + "H" * len(fields),
                                                      *(values[field.name] for field in fields)), recipient)
    return {
        0x0001: spec(0x0001, [FieldSpec("game_type", "type", default=1), FieldSpec("game_progress", "progress")]),
        0x0003: spec(0x0003, [FieldSpec(f"ally_{role}_robot_hp", "HP", default=100)
                              for role in [1, 2, 3, 4, 7]]),
        0x0201: spec(0x0201, [FieldSpec("robot_id", "id", default=7),
                              FieldSpec("current_hp", "HP", default=100),
                              FieldSpec("maximum_hp", "max HP", default=200)], 10),
        0x0206: spec(0x0206, [FieldSpec("reason", "reason", maximum=15)], None),
        0x0209: spec(0x0209, [FieldSpec("value", "value")], 1, "rfid"),
        0x020D: spec(0x020D, [FieldSpec("value", "value")], 1, "sentry"),
        0x0303: spec(0x0303, [FieldSpec("value", "value")], None),
    }


def encode(cmd, payload, seq):
    return struct.pack("<HB", cmd, seq) + payload


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.transport = MemoryTransport()
        self.sim = Simulator(self.transport, self.clock, specs=make_specs(), encoder=encode)

    def test_scheduler_cadence_and_skips_missed_slots_without_burst(self):
        self.sim.start([0x0001, 0x0201, 0x0206])
        self.assertEqual([r.cmd_id for r in self.sim.tick()], [0x0001, 0x0201])
        self.clock.advance(0.05)
        self.assertEqual(self.sim.tick(), [])
        self.clock.advance(0.05)
        self.assertEqual([r.cmd_id for r in self.sim.tick()], [0x0201])
        self.clock.advance(5)
        self.assertEqual([r.cmd_id for r in self.sim.tick()], [0x0001, 0x0201])
        self.assertEqual(self.sim.tick(), [])

    def test_identity_controls_periodic_recipient_and_synchronizes_hp(self):
        self.sim.set_values(0x0003, {"ally_1_robot_hp": 75})
        self.sim.set_identity(101, 2)
        self.assertEqual(self.sim.values[0x0201]["current_hp"], 75)
        self.sim.start([0x0209, 0x020D])
        self.assertEqual([r.cmd_id for r in self.sim.tick()], [0x0209])
        self.sim.set_identity(106, 2)
        self.clock.advance(1)
        self.assertEqual(self.sim.tick(), [])

    def test_hp_updates_are_bidirectional_and_failed_updates_are_atomic(self):
        self.sim.set_values(0x0201, {"current_hp": 80})
        self.assertEqual(self.sim.values[0x0003]["ally_7_robot_hp"], 80)
        self.sim.set_values(0x0003, {"ally_7_robot_hp": 60})
        self.assertEqual(self.sim.values[0x0201]["current_hp"], 60)
        before = self.sim.snapshot()
        with self.assertRaises(ValueError):
            self.sim.set_values(0x0201, {"current_hp": 201})
        self.assertEqual(self.sim.snapshot(), before)

    def test_payload_cross_field_validation_precedes_mutation_and_scene_loading(self):
        base_spec = self.sim.specs[0x0206]

        def rejecting_encoder(values):
            if values["reason"] == 13:
                raise ValueError("invalid combination")
            return base_spec.encoder(values)

        self.sim.specs[0x0206] = MessageSpec(base_spec.cmd_id, base_spec.name, base_spec.fields,
                                            base_spec.payload_length, base_spec.frequency_hz, rejecting_encoder)
        before = self.sim.snapshot()
        with self.assertRaises(ValueError):
            self.sim.set_values(0x0206, {"reason": 13})
        scene = Scenario.from_dict({"protocol_year": 2027, "protocol_version": "1.0.0", "name": "invalid future",
                                    "initial": {"0x0201": {"current_hp": 50}},
                                    "events": [{"at_ms": 1000, "updates": {"0x0206": {"reason": 13}}}]},
                                   self.sim.specs)
        with self.assertRaises(ValueError):
            self.sim.load_scenario(scene)
        self.assertEqual(self.sim.snapshot(), before)
        self.assertEqual(len(self.transport.frames), 0)
        conflicting = Scenario.from_dict({"protocol_year": 2027, "protocol_version": "1.0.0", "name": "bad",
                                          "initial": {"0x0201": {"current_hp": 10},
                                                      "0x0003": {"ally_7_robot_hp": 11}}}, self.sim.specs)
        with self.assertRaises(ValueError):
            self.sim.load_scenario(conflicting)
        self.assertEqual(self.sim.snapshot(), before)

    def test_scene_pause_keeps_periodic_sender_and_stop_freezes_time(self):
        scene = Scenario.from_dict({"protocol_year": 2027, "protocol_version": "1.0.0", "name": "timeline",
                                    "initial": {"0x0201": {"current_hp": 90}},
                                    "events": [{"at_ms": 1000, "updates": {"0x0201": {"current_hp": 50}},
                                                "emit": ["0x0206"]},
                                               {"at_ms": 2000, "updates": {"0x0201": {"current_hp": 20}}}]},
                                   self.sim.specs)
        self.sim.load_scenario(scene)
        self.sim.start_scenario()
        self.clock.advance(0.5)
        self.sim.pause_scenario()
        self.clock.advance(5)
        self.assertEqual(self.sim.scenario_elapsed, 0.5)
        self.assertTrue(self.sim.tick())
        self.assertEqual(self.sim.values[0x0201]["current_hp"], 90)
        self.sim.resume_scenario()
        self.clock.advance(0.5)
        emitted = self.sim.tick()
        self.assertEqual(emitted[0].cmd_id, 0x0206)
        self.assertEqual(self.sim.values[0x0201]["current_hp"], 50)
        self.sim.stop()
        self.clock.advance(10)
        self.assertEqual(self.sim.scenario_elapsed, 1.0)
        self.assertEqual(self.sim.tick(), [])
        self.sim.reset_scenario()
        self.assertEqual(self.sim.values[0x0201]["current_hp"], 90)
        self.assertEqual(self.sim.scenario_elapsed, 0)

    def test_snapshot_record_sequence_and_export_lifetime(self):
        self.sim.seq = 255
        first = self.sim.send_once(0x0201)
        second = self.sim.send_once(0x0201)
        self.assertEqual((first.seq, second.seq), (255, 0))
        snapshot = self.sim.snapshot()
        snapshot[0x0201]["current_hp"] = 0
        self.sim.set_values(0x0201, {"current_hp": 10})
        self.assertEqual(first.values["current_hp"], 100)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "packets.jsonl"
            self.sim.export_records(path)
            rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(rows[0]["hex"], first.frame.hex())
            self.assertEqual(rows[0]["cmd"], "0x0201")
            raw_path = Path(directory) / "packets.BIN"
            self.sim.export_records(raw_path)
            self.assertEqual(raw_path.read_bytes(), first.frame + second.frame)
        self.sim.clear_records()
        self.assertEqual(len(self.sim.records), 0)
        for _ in range(5001):
            self.sim.send_once(0x0206)
        self.assertEqual(len(self.sim.records), 5000)

    def test_transport_failure_stops_sender_scene_and_closes_port(self):
        class Failing(MemoryTransport):
            def write(self, data):
                raise TransportError("disconnected")

        failing = Failing()
        self.sim.transport = failing
        scene = Scenario.from_dict({"protocol_year": 2027, "protocol_version": "1.0.0", "name": "fail",
                                    "events": [{"at_ms": 1000, "updates": {}}]}, self.sim.specs)
        self.sim.load_scenario(scene)
        self.sim.start_scenario()
        with self.assertRaises(TransportError):
            self.sim.tick()
        self.assertFalse(self.sim.running)
        self.assertFalse(self.sim.scenario_running)
        self.assertFalse(failing.is_open)
        self.assertEqual(self.sim.seq, 0)
        self.assertEqual(len(self.sim.records), 0)

    def test_switch_transport_preserves_values_records_sequence_and_scene(self):
        scene = Scenario.from_dict({"protocol_year": 2027, "protocol_version": "1.0.0", "name": "switch",
                                    "events": [{"at_ms": 1000, "updates": {}}]}, self.sim.specs)
        self.sim.load_scenario(scene)
        self.sim.start_scenario()
        self.sim.send_once(0x0201)
        before = self.sim.snapshot()
        replacement = MemoryTransport()
        self.sim.set_transport(replacement)
        self.assertFalse(self.transport.is_open)
        self.assertFalse(replacement.is_open)
        self.assertFalse(self.sim.running)
        self.assertTrue(self.sim.scenario_paused)
        self.assertEqual(self.sim.snapshot(), before)
        self.assertEqual(self.sim.seq, 1)
        self.assertEqual(len(self.sim.records), 1)
        self.sim.send_once(0x0206)
        self.assertTrue(replacement.is_open)

    def test_map_five_burst_copies_then_persistent_one_hz_and_reset(self):
        self.sim.set_values(0x0303, {"value": 5})
        first = self.sim.trigger_map()
        self.sim.set_values(0x0303, {"value": 8})
        for _ in range(4):
            self.clock.advance(0.1)
            repeated = self.sim.tick()
            self.assertEqual(len(repeated), 1)
            self.assertEqual(repeated[0].values, first.values)
        self.assertEqual(len(self.sim.records), 5)
        self.clock.advance(0.6)
        self.assertEqual(self.sim.tick()[0].values, first.values)
        self.clock.advance(5)
        self.assertEqual(len(self.sim.tick()), 1)
        self.assertTrue(self.sim.map_active)
        self.sim.reset_scenario()
        self.clock.advance(1)
        self.assertEqual(self.sim.tick(), [])

    def test_map_new_target_overwrites_burst_but_preserves_independent_one_hz_timer(self):
        self.sim.trigger_map()
        for _ in range(4):
            self.clock.advance(0.1)
            self.sim.tick()
        self.clock.advance(0.4)
        self.sim.set_values(0x0303, {"value": 9})
        self.sim.trigger_map()
        self.clock.advance(0.1)
        self.sim.tick()
        self.clock.advance(0.1)
        at_one_second = self.sim.tick()
        self.assertEqual(len(at_one_second), 2)  # Burst + independent periodic transmission.
        self.assertTrue(all(record.values["value"] == 9 for record in at_one_second))

    def test_map_operator_interval_and_receiver_route(self):
        self.assertIsNone(self.sim.trigger_map(receiver_robot_id=1))
        self.assertFalse(self.sim.map_active)
        self.sim.map_repeat_policy = MapRepeatPolicy("semiautomatic")
        self.sim.trigger_map(receiver_robot_id=7)
        self.clock.advance(0.5)
        with self.assertRaises(ValueError):
            self.sim.trigger_map()
        self.clock.advance(2.5)
        self.assertIsNotNone(self.sim.trigger_map())
        self.sim.stop()
        self.sim.map_repeat_policy = MapRepeatPolicy("gimbal")
        self.sim.trigger_map()
        self.clock.advance(0.49)
        with self.assertRaises(ValueError):
            self.sim.trigger_map()
        self.clock.advance(0.01)
        self.assertIsNotNone(self.sim.trigger_map())

    def test_rfid_equipment_override_and_identity_clear_map(self):
        self.sim.set_rfid_enabled(False)
        self.sim.start([0x0209])
        self.assertEqual(self.sim.tick(), [])
        self.sim.set_rfid_enabled(True)
        self.clock.advance(1)
        self.assertEqual(self.sim.tick()[0].cmd_id, 0x0209)
        self.sim.trigger_map()
        self.sim.set_identity(101, 1)
        self.assertFalse(self.sim.map_active)


if __name__ == "__main__":
    unittest.main()
