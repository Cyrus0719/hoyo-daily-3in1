"""Only synthetic notifications and temporary files; no installed-game IO."""
from concurrent.futures import ThreadPoolExecutor
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import login_helper
import sdk_session


RISK_LINE = (
    "[WARNING:1130/071108.299:1:SDK.cpp(251)] "
    "SendNotification info is:login_flow_server_response_error, "
    "error code is: -3254, error msg is:您的账号存在安全风险，请修改密码后再登录\n"
).encode("utf-8")
NATIVE_RISK_LINE = (
    rb"[MiHoYoSDK:0101/000001.001:42:INFO:\MiHoYoSDKNotificationManager.cpp(251)] "
    + RISK_LINE.split(b"] ", 1)[1].replace(b"\n", b"\r\n")
)


class SdkCursorTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / "NativeSDK.log"

    def append(self, data):
        with self.path.open("ab") as stream:
            stream.write(data)

    def test_existing_error_is_skipped_and_new_error_consumed_once(self):
        self.path.write_bytes(RISK_LINE)
        cursor = sdk_session.SdkLogCursor(self.path)
        self.assertFalse(cursor.poll_risk())
        self.append(RISK_LINE)
        self.assertTrue(cursor.poll_risk())
        self.assertFalse(cursor.poll_risk())

    def test_mixed_case_sdk_tag_with_native_file_and_line_prefix(self):
        self.path.write_bytes(NATIVE_RISK_LINE)
        cursor = sdk_session.SdkLogCursor(self.path)
        self.assertFalse(cursor.poll_risk())
        self.append(NATIVE_RISK_LINE[:18])
        self.assertFalse(cursor.poll_risk())
        self.append(NATIVE_RISK_LINE[18:])
        self.assertTrue(cursor.poll_risk())
        self.assertFalse(cursor.poll_risk())

    def test_sdk_tag_cannot_swallow_other_fields_or_embedded_notifications(self):
        cursor = sdk_session.SdkLogCursor(self.path)
        self.append(b"[INFO:SDK] logging body: " + NATIVE_RISK_LINE)
        self.append(b"[MiHoYoSDK:metadata] echoed: " + RISK_LINE)
        self.append(NATIVE_RISK_LINE.replace(b"-3254", b"-32540"))
        self.append(NATIVE_RISK_LINE.replace(b"MiHoYoSDK:", b"Unrelated:"))
        self.assertFalse(cursor.poll_risk())

    def test_missing_log_and_split_utf8_notification(self):
        cursor = sdk_session.SdkLogCursor(self.path)
        self.assertFalse(cursor.poll_risk())
        cut = RISK_LINE.index("账号".encode("utf-8")) + 1
        self.append(RISK_LINE[:cut])
        self.assertFalse(cursor.poll_risk())
        self.append(RISK_LINE[cut:])
        self.assertTrue(cursor.poll_risk())

    def test_rotation_reads_the_new_generation_even_when_larger(self):
        self.path.write_bytes(b"old\n")
        cursor = sdk_session.SdkLogCursor(self.path)
        replacement = self.path.with_suffix(".new")
        replacement.write_bytes(RISK_LINE)
        replacement.replace(self.path)
        self.assertTrue(cursor.poll_risk())

    def test_same_file_truncation_and_regrowth_preserves_first_new_event(self):
        self.path.write_bytes(b"old start\n")
        cursor = sdk_session.SdkLogCursor(self.path)
        self.path.write_bytes(RISK_LINE + b"normal\n" * 100)
        self.assertTrue(cursor.poll_risk())

    def test_same_file_truncation_to_shorter_size(self):
        self.path.write_bytes(b"old start\n" * 100)
        cursor = sdk_session.SdkLogCursor(self.path)
        self.path.write_bytes(RISK_LINE)
        self.assertTrue(cursor.poll_risk())

    def test_other_errors_parse_failures_and_embedded_messages_do_not_lock(self):
        cursor = sdk_session.SdkLogCursor(self.path)
        self.append(b"Decode exception has occurred.\nAccountCheckLogout\n")
        self.append(RISK_LINE.replace(b"-3254", b"-1"))
        self.append(b'{"request_body":"' + RISK_LINE + b'"}\n')
        self.append(b"some unrelated error code is: -3254,\n")
        self.assertFalse(cursor.poll_risk())

    def test_trimming_a_long_partial_line_does_not_promote_embedded_message(self):
        cursor = sdk_session.SdkLogCursor(self.path)
        header = RISK_LINE.rstrip(b"\n")
        self.append(b"not-a-notification:" + b"x" * 5000 + header + b" " * (4096 - len(header)))
        self.assertFalse(cursor.poll_risk())
        self.append(b"\n")
        self.assertFalse(cursor.poll_risk())

    def test_parallel_pollers_consume_each_event_once(self):
        cursor = sdk_session.SdkLogCursor(self.path)
        self.append(RISK_LINE)
        with ThreadPoolExecutor(max_workers=2) as pool:
            verdicts = list(pool.map(lambda _: cursor.poll_risk(), range(2)))
        self.assertEqual(sorted(verdicts), [False, True])


class SdkLoginSafetyTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.path = self.root / "NativeSDK.log"
        self.config = self.root / "config.yaml"
        self.config.write_text("auto_login: true\n", encoding="utf-8")
        patches = [
            patch.object(sdk_session, "SDK_LOGS", {"genshin": self.path}),
            patch.object(login_helper, "_SDK_OBSERVERS", {}),
            patch.object(login_helper, "_SDK_RISK_SEEN", False),
            patch.object(login_helper, "SAFETY_FILE", self.root / "login_safety.json"),
            patch.object(login_helper, "PAUSE_FILE", self.root / "PAUSED"),
            patch.object(login_helper, "_CFG_FILE", self.config),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)

    def test_fresh_server_risk_prevents_any_password_input_and_survives_restart(self):
        login_helper.start_sdk_observation("genshin")
        self.path.write_bytes(NATIVE_RISK_LINE)
        with patch.object(login_helper, "_try_login") as form:
            ok, message = login_helper.try_login(1, "genshin", "synthetic", "synthetic", Mock())
        self.assertFalse(ok)
        self.assertIn("风险", message)
        form.assert_not_called()
        self.assertTrue(login_helper.SAFETY_FILE.with_suffix(".risk").exists())
        with patch.object(login_helper, "_SDK_OBSERVERS", {}), \
                patch.object(login_helper, "_SDK_RISK_SEEN", False):
            self.assertIn("风险", login_helper.automation_block_reason("starrail"))

    def test_risk_in_first_game_blocks_other_game_before_input(self):
        login_helper.start_sdk_observation("genshin")
        self.path.write_bytes(RISK_LINE)
        self.assertFalse(login_helper.password_login_allowed("starrail"))
        self.assertEqual(login_helper._read_safety()["reason"], "risk")

    def test_old_error_does_not_lock_a_new_session(self):
        self.path.write_bytes(RISK_LINE)
        login_helper.start_sdk_observation("genshin")
        self.assertEqual(login_helper.automation_block_reason("genshin"), "")
        self.assertFalse(login_helper.SAFETY_FILE.exists())

    def test_background_watch_locks_without_any_ui_or_foreground_poll(self):
        login_helper.start_sdk_observation("genshin")
        saved = threading.Event()
        real_block = login_helper.block_password_login

        def block_and_signal(reason):
            result = real_block(reason)
            saved.set()
            return result

        with patch.object(login_helper, "block_password_login", side_effect=block_and_signal), \
                patch.object(login_helper, "_try_login") as form:
            watcher = login_helper.start_sdk_risk_watch()
            try:
                self.path.write_bytes(RISK_LINE)
                self.assertTrue(saved.wait(3), "Background watch did not persist the fresh risk")
            finally:
                watcher.stop()
                watcher.join(timeout=3)
        self.assertFalse(watcher.is_alive())
        self.assertTrue(login_helper.SAFETY_FILE.with_suffix(".risk").exists())
        form.assert_not_called()

    def test_stopping_watch_joins_without_retaining_worker(self):
        login_helper.start_sdk_observation("genshin")
        watcher = login_helper.start_sdk_risk_watch()
        watcher.stop()
        watcher.join(timeout=3)
        self.assertFalse(watcher.is_alive())
        self.assertFalse(login_helper.SAFETY_FILE.exists())

    def test_final_drain_finds_risk_after_two_megabytes_of_new_logs(self):
        login_helper.start_sdk_observation("genshin")
        self.path.write_bytes(b"normal\n" * (2 * 1024 * 1024 // 7 + 1) + RISK_LINE)
        self.assertFalse(login_helper._sdk_risk_detected())
        observer = login_helper._SDK_OBSERVERS["genshin"]
        self.assertGreater(observer.pending_bytes, 0)
        self.assertTrue(login_helper._sdk_risk_detected(drain=True))
        self.assertTrue(login_helper.SAFETY_FILE.with_suffix(".risk").exists())

    def test_token_navigation_cannot_paste_even_when_navigation_clicks_allowed(self):
        self.config.write_text("auto_login: false\n", encoding="utf-8")
        clipboard, keyboard = Mock(), Mock()
        with patch.dict(sys.modules, {"pyperclip": clipboard, "pyautogui": keyboard}), \
                patch.object(login_helper._ATTEMPT_CONTEXT, "game", "genshin", create=True), \
                patch.object(login_helper._ATTEMPT_CONTEXT, "deadline", None, create=True), \
                patch.object(login_helper._ATTEMPT_CONTEXT, "session_navigation", True, create=True):
            self.assertTrue(login_helper._can_interact())
            self.assertFalse(login_helper._paste("synthetic-password"))
        clipboard.copy.assert_not_called()
        clipboard.paste.assert_not_called()
        keyboard.hotkey.assert_not_called()

    def test_password_paste_outside_navigation_still_requires_opt_in(self):
        self.config.write_text("auto_login: false\n", encoding="utf-8")
        clipboard, keyboard = Mock(), Mock()
        with patch.dict(sys.modules, {"pyperclip": clipboard, "pyautogui": keyboard}), \
                patch.object(login_helper._ATTEMPT_CONTEXT, "game", "genshin", create=True), \
                patch.object(login_helper._ATTEMPT_CONTEXT, "deadline", None, create=True), \
                patch.object(login_helper._ATTEMPT_CONTEXT, "session_navigation", False, create=True):
            self.assertFalse(login_helper._paste("synthetic-password"))
        clipboard.copy.assert_not_called()
        clipboard.paste.assert_not_called()
        keyboard.hotkey.assert_not_called()


if __name__ == "__main__":
    unittest.main()
