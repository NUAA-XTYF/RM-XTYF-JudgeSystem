import struct
import tempfile
import unittest
from pathlib import Path

from rm_judge_sim import inspector, protocol
from rm_judge_sim.engine import Simulator
from rm_judge_sim.scenario import Scenario, ScenarioEvent
from rm_judge_sim.transport import SerialTransport, _LoopbackConnection


class ScenarioDeterminismTests(unittest.TestCase):
    def _run_scenario(self):
        scenario = Scenario(
            name="Match countdown",
            description="Periodic status with a warning and a final result",
            initial={0x0001: {"game_type": 4, "game_progress": 4,
                              "stage_remain_time": 2, "sync_timestamp": 0}},
            events=(
                ScenarioEvent(500, {0x0104: {"level": 2, "offending_robot_id": 3,
                                             "count": 1}}, (0x0104,)),
                ScenarioEvent(1000, {0x0001: {"stage_remain_time": 1}}),
                ScenarioEvent(2000, {
                    0x0001: {"stage_remain_time": 0, "game_progress": 5},
                    0x0002: {"winner": 1},
                }, (0x0002,)),
            ),
        )
        # Use the built-in loopback even when pyserial is installed.
        loopback = _LoopbackConnection("loop://", protocol.SERIAL_BAUDRATE)
        transport = SerialTransport("loop://", serial_factory=lambda **kwargs: loopback)
        self.addCleanup(transport.close)
        now_ms = 0
        simulator = Simulator(transport, clock=lambda: now_ms / 1000)
        simulator.load_scenario(scenario)
        simulator.start(enabled_ids=[0x0001])
        simulator.start_scenario()

        wire = bytearray()
        decoded = []
        for now_ms in (0, 499, 500, 999, 1000, 1999, 2000, 2001):
            records = simulator.tick()
            for record in records:
                frame = loopback.read(len(record.frame))
                self.assertEqual(frame, record.frame)
                wire.extend(frame)
                decoded.append((now_ms, *protocol.decode_frame(frame)))
            self.assertEqual(loopback.in_waiting, 0)
        self.assertFalse(simulator.scenario_running)
        simulator.stop()
        return bytes(wire), decoded

    def test_identical_loopback_bytes_and_decoded_frames(self):
        wire, decoded = self._run_scenario()
        replay_wire, replay_decoded = self._run_scenario()
        self.assertEqual(wire, replay_wire)
        self.assertEqual(decoded, replay_decoded)
        # At 2000 ms the event is emitted before the periodic status update.
        self.assertEqual(decoded, [
            (0, 0x0001, struct.pack("<BHQ", 0x44, 2, 0), 0),
            (500, 0x0104, b"\x02\x03\x01", 1),
            (1000, 0x0001, struct.pack("<BHQ", 0x44, 1, 0), 2),
            (2000, 0x0002, b"\x01", 3),
            (2000, 0x0001, struct.pack("<BHQ", 0x54, 0, 0), 4),
        ])

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "loopback.bin"
            path.write_bytes(wire)
            report = inspector.audit_capture(path)

        self.assertEqual(report["total_frames"], len(decoded))
        self.assertEqual(report["valid_frames"], len(decoded))
        for key in ("crc8_errors", "crc16_errors", "truncated_frames", "garbage_bytes",
                    "malformed_records", "seq_gaps", "seq_duplicates"):
            self.assertEqual(report[key], 0, key)
        self.assertFalse(report["unknown_cmd_ids"])
        self.assertFalse(report["length_mismatches"])


if __name__ == "__main__":
    unittest.main()
