"""HeartRateMonitor WebSocket 消息解析。

协议依据实际抓包（见 docs/PROTOCOL.md）：
    {"heart_rate": 0, "connected": false, "status": "disconnected"}
    {"heart_rate": <int>, "connected": true, "status": "connected"}

解析器保持宽容：遇到未知字段/未知格式不会抛异常，只标记为无效数据，
由上层以 validity 字段落库，绝不伪造心率数值。
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Optional

# 生理上合理的心率范围，超出视为无效数据
MIN_VALID_BPM = 25
MAX_VALID_BPM = 250

VALIDITY_VALID = "valid"
VALIDITY_INVALID = "invalid"          # 格式错误 / 超出范围
VALIDITY_NO_SIGNAL = "no_signal"      # 服务端明确报告未连接/无信号
VALIDITY_PARSE_ERROR = "parse_error"


@dataclass
class ParsedMessage:
    raw: str
    received_utc: float          # Unix 秒（UTC）
    heart_rate: Optional[int]    # 仅当消息中有数值型 heart_rate 时填写
    connected: Optional[bool]
    status: str
    device_timestamp_utc: Optional[float]
    validity: str
    error: Optional[str] = None

    @property
    def is_valid(self) -> bool:
        return self.validity == VALIDITY_VALID


def _extract_epoch_seconds(obj: dict) -> Optional[float]:
    """若消息自带时间戳字段则转换成 Unix 秒；否则返回 None。"""
    for key in ("timestamp", "ts", "time", "device_timestamp"):
        if key in obj and isinstance(obj[key], (int, float)):
            v = float(obj[key])
            if v > 1e12:      # 毫秒
                v /= 1000.0
            if v > 1e9:       # 至少是 2001 年之后的 Unix 秒
                return v
    return None


def parse_message(raw: str | bytes, received_utc: Optional[float] = None) -> ParsedMessage:
    """解析一条 WebSocket 文本消息，任何异常都转成 validity 标记，不向外抛出。"""
    if received_utc is None:
        received_utc = time.time()
    if isinstance(raw, (bytes, bytearray)):
        try:
            raw = bytes(raw).decode("utf-8")
        except Exception as exc:  # noqa: BLE001
            return ParsedMessage(str(raw), received_utc, None, None, "unknown",
                                 None, VALIDITY_PARSE_ERROR, f"utf-8 decode: {exc}")
    raw_text = raw.strip()
    if not raw_text:
        return ParsedMessage(raw, received_utc, None, None, "unknown",
                             None, VALIDITY_PARSE_ERROR, "empty message")
    try:
        obj = json.loads(raw_text)
    except Exception as exc:  # noqa: BLE001
        return ParsedMessage(raw_text, received_utc, None, None, "unknown",
                             None, VALIDITY_PARSE_ERROR, f"json: {exc}")
    if not isinstance(obj, dict):
        return ParsedMessage(raw_text, received_utc, None, None, "unknown",
                             None, VALIDITY_PARSE_ERROR, "json root is not object")

    ts = _extract_epoch_seconds(obj)
    status = str(obj.get("status", "unknown"))

    connected_raw = obj.get("connected")
    connected: Optional[bool] = connected_raw if isinstance(connected_raw, bool) else None

    hr_raw = obj.get("heart_rate")
    heart_rate: Optional[int] = None
    if isinstance(hr_raw, bool):
        heart_rate = None
    elif isinstance(hr_raw, (int, float)):
        if float(hr_raw).is_integer():
            heart_rate = int(hr_raw)
        else:
            heart_rate = None

    # 判定有效性
    if connected is False or status.lower() in ("disconnected", "no_signal", "offline"):
        validity = VALIDITY_NO_SIGNAL
        heart_rate = heart_rate if heart_rate not in (0, None) else None
    elif connected is True and heart_rate is not None:
        if MIN_VALID_BPM <= heart_rate <= MAX_VALID_BPM:
            validity = VALIDITY_VALID
        else:
            validity = VALIDITY_INVALID
    else:
        validity = VALIDITY_INVALID

    error = None
    if validity == VALIDITY_INVALID:
        error = "missing/invalid heart_rate or connected field"
    return ParsedMessage(raw_text, received_utc, heart_rate, connected, status,
                         ts, validity, error)


# ---------------------------------------------------------------- BLE HRS (0x2A37)
# 蓝牙 SIG Heart Rate Measurement 特征格式：
#   byte0: flags
#     bit0  心率值宽度: 0=uint8, 1=uint16 LE
#     bit1  传感器接触检测状态位（仅 bit2=1 时有效）
#     bit2  是否支持传感器接触检测
#     bit3  是否有能量消耗字段 (uint16, kJ)
#     bit4  是否有 RR 间期字段 (uint16 × N, 单位 1/1024 秒)
#   byte1..: 心率值，随后按 flags 顺序为能量消耗、RR 间期
def parse_ble_measurement(data: bytes | bytearray, received_utc: Optional[float] = None) -> ParsedMessage:
    """解析 0x2A37 通知原始字节；任何异常转成 validity 标记，不向外抛。"""
    if received_utc is None:
        received_utc = time.time()
    raw = bytes(data)

    def _fail(bpm, validity, err, meta=None):
        payload = {"proto": "ble-hrs", "hex": raw.hex(" ")}
        if meta:
            payload.update(meta)
        return ParsedMessage(json.dumps(payload, ensure_ascii=False), received_utc, bpm,
                             True, "connected", None, validity, err)

    if len(raw) < 2:
        return _fail(None, VALIDITY_PARSE_ERROR, f"ble measurement too short: {len(raw)} bytes")
    flags = raw[0]
    i = 1
    is16 = bool(flags & 0x01)
    if is16:
        if len(raw) < 3:
            return _fail(None, VALIDITY_PARSE_ERROR, "16-bit bpm truncated")
        bpm = int.from_bytes(raw[1:3], "little")
        i = 3
    else:
        bpm = raw[1]
        i = 2
    sensor_contact = bool(flags & 0x02) if (flags & 0x04) else None
    energy = None
    if flags & 0x08:
        if i + 2 > len(raw):
            return _fail(bpm, VALIDITY_PARSE_ERROR, "energy field truncated")
        energy = int.from_bytes(raw[i:i + 2], "little")
        i += 2
    rr_ms = []
    if flags & 0x10:
        while i + 2 <= len(raw):
            v = int.from_bytes(raw[i:i + 2], "little")
            rr_ms.append(round(v * 1000.0 / 1024.0, 1))
            i += 2
    valid = MIN_VALID_BPM <= bpm <= MAX_VALID_BPM
    payload = {"proto": "ble-hrs", "hex": raw.hex(" "), "flags": flags, "bpm": bpm,
               "16bit": is16, "contact": sensor_contact, "energy_kj": energy, "rr_ms": rr_ms}
    return ParsedMessage(json.dumps(payload, ensure_ascii=False), received_utc, bpm, True,
                         "connected", None, VALIDITY_VALID if valid else VALIDITY_INVALID,
                         None if valid else f"bpm out of range: {bpm}")
