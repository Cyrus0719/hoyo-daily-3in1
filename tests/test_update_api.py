"""Local HTTP update entry points must stay responsive and never launch games."""
import http.client
from http.server import ThreadingHTTPServer
import json
import sys
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from config_center import api


class UpdateApiTests(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), api.Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, body=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=2)
        headers = {"Content-Type": "application/json"}
        if body is not None:
            body = json.dumps(body)
        try:
            connection.request(method, path, body=body, headers=headers)
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def test_progress_endpoint_never_checks_versions_or_probes_runtimes(self):
        with patch.object(api.tm, "install_state", return_value={"running": True, "phase": "下载中", "percent": 34}, create=True), \
                patch.object(api.tm, "updates_checking", return_value=True, create=True), \
                patch.object(api.tm, "updates", side_effect=AssertionError("network metadata must not be polled")), \
                patch.object(api.tm, "status", side_effect=AssertionError("runtime must not be probed")):
            code, response = self.request("GET", "/api/tools/state")
        self.assertEqual(code, 200)
        self.assertEqual(response["state"]["percent"], 34)
        self.assertTrue(response["checking"])

    def test_version_check_uses_nonblocking_snapshot(self):
        with patch.object(api.tm, "updates_snapshot", return_value=[{"key": "march7th", "installed": "v1", "latest": "v2"}], create=True) as snapshot, \
                patch.object(api.tm, "updates_checking", return_value=True, create=True), \
                patch.object(api.tm, "updates", side_effect=AssertionError("blocking metadata request")):
            code, response = self.request("GET", "/api/updates?force=1")
        self.assertEqual(code, 200)
        snapshot.assert_called_once_with(force=True)
        self.assertTrue(response["checking"])
        self.assertEqual(response["tools"][0]["label"], "三月七助手")

    def test_app_update_check_and_download_do_not_start_installer(self):
        service = SimpleNamespace(get_status=Mock(return_value={"current": "v1.9.3", "checking": True}),
            get_state=Mock(return_value={"phase": "downloading", "progress": 42}),
            start_download=Mock(return_value={"ok": True, "msg": "已开始下载"}), open_installer=Mock())
        with patch.dict(sys.modules, {"app_update": service}):
            self.assertEqual(self.request("GET", "/api/app-update?force=1")[0], 200)
            self.assertEqual(self.request("GET", "/api/app-update/state")[1]["progress"], 42)
            self.assertTrue(self.request("POST", "/api/app-update/download", {})[1]["ok"])
        service.get_status.assert_called_once_with(force=True)
        service.start_download.assert_called_once_with()
        service.open_installer.assert_not_called()

    def test_fast_finished_version_check_returns_published_rows(self):
        with patch.object(api.tm, "updates_snapshot", side_effect=[
                [{"key": "march7th", "latest": ""}],
                [{"key": "march7th", "latest": "v2026.12.9"}]]), \
                patch.object(api.tm, "updates_checking", return_value=False):
            response = self.request("GET", "/api/updates?force=1")[1]
        self.assertFalse(response["checking"])
        self.assertEqual(response["tools"][0]["latest"], "v2026.12.9")

    def test_app_installer_is_blocked_while_a_game_or_daily_job_is_active(self):
        service = SimpleNamespace(open_installer=Mock(return_value={"ok": True}))
        for game, job, install, upstream in ((True, False, False, False), (False, True, False, False),
                                             (False, False, True, False), (False, False, False, True)):
            with self.subTest(game=game, job=job, install=install, upstream=upstream), \
                    patch.dict(sys.modules, {"app_update": service}), \
                    patch.object(api, "_running_procs", return_value=["yuanshen.exe"] if game else []), \
                    patch.object(api.tm, "tool_running", return_value=upstream), \
                    patch.object(api.tm, "install_state", return_value={"running": install}), \
                    patch.dict(api.JOB, {"running": job}):
                code, response = self.request("POST", "/api/app-update/open", {})
                self.assertEqual(code, 200)
                self.assertFalse(response["ok"])
        service.open_installer.assert_not_called()


if __name__ == "__main__":
    unittest.main()
