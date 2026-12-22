import types
import unittest
from unittest.mock import Mock, patch

import BB_RB
from tiktool_core import RebootTracker


class RestoreGroupTests(unittest.TestCase):
    def _make_app(self):
        app = types.SimpleNamespace(
            device_groups={"u1": "1", "u2": "2", "u3": "2"},
            rows={
                "u1": types.SimpleNamespace(set_group=Mock()),
                "u2": types.SimpleNamespace(set_group=Mock()),
                "u3": types.SimpleNamespace(set_group=Mock()),
            },
            reboot_tracker=RebootTracker(),
            _reboot_hidden_cards=set(),
            logs=[],
        )
        app.log = lambda u, msg, **kw: app.logs.append((u, msg))
        app._save_settings_from_ui = Mock()
        app._update_restore_group_buttons = types.MethodType(BB_RB.App._update_restore_group_buttons, app)
        app._get_device_group = types.MethodType(BB_RB.App._get_device_group, app)
        app._toggle_device_group = types.MethodType(BB_RB.App._toggle_device_group, app)
        app._available_udids = types.MethodType(BB_RB.App._available_udids, app)
        return app

    def test_available_udids_filters_by_hub_group_and_skips_rebooting(self):
        app = self._make_app()
        app.reboot_tracker.mark("u3", timeout=60.0)

        self.assertEqual(["u1", "u2"], app._available_udids())
        self.assertEqual(["u1"], app._available_udids(group="1"))
        self.assertEqual(["u2"], app._available_udids(group="2"))

    def test_toggle_device_group_updates_card_and_saves(self):
        app = self._make_app()
        app._toggle_device_group("u1")
        self.assertEqual("2", app.device_groups["u1"])
        app.rows["u1"].set_group.assert_called_once_with("2")
        app._save_settings_from_ui.assert_called_once()

        app._toggle_device_group("u1")
        self.assertEqual("1", app.device_groups["u1"])
        app.rows["u1"].set_group.assert_called_with("1")

    def test_start_restore_all_warns_when_selected_group_has_no_ready_devices(self):
        app = self._make_app()
        app.device_groups = {"u1": "1"}
        app.rows = {"u1": types.SimpleNamespace(set_group=Mock())}
        app._require_license = lambda: True
        app.active_restores = set()

        with patch.object(BB_RB.messagebox, "showwarning") as warn:
            BB_RB.App.start_restore_all(app, group="2")
        warn.assert_called_once()
        self.assertIn("Nhóm 2", warn.call_args[0][1])

    def test_device_card_group_badge_defaults_n1_and_switches_to_n2(self):
        import tkinter as tk

        root = tk.Tk()
        root.withdraw()
        try:
            card = BB_RB.DeviceCard(
                root,
                "u1",
                {"name": "iPhone", "ios": "26.6.1", "model": "iPhone13,1", "ecid": "ABC", "trusted": True},
                app_ref=None,
            )
            self.assertEqual("1", card.group)
            self.assertEqual("Nhóm 1", card.btn_group.cget("text"))
            card.set_group("2")
            self.assertEqual("2", card.group)
            self.assertEqual("Nhóm 2", card.btn_group.cget("text"))
            card.set_group_visible(False)
            self.assertFalse(bool(card.btn_group.winfo_manager()))
            card.set_group_visible(True)
            self.assertEqual("pack", card.btn_group.winfo_manager())
        finally:
            root.destroy()

    def test_start_backup_all_filters_by_group_and_warns_when_group_empty(self):
        import tempfile
        import threading

        app = self._make_app()
        app._require_license = lambda: True
        app.lock = threading.Lock()
        app.var_tik = types.SimpleNamespace(get=lambda: False)
        app.var_lite = types.SimpleNamespace(get=lambda: True)
        app.var_pro = types.SimpleNamespace(get=lambda: False)
        app.operations = types.SimpleNamespace(end=Mock())
        started = []
        app._begin_operation = lambda u, kind: True
        app._reserve_backup_names = lambda root, udids: {u: f"1_{u}" for u in udids}
        app._backup_worker = lambda udid, *_a, **_kw: started.append(udid) or True

        class _ImmediateThread:
            def __init__(self, target, args=(), daemon=True):
                self._target = target
                self._args = args

            def start(self):
                self._target(*self._args)

        with tempfile.TemporaryDirectory() as tmpdir:
            app.lbl_path_gen = types.SimpleNamespace(cget=lambda _k: tmpdir)
            with patch.object(BB_RB.threading, "Thread", _ImmediateThread):
                BB_RB.App.start_backup_all(app, group="2")
            self.assertEqual(["u2", "u3"], started)
            self.assertTrue(any("[Nhóm 2]" in msg for _, msg in app.logs))

        app.device_groups = {"u1": "1"}
        app.rows = {"u1": types.SimpleNamespace(set_group=Mock())}
        with patch.object(BB_RB.messagebox, "showwarning") as warn:
            BB_RB.App.start_backup_all(app, group="2")
        warn.assert_called_once()
        self.assertIn("Nhóm 2", warn.call_args[0][1])

    def test_backup_group_buttons_update_counts_and_toggle_visibility(self):
        import tkinter as tk

        root = tk.Tk()
        root.geometry("1200x800")
        try:
            frame = tk.Frame(root)
            frame.pack(fill="both", expand=True)
            frame.frame_backup_panel = frame
            frame.var_show_groups = tk.BooleanVar(value=True)
            frame.device_groups = {"u1": "1", "u2": "2", "u3": "2"}
            frame.rows = {"u1": object(), "u2": object(), "u3": object()}
            frame._reboot_hidden_cards = set()
            frame._browse = lambda *_a: None
            frame._save_settings_from_ui = lambda *_a: None
            frame.start_backup_all = lambda *_a, **_kw: None
            frame._apply_groups_visibility = types.MethodType(BB_RB.App._apply_groups_visibility, frame)

            BB_RB.App._setup_backup_panel(frame)
            BB_RB.App._update_restore_group_buttons(frame)
            root.update()

            self.assertIn("SAO LƯU NHÓM 1 TRÁI (1)", frame.btn_backup_group1.text)
            self.assertIn("SAO LƯU NHÓM 2 PHẢI (2)", frame.btn_backup_group2.text)
            self.assertEqual("place", frame.btn_backup_group1.winfo_manager())
            self.assertEqual("place", frame.btn_backup_group2.winfo_manager())
            self.assertEqual("", frame.btn_start_backup.winfo_manager())

            frame.var_show_groups.set(False)
            frame._apply_groups_visibility()
            root.update()
            self.assertEqual("place", frame.btn_start_backup.winfo_manager())
            self.assertEqual("", frame.btn_backup_group1.winfo_manager())
            self.assertEqual("", frame.btn_backup_group2.winfo_manager())
        finally:
            root.destroy()


if __name__ == "__main__":
    unittest.main()
