import unittest
from unittest.mock import patch

import display_mode


class DisplayRegressionTests(unittest.TestCase):
    def test_restore_removes_only_previously_absent_display_value(self):
        name = display_mode.GAME_KEYS["zzz"]["width"]
        with patch.object(display_mode, "_open") as opened, \
                patch.object(display_mode.winreg, "DeleteValue") as delete:
            display_mode.restore("zzz", {name: {"value": None, "type": None}})
            delete.assert_called_once_with(opened.return_value.__enter__.return_value, name)

    def test_restore_refuses_account_registry_values(self):
        with patch.object(display_mode, "_open") as opened:
            with self.assertRaises(ValueError):
                display_mode.restore("zzz", {"MIHOYOSDK_ADL_0": {"value_hex": "0001", "type": 3}})
            opened.assert_not_called()

    def test_absent_dimensions_do_not_crash_detection(self):
        g = display_mode.GAME_KEYS["zzz"]
        state = {g[k]: {"value": None, "type": None} for k in ("width", "height", "fullscreen")}
        self.assertFalse(display_mode.is_automation_state(state, "zzz"))

    def test_unknown_registry_path_is_not_writable(self):
        with patch.object(display_mode, "_open") as opened:
            with self.assertRaises(ValueError):
                display_mode.write_value("Software\\OtherApp", "Screenmanager test", 1, 4)
            opened.assert_not_called()


if __name__ == "__main__":
    unittest.main()
