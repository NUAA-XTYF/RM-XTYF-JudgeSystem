"""Acceptance checks using the real V2 registry and shipped timeline files."""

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
