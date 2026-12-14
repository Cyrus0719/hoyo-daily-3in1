"""A not-yet-started local proxy must not turn game startup into login errors."""
import logging
import socket
import unittest
from contextlib import ExitStack
from unittest.mock import Mock, patch

import network_readiness as network


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class NetworkReadinessTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(network, "_user_routes", return_value=None))
        self.clock = FakeClock()

    def fixture(self, proxies=None, bypass=False, registry=None, registry_bypass=False):
        self.stack.enter_context(patch("urllib.request.getproxies", return_value=proxies or {}))
        self.stack.enter_context(patch("urllib.request.proxy_bypass", return_value=bypass))
        self.registry = self.stack.enter_context(patch("urllib.request.getproxies_registry", return_value=registry or {}, create=True))
        self.registry_bypass = self.stack.enter_context(patch("urllib.request.proxy_bypass_registry", return_value=registry_bypass, create=True))
        self.connection = self.stack.enter_context(patch("socket.create_connection"))
        self.stack.enter_context(patch("time.monotonic", self.clock.monotonic))
        self.stack.enter_context(patch("time.sleep", self.clock.sleep))

    def test_direct_connection_never_opens_a_socket(self):
        self.fixture()
        ok, _ = network.wait_for_network("genshin")
        self.assertTrue(ok)
        self.connection.assert_not_called()

    def test_remote_proxy_does_not_trigger_local_or_external_probes(self):
        self.fixture({"https": "https://remote.example.invalid:8443"})
        ok, _ = network.wait_for_network("genshin")
        self.assertTrue(ok)
        self.connection.assert_not_called()

    def test_effective_bypass_never_waits_for_unused_proxy(self):
        self.fixture({"https": "http://127.0.0.1:7897"}, bypass=True)
        ok, _ = network.wait_for_network("genshin")
        self.assertTrue(ok)
        self.connection.assert_not_called()

    def test_missing_proxy_then_listener_appears_returns_ready_without_login(self):
        self.fixture({"https": "http://127.0.0.1:7897"})
        ready = Mock()
        self.connection.side_effect = [ConnectionRefusedError(), ready]
        ok, _ = network.wait_for_network("genshin", timeout_s=10)
        self.assertTrue(ok)
        self.assertEqual(self.connection.call_count, 2)
        self.assertEqual(self.clock.now, 2)
        ready.close.assert_called_once()
        for call in self.connection.call_args_list:
            self.assertEqual(call.args[0], ("127.0.0.1", 7897))
            self.assertLessEqual(call.kwargs["timeout"], 1)

    def test_proxy_timeout_reports_fixed_reason_within_budget(self):
        self.fixture({"https": "127.0.0.1:7897"})
        self.connection.side_effect = socket.timeout("private diagnostic must not escape")
        ok, reason = network.wait_for_network("genshin", timeout_s=5)
        self.assertFalse(ok)
        self.assertIn("本机代理尚未就绪", reason)
        self.assertNotIn("private diagnostic", reason)
        self.assertLessEqual(self.clock.now, 5)
        self.assertGreaterEqual(self.connection.call_count, 2)

    def test_pause_during_wait_prevents_another_probe(self):
        self.fixture({"https": "http://127.0.0.1:7897"})
        self.connection.side_effect = ConnectionRefusedError()
        stop = Mock(side_effect=["", "", "paused"])
        ok, reason = network.wait_for_network("genshin", stop_reason=stop)
        self.assertFalse(ok)
        self.assertIn("暂停", reason)
        self.assertEqual(self.connection.call_count, 1)

    def test_unreadable_pause_state_fails_closed_without_network(self):
        self.fixture({"https": "http://127.0.0.1:7897"})
        ok, reason = network.wait_for_network("genshin", stop_reason=Mock(side_effect=OSError("private stop state")))
        self.assertFalse(ok)
        self.assertNotIn("private stop state", reason)
        self.connection.assert_not_called()

    def test_credentialed_ipv6_proxy_never_leaks_uri_or_password(self):
        self.fixture({"https": "socks5://user:SyntheticSecret@[::1]:1080"})
        self.connection.side_effect = ConnectionRefusedError()
        logger = Mock(spec=logging.Logger)
        ok, reason = network.wait_for_network("genshin", timeout_s=2, logger=logger)
        self.assertFalse(ok)
        self.connection.assert_called_once_with(("::1", 1080), timeout=1.0)
        rendered = reason + repr(logger.mock_calls)
        self.assertNotIn("SyntheticSecret", rendered)
        self.assertNotIn("socks5://", rendered)

    def test_invalid_local_proxy_port_fails_without_connecting(self):
        self.fixture({"https": "http://localhost:not-a-port"})
        ok, reason = network.wait_for_network("genshin")
        self.assertFalse(ok)
        self.assertIn("本机代理", reason)
        self.connection.assert_not_called()

    def test_stopped_before_precheck_never_reads_proxy_or_connects(self):
        self.fixture({"https": "http://127.0.0.1:7897"})
        ok, reason = network.wait_for_network("genshin", stop_reason=lambda: "blocked-private-message")
        self.assertFalse(ok)
        self.assertNotIn("blocked-private-message", reason)
        self.connection.assert_not_called()

    def test_oversized_budget_is_capped_at_two_minutes(self):
        self.fixture({"https": "http://127.22.33.44:7897"})
        self.connection.side_effect = ConnectionRefusedError()
        ok, _ = network.wait_for_network("genshin", timeout_s=1000)
        self.assertFalse(ok)
        self.assertLessEqual(self.clock.now, 120)

    def test_proxy_disabled_while_waiting_uses_new_effective_configuration(self):
        self.fixture({"https": "http://127.0.0.1:7897"})
        self.connection.side_effect = ConnectionRefusedError()
        with patch("urllib.request.getproxies", side_effect=[
                {"https": "http://127.0.0.1:7897"}, {}]):
            ok, _ = network.wait_for_network("genshin", timeout_s=10)
        self.assertTrue(ok)
        self.assertEqual(self.connection.call_count, 1)

    def test_http_only_proxy_does_not_block_https_login(self):
        self.fixture({"http": "http://127.0.0.1:7897"})
        self.assertTrue(network.wait_for_network("genshin")[0])
        self.connection.assert_not_called()

    def test_invalid_budget_is_rejected_without_reading_network(self):
        self.fixture({"https": "http://127.0.0.1:7897"})
        for budget in (True, -1, float("nan"), float("inf"), "SyntheticSecret"):
            with self.subTest(budget_type=type(budget).__name__):
                ok, reason = network.wait_for_network("genshin", timeout_s=budget)
                self.assertFalse(ok)
                self.assertNotIn("SyntheticSecret", reason)
        self.connection.assert_not_called()

    def test_scheme_default_port_and_connection_cleanup(self):
        self.fixture({"https": "socks5://localhost"})
        connection = Mock()
        connection.close.side_effect = OSError("private close details")
        self.connection.return_value = connection
        ok, _ = network.wait_for_network("genshin")
        self.assertTrue(ok)
        self.connection.assert_called_once_with(("localhost", 1080), timeout=1.0)
        connection.close.assert_called_once()

    def test_pause_after_successful_connection_closes_socket_and_stops(self):
        self.fixture({"https": "http://127.0.0.1:7897"})
        connection = Mock()
        self.connection.return_value = connection
        ok, reason = network.wait_for_network("genshin", stop_reason=Mock(side_effect=["", "paused"]))
        self.assertFalse(ok)
        self.assertIn("暂停", reason)
        connection.close.assert_called_once()

    def test_no_proxy_only_environment_does_not_hide_system_https_proxy(self):
        self.fixture({"no": "localhost,127.0.0.1"},
                     registry={"https": "http://127.0.0.1:7897"})
        self.assertTrue(network.wait_for_network("genshin")[0])
        self.connection.assert_called_once_with(("127.0.0.1", 7897), timeout=1.0)

    def test_http_only_environment_does_not_hide_system_https_proxy(self):
        self.fixture({"http": "http://other.example.invalid:8080"},
                     registry={"https": "http://127.0.0.1:7897"})
        self.assertTrue(network.wait_for_network("genshin")[0])
        self.connection.assert_called_once_with(("127.0.0.1", 7897), timeout=1.0)

    def test_registry_fallback_honors_its_own_bypass_rules(self):
        self.fixture({"no": "localhost"}, registry={"https": "http://127.0.0.1:7897"},
                     registry_bypass=True)
        self.assertTrue(network.wait_for_network("genshin")[0])
        self.registry_bypass.assert_called_once_with("passport-api.mihoyo.com")
        self.connection.assert_not_called()

    def test_explicit_https_or_all_environment_proxy_takes_priority(self):
        for key in ("https", "all"):
            with self.subTest(scheme=key):
                self.fixture({key: "http://remote.example.invalid:8080"},
                             registry={"https": "http://127.0.0.1:7897"})
                self.assertTrue(network.wait_for_network("genshin")[0])
                self.connection.assert_not_called()
                self.registry_bypass.assert_not_called()


if __name__ == "__main__":
    unittest.main()
