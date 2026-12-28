# 内置蓝牙（BLE）直连协议实测记录

> 测试设备：一款支持标准 BLE 心率广播的智能手表（开发测试使用 iQOO WATCH GT 2）
> 工具：`tools/ble_probe.py`（bleak 3.1.0 / WinRT BLE 栈）；日志：`tools/ble_probe.log`
> 说明：文档中广播地址与设备名均已脱敏为占位符 `<WATCH_MAC>` / `<WATCH_NAME>`。

## 1. 与原 HeartRateMonitor 的关系

对原版 HeartRateMonitor（开源项目 ccc007ccc/HeartRateMonitor，Apache-2.0）的源码分析确认：
它使用 Python **bleak** 库，按保存的 MAC 地址直接 `BleakClient(mac)` 连接手表，找到
`0000180d-0000-1000-8000-00805f9b34fb`（Heart Rate 服务）下的
`00002a37-0000-1000-8000-00805f9b34fb`（Heart Rate Measurement）特征并 `start_notify`，
收到 `00 58` 这类字节后取心率值。没有专有协议、无需绑定配对。

GamePulse 的内置蓝牙采用同一标准流程，因此兼容任何实现标准 BLE 心率广播的手表。

## 2. 实测确认的 BLE 协议

| 项目 | 实测结果 |
|---|---|
| 广播 | 设备名 `<WATCH_NAME>`，广播 Service UUID 包含 `0x180D`，RSSI 约 -54 ~ -71 dBm；手表需在手表设置中开启**心率广播** |
| 连接 | `BleakClient("<WATCH_MAC>", timeout=8)` 首次连接约 1~4 秒成功，无需配对 / 输入 PIN |
| GATT | 包含 `0x1800` GAP、`0x1801` GATT、厂商私有服务、**`0x180D` Heart Rate** |
| 心率服务特征 | `0x2A37` Heart Rate Measurement（**notify**）；`0x2A38` Body Sensor Location（read）；`0x2A39` Heart Rate Control Point（write） |
| 电量 | 测试设备未暴露 0x180F 电池服务（客户端会尝试读取，没有则跳过） |
| 数据格式 | 标准 SIG HRS：`flags=0x00` + 1 字节心率，例如 `00 58`→88、`00 57`→87、`00 35`→53；解析器同时支持 flags bit0=16 位心率、bit1/2 接触位、bit3 能量消耗(kJ)、bit4 RR 间期(1/1024s) |
| 推送频率 | 15 帧 / 15 秒，平均间隔 **0.998s**（min 0.594s / max 1.328s），约 1Hz |
| 断开 / 重连 | 主动 `disconnect()` 约 0.11s 完成并触发回调；重连约 0.88s 成功并恢复推送 |
| 单连接限制 ⚠️ | 测试手表**同一时刻只允许一个中心设备连接**：原 HeartRateMonitor 已连接时，第二个连接虽能连上但 GATT 只有 GAP/GATT 与私有服务、**没有 0x180D**，约 1.4~2.5 秒后被手表断开。停止原程序后稍等片刻即可拿到完整 GATT |
| 省电行为 | 手表长时间未连接会自动关闭心率广播；断开后广播可能暂停 60~90 秒才重新出现；重新开启广播后 GamePulse 自动重连，无需重启软件 |
| 并发结论 | 内置蓝牙与 HeartRateMonitor 二选一：使用内置蓝牙时不要同时让 HeartRateMonitor 连接手表；自动模式会先探测 HRM 是否在服务 |

## 3. GamePulse 中的实现

- `gamepulse/core/protocol.py::parse_ble_measurement(data)`：按 SIG 规范解析 0x2A37 原始字节，
  输出统一的 `ParsedMessage`；`raw_payload` 保存
  `{"proto":"ble-hrs","hex":"00 58","flags":0,"bpm":88,"16bit":false,"contact":null,"energy_kj":null,"rr_ms":[]}`。
- `gamepulse/core/ble_client.py::BleClient`：与 WsClient 同接口的独立线程客户端（asyncio + bleak）：
  连接 → 枚举 GATT（找不到 0x180D 时报“可能被 HeartRateMonitor 占用或未开启心率广播”）→ 订阅 0x2A37 →
  断线回调触发指数退避自动重连；每 4 秒读取可读特征（0x2A38）保活；通知静默超过 12 秒判定中断并主动重连；
  `BleClient.scan()` 供设置页“扫描蓝牙设备”。
- `gamepulse/core/source_manager.py::SourceManager`：
  - `ble`：仅内置蓝牙；
  - `ws`：仅 HeartRateMonitor WebSocket（可勾选由 GamePulse 自动启动/关闭 HRM.exe）；
  - `auto`（默认）：先快速探测本机 WS：若 HRM 正在提供 `connected=true` 的心率就用 WS（避免抢连接），
    否则用内置蓝牙；蓝牙失败时仅在实测 WS 确实在服务时才回退；若当前走 WS 但 15 秒没有有效心率则自动切回蓝牙。

## 4. 验证记录

- `tools/ble_probe.py`：扫描、GATT 枚举、15 秒通知抓包（15 帧，均值 0.998s）、断开重连（0.11s / 0.88s，重连后 2.5 秒收到 2 帧）全部成功。
- 端到端（真实手表，HRM 已停止）：GamePulse 自动模式约 3.8 秒内经 BLE 连上，录得会话：
  5.5 秒有效时长、5 个有效点、平均 83.0、最高 86、1 个事件（音效时间正常回填）、2 秒恢复期 2 个点，`raw_payload` 为 `ble-hrs` 格式 ✅
- 真实应用启动：`source=ble, state=connected, watch=True, bpm=88`，F1–F5 热键注册成功 ✅
- 数据源自动 / 回退（本地模拟 WS 服务）：auto 0.1 秒判定选 WS 并收到心率 ✅；强制 BLE 不可达地址 + WS 在服务约 2.7 秒回退 WS ✅；WS 断流约 16 秒切回 BLE ✅
- 设备扫描：`BleClient.scan(6s)` 发现若干设备，正确识别目标手表 `has_hr=True` ✅
- 自动化测试：`tests/test_ble.py` 覆盖 8/16 位心率、接触位、能量消耗、RR 间期、截断/空包解析。
