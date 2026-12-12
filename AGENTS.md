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
- **WebClip + Block Update + Activate after Restore** (`autoWebclipAfterRestore` & `autoBlockUpdateAfterRestore`, both default off):
  - Restore panel checkboxes `Tạo Web App + Activate sau Restore` and `Chặn Update iOS + Activate sau Restore` work independently or combined. Turning on either forces the Auto Activate path (`auto_activate = auto_activate or auto_webclip or auto_block_update`) and passes the options down `_restore_worker` → `_queue_auto_activate` → `_run_auto_activate_batch` → `_auto_activate_launch`.
  - Operation order per device: `restore` → `auto_activate` → [`webclip` if enabled] → [`block_update` if enabled] → `activate`. A failed profile push is logged but subsequent profile/activation steps still run.
  - `start_restore_all` refuses to start when `autoWebclipAfterRestore` is on and `customWebclipLink` is empty, or when `autoBlockUpdateAfterRestore` is on and `NOOTA_tvOS26_signed.mobileconfig` is missing.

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

## iOS 27+ Batch Reboot & Auto-Reboot (Updated 2026-12-12)
- **Manual Batch Reboot**: `btn_reboot_ios27` (`↻ Reboot iOS 27 (N)`) in `frame_log_head` calls `batch_reboot_ios27`, rebooting only idle iOS 27+ devices (`_idle_ios27_udids_unlocked`). Per-card reboot buttons were removed.
- **Post-Restore Auto-Reboot** (`autoRebootIos27`, default `False`): `chk_auto_reboot_ios27` triggers `_run_post_restore_ios27_reboot_batch` **only after pure Restore** (`not auto_activate`). Batch/Auto Activate never triggers auto-reboot because iOS 27+ does not lose TikTok when activated.
- **2-Layer Readiness Gate & Reconnect Reuse**: `_sync_cards` records each device's post-reboot reconnect timestamp in `_reboot_reconnected_at` (cleared on disconnect or new restore). `_run_post_restore_ios27_reboot_batch` reuses `_reboot_reconnected_at` so already-awake devices skip redundant waiting, enforces a per-device `POST_RESTORE_IOS27_MIN_SETTLE_SECONDS = 15.0` USB settle floor, and verifies `installd` sees TikTok via `check_ios27_post_restore_ready` (`ideviceinstaller list`) with `POST_RESTORE_IOS27_APP_READY_MAX_WAIT_SECONDS = 35.0` fallback and `POST_RESTORE_IOS27_APP_CHECK_MIN_RETRY_SECONDS = 6.0` minimum retry protection.
- **Simultaneous Execution & Lockdownd Retry**: `_run_post_restore_ios27_reboot_batch` waits until all iOS 27+ devices from the Restore batch clear `reboot_tracker` and pass the readiness gate (with `POST_RESTORE_IOS27_STRAGGLER_GRACE_SECONDS = 35.0` straggler timeout) before firing `restart` simultaneously. `_reboot_worker` retries up to 3 times (2s delay) on transient `lockdownd` / `error code -5` errors.

## Device Storage Badge & Heavy-Device Clean (Updated 2026-12-11)
- **Storage Readout**: `_build_info` queries `get_device_storage_usage` (`ideviceinfo -q com.apple.disk_usage`) once per connect/trust and renders `XX/YYGB` on `DeviceCard.lbl_storage`, highlighted red when `used_gb >= 36.0` (`STORAGE_WARN_USED_GB`) or `0 < free_gb < 15.0` (`STORAGE_WARN_FREE_GB`).
- **Batch Clean Button**: `btn_clean_heavy` (`Dọn máy đỏ (N)`) runs `batch_clean_heavy_devices` / `_clean_heavy_worker` on idle heavy devices only (uninstalls installed TikTok variants, removes crash reports, refreshes card storage).

## Immediate Per-Device Restore Reboot (Updated 2026-12-12, v6-beta)
- **Immediate Native Reboot**: `_execute_confirmed_restore` passes `restore_batch=None` to `_restore_worker` so `idevicebackup2` runs without `--no-reboot`, rebooting each device as soon as its transfer completes and releasing `SEMAPHORE` before moving the backup folder (`RestoreBatchGate` remains supported when passed explicitly). Total batch size is tracked via `_restore_batch_total`.
- **Early Tracker Arming & Staggered Polling Safety**: `_restore_worker` marks `reboot_tracker` in `on_line` immediately on `"Restore Successful."` (and clears it on failure), `_poll_once` preserves cached `info_cache` for devices in `reboot_tracker` even on transient `Not Trust` and suppresses unknown-iOS `_build_info` retries during active `restore`/`backup` transfers, and `_run_post_restore_ios27_reboot_batch` extends straggler wait to `POST_RESTORE_IOS27_REBOOTING_GRACE_SECONDS = 75.0` while any pending iOS 27 device is still in `reboot_tracker`.
