"""Chinese desktop editor with all simulator and serial work off the UI thread."""

from __future__ import annotations

from collections import deque
from datetime import datetime
import json
import queue
import sys
import threading
import time
from pathlib import Path

from PySide6.QtCore import QPersistentModelIndex, QSignalBlocker, Qt, QThread, QThreadPool, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFileDialog, QFormLayout,
    QFrame, QGroupBox, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QMainWindow, QMenu, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea,
    QSpinBox, QSplitter, QTableWidget, QTableWidgetItem, QTextEdit, QTreeWidget,
    QTreeWidgetItem, QVBoxLayout, QWidget,
)

from .engine import MapRepeatPolicy, Simulator
from .protocol import MESSAGE_SPECS, PROTOCOL_YEAR, PROTOCOL_VERSION, SERIAL_BAUDRATE
from .scenario import Scenario
from .transport import MemoryTransport, SerialTransport


class SimulatorWorker(QThread):
    """Own the simulator in a single thread; commands retain their FIFO order."""

    packet = Signal(object)
    # object preserves integer command keys instead of QVariantMap converting
    # the snapshot into a string-keyed Qt map.
    snapshot_changed = Signal(object)
    status_changed = Signal(object)
    error = Signal(str)
    scenario_loaded = Signal(str)
    scenario_saved = Signal(str)
    exported = Signal(str)
    notice = Signal(str)

    def __init__(self, parent=None, *, simulator_factory=Simulator):
        super().__init__(parent)
        self._factory = simulator_factory
        self._commands: queue.Queue = queue.Queue()
        self._stop_requested = threading.Event()
        self.simulator = None
        self._mode = "preview"
        self._port = ""

    def submit(self, operation: str, *arguments):
        if not self._stop_requested.is_set():
            self._commands.put((operation, arguments))

    def request_stop(self):
        self._stop_requested.set()

    def _status(self):
        sim = self.simulator
        if self._mode == "serial" and not sim.transport.is_open:
            self._mode = "disconnected"
        self.status_changed.emit({
            "mode": self._mode, "port": self._port,
            "running": sim.running,
            "map_active": getattr(sim, "map_active", False),
            "scenario_elapsed": sim.scenario_elapsed,
            "scenario_running": sim.scenario_running,
            "scenario_paused": sim.scenario_paused,
        })

    def _change_transport(self, port: str | None):
        sim = self.simulator
        self._mode, self._port = "preview", ""
        sim.set_transport(MemoryTransport())
        if port is not None:
            candidate = SerialTransport(port, SERIAL_BAUDRATE)
            try:
                candidate.open()
            except Exception:
                candidate.close()
                raise
            sim.set_transport(candidate)
            self._mode, self._port = "serial", port

    def _execute(self, operation, arguments):
        sim = self.simulator
        if self._mode == "disconnected" and operation in (
                "send_once", "start", "start_scenario", "resume_scenario"):
            raise RuntimeError("串口已断开，请重新连接或切换到预览模式。")
        if operation == "connect":
            self._change_transport(arguments[0])
        elif operation == "preview":
            self._change_transport(None)
        elif operation == "send_once":
            cmd_id, values, *map_options = arguments
            sim.set_values(cmd_id, values)
            if cmd_id == 0x0303 and map_options:
                receiver, source_mode = map_options[0]
                record = sim.trigger_map(receiver_robot_id=receiver, source_mode=source_mode)
            else:
                record = sim.send_once(cmd_id)
            if record is not None:
                self.packet.emit(record)
            else:
                self.notice.emit("此地图指令的接收路由与当前机器人不同，未向本机投递。")
        elif operation == "set_map_mode":
            sim.map_repeat_policy = MapRepeatPolicy(arguments[0])
        elif operation == "load_scenario":
            path = arguments[0]
            sim.load_scenario(Scenario.from_file(path))
            self.scenario_loaded.emit(str(path))
        elif operation in ("start_scenario", "resume_scenario"):
            sim.start(arguments[0])
            getattr(sim, operation)()
        elif operation == "export_records":
            path = arguments[0]
            sim.export_records(path)
            self.exported.emit(str(path))
        elif operation == "save_scenario":
            path, current_state = arguments
            if current_state:
                scenario = Scenario("当前状态", "从桌面模拟器保存的初始状态", sim.snapshot(), ())
            else:
                if sim.scenario is None:
                    raise ValueError("请先加载一份时间线")
                scenario = sim.scenario
            Path(path).write_text(json.dumps(scenario.to_dict(), ensure_ascii=False, indent=2) + "\n",
                                  encoding="utf-8")
            self.scenario_saved.emit(str(path))
        else:
            getattr(sim, operation)(*arguments)

    def run(self):
        try:
            self.simulator = self._factory(transport=MemoryTransport())
            self.simulator.set_identity(7, 4)
            self.snapshot_changed.emit(self.simulator.snapshot())
            self._status()
            last_snapshot = time.monotonic()
            while not self._stop_requested.is_set():
                changed = False
                for _ in range(100):
                    if self._stop_requested.is_set():
                        break
                    try:
                        operation, arguments = self._commands.get_nowait()
                    except queue.Empty:
                        break
                    try:
                        self._execute(operation, arguments)
                    except Exception as exc:
                        self.error.emit(str(exc))
                    # Acknowledge edits before a scenario can overwrite them;
                    # pending UI values must never hide the actual runtime state.
                    self.snapshot_changed.emit(self.simulator.snapshot())
                    self._status()
                    changed = True
                if self._stop_requested.is_set():
                    break
                try:
                    for record in self.simulator.tick():
                        self.packet.emit(record)
                except Exception as exc:
                    self.error.emit(str(exc))
                    # The engine closes failed serial transports. The next
                    # action still requires an explicit reconnect or preview.
                    self.simulator.stop()
                    if self.simulator.scenario_running:
                        self.simulator.pause_scenario()
                now = time.monotonic()
                if changed or now - last_snapshot >= 0.1:
                    self.snapshot_changed.emit(self.simulator.snapshot())
                    self._status()
                    last_snapshot = now
                self._stop_requested.wait(0.01)
        except Exception as exc:
            self.error.emit(str(exc))
        finally:
            if self.simulator is not None:
                self.simulator.stop()
                self.simulator.transport.close()


class MainWindow(QMainWindow):
    """A schema-driven editor: protocol field names only live in protocol.py."""

    replay_stats_ready = Signal(str, str, str)
    inspect_ready = Signal(str, str)
    capture_diff_ready = Signal(str, str)
    golden_capture_finished = Signal(str)
    csv_export_finished = Signal(str)

    def __init__(self, *, specs=None, worker=None):
        super().__init__()
        self.specs = MESSAGE_SPECS if specs is None else specs
        self.worker = SimulatorWorker(self) if worker is None else worker
        self.values = {cmd: spec.defaults() for cmd, spec in self.specs.items()}
        self._pending_values: dict[int, dict] = {}
        self._editors = {}
        self._message_items = {}
        self._current_cmd = None
        self._serial_connected = False
        self._scenario_loaded = False
        self._last_scenario_path = None
        self._scenario_running = False
        self._scenario_paused = False
        self._log_records = deque(maxlen=1000)
        self.setWindowTitle(f"巡天御风 · 裁判协议模拟器 {PROTOCOL_YEAR} V{PROTOCOL_VERSION}")
        self.resize(1280, 880)
        self.setMinimumSize(1000, 720)
        self._build_ui()
        QShortcut(QKeySequence("Ctrl+O"), self).activated.connect(self._choose_scenario)
        reload_shortcut = QShortcut(QKeySequence("Ctrl+R"), self)
        reload_shortcut.setAutoRepeat(False)
        reload_shortcut.activated.connect(self.reload_scenario_button.click)
        QShortcut(QKeySequence("Ctrl+E"), self).activated.connect(self._choose_export)
        QShortcut(QKeySequence("Ctrl+L"), self).activated.connect(self._focus_packet_filter)
        clear_shortcut = QShortcut(QKeySequence("Ctrl+K"), self)
        clear_shortcut.setAutoRepeat(False)
        clear_shortcut.activated.connect(self._clear_log)
        protocol_shortcut = QShortcut(QKeySequence("Ctrl+D"), self)
        protocol_shortcut.setAutoRepeat(False)
        protocol_shortcut.activated.connect(self._show_protocol_doc)
        copy_protocol_shortcut = QShortcut(QKeySequence("Ctrl+Shift+D"), self)
        copy_protocol_shortcut.setAutoRepeat(False)
        copy_protocol_shortcut.activated.connect(self._copy_protocol_doc)
        copy_protocol_json_shortcut = QShortcut(QKeySequence("Ctrl+Shift+J"), self)
        copy_protocol_json_shortcut.setAutoRepeat(False)
        copy_protocol_json_shortcut.activated.connect(self._copy_protocol_json)
        lint_shortcut = QShortcut(QKeySequence("Ctrl+Shift+L"), self)
        lint_shortcut.setAutoRepeat(False)
        lint_shortcut.activated.connect(self._lint_scenario)
        QShortcut(QKeySequence("Ctrl+Shift+C"), self).activated.connect(self._copy_filtered_packets)
        QShortcut(QKeySequence("F1"), self).activated.connect(self._show_shortcuts)
        self._space_shortcut = QShortcut(QKeySequence("Space"), self)
        self._space_shortcut.setAutoRepeat(False)
        self._space_shortcut.activated.connect(self._toggle_scenario)
        QApplication.instance().focusChanged.connect(self._update_space_shortcut)
        self._update_space_shortcut()
        self._apply_style()
        self.replay_stats_ready.connect(self._show_replay_stats)
        self.inspect_ready.connect(self._show_inspect)
        self.capture_diff_ready.connect(self._show_capture_diff)
        self.golden_capture_finished.connect(self._finish_golden_capture)
        self.csv_export_finished.connect(self._finish_csv_export)
        self.worker.packet.connect(self._append_packet)
        self.worker.snapshot_changed.connect(self._apply_snapshot)
        self.worker.status_changed.connect(self._apply_status)
        self.worker.error.connect(self._show_error)
        self.worker.scenario_loaded.connect(self._on_scenario_loaded)
        self.worker.scenario_saved.connect(lambda path: self._show_notice(f"场景 JSON 已保存：{path}"))
        self.worker.exported.connect(lambda path: self._show_notice(f"发送记录已导出：{path}"))
        self.worker.notice.connect(self._show_notice)
        self.worker.start()

    def _button(self, text, slot, name=None):
        button = QPushButton(text)
        if name:
            button.setObjectName(name)
        button.clicked.connect(slot)
        return button

    def _build_ui(self):
        root = QWidget()
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(24, 20, 24, 18)
        outer.setSpacing(14)
        title_row = QHBoxLayout()
        titles = QVBoxLayout()
        title = QLabel("裁判协议模拟器")
        title.setObjectName("title")
        titles.addWidget(title)
        subtitle = QLabel(f"RoboMaster {PROTOCOL_YEAR} V{PROTOCOL_VERSION} · 机载端 UART 数据联调")
        subtitle.setObjectName("muted")
        titles.addWidget(subtitle)
        title_row.addLayout(titles)
        title_row.addStretch()
        title_row.addWidget(self._button("导出协议文档", self._export_protocol_doc, "exportProtocolDocButton"))
        title_row.addWidget(self._button("复制协议 (MD)", self._copy_protocol_doc, "copyProtocolDocButton"))
        title_row.addWidget(self._button("复制协议 (JSON)", self._copy_protocol_json, "copyProtocolJsonButton"))
        self.mode_label = QLabel("预览模式 · 不写串口")
        self.mode_label.setObjectName("modeBadge")
        title_row.addWidget(self.mode_label)
        outer.addLayout(title_row)

        connection = QGroupBox("连接与身份")
        row = QHBoxLayout(connection)
        row.setSpacing(10)
        row.addWidget(QLabel("串口"))
        self.port_combo = QComboBox()
        self.port_combo.setEditable(True)
        self.port_combo.setInsertPolicy(QComboBox.NoInsert)
        self.port_combo.setMinimumWidth(155)
        self.port_combo.lineEdit().setPlaceholderText("选择 COM 或输入 loop://")
        self.port_combo.setObjectName("portCombo")
        row.addWidget(self.port_combo, 1)
        row.addWidget(self._button("刷新", self._refresh_ports))
        self.connect_button = self._button("连接串口", self._connect_port, "connectButton")
        row.addWidget(self.connect_button)
        self.preview_button = self._button("预览模式", lambda: self.worker.submit("preview"), "previewButton")
        self.preview_button.setEnabled(False)
        row.addWidget(self.preview_button)
        row.addSpacing(12)
        row.addWidget(QLabel("机器人"))
        self.robot_combo = QComboBox()
        for side, offset in (("红方", 0), ("蓝方", 100)):
            for role, label in ((1, "重装"), (5, "步兵5"), (3, "步兵"),
                                (4, "步兵"), (6, "空中系统"), (7, "哨兵")):
                self.robot_combo.addItem(f"{side}{label} · {offset + role}", offset + role)
        self.robot_combo.setCurrentIndex(self.robot_combo.findData(7))
        self.robot_combo.setObjectName("robotCombo")
        self.robot_combo.currentIndexChanged.connect(self._set_identity)
        row.addWidget(self.robot_combo)
        row.addWidget(QLabel("赛制"))
        self.game_combo = QComboBox()
        for label, value in [("RMUC", 1), ("RMUL 3V3", 4), ("RMUL 步兵", 5)]:
            self.game_combo.addItem(label, value)
        self.game_combo.setCurrentIndex(1)
        self.game_combo.setObjectName("gameCombo")
        self.game_combo.currentIndexChanged.connect(self._set_identity)
        row.addWidget(self.game_combo)
        row.addWidget(QLabel(f"{SERIAL_BAUDRATE} · 8N1"))
        outer.addWidget(connection)

        self.notice_label = QLabel("选择消息并编辑数值；点击发送后可在下方查看完整数据帧。")
        self.notice_label.setWordWrap(True)
        self.notice_label.setObjectName("noticeLabel")
        outer.addWidget(self.notice_label)

        splitter = QSplitter(Qt.Horizontal)
        message_box = QGroupBox("消息 · 勾选参与周期发送")
        message_layout = QVBoxLayout(message_box)
        self.message_tree = QTreeWidget()
        self.message_tree.setObjectName("messageTree")
        self.message_tree.setHeaderLabels(["命令 / 名称", "频率"])
        self.message_tree.setRootIsDecorated(True)
        self.message_tree.setColumnWidth(0, 245)
        self.message_tree.setSelectionMode(QTreeWidget.SingleSelection)
        groups = {name: QTreeWidgetItem(self.message_tree, [name])
                  for name in ("比赛与全场", "电控与机器人", "导航与定位")}
        for cmd_id, spec in self.specs.items():
            name = self._group_for(cmd_id)
            frequency = "事件" if spec.frequency_hz is None else f"{spec.frequency_hz:g} Hz"
            item = QTreeWidgetItem(groups[name], [f"0x{cmd_id:04X}  {spec.name}", frequency])
            item.setData(0, Qt.UserRole, cmd_id)
            if spec.frequency_hz is not None:
                item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
                item.setCheckState(0, Qt.Checked)
            self._message_items[cmd_id] = item
        self.message_tree.expandAll()
        self.message_tree.currentItemChanged.connect(self._select_message)
        message_layout.addWidget(self.message_tree)
        message_layout.addWidget(QLabel("事件消息通过“单次发送”触发。"))
        splitter.addWidget(message_box)

        editor_box = QGroupBox("数据编辑")
        editor_layout = QVBoxLayout(editor_box)
        self.message_title = QLabel()
        self.message_title.setObjectName("messageTitle")
        self.message_description = QLabel()
        self.message_description.setWordWrap(True)
        self.message_description.setObjectName("muted")
        editor_layout.addWidget(self.message_title)
        editor_layout.addWidget(self.message_description)
        self.map_controls = QWidget()
        map_layout = QHBoxLayout(self.map_controls)
        map_layout.setContentsMargins(0, 0, 0, 0)
        map_layout.addWidget(QLabel("操作来源"))
        self.map_source_combo = QComboBox()
        self.map_source_combo.addItem("云台手 · ≥0.5秒", "gimbal")
        self.map_source_combo.addItem("半自动 · ≥3秒", "semiautomatic")
        self.map_source_combo.setObjectName("mapSourceCombo")
        self.map_source_combo.currentIndexChanged.connect(
            lambda _: self.worker.submit("set_map_mode", self.map_source_combo.currentData()))
        map_layout.addWidget(self.map_source_combo)
        map_layout.addWidget(QLabel("本机接收路由"))
        self.map_receiver_edit = QLineEdit()
        self.map_receiver_edit.setObjectName("mapReceiverEdit")
        self.map_receiver_edit.setPlaceholderText("默认本机（留空）")
        self.map_receiver_edit.setToolTip("此处是接收机器人ID；消息里的目标机器人ID是对方目标。")
        map_layout.addWidget(self.map_receiver_edit, 1)
        self.map_controls.hide()
        editor_layout.addWidget(self.map_controls)
        self.field_scroll = QScrollArea()
        self.field_scroll.setWidgetResizable(True)
        self.field_scroll.setFrameShape(QFrame.NoFrame)
        editor_layout.addWidget(self.field_scroll, 1)
        controls = QHBoxLayout()
        self.send_button = self._button("单次发送", self._send_current, "sendButton")
        self.send_button.setProperty("primary", True)
        self.start_button = self._button("开始周期发送", self._start_sending, "startButton")
        self.stop_button = self._button("停止", lambda: self.worker.submit("stop"), "stopButton")
        self.stop_button.setEnabled(False)
        self.sender_label = QLabel("周期发送已停止")
        controls.addWidget(self.send_button)
        controls.addWidget(self.start_button)
        controls.addWidget(self.stop_button)
        controls.addStretch()
        controls.addWidget(self.sender_label)
        editor_layout.addLayout(controls)
        splitter.addWidget(editor_box)
        splitter.setSizes([355, 835])
        outer.addWidget(splitter, 4)

        scenario_box = QGroupBox("场景脚本")
        scenario_layout = QHBoxLayout(scenario_box)
        scenario_layout.addWidget(self._button("载入 JSON", self._choose_scenario, "loadScenarioButton"))
        self.reload_scenario_button = self._button("重载场景", self._reload_scenario, "reloadScenarioButton")
        self.reload_scenario_button.setToolTip("重载上次载入的场景 (Ctrl+R)")
        self.reload_scenario_button.setEnabled(False)
        scenario_layout.addWidget(self.reload_scenario_button)
        self.scenario_preset_combo = self._make_scenario_preset_combo()
        scenario_layout.addWidget(self.scenario_preset_combo)
        load_preset = self._button("载入预设", self._load_scenario_preset, "loadScenarioPresetButton")
        load_preset.setEnabled(self.scenario_preset_combo.count() > 0)
        scenario_layout.addWidget(load_preset)
        scenario_layout.addWidget(self._button("校验场景", self._lint_scenario, "lintScenarioButton"))
        scenario_layout.addWidget(self._button("打开目录", self._open_work_dir, "openWorkDirButton"))
        scenario_layout.addWidget(self._button("保存当前状态", lambda: self._choose_save_scenario(True), "saveStateButton"))
        self.save_timeline_button = self._button("另存时间线", lambda: self._choose_save_scenario(False), "saveTimelineButton")
        self.save_timeline_button.setEnabled(False)
        scenario_layout.addWidget(self.save_timeline_button)
        self.scenario_label = QLabel("尚未载入场景")
        self.scenario_label.setObjectName("scenarioLabel")
        scenario_layout.addWidget(self.scenario_label, 1)
        self.scenario_start_button = self._button("开始场景", self._start_scenario, "scenarioStartButton")
        self.scenario_pause_button = self._button("暂停", self._pause_scenario, "scenarioPauseButton")
        self.scenario_reset_button = self._button("重置", lambda: self.worker.submit("reset_scenario"), "scenarioResetButton")
        for button in (self.scenario_start_button, self.scenario_pause_button, self.scenario_reset_button):
            button.setEnabled(False)
            scenario_layout.addWidget(button)
        self.elapsed_label = QLabel("00:00.000")
        self.elapsed_label.setMinimumWidth(100)
        self.elapsed_label.setObjectName("elapsedLabel")
        scenario_layout.addWidget(self.elapsed_label)
        outer.addWidget(scenario_box)

        log_box = QGroupBox("发送记录")
        log_layout = QVBoxLayout(log_box)
        class PacketFilterEdit(QLineEdit):
            def keyPressEvent(self, event):
                if event.key() == Qt.Key_Escape and self.text():
                    self.clear()
                    event.accept()
                    return
                super().keyPressEvent(event)

        self.packet_filter = PacketFilterEdit()
        self.packet_filter.setObjectName("packetFilter")
        self.packet_filter.setPlaceholderText("按 cmd_id / 名称 / 摘要筛选抓包…")
        self.packet_filter.setToolTip(
            "支持十六进制 (0x0206)、十进制 cmd_id、消息名称或摘要关键词。"
            "“导出筛选 CSV”仅保存显示的帧，筛选不影响“导出记录 / 字节流”。"
        )
        self.packet_filter.setClearButtonEnabled(True)
        self.packet_filter.textChanged.connect(self._filter_packets)
        log_layout.addWidget(self.packet_filter)
        self.packet_table = QTableWidget(0, 5)
        self.packet_table.setObjectName("packetTable")
        self.packet_table.setHorizontalHeaderLabels(["时间", "命令", "序号", "字节", "完整帧 · HEX"])
        self.packet_table.verticalHeader().hide()
        self.packet_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.packet_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.packet_table.cellDoubleClicked.connect(self._show_packet_detail)
        self.packet_table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.packet_table.customContextMenuRequested.connect(self._show_packet_context_menu)
        self.packet_table.horizontalHeader().setSectionResizeMode(4, QHeaderView.Stretch)
        for column, width in enumerate((100, 95, 60, 55)):
            self.packet_table.setColumnWidth(column, width)
        log_layout.addWidget(self.packet_table)
        log_controls = QHBoxLayout()
        self.log_label = QLabel("0 帧 · 界面保留最近 1000 帧，导出最多 5000 帧")
        log_controls.addWidget(self.log_label, 1)
        self.auto_scroll_checkbox = QCheckBox("自动滚动")
        self.auto_scroll_checkbox.setObjectName("autoScrollCheckBox")
        self.auto_scroll_checkbox.setChecked(True)
        log_controls.addWidget(self.auto_scroll_checkbox)
        self.replay_stats_button = self._button("回放统计", self._choose_replay_stats, "replayStatsButton")
        log_controls.addWidget(self.replay_stats_button)
        self.inspect_button = self._button("抓包体检", self._choose_inspect, "inspectButton")
        log_controls.addWidget(self.inspect_button)
        self.protocol_doc_button = self._button("协议速查", self._show_protocol_doc, "protocolDocButton")
        log_controls.addWidget(self.protocol_doc_button)
        self.export_csv_button = self._button("导出分析 CSV", self._choose_export_csv, "exportCsvButton")
        log_controls.addWidget(self.export_csv_button)
        self.export_filtered_csv_button = self._button(
            "导出筛选 CSV", self._export_filtered_csv, "exportFilteredCsvButton"
        )
        log_controls.addWidget(self.export_filtered_csv_button)
        self.copy_filtered_button = self._button("复制筛选", self._copy_filtered_packets, "copyFilteredButton")
        self.copy_filtered_button.setToolTip("复制当前显示的完整 HEX 帧，每行一帧")
        log_controls.addWidget(self.copy_filtered_button)
        self.copy_selected_button = self._button("复制选中帧", self._copy_selected_packets, "copySelectedButton")
        self.copy_selected_button.setToolTip("复制当前选中的完整 HEX 帧，每行一帧")
        log_controls.addWidget(self.copy_selected_button)
        self.capture_diff_button = self._button("对比抓包", self._choose_capture_diff, "captureDiffButton")
        log_controls.addWidget(self.capture_diff_button)
        self.golden_capture_button = self._button("生成金标", self._choose_golden_capture, "goldenCaptureButton")
        self.golden_capture_button.setToolTip("选择场景并后台生成 5 秒 BIN/JSONL/清单基准抓包")
        log_controls.addWidget(self.golden_capture_button)
        log_controls.addWidget(self._button("导出记录 / 字节流", self._choose_export, "exportButton"))
        log_controls.addWidget(self._button("清空", self._clear_log, "clearLogButton"))
        log_controls.addWidget(self._button("快捷键", self._show_shortcuts, "shortcutsButton"))
        log_layout.addLayout(log_controls)
        outer.addWidget(log_box, 2)
        if self._message_items:
            self.message_tree.setCurrentItem(next(iter(self._message_items.values())))
        self._refresh_ports()

    @staticmethod
    def _group_for(cmd_id):
        if cmd_id < 0x0200:
            return "比赛与全场"
        if cmd_id in (0x0203, 0x020B, 0x020C, 0x0303, 0x0305, 0x0307):
            return "导航与定位"
        return "电控与机器人"

    def _apply_style(self):
        self.setStyleSheet("""
            QMainWindow { background: #f4f7fb; }
            QWidget { color: #223249; font-family: 'Microsoft YaHei UI', 'Segoe UI'; font-size: 13px; }
            QLabel#title { font-size: 25px; font-weight: 700; color: #15283f; }
            QLabel#messageTitle { font-size: 17px; font-weight: 600; }
            QLabel#muted { color: #6c7d91; }
            QLabel#modeBadge { background: #fff0d2; color: #8f5e13; border-radius: 12px; padding: 8px 14px; font-weight: 600; }
            QGroupBox { background: white; border: 1px solid #dde5ef; border-radius: 9px; margin-top: 11px; padding: 12px; font-weight: 600; }
            QGroupBox::title { subcontrol-origin: margin; left: 14px; padding: 0 5px; }
            QPushButton { background: #edf2f8; border: 1px solid #d8e2ee; border-radius: 6px; padding: 8px 13px; font-weight: 500; }
            QPushButton:hover { background: #dfe9f5; }
            QPushButton:pressed { background: #cedef0; }
            QPushButton[primary=true] { background: #2563eb; border-color: #2563eb; color: white; }
            QPushButton[primary=true]:hover { background: #1d4ed8; }
            QPushButton:disabled { color: #a0acbc; background: #f4f6f9; border-color: #e7ecf2; }
            QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox { background: white; border: 1px solid #d8e2ee; border-radius: 5px; padding: 5px 8px; min-height: 22px; }
            QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus { border-color: #2563eb; }
            QTreeWidget, QTableWidget { background: white; border: none; alternate-background-color: #f7f9fc; }
            QTreeWidget::item { padding: 7px 2px; }
            QTreeWidget::item:selected { background: #e8f0fe; color: #1547a8; }
            QHeaderView::section { background: #f4f7fb; border: none; padding: 7px; color: #63758b; }
            QTableWidget, QPlainTextEdit { font-family: 'Cascadia Mono', 'Consolas', monospace; font-size: 12px; }
            QSplitter::handle { background: transparent; width: 12px; }
            QScrollArea { background: white; }
        """)

    def _refresh_ports(self):
        current = self.port_combo.currentText()
        ports = []
        try:
            from serial.tools import list_ports
            ports = [port.device for port in list_ports.comports()]
        except ImportError:
            pass
        with QSignalBlocker(self.port_combo):
            self.port_combo.clear()
            self.port_combo.addItem("")
            self.port_combo.addItems(ports)
            self.port_combo.setCurrentText(current)

    def _connect_port(self):
        if self._serial_connected:
            self.worker.submit("preview")
            return
        port = self.port_combo.currentText().strip()
        if not port:
            self._show_error("请先选择或输入串口；未连接时可直接使用预览模式。")
            return
        self.worker.submit("connect", port)

    def _set_identity(self):
        self.worker.submit("set_identity", self.robot_combo.currentData(), self.game_combo.currentData())

    def _select_message(self, current, previous=None):
        if current is None:
            return
        cmd_id = current.data(0, Qt.UserRole)
        if cmd_id not in self.specs:
            return
        self._current_cmd = cmd_id
        self._editors = {}
        spec = self.specs[cmd_id]
        self.message_title.setText(f"0x{cmd_id:04X} · {spec.name}")
        self.map_controls.setVisible(cmd_id == 0x0303)
        self.send_button.setText("触发地图指令" if cmd_id == 0x0303 else "单次发送")
        self.message_description.setText(spec.description or "编辑消息字段，发送符合官方格式的数据帧。")
        form_widget = QWidget()
        form = QFormLayout(form_widget)
        form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        form.setContentsMargins(8, 12, 20, 8)
        form.setVerticalSpacing(12)
        for field in spec.fields:
            if field.choices:
                editor = QComboBox()
                for value, label in field.choices:
                    editor.addItem(label, value)
                editor.currentIndexChanged.connect(lambda _, f=field: self._field_edited(f))
            elif field.kind == "float":
                editor = QDoubleSpinBox()
                editor.setRange(float(field.minimum), float(field.maximum))
                editor.setDecimals(4)
                editor.setSingleStep(0.1)
                editor.valueChanged.connect(lambda _, f=field: self._field_edited(f))
            elif field.name in ("rfid_status", "rfid_status_2"):
                editor = QLineEdit()
                editor.editingFinished.connect(lambda f=field: self._field_edited(f))
            elif field.minimum >= -2147483648 and field.maximum <= 2147483647:
                editor = QSpinBox()
                editor.setRange(int(field.minimum), int(field.maximum))
                editor.valueChanged.connect(lambda _, f=field: self._field_edited(f))
            else:
                editor = QLineEdit()
                editor.editingFinished.connect(lambda f=field: self._field_edited(f))
            editor.setObjectName(f"field_{field.name}")
            editor.setToolTip(f"{field.name} · 范围 {field.minimum}～{field.maximum}")
            self._editors[field.name] = editor
            self._set_editor_value(editor, self.values[cmd_id][field.name])
            label = field.label + (f"（{field.unit}）" if field.unit else "")
            form.addRow(label, editor)
        if not spec.fields:
            form.addRow(QLabel("此消息没有可编辑字段。"))
        self.field_scroll.setWidget(form_widget)

    @staticmethod
    def _set_editor_value(editor, value):
        with QSignalBlocker(editor):
            if isinstance(editor, QComboBox):
                editor.setCurrentIndex(editor.findData(value))
            elif isinstance(editor, QLineEdit):
                editor.setText(str(int(value)))
            else:
                editor.setValue(value)

    def _editor_value(self, field):
        editor = self._editors[field.name]
        if isinstance(editor, QComboBox):
            value = editor.currentData()
        elif isinstance(editor, QLineEdit):
            try:
                value = int(editor.text().strip(), 0)
            except ValueError as exc:
                raise ValueError(f"{field.label}必须是整数") from exc
        else:
            value = editor.value()
        return field.validate(value)

    def _field_edited(self, field):
        try:
            value = self._editor_value(field)
        except ValueError as exc:
            self._show_error(str(exc))
            return
        cmd_id = self._current_cmd
        self.values[cmd_id][field.name] = value
        self._pending_values.setdefault(cmd_id, {})[field.name] = value
        self.worker.submit("set_values", cmd_id, {field.name: value})

    def _send_current(self):
        if self._current_cmd is None:
            return
        spec = self.specs[self._current_cmd]
        try:
            values = {field.name: self._editor_value(field) for field in spec.fields}
            values = spec.validate(values)
        except ValueError as exc:
            self._show_error(str(exc))
            return
        self.values[self._current_cmd] = dict(values)
        self._pending_values[self._current_cmd] = dict(values)
        if self._current_cmd == 0x0303:
            try:
                text = self.map_receiver_edit.text().strip()
                receiver = int(text, 0) if text else None
                if receiver is not None and not 1 <= receiver <= 255:
                    raise ValueError("本机接收路由范围为 1～255，留空使用当前机器人。")
            except ValueError as exc:
                self._show_error(str(exc))
                return
            self.worker.submit("send_once", self._current_cmd, values,
                               (receiver, self.map_source_combo.currentData()))
        else:
            self.worker.submit("send_once", self._current_cmd, values)

    def _start_sending(self):
        enabled = self._enabled_ids()
        if not enabled:
            self._show_error("请至少勾选一条周期消息。")
            return
        self.worker.submit("start", enabled)

    def _enabled_ids(self):
        return [cmd for cmd, item in self._message_items.items()
                if item.checkState(0) == Qt.Checked and self.specs[cmd].frequency_hz is not None]

    def _apply_snapshot(self, snapshot):
        focus = QApplication.focusWidget()
        for cmd_id, incoming in snapshot.items():
            if cmd_id not in self.specs:
                continue
            pending = self._pending_values.get(cmd_id, {})
            merged = dict(incoming)
            for name, value in list(pending.items()):
                if incoming.get(name) == value:
                    del pending[name]
                else:
                    merged[name] = value
            if not pending:
                self._pending_values.pop(cmd_id, None)
            self.values[cmd_id] = merged
            if cmd_id == self._current_cmd:
                for name, editor in self._editors.items():
                    if focus is editor or (focus is not None and editor.isAncestorOf(focus)):
                        continue
                    self._set_editor_value(editor, merged[name])
        for cmd_id, field_name, combo in ((0x0201, "robot_id", self.robot_combo),
                                          (0x0001, "game_type", self.game_combo)):
            value = self.values.get(cmd_id, {}).get(field_name)
            if value is not None:
                with QSignalBlocker(combo):
                    index = combo.findData(value)
                    if index < 0:
                        combo.addItem(f"{field_name} · {value}", value)
                        index = combo.count() - 1
                    combo.setCurrentIndex(index)

    def _apply_status(self, status):
        self._serial_connected = status["mode"] == "serial"
        self.connect_button.setText("断开 · 回到预览" if self._serial_connected else "连接串口")
        self.port_combo.setEnabled(not self._serial_connected)
        self.preview_button.setEnabled(status["mode"] != "preview")
        if status["mode"] == "disconnected":
            self.mode_label.setText("串口已断开 · 发送已停止")
            self.mode_label.setStyleSheet("background:#fee2e2;color:#991b1b;")
        else:
            self.mode_label.setText(f"串口已连接 · {status['port']}" if self._serial_connected else "预览模式 · 不写串口")
            self.mode_label.setStyleSheet("background:#dcfce7;color:#166534;" if self._serial_connected else "")
        running = status["running"]
        map_active = status.get("map_active", False)
        self.start_button.setEnabled(not running)
        self.stop_button.setEnabled(running or map_active)
        self.sender_label.setText("周期发送中" if running else ("地图数据发送中" if map_active else "周期发送已停止"))
        self._scenario_running = status["scenario_running"]
        self._scenario_paused = status["scenario_paused"]
        self.scenario_start_button.setEnabled(self._scenario_loaded and not self._scenario_running)
        self.scenario_pause_button.setEnabled(self._scenario_loaded and (self._scenario_running or self._scenario_paused))
        self.scenario_pause_button.setText("继续" if self._scenario_paused else "暂停")
        self.scenario_reset_button.setEnabled(self._scenario_loaded)
        milliseconds = max(0, int(status["scenario_elapsed"] * 1000))
        minutes, remainder = divmod(milliseconds, 60000)
        seconds, millis = divmod(remainder, 1000)
        self.elapsed_label.setText(f"{minutes:02d}:{seconds:02d}.{millis:03d}")

    def _show_error(self, message):
        self._pending_values.clear()
        self.notice_label.setStyleSheet("color:#b42318;background:#fff1ef;padding:8px;border-radius:5px;")
        self.notice_label.setText(f"操作未完成：{message}")

    def _show_notice(self, message):
        self.notice_label.setStyleSheet("color:#426284;")
        self.notice_label.setText(message)

    @staticmethod
    def _scenario_directory():
        base = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path.cwd()
        return base / "scenarios"

    def _open_work_dir(self):
        scenario = self._last_scenario_path
        path = Path(scenario).absolute().parent if scenario else Path.cwd()
        if not path.is_dir():
            self._show_notice(f"找不到目录：{path}")
        elif not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
            self._show_notice(f"无法打开目录：{path}")

    def _make_scenario_preset_combo(self):
        from PySide6.QtWidgets import QComboBox

        combo = QComboBox()
        combo.setObjectName("scenarioPresetCombo")
        combo.setMaximumWidth(160)
        combo.setPlaceholderText("暂无预设")
        for path in sorted(self._scenario_directory().glob("*.json")):
            if path.is_file():
                combo.addItem(path.stem, str(path))
        if combo.count():
            combo.setCurrentIndex(0)
        else:
            combo.setEnabled(False)
        return combo

    def _load_scenario_preset(self):
        path = self.scenario_preset_combo.currentData()
        if not path:
            return
        if not Path(path).is_file():
            self._show_notice(f"找不到预设场景：{Path(path).name}")
            return
        self.load_scenario(path)

    def _lint_scenario(self):
        path = self._last_scenario_path
        if not path:
            self._show_notice("请先载入场景。")
            return
        try:
            from .scenario_lint import format_lint_report, lint_scenario

            report = format_lint_report(lint_scenario(Path(path)))
        except Exception as exc:
            self._show_notice(f"场景校验失败：{exc}")
            return
        self._show_report_dialog(f"场景校验 · {Path(path).name}", report)

    def _choose_scenario(self):
        directory = self._scenario_directory()
        path, _ = QFileDialog.getOpenFileName(self, "载入场景脚本",
                                              str(directory if directory.is_dir() else directory.parent),
                                              "场景脚本 (*.json)")
        if path:
            self.load_scenario(path)

    def _reload_scenario(self):
        path = self._last_scenario_path
        if path is None:
            return
        if not Path(path).is_file():
            self._show_notice(f"重载失败，找不到场景文件：{Path(path).name}")
            return
        self.load_scenario(path)

    def load_scenario(self, path):
        """Programmatic entry point also used by the hardware-free GUI smoke test."""
        self._pending_values.clear()
        self.worker.submit("load_scenario", str(path))

    def _on_scenario_loaded(self, path):
        self._scenario_loaded = True
        self._last_scenario_path = path
        self.reload_scenario_button.setEnabled(True)
        self._update_space_shortcut()
        self.scenario_label.setText(Path(path).name)
        self.scenario_label.setToolTip(path)
        self.save_timeline_button.setEnabled(True)
        self._show_notice("场景已载入，初始值已应用；点击“开始场景”推进事件。")
        try:
            from .scenario_lint import lint_scenario

            report = lint_scenario(Path(path))
        except Exception as exc:
            self._show_notice(f"场景已载入，预检未完成：{exc}")
            return
        findings = report["findings"]
        if findings:
            summary = f"场景已载入，预检发现 {report['error_count']} 个错误、{report['warning_count']} 个警告。"
            self._show_notice(summary)
            lines = [f"[{item['severity']}] {item['code']}：{item['message']}" for item in findings[:10]]
            if len(findings) > 10:
                lines.append(f"另有 {len(findings) - 10} 项未显示。")
            warning = QMessageBox(self)
            warning.setAttribute(Qt.WA_DeleteOnClose)
            warning.setWindowTitle(f"场景预检 · {Path(path).name}")
            warning.setIcon(QMessageBox.Warning)
            warning.setTextFormat(Qt.PlainText)
            warning.setText(summary)
            warning.setInformativeText("\n".join(lines))
            warning.setModal(False)
            warning.show()

    def _update_space_shortcut(self):
        editors = (QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QDoubleSpinBox, QComboBox)
        self._space_shortcut.setEnabled(
            self._scenario_loaded and not isinstance(QApplication.focusWidget(), editors)
        )

    def _toggle_scenario(self):
        if self.scenario_pause_button.isEnabled():
            self._pause_scenario()
        elif self.scenario_start_button.isEnabled():
            self._start_scenario()

    def _start_scenario(self):
        self._pending_values.clear()
        self.worker.submit("start_scenario", self._enabled_ids())

    def _pause_scenario(self):
        if self._scenario_paused:
            self.worker.submit("resume_scenario", self._enabled_ids())
        else:
            self.worker.submit("pause_scenario")

    def _choose_save_scenario(self, current_state):
        title = "保存当前状态为场景" if current_state else "另存已载入时间线"
        default = "current_state.json" if current_state else "scenario_copy.json"
        path, _ = QFileDialog.getSaveFileName(self, title, default, "场景脚本 (*.json)")
        if path:
            self.save_scenario(path, current_state=current_state)

    def save_scenario(self, path, *, current_state=True):
        self.worker.submit("save_scenario", str(path), current_state)

    def _filter_packet_row(self, row, record, query):
        hidden = False
        if query:
            spec = self.specs.get(record.cmd_id)
            name = getattr(record, "name", "")
            spec_name = getattr(spec, "name", "")
            summary = getattr(record, "summary", "") or getattr(record, "values", "")
            description = getattr(spec, "description", "") or ""
            text = f"0x{record.cmd_id:04X} {name} {spec_name} {summary} {description}"
            hidden = query != str(record.cmd_id) and query not in text.casefold()
        self.packet_table.setRowHidden(row, hidden)

    def _packet_records(self, row_count):
        # The log is a deque, so take a snapshot before slicing its tail.
        return list(self._log_records)[-row_count:] if row_count else []

    def _filter_packets(self, text):
        query = text.strip().casefold()
        row_count = self.packet_table.rowCount()
        records = self._packet_records(row_count)
        for row, record in enumerate(records, start=row_count - len(records)):
            self._filter_packet_row(row, record, query)
        self._update_log_label()

    def _packet_row_values(self, row):
        cells = [self.packet_table.item(row, column) for column in range(5)]
        return [item.text() if item else "" for item in cells]

    def _copy_filtered_packets(self):
        table = self.packet_table
        frames = [table.item(row, 4).text() for row in range(table.rowCount()) if not table.isRowHidden(row)]
        if not frames:
            self._show_notice("当前没有可复制的数据包")
            return
        QApplication.clipboard().setText("\n".join(frames))
        self._show_notice(f"已复制 {len(frames)} 帧 HEX 到剪贴板")

    def _copy_selected_packets(self):
        table = self.packet_table
        rows = sorted({index.row() for index in table.selectedIndexes()})
        frames = []
        for row in rows:
            if table.isRowHidden(row):
                continue
            item = table.item(row, 4)
            if item is not None:
                frames.append(item.text())
        if not frames:
            self._show_notice("请先在数据包列表中选中至少一帧")
            return
        QApplication.clipboard().setText("\n".join(frames))
        self._show_notice(f"已复制 {len(frames)} 帧选中 HEX 到剪贴板")

    def _export_filtered_csv(self):
        import csv

        # Capture the visible rows before the save dialog lets incoming frames change the table.
        table = self.packet_table
        rows = [self._packet_row_values(row) for row in range(table.rowCount()) if not table.isRowHidden(row)]
        if not rows:
            self._show_notice("当前没有可导出的数据包")
            return
        path, _ = QFileDialog.getSaveFileName(self, "导出筛选 CSV", "filtered.csv", "CSV (*.csv)")
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8-sig", newline="") as output:
                writer = csv.writer(output)
                writer.writerow(table.horizontalHeaderItem(i).text() for i in range(table.columnCount()))
                writer.writerows(rows)
        except (OSError, csv.Error) as exc:
            self._show_notice(f"筛选 CSV 导出失败：{exc}")
            return
        self._show_notice(f"筛选 CSV 已导出，共 {len(rows)} 行")

    def _show_packet_context_menu(self, pos):
        row = self.packet_table.rowAt(pos.y())
        if row < 0 or self.packet_table.isRowHidden(row):
            return

        # Incoming frames can shift rows while the menu is open.
        clicked = QPersistentModelIndex(self.packet_table.model().index(row, 4))
        menu = QMenu(self.packet_table)
        detail = menu.addAction("查看详情")
        copy_frame = menu.addAction("复制此帧 HEX")
        copy_selected = menu.addAction("复制选中帧 HEX")
        action = menu.exec(self.packet_table.viewport().mapToGlobal(pos))
        menu.deleteLater()

        if action is copy_selected:
            self._copy_selected_packets()
            return
        if action is None or not clicked.isValid():
            return
        row = clicked.row()
        if action is detail:
            self._show_packet_detail(row, 0)
        elif action is copy_frame:
            item = self.packet_table.item(row, 4)
            if item is not None:
                QApplication.clipboard().setText(item.text())
                self._show_notice("已复制 1 帧 HEX 到剪贴板")

    def _show_packet_detail(self, row, _column):
        row_count = self.packet_table.rowCount()
        if not 0 <= row < row_count:
            return

        timestamp, command, sequence, length, frame = self._packet_row_values(row)
        lines = [
            f"时间：{timestamp}", f"命令：{command}", f"序号：{sequence}", f"字节：{length}",
            "", "完整帧 · HEX", frame,
        ]
        records = self._packet_records(row_count)
        index = row - (row_count - len(records))
        if index >= 0:
            record = records[index]
            fields = getattr(record, "values", None)
            if fields is None:
                fields = getattr(record, "fields", None)
            if fields is not None and record.frame.hex(" ").upper() == frame:
                decoded = json.dumps(fields, ensure_ascii=False, indent=2, default=str)
                lines.extend(["", "解码字段 · JSON", decoded])
        self._show_report_dialog(
            f"数据包详情 · {command} · #{sequence}", "\n".join(lines), frame_hex=frame
        )

    def _focus_packet_filter(self):
        self.packet_filter.setFocus()
        self.packet_filter.selectAll()

    def _show_shortcuts(self):
        self._show_report_dialog(
            "快捷键说明",
            "Ctrl+O　载入 JSON 场景文件\n"
            "Ctrl+R　重新读取当前场景文件\n"
            "Ctrl+E　导出 JSONL 记录或 BIN 字节流\n"
            "Ctrl+L　聚焦抓包筛选框并全选其中的文本\n"
            "Ctrl+K　清空抓包记录\n"
            "Ctrl+D　协议速查\n"
            "Ctrl+Shift+D　复制协议 Markdown 到剪贴板\n"
            "Ctrl+Shift+J　复制协议 JSON 到剪贴板\n"
            "Ctrl+Shift+L　校验场景\n"
            "Ctrl+Shift+C　复制筛选后可见数据包的 HEX 到剪贴板\n"
            "Space　开始、暂停或继续播放场景\n"
            "Esc　清空抓包筛选框中的内容（筛选框获得焦点时）\n"
            "F1　打开快捷键说明\n"
            "双击数据包行　查看该帧详情\n"
            "右键数据包行　查看详情、复制此帧或选中帧 HEX",
        )

    def _update_log_label(self):
        shown_total = self.packet_table.rowCount()
        hidden = self.packet_table.verticalHeader().hiddenSectionCount()
        if hidden:
            count = f"[已筛选 · 显示 {shown_total - hidden} / {shown_total} 帧]"
        else:
            count = f"{shown_total} 帧显示"
        arrivals = getattr(self, "_packet_arrivals", None)
        if arrivals:
            cutoff = time.monotonic() - 2.0
            while arrivals and arrivals[0] <= cutoff:
                arrivals.popleft()
        rate = f" · {len(arrivals) / 2.0:.1f} pkt/s" if arrivals else ""
        self.log_label.setText(f"{count} · 导出最多 5000 帧{rate}")

    def _append_packet(self, record):
        if not hasattr(self, "_packet_arrivals"):
            self._packet_arrivals = deque(maxlen=200)
        self._packet_arrivals.append(time.monotonic())
        self._log_records.append(record)
        if self.packet_table.rowCount() >= 1000:
            self.packet_table.removeRow(0)
        row = self.packet_table.rowCount()
        self.packet_table.insertRow(row)
        # Engine timestamps are monotonic; display their relative seconds instead
        # of interpreting them as wall-clock Unix timestamps.
        values = [f"{record.timestamp:.3f}", f"0x{record.cmd_id:04X}", str(record.seq),
                  str(len(record.frame)), record.frame.hex(" ").upper()]
        for column, value in enumerate(values):
            item = QTableWidgetItem(value)
            self.packet_table.setItem(row, column, item)
        self._filter_packet_row(row, record, self.packet_filter.text().strip().casefold())
        if self.auto_scroll_checkbox.isChecked() and not self.packet_table.isRowHidden(row):
            self.packet_table.scrollToBottom()
        self._update_log_label()

    def _choose_export(self):
        default = f"judge_frames_{datetime.now():%Y%m%d_%H%M%S}.jsonl"
        path, _ = QFileDialog.getSaveFileName(self, "导出发送记录 / 原始字节流", default,
                                            "发送记录 (*.jsonl);;原始字节流 (*.bin)")
        if path:
            self.worker.submit("export_records", path)

    def _choose_replay_stats(self):
        path, _ = QFileDialog.getOpenFileName(self, "回放统计", "", "回放文件 (*.jsonl *.bin)")
        if not path:
            return

        def analyze():
            try:
                from .replay_stats import (
                    analyze_replay_stats, format_replay_stats_csv, format_replay_stats_markdown,
                )

                stats = analyze_replay_stats(Path(path))
                report = format_replay_stats_markdown(stats)
                csv_text = format_replay_stats_csv(stats)
            except Exception as exc:
                self.replay_stats_ready.emit("", str(exc), "")
            else:
                self.replay_stats_ready.emit(Path(path).name, report, csv_text)

        self.replay_stats_button.setEnabled(False)
        self.replay_stats_button.setText("统计中…")
        QThreadPool.globalInstance().start(analyze)

    def _show_replay_stats(self, filename, report, csv_text):
        self.replay_stats_button.setEnabled(True)
        self.replay_stats_button.setText("回放统计")
        if not filename:
            self._show_notice(f"回放统计失败：{report}")
            return
        self._show_report_dialog(f"回放统计 · {filename}", report, csv_text)

    def _choose_inspect(self):
        path, _ = QFileDialog.getOpenFileName(self, "抓包体检", "", "抓包文件 (*.jsonl *.bin)")
        if not path:
            return

        def inspect():
            try:
                from .inspector import audit_capture, format_report

                report = audit_capture(Path(path))
                formatted = format_report(report)
            except Exception as exc:
                self.inspect_ready.emit("", str(exc))
            else:
                self.inspect_ready.emit(Path(path).name, formatted)

        self.inspect_button.setEnabled(False)
        self.inspect_button.setText("体检中…")
        QThreadPool.globalInstance().start(inspect)

    def _show_inspect(self, filename, report):
        self.inspect_button.setEnabled(True)
        self.inspect_button.setText("抓包体检")
        if not filename:
            self._show_notice(f"抓包体检失败：{report}")
            return
        self._show_report_dialog(f"抓包体检 · {filename}", report)

    def _choose_capture_diff(self):
        captures = []
        for label in ("A", "B"):
            path, _ = QFileDialog.getOpenFileName(
                self, f"选择抓包 {label}", "", "抓包文件 (*.jsonl *.bin)"
            )
            if not path:
                self._show_notice("已取消对比抓包")
                return
            captures.append(Path(path))
        capture_a, capture_b = captures

        def compare():
            try:
                from .scenario_lint import diff_captures, format_diff_report

                report = format_diff_report(diff_captures(capture_a, capture_b))
            except Exception as exc:
                self.capture_diff_ready.emit("", str(exc))
            else:
                self.capture_diff_ready.emit(f"{capture_a.name} ↔ {capture_b.name}", report)

        self.capture_diff_button.setEnabled(False)
        self.capture_diff_button.setText("对比中…")
        QThreadPool.globalInstance().start(compare)

    def _show_capture_diff(self, filenames, report):
        self.capture_diff_button.setEnabled(True)
        self.capture_diff_button.setText("对比抓包")
        if not filenames:
            self._show_notice(f"对比抓包失败：{report}")
            return
        self._show_report_dialog(f"对比抓包 · {filenames}", report)

    def _choose_golden_capture(self):
        directory = str(Path(self._last_scenario_path).parent) if self._last_scenario_path else ""
        path, _ = QFileDialog.getOpenFileName(self, "选择金标场景", directory, "场景脚本 (*.json)")
        if not path:
            return
        output = QFileDialog.getExistingDirectory(self, "选择金标抓包输出目录", str(Path(path).parent))
        if not output:
            return

        def generate():
            try:
                from .golden_gen import generate_golden_capture

                manifest = generate_golden_capture(Path(path), Path(output), duration_ms=5000)
                notice = f"金标抓包已生成，共 {manifest['frame_count']} 帧（BIN、JSONL 和清单）：{output}"
            except Exception as exc:
                notice = f"生成金标抓包失败：{exc}"
            self.golden_capture_finished.emit(notice)

        self.golden_capture_button.setEnabled(False)
        self.golden_capture_button.setText("生成中…")
        QThreadPool.globalInstance().start(generate)

    def _finish_golden_capture(self, notice):
        self.golden_capture_button.setEnabled(True)
        self.golden_capture_button.setText("生成金标")
        self._show_notice(notice)

    def _show_protocol_doc(self):
        from .protocol_docgen import render_protocol_markdown

        try:
            report = render_protocol_markdown()
        except ValueError as exc:
            self._show_notice(f"生成协议文档失败：{exc}")
            return
        self._show_report_dialog("协议速查", report)

    def _copy_protocol_doc(self):
        from .protocol_docgen import render_protocol_markdown

        try:
            report = render_protocol_markdown()
        except ValueError as exc:
            self._show_notice(f"生成协议文档失败：{exc}")
            return
        QApplication.clipboard().setText(report)
        self.statusBar().showMessage("已复制协议 Markdown", 2000)

    def _copy_protocol_json(self):
        from .protocol_docgen import build_protocol_schema

        try:
            report = json.dumps(build_protocol_schema(), ensure_ascii=False, indent=2)
        except (TypeError, ValueError) as exc:
            self._show_notice(f"生成协议 JSON 失败：{exc}")
            return
        QApplication.clipboard().setText(report)
        self.statusBar().showMessage("已复制协议 JSON", 2000)

    def _show_report_dialog(self, title, report, csv_text=None, *, frame_hex=None):
        dialog = QDialog(self)
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        dialog.setWindowTitle(title)
        dialog.resize(900, 480)
        layout = QVBoxLayout(dialog)
        viewer = QPlainTextEdit()
        viewer.setReadOnly(True)
        viewer.setLineWrapMode(QPlainTextEdit.NoWrap)
        viewer.setPlainText(report)
        layout.addWidget(viewer)

        def copy_report():
            QApplication.clipboard().setText(report)
            if frame_hex is not None:
                self.statusBar().showMessage("已复制帧详情", 2000)
            else:
                self.statusBar().showMessage("已复制报告", 2000)

        def save_report(label, content, suffix, file_filter):
            suggested_name = "".join("_" if ch in '\\/:*?"<>|' else ch for ch in title).strip() + suffix
            filename, _ = QFileDialog.getSaveFileName(
                dialog, f"保存{label}", suggested_name, file_filter
            )
            if not filename:
                return
            path = Path(filename)
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("w", encoding="utf-8", newline="" if suffix == ".csv" else None) as output:
                    output.write(content)
            except OSError as exc:
                self._show_notice(f"保存{label}失败：{exc}")
                return
            self._show_notice(f"{label}已保存至 {path}")

        buttons = QHBoxLayout()
        buttons.addStretch()
        copy_button = QPushButton("复制详情" if frame_hex is not None else "复制报告")
        copy_button.clicked.connect(copy_report)
        buttons.addWidget(copy_button)
        if frame_hex is not None:
            def copy_hex():
                QApplication.clipboard().setText(frame_hex)
                self.statusBar().showMessage("已复制帧 HEX", 2000)

            hex_button = QPushButton("复制 HEX")
            hex_button.setEnabled(bool(frame_hex.strip()))
            hex_button.clicked.connect(copy_hex)
            buttons.addWidget(hex_button)
        save_button = QPushButton("保存报告 (.md)")
        save_button.clicked.connect(
            lambda: save_report("报告", report, ".md", "Markdown (*.md);;文本文件 (*.txt)")
        )
        buttons.addWidget(save_button)
        if csv_text is not None:
            def copy_csv():
                QApplication.clipboard().setText(csv_text)
                self.statusBar().showMessage("已复制统计 CSV", 2000)

            copy_csv_button = QPushButton("复制统计 CSV")
            copy_csv_button.clicked.connect(copy_csv)
            buttons.addWidget(copy_csv_button)
            csv_button = QPushButton("保存统计 CSV")
            csv_button.clicked.connect(lambda: save_report("统计 CSV", csv_text, ".csv", "CSV (*.csv)"))
            buttons.addWidget(csv_button)
        close_button = QPushButton("关闭")
        close_button.clicked.connect(dialog.close)
        buttons.addWidget(close_button)
        layout.addLayout(buttons)
        dialog.show()

    def _choose_export_csv(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择抓包文件", "", "抓包文件 (*.jsonl *.bin)")
        if not path:
            return
        capture = Path(path)
        output, _ = QFileDialog.getSaveFileName(
            self, "导出分析 CSV", str(capture.with_suffix(".csv")), "CSV (*.csv)"
        )
        if not output:
            return

        def export():
            try:
                from .pcap_export import export_capture_csv

                result = export_capture_csv(capture, Path(output))
                notice = f"分析 CSV 已导出，共 {result['exported_frames']} 行"
            except Exception as exc:
                notice = f"分析 CSV 导出失败：{exc}"
            self.csv_export_finished.emit(notice)

        self.export_csv_button.setEnabled(False)
        self.export_csv_button.setText("导出中…")
        QThreadPool.globalInstance().start(export)

    def _finish_csv_export(self, notice):
        self.export_csv_button.setEnabled(True)
        self.export_csv_button.setText("导出分析 CSV")
        self._show_notice(notice)

    def _export_protocol_doc(self):
        path, _ = QFileDialog.getSaveFileName(self, "导出协议文档", "protocol.md", "Markdown (*.md)")
        if not path:
            return
        try:
            from .protocol_docgen import render_protocol_markdown

            Path(path).write_text(render_protocol_markdown(), encoding="utf-8")
        except Exception as exc:
            self._show_notice(f"协议文档导出失败：{exc}")
            return
        self._show_notice(f"协议文档已导出：{path}")

    def _clear_log(self):
        if hasattr(self, "_packet_arrivals"):
            self._packet_arrivals.clear()
        self._log_records.clear()
        self.packet_table.setRowCount(0)
        self.worker.submit("clear_records")
        self.log_label.setText("0 帧 · 界面保留最近 1000 帧，导出最多 5000 帧")

    def closeEvent(self, event):
        self.worker.request_stop()
        if not self.worker.wait(3000):
            self._show_error("正在等待串口操作结束，请稍后关闭窗口。")
            event.ignore()
            return
        event.accept()


def main(argv=None):
    app = QApplication.instance() or QApplication(argv if argv is not None else [])
    window = MainWindow()
    window.show()
    return app.exec()
