# RM-XTYF-JudgeSystem

Windows裁判串口模拟器，应用版本 **0.2.0**，协议固定 **RoboMaster 2027 V1.0.0（20261029）**。模拟机载裁判系统向电控主控板发送的16类常规UART消息，用于解析、状态和导航测试。

## 运行

解压 `dist/RM-XTYF-JudgeSystem-Windows-x64.zip`，保留整个目录，运行 `RM-XTYF-JudgeSystem.exe`。源码包为 `dist/RM-XTYF-JudgeSystem-Source.zip`。

1. 启动默认预览，不打开串口、不发包。默认红方哨兵7、RMUL 3V3。
2. 选择消息编辑字段，点击单次发送；勾选周期消息后开始周期发送。
3. 载入scenarios中的JSON，开始/暂停/重置或重复运行。暂停时间线仍持续发送当前周期状态；停止按钮停止所有输出。场景结束保留最终状态继续周期发送。
4. 导出JSONL（赛季、版本、时间、字段及HEX）或BIN（原始完整帧串接）。最多导出最近5000帧。
5. 接主控时选择COM并连接，再明确点击发送。普通串口固定115200/8N1/无流控；连接本身不发包。详见[连接说明](docs/connection.md)。

地图0303触发一次会立即发包并追加4次/100ms，最新内容持续1Hz。云台手操作间隔至少0.5s，半自动至少3s。接收路由独立于对方目标机器人ID；点击停止清除保持发送。

## 2027升级

血量0003为24B；场地0101为8B；增益0204为7B；伤害0206为7B；RFID0209为6B。020B删除工程坐标，改为重装坐标及保留位。其余消息布局、CRC和频率保持。0203/0303总览和详表均为12B；弹丸类型明确1=17mm、2=42mm。

R/B前哨是开局位置，不随阵营切换。当前HP仅与己方1/3/4/7对应槽同步。命中事件序号为独立u16，手工或时间线显式设置，连续新命中应递增，与帧seq无关。不自动计算扣血、冷却和倒计时。

## 场景

- `navigation_supply.json`：阶段、位置、地图覆盖、伤害、射击、补给bit0、结算。
- `infantry_damage_shoot.json`：命中序号/坐标、血量、射击、判罚、补给。
- `sentry_posture.json`：蓝方哨兵姿态、强化标志、计时和目标切换。

全部为演示值，不代表官方等级参数。“保存当前状态”生成初始状态JSON；“另存时间线”保留已加载的初始状态与事件。时间线采用部分字段updates和显式emit：

```json
{
  "protocol_year": 2027,
  "protocol_version": "1.0.0",
  "name": "命中测试",
  "initial": {"0x0201": {"robot_id": 7}},
  "events": [
    {"at_ms": 1000, "updates": {"0x0206": {"hit_sequence": 1, "hit_position_x": 20, "hit_position_y": 30}}, "emit": ["0x0206"]}
  ]
}
```

年份和版本均必填，旧2026场景明确拒绝，不自动迁移。旧RFID bit19在2027已不是补给区，不能只改版本字符串。

## 桌面界面快捷键与分析功能

| 快捷键 | 操作 |
| --- | --- |
| `Ctrl+O` | 打开“载入 JSON”对话框，选择场景文件 |
| `Ctrl+R` | 重载场景，重新读取当前场景文件 |
| `Ctrl+E` | 打开“导出记录 / 字节流”对话框，导出 JSONL 或 BIN |
| `Ctrl+K` | 清空日志 |
| `Ctrl+D` | 协议速查 |
| `Ctrl+Shift+D` | 同“复制协议 (MD)”，将协议 Markdown 复制到剪贴板 |
| `Ctrl+Shift+J` | 同“复制协议 (JSON)”，复制协议 JSON 到剪贴板 |
| `Ctrl+Shift+L` | 校验场景 |
| `Ctrl+L` | 聚焦抓包筛选框并全选其中的文本 |
| `Ctrl+Shift+C` | 同“复制筛选”，复制所有可见帧的完整 HEX，每帧一行。若只需选中的可见帧，点击“复制选中帧”即可按表格顺序复制 |
| `Space` | 控制场景播放，开始、暂停或继续 |
| `Esc` | 抓包筛选框获得焦点时，清空筛选内容 |
| `F1` | 打开“快捷键说明”对话框 |

- 在“场景脚本”下拉框中选择预设，点击“载入预设”即可载入。预设来自工作目录（打包版为可执行文件所在目录）下的 `scenarios/*.json`。
- 运行前点击“校验场景”检查场景文件。修改文件后，点击“重载场景”读取最新内容。
- 点击“协议速查”查看协议说明，点击“导出协议文档”保存到文件。
- 勾选“自动滚动”可跟随最新记录，查看历史记录时可取消勾选。
- 实时数据包区显示当前包速率（`pkt/s`），双击数据包行可打开帧详情弹窗，支持`复制详情`和`复制 HEX`。
- 用过滤栏筛选报文，点击“导出筛选 CSV”保存当前表格中可见的帧（最多 1000 帧）。文件包含时间、命令、序号、字节数和完整帧 HEX，采用带 BOM 的 UTF-8 编码，方便用 Excel 打开。
- 点击“抓包体检”检查抓包文件，点击“保存报告 (.md)”将分析结果保存为 Markdown 文件。在报告窗口中点击“复制报告”即可将完整报告复制到剪贴板。
- 点击“回放统计”查看命令频率、抖动和带宽，点击“复制统计 CSV”或“保存统计 CSV”导出统计结果。要保存逐帧数据和完整帧的 HEX，点击“导出分析 CSV”。
- 点击“生成金标”选择场景，程序会在后台异步生成 5000 ms 的基准抓包（BIN、JSONL）及清单。
- 点击“对比抓包”比较两份抓包的审计结果。

## 命令行辅助工具

在项目根目录运行以下命令。抓包文件支持 `.jsonl` 和 `.bin`，请将示例文件名换成实际路径。

| 参数 | 用途 |
| --- | --- |
| `--inspect INSPECT` | 审计抓包文件，JSONL 中有有效时间戳时显示抓包时长（秒）。可用 `--csv-out PATH` 导出审计结果 |
| `--lint-scenario PATH [--strict]` | 检查场景 JSON。默认仅有警告时退出码为 `0`，加 `--strict` 后有警告也会在输出报告后以 `1` 退出。可用 `--csv-out PATH` 导出检查结果 |
| `--diff-captures PATH_A PATH_B` | 用 Markdown 表格列出非零指标差值（B − A），汇总错误数变化。两份抓包均有时长时显示时长差（秒）。可用 `--csv-out PATH` 导出对比结果 |
| `--replay-stats PATH` | 统计命令频率、抖动和带宽 |
| `--top-n <N>` | 限制回放统计 Markdown 排行榜显示的条目数（N ≥ 1） |
| `--export-csv CAPTURE_PATH` | 逐帧导出抓包，默认在原文件旁生成同名 `.csv` |
| `--generate-golden SCENARIO_PATH` | 从场景生成基准抓包，默认输出到 `golden` 目录。文本报告按命令 ID 汇总帧数，时长大于 0 时显示 BIN 平均字节率（bytes/s） |
| `--protocol-doc`（别名 `--dump-protocol-md`） | 导出 Markdown 协议文档，加 `--json` 可导出 JSON 协议结构 |
| `--md-out PATH` | 保存 Markdown 协议文档或抓包审计、场景检查、抓包对比、回放统计、基准抓包生成的 Markdown 报告 |
| `--json-out <path>` | 保存结构化 JSON 报告，终端默认仍输出 Markdown，可与 `--md-out` 同用 |
| `--csv-out PATH` | 指定 CSV 输出路径（适用于 `--inspect`、`--lint-scenario`、`--diff-captures`、`--replay-stats` 和 `--export-csv`） |
| `--json` | 在终端以 JSON 格式输出摘要 |
| `--report REPORT` | 保存结果文件，协议文档默认为 Markdown，其他结果为 JSON |

```powershell
# 审计抓包并保存 Markdown 报告
python -m rm_judge_sim --inspect capture.bin --md-out audit.md
# 严格校验场景，输出 JSON 并保存 Markdown 报告
python -m rm_judge_sim --lint-scenario scenarios/navigation_supply.json --strict --json --md-out lint.md
# 对比两份抓包的审计结果
python -m rm_judge_sim --diff-captures before.bin after.bin
# 统计命令频率、抖动和带宽，并保存统计表
python -m rm_judge_sim --replay-stats capture.jsonl --baud-rate 115200 --csv-out stats.csv
# 生成 5 秒的基准抓包
python -m rm_judge_sim --generate-golden scenarios/navigation_supply.json --out-dir golden --duration-ms 5000
# 导出 Markdown 协议文档
python -m rm_judge_sim --protocol-doc --md-out protocol.md
# 逐帧导出分析 CSV，每行包含完整帧的 HEX
python -m rm_judge_sim --export-csv capture.bin --csv-out frames.csv
```

`--replay-stats` 默认按 115200 波特率计算带宽，省略 `--csv-out` 时不生成统计 CSV。
Markdown 报告列出带宽占比最高的三条命令及其平均频率（如有），并在总线利用率可计算时标注等级（`normal`、`elevated` 或 `high`）。

## 开发与打包

Python 3.11+，Windows x64；依赖版本保持PySide6 6.11.2、pySerial3.5、PyInstaller6.22.3。

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m rm_judge_sim
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
powershell -ExecutionPolicy Bypass -File scripts\build.ps1
.\.venv\Scripts\python.exe scripts\package.py
```

自检：`--self-check --report result.json`；离屏GUI验收：`--smoke-test --report gui.json`，默认短场景在0ms触发地图、600ms替换，验证重复发送和关闭线程。可用`--scenario`指定预设。

[协议核对记录](docs/protocol-2027-audit.md) · [接口说明](docs/architecture.md) · [软件验收](docs/validation.md)。历史2026记录位于docs/history/2026，仅供追溯。当前验收只证明软件发包正确，电控解析与导航仍需主控板联调。

参考项目：[librm](https://github.com/XDU-IRobot/librm)、[rm-proto](https://github.com/Salfa-04/rm-proto)、[rm_referee_ros2](https://github.com/XDU-IRobot/rm_referee_ros2)、[RM26_Client](https://github.com/ClearWei/RM26_Client)。2027字段以用户提供的官方全文为准，PDF不再分发。
