"""路径适配测试：源码/冻结、安装模式/便携模式/env 覆盖。"""
import os
import sys
import unittest
from pathlib import Path

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.makedirs(os.path.join(_ROOT, ".cache", "test_tmp"), exist_ok=True)
sys.path.insert(0, _ROOT)

from gamepulse import paths  # noqa: E402


class PathResolutionTests(unittest.TestCase):
    def test_source_mode_keeps_project_data_dir(self):
        d, mode = paths.resolve_data_dir(frozen=False, exe_dir=Path("E:/proj/dist"),
                                         app_dir=Path("E:/proj"))
        self.assertEqual(mode, "source")
        self.assertEqual(d, Path("E:/proj/data"))

    def test_env_override_has_highest_priority(self):
        d, mode = paths.resolve_data_dir(
            frozen=True, exe_dir=Path("E:/dist/GamePulse"), app_dir=Path("E:/x"),
            env_data="E:/custom/data", env_portable="1", portable_marker=True,
            localappdata="E:/localappdata")
        self.assertEqual(mode, "env")
        self.assertEqual(d, Path("E:/custom/data"))

    def test_frozen_installed_mode_uses_localappdata(self):
        d, mode = paths.resolve_data_dir(
            frozen=True, exe_dir=Path("E:/dist/GamePulse"), app_dir=Path("E:/x"),
            localappdata="E:/Users/demo/AppData/Local")
        self.assertEqual(mode, "installed")
        self.assertEqual(d, Path("E:/Users/demo/AppData/Local/GamePulse/data"))

    def test_frozen_portable_marker(self):
        d, mode = paths.resolve_data_dir(
            frozen=True, exe_dir=Path("E:/dist/GamePulse"), app_dir=Path("E:/x"),
            portable_marker=True, localappdata="E:/localappdata")
        self.assertEqual(mode, "portable")
        self.assertEqual(d, Path("E:/dist/GamePulse/data"))

    def test_frozen_portable_env(self):
        d, mode = paths.resolve_data_dir(
            frozen=True, exe_dir=Path("E:/dist/GamePulse"), app_dir=Path("E:/x"),
            env_portable="1", localappdata="E:/localappdata")
        self.assertEqual(mode, "portable")
        self.assertEqual(d, Path("E:/dist/GamePulse/data"))

    def test_frozen_without_localappdata_falls_back_to_home(self):
        d, mode = paths.resolve_data_dir(
            frozen=True, exe_dir=Path("E:/dist/GamePulse"), app_dir=Path("E:/x"),
            localappdata=None)
        self.assertEqual(mode, "installed")
        self.assertTrue(str(d).replace("\\", "/").endswith("AppData/Local/GamePulse/data"))


if __name__ == "__main__":
    unittest.main()
