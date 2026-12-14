"""Exercise a stale scheduler environment without reading Windows or opening sockets."""
import os
import sys
import unittest
import urllib.request
from contextlib import nullcontext
from unittest.mock import Mock, patch

import network_readiness as network


SERVER = "127.0.0.1:7897"
OVERRIDE = "<local>;mihoyo.com;*.mihoyo.com;yuanshen.com;*.yuanshen.com"
USER_NO_PROXY = "localhost,mihoyo.com,yuanshen.com,other.example.invalid"
STALE = {"HTTP_PROXY": "http://" + SERVER, "HTTPS_PROXY": "http://" + SERVER,
         "NO_PROXY": "localhost,existing.example.invalid"}


class UserRouteTests(unittest.TestCase):
    def setUp(self):
        registry = Mock(spec=["HKEY_CURRENT_USER", "KEY_QUERY_VALUE", "OpenKey", "QueryValueEx"])
        self.values = {"ProxyEnable": 1, "ProxyServer": SERVER, "ProxyOverride": OVERRIDE,
                       "NO_PROXY": USER_NO_PROXY}

        def open_key(root, path, reserved, access):
            self.assertEqual(root, registry.HKEY_CURRENT_USER)
            self.assertEqual(access, registry.KEY_QUERY_VALUE)
            return nullcontext(path)

        def query(path, key):
            self.assertEqual(path == "Environment", key == "NO_PROXY")
            if key not in self.values:
                raise FileNotFoundError()
            return self.values[key], 1

        registry.OpenKey.side_effect = open_key
        registry.QueryValueEx.side_effect = query
        self.registry = registry
        self.enterContext(patch.dict(sys.modules, winreg=registry))

    def test_read_only_manual_proxy_and_both_lists(self):
        self.assertEqual(network._user_routes(), (SERVER, OVERRIDE, USER_NO_PROXY))

    def test_unknown_disabled_or_pac_routes_are_not_promoted(self):
        for key, value in [("ProxyEnable", 0), ("AutoConfigURL", "http://example.invalid/config.pac"),
                           ("ProxyOverride", b"binary"), ("NO_PROXY", 1)]:
            with self.subTest(key=key), patch.dict(self.values, {key: value}):
                self.assertIsNone(network._user_routes())
        self.registry.OpenKey.side_effect = PermissionError()
        self.assertIsNone(network._user_routes())


class GameDirectTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(os, "environ", STALE.copy()))
        self.enterContext(patch.object(urllib.request, "getproxies", urllib.request.getproxies_environment))
        self.enterContext(patch.object(urllib.request, "proxy_bypass", urllib.request.proxy_bypass_environment))
        self.routes = self.enterContext(patch.object(network, "_user_routes",
                                                    return_value=(SERVER, OVERRIDE, USER_NO_PROXY)))
        self.connect = self.enterContext(patch("socket.create_connection", side_effect=ConnectionRefusedError))

    def test_stale_scheduler_skips_offline_proxy_for_all_three_games(self):
        for game in ("genshin", "starrail", "zzz"):
            with self.subTest(game=game), patch("time.monotonic", side_effect=[0, 0, 1]):
                ready, _ = network.wait_for_network(game, timeout_s=1, logger=Mock())
                self.assertTrue(ready)
        self.assertEqual(self.connect.call_count, 0)
        self.assertTrue(os.environ == STALE)

    def test_game_copy_refreshes_only_the_two_game_suffixes_once(self):
        child = network.game_environment()
        self.assertTrue(child is not os.environ and os.environ == STALE)
        self.assertCountEqual(child["NO_PROXY"].split(","),
                              ["localhost", "existing.example.invalid", "mihoyo.com", "yuanshen.com"])
        self.assertTrue({**child, "NO_PROXY": STALE["NO_PROXY"]} == STALE)
        before = child.copy()
        self.assertTrue(network.game_environment(child) == before and child == before)

    def test_incomplete_opt_in_keeps_the_existing_proxy_requirement(self):
        for routes in (None, (SERVER, "<local>", USER_NO_PROXY),
                       (SERVER, OVERRIDE.replace(";*.yuanshen.com", ""), USER_NO_PROXY),
                       (SERVER, OVERRIDE, "localhost,yuanshen.com"),
                       (SERVER, OVERRIDE, "notmihoyo.com,yuanshen.com"),
                       ("127.0.0.1:8888", OVERRIDE, USER_NO_PROXY)):
            with self.subTest(routes=routes):
                self.routes.return_value = routes
                self.assertFalse(network.wait_for_network("genshin", timeout_s=0, logger=Mock())[0])
                self.assertTrue(network.game_environment() == STALE)

    def test_different_child_proxy_is_not_overridden(self):
        for proxy in ("http://127.0.0.1:8888", "http://remote.example.invalid:7897",
                      "http://127.0.0.1:7897@remote.example.invalid:7897"):
            with self.subTest(proxy=proxy):
                child = dict(STALE, HTTPS_PROXY=proxy)
                before = child.copy()
                self.assertTrue(network.game_environment(child) == before and child == before)

    def test_shared_remote_server_does_not_enable_direct_mode(self):
        remote = "remote.example.invalid:7897"
        self.routes.return_value = (remote, OVERRIDE, USER_NO_PROXY)
        child = {"HTTPS_PROXY": "http://" + remote}
        self.assertTrue(network.game_environment(child) == child)

    def test_explicit_mixed_proxy_settings_remain_unchanged(self):
        for key in ("HTTP_PROXY", "ALL_PROXY"):
            child = dict(STALE, **{key: "http://other.example.invalid:7897"})
            self.assertTrue(network.game_environment(child) == child)

    def test_zzz_runner_receives_game_exceptions_without_mutating_original(self):
        from adapters import zzz

        adapter = zzz.ZZZAdapter({}, [])
        with patch.object(zzz, "_cli_log_size", return_value=0), patch.object(zzz.subprocess, "Popen") as child:
            adapter._spawn(STALE.copy(), ["synthetic.exe"])
        self.assertEqual(child.call_count, 1)
        self.assertTrue(child.call_args.kwargs["env"] == network.game_environment())
        self.assertIn("yuanshen.com", child.call_args.kwargs["env"]["NO_PROXY"])
        self.assertTrue(os.environ == STALE)
