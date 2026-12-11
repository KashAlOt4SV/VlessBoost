import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from types import SimpleNamespace

from app import amneziawg as awg
from app import list_updater as lists
from app.config_builder import build_singbox_config
from app.settings import Settings
from app.presets import get_preset


class RecoveryTests(unittest.TestCase):
    def test_conflict_and_local_dns(self):
        config = build_singbox_config(Settings(enabled={"discord": True}),
                                      proxy_outbound={"type": "direct", "tag": "proxy"},
                                      server_host="vpn.example.com")
        awg.configure_uplink(config, {"Networks": ["172.19.0.2/16"],
                                      "DnsServers": ["127.0.0.1", "192.168.1.1"]},
                             SimpleNamespace(interface={"address": "172.30.255.2/24"}))
        self.assertEqual(config["inbounds"][0]["address"], ["10.253.255.1/30"])
        self.assertEqual(config["dns"]["servers"][1]["address"], "udp://192.168.1.1")
        self.assertTrue(config["route"]["find_process"])
        self.assertTrue(config["dns"]["reverse_mapping"])
        names = next(rule["process_name"] for rule in config["route"]["rules"] if "process_name" in rule)
        self.assertIn("vesktop.exe", names)

    def test_failed_service_cleanup_does_not_skip_route_removal(self):
        manager = awg.AmneziaWGManager()
        manager.router = MagicMock()
        manager.router.running = False
        manager._owned = True
        manager._endpoint_routes = [("203.0.113.1/32", 3, "192.168.1.1")]
        with patch.object(manager, "_remove_service", side_effect=OSError("busy")), patch.object(awg, "powershell") as ps:
            with self.assertRaisesRegex(RuntimeError, "busy"):
                manager.stop()
        self.assertTrue(manager.needs_cleanup)
        self.assertFalse(manager._endpoint_routes)
        self.assertIn("-NextHop '192.168.1.1'", ps.call_args.args[0])

    def test_backup_probe_and_stopped_service(self):
        with patch.object(awg, "check_https_proxy", side_effect=[TimeoutError(), "OK"]):
            self.assertIsNotNone(awg.probe_path(10808, awg.TUNNEL_HOSTS))
        with patch.object(awg, "service_state", return_value=1):
            self.assertEqual(awg.AmneziaWGManager().check_paths(10808), (False, None, None))

    def test_invalid_remote_never_erases_last_good_list(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(lists, "CACHE_DIR", Path(temp)), \
                patch.object(lists, "_fetch_text", return_value="<html>error</html>"):
            path = Path(temp) / "discord.domains.txt"
            path.write_text("discord.com")
            with self.assertRaises(ValueError):
                lists.update_preset_lists(get_preset("discord"))
            self.assertEqual(path.read_text(), "discord.com")
        self.assertEqual(lists.parse_ip_list("garbage/24\n0.0.0.0/0\n192.0.2.1/24"), ["192.0.2.0/24"])
