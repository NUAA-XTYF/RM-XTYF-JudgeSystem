# 内部接口与场景语义

```text
GUI ─命令队列─→ SimulatorWorker (QThread)
                         │
JSON Scenario ─────────→ Simulator.values
                         │
MessageSpec.encode_payload → encode_frame → bytes
                         │
                 MemoryTransport / SerialTransport
                         │
              PacketRecord → 界面 / JSONL / BIN
```

`protocol.py`唯一维护2027 V1.0.0字段、位布局、详细表长度和官方频率；`schema.py`做数值校验；编码器输出bytes，不依赖串口。帧为 `A5 + data_length(u16) + seq(u8) + CRC8 + cmd_id(u16) + payload + CRC16(u16)`，小端，整帧长度payload+9。

`Simulator`提供身份/字段设置、单次/周期发送、tick、场景控制、snapshot及export_records。默认MemoryTransport。GUI通过FIFO队列修改状态，后台线程统一拥有模拟器，串口写入不阻塞界面。

周期采用单调时钟，跳过错过的时隙，不积压补发。默认频率从官方注册表取得，事件包只通过单次操作或场景emit触发。桌面线程及OS调度会引入抖动。序号全局递增并以uint8回绕；失败帧不记录、不递增。

场景initial部分字段以当前状态为基线，load时保存完整初始状态；每个event在基线按顺序提前验证。at_ms为场景累计运行时间；暂停冻结时间，周期状态与地图保持发送继续。reset恢复保存的初始状态、清空地图保持；再次start从0运行。最后事件后保留最终状态，周期继续。停止所有发送时同时暂停时间线。

`0201.current_hp`与当前角色对应的 `0003.ally_*_robot_hp`双向同步。原子事件给出冲突血量或超过maximum_hp会被拒绝。加载失败保留既有状态；身份切换清掉旧接收视角的地图保持。

`0303`调用 `trigger_map(receiver_robot_id=None, source_mode=None)`：默认接收端当前本机，receiver为路由元数据，其他接收端不会替换本机目标。来源gimbal/semiautomatic触发间隔分别0.5/3s。首包和额外4包100ms突发计时，与持续1Hz计时独立；新触发替换待发内容，1Hz计时不重置。停止、reset、身份切换清除保持。

SerialTransport显式open，pySerial默认8N1且关闭流控，写超时0.2s。短写继续直到整帧，无进展或异常关闭端口。Simulator停止发送和场景，无自动重连；GUI需要显式重新连接或返回预览。不解析主控上行、不等待ACK、不添加官方未规定的重发。

PacketRecord保存成功发送时刻（相对启动的单调秒）、命令、序号、完整bytes及字段快照。记录环最多5000。JSONL存protocol_year、protocol_version及hex等元数据；BIN串接整帧，无额外封装。导出/清空与发送通过同一后台队列执行。

场景必须同时匹配 protocol_year=2027 与 protocol_version="1.0.0"，缺年份或旧2026场景均拒绝。命中序号由界面/场景显式设置，与帧seq独立。HP同步仅1/3/4/7；R/B前哨不随身份交换。

## Window #4 的 GUI 与 CLI 入口

- `protocol_docgen.py` 生成协议速查文档。CLI 使用 `--protocol-doc` 生成文档，用 `--md-out` 指定 Markdown 输出文件。GUI 通过「协议速查」（`Ctrl+D`）查看。
- `scenario_lint.py` 校验场景。CLI 使用 `--lint-scenario` 指定场景文件，加上 `--strict` 启用严格模式。GUI 通过「校验场景」（`Ctrl+Shift+L`）执行校验。
- GUI 支持将回放统计导出为 CSV，并提供「打开目录」入口。
- 在日志视图中可开启或关闭自动滚动，按 `Ctrl+K` 清空日志。

## Window #5 的 CLI 报告与 GUI 快捷操作

- `inspector.py`（`--inspect`）在 `time_span` 中记录首帧时间 `first_s`、末帧时间 `last_s` 和采集时长 `duration_s`（单位均为秒），并在 `Capture duration` 行显示时长。
- `scenario_lint.py`（`--diff-captures`）用 `duration_delta_s` 表示两次采集的时长差（B − A，秒）。Markdown 差值表的表头为 `| metric | delta (B − A) |`，`Error delta` 汇总错误数变化。
- `replay_stats.py`（`--replay-stats`）在 `**Top bandwidth commands**` 下列出带宽占用最高的三条命令，并将总线利用率分为 `normal`、`elevated`、`high` 三级。
- `golden_gen.py`（`--generate-golden`）用 `_GoldenReport(dict)` 在内存中保留打印摘要所需的统计信息，序列化后的清单结构保持不变。CLI 输出 `Commands — ...` 命令摘要和平均速率 `avg_rate_bps`（`bytes/s`）。
- `gui.py` 中的「复制协议 (MD)」按钮和 `Ctrl+Shift+D` 均调用 `_copy_protocol_doc`，将 Markdown 格式的协议文档复制到剪贴板。
- `Ctrl+Shift+J` 执行「复制协议 JSON」，将 JSON 格式的协议文档复制到剪贴板。
- 报告对话框提供「复制报告」按钮。有统计 CSV 时，还会在「保存统计 CSV」旁显示「复制统计 CSV」按钮。

## Window #6 迭代摘要

- `gui.py` 在顶部新增「复制协议 (JSON)」按钮（`copyProtocolJsonButton`），复用 `_copy_protocol_json`。双击帧时，`_show_report_dialog(..., frame_hex=frame)` 显示帧详情，提供「复制详情」和「复制 HEX」按钮。HEX 为空时禁用「复制 HEX」。
- `replay_stats.py` 的 `format_replay_stats_markdown` 新增关键字参数 `top_n`（默认 `3`，最小 `1`），用于指定列出多少条带宽占用最高的命令。摘要行统一使用粗体。`__main__.py` 新增 CLI 选项 `--top-n INT`，值小于 `1` 时返回错误码 `1`。
- `__main__.py` 新增 `--json-out PATH`，支持 `--inspect`、`--lint-scenario`、`--diff-captures`、`--replay-stats`、`--generate-golden` 和 `--protocol-doc`。写入 JSON 文件时，可同时在终端显示 Markdown 并用 `--md-out` 保存 Markdown 文件。
- `--diff-captures --csv-out PATH` 通过 `format_diff_csv` 导出抓包对比结果。
- `--lint-scenario --csv-out PATH` 通过 `format_lint_csv` 导出场景检查结果。
- `--inspect --csv-out PATH` 通过 `format_audit_csv` 导出抓包审计结果。
- `gui.py` 新增「复制选中帧」按钮，快捷键对话框同步更新。
- `packet_table` 新增右键菜单，使用 `QPersistentModelIndex` 跟踪右键点击的帧。
