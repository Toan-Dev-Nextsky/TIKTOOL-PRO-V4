import plistlib
import struct
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import BB_RB
import ios_transport
from tests.test_app_workflows import make_worker_app
from tests.test_tiktool_core import make_backup
from tiktool_core import OperationRegistry, RebootTracker, RestoreBatchGate


def _pack_usbmux_plist_frame(payload: dict, tag: int = 1) -> bytes:
    body = plistlib.dumps(payload, fmt=plistlib.FMT_XML)
    return struct.pack("<IIII", 16 + len(body), 1, 8, tag) + body


class _FakeSocket:
    def __init__(self, response_bytes: bytes):
        self._buf = bytearray(response_bytes)
        self.sent = bytearray()
        self.timeout = None

    def settimeout(self, t):
        self.timeout = t

    def sendall(self, data: bytes):
        self.sent.extend(data)

    def recv(self, n: int) -> bytes:
        chunk = bytes(self._buf[:n])
        del self._buf[:n]
        return chunk

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


class IosTransportTests(unittest.TestCase):
    def test_usbmux_list_usb_udids_filters_wifi_and_deduplicates(self):
        frame = _pack_usbmux_plist_frame(
            {
                "DeviceList": [
                    {
                        "DeviceID": 10,
                        "Properties": {
                            "ConnectionType": "USB",
                            "SerialNumber": "00008101-000575CE2660001E",
                        },
                    },
                    {
                        "DeviceID": 11,
                        "Properties": {
                            "ConnectionType": "Network",
                            "SerialNumber": "00008101-FFFFFFFFFFFFFFFF",
                        },
                    },
                    {
                        "DeviceID": 12,
                        "Properties": {
                            "ConnectionType": "USB",
                            "SerialNumber": "00008101-000575CE2660001E",
                        },
                    },
                    {
                        "DeviceID": 13,
                        "Properties": {
                            "ConnectionType": "USB",
                            "SerialNumber": "00008101-001A2C1826E3001E",
                        },
                    },
                ]
            }
        )
        with patch.object(ios_transport.socket, "create_connection", return_value=_FakeSocket(frame)):
            udids = ios_transport.UsbmuxClient.list_usb_udids(timeout=1.0)
        self.assertEqual(
            ["00008101-000575CE2660001E", "00008101-001A2C1826E3001E"],
            udids,
        )

    def test_usbmux_empty_device_list_returns_empty_list_vs_error_returns_none(self):
        empty_frame = _pack_usbmux_plist_frame({"DeviceList": []})
        with patch.object(ios_transport.socket, "create_connection", return_value=_FakeSocket(empty_frame)):
            self.assertEqual([], ios_transport.UsbmuxClient.list_usb_udids(timeout=1.0))

        with patch.object(ios_transport.socket, "create_connection", side_effect=OSError("refused")):
            self.assertIsNone(ios_transport.UsbmuxClient.list_usb_udids(timeout=1.0))

    def test_poll_connected_udids_prefers_usbmux_and_falls_back_to_idevice_id(self):
        with patch.object(
            BB_RB.UsbmuxClient,
            "list_usb_udids",
            return_value=["00008101-000575CE2660001E"],
        ), patch.object(BB_RB, "run_capture") as rc_mock:
            res = BB_RB.poll_connected_udids(timeout=2)
        self.assertEqual(["00008101-000575CE2660001E"], res)
        rc_mock.assert_not_called()

        with patch.object(BB_RB.UsbmuxClient, "list_usb_udids", return_value=None), patch.object(
            BB_RB, "which_tool", return_value="idevice_id.exe"
        ), patch.object(
            BB_RB, "run_capture", return_value=(0, "00008101-001A2C1826E3001E\n")
        ):
            res2 = BB_RB.poll_connected_udids(timeout=2)
        self.assertEqual(["00008101-001A2C1826E3001E"], res2)

    def test_is_tls_or_lockdown_error_excludes_disconnect_and_disk_errors(self):
        self.assertTrue(ios_transport.is_tls_or_lockdown_error("ERROR: Could not connect to lockdownd (-5)"))
        self.assertTrue(ios_transport.is_tls_or_lockdown_error("GnuTLS SSL handshake failed"))
        self.assertFalse(ios_transport.is_tls_or_lockdown_error("device disconnected"))
        self.assertFalse(ios_transport.is_tls_or_lockdown_error("Not enough space on device"))
        self.assertFalse(ios_transport.is_tls_or_lockdown_error("ERROR"))

    def test_parse_disk_usage_dict_matches_bb_rb_math(self):
        parsed = ios_transport.parse_disk_usage_dict(
            {
                "TotalDiskCapacity": 64000000000,
                "TotalDataCapacity": 56100000000,
                "AmountDataAvailable": 23100000000,
                "TotalDataAvailable": 35000000000,
            }
        )
        self.assertEqual({"used_gb": 33.0, "total_gb": 64, "free_gb": 23.1}, parsed)

    def test_build_info_uses_single_pmd3_session_when_available(self):
        app = types.SimpleNamespace()
        fake_vals = {
            "ProductVersion": "26.6.1",
            "DeviceName": "iPhone-12m",
            "ProductType": "iPhone13,1",
            "InternationalMobileEquipmentIdentity": "353023111180092",
            "SerialNumber": "F4GDLT2P0GPT",
            "UniqueChipID": "1536903151091742",
        }
        fake_storage = {"used_gb": 17.5, "total_gb": 64, "free_gb": 32.8}
        with patch.object(BB_RB.Pmd3Bridge, "is_available", return_value=True), patch.object(
            BB_RB.Pmd3Bridge, "get_device_details", return_value=(fake_vals, fake_storage)
        ), patch.object(BB_RB, "ideviceinfo_k") as info_k_mock:
            info = BB_RB.App._build_info(app, "u1", is_trusted=True)

        info_k_mock.assert_not_called()
        self.assertEqual("iPhone-12m", info["name"])
        self.assertEqual("26.6.1", info["ios"])
        self.assertEqual((26, 6, 1), info["ios_t"])
        self.assertEqual("iPhone13,1", info["model"])
        self.assertEqual(fake_storage, info["storage"])

    def test_pair_validate_falls_back_to_pmd3_on_tls_error(self):
        logs = []
        with patch.object(
            BB_RB,
            "run_stream",
            side_effect=[
                (1, ["ERROR: Could not connect to lockdownd, error code -5"]),
                (1, ["ERROR: SSL handshake failed"]),
            ],
        ), patch.object(BB_RB.Pmd3Bridge, "is_available", return_value=True), patch.object(
            BB_RB.Pmd3Bridge,
            "check_or_pair_trust",
            return_value=(True, "SUCCESS: Paired (pmd3)"),
        ) as pmd_pair:
            ok = BB_RB.pair_validate("u1", logs.append)

        self.assertTrue(ok)
        pmd_pair.assert_called_once_with("u1", attempt_pair=True, timeout=10.0)
        self.assertTrue(any("FALLBACK pmd3" in m for m in logs))

    def test_reboot_and_shutdown_fall_back_to_pmd3_when_diagnostics_fails(self):
        app = make_worker_app()
        app.operations = OperationRegistry()
        app.reboot_tracker = RebootTracker()
        app.operations.begin("u1", "reboot")

        with patch.object(BB_RB, "which_tool", return_value=None), patch.object(
            BB_RB.Pmd3Bridge, "is_available", return_value=True
        ), patch.object(
            BB_RB.Pmd3Bridge, "reboot", return_value=(True, "Đã gửi lệnh Reboot (pmd3)")
        ) as pmd_reb:
            BB_RB.App._reboot_worker(app, "u1", operation_reserved=True)

        pmd_reb.assert_called_once_with("u1", timeout=15.0)
        self.assertTrue(app.reboot_tracker.is_waiting("u1"))

        app.operations.begin("u2", "shutdown")
        with patch.object(BB_RB, "which_tool", return_value=None), patch.object(
            BB_RB.Pmd3Bridge, "is_available", return_value=True
        ), patch.object(
            BB_RB.Pmd3Bridge, "shutdown", return_value=(True, "Đã gửi lệnh Shutdown (pmd3)")
        ) as pmd_shut:
            BB_RB.App._shutdown_worker(app, "u2", operation_reserved=True)

        pmd_shut.assert_called_once_with("u2", timeout=15.0)

    def test_set_language_worker_falls_back_to_pmd3_when_ios_exe_fails(self):
        app = make_worker_app()
        app.operations = OperationRegistry()
        app.operations.begin("u1", "language")

        with patch.object(BB_RB, "_ios_usable", return_value=(False, "missing ios.exe")), patch.object(
            BB_RB.Pmd3Bridge, "is_available", return_value=True
        ), patch.object(
            BB_RB.Pmd3Bridge,
            "set_language_and_locale",
            return_value=(True, '{"Language": "ja", "Locale": "ja_JP"} (pmd3)'),
        ) as pmd_lang:
            ok = BB_RB.App._set_language_locale_worker(
                app, "u1", language_preset="ja_JP|ja", operation_reserved=True
            )

        self.assertTrue(ok)
        pmd_lang.assert_called_once_with("u1", "ja_JP", "ja")

    def test_restore_worker_falls_back_to_pmd3_on_tls_error_preserving_flags(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp, "A")
            dest = Path(temp, "B")
            source.mkdir()
            backup = make_backup(source, name="1_iPhone")

            app = make_worker_app()
            app.active_restores.add("u1")
            app.reboot_tracker = RebootTracker()
            app.operations = OperationRegistry()
            app.operations.begin("u1", "restore")
            app._post_ui = lambda *_a: None
            app._count_restore_done = lambda: None
            app.auto_activate_queue = []
            app._start_auto_activate_batch_if_ready = Mock()
            app._queue_auto_activate = Mock()

            with patch.object(BB_RB, "pair_validate", return_value=True), patch.object(
                BB_RB, "clear_stale_restore_applications_plist", return_value=False
            ), patch.object(
                BB_RB,
                "run_stream",
                return_value=(-1, ["ERROR: Could not connect to lockdownd, SSL handshake failed"]),
            ), patch.object(
                BB_RB.Pmd3Bridge, "is_available", return_value=True
            ), patch.object(
                BB_RB.Pmd3Bridge, "run_restore", return_value=(0, ["Restore Successful (pmd3)"])
            ) as pmd_restore:
                BB_RB.App._restore_worker(
                    app, "u1", backup, str(dest), operation_reserved=True, restore_batch=None
                )

            pmd_restore.assert_called_once()
            args, kwargs = pmd_restore.call_args
            self.assertEqual("u1", args[0])
            self.assertEqual("1_iPhone", args[2])
            self.assertFalse(kwargs["no_reboot"])
            self.assertTrue((dest / "1_iPhone").exists())


if __name__ == "__main__":
    unittest.main()
