# Nhật Ký Thay Đổi (Changelog) - BB MANAGER PRO

Tất cả những thay đổi và nâng cấp quan trọng của dự án được ghi nhận đầy đủ tại đây.

## [Tối ưu `usbmuxd`: `UsbmuxMonitor` (`Listen`), shared `asyncio` loop, fast-path Trust & cảnh báo treo AMDS] - 2026-12-24

- **Mục tiêu**: Nâng lớp giao tiếp USB `usbmuxd` từ polling socket `ListDevices` lặp lại sang event-driven `Listen`, loại bỏ spawn `idevicepair.exe` thừa, tái dùng event loop cho `Pmd3Bridge`, nhớ UDID cần fallback TLS, và cảnh báo rõ khi `Apple Mobile Device Service` ngừng phản hồi.
- **Thay đổi**:
  - [ios_transport.py](file:///c:/TIKTOOL%20PRO%20V4/ios_transport.py):
    - Thêm `TCP_NODELAY` (`_configure_socket`), tách `_send_plist` / `_recv_plist_frame`, và bổ sung `UsbmuxClient.check_service_health()`.
    - Thêm `UsbmuxMonitor` (thread nền `usbmuxd-listen`): giữ 1 TCP socket duy nhất tới `127.0.0.1:27015` với lệnh `Listen`, tự seed danh sách ban đầu qua `ListDevices`, lọc bỏ thiết bị Wi-Fi (`ConnectionType != "USB"`), xử lý sự kiện `Attached` / `Detached` đánh thức ngay qua `wait_for_change()`, reconnect backoff `0.5s → 3.0s`, trả `None` khi mất kết nối để giữ nguyên cache.
    - Nâng cấp `Pmd3Bridge` dùng **1 shared background `asyncio` loop** (`pmd3-asyncio-loop`) cho các lệnh metadata/control nhanh và thêm `shutdown_shared_loop()`; giữ `dedicated_loop=True` cho `run_backup` / `run_restore` để I/O ổ cứng nặng không làm khựng các lệnh nhanh của máy khác.
  - [BB_RB.py](file:///c:/TIKTOOL%20PRO%20V4/BB_RB.py):
    - `check_device_trust`: kiểm tra `UsbmuxClient.has_pair_record()` trước (<1.1 ms, 0 subprocess), xác thực qua `Pmd3Bridge` (TLS 1.3 trên shared loop), chỉ fallback `idevicepair.exe` khi cần.
    - `_start_polling` & `_poll_once`: khởi chạy `UsbmuxMonitor`, chờ sự kiện thay đổi thay vì sleep `0.3s` cố định; cảnh báo đỏ sau 3 nhịp lỗi liên tiếp cổng `127.0.0.1:27015` (giới hạn 30s/lần) và log xanh khi khôi phục.
    - `_backup_worker` & `_restore_worker`: ghi nhớ UDID fallback TLS thành công vào `_pmd3_preferred_udids` để các lần sau đi thẳng `Pmd3Bridge` (tự xóa khi rút cáp).
    - `_on_app_close`: gọi `usbmux_monitor.stop()` và `Pmd3Bridge.shutdown_shared_loop()` trước khi thoát.
  - [tests/test_ios_transport.py](file:///c:/TIKTOOL%20PRO%20V4/tests/test_ios_transport.py): bổ sung 4 test mới (`check_device_trust` short-circuit, `UsbmuxMonitor` `Attached`/`Detached` & lọc Wi-Fi, `Pmd3Bridge` shared vs dedicated loop, `_poll_once` dùng monitor & cảnh báo outage) + kiểm tra `_pmd3_preferred_udids`.
- **Kiểm chứng**:
  - `python -m py_compile ios_transport.py BB_RB.py tests/test_ios_transport.py` → exit `0`.
  - Live benchmark (14 iPhone đang cắm, `pymobiledevice3 v11.80.0`):
    - `UsbmuxClient.check_service_health()`: `1.61 ms` (14 thiết bị).
    - `UsbmuxMonitor` (`Listen`): ready sau `22.33 ms`, `100x get_usb_udids()` = `0.116 ms`.
    - `UsbmuxClient.has_pair_record()`: `1.10 ms`.
    - `Pmd3Bridge` tái dùng đúng cùng 1 shared event loop.
  - `tests.test_ios_transport`: **`14/14 OK`**.
  - Full suite: **`203/204 OK`** (1 lỗi có sẵn không liên quan: `test_counter_labels_show_hour_range_count_rating_and_daily_total` `'★★★' != '★'`). `settings.json` không commit.

## [Restore theo nhóm 2 Hub USB (`Nhóm 1 TRÁI` / `Nhóm 2 PHẢI`)] - 2026-12-21 (`fix/restore-system-flag-ios26`)

- **Mục tiêu**: Hỗ trợ 2 cục Hub USB chạy Restore tách riêng không phải tắt/bật nguồn từng hub.
- **Thay đổi**:
  - [BB_RB.py](file:///c:/TIKTOOL%20PRO%20V4/BB_RB.py):
    - Lưu nhóm theo UDID (`deviceGroups: {udid: "1" | "2"}`) và trạng thái ẩn/hiện (`showGroups`) trong `settings.json`.
    - Trên `DeviceCard`: thêm nút đổi nhanh **`Nhóm 1`** (tím `#4C1D95`/`#E9D5FF`) ⇄ **`Nhóm 2`** (cam vàng `#451A03`/`#FBBF24`); thu gọn dòng tiêu đề `iPhone • iOS ...` (`Segoe UI 9 bold`), bỏ chữ `Slot ` (`01`, `02`, ...) để hết cắn chữ `18/64GB`.
    - Hàng nút Restore (`row3_restore`, dùng **`place` theo `relwidth`** để không bị lỗi nhớ độ rộng cột của `grid` khi bấm Hiện/Ẩn hoặc full màn):
      - **`Nhóm: Hiện`**: ẩn nút tổng, hiện **`⚡ RESTORE NHÓM 1 TRÁI (N)`** (50%, gradient tím) và **`⚡ RESTORE NHÓM 2 PHẢI (N)`** (50%, gradient cam vàng).
      - **`Nhóm: Ẩn`**: ẩn 2 nút nhóm & badge thẻ, giãn nút **`⚡ BẮT ĐẦU RESTORE PRO`** full **100%** chiều ngang.
    - Thêm nút **`Nhóm: Hiện` / `Nhóm: Ẩn`** cạnh `Tab phụ: Hiện` trên thanh trên cùng.
    - `_available_udids(group=None)` và `start_restore_all(group=None)` giữ tương thích ngược 0 tham số; gọi qua `App._update_restore_group_buttons(self)` / `App._get_device_group(self, u)` để tương thích test `SimpleNamespace`.
  - [tests/test_restore_groups.py](file:///c:/TIKTOOL%20PRO%20V4/tests/test_restore_groups.py) *(mới, 4 test)*: kiểm tra lọc theo nhóm + bỏ qua máy reboot, toggle `Nhóm 1`/`Nhóm 2` + lưu settings, cảnh báo khi nhóm trống, và hiển thị/ẩn badge `DeviceCard`.
- **Kiểm chứng**:
  - `python -m py_compile BB_RB.py tests/test_restore_groups.py` exit `0`.
  - `tests.test_restore_groups` **`4/4 OK`**, test layout Tk `50_50_AND_100_TOGGLE_OK` ở `1200px` & `1920px`, full suite trước đó **`195/195 OK`** (`settings.json` không commit).

## [Dual-Engine USB: socket `usbmuxd` + fallback `pymobiledevice3` v11.79.1] - 2026-12-21 (`fix/restore-system-flag-ios26`)

- **Mục tiêu**: Học hỏi lớp giao tiếp USB hiệu năng cao từ `C:\git\iphonetool` (bỏ qua phần đóng gói `.zip` chậm và giữ nguyên bộ cờ Restore `--system --settings --remove --skip-apps` đặc trị iOS 26/27).
- **Thay đổi**:
  - [ios_transport.py](file:///c:/TIKTOOL%20PRO%20V4/ios_transport.py) *(mới)*:
    - `UsbmuxClient` (`127.0.0.1:27015`): quét USB trực tiếp qua TCP plist (`ListDevices`, `ReadPairRecord`, `query_lockdown_basic`), 0 subprocess. Phân biệt `[]` (0 máy) và `None` (lỗi socket → fallback `idevice_id -l`, giữ nguyên cache).
    - `Pmd3Bridge` (`pymobiledevice3` v11.79.1): đọc trọn bộ thông tin + `com.apple.disk_usage` trong 1 phiên lockdown duy nhất; kiểm tra `ld.paired` trước `validate_pairing()` (fix `SessionActiveError` trên v11+); cung cấp fallback TLS/lockdownd cho Trust/Pair, Info, Storage, Activation, Set Language (`com.apple.international` + `com.apple.language.changed`), Reboot/Shutdown, Uninstall, Backup và Restore (`system=True, settings=True, remove=True, skip_apps=True, copy=False`).
    - Không copy chiêu ghi `com.apple.purplebuddy -> SetupDone=True` im lặng từ `iphonetool`; giữ nguyên `ios.exe prepare --skip-all` và vỏ Slim v3 Skip-Hello.
  - [BB_RB.py](file:///c:/TIKTOOL%20PRO%20V4/BB_RB.py): tích hợp `UsbmuxClient` và `Pmd3Bridge` vào `poll_connected_udids`, `_build_info`, `check_device_trust`, `pair_validate`, `ideviceinfo_k`, `get_device_storage_usage`, `query_activation_state`, `uninstall_app_any`, `_set_language_locale_worker`, `set_language_locale_all`, `_reboot_worker`, `_shutdown_worker`, `_run_activate_stage1`, `_batch_activate_worker`, `_backup_worker`, và `_restore_worker`.
  - [tests/test_ios_transport.py](file:///c:/TIKTOOL%20PRO%20V4/tests/test_ios_transport.py) *(mới, 10 test)* & [tests/test_app_workflows.py](file:///c:/TIKTOOL%20PRO%20V4/tests/test_app_workflows.py#L2417-L2423): bổ sung unit test và mock `UsbmuxClient.list_usb_udids` cho test timeout `idevice_id`.
- **Kiểm chứng**:
  - Đo thực tế trên máy thật: `usbmuxd` quét 14 máy USB **`2.91 ms`** (0 máy **`1.02 ms`**); `Pmd3Bridge` đọc full info + `com.apple.disk_usage` **`91.0 ms`**.
  - `python -m py_compile ios_transport.py BB_RB.py tests/test_ios_transport.py` exit `0`.
  - `python -m unittest discover -s tests` → **`191/191 OK` (`51.543s`)** (`settings.json` được sao lưu & khôi phục nguyên vẹn).
- **Ghi chú kiểm chứng iOS 26.0 Beta (`23A5308g`)**: Đã test phôi riêng khớp đủ `ProductVersion=26.0`, `BuildVersion=23A5308g`, `chronicle=26.0`, `RestoreInfo=23A5308g` + cờ `--system`, nhưng bản Developer Beta vẫn bật màn Hello ở tầng `Setup.app` — đã dọn thư mục test tạm, giữ nguyên dàn chính thức `26.0.1 → 26.7.4+` và `27.0+`.

## [Thêm cờ `--system` cho Restore iOS 26.0/26.0.1] - 2026-12-20 (`fix/restore-system-flag-ios26`, commit `0f36a9e`)

- **Nguyên nhân gốc**: Khi gọi `idevicebackup2 restore ... --settings --remove --skip-apps` thiếu cờ `--system` (`RestoreSystemFiles=false`), các máy **`iOS 26.0 / 26.0.1`** bỏ qua toàn bộ `HomeDomain` (`IconState.plist`, `purplebuddy.plist`, `Accounts3.sqlite`, `WebClips`), dẫn đến không nhận bố cục Slim v3, giữ Apple ID cũ và kẹt màn Hello (trong khi `26.5.2+` / `26.6.1` vẫn nạp bình thường).
- **Thay đổi**:
  - [BB_RB.py](file:///c:/TIKTOOL%20PRO%20V4/BB_RB.py#L5632): thêm cờ `--system` vào `App._restore_worker` (`idevicebackup2 -u <udid> -s <src> restore <dir> --system --settings --remove --skip-apps`), vừa đảm bảo nạp đủ `HomeDomain` trên `iOS 26.0 / 26.0.1` vừa giữ `--skip-apps` chống mất icon TikTok trên `iOS 27+`.
  - [tests/test_app_workflows.py](file:///c:/TIKTOOL%20PRO%20V4/tests/test_app_workflows.py#L250-L253): bổ sung assert `--system` trong `test_restore_worker_passes_skip_apps_and_clears_stale_restore_applications_plist`.
  - [AGENTS.md](file:///c:/TIKTOOL%20PRO%20V4/AGENTS.md#L46): cập nhật ghi chú `iOS 27+ Restore & Missing TikTok Icon Fix` bổ sung cơ chế `--system` cho `iOS 26.0/26.0.1`.
- **Kiểm chứng thực tế & Unit test**:
  - Test thật nạp vỏ `23.7H` hạ nhãn `26.0` vào máy `iOS 26.0.1 (23A355)`: đẩy đủ **`754/754` file trong `11s`** (`434` file `HomeDomain`, `173` file `TikTok Lite`, `12` file `configurationprofiles`, `KeychainDomain`), `exit 0 • Restore Successful`, **vào thẳng Home không qua Hello + icon Slim v3 gọn nguyên + TikTok Lite giữ đúng nick `legracasey2`**. Máy `iOS 26.6.1` cũng qua thẳng Home.
  - `python -m py_compile BB_RB.py tests\test_app_workflows.py` exit `0`; `test_restore_worker_passes_skip_apps_and_clears_stale_restore_applications_plist` & `test_start_restore_all_prefers_same_major_ios_in_mixed_store` đều **OK** (`settings.json` được giữ nguyên).

## [Diệt tận gốc lỗi mất icon TikTok iOS 27 & Gỡ bộ nút iOS 27] - 2026-12-17

- **Diệt tận gốc lỗi mất icon TikTok trên iOS 27+ (không sửa phôi backup)**:
  - Thêm `clear_stale_restore_applications_plist(udid)` trong `BB_RB.py` để xóa file tồn dư `/iTunesRestore/RestoreApplications.plist` trên iPhone qua `afcclient.exe` trước khi Restore (ngăn `migrationpluginwrapper(Apps)` tạo `App Placeholder: TikTokLite` khiến SpringBoard ẩn mất icon sau reboot).
  - Thêm cờ `--skip-apps` vào lệnh `idevicebackup2 restore ... --settings --remove --skip-apps` trong `App._restore_worker` để không ghi mới `/iTunesRestore/RestoreApplications.plist` lên máy.
- **Gỡ bỏ bộ nút iOS 27 ở góc phải thanh tiêu đề log (`frame_log_head`)**:
  - Gỡ `chk_auto_activate_ios27` (`Tự Activate iOS 27`, khóa `autoActivateIos27`), `btn_set_lang_ios27` (`↻ Đổi lệnh iOS 27 (N)`, `batch_set_lang_ios27`), `_update_set_lang_ios27_button`, `_is_ios27_device`, `_idle_ios27_udids_unlocked` và bộ đếm `idle_ios27_cnt` trong `_sync_cards`; giữ nguyên nút `Dọn máy đỏ (0)` và toàn bộ các nút top-bar (`BATCH ACTIVATE (ALL)`, `Đổi lệnh`, `Khởi Động Lại`, `Tự Activate sau Restore`).
  - `_save_settings_from_ui` tự động dọn khóa cũ `autoActivateIos27` khỏi `settings.json` khi lưu.
- **Kiểm thử**: Bổ sung 2 unit test trong `RestoreWorkflowTests` và cập nhật test UI/settings trong [tests/test_app_workflows.py](file:///c:/TIKTOOL%20PRO%20V4/tests/test_app_workflows.py); `python -m py_compile BB_RB.py` sạch và **180/180 unit tests PASS** (`settings.json` giữ nguyên), đã test thực tế thành công trên 2 máy iOS 27.2.1.

## [Nút Reboot nhanh iOS 27 & Tự Reboot iOS 27 đồng loạt sau Restore] - 2026-12-11

- **Gỡ nút Reboot riêng trên từng thẻ thiết bị**: Bỏ `DeviceCard.btn_reboot`, `set_reboot_enabled`, `_trigger_single_reboot`, `reboot_single_device`, và giữ lại phần bảo vệ trạng thái bận `_device_busy_reason_unlocked` cho thao tác reboot hàng loạt.
- **Thêm nút `↻ Reboot iOS 27 (N)`** (`App.btn_reboot_ios27`, `batch_reboot_ios27`) ở góc phải thanh tiêu đề `❯_ NHẬT KÝ HỆ THỐNG`: tự đếm số máy iOS 27+ đang nhàn rỗi (`_idle_ios27_udids_unlocked`) và bấm một lần để khởi động lại toàn bộ máy iOS 27+ rảnh, bỏ qua iOS 26 và máy đang bận.
- **Thêm checkbox `Tự Reboot iOS 27`** (`chk_auto_reboot_ios27`, khóa `autoRebootIos27`, mặc định `False`, lưu trong `settings.json`): chỉ kích hoạt khi chạy **Restore thuần** (tắt Auto Activate / Web App + Activate / Chặn Update + Activate) vì iOS 27 chạy Batch Activate không bị mất TikTok.
- **Khởi động lại đồng loạt & tự retry `lockdownd`**: `_run_post_restore_ios27_reboot_batch` đợi tất cả máy iOS 27+ trong đợt Restore kết nối lại và sáng đèn (hết `reboot_tracker`, tối đa chờ máy rớt cáp `POST_RESTORE_IOS27_STRAGGLER_GRACE_SECONDS = 35s`) rồi mới gửi lệnh `idevicediagnostics restart` đồng loạt; `_reboot_worker` tự thử lại tối đa 3 lần (cách nhau 2s) nếu gặp lỗi thoáng qua `lockdownd` (`error code -5`).
- **Kiểm thử**: Bổ sung unit test trong `BugFixAuditRegressionTests` ([tests/test_app_workflows.py](file:///c:/TIKTOOL%20PRO%20V4/tests/test_app_workflows.py)); `python -m py_compile BB_RB.py` sạch và **180/180 unit tests PASS** (`settings.json` giữ nguyên SHA-256).

## [Nút Reboot riêng từng máy & Màu phân biệt iOS 27+] - 2026-12-09

- Thêm nút `↻ Reboot` (`DeviceCard.btn_reboot`) ngay cạnh badge `Slot` trên từng thẻ thiết bị, gọi `App.reboot_single_device(udid)` để khởi động lại riêng máy đó mà không ảnh hưởng các máy khác.
- Bảo vệ 2 lớp chỉ cho phép Reboot khi máy nhàn rỗi: UI tự làm mờ và vô hiệu hóa nút (`set_reboot_enabled(False)`) khi thiết bị đang chạy tác vụ, đồng thời `_device_busy_reason` chặn cứng khi máy đang Restore, Backup, Activate, chờ Auto Activate, Reboot hoặc bất kỳ thao tác nào khác. Không đụng vào luồng truyền dữ liệu Restore/Backup.
- Tách nhãn `DeviceCard.lbl_ios` và dùng `_ios_version_color` (`COLOR_IOS_27_ACCENT = "#FBBF24"`): iOS 27+ hiển thị màu vàng cam nổi bật để phân biệt trực quan với iOS 26 (trắng sáng).
- Bổ sung 2 unit test kiểm chứng trong `BugFixAuditRegressionTests` ([tests/test_app_workflows.py](file:///c:/TIKTOOL%20PRO%20V4/tests/test_app_workflows.py)); `py_compile` sạch và **177/177 unit tests PASS** (`settings.json` giữ nguyên).

## [Tối ưu Auto Activate & Retry đẩy Profile sau Restore] - 2026-12-08

- Tách Giai đoạn 1 (`ideviceactivation activate`) thành `_run_activate_stage1` và chạy trước bước đẩy Web App / Chặn Update trong `_auto_activate_launch` để gối đầu với quá trình khởi tạo `MCInstall` trên iOS sau reboot; truyền `stage1_done=True` vào `_batch_activate_worker` để tránh chạy lặp lại (tự fallback về chạy đủ Giai đoạn 1 nếu pre-activate lỗi).
- Thay timeout cứng `30s × 3` khi đẩy profile qua `ios.exe profile add` bằng lịch timeout tiến độ `PROFILE_PUSH_RETRY_TIMEOUTS = (12, 12, 12, 12, 15, 25)` (`_profile_push_timeouts`) cho cả `_push_webclip_to_device` và `_block_update_single`, giúp bắt nhịp ngay khi `MCInstall` mở khóa.
- Bổ sung 3 unit test kiểm chứng trong `BugFixAuditRegressionTests` ([tests/test_app_workflows.py](file:///c:/TIKTOOL%20PRO%20V4/tests/test_app_workflows.py)); `py_compile` sạch và **175/175 unit tests PASS** (`settings.json` giữ nguyên). Đợt chạy thật (`tiktool-20261208-183527.log`) đạt `14/14` thành công (`USB ổn định → xong 14 máy: 95s`).

## [Hiển thị truyền tệp khi Restore còn 0%] - 2026-12-06

- Thẻ thiết bị hiển thị trạng thái khởi chạy, chờ tiến độ hoặc tiến độ của tệp hiện tại khi Restore tổng còn 0%. Nhật ký ghi thời gian đến tín hiệu hoạt động truyền tệp đầu tiên trong giai đoạn này.
- Tăng cấu hình từ 20 lên 32 suất đồng thời, dùng chung cho Restore, Backup và cài IPA. App đọc cấu hình khi khởi động.
- Đợt thực tế lúc 16:26 có 14 máy bắt đầu cùng lúc và báo hoạt động trong giây đầu. Mốc tiến độ tổng dương đầu tiên ghi trong log xuất hiện sau 18–75 giây. Cả 14 máy nạp xong sau 1 phút 53 giây, chuyển kho thành công và hoàn tất Auto Activate sau 5 phút 50 giây tính từ lúc bắt đầu. Số đo của đợt này chưa đủ để kết luận tốc độ nạp tăng.

## [Chống tranh chấp USB trong Polling khi chạy nhiều máy] - 2026-11-26

- Tách `poll_connected_udids` phân biệt lỗi/timeout `idevice_id -l` (`None`) với trường hợp không còn máy cắm (`[]`) để tránh xóa nhầm `TRUSTED_CACHE` và `info_cache` khi USB đang tải nặng.
- Trong `_poll_once` (`_start_polling`): không gọi `idevicepair validate` hoặc `_build_info` (`ideviceinfo`) vào máy đang chạy `restore`/`backup` hoặc giữ thẻ đang reboot (`reboot_tracker`), giãn chu kỳ đọc lại máy bị `iOS ?` lên `3.0s`, và tự giãn nhịp polling từ `0.3s` lên `1.0s` khi có tác vụ đang chạy.
- Bổ sung 3 unit test kiểm chứng trong `BugFixAuditRegressionTests` ([tests/test_app_workflows.py](file:///c:/TIKTOOL%20PRO%20V4/tests/test_app_workflows.py)).

## [Tự Chặn Update iOS + Kết hợp Tạo Web App + Activate sau Restore] - 2026-11-25

- Thêm checkbox `✕ Chặn Update iOS + Activate sau Restore` (khóa `autoBlockUpdateAfterRestore`, mặc định tắt) ngay cạnh `Tạo Web App + Activate sau Restore` trong khung Restore.
- Hỗ trợ chạy **độc lập** (chỉ Chặn Update + Activate) hoặc **kết hợp đồng thời cả 2** (`Tạo Web App` + `Chặn Update iOS` + `Activate` sau Restore): sau khi cả đợt Restore xong và máy lên USB ổn định, từng máy tự đẩy song song WebClip profile (nếu bật) → đẩy `NOOTA_tvOS26_signed.mobileconfig` (nếu bật) → chạy pipeline `Batch Activate` (Activate → Skip Setup → Set Lang).
- Quyền sở hữu thiết bị chuyển tuần tự an toàn: `restore` → `auto_activate` → `webclip` → `block_update` → `activate`. Gửi profile lỗi vẫn ghi cảnh báo và tiếp tục bước tiếp theo / Activate. `start_restore_all` kiểm tra trước sự tồn tại của `NOOTA_tvOS26_signed.mobileconfig`.
- Kiểm thử: Bổ sung 3 unit test kiểm chứng chạy độc lập, chạy kết hợp cả Web App + Chặn Update, xử lý lỗi gửi profile, và chặn sớm khi thiếu file NOOTA (**166/166 unit tests PASS**).

## [Sửa 11 lỗi vận hành, ký IPA và quản lý thiết bị] - 2026-11-25

- **Làm mới Trust & iOS sau Reboot / Erase D.2**: Xóa `TRUSTED_CACHE` và `info_cache` khi thiết bị rời bus USB hoặc hoàn tất `erase` để bắt buộc `idevicepair validate` thật khi máy lên lại; tự đọc lại `ProductVersion` nếu thiết bị bị kẹt `iOS ?` và cảnh báo rõ nếu chưa đọc được khi Restore.
- **Phân bổ Restore 2 lượt (2-Pass Matching)**: Tách Lượt 1 ghép toàn bộ các cặp trùng `UDID` trước, Lượt 2 mới ghép phần còn lại theo tương thích iOS để máy đứng trước không lấy nhầm backup của máy đứng sau.
- **Cài IPA & Ký IPA (`TIK_SIGNER.py`)**:
  - Sửa `_install_ipa_worker` nhận diện đúng `TikTok Pro` (`BIDS_TIKTOK_PRO` / `CFBundleIdentifier`) thay vì gỡ nhầm TikTok thường.
  - Sửa `_find_signed_ipa` đối chiếu đầy đủ `UDID` (tránh trùng tiền tố chip `00008101`), giữ đúng tên file gốc khi xuất file đã ký (`build_signed_ipa_filename`), đưa hộp thoại hoàn tất về UI thread và sửa nhãn nút `Sao Chép UDID`.
- **Gửi Profile song song & Chính xác trạng thái**: Chuyển `_push_webclip_all`, `_block_update_all_worker`, `_unblock_update_all_worker` sang chạy song song (`ThreadPoolExecutor` + `NOOTA_SEMAPHORE`, timeout 30s), chỉ tính thành công khi `rc == 0` và không có `level=fatal`/`level=error`.
- **An toàn đóng app, cấu hình & trải nghiệm**: Cảnh báo đầy đủ trong `_on_app_close` cho `erase`, `install_ipa`, `devmode` và tác vụ hệ thống trước khi `terminate_all()`; đồng bộ lưu `ipasDir` qua `_write_json_atomic` không ghi đĩa thừa khi nạp settings; làm gọn log lỗi `ErrorCode: 14002` (bỏ mảng `CommandErrorArchive`); tách icon WebClip cho `TikTok Pro` và bỏ khai báo lặp `Icons.REFRESH`.
- **Kiểm thử**: Bổ sung 12 unit test trong `BugFixAuditRegressionTests` ([tests/test_app_workflows.py](file:///c:/TIKTOOL%20PRO%20V4/tests/test_app_workflows.py)). `py_compile` sạch và **163/163 unit tests PASS**.

## [Hiển thị lưới thẻ thiết bị tối thiểu 4 cột] - 2026-11-10

- **Sắp xếp lại lưới thẻ thiết bị**: Chuyển số cột mặc định và tối thiểu từ 3 lên **tối thiểu 4 thiết bị / hàng** (`_calculate_columns`, `_grid_cols = 4`).
- **Tối ưu không gian dọc**: Với dàn 14-16 máy làm farm, giao diện 4 cột chỉ chiếm 4 hàng (thay vì 5 hàng như trước), giúp toàn bộ các máy từ `slot 01` đến `slot 14` hiển thị trọn vẹn trên màn hình mà không bị tràn hay che khuất các slot cuối.
- **Tinh chỉnh tỷ lệ nội dung thẻ**:
  - Dòng Model & ECID dùng font `Consolas 8` gọn gàng, đồng bộ với font dòng UDID, hiển thị sắc nét không bị tràn.
  - Rút ngắn thông minh UDID 40 ký tự giữ hiển thị cân đối; UDID 25 ký tự giữ nguyên vẹn.
  - Ngưỡng co giãn responsive: Màn hình thường/mặc định (`< 1750px`) hiển thị 4 cột; Full HD lớn (`1750px - 2200px`) hiển thị 5 cột; màn hình siêu rộng 2K/4K (`>= 2200px`) hiển thị 6 cột.
- **Kiểm thử**: Bổ sung 2 unit test trong `SyncCardsRebootTests` kiểm tra tối thiểu 4 cột trên mọi kích thước màn hình và cách phân bổ 14 máy. 151/151 unit tests PASS (100%).

## [Tự tạo Web App + Activate sau Restore] - 2026-11-05

- Thêm checkbox `Tạo Web App + Activate sau Restore` ngay cạnh `Tự Activate sau Restore` trong khung Restore (khóa `autoWebclipAfterRestore`, mặc định tắt).
- Khi bật: sau khi cả đợt Restore xong, máy reboot và lên USB ổn định, app tự gửi WebClip profile lấy từ ô `Link` ở hàng WEB APP rồi chạy pipeline `Batch Activate` (Activate → Skip Setup → Set Lang). Không cần bấm `Tạo Web App` và `Batch Activate` thủ công.
- Bật tùy chọn này cũng tự bật luồng chờ reboot/Auto Activate dù `Tự Activate sau Restore` đang tắt. `start_restore_all` chặn Restore nếu tùy chọn bật mà ô Link đang trống.
- Quyền sở hữu thiết bị đi đúng thứ tự `restore` → `auto_activate` → `webclip` → `activate`; gửi WebClip lỗi vẫn tiếp tục Activate và ghi cảnh báo để gửi lại thủ công.
- Kiểm thử: +3 test trong `AutoActivateBatchTests` cho gửi WebClip trước Activate, gửi lỗi vẫn Activate, và truyền job qua batch. `py_compile` thành công, 149/149 unit tests PASS; đã sao lưu và khôi phục `settings.json` sau khi chạy test.

## [Luôn hiển thị chỉ số hiệu suất] - 2026-10-18

- Gỡ toàn bộ chữ chạy, danh sách thông báo, nút ẩn/hiện và hộp mật khẩu của khung hiệu suất. Khung luôn hiển thị giờ, số máy, đánh giá sao, "Tổng hôm nay", nút Chi tiết và nút đặt lại.
- Bỏ lớp phủ che chỉ số và timer chạy chữ. Cấu hình cũ `performanceStatsHidden` không còn được sử dụng và được xóa khi lưu cấu hình qua `_save_settings_from_ui`.
- Giữ nguyên đánh giá theo giờ, các bộ đếm, thông báo trạng thái AstroBot và xác nhận mật khẩu cho thao tác xóa dữ liệu thiết bị.
- Áp dụng trên `backup/before-refactor-v5-beta` và `backup/before-refactor` (commit `c7abf32` trên branch `backup/before-refactor`). Xóa hai kiểm thử chỉ dành cho tính năng ẩn chỉ số và ticker đã gỡ.
- Kiểm chứng trên mỗi branch: biên dịch thành công, 13 kiểm thử `HourlyRestoreUiTests` đạt. Đã sao lưu `settings.json` trước kiểm tra và xác nhận cấu hình không bị thay đổi bởi kiểm thử. Chưa kiểm tra trực tiếp giao diện ứng dụng sau sửa.

## [Restore batch chờ máy mất kết nối] - 2026-10-13

- Đợt trong Screenshot_7 có 12 máy: 10 thành công, 2 mất USB nhưng lệnh chưa thoát nên giữ gate reboot. Nay dừng lệnh của máy vắng ít nhất 30 giây và không có output không-lỗi ít nhất 30 giây, rồi giải phóng gate theo luồng lỗi.
- Giữ backup nguồn/hoàn tác Info.plist cho máy bị dừng, không tính thành công hoặc Auto Activate. Chỉ reboot các máy thành công sau khi toàn bộ lệnh đã dừng; log mỗi 15 giây nêu UDID còn chờ.
- Compile thành công, 148 tests PASS, settings thật không đổi; chưa xác nhận trên iPhone thật sau sửa. Chi tiết: `NHAT_KY_RESTORE_CHO_REBOOT_2026-10-13.md`.

## [4.9.8 Long-running UI Resource Bounds] - 2026-10-10

- Xóa item chữ chạy khỏi Tk Canvas khi ra khỏi màn hình; trước đây chỉ bỏ ID khỏi danh sách Python nên item tiếp tục tích tụ.
- Giới hạn log trên giao diện ở 2.000 dòng / 250.000 ký tự, rút gọn thông báo lớn trước khi vào UI queue; bản đầy đủ vẫn ghi file. UI queue nhường event loop sau khoảng 8 ms giữa các callback, thanh tiến độ không vẽ lại khi giá trị không đổi.
- Compile và 146 tests PASS, gồm mô phỏng 12.000 khung hình ticker và hàng nghìn dòng log. Settings thật không đổi. Chưa xác nhận qua một phiên chạy dài trên thiết bị thật.
- Windows event 2004 ghi nhận thiếu bộ nhớ ảo với 3uTools dùng ~7,96 GiB và pythonw ~345 MiB lúc 16:37:08 ngày 10/10. Chưa quy được lỗi vẽ desktop trực tiếp cho TIKTOOL; xem `NHAT_KY_LAG_DESKTOP_2026-10-10.md`.

## [4.9.8 Daily Restore Counter Reset on New Day] - 2026-10-10

- **Khắc phục lỗi "Tổng hôm nay" không reset về 0 khi sang ngày mới**:
  - Tách logic nạp bộ đếm ngày ra hàm riêng `_load_daily_restore_from_settings(data, today)`.
  - Loại bỏ hoàn toàn việc fallback hoặc so sánh `max(saved_count, restore_done_count)` giữa "Tổng hôm nay" và "Đã chuyển" (`restoreDoneCount`). "Đã chuyển" là bộ đếm chuyển kho bảo toàn qua nhiều ngày/phiên làm việc, trong khi "Tổng hôm nay" phải luôn reset về 0 khi `dailyRestoreDate != today`.
  - Ngăn ngừa tình trạng sau khi bấm đặt lại "Tổng hôm nay" về 0 trong ngày bị vòng lặp đồng bộ settings kéo ngược lại giá trị lớn của "Đã chuyển".
- **Kiểm thử**:
  - Thêm 2 test mới trong `tests/test_app_workflows.py`:
    1. Kiểm tra sang ngày mới `restoreDoneCount` lớn (1000) nhưng `dailyRestoreCount` vẫn reset về 0.
    2. Kiểm tra cùng ngày giữ đúng giá trị đã lưu của ngày, không bị ghi đè bởi `restoreDoneCount`.
  - Đã chạy `py_compile` và toàn bộ 142/142 unit tests PASS.


## [4.9.8 Skip Setup Timeout and Retry Safety] - 2026-10-08

- Tăng thời gian chờ `ios prepare --skip-all` từ 40 lên 120 giây. Giữ log đầu ra khi timeout, đọc lại trạng thái Activate để chẩn đoán rồi dừng tự gửi lại; trạng thái Activated không được coi là bằng chứng đã qua Setup Assistant.
- Chỉ thử lại lỗi kết nối rõ ràng trước khi prepare bắt đầu, sau khi pairing thành công và xác nhận máy Activated. Không gửi lại khi cấu hình có thể đã ghi hoặc máy báo đã tồn tại cloud configuration.
- Mỗi lần thử có trạng thái độc lập; lỗi thật không giữ trạng thái timeout cũ. Chỉ chấp nhận lệnh thành công khi mã thoát là 0 và không có lỗi/timeout; chuỗi `"ok"` trong output không đủ để báo thành công.
- Skip Setup chưa xác nhận sẽ dừng ở 45%, yêu cầu kiểm tra thiết bị và không chạy bước đổi ngôn ngữ. Thông báo lỗi không tự khẳng định iPhone vẫn ở màn hình Hello.
- Kiểm chứng: compile thành công, 140 unit tests PASS; 6 test mới kiểm tra timeout không gửi trùng, giữ output, không đổi ngôn ngữ sau lỗi, kiểm tra trạng thái trước retry và báo đúng lỗi cuối. Settings thật không bị thay đổi bởi test. Chưa xác nhận bản sửa Auto Activate trên thiết bị thật.
- Tham khảo trình tự ghi cấu hình trong go-ios: https://github.com/danielpaulus/go-ios/blob/main/ios/mcinstall/prepare.go (mã nguồn upstream, không khẳng định trùng hoàn toàn binary v1.0.172 đang cài).

## [4.9.8 Deferred Reboot During Batch Restore] - 2026-10-08

- Restore theo đợt dùng `--no-reboot`; chỉ gửi `idevicediagnostics restart` sau khi toàn bộ lệnh restore trong đợt đã kết thúc. Tránh máy hoàn tất sớm reboot khi các máy khác còn truyền dữ liệu.
- Đăng ký toàn bộ máy trước khi khởi chạy worker. Worker đã nạp xong nhả semaphore trước khi chờ cả đợt; lỗi pairing, chuẩn bị backup, truyền dữ liệu hoặc tạo thread đều giải phóng hàng chờ.
- Giữ thao tác chuyển kho và bộ đếm theo kết quả restore thành công. Reboot lỗi được báo riêng, không tự Activate máy chưa gửi được lệnh reboot; thông báo cuối đợt không yêu cầu rút toàn bộ máy khi còn lỗi.
- File log lưu đầy đủ UDID, tên backup và mã thoát; giao diện dùng cả đầu và cuối UDID để phân biệt các máy có cùng tiền tố `000081`.
- Kiểm chứng ban đầu: compile thành công, 134 unit tests PASS, bao gồm test nhiều worker với một slot USB và các nhánh thất bại. Log thực tế sau sửa xác nhận 4 đợt đầu (19:46:37–20:14:24), tổng 49/49 lượt restore và chuyển kho thành công; reboot chỉ được gửi sau lệnh restore cuối. Windows vẫn ghi nhận crash `AppleUsbFilter.dll` lúc 20:14:33 sau khi truyền dữ liệu xong; sửa này tránh reboot sớm, không phải bản vá bên trong driver Apple. Chi tiết bàn giao trong `NHAT_KY_SUA_RESTORE_AUTO_ACTIVATE_2026-10-08.md`.

## [4.9.8 Available Devices Guard for Batch Operations] - 2026-10-08

- **Lọc máy sẵn sàng cho toàn bộ thao tác hàng loạt (`_available_udids`)**:
  - Khắc phục rủi ro thẻ máy đang reboot (kể cả đã rút USB, đang ẩn) bị các nút hàng loạt nhận là máy sẵn sàng.
  - Phân bổ Restore (`start_restore_all`): loại bỏ máy ma của đợt trước để backup không bị gán nhầm; ngăn nguy cơ Restore đè lên máy vừa nạp xong đang cắm trên dock.
  - Áp dụng đồng bộ cho: Batch Activate, Đổi ngôn ngữ, Bật Dev Mode, Chặn/Gỡ Chặn Update, Xoá Crash Log, Khởi động lại, Tắt nguồn, Xoá tất cả dữ liệu (D.2), Cài IPA, Backup, Tạo Web App.
  - Log cảnh báo rõ: `Bỏ qua N máy đang khởi động lại / chưa cắm lại.` khi có thiết bị bị bỏ qua. Auto Activate sau Restore giữ luồng quét riêng không bị ảnh hưởng.
- **Kiểm thử**: +2 test trong `AvailableDevicesTests` (lọc máy sẵn sàng, Restore không phân bổ cho máy đang reboot). 130/130 tests PASS.

## [4.9.8 Reboot Card Hiding & Numeric Backup Order] - 2026-10-08

- **Ẩn thẻ máy đang reboot khỏi lưới**: thẻ của iPhone đã rút USB để reboot được ẩn (`_reboot_hidden_cards`, `grid_forget`) và các thẻ còn lại dồn Slot; đối tượng thẻ vẫn giữ để worker cập nhật tiếp, hiện lại ngay khi máy cắm lại. Lưới, "Số thiết bị đang kết nối" và "Tổng" luôn khớp nhau.
- **Thứ tự phân bổ Restore theo số tên thư mục**: `list_valid_backups` sắp xếp bằng `backup_sort_key` — số đầu tên thư mục từ bé đến lớn (9 < 43 < 100), thư mục không có số đứng sau; hòa thì theo `Last Backup Date` rồi tên. Trước đây chỉ theo `Last Backup Date`, khi trùng/thiếu ngày thì theo thứ tự chữ cái NTFS (`100_iPhone` đứng trước `43_iPhone`). Đã áp dụng cả branch `backup/before-refactor` (`ae1b376`).
- **Kiểm thử**: +2 test ẩn thẻ/relayout, +3 test `BackupAllocationOrderTests`. 128/128 tests PASS.

## [4.9.8 Reboot Log & Connected Counter] - 2026-10-08

- **Nhật Ký Hệ Thống ghi đúng chu kỳ reboot sau Restore/Activate** (branch `backup/before-refactor-v5-beta`):
  - Sau khi sửa race condition `RebootTracker` (giữ thẻ thiết bị suốt lúc reboot), `_sync_cards` không còn ghi log khi iPhone rút ra và bộ đếm dùng `len(self.rows)` nên luôn hiện máy "đang kết nối" dù máy đã ngắt USB.
  - Nay ghi 1 lần `Đã ngắt kết nối (iPhone đang khởi động lại)...` khi máy rời USB và `Đã kết nối lại sau khởi động lại: <tên> • iOS <x>` khi máy quay lại + Trust; thẻ đổi thành `Hoàn tất • Đã kết nối lại` (không ghi đè nếu máy đang có tác vụ khác như Dev Mode).
  - `Số thiết bị đang kết nối`, `Tổng` (thanh trạng thái) và `lbl_stat_total_dev` đếm số máy thật sự đang cắm USB (`trusted_cnt + untrusted_cnt`); bot Astro vẫn dùng số thẻ để giữ trạng thái "đang khởi động lại".
- **Giao diện bộ đếm thiết bị**: chuyển vào chính giữa thanh tiêu đề Nhật Ký Hệ Thống (grid 3 cột `uniform`), bỏ khung viền; chữ màu Emerald, con số tách riêng cỡ `13 bold` màu vàng `#FBBF24`.
- **Kiểm thử**: thêm 2 test trong `SyncCardsRebootTests` (log ngắt/kết nối lại đúng 1 lần, bộ đếm phản ánh USB thật). 123/123 tests PASS.

## [4.9.8 Transfer Counters Persistence] - 2026-10-06

- **Lưu trữ bền vững bộ đếm chuyển kho (Tổng kho, Đã chuyển, Còn lại)**:
  - Khắc phục lỗi khi tắt ứng dụng mở lại bị mất dữ liệu thống kê số nick đã chuyển trong phiên làm việc.
  - Lưu trường `restoreDoneCount` trực tiếp vào `settings.json` trong `_save_daily_restore_stats`, `_save_settings_from_ui`, và cập nhật khi người dùng bấm nút reset bộ đếm (`_reset_restore_counter`).
  - Nạp lại an toàn giá trị `restoreDoneCount` từ `settings.json` khi khởi động ứng dụng, giúp các thẻ "Tổng kho", "Đã chuyển" và "Còn lại" giữ nguyên trạng thái phiên làm việc trước khi tắt app.
  - Bổ sung kiểm thử tự động `test_transferred_counter_survives_app_restart` bảo vệ luồng lưu trữ bộ đếm.

## [4.9.8 Compact UI & Permission Check Tool] - 2026-10-05

- Thêm nút `⚙ Tab phụ` ẩn/hiện tab Backup và Cài IPA, lưu trạng thái vào `settings.json` (`showBackupIpaTabs`).
- Thêm `KIEM_TRA_QUYEN_KHO.bat`/`.py`: kiểm tra quyền NTFS từng backup trong Kho A/B đúng như thao tác Restore, phân loại thiếu quyền / Chỉ đọc / bị khóa, hiện chủ sở hữu (SID cũ) và hỏi rồi sửa bằng `icacls` + `attrib -R` qua UAC, sau đó tự kiểm tra lại.

## [4.9.8 Restore Transfer Reliability Maintenance] - 2026-09-24

### 🛠️ Khắc Phục Quyền NTFS Sau Khi Cài Lại Windows
- Xác định `WinError 5` trong luồng Restore do SID tài khoản Windows mới không có quyền Modify/Delete trên backup NTFS cũ. Restore có thể hoàn tất trên iPhone nhưng bước đổi tên thư mục sang kho đối diện thất bại.
- `_write_info_bytes()` dùng tệp tạm duy nhất trong cùng thư mục, dọn tệp tạm sau lỗi và thông báo rõ yêu cầu quyền Modify thay vì để lại `Info.plist.tmp` mới.
- Thêm `move_restored_backup()`: đổi tên atomic trên cùng volume, tự thử lại lỗi va chạm tên và `PermissionError` tối đa 9 lần cách nhau 1 giây; chuyển khác volume qua luồng copy đã fingerprint.
- Sửa cleanup cross-volume chỉ xóa thư mục đích do chính lượt chạy tạo, tránh xóa nhầm thư mục đã tồn tại khi có race.
- Restore worker ghi trạng thái riêng khi iPhone restore xong nhưng backup chưa chuyển; bộ đếm của đợt được cập nhật đồng bộ trước khi UI queue xử lý, tránh banner báo thiếu máy.
- Hướng dẫn vận hành đã cấp quyền Modify cho tài khoản hiện tại trên E: và F:. Các lỗi còn lại chỉ ở `System Volume Information`.
- **Kiểm chứng vận hành**: log 2026-09-24 ghi nhận 18/18 restore và chuyển kho thành công trong hai đợt; đợt đầu Batch Activate 9/9 thành công. 8 backup của đợt cũ vẫn ở Kho A sau lỗi quyền; một backup khác chưa chạy restore do lỗi quyền ghi `Info.plist`.
- **Kiểm thử tự động**: 119/119 tests PASS.

## [4.9.8 Astro Companion UX Edition] - 2026-09-23

### 🤖 Nâng Cấp Bot Đồng Hành Astro (`AstroBotCompanion`)
- **Sửa lỗi bot hiển thị sai trạng thái khi máy đang bận**:
  - `_resolve_mascot_state` trước đây chỉ nhận diện `restore`, `install_ipa`, `activate`/`language`/`webclip`, `backup`, `auto_activate`; các thao tác còn lại đều rơi vào nhánh rảnh nên bot vẫn báo *"Đã kết nối N máy sẵn sàng. Sếp bấm nút là nạp ngay!"* trong lúc dàn máy đang chạy.
  - Bổ sung ánh xạ đầy đủ cho `devmode`, `clear_crashlog`, `block_update`/`unblock_update`, `erase`, `shutdown` và `reboot` (khởi động lại thủ công).
  - Thứ tự ưu tiên mới: `erase` > `restore` > `install_ipa` > `noota` > `devmode` > `crashlog` > `activate` > `backup` > `shutdown` > `power` > `auto_activate` > `alert` > `idle`.
- **Thêm 6 trạng thái mới với màu và câu riêng**: `devmode` (`#22D3EE`), `crashlog` (`#94A3B8`), `noota` (`#F59E0B`), `erase` (`#EF4444`, câu cảnh báo nghiêm túc), `shutdown` (`#F97316`), `power` (`#FBBF24`).
- **Lời thoại luân phiên chống đơn điệu**:
  - `STATE_STYLES` chuyển từ một câu cố định sang tuple nhiều câu cho mỗi trạng thái.
  - Thêm `ROTATE_EVERY_TICKS = 80` (~6.4 giây) cùng hàm `_rotate_message()` để đổi câu khi trạng thái không đổi.
  - Giữ tham số `message=` để các lời gọi `celebrate` / `alert` / `reboot` hiện có vẫn ghi đè được.
- **Sửa tương tác bấm vào bot**:
  - Trước đây câu đùa chỉ hiện 180ms rồi bị `set_state` ghi đè về câu mặc định, gần như không kịp đọc.
  - Nay dùng `POKE_HOLD_SECONDS = 3.0`: câu đùa giữ đủ lâu, đồng thời vòng refresh của poll không xoá mất.
  - Mở rộng `POKE_LINES` từ 4 lên 12 câu.
- **Hoạt ảnh riêng theo từng thao tác** (`ANIMATED_STATES` vẽ lại mắt mỗi khung hình):
  - `devmode`: vòng xoay lan dần quanh visor + mắt nhấp nháy.
  - `crashlog`: vệt quét chạy ngang visor.
  - `noota`: cung khiên nhấp nháy.
  - `erase`: khung cảnh báo đỏ co giãn + mắt hình chữ X.
  - `shutdown`: viền mờ dần như tắt nguồn + mắt thu nhỏ.
  - `backup`: các điểm dữ liệu chạy lên ăng-ten.
  - Sửa nháy mắt để hoạt động cả trong trạng thái `activate`.
  - Toàn bộ vẽ thuần hình học, không thêm file ảnh ➔ giữ nguyên ràng buộc **zero-pip** của lõi `BB_RB.py`.
- **Bổ sung tiến độ**: `_refresh_mascot_state` giờ tính % trung bình cho cả `backup` (trước chỉ có `restore` và `install`), đồng thời đếm đúng số máy cho các trạng thái mới.
- **Đồng bộ phiên bản**: Nâng `APP_VERSION` trong [tiktool_core.py](file:///c:/TIKTOOL%20PRO%20V4/tiktool_core.py) từ `4.9.6` lên `4.9.8`, khắc phục tình trạng lệch giữa mã nguồn và tài liệu (tài liệu cũ đã ghi 4.9.7 trong khi footer hiển thị v4.9.6).
- **Hệ thống kiểm thử**:
  - Bổ sung 6 test mới trong `MascotStateTests` của [tests/test_app_workflows.py](file:///c:/TIKTOOL%20PRO%20V4/tests/test_app_workflows.py): ánh xạ đủ 14 loại thao tác, `erase` phải thắng `restore`, mọi trạng thái đều có màu và câu, lời thoại đổi câu, câu đùa không bị poll xoá, hoạt ảnh mới không vẽ tràn canvas.
  - **113/113 unit tests PASS (100%)**.

## [4.9.7 Batch iOS Update Blocker Edition] - 2026-09-20

### 🛡️ Tính Năng Mới: Chặn & Gỡ Chặn Cập Nhật iOS Hàng Loạt (Batch Block / Unblock OTA Update)
- **Tích hợp Profile Apple tvOS 26 Beta Software Profile chính chủ đã ký số (CMS-Signed)**:
  - Trích xuất và tích hợp tệp cấu hình `NOOTA_tvOS26_signed.mobileconfig` (6.834 bytes) có chữ ký Apple Root CA hợp lệ từ cache 3uTools mới nhất.
  - Hạn sử dụng chứng chỉ an toàn kéo dài đến **20/05/2027** (`RemovalDate: 2027-05-20`), thay thế các file profile cũ đã hết hạn từ 01/05/2026.
  - Đánh lừa tiến trình Mobile Software Update (`MobileSoftwareUpdate.framework`) của iOS tìm kiếm bản nâng cấp từ kênh phần mềm Apple TV (tvOS), khiến iPhone luôn hiển thị *\"iOS của bạn đã được cập nhật bản mới nhất\"* và chặn tải ngầm các bản nâng cấp iOS 17/18/26 làm chậm hoặc lỗi dàn máy.
- **Đường ống triển khai tự động qua USB (`ios.exe profile`)**:
  - **Chặn Update (`batch_block_update_all` / `_block_update_worker`)**: Gửi lệnh `ios.exe profile add` nạp trực tiếp profile vào mục *VPN & Quản lý thiết bị* trên toàn bộ iPhone đang kết nối.
  - **Gỡ Chặn Update (`batch_unblock_update_all` / `_unblock_update_worker`)**: Tự động dò tìm danh sách profile bằng `ios.exe profile list` và gỡ bỏ sạch sẽ bằng `ios.exe profile remove`, khôi phục cập nhật bình thường chỉ bằng 1 click.
  - **Điều phối luồng an toàn**: Bổ sung `NOOTA_SEMAPHORE = threading.Semaphore(MAX_CONCURRENCY)` kiểm soát lưu lượng USB, chống nghẽn pipe khi gửi profile đồng loạt lên 14-20 máy.
- **Giao diện điều khiển trực quan trong Tab Cài IPA**:
  - Bổ sung cụm nút điều khiển chuyên biệt ngay dưới mục Developer Mode:
    - Nút **\"🛡️ Chặn Update iOS (Cả dàn)\"** (Màu Amber Gold nổi bật `#D97706`).
    - Nút **\"🔓 Gỡ Chặn Update (Cả dàn)\"** (Màu Emerald Dark `#065F46`).
    - Nhãn chỉ dẫn nhanh: *(Cài profile tvOS Beta chặn OTA triệt để - Hạn 2027)*.
- **Kiến Thức Thực Tế & Quản Trị Phôi Farm**:
  - Profile lưu trữ bền vững trên máy qua các lần tắt/bật hay Reboot khởi động lại thông thường.
  - Tài liệu hóa chi tiết cơ chế: Restore phôi backup của iTunes/3uTools không lưu kèm profile cấu hình; nếu quy trình nạp phôi có Reset dòng 2 thì profile sẽ mất. Hướng dẫn quy trình chuẩn: Nạp phôi xong ➔ Bấm nút Chặn Update trên TikTool 1 click là bảo vệ trọn vẹn cả dàn.
- **Hệ thống kiểm thử**:
  - Duy trì tỷ lệ kiểm thử hoàn hảo: **84/84 unit tests PASS 100%**.

### 📚 Cẩm Nang Toàn Thư Kiến Thức libimobiledevice & Quản Trị Phone Farm
- **Bổ sung tài liệu toàn thư giao diện Tailwind CSS v4 cao cấp**: `TONG_HOP_KIEN_THUC_LIBIMOBILEDEVICE_TIKTOOL.html`.
- **Tổng hợp chi tiết 7 chương chuyên sâu**:
  1. Giải mã 11 thành phần hệ sinh thái `libimobiledevice.org` và đối chiếu thực tế trong TikTool PRO V4 (10/11 thành phần có sẵn).
  2. Phân tích đối chiếu gói suite `v1.4.0-9` đang chạy vs bản gắn mác "v1.4.1" (lilnynho) cũ và thiếu file.
  3. Phân biệt tam giác quản trị: `ideviceinstaller` (cài app) vs `idevicebackup2` (nạp tài khoản) vs `idevicerestore` (flash firmware).
  4. Chiến lược Proxy cục WiFiTock 100 proxy & Sự thật về Fake GPS (Lý do vì sao TẮT GPS là quy tắc vàng cho dàn farm để tránh bị TikTok bóp reach / shadowban do lệch vị trí).
  5. Phân tích rào cản bảo mật "User Intent" trên iOS 17/18 chặn lệnh USB mở app tự động, giải pháp WebClip vs giải pháp phần cứng Box chuột ảo OTG.
  6. Động cơ tăng tốc Zstandard (`zstd`) & OpenSSL 3.x phần cứng AES-NI (Tại sao cả Restore lẫn Backup đều nhanh gấp đôi và không còn khựng trên Windows).
  7. Phân tích tốc độ cài đặt IPA (Chép file qua USB nhanh hơn 30-50% nhờ OpenSSL 3.x & bộ đệm AFC; cài đồng thời cả dàn 12 máy không bị timeout hay nghẽn buffer).
- **Tinh chỉnh thanh trạng thái chân trang (Footer Status Bar)**:
  - Thay thế nhãn `» SYSTEM ENGINE ACTIVE` ở góc phải đáy màn hình bằng hiển thị số phiên bản hiện tại và lõi kết nối: `v4.9.6 • libimobiledevice v1.4.0`.
  - Quản lý phiên bản tập trung qua `APP_VERSION = "4.9.6"` và `LIBIMOBILE_VERSION = "1.4.0"` tại [tiktool_core.py](file:///c:/TIKTOOL%20PRO%20V4/tiktool_core.py), kết nối đồng bộ vào nhãn `self.lbl_version_status` trong [BB_RB.py](file:///c:/TIKTOOL%20PRO%20V4/BB_RB.py).
  - Bổ sung bộ kiểm thử `test_app_version` trong [tests/test_tiktool_core.py](file:///c:/TIKTOOL%20PRO%20V4/tests/test_tiktool_core.py) (84/84 unit tests passed).

## [4.9.5 libimobiledevice v1.4.0 & Batch Developer Mode Edition] - 2026-09-12

### 🚀 Nâng Cấp Toàn Diện Bộ libimobiledevice v1.4.0 (jrjr Latest Build)
- **Nâng cấp từ bản cũ v1.3.0-git (2020) lên v1.4.0-9-gfa0f791 mới nhất**:
  - Thay thế đồng bộ toàn bộ binary `.exe` và thư viện `.dll` hỗ trợ tương thích đầy đủ iOS 16, 17 và 18+.
  - Nâng cấp lên OpenSSL 3.x (`libcrypto-3`, `libssl-3`) và thuật toán mã hóa hiện đại (`ed25519`, `SRP6a`).
  - Bổ sung bộ giải nén tốc độ cao `libzstd.dll` và `libbrotli` giảm tải CPU khi nạp nhiều máy song song.
  - Sửa lỗi tính sai dung lượng ổ đĩa trống trên Windows (`Fix free disk space calculation`) trong `idevicebackup2`.
  - Tạo bản backup an toàn tại `backup_libimobiledevice_20260912_185131/`.

### 🐛 Khắc Phục Triệt Để Sự Cố "Chạy Loạn Không Dừng" (UI Queue Flood)
- **Xử lý khối tiến độ 4 dòng VT100 của `idevicebackup2 v1.4.0`**:
  - Bản mới in tiến độ đa dòng gồm tiến độ tổng (Dòng 1: `Backup [####] 21%`) và tiến độ truyền từng file lẻ (Dòng 3: `[=====>] 32.8% 688 KB / 2.1 MB`).
  - Nâng cấp `_parse_any_percent`: Bỏ qua các dòng chứa số thập phân, dung lượng `KB/MB` và ký tự `>` của file con; chỉ trích xuất đúng % nguyên của tiến độ tổng toàn bộ máy.
- **Chống bão log và điều phối mượt mà hàng đợi GUI Tkinter**:
  - Thêm điều kiện `pct == last` trong `_should_log_stream_line`: Nếu % chưa thay đổi cột mốc (mỗi 5%) thì tuyệt đối không ghi thêm log.
  - Bỏ qua các dòng thông báo copy file bắt đầu bằng `Sending` / `Receiving` để tránh trùng từ khóa trong tên file tài nguyên app (như `load_fail@2x.png`).
  - Thêm cờ `last_pct` trong callback `on_line`: Chỉ đẩy lệnh cập nhật thanh tiến độ `row.set_pct` lên GUI khi % thực sự tăng lên số mới.
  - Bổ sung bộ lọc `ANSI_ESCAPE_RE` trong `tiktool_core.py`: Làm sạch toàn bộ mã điều khiển con trỏ terminal (`\033[2K`, `\033[1G`...) trước khi đưa vào luồng log.
  - **Kết quả thực nghiệm**: Giảm **99.4%** lượng log (từ 43.761 dòng xuống 281 dòng), dung lượng log giảm từ 3.36 MB xuống 24.5 KB, loại bỏ hoàn toàn hiện tượng đơ lag hay cuộn chữ giật loạn.

### ⚡ Tính Năng Mới: Tự Động Bật Developer Mode Hàng Loạt (Batch DevMode)
- **Tích hợp công cụ `idevicedevmodectl.exe` vào luồng xử lý `BB_RB.py`**:
  - Nút bấm `DEV MODE (ALL)` trên thanh điều khiển nhanh (Hàng 1) với màu Cyan Accent nổi bật.
  - Nút bấm `⚡ Bật Developer Mode (Cả dàn)` trong thanh tùy chọn của tab **CÀI IPA** (`row_opts`).
  - Hỗ trợ hàm `_trigger_single_devmode` trên `DeviceCard` để có thể kích hoạt độc lập cho từng máy.
- **Cơ chế xử lý thông minh & an toàn**:
  - Tự động nhận diện thiết bị đã bật sẵn (`enabled`) qua `idevicedevmodectl list` ➔ Báo `DevMode: Đã Bật ✔`.
  - Tự động bỏ qua an toàn các thiết bị chạy iOS < 16 (không cần Developer Mode).
  - Tự động kích hoạt qua lệnh `enable` cho thiết bị không đặt Passcode: máy reboot và tự động xác nhận bật 100%.
  - Tự động kích hoạt cơ chế `reveal` mở sẵn mục Developer Mode trong Cài đặt iPhone và gửi thông báo nếu máy có mật khẩu khóa màn hình.
  - Đánh dấu `reboot_tracker` tránh USB Polling báo lỗi Not Trust ảo trong lúc máy khởi động lại.

### 📑 Báo Cáo Kỹ Thuật & Kiểm Thử
- **Báo cáo chuyên sâu HTML / Tailwind CSS v4**: `BAO_CAO_NANG_CAP_LIBIMOBILEDEVICE_V1.4.html`.
- **Hệ thống kiểm thử**: Bổ sung 4 unit tests mới cho luồng Developer Mode, nâng tổng số kiểm thử lên **65/65 test PASS 100%**.

## [4.9.0 Grid IPA Layout & Real-time Progress Edition] - 2026-09-11

### 🎨 Tái Thiết Kế Danh Sách File IPA Dạng Lưới Grid 3 Cột Siêu Gọn
- **Chuyển đổi từ danh sách dọc 1 cột sang Lưới Grid 3 Cột (`uniform="ipa_col"`)**:
  - Với 11 file IPA, chiều cao giao diện giảm từ 11 hàng xuống còn 4 hàng, tiết kiệm hơn **64% diện tích chiều dọc**.
  - 3 cột file IPA căn chỉnh hoàn hảo, đối xứng với 3 cột thẻ thiết bị iPhone bên dưới.
- **Thuật toán sắp xếp thông minh theo số thứ tự Slot máy (Slot 01 ➔ Slot 10)**:
  - Tự động đối chiếu UDID trong tên file với các iPhone đang cắm, xếp các file khớp máy lên đầu theo đúng thứ tự slot thiết bị.
  - Các file đã ký nhưng máy chưa cắm xếp tiếp theo; các file chưa ký (`[Chưa Ký]`) gom ở cuối cùng.
- **Thẻ Card Mini Tương Tác Trực Quan (Interactive Mini Cards)**:
  - Viền màu phân cấp rõ nét: Xanh Emerald (`#059669`) cho file khớp máy, Đỏ cảnh báo (`#7F1D1D`) cho file chưa ký, Slate xám cho file chưa cắm.
  - Tích hợp nhấp chuột nhanh: Bấm vào bất kỳ đâu trên thẻ (icon, tên, dung lượng, nhãn) để chọn/bỏ chọn checkbox.
- **Thanh Header Tóm Tắt & Đồng Bộ 2 Chiều**:
  - Hiển thị tổng số file (`Chọn tất cả (11 file IPA)`) kèm các tag tóm tắt (`✔ 10 khớp máy`, `⚠ 1 chưa ký`).
  - Ô "Chọn tất cả" tự động kiểm tra và phản ánh trạng thái khi người dùng bật/tắt từng file riêng rẽ.

### ⚡ Cải Tiến Luồng Cài Đặt IPA & Bắt Tiến Độ Thời Gian Thực (Real-time Progress)
- **Hiển thị tiến độ chép file từng %**:
  - Bắt luồng xuất chuẩn (stdout) theo thời gian thực từ `ideviceinstaller.exe`.
  - Phân tích cú pháp các giai đoạn nạp file `Copying ... to device (XX%)` để cập nhật trực tiếp nhãn *"Đang chép file... (XX%)"* và thanh tiến độ thời gian thực trên từng thẻ thiết bị, giải quyết triệt để thắc mắc chờ đợi của người dùng khi cài file nặng (>400MB).
- **Phân biệt màu sắc & Hiển thị UDID trên từng thẻ iPhone**:
  - Mỗi thẻ thiết bị tự động hiển thị mã UDID và dòng trạng thái: `✔ CÓ IPA KÝ` (sáng xanh `#34D399` kèm viền Emerald `#10B981` và nhãn `Slot XX [✔ IPA]`) hoặc `(Chưa có IPA ký)` (chữ xám).
- **Khắc phục lỗi đa luồng `RuntimeError: dictionary size changed during iteration`**:
  - Bọc bản sao an toàn `list(self.rows.items())` trong các vòng lặp kiểm tra trạng thái thiết bị và cập nhật danh sách IPA chạy nền.

## [4.8.9 Batch IPA Signer & Smart UDID Installer Edition] - 2026-09-11

### ⚡ Phát Triển Công Cụ Tự Động Ký IPA Hàng Loạt (TIK SIGNER PRO)
- **Ứng dụng chuyên dụng mới `TIK_SIGNER.py` & Launcher `CHAY_SIGNER.bat`**:
  - Xây dựng bằng `ttkbootstrap 2.2.2` với chủ đề Darkly Theme hiện đại, tối ưu cho dàn máy làm phôi TikTok Lite Nhật.
  - Tự động nhận diện thiết bị iPhone đang cắm qua `idevice_id.exe` và đọc tên thiết bị qua `ideviceinfo.exe`.
  - Tích hợp nút **"Sao chép 10 UDID"** và **"Xuất file UDID (.txt)"** giúp lấy danh sách mã máy tức thì để gửi bên bán chứng chỉ.
  - Tự động quét kho chứng chỉ `certs/`, giải mã file cấu hình `.mobileprovision` trích xuất danh sách `ProvisionedDevices` và khớp file `.p12` cùng mật khẩu.
  - Nút **"⚡ KÝ IPA HÀNG LOẠT CHO TẤT CẢ MÁY"**: Tự động gọi `zsign.exe` với cờ tối ưu `-z 9 -E -W`, ký đa luồng cho từng máy, hiển thị tiến độ và log thời gian thực.
  - Định dạng tên file xuất xưởng chứa trọn vẹn UDID máy: `TikTok_Lite_<UDID>_Signed.ipa` để đảm bảo không trùng lặp giữa các máy.

### 🎯 Nâng Cấp Tính Năng Smart UDID Matching Vào TIKTOOL PRO V4 (`BB_RB.py`)
- **Tự động nhận diện đúng file IPA theo UDID máy (`_install_ipa_worker`)**:
  - Khi cắm 10 máy vào và tích chọn đồng thời 10 file IPA đã ký riêng lẻ, tool tự động lọc danh sách file: máy nào mang UDID nào sẽ **chỉ cài đúng file IPA mang mã UDID của máy đó**.
  - Triệt tiêu 100% lỗi cài nhầm file của máy khác gây từ chối chứng chỉ (`MismatchedApplicationIdentifierEntitlement` / `IntegrityVerificationFailed`).
  - Cho phép 10 máy cài đặt song song đồng loạt mượt mà, không cần chọn thủ công từng máy.

### 🐛 Sửa Lỗi Nhận Diện Tên File Khi Gỡ Bản Cũ & Trích Xuất Bundle ID Thông Minh
- Sửa lỗi trong logic gỡ app cũ: Chuẩn hóa toàn bộ ký tự phân cách `_`, `-`, ` ` thành `.` trước khi kiểm tra từ khóa `tiktok.lite`.
- Thêm hàm `_extract_bundle_id_from_ipa()` trích xuất Bundle ID trực tiếp từ `Info.plist` của file IPA làm phương án dự phòng chuẩn xác nếu tên file bị đổi khác thường.

### 📱 Hướng Dẫn Kích Hoạt Developer Mode (Chế Độ Nhà Phát Triển) Trên iOS 16+ Tiếng Nhật
- Cung cấp tài liệu quy trình chuẩn bật Developer Mode trên iPhone tiếng Nhật: *Cài đặt (設定) ➔ Quyền riêng tư & Bảo mật (プライバシーとセキュリティ) ➔ Chế độ nhà phát triển (デベロッパモード) ➔ Bật (ON) ➔ Khởi động lại (再起動) ➔ Bật (有効にする) ➔ Nhập Passcode*.
- Giải đáp và khẳng định nguyên lý nạp phôi: Máy đích đã cài sẵn app TikTok Lite từ App Store không cần bật Developer Mode và không cần mua thêm chứng chỉ, nạp phôi nhận 100%.



### 🌟 Tái Thiết Kế Thẻ Hiệu Suất Sinh Động & Tối Ưu Viền Không Gian (stitch_modern_animated_redesign)
- **Tích hợp giao diện Navy & Cyan hiện đại**: Thiết kế lại thẻ thông tin sản lượng và hiệu suất theo bản thiết kế `stitch_modern_animated_redesign` với bảng màu chuẩn: nền thẻ Navy sâu `#0F172A`, viền ngoài cyan `#0E7490` tinh tế với hiệu ứng hover glow sáng `#38BDF8`.
- **Đèn chỉ báo trực tiếp dạng nhịp thở (Live Pulse Breathing Dot)**:
  - Bổ sung `self.perf_dot` bằng Canvas vector 5×5 px tích hợp ngay trước nhãn "HIỆU SUẤT".
  - Hoạt ảnh nhịp thở tự động luân phiên đổi màu giữa cyan sáng `#38BDF8` và cyan đậm `#0284C7` mỗi 850ms, trực quan hóa luồng máy đang hoạt động theo thời gian thực mà không tốn tài nguyên.
- **Tối ưu hóa viền và độ tương phản theo phản hồi người dùng**:
  - Giữ lại viền ngoài 1px `#0E7490` cho thẻ để không bị chìm vào nền tối xung quanh, kèm hover tương tác.
  - Loại bỏ các viền thừa bên trong ở khung giờ và nút bấm để tiết kiệm không gian hiển thị, giữ giao diện sạch gọn.
  - Hộp số sản lượng hôm nay (`daily_value_box`): Đóng khung viền vàng hổ phách 1px `#FACC15` trên nền tối `#2C2508`, chữ số to đậm `Segoe UI 14 Bold` sắc nét, kèm hiệu ứng hover glow viền chuyển `#FDE047`.
- **Hệ thống đánh giá hiệu suất sao (Performance Star Rating System)**:
  - 5 sao: Hiệu ứng sparkle lấp lánh vàng nhạt/vàng sáng (`#FFF7C2` / `#FDE68A`).
  - 4 sao: Hiệu ứng glow vàng hổ phách ấm áp (`#FDE68A` / `#FACC15`).
  - Nền badge sao giữ trong suốt (khớp màu surface thẻ) theo đúng tiêu chuẩn thiết kế.
- **Bảo toàn tính an toàn cấu trúc**:
  - `DeviceCard` duy trì thừa kế trực tiếp từ `tk.Frame` với viền chữ nhật tiêu chuẩn, không bị ảnh hưởng bởi component con.
- **Kiểm thử tự động nâng lên 54 bài test**: Thêm 5 bài unit test cho theme tokens, Canvas live dot, profile sao, hover states và cấu trúc DeviceCard; toàn bộ **54/54 tests PASS** (0.297s), `py_compile` sạch 100%.

## [4.8.7 Batch Activate Timing Edition] - 2026-09-08

### ⏱ Tối Ưu Thời Gian Giai Đoạn Set Language Dựa Trên Số Liệu Thật

Thay vì đoán, thêm nhật ký đo thời gian từng giai đoạn (`⏱`) rồi chạy 6 đợt thật trên dàn 10 máy để xác định bottleneck và tối ưu dựa trên số liệu.

- **Nhật ký đo thời gian (`⏱`)**: Thêm 8 mốc `self.log()` dùng `time.monotonic()` — chờ slot, Giai đoạn 1 Activate, xác minh state sau Activate, Giai đoạn 2 Skip Setup (kèm kết quả `ok`/`sent`/`failed`), Giai đoạn 3 Set Language, xác minh state lần cuối, tổng mỗi máy, và thời điểm USB ổn định trong Auto Activate. **Không thay đổi logic pipeline, timeout, retry hay semaphore** — chỉ đo.
- **Giảm timeout `ios lang` 20s → 15s**: Số liệu 6 đợt cho thấy:
  - Timeout 20s (bản gốc): lệnh gần như luôn hết 20s do SpringBoard reload → 20s chết mỗi máy.
  - Timeout 8s: có máy vẫn tiếng Anh (lệnh bị cắt trước khi iPhone kịp nhận).
  - Timeout 15s: cân bằng tốt — 1 số máy nhận phản hồi thật (6–12s), còn lại timeout 15s nhưng iPhone đã nhận lệnh và đổi ngôn ngữ. Tiết kiệm ~5s/máy so với bản gốc.
- **`ACTIVATE_SEMAPHORE` giữ nguyên 32**: Số liệu `Chờ slot = 0.0s` ở mọi đợt chứng minh semaphore không phải bottleneck với 10–16 máy. Thử giảm 32→16 làm tệ hơn (Skip Setup timeout tăng, 2 máy `sent`).
- **Skip Setup giữ nguyên timeout 40s + retry ×3**: Thử bỏ retry gây hồi quy "báo hoàn thành nhưng máy chưa active" — retry là cơ chế hoạt động chính, không phải vô ích.
- **Kiểm thử**: 39/39 tests pass, `py_compile` sạch. Tính trung thực báo cáo giữ nguyên (xác minh `ideviceactivation state` 2 lần, tri-state `ok`/`sent`/`failed`).
- **Số liệu 6 đợt thật** (10 máy, semaphore 32, lang 15s): tổng đợt 37–49s, 0 máy `sent` ở 2 đợt cuối. Bottleneck còn lại là Skip Setup bị nghẽn usbmuxd tăng dần theo số máy — đặc tính phần cứng/driver, không khắc phục được bằng code.

## [4.8.6 Astro Bot Companion Edition] - 2026-09-06

### Astro Bot — Linh Vật Đồng Hành Theo Trạng Thái Công Việc
- Thêm `AstroBotCompanion(tk.Frame)` bằng Canvas vector thuần Tkinter, không ảnh ngoài và không thêm dependency.
- Astro Bot lơ lửng mượt ở khoảng 12 FPS, chớp mắt tự nhiên, đèn antenna và LED trạng thái phát sáng theo ngữ cảnh; nhấp vào bot để bot nhảy nhẹ và đổi lời động viên.
- Tám sắc thái tự động: chờ cắm máy, máy sẵn sàng, Restore, chờ reboot, Batch Activate, Backup, cảnh báo chưa Trust/lỗi và ăn mừng hoàn tất.
- Bong bóng thoại hiển thị số máy, tiến độ Restore trung bình và hướng dẫn ngắn phù hợp với trạng thái hiện tại.
- Trạng thái Activate có **mắt sao sáng mạnh hơn** (halo tím + lõi trắng) và thêm **hiệu ứng tia lửa điện** quanh thân Astro Bot, thay đổi theo chu kỳ animation để dễ nhận biết pipeline đang kích hoạt.
- Tích hợp an toàn với UI queue: worker nền không chạm trực tiếp Tkinter; trạng thái được gửi về UI thread qua `_set_mascot_state()`.
- Thêm bộ phân giải ưu tiên trạng thái `_resolve_mascot_state()` và 2 unit tests; toàn bộ đạt **37/37 tests**, kiểm tra render đủ 8 trạng thái thành công.

## [4.8.5 Instant Restore Preparation Edition] - 2026-09-05

### ⚡ Xoá Bỏ 10-15 Giây Chờ "Check" Mỗi Lần Ấn Restore
- **Nguyên nhân đo được**: `create_restore_stage()` chạy tới **4 lượt I/O toàn bộ bản backup** cho mỗi máy: `backup_fingerprint(nguồn)` (SHA-256 đọc từng byte) ➜ `shutil.copytree` (copy nguyên bản sang `.tiktool_work\restore-xxxx`) ➜ `backup_fingerprint(nguồn)` lần 2 ➜ `backup_fingerprint(bản copy)` lần 3.
  - Benchmark thật trên `14_iPhone_honginhhng8316` (115 MB / 1053 file, cache nóng, 1 máy): `0.81s + 0.65s + 0.54s` ≈ **2.8 giây/máy** (~460 MB I/O). Cắm 14 iPhone chạy song song trên cùng một ổ đĩa ⇒ ~1.6 GB đọc + 1.6 GB ghi trước khi lệnh restore đầu tiên khởi động ⇒ đúng 10–15 giây chờ.
- **Chuyển sang nạp trực tiếp tại kho (như `IphoneToolPro_V26.04.26`)**: Thêm `prepare_restore_in_place()` — chỉ `validate_backup()` (đọc `Status.plist`) rồi ghi UDID máy đích thẳng vào `Info.plist` của bản backup gốc, sau đó `idevicebackup2 restore` nạp ngay từ thư mục kho. **Không copy, không hash byte.**
  - Benchmark sau khi sửa: **0.004 giây/máy** (nhanh hơn ~700 lần); 14 máy vào lệnh restore gần như tức thì.
- **Hoàn tác an toàn khi restore lỗi (`rollback_restore_info()`)**: Nội dung `Info.plist` nguyên bản được giữ trong RAM; nếu `idevicebackup2 restore` thất bại, ứng dụng ghi lại y nguyên byte cũ để bản backup trong kho không bị mang UDID của máy vừa nạp lỗi. Restore thành công thì bản backup được chuyển kho với UDID mới (đúng như tool cũ) nên Lớp 1 của động cơ ghép nối vẫn nhận đúng máy ở lần sau.
- **Không còn thư mục rác `.tiktool_work` trong luồng Restore**: Restore không tạo staging nên không cần dọn dẹp; `.tiktool_work` chỉ còn dùng cho tác vụ Backup.
- **Dọn code chết**: Xoá `create_restore_stage()`, `_patch_staged_info()`, dataclass `RestoreStage` trong `tiktool_core.py` và hàm `patch_info_plist()` không ai gọi trong `BB_RB.py`.
- **Kiểm thử**: Thay bài test staging bằng 3 bài mới (patch không copy/không sinh `.tiktool_work`, hoàn tác UDID khi restore lỗi, từ chối backup chưa `finished`). Toàn bộ đạt **35/35**.

## [4.8.4 Honest Activation Verification Edition] - 2026-09-05

### 🛠️ Sửa Lỗi Auto Activate "Báo Thành Công Nhưng iPhone Chưa Được Kích Hoạt"
- **Nguyên nhân gốc**: Giai đoạn 2 `ios.exe prepare --skip-all` gán `skip_ok = True` cho **mọi** trường hợp lỗi (timeout 40s, `rc=127` do không tìm thấy `ios.exe`, lỗi khác), sau đó pipeline luôn nhảy tới dòng `Batch Activate hoàn tất thành công` và thanh tiến trình 100%. Trên máy tính khác (thiếu `ios.exe`/bị antivirus chặn, chưa có pairing record, lockdownd chưa sẵn sàng), lệnh thất bại nhưng nhật ký vẫn báo thành công nên phải Activate lại bằng tay.
- **Tiền kiểm công cụ trong worker (`_batch_activate_worker`)**: Kiểm tra `ideviceactivation.exe` và `ios.exe` tồn tại thật trước khi chạy; thiếu file sẽ báo đỏ `Thiếu công cụ bắt buộc` và dừng. Trước đây chỉ nút Batch thủ công kiểm tra, luồng Auto đi tắt nên không được bảo vệ.
- **Xác minh trạng thái kích hoạt thật (`ideviceactivation state`)**: Thêm `query_activation_state()` và `activation_state_is_activated()`; sau Giai đoạn 1 và trước khi kết luận, ứng dụng hỏi lại chính thiết bị. Nếu thiết bị trả về `Unactivated` / `FactoryActivated`, pipeline báo lỗi thay vì báo thành công theo exit code.
- **Giai đoạn 2 báo cáo trung thực (tri-state `ok` / `sent` / `failed`)**:
  - `ok`: iPhone xác nhận đã bỏ qua Setup Assistant → mới được báo `hoàn tất thành công`.
  - `sent`: timeout 40s không có phản hồi (đã tự gửi lại tối đa 3 lần) → báo vàng `Skip Setup chưa xác nhận`, nhắc kiểm tra màn hình iPhone.
  - `failed`: lỗi thật → báo đỏ `Skip Setup Assistant THẤT BẠI` kèm nội dung lỗi gốc và dừng luồng.
- **Tự động re-pair khi gặp lỗi kết nối**: Giai đoạn 2 gặp lỗi `lockdownd` / `connection` / `pair` / `not trusted` sẽ chạy `idevicepair validate` rồi thử lại (3 lần).
- **Không còn nuốt lỗi tiến trình**: `CommandResult.error` (ví dụ `[WinError 2] The system cannot find the file specified`) được ghi thẳng vào nhật ký ở cả Giai đoạn 2 và 3.
- **Luồng Auto Activate được chuẩn bị thiết bị đúng cách (`_auto_activate_launch`)**: Chờ lockdownd phản hồi (tối đa 30s) và xác thực lại pairing trước khi chạy pipeline — hai bước này trước đây nằm trong `_post_restore_activate_worker` nhưng hàm đó đã trở thành code chết không ai gọi. Đã xoá hàm chết và gộp logic vào coordinator.
- **Quét USB ổn định hơn**: `get_connected_udids(timeout=...)` cho phép nâng thời gian chờ; coordinator Auto Activate dùng `timeout=8` để `idevice_id -l` không bị cắt sớm khi cắm dàn 16 máy, tránh reset bộ đếm ổn định.
- **Kiểm thử**: Bổ sung 5 bài test chống báo thành công sai (thiếu công cụ, Skip Setup lỗi, thiết bị vẫn `Unactivated`, timeout không xác nhận, re-pair trước khi Activate). Toàn bộ đạt **33/33**.

## [4.8.3 High-Contrast Store Selection Boxes Edition] - 2026-09-05

### 📁 Nâng Cấp Hộp Chọn Kho Rõ Nét, Nền Trắng, Font To Đậm & Badge Màu Đồng Bộ
- **Hộp chọn thư mục Kho chuẩn thiết kế tương phản cao (High-Contrast Store Input Boxes)**:
  - **MỤC NHẬP (Kho A / Kho B)**:
    - Viền ngoài xanh lục nổi bật `#10B981` (Emerald/Green), độ dày 2px.
    - Nền hộp bên trong màu trắng tinh khiết `#FFFFFF`.
    - Badge trực tiếp bên trái: Nền xanh lục `#10B981`, chữ in hoa màu trắng `MỤC NHẬP (KHO A)` font `Segoe UI 9 Bold`.
    - Đường dẫn thư mục: Chữ màu đen tuyền `#000000`, font to đậm `Segoe UI 10 Bold`, căn trái rõ ràng, dễ đọc từ khoảng cách xa.
  - **MỤC XUẤT (Kho B / Kho A)**:
    - Viền ngoài màu cam nổi bật `#F97316` (Vivid Orange), độ dày 2px.
    - Nền hộp bên trong màu trắng tinh khiết `#FFFFFF`.
    - Badge trực tiếp bên trái: Nền màu cam `#F97316`, chữ in hoa màu trắng `MỤC XUẤT (KHO B)` font `Segoe UI 9 Bold`.
    - Đường dẫn thư mục: Chữ màu đen tuyền `#000000`, font to đậm `Segoe UI 10 Bold`.
  - **KHO BACKUP**:
    - Viền ngoài màu tím nổi bật `#7C3AED` (Vivid Purple), độ dày 2px.
    - Nền hộp bên trong màu trắng `#FFFFFF`.
    - Badge trực tiếp bên trái: Nền tím `#7C3AED`, chữ in hoa màu trắng `KHO BACKUP` font `Segoe UI 9 Bold`.
    - Đường dẫn thư mục: Chữ màu đen tuyền `#000000`, font to đậm `Segoe UI 10 Bold`.
    - Nút `BẮT ĐẦU SAO LƯU (BACKUP ALL)` nâng cấp lên `GradientButton` bo góc 6px với dải màu tím sang xanh dương (`#7C3AED` ➔ `#6D28D9` ➔ `#2563EB`).
- **Cố định màu sắc nhận diện Kho & Border thông minh theo lựa chọn**:
  - **Kho A**: Badge luôn giữ màu Xanh lục `#10B981` đặc trưng. Khi chọn `Kho A ➜ B`, Kho A là nguồn có **border đậm Xanh lục `#10B981` (2px)**. Khi chọn `Kho B ➜ A`, Kho A là đích có **border màu tối `#3A414F` (1px)**.
  - **Kho B**: Badge luôn giữ màu Cam `#F97316` đặc trưng. Khi chọn `Kho B ➜ A`, Kho B là nguồn có **border đậm Cam `#F97316` (2px)**. Khi chọn `Kho A ➜ B`, Kho B là đích có **border màu tối `#3A414F` (1px)**.
  - Màu sắc không bị nhảy loạn hoặc hoán đổi giữa Kho A và Kho B; kho nào được chọn làm nguồn thì viền sáng đậm màu tương ứng, kho còn lại giữ viền tối như bản cũ.
  - Nhấp chuột vào bất kỳ vị trí nào trên hộp (badge, khoảng trắng hoặc đường dẫn) đều mở hộp thoại duyệt thư mục nhanh chóng (`cursor="hand2"`).
- **100% Zero-Pip Dependency**: Giữ vững cấu trúc thư viện chuẩn Python 3.11, vượt qua 24/24 unit test.

## [4.8.2 Rounded Gradient Buttons Edition] - 2026-09-05

### 🔘 Tích Hợp Nút Bấm Bo Góc & Hiệu Ứng Background Gradient (GradientButton)
- **Thiết kế Gradient Rounded Button chuẩn từ bản vẽ thiết kế**:
  - Xây dựng widget tùy biến `GradientButton(tk.Canvas)` với khả năng vẽ dải gradient đa điểm dừng (multi-stop gradient) theo lát cắt cong phương trình đường tròn, tạo góc bo mềm mại `radius=6px` cùng viền bo nhẹ (`subtle border`).
  - Hỗ trợ đầy đủ hiệu ứng tương tác:
    - **Hover (`<Enter>`)**: Dải màu sáng hơn tự nhiên (như `from-emerald-500 to-teal-500`).
    - **Click/Press (`<ButtonPress-1>`)**: Dịch chuyển text 1px tạo phản hồi bấm chân thực (tactile feedback).
    - **Leave (`<Leave>`)**: Phục hồi màu mặc định.
- **Áp dụng cho 2 nút hành động trọng tâm được khoanh vùng**:
  1. **Nút BATCH ACTIVATE (ALL)**:
     - Gradient: `from-emerald-600 to-teal-600` (`#059669` ➔ `#0D9488`), hover: `#10B981` ➔ `#14B8A6`.
     - Bo góc: `radius=6px`, viền `#34D399` sang trọng, kích thước 215×30px.
  2. **Nút BẮT ĐẦU RESTORE PRO**:
     - Kho A ➜ B: Gradient 3 điểm dừng `from-emerald-600 via-teal-600 to-sky-700` (`#059669` ➔ `#0D9488` ➔ `#0369A1`), hover `#10B981` ➔ `#14B8A6` ➔ `#0284C7`, viền `#34D399`.
     - Kho B ➜ A: Gradient 3 điểm dừng `from-blue-600 via-indigo-600 to-sky-700` (`#2563EB` ➔ `#4F46E5` ➔ `#0284C7`), hover `#3B82F6` ➔ `#6366F1` ➔ `#38BDF8`, viền `#38BDF8`.
     - Bo góc: `radius=6px`, chiều cao 38px trải rộng `sticky="ew"`.
- **Áp dụng bổ trợ cho các nút quan trọng khác**:
  - Logo `TikTok Pro`: Bo góc 6px, gradient Electric Blue (`#2563EB` ➔ `#1D4ED8`).
  - Nút `Tạo Web App`: Bo góc 6px, gradient Sky Blue (`#0284C7` ➔ `#0369A1`).
  - Hộp thoại Xác nhận: Nút `XÁC NHẬN RESTORE CHUYỂN KHO` (Gradient Emerald/Teal/Sky) & `HỦY BỎ` (Gradient Red).
- **100% Thuần Python - Zero Pip Dependency**:
  - Vẽ bằng toán học hình học giải tích trên nền `tk.Canvas`, không dùng thư viện ngoài, đảm bảo tương thích 100% trên mọi máy tính.

## [4.8.1 Soft Charcoal Slate Dark Theme Edition] - 2026-09-05

### 🎨 Chuyển Đổi Sang Soft Charcoal Slate Dark Theme (Nhẹ Nhàng & Dịu Mắt)
- **Hệ màu Warm Soft Slate-Charcoal cao cấp từ bản thiết kế mới**:
  - Nền chính ứng dụng: `#1A1D23` (appDark-950: warm soft slate-charcoal, thay vì màu đen kịt `#090D16`, giúp làm việc liên tục cả ngày không mỏi mắt).
  - Nền Panels / Container / Thẻ thiết bị: `#22262E` (appDark-900).
  - Nền Sub-panels / Input / Khối lồng / Slot Tag / Rãnh tiến độ: `#262A33` (appDark-850).
  - Nền Buttons elevated / Nút chức năng: `#2C313C` (appDark-800).
  - Nền Cửa sổ Nhật ký hệ thống (Terminal Log Console): `#1E2229` (êm dịu, dễ đọc text payload và log UDID).
  - Hệ thống viền tinh tế (Clean Subtle Borders): `#3A414F` (appDark-700) và `#343A46` (appDark-750).
- **Cải tiến hiển thị thanh thống kê & Bảng Kho**:
  - Thanh thống kê giữa (Quick Stats Overview): Nền trong suốt `#1A1D23` kết hợp các thẻ pill `#22262E` viền `#3A414F`, số liệu nổi bật rõ ràng.
  - Bảng Kho (Restore & Backup Panel): Nền `#262A33` viền `#3A414F`, các hộp chọn thư mục `#22262E` tạo chiều sâu phân cấp thị giác nhẹ nhàng và hài hòa.
  - Bổ sung chỉ báo trạng thái động cơ `SYSTEM ENGINE ACTIVE` ở góc phải thanh trạng thái chân trang.
- **Giữ trọn 100% Hệ Thống Icon Font Segoe MDL2 Assets & Logic Lõi**:
  - Toàn bộ vector icon PUA Windows tiếp tục hiển thị sắc nét trên nền giao diện soft dark mới.
  - Zero-pip dependency, vượt qua 24/24 unit test.

## [4.8.0 Stitch Dark Theme & Windows Segoe MDL2 Icon Font Edition] - 2026-09-05

### 🎨 Chuyển Đổi Toàn Diện Sang Giao Diện Stitch Dark Theme
- **Bảng màu Tech Dark Slate & Cyan/Emerald cao cấp**:
  - Nền ứng dụng chính: `#090D16` (appDark-950).
  - Nền Panels / Header / Cards: `#0F172A` (appDark-900).
  - Khối con / Sub-cards: `#131E33` (appDark-850).
  - Bảng Kho nâng cao (Restore/Backup Panel): `#16233B` (appDark-850+) với viền `#2E446B`.
  - Nút bấm thứ cấp / Badge: `#1E293B` (appDark-800).
  - Hệ thống viền vi tinh chỉnh: `#26344B` (appDark-750) và `#334155`.
  - Hệ thống chữ Slate: `#F8FAFC` (Slate-50), `#E2E8F0` (Slate-200), `#94A3B8` (Slate-400), `#64748B` (Slate-500).
  - Điểm nhấn: Tech Cyan `#38BDF8`, Tech Emerald `#34D399` / `#059669`, Electric Blue `#2563EB`.
- **Thanh Tiêu Đề Tối Chuẩn Windows (Windows Dark Titlebar)**:
  - Tích hợp hàm `DwmSetWindowAttribute(DWMWA_USE_IMMERSIVE_DARK_MODE)` qua thư viện `ctypes.windll.dwmapi`.
- **Thanh Tiến Trình Gradient Mượt Mà (Canvas GradientProgressBar)**:
  - Vẽ dải chuyển màu liền mạch từ Electric Blue `#2563EB` sang Tech Cyan `#38BDF8`, rãnh trượt tối chìm `#090D16`.

### 🔣 Tích Hợp Icon Font Chính Thức Của Windows (Segoe MDL2 Assets)
- **Thay thế 100% Emoji đen trắng thô sơ**:
  - Toàn bộ các emoji cũ (`⚙️`, `🌐`, `📂`, `📱`, `⚡`, `🚀`, `💡`, `📦`, `💾`, `↺`, `🔑`) đã được thay thế bằng các glyph vector Private Use Area của font `Segoe MDL2 Assets`.
  - Bổ sung lớp hằng số `Icons` quản lý tập trung: `PHONE`, `WARNING`, `GLOBE`, `GEAR`, `LIGHTNING`, `FOLDER`, `SAVE`, `REFRESH`, `ROCKET`, `CLIPBOARD`, `LIGHTBULB`, `PACKAGE`, `CHECK`, `CANCEL`, `KEY`, `ARROW_RIGHT`.
- **Tách Màu Icon Riêng Biệt Cho Thẻ iPhone (DeviceCard)**:
  - Nhãn icon điện thoại riêng biệt: hiển thị màu Tech Cyan `#38BDF8` khi máy Trusted và màu Đỏ `#EF4444` khi Not Trust.
  - Tên máy và phiên bản iOS hiển thị trắng sáng sắc nét `#F8FAFC`.

### 🎛️ Nâng Tông & Tách Biệt Thị Giác Cho Bảng Kho (Restore & Backup Panel)
- **Khắc phục hiện tượng Bảng Kho tiệp màu với các thẻ iPhone bên dưới**:
  - Nâng màu nền Bảng Kho lên `#16233B` cùng viền `#2E446B` và các ô lồng `#0B111D`.
  - Tab `KHÔI PHỤC (RESTORE PRO)`: Dùng màu Electric Blue `#2563EB` sang trọng.
  - Nút `BẮT ĐẦU RESTORE PRO`:
    - Khi chọn Kho A ➜ B: Màu Xanh Lục Emerald `#059669`.
    - Khi chọn Kho B ➜ A: Màu Xanh Electric Blue `#2563EB` (thay vì cyan `#0284C7`), tạo độ tương phản cao và không trùng với text của iPhone cards.

---

## [4.7.2 Auto-Activate Timing & Web App Default Edition] - 2026-09-05

### ⏳ Tăng Thời Gian Chờ Reboot Sau Restore (80s ➜ 100s)
- **Đảm bảo iPhone khởi động hoàn tất trước khi Batch Activate**:
  - Tăng thời gian đếm ngược `TOTAL_WAIT` từ 80 giây lên **100 giây** sau khi Restore xong.
  - Lý do thực tế: Các dòng máy iPhone khi Restore nạp dữ liệu lớn mất từ 60-90 giây để nạp xong SpringBoard và khởi động `lockdownd` daemon. Nếu kích hoạt quá sớm ở mốc 80s máy chưa sẵn sàng sẽ dễ báo lỗi hoặc timeout.
  - Thời gian 100 giây kết hợp với vòng đệm kiểm tra kết nối tối đa 45 giây mang lại tổng thời gian an toàn 145 giây, giúp tỷ lệ kích hoạt thành công đạt mức tối đa và iPhone hoạt động ổn định nhất.

### 🛡️ Lọc Bỏ Cảnh Báo Tunnel & Xử Lý Timeout SpringBoard Khi Đổi Ngôn Ngữ
- **Ẩn cảnh báo vô hại của go-ios**:
  - Lọc bỏ dòng thông báo `go-ios agent is not running...` và `failed to get tunnel info...` khi chạy `ios.exe lang`. Đây là cảnh báo cho daemon/tunnel chế độ thử nghiệm trên iOS 17+, không ảnh hưởng đến giao tiếp USB qua socket thông thường.
- **Xử lý mềm dẻo hiện tượng SpringBoard Reload Timeout (20s)**:
  - Khi đổi ngôn ngữ, iOS buộc phải reload SpringBoard, dẫn đến socket USB bị ngắt trong 1-2 giây và lệnh trả về timeout.
  - Phân biệt rõ ràng giữa timeout do SpringBoard reload và lỗi thực tế: hiển thị log thông tin màu xanh/trắng `⚡ Lệnh đổi ngôn ngữ đã gửi (SpringBoard đang cập nhật, timeout 20s là bình thường)` thay vì gắn cờ đỏ lỗi `is_err=True`.

### 🌐 Mặc Định Để Trống Ô Nhập Link Web App
- **Xóa URL mặc định `https://linkm.site/`**:
  - Thiết lập giá trị mặc định của `customWebclipLink` thành chuỗi rỗng `""` trong cả code `DEFAULT_SETTINGS` và `settings.json`.
  - Người dùng có toàn quyền nhập link web mong muốn hoặc để trống mà không cần phải xóa link gợi ý ban đầu.

---

## [4.7.1 Web App Link Fix & Portable Launcher Edition] - 2026-09-05

### 🌐 Sửa Lỗi Nhập Link Web App Tự Chọn (Custom WebClip URL Fix)
- **Khắc phục lỗi nhảy về link mặc định khi dán URL mới**:
  - Phát hiện nguyên nhân: Vòng lặp đồng bộ `_start_json_sync_loop` chạy mỗi 1 giây ngầm gọi `_apply_settings_to_ui()`, liên tục ghi đè biến `var_custom_webclip_link` về giá trị lưu trong `settings.json`.
  - Giải pháp: Thêm cờ kiểm tra khởi động `if not getattr(self, '_webclip_link_loaded', False):` đảm bảo URL tùy chỉnh chỉ nạp 1 lần duy nhất lúc mở app, người dùng có thể tự do xóa, gõ, hoặc dán link bất kỳ (`https://...`) mà không bao giờ bị ghi đè hay giật lùi về `https://linkm.site/`.
- **Bổ sung Menu Chuột Phải Cho Ô Nhập Liệu (Context Menu: Cut / Copy / Paste / Select All)**:
  - Tích hợp phương thức `_bind_context_menu()` cho các ô nhập liệu `Entry` (`ent_custom_link`, `ent_custom`), hỗ trợ nhấp chuột phải để Cắt, Sao chép, Dán (Paste) và Chọn tất cả cực kỳ tiện lợi trên Windows.

### 🚀 Sửa Lỗi Khởi Động TIKTOOL_PRO.pyw & Khả Năng Di Chuyển Máy (Portability)
- **Sửa lỗi không mở được khi nhấp đúp vào `TIKTOOL_PRO.pyw`**:
  - Nguyên nhân: Phương thức `exec()` cũ không truyền biến toàn cục `__file__`, làm dòng lệnh `BASE_DIR = os.path.dirname(os.path.abspath(__file__))` trong `BB_RB.py` gặp lỗi `NameError: name '__file__' is not defined` và tắt âm thầm khi chạy dưới `pythonw`.
  - Giải pháp: Chuyển sang sử dụng thư viện chuẩn `runpy.run_path(target, run_name="__main__")`, tự động thiết lập đầy đủ môi trường runtime, biến `__file__` và tham số hệ thống.
- **Tối ưu hóa file khởi động `CHAY_TIKTOOL.bat`**:
  - Tự động dò tìm `pythonw` trong PATH hệ thống hoặc các thư mục mặc định `C:\Python311\pythonw.exe`, fallback linh hoạt về `python` nếu chưa đăng ký file association.
- **Khẳng định tính độc lập & dễ dàng cài đặt sang máy tính khác (Zero-Pip Dependencies)**:
  - Ứng dụng hoạt động 100% bằng thư viện gốc của Python (Standard Library), không cần chạy bất kỳ lệnh `pip install` nào.
  - Kiểm tra bản quyền (`_require_license`) luôn trả về `True` (không khóa cứng theo phần cứng máy tính).
  - Để chạy trên máy khác: Chỉ cần cài Python 64-bit (tích chọn *Add python.exe to PATH*) + Cài iTunes/3uTools (lấy Apple Mobile Device Support driver) và copy nguyên thư mục app sang là dùng được ngay.

---

## [4.7.0 Layout Refinement & Device Display Edition] - 2026-09-05

### 🖥️ Hoàn Thiện Bố Cục Trên - Dưới & Lưới Co Giãn Linh Hoạt (Responsive Grid)
- **Duy trì bố cục Trên - Dưới nguyên bản (Full-width)**:
  - Khung Thiết bị kết nối đặt ở nửa trên trải dài toàn bộ chiều rộng app.
  - Khung Nhật ký hệ thống (Terminal OLED box) đặt ở nửa dưới trải dài toàn bộ chiều rộng app.
  - Thanh trạng thái (`Trust: X • Tổng: Y • Not Trust: Z • Restored: W`) đặt sát đáy ứng dụng.
- **Mặc định hiển thị đúng 3 thiết bị / 1 hàng & phóng to 5 thiết bị / 1 hàng**:
  - Tinh chỉnh hàm `_calculate_columns`:
    - Ở kích thước mặc định (~1300px): Hiển thị chuẩn **3 thiết bị trên 1 hàng** (rộng rãi, thông số ECID/Model rõ ràng).
    - Khi bấm phóng to toàn màn hình (Full HD 1920px): Tự động mở rộng thành **5 thiết bị trên 1 hàng**.
    - Khi thu nhỏ về kích thước cũ: Tự động co về 3 cột mượt mà.
  - **Khắc phục lỗi Tkinter uniform weight cleanup**: Sử dụng `uniform=""` thay cho `uniform=None` để xóa hoàn toàn nhóm ràng buộc cột cũ, loại bỏ triệt để hiện tượng thẻ bị bóp dẹt khi un-maximize.

### 🎨 Thẻ Thiết Bị Viền Đen & Chuẩn Hóa Tiêu Đề
- **Viền thẻ thiết bị màu đen (`#000000`)**:
  - Chuyển toàn bộ viền thẻ thiết bị sang màu đen thanh lịch, tương phản cao và rõ ràng từng ô thiết bị (vẫn giữ viền đỏ cảnh báo nếu máy chưa bấm Tin Cậy).
- **Tối ưu vị trí và kiểu dáng tiêu đề**:
  - Tiêu đề **`NHẬT KÝ HỆ THỐNG`**: Căn sát lề TRÁI của thanh ngăn cách console log.
  - Thông tin **`Số thiết bị đang kết nối: X`**: Đặt ở lề PHẢI của thanh này dưới dạng text thuần font đậm (`Segoe UI 10 bold`, màu xanh rêu sẫm `#0A2B17`), loại bỏ hoàn toàn khung viền button/pill theo đúng ý người dùng.
  - **Thanh trên tinh gọn**: Xóa bỏ ô đếm thiết bị thừa ở thanh trên, đưa cụm `Tổng: X (Hôm nay) ↺` sang lề trái và giữ các thẻ `Tổng kho / Đã chuyển / Còn lại` ở lề phải, tạo sự cân đối và thoáng đãng.
  - **Liên kết cập nhật thời gian thực**: Kết nối `self.lbl_log_dev_info` trực tiếp vào hàm `_sync_cards()`, đảm bảo số lượng thiết bị luôn cập nhật tức thì 100% khi cắm hoặc rút máy.

---

## [4.6.0 Batch Activate & Audio-Visual Notification Edition] - 2026-09-04

### 🔔 Thông Báo Hoàn Tất Restore Đợt & Rút Máy (Batch Restore Notification)
- **Thông báo gom cả đợt khi tắt Auto Activate**:
  - Không thông báo lẻ tẻ từng máy gây phiền phức; chỉ thông báo đúng **1 lần duy nhất** khi toàn bộ máy trong đợt restore hoàn thành (`len(active_restores) == 0`).
  - Banner chữ nổi bật màu vàng cam (`alert` tag) trong ô Terminal Log: `🔔 ĐÃ RESTORE XONG X MÁY – RÚT TẤT CẢ RA & CẮM ĐỢT MỚI!`.
- **Âm thanh tích hợp sẵn trong App (`notify.wav`)**:
  - Tích hợp sẵn file âm thanh êm ái `notify.wav` ngay trong thư mục app.
  - Sử dụng cờ `SND_FILENAME` phát trực tiếp từ file, hoàn toàn không bị ảnh hưởng kể cả khi Windows đang cài đặt chế độ âm thanh `No Sounds`.
  - Người dùng có thể tự thay đổi âm thanh thông báo tùy thích bằng cách thay file `notify.wav`.
- **Nhấp nháy Taskbar Windows (`FlashWindow`)**:
  - Tích hợp gọi Windows User32 `FlashWindow` làm nhấp nháy icon TikTool màu vàng cam ở thanh Taskbar.
  - Giúp nhận biết máy đã xong ngay cả khi người dùng **tắt loa / mute âm lượng máy tính hoàn toàn** hoặc đang dùng ứng dụng khác.

### ⚡ Khắc Phục Treo 80% Batch Activate (Reliability Fix)
- **Sửa lỗi đứng tiến trình 80% khi đổi ngôn ngữ**:
  - Rút ngắn timeout lệnh `ios.exe lang` từ 120s xuống 20s và xử lý ngoại lệ mềm dẻo khi SpringBoard reload.
  - Bổ sung helper thread-safe `_update_card_progress` và `_update_card_step` bảo vệ UI khi thiết bị vừa khởi động lại.

### 🎨 Tối Ưu Nút Bấm Chuyển Kho & Tiện Ích Khởi Động
- **Phân biệt màu sắc nút bấm theo chiều chuyển kho**:
  - Chiều Kho A ➜ B: Màu Xanh Emerald (`#059669`) nổi bật.
  - Chiều Kho B ➜ A: Màu Xanh Đại Dương Ocean Blue (`#0284C7`) rõ ràng, tránh nhầm lẫn hướng thao tác.
- **Tiện ích mở app bằng 1 cú nhấp đúp chuột**:
  - Bổ sung `CHAY_TIKTOOL.bat` và file chạy ngầm không hiện console `TIKTOOL_PRO.pyw`.

---

## [4.5.0 Modern Light Dashboard & Clean Staging Edition] - 2026-09-04

### 🎨 Tối ưu Giao diện & Trải Nghiệm (UI/UX Compacting)
- **Chuyển đổi giao diện sang Modern Light Dashboard**:
  - Thiết kế bảng màu hiện đại dịu mắt với tông Slate-100 (`#F8FAFC`), viền Slate-200 (`#E2E8F0`), điểm nhấn Soft Indigo (`#4F46E5`, `#6366F1`) và xanh Emerald (`#10B981`).
  - Thu gọn toàn bộ cụm điều khiển phía trên (Top Card): Logo, Đổi ngôn ngữ, Batch Activate, Tạo Web App thành các hàng ngắn gọn, siêu tiết kiệm diện tích.
  - Tinh gọn thanh trạng thái đáy: Thay thế các nút hộp màu thô cứng (`Trust`, `Tổng`, `Not Trust`, `Restored`) bằng chuỗi text thanh mảnh kèm dấu phân cách ` | ` inline, giảm triệt để chiều cao và diện tích đáy.
  - Tối giản thẻ thiết bị (`DeviceCard`): Xóa bỏ 2 nút đơn lẻ `Lang` và `Active` trên từng card để layout gọn gàng, thoáng mắt, ưu tiên điều khiển hàng loạt từ thanh công cụ.

### 📊 Thống Kê Số Lượng Restore Trong Ngày (Daily Restore Counter)
- **Bộ đếm Restore trong ngày (`Hôm nay: X`)**:
  - Tích hợp nhãn thống kê số máy đã restore thành công trong ngày ngay trên thanh tiêu đề thiết bị (`dev_title_bar`) với phong cách Soft Indigo thanh lịch.
  - Lưu trữ bền vững trong `settings.json` (`dailyRestoreDate`, `dailyRestoreCount`), không bị mất khi tắt app.
  - Cơ chế tự động nhận diện ngày mới và reset bộ đếm về 0 khi sang ngày tiếp theo.

### 🛡️ Chuẩn Hóa Restore & Tự Động Dọn Dẹp Staging (.tiktool_work)
- **Kiểm tra chuẩn hóa Restore Logic**:
  - Khẳng định tính chuẩn xác của lệnh `idevicebackup2 -u {udid} -s {src_name} restore {base_dir} --settings --remove`.
  - Quy trình staging bất biến an toàn: Sao chép đọc-chỉ bản backup gốc, patch UDID trong staging `Info.plist`, kiểm tra fingerprint toàn vẹn và chuyển kho sau khi hoàn tất.
- **Tự động xóa thư mục cha `.tiktool_work`**:
  - Cải tiến hàm `cleanup_owned_job` trong `tiktool_core.py` tự động xóa luôn thư mục cha `.tiktool_work` nếu rỗng sau khi dọn dẹp job restore, không để lại bất kỳ thư mục rác nào trong kho A hoặc kho B của người dùng.
  - Đã quét và dọn sạch thư mục `.tiktool_work` tồn dư trong kho dữ liệu.

---

## [4.4.0 Stability & Immutable Backup Edition] - 2026-09-04

### An toàn dữ liệu
- Restore luôn chạy từ một bản sao staging; không sửa, thêm hoặc xóa file bên trong backup nguồn.
- Chỉ chuyển nguyên thư mục backup sau khi restore thành công và fingerprint toàn bộ cây file vẫn khớp.
- Backup mới chạy trong job riêng, nên lỗi giữa chừng không thể xóa hoặc ghi đè backup cũ trùng UDID.
- Validation yêu cầu `Status.plist` hợp lệ ở trạng thái `Finished`; không tự tổng hợp metadata thiếu.

### Ổn định vận hành
- Giới hạn đồng thời lấy từ `apps_config.json`, mặc định 4 và chặn thao tác trùng trên cùng UDID.
- Mọi lệnh ngoài có timeout, được theo dõi và có thể dừng khi đóng ứng dụng.
- Worker cập nhật giao diện qua queue; polling metadata chạy nền, coalesce kết quả và giữ card khi máy reboot.
- Batch Activate chỉ báo thành công khi Activate, Skip Setup và bước Language tùy chọn đều thành công.
- Sửa WebClip khi không có thiết bị, giữ HTTPS, kiểm tra license theo máy và ghi log bền vững có che khóa.

### Kiểm thử
- Bổ sung 24 regression test cho tính bất biến backup, chuyển kho, timeout tiến trình, registry, reboot, cấu hình, license, pipeline và WebClip.

---

## [4.3.0 Web App & Soft Mint Edition] - 2026-09-04

### 🚀 Tính Năng Mới (Added)
- **Tạo Web App / Shortcut Link Tắt Ra Màn Hình iPhone (`create_custom_webclip_all`)**:
  - Tự động sinh Apple Configuration Profile (`.mobileconfig`) với Payload Type `com.apple.webClip.managed`.
  - Tự động nạp profile qua lệnh `ios.exe profile add <path> --udid=<udid> --nojson` nạp trực tiếp qua cổng USB.
  - Sau khi nạp, trên iPhone bấm Install để icon link tắt hiển thị ngay ngoài màn hình chính, truy cập tức thì.
- **Hàng 3 Điều Khiển Web App Trong Top Card**:
  - **Nhập link web**: Ô nhập link trực quan, mặc định sẵn `https://linkm.site/`, đồng bộ lưu trong `settings.json`.
  - **Nút [🚀 Tạo Web App]**: Đẩy link tắt tới toàn bộ thiết bị đang kết nối cùng lúc.
  - **Nút [📱 TikTok - AppStore]**: Phím tắt tạo shortcut mở cài TikTok trên AppStore.
  - **Nút [⚡ TikTok Lite - AppStore]**: Phím tắt tạo shortcut mở cài TikTok Lite trên AppStore.
- **Bộ Icon Tích Hợp Sẵn & Icon Toàn Năng Siêu Đẹp (`webapp.png`)**:
  - Tích hợp icon `webapp.png` (3D Glassmorphic Holographic Globe & Link) làm icon toàn năng mặc định cho mọi link web bất kỳ (ví dụ `https://linkm.site/`), không còn bị icon Safari xám nhạt ngoài màn hình iPhone.
  - Hỗ trợ các icon chuyên biệt: `tiktok.png`, `tiktok_lite.png`, `fun.png`, `2FA.png`.
- **Xử Lý Nền Đa Luồng An Toàn**:
  - Toàn bộ quá trình đẩy Web App chạy trên `threading.Thread`, cập nhật tiến trình trên thẻ máy và hiển thị hộp thông báo kết quả bằng `self.after(0, ...)`, chống đơ giật UI.

### 🎨 Cải Tiến Giao Diện & An Toàn Dữ Liệu (Changed & Safety)
- **Xóa Bỏ Checkbox Can Thiệp Backup Nguy Hiểm**:
  - Xóa bỏ hoàn toàn ô `Can thiệp ngôn ngữ vào file Backup trước khi Restore` khỏi UI để giao diện gọn gàng và bảo vệ file backup gốc nguyên vẹn 100%, chỉ giữ lại tùy chọn chuẩn an toàn `⚡ Tự Activate sau Restore`.
- **Loại Bỏ Màu Cam Đỏ Nguy Hiểm**:
  - Thay thế màu cam đỏ (#EA580C, #D97706) khi chọn chiều `Kho B ➜ Kho A` và trên thẻ `Còn lại` bằng màu xanh ngọc Emerald (`#059669`) và xanh biển Sky Blue (`#0284C7`), mang lại cảm giác dịu nhẹ, chuyên nghiệp và an toàn.

---

## [4.2.0 Soft Mint & Gradient Edition] - 2026-09-04

### 🚀 Tính Năng Mới & An Toàn (Added & Safety)
- **Thanh Tiến Trình Gradient (`GradientProgressBar`)**:
  - Thiết kế widget Canvas tùy biến hiển thị dải màu chuyển tiếp hiện đại từ Cyan (`#06B6D4`) sang Electric Blue (`#2563EB`) với rãnh nền xám mint (`#D5E8DD`), trải dài full 100% chiều ngang card.
- **Dời Text Trạng Thái & Số % Lên Phía Trên**:
  - Tách riêng một dòng thông tin trạng thái (`status_row`) đặt ngay trên thanh tiến trình: bên trái hiển thị toàn bộ nội dung bước (`lbl_step`), bên phải hiển thị số phần trăm đậm (`lbl_pct`).
  - Khắc phục triệt để lỗi text bị nhồi vào ô 4 ký tự biến thành `: 45%`.
- **Cơ Chế Cảnh Báo An Toàn Khi Tắt App (`WM_DELETE_WINDOW`)**:
  - Tự động theo dõi các thiết bị đang Restore, Backup hoặc Activate.
  - Khi người dùng bấm nút `[X]`, nếu còn thiết bị đang chạy, hệ thống sẽ chặn lại và bật hộp thoại cảnh báo nguy cơ treo táo / hỏng file backup, hỏi xác nhận trước khi cho phép thoát.
- **Tự Động Activate Sau Restore**:
  - Tối ưu thời gian đếm ngược còn 80 giây cho iPhone reboot xong rồi tự động chạy Batch Activate 3 giai đoạn.

### 🎨 Cải Tiến Giao Diện & Thương Hiệu (Changed & UI/UX)
- **Đổi Tên Thương Hiệu & Logo Sang `TikTok Pro`**:
  - Đổi logo và tiêu đề cửa sổ sang `TikTok Pro` (`TIKTOK PRO - FULL RESTORE & LANGUAGE ENGINE`).
  - Gỡ bỏ dòng text phụ dài `Developer by Tumaemo • Full iPhone Tool Pro Engine Synchronized`.
  - Đẩy cụm Cấu hình ngôn ngữ vào sát ngay bên phải Logo TikTok Pro.
- **Giao Diện Soft Mint Dashboard**:
  - Áp dụng bảng màu xanh bạc hà dịu mát (`#EAF4EE`, `#F0FAF4`, `#E4F1EA`, `#0F2318`) bảo vệ thị giác khi làm việc liên tục.

### 🐛 Sửa Lỗi (Fixed)
- Sửa lỗi không lưu trạng thái kho đang chọn (Kho A/B) khi khởi động lại app bằng cách nạp cấu hình đồng bộ trước khi timer UI kích hoạt.

---

## [4.0.0 Pro Dark Edition] - 2026-09-04

### 🚀 Tính Năng Mới (Added)
- **Cụm Thống Kê Chuyển Kho Thời Gian Thực**:
  - Thẻ `TỔNG KHO 📁`: Tổng số lượng bản backup trong kho đang thao tác.
  - Thẻ `ĐÃ CHUYỂN 📁`: Số lượng thiết bị iPhone đã restore và di chuyển qua kho đích thành công.
  - Thẻ `CÒN LẠI`: Số lượng bản backup còn lại thực tế trong thư mục kho nguồn.
  - Tích hợp nút `↺` để reset nhanh bộ đếm đã chuyển về 0 khi bắt đầu ca mới.
- **Tính Năng Chọn Kho Nguồn & Chuyển Kho Hai Chiều**:
  - Hỗ trợ đảo chiều linh hoạt giữa `Kho A ➜ B` và `Kho B ➜ A`.
  - Tự động hiển thị và đồng bộ hóa số lượng backup có sẵn trong từng kho.
  - Tự động cập nhật nhãn `MỤC NHẬP` (kho nguồn) và `MỤC XUẤT` (kho đích) theo màu sắc neon trực quan.
- **Tính Năng Batch Activate 3 Giai Đoạn**:
  - Tích hợp đầy đủ quy trình: Kích hoạt Apple Server (`ideviceactivation`) ➜ Bỏ qua Setup Assistant (`ios.exe prepare --skip-all`) ➜ Cài đặt ngôn ngữ/locale (`ios.exe lang`).
  - Hỗ trợ popup trực quan chọn ngôn ngữ/locale có sẵn hoặc tự nhập tùy chỉnh (`open_lang_popup`).
- **Bộ Nhớ Dự Án Dài Hạn (`.brain/`)**:
  - Khởi tạo `.brain/brain.json` lưu trữ kiến thức tĩnh, kiến trúc, quy ước và bài học kinh nghiệm.
  - Khởi tạo `.brain/session.json` lưu trữ trạng thái phiên làm việc và lịch sử quyết định kỹ thuật.
  - Tạo tài liệu kiến trúc hệ thống chi tiết tại `docs/architecture/system_overview.md`.

### 🎨 Cải Tiến Giao Diện & Trải Nghiệm (Changed & UI/UX)
- **Thiết Kế Lại Toàn Diện Theo `ui-ux-pro-max-skill` (High-Contrast Pro Dark)**:
  - Thay thế toàn bộ nền trắng chói bằng bảng màu tối kỹ thuật cao cấp: Deep Midnight Slate (`#0B0F19`), Elevated Navy Slate (`#151E2E`), Dark Inset Well (`#0D1524`), và viền Crisp Slate (`#2D3B54`).
  - Chữ chính đạt độ tương phản 100% Trắng sáng (`#F8FAFC`) dễ đọc, không gây mỏi mắt.
- **Ưu Tiên Bộ Đếm Kho & Thu Gọn Số Thiết Bị**:
  - Chuyển số thiết bị kết nối thành một Pill Badge nhỏ gọn `[ X máy ]` nằm cạnh tiêu đề `THIẾT BỊ KẾT NỐI`, loại bỏ thẻ card to chiếm diện tích.
  - Mở rộng kích thước và độ nổi bật cho 3 thẻ bộ đếm kho (`TỔNG KHO`, `ĐÃ CHUYỂN`, `CÒN LẠI`).
- **Tối Ưu Thẻ Thiết Bị (DeviceCard) Siêu Nhỏ Gọn**:
  - Giảm chiều cao thẻ từ 125px xuống ~80px (tiết kiệm ~40% diện tích dọc).
  - Loại bỏ các dòng trống không cần thiết (`IMEI: —  SN: —`), gộp `Model` và `ECID` vào 1 dòng.
  - Đưa nút `[🌐 Lang]` và `[⚡ Active]` lên góc phải hàng tiêu đề từng thẻ.
  - Bỏ ép cứng `height=125` trong hàm bố cục lưới `_relayout_cards_3x4`.
- **Sửa Lỗi Nút Bấm Restore**:
  - Rút gọn nhãn nút bấm thành `⚡ BẮT ĐẦU RESTORE PRO (A ➜ B • {count} iPhone)` để không bao giờ bị cắt chữ hay tràn viền trên mọi kích thước màn hình.

### 🐛 Sửa Lỗi & Tối Ưu Hệ Thống (Fixed & Optimized)
- Sửa lỗi `TclError: unknown font style 'semibold'` trên môi trường Windows Tkinter bằng cách chuẩn hóa font tuple sang weight `bold`.
- Khắc phục lỗi mã hóa `cp1252` trên Windows console trong các script kiểm thử tự động bằng cách cấu hình `sys.stdout.reconfigure(encoding='utf-8')`.
- Giữ nguyên cơ chế `RESTORE_LOCK_CACHE` 35 giây ngăn ngừa báo sai trạng thái `Not Trust` khi iPhone tự reboot sau khi restore.
