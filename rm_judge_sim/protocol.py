"""RoboMaster 2026 V2.0.0 (20260626), ordinary referee UART downlink.

Explicit little-endian packed layouts follow the detailed official tables.
See docs/protocol-v2-audit.md for page references and overview conflicts.
"""

from collections.abc import Mapping
import struct

from .schema import FieldSpec, MessageSpec, Number

PROTOCOL_VERSION = "2.0.0"
SERIAL_BAUDRATE = 115200


def crc8(data: bytes) -> int:
    crc = 0xFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ (0x8C if crc & 1 else 0)
    return crc


def crc16(data: bytes) -> int:
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ (0x8408 if crc & 1 else 0)
    return crc


def encode_frame(cmd_id: int, payload: bytes, seq: int) -> bytes:
    if not isinstance(cmd_id, int) or not 0 <= cmd_id <= 0xFFFF:
        raise ValueError("命令码必须为 uint16")
    if not isinstance(seq, int) or not 0 <= seq <= 255:
        raise ValueError("帧序号必须为 uint8")
    if not isinstance(payload, bytes) or len(payload) > 0xFFFF:
        raise ValueError("数据必须为不超过65535字节的 bytes")
    header = struct.pack("<BHB", 0xA5, len(payload), seq)
    frame = header + bytes([crc8(header)]) + struct.pack("<H", cmd_id) + payload
    return frame + struct.pack("<H", crc16(frame))


def decode_frame(frame: bytes) -> tuple[int, bytes, int]:
    """Validate a complete exported frame (not a streaming UART receiver)."""
    if len(frame) < 9 or frame[0] != 0xA5:
        raise ValueError("帧头或长度错误")
    length = struct.unpack_from("<H", frame, 1)[0]
    if len(frame) != length + 9:
        raise ValueError("data_length 与完整帧长度不符")
    if crc8(frame[:4]) != frame[4]:
        raise ValueError("CRC8 错误")
    if crc16(frame[:-2]) != struct.unpack_from("<H", frame, len(frame) - 2)[0]:
        raise ValueError("CRC16 错误")
    return struct.unpack_from("<H", frame, 5)[0], frame[7:-2], frame[3]


def integer(name, label, default=0, maximum=65535, minimum=0, unit="", choices=()):
    return FieldSpec(name, label, "int", default, minimum, maximum, unit, choices)


def floating(name, label, default=0.0, minimum=-1000000.0, maximum=1000000.0, unit="m"):
    return FieldSpec(name, label, "float", default, minimum, maximum, unit)


def flag(name, label, default=0):
    return integer(name, label, default, 1, choices=((0, "否 / 0"), (1, "是 / 1")))


def packed(fmt, *keys):
    return lambda values: struct.pack("<" + fmt, *(values[key] for key in keys))


def bits(values: Mapping[str, Number], *layout: tuple[str, int]) -> int:
    return sum(int(values[name]) << offset for name, offset in layout)


def game_status(v):
    return struct.pack("<BHQ", int(v["game_type"]) | (int(v["game_progress"]) << 4),
                       v["stage_remain_time"], v["sync_timestamp"])


EVENT_BITS = (("supply_zone", 0), ("rmul_supply_zone", 2), ("small_energy", 3),
              ("big_energy", 5), ("central_highland", 7), ("trapezoid_highland", 9),
              ("last_dart_hit_time", 11), ("last_dart_hit_target", 20),
              ("center_point", 23), ("fortress", 25), ("outpost_point", 27), ("base_point", 29))


def robot_status(v):
    output = bits(v, ("power_gimbal", 0), ("power_chassis", 1), ("power_shooter", 2))
    return struct.pack("<BBHHHHHfB", *(v[k] for k in (
        "robot_id", "robot_level", "current_hp", "maximum_hp", "shooter_barrel_cooling_value",
        "shooter_barrel_heat_limit", "chassis_power_limit", "bullet_speed_limit")), output)


SENTRY_BITS = (("projectile_exchanged", 0), ("remote_projectile_exchange_count", 11),
               ("remote_hp_exchange_count", 15), ("free_revive_available", 19),
               ("instant_revive_available", 20), ("instant_revive_cost", 21))
SENTRY_BITS_2 = (("out_of_combat", 0), ("team_projectile_remaining", 1), ("posture", 12),
                 ("energy_available", 14), ("enhanced", 15))
SENTRY_BITS_3 = (("attack_time", 0), ("defence_time", 8), ("movement_time", 16),
                 ("enhanced_attack_time", 32), ("enhanced_defence_time", 40),
                 ("enhanced_movement_time", 48))


def sentry_status(v):
    return struct.pack("<IHQ", bits(v, *SENTRY_BITS), bits(v, *SENTRY_BITS_2), bits(v, *SENTRY_BITS_3))


def map_command(v):
    if v["target_robot_id"] and (v["target_position_x"] or v["target_position_y"]):
        raise ValueError("目标机器人模式要求 x/y 为0；坐标模式要求目标机器人ID为0")
    return packed("ffBBH", "target_position_x", "target_position_y", "cmd_keyboard",
                  "target_robot_id", "cmd_source")(v)


def spec(cmd_id, name, fields, length, rate, encoder, recipient="all", description=""):
    return MessageSpec(cmd_id, name, tuple(fields), length, rate, encoder, recipient, description)


MESSAGE_SPECS = {s.cmd_id: s for s in (
    spec(0x0001, "比赛状态", [
        integer("game_type", "比赛类型", 4, 5, 1, choices=((1, "RMUC"), (2, "高校单项赛"),
            (3, "ICRA AI挑战赛"), (4, "RMUL 3V3"), (5, "RMUL 步兵"))),
        integer("game_progress", "比赛阶段", 0, 5, choices=tuple(enumerate(
            ("未开始", "准备", "15秒自检", "5秒倒计时", "比赛中", "结算")))),
        integer("stage_remain_time", "阶段剩余时间", 420, unit="s"),
        integer("sync_timestamp", "同步 UNIX 时间戳（原始值）", 0, (1 << 64) - 1),
    ], 11, 1, game_status, description="阶段计时按字段值发送；倒计时变化由场景逐步设置。未接NTP时同步时间戳可填0。"),
    spec(0x0002, "比赛结果", [integer("winner", "胜方", 0, 2,
        choices=((0, "平局"), (1, "红方"), (2, "蓝方")))], 1, None, packed("B", "winner"),
        description="比赛结束事件，点击发送或由场景 emit 触发。"),
    spec(0x0003, "血量与伤害差", [
        integer("ally_1_robot_hp", "己方英雄 HP", 300),
        integer("ally_2_robot_hp", "己方工程 HP", 300),
        integer("ally_3_robot_hp", "己方步兵3 HP", 300),
        integer("ally_4_robot_hp", "己方步兵4 HP", 300),
        integer("damage_difference", "己方减对方总伤害", 0, 32767, -32768),
        integer("ally_7_robot_hp", "己方哨兵 HP", 300),
        integer("ally_outpost_hp", "己方前哨站 HP", 1500),
        integer("ally_base_hp", "己方基地 HP", 5000),
        integer("enemy_outpost_hp", "对方前哨站 HP", 1500),
        integer("enemy_base_hp", "对方基地 HP", 5000),
    ], 20, 3, packed("HHHHhHHHHH", "ally_1_robot_hp", "ally_2_robot_hp", "ally_3_robot_hp",
        "ally_4_robot_hp", "damage_difference", "ally_7_robot_hp", "ally_outpost_hp", "ally_base_hp",
        "enemy_outpost_hp", "enemy_base_hp"), description="V2为20字节；不含对方各机器人血量。当前身份对应HP与0x0201双向同步。"),
    spec(0x0101, "场地事件", [
        flag("supply_zone", "己方补给区占领"), flag("rmul_supply_zone", "RMUL补给区占领"),
        integer("small_energy", "小能量机关", 0, 2), integer("big_energy", "大能量机关", 0, 2),
        integer("central_highland", "中央高地占领", 0, 2),
        integer("trapezoid_highland", "梯形高地占领（原始两位）", 0, 3),
        integer("last_dart_hit_time", "对方飞镖命中时间", 0, 420, unit="s"),
        integer("last_dart_hit_target", "对方飞镖命中目标", 0, 5),
        integer("center_point", "RMUL中心点", 0, 3), integer("fortress", "堡垒占领", 0, 3),
        integer("outpost_point", "前哨增益点", 0, 2), flag("base_point", "基地增益点占领"),
    ], 4, 1, lambda v: struct.pack("<I", bits(v, *EVENT_BITS)),
        description="能量机关0未激活/1已激活/2激活中；占领0无/1己方/2对方/3双方（允许时）。保留bit1、30、31为0。"),
    spec(0x0104, "裁判警告", [integer("level", "警告等级", 1, 4, 1,
        choices=((1, "双方黄牌"), (2, "黄牌"), (3, "红牌"), (4, "判负"))),
        integer("offending_robot_id", "违规机器人ID", 0, 255), integer("count", "同等级违规次数", 0, 255),
    ], 3, 1, packed("BBB", "level", "offending_robot_id", "count"),
        description="初始count=0；判罚时单次触发，其余按1Hz发送。判负/双方黄牌时违规机器人ID填0。"),
    spec(0x0201, "机器人性能与电源", [
        integer("robot_id", "机器人ID", 7, 255, 1), integer("robot_level", "机器人等级", 1, 255),
        integer("current_hp", "当前 HP", 300), integer("maximum_hp", "HP 上限", 300),
        integer("shooter_barrel_cooling_value", "每秒枪管冷却", 40),
        integer("shooter_barrel_heat_limit", "枪管热量上限", 200),
        integer("chassis_power_limit", "底盘功率上限", 60, unit="W"),
        floating("bullet_speed_limit", "弹丸初速度上限", 30.0, 0, 500, "m/s"),
        flag("power_gimbal", "云台24V输出", 1), flag("power_chassis", "底盘24V输出", 1),
        flag("power_shooter", "发射机构24V输出", 1),
    ], 17, 10, robot_status, description="V2为17字节；初速度上限为float，输出位于偏移16。当前HP不能超过上限。"),
    spec(0x0202, "缓冲能量与热量", [integer("buffer_energy", "缓冲能量", 60, unit="J"),
        integer("shooter_17mm_barrel_heat", "17mm枪管热量"),
        integer("shooter_42mm_barrel_heat", "42mm枪管热量")], 14, 10,
        lambda v: struct.pack("<HHfHHH", 0, 0, 0.0, v["buffer_energy"],
                             v["shooter_17mm_barrel_heat"], v["shooter_42mm_barrel_heat"]),
        description="前8字节官方已保留，固定为0；此包不提供实时底盘电压、电流或功率。"),
    spec(0x0203, "本机位置与朝向", [floating("x", "X"), floating("y", "Y"),
        floating("angle", "朝向", 0, unit="°")], 12, 1, packed("fff", "x", "y", "angle"),
        description="按官方详细字段表发送12字节（总览误列16）。朝向以测速模块正北为0°，不含z。"),
    spec(0x0204, "增益与能量反馈", [
        integer("recovery_buff", "回血增益", 0, 255, unit="%"),
        integer("cooling_buff", "额外冷却值"), integer("defence_buff", "防御增益", 0, 255, unit="%"),
        integer("vulnerability_buff", "负防御幅度", 0, 255, unit="%"),
        integer("attack_buff", "攻击增益", 0, 65535, unit="%"),
        integer("remaining_energy", "能量阈值掩码（0～127）", 126, 127),
    ], 8, 3, packed("BHBBHB", "recovery_buff", "cooling_buff", "defence_buff",
        "vulnerability_buff", "attack_buff", "remaining_energy"),
        description="能量bit0～6：≥125/100/50/30/15/5/1%时各位置1；100%例0x7E=126，bit7保留。"),
    spec(0x0206, "伤害事件", [integer("armor_id", "装甲/测速模块ID", 0, 15),
        integer("hp_deduction_reason", "扣血原因", 0, 5,
            choices=((0, "弹丸"), (1, "模块离线"), (5, "撞击")))], 1, None,
        lambda v: bytes([int(v["armor_id"]) | (int(v["hp_deduction_reason"]) << 4)]),
        description="本地伤害判定事件；此包不直接更新HP，需同时调整血量状态。"),
    spec(0x0207, "射击事件", [integer("bullet_type", "弹丸类型（原始u8）", 1, 255),
        integer("shooter_number", "发射机构ID", 1, 3, 1, choices=((1, "17mm / 1"), (3, "42mm / 3"))),
        integer("launching_frequency", "发射频率", 10, 255, unit="Hz"),
        floating("initial_speed", "弹丸初速度", 28.0, 0, 500, "m/s"),
    ], 7, None, packed("BBBf", "bullet_type", "shooter_number", "launching_frequency", "initial_speed"),
        description="弹丸发射后触发；官方bullet_type措辞存在歧义，保留原始u8，联调确认。"),
    spec(0x0208, "发弹量与金币", [integer("projectile_allowance_17mm", "本机17mm发弹量", 200),
        integer("projectile_allowance_42mm", "本机42mm发弹量"),
        integer("remaining_gold_coin", "剩余金币", 500),
        integer("projectile_allowance_fortress", "堡垒17mm储备")], 8, 10,
        packed("HHHH", "projectile_allowance_17mm", "projectile_allowance_42mm",
               "remaining_gold_coin", "projectile_allowance_fortress"), "armed",
        "下发给英雄、步兵、哨兵、空中机器人；4个u16，共8字节。"),
    spec(0x0209, "RFID 区域状态", [integer("rfid_status", "RFID区域掩码（u32，可填0x…）", 0, 0xFFFFFFFF),
        integer("rfid_status_2", "RFID隧道掩码（bits0～5）", 0, 63)], 5, 3,
        packed("IB", "rfid_status", "rfid_status_2"), "rfid",
        "仅装有RFID的机器人。补给区bit19=0x80000；RMUL中心bit23；全部位置位定义见协议核对记录。赛外置0。"),
    spec(0x020B, "己方地面机器人位置", [floating("hero_x", "英雄 X"), floating("hero_y", "英雄 Y"),
        floating("engineer_x", "工程 X"), floating("engineer_y", "工程 Y"),
        floating("standard_3_x", "步兵3 X"), floating("standard_3_y", "步兵3 Y"),
        floating("standard_4_x", "步兵4 X"), floating("standard_4_y", "步兵4 Y")], 40, 1,
        lambda v: struct.pack("<10f", *(v[k] for k in ("hero_x", "hero_y", "engineer_x", "engineer_y",
            "standard_3_x", "standard_3_y", "standard_4_x", "standard_4_y")), 0.0, 0.0), "sentry",
        "正常仅哨兵接收。红方补给站围挡交点为原点，X朝蓝方；选择蓝方不自动镜像。末尾2个float保留为0。"),
    spec(0x020D, "哨兵状态与姿态", [
        integer("projectile_exchanged", "非远程累计兑换发弹量", 0, 2047),
        integer("remote_projectile_exchange_count", "远程发弹量兑换次数", 0, 15),
        integer("remote_hp_exchange_count", "远程HP兑换次数", 0, 15),
        flag("free_revive_available", "可免费复活"), flag("instant_revive_available", "可兑换立即复活"),
        integer("instant_revive_cost", "立即复活金币需求", 0, 1023), flag("out_of_combat", "脱战"),
        integer("team_projectile_remaining", "队伍17mm剩余兑换量", 0, 2047),
        integer("posture", "基础姿态", 1, 3, 1, choices=((1, "进攻"), (2, "防御"), (3, "移动"))),
        flag("energy_available", "能量机关可激活"), flag("enhanced", "强化姿态"),
        integer("attack_time", "进攻姿态弱化前剩余", 0, 255, unit="s"),
        integer("defence_time", "防御姿态弱化前剩余", 0, 255, unit="s"),
        integer("movement_time", "移动姿态弱化前剩余", 0, 255, unit="s"),
        integer("enhanced_attack_time", "强化进攻剩余", 0, 255, unit="s"),
        integer("enhanced_defence_time", "强化防御剩余", 0, 255, unit="s"),
        integer("enhanced_movement_time", "强化移动剩余", 0, 255, unit="s"),
    ], 14, 1, sentry_status, "sentry", "正常仅哨兵接收。V2新增8字节姿态计时；强化通过bit15标记，基础姿态仍1/2/3。"),
    spec(0x0303, "小地图目标指令", [floating("target_position_x", "目标 X", 5.0),
        floating("target_position_y", "目标 Y", 5.0), integer("cmd_keyboard", "按键（原始u8）", 0, 255),
        integer("target_robot_id", "对方目标机器人ID（坐标模式=0）", 0, 255),
        integer("cmd_source", "信息来源ID（原始u16）", 257)], 12, None, map_command,
        description="默认发送给当前本机视角。坐标模式目标ID=0；敌方机器人模式x/y=0。每次触发5包/100ms，最新指令持续1Hz。"),
)}
