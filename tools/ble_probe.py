"""BLE 心率广播协议探针：扫描 / GATT 枚举 / 订阅 0x2A37 抓包 / 断连重连测试。

用法： .venv\\Scripts\\python.exe tools\\ble_probe.py [--mac AA:BB:CC:DD:EE:FF] [--seconds 20]
结果写入 tools/ble_probe.log（UTF-8）。只读设备，不修改手表任何配置。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from bleak import BleakClient, BleakScanner  # noqa: E402

HR_SERVICE = "0000180d-0000-1000-8000-00805f9b34fb"
HR_MEASUREMENT = "00002a37-0000-1000-8000-00805f9b34fb"
BATTERY_SERVICE = "0000180f-0000-1000-8000-00805f9b34fb"
BATTERY_LEVEL = "00002a19-0000-1000-8000-00805f9b34fb"

lines: list[str] = []


def log(s: str = "") -> None:
    print(s)
    lines.append(s)


def parse_hr_measurement(data: bytes) -> dict:
    flags = data[0]
    i = 1
    is16 = bool(flags & 0x01)
    if is16:
        hr = int.from_bytes(data[i:i + 2], "little")
        i += 2
    else:
        hr = data[i]
        i += 1
    out = {"flags": f"0x{flags:02x}", "bpm": hr, "16bit": is16,
           "sensor_contact": None, "energy_expended": None, "rr_intervals_ms": []}
    if flags & 0x06:
        out["sensor_contact"] = bool(flags & 0x02)
    if flags & 0x08:
        out["energy_expended"] = int.from_bytes(data[i:i + 2], "little")
        i += 2
    if flags & 0x10:
        while i + 1 < len(data) + 1 and i + 2 <= len(data):
            rr = int.from_bytes(data[i:i + 2], "little")
            out["rr_intervals_ms"].append(rr)
            i += 2
    return out


def load_mac() -> str:
    cfg = ROOT.parent / "config.json"
    try:
        return json.loads(cfg.read_text(encoding="utf-8")).get("mac", "")
    except Exception:  # noqa: BLE001
        return ""


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mac", default=load_mac())
    ap.add_argument("--seconds", type=float, default=20.0)
    ap.add_argument("--scan", type=float, default=8.0)
    args = ap.parse_args()

    log(f"probe start {time.strftime('%Y-%m-%d %H:%M:%S')} target mac={args.mac}")

    # 1) 扫描
    log("\n== SCAN ==")
    try:
        advs = await BleakScanner.discover(timeout=args.scan, return_adv=True)
    except Exception as exc:  # noqa: BLE001
        log(f"scan error: {type(exc).__name__}: {exc}")
        advs = {}
    target_name = ""
    for addr, (dev, adv) in (advs.items() if isinstance(advs, dict) else []):
        mark = " <== TARGET" if addr.upper() == args.mac.upper() else ""
        if mark:
            target_name = dev.name or ""
        log(f"  {addr}  name={dev.name!r} rssi={adv.rssi} uuids={list(adv.service_uuids)}{mark}")
        if adv.manufacturer_data:
            log(f"      manufacturer_data={ {k: v.hex() for k, v in adv.manufacturer_data.items()} }")
        if adv.service_data:
            log(f"      service_data={ {k: v.hex() for k, v in adv.service_data.items()} }")
    if not args.mac:
        log("no mac specified; abort")
        return

    # 2) 连接 & GATT 枚举
    log("\n== CONNECT / GATT ==")
    disconnected = {"count": 0}

    def on_disc(client):
        disconnected["count"] += 1
        log(f"  [disconnected_callback] client={client.address} at +{time.monotonic() - t_conn:.2f}s")

    client = BleakClient(args.mac, timeout=15.0, disconnected_callback=on_disc)
    t_conn = time.monotonic()
    try:
        ok = await client.connect()
        log(f"  connect() -> {ok}, is_connected={client.is_connected}")
    except Exception as exc:  # noqa: BLE001
        log(f"  CONNECT FAILED: {type(exc).__name__}: {exc}")
        return
    try:
        services = client.services
        chars = []
        for svc in services:
            log(f"  SERVICE {svc.uuid}  {svc.description}")
            for ch in svc.characteristics:
                props = ",".join(ch.properties)
                log(f"    CHAR {ch.uuid}  props=[{props}]  handle={ch.handle}")
                for d in ch.descriptors:
                    log(f"      DESC {d.uuid} handle={d.handle}")
                chars.append(ch)
        has_hr = any(ch.uuid.lower() == HR_MEASUREMENT for ch in chars)
        log(f"  HeartRate Measurement(0x2A37) present: {has_hr}; service 0x180D present: "
            f"{any(s.uuid.lower() == HR_SERVICE for s in services)}")
        # 电量
        try:
            for ch in chars:
                if ch.uuid.lower() == BATTERY_LEVEL or "2a19" in ch.uuid.lower():
                    val = await client.read_gatt_char(ch)
                    log(f"  battery raw={val.hex()} value={val[0] if val else None}%")
        except Exception as exc:  # noqa: BLE001
            log(f"  battery read error: {type(exc).__name__}: {exc}")
        if not has_hr:
            log("  no 0x2A37 characteristic, skip notify")
            return
        hr_char = next(ch for ch in chars if ch.uuid.lower() == HR_MEASUREMENT)

        # 3) 订阅通知抓包
        log(f"\n== NOTIFY 0x2A37 for {args.seconds:.0f}s ==")
        samples = []

        def on_notify(_sender, data: bytearray):
            now = time.monotonic()
            samples.append((now, bytes(data)))
            try:
                p = parse_hr_measurement(bytes(data))
            except Exception as exc:  # noqa: BLE001
                p = {"error": f"{type(exc).__name__}: {exc}"}
            dt = (now - samples[0][0]) if len(samples) > 1 else 0.0
            log(f"  +{dt:7.3f}s  raw={bytes(data).hex(' ')}  parsed={json.dumps(p, ensure_ascii=False)}")

        await client.start_notify(hr_char, on_notify)
        await asyncio.sleep(args.seconds)
        try:
            await client.stop_notify(hr_char)
        except Exception:  # noqa: BLE001
            pass
        if len(samples) >= 2:
            diffs = [round(samples[i + 1][0] - samples[i][0], 3) for i in range(len(samples) - 1)]
            avg = sum(diffs) / len(diffs)
            log(f"  count={len(samples)} avg_interval={avg:.3f}s min={min(diffs)} max={max(diffs)}")
        else:
            log(f"  count={len(samples)} (no flow?)")

        # 4) 断开 + 重连测试
        log("\n== DISCONNECT / RECONNECT ==")
        t0 = time.monotonic()
        await client.disconnect()
        log(f"  disconnect() took {time.monotonic() - t0:.2f}s, is_connected={client.is_connected}, "
            f"disconnected_callback_count={disconnected['count']}")
        await asyncio.sleep(1.0)
        client2 = BleakClient(args.mac, timeout=15.0)
        t0 = time.monotonic()
        try:
            ok2 = await client2.connect()
            log(f"  reconnect -> {ok2} in {time.monotonic() - t0:.2f}s, is_connected={client2.is_connected}")
            got = []
            await client2.start_notify(HR_MEASUREMENT, lambda s, d: got.append(bytes(d)))
            await asyncio.sleep(2.5)
            await client2.stop_notify(HR_MEASUREMENT)
            log(f"  reconnect notify samples in 2.5s: {[g.hex(' ') for g in got]}")
            await client2.disconnect()
        except Exception as exc:  # noqa: BLE001
            log(f"  reconnect FAILED: {type(exc).__name__}: {exc}")
    finally:
        try:
            if client.is_connected:
                await client.disconnect()
        except Exception:  # noqa: BLE001
            pass
    log("\nprobe done")


if __name__ == "__main__":
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    try:
        asyncio.run(main())
    except Exception as exc:  # noqa: BLE001
        log(f"FATAL: {type(exc).__name__}: {exc}")
    finally:
        out = ROOT / "tools" / "ble_probe.log"
        out.write_text("\n".join(lines), encoding="utf-8")
        print(f"log -> {out}")
