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
        BB_RB.TRUSTED_CACHE.discard("u1")
        try:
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
        finally:
            BB_RB.TRUSTED_CACHE.discard("u1")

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
            self.assertIn("u1", getattr(app, "_pmd3_preferred_udids", set()))

            # Second restore on the same app + UDID skips doomed CLI run_stream and goes direct to pmd3
            backup2 = make_backup(source, name="2_iPhone")
            app.operations.begin("u1", "restore")
            app.active_restores.add("u1")
            with patch.object(BB_RB, "pair_validate", return_value=True), patch.object(
                BB_RB, "clear_stale_restore_applications_plist", return_value=False
            ), patch.object(BB_RB, "run_stream") as stream_mock, patch.object(
                BB_RB.Pmd3Bridge, "is_available", return_value=True
            ), patch.object(
                BB_RB.Pmd3Bridge, "run_restore", return_value=(0, ["Restore Successful (pmd3)"])
            ) as pmd_restore2:
                BB_RB.App._restore_worker(
                    app, "u1", backup2, str(dest), operation_reserved=True, restore_batch=None
                )

            stream_mock.assert_not_called()
            pmd_restore2.assert_called_once()
            self.assertTrue((dest / "2_iPhone").exists())

    def test_check_device_trust_short_circuits_without_pair_record_and_prefers_pmd3(self):
        udid = "00008101-TESTTRUST0000001"
        BB_RB.TRUSTED_CACHE.discard(udid)
        try:
            # No pair record -> immediate False, 0 subprocesses, 0 pmd3 calls
            with patch.object(BB_RB.UsbmuxClient, "has_pair_record", return_value=False), patch.object(
                BB_RB.Pmd3Bridge, "check_or_pair_trust"
            ) as pmd_mock, patch.object(BB_RB, "run_capture") as rc_mock:
                self.assertFalse(BB_RB.check_device_trust(udid))
            pmd_mock.assert_not_called()
            rc_mock.assert_not_called()

            # Pair record exists + pmd3 cleanly reports untrusted -> no idevicepair.exe spawn
            with patch.object(BB_RB.UsbmuxClient, "has_pair_record", return_value=True), patch.object(
                BB_RB.Pmd3Bridge, "is_available", return_value=True
            ), patch.object(
                BB_RB.Pmd3Bridge,
                "check_or_pair_trust",
                return_value=(False, "Thiết bị chưa bấm Tin cậy (Trust) trên màn hình"),
            ), patch.object(BB_RB, "run_capture") as rc_mock2:
                self.assertFalse(BB_RB.check_device_trust(udid))
            rc_mock2.assert_not_called()

            # Pair record exists + pmd3 validates -> True & cached, 0 idevicepair.exe spawn
            with patch.object(BB_RB.UsbmuxClient, "has_pair_record", return_value=True), patch.object(
                BB_RB.Pmd3Bridge, "is_available", return_value=True
            ), patch.object(
                BB_RB.Pmd3Bridge,
                "check_or_pair_trust",
                return_value=(True, "SUCCESS: Validated (pmd3)"),
            ), patch.object(BB_RB, "run_capture") as rc_mock3:
                self.assertTrue(BB_RB.check_device_trust(udid))
            rc_mock3.assert_not_called()
            self.assertIn(udid, BB_RB.TRUSTED_CACHE)
        finally:
            BB_RB.TRUSTED_CACHE.discard(udid)

    def test_usbmux_monitor_applies_attached_and_detached_events_and_filters_wifi(self):
        import socket as _socket

        class _StreamingFakeSocket:
            def __init__(self, frames):
                self._frames = list(frames)
                self._buf = bytearray()
                self.sent = bytearray()

            def settimeout(self, _t):
                pass

            def sendall(self, data: bytes):
                self.sent.extend(data)

            def recv(self, n: int) -> bytes:
                if not self._buf:
                    if not self._frames:
                        raise _socket.timeout("idle")
                    self._buf.extend(self._frames.pop(0))
                chunk = bytes(self._buf[:n])
                del self._buf[:n]
                return chunk

            def __enter__(self):
                return self

            def __exit__(self, *_exc):
                return False

        ack = _pack_usbmux_plist_frame({"MessageType": "Result", "Number": 0})
        attached_usb = _pack_usbmux_plist_frame(
            {
                "MessageType": "Attached",
                "DeviceID": 21,
                "Properties": {
                    "ConnectionType": "USB",
                    "SerialNumber": "00008101-000575CE26600021",
                },
            }
        )
        attached_wifi = _pack_usbmux_plist_frame(
            {
                "MessageType": "Attached",
                "DeviceID": 22,
                "Properties": {
                    "ConnectionType": "Network",
                    "SerialNumber": "00008101-FFFFFFFFFFFFFF22",
                },
            }
        )
        detached_seed = _pack_usbmux_plist_frame(
            {"MessageType": "Detached", "DeviceID": 10}
        )
        fake_sock = _StreamingFakeSocket([ack, attached_usb, attached_wifi, detached_seed])

        mon = ios_transport.UsbmuxMonitor(read_timeout=0.05, connect_timeout=0.5)
        with patch.object(
            ios_transport.socket, "create_connection", return_value=fake_sock
        ), patch.object(
            ios_transport.UsbmuxClient,
            "list_usb_devices",
            return_value=[{"udid": "00008101-000575CE26600010", "device_id": 10}],
        ):
            mon.start()
            self.assertTrue(mon.wait_ready(timeout=1.5))
            # Wait briefly for stream frames to be processed
            deadline = ios_transport.time.monotonic() + 1.5
            while ios_transport.time.monotonic() < deadline:
                if mon.get_usb_udids() == ["00008101-000575CE26600021"]:
                    break
                ios_transport.time.sleep(0.02)
            udids = mon.get_usb_udids()
            dev_id = mon.get_device_id("00008101-000575CE26600021")
            health = mon.health_status()
            mon.stop(timeout=1.0)

        self.assertEqual(["00008101-000575CE26600021"], udids)
        self.assertEqual(21, dev_id)
        self.assertTrue(health["connected"])
        self.assertEqual(0, health["consecutive_failures"])

    def test_pmd3_bridge_reuses_shared_event_loop_and_isolates_dedicated_loop(self):
        import asyncio

        async def _get_loop_id():
            return id(asyncio.get_running_loop())

        id1 = ios_transport.Pmd3Bridge._run_coro(_get_loop_id(), timeout=2.0)
        id2 = ios_transport.Pmd3Bridge._run_coro(_get_loop_id(), timeout=2.0)
        id_ded = ios_transport.Pmd3Bridge._run_coro(
            _get_loop_id(), timeout=2.0, dedicated_loop=True
        )
        self.assertEqual(id1, id2)
        self.assertNotEqual(id1, id_ded)
        ios_transport.Pmd3Bridge.shutdown_shared_loop(timeout=1.0)

    def test_poll_once_uses_usbmux_monitor_and_alerts_on_service_outage(self):
        from concurrent.futures import ThreadPoolExecutor

        logs = []
        app = types.SimpleNamespace(
            operations=OperationRegistry(),
            reboot_tracker=RebootTracker(),
            usbmux_monitor=Mock(get_usb_udids=Mock(return_value=None)),
            log=lambda target, msg, is_err=False, is_warn=False: logs.append((target, msg, is_err)),
            _queue_poll_sync=Mock(),
            _build_info=Mock(return_value={"name": "iPhone", "ios": "26.6.1", "trusted": True}),
        )
        info_cache = {}
        ios_retry_ts = {}
        with ThreadPoolExecutor(max_workers=2) as ex:
            with patch.object(BB_RB, "poll_connected_udids", return_value=None):
                self.assertFalse(BB_RB.App._poll_once(app, ex, info_cache, ios_retry_ts))
                self.assertFalse(BB_RB.App._poll_once(app, ex, info_cache, ios_retry_ts))
                self.assertEqual(0, len(logs))
                self.assertFalse(BB_RB.App._poll_once(app, ex, info_cache, ios_retry_ts))
                self.assertEqual(1, len(logs))
                self.assertIn("Apple Mobile Device Service", logs[0][1])

            # Service recovers via monitor without invoking poll_connected_udids
            app.usbmux_monitor.get_usb_udids.return_value = []
            with patch.object(BB_RB, "poll_connected_udids") as poll_fallback:
                self.assertTrue(BB_RB.App._poll_once(app, ex, info_cache, ios_retry_ts))
            poll_fallback.assert_not_called()
            self.assertTrue(any("khôi phục" in m for _, m, _ in logs))

    def test_pair_validate_fast_path_skips_subprocess_when_trusted_and_paired(self):
        udid = "00008101-FASTPAIR00000001"
        BB_RB.TRUSTED_CACHE.add(udid)
        try:
            with patch.object(BB_RB.UsbmuxClient, "has_pair_record", return_value=True), patch.object(
                BB_RB, "run_stream"
            ) as stream_mock:
                self.assertTrue(BB_RB.pair_validate(udid, lambda *_a: None))
            stream_mock.assert_not_called()

            # Missing pair record evicts TRUSTED_CACHE and falls back to CLI validation
            with patch.object(BB_RB.UsbmuxClient, "has_pair_record", return_value=False), patch.object(
                BB_RB, "run_stream", return_value=(0, ["SUCCESS: Validated pairing"])
            ) as stream_mock2:
                self.assertTrue(BB_RB.pair_validate(udid, lambda *_a: None))
            stream_mock2.assert_called_once()
        finally:
            BB_RB.TRUSTED_CACHE.discard(udid)

    def test_restore_worker_runs_afc_cleanup_on_both_ios26_and_ios27(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp, "A")
            dest = Path(temp, "B")
            source.mkdir()
            bk26 = make_backup(source, name="1_ios26")
            bk27 = make_backup(source, name="2_ios27")

            app = make_worker_app()
            app.reboot_tracker = RebootTracker()
            app.operations = OperationRegistry()
            app._post_ui = lambda *_a: None
            app._count_restore_done = lambda: None
            app.auto_activate_queue = []
            app._start_auto_activate_batch_if_ready = Mock()
            app._queue_auto_activate = Mock()

            card26 = Mock()
            card26.info = {"ios": "26.6.1", "ios_t": (26, 6, 1), "trusted": True}
            card27 = Mock()
            card27.info = {"ios": "27.0", "ios_t": (27, 0, 0), "trusted": True}
            app.rows["u26"] = card26
            app.rows["u27"] = card27

            app.operations.begin("u26", "restore")
            with patch.object(BB_RB, "pair_validate", return_value=True), patch.object(
                BB_RB, "clear_stale_restore_applications_plist", return_value=False
            ) as afc_mock, patch.object(
                BB_RB, "run_stream", return_value=(0, ["Restore Successful."])
            ), patch.object(BB_RB.threading, "Thread"):
                BB_RB.App._restore_worker(app, "u26", bk26, str(dest), operation_reserved=True)
            afc_mock.assert_called_once_with("u26")

            app.operations.begin("u27", "restore")
            with patch.object(BB_RB, "pair_validate", return_value=True), patch.object(
                BB_RB, "clear_stale_restore_applications_plist", return_value=True
            ) as afc_mock2, patch.object(
                BB_RB, "run_stream", return_value=(0, ["Restore Successful."])
            ), patch.object(BB_RB.threading, "Thread"):
                BB_RB.App._restore_worker(app, "u27", bk27, str(dest), operation_reserved=True)
            afc_mock2.assert_called_once_with("u27")

    def test_read_webclip_icon_shrinks_large_png_and_caches_in_memory(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Pillow not installed")
        with tempfile.TemporaryDirectory() as temp:
            big_png = Path(temp, "big.png")
            img = Image.effect_mandelbrot((512, 512), (-3, -2.5, 2, 2.5), 64).convert("RGBA")
            img.save(big_png, format="PNG", compress_level=0)
            raw_size = big_png.stat().st_size
            self.assertGreater(raw_size, BB_RB.WEBCLIP_ICON_SHRINK_THRESHOLD)

            shrunk = BB_RB._read_webclip_icon(str(big_png))
            self.assertTrue(shrunk.startswith(b"\x89PNG"))
            self.assertLess(len(shrunk), raw_size)
            import io as _io
            with Image.open(_io.BytesIO(shrunk)) as out_img:
                self.assertLessEqual(max(out_img.size), BB_RB.WEBCLIP_ICON_MAX_PX)

            # Second read hits in-memory cache without re-opening disk file
            with patch("builtins.open", side_effect=AssertionError("should hit RAM cache")):
                cached = BB_RB._read_webclip_icon(str(big_png))
            self.assertEqual(shrunk, cached)


if __name__ == "__main__":
    unittest.main()
