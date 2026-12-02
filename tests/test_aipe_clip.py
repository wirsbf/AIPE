#!/usr/bin/env python3
"""Unit tests for iso-builder/gnome/aipe-clip QR LAN/USB key & clipboard bridge."""

from importlib.machinery import SourceFileLoader
import importlib.util
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest
from unittest import mock
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

REPO = Path(__file__).resolve().parent.parent
CLIP_PATH = REPO / "iso-builder/gnome/aipe-clip"
LOADER = SourceFileLoader("aipe_clip", str(CLIP_PATH))
SPEC = importlib.util.spec_from_loader("aipe_clip", LOADER)
assert SPEC is not None
aipe_clip = importlib.util.module_from_spec(SPEC)
LOADER.exec_module(aipe_clip)


class AipeClipTests(unittest.TestCase):
    def test_http_token_auth_xss_escape_and_0600_keyfile_save(self):
        with tempfile.TemporaryDirectory() as tmp:
            keys_dir = Path(tmp) / "keys"
            received = []
            state = aipe_clip.ClipBridgeState(keys_dir=keys_dir, one_time=True, on_receive=received.append)
            state.shared_text = "<script>alert(1)</script>"
            srv = aipe_clip.start_server(state, host="127.0.0.1", port=0)
            try:
                base = f"http://127.0.0.1:{srv.server_port}"
                # Invalid token must return 403
                with self.assertRaises(HTTPError) as ctx:
                    urlopen(f"{base}/?t=wrong", timeout=5)
                self.assertEqual(ctx.exception.code, 403)
                ctx.exception.close()

                # Valid GET escapes HTML cleanly
                tok = state.token
                with urlopen(f"{base}/?t={tok}", timeout=5) as resp:
                    html_body = resp.read().decode("utf-8")
                self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html_body)
                self.assertNotIn("<script>alert(1)</script>", html_body)

                # Valid POST saving keyfile enforces 0600 & blocks traversal & rotates one-time token
                payload = urlencode({
                    "token": tok,
                    "text": "111111-222222-333333-444444",
                    "mode": "keyfile",
                    "keyname": "../../bitlocker-secret",
                }).encode("utf-8")
                req = Request(f"{base}/send", data=payload, method="POST")
                with urlopen(req, timeout=5) as resp:
                    self.assertEqual(resp.status, 200)

                saved = keys_dir / "bitlocker-secret.key"
                self.assertTrue(saved.is_file())
                self.assertEqual(saved.read_text(encoding="utf-8"), "111111-222222-333333-444444")
                self.assertEqual(stat.S_IMODE(saved.stat().st_mode), 0o600)
                self.assertEqual(stat.S_IMODE(keys_dir.stat().st_mode), 0o700)
                self.assertEqual(received[0]["mode"], "keyfile")

                # Old token must now be rejected after one-time rotation
                with self.assertRaises(HTTPError) as ctx2:
                    urlopen(f"{base}/?t={tok}", timeout=5)
                self.assertEqual(ctx2.exception.code, 403)
                ctx2.exception.close()

                # New token works for clipboard mode via mocked wl-copy
                tok2 = state.token
                payload2 = urlencode({"token": tok2, "text": "sk-test-api-key", "mode": "clipboard"}).encode("utf-8")
                with mock.patch("shutil.which", side_effect=lambda x: "/usr/bin/wl-copy" if x == "wl-copy" else None), \
                     mock.patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, "", "")) as mrun:
                    with urlopen(Request(f"{base}/send", data=payload2, method="POST"), timeout=5) as resp2:
                        self.assertEqual(resp2.status, 200)
                    mrun.assert_called_once()
                    self.assertEqual(mrun.call_args.kwargs.get("input"), "sk-test-api-key")
            finally:
                srv.shutdown()
                srv.server_close()

    def test_interface_priority_prefers_usb_over_wifi_and_lan(self):
        fake_ip_json = (
            '[{"ifname":"lo","addr_info":[{"local":"127.0.0.1"}]},'
            '{"ifname":"eth0","addr_info":[{"local":"192.168.1.20"}]},'
            '{"ifname":"wlan0","addr_info":[{"local":"192.168.1.30"}]},'
            '{"ifname":"usb0","addr_info":[{"local":"172.20.10.2"}]}]'
        )
        with mock.patch("shutil.which", return_value="/usr/sbin/ip"), \
             mock.patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, stdout=fake_ip_json, stderr="")):
            ifaces = aipe_clip.list_ipv4_interfaces()
        self.assertEqual([i["ifname"] for i in ifaces], ["usb0", "wlan0", "eth0"])


if __name__ == "__main__":
    unittest.main()
