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


if __name__ == "__main__":
    unittest.main()
