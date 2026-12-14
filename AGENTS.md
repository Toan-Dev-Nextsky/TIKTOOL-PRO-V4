# Project Knowledge & Developer Guide (TIKTOOL PRO V4)

## Overview
TIKTOOL PRO V4 (`BB_RB.py`) is a Windows Tkinter/ttk desktop application for managing multi-device iOS automation: Dual-store Backup/Restore (Kho A <-> Kho B), Batch Activation, Language configuration, and IPA sideloading via USB.

## Commands & Verification
- **Compile Check**: `python -m py_compile BB_RB.py`
- **Run Unit Tests**: `python -m unittest discover -s tests`
- **Important Note when Running Tests**:
  - Always backup `settings.json` before running tests, as legacy unit tests may write directly to `settings.json` if not isolated with a temporary directory or mock.

## State Persistence & Counters (`settings.json`)
- **Key Counters**:
  - `restoreDoneCount`: Session transfer counter ("Đã chuyển"). Persisted across app restarts in `settings.json`.
  - `dailyRestoreDate` & `dailyRestoreCount`: Daily restore total ("Tổng hôm nay").
  - `hourlyRestoreDate` & `hourlyRestoreCounts`: Hourly restore breakdown & rating.
  - `dailyRestoreCount` must NEVER be derived from `restoreDoneCount` (the latter spans days); load logic lives in `_load_daily_restore_from_settings`.
- **Formulas for Dual Store Panel**:
  - "Đã chuyển" = `self.restore_done_count`
  - "Còn lại" = Number of valid backups currently in source store directory (`curr_src_count`)
  - "Tổng kho" = `curr_src_count + restore_done_count`
- **Connected Device Counter** ("Số thiết bị đang kết nối", "Tổng"): counts devices physically on USB (`trusted_cnt + untrusted_cnt` in `_sync_cards`), NOT `len(self.rows)` — cards of rebooting devices are retained by `RebootTracker`. `lbl_log_dev_info` holds only the number.
- **Restore Allocation Order**: `list_valid_backups` sorts with `backup_sort_key` (numeric folder prefix ascending, unnumbered last, then `Last Backup Date`, then name). Never rely on `os.listdir` order (NTFS is lexical).
- **Available Devices for Batch Operations**: always filter target devices via `self._available_udids()` instead of iterating `self.rows.keys()` directly, so rebooting devices (in `reboot_tracker.is_waiting()`) and absent devices (`_reboot_hidden_cards`) are excluded.
- **Resetting Counters**:
  - Clicking the refresh button beside the transfer counters resets `restore_done_count = 0`, syncs to `settings.json`, and refreshes the labels.
- **WebClip Injection on Restore** (`autoWebclipAfterRestore`, `customWebclipLink`, `customWebclipLink2`):
  - Restore panel checkbox `Tạo Web App khi Restore` does NOT force Batch Activate. Instead, `_execute_confirmed_restore` passes `webclips` (up to 2 links from `Link 1` / `Link 2`) to `_restore_worker`, which calls `tiktool_core.inject_webclips_into_backup` right after `prepare_restore_in_place` to write unmanaged slots `HomeDomain/Library/WebClips/A1B2C3D4E5F64789A0B1C2D3E4F50001.webclip` & `A1B2C3D4E5F64789A0B1C2D3E4F50002.webclip` (`Info.plist` + `icon.png`, avoiding Slim v2's managed `25D6C092...` profile stub), update `Manifest.db` (`Size` + SHA-1 `Digest`), and place them on Page 0 of `IconState.plist` so iOS 26 devices boot straight to Home with both Web App icons visible (zero Batch Activate, zero manual Install tap).
  - `start_restore_all` refuses to start when `autoWebclipAfterRestore` is on and `customWebclipLink`/`customWebclipLink2` are both empty.
  - Post-restore `Chặn Update iOS + Activate sau Restore` (`autoBlockUpdateAfterRestore`, `chk_auto_block_update`) was removed and legacy `autoBlockUpdateAfterRestore` is stripped by `_save_settings_from_ui`; top-bar manual `Chặn Update iOS` / `Gỡ Chặn Update` remain untouched.

## Performance Card (Updated 2026-10-18)

- The performance card always shows the hour window, hourly device count, star rating, daily total, history button, and daily reset button.
- The scrolling messages, hide/show icons, covering overlay, animation timer, and password prompt for revealing statistics have been removed at the user's request.
- Legacy `performanceStatsHidden` settings are ignored and removed by `_save_settings_from_ui` when saving settings.
- AstroBot status messages are a separate component. The password confirmation for erasing device data is also separate from the removed statistics feature.
- The removal was applied to both `backup/before-refactor-v5-beta` and `backup/before-refactor`; see `CHANGELOG.md` for the change record and verification.

## Device Card Grid (Updated 2026-11-10)
- Device cards grid displays a minimum of 4 columns (`_grid_cols = 4`, `_calculate_columns`) across standard screen sizes and window widths (< 1750px) to prevent vertical overflow for 14-16 device farms.
- Responsive scaling: 4 columns (< 1750px), 5 columns (1750px - 2200px), 6 columns (>= 2200px).
- Device card inner text: `lbl_sub` uses `Consolas 8` for Model/ECID, and `udid_short` formats intelligently so lines never overflow in 4 columns.

## iOS 27+ Manual Batch Set-Language (Updated 2026-12-14)
- **Manual Batch Set-Language (`Đổi lệnh`)**: `btn_set_lang_ios27` (`↻ Đổi lệnh iOS 27 (N)`) in `frame_log_head` calls `batch_set_lang_ios27`, running `ios.exe lang` (locale/lang from `var_lang_locale`) ONLY on idle iOS 27+ devices (`_idle_ios27_udids_unlocked`) to reload SpringBoard in ~2–3s and restore hidden TikTok icons without rebooting.
- **Auto Activate iOS 27+ Only (`Tự Activate iOS 27`)**: `chk_auto_activate_ios27` (`autoActivateIos27`, default off) in `frame_ios27_ctrl` enables per-device Auto Activate after Restore only for iOS 27+ devices (`App._is_ios27_device`) inside `_execute_confirmed_restore`, leaving iOS 26 devices in the same batch to skip Batch Activate and boot straight to Home.
- **Post-Restore Auto Set-Language Removed**: `chk_auto_set_lang_ios27` (`Tự Đổi lệnh iOS 27`), `autoSetLangIos27`, and `_run_post_restore_ios27_set_lang_batch` were removed; legacy `autoSetLangIos27` and `autoRebootIos27` keys are stripped on `_save_settings_from_ui`. Top-bar `Khởi Động Lại` (`batch_reboot_all`) remains untouched.
