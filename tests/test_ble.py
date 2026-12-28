"""BLE 0x2A37 心率测量解析 & 数据源辅助测试。"""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gamepulse.core.protocol import (VALIDITY_INVALID, VALIDITY_PARSE_ERROR, VALIDITY_VALID,  # noqa: E402
                                     parse_ble_measurement)
from gamepulse.core.source_manager import _port_open  # noqa: E402


class BleMeasurementTests(unittest.TestCase):
    def test_real_capture_8bit(self):
        # 实测抓包：00 58 -> 88 BPM（flags 0x00 = 8 位、无接触位、无能量、无 RR）
        m = parse_ble_measurement(bytes.fromhex("00 58"))
        self.assertEqual(m.validity, VALIDITY_VALID)
        self.assertEqual(m.heart_rate, 88)
        self.assertTrue(m.connected)
        payload = json.loads(m.raw)
        self.assertEqual(payload["proto"], "ble-hrs")
        self.assertEqual(payload["hex"], "00 58")
        self.assertFalse(payload["16bit"])

    def test_16bit_valid(self):
        m = parse_ble_measurement(bytes([0x01, 0x60, 0x00]))
        self.assertEqual(m.validity, VALIDITY_VALID)
        self.assertEqual(m.heart_rate, 96)
        self.assertTrue(json.loads(m.raw)["16bit"])

    def test_16bit_out_of_range_invalid(self):
        m = parse_ble_measurement(bytes([0x01, 0x7C, 0x01]))  # 380
        self.assertEqual(m.validity, VALIDITY_INVALID)
        self.assertEqual(m.heart_rate, 380)

    def test_sensor_contact(self):
        m = parse_ble_measurement(bytes([0x06, 70]))   # 支持且检测到接触
        self.assertTrue(json.loads(m.raw)["contact"])
        self.assertEqual(m.heart_rate, 70)
        m2 = parse_ble_measurement(bytes([0x04, 72]))  # 支持但未检测到接触
        self.assertFalse(json.loads(m2.raw)["contact"])

    def test_energy_and_rr_intervals(self):
        # flags 0x18: 8bit + energy(2B) + RR(2B*2)
        data = bytes([0x18, 60, 0x64, 0x00, 0x00, 0x04, 0x00, 0x04])
        m = parse_ble_measurement(data)
        self.assertEqual(m.validity, VALIDITY_VALID)
        p = json.loads(m.raw)
        self.assertEqual(p["energy_kj"], 100)
        self.assertEqual(p["rr_ms"], [1000.0, 1000.0])

    def test_truncated_or_empty(self):
        for raw in (b"", b"\x00", b"\x01\x50"):
            m = parse_ble_measurement(raw)
            self.assertEqual(m.validity, VALIDITY_PARSE_ERROR, raw)
            self.assertIsNone(m.heart_rate)

    def test_short_rr_ignored_gracefully(self):
        # flags 0x10 但 RR 只有 1 字节：不崩溃，忽略残缺 RR
        m = parse_ble_measurement(bytes([0x10, 75, 0x01]))
        self.assertEqual(m.validity, VALIDITY_VALID)
        self.assertEqual(json.loads(m.raw)["rr_ms"], [])


class SourceHelperTests(unittest.TestCase):
    def test_port_open_detects_closed_port(self):
        self.assertFalse(_port_open("127.0.0.1", 1, timeout=0.2))


if __name__ == "__main__":
    unittest.main(verbosity=2)
