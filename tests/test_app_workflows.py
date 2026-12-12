import os
import plistlib
import sys
import tempfile
import threading
import types
import unittest
import queue
import json
from datetime import datetime
from pathlib import Path
from unittest.mock import patch


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import BB_RB  # noqa: E402
from tests.test_tiktool_core import make_backup, read_udid  # noqa: E402
from tiktool_core import (  # noqa: E402
    CommandResult,
    HourlyRestoreStats,
    RebootTracker,
    backup_fingerprint,
)


def cmd_result(returncode=0, output="", timed_out=False, error=""):
    lines = tuple(line.strip() for line in output.splitlines() if line.strip())
    return CommandResult(returncode, output, lines, timed_out=timed_out, error=error)


class _FakeProcessRunner:
    """Trả về kết quả định trước cho từng lệnh ngoài, ghi lại lệnh đã chạy."""

    def __init__(self, results):
        self.results = list(results)
        self.commands = []

    def run_capture(self, command, timeout=None):
        self.commands.append(list(command))
        if not self.results:
            raise AssertionError(f"Không có kết quả giả lập cho lệnh: {command}")
        return self.results.pop(0)


class _Value:
    def __init__(self, value):
        self.value = value

    def get(self):
        return self.value


def make_worker_app():
    messages = []
    return types.SimpleNamespace(
        lock=threading.Lock(),
        active_backups=set(),
        active_restores=set(),
        active_activates=set(),
        rows={},
        var_tik=_Value(False),
        var_lite=_Value(False),
        var_patch_backup_lang=_Value(False),
        var_auto_activate_after_restore=_Value(False),
        var_auto_webclip_after_restore=_Value(False),
        log=lambda *args, **kwargs: messages.append((args, kwargs)),
        after=lambda delay, callback, *args: callback(*args),
        messages=messages,
        _update_card_progress=lambda *args, **kwargs: None,
        _set_mascot_state=lambda *args, **kwargs: None,
        restore_done_count=0,
    )


class ProcessWrapperTests(unittest.TestCase):
    def test_capture_timeout_cannot_be_reported_as_zero_exit(self):
        """Catches a process exiting zero during timeout cleanup being reported as successful."""
        result = cmd_result(0, "partial output", timed_out=True, error="Command timed out")

        with patch.object(BB_RB.PROCESS_RUNNER, "run_capture", return_value=result):
            returncode, output = BB_RB.run_capture(["fake.exe"], timeout=1)

        self.assertNotEqual(0, returncode)
        self.assertIn("Command timed out", output)

    def test_stream_timeout_cannot_be_reported_as_zero_exit(self):
        """Catches a timed-out backup or restore being accepted through the stream wrapper."""
        result = cmd_result(0, "partial output", timed_out=True, error="Command timed out")

        with patch.object(BB_RB.PROCESS_RUNNER, "run_stream", return_value=result):
            returncode, _lines = BB_RB.run_stream(["fake.exe"])

        self.assertNotEqual(0, returncode)


class BackupWorkflowTests(unittest.TestCase):
    def test_batch_logs_one_yellow_summary_after_all_devices_finish(self):
        first_udid, last_udid = "BACKUP-FIRST", "BACKUP-LAST"
        for last_succeeds in (True, False):
            with self.subTest(last_succeeds=last_succeeds), tempfile.TemporaryDirectory() as target:
                app = make_worker_app()
                app.operations = BB_RB.OperationRegistry()
                app.var_pro = _Value(False)
                app.lbl_path_gen = types.SimpleNamespace(cget=lambda _key: target)
                app._require_license = lambda: True
                app._available_udids = lambda: [first_udid, last_udid]
                app._save_settings_from_ui = lambda: None
                app._reserve_backup_names = lambda *_args: {first_udid: "1_iPhone", last_udid: "2_iPhone"}
                app._build_info = lambda _udid: {"name": "iPhone"}
                app._begin_operation = types.MethodType(BB_RB.App._begin_operation, app)
                app._backup_worker = types.MethodType(BB_RB.App._backup_worker, app)

                def backup_stream(command, on_line):
                    udid = command[2]
                    if udid == last_udid:
                        self.assertFalse(any(flags.get("is_warn") for _, flags in app.messages))
                        if not last_succeeds:
                            return 1, ["Backup failed"]
                    make_backup(command[-1], name=udid, udid=udid)
                    return 0, []

                with patch.object(BB_RB.threading, "Thread", _ImmediateThread), patch.object(
                    BB_RB, "pair_validate", return_value=True
                ), patch.object(BB_RB, "run_stream", side_effect=backup_stream):
                    BB_RB.App.start_backup_all(app)

                alerts = [args for args, flags in app.messages if flags.get("is_warn")]
                self.assertEqual(1, len(alerts))
                self.assertEqual(alerts[0], app.messages[-1][0])
                self.assertEqual("SYSTEM", alerts[0][0])
                self.assertIn("ĐÃ BACKUP XONG 2/2 MÁY" if last_succeeds else "ĐÃ SAO LƯU 1/2 MÁY", alerts[0][1])
                self.assertEqual({}, app.operations.snapshot())

    def test_failed_backup_does_not_delete_preexisting_udid_directory(self):
        """Catches failed-job cleanup deleting a valuable previous backup."""
        with tempfile.TemporaryDirectory() as target:
            udid = "TEST-UDID-123456"
            existing = Path(target, udid)
            existing.mkdir()
            valuable = existing / "valuable-data"
            valuable.write_bytes(b"keep me")
            app = make_worker_app()

            with patch.object(BB_RB, "pair_validate", return_value=True), patch.object(
                BB_RB, "run_stream", return_value=(1, ["failed"])
            ):
                BB_RB.App._backup_worker(app, udid, target)

            self.assertTrue(valuable.is_file())
            self.assertEqual(b"keep me", valuable.read_bytes())


class UninstallProgressTests(unittest.TestCase):
    def test_successful_uninstall_completes_card_progress(self):
        """Catches a successful uninstall leaving the device card at the tool's last 90% update."""
        class Card:
            def __init__(self):
                self.steps = []
                self.percentages = []

            def push_step(self, text):
                self.steps.append(text)

            def set_pct(self, value):
                self.percentages.append(value)

        card = Card()
        with patch.object(BB_RB, "run_stream", return_value=(0, ["Uninstall: Complete (90%)"])):
            result = BB_RB.uninstall_app_any(
                "TEST-UDID", ["com.zhiliaoapp.musically.go"], "TikTok Lite", card, lambda *_args, **_kwargs: None
            )

        self.assertTrue(result)
        self.assertEqual("Gỡ TikTok Lite thành công", card.steps[-1])
        self.assertEqual([100], card.percentages)


class RestoreWorkflowTests(unittest.TestCase):
    def test_failed_restore_does_not_change_source_backup(self):
        """Catches restore preparation patching the stored source Info.plist."""
        with tempfile.TemporaryDirectory() as temp_dir:
            store_a = Path(temp_dir, "store_a")
            store_b = Path(temp_dir, "store_b")
            store_a.mkdir()
            store_b.mkdir()
            source = make_backup(store_a, udid="ORIGINAL-UDID")
            before = backup_fingerprint(source)
            app = make_worker_app()

            with patch.object(BB_RB, "pair_validate", return_value=True), patch.object(
                BB_RB, "run_stream", return_value=(1, ["restore failed"])
            ):
                BB_RB.App._restore_worker(
                    app,
                    "TARGET-UDID",
                    source,
                    str(store_b),
                    "A",
                )

            self.assertEqual("ORIGINAL-UDID", read_udid(source))
            self.assertEqual(before, backup_fingerprint(source))
            self.assertTrue(os.path.isdir(source))

    def test_success_banner_counts_moved_backup_before_ui_queue_drains(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            store_a = Path(temp_dir, "store_a")
            store_b = Path(temp_dir, "store_b")
            store_a.mkdir()
            store_b.mkdir()
            source = make_backup(store_a)
            app = make_worker_app()
            app.reboot_tracker = RebootTracker()
            app._post_ui = lambda *_args, **_kwargs: None  # UI queue is delayed
            app._restore_batch_moved_count = 0

            with patch.object(BB_RB, "pair_validate", return_value=True), patch.object(
                BB_RB, "run_stream", return_value=(0, ["Restore Successful."])
            ), patch.object(BB_RB.threading, "Thread"):
                BB_RB.App._restore_worker(app, "TARGET-UDID", source, str(store_b), "A")

            self.assertEqual(0, app.restore_done_count)
            self.assertEqual(1, app._restore_batch_moved_count)
            self.assertTrue(any("ĐÃ RESTORE XONG 1 MÁY" in args[1] for args, _ in app.messages))


class UiThreadTests(unittest.TestCase):
    def test_worker_log_enqueues_without_calling_tk_after(self):
        """Catches worker threads invoking Tk directly through `after()`."""
        ui_queue = queue.Queue()
        written = []
        app = types.SimpleNamespace(
            ui_queue=ui_queue,
            _write_log=lambda *args: written.append(args),
            _append_log_file=lambda message: None,
        )

        BB_RB.App.log(app, "abcdef123456", "hello")

        callback, args, kwargs = ui_queue.get_nowait()
        self.assertIs(callback, app._write_log)
        self.assertIn("abcdef", args[0])
        self.assertIn("hello", args[0])
        self.assertEqual({}, kwargs)
        self.assertEqual([], written)


class ConfirmationScrollerLayoutTests(unittest.TestCase):
    def test_confirmation_grid_defaults_to_three_columns(self):
        """Catches the restore confirmation reverting to a two-column layout."""
        self.assertEqual(3, BB_RB.CONFIRM_GRID_COLUMNS)

    def test_confirmation_scroller_places_bar_beside_canvas_and_resizes_content(self):
        """Catches mapped phones being clipped below the confirmation viewport."""
        calls = []

        class FakeFrame:
            def columnconfigure(self, *args, **kwargs):
                calls.append(("columnconfigure", args, kwargs))

            def rowconfigure(self, *args, **kwargs):
                calls.append(("rowconfigure", args, kwargs))

        class FakeCanvas:
            def create_window(self, *args, **kwargs):
                calls.append(("create_window", args, kwargs))
                return 7

            def configure(self, *args, **kwargs):
                calls.append(("canvas.configure", args, kwargs))

            def bind(self, event, callback):
                calls.append(("canvas.bind", (event,), {}))
                callback(types.SimpleNamespace(width=1234))

            def itemconfigure(self, *args, **kwargs):
                calls.append(("itemconfigure", args, kwargs))

            def bbox(self, tag):
                return (0, 0, 1234, 900)

            def grid(self, *args, **kwargs):
                calls.append(("canvas.grid", args, kwargs))

            def yview(self, *args):
                return None

        class FakeScrollbar:
            def set(self, *args):
                return None

            def grid(self, *args, **kwargs):
                calls.append(("scrollbar.grid", args, kwargs))

        class FakeContent:
            def bind(self, event, callback):
                calls.append(("content.bind", (event,), {}))

        BB_RB.configure_canvas_scroller(FakeFrame(), FakeCanvas(), FakeScrollbar(), FakeContent())

        self.assertIn(("canvas.grid", (), {"row": 0, "column": 0, "sticky": "nsew"}), calls)
        self.assertIn(("scrollbar.grid", (), {"row": 0, "column": 1, "sticky": "ns", "padx": (0, 4)}), calls)
        self.assertIn(("itemconfigure", (7,), {"width": 1234}), calls)


class RebootTests(unittest.TestCase):
    def test_reboot_state_survives_absence_until_expiry(self):
        """Catches polling deleting the reboot lock on the first USB disconnect."""
        tracker = RebootTracker()
        tracker.mark("u1", timeout=30, now=100)

        self.assertTrue(tracker.is_waiting("u1", now=129))
        self.assertFalse(tracker.is_waiting("u1", now=131))

    def test_verified_reconnect_clears_reboot_state(self):
        """Catches stale reboot state hiding a real post-reconnect trust result."""
        tracker = RebootTracker()
        tracker.mark("u1", timeout=30, now=100)
        tracker.clear("u1")

        self.assertFalse(tracker.is_waiting("u1", now=101))

    def test_absence_is_only_recorded_after_a_real_disconnect(self):
        """Catches a still-plugged device being mistaken for a completed reboot cycle."""
        tracker = RebootTracker()
        tracker.mark("u1", timeout=180, now=100)

        self.assertFalse(tracker.saw_absence("u1"))
        tracker.note_absent("u1")
        self.assertTrue(tracker.saw_absence("u1"))

    def test_absence_is_not_recorded_for_unmarked_devices(self):
        """Catches ordinary unplug events leaking into reboot bookkeeping."""
        tracker = RebootTracker()
        tracker.note_absent("u1")

        self.assertFalse(tracker.saw_absence("u1"))

    def test_marking_again_resets_a_previous_absence(self):
        """Catches a stale absence from an earlier reboot instantly clearing a new mark."""
        tracker = RebootTracker()
        tracker.mark("u1", timeout=180, now=100)
        tracker.note_absent("u1")
        tracker.mark("u1", timeout=180, now=200)

        self.assertFalse(tracker.saw_absence("u1"))


class SyncCardsRebootTests(unittest.TestCase):
    """Regression cho lỗi thật: khóa reboot bị xoá trước khi iPhone kịp rút ra.

    Log sản xuất 2026-09-13 09:18:58 mark(90s) -> 09:19:08 cả 12 máy bị ghi
    "Đã ngắt kết nối." (chỉ xảy ra khi is_waiting() == False) -> thẻ bị xoá và
    máy cắm lại hiện "iPhone (Not Trust) • iOS ?".
    """

    def make_app(self):
        steps = []
        messages = []
        labels = {}
        card = types.SimpleNamespace(
            info={"ios": "17.0", "name": "iPhone", "trusted": True},
            push_step=steps.append,
            set_pct=lambda pct: None,
            destroy=lambda: steps.append("DESTROYED"),
            grid_forget=lambda: None,
            update_trust_status=lambda trusted, info: steps.append(f"TRUST={trusted}"),
        )
        def make_label(name):
            return types.SimpleNamespace(config=lambda **kwargs: labels.__setitem__(name, kwargs.get("text")))

        label = types.SimpleNamespace(config=lambda **kwargs: None)
        app = types.SimpleNamespace(
            rows={"u1": card},
            lock=threading.Lock(),
            reboot_tracker=RebootTracker(),
            log=lambda udid, line, **kwargs: messages.append(line),
            _build_info=lambda udid, is_trusted=True: {"name": "iPhone (Not Trust)", "ios": "?", "trusted": is_trusted},
            _relayout_cards=lambda: None,
            _refresh_mascot_state=lambda dev_cnt, untrusted_cnt: None,
            lbl_dev_count=make_label("dev_count"),
            lbl_trust_count=label,
            lbl_untrust_count=label,
            lbl_log_dev_info=make_label("log_dev_info"),
            current_mode="RESTORE",
            steps=steps,
            messages=messages,
            labels=labels,
            card=card,
        )
        app._sync_cards = types.MethodType(BB_RB.App._sync_cards, app)
        return app

    def test_reboot_lock_survives_polls_while_device_is_still_plugged_in(self):
        """Catches the lock being cleared on the first poll, before the reboot even starts."""
        app = self.make_app()
        app.reboot_tracker.mark("u1", timeout=180.0)

        # iPhone chỉ rút ra sau ~10s, nên nhiều lượt poll vẫn thấy máy cắm & Trust.
        for _ in range(5):
            app._sync_cards(["u1"], {"u1": True})

        self.assertTrue(app.reboot_tracker.is_waiting("u1"))

    def test_card_is_kept_when_the_device_finally_reboots(self):
        """Catches the device card being destroyed mid-reboot and losing all progress state."""
        app = self.make_app()
        app.reboot_tracker.mark("u1", timeout=180.0)

        app._sync_cards(["u1"], {"u1": True})   # còn cắm, chưa reboot
        app._sync_cards([], {})                 # iPhone rút ra để reboot

        self.assertIn("u1", app.rows)
        self.assertNotIn("DESTROYED", app.steps)
        self.assertNotIn("Đã ngắt kết nối.", app.messages)

    def test_lock_is_released_only_after_a_real_disconnect_reconnect_cycle(self):
        """Catches the lock never clearing, permanently faking a trusted device."""
        app = self.make_app()
        app.reboot_tracker.mark("u1", timeout=180.0)

        app._sync_cards(["u1"], {"u1": True})
        app._sync_cards([], {})
        self.assertTrue(app.reboot_tracker.is_waiting("u1"))

        app._sync_cards(["u1"], {"u1": True})   # máy cắm lại và Trust thật
        self.assertFalse(app.reboot_tracker.is_waiting("u1"))

    def test_untrusted_reconnect_keeps_the_lock_until_trust_is_confirmed(self):
        """Catches a half-booted device being flagged Not Trust right after reboot."""
        app = self.make_app()
        app.reboot_tracker.mark("u1", timeout=180.0)

        app._sync_cards([], {})
        app._sync_cards(["u1"], {"u1": False})  # đã cắm lại nhưng chưa Trust xong

        self.assertTrue(app.reboot_tracker.is_waiting("u1"))
        self.assertNotIn("TRUST=False", app.steps)

    def test_unmarked_device_is_still_removed_on_a_normal_unplug(self):
        """Catches the fix suppressing genuine disconnect handling."""
        app = self.make_app()

        app._sync_cards([], {})

        self.assertNotIn("u1", app.rows)
        self.assertIn("Đã ngắt kết nối.", app.messages)

    def test_reboot_disconnect_and_reconnect_are_logged_once(self):
        """Catches the System Log hiding the post-restore USB disconnect/reconnect cycle."""
        app = self.make_app()
        app.reboot_tracker.mark("u1", timeout=180.0)

        app._sync_cards(["u1"], {"u1": True})
        app._sync_cards([], {})
        app._sync_cards([], {})
        app._sync_cards(["u1"], {"u1": True})

        disconnects = [m for m in app.messages if m.startswith("Đã ngắt kết nối")]
        reconnects = [m for m in app.messages if m.startswith("Đã kết nối lại")]
        self.assertEqual(len(disconnects), 1)
        self.assertEqual(len(reconnects), 1)

    def test_connected_count_reflects_usb_presence_during_reboot(self):
        """Catches the counter showing a rebooting (unplugged) iPhone as still connected."""
        app = self.make_app()
        app.reboot_tracker.mark("u1", timeout=180.0)

        app._sync_cards(["u1"], {"u1": True})
        self.assertEqual(app.labels["log_dev_info"], "1")

        app._sync_cards([], {})
        self.assertIn("u1", app.rows)
        self.assertEqual(app.labels["log_dev_info"], "0")
        self.assertEqual(app.labels["dev_count"], "Tổng: 0")

        app._sync_cards(["u1"], {"u1": True})
        self.assertEqual(app.labels["log_dev_info"], "1")

    def test_rebooting_card_is_hidden_from_grid_until_device_returns(self):
        """Catches the grid showing unplugged rebooting iPhones while the counter says fewer."""
        app = self.make_app()
        app.reboot_tracker.mark("u1", timeout=180.0)

        app._sync_cards(["u1"], {"u1": True})
        self.assertNotIn("u1", app._reboot_hidden_cards)

        app._sync_cards([], {})
        self.assertIn("u1", app.rows)
        self.assertIn("u1", app._reboot_hidden_cards)

        app._sync_cards(["u1"], {"u1": False})  # cắm lại, chưa Trust xong
        self.assertNotIn("u1", app._reboot_hidden_cards)

    def test_relayout_skips_hidden_cards_and_renumbers_slots(self):
        """Catches hidden rebooting cards still occupying grid slots."""
        events = []

        def make_card(name):
            return types.SimpleNamespace(
                set_slot=lambda n: events.append((name, "slot", n)),
                grid_forget=lambda: events.append((name, "forget")),
                grid=lambda **kw: events.append((name, "grid")),
            )

        app = types.SimpleNamespace(
            rows={"a": make_card("a"), "b": make_card("b"), "c": make_card("c")},
            _reboot_hidden_cards={"a"},
            grid_container=types.SimpleNamespace(columnconfigure=lambda *a, **k: None),
        )
        BB_RB.App._relayout_cards(app, cols=3)

        self.assertNotIn(("a", "grid"), events)
        self.assertIn(("b", "slot", 1), events)
        self.assertIn(("c", "slot", 2), events)

    def test_calculate_columns_minimum_is_four(self):
        """Lưới thiết bị tối thiểu luôn hiển thị 4 cột (thay vì 3 cột như trước)."""
        app = types.SimpleNamespace(_grid_cols=4, dev_canvas=types.SimpleNamespace(winfo_width=lambda: 0))
        # Chiều rộng nhỏ hoặc mặc định: tối thiểu luôn là 4 cột
        for w in (0, -1, 500, 800, 1180, 1300, 1550, 1740):
            cols = BB_RB.App._calculate_columns(app, width=w)
            self.assertEqual(cols, 4, f"Width {w} should give 4 columns, got {cols}")

        # Màn hình rộng Full HD (>= 1750px): 5 cột
        self.assertEqual(BB_RB.App._calculate_columns(app, width=1750), 5)
        self.assertEqual(BB_RB.App._calculate_columns(app, width=1920), 5)

        # Màn hình 2K/4K (>= 2200px): 6 cột
        self.assertEqual(BB_RB.App._calculate_columns(app, width=2200), 6)
        self.assertEqual(BB_RB.App._calculate_columns(app, width=2560), 6)

    def test_relayout_cards_four_columns_fourteen_devices(self):
        """14 thiết bị xếp 4 cột chỉ chiếm 4 hàng (thay vì 5 hàng bị tràn màn hình)."""
        grid_positions = {}

        def make_card(name):
            return types.SimpleNamespace(
                set_slot=lambda n: None,
                grid_forget=lambda: None,
                grid=lambda row, column, **kw: grid_positions.update({name: (row, column)}),
            )

        rows = {f"dev_{i:02d}": make_card(f"dev_{i:02d}") for i in range(1, 15)}
        app = types.SimpleNamespace(
            rows=rows,
            _reboot_hidden_cards=set(),
            _calculate_columns=lambda: 4,
            grid_container=types.SimpleNamespace(columnconfigure=lambda *a, **k: None),
        )
        BB_RB.App._relayout_cards(app)

        self.assertEqual(app._grid_cols, 4)
        self.assertEqual(len(grid_positions), 14)
        # Các cột từ 0 đến 3
        max_col = max(c for r, c in grid_positions.values())
        max_row = max(r for r, c in grid_positions.values())
        self.assertEqual(max_col, 3)  # 4 cột: 0, 1, 2, 3
        self.assertEqual(max_row, 3)  # 4 hàng: row 0, 1, 2, 3
        self.assertEqual(grid_positions["dev_01"], (0, 0))
        self.assertEqual(grid_positions["dev_04"], (0, 3))
        self.assertEqual(grid_positions["dev_05"], (1, 0))
        self.assertEqual(grid_positions["dev_14"], (3, 1))


class AvailableDevicesTests(unittest.TestCase):
    """Thao tác hàng loạt không được chạy vào máy đang reboot / đã rút ra (thẻ ẩn)."""

    def make_app(self, store_root=None):
        messages = []

        def card(name):
            return types.SimpleNamespace(info={"name": name, "ios": "26.6.1", "ios_t": (26, 6, 1), "trusted": True})

        app = types.SimpleNamespace(
            rows={"ready": card("Ready"), "rebooting": card("Rebooting"), "hidden": card("Hidden")},
            reboot_tracker=RebootTracker(),
            _reboot_hidden_cards={"hidden"},
            log=lambda udid, line, **kwargs: messages.append(line),
            messages=messages,
            _require_license=lambda: True,
            _save_settings_from_ui=lambda: None,
            var_active_store=types.SimpleNamespace(get=lambda: "A"),
            var_auto_webclip_after_restore=types.SimpleNamespace(get=lambda: False),
            var_custom_webclip_link=types.SimpleNamespace(get=lambda: ""),
            lbl_path_a=types.SimpleNamespace(cget=lambda key: store_root or ""),
            lbl_path_b=types.SimpleNamespace(cget=lambda key: ""),
            pending_restore_map=[],
            shown=[],
        )
        app.reboot_tracker.mark("rebooting", timeout=135.0)
        app.reboot_tracker.mark("hidden", timeout=135.0)
        app._show_confirm_frame = lambda items: app.shown.extend(items)
        app._available_udids = types.MethodType(BB_RB.App._available_udids, app)
        return app

    def test_available_udids_excludes_rebooting_and_hidden_devices(self):
        """Catches batch actions targeting phones that are rebooting or already unplugged."""
        app = self.make_app()

        self.assertEqual(app._available_udids(), ["ready"])
        self.assertTrue(any("Bỏ qua 2 máy" in m for m in app.messages))

    def test_restore_allocation_skips_previous_batch_still_rebooting(self):
        """Catches ghost cards of the previous batch reserving backups in the restore plan."""
        with tempfile.TemporaryDirectory() as root:
            for name in ("47_iPhone", "48_iPhone", "49_iPhone"):
                make_backup(root, name=name)
            app = self.make_app(store_root=root)

            BB_RB.App.start_restore_all(app)

        self.assertEqual([udid for udid, _ in app.pending_restore_map], ["ready"])
        self.assertEqual([item["folder_name"] for item in app.shown], ["47_iPhone"])


class BackupAllocationOrderTests(unittest.TestCase):
    """Restore phải lấy backup theo số thứ tự đầu tên thư mục từ bé đến lớn."""

    def make_store(self, root, names_and_dates):
        for name, last_dt in names_and_dates:
            path = make_backup(root, name=name)
            if last_dt is not None:
                info_path = Path(path, "Info.plist")
                with open(info_path, "rb") as stream:
                    info = plistlib.load(stream)
                info["Last Backup Date"] = last_dt
                with open(info_path, "wb") as stream:
                    plistlib.dump(info, stream)

    def test_numeric_prefix_order_beats_windows_lexical_order(self):
        """Catches 100_iPhone being picked before 43_iPhone (NTFS sorts '1' < '4')."""
        with tempfile.TemporaryDirectory() as root:
            self.make_store(root, [("100_iPhone", None), ("43_iPhone", None), ("9_iPhone", None), ("44_iPhone", None)])

            names = [bk["folder_name"] for bk in BB_RB.list_valid_backups(root)]

        self.assertEqual(names, ["9_iPhone", "43_iPhone", "44_iPhone", "100_iPhone"])

    def test_numeric_prefix_order_beats_older_backup_date(self):
        """Catches a returned/imported backup with an old date jumping ahead of smaller numbers."""
        with tempfile.TemporaryDirectory() as root:
            self.make_store(root, [
                ("43_iPhone", datetime(2026, 10, 5)),
                ("80_iPhone", datetime(2026, 1, 1)),
            ])

            names = [bk["folder_name"] for bk in BB_RB.list_valid_backups(root)]

        self.assertEqual(names, ["43_iPhone", "80_iPhone"])

    def test_unnumbered_folders_follow_numbered_ones_by_backup_date(self):
        """Catches unnumbered backups being picked before the numbered sequence."""
        with tempfile.TemporaryDirectory() as root:
            self.make_store(root, [
                ("Phoi_moi", datetime(2026, 2, 1)),
                ("Phoi_cu", datetime(2026, 1, 1)),
                ("50_iPhone", datetime(2026, 9, 1)),
            ])

            names = [bk["folder_name"] for bk in BB_RB.list_valid_backups(root)]

        self.assertEqual(names, ["50_iPhone", "Phoi_cu", "Phoi_moi"])


class HourlyRestoreUiTests(unittest.TestCase):
    def test_performance_card_theme_matches_the_approved_navy_cyan_design(self):
        """Catches the refreshed performance widget drifting back to the old gray styling."""
        theme = BB_RB.performance_card_theme()

        self.assertEqual("#0F172A", theme["surface"])
        self.assertEqual("#38BDF8", theme["cyan"])
        self.assertEqual("#FACC15", theme["amber"])
        self.assertEqual("#083344", theme["time_badge"])

    def test_device_cards_keep_the_standard_square_frame_style(self):
        """Catches a rounded-corner wrapper being left on the device cards."""
        self.assertIs(BB_RB.tk.Frame, BB_RB.DeviceCard.__bases__[0])

    def test_high_performance_star_profiles_keep_the_badge_background_transparent(self):
        """Catches sparkle styling reintroducing a coloured panel or border behind the stars."""
        four_star = BB_RB.performance_star_glow_profile(4, tick=0)
        five_star = BB_RB.performance_star_glow_profile(5, tick=0)

        self.assertEqual("glow", four_star["mode"])
        self.assertEqual("sparkle", five_star["mode"])
        self.assertNotEqual(four_star["star_color"], five_star["star_color"])
        self.assertEqual(BB_RB.performance_card_theme()["surface"], four_star["halo_color"])
        self.assertEqual(BB_RB.performance_card_theme()["surface"], five_star["halo_color"])
        self.assertEqual(0, four_star["border_width"])
        self.assertEqual(0, five_star["border_width"])

    def test_five_star_rating_applies_sparkle_without_a_badge_panel(self):
        """Catches five-star sparkle bringing back a background or outline around the stars."""
        class Widget:
            def __init__(self):
                self.values = {}

            def config(self, **kwargs):
                self.values.update(kwargs)

        app = types.SimpleNamespace(
            lbl_stat_hour_rating=Widget(),
            rating_box=Widget(),
            _performance_glow_tick=0,
        )

        BB_RB.App._apply_performance_star_style(app, 5)

        self.assertEqual("#FDE68A", app.lbl_stat_hour_rating.values["fg"])
        self.assertEqual(BB_RB.performance_card_theme()["surface"], app.rating_box.values["bg"])
        self.assertEqual(0, app.rating_box.values["highlightthickness"])

    def test_perf_dot_pulses_during_animate_glow(self):
        """Catches the live performance dot indicator failing to animate."""
        drawn = []
        class MockCanvas:
            def delete(self, tag):
                pass
            def create_oval(self, *coords, **kwargs):
                drawn.append(kwargs)

        scheduled = []
        app = types.SimpleNamespace(
            perf_dot=MockCanvas(),
            lbl_stat_hour_rating=types.SimpleNamespace(config=lambda **kw: None),
            lbl_stat_hour_rating_empty=types.SimpleNamespace(config=lambda **kw: None),
            rating_box=types.SimpleNamespace(config=lambda **kw: None),
            _performance_glow_tick=0,
            _performance_star_count=5,
            _animate_performance_star_glow=lambda: None,
            after=lambda delay, func: scheduled.append((delay, func)),
        )

        BB_RB.App._animate_performance_star_glow(app)

        self.assertEqual(1, len(drawn))
        self.assertEqual("#38BDF8", drawn[0]["fill"])
        self.assertEqual(1, len(scheduled))
        self.assertEqual(850, scheduled[0][0])

    def test_successful_restore_is_recorded_in_the_current_clock_hour(self):
        """Catches successful restores updating only the daily total, not the hourly bucket."""
        app = types.SimpleNamespace(
            restore_done_count=0,
            daily_restore_date="2026-09-08",
            daily_restore_count=12,
            hourly_restore_stats=HourlyRestoreStats("2026-09-08", {"09": 4}),
            _save_daily_restore_stats=lambda: None,
            _update_restore_counter=lambda: None,
            _on_store_switch=lambda: None,
        )

        with patch.object(BB_RB, "datetime") as clock:
            clock.now.return_value = datetime(2026, 9, 8, 10, 25)
            BB_RB.App._count_restore_done(app)

        self.assertEqual(13, app.daily_restore_count)
        self.assertEqual({"09": 4, "10": 1}, app.hourly_restore_stats.snapshot())

    def test_hourly_counts_are_persisted_with_the_daily_total(self):
        """Catches restarting the app erasing the hourly comparison data."""
        with tempfile.TemporaryDirectory() as temp_dir:
            settings_path = Path(temp_dir, "settings.json")
            settings_path.write_text(json.dumps({"storeA": "A"}), encoding="utf-8")
            app = types.SimpleNamespace(
                daily_restore_date="2026-09-08",
                daily_restore_count=212,
                hourly_restore_stats=HourlyRestoreStats(
                    "2026-09-08", {"09": 100, "10": 112}
                ),
                last_json_mtime=0,
            )

            with patch.object(BB_RB, "SETTINGS_FP", str(settings_path)):
                BB_RB.App._save_daily_restore_stats(app)

            saved = json.loads(settings_path.read_text(encoding="utf-8"))
            self.assertEqual("2026-09-08", saved["hourlyRestoreDate"])
            self.assertEqual({"09": 100, "10": 112}, saved["hourlyRestoreCounts"])

    def test_transferred_counter_survives_app_restart(self):
        """Catches the Tổng kho / Đã chuyển / Còn lại stats resetting to 0 after reopening the app."""
        with tempfile.TemporaryDirectory() as temp_dir:
            settings_path = Path(temp_dir, "settings.json")
            settings_path.write_text(json.dumps({"storeA": "A"}), encoding="utf-8")
            app = types.SimpleNamespace(
                restore_done_count=17,
                daily_restore_date="2026-09-08",
                daily_restore_count=20,
                hourly_restore_stats=HourlyRestoreStats("2026-09-08", {}),
                last_json_mtime=0,
            )

            with patch.object(BB_RB, "SETTINGS_FP", str(settings_path)):
                BB_RB.App._save_daily_restore_stats(app)

            saved = json.loads(settings_path.read_text(encoding="utf-8"))
            self.assertEqual(17, saved["restoreDoneCount"])

    def test_daily_total_resets_on_new_day_even_with_persisted_transfer_counter(self):
        """Catches yesterday's Tổng hôm nay coming back via the persisted Đã chuyển counter."""
        app = types.SimpleNamespace(
            restore_done_count=0,
            daily_restore_date="2026-09-09",
            daily_restore_count=0,
        )
        data = {"restoreDoneCount": 1000, "dailyRestoreDate": "2026-09-08", "dailyRestoreCount": 1000}

        BB_RB.App._load_daily_restore_from_settings(app, data, "2026-09-09")

        self.assertEqual(1000, app.restore_done_count)
        self.assertEqual(0, app.daily_restore_count)
        self.assertEqual("2026-09-09", app.daily_restore_date)

    def test_daily_total_same_day_uses_saved_count_not_transfer_counter(self):
        """Catches a manual daily reset being undone by the larger Đã chuyển counter."""
        app = types.SimpleNamespace(
            restore_done_count=0,
            daily_restore_date="2026-09-09",
            daily_restore_count=0,
        )
        data = {"restoreDoneCount": 500, "dailyRestoreDate": "2026-09-09", "dailyRestoreCount": 3}

        BB_RB.App._load_daily_restore_from_settings(app, data, "2026-09-09")

        self.assertEqual(3, app.daily_restore_count)

    def test_counter_labels_show_hour_range_count_rating_and_daily_total(self):
        """Catches the new hourly evaluation being calculated but not shown to the operator."""
        class Label:
            def __init__(self):
                self.values = {}

            def config(self, **kwargs):
                self.values.update(kwargs)

        app = types.SimpleNamespace(
            restore_done_count=8,
            daily_restore_date="2026-09-08",
            daily_restore_count=212,
            hourly_restore_stats=HourlyRestoreStats("2026-09-08", {"10": 110}),
            lbl_stat_hour_window=Label(),
            lbl_stat_hour_count=Label(),
            lbl_stat_hour_rating=Label(),
            lbl_stat_hour_rating_empty=Label(),
            lbl_stat_daily_restore_value=Label(),
        )

        with patch.object(BB_RB, "datetime") as clock:
            clock.now.return_value = datetime(2026, 9, 8, 10, 30)
            BB_RB.App._update_restore_counter(app)

        self.assertEqual("10:00–10:59", app.lbl_stat_hour_window.values["text"])
        self.assertEqual("110 máy", app.lbl_stat_hour_count.values["text"])
        self.assertEqual("★★★", app.lbl_stat_hour_rating.values["text"])
        self.assertEqual("☆☆", app.lbl_stat_hour_rating_empty.values["text"])
        self.assertEqual("212", app.lbl_stat_daily_restore_value.values["text"])

    def test_reset_confirmation_can_preserve_existing_statistics(self):
        """Catches an accidental click erasing daily and hourly production immediately."""
        calls = []
        app = types.SimpleNamespace(
            _reset_daily_restore_counter=lambda: calls.append("reset")
        )

        with patch.object(BB_RB.messagebox, "askyesno", return_value=False):
            BB_RB.App._confirm_reset_daily_restore_counter(app)

        self.assertEqual([], calls)

    def test_hourly_history_is_available_to_the_operator(self):
        """Catches retained hourly buckets having no user-visible comparison view."""
        app = types.SimpleNamespace(
            hourly_restore_stats=HourlyRestoreStats(
                "2026-09-08", {"09": 90, "10": 135}
            )
        )

        with patch.object(BB_RB.messagebox, "showinfo") as shown:
            BB_RB.App._show_hourly_restore_history(app)

        message = shown.call_args.args[1]
        self.assertIn("09:00–09:59  •  90 máy  •  CHƯA ĐẠT", message)
        self.assertIn("10:00–10:59  •  135 máy  •  XUẤT SẮC", message)
        self.assertIn("★☆☆☆☆  Dưới 100 máy/giờ  •  Chưa đạt", message)
        self.assertIn("★★☆☆☆  100–109 máy/giờ  •  Đạt", message)
        self.assertIn("★★★★★  130–134: Rất tốt  •  Từ 135: Xuất sắc", message)


class PipelineTruthTests(unittest.TestCase):
    def run_activate(self, app, capture_results, runner_results, set_language=False):
        runner = _FakeProcessRunner(runner_results)
        with patch.object(BB_RB, "which_tool", return_value="tool.exe"), patch.object(
            BB_RB, "_fixed_ios_exe", return_value="ios.exe"
        ), patch.object(BB_RB, "_ios_usable", return_value=(True, "ios.exe")), patch.object(
            BB_RB, "PROCESS_RUNNER", runner
        ), patch.object(
            BB_RB, "pair_validate", return_value=True
        ), patch.object(BB_RB.time, "sleep"), patch.object(
            BB_RB, "run_capture", side_effect=capture_results
        ):
            result = BB_RB.App._batch_activate_worker(
                app,
                "TEST-UDID",
                set_language=set_language,
                language_preset="ja_JP|ja",
            )
        return result, runner

    def make_app(self, set_language=False):
        app = make_worker_app()
        app.var_set_lang_after_active = _Value(set_language)
        app.var_lang_locale = _Value("ja_JP|ja")
        app.operations = BB_RB.OperationRegistry()
        return app

    def test_batch_activate_fails_when_skip_setup_fails(self):
        """Catches a failed Skip Setup being reported as a fully activated iPhone."""
        app = self.make_app()

        result, runner = self.run_activate(
            app,
            capture_results=[(0, "activated"), (0, "Activated")],
            runner_results=[cmd_result(1, "A cloud configuration is already present on this device")],
        )

        self.assertFalse(result)
        self.assertEqual(1, len(runner.commands))
        self.assertTrue(any("thất bại" in str(args).lower() for args, _ in app.messages))
        self.assertFalse(
            any("hoàn tất thành công" in str(args).lower() for args, _ in app.messages)
        )

    def test_batch_activate_fails_when_tool_is_missing(self):
        """Catches a missing ios.exe on a new machine passing as success."""
        app = self.make_app()

        with patch.object(BB_RB, "which_tool", return_value=None), patch.object(
            BB_RB, "_ios_usable", return_value=(False, "Không tìm thấy ios.exe")
        ):
            result = BB_RB.App._batch_activate_worker(app, "TEST-UDID")

        self.assertFalse(result)
        self.assertTrue(
            any("thiếu công cụ bắt buộc" in str(args).lower() for args, _ in app.messages)
        )

    def test_batch_activate_fails_when_device_stays_unactivated(self):
        """Catches ideviceactivation exiting zero while the iPhone is still unactivated."""
        app = self.make_app()

        result, runner = self.run_activate(
            app,
            capture_results=[(0, "activation ok"), (0, "Unactivated")],
            runner_results=[],
        )

        self.assertFalse(result)
        self.assertEqual([], runner.commands)
        self.assertTrue(
            any("vẫn ở trạng thái unactivated" in str(args).lower() for args, _ in app.messages)
        )

    def test_unconfirmed_skip_setup_is_not_reported_as_success(self):
        """Catches a Skip Setup timeout being logged as a finished activation."""
        app = self.make_app()

        result, _ = self.run_activate(
            app,
            capture_results=[(0, "activated"), (0, "Activated"), (0, "Activated")],
            runner_results=[cmd_result(-1, "", timed_out=True, error="Command timed out")] * 3,
        )

        self.assertFalse(result)
        self.assertTrue(
            any("không có phản hồi xác nhận" in str(args).lower() for args, _ in app.messages)
        )
        self.assertFalse(
            any("hoàn tất thành công" in str(args).lower() for args, _ in app.messages)
        )

    def test_skip_timeout_keeps_output_and_does_not_replay_or_set_language(self):
        app = self.make_app(set_language=True)
        partial = 'device is activated:true\nget cloud config\nprofile write started'
        result, runner = self.run_activate(
            app,
            capture_results=[(0, "activated"), (0, "Activated"), (0, "Activated")],
            runner_results=[cmd_result(-1, partial, timed_out=True)],
            set_language=True,
        )
        self.assertFalse(result)
        self.assertEqual(1, len(runner.commands))
        self.assertTrue(any(partial in args[1] for args, _ in app.messages))
        self.assertFalse(any("hoàn tất thành công" in str(args) for args, _ in app.messages))

    def test_skip_nonzero_exit_with_ok_text_is_failure(self):
        app = self.make_app()
        result, runner = self.run_activate(
            app, [(0, "activated"), (0, "Activated")],
            [cmd_result(1, 'previous response: "ok"; failed setting cloud config')],
        )
        self.assertFalse(result)
        self.assertEqual(1, len(runner.commands))

    def test_skip_retries_preparation_connection_failure_after_readiness_check(self):
        app = self.make_app()
        result, runner = self.run_activate(
            app,
            [(0, "activated"), (0, "Activated"), (0, "Activated"), (0, "Activated")],
            [cmd_result(1, 'could not connect to lockdownd'), cmd_result(0, 'ok')],
        )
        self.assertTrue(result)
        self.assertEqual(2, len(runner.commands))

    def test_skip_does_not_retry_when_readiness_is_unknown(self):
        app = self.make_app()
        result, runner = self.run_activate(
            app, [(0, "activated"), (0, "Activated"), (1, "disconnected")],
            [cmd_result(1, 'could not connect to lockdownd')],
        )
        self.assertFalse(result)
        self.assertEqual(1, len(runner.commands))

    def test_skip_does_not_replay_after_preparation_started(self):
        app = self.make_app()
        result, runner = self.run_activate(
            app, [(0, "activated"), (0, "Activated")],
            [cmd_result(1, 'device is activated:true\nget cloud config\nfailed to connect')],
        )
        self.assertFalse(result)
        self.assertEqual(1, len(runner.commands))

    def test_skip_retry_reports_latest_error_and_stops_language(self):
        app = self.make_app(set_language=True)
        result, runner = self.run_activate(
            app, [(0, "activated"), (0, "Activated"), (0, "Activated")],
            [cmd_result(1, 'could not connect'),
             cmd_result(1, 'A cloud configuration is already present on this device')],
            set_language=True,
        )
        self.assertFalse(result)
        self.assertEqual(2, len(runner.commands))
        self.assertTrue(any('THẤT BẠI (A cloud configuration' in str(args)
                            for args, _ in app.messages))
        self.assertFalse(any('không có phản hồi xác nhận' in str(args)
                             for args, _ in app.messages))

    def test_batch_activate_succeeds_when_only_language_step_fails(self):
        """Catches a failed language command blocking an otherwise activated device."""
        app = self.make_app(set_language=True)

        result, _ = self.run_activate(
            app,
            capture_results=[(0, "activated"), (0, "Activated"), (0, "Activated")],
            runner_results=[cmd_result(0, "ok"), cmd_result(9, "language failed")],
            set_language=True,
        )

        self.assertTrue(result)
        self.assertTrue(
            any("lệnh đổi ngôn ngữ đã gửi" in str(args).lower() for args, _ in app.messages)
        )

    def test_webclip_with_no_devices_returns_cleanly(self):
        """Catches the removed refresh() method being called from a worker."""
        app = make_worker_app()
        app._post_ui = lambda callback, *args, **kwargs: None

        with patch.object(BB_RB, "_ios_usable", return_value=(True, "ios.exe")):
            result = BB_RB.App._push_webclip_all(app, (("Test", "https://example.com"),))

        self.assertFalse(result)


class MascotStateTests(unittest.TestCase):
    def test_work_state_takes_priority_over_connection_warnings(self):
        self.assertEqual(
            "restore",
            BB_RB.App._resolve_mascot_state({"u1": "restore"}, 10, 1),
        )
        self.assertEqual(
            "activate",
            BB_RB.App._resolve_mascot_state({"u1": "activate"}, 10, 0),
        )
        self.assertEqual(
            "reboot",
            BB_RB.App._resolve_mascot_state({"u1": "auto_activate"}, 0, 0, True),
        )

    def test_idle_and_alert_states_follow_connected_devices(self):
        self.assertEqual("idle_empty", BB_RB.App._resolve_mascot_state({}, 0, 0))
        self.assertEqual("idle_ready", BB_RB.App._resolve_mascot_state({}, 10, 0))
        self.assertEqual("alert", BB_RB.App._resolve_mascot_state({}, 10, 2))

    def test_idle_animation_has_a_visible_four_pixel_peak(self):
        """Catches Astro's floating motion becoming too subtle to notice."""
        moves = []
        canvas = types.SimpleNamespace(
            move=lambda *args: moves.append(args),
            itemconfigure=lambda *args, **kwargs: None,
        )
        bot = types.SimpleNamespace(
            winfo_exists=lambda: True,
            tick=7,
            _bob=0,
            state="idle_ready",
            STATE_STYLES=BB_RB.AstroBotCompanion.STATE_STYLES,
            canvas=canvas,
            status_dot=types.SimpleNamespace(itemconfigure=lambda *args, **kwargs: None),
            dot_id=1,
            after=lambda *args, **kwargs: None,
            _animate_loop=lambda: None,
        )
        bot._shade = types.MethodType(BB_RB.AstroBotCompanion._shade, bot)

        BB_RB.AstroBotCompanion._animate_loop(bot)

        self.assertEqual(("robot", 0, 4), moves[0])

    def test_robot_stays_inside_canvas_at_both_animation_extremes(self):
        """Catches Astro's antenna or feet being clipped while floating."""
        root = BB_RB.tk.Tk()
        root.withdraw()
        try:
            bot = BB_RB.AstroBotCompanion(root)
            top = bot.canvas.bbox("robot")[1]
            bottom = bot.canvas.bbox("robot")[3]
            canvas_height = int(bot.canvas.cget("height"))

            self.assertGreaterEqual(top - 4, 0)
            self.assertLessEqual(bottom + 4, canvas_height)
        finally:
            root.destroy()

    def _make_bot(self):
        root = BB_RB.tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        return BB_RB.AstroBotCompanion(root)

    def test_all_operation_kinds_map_to_dedicated_states(self):
        """Catches Dev Mode, Reset or Update Blocker still rendering Astro as idle."""
        cases = {
            "restore": "restore",
            "activate": "activate",
            "language": "activate",
            "webclip": "activate",
            "backup": "backup",
            "devmode": "devmode",
            "clear_crashlog": "crashlog",
            "block_update": "noota",
            "unblock_update": "noota",
            "erase": "erase",
            "shutdown": "shutdown",
            "reboot": "power",
            "auto_activate": "reboot",
        }
        for kind, expected in cases.items():
            with self.subTest(kind=kind):
                self.assertEqual(expected, BB_RB.App._resolve_mascot_state({"u1": kind}, 5, 0))

    def test_erase_outranks_restore_and_untrusted_warning(self):
        """Catches the destructive wipe being hidden behind a running restore."""
        self.assertEqual(
            "erase",
            BB_RB.App._resolve_mascot_state({"u1": "erase", "u2": "restore"}, 5, 3),
        )

    def test_every_state_has_color_and_non_empty_variants(self):
        """Catches a new state shipping without a colour or a message."""
        for state, (color, variants) in BB_RB.AstroBotCompanion.STATE_STYLES.items():
            with self.subTest(state=state):
                self.assertRegex(color, r"^#[0-9A-Fa-f]{6}$")
                self.assertTrue(variants)
                for line in variants:
                    self.assertTrue(line.strip())

    def test_message_rotates_between_variants(self):
        """Catches Astro repeating one sentence forever while idle."""
        bot = self._make_bot()
        bot.set_state("idle_ready", count=3, progress=0)
        first = bot.message.cget("text")

        bot._rotate_message()

        second = bot.message.cget("text")
        self.assertNotEqual(first, second)
        self.assertIn("3", second)

    def test_poke_message_survives_poll_refresh(self):
        """Catches the click joke being wiped by the next poll refresh."""
        bot = self._make_bot()
        bot.set_state("idle_ready", count=2, progress=0)

        bot._poke()
        poked = bot.message.cget("text")
        self.assertIn(poked, BB_RB.AstroBotCompanion.POKE_LINES)

        bot.set_state("idle_ready", count=5, progress=0)
        self.assertEqual(poked, bot.message.cget("text"))

        bot._poke_until = 0.0
        bot.set_state("idle_ready", count=5, progress=0)
        self.assertNotIn(bot.message.cget("text"), BB_RB.AstroBotCompanion.POKE_LINES)

    def test_new_state_animations_stay_inside_canvas(self):
        """Catches the per-state effects drawing outside Astro's canvas."""
        root = BB_RB.tk.Tk()
        root.withdraw()
        try:
            bot = BB_RB.AstroBotCompanion(root)
            canvas_height = int(bot.canvas.cget("height"))
            canvas_width = int(bot.canvas.cget("width"))

            for state in BB_RB.AstroBotCompanion.ANIMATED_STATES:
                bot.set_state(state, count=2, progress=40)
                for tick in (1, 5, 11, 23):
                    bot.tick = tick
                    for bob in (-4, 0, 4):
                        bot._bob = bob
                        bot._draw_eyes()
                        bot._draw_state_effect()
                        left, top, right, bottom = bot.canvas.bbox("robot")
                        with self.subTest(state=state, tick=tick, bob=bob):
                            self.assertGreaterEqual(left, 0)
                            self.assertLessEqual(right, canvas_width)
                            self.assertGreaterEqual(top, 0)
                            self.assertLessEqual(bottom, canvas_height)
        finally:
            root.destroy()


class _ImmediateThread:
    def __init__(self, *, target, args=(), daemon=None, **kwargs):
        self.target = target
        self.args = args

    def start(self):
        self.target(*self.args)


class AutoActivateBatchTests(unittest.TestCase):
    def make_app(self):
        messages = []
        app = types.SimpleNamespace(
            lock=threading.Lock(),
            active_restores=set(),
            active_activates=set(),
            auto_activate_queue=[],
            auto_activate_batch_active=False,
            operations=BB_RB.OperationRegistry(),
            log=lambda *args, **kwargs: messages.append((args, kwargs)),
            _update_card_step=lambda *args, **kwargs: None,
            _set_mascot_state=lambda *args, **kwargs: None,
            messages=messages,
        )
        app._run_auto_activate_batch = types.MethodType(BB_RB.App._run_auto_activate_batch, app)
        app._start_auto_activate_batch_if_ready = types.MethodType(
            BB_RB.App._start_auto_activate_batch_if_ready, app
        )
        app._auto_activate_launch = types.MethodType(BB_RB.App._auto_activate_launch, app)
        return app

    def test_auto_activate_waits_for_full_restore_batch_then_runs_batch_worker(self):
        """Catches Auto Activate starting one device while another restore is still running."""
        app = self.make_app()
        app.active_restores.add("still-restoring")
        app.operations.begin("u1", "auto_activate")
        app.operations.begin("u2", "auto_activate")
        calls = []
        app._batch_activate_worker = lambda *args, **kwargs: calls.append((args, kwargs))

        BB_RB.App._queue_auto_activate(app, "u1", True, "ja_JP|ja", True)
        BB_RB.App._queue_auto_activate(app, "u2", True, "ja_JP|ja", True)

        with patch.object(BB_RB.threading, "Thread", _ImmediateThread), patch.object(
            BB_RB.time, "sleep"
        ), patch.object(BB_RB, "get_connected_udids", return_value=["u1", "u2"]), patch.object(
            BB_RB, "ideviceinfo_k", return_value="iPhone"
        ), patch.object(BB_RB, "pair_validate", return_value=True), patch.object(
            BB_RB, "AUTO_ACTIVATE_SETTLE_SECONDS", 0
        ), patch.object(BB_RB, "AUTO_ACTIVATE_STABLE_SAMPLES", 1):
            self.assertFalse(BB_RB.App._start_auto_activate_batch_if_ready(app))
            self.assertEqual([], calls)

            app.active_restores.clear()
            self.assertTrue(BB_RB.App._start_auto_activate_batch_if_ready(app))

        self.assertEqual(["u1", "u2"], [args[0] for args, _ in calls])
        self.assertTrue(all(args[3] for args, _ in calls))
        self.assertTrue(all(args[4] == "activate" for args, _ in calls))

    def test_auto_activate_runs_ready_devices_without_blocking_the_whole_batch(self):
        """Catches one disconnected iPhone preventing ready phones from using the manual Batch pipeline."""
        app = self.make_app()
        app.operations.begin("u1", "auto_activate")
        app.operations.begin("u2", "auto_activate")
        calls = []
        app._batch_activate_worker = lambda *args, **kwargs: calls.append((args, kwargs))

        BB_RB.App._queue_auto_activate(app, "u1", False, "ja_JP|ja", True)
        BB_RB.App._queue_auto_activate(app, "u2", False, "ja_JP|ja", True)

        with patch.object(BB_RB.threading, "Thread", _ImmediateThread), patch.object(
            BB_RB.time, "sleep"
        ), patch.object(BB_RB, "get_connected_udids", return_value=["u1"]), patch.object(
            BB_RB, "ideviceinfo_k", return_value="iPhone"
        ), patch.object(BB_RB, "pair_validate", return_value=True), patch.object(
            BB_RB, "AUTO_ACTIVATE_SETTLE_SECONDS", 0
        ), patch.object(BB_RB, "AUTO_ACTIVATE_READY_CHECKS", 1), patch.object(
            BB_RB, "AUTO_ACTIVATE_STABLE_SAMPLES", 1
        ):
            self.assertTrue(BB_RB.App._start_auto_activate_batch_if_ready(app))

        self.assertEqual(["u1"], [args[0] for args, _ in calls])
        self.assertEqual({"u1": "activate"}, app.operations.snapshot())
        self.assertTrue(any("Không thấy lại 1 máy" in str(args) for args, _ in app.messages))

    def test_auto_activate_revalidates_pairing_before_running_pipeline(self):
        """Catches Auto Activate skipping the re-pair that a fresh PC needs after restore."""
        app = self.make_app()
        app.operations.begin("u1", "auto_activate")
        calls = []
        app._batch_activate_worker = lambda *args, **kwargs: calls.append((args, kwargs))

        with patch.object(BB_RB.time, "sleep"), patch.object(
            BB_RB, "ideviceinfo_k", return_value="iPhone"
        ), patch.object(BB_RB, "pair_validate", return_value=True) as paired:
            app._auto_activate_launch("u1", False, "ja_JP|ja", True)

        self.assertEqual(1, paired.call_count)
        self.assertEqual("u1", paired.call_args.args[0])
        self.assertEqual(["u1"], [args[0] for args, _ in calls])
        self.assertEqual("activate", calls[0][0][4])
        self.assertEqual({"u1": "activate"}, app.operations.snapshot())

    def test_auto_activate_after_restore_pushes_webclip_before_activate(self):
        """Catches 'Tạo Web App + Activate sau Restore' skipping the profile push."""
        app = self.make_app()
        app.operations.begin("u1", "auto_activate")
        calls = []
        pushed = []
        app._batch_activate_worker = lambda *args, **kwargs: calls.append((args, kwargs))
        app._push_webclip_profile = lambda udid, webclips: pushed.append((udid, webclips)) or True
        webclips = (("LINKM.SITE", "https://linkm.site/"), ("EXAMPLE.COM", "https://example.com/"))

        with patch.object(BB_RB.time, "sleep"), patch.object(
            BB_RB, "ideviceinfo_k", return_value="iPhone"
        ), patch.object(BB_RB, "pair_validate", return_value=True):
            app._auto_activate_launch(
                "u1", False, "ja_JP|ja", True, webclips,
            )

        self.assertEqual([("u1", webclips)], pushed)
        self.assertEqual(["u1"], [args[0] for args, _ in calls])
        self.assertEqual("activate", calls[0][0][4])
        self.assertEqual({"u1": "activate"}, app.operations.snapshot())

    def test_auto_activate_still_runs_when_webclip_push_fails(self):
        """Catches a failed profile push blocking the activation of a restored device."""
        app = self.make_app()
        app.operations.begin("u1", "auto_activate")
        calls = []
        app._batch_activate_worker = lambda *args, **kwargs: calls.append((args, kwargs))
        app._push_webclip_profile = lambda udid, webclips: False

        with patch.object(BB_RB.time, "sleep"), patch.object(
            BB_RB, "ideviceinfo_k", return_value="iPhone"
        ), patch.object(BB_RB, "pair_validate", return_value=True):
            app._auto_activate_launch(
                "u1", False, "ja_JP|ja", True, (("LINKM.SITE", "https://linkm.site/"),),
            )

        self.assertEqual(["u1"], [args[0] for args, _ in calls])
        self.assertEqual({"u1": "activate"}, app.operations.snapshot())

    def test_auto_activate_batch_forwards_webclip_job_to_launch(self):
        app = self.make_app()
        app.operations.begin("u1", "auto_activate")
        launches = []
        app._auto_activate_launch = lambda *args, **kwargs: launches.append(args)
        webclips = (("LINKM.SITE", "https://linkm.site/"), ("EXAMPLE.COM", "https://example.com/"))
        BB_RB.App._queue_auto_activate(app, "u1", True, "ja_JP|ja", True, webclips)
        jobs = list(app.auto_activate_queue)
        app.auto_activate_queue.clear()

        with patch.object(BB_RB.threading, "Thread", _ImmediateThread), patch.object(
            BB_RB.time, "sleep"
        ), patch.object(BB_RB, "get_connected_udids", return_value=["u1"]), patch.object(
            BB_RB, "AUTO_ACTIVATE_SETTLE_SECONDS", 0
        ), patch.object(BB_RB, "AUTO_ACTIVATE_STABLE_SAMPLES", 1):
            BB_RB.App._run_auto_activate_batch(app, jobs)

        self.assertEqual(
            [("u1", True, "ja_JP|ja", True, webclips, False)],
            launches,
        )

    def test_parse_any_percent_filters_subfile_transfers(self):
        """Catches sub-file transfer progress corrupting overall restore/backup percentage."""
        app = types.SimpleNamespace()

        # Overall progress lines from idevicebackup2 v1.4.0+
        self.assertEqual(0, BB_RB.App._parse_any_percent(app, "Backup     [..............................]   0%"))
        self.assertEqual(21, BB_RB.App._parse_any_percent(app, "Backup     [######........................]  21%"))
        self.assertEqual(100, BB_RB.App._parse_any_percent(app, "Restore    [##############################] 100%"))

        # Older idevicebackup2 format & generic
        self.assertEqual(50, BB_RB.App._parse_any_percent(app, "[====================] 50%"))
        self.assertEqual(75, BB_RB.App._parse_any_percent(app, "Restore 75%"))

        # Sub-file transfer chunk lines MUST be ignored (return None)
        self.assertIsNone(BB_RB.App._parse_any_percent(app, "[=====>                        ]  18.0%   1.0 MB / 5.7 MB"))
        self.assertIsNone(BB_RB.App._parse_any_percent(app, "[==========>       ] 32.8% 688.1 KB / 2.1 MB"))
        self.assertIsNone(BB_RB.App._parse_any_percent(app, "[>                             ]   0.0%"))
        self.assertIsNone(BB_RB.App._parse_any_percent(app, "[==============================] 100.0%"))

    def test_should_log_stream_line_deduplicates_repeated_percent(self):
        """Catches spamming thousands of identical progress lines into system log."""
        app = types.SimpleNamespace(
            _last_progress_log={},
            _parse_any_percent=lambda s: BB_RB.App._parse_any_percent(None, s),
        )

        # 0% should be logged the first time
        self.assertTrue(BB_RB.App._should_log_stream_line(app, "u1", "Backup     [..............................]   0%"))
        # 0% on the very next frame should NOT be logged again
        self.assertFalse(BB_RB.App._should_log_stream_line(app, "u1", "Backup     [..............................]   0%"))
        # Sub-file chunk progress must NOT be logged
        self.assertFalse(BB_RB.App._should_log_stream_line(app, "u1", "[=====>                        ]  18.0%   1.0 MB / 5.7 MB"))
        # 2% is less than 5% jump, should not log
        self.assertFalse(BB_RB.App._should_log_stream_line(app, "u1", "Backup     [..............................]   2%"))
        # 5% is >= 5% jump, should log
        self.assertTrue(BB_RB.App._should_log_stream_line(app, "u1", "Backup     [#.............................]   5%"))
        # 5% again should NOT log
        self.assertFalse(BB_RB.App._should_log_stream_line(app, "u1", "Backup     [#.............................]   5%"))


class DeveloperModeTests(unittest.TestCase):
    def make_app(self, ios="17.0"):
        messages = []
        steps = []
        card = types.SimpleNamespace(
            info={"ios": ios, "name": "iPhone", "trusted": True},
            push_step=lambda text: steps.append(text),
            set_pct=lambda pct: None,
        )
        app = types.SimpleNamespace(
            rows={"u1": card},
            operations=BB_RB.OperationRegistry(),
            reboot_tracker=BB_RB.RebootTracker(),
            log=lambda *args, **kwargs: messages.append((args, kwargs)),
            _require_license=lambda: True,
            messages=messages,
            steps=steps,
        )
        app._begin_operation = types.MethodType(BB_RB.App._begin_operation, app)
        app._devmode_worker = types.MethodType(BB_RB.App._devmode_worker, app)
        app._launch_devmode = types.MethodType(BB_RB.App._launch_devmode, app)
        app._devmode_report_unsupported = types.MethodType(BB_RB.App._devmode_report_unsupported, app)
        app._devmode_wait_for_reconnect = types.MethodType(BB_RB.App._devmode_wait_for_reconnect, app)
        app.batch_enable_devmode_all = types.MethodType(BB_RB.App.batch_enable_devmode_all, app)
        return app

    def logged_text(self, app):
        return " ".join(str(args) for args, _ in app.messages)

    def test_devmode_worker_handles_already_enabled(self):
        """Catches already-enabled developer mode running an unnecessary reboot."""
        app = self.make_app(ios="17.2")
        app.operations.begin("u1", "devmode")

        with patch.object(BB_RB, "which_tool", return_value="idevicedevmodectl.exe"), \
             patch.object(BB_RB, "pair_validate", return_value=True), \
             patch.object(BB_RB, "run_capture", return_value=(0, "u1  enabled")) as mocked_run:
            app._devmode_worker("u1", operation_reserved=True)

        self.assertEqual(1, mocked_run.call_count)
        self.assertEqual(["u1", "list"], mocked_run.call_args.args[0][2:])
        self.assertIn("DevMode: Đã Bật ✔", app.steps)
        self.assertEqual({}, app.operations.snapshot())

    def test_devmode_worker_skips_ios_below_16(self):
        """Catches running devmode commands on iOS < 16 which do not require it."""
        app = self.make_app(ios="15.6")
        app.operations.begin("u1", "devmode")

        with patch.object(BB_RB, "which_tool", return_value="idevicedevmodectl.exe"), \
             patch.object(BB_RB, "pair_validate", return_value=True), \
             patch.object(BB_RB, "run_capture") as mocked_run:
            app._devmode_worker("u1", operation_reserved=True)

        self.assertEqual(0, mocked_run.call_count)
        self.assertIn("iOS < 16 (Không cần)", app.steps)
        self.assertEqual({}, app.operations.snapshot())

    def run_worker(self, app, list_out="u1  disabled", enable=None, confirm=None, connected=("u1",)):
        """Chạy _devmode_worker với `list`/`confirm` qua run_capture và `enable` qua PROCESS_RUNNER."""
        enable = enable if enable is not None else cmd_result(0, "u1: Developer Mode successfully enabled.")
        calls = []

        def fake_run(cmd, timeout=None):
            calls.append(list(cmd))
            if "list" in cmd:
                return 0, list_out
            if "confirm" in cmd:
                return confirm if confirm is not None else (1, "no confirm result")
            return 1, "unknown"

        runner = _FakeProcessRunner([enable])
        with patch.object(BB_RB, "which_tool", return_value="idevicedevmodectl.exe"), \
             patch.object(BB_RB, "pair_validate", return_value=True), \
             patch.object(BB_RB, "PROCESS_RUNNER", runner), \
             patch.object(BB_RB, "get_connected_udids", return_value=list(connected)), \
             patch.object(BB_RB.time, "sleep"), \
             patch.object(BB_RB, "run_capture", side_effect=fake_run):
            app._devmode_worker("u1", operation_reserved=True)
        return calls, runner

    def test_devmode_worker_enables_successfully(self):
        """Catches devmode enable flow failing to report completion."""
        app = self.make_app(ios="16.5")
        app.operations.begin("u1", "devmode")

        _calls, runner = self.run_worker(app)

        self.assertIn("DevMode: BẬT XONG ✔", app.steps)
        self.assertEqual([["idevicedevmodectl.exe", "-u", "u1", "enable"]], runner.commands)
        self.assertEqual({}, app.operations.snapshot())

    def test_devmode_worker_handles_passcode(self):
        """Catches device with passcode being reported as an error instead of settings instruction."""
        app = self.make_app(ios="17.0")
        app.operations.begin("u1", "devmode")

        self.run_worker(
            app,
            enable=cmd_result(2, "u1: Developer Mode could not be enabled because the device has a passcode set."),
        )

        self.assertIn("Vào Cài đặt bật DevMode", app.steps)
        self.assertEqual({}, app.operations.snapshot())

    def test_passcode_device_releases_the_reboot_lock(self):
        """Catches a non-rebooting passcode device staying locked in reboot state for 90s."""
        app = self.make_app(ios="17.0")
        app.operations.begin("u1", "devmode")

        self.run_worker(
            app,
            enable=cmd_result(2, "u1: Developer Mode could not be enabled because the device has a passcode set."),
        )

        self.assertFalse(app.reboot_tracker.is_waiting("u1"))

    def test_unreadable_status_never_triggers_a_pointless_mass_reboot(self):
        """Catches an N/A or timed-out `list` being treated as disabled and rebooting the whole rig."""
        app = self.make_app(ios="17.0")
        app.operations.begin("u1", "devmode")

        _calls, runner = self.run_worker(app, list_out="Device        DeveloperMode\nu1     N/A")

        self.assertEqual([], runner.commands)  # KHÔNG được gửi lệnh enable
        self.assertIn("Không đọc được DevMode", app.steps)
        self.assertFalse(app.reboot_tracker.is_waiting("u1"))

    def test_empty_status_output_never_triggers_a_pointless_reboot(self):
        """Catches a `list` timeout under USB load silently arming every device."""
        app = self.make_app(ios="17.0")
        app.operations.begin("u1", "devmode")

        _calls, runner = self.run_worker(app, list_out="")

        self.assertEqual([], runner.commands)
        self.assertIn("Không đọc được DevMode", app.steps)

    def test_real_status_is_always_logged_for_diagnosis(self):
        """Catches the `list` result being discarded, making devmode failures undiagnosable."""
        app = self.make_app(ios="17.0")
        app.operations.begin("u1", "devmode")

        self.run_worker(app)

        self.assertIn("Trạng thái Developer Mode hiện tại: disabled", self.logged_text(app))

    def test_unknown_ios_version_still_checks_status(self):
        """Catches the iOS guard being skipped and silently running on an unknown device."""
        app = self.make_app(ios="")
        app.operations.begin("u1", "devmode")

        calls, _runner = self.run_worker(app)

        self.assertIn(["idevicedevmodectl.exe", "-u", "u1", "list"], calls)
        self.assertIn("Chưa đọc được phiên bản iOS", self.logged_text(app))

    def test_unsupported_ios_is_detected_from_tool_output(self):
        """Catches an iOS 15 device with unknown card info being reported as a hard error."""
        app = self.make_app(ios="")
        app.operations.begin("u1", "devmode")

        _calls, runner = self.run_worker(
            app,
            list_out="ERROR: Could not get DeveloperModeStatus: x\nPlease note that this feature is only available on iOS 16+.",
        )

        self.assertEqual([], runner.commands)
        self.assertIn("iOS < 16 (Không cần)", app.steps)

    def test_enable_timeout_is_recovered_with_confirm_instead_of_a_false_error(self):
        """Catches an armed+rebooted device being reported as failed because enable timed out."""
        app = self.make_app(ios="17.0")
        app.operations.begin("u1", "devmode")

        with patch.object(BB_RB, "DEVMODE_RECONNECT_WAIT", 5):
            calls, _runner = self.run_worker(
                app,
                enable=cmd_result(1, "", timed_out=True),
                confirm=(0, "u1: Developer Mode successfully enabled."),
            )

        self.assertIn(["idevicedevmodectl.exe", "-u", "u1", "confirm"], calls)
        self.assertIn("DevMode: BẬT XONG ✔", app.steps)
        self.assertEqual({}, app.operations.snapshot())

    def test_device_that_never_returns_is_reported_without_hanging_state(self):
        """Catches a device that never re-appears leaving a stale reboot lock behind."""
        app = self.make_app(ios="17.0")
        app.operations.begin("u1", "devmode")

        with patch.object(BB_RB, "DEVMODE_RECONNECT_WAIT", 5):
            self.run_worker(app, enable=cmd_result(1, "", timed_out=True), connected=())

        self.assertIn("Máy chưa cắm lại", app.steps)
        self.assertFalse(app.reboot_tracker.is_waiting("u1"))

    def test_devmode_semaphore_is_always_released(self):
        """Catches a leaked devmode slot permanently shrinking batch capacity."""
        before = BB_RB.DEVMODE_SEMAPHORE._value
        app = self.make_app(ios="17.0")
        app.operations.begin("u1", "devmode")

        self.run_worker(app)

        self.assertEqual(before, BB_RB.DEVMODE_SEMAPHORE._value)

    def test_devmode_status_parser_ignores_header_and_other_devices(self):
        """Catches substring matching on raw output picking the wrong device's status."""
        out = (
            "Device                                      DeveloperMode\n"
            "00008101-AAAA                               enabled\n"
            "00008101-BBBB                               disabled\n"
        )
        self.assertEqual("enabled", BB_RB.parse_devmode_status(out, "00008101-AAAA"))
        self.assertEqual("disabled", BB_RB.parse_devmode_status(out, "00008101-BBBB"))
        self.assertEqual("", BB_RB.parse_devmode_status(out, "00008101-CCCC"))
        self.assertEqual("na", BB_RB.parse_devmode_status("u1   N/A", "u1"))
        self.assertEqual("", BB_RB.parse_devmode_status("", "u1"))


class UpdateBlockerTests(unittest.TestCase):
    def make_app(self):
        messages = []
        steps = []
        tasks = []
        percentages = []
        card = types.SimpleNamespace(
            push_step=lambda text: steps.append(text),
            set_task=lambda text: tasks.append(text),
            set_pct=lambda pct: percentages.append(pct),
        )
        return types.SimpleNamespace(
            rows={"u1": card},
            log=lambda *args, **kwargs: messages.append((args, kwargs)),
            messages=messages,
            steps=steps,
            tasks=tasks,
            percentages=percentages,
        )

    def test_unblock_does_not_report_success_when_profile_list_fails(self):
        """Catches an unavailable device being mistaken for one without the blocking profile."""
        app = self.make_app()

        with patch.object(BB_RB, "run_capture", return_value=(1, "")):
            result = BB_RB.App._unblock_update_single(app, "u1", "ios.exe")

        self.assertFalse(result)
        self.assertIn("Lỗi đọc profile (rc=1)", app.steps)
        self.assertNotIn("Không có profile chặn", app.steps)
        self.assertEqual(0, app.percentages[-1])


class PowerAndResetTests(unittest.TestCase):
    def make_app(self):
        messages = []
        steps = []
        tasks = []
        percentages = []
        card = types.SimpleNamespace(
            push_step=lambda text: steps.append(text),
            set_task=lambda text: tasks.append(text),
            set_pct=lambda pct: percentages.append(pct),
        )
        app = types.SimpleNamespace(
            rows={"u1": card},
            log=lambda *args, **kwargs: messages.append((args, kwargs)),
            operations=BB_RB.OperationRegistry(),
            reboot_tracker=BB_RB.RebootTracker(),
            _require_license=lambda: True,
            messages=messages,
            steps=steps,
            tasks=tasks,
            percentages=percentages,
        )
        app._begin_operation = types.MethodType(BB_RB.App._begin_operation, app)
        app._launch_power_worker = types.MethodType(BB_RB.App._launch_power_worker, app)
        app._reboot_worker = types.MethodType(BB_RB.App._reboot_worker, app)
        app._shutdown_worker = types.MethodType(BB_RB.App._shutdown_worker, app)
        app._erase_worker = types.MethodType(BB_RB.App._erase_worker, app)
        app._available_udids = types.MethodType(BB_RB.App._available_udids, app)
        return app

    def test_reboot_worker_uses_diagnostics_tool(self):
        """Catches reboot using the wrong binary or command."""
        app = self.make_app()
        app.operations.begin("u1", "reboot")
        calls = []

        with patch.object(BB_RB, "which_tool", return_value="idevicediagnostics.exe"), \
             patch.object(BB_RB, "run_capture", side_effect=lambda cmd, **kw: (calls.append(list(cmd)) or (0, "ok"))):
            BB_RB.App._reboot_worker(app, "u1", operation_reserved=True)

        self.assertIn(["idevicediagnostics.exe", "-u", "u1", "restart"], calls)
        self.assertEqual("Đã khởi động lại ✔", app.steps[-1])
        self.assertEqual({}, app.operations.snapshot())
        self.assertTrue(app.reboot_tracker.is_waiting("u1"))

    def test_shutdown_worker_uses_shutdown_command(self):
        """Catches shutdown using the wrong command."""
        app = self.make_app()
        app.operations.begin("u1", "shutdown")
        calls = []

        with patch.object(BB_RB, "which_tool", return_value="idevicediagnostics.exe"), \
             patch.object(BB_RB, "run_capture", side_effect=lambda cmd, **kw: (calls.append(list(cmd)) or (0, "ok"))):
            BB_RB.App._shutdown_worker(app, "u1", operation_reserved=True)

        self.assertIn(["idevicediagnostics.exe", "-u", "u1", "shutdown"], calls)
        self.assertEqual("Đã tắt nguồn ✔", app.steps[-1])
        self.assertEqual({}, app.operations.snapshot())

    def test_erase_worker_uses_ios_erase_force(self):
        """Catches erase using an interactive command without --force."""
        app = self.make_app()
        app.operations.begin("u1", "erase")
        calls = []

        with patch.object(BB_RB, "_fixed_ios_exe", return_value="ios.exe"), \
             patch.object(BB_RB, "run_capture", side_effect=lambda cmd, **kw: (calls.append(list(cmd)) or (0, "ok"))):
            BB_RB.App._erase_worker(app, "u1", operation_reserved=True)

        self.assertIn(["ios.exe", "erase", "--force", "--udid=u1", "--nojson"], calls)
        self.assertEqual("Đã xoá dữ liệu ✔", app.steps[-1])
        self.assertEqual({}, app.operations.snapshot())
        self.assertTrue(app.reboot_tracker.is_waiting("u1"))

    def test_erase_requires_confirmation_and_cannot_run_without_devices(self):
        """Catches erase starting when no device is plugged in."""
        app = self.make_app()
        app.rows = {}

        with patch.object(BB_RB, "_ios_usable", return_value=(True, "")), \
             patch.object(BB_RB.messagebox, "showinfo") as mocked_info, \
             patch.object(BB_RB.threading, "Thread") as mocked_thread:
            BB_RB.App.batch_erase_all(app)

        self.assertEqual(1, mocked_info.call_count)
        self.assertEqual(0, mocked_thread.call_count)

    def test_reboot_respects_user_cancellation(self):
        """Catches reboot running when the user cancels the confirmation dialog."""
        app = self.make_app()

        with patch.object(BB_RB, "which_tool", return_value="idevicediagnostics.exe"), \
             patch.object(BB_RB.messagebox, "askyesno", return_value=False), \
             patch.object(BB_RB.threading, "Thread") as mocked_thread:
            BB_RB.App.batch_reboot_all(app)

        self.assertEqual(0, mocked_thread.call_count)

    def test_shutdown_respects_user_cancellation(self):
        """Catches shutdown running when the user cancels the confirmation dialog."""
        app = self.make_app()

        with patch.object(BB_RB, "which_tool", return_value="idevicediagnostics.exe"), \
             patch.object(BB_RB.messagebox, "askyesno", return_value=False), \
             patch.object(BB_RB.threading, "Thread") as mocked_thread:
            BB_RB.App.batch_shutdown_all(app)

        self.assertEqual(0, mocked_thread.call_count)

    def test_erase_respects_user_cancellation(self):
        """Catches erase running when the user cancels the confirmation dialog."""
        app = self.make_app()

        with patch.object(BB_RB, "_ios_usable", return_value=(True, "")), \
             patch.object(BB_RB.messagebox, "askyesno", return_value=False), \
             patch.object(BB_RB.threading, "Thread") as mocked_thread:
            BB_RB.App.batch_erase_all(app)

        self.assertEqual(0, mocked_thread.call_count)

    def test_erase_requires_correct_confirmation_password(self):
        """Catches erase running when the confirmation password is wrong or missing."""
        app = self.make_app()

        for wrong_pwd in ("", "wrong", None):
            with patch.object(BB_RB, "_ios_usable", return_value=(True, "")), \
                 patch.object(BB_RB.messagebox, "askyesno", return_value=True), \
                 patch.object(BB_RB.simpledialog, "askstring", return_value=wrong_pwd), \
                 patch.object(BB_RB.messagebox, "showerror") as mocked_error, \
                 patch.object(BB_RB.threading, "Thread") as mocked_thread:
                BB_RB.App.batch_erase_all(app)

            self.assertEqual(0, mocked_thread.call_count)
            self.assertEqual(1, mocked_error.call_count)

    def test_erase_proceeds_with_correct_confirmation_password(self):
        """Catches the correct password being rejected due to case or whitespace handling."""
        app = self.make_app()

        with patch.object(BB_RB, "_ios_usable", return_value=(True, "")), \
             patch.object(BB_RB.messagebox, "askyesno", return_value=True), \
             patch.object(BB_RB.simpledialog, "askstring", return_value=" K "), \
             patch.object(BB_RB.threading, "Thread") as mocked_thread:
            BB_RB.App.batch_erase_all(app)

        self.assertEqual(1, mocked_thread.call_count)

    def test_power_semaphore_released_on_failure(self):
        """Catches a leaked power slot permanently shrinking batch capacity."""
        before = BB_RB.POWER_SEMAPHORE._value
        app = self.make_app()
        app.operations.begin("u1", "reboot")

        with patch.object(BB_RB, "which_tool", return_value="idevicediagnostics.exe"), \
             patch.object(BB_RB, "run_capture", side_effect=RuntimeError("usb gone")):
            BB_RB.App._reboot_worker(app, "u1", operation_reserved=True)

        self.assertEqual(before, BB_RB.POWER_SEMAPHORE._value)
        self.assertEqual({}, app.operations.snapshot())


class CrashLogTests(unittest.TestCase):
    def make_app(self, rows=None):
        messages = []
        steps = []
        card = types.SimpleNamespace(
            info={"ios": "17.0", "name": "iPhone", "trusted": True},
            push_step=lambda text: steps.append(text),
            set_pct=lambda pct: None,
        )
        app = types.SimpleNamespace(
            rows={"u1": card} if rows is None else rows,
            operations=BB_RB.OperationRegistry(),
            reboot_tracker=BB_RB.RebootTracker(),
            log=lambda *args, **kwargs: messages.append((args, kwargs)),
            _require_license=lambda: True,
            messages=messages,
            steps=steps,
        )
        app._available_udids = types.MethodType(BB_RB.App._available_udids, app)
        app._begin_operation = types.MethodType(BB_RB.App._begin_operation, app)
        app._clear_crashlog_worker = types.MethodType(BB_RB.App._clear_crashlog_worker, app)
        app._launch_clear_crashlog = types.MethodType(BB_RB.App._launch_clear_crashlog, app)
        app.batch_clear_crashlogs_all = types.MethodType(BB_RB.App.batch_clear_crashlogs_all, app)
        return app

    def logged_text(self, app):
        return " ".join(str(args) for args, _ in app.messages)

    def run_worker(self, app, result=(0, "Moved 3 crash reports"), tmp_dir="/tmp/fake_crashlog"):
        calls = []

        def fake_run(cmd, timeout=None):
            calls.append(list(cmd))
            if isinstance(result, Exception):
                raise result
            return result

        with patch.object(BB_RB, "which_tool", return_value="idevicecrashreport.exe"), \
             patch.object(BB_RB, "pair_validate", return_value=True), \
             patch.object(BB_RB.tempfile, "mkdtemp", return_value=tmp_dir), \
             patch.object(BB_RB.shutil, "rmtree") as mocked_rmtree, \
             patch.object(BB_RB, "run_capture", side_effect=fake_run):
            app._clear_crashlog_worker("u1", operation_reserved=True)
        return calls, mocked_rmtree

    def test_clear_crashlog_worker_success(self):
        """Catches a successful crash log wipe failing to report completion or leaking the temp dir."""
        app = self.make_app()
        app.operations.begin("u1", "clear_crashlog")

        calls, mocked_rmtree = self.run_worker(app)

        self.assertEqual(
            [["idevicecrashreport.exe", "-u", "u1", "--remove-all", "/tmp/fake_crashlog"]],
            calls,
        )
        self.assertIn("Crash Log: Đã xóa ✔", app.steps)
        self.assertEqual({}, app.operations.snapshot())
        mocked_rmtree.assert_called_once_with("/tmp/fake_crashlog", ignore_errors=True)

    def test_clear_crashlog_worker_reports_failure(self):
        """Catches a failed wipe being reported as success to the operator."""
        app = self.make_app()
        app.operations.begin("u1", "clear_crashlog")

        _calls, mocked_rmtree = self.run_worker(app, result=(1, "ERROR: could not connect"))

        self.assertIn("Lỗi xóa Crash Log (rc=1)", app.steps)
        self.assertIn("thất bại", self.logged_text(app))
        self.assertEqual({}, app.operations.snapshot())
        mocked_rmtree.assert_called_once_with("/tmp/fake_crashlog", ignore_errors=True)

    def test_clear_crashlog_worker_treats_empty_output_as_success(self):
        """Catches devices with no crash reports being flagged as errors."""
        app = self.make_app()
        app.operations.begin("u1", "clear_crashlog")

        self.run_worker(app, result=(0, "No crash reports found"))

        self.assertIn("Crash Log: Đã xóa ✔", app.steps)

    def test_clear_crashlog_nonzero_empty_output_is_failure(self):
        """Catches a timeout or silent tool crash being reported as a successful wipe."""
        app = self.make_app()
        app.operations.begin("u1", "clear_crashlog")

        self.run_worker(app, result=(1, ""))

        self.assertIn("Lỗi xóa Crash Log (rc=1)", app.steps)
        self.assertNotIn("Crash Log: Đã xóa ✔", app.steps)

    def test_clear_crashlog_requires_trust(self):
        """Catches running the wipe on an untrusted device and hiding the pairing problem."""
        app = self.make_app()
        app.operations.begin("u1", "clear_crashlog")

        with patch.object(BB_RB, "which_tool", return_value="idevicecrashreport.exe"), \
             patch.object(BB_RB, "pair_validate", return_value=False), \
             patch.object(BB_RB, "run_capture") as mocked_run:
            app._clear_crashlog_worker("u1", operation_reserved=True)

        self.assertEqual(0, mocked_run.call_count)
        self.assertIn("Lỗi Pair", app.steps)
        self.assertEqual({}, app.operations.snapshot())

    def test_clear_crashlog_semaphore_is_always_released(self):
        """Catches a leaked crash log slot permanently shrinking batch capacity."""
        before = BB_RB.CRASHLOG_SEMAPHORE._value
        app = self.make_app()
        app.operations.begin("u1", "clear_crashlog")

        self.run_worker(app, result=RuntimeError("usb exploded"))

        self.assertEqual(before, BB_RB.CRASHLOG_SEMAPHORE._value)
        self.assertEqual({}, app.operations.snapshot())
        self.assertIn("Lỗi Crash Log", app.steps)

    def test_batch_clear_crashlogs_all_with_no_devices(self):
        """Catches the batch button spawning work when no device is plugged in."""
        app = self.make_app(rows={})

        with patch.object(BB_RB, "which_tool", return_value="idevicecrashreport.exe"), \
             patch.object(BB_RB.messagebox, "showinfo") as mocked_info, \
             patch.object(BB_RB.threading, "Thread") as mocked_thread:
            app.batch_clear_crashlogs_all()

        self.assertEqual(1, mocked_info.call_count)
        self.assertEqual(0, mocked_thread.call_count)

    def test_batch_clear_crashlogs_all_without_tool(self):
        """Catches the batch button starting threads when idevicecrashreport.exe is missing."""
        app = self.make_app()

        with patch.object(BB_RB, "which_tool", return_value=None), \
             patch.object(BB_RB.messagebox, "showerror") as mocked_error, \
             patch.object(BB_RB.threading, "Thread") as mocked_thread:
            app.batch_clear_crashlogs_all()

        self.assertEqual(1, mocked_error.call_count)
        self.assertEqual(0, mocked_thread.call_count)
        self.assertEqual({}, app.operations.snapshot())

    def test_batch_clear_crashlogs_all_skips_busy_device(self):
        """Catches the batch run stomping on a device already doing another operation."""
        app = self.make_app()
        app.operations.begin("u1", "restore")

        with patch.object(BB_RB, "which_tool", return_value="idevicecrashreport.exe"), \
             patch.object(BB_RB.threading, "Thread") as mocked_thread:
            app.batch_clear_crashlogs_all()

        self.assertEqual(0, mocked_thread.call_count)
        self.assertEqual({"u1": "restore"}, app.operations.snapshot())
        self.assertIn("đang bận", self.logged_text(app))


class BugFixAuditRegressionTests(unittest.TestCase):
    def test_erase_worker_evicts_trusted_cache(self):
        """Bug #1: Erasing a device wipes pairing, so TRUSTED_CACHE must drop the UDID."""
        app = types.SimpleNamespace(
            rows={},
            log=lambda *_a, **_kw: None,
            operations=BB_RB.OperationRegistry(),
            reboot_tracker=BB_RB.RebootTracker(),
        )
        app.operations.begin("u-erase", "erase")
        BB_RB.TRUSTED_CACHE.add("u-erase")
        try:
            with patch.object(BB_RB, "_fixed_ios_exe", return_value="ios.exe"), patch.object(
                BB_RB, "run_capture", return_value=(0, "ok")
            ):
                BB_RB.App._erase_worker(app, "u-erase", operation_reserved=True)
            self.assertNotIn("u-erase", BB_RB.TRUSTED_CACHE)
        finally:
            BB_RB.TRUSTED_CACHE.discard("u-erase")

    def test_sync_cards_updates_card_when_missing_ios_version_recovers(self):
        """Bug #6: A trusted device initially stuck at iOS '?' refreshes once ProductVersion arrives."""
        updates = []
        card = types.SimpleNamespace(
            info={"ios": "?", "ios_t": (0, 0, 0), "name": "iPhone", "trusted": True},
            push_step=lambda _t: None,
            set_pct=lambda _p: None,
            destroy=lambda: None,
            grid_forget=lambda: None,
        )

        def update_trust(is_trusted, info):
            card.info = info
            updates.append((is_trusted, info["ios"]))

        card.update_trust_status = update_trust
        label = types.SimpleNamespace(config=lambda **_kw: None)
        app = types.SimpleNamespace(
            rows={"u1": card},
            lock=threading.Lock(),
            reboot_tracker=RebootTracker(),
            log=lambda *_a, **_kw: None,
            _build_info=lambda u, is_trusted=True: {"name": "iPhone", "ios": "?", "trusted": is_trusted},
            _relayout_cards=lambda: None,
            _refresh_mascot_state=lambda *_a: None,
            lbl_dev_count=label,
            lbl_trust_count=label,
            lbl_untrust_count=label,
            lbl_log_dev_info=label,
            current_mode="RESTORE",
        )
        recovered = {"name": "iPhone 12", "ios": "18.2", "ios_t": (18, 2, 0), "trusted": True}

        BB_RB.App._sync_cards(app, ["u1"], {"u1": True}, {"u1": recovered})

        self.assertEqual([(True, "18.2")], updates)
        self.assertEqual("18.2", card.info["ios"])

    def test_restore_two_pass_matching_preserves_exact_udid_for_later_device(self):
        """Bug #5: Earlier unmatched device must not steal a backup whose UDID matches a later device."""
        with tempfile.TemporaryDirectory() as root:
            make_backup(root, name="1_iPhone", udid="u2")
            make_backup(root, name="2_iPhone", udid="FOREIGN-UDID")

            def card(name):
                return types.SimpleNamespace(
                    info={"name": name, "ios": "18.5", "ios_t": (18, 5, 0), "trusted": True}
                )

            shown = []
            app = types.SimpleNamespace(
                rows={"u1": card("Phone 1"), "u2": card("Phone 2")},
                reboot_tracker=RebootTracker(),
                _reboot_hidden_cards=set(),
                log=lambda *_a, **_kw: None,
                _require_license=lambda: True,
                _save_settings_from_ui=lambda: None,
                var_active_store=_Value("A"),
                var_auto_webclip_after_restore=_Value(False),
                var_custom_webclip_link=_Value(""),
                lbl_path_a=types.SimpleNamespace(cget=lambda _k: root),
                lbl_path_b=types.SimpleNamespace(cget=lambda _k: ""),
                pending_restore_map=[],
                _show_confirm_frame=shown.extend,
            )
            app._available_udids = types.MethodType(BB_RB.App._available_udids, app)

            BB_RB.App.start_restore_all(app)

        by_udid = {item["udid"]: (item["folder_name"], item["match_type"]) for item in shown}
        self.assertEqual(("1_iPhone", "UDID Khớp (Ưu tiên 1)"), by_udid["u2"])
        self.assertEqual(("2_iPhone", "Tương thích iOS (Ưu tiên 2)"), by_udid["u1"])

    def test_restore_recovers_or_warns_when_device_ios_is_unknown(self):
        """Bug #6: start_restore_all re-queries ProductVersion for 'iOS ?' devices and logs if still unreadable."""
        with tempfile.TemporaryDirectory() as root:
            make_backup(root, name="1_iPhone", udid="A")
            make_backup(root, name="2_iPhone", udid="B")
            messages = []

            def card(name):
                return types.SimpleNamespace(
                    info={"name": name, "ios": "?", "ios_t": (0, 0, 0), "trusted": True}
                )

            shown = []
            app = types.SimpleNamespace(
                rows={"u_ok": card("Recovered"), "u_stuck": card("Stuck")},
                reboot_tracker=RebootTracker(),
                _reboot_hidden_cards=set(),
                log=lambda u, line, **_kw: messages.append((u, line)),
                _require_license=lambda: True,
                _save_settings_from_ui=lambda: None,
                var_active_store=_Value("A"),
                var_auto_webclip_after_restore=_Value(False),
                var_custom_webclip_link=_Value(""),
                lbl_path_a=types.SimpleNamespace(cget=lambda _k: root),
                lbl_path_b=types.SimpleNamespace(cget=lambda _k: ""),
                pending_restore_map=[],
                _show_confirm_frame=shown.extend,
            )
            app._available_udids = types.MethodType(BB_RB.App._available_udids, app)

            with patch.object(
                BB_RB,
                "ideviceinfo_k",
                side_effect=lambda u, _k: "18.3" if u == "u_ok" else "",
            ):
                BB_RB.App.start_restore_all(app)

        self.assertEqual(["u_ok"], [u for u, _ in app.pending_restore_map])
        self.assertTrue(any(u == "u_stuck" and "Chưa đọc được phiên bản iOS" in m for u, m in messages))

    def test_profile_push_nonzero_exit_never_reports_false_success(self):
        """Bug #3: Error output containing 'install profile' or 'ok' must not pass when rc != 0."""
        app = types.SimpleNamespace(rows={}, log=lambda *_a, **_kw: None)
        err_out = 'level=fatal msg="failed to install profile: previous state ok"'

        with patch.object(BB_RB, "run_capture", return_value=(1, err_out)), patch.object(BB_RB.time, "sleep"):
            self.assertFalse(BB_RB.App._block_update_single(app, "u1", "noota.mobileconfig", "ios.exe", max_retries=0))
            self.assertFalse(BB_RB.App._push_webclip_to_device(app, "u1", "clip.mobileconfig", "Web", "https://a.com", max_retries=0))

        with patch.object(
            BB_RB,
            "run_capture",
            side_effect=[(0, "com.apple.tvos.developersoftware"), (1, 'failed: "ok" removed=false')],
        ), patch.object(BB_RB.time, "sleep"):
            self.assertFalse(BB_RB.App._unblock_update_single(app, "u1", "ios.exe", max_retries=0))

    def test_push_webclip_all_processes_multiple_devices_and_removes_temp_profile(self):
        """Bug #8: Parallel WebClip push reserves all ready devices and cleans up its temp mobileconfig."""
        pushed = []
        seen_paths = []
        ui_posts = []
        app = types.SimpleNamespace(
            rows={
                "u1": types.SimpleNamespace(push_step=lambda _t: None),
                "u2": types.SimpleNamespace(push_step=lambda _t: None),
            },
            reboot_tracker=RebootTracker(),
            _reboot_hidden_cards=set(),
            operations=BB_RB.OperationRegistry(),
            log=lambda *_a, **_kw: None,
            _post_ui=lambda cb, *a, **kw: ui_posts.append((cb, a, kw)),
        )
        app._available_udids = types.MethodType(BB_RB.App._available_udids, app)
        app._begin_operation = types.MethodType(BB_RB.App._begin_operation, app)
        app.var_custom_webclip_link = _Value("example.com")
        app.var_custom_webclip_link2 = _Value("https://example.com/other?a=1&b=2")
        webclips = BB_RB.App._custom_webclips(app)

        def fake_push(udid, profile_path, label, url, max_retries=2):
            payloads = plistlib.loads(Path(profile_path).read_bytes())["PayloadContent"]
            self.assertEqual(
                [("EXAMPLE.COM", "https://example.com"), ("EXAMPLE.COM (2)", "https://example.com/other?a=1&b=2")],
                [(payload["Label"], payload["URL"]) for payload in payloads],
            )
            self.assertNotEqual(payloads[0]["PayloadIdentifier"], payloads[1]["PayloadIdentifier"])
            seen_paths.append(profile_path)
            pushed.append(udid)
            return True

        app._push_webclip_to_device = fake_push
        with patch.object(BB_RB, "_ios_usable", return_value=(True, "ios.exe")):
            ok = BB_RB.App._push_webclip_all(app, webclips)

        self.assertTrue(ok)
        self.assertCountEqual(["u1", "u2"], pushed)
        self.assertEqual({}, app.operations.snapshot())
        self.assertTrue(seen_paths and not os.path.exists(seen_paths[0]))

    def test_app_close_warns_for_erase_or_devmode_and_respects_cancel(self):
        """Bug #7: Closing while erase/devmode is running must warn before terminating."""
        terminated = []
        app = types.SimpleNamespace(
            operations=BB_RB.OperationRegistry(),
            process_runner=types.SimpleNamespace(terminate_all=lambda: terminated.append(True)),
            _save_settings_from_ui=lambda: None,
            destroy=lambda: None,
        )
        app.operations.begin("u1", "erase")
        app.operations.begin("u2", "devmode")

        with patch.object(BB_RB.messagebox, "askyesno", return_value=False) as prompt, patch.object(
            BB_RB.os, "_exit"
        ) as hard_exit:
            BB_RB.App._on_app_close(app)

        self.assertEqual(1, prompt.call_count)
        self.assertIn("ERASE", prompt.call_args.args[1])
        self.assertIn("DEVELOPER MODE", prompt.call_args.args[1])
        self.assertEqual([], terminated)
        self.assertEqual(0, hard_exit.call_count)

    def test_settings_persists_webclip_and_skips_write_back_during_apply(self):
        """Bug #9: settings round-trip via _save_settings_from_ui, strips legacy ipasDir, and _apply_settings_to_ui does not write disk."""
        with tempfile.TemporaryDirectory() as tmp:
            settings_fp = Path(tmp, "settings.json")
            settings_fp.write_text(json.dumps({"ipasDir": "C:/legacy/ipas"}), encoding="utf-8")
            lbl = lambda val="": types.SimpleNamespace(
                val=val,
                cget=lambda _k, self_d={"v": val}: self_d["v"],
                config=lambda **kw: None,
            )
            store_a_holder = {"v": "A_PATH"}
            lbl_a = types.SimpleNamespace(
                cget=lambda _k: store_a_holder["v"],
                config=lambda **kw: store_a_holder.__setitem__("v", kw.get("text", store_a_holder["v"])),
            )
            link2_holder = {"v": "https://example.com/"}
            app = types.SimpleNamespace(
                lbl_path_a=lbl_a,
                lbl_path_b=lbl("B_PATH"),
                lbl_path_gen=lbl("G_PATH"),
                lbl_current_lang=types.SimpleNamespace(config=lambda **kw: None),
                var_tik=types.SimpleNamespace(get=lambda: False, set=lambda _v: None),
                var_lite=types.SimpleNamespace(get=lambda: True, set=lambda _v: None),
                var_pro=types.SimpleNamespace(get=lambda: False, set=lambda _v: None),
                var_lang_locale=types.SimpleNamespace(get=lambda: "ja_JP|ja", set=lambda _v: None),
                var_set_lang_after_active=types.SimpleNamespace(get=lambda: True, set=lambda _v: None),
                var_auto_activate_after_restore=types.SimpleNamespace(get=lambda: False, set=lambda _v: None),
                var_auto_webclip_after_restore=types.SimpleNamespace(get=lambda: False, set=lambda _v: None),
                var_active_store=types.SimpleNamespace(get=lambda: "A", set=lambda _v: None),
                var_show_extra_tabs=types.SimpleNamespace(get=lambda: True, set=lambda _v: None),
                var_custom_webclip_link=types.SimpleNamespace(get=lambda: "", set=lambda _v: None),
                var_custom_webclip_link2=types.SimpleNamespace(
                    get=lambda: link2_holder["v"],
                    set=lambda v: link2_holder.__setitem__("v", v),
                ),
                daily_restore_date="2026-11-25",
                daily_restore_count=5,
                hourly_restore_stats=HourlyRestoreStats("2026-11-25", {"09": 5}),
                restore_done_count=5,
                last_json_mtime=0,
                current_mode="RESTORE",
                log=lambda *_a, **_kw: None,
                _update_restore_counter=lambda: None,
            )
            save_calls = []
            app._save_settings_from_ui = types.MethodType(BB_RB.App._save_settings_from_ui, app)
            app._on_store_switch = lambda: app._save_settings_from_ui() or save_calls.append(1)

            with patch.object(BB_RB, "SETTINGS_FP", str(settings_fp)):
                app._save_settings_from_ui()
                saved = json.loads(settings_fp.read_text(encoding="utf-8"))
                self.assertNotIn("ipasDir", saved)
                self.assertEqual("A_PATH", saved["storeA"])
                self.assertEqual("https://example.com/", saved["customWebclipLink2"])
                self.assertEqual([], list(Path(tmp).glob(".settings_*.tmp")))

                store_a_holder["v"] = "OLD"
                mtime_before = settings_fp.stat().st_mtime_ns
                with patch.object(BB_RB, "_write_json_atomic") as atomic_mock:
                    BB_RB.App._apply_settings_to_ui(app, saved)
                    self.assertEqual(0, atomic_mock.call_count)
                self.assertEqual("A_PATH", store_a_holder["v"])
                self.assertEqual(mtime_before, settings_fp.stat().st_mtime_ns)

    def test_skip_setup_cloud_config_strips_byte_archive_and_keeps_expected_prefix(self):
        """Bug #10: Strip huge CommandErrorArchive byte dumps while reporting ErrorCode 14002 clearly."""
        raw_out = (
            'time="2026-11-25T09:46:53+07:00" level=fatal msg="failed erasing" '
            'err="map[CommandErrorArchive:[4 11 115 116 114 101 97 109] '
            'ErrorChain:[map[ErrorCode:14002 LocalizedDescription:A cloud configuration is already present on this device.]]]"'
        )
        helper = PipelineTruthTests()
        app = helper.make_app()
        result, _ = helper.run_activate(
            app,
            capture_results=[(0, "activated"), (0, "Activated")],
            runner_results=[cmd_result(1, raw_out)],
        )
        self.assertFalse(result)
        full_log = "\n".join(str(args) for args, _ in app.messages)
        self.assertNotIn("CommandErrorArchive", full_log)
        self.assertIn("THẤT BẠI (A cloud configuration is already present on this device", full_log)
        self.assertIn("Đổi lệnh", full_log)

    def test_tiktok_pro_webclip_icon_does_not_use_standard_tiktok_icon(self):
        """Bug #11: TikTok Pro WebClip must not reuse standard TikTok icon."""
        icon = BB_RB._pick_webclip_icon_path(
            "TikTok Pro",
            "https://apps.apple.com/us/app/tiktok-pro-events/id6741796873",
        )
        self.assertNotEqual(BB_RB.WEBCLIP_TIKTOK_PNG, icon)

    def test_tik_signer_udid_matching_and_filename_generation(self):
        """Bug #4: Two 00008101 devices must not collide on 8-char chip prefix, and IPA stem is preserved."""
        fake_ttkb = types.ModuleType("ttkbootstrap")
        fake_ttkb.Window = object
        fake_consts = types.ModuleType("ttkbootstrap.constants")
        with patch.dict(sys.modules, {"ttkbootstrap": fake_ttkb, "ttkbootstrap.constants": fake_consts}):
            sys.modules.pop("TIK_SIGNER", None)
            import TIK_SIGNER

        u1 = "00008101-000C604836FA001E"
        u2 = "00008101-0018796A34B9001E"
        with tempfile.TemporaryDirectory() as ipas_dir:
            signed_u1 = Path(ipas_dir, f"TikTok_Pro_{u1}_Signed.ipa")
            signed_u1.write_bytes(b"ipa")
            Path(ipas_dir, "TikTok_Pro_unsigned.ipa").write_bytes(b"raw")

            self.assertEqual(str(signed_u1), TIK_SIGNER.find_signed_ipa_in_dir(ipas_dir, u1))
            self.assertIsNone(TIK_SIGNER.find_signed_ipa_in_dir(ipas_dir, u2))

        self.assertEqual(
            f"TikTok_Pro_{u2}_Signed.ipa",
            TIK_SIGNER.build_signed_ipa_filename("C:/ipas/TikTok_Pro_unsigned.ipa", u2),
        )
        self.assertEqual(
            f"TikTok_Lite_{u2}_Signed.ipa",
            TIK_SIGNER.build_signed_ipa_filename("C:/ipas/TikTok_Lite_und3fined.ipa", u2),
        )

    def test_auto_block_update_after_restore_standalone_and_combined_with_webclip(self):
        """Chặn Update iOS + Activate sau Restore hoạt động cả độc lập lẫn kết hợp với Tạo Web App."""
        helper = AutoActivateBatchTests()
        # 1. Độc lập: chỉ bật Chặn Update iOS + Activate sau Restore
        app = helper.make_app()
        app.operations.begin("u1", "auto_activate")
        events = []
        app._get_noota_profile_path = lambda: "C:/NOOTA.mobileconfig"
        app._block_update_single = lambda u, p, exe, max_retries=2: events.append(("block", u, p)) or True
        app._batch_activate_worker = lambda *args, **kwargs: events.append(("activate", args[0], args[4])) or True

        with patch.object(BB_RB.time, "sleep"), patch.object(
            BB_RB, "ideviceinfo_k", return_value="iPhone"
        ), patch.object(BB_RB, "pair_validate", return_value=True), patch.object(
            BB_RB, "_fixed_ios_exe", return_value="ios.exe"
        ):
            app._auto_activate_launch("u1", True, "ja_JP|ja", True, auto_block_update=True)

        self.assertEqual(
            [("block", "u1", "C:/NOOTA.mobileconfig"), ("activate", "u1", "activate")],
            events,
        )
        self.assertEqual({"u1": "activate"}, app.operations.snapshot())

        # 2. Kết hợp cả 2: Tạo Web App + Chặn Update iOS + Activate sau Restore
        app2 = helper.make_app()
        app2.operations.begin("u2", "auto_activate")
        events2 = []
        app2._push_webclip_profile = lambda u, webclips: events2.append(("webclip", u, webclips)) or True
        webclips = (("SMS.GHICHU.DEV", "https://sms.ghichu.dev/"), ("EXAMPLE.COM", "https://example.com/"))
        app2._get_noota_profile_path = lambda: "C:/NOOTA.mobileconfig"
        app2._block_update_single = lambda u, p, exe, max_retries=2: events2.append(("block", u, p)) or True
        app2._batch_activate_worker = lambda *args, **kwargs: events2.append(("activate", args[0], args[4])) or True

        with patch.object(BB_RB.time, "sleep"), patch.object(
            BB_RB, "ideviceinfo_k", return_value="iPhone"
        ), patch.object(BB_RB, "pair_validate", return_value=True), patch.object(
            BB_RB, "_fixed_ios_exe", return_value="ios.exe"
        ):
            app2._auto_activate_launch(
                "u2", True, "ja_JP|ja", True, webclips, auto_block_update=True,
            )

        self.assertEqual(
            [
                ("webclip", "u2", webclips),
                ("block", "u2", "C:/NOOTA.mobileconfig"),
                ("activate", "u2", "activate"),
            ],
            events2,
        )
        self.assertEqual({"u2": "activate"}, app2.operations.snapshot())

    def test_auto_block_update_failure_still_continues_to_activate(self):
        """Lỗi gửi profile Chặn Update không được chặn bước Activate của máy."""
        helper = AutoActivateBatchTests()
        app = helper.make_app()
        app.operations.begin("u1", "auto_activate")
        activated = []
        app._get_noota_profile_path = lambda: "C:/NOOTA.mobileconfig"
        app._block_update_single = lambda *_a, **_kw: False
        app._batch_activate_worker = lambda *args, **_kw: activated.append(args[0]) or True

        with patch.object(BB_RB.time, "sleep"), patch.object(
            BB_RB, "ideviceinfo_k", return_value="iPhone"
        ), patch.object(BB_RB, "pair_validate", return_value=True), patch.object(
            BB_RB, "_fixed_ios_exe", return_value="ios.exe"
        ):
            app._auto_activate_launch("u1", False, "ja_JP|ja", True, auto_block_update=True)

        self.assertEqual(["u1"], activated)
        self.assertEqual({"u1": "activate"}, app.operations.snapshot())

    def test_auto_block_update_job_forwarded_through_batch_and_blocks_start_when_profile_missing(self):
        """Hàng chờ batch truyền đủ cờ auto_block_update=True, và start_restore_all báo lỗi nếu thiếu file NOOTA."""
        helper = AutoActivateBatchTests()
        app = helper.make_app()
        app.operations.begin("u1", "auto_activate")
        launches = []
        app._auto_activate_launch = lambda *args: launches.append(args)
        webclips = (("SMS.GHICHU.DEV", "https://sms.ghichu.dev/"),)
        BB_RB.App._queue_auto_activate(app, "u1", True, "ja_JP|ja", True, webclips, auto_block_update=True)
        jobs = list(app.auto_activate_queue)
        app.auto_activate_queue.clear()

        with patch.object(BB_RB.threading, "Thread", _ImmediateThread), patch.object(
            BB_RB.time, "sleep"
        ), patch.object(BB_RB, "get_connected_udids", return_value=["u1"]), patch.object(
            BB_RB, "AUTO_ACTIVATE_SETTLE_SECONDS", 0
        ), patch.object(BB_RB, "AUTO_ACTIVATE_STABLE_SAMPLES", 1):
            BB_RB.App._run_auto_activate_batch(app, jobs)

        self.assertEqual(
            [("u1", True, "ja_JP|ja", True, webclips, True)],
            launches,
        )

        # Kiểm tra start_restore_all chặn chạy sớm nếu bật tùy chọn mà thiếu file NOOTA
        with tempfile.TemporaryDirectory() as root:
            make_backup(root, name="1_iPhone")
            restore_app = AvailableDevicesTests().make_app(store_root=root)
            restore_app.var_auto_block_update_after_restore = _Value(True)
            restore_app._get_noota_profile_path = lambda: None
            with patch.object(BB_RB.messagebox, "showerror") as err_box:
                BB_RB.App.start_restore_all(restore_app)
            self.assertEqual(1, err_box.call_count)
            self.assertEqual([], restore_app.shown)

    def test_poll_skips_tick_when_idevice_id_times_out_preserving_caches(self):
        """Timeout/lỗi idevice_id -l không được xóa TRUSTED_CACHE hay info_cache."""
        from concurrent.futures import ThreadPoolExecutor

        sync_calls = []
        app = types.SimpleNamespace(
            operations=BB_RB.OperationRegistry(),
            reboot_tracker=RebootTracker(),
            _queue_poll_sync=lambda *args: sync_calls.append(args),
        )
        info_cache = {"u1": {"name": "iPhone", "ios": "26.6.1", "trusted": True}}
        ios_retry_ts = {"u1": 10.0}
        BB_RB.TRUSTED_CACHE.add("u1")
        try:
            with patch.object(BB_RB, "which_tool", return_value="idevice_id.exe"), patch.object(
                BB_RB, "run_capture", return_value=(-1, "")
            ), ThreadPoolExecutor(max_workers=2) as executor:
                ran = BB_RB.App._poll_once(app, executor, info_cache, ios_retry_ts)

            self.assertFalse(ran)
            self.assertIn("u1", BB_RB.TRUSTED_CACHE)
            self.assertIn("u1", info_cache)
            self.assertEqual([], sync_calls)
        finally:
            BB_RB.TRUSTED_CACHE.discard("u1")

    def test_poll_never_spawns_ideviceinfo_for_busy_or_rebooting_devices(self):
        """Máy đang Restore/Backup hoặc đang reboot giữ cache info, không bắn thêm _build_info vào lockdownd."""
        from concurrent.futures import ThreadPoolExecutor

        build_calls = []
        sync_calls = []
        app = types.SimpleNamespace(
            operations=BB_RB.OperationRegistry(),
            reboot_tracker=RebootTracker(),
            _build_info=lambda u, is_trusted=True: build_calls.append((u, is_trusted)) or {
                "name": "iPhone", "ios": "26.6.1", "ios_t": (26, 6, 1), "trusted": is_trusted
            },
            _queue_poll_sync=lambda udids, tr, ir: sync_calls.append((udids, tr, ir)),
        )
        app.operations.begin("u-restoring", "restore")
        app.operations.begin("u-auto", "auto_activate")
        app.reboot_tracker.mark("u-auto", timeout=135.0)
        info_cache = {
            "u-restoring": {"name": "iPhone", "ios": "26.6.1", "trusted": True},
            "u-auto": {"name": "iPhone", "ios": "26.6.1", "trusted": True},
        }
        ios_retry_ts = {}
        BB_RB.TRUSTED_CACHE.update(["u-restoring", "u-auto"])
        try:
            with ThreadPoolExecutor(max_workers=2) as executor:
                # Nhịp 1: cả 2 máy tạm vắng trên bus (u-auto đang reboot); u-restoring giữ cache, u-auto giữ info_cache nhưng hạ TRUSTED_CACHE
                with patch.object(BB_RB, "poll_connected_udids", return_value=[]):
                    BB_RB.App._poll_once(app, executor, info_cache, ios_retry_ts)
                self.assertIn("u-restoring", BB_RB.TRUSTED_CACHE)
                self.assertIn("u-auto", info_cache)
                self.assertNotIn("u-auto", BB_RB.TRUSTED_CACHE)

                # Nhịp 2: u-auto cắm lại sau reboot, u-restoring vẫn đang chạy restore
                with patch.object(BB_RB, "poll_connected_udids", return_value=["u-restoring", "u-auto"]), patch.object(
                    BB_RB, "check_device_trust", return_value=True
                ) as trust_chk:
                    BB_RB.App._poll_once(app, executor, info_cache, ios_retry_ts)

                self.assertEqual([], build_calls)
                self.assertEqual(["u-auto"], [c.args[0] for c in trust_chk.call_args_list])
        finally:
            BB_RB.TRUSTED_CACHE.discard("u-restoring")
            BB_RB.TRUSTED_CACHE.discard("u-auto")

    def test_poll_throttles_unknown_ios_retries_when_idle(self):
        """Máy rảnh bị iOS '?' chỉ thử đọc lại theo chu kỳ POLL_IOS_RETRY_INTERVAL, không bắn 0.3s/lần."""
        from concurrent.futures import ThreadPoolExecutor

        build_calls = []
        app = types.SimpleNamespace(
            operations=BB_RB.OperationRegistry(),
            reboot_tracker=RebootTracker(),
            _build_info=lambda u, is_trusted=True: build_calls.append(u) or {
                "name": "iPhone", "ios": "?", "ios_t": (0, 0, 0), "trusted": is_trusted
            },
            _queue_poll_sync=lambda *_a: None,
        )
        info_cache = {"u1": {"name": "iPhone", "ios": "?", "ios_t": (0, 0, 0), "trusted": True}}
        ios_retry_ts = {"u1": 100.0}
        BB_RB.TRUSTED_CACHE.add("u1")
        try:
            with patch.object(BB_RB, "poll_connected_udids", return_value=["u1"]), patch.object(
                BB_RB.time, "monotonic", side_effect=[101.0, 104.5]
            ), ThreadPoolExecutor(max_workers=2) as executor:
                BB_RB.App._poll_once(app, executor, info_cache, ios_retry_ts)
                self.assertEqual([], build_calls)
                BB_RB.App._poll_once(app, executor, info_cache, ios_retry_ts)
                self.assertEqual(["u1"], build_calls)
        finally:
            BB_RB.TRUSTED_CACHE.discard("u1")

    def test_profile_push_uses_progressive_retry_timeouts(self):
        """WebClip và Block Update dùng lịch timeout ngắn dần (12s x 4, 15s, 25s) thay vì treo 30s x 2."""
        self.assertEqual((12, 12, 12, 12, 15, 25), BB_RB._profile_push_timeouts(None))
        self.assertEqual((25,), BB_RB._profile_push_timeouts(0))
        self.assertEqual((12, 12, 25), BB_RB._profile_push_timeouts(2))

        app = types.SimpleNamespace(
            rows={},
            log=lambda *_a, **_kw: None,
        )
        seen_wc_timeouts = []

        def fake_wc_capture(cmd, timeout=120):
            seen_wc_timeouts.append(timeout)
            if len(seen_wc_timeouts) < 4:
                return (1, "Command timed out")
            return (0, 'level=info msg="profile installed"')

        with patch.object(BB_RB, "_fixed_ios_exe", return_value="ios.exe"), patch.object(
            BB_RB, "run_capture", side_effect=fake_wc_capture
        ), patch.object(BB_RB.time, "sleep"):
            ok_wc = BB_RB.App._push_webclip_to_device(
                app, "u1", "clip.mobileconfig", "SMS", "https://sms.ghichu.dev/"
            )

        self.assertTrue(ok_wc)
        self.assertEqual([12, 12, 12, 12], seen_wc_timeouts)

        seen_noota_timeouts = []

        def fake_noota_capture(cmd, timeout=120):
            seen_noota_timeouts.append(timeout)
            return (1, "Command timed out")

        with patch.object(BB_RB, "run_capture", side_effect=fake_noota_capture), patch.object(
            BB_RB.time, "sleep"
        ):
            ok_noota = BB_RB.App._block_update_single(app, "u1", "noota.mobileconfig", "ios.exe")

        self.assertFalse(ok_noota)
        self.assertEqual([12, 12, 12, 12, 15, 25], seen_noota_timeouts)

    def test_auto_activate_runs_stage1_before_webclip_without_repeating_stage1(self):
        """Giai đoạn 1 (ideviceactivation) chạy trước WebClip để gối đầu MCInstall và không chạy lặp lại."""
        app = make_worker_app()
        app.operations = BB_RB.OperationRegistry()
        app.operations.begin("u1", "auto_activate")
        app._update_card_step = lambda *_a, **_kw: None
        app._auto_activate_launch = types.MethodType(BB_RB.App._auto_activate_launch, app)
        app._run_activate_stage1 = types.MethodType(BB_RB.App._run_activate_stage1, app)
        app._batch_activate_worker = types.MethodType(BB_RB.App._batch_activate_worker, app)

        events = []

        def fake_capture(cmd, timeout=120):
            if "ideviceactivation" in str(cmd[0]) and len(cmd) > 1 and cmd[1] == "activate":
                events.append(("stage1_activate", cmd))
                return (0, "Activation server reports that device is already activated.")
            events.append(("state_cmd", cmd))
            return (0, "Activated")

        def fake_push_webclip(udid, webclips):
            events.append(("webclip", udid, webclips))
            return True

        app._push_webclip_profile = fake_push_webclip
        runner = _FakeProcessRunner([cmd_result(0, '"ok"'), cmd_result(0, '{"Language":"ja"}')])
        webclips = (("SMS.GHICHU.DEV", "https://sms.ghichu.dev/"),)

        with patch.object(BB_RB.time, "sleep"), patch.object(
            BB_RB, "ideviceinfo_k", return_value="iPhone"
        ), patch.object(BB_RB, "pair_validate", return_value=True), patch.object(
            BB_RB, "which_tool", side_effect=lambda name: f"{name}.exe"
        ), patch.object(BB_RB, "_ios_usable", return_value=(True, "ios.exe")), patch.object(
            BB_RB, "_fixed_ios_exe", return_value="ios.exe"
        ), patch.object(BB_RB, "run_capture", side_effect=fake_capture), patch.object(
            BB_RB, "PROCESS_RUNNER", runner
        ):
            ok = app._auto_activate_launch("u1", True, "ja_JP|ja", True, webclips)

        self.assertTrue(ok)
        # Stage 1 chạy đúng 1 lần trước WebClip, không lặp lại trong _batch_activate_worker
        stage1_calls = [e for e in events if e[0] == "stage1_activate"]
        self.assertEqual(1, len(stage1_calls))
        event_kinds = [e[0] for e in events]
        self.assertLess(event_kinds.index("stage1_activate"), event_kinds.index("webclip"))
        # Skip Setup + Set Language vẫn chạy đủ sau WebClip
        self.assertEqual(2, len(runner.commands))
        self.assertEqual("prepare", runner.commands[0][1])
        self.assertEqual("lang", runner.commands[1][1])
        self.assertEqual({}, app.operations.snapshot())

    def test_auto_activate_falls_back_to_full_stage1_if_pre_activate_fails(self):
        """Nếu pre-activate Stage 1 lỗi, vẫn gửi WebClip và chuyển tiếp sang _batch_activate_worker chạy đủ Stage 1."""
        helper = AutoActivateBatchTests()
        app = helper.make_app()
        app.operations.begin("u1", "auto_activate")
        events = []
        app._run_activate_stage1 = lambda udid, idevact, task="Batch Activate": events.append(("pre_s1", udid)) or False
        app._push_webclip_profile = lambda udid, webclips: events.append(("webclip", udid)) or True
        app._batch_activate_worker = lambda *args, **kwargs: events.append(("worker", args[0], kwargs.get("stage1_done", False))) or True

        with patch.object(BB_RB.time, "sleep"), patch.object(
            BB_RB, "ideviceinfo_k", return_value="iPhone"
        ), patch.object(BB_RB, "pair_validate", return_value=True), patch.object(
            BB_RB, "which_tool", return_value="ideviceactivation.exe"
        ):
            ok = app._auto_activate_launch("u1", True, "ja_JP|ja", True, (("SMS", "https://sms.ghichu.dev/"),))

        self.assertTrue(ok)
        self.assertEqual(
            [("pre_s1", "u1"), ("webclip", "u1"), ("worker", "u1", False)],
            events,
        )

    def test_device_card_highlights_ios_27_differently_from_ios_26(self):
        """iOS 27+ hiển thị màu vàng cam nổi bật khác với iOS 26 (trắng sáng) và tự cập nhật khi đổi trạng thái."""
        self.assertEqual(BB_RB.COLOR_TEXT_WHITE, BB_RB._ios_version_color("26.6.1"))
        self.assertEqual(BB_RB.COLOR_IOS_27_ACCENT, BB_RB._ios_version_color("27.0"))
        self.assertEqual(BB_RB.COLOR_IOS_27_ACCENT, BB_RB._ios_version_color("27.1.2"))

        root = BB_RB.tk.Tk()
        root.withdraw()
        try:
            card26 = BB_RB.DeviceCard(
                root, "u26",
                {"name": "iPhone", "ios": "26.6.1", "model": "iPhone13,1", "ecid": "1", "trusted": True},
            )
            card27 = BB_RB.DeviceCard(
                root, "u27",
                {"name": "iPhone", "ios": "27.0.1", "model": "iPhone13,1", "ecid": "2", "trusted": True},
            )
            self.assertEqual(BB_RB.COLOR_TEXT_WHITE, str(card26.lbl_ios.cget("fg")))
            self.assertEqual(BB_RB.COLOR_IOS_27_ACCENT, str(card27.lbl_ios.cget("fg")))
            self.assertEqual(" • iOS 27.0.1", str(card27.lbl_ios.cget("text")))

            # Khôi phục từ iOS '?' sang iOS 27.0 phải đổi sang màu nổi bật
            card26.update_trust_status(True, {"name": "iPhone", "ios": "27.0", "trusted": True})
            self.assertEqual(BB_RB.COLOR_IOS_27_ACCENT, str(card26.lbl_ios.cget("fg")))

            # Khi Not Trust thì ẩn phần iOS
            card26.update_trust_status(False, {"name": "iPhone", "ios": "27.0", "trusted": False})
            self.assertEqual("", str(card26.lbl_ios.cget("text")))
        finally:
            root.destroy()

    def test_batch_reboot_ios27_reboots_only_idle_ios27_devices_and_updates_button(self):
        """Nút Reboot iOS 27 chỉ reboot máy iOS 27+ đang nhàn rỗi, bỏ qua iOS 26 và máy đang bận."""
        messages = []
        root = BB_RB.tk.Tk()
        root.withdraw()
        try:
            btn = BB_RB.tk.Button(root, text="↻ Reboot iOS 27 (0)", state="disabled")
            def _mock_card(ios_ver):
                return types.SimpleNamespace(
                    info={"ios": ios_ver, "trusted": True},
                    push_step=lambda *_a, **_kw: None,
                    set_pct=lambda *_a, **_kw: None,
                )

            app = types.SimpleNamespace(
                lock=threading.Lock(),
                operations=BB_RB.OperationRegistry(),
                active_restores={"u27_restoring"},
                active_backups=set(),
                active_activates=set(),
                auto_activate_queue=[],
                reboot_tracker=RebootTracker(),
                _reboot_hidden_cards=set(),
                btn_reboot_ios27=btn,
                _reboot_ios27_state=(False, 0),
                rows={
                    "u26": _mock_card("26.6.1"),
                    "u27_idle_1": _mock_card("27.0"),
                    "u27_idle_2": _mock_card("27.1.2"),
                    "u27_restoring": _mock_card("27.0"),
                    "u27_backup": _mock_card("27.0"),
                    "u27_rebooting": _mock_card("27.0"),
                },
                _require_license=lambda: True,
                _is_ui_thread=lambda: True,
                log=lambda *args, **kwargs: messages.append((args, kwargs)),
            )
            app.operations.begin("u27_backup", "backup")
            app.reboot_tracker.mark("u27_rebooting", timeout=45.0)
            app._begin_operation = types.MethodType(BB_RB.App._begin_operation, app)
            app._launch_power_worker = types.MethodType(BB_RB.App._launch_power_worker, app)
            app._reboot_worker = types.MethodType(BB_RB.App._reboot_worker, app)
            app.batch_reboot_ios27 = types.MethodType(BB_RB.App.batch_reboot_ios27, app)

            with app.lock:
                idle_27 = BB_RB.App._idle_ios27_udids_unlocked(app)
            self.assertEqual(["u27_idle_1", "u27_idle_2"], idle_27)

            BB_RB.App._update_reboot_ios27_button(app, len(idle_27))
            self.assertEqual("normal", str(btn.cget("state")))
            self.assertEqual("↻ Reboot iOS 27 (2)", str(btn.cget("text")))

            BB_RB.App._update_reboot_ios27_button(app, 0)
            self.assertEqual("disabled", str(btn.cget("state")))
            self.assertEqual("↻ Reboot iOS 27 (0)", str(btn.cget("text")))

            # Phục hồi state=normal (2) rồi bấm Reboot iOS 27
            BB_RB.App._update_reboot_ios27_button(app, 2)
            with patch.object(BB_RB, "which_tool", return_value="idevicediagnostics.exe"), patch.object(
                BB_RB.threading, "Thread", _ImmediateThread
            ), patch.object(BB_RB, "run_capture", return_value=(0, "Restarting device.")) as cap:
                ok = app.batch_reboot_ios27()

            self.assertTrue(ok)
            self.assertEqual(
                [
                    ["idevicediagnostics.exe", "-u", "u27_idle_1", "restart"],
                    ["idevicediagnostics.exe", "-u", "u27_idle_2", "restart"],
                ],
                [c.args[0] for c in cap.call_args_list],
            )
            self.assertTrue(app.reboot_tracker.is_waiting("u27_idle_1"))
            self.assertTrue(app.reboot_tracker.is_waiting("u27_idle_2"))
            self.assertFalse(app.reboot_tracker.is_waiting("u26"))
            self.assertEqual("disabled", str(btn.cget("state")))
            self.assertEqual("↻ Reboot iOS 27 (0)", str(btn.cget("text")))
        finally:
            root.destroy()

    def test_auto_reboot_ios27_after_restore_waits_for_usb_and_reboots_once_without_touching_busy(self):
        """Tự Reboot iOS 27 sau Restore thuần không đợi 100s: đợi máy hết chu kỳ reboot lần 1 là reboot ngay, bỏ qua máy bận."""
        messages = []
        app = types.SimpleNamespace(
            lock=threading.Lock(),
            operations=BB_RB.OperationRegistry(),
            active_restores=set(),
            active_backups=set(),
            active_activates=set(),
            auto_activate_queue=[],
            reboot_tracker=RebootTracker(),
            _reboot_hidden_cards=set(),
            var_auto_reboot_ios27=_Value(True),
            rows={
                "u27_ok": types.SimpleNamespace(
                    info={"ios": "27.0", "trusted": True},
                    push_step=lambda *_a, **_kw: None,
                    set_pct=lambda *_a, **_kw: None,
                ),
                "u27_busy": types.SimpleNamespace(
                    info={"ios": "27.1", "trusted": True},
                    push_step=lambda *_a, **_kw: None,
                    set_pct=lambda *_a, **_kw: None,
                ),
            },
            _require_license=lambda: True,
            log=lambda *args, **kwargs: messages.append((args, kwargs)),
        )
        app.operations.begin("u27_busy", "activate")
        # u27_ok đang ở chu kỳ reboot lần 1 sau Restore; ở nhịp poll thứ 2 mới cắm lại + Trust xong
        app.reboot_tracker.mark("u27_ok", timeout=135.0)
        app._begin_operation = types.MethodType(BB_RB.App._begin_operation, app)
        app._launch_power_worker = types.MethodType(BB_RB.App._launch_power_worker, app)
        app._reboot_worker = types.MethodType(BB_RB.App._reboot_worker, app)

        poll_calls = [0]

        def fake_connected(timeout=8):
            poll_calls[0] += 1
            if poll_calls[0] == 2:
                app.reboot_tracker.clear("u27_ok")
            return ["u27_ok", "u27_busy"]

        sleeps = []
        with patch.object(BB_RB, "POST_RESTORE_IOS27_REBOOT_POLL_INTERVAL", 0), patch.object(
            BB_RB, "POST_RESTORE_IOS27_REBOOT_MAX_CHECKS", 3
        ), patch.object(
            BB_RB, "POST_RESTORE_IOS27_MIN_SETTLE_SECONDS", 0.0
        ), patch.object(
            BB_RB, "check_ios27_post_restore_ready", return_value=(True, "installd thấy com.ss.iphone.ugc.tiktok.lite")
        ), patch.object(
            BB_RB.time, "sleep", side_effect=sleeps.append
        ), patch.object(
            BB_RB, "get_connected_udids", side_effect=fake_connected
        ), patch.object(
            BB_RB, "which_tool", return_value="idevicediagnostics.exe"
        ), patch.object(
            BB_RB.threading, "Thread", _ImmediateThread
        ), patch.object(
            BB_RB, "run_capture", return_value=(0, "Restarting device.")
        ) as cap:
            BB_RB.App._run_post_restore_ios27_reboot_batch(app, ["u27_ok", "u27_busy"])

        self.assertEqual(2, poll_calls[0])
        self.assertEqual([0], sleeps)
        self.assertEqual(
            [(["idevicediagnostics.exe", "-u", "u27_ok", "restart"],)],
            [c.args for c in cap.call_args_list],
        )
        self.assertTrue(app.reboot_tracker.is_waiting("u27_ok"))
        self.assertFalse(app.reboot_tracker.is_waiting("u27_busy"))

        # Khi tắt checkbox Tự Reboot iOS 27 → không gửi bất kỳ lệnh reboot nào
        app.reboot_tracker.clear("u27_ok")
        app.var_auto_reboot_ios27 = _Value(False)
        with patch.object(BB_RB, "POST_RESTORE_IOS27_REBOOT_POLL_INTERVAL", 0), patch.object(
            BB_RB.time, "sleep"
        ), patch.object(BB_RB, "run_capture") as cap2:
            BB_RB.App._run_post_restore_ios27_reboot_batch(app, ["u27_ok"])
        self.assertEqual(0, cap2.call_count)

    def test_auto_reboot_ios27_does_not_reboot_after_batch_activate(self):
        """Dù đang bật Tự Reboot iOS 27, khi chạy Batch Activate / Auto Activate thì KHÔNG tự reboot (iOS 27 không bị mất TikTok)."""
        self.assertIs(False, BB_RB.DEFAULT_SETTINGS["autoRebootIos27"])

        app = make_worker_app()
        app.var_set_lang_after_active = _Value(False)
        app.var_lang_locale = _Value("ja_JP|ja")
        app.var_auto_reboot_ios27 = _Value(True)
        app.operations = BB_RB.OperationRegistry()
        app.reboot_tracker = RebootTracker()
        app._reboot_hidden_cards = set()
        app._require_license = lambda: True
        app._pending_restore_reboot_ios27 = ["u27"]
        app.rows = {
            "u26": types.SimpleNamespace(
                info={"ios": "26.6.1", "trusted": True},
                push_step=lambda *_a, **_kw: None,
                set_pct=lambda *_a, **_kw: None,
                set_task=lambda *_a, **_kw: None,
            ),
            "u27": types.SimpleNamespace(
                info={"ios": "27.2", "trusted": True},
                push_step=lambda *_a, **_kw: None,
                set_pct=lambda *_a, **_kw: None,
                set_task=lambda *_a, **_kw: None,
            ),
        }
        app._begin_operation = types.MethodType(BB_RB.App._begin_operation, app)
        app._launch_power_worker = types.MethodType(BB_RB.App._launch_power_worker, app)
        app._reboot_worker = types.MethodType(BB_RB.App._reboot_worker, app)

        app.active_activates.update(["u26", "u27"])
        app.operations.begin("u26", "activate")
        app.operations.begin("u27", "activate")

        runner = _FakeProcessRunner([cmd_result(0, '"ok"'), cmd_result(0, '"ok"')])
        with patch.object(BB_RB, "which_tool", return_value="tool.exe"), patch.object(
            BB_RB, "_fixed_ios_exe", return_value="ios.exe"
        ), patch.object(BB_RB, "_ios_usable", return_value=(True, "ios.exe")), patch.object(
            BB_RB, "PROCESS_RUNNER", runner
        ), patch.object(BB_RB, "pair_validate", return_value=True), patch.object(
            BB_RB.time, "sleep"
        ), patch.object(
            BB_RB.threading, "Thread", _ImmediateThread
        ), patch.object(
            BB_RB,
            "run_capture",
            side_effect=[
                (0, "activated"), (0, "Activated"), (0, "Activated"),  # u26 activate + verify x2
                (0, "activated"), (0, "Activated"), (0, "Activated"),  # u27 activate + verify x2
            ],
        ) as cap:
            ok_26 = BB_RB.App._batch_activate_worker(app, "u26", False, "ja_JP|ja", True, "activate")
            ok_27 = BB_RB.App._batch_activate_worker(app, "u27", False, "ja_JP|ja", True, "activate")

        self.assertTrue(ok_26)
        self.assertTrue(ok_27)
        restart_calls = [c.args[0] for c in cap.call_args_list if c.args[0][-1] == "restart"]
        self.assertEqual([], restart_calls)
        self.assertFalse(app.reboot_tracker.is_waiting("u27"))
        self.assertFalse(app.reboot_tracker.is_waiting("u26"))
        self.assertEqual([], app._pending_restore_reboot_ios27)
        self.assertEqual({}, app.operations.snapshot())

    def test_auto_reboot_ios27_after_restore_waits_for_all_ios27_devices_before_simultaneous_reboot_and_retries_lockdownd(self):
        """Nhiều máy iOS 27 lên đèn lệch nhịp phải chờ đủ cả nhóm mới reboot đồng loạt + tự retry lỗi lockdownd -5."""
        messages = []
        steps_seen = {"u27_fast": [], "u27_slow": [], "u27_busy": []}
        app = types.SimpleNamespace(
            lock=threading.Lock(),
            operations=BB_RB.OperationRegistry(),
            active_restores=set(),
            active_backups=set(),
            active_activates=set(),
            auto_activate_queue=[],
            reboot_tracker=RebootTracker(),
            _reboot_hidden_cards=set(),
            var_auto_reboot_ios27=_Value(True),
            rows={
                "u27_fast": types.SimpleNamespace(
                    info={"ios": "27.2", "trusted": True},
                    push_step=lambda msg, *_a, **_kw: steps_seen["u27_fast"].append(msg),
                    set_pct=lambda *_a, **_kw: None,
                ),
                "u27_slow": types.SimpleNamespace(
                    info={"ios": "27.3", "trusted": True},
                    push_step=lambda msg, *_a, **_kw: steps_seen["u27_slow"].append(msg),
                    set_pct=lambda *_a, **_kw: None,
                ),
                "u27_busy": types.SimpleNamespace(
                    info={"ios": "27.2.1", "trusted": True},
                    push_step=lambda msg, *_a, **_kw: steps_seen["u27_busy"].append(msg),
                    set_pct=lambda *_a, **_kw: None,
                ),
            },
            _require_license=lambda: True,
            log=lambda *args, **kwargs: messages.append((args, kwargs)),
        )
        app.operations.begin("u27_busy", "activate")
        app.reboot_tracker.mark("u27_fast", timeout=135.0)
        app.reboot_tracker.mark("u27_slow", timeout=135.0)
        app._begin_operation = types.MethodType(BB_RB.App._begin_operation, app)
        app._launch_power_worker = types.MethodType(BB_RB.App._launch_power_worker, app)
        app._reboot_worker = types.MethodType(BB_RB.App._reboot_worker, app)

        poll_calls = [0]
        captures_at_poll = {}

        with patch.object(BB_RB, "POST_RESTORE_IOS27_REBOOT_POLL_INTERVAL", 0.25), patch.object(
            BB_RB, "POST_RESTORE_IOS27_REBOOT_MAX_CHECKS", 6
        ), patch.object(
            BB_RB, "POST_RESTORE_IOS27_STRAGGLER_GRACE_SECONDS", 35.0
        ), patch.object(
            BB_RB, "POST_RESTORE_IOS27_MIN_SETTLE_SECONDS", 0.0
        ), patch.object(
            BB_RB, "check_ios27_post_restore_ready", return_value=(True, "installd thấy com.ss.iphone.ugc.tiktok.lite")
        ), patch.object(
            BB_RB.time, "sleep"
        ) as sleep_mock, patch.object(
            BB_RB, "which_tool", return_value="idevicediagnostics.exe"
        ), patch.object(
            BB_RB.threading, "Thread", _ImmediateThread
        ), patch.object(
            BB_RB,
            "run_capture",
            side_effect=[
                (0, "Restarting device."),  # u27_fast thành công ngay
                (1, "ERROR: Could not connect to lockdownd, error code -5"),  # u27_slow bị lockdownd bận thoáng qua
                (0, "Restarting device."),  # u27_slow retry lần 2 thành công
            ],
        ) as cap:
            def fake_connected(timeout=8):
                poll_calls[0] += 1
                if poll_calls[0] == 1:
                    app.reboot_tracker.clear("u27_fast")
                elif poll_calls[0] == 3:
                    app.reboot_tracker.clear("u27_slow")
                captures_at_poll[poll_calls[0]] = cap.call_count
                return ["u27_fast", "u27_slow", "u27_busy"]

            with patch.object(BB_RB, "get_connected_udids", side_effect=fake_connected):
                BB_RB.App._run_post_restore_ios27_reboot_batch(app, ["u27_fast", "u27_slow", "u27_busy"])

        # Ở poll #1 (u27_fast đã sáng đèn) và poll #2, CHƯA một lệnh reboot nào được gửi vì còn đợi u27_slow
        self.assertEqual(3, poll_calls[0])
        self.assertEqual(0, captures_at_poll[1])
        self.assertEqual(0, captures_at_poll[2])
        self.assertEqual(0, captures_at_poll[3])
        self.assertTrue(any("Chờ đủ iOS 27" in s for s in steps_seen["u27_fast"]))
        # Khi u27_slow sáng đèn ở poll #3 -> cả 2 cùng được gửi lệnh restart (u27_slow tự retry lockdownd -5)
        self.assertEqual(
            [
                ["idevicediagnostics.exe", "-u", "u27_fast", "restart"],
                ["idevicediagnostics.exe", "-u", "u27_slow", "restart"],
                ["idevicediagnostics.exe", "-u", "u27_slow", "restart"],
            ],
            [c.args[0] for c in cap.call_args_list],
        )
        # Có 2 lần sleep poll (0.25s) và 1 lần sleep retry lockdownd (2s)
        self.assertEqual([0.25, 0.25, 2], [c.args[0] for c in sleep_mock.call_args_list])
        self.assertTrue(app.reboot_tracker.is_waiting("u27_fast"))
        self.assertTrue(app.reboot_tracker.is_waiting("u27_slow"))
        self.assertFalse(app.reboot_tracker.is_waiting("u27_busy"))

        # Nếu 1 máy bị rút cáp không bao giờ lên lại, hết grace timeout thì nhóm máy đã sáng đèn vẫn reboot đồng loạt
        app.reboot_tracker.clear("u27_fast")
        with patch.object(BB_RB, "POST_RESTORE_IOS27_REBOOT_POLL_INTERVAL", 0), patch.object(
            BB_RB, "POST_RESTORE_IOS27_REBOOT_MAX_CHECKS", 5
        ), patch.object(
            BB_RB, "POST_RESTORE_IOS27_STRAGGLER_GRACE_SECONDS", 0.0
        ), patch.object(
            BB_RB, "POST_RESTORE_IOS27_MIN_SETTLE_SECONDS", 0.0
        ), patch.object(
            BB_RB, "check_ios27_post_restore_ready", return_value=(True, "installd thấy com.ss.iphone.ugc.tiktok.lite")
        ), patch.object(
            BB_RB.time, "sleep"
        ), patch.object(
            BB_RB, "get_connected_udids", return_value=["u27_fast"]
        ), patch.object(
            BB_RB, "which_tool", return_value="idevicediagnostics.exe"
        ), patch.object(
            BB_RB.threading, "Thread", _ImmediateThread
        ), patch.object(
            BB_RB, "run_capture", return_value=(0, "Restarting device.")
        ) as cap_straggler:
            BB_RB.App._run_post_restore_ios27_reboot_batch(app, ["u27_fast", "u27_unplugged"])

        self.assertEqual(
            [["idevicediagnostics.exe", "-u", "u27_fast", "restart"]],
            [c.args[0] for c in cap_straggler.call_args_list],
        )

    def test_device_storage_usage_parsing_and_card_warning_badge(self):
        """Đọc dung lượng thực từ com.apple.disk_usage và tô cảnh báo đỏ trên DeviceCard khi nặng (>=36GB hoặc trống <15GB)."""
        sample_fast = (
            "AmountDataAvailable: 23100000000\n"
            "TotalDataAvailable: 35000000000\n"
            "TotalDataCapacity: 56100000000\n"
            "TotalDiskCapacity: 64000000000\n"
        )
        sample_heavy = (
            "AmountDataAvailable: 20100000000\n"
            "TotalDataAvailable: 43726135296\n"
            "TotalDataCapacity: 56100000000\n"
            "TotalDiskCapacity: 64000000000\n"
        )
        with patch.object(BB_RB, "which_tool", return_value="ideviceinfo.exe"), patch.object(
            BB_RB,
            "run_capture",
            side_effect=[(0, sample_fast), (0, sample_heavy), (1, "ERROR")],
        ):
            st_fast = BB_RB.get_device_storage_usage("u_fast")
            st_heavy = BB_RB.get_device_storage_usage("u_heavy")
            st_err = BB_RB.get_device_storage_usage("u_err")

        self.assertEqual({"used_gb": 33.0, "total_gb": 64, "free_gb": 23.1}, st_fast)
        self.assertEqual({"used_gb": 36.0, "total_gb": 64, "free_gb": 20.1}, st_heavy)
        self.assertIsNone(st_err)

        txt_f, fg_f, bg_f, _ = BB_RB._format_storage_badge(st_fast)
        txt_h, fg_h, bg_h, _ = BB_RB._format_storage_badge(st_heavy)
        self.assertEqual("33/64GB", txt_f)
        self.assertEqual("#94A3B8", fg_f)
        self.assertEqual("36/64GB", txt_h)
        self.assertEqual("#FCA5A5", fg_h)
        self.assertEqual("#450A0A", bg_h)

        root = BB_RB.tk.Tk()
        root.withdraw()
        try:
            card_untrusted = BB_RB.DeviceCard(
                root,
                "00008101-001140442669003A",
                {"name": "iPhone (Not Trust)", "model": "N/A", "ios": "?", "ecid": "—", "trusted": False, "storage": None},
            )
            self.assertEqual("", str(card_untrusted.lbl_storage.cget("text")))

            card_untrusted.update_trust_status(
                True,
                {"name": "iPhone", "model": "iPhone13,1", "ios": "26.6.1", "ecid": "123", "trusted": True, "storage": st_heavy},
            )
            self.assertEqual("36/64GB", str(card_untrusted.lbl_storage.cget("text")))
            self.assertEqual("#FCA5A5", str(card_untrusted.lbl_storage.cget("fg")))

            card_fast = BB_RB.DeviceCard(
                root,
                "00008101-001038C03AC0001E",
                {"name": "iPhone", "model": "iPhone13,1", "ios": "26.6.1", "ecid": "456", "trusted": True, "storage": st_fast},
            )
            self.assertEqual("33/64GB", str(card_fast.lbl_storage.cget("text")))
            self.assertEqual("#94A3B8", str(card_fast.lbl_storage.cget("fg")))
        finally:
            root.destroy()

    def test_batch_clean_heavy_devices_cleans_only_idle_red_and_refreshes_storage(self):
        """Nút Dọn máy đỏ chỉ dọn máy báo đỏ đang rảnh, gỡ đúng TikTok đã cài + xóa crashlog + cập nhật lại badge dung lượng."""
        root = BB_RB.tk.Tk()
        root.withdraw()
        try:
            btn = BB_RB.tk.Button(root, text="Dọn máy đỏ (0)", state="disabled")
            heavy_st = {"used_gb": 40.0, "total_gb": 64, "free_gb": 16.0}
            clean_st = {"used_gb": 24.8, "total_gb": 64, "free_gb": 31.2}
            normal_st = {"used_gb": 23.5, "total_gb": 64, "free_gb": 32.5}

            card_heavy = BB_RB.DeviceCard(
                root, "u_heavy_idle",
                {"name": "iPhone", "model": "iPhone13,1", "ios": "27.2.1", "ecid": "1", "trusted": True, "storage": dict(heavy_st)},
            )
            card_busy = BB_RB.DeviceCard(
                root, "u_heavy_busy",
                {"name": "iPhone", "model": "iPhone13,1", "ios": "27.2", "ecid": "2", "trusted": True, "storage": dict(heavy_st)},
            )
            card_normal = BB_RB.DeviceCard(
                root, "u_normal",
                {"name": "iPhone", "model": "iPhone13,1", "ios": "26.6.1", "ecid": "3", "trusted": True, "storage": dict(normal_st)},
            )

            messages = []
            app = types.SimpleNamespace(
                lock=threading.Lock(),
                operations=BB_RB.OperationRegistry(),
                active_restores={"u_heavy_busy"},
                active_backups=set(),
                active_activates=set(),
                auto_activate_queue=[],
                reboot_tracker=RebootTracker(),
                _reboot_hidden_cards=set(),
                btn_clean_heavy=btn,
                _clean_heavy_state=(False, 0),
                rows={"u_heavy_idle": card_heavy, "u_heavy_busy": card_busy, "u_normal": card_normal},
                _require_license=lambda: True,
                log=lambda *args, **kwargs: messages.append((args, kwargs)),
            )
            app._begin_operation = types.MethodType(BB_RB.App._begin_operation, app)
            app._clean_heavy_worker = types.MethodType(BB_RB.App._clean_heavy_worker, app)
            app.batch_clean_heavy_devices = types.MethodType(BB_RB.App.batch_clean_heavy_devices, app)

            BB_RB.App._update_clean_heavy_button(app, 1)
            self.assertEqual("normal", str(btn.cget("state")))
            self.assertEqual("Dọn máy đỏ (1)", str(btn.cget("text")))

            stream_cmds = []

            def fake_stream(cmd, on_line=None, **_kw):
                stream_cmds.append(cmd)
                return 0, []

            def fake_capture(cmd, timeout=10):
                if "list" in cmd:
                    return 0, "CFBundleIdentifier\ncom.ss.iphone.ugc.tiktok.lite - TikTok Lite"
                if "--remove-all" in cmd:
                    return 0, "No crash reports found."
                return 0, ""

            with patch.object(BB_RB, "which_tool", side_effect=lambda name: f"{name}.exe"), patch.object(
                BB_RB.messagebox, "askyesno", return_value=True
            ), patch.object(
                BB_RB, "pair_validate", return_value=True
            ), patch.object(
                BB_RB, "run_capture", side_effect=fake_capture
            ) as cap, patch.object(
                BB_RB, "run_stream", side_effect=fake_stream
            ), patch.object(
                BB_RB, "get_device_storage_usage", return_value=clean_st
            ), patch.object(
                BB_RB.time, "sleep"
            ), patch.object(
                BB_RB.threading, "Thread", _ImmediateThread
            ):
                ok = app.batch_clean_heavy_devices()

            self.assertTrue(ok)
            self.assertEqual(
                [["ideviceinstaller", "-u", "u_heavy_idle", "uninstall", "com.ss.iphone.ugc.tiktok.lite"]],
                stream_cmds,
            )
            self.assertTrue(any("--remove-all" in c.args[0] and "u_heavy_idle" in c.args[0] for c in cap.call_args_list))
            self.assertEqual("25/64GB", str(card_heavy.lbl_storage.cget("text")))
            self.assertEqual("#94A3B8", str(card_heavy.lbl_storage.cget("fg")))
            self.assertEqual("disabled", str(btn.cget("state")))
            self.assertEqual("Dọn máy đỏ (0)", str(btn.cget("text")))
            self.assertEqual({}, app.operations.snapshot())
        finally:
            root.destroy()

    def test_poll_once_keeps_cached_info_during_reboot_reconnect_without_ideviceinfo_burst(self):
        """Máy đang reboot giữ nguyên cache info (trusted=True) dù trust thoáng False rồi True, không gọi _build_info chen lúc đang Restore."""
        from concurrent.futures import ThreadPoolExecutor

        build_calls = []
        app = types.SimpleNamespace(
            operations=BB_RB.OperationRegistry(),
            reboot_tracker=RebootTracker(),
            _build_info=lambda u, is_trusted=True: build_calls.append((u, is_trusted)) or {
                "name": "iPhone", "ios": "26.6.1", "ios_t": (26, 6, 1), "trusted": is_trusted
            },
            _queue_poll_sync=lambda *_a: None,
        )
        app.operations.begin("u-restoring", "restore")
        app.reboot_tracker.mark("u-reboot", timeout=135.0)
        info_cache = {
            "u-restoring": {"name": "iPhone", "ios": "26.6.1", "ios_t": (26, 6, 1), "trusted": True},
            "u-reboot": {"name": "iPhone", "ios": "26.6.1", "ios_t": (26, 6, 1), "trusted": True},
        }
        ios_retry_ts = {}
        BB_RB.TRUSTED_CACHE.add("u-restoring")
        try:
            with ThreadPoolExecutor(max_workers=2) as executor:
                # Nhịp 1: u-reboot vừa kết nối lại sau reboot, check_device_trust thoáng False
                with patch.object(BB_RB, "poll_connected_udids", return_value=["u-restoring", "u-reboot"]), patch.object(
                    BB_RB, "check_device_trust", return_value=False
                ):
                    BB_RB.App._poll_once(app, executor, info_cache, ios_retry_ts)
                self.assertEqual([], build_calls)
                self.assertTrue(info_cache["u-reboot"]["trusted"])

                # Nhịp 2: u-reboot xác nhận trust True trong khi u-restoring vẫn đang truyền dữ liệu
                with patch.object(BB_RB, "poll_connected_udids", return_value=["u-restoring", "u-reboot"]), patch.object(
                    BB_RB, "check_device_trust", return_value=True
                ):
                    BB_RB.App._poll_once(app, executor, info_cache, ios_retry_ts)
                self.assertEqual([], build_calls)
                self.assertTrue(info_cache["u-reboot"]["trusted"])
        finally:
            BB_RB.TRUSTED_CACHE.discard("u-restoring")
            BB_RB.TRUSTED_CACHE.discard("u-reboot")

    def test_auto_reboot_ios27_waits_longer_when_slow_device_still_in_first_reboot(self):
        """Nếu máy iOS 27 chậm vẫn đang trong reboot_tracker lần 1 thì không cắt ngang sau 35s mà đợi đủ grace 75s để reboot cùng lúc."""
        app = types.SimpleNamespace(
            lock=threading.Lock(),
            operations=BB_RB.OperationRegistry(),
            active_restores=set(),
            active_backups=set(),
            active_activates=set(),
            auto_activate_queue=[],
            reboot_tracker=RebootTracker(),
            _reboot_hidden_cards=set(),
            var_auto_reboot_ios27=_Value(True),
            rows={
                "u27_fast": types.SimpleNamespace(
                    info={"ios": "27.2", "trusted": True},
                    push_step=lambda *_a, **_kw: None,
                    set_pct=lambda *_a, **_kw: None,
                ),
                "u27_slow": types.SimpleNamespace(
                    info={"ios": "27.3", "trusted": True},
                    push_step=lambda *_a, **_kw: None,
                    set_pct=lambda *_a, **_kw: None,
                ),
            },
            _require_license=lambda: True,
            log=lambda *_a, **_kw: None,
        )
        app.reboot_tracker.mark("u27_slow", timeout=135.0)
        app._begin_operation = types.MethodType(BB_RB.App._begin_operation, app)
        app._launch_power_worker = types.MethodType(BB_RB.App._launch_power_worker, app)
        app._reboot_worker = types.MethodType(BB_RB.App._reboot_worker, app)

        poll_calls = [0]
        mono_values = iter([100.0, 110.0, 120.0, 130.0])

        def fake_connected(timeout=8):
            poll_calls[0] += 1
            if poll_calls[0] == 3:
                app.reboot_tracker.clear("u27_slow")
            return ["u27_fast", "u27_slow"]

        with patch.object(BB_RB, "POST_RESTORE_IOS27_REBOOT_POLL_INTERVAL", 0), patch.object(
            BB_RB, "POST_RESTORE_IOS27_REBOOT_MAX_CHECKS", 5
        ), patch.object(
            BB_RB, "POST_RESTORE_IOS27_STRAGGLER_GRACE_SECONDS", 0.0
        ), patch.object(
            BB_RB, "POST_RESTORE_IOS27_REBOOTING_GRACE_SECONDS", 75.0
        ), patch.object(
            BB_RB, "POST_RESTORE_IOS27_MIN_SETTLE_SECONDS", 0.0
        ), patch.object(
            BB_RB, "check_ios27_post_restore_ready", return_value=(True, "installd thấy com.ss.iphone.ugc.tiktok.lite")
        ), patch.object(
            BB_RB.time, "monotonic", side_effect=lambda: next(mono_values)
        ), patch.object(
            BB_RB.time, "sleep"
        ), patch.object(
            BB_RB, "get_connected_udids", side_effect=fake_connected
        ), patch.object(
            BB_RB, "which_tool", return_value="idevicediagnostics.exe"
        ), patch.object(
            BB_RB.threading, "Thread", _ImmediateThread
        ), patch.object(
            BB_RB, "run_capture", return_value=(0, "Restarting device.")
        ) as cap:
            BB_RB.App._run_post_restore_ios27_reboot_batch(app, ["u27_fast", "u27_slow"])

        self.assertEqual(3, poll_calls[0])
        self.assertEqual(
            [
                ["idevicediagnostics.exe", "-u", "u27_fast", "restart"],
                ["idevicediagnostics.exe", "-u", "u27_slow", "restart"],
            ],
            [c.args[0] for c in cap.call_args_list],
        )

    def test_device_card_omits_udid_and_ipa_labels_for_compact_grid(self):
        """Thẻ thiết bị bỏ cả dòng UDID và '(Chưa có IPA ký)' / set_ipa_match để lưới 20 máy gọn chiều cao, vẫn giữ self.udid + badge dung lượng."""
        root = BB_RB.tk.Tk()
        root.withdraw()
        try:
            udid = "00008101-001140442669003A"
            card = BB_RB.DeviceCard(
                root,
                udid,
                {
                    "name": "iPhone",
                    "ios": "26.6.1",
                    "model": "iPhone13,1",
                    "ecid": "123",
                    "trusted": True,
                    "storage": {"used_gb": 25.0, "total_gb": 64, "free_gb": 31.0},
                },
            )
            self.assertEqual(udid, card.udid)
            self.assertFalse(hasattr(card, "lbl_udid"))
            self.assertFalse(hasattr(card, "_restore_udid_display"))
            self.assertFalse(hasattr(card, "set_ipa_match"))
            self.assertEqual("25/64GB", str(card.lbl_storage.cget("text")))
        finally:
            root.destroy()

    def test_ipa_tab_removed_and_seven_utility_buttons_exposed_on_top_bar(self):
        """Tab Cài IPA bị gỡ hoàn toàn khỏi App; 7 nút tiện ích giữ nguyên trên hàng 3 top_card."""
        for removed_attr in (
            "_setup_ipa_panel",
            "_switch_to_ipa",
            "start_install_ipa_all",
            "_install_ipa_worker",
            "_update_all_cards_ipa_status",
            "_check_device_ipa_match",
            "_refresh_ipa_list",
        ):
            self.assertFalse(hasattr(BB_RB.App, removed_attr), f"Must remove {removed_attr}")
        self.assertFalse(hasattr(BB_RB, "install_ipa"))
        self.assertNotIn("ipasDir", BB_RB.DEFAULT_SETTINGS)

        # Kiểm tra App._setup_ui dựng đủ 7 nút tiện ích và đúng 2 tab Restore/Backup (không còn btn_tab_ipa)
        root = BB_RB.tk.Tk()
        root.withdraw()
        try:
            frame = BB_RB.tk.Frame(root)
            for name, value in (
                ("var_lang_locale", BB_RB.tk.StringVar(value="ja_JP|ja")),
                ("var_set_lang_after_active", BB_RB.tk.BooleanVar(value=True)),
                ("var_show_extra_tabs", BB_RB.tk.BooleanVar(value=True)),
                ("var_custom_webclip_link", BB_RB.tk.StringVar(value="")),
                ("var_custom_webclip_link2", BB_RB.tk.StringVar(value="")),
                ("var_active_store", BB_RB.tk.StringVar(value="A")),
                ("var_auto_activate_after_restore", BB_RB.tk.BooleanVar(value=False)),
                ("var_auto_webclip_after_restore", BB_RB.tk.BooleanVar(value=False)),
                ("var_auto_block_update_after_restore", BB_RB.tk.BooleanVar(value=False)),
                ("var_auto_reboot_ios27", BB_RB.tk.BooleanVar(value=False)),
                ("restore_done_count", 0),
                ("daily_restore_count", 0),
                ("hourly_restore_stats", BB_RB.HourlyRestoreStats("2026-12-12", {})),
            ):
                setattr(frame, name, value)
            for method_name in (
                "_setup_restore_panel",
                "_setup_backup_panel",
                "_switch_to_restore",
                "_switch_to_backup",
                "_toggle_extra_tabs",
                "_save_settings_from_ui",
                "_bind_context_menu",
                "_on_store_switch",
                "_on_canvas_configure",
                "_hide_confirm_frame",
                "_execute_confirmed_restore",
                "_show_hourly_restore_history",
                "_confirm_reset_daily_restore_counter",
                "_reset_restore_counter",
                "open_lang_popup",
                "set_language_locale_all",
                "batch_activate_all",
                "create_custom_webclip_all",
                "install_tiktok_webclip_all",
                "install_tiktok_lite_webclip_all",
                "install_tiktok_pro_webclip_all",
                "batch_reboot_all",
                "batch_shutdown_all",
                "batch_erase_all",
                "batch_block_update_all",
                "batch_unblock_update_all",
                "batch_clear_crashlogs_all",
                "batch_enable_devmode_all",
                "batch_clean_heavy_devices",
                "batch_reboot_ios27",
                "start_backup_all",
                "start_restore_all",
                "_confirm_reset_restore_counter",
                "_browse",
            ):
                setattr(frame, method_name, lambda *_a, **_kw: None)
            frame._switch_to_restore = types.MethodType(BB_RB.App._switch_to_restore, frame)
            frame._switch_to_backup = types.MethodType(BB_RB.App._switch_to_backup, frame)
            frame._apply_extra_tabs_visibility = types.MethodType(BB_RB.App._apply_extra_tabs_visibility, frame)
            frame._setup_restore_panel = types.MethodType(BB_RB.App._setup_restore_panel, frame)
            frame._setup_backup_panel = types.MethodType(BB_RB.App._setup_backup_panel, frame)

            BB_RB.App._setup_ui(frame)

            self.assertFalse(hasattr(frame, "btn_tab_ipa"))
            self.assertFalse(hasattr(frame, "frame_ipa_panel"))
            self.assertTrue(hasattr(frame, "btn_tab_restore"))
            self.assertTrue(hasattr(frame, "btn_tab_backup"))

            util_buttons = (
                "btn_util_reboot",
                "btn_util_shutdown",
                "btn_util_erase",
                "btn_util_block_update",
                "btn_util_unblock_update",
                "btn_util_clear_crashlog",
                "btn_util_devmode",
            )
            for bname in util_buttons:
                self.assertTrue(hasattr(frame, bname), f"Missing {bname}")
                self.assertTrue(getattr(frame, bname).winfo_exists())
        finally:
            root.destroy()

    def test_auto_reboot_ios27_waits_for_per_device_settle_and_installd_tiktok(self):
        """iOS 27 vừa sáng đèn phải đợi ổn định tối thiểu 15s (reset nếu rớt USB) và thấy TikTok qua installd mới reboot."""
        messages = []
        steps_seen = []
        app = types.SimpleNamespace(
            lock=threading.Lock(),
            operations=BB_RB.OperationRegistry(),
            active_restores=set(),
            active_backups=set(),
            active_activates=set(),
            auto_activate_queue=[],
            reboot_tracker=RebootTracker(),
            _reboot_hidden_cards=set(),
            var_auto_reboot_ios27=_Value(True),
            rows={
                "u27_last": types.SimpleNamespace(
                    info={"ios": "27.3", "trusted": True},
                    push_step=lambda msg: steps_seen.append(msg),
                    set_pct=lambda *_a, **_kw: None,
                ),
            },
            _require_license=lambda: True,
            log=lambda udid, msg, **kwargs: messages.append((udid, msg, kwargs)),
        )
        app._begin_operation = types.MethodType(BB_RB.App._begin_operation, app)
        app._launch_power_worker = types.MethodType(BB_RB.App._launch_power_worker, app)
        app._reboot_worker = types.MethodType(BB_RB.App._reboot_worker, app)

        # Polls:
        # 1 (t=100): connected, first_seen=100 -> settled=0 < 15 -> wait
        # 2 (t=110): connected -> settled=10 < 15 -> wait
        # 3 (t=112): disconnected -> reset reconnected_at
        # 4 (t=114): reconnected -> first_seen=114 -> settled=0 < 15 -> wait
        # 5 (t=130): connected -> settled=16 >= 15, ideviceinstaller returns rc=1 -> wait
        # 6 (t=132): connected -> settled=18 >= 15, ideviceinstaller returns only notes.3u -> wait
        # 7 (t=134): connected -> settled=20 >= 15, ideviceinstaller returns tiktok.lite -> ready & reboot!
        poll_calls = [0]
        mono_values = iter([100.0, 110.0, 112.0, 114.0, 130.0, 132.0, 134.0])

        def fake_connected(timeout=8):
            poll_calls[0] += 1
            if poll_calls[0] == 3:
                return []
            return ["u27_last"]

        def fake_which(name):
            if name == "ideviceinstaller":
                return "ideviceinstaller.exe"
            if name == "idevicediagnostics":
                return "idevicediagnostics.exe"
            return None

        run_capture_calls = []

        def fake_run_capture(cmd, timeout=30):
            run_capture_calls.append(list(cmd))
            if cmd[0] == "ideviceinstaller.exe":
                idx = sum(1 for c in run_capture_calls if c[0] == "ideviceinstaller.exe")
                if idx == 1:
                    return (1, "ERROR: Could not connect to lockdownd")
                if idx == 2:
                    return (0, 'CFBundleIdentifier, CFBundleShortVersionString, CFBundleDisplayName\nnotes.3u, "2.1.3", "3uTools"')
                return (
                    0,
                    'CFBundleIdentifier, CFBundleShortVersionString, CFBundleDisplayName\ncom.ss.iphone.ugc.tiktok.lite, "48.1.0", "TikTokLite"\nnotes.3u, "2.1.3", "3uTools"',
                )
            return (0, "Restarting device.")

        with patch.object(BB_RB, "POST_RESTORE_IOS27_REBOOT_POLL_INTERVAL", 0), patch.object(
            BB_RB, "POST_RESTORE_IOS27_REBOOT_MAX_CHECKS", 10
        ), patch.object(
            BB_RB, "POST_RESTORE_IOS27_MIN_SETTLE_SECONDS", 15.0
        ), patch.object(
            BB_RB, "POST_RESTORE_IOS27_APP_READY_MAX_WAIT_SECONDS", 35.0
        ), patch.object(
            BB_RB.time, "monotonic", side_effect=lambda: next(mono_values)
        ), patch.object(
            BB_RB.time, "sleep"
        ), patch.object(
            BB_RB, "get_connected_udids", side_effect=fake_connected
        ), patch.object(
            BB_RB, "which_tool", side_effect=fake_which
        ), patch.object(
            BB_RB.threading, "Thread", _ImmediateThread
        ), patch.object(
            BB_RB, "run_capture", side_effect=fake_run_capture
        ):
            BB_RB.App._run_post_restore_ios27_reboot_batch(app, ["u27_last"])

        self.assertEqual(7, poll_calls[0])
        installer_calls = [c for c in run_capture_calls if c[0] == "ideviceinstaller.exe"]
        restart_calls = [c for c in run_capture_calls if c[0] == "idevicediagnostics.exe"]
        self.assertEqual(3, len(installer_calls))
        self.assertEqual([["idevicediagnostics.exe", "-u", "u27_last", "restart"]], restart_calls)
        self.assertTrue(any("Chờ ổn định iOS 27" in s for s in steps_seen))
        self.assertTrue(any("Chờ installd nhận TikTok" in s for s in steps_seen))
        self.assertTrue(
            any(
                u == "u27_last" and "installd thấy com.ss.iphone.ugc.tiktok.lite" in m
                for u, m, _ in messages
            )
        )

    def test_auto_reboot_ios27_app_ready_timeout_fallback_and_bundle_id_parsing(self):
        """Kiểm tra parse_installed_bundle_ids, check_ios27_post_restore_ready và cơ chế fallback sau 35s nếu thiếu TikTok."""
        parsed = BB_RB.parse_installed_bundle_ids(
            'CFBundleIdentifier, CFBundleShortVersionString, CFBundleDisplayName\n'
            'com.example.com.ss.iphone.ugc.tiktok, "1.0", "Decoy"\n'
            'com.ss.iphone.ugc.tiktok.lite, "48.1.0", "TikTokLite"\n'
            'notes.3u - 2.1.3 - 3uTools\n'
        )
        self.assertEqual(
            {"com.example.com.ss.iphone.ugc.tiktok", "com.ss.iphone.ugc.tiktok.lite", "notes.3u"},
            parsed,
        )

        # Decoy substring không được tính là match thật
        with patch.object(BB_RB, "which_tool", return_value="ideviceinstaller.exe"), patch.object(
            BB_RB, "run_capture", return_value=(0, 'CFBundleIdentifier\ncom.example.com.ss.iphone.ugc.tiktok, "1.0", "Decoy"')
        ):
            ok, detail = BB_RB.check_ios27_post_restore_ready("u27")
        self.assertFalse(ok)
        self.assertIn("chưa thấy gói TikTok", detail)

        # Match chính xác cho TikTok / Musically / TikTok Pro
        for bid in ("com.ss.iphone.ugc.tiktok.lite", "com.zhiliaoapp.musically", "com.ss.iphone.ugc.tiktok.pro"):
            with patch.object(BB_RB, "which_tool", return_value="ideviceinstaller.exe"), patch.object(
                BB_RB, "run_capture", return_value=(0, f'CFBundleIdentifier\n{bid}, "1.0", "App"')
            ):
                ok, detail = BB_RB.check_ios27_post_restore_ready("u27")
            self.assertTrue(ok)
            self.assertIn(bid, detail)

        # Thiếu ideviceinstaller -> fallback trả True dựa vào mốc ổn định
        with patch.object(BB_RB, "which_tool", return_value=None):
            ok, detail = BB_RB.check_ios27_post_restore_ready("u27")
        self.assertTrue(ok)
        self.assertIn("không có ideviceinstaller", detail)

        # Trong _run_post_restore_ios27_reboot_batch: vượt quá 15s (t=120) vẫn đợi, tới >=35s (t=136) mới fallback reboot kèm warning
        messages = []
        app = types.SimpleNamespace(
            lock=threading.Lock(),
            operations=BB_RB.OperationRegistry(),
            active_restores=set(),
            active_backups=set(),
            active_activates=set(),
            auto_activate_queue=[],
            reboot_tracker=RebootTracker(),
            _reboot_hidden_cards=set(),
            var_auto_reboot_ios27=_Value(True),
            rows={
                "u27_notik": types.SimpleNamespace(
                    info={"ios": "27.2", "trusted": True},
                    push_step=lambda *_a, **_kw: None,
                    set_pct=lambda *_a, **_kw: None,
                ),
            },
            _require_license=lambda: True,
            log=lambda udid, msg, **kwargs: messages.append((udid, msg, kwargs)),
        )
        app._begin_operation = types.MethodType(BB_RB.App._begin_operation, app)
        app._launch_power_worker = types.MethodType(BB_RB.App._launch_power_worker, app)
        app._reboot_worker = types.MethodType(BB_RB.App._reboot_worker, app)

        mono_values = iter([100.0, 120.0, 134.0, 136.0])

        def fake_which(name):
            if name == "ideviceinstaller":
                return "ideviceinstaller.exe"
            if name == "idevicediagnostics":
                return "idevicediagnostics.exe"
            return None

        run_capture_calls = []

        def fake_run_capture(cmd, timeout=30):
            run_capture_calls.append(list(cmd))
            if cmd[0] == "ideviceinstaller.exe":
                return (0, 'CFBundleIdentifier, CFBundleShortVersionString, CFBundleDisplayName\nnotes.3u, "2.1.3", "3uTools"')
            return (0, "Restarting device.")

        with patch.object(BB_RB, "POST_RESTORE_IOS27_REBOOT_POLL_INTERVAL", 0), patch.object(
            BB_RB, "POST_RESTORE_IOS27_REBOOT_MAX_CHECKS", 10
        ), patch.object(
            BB_RB, "POST_RESTORE_IOS27_MIN_SETTLE_SECONDS", 15.0
        ), patch.object(
            BB_RB, "POST_RESTORE_IOS27_APP_READY_MAX_WAIT_SECONDS", 35.0
        ), patch.object(
            BB_RB.time, "monotonic", side_effect=lambda: next(mono_values)
        ), patch.object(
            BB_RB.time, "sleep"
        ), patch.object(
            BB_RB, "get_connected_udids", return_value=["u27_notik"]
        ), patch.object(
            BB_RB, "which_tool", side_effect=fake_which
        ), patch.object(
            BB_RB.threading, "Thread", _ImmediateThread
        ), patch.object(
            BB_RB, "run_capture", side_effect=fake_run_capture
        ):
            BB_RB.App._run_post_restore_ios27_reboot_batch(app, ["u27_notik"])

        installer_calls = [c for c in run_capture_calls if c[0] == "ideviceinstaller.exe"]
        restart_calls = [c for c in run_capture_calls if c[0] == "idevicediagnostics.exe"]
        self.assertEqual(3, len(installer_calls))  # checks at t=120, 134, 136
        self.assertEqual([["idevicediagnostics.exe", "-u", "u27_notik", "restart"]], restart_calls)
        self.assertTrue(
            any(
                u == "u27_notik"
                and kwargs.get("is_warn")
                and "vẫn đưa vào nhóm reboot để tránh treo đợt" in m
                for u, m, kwargs in messages
            )
        )

    def test_auto_reboot_ios27_uses_pre_recorded_reconnect_timestamp_and_retries_transient_installd(self):
        """_sync_cards ghi mốc sáng đèn thực; Tự Reboot iOS 27 dùng lại để bỏ qua chờ 15s thừa và vẫn retry nếu installd lỗi thoáng qua."""
        # 1) Kiểm tra _sync_cards ghi & xóa _reboot_reconnected_at
        card = types.SimpleNamespace(
            info={"name": "iPhone", "ios": "27.2", "trusted": True},
            push_step=lambda *_a, **_kw: None,
            set_pct=lambda *_a, **_kw: None,
            set_slot=lambda *_a, **_kw: None,
            grid_forget=lambda: None,
            grid=lambda **_kw: None,
            destroy=lambda: None,
            update_trust_status=lambda *_a, **_kw: None,
        )
        lbl = types.SimpleNamespace(config=lambda **_kw: None)
        sync_app = types.SimpleNamespace(
            rows={"u27_early": card},
            lock=threading.Lock(),
            reboot_tracker=RebootTracker(),
            _reboot_hidden_cards=set(),
            _reboot_reconnected_at={},
            log=lambda *_a, **_kw: None,
            _build_info=lambda udid, is_trusted=True: {"name": "iPhone", "ios": "27.2", "trusted": is_trusted},
            _relayout_cards=lambda: None,
            _refresh_mascot_state=lambda *_a, **_kw: None,
            lbl_dev_count=lbl,
            lbl_trust_count=lbl,
            lbl_untrust_count=lbl,
            lbl_log_dev_info=lbl,
        )
        sync_app.reboot_tracker.mark("u27_early", timeout=135.0)
        with patch.object(BB_RB.time, "monotonic", return_value=100.0):
            BB_RB.App._sync_cards(sync_app, ["u27_early"], {"u27_early": True})
            self.assertNotIn("u27_early", sync_app._reboot_reconnected_at)
            BB_RB.App._sync_cards(sync_app, [], {})
            self.assertNotIn("u27_early", sync_app._reboot_reconnected_at)
            BB_RB.App._sync_cards(sync_app, ["u27_early"], {"u27_early": True})
        self.assertEqual(100.0, sync_app._reboot_reconnected_at["u27_early"])

        # Rút USB -> xóa mốc đã ghi
        BB_RB.App._sync_cards(sync_app, [], {})
        self.assertNotIn("u27_early", sync_app._reboot_reconnected_at)

        # 2) Máy đã sáng đèn sẵn từ t=100.0; batch bắt đầu lúc t=146.0 -> kiểm tra installd 1 lần rồi reboot ngay (0 lần sleep)
        messages = []
        app = types.SimpleNamespace(
            lock=threading.Lock(),
            operations=BB_RB.OperationRegistry(),
            active_restores=set(),
            active_backups=set(),
            active_activates=set(),
            auto_activate_queue=[],
            reboot_tracker=RebootTracker(),
            _reboot_hidden_cards=set(),
            _reboot_reconnected_at={"u27_early": 100.0},
            var_auto_reboot_ios27=_Value(True),
            rows={
                "u27_early": types.SimpleNamespace(
                    info={"ios": "27.2", "trusted": True},
                    push_step=lambda *_a, **_kw: None,
                    set_pct=lambda *_a, **_kw: None,
                ),
            },
            _require_license=lambda: True,
            log=lambda udid, msg, **kwargs: messages.append((udid, msg, kwargs)),
        )
        app._begin_operation = types.MethodType(BB_RB.App._begin_operation, app)
        app._launch_power_worker = types.MethodType(BB_RB.App._launch_power_worker, app)
        app._reboot_worker = types.MethodType(BB_RB.App._reboot_worker, app)

        def fake_which(name):
            if name == "ideviceinstaller":
                return "ideviceinstaller.exe"
            if name == "idevicediagnostics":
                return "idevicediagnostics.exe"
            return None

        calls_fast = []

        def fake_run_fast(cmd, timeout=30):
            calls_fast.append(list(cmd))
            if cmd[0] == "ideviceinstaller.exe":
                return (0, 'CFBundleIdentifier\ncom.ss.iphone.ugc.tiktok.lite, "48.1.0", "TikTokLite"')
            return (0, "Restarting device.")

        sleeps_fast = []
        with patch.object(BB_RB, "POST_RESTORE_IOS27_REBOOT_POLL_INTERVAL", 2.0), patch.object(
            BB_RB, "POST_RESTORE_IOS27_REBOOT_MAX_CHECKS", 10
        ), patch.object(
            BB_RB, "POST_RESTORE_IOS27_MIN_SETTLE_SECONDS", 15.0
        ), patch.object(
            BB_RB, "POST_RESTORE_IOS27_APP_READY_MAX_WAIT_SECONDS", 35.0
        ), patch.object(
            BB_RB, "POST_RESTORE_IOS27_APP_CHECK_MIN_RETRY_SECONDS", 6.0
        ), patch.object(
            BB_RB.time, "monotonic", return_value=146.0
        ), patch.object(
            BB_RB.time, "sleep", side_effect=sleeps_fast.append
        ), patch.object(
            BB_RB, "get_connected_udids", return_value=["u27_early"]
        ), patch.object(
            BB_RB, "which_tool", side_effect=fake_which
        ), patch.object(
            BB_RB.threading, "Thread", _ImmediateThread
        ), patch.object(
            BB_RB, "run_capture", side_effect=fake_run_fast
        ):
            BB_RB.App._run_post_restore_ios27_reboot_batch(app, ["u27_early"])

        self.assertEqual([], sleeps_fast)
        self.assertEqual(
            [
                ["ideviceinstaller.exe", "-u", "u27_early", "list"],
                ["idevicediagnostics.exe", "-u", "u27_early", "restart"],
            ],
            calls_fast,
        )
        self.assertNotIn("u27_early", app._reboot_reconnected_at)
        self.assertTrue(
            any(u == "u27_early" and "ổn định 46.0s, installd thấy com.ss.iphone.ugc.tiktok.lite" in m for u, m, _ in messages)
        )

        # 3) Máy đã sáng đèn >=35s (t=100 -> 146) nhưng installd lỗi thoáng qua ở poll #1: KHÔNG fallback ngay, phải retry ít nhất MIN_RETRY_SECONDS
        messages_retry = []
        app_retry = types.SimpleNamespace(
            lock=threading.Lock(),
            operations=BB_RB.OperationRegistry(),
            active_restores=set(),
            active_backups=set(),
            active_activates=set(),
            auto_activate_queue=[],
            reboot_tracker=RebootTracker(),
            _reboot_hidden_cards=set(),
            _reboot_reconnected_at={"u27_early": 100.0},
            var_auto_reboot_ios27=_Value(True),
            rows={
                "u27_early": types.SimpleNamespace(
                    info={"ios": "27.2", "trusted": True},
                    push_step=lambda *_a, **_kw: None,
                    set_pct=lambda *_a, **_kw: None,
                ),
            },
            _require_license=lambda: True,
            log=lambda udid, msg, **kwargs: messages_retry.append((udid, msg, kwargs)),
        )
        app_retry._begin_operation = types.MethodType(BB_RB.App._begin_operation, app_retry)
        app_retry._launch_power_worker = types.MethodType(BB_RB.App._launch_power_worker, app_retry)
        app_retry._reboot_worker = types.MethodType(BB_RB.App._reboot_worker, app_retry)

        calls_retry = []

        def fake_run_retry(cmd, timeout=30):
            calls_retry.append(list(cmd))
            if cmd[0] == "ideviceinstaller.exe":
                inst_idx = sum(1 for c in calls_retry if c[0] == "ideviceinstaller.exe")
                if inst_idx == 1:
                    return (1, "ERROR: lockdownd busy")
                return (0, 'CFBundleIdentifier\ncom.ss.iphone.ugc.tiktok.lite, "48.1.0", "TikTokLite"')
            return (0, "Restarting device.")

        mono_retry = iter([146.0, 148.0])
        with patch.object(BB_RB, "POST_RESTORE_IOS27_REBOOT_POLL_INTERVAL", 0), patch.object(
            BB_RB, "POST_RESTORE_IOS27_REBOOT_MAX_CHECKS", 5
        ), patch.object(
            BB_RB, "POST_RESTORE_IOS27_MIN_SETTLE_SECONDS", 15.0
        ), patch.object(
            BB_RB, "POST_RESTORE_IOS27_APP_READY_MAX_WAIT_SECONDS", 35.0
        ), patch.object(
            BB_RB, "POST_RESTORE_IOS27_APP_CHECK_MIN_RETRY_SECONDS", 6.0
        ), patch.object(
            BB_RB.time, "monotonic", side_effect=lambda: next(mono_retry)
        ), patch.object(
            BB_RB.time, "sleep"
        ), patch.object(
            BB_RB, "get_connected_udids", return_value=["u27_early"]
        ), patch.object(
            BB_RB, "which_tool", side_effect=fake_which
        ), patch.object(
            BB_RB.threading, "Thread", _ImmediateThread
        ), patch.object(
            BB_RB, "run_capture", side_effect=fake_run_retry
        ):
            BB_RB.App._run_post_restore_ios27_reboot_batch(app_retry, ["u27_early"])

        installer_retry_calls = [c for c in calls_retry if c[0] == "ideviceinstaller.exe"]
        restart_retry_calls = [c for c in calls_retry if c[0] == "idevicediagnostics.exe"]
        self.assertEqual(2, len(installer_retry_calls))
        self.assertEqual([["idevicediagnostics.exe", "-u", "u27_early", "restart"]], restart_retry_calls)
        self.assertFalse(any(kwargs.get("is_warn") for _, _, kwargs in messages_retry))
        self.assertTrue(
            any(u == "u27_early" and "installd thấy com.ss.iphone.ugc.tiktok.lite" in m for u, m, _ in messages_retry)
        )


if __name__ == "__main__":
    unittest.main()
