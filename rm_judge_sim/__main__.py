"""Launch the desktop simulator with ``python -m rm_judge_sim``."""

import argparse
import json
import os
from pathlib import Path
import sys
import tempfile


def _write_output(text, path=None, *, print_output=True):
    if path:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    if print_output and sys.stdout is not None:
        print(text, end="")


def _report(data, path=None, *, print_json=True):
    text = json.dumps(data, ensure_ascii=False, indent=2)
    _write_output(text + "\n", path, print_output=print_json)


def _format_csv_export(report):
    return (f"已导出 {report['exported_frames']} 帧至 {report['output']}，"
            f"跳过 {report['skipped_invalid']} 个无效记录")


def self_check():
    """Check every registered payload and both checksums without importing Qt."""
    from .protocol import MESSAGE_SPECS, PROTOCOL_YEAR, PROTOCOL_VERSION, decode_frame, encode_frame
    checks = []
    for sequence, (cmd_id, spec) in enumerate(MESSAGE_SPECS.items()):
        payload = spec.encode_payload(spec.defaults())
        frame = encode_frame(cmd_id, payload, sequence)
        decoded_cmd, decoded_payload, decoded_seq = decode_frame(frame)
        if (decoded_cmd, decoded_payload, decoded_seq) != (cmd_id, payload, sequence):
            raise ValueError(f"0x{cmd_id:04X}编码回读不一致")
        checks.append({"cmd_id": f"0x{cmd_id:04X}", "payload_bytes": len(payload),
                       "frame_bytes": len(frame), "crc_ok": True})
    # A software-only loopback also detects omitted pySerial URL plugins in EXE.
    from .transport import SerialTransport
    transport = SerialTransport("loop://")
    try:
        transport.open()
        transport.write(frame)
        if transport._connection.read(len(frame)) != frame:
            raise ValueError("pySerial 回环数据不一致")
    finally:
        transport.close()
    return {"ok": True, "protocol_year": PROTOCOL_YEAR, "protocol_version": PROTOCOL_VERSION,
            "message_count": len(checks), "serial_loopback_ok": True, "checks": checks}


def smoke_test(scenario_path=None):
    """Start the real GUI in preview, run a scenario, and join its worker."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication
    from .gui import MainWindow
    from .protocol import PROTOCOL_YEAR, PROTOCOL_VERSION, decode_frame
    app = QApplication.instance() or QApplication(["rm_judge_sim", "-platform", "offscreen"])
    app.setQuitOnLastWindowClosed(False)
    window = MainWindow()
    errors = []
    window.worker.error.connect(errors.append)
    window.show()
    outcome = {}
    phase = "waiting"
    temporary = tempfile.TemporaryDirectory(prefix="rm_judge_gui_smoke_")
    if scenario_path:
        scene = Path(scenario_path)
    else:
        scene = Path(temporary.name) / "smoke_scenario.json"
        scene.write_text(json.dumps({
            "protocol_year": PROTOCOL_YEAR, "protocol_version": PROTOCOL_VERSION,
            "name": "桌面封装验收",
            "initial": {"0x0001": {"game_type": 4}, "0x0201": {"robot_id": 7}},
            "events": [{"at_ms": 0, "updates": {}, "emit": ["0x0303"]}, {"at_ms": 600, "updates": {"0x0303": {"target_position_x": 9.0}}, "emit": ["0x0303"]}],
        }), encoding="utf-8")

    def finish(timed_out=False):
        timer.stop()
        records = list(window._log_records)
        valid_frames = 0
        for record in records:
            try:
                decode_frame(record.frame)
                valid_frames += 1
            except ValueError as exc:
                errors.append(str(exc))
        map_records = [r for r in records if r.cmd_id == 0x0303]
        map_ok = bool(scenario_path) or (len(map_records) >= 11 and map_records[0].values["target_position_x"] == 5.0 and map_records[-1].values["target_position_x"] == 9.0)
        if not map_ok:
            errors.append("地图突发、覆盖或1Hz保持验收失败")
        preview = not window._serial_connected
        loaded = window._scenario_loaded
        window.close()
        stopped = not window.worker.isRunning()
        outcome.update({"ok": bool(records) and loaded and preview and stopped and not errors and not timed_out,
                        "protocol_year": PROTOCOL_YEAR, "protocol_version": PROTOCOL_VERSION, "scenario_loaded": loaded,
                        "preview": preview, "packet_count": len(records), "valid_frames": valid_frames,
                        "map_packets": len(map_records), "map_ok": map_ok, "worker_stopped": stopped, "errors": errors, "timed_out": timed_out})
        app.exit(0 if outcome["ok"] else 1)

    def advance():
        nonlocal phase
        if phase == "waiting" and window.worker.simulator is not None:
            window.load_scenario(scene)
            phase = "loading"
        elif phase == "loading" and window._scenario_loaded:
            window._start_scenario()
            phase = "running"
            QTimer.singleShot(2000, finish)

    timer = QTimer()
    timer.timeout.connect(advance)
    timer.start(50)
    QTimer.singleShot(5000, lambda: finish(True) if not outcome else None)
    try:
        app.exec()
    finally:
        if window.worker.isRunning():
            window.close()
        temporary.cleanup()
    return outcome


def main(argv=None):
    parser = argparse.ArgumentParser(description="巡天御风 RoboMaster 裁判协议模拟器")
    parser.add_argument("--self-check", action="store_true", help="检查全部消息编码和 CRC，不启动界面")
    parser.add_argument("--smoke-test", action="store_true", help="以预览模式执行 GUI 和场景验收")
    parser.add_argument("--scenario", help="GUI 验收使用的场景 JSON")
    parser.add_argument("--inspect", help="审计 .bin 或 .jsonl 协议抓包文件，不启动界面")
    parser.add_argument("--lint-scenario", type=Path, metavar="PATH", help="检查场景 JSON，不启动界面")
    parser.add_argument("--strict", action="store_true", help="使用 --lint-scenario 时，有警告也返回退出码 1")
    parser.add_argument("--diff-captures", type=Path, nargs=2, metavar=("PATH_A", "PATH_B"),
                        help="对比两个抓包文件的审计结果")
    parser.add_argument("--replay-stats", type=Path, metavar="PATH", help="统计抓包的命令频率、抖动和带宽")
    parser.add_argument("--top-n", type=int, default=3, metavar="INT", help="回放统计中显示的高带宽命令条数（默认 3）")
    parser.add_argument("--export-csv", type=Path, metavar="CAPTURE_PATH",
                        help="逐帧导出 .bin 或 .jsonl 抓包（默认输出同名 .csv 文件）")
    parser.add_argument("--generate-golden", type=Path, metavar="SCENARIO_PATH", help="从场景生成基准抓包")
    parser.add_argument("--protocol-doc", "--dump-protocol-md", action="store_true",
                        help="导出协议文档，不启动界面")
    parser.add_argument("--out-dir", type=Path, default=Path("golden"), metavar="DIR",
                        help="基准抓包输出目录（默认 golden）")
    parser.add_argument("--duration-ms", type=int, metavar="INT", help="基准抓包时长（毫秒）")
    parser.add_argument("--baud-rate", type=int, default=115200, metavar="INT", help="带宽统计波特率（默认 115200）")
    parser.add_argument("--csv-out", type=Path, metavar="PATH", help="指定 CSV 输出路径（适用于 --inspect、--lint-scenario、--diff-captures、--replay-stats 和 --export-csv）")
    parser.add_argument("--md-out", type=Path, metavar="PATH",
                        help="保存协议文档或抓包审计、场景检查、抓包对比、回放统计、基准抓包生成的 Markdown 报告")
    parser.add_argument("--json-out", type=Path, metavar="PATH",
                        help="将结构化 JSON 报告写入指定路径（可保留终端 Markdown 输出）")
    parser.add_argument("--json", action="store_true", help="输出 JSON 而非 Markdown 摘要")
    parser.add_argument("--report", help="保存结果文件（协议文档默认 Markdown，其他结果为 JSON）")
    arguments = parser.parse_args(sys.argv[1:] if argv is None else argv)

    def output_report(report, formatter, md_out=None):
        if arguments.json_out is not None:
            arguments.json_out.parent.mkdir(parents=True, exist_ok=True)
            arguments.json_out.write_text(
                json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
        if formatter is not None and (not arguments.json or md_out is not None):
            text = formatter(report)
            if md_out is not None:
                md_out.parent.mkdir(parents=True, exist_ok=True)
                md_out.write_text(text, encoding="utf-8")
        if arguments.json or arguments.report:
            _report(report, arguments.report, print_json=arguments.json)
        if not arguments.json:
            if formatter is None:
                print(report["error"], file=sys.stderr)
            else:
                print(text)

    if arguments.protocol_doc:
        from .protocol_docgen import build_protocol_schema, render_protocol_markdown
        try:
            if arguments.json:
                output_report(build_protocol_schema(), render_protocol_markdown, arguments.md_out)
            else:
                markdown = render_protocol_markdown()
                if arguments.json_out is not None:
                    arguments.json_out.parent.mkdir(parents=True, exist_ok=True)
                    arguments.json_out.write_text(
                        json.dumps(build_protocol_schema(), ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8",
                    )
                if arguments.md_out is not None:
                    _write_output(markdown, arguments.md_out, print_output=False)
                _write_output(markdown, arguments.report)
        except (OSError, ValueError) as exc:
            if arguments.json:
                _report({"ok": False, "error": str(exc)})
            else:
                print(str(exc), file=sys.stderr)
            return 1
        return 0
    if arguments.inspect is not None:
        from .inspector import audit_capture, format_audit_csv, format_report
        try:
            report = audit_capture(Path(arguments.inspect))
            if arguments.csv_out is not None:
                arguments.csv_out.parent.mkdir(parents=True, exist_ok=True)
                arguments.csv_out.write_text(format_audit_csv(report), encoding="utf-8")
            output_report(report, format_report, arguments.md_out)
        except (OSError, ValueError) as exc:
            if arguments.json or arguments.report:
                _report({"ok": False, "error": str(exc)})
            else:
                print(str(exc), file=sys.stderr)
            return 1
        errors = ("crc8_errors", "crc16_errors", "truncated_frames", "malformed_records",
                  "length_mismatches", "unknown_cmd_ids")
        return int(any(report[key] for key in errors))
    if (arguments.lint_scenario is not None or arguments.diff_captures is not None
            or arguments.replay_stats is not None or arguments.generate_golden is not None
            or arguments.export_csv is not None):
        md_out = arguments.md_out
        try:
            if arguments.lint_scenario is not None:
                from .scenario_lint import format_lint_csv, format_lint_report, lint_scenario
                report = lint_scenario(arguments.lint_scenario)
                formatter = format_lint_report
                if arguments.csv_out is not None:
                    arguments.csv_out.parent.mkdir(parents=True, exist_ok=True)
                    arguments.csv_out.write_text(format_lint_csv(report), encoding="utf-8")
            elif arguments.diff_captures is not None:
                from .scenario_lint import diff_captures, format_diff_csv, format_diff_report
                report = diff_captures(*arguments.diff_captures)
                formatter = format_diff_report
                if arguments.csv_out is not None:
                    arguments.csv_out.parent.mkdir(parents=True, exist_ok=True)
                    arguments.csv_out.write_text(format_diff_csv(report), encoding="utf-8")
            elif arguments.replay_stats is not None:
                if arguments.top_n < 1:
                    raise ValueError("--top-n 必须大于等于 1")
                from .replay_stats import (
                    analyze_replay_stats, format_replay_stats_csv, format_replay_stats_markdown,
                )
                report = analyze_replay_stats(arguments.replay_stats, baud_rate=arguments.baud_rate)
                formatter = lambda s: format_replay_stats_markdown(s, top_n=arguments.top_n)
                if arguments.csv_out is not None:
                    arguments.csv_out.parent.mkdir(parents=True, exist_ok=True)
                    arguments.csv_out.write_text(format_replay_stats_csv(report), encoding="utf-8")
            elif arguments.export_csv is not None:
                md_out = None
                from .pcap_export import export_capture_csv
                output = arguments.csv_out or arguments.export_csv.with_suffix(".csv")
                report = export_capture_csv(arguments.export_csv, output)
                formatter = _format_csv_export
            else:
                from .golden_gen import format_golden_report, generate_golden_capture
                report = generate_golden_capture(arguments.generate_golden, arguments.out_dir,
                                                 duration_ms=arguments.duration_ms)
                formatter = format_golden_report
        except (OSError, ValueError, OverflowError) as exc:
            report = {"ok": False, "error": str(exc)}
        try:
            output_report(report, None if "error" in report else formatter, md_out)
        except (OSError, ValueError) as exc:
            if arguments.json:
                _report({"ok": False, "error": str(exc)})
            else:
                print(str(exc), file=sys.stderr)
            return 1
        if arguments.lint_scenario is not None and arguments.strict and report.get("warnings"):
            return 1
        return int(not report.get("ok", True))
    if arguments.self_check or arguments.smoke_test:
        try:
            result = self_check() if arguments.self_check else smoke_test(arguments.scenario)
        except Exception as exc:
            result = {"ok": False, "error": str(exc)}
        _report(result, arguments.report)
        return 0 if result.get("ok") else 1
    from .gui import main as gui_main
    return gui_main([sys.argv[0]])


if __name__ == "__main__":
    raise SystemExit(main())
