# RM-XTYF-JudgeSystem

巡天御风裁判串口模拟器：Windows 桌面程序，模拟**机载裁判系统 → 电控主控板**的常规 UART 下行数据，用于电控解析、机器人状态处理和导航决策联调。

协议固定为 **RoboMaster 2026 机甲大师高校系列赛通信协议 V2.0.0（20260626）**。官方全文已取得，文件大小与官方 MD5 匹配；出处、字段、位域、频率及 V1.2 差异见 [协议核对记录](docs/protocol-v2-audit.md)。应用首版源码版本为 0.1.0，协议版本为 2.0.0。

## 直接运行 Windows 程序

打开 `dist/RM-XTYF-JudgeSystem/RM-XTYF-JudgeSystem.exe`。分发时复制整个 `RM-XTYF-JudgeSystem` 文件夹，保留 `_internal` 目录；也可解压 `dist/RM-XTYF-JudgeSystem-Windows-x64.zip` 后运行。

1. 启动默认预览，不打开串口、不发送数据。默认身份红方哨兵7、RMUL 3V3，字段为演示值。
2. 选择消息、编辑字段，点击“单次发送”查看完整帧；勾选周期消息后点击“开始周期发送”。选择兵种会过滤周期消息的接收对象；手工单次可注入指定消息测试解析。
3. “载入 JSON”打开 `scenarios/navigation_supply.json`，点击“开始场景”。暂停时周期状态和已激活的小地图重发继续；“停止”停止所有输出。场景结束后保留最终状态继续周期发送，再次开始会从初始状态重复运行。
4. “导出记录 / 字节流”保存 JSONL（时间、命令、序号、HEX、字段）或 BIN（完整串口帧依次拼接）。导出最多最近5000帧，界面显示最近1000帧。
5. 确认主控接收版本后选择 COM，点击“连接串口”，再点击发送。连接参数固定 **115200 / 8N1 / 无流控**。连接本身不发送消息。详见 [连接与联调说明](docs/connection.md)。

小地图 `0x0303` 的“单次发送”表示一次官方操作触发：立即发包、100ms间隔追加4包，最新内容持续1Hz。云台手触发至少间隔0.5s，半自动来源至少3s；点击“停止”清除保持发送。接收机器人是路由元数据，`target_robot_id` 表示**对方目标**，坐标模式该字段为0。

## 源码运行与打包

需要 Windows x64、Python 3.11或以上。PowerShell 在项目根目录执行：

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m rm_judge_sim
```

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m rm_judge_sim --self-check
powershell -ExecutionPolicy Bypass -File scripts\build.ps1
```

依赖固定PySide6 6.11.2、pySerial 3.5、PyInstaller 6.22.3。打包脚本生成目录程序并复制场景和说明，不修改驱动或自动连接硬件。

## 首版消息与预设

| 类别 | 命令 |
|---|---|
| 比赛状态、结果、血量与伤害差、场地事件、警告 | 0001 / 0002 / 0003 / 0101 / 0104 |
| 性能与电源、缓冲能量与热量、增益、伤害、射击、发弹量与金币 | 0201 / 0202 / 0204 / 0206 / 0207 / 0208 |
| 本机位置、RFID、己方地面机器人位置、哨兵姿态、小地图指令 | 0203 / 0209 / 020B / 020D / 0303 |

- [哨兵导航与补给](scenarios/navigation_supply.json)：阶段切换、位置、目标覆盖、扣血、射击、补给区进入退出、结算。
- [V2哨兵姿态](scenarios/v2_sentry_posture.json)：蓝方哨兵、强化标志及新增姿态计时。
- [步兵扣血与射击](scenarios/infantry_damage_shoot.json)：伤害/射击/判罚事件及状态配合。

初始参数和时间线均为测试演示值，不是官方兵种等级参数预设。模拟器按字段发送，不自动推导比赛倒计时、伤害、冷却或补给，变化由手工编辑及场景时间线设置。当前身份的 `0201.current_hp` 与 `0003` 己方对应血量双向同步。

## 时间线格式

“保存当前状态”生成可编辑JSON，`initial`为当前字段，`events`为空。“另存时间线”保留已载入的初始状态和事件。编辑JSON的events可添加指定毫秒的状态更新和即时消息：

```json
{
  "protocol_version": "2.0.0",
  "name": "扣血后导航",
  "initial": {"0x0201": {"robot_id": 7, "current_hp": 300, "maximum_hp": 300}},
  "events": [
    {"at_ms": 1000, "updates": {"0x0201": {"current_hp": 250}, "0x0206": {"armor_id": 1}}, "emit": ["0x0206"]},
    {"at_ms": 2000, "updates": {"0x0303": {"target_position_x": 8.0, "target_position_y": 5.0, "target_robot_id": 0}}, "emit": ["0x0303"]}
  ]
}
```

`updates`为部分字段更新；省略字段保留当前值。`emit`为即时触发列表，周期消息不需要写入。事件必须按时间升序。载入时核对版本、字段、范围、血量一致性及地图触发间隔；每一事件先验证完整候选状态，再同时应用字段。详见 [内部接口](docs/architecture.md)。

## 兼容性与验收

官方V2总览对 `0203/0303` 标注16/15字节，但详细字段表及结构体均支持**12/12字节**，本程序按详细表执行。`0207.bullet_type`官方措辞存在歧义，提供原始u8编辑，联调时确认电控定义。`0202`前8字节及其他保留字段写0。

软件测试、打包验收和硬件待测项记录在 [验收记录](docs/validation.md)。当前结论为软件发包正确；电控解析和导航行为需连接主控板确认。Windows调度允许系统级时间抖动，不能用桌面发包时间证明硬件实时性能。

## 开源参考

编码依据是官方V2全文，首版代码独立实现；下列项目用于方案比较：

- [XDU-IRobot/librm](https://github.com/XDU-IRobot/librm)：CRC、帧协议与版本化结构，公开定义主要适配V1.2。
- [Salfa-04/rm-proto](https://github.com/Salfa-04/rm-proto)：帧打包与CRC，明确适配V1.2。
- [XDU-IRobot/rm_referee_ros2](https://github.com/XDU-IRobot/rm_referee_ros2)：消息分类、mock场景组织。
- [ClearWei/RM26_Client](https://github.com/ClearWei/RM26_Client)：图形界面及场景组织，模拟部分使用MQTT/UDP。

官方PDF仅本地核对，不纳入源码与程序分发。测试固定向量及独立CRC表位于 `tests/fixtures/v2_vectors.json` 和 `tests/reference_crc.py`。
