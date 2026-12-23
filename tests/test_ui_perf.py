import threading
import types
import unittest
from unittest.mock import Mock, patch

import BB_RB
from tiktool_core import HourlyRestoreStats


class UiPerformanceAndStabilityTests(unittest.TestCase):
    def test_burst_count_restore_done_coalesces_store_scans_and_skips_duplicate_settings_save(self):
        after_callbacks = {}
        next_id = [0]

        def fake_after(delay, fn):
            next_id[0] += 1
            aid = f"after#{next_id[0]}"
            after_callbacks[aid] = (delay, fn)
            return aid

        def fake_after_cancel(aid):
            after_callbacks.pop(aid, None)

        ui_posts = []
        scan_calls = []

        app = types.SimpleNamespace(
            var_active_store=types.SimpleNamespace(get=lambda: "A"),
            lbl_path_a=types.SimpleNamespace(cget=lambda _k: "F:/StoreA"),
            lbl_path_b=types.SimpleNamespace(cget=lambda _k: "F:/Recycle Bin"),
            lbl_stat_tong_kho=types.SimpleNamespace(config=Mock()),
            lbl_stat_da_chuyen=types.SimpleNamespace(config=Mock()),
            lbl_stat_con_lai=types.SimpleNamespace(config=Mock()),
            restore_done_count=0,
            daily_restore_date="2026-12-23",
            daily_restore_count=0,
            hourly_restore_stats=HourlyRestoreStats("2026-12-23", {}),
            _store_counts_cache={"F:/StoreA": 50, "F:/Recycle Bin": 178},
            _store_scan_lock=threading.Lock(),
            _store_scan_running=False,
            _store_scan_pending=None,
            _store_scan_after_id=None,
            _save_daily_restore_stats=Mock(),
            _save_settings_from_ui=Mock(),
            _update_restore_counter=Mock(),
            after=fake_after,
            after_cancel=fake_after_cancel,
            _post_ui=lambda fn, *a, **kw: ui_posts.append((fn, a, kw)),
            _count_backups_in_dir=lambda p: (scan_calls.append(p) or (36 if p == "F:/StoreA" else 192)),
        )
        app._on_store_switch = types.MethodType(BB_RB.App._on_store_switch, app)

        class _ImmediateThread:
            def __init__(self, target, args=(), daemon=True):
                self._target = target
                self._args = args

            def start(self):
                self._target(*self._args)

        # Simulate 14 devices finishing a restore batch back-to-back on UI queue
        for _ in range(14):
            BB_RB.App._count_restore_done(app)

        # Zero synchronous disk scans on UI thread, zero redundant full settings saves
        self.assertEqual([], scan_calls)
        self.assertEqual(0, app._save_settings_from_ui.call_count)
        self.assertEqual(14, app._save_daily_restore_stats.call_count)
        # Debounce cancelled 13 timers -> only 1 pending timer remains
        self.assertEqual(1, len(after_callbacks))

        # Fire the single debounced timer
        _, timer_fn = next(iter(after_callbacks.values()))
        with patch.object(BB_RB.threading, "Thread", _ImmediateThread):
            timer_fn()

        # Exactly 1 scan of StoreA + 1 scan of StoreB ran in background worker
        self.assertEqual(["F:/StoreA", "F:/Recycle Bin"], scan_calls)
        self.assertEqual(1, len(ui_posts))
        fn, args, kwargs = ui_posts[0]
        fn(*args, **kwargs)

        self.assertEqual(36, app._store_counts_cache["F:/StoreA"])
        self.assertEqual(192, app._store_counts_cache["F:/Recycle Bin"])
        app.lbl_stat_con_lai.config.assert_called_with(text="36")
        app.lbl_stat_da_chuyen.config.assert_called_with(text="14")
        app.lbl_stat_tong_kho.config.assert_called_with(text="50")

    def test_perf_dot_reuses_canvas_item_via_itemconfigure_and_pauses_when_minimized(self):
        configured = []
        deleted = []
        created = []

        class SmartCanvas:
            def itemconfigure(self, item_id, **kw):
                configured.append((item_id, kw))

            def delete(self, tag):
                deleted.append(tag)

            def create_oval(self, *coords, **kw):
                created.append(kw)
                return 99

        scheduled = []
        win_state = ["normal"]
        app = types.SimpleNamespace(
            state=lambda: win_state[0],
            perf_dot=SmartCanvas(),
            _perf_dot_item=42,
            _performance_glow_tick=0,
            _performance_star_count=3,
            _animate_performance_star_glow=lambda: None,
            after=lambda delay, fn: scheduled.append(delay),
        )

        BB_RB.App._animate_performance_star_glow(app)
        self.assertEqual([(42, {"fill": "#38BDF8"})], configured)
        self.assertEqual([], deleted)
        self.assertEqual([], created)
        self.assertEqual([850], scheduled)

        # Minimized ("iconic") -> no canvas calls, slower 1500ms sleep
        win_state[0] = "iconic"
        BB_RB.App._animate_performance_star_glow(app)
        self.assertEqual(1, len(configured))
        self.assertEqual([850, 1500], scheduled)

    def test_astrobot_pauses_when_minimized_and_throttles_idle_fps(self):
        delays = []
        moves = []
        top_state = ["normal"]
        bot = types.SimpleNamespace(
            winfo_exists=lambda: True,
            winfo_toplevel=lambda: types.SimpleNamespace(state=lambda: top_state[0]),
            tick=0,
            _bob=0,
            state="idle_ready",
            STATE_STYLES=BB_RB.AstroBotCompanion.STATE_STYLES,
            canvas=types.SimpleNamespace(
                move=lambda *a: moves.append(a),
                itemconfigure=lambda *a, **kw: None,
            ),
            status_dot=types.SimpleNamespace(itemconfigure=lambda *a, **kw: None),
            dot_id=1,
            after=lambda delay, fn: delays.append(delay),
            _animate_loop=lambda: None,
        )
        bot._shade = types.MethodType(BB_RB.AstroBotCompanion._shade, bot)

        BB_RB.AstroBotCompanion._animate_loop(bot)
        self.assertEqual([180], delays)
        self.assertEqual(1, bot.tick)

        top_state[0] = "iconic"
        BB_RB.AstroBotCompanion._animate_loop(bot)
        self.assertEqual([180, 1000], delays)
        self.assertEqual(1, bot.tick)  # did not advance or redraw while minimized


if __name__ == "__main__":
    unittest.main()
