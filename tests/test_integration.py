"""Acceptance checks using the real 2027 registry and shipped timeline files."""

from collections import Counter
from pathlib import Path
import unittest

from rm_judge_sim.engine import Simulator
from rm_judge_sim.protocol import MESSAGE_SPECS, SERIAL_BAUDRATE, decode_frame
from rm_judge_sim.scenario import Scenario
from rm_judge_sim.transport import SerialTransport

ROOT = Path(__file__).resolve().parents[1]


class Clock:
    now = 0.0

    def __call__(self):
        return self.now


class IntegrationTests(unittest.TestCase):
    def test_every_real_periodic_frequency_and_event_exclusion(self):
        clock = Clock()
        sim = Simulator(clock=clock)
        sim.start()
        for step in range(1000):
            clock.now = step / 1000
            sim.tick()
        counts = Counter(record.cmd_id for record in sim.records)
        for cmd_id, spec in MESSAGE_SPECS.items():
            expected = 0 if spec.frequency_hz is None else int(spec.frequency_hz)
            self.assertEqual(counts[cmd_id], expected, f"0x{cmd_id:04X}")
        for record in sim.records:
            cmd, payload, seq = decode_frame(record.frame)
            self.assertEqual((cmd, seq), (record.cmd_id, record.seq))
            self.assertEqual(len(payload), MESSAGE_SPECS[cmd].payload_length)

    def test_all_shipped_scenarios_run_reset_and_replay_without_hardware(self):
        paths = list((ROOT / "scenarios").glob("*.json"))
        self.assertGreaterEqual(len(paths), 3)
        for path in paths:
            with self.subTest(scene=path.name):
                clock = Clock()
                sim = Simulator(clock=clock)
                scenario = Scenario.from_file(path)
                sim.load_scenario(scenario)
                initial = sim.snapshot()
                sim.start_scenario()
                end_ms = scenario.events[-1].at_ms
                for ms in range(0, end_ms + 101, 10):
                    clock.now = ms / 1000
                    sim.tick()
                self.assertFalse(sim.scenario_running)
                counts = Counter(record.cmd_id for record in sim.records)
                for event in scenario.events:
                    for cmd in event.emit:
                        self.assertGreater(counts[cmd], 0)
                for record in sim.records:
                    cmd, payload, seq = decode_frame(record.frame)
                    self.assertEqual(len(payload), MESSAGE_SPECS[cmd].payload_length)
                    self.assertEqual(seq, record.seq)
                final = sim.snapshot()
                sim.stop()
                sim.reset_scenario()
                self.assertEqual(sim.snapshot(), initial)
                self.assertFalse(sim.map_active)
                replay_origin = clock.now
                sim.start_scenario()
                for ms in range(0, end_ms + 101, 10):
                    clock.now = replay_origin + ms / 1000
                    sim.tick()
                self.assertEqual(sim.snapshot(), final)
                sim.stop()
                sim.transport.close()

    def test_2027_identity_hp_and_fixed_outposts(self):
        sim = Simulator()
        self.assertEqual(sim.values[0x0201]["current_hp"], sim.values[3]["ally_7_robot_hp"])
        sim.set_values(3, {"outpost_r_hp": 123, "outpost_b_hp": 456})
        sim.set_identity(101, 4)
        sim.set_values(0x0201, {"current_hp": 250})
        self.assertEqual(sim.values[3]["ally_1_robot_hp"], 250)
        self.assertEqual((sim.values[3]["outpost_r_hp"], sim.values[3]["outpost_b_hp"]), (123,456))
        self.assertNotIn("ally_2_robot_hp",sim.values[3])

    def test_air_system_excluded_from_allowance_and_rfid_default(self):
        sim=Simulator()
        for robot in (6,106):
            sim.set_identity(robot,4)
            sim.start()
            commands={r.cmd_id for r in sim.tick()}
            self.assertNotIn(0x0208,commands)
            self.assertNotIn(0x0209,commands)
            sim.stop()
        sim.set_rfid_enabled(True)
        sim.start([0x0209])
        self.assertEqual([r.cmd_id for r in sim.tick()],[0x0209])

    def test_scene_year_and_version_required(self):
        valid={"protocol_year":2027,"protocol_version":"1.0.0","name":"test","events":[]}
        self.assertEqual(Scenario.from_dict(valid).to_dict()["protocol_year"],2027)
        for changes in ({"protocol_year":2026},{"protocol_year":None},{"protocol_year":"2027"},{"protocol_version":"2.0.0"}):
            with self.assertRaises(ValueError):
                Scenario.from_dict({**valid,**changes})

    def test_hit_sequence_is_independent_and_signed(self):
        sim=Simulator()
        for hit in (65535,0):
            sim.set_values(0x0206,{"hit_sequence":hit,"hit_position_x":-32768,"hit_position_y":32767,"hp_deduction_reason":2})
            packet=sim.send_once(0x0206)
            self.assertEqual(packet.frame[8:10],hit.to_bytes(2,'little'))
            self.assertEqual(packet.frame[10:14],bytes.fromhex("0080ff7f"))
        self.assertEqual([r.seq for r in sim.records],[0,1])

    def test_shipped_scene_pause_keeps_state_streaming(self):
        for path in (ROOT/"scenarios").glob("*.json"):
            clock=Clock();sim=Simulator(clock=clock)
            sim.load_scenario(Scenario.from_file(path));sim.start_scenario();sim.tick()
            sim.pause_scenario(); before=sim.snapshot();elapsed=sim.scenario_elapsed
            clock.now=1.0
            self.assertTrue(sim.tick())
            self.assertEqual(sim.snapshot(),before)
            self.assertEqual(sim.scenario_elapsed,elapsed)
            sim.stop()

    def test_pyserial_loopback_has_exact_frame_and_8n1_parameters(self):
        transport = SerialTransport("loop://", SERIAL_BAUDRATE)
        sim = Simulator(transport=transport)
        try:
            record = sim.send_once(0x0201)
            connection = transport._connection
            self.assertEqual(connection.read(len(record.frame)), record.frame)
            self.assertEqual(connection.baudrate, 115200)
            self.assertEqual(connection.bytesize, 8)
            self.assertEqual(connection.parity, "N")
            self.assertEqual(connection.stopbits, 1)
            self.assertFalse(connection.rtscts)
            self.assertFalse(connection.xonxoff)
            self.assertFalse(connection.dsrdtr)
        finally:
            sim.stop()
            transport.close()


if __name__ == "__main__":
    unittest.main()
