"""Hardware-free smoke checks for the desktop editor and its worker lifecycle."""

import json
import os
from pathlib import Path
import struct
import tempfile
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLineEdit

from rm_judge_sim import gui
from rm_judge_sim.engine import Simulator
from rm_judge_sim.protocol import MESSAGE_SPECS, PROTOCOL_VERSION
from rm_judge_sim.schema import FieldSpec, MessageSpec
from rm_judge_sim.transport import TransportError


class GuiSmokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.window = gui.MainWindow()
        self.window.show()
        self.wait_for(lambda: self.window.worker.simulator is not None)
        QTest.qWait(120)

    def tearDown(self):
        self.window.close()
        self.app.processEvents()
        self.assertFalse(self.window.worker.isRunning())

    def wait_for(self, condition, timeout=2500):
        deadline = time.monotonic() + timeout / 1000
        while time.monotonic() < deadline:
            self.app.processEvents()
            if condition():
                return
            QTest.qWait(10)
        self.fail("GUI state did not settle before the deadline")

    def editable_integer(self):
        for cmd, spec in MESSAGE_SPECS.items():
            for field in spec.fields:
                if field.kind == "int" and not field.choices and field.default < field.maximum:
                    return cmd, field
        self.fail("The protocol registry must expose at least one editable integer")

    def select_message(self, cmd):
        self.window.message_tree.setCurrentItem(self.window._message_items[cmd])
        self.app.processEvents()

    def edit_value(self, field, value):
        editor = self.window._editors[field.name]
        if isinstance(editor, QLineEdit):
            editor.setText(str(value))
            editor.editingFinished.emit()
        else:
            editor.setValue(value)

    def test_startup_is_preview_without_packets_or_open_port(self):
        sim = self.window.worker.simulator
        self.assertEqual(self.window.packet_table.rowCount(), 0)
        self.assertFalse(sim.running)
        self.assertFalse(sim.transport.is_open)
        self.assertEqual(self.window.port_combo.currentText(), "")
        self.assertEqual(self.window.robot_combo.currentData(), 7)
        self.assertEqual(self.window.game_combo.currentData(), 4)
        self.assertIn("预览模式", self.window.mode_label.text())

    def test_edit_and_single_send_use_the_actual_edited_value(self):
        cmd, field = self.editable_integer()
        self.select_message(cmd)
        value = field.default + 1
        self.edit_value(field, value)
        QTest.mouseClick(self.window.send_button, Qt.LeftButton)
        self.wait_for(lambda: self.window.packet_table.rowCount() == 1)
        record = self.window._log_records[-1]
        self.assertEqual(record.cmd_id, cmd)
        self.assertEqual(record.values[field.name], value)
        self.assertEqual(record.frame[0], 0xA5)
        self.assertIn(record.frame.hex(" ").upper(), self.window.packet_table.item(0, 4).text())
        self.assertIn("预览模式", self.window.mode_label.text())

    def test_load_scenario_applies_initial_values_without_sending(self):
        cmd, field = self.editable_integer()
        value = field.default + 1
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "gui_scene.json"
            path.write_text(json.dumps({
                "protocol_year": 2027, "protocol_version": PROTOCOL_VERSION,
                "name": "GUI smoke",
                "initial": {f"0x{cmd:04X}": {field.name: value}},
                "events": [{"at_ms": 60000, "updates": {}, "emit": [f"0x{cmd:04X}"]}],
            }), encoding="utf-8")
            self.window.load_scenario(path)
            self.wait_for(lambda: self.window._scenario_loaded)
            self.wait_for(lambda: self.window.values[cmd][field.name] == value)
            self.assertEqual(self.window.packet_table.rowCount(), 0)
            self.assertFalse(self.window.worker.simulator.running)
            self.assertEqual(self.window.scenario_label.text(), "gui_scene.json")

    def test_save_state_and_timeline_preserve_their_intended_values(self):
        cmd, field = self.editable_integer()
        value = field.default + 1
        with tempfile.TemporaryDirectory() as directory:
            original = Path(directory) / "original.json"
            state_path = Path(directory) / "state.json"
            timeline_path = Path(directory) / "timeline.json"
            events = [{"at_ms": 60000, "updates": {}, "emit": [f"0x{cmd:04X}"]}]
            original.write_text(json.dumps({
                "protocol_year": 2027, "protocol_version": PROTOCOL_VERSION,
                "name": "可重复时间线",
                "initial": {f"0x{cmd:04X}": {field.name: value}},
                "events": events,
            }), encoding="utf-8")
            self.window.load_scenario(original)
            self.wait_for(lambda: self.window._scenario_loaded)
            self.select_message(cmd)
            self.edit_value(field, value + 1)
            self.window.save_scenario(state_path)
            self.window.save_scenario(timeline_path, current_state=False)
            self.wait_for(lambda: state_path.exists() and timeline_path.exists())
            state = json.loads(state_path.read_text(encoding="utf-8"))
            timeline = json.loads(timeline_path.read_text(encoding="utf-8"))
            self.assertEqual(state["initial"][f"0x{cmd:04X}"][field.name], value + 1)
            self.assertEqual(state["events"], [])
            self.assertEqual(timeline["initial"][f"0x{cmd:04X}"][field.name], value)
            self.assertEqual(timeline["events"], events)
            self.assertTrue(self.window.save_timeline_button.isEnabled())

    def test_completed_scenario_can_be_started_again(self):
        for item in self.window._message_items.values():
            if item.flags() & Qt.ItemIsUserCheckable:
                item.setCheckState(0, Qt.Unchecked)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "repeat.json"
            path.write_text(json.dumps({
                "protocol_year": 2027, "protocol_version": PROTOCOL_VERSION,
                "initial": {},
                "events": [{"at_ms": 0, "updates": {}, "emit": ["0x0002"]}],
            }), encoding="utf-8")
            self.window.load_scenario(path)
            self.wait_for(lambda: self.window._scenario_loaded)
            self.wait_for(lambda: self.window.scenario_start_button.isEnabled())
            QTest.mouseClick(self.window.scenario_start_button, Qt.LeftButton)
            self.wait_for(lambda: self.window.packet_table.rowCount() == 1)
            self.wait_for(lambda: self.window.scenario_start_button.isEnabled())
            QTest.mouseClick(self.window.scenario_start_button, Qt.LeftButton)
            self.wait_for(lambda: self.window.packet_table.rowCount() == 2)
            self.assertTrue(all(record.cmd_id == 0x0002 for record in self.window._log_records))

    def test_rfid_mask_accepts_hexadecimal_input(self):
        self.select_message(0x0209)
        editor = self.window._editors["rfid_status"]
        self.assertIsInstance(editor, QLineEdit)
        editor.setText("0x80000")
        editor.editingFinished.emit()
        QTest.mouseClick(self.window.send_button, Qt.LeftButton)
        self.wait_for(lambda: self.window.packet_table.rowCount() == 1)
        self.assertEqual(self.window._log_records[-1].values["rfid_status"], 0x80000)

    def test_map_routing_is_separate_and_map_stream_can_be_stopped(self):
        self.select_message(0x0303)
        self.assertTrue(self.window.map_controls.isVisible())
        self.window.map_source_combo.setCurrentIndex(1)
        self.window.map_receiver_edit.setText("103")
        QTest.mouseClick(self.window.send_button, Qt.LeftButton)
        self.wait_for(lambda: "未向本机投递" in self.window.notice_label.text())
        self.assertEqual(self.window.packet_table.rowCount(), 0)
        self.window.map_receiver_edit.clear()
        QTest.mouseClick(self.window.send_button, Qt.LeftButton)
        self.wait_for(lambda: self.window.packet_table.rowCount() >= 1)
        self.wait_for(lambda: self.window.stop_button.isEnabled())
        self.assertFalse(self.window.worker.simulator.running)
        self.assertEqual(self.window.worker.simulator.map_repeat_policy.source_mode, "semiautomatic")
        QTest.mouseClick(self.window.stop_button, Qt.LeftButton)
        self.wait_for(lambda: not self.window.worker.simulator.map_active)
        self.wait_for(lambda: not self.window.stop_button.isEnabled())
        count = self.window.packet_table.rowCount()
        QTest.qWait(150)
        self.assertEqual(self.window.packet_table.rowCount(), count)

    def test_failed_explicit_connection_is_visible_without_real_serial_io(self):
        class UnavailablePort:
            is_open = False

            def __init__(self, *arguments):
                pass

            def open(self):
                raise TransportError("测试端口不可用")

            def close(self):
                pass

        with patch.object(gui, "SerialTransport", UnavailablePort):
            self.window.port_combo.setCurrentText("test://unavailable")
            QTest.mouseClick(self.window.connect_button, Qt.LeftButton)
            self.wait_for(lambda: "测试端口不可用" in self.window.notice_label.text())
        self.assertEqual(self.window.packet_table.rowCount(), 0)
        self.assertFalse(self.window._serial_connected)

    def test_wide_integer_editor_does_not_overflow_qt_int32(self):
        self.window.close()
        field = FieldSpec("wide", "64 位测试值", maximum=2**64 - 1)
        spec = MessageSpec(0x0001, "测试", (field,), 8, 1,
                           lambda values: struct.pack("<Q", values["wide"]))
        specs = {0x0001: spec}
        worker = gui.SimulatorWorker(simulator_factory=lambda transport: Simulator(
            transport=transport, specs=specs,
            encoder=lambda cmd, payload, seq: b"\xA5" + payload))
        self.window = gui.MainWindow(specs=specs, worker=worker)
        self.window.show()
        self.wait_for(lambda: worker.simulator is not None)
        self.assertIsInstance(self.window._editors["wide"], QLineEdit)
        value = 2**63 + 17
        self.edit_value(field, value)
        QTest.mouseClick(self.window.send_button, Qt.LeftButton)
        self.wait_for(lambda: self.window.packet_table.rowCount() == 1)
        self.assertEqual(self.window._log_records[-1].values["wide"], value)

    def test_2027_identity_list_and_rfid_u16(self):
        ids={self.window.robot_combo.itemData(i) for i in range(self.window.robot_combo.count())}
        self.assertFalse(ids & {2,102})
        self.assertTrue({1,5,101,105} <= ids)
        self.assertIn("2027", self.window.windowTitle())
        self.select_message(0x0209)
        editor=self.window._editors["rfid_status_2"]
        editor.setText("0x125"); editor.editingFinished.emit()
        QTest.mouseClick(self.window.send_button, Qt.LeftButton)
        self.wait_for(lambda:self.window.packet_table.rowCount()==1)
        self.assertEqual(self.window._log_records[-1].frame[11:13],bytes.fromhex("2501"))

    def test_close_stops_and_joins_worker(self):
        self.window.close()
        self.app.processEvents()
        self.assertFalse(self.window.worker.isRunning())
        self.assertFalse(self.window.worker.simulator.transport.is_open)


if __name__ == "__main__":
    unittest.main()
