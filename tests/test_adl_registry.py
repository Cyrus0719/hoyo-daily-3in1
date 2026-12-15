"""Registry-size diagnostics for the read-only ADL observation."""
import ctypes
import unittest
from contextlib import nullcontext
from ctypes import wintypes
from unittest.mock import Mock, patch

import adl_guard


class RegistrySizeTests(unittest.TestCase):
    """Only synthetic handles and sizes, never a real registry key."""

    def setUp(self):
        self.registry = Mock(spec=["HKEY_CURRENT_USER", "KEY_QUERY_VALUE", "OpenKey"])
        self.handle = 0x100000012
        self.registry.OpenKey.return_value = nullcontext(self.handle)
        self.enterContext(patch.object(adl_guard, "winreg", self.registry))
        dll = self.enterContext(patch("ctypes.WinDLL", create=True))
        self.query = dll.return_value.RegQueryValueExW

    def test_queries_only_the_requested_values_size_without_a_data_buffer(self):
        for length in (0, 24, 1304):
            def measure(key, name, reserved, kind, data, size):
                ctypes.cast(size, wintypes.LPDWORD)[0] = length
                return 0

            with self.subTest(length=length):
                self.query.side_effect = measure
                self.assertEqual(adl_guard.main_size_label("zzz"), f"{length} 字节")
                self.assertEqual(self.query.call_args.args[:5],
                                 (self.handle, adl_guard.MAIN_VALUE, None, None, None))
        self.assertEqual(self.query.call_count, 3)
        self.assertEqual(self.query.argtypes[0], wintypes.HKEY)
        self.registry.OpenKey.assert_called_with(self.registry.HKEY_CURRENT_USER,
                                                 adl_guard.GAMES["zzz"], 0, self.registry.KEY_QUERY_VALUE)

    def test_missing_and_unreadable_are_distinct_from_zero_length(self):
        self.query.return_value = 2
        self.assertEqual(adl_guard.main_size_label("genshin"), "缺失")
        self.query.return_value = 5
        self.assertEqual(adl_guard.main_size_label("genshin"), "无法查询")
        self.registry.OpenKey.side_effect = FileNotFoundError()
        self.assertEqual(adl_guard.main_size_label("genshin"), "缺失")
        self.registry.OpenKey.side_effect = PermissionError("private")
        self.assertEqual(adl_guard.main_size_label("genshin"), "无法查询")



if __name__ == "__main__":
    unittest.main()
