# HeartRateMonitor WebSocket 协议验证记录

> 目标：`ws://127.0.0.1:8001`（HeartRateMonitor 桌面端内置 WebSocket 服务）

## 1. 前置配置

HeartRateMonitor 目录下的 `config.json` 中：

```json
"websocket_server": { "enabled": false, "port": "8001" }
```

该项默认处于**关闭**状态（端口 8001 未监听）。将其改为 `"enabled": true` 并重启 HeartRateMonitor 后，8001 端口正常监听。
`config_webhook.json` 与心率采集无关。

## 2. 已实测确认的协议事实

使用 `tools/probe_ws.ps1` 与项目内 `WsClient` 实际连接抓包：

| 项目 | 实测结果 |
|---|---|
| 传输层 | WebSocket，地址 `ws://127.0.0.1:8001`，无需鉴权、无需客户端发送任何订阅消息 |
| 帧类型 | 文本帧（UTF-8 JSON 对象） |
| 建立连接后的首条消息 | 服务器**立即主动推送**当前状态：`{"heart_rate": 0, "connected": false, "status": "disconnected"}` |
| 字段含义 | `heart_rate` 数值（未连接时为 0）；`connected` 布尔；`status` 字符串（`connected` / `disconnected`） |
| 消息时间戳 | 消息**不包含**时间戳字段 → 由 GamePulse 在接收瞬间记录 UTC 时间与单调节点 |
| 手表未连接时 | 仅收到上述首帧，之后无其他推送 |
| 连接关闭 | 客户端主动断开正常；服务端重启后客户端可自动重连（由 GamePulse 侧重连逻辑保证） |

## 3. 手表在线时的实测

手表开启心率广播并由 HeartRateMonitor 连接后，使用 `gamepulse.core.ws_client.WsClient` 连接 8001 抓取 8 秒：

| 项目 | 实测结果 |
|---|---|
| 在线消息格式 | 文本 JSON：`{"heart_rate": 80, "connected": true, "status": "connected"}`，无额外字段（无时间戳、无电量） |
| 推送频率 | 8 秒内收到 9 条，间隔约 **1.02～1.03 秒**（约 1Hz）；连接建立后约 0.2 秒收到首条 |
| 数值变化 | 随 BLE 通知约 1 秒更新一次（例如 80→80→78→78→77→77→76→76→76） |
| 断开行为 | 断开手表 / HRM 后广播 `{"heart_rate": 0, "connected": false, "status": "disconnected"}` |

## 4. 解析与有效性规则（已实现）

- `connected == true` 且 `25 <= heart_rate <= 250` → `validity=valid`（仅此类参与心率统计）。
- `connected == false` 或 `status in (disconnected, no_signal, offline)` → `validity=no_signal`，`bpm` 置空。
- 其它（缺字段、非数值、超出生理范围）→ `validity=invalid`，保留原始 `raw_payload`。
- 非法 JSON / 空消息 / 非对象 → `validity=parse_error`，不抛出异常。
- 每条消息原样保存 `raw_payload`（截断 4000 字符）、UTC 时间、本地时间、会话内单调相对时间 `elapsed_ms`。

## 5. 断线重连（GamePulse 侧）

- WebSocket 接收在独立线程（asyncio），断线后按 1s→2s→…→10s 指数退避自动重连（可在设置中调整）。
- 每次状态变化（connecting / connected / reconnecting / disconnected）写入 `connection_log` 表。
- 重连期间不产生任何伪造数据；恢复后首个有效点与上一个有效点间隔超过阈值（默认 3000ms）时，
  自动在 `data_gaps` 表记录缺口区间，并在复盘曲线中显示为灰色断口（曲线断开，不连线、不平滑）。
- 自动模式下若 WebSocket 已连接但超过 15 秒没有 `connected=true` 的心率，会切换回内置蓝牙重试，避免空转。
