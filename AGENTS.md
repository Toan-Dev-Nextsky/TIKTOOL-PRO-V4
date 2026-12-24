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
- **Restore Allocation Order**: `list_valid_backups` sorts with `backup_sort_key` (numeric folder prefix ascending, unnumbered last, then `Last Backup Date`, then name). Never rely on `os.listdir` order (NTFS is lexical). `start_restore_all` prioritizes **same major iOS** (`bk["ios_t"][0] == dev["ios_t"][0]`, UDID match first then store order) before falling back to lower-major compatible backups, so mixed `iOS 26.5.2 + iOS 27.0` stores automatically pair `26→26` and `27→27` (avoiding Hello screen on iOS 27).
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

## iOS 27+ Restore & Missing TikTok Icon Fix (Updated 2026-12-17)
- **Root-Cause Fix for Disappearing TikTok Icon on iOS 27+ & HomeDomain Restore on iOS 26.0/26.0.1**: `clear_stale_restore_applications_plist(udid)` deletes any leftover `/iTunesRestore/RestoreApplications.plist` on the device via `afcclient.exe` before restore, and `App._restore_worker` passes `--system --settings --remove --skip-apps` to `idevicebackup2 restore` so: (1) `iOS 26.0` / `26.0.1` actually restores `HomeDomain` (`IconState`, `purplebuddy`, `Accounts3`, `WebClips`, `Keychain`) instead of silently skipping it when `RestoreSystemFiles=false`, and (2) `migrationpluginwrapper(Apps)` no longer creates fake `App Placeholder: TikTokLite` entries on iOS 27+.
- **iOS 27+ Controls Removed**: Because TikTok icons no longer disappear and early-unplugged hubs do not stay connected for post-reboot `Tự Activate iOS 27`, both `chk_auto_activate_ios27` (`autoActivateIos27`) and `btn_set_lang_ios27` (`↻ Đổi lệnh iOS 27 (N)`, `batch_set_lang_ios27`, `_update_set_lang_ios27_button`, `_is_ios27_device`, `_idle_ios27_udids_unlocked`) were removed from `frame_log_head` and `BB_RB.py`. Legacy `autoActivateIos27`, `autoSetLangIos27`, and `autoRebootIos27` keys are stripped by `_save_settings_from_ui`. Top-bar `BATCH ACTIVATE (ALL)`, `Đổi lệnh`, `Khởi Động Lại`, and `Dọn máy đỏ` remain untouched.

## Dual-Engine USB Transport (`ios_transport.py`, Updated 2026-12-21)
- **`UsbmuxClient` & `UsbmuxMonitor`** (`127.0.0.1:27015`, Updated 2026-12-24):
  - `UsbmuxClient`: pure-Python TCP client with `TCP_NODELAY` for Windows Apple Mobile Device Service (`ListDevices`, `ReadPairRecord`, `query_lockdown_basic`, `check_service_health`). `check_device_trust` calls `has_pair_record()` first (`~1.1 ms`, 0 subprocess) before `Pmd3Bridge` / `idevicepair.exe`. Returns `[]` on clean empty list vs `None` on socket/timeout error so `BB_RB.py` falls back without clearing `TRUSTED_CACHE` or `info_cache`.
  - `UsbmuxMonitor`: persistent `Listen` stream thread (`usbmuxd-listen`) seeded via `ListDevices`, filters out Wi-Fi devices, wakes `_poll_once` via `wait_for_change()`, reconnects with capped backoff (`0.5s → 3.0s`), and triggers a rate-limited (30s) outage alert after 3 consecutive failures on `127.0.0.1:27015`.
- **`Pmd3Bridge`** (`pymobiledevice3` v11.79+/11.80.0):
  - Shared background asyncio event loop (`pmd3-asyncio-loop`) for fast metadata/control calls; `dedicated_loop=True` for `run_backup` / `run_restore` so disk I/O never stalls fast calls. Cleanly stopped in `_on_app_close` via `shutdown_shared_loop()`.
  - Remembers UDIDs that required TLS fallback in `_pmd3_preferred_udids` (evicted on unplug) so subsequent Backup/Restore calls skip the failing CLI attempt.
  - Single-session device hydration in `App._build_info` (all scalar lockdown keys + `com.apple.disk_usage` in `~91 ms` vs 7 separate `ideviceinfo.exe` spawns).
  - Automatic TLS/lockdownd fallback (`is_tls_or_lockdown_error`) for `check_device_trust`, `pair_validate`, `ideviceinfo_k`, `get_device_storage_usage`, `query_activation_state`, `uninstall_app_any`, `_set_language_locale_worker`, `set_language_locale_all`, `_reboot_worker`, `_shutdown_worker`, `_run_activate_stage1`, `_batch_activate_worker`, `_backup_worker`, and `_restore_worker`.
  - Checks `ld.paired` before calling `validate_pairing()` to avoid `SessionActiveError` on `pymobiledevice3` v11+.
  - `Pmd3Bridge.run_restore` preserves `system=True, settings=True, remove=True, skip_apps=True, copy=False`.
  - Does NOT write `com.apple.purplebuddy -> SetupDone=True` during `activate()` (keep `ios.exe prepare --skip-all` and Slim v3 Skip-Hello shells).

## Dual-Hub Group Restore (`Nhóm 1 TRÁI` / `Nhóm 2 PHẢI`, Updated 2026-12-21)
- **Persistence (`settings.json`)**: `deviceGroups` (`{udid: "1" | "2"}`, default `"1"`) and `showGroups` (`bool`, default `True`).
- **DeviceCard**:
  - Compact top-row text (`Segoe UI 9 bold`, icon `9`), slot badge shows numeric only (`01`, `02`, ...) to prevent clipping `18/64GB`.
  - Clickable group badge (`Nhóm 1` violet `#4C1D95`/`#E9D5FF`, `Nhóm 2` amber `#451A03`/`#FBBF24`) toggles `1 ⇄ 2` and saves immediately.
  - `set_group_visible` checks `bool(winfo_manager())` (not `winfo_ismapped()`) so hide/show works cleanly even before window mapping.
- **Restore Row (`row3_restore`, `height=38`, `place` layout)**:
  - Uses `place` with `relwidth` (avoiding Tkinter `grid_remove` + `columnspan` stale column widths across repeated Show/Hide and fullscreen resizes).
  - `Nhóm: Hiện` hides `btn_start_restore` and displays **`RESTORE NHÓM 1 TRÁI (N)`** (50%, violet gradient) and **`RESTORE NHÓM 2 PHẢI (N)`** (50%, amber gradient).
  - `Nhóm: Ẩn` hides both group buttons and expands **`BẮT ĐẦU RESTORE PRO`** to 100% width; hides card group badges.
  - Top-bar toggle button `btn_toggle_groups` (`Nhóm: Hiện` / `Nhóm: Ẩn`) sits next to `Tab phụ: Hiện`.
- **Filtering & Backwards Compatibility**: `App._available_udids(group=None)` and `App.start_restore_all(group=None)` stay zero-arg compatible (and `_sync_cards` calls `App._update_restore_group_buttons(self)` and `App._get_device_group(self, u)` so `SimpleNamespace` unit-test fakes work).
