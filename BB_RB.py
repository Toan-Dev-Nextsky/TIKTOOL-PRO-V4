import os
import sys
import re
import time
import math
import shutil
import json
import plistlib
import threading
import uuid
import tempfile
import queue
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog
from tiktool_core import (
    APP_VERSION,
    LIBIMOBILE_VERSION,
    HourlyRestoreStats,
    OperationRegistry,
    ProcessRunner,
    RebootTracker,
    RestoreBatchGate,
    cleanup_owned_job,
    create_backup_job,
    format_hourly_restore_history,
    hour_window,
    load_concurrency,
    move_restored_backup,
    prepare_restore_in_place,
    rollback_restore_info,
    normalize_url as core_normalize_url,
    redact_log,
    repair_ipas_path,
    restore_star_rating,
    validate_backup,
)

# Bound the on-screen history; the complete diagnostic log remains on disk.
UI_LOG_MAX_LINES = 2000
UI_LOG_MAX_CHARS = 250000
UI_LOG_ENTRY_MAX_CHARS = 8000
UI_QUEUE_SLICE_SECONDS = 0.008
POLL_IOS_RETRY_INTERVAL = 3.0

# ================== BẢNG MÀU DARK THEME PRO – SOFT CHARCOAL SLATE THEME ==================
COLOR_BG_DARK = "#1A1D23"           # Nền chính app (appDark-950: warm soft slate-charcoal)
COLOR_HEADER_BG = "#22262E"         # Nền Header / Toolbar (appDark-900: section container)
COLOR_PANEL_BG = "#22262E"          # Nền Panel Cấu hình / Thẻ (appDark-900)
COLOR_CARD_BG = "#22262E"           # Nền Device Card (appDark-900)
COLOR_SUB_BG = "#262A33"            # Nền khối con / Sub-panel / Track (appDark-850)
COLOR_INNER_DARK = "#262A33"        # Nền Input / Box con lõi sâu (appDark-850)
COLOR_CONSOLE_BG = "#1E2229"        # Nền cửa sổ nhật ký hệ thống (Console Window)
COLOR_BTN_ELEVATED = "#2C313C"      # Nền nút elevated / icon button (appDark-800)

# BẢNG KHO SURFACE TOKENS (Nổi bật nhẹ nhàng trên nền app)
COLOR_KHO_BG = "#262A33"            # Nền Bảng Kho nâng cao (appDark-850)
COLOR_KHO_BORDER = "#3A414F"        # Viền Bảng Kho rõ nét (appDark-700)
COLOR_KHO_INNER = "#22262E"         # Lõi input / radio bar bên trong Bảng Kho (appDark-900)

COLOR_WHITE_BORDER = "#3A414F"      # Viền thẻ thiết bị & container (appDark-700)
COLOR_BORDER_MD = "#2C313C"         # Viền thứ cấp / ngăn cách (appDark-800)
COLOR_BORDER_LIGHT = "#3A414F"      # Viền nổi bật nhẹ (appDark-700)

COLOR_DISABLED = "#2C313C"          # Nền Tab / Button không chọn (appDark-800)
COLOR_TEXT_WHITE = "#F8FAFC"        # Chữ sáng chính (Slate-50)
COLOR_TEXT_MAIN = "#E2E8F0"         # Chữ nội dung (Slate-200)
COLOR_TEXT_MUTED = "#94A3B8"        # Chữ phụ / nhãn (Slate-400)
COLOR_TEXT_DIM = "#64748B"          # Chữ mờ / hint (Slate-500)

# ACCENT COLORS
COLOR_CYAN_ACCENT = "#38BDF8"       # Tech Cyan sáng (techCyan-400)
COLOR_CYAN_MAIN = "#0284C7"         # Tech Cyan chính (techCyan-500 / sky-600)
COLOR_CYAN_DARK = "#0369A1"         # Tech Cyan đậm (techCyan-600)
COLOR_EMERALD_ACCENT = "#34D399"    # Emerald sáng (techEmerald-400)
COLOR_EMERALD_MAIN = "#059669"      # Emerald chính (techEmerald-600)
COLOR_EMERALD_BG = "#064E3B"        # Nền Emerald tối (badges)
COLOR_BLUE_MAIN = "#2563EB"         # Blue chính (brand button, restore B->A)
COLOR_RED_ERR = "#EF4444"           # Red cảnh báo / Not trust
COLOR_IOS_27_ACCENT = "#FBBF24"     # Vàng cam nổi bật phân biệt iOS 27+ với iOS 26


def _ios_version_color(ios_str):
    """Phân biệt màu chữ phiên bản iOS trên thẻ thiết bị: iOS 27+ vàng cam, thấp hơn trắng sáng."""
    try:
        if parse_ios_ver(str(ios_str or ""))[0] >= 27:
            return COLOR_IOS_27_ACCENT
    except Exception:
        pass
    return COLOR_TEXT_WHITE


STORAGE_WARN_USED_GB = 36.0
STORAGE_WARN_FREE_GB = 15.0


def _is_heavy_storage(storage):
    """True nếu dung lượng thực trên thiết bị vượt ngưỡng cảnh báo đỏ."""
    if not isinstance(storage, dict):
        return False
    try:
        total_gb = float(storage.get("total_gb", 0) or 0)
        used_gb = float(storage.get("used_gb", 0) or 0)
        free_gb = float(storage.get("free_gb", 0) or 0)
    except (TypeError, ValueError):
        return False
    if total_gb <= 0:
        return False
    return used_gb >= STORAGE_WARN_USED_GB or (free_gb > 0 and free_gb < STORAGE_WARN_FREE_GB)


def _format_storage_badge(storage):
    """Trả về (text, fg, bg, border) cho nhãn dung lượng trên thẻ thiết bị."""
    if not isinstance(storage, dict):
        return "", COLOR_TEXT_MUTED, COLOR_CARD_BG, COLOR_CARD_BG
    try:
        total_gb = int(round(float(storage.get("total_gb", 0) or 0)))
        used_gb = float(storage.get("used_gb", 0) or 0)
    except (TypeError, ValueError):
        return "", COLOR_TEXT_MUTED, COLOR_CARD_BG, COLOR_CARD_BG
    if total_gb <= 0:
        return "", COLOR_TEXT_MUTED, COLOR_CARD_BG, COLOR_CARD_BG
    used_int = max(0, min(total_gb, int(round(used_gb))))
    text = f"{used_int}/{total_gb}GB"
    if _is_heavy_storage(storage):
        return text, "#FCA5A5", "#450A0A", "#EF4444"
    return text, "#94A3B8", COLOR_SUB_BG, COLOR_BORDER_LIGHT

# ================== HỆ THỐNG ICON SEGOE MDL2 ASSETS (CHÍNH THỨC CỦA WINDOWS) ==================
FONT_MDL2 = "Segoe MDL2 Assets"

class Icons:
    PHONE = "\uE8EA"          # CellPhone
    WARNING = "\uE7BA"        # Warning
    GLOBE = "\uE774"          # Globe
    GEAR = "\uE713"           # Setting
    LIGHTNING = "\uE945"      # ActionCenter / Flashlight
    FOLDER = "\uED25"         # FolderOpen
    SAVE = "\uE74E"           # Save
    REFRESH = "\uE72C"        # Refresh
    ROCKET = "\uEB9D"         # FastForward / Rocket
    CLIPBOARD = "\uE8C8"      # Paste / Clipboard
    LIGHTBULB = "\uEA80"      # Lightbulb
    PACKAGE = "\uE7B8"        # Package
    CHECK = "\uE73E"          # CheckMark
    CANCEL = "\uE711"         # ChromeClose
    KEY = "\uE8D7"            # Permissions / Key
    DEV = "\uE7BE"            # DeveloperTools / Diagnostic
    ARROW_RIGHT = "\uE72A"    # Forward / ArrowRight
    TRASH = "\uE74D"          # Delete
    POWER = "\uE7E8"          # PowerButton
    ERASE = "\uE74C"          # Erase / Remove
    SHIELD = "\uEA18"         # DefenderApp / Shield

# BUNDLE IDS TIKTOK & PATHS
BIDS_TIKTOK = ["com.ss.iphone.ugc.tiktok", "com.zhiliaoapp.musically", "com.ss.iphone.ugc.Aweme"]
BIDS_TIKTOK_LITE = ["com.ss.iphone.ugc.tiktok.lite", "com.zhiliaoapp.musicallylite"]
BIDS_TIKTOK_PRO = ["com.ss.iphone.ugc.tiktok.pro"]
REQ_BACKUP_FILES = ["Manifest.db", "Info.plist", "Manifest.plist"]

# CHẶN CẬP NHẬT iOS (NO OTA UPDATE)
# Profile tvOS 26 Beta Software Profile đã ký bởi Apple — chặn OTA update bằng cách
# redirect kênh cập nhật sang catalog tvOS (iPhone không bao giờ thấy update iOS).
NOOTA_PROFILE_FILENAME = "NOOTA_tvOS26_signed.mobileconfig"
NOOTA_PROFILE_IDENTIFIER = "com.apple.tvos.developersoftware"

# Mật khẩu xác nhận bắt buộc trước khi Xoá Tất Cả Nội Dung & Cài Đặt (Reset dòng 2)
# hàng loạt, chống bấm nhầm gây mất dữ liệu không thể hoàn tác trên thiết bị.
ERASE_CONFIRM_PASSWORD = "k"

# PRESETS NGÔN NGỮ PHỔ BIẾN
LANG_PRESETS = [
    ("Tiếng Nhật (Japan)", "ja_JP|ja"),
    ("Tiếng Việt (Vietnam)", "vi_VN|vi"),
    ("Tiếng Anh (US)", "en_US|en"),
    ("Tiếng Trung (Giản thể)", "zh_CN|zh"),
    ("Tiếng Trung (Phồn thể)", "zh_TW|zh"),
    ("Tiếng Hàn (Korea)", "ko_KR|ko"),
    ("Tiếng Pháp (France)", "fr_FR|fr"),
    ("Tiếng Đức (Germany)", "de_DE|de")
]

# ================== CẤU HÌNH HỆ THỐNG ==================
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if getattr(sys, "frozen", False):
    BASE_DIR = os.path.dirname(sys.executable)

os.environ["PATH"] = BASE_DIR + os.pathsep + os.environ.get("PATH", "")

SETTINGS_FP = os.path.join(BASE_DIR, "settings.json")
APPS_CONFIG_FP = os.path.join(BASE_DIR, "apps_config.json")
LICENSE_FP = os.path.join(BASE_DIR, "license.json")
LOGS_DIR = os.path.join(BASE_DIR, "logs")
IPAS_DIR = os.path.join(BASE_DIR, "ipas")
os.makedirs(LOGS_DIR, exist_ok=True)
os.makedirs(IPAS_DIR, exist_ok=True)

MAX_CONCURRENCY = load_concurrency(APPS_CONFIG_FP, default=20)
SEMAPHORE = threading.Semaphore(MAX_CONCURRENCY)
ACTIVATE_SEMAPHORE = threading.Semaphore(32)  # Kích hoạt song song toàn bộ thiết bị cùng lúc (tối đa 32 máy)
LANG_SEMAPHORE = threading.Semaphore(32)      # Đổi ngôn ngữ song song toàn bộ thiết bị cùng lúc (tối đa 32 máy)
# Developer Mode arm/reboot/confirm giữ lockdownd rất lâu; phải chặn trần số máy
# chạy cùng lúc thay vì spawn thread không giới hạn như trước.
DEVMODE_SEMAPHORE = threading.Semaphore(MAX_CONCURRENCY)
NOOTA_SEMAPHORE = threading.Semaphore(32)  # Chặn/gỡ chặn update iOS song song (nhẹ, không reboot)
CRASHLOG_SEMAPHORE = threading.Semaphore(8)  # Xóa crash log song song, giới hạn để tránh nghẽn AFC/USB
# Nguồn/Reset/Erase đều gây mất kết nối USB tạm thời; giới hạn song song để polling
# không bị quá tải và tránh xung đột với Backup/Restore đang chạy.
POWER_SEMAPHORE = threading.Semaphore(MAX_CONCURRENCY)

# Auto Activate chạy sau khi cả đợt restore đã hoàn tất. 16 máy vẫn chạy song song,
# nhưng chỉ sau khi mỗi máy xuất hiện ổn định trên USB.
AUTO_ACTIVATE_SETTLE_SECONDS = 100
AUTO_ACTIVATE_READY_CHECKS = 30
AUTO_ACTIVATE_READY_INTERVAL_SECONDS = 3
AUTO_ACTIVATE_STABLE_SAMPLES = 3
AUTO_ACTIVATE_LOCKDOWN_TIMEOUT = 30
POST_RESTORE_IOS27_REBOOT_POLL_INTERVAL = 2.0
POST_RESTORE_IOS27_REBOOT_MAX_CHECKS = 75
POST_RESTORE_IOS27_STRAGGLER_GRACE_SECONDS = 35.0
POST_RESTORE_IOS27_REBOOTING_GRACE_SECONDS = 75.0
# Sau Restore + Reboot, dịch vụ MCInstall/profiled trên iOS có thể cần ~170-185s mới sẵn sàng.
# Dùng timeout ngắn (12s) ở các lần thử đầu để bắt nhịp ngay khi iOS mở khóa thay vì treo kịch 30s x 2,
# vẫn giữ tổng ngân sách chờ ~93s (tương đương 30s x 3) với lần cuối 25s cho USB tải nặng.
PROFILE_PUSH_RETRY_TIMEOUTS = (12, 12, 12, 12, 15, 25)
CONFIRM_GRID_COLUMNS = 3


def _profile_push_timeouts(max_retries=None):
    """Trả về tuple timeout (giây) cho từng lần thử đẩy profile qua ios.exe."""
    if max_retries is None:
        return PROFILE_PUSH_RETRY_TIMEOUTS
    attempts = max(1, int(max_retries) + 1)
    if attempts == 1:
        return (PROFILE_PUSH_RETRY_TIMEOUTS[-1],)
    if attempts <= len(PROFILE_PUSH_RETRY_TIMEOUTS):
        return PROFILE_PUSH_RETRY_TIMEOUTS[: attempts - 1] + (PROFILE_PUSH_RETRY_TIMEOUTS[-1],)
    extra = attempts - len(PROFILE_PUSH_RETRY_TIMEOUTS)
    return PROFILE_PUSH_RETRY_TIMEOUTS + (PROFILE_PUSH_RETRY_TIMEOUTS[-1],) * extra
PAIR_LOCK = threading.Lock()
PROCESS_RUNNER = ProcessRunner()

# CACHE HỆ THỐNG
TRUSTED_CACHE = set()

DEFAULT_SETTINGS = {
    "storeA": os.path.join(BASE_DIR, "backups_A"),
    "storeB": os.path.join(BASE_DIR, "backups_B"),
    "generalBackupDir": os.path.join(BASE_DIR, "backups"),
    "ipasDir": IPAS_DIR,
    "removeTikTok": False,
    "removeTikTokLite": True,
    "removeTikTokPro": False,
    "deepFlags": True,
    "langLocale": "ja_JP|ja",            # Mặc định là tiếng Nhật
    "setLangAfterActive": True,           # Đặt ngôn ngữ tự động sau khi Batch Activate
    "autoActivateAfterRestore": True,      # Tự động Activate ngay sau khi Restore xong
    "autoWebclipAfterRestore": False,      # Tự tạo Web App rồi Activate sau khi Restore xong
    "autoBlockUpdateAfterRestore": False,  # Tự gửi Chặn Update iOS rồi Activate sau khi Restore xong
    "autoRebootIos27": False,              # Tự khởi động lại máy iOS 27+ sau Restore (chỉ khi tắt Auto Activate)
    "active": "A",                        # Kho nguồn mặc định: "A" (A->B) hoặc "B" (B->A)
    "customWebclipLink": "",                      # Để trống, người dùng tự nhập link
    "customWebclipLink2": "",
    "dailyRestoreDate": "",
    "dailyRestoreCount": 0,
    "hourlyRestoreDate": "",
    "hourlyRestoreCounts": {},
    "restoreDoneCount": 0,
    "showBackupIpaTabs": True,             # Ẩn/hiện 2 tab Sao Lưu & Cài IPA (gọn giao diện khi chỉ dùng Restore)
}

def _ts(): return datetime.now().strftime("%H:%M:%S")


def performance_card_theme():
    """Visual tokens extracted from the approved Hiệu suất widget design."""
    return {
        "surface": "#0F172A",
        "cyan": "#38BDF8",
        "amber": "#FACC15",
        "time_badge": "#083344",
        "divider": "#1E293B",
        "muted": "#94A3B8",
    }


def performance_star_glow_profile(stars, tick=0):
    """Return the animated visual treatment for the hourly performance stars."""
    stars = max(0, min(5, int(stars)))
    pulse = tick % 2
    if stars >= 5:
        return {
            "mode": "sparkle",
            "star_color": "#FFF7C2" if pulse else "#FDE68A",
            "halo_color": performance_card_theme()["surface"],
            "border_width": 0,
        }
    if stars == 4:
        return {
            "mode": "glow",
            "star_color": "#FDE68A" if pulse else "#FACC15",
            "halo_color": performance_card_theme()["surface"],
            "border_width": 0,
        }
    return {
        "mode": "plain",
        "star_color": "#FACC15",
        "halo_color": performance_card_theme()["surface"],
        "border_width": 0,
    }


def configure_canvas_scroller(host, canvas, scrollbar, content):
    """Place a vertical scrollbar beside a canvas and keep its content full width."""
    host.columnconfigure(0, weight=1)
    host.rowconfigure(0, weight=1)

    window_id = canvas.create_window((0, 0), window=content, anchor="nw")
    content.bind(
        "<Configure>",
        lambda _event: canvas.configure(scrollregion=canvas.bbox("all")),
    )
    canvas.bind(
        "<Configure>",
        lambda event: canvas.itemconfigure(window_id, width=event.width),
    )
    canvas.configure(yscrollcommand=scrollbar.set)
    canvas.grid(row=0, column=0, sticky="nsew")
    scrollbar.grid(row=0, column=1, sticky="ns", padx=(0, 4))
    return window_id


def which_tool(tool_name):
    ext = ".exe" if os.name == "nt" else ""
    local_path = os.path.join(BASE_DIR, tool_name + ext)
    if os.path.isfile(local_path): return local_path
    return shutil.which(tool_name)

def _fixed_ios_exe():
    """Hàm tìm kiếm đường dẫn thi hành ios.exe"""
    return which_tool("ios") or "ios.exe"

def _ios_usable():
    """Kiểm tra ios.exe có khả dụng hay không"""
    exe = _fixed_ios_exe()
    if os.path.isfile(exe) or shutil.which("ios"):
        return True, exe
    return False, "Không tìm thấy công cụ ios.exe trong thư mục gốc ứng dụng."

def parse_ios_ver(v_str):
    try:
        p = [int(x) for x in str(v_str).replace("iOS", "").strip().split(".")]
        while len(p) < 3: p.append(0)
        return tuple(p[:3])
    except Exception: return (0, 0, 0)

# Thời gian chờ của idevicedevmodectl: bản thân công cụ chờ tối đa
# 10s (kết nối) + 40s (chờ máy rút) + 60s (chờ máy cắm lại) = 110s, chưa tính
# lockdownd handshake. Timeout 120s cũ cắt ngang giữa arm và confirm khiến máy
# reboot xong mà Developer Mode vẫn tắt và UI báo lỗi sai.
DEVMODE_LIST_TIMEOUT = 25
DEVMODE_ENABLE_TIMEOUT = 240
DEVMODE_CONFIRM_TIMEOUT = 60
DEVMODE_REBOOT_HOLD = 180.0      # Phải lớn hơn 110s chờ nội bộ của công cụ
DEVMODE_RECONNECT_WAIT = 120.0   # Chờ máy cắm lại trước khi chạy bước confirm cứu
# Thông điệp upstream khi thiết bị không hỗ trợ Developer Mode (iOS < 16)
DEVMODE_UNSUPPORTED_HINT = "only available on ios 16"


def parse_devmode_status(out, udid=None):
    """Đọc trạng thái Developer Mode từ output `idevicedevmodectl list`.

    Trả về 'enabled', 'disabled', 'na' (máy không đọc được trạng thái, ví dụ
    iOS < 16 hoặc lockdownd lỗi) hoặc '' khi không có dòng nào khớp.
    Không dùng phép kiểm tra chuỗi thô trên toàn bộ output vì dòng tiêu đề
    ("Device  DeveloperMode") và nhiều máy khác có thể gây nhận diện sai.
    """
    for raw in str(out or "").splitlines():
        line = raw.strip()
        if not line or line.lower().startswith("device"):
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        dev_id, status = parts[0], parts[-1].lower()
        if udid and dev_id != udid:
            continue
        if status == "enabled":
            return "enabled"
        if status == "disabled":
            return "disabled"
        if status == "n/a":
            return "na"
    return ""


def _parse_lang_preset(preset: str):
    """Hàm phụ trợ tách chuỗi Locale/Language"""
    preset = (preset or "").strip()
    if "|" in preset:
        locale, lang = preset.split("|", 1)
        return locale.strip(), lang.strip()
    return "ja_JP", "ja"  # Mặc định Tiếng Nhật

def run_capture(cmd_list, timeout=120):
    """Chạy lệnh thu thập output ngắn hạn"""
    result = PROCESS_RUNNER.run_capture(cmd_list, timeout=timeout)
    output = result.output
    if result.error:
        output = "\n".join(part for part in (output, result.error) if part)
    returncode = result.returncode
    if result.timed_out and returncode == 0:
        returncode = -1
    return returncode, output

# ================== CẤU HÌNH & TIỆN ÍCH WEBCLIP / WEB APP ==================
WEBCLIP_TIKTOK_PNG = os.path.join(BASE_DIR, "tiktok.png")
WEBCLIP_TIKTOK_LITE_PNG = os.path.join(BASE_DIR, "tiktok_lite.png")
WEBCLIP_TIKTOK_PRO_PNG = os.path.join(BASE_DIR, "tiktok_pro.png")
WEBCLIP_FUN_PNG = os.path.join(BASE_DIR, "fun.png")
WEBCLIP_2FA_PNG = os.path.join(BASE_DIR, "2FA.png")
WEBCLIP_DEFAULT_PNG = os.path.join(BASE_DIR, "webapp.png")

def _write_json_atomic(path, payload):
    """Ghi file JSON an toàn qua file tạm cùng thư mục rồi os.replace."""
    target_dir = os.path.dirname(os.path.abspath(path)) or "."
    os.makedirs(target_dir, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".settings_", suffix=".tmp", dir=target_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2)
        os.replace(tmp_path, path)
    finally:
        if os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

def normalize_url(url):
    return core_normalize_url(url)

def _needs_safari_mode(url):
    u = (url or "").lower()
    return ".fun" in u

def _read_webclip_icon(path):
    try:
        if path and os.path.isfile(path):
            with open(path, "rb") as f:
                return f.read()
    except OSError:
        pass
    return b""

def _pick_webclip_icon_path(label, url):
    t = (label or "").lower()
    u = (url or "").lower()
    if "lay2fa.com" in u or "lay2fa" in t or "2fa" in t:
        return WEBCLIP_2FA_PNG
    if "tiktok lite" in t or "id6447160980" in u:
        return WEBCLIP_TIKTOK_LITE_PNG
    if "tiktok pro" in t or "tiktok-pro" in u or "id6741796873" in u:
        if os.path.isfile(WEBCLIP_TIKTOK_PRO_PNG):
            return WEBCLIP_TIKTOK_PRO_PNG
        if os.path.isfile(WEBCLIP_DEFAULT_PNG):
            return WEBCLIP_DEFAULT_PNG
        return ""
    if ("tiktok" in t and "lite" not in t and "pro" not in t) or "id1235601864" in u:
        return WEBCLIP_TIKTOK_PNG
    if "fun" in t or ".fun" in u:
        return WEBCLIP_FUN_PNG
    # Mặc định dùng icon Web App toàn năng siêu đẹp cho mọi link web bất kỳ (ví dụ https://linkm.site/)
    if os.path.isfile(WEBCLIP_DEFAULT_PNG):
        return WEBCLIP_DEFAULT_PNG
    return ""

def _make_webclip_mobileconfig(webclips):
    payloads = []
    for label, url in webclips:
        payload_uuid = str(uuid.uuid4())
        payload = {
            "FullScreen": not _needs_safari_mode(url),
            "IgnoreManifestScope": True,
            "IsRemovable": True,
            "Label": label,
            "PayloadDescription": "Web App generated by TikTok Pro",
            "PayloadDisplayName": label,
            "PayloadIdentifier": f"com.tiktokpro.webclip.{payload_uuid}",
            "PayloadType": "com.apple.webClip.managed",
            "PayloadUUID": payload_uuid,
            "PayloadVersion": 1,
            "Precomposed": True,
            "URL": url,
        }
        icon = _read_webclip_icon(_pick_webclip_icon_path(label, url))
        if icon:
            payload["Icon"] = icon
        payloads.append(payload)

    profile_uuid = str(uuid.uuid4())
    return plistlib.dumps({
        "PayloadContent": payloads,
        "PayloadDescription": "Installs Home Screen Web Apps",
        "PayloadDisplayName": " + ".join(label for label, _ in webclips),
        "PayloadIdentifier": f"com.tiktokpro.webclip.profile.{profile_uuid}",
        "PayloadRemovalDisallowed": False,
        "PayloadType": "Configuration",
        "PayloadUUID": profile_uuid,
        "PayloadVersion": 1,
    })

# ================== HELPER FUNCTIONS ==================
def check_device_trust(udid):
    """Kiểm tra Trust siêu tốc với timeout tối đa 0.5s"""
    if udid in TRUSTED_CACHE:
        return True

    exe = which_tool("idevicepair")
    if not exe: return False
    try:
        rc, _ = run_capture([exe, "-u", udid, "validate"], timeout=0.5)
        is_ok = rc == 0
        if is_ok:
            TRUSTED_CACHE.add(udid)
        return is_ok
    except Exception:
        return False

def run_stream(cmd_list, on_line=None, timeout=7200, cancel_check=None):
    result = PROCESS_RUNNER.run_stream(cmd_list, on_line=on_line, timeout=timeout, cancel_check=cancel_check)
    if result.error and on_line:
        on_line(result.error, is_err=True)
    returncode = result.returncode
    if result.timed_out and returncode == 0:
        returncode = -1
    return returncode, list(result.lines[-200:])

def poll_connected_udids(timeout=2):
    """Đọc danh sách UDID đang cắm; trả None nếu idevice_id lỗi/timeout để không xóa nhầm cache."""
    exe = which_tool("idevice_id")
    if not exe:
        return []
    rc, out = run_capture([exe, "-l"], timeout=timeout)
    if rc != 0:
        return None
    return [line.strip() for line in out.splitlines() if re.fullmatch(r"[0-9a-fA-F-]{16,}", line.strip())]

def get_connected_udids(timeout=2):
    res = poll_connected_udids(timeout=timeout)
    return res if res is not None else []

def query_activation_state(udid):
    """Đọc trạng thái kích hoạt thật của thiết bị bằng `ideviceactivation state`."""
    idevact = which_tool("ideviceactivation")
    if not idevact:
        return ""
    rc, out = run_capture([idevact, "state", "-u", udid, "-b"], timeout=20)
    if rc != 0:
        return ""
    for line in reversed((out or "").splitlines()):
        token = line.strip()
        if token:
            return token
    return ""

def activation_state_is_activated(state):
    """True/False khi đọc được trạng thái, None khi không xác định được."""
    low = (state or "").strip().lower()
    if not low:
        return None
    if "unactivated" in low or "factoryactivated" in low:
        return False
    if "activated" in low:
        return True
    return None

def ideviceinfo_k(u, k):
    exe = which_tool("ideviceinfo")
    if not exe: return ""
    for _ in range(2):
        rc, out = run_capture([exe, "-u", u, "--simple", "-k", k], timeout=1.0)
        if rc == 0:
            return out.strip()
        time.sleep(0.1)
    return ""


def get_device_storage_usage(u):
    """Đọc dung lượng thực đang dùng trên iPhone qua com.apple.disk_usage (~0.14s/máy)."""
    exe = which_tool("ideviceinfo")
    if not exe:
        return None
    rc, out = run_capture([exe, "-u", u, "-q", "com.apple.disk_usage"], timeout=2.0)
    if rc != 0 or not out:
        return None
    vals = {}
    for line in out.splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        v = v.strip()
        if v.isdigit():
            vals[k.strip()] = int(v)
    total_disk = vals.get("TotalDiskCapacity", 0)
    total_data = vals.get("TotalDataCapacity", 0)
    avail = vals.get("AmountDataAvailable")
    if avail is None:
        avail = vals.get("TotalDataAvailable")
    if total_disk <= 0 or total_data <= 0 or avail is None:
        return None
    total_gb = int(round(total_disk / 1_000_000_000))
    used_gb = max(0.0, (total_data - avail) / 1_000_000_000)
    free_gb = max(0.0, avail / 1_000_000_000)
    return {
        "used_gb": round(used_gb, 1),
        "total_gb": total_gb,
        "free_gb": round(free_gb, 1),
    }

def pair_validate(udid, log_fn):
    code, _ = run_stream(["idevicepair", "-u", udid, "validate"], on_line=lambda s, **_: log_fn(s))
    if code != 0:
        with PAIR_LOCK:
            code2, _ = run_stream(["idevicepair", "-u", udid, "pair"], on_line=lambda s, **_: log_fn(s))
            return code2 == 0
    return True

# ================== PRO RESTORE CORE HELPERS ==================
def verify_backup_layout(folder):
    ok, errors = validate_backup(folder)
    return [] if ok else errors

def read_backup_info(folder_path):
    info_plist = os.path.join(folder_path, "Info.plist")
    if not os.path.exists(info_plist): return None
    try:
        with open(info_plist, "rb") as f: pl = plistlib.load(f)
        v = pl.get("Product Version") or "0.0"
        lb = pl.get("Last Backup Date")
        last_dt = lb if isinstance(lb, datetime) else None
        return {
            "path": folder_path,
            "folder_name": os.path.basename(folder_path),
            "udid": pl.get("UniqueDeviceID") or "UNKNOWN",
            "ios_str": str(v),
            "ios_t": parse_ios_ver(v),
            "last_dt": last_dt
        }
    except Exception: return None

def list_valid_backups(parent_dir):
    out = []
    try:
        subs = [
            d for d in os.listdir(parent_dir)
            if d != ".tiktool_work" and os.path.isdir(os.path.join(parent_dir, d))
        ]
    except Exception: subs = []
    for d in subs:
        full = os.path.join(parent_dir, d)
        if not verify_backup_layout(full):
            b_info = read_backup_info(full)
            if b_info:
                out.append(b_info)
    out.sort(key=backup_sort_key)
    return out

def backup_sort_key(bk):
    """Thứ tự phân bổ Restore: số đầu tên thư mục từ bé đến lớn (9 < 43 < 100),
    thư mục không có số đứng sau; hòa thì dùng ngày backup cũ trước rồi tới tên."""
    m = re.match(r"^(\d+)", bk["folder_name"])
    index_key = (0, int(m.group(1))) if m else (1, 0)
    return (*index_key, bk["last_dt"] or datetime.min, bk["folder_name"].lower())

def _max_backup_index(root_dir):
    max_n = 0
    try:
        if not os.path.isdir(root_dir):
            return 0
        for name in os.listdir(root_dir):
            full = os.path.join(root_dir, name)
            if os.path.isdir(full):
                m = re.match(r'^(\d+)_', name)
                if m:
                    try:
                        max_n = max(max_n, int(m.group(1)))
                    except Exception:
                        pass
    except Exception:
        pass
    return max_n

def uninstall_app_any(udid, bundle_ids, label_name, card, log_fn):
    if card: card.push_step(f"Gỡ {label_name}...")
    ok = False
    
    def on_output(s, is_err=False):
        log_fn(s, is_err=is_err)
        if card and "%" in s:
            card.push_step(s)
            
    for bid in bundle_ids:
        cmd = ["ideviceinstaller", "-u", udid, "uninstall", bid]
        rc, _ = run_stream(cmd, on_line=on_output)
        if rc == 0: ok = True; break
    if card:
        if ok:
            card.set_pct(100)
        card.push_step(f"Gỡ {label_name} {'thành công' if ok else 'bỏ qua'}")
    return ok

def _extract_bundle_id_from_ipa(ipa_path):
    """Trích xuất bundle ID từ file IPA (đọc Info.plist trong zip)."""
    try:
        import zipfile, plistlib
        with zipfile.ZipFile(ipa_path, 'r') as z:
            for name in z.namelist():
                # Info.plist nằm ở Payload/AppName.app/Info.plist (depth = 3)
                parts = name.split('/')
                if len(parts) == 3 and parts[0] == 'Payload' and parts[2] == 'Info.plist':
                    with z.open(name) as pf:
                        plist = plistlib.load(pf)
                        return plist.get('CFBundleIdentifier', '')
    except Exception:
        pass
    return ''

def install_ipa(udid, ipa_path, label_name, card, log_fn):
    """Cài file .ipa vào thiết bị qua ideviceinstaller."""
    if card:
        card.set_pct(0)
        card.push_step(f"{label_name}: Đang khởi tạo cài đặt...")
    
    def on_output(s, is_err=False):
        log_fn(s, is_err=is_err)
        if card:
            if "copying" in s.lower():
                m = re.search(r'(\d{1,3})\s*%', s)
                suffix = f" ({m.group(1)}%)" if m else ""
                card.push_step(f"{label_name}: Đang chép file...{suffix}")
            elif "%" in s:
                card.push_step(s)
            elif "Installing" in s:
                card.push_step(f"{label_name}: Đang cài đặt...")
                
    cmd = ["ideviceinstaller", "-u", udid, "install", ipa_path]
    rc, _ = run_stream(cmd, on_line=on_output)
    ok = (rc == 0)
    if card:
        if ok:
            card.set_pct(100)
        card.push_step(f"{label_name} {'thành công ✓' if ok else 'thất bại ✗'}")
    return ok


# ================== THANH TIẾN TRÌNH GRADIENT HIỆN ĐẠI ==================
class GradientProgressBar(tk.Canvas):
    def __init__(self, master, height=8, trough_color=COLOR_INNER_DARK,
                 color_start=COLOR_BLUE_MAIN, color_end=COLOR_CYAN_ACCENT,
                 border_radius=4, **kwargs):
        bg = master.cget("bg") if hasattr(master, "cget") else COLOR_CARD_BG
        super().__init__(master, height=height, bg=bg, highlightthickness=0, bd=0, **kwargs)
        self.height = height
        self.trough_color = trough_color
        self.color_start = color_start
        self.color_end = color_end
        self.border_radius = border_radius
        self._value = 0.0
        self.bind("<Configure>", lambda e: self._redraw())

    def __setitem__(self, key, value):
        if key == "value":
            self.set_value(value)

    def __getitem__(self, key):
        if key == "value":
            return self._value
        return super().__getitem__(key)

    def set_value(self, val):
        try:
            value = max(0.0, min(100.0, float(val)))
        except (ValueError, TypeError):
            value = 0.0
        if value == self._value:
            return
        self._value = value
        self._redraw()

    @staticmethod
    def _hex_to_rgb(h):
        h = h.lstrip("#")
        return tuple(int(h[i:i+2], 16) for i in (0, 2, 4))

    @staticmethod
    def _rgb_to_hex(r, g, b):
        return f"#{int(r):02x}{int(g):02x}{int(b):02x}"

    def _interpolate(self, c1, c2, t):
        r1, g1, b1 = self._hex_to_rgb(c1)
        r2, g2, b2 = self._hex_to_rgb(c2)
        return self._rgb_to_hex(r1 + (r2 - r1) * t, g1 + (g2 - g1) * t, b1 + (b2 - b1) * t)

    def _redraw(self):
        self.delete("all")
        w = self.winfo_width()
        h = self.height
        if w <= 1:
            return

        # 1. Rãnh nền (trough)
        self.create_rectangle(0, 0, w, h, fill=self.trough_color, outline=COLOR_BORDER_LIGHT)

        # 2. Dải màu gradient tiến độ mượt mà
        fill_w = int(w * (self._value / 100.0))
        if fill_w > 0:
            step = 2
            for x in range(0, fill_w, step):
                x_end = min(x + step, fill_w)
                t = x / max(1, w - 1)
                color = self._interpolate(self.color_start, self.color_end, t)
                self.create_rectangle(x, 0, x_end, h, fill=color, outline=color)

# ================== NÚT BẤM GRADIENT BO GÓC HIỆN ĐẠI (ROUNDED GRADIENT BUTTON) ==================
class GradientButton(tk.Canvas):
    def __init__(self, master, text="", icon="", command=None, stops=None, hover_stops=None,
                 border_color=None, radius=6, height=36, width=0, font=("Segoe UI", 10, "bold"),
                 fg="#FFFFFF", **kwargs):
        bg = master.cget("bg") if hasattr(master, "cget") else COLOR_BG_DARK
        self.requested_width = width
        self.requested_height = height
        super().__init__(master, width=width, height=height, bg=bg, highlightthickness=0, bd=0, cursor="hand2", **kwargs)
        self.text = text
        self.icon = icon
        self.command = command
        self.stops = stops or [(0.0, "#059669"), (0.5, "#0D9488"), (1.0, "#0369A1")]
        self.hover_stops = hover_stops or [(0.0, "#10B981"), (0.5, "#14B8A6"), (1.0, "#0284C7")]
        self.border_color = border_color
        self.radius = radius
        self.font = font
        self.fg = fg
        self.state = "normal"
        self._hovered = False
        self._pressed = False

        self.bind("<Configure>", lambda e: self._draw())
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)

    def _on_enter(self, e):
        if self.state == "disabled":
            return
        self._hovered = True
        self._draw()

    def _on_leave(self, e):
        self._hovered = False
        self._pressed = False
        self._draw()

    def _on_press(self, e):
        if self.state == "disabled":
            return
        self._pressed = True
        self._draw()

    def _on_release(self, e):
        if self._pressed and self.command and self.state != "disabled":
            self.command()
        self._pressed = False
        self._draw()

    def cget(self, key):
        if key == "text":
            return self.text
        return super().cget(key)

    def config(self, **kwargs):
        if "text" in kwargs:
            self.text = kwargs.pop("text")
        if "icon" in kwargs:
            self.icon = kwargs.pop("icon")
        if "command" in kwargs:
            self.command = kwargs.pop("command")
        if "stops" in kwargs:
            self.stops = kwargs.pop("stops")
        if "hover_stops" in kwargs:
            self.hover_stops = kwargs.pop("hover_stops")
        if "border_color" in kwargs:
            self.border_color = kwargs.pop("border_color")
        if "state" in kwargs:
            self.state = kwargs.pop("state")
        if "fg" in kwargs:
            self.fg = kwargs.pop("fg")
        if "font" in kwargs:
            self.font = kwargs.pop("font")
        if "bg" in kwargs:
            kwargs.pop("bg")
        if "activebackground" in kwargs:
            kwargs.pop("activebackground")
        if "highlightbackground" in kwargs:
            kwargs.pop("highlightbackground")
        if "highlightthickness" in kwargs:
            kwargs.pop("highlightthickness")
        if kwargs:
            super().config(**kwargs)
        self._draw()

    def configure(self, **kwargs):
        self.config(**kwargs)

    @staticmethod
    def _hex_to_rgb(h):
        h = h.lstrip("#")
        return tuple(int(h[i:i+2], 16) for i in (0, 2, 4))

    @staticmethod
    def _rgb_to_hex(r, g, b):
        return f"#{int(r):02x}{int(g):02x}{int(b):02x}"

    def _interpolate(self, c1, c2, t):
        r1, g1, b1 = self._hex_to_rgb(c1)
        r2, g2, b2 = self._hex_to_rgb(c2)
        return self._rgb_to_hex(r1 + (r2 - r1) * t, g1 + (g2 - g1) * t, b1 + (b2 - b1) * t)

    def _interpolate_stops(self, stops, t):
        if t <= stops[0][0]:
            return stops[0][1]
        if t >= stops[-1][0]:
            return stops[-1][1]
        for i in range(len(stops) - 1):
            p1, c1 = stops[i]
            p2, c2 = stops[i+1]
            if p1 <= t <= p2:
                sub_t = (t - p1) / max(1e-6, p2 - p1)
                return self._interpolate(c1, c2, sub_t)
        return stops[-1][1]

    def _draw(self):
        self.delete("all")
        w = self.winfo_width()
        h = self.winfo_height()
        if w <= 1 or h <= 1:
            w = self.requested_width
            h = self.requested_height
            if w <= 1 or h <= 1:
                return

        r = min(self.radius, h // 2, w // 2)
        cur_stops = self.hover_stops if self._hovered else self.stops

        # 1. Vẽ các lát cắt dải gradient dọc theo hình chữ nhật bo góc
        for x in range(0, w):
            if x < r:
                dx = r - x
                dy = r - math.sqrt(max(0.0, r * r - dx * dx))
            elif x >= w - r:
                dx = x - (w - r)
                dy = r - math.sqrt(max(0.0, r * r - dx * dx))
            else:
                dy = 0.0
            y1 = dy
            y2 = h - dy
            t = x / max(1, w - 1)
            c = self._interpolate_stops(cur_stops, t)
            self.create_line(x, y1, x, y2, fill=c, width=1)

        # 2. Viền bo góc (Subtle Border)
        if self.border_color:
            self.create_arc(0, 0, 2*r, 2*r, start=90, extent=90, style="arc", outline=self.border_color)
            self.create_arc(w-2*r-1, 0, w-1, 2*r, start=0, extent=90, style="arc", outline=self.border_color)
            self.create_arc(w-2*r-1, h-2*r-1, w-1, h-1, start=270, extent=90, style="arc", outline=self.border_color)
            self.create_arc(0, h-2*r-1, 2*r, h-1, start=180, extent=90, style="arc", outline=self.border_color)
            self.create_line(r, 0, w-r, 0, fill=self.border_color)
            self.create_line(r, h-1, w-r, h-1, fill=self.border_color)
            self.create_line(0, r, 0, h-r, fill=self.border_color)
            self.create_line(w-1, r, w-1, h-r, fill=self.border_color)

        # 3. Chữ và Icon căn giữa
        cy = h / 2 + (1 if self._pressed else 0)
        display_text = f"{self.icon}  {self.text}".strip() if self.icon else self.text
        text_fg = "#94A3B8" if self.state == "disabled" else self.fg
        self.create_text(w / 2, cy, text=display_text, fill=text_fg, font=self.font)

# ================== CARD THIẾT BỊ LƯỚI 4 COLUMNS ==================
class DeviceCard(tk.Frame):
    def __init__(self, master, udid, info, app_ref=None):
        self.udid = udid
        self.info = info
        self.app_ref = app_ref
        self.slot_num = 1
        self.has_matched_ipa = False
        self.matched_ipa_name = ""

        # Kiểm tra ban đầu xem máy này đã có file IPA ký sẵn chưa
        if self.app_ref and hasattr(self.app_ref, "_check_device_ipa_match"):
            try:
                has_m, fn_m = self.app_ref._check_device_ipa_match(self.udid)
                if has_m:
                    self.has_matched_ipa = True
                    self.matched_ipa_name = fn_m or ""
            except Exception:
                pass

        is_trusted = info.get("trusted", True)
        if not is_trusted:
            border_col = COLOR_RED_ERR
            border_thick = 1
        elif self.has_matched_ipa:
            border_col = "#10B981"
            border_thick = 2
        else:
            border_col = "#374151"
            border_thick = 1
        
        super().__init__(master, bg=COLOR_CARD_BG, highlightbackground=border_col, highlightthickness=border_thick, bd=0)

        # Dòng 1: Tiêu đề thiết bị (Trái) & Slot badge (Phải)
        top_row = tk.Frame(self, bg=COLOR_CARD_BG)
        top_row.pack(fill="x", padx=6, pady=(4, 1))

        if not is_trusted:
            icon_char = Icons.WARNING
            icon_color = COLOR_RED_ERR
            title_txt = f"{info.get('name', 'iPhone')} • NOT TRUST"
            title_color = COLOR_RED_ERR
            ios_txt = ""
            ios_color = COLOR_TEXT_WHITE
        else:
            icon_char = Icons.PHONE
            icon_color = COLOR_CYAN_ACCENT
            ios_ver = info.get('ios', '?')
            title_txt = f"{info.get('name', 'iPhone')}"
            title_color = COLOR_TEXT_WHITE
            ios_txt = f" • iOS {ios_ver}"
            ios_color = _ios_version_color(ios_ver)

        self.lbl_icon = tk.Label(top_row, text=icon_char, font=(FONT_MDL2, 10), fg=icon_color, bg=COLOR_CARD_BG)
        self.lbl_icon.pack(side="left", padx=(0, 5))

        self.lbl_top = tk.Label(top_row, text=title_txt, font=("Segoe UI", 10, "bold"), fg=title_color, bg=COLOR_CARD_BG, anchor="w")
        self.lbl_top.pack(side="left")

        self.lbl_ios = tk.Label(top_row, text=ios_txt, font=("Segoe UI", 10, "bold"), fg=ios_color, bg=COLOR_CARD_BG, anchor="w")
        self.lbl_ios.pack(side="left")

        # Slot Badge (Góc phải)
        if self.has_matched_ipa:
            slot_badge_fg = "#10B981"
            slot_badge_bg = "#064E3B"
            slot_badge_border = "#059669"
            slot_badge_txt = "Slot -- [✔ IPA]"
        else:
            slot_badge_fg = COLOR_TEXT_MUTED
            slot_badge_bg = COLOR_DISABLED
            slot_badge_border = COLOR_BORDER_LIGHT
            slot_badge_txt = ""

        self.lbl_slot = tk.Label(top_row, text=slot_badge_txt, font=("Consolas", 8, "bold"),
                                 fg=slot_badge_fg, bg=slot_badge_bg,
                                 highlightbackground=slot_badge_border, highlightthickness=1,
                                 padx=4, pady=0)
        self.lbl_slot.pack(side="right")

        st_txt, st_fg, st_bg, st_border = _format_storage_badge(info.get("storage") if is_trusted else None)
        self.lbl_storage = tk.Label(
            top_row,
            text=st_txt,
            font=("Consolas", 8, "bold"),
            fg=st_fg,
            bg=st_bg,
            highlightbackground=st_border,
            highlightthickness=1 if st_txt else 0,
            padx=3 if st_txt else 0,
            pady=0,
        )
        self.lbl_storage.pack(side="right", padx=(0, 3))

        # Dòng 2: Model & ECID tinh gọn 1 dòng duy nhất màu Tech Cyan
        ecid_str = info.get('ecid', '—') or '—'
        model_str = info.get('model', 'N/A') or 'N/A'
        lbl_sub = tk.Label(self, text=f"Model: {model_str} • ECID: {ecid_str}", font=("Consolas", 8), fg=COLOR_CYAN_ACCENT, bg=COLOR_CARD_BG, anchor="w")
        lbl_sub.pack(fill="x", padx=6, pady=(0, 1))

        # Dòng 2b: UDID đầy đủ — bấm để copy vào clipboard (đổi màu nổi bật nếu khớp IPA)
        udid_short = udid if len(udid) <= 25 else udid[:14] + "…" + udid[-8:]
        if self.has_matched_ipa:
            udid_init_txt = f"UDID: {udid_short}  ✔ CÓ IPA KÝ"
            udid_init_fg = "#34D399"
            udid_font = ("Consolas", 8, "bold")
        else:
            udid_init_txt = f"UDID: {udid_short}  (Chưa có IPA ký)"
            udid_init_fg = "#94A3B8"
            udid_font = ("Consolas", 8)

        self.lbl_udid = tk.Label(self, text=udid_init_txt, font=udid_font, fg=udid_init_fg, bg=COLOR_CARD_BG, anchor="w", cursor="hand2")
        self.lbl_udid.pack(fill="x", padx=6, pady=(0, 2))
        def _copy_udid(e, u=udid):
            self.clipboard_clear()
            self.clipboard_append(u)
            self.lbl_udid.config(text=f"✔ Đã copy UDID!", fg=COLOR_EMERALD_ACCENT)
            self.after(1500, self._restore_udid_display)
        self.lbl_udid.bind("<Button-1>", _copy_udid)

        # Dòng 3: Trạng thái bước hiện tại (Trái) & % Tiến độ (Phải)
        status_row = tk.Frame(self, bg=COLOR_CARD_BG)
        status_row.pack(fill="x", padx=6, pady=(1, 3))

        step_txt = "Sẵn sàng" if is_trusted else f"{Icons.WARNING}  BẤM TIN CẬY"
        step_fg = COLOR_EMERALD_ACCENT if is_trusted else COLOR_RED_ERR

        self.lbl_step = tk.Label(status_row, text=step_txt, font=("Segoe UI", 9, "bold"), fg=step_fg, bg=COLOR_CARD_BG, anchor="w")
        self.lbl_step.pack(side="left", fill="x", expand=True)

        self.lbl_task = tk.Label(status_row, text="0%", font=("Consolas", 10, "bold"), fg=COLOR_CYAN_ACCENT, bg=COLOR_CARD_BG, anchor="e")
        self.lbl_task.pack(side="right", padx=(4, 0))
        self.lbl_pct = self.lbl_task

        # Dòng 4: Thanh tiến trình Gradient full chiều ngang
        prog_f = tk.Frame(self, bg=COLOR_CARD_BG)
        prog_f.pack(fill="x", padx=6, pady=(0, 5))

        self.pb = GradientProgressBar(prog_f, height=8, trough_color=COLOR_INNER_DARK, color_start=COLOR_BLUE_MAIN, color_end=COLOR_CYAN_ACCENT)
        self.pb.pack(fill="x", expand=True)

    def _restore_udid_display(self):
        if not hasattr(self, "lbl_udid") or not self.lbl_udid.winfo_exists():
            return
        udid_short = self.udid if len(self.udid) <= 25 else self.udid[:14] + "…" + self.udid[-8:]
        if getattr(self, "has_matched_ipa", False):
            self.lbl_udid.config(text=f"UDID: {udid_short}  ✔ CÓ IPA KÝ", fg="#34D399", font=("Consolas", 8, "bold"))
        else:
            self.lbl_udid.config(text=f"UDID: {udid_short}  (Chưa có IPA ký)", fg="#94A3B8", font=("Consolas", 8))

    def set_ipa_match(self, has_match, match_name=""):
        self.has_matched_ipa = has_match
        self.matched_ipa_name = match_name
        is_trusted = self.info.get("trusted", True)

        if not is_trusted:
            self.configure(highlightbackground=COLOR_RED_ERR, highlightthickness=1)
            return

        udid_short = self.udid if len(self.udid) <= 25 else self.udid[:14] + "…" + self.udid[-8:]

        if has_match:
            # === KHỚP MÃ IPA: VIỀN XANH LỤC BẢO NỔI BẬT + BADGE XANH ===
            self.configure(highlightbackground="#10B981", highlightthickness=2)
            if hasattr(self, "lbl_slot") and self.lbl_slot.winfo_exists():
                self.lbl_slot.config(
                    text=f"Slot {self.slot_num:02d} [✔ IPA]",
                    fg="#10B981",
                    bg="#064E3B",
                    highlightbackground="#059669"
                )
            if hasattr(self, "lbl_udid") and self.lbl_udid.winfo_exists():
                self.lbl_udid.config(
                    text=f"UDID: {udid_short}  ✔ CÓ IPA KÝ",
                    fg="#34D399",
                    font=("Consolas", 8, "bold")
                )
        else:
            # === CHƯA CÓ IPA: MÀU XÁM TIÊU CHUẨN ===
            self.configure(highlightbackground="#374151", highlightthickness=1)
            if hasattr(self, "lbl_slot") and self.lbl_slot.winfo_exists():
                self.lbl_slot.config(
                    text=f"Slot {self.slot_num:02d}",
                    fg=COLOR_TEXT_MUTED,
                    bg=COLOR_DISABLED,
                    highlightbackground=COLOR_BORDER_LIGHT
                )
            if hasattr(self, "lbl_udid") and self.lbl_udid.winfo_exists():
                self.lbl_udid.config(
                    text=f"UDID: {udid_short}  (Chưa có IPA ký)",
                    fg="#94A3B8",
                    font=("Consolas", 8)
                )

    def set_slot(self, slot_num):
        self.slot_num = slot_num
        if hasattr(self, "lbl_slot") and self.lbl_slot.winfo_exists():
            if getattr(self, "has_matched_ipa", False):
                self.lbl_slot.config(
                    text=f"Slot {slot_num:02d} [✔ IPA]",
                    fg="#10B981",
                    bg="#064E3B",
                    highlightbackground="#059669"
                )
            else:
                self.lbl_slot.config(
                    text=f"Slot {slot_num:02d}",
                    fg=COLOR_TEXT_MUTED,
                    bg=COLOR_DISABLED,
                    highlightbackground=COLOR_BORDER_LIGHT
                )

    def _trigger_single_lang(self):
        if self.app_ref:
            self.app_ref._launch_language(self.udid)

    def _trigger_single_active(self):
        if self.app_ref:
            self.app_ref._launch_activate(self.udid)

    def _trigger_single_devmode(self):
        if self.app_ref:
            self.app_ref._launch_devmode(self.udid)

    def update_storage_status(self, storage):
        if hasattr(self, "lbl_storage") and self.lbl_storage.winfo_exists():
            st_txt, st_fg, st_bg, st_border = _format_storage_badge(storage)
            self.lbl_storage.config(
                text=st_txt,
                fg=st_fg,
                bg=st_bg,
                highlightbackground=st_border,
                highlightthickness=1 if st_txt else 0,
                padx=3 if st_txt else 0,
            )

    def update_trust_status(self, is_trusted, info):
        self.info = info
        if not is_trusted:
            self.configure(highlightbackground=COLOR_RED_ERR, highlightthickness=1)
            if hasattr(self, "lbl_icon") and self.lbl_icon.winfo_exists():
                self.lbl_icon.config(text=Icons.WARNING, fg=COLOR_RED_ERR)
            title_txt = f"{info.get('name', 'iPhone')} • NOT TRUST"
            title_color = COLOR_RED_ERR
            ios_txt = ""
            ios_color = COLOR_TEXT_WHITE
            step_txt = f"{Icons.WARNING}  BẤM TIN CẬY"
            step_fg = COLOR_RED_ERR
        else:
            if getattr(self, "has_matched_ipa", False):
                self.configure(highlightbackground="#10B981", highlightthickness=2)
            else:
                self.configure(highlightbackground="#374151", highlightthickness=1)
            if hasattr(self, "lbl_icon") and self.lbl_icon.winfo_exists():
                self.lbl_icon.config(text=Icons.PHONE, fg=COLOR_CYAN_ACCENT)
            ios_ver = info.get('ios', '?')
            title_txt = f"{info.get('name', 'iPhone')}"
            title_color = COLOR_TEXT_WHITE
            ios_txt = f" • iOS {ios_ver}"
            ios_color = _ios_version_color(ios_ver)
            step_txt = "Sẵn sàng"
            step_fg = COLOR_EMERALD_ACCENT

        self.lbl_top.config(text=title_txt, fg=title_color)
        if hasattr(self, "lbl_ios") and self.lbl_ios.winfo_exists():
            self.lbl_ios.config(text=ios_txt, fg=ios_color)
        self.update_storage_status(info.get("storage") if is_trusted else None)
        self.lbl_step.config(text=step_txt, fg=step_fg, bg=COLOR_CARD_BG)

    def set_pct(self, p):
        if self.app_ref and not self.app_ref._is_ui_thread():
            self.app_ref._post_ui(self.set_pct, p)
            return
        try:
            if not self.winfo_exists(): return
            val = float(str(p).replace("%", "").strip())
            if hasattr(self, "pb") and self.pb.winfo_exists():
                self.pb["value"] = val
            if hasattr(self, "lbl_task") and self.lbl_task.winfo_exists():
                self.lbl_task.config(text=f"{int(val)}%")
                if val >= 100:
                    self.lbl_task.config(fg=COLOR_EMERALD_ACCENT)
                else:
                    self.lbl_task.config(fg=COLOR_CYAN_ACCENT)
        except Exception: pass

    def _determine_step_color(self, text):
        low = str(text or '').lower()
        if any(w in low for w in ("thành công", "hoàn tất", "sẵn sàng", "complete", "success")):
            return COLOR_EMERALD_ACCENT
        if any(w in low for w in ("lỗi", "fail", "error", "not trust", "thất bại")):
            return COLOR_RED_ERR
        if any(w in low for w in ("cảnh báo", "rút", "warn")):
            return "#FBBF24"
        return COLOR_CYAN_ACCENT

    def set_task(self, text):
        if self.app_ref and not self.app_ref._is_ui_thread():
            self.app_ref._post_ui(self.set_task, text)
            return
        try:
            if not self.winfo_exists(): return
            m = re.findall(r'(\d{1,3})\s*%', str(text))
            if m:
                self.set_pct(m[-1])
            if hasattr(self, "lbl_step") and self.lbl_step.winfo_exists():
                self.lbl_step.config(text=text, fg=self._determine_step_color(text))
        except Exception: pass

    def push_step(self, text):
        if self.app_ref and not self.app_ref._is_ui_thread():
            self.app_ref._post_ui(self.push_step, text)
            return
        try:
            if not self.winfo_exists(): return
            m = re.findall(r'(\d{1,3})\s*%', str(text))
            if m:
                self.set_pct(m[-1])
            if hasattr(self, "lbl_step") and self.lbl_step.winfo_exists():
                self.lbl_step.config(text=text, fg=self._determine_step_color(text))
        except Exception: pass

class AstroBotCompanion(tk.Frame):
    CANVAS_HEIGHT = 64
    BOT_Y_OFFSET = 6

    # Mỗi trạng thái là (màu, tuple các câu) để lời thoại luân phiên, bớt đơn điệu.
    STATE_STYLES = {
        "idle_empty": ("#38BDF8", (
            "Sẵn sàng cày cuốc! Cắm dàn máy vào chiến thôi...",
            "Chưa thấy máy nào. Cắm cáp vào là Astro chạy ngay!",
            "Astro đang trực sẵn, chỉ chờ dàn máy cắm vào thôi.",
        )),
        "idle_ready": ("#34D399", (
            "Đã kết nối {count} máy sẵn sàng. Sếp bấm nút là nạp ngay!",
            "{count} máy đang chờ. Chọn kho nguồn rồi chiến thôi!",
            "Tín hiệu {count} máy ổn định. Sẵn sàng nạp phôi!",
        )),
        "restore": ("#38BDF8", (
            "Đang nạp {count} máy cực cháy. Tiến độ cả đợt: {progress}%",
            "Restore {count} máy đang chạy. Tiến độ: {progress}%",
            "Đang bơm dữ liệu cho {count} máy. Hoàn tất {progress}%.",
        )),
        "reboot": ("#FBBF24", (
            "Dàn máy đang khởi động lại. Đừng rút cáp nha sếp!",
            "iPhone đang reboot sau Restore. Chờ máy lên lại nhé!",
        )),
        "activate": ("#A78BFA", (
            "Đang kích hoạt và vượt màn hình Hello cho {count} máy...",
            "Đang đưa {count} máy qua Setup Assistant...",
        )),
        "install": ("#60A5FA", (
            "Đang cài IPA cho {count} máy. Tiến độ: {progress}%",
            "Đang nạp app cho {count} máy. Hoàn tất {progress}%.",
        )),
        "celebrate": ("#FACC15", (
            "Tuyệt vời! Đã xong trọn vẹn cả đợt, cắm mẻ mới nào!",
        )),
        "alert": ("#FB7185", (
            "Có {count} máy chưa Tin Cậy. Kiểm tra cáp và màn hình iPhone nhé!",
        )),
        "backup": ("#C084FC", (
            "Đang sao lưu an toàn cho {count} máy. Astro canh dữ liệu đây!",
            "Đang gom dữ liệu {count} máy vào kho. Giữ cáp ổn định nhé!",
        )),
        "devmode": ("#22D3EE", (
            "Đang bật Developer Mode cho {count} máy. Máy sẽ tự khởi động lại.",
            "Kích hoạt chế độ nhà phát triển cho {count} máy...",
        )),
        "crashlog": ("#94A3B8", (
            "Đang dọn crash log của {count} máy...",
            "Xóa log lỗi cho {count} máy. Chờ chút nhé!",
        )),
        "noota": ("#F59E0B", (
            "Đang nạp/gỡ profile chặn cập nhật cho {count} máy...",
            "Xử lý chặn Update iOS cho {count} máy...",
        )),
        "erase": ("#EF4444", (
            "ĐANG XÓA TOÀN BỘ DỮ LIỆU {count} MÁY. KHÔNG RÚT CÁP!",
        )),
        "shutdown": ("#F97316", (
            "Đang tắt nguồn {count} máy. Bật lại thủ công sau khi xong nhé!",
        )),
        "power": ("#FBBF24", (
            "Đang gửi lệnh khởi động lại {count} máy...",
        )),
    }

    # Trạng thái vẽ lại mắt mỗi khung hình để có hoạt ảnh riêng.
    ANIMATED_STATES = ("activate", "devmode", "crashlog", "noota", "erase", "shutdown", "backup")

    # Số giây giữ câu đùa sau khi người dùng bấm vào bot.
    POKE_HOLD_SECONDS = 3.0

    # Số khung hình giữa hai lần đổi câu (80 khung ~ 6.4 giây).
    ROTATE_EVERY_TICKS = 80

    POKE_LINES = (
        "Astro vẫn đang canh dàn máy cùng sếp!",
        "Hôm nay mình cùng phá kỷ lục sản lượng nhé!",
        "Nhớ uống nước nha sếp, phần máy móc để Astro lo!",
        "Tín hiệu USB ổn định. Tiếp tục chiến thôi!",
        "Cắm máy đúng cáp xịn là đỡ lỗi Not Trust hẳn đó!",
        "Đừng rút cáp giữa chừng kẻo Astro phải làm lại từ đầu.",
        "Kho A hay kho B gì Astro cũng cân được hết!",
        "Sản lượng hôm nay ngon hơn hôm qua rồi đó sếp!",
        "Máy nào chưa Tin Cậy thì bấm vào màn hình iPhone nhé.",
        "Astro không biết mệt, chỉ cần sếp giữ cáp chắc thôi!",
        "Chạy xong đợt này mình nghỉ tay một chút nha sếp.",
        "Gọi Astro khi cần, Astro trực 24/7 cùng dàn máy!",
    )

    def __init__(self, master):
        super().__init__(master, bg=COLOR_BG_DARK, cursor="hand2")
        self.state = "idle_empty"
        self.tick = 0
        self._bob = 0
        self._poke_index = 0
        self._context = {"count": 0, "progress": 0}
        self._variants = self.STATE_STYLES["idle_empty"][1]
        self._variant_index = 0
        self._last_text = ""
        self._poke_until = 0.0
        self.canvas = tk.Canvas(
            self,
            width=76,
            height=self.CANVAS_HEIGHT,
            bg=COLOR_BG_DARK,
            highlightthickness=0,
            cursor="hand2",
        )
        self.canvas.pack(side="left", padx=(2, 5))
        self.bubble = tk.Frame(self, bg=COLOR_PANEL_BG, highlightbackground=COLOR_CYAN_ACCENT, highlightthickness=1, cursor="hand2")
        self.bubble.pack(side="left", fill="x", expand=True, pady=3)
        self.status_dot = tk.Canvas(self.bubble, width=12, height=12, bg=COLOR_PANEL_BG, highlightthickness=0)
        self.status_dot.pack(side="left", padx=(8, 3))
        self.dot_id = self.status_dot.create_oval(2, 2, 10, 10, fill=COLOR_CYAN_ACCENT, outline="")
        self.message = tk.Label(self.bubble, text="", font=("Segoe UI", 8, "bold"), fg=COLOR_TEXT_MAIN, bg=COLOR_PANEL_BG, anchor="w")
        self.message.pack(side="left", fill="x", expand=True, padx=(2, 9), pady=6)
        self._draw_bot()
        for widget in (self, self.canvas, self.bubble, self.message, self.status_dot):
            widget.bind("<Button-1>", self._poke)
        self.set_state("idle_empty")
        self.after(80, self._animate_loop)

    def _draw_bot(self):
        c = self.canvas
        c.create_oval(26, 2, 50, 26, fill="#12375A", outline="", tags=("robot", "glow"))
        c.create_line(38, 9, 38, 4, fill="#CBD5E1", width=2, tags="robot")
        c.create_oval(35, 0, 41, 6, fill=COLOR_CYAN_ACCENT, outline="#E0F2FE", tags=("robot", "antenna"))
        c.create_oval(13, 13, 63, 47, fill="#EAF4FA", outline="#FFFFFF", width=2, tags="robot")
        c.create_oval(8, 22, 18, 37, fill="#CBD5E1", outline="#38BDF8", width=2, tags="robot")
        c.create_oval(58, 22, 68, 37, fill="#CBD5E1", outline="#38BDF8", width=2, tags="robot")
        c.create_oval(18, 17, 58, 42, fill="#08111F", outline="#64748B", width=1, tags="robot")
        c.create_arc(21, 19, 55, 36, start=35, extent=110, style="arc", outline="#334155", width=2, tags="robot")
        c.create_oval(25, 43, 34, 50, fill="#DDEBF3", outline="#94A3B8", tags="robot")
        c.create_oval(42, 43, 51, 50, fill="#DDEBF3", outline="#94A3B8", tags="robot")
        self._draw_eyes()
        c.move("robot", 0, self.BOT_Y_OFFSET)

    def _draw_eyes(self):
        c = self.canvas
        c.delete("eyes")
        color = self.STATE_STYLES[self.state][0]
        y = 29 + self.BOT_Y_OFFSET + self._bob
        if self.state in ("reboot", "power"):
            c.create_line(27, y, 33, y, fill=color, width=2, tags=("robot", "eyes"))
            c.create_line(43, y, 49, y, fill=color, width=2, tags=("robot", "eyes"))
        elif self.state == "devmode":
            pulse = 1 if self.tick % 6 < 3 else 0
            for x in (30, 46):
                r = 5 if pulse else 4
                c.create_oval(x - r, y - r, x + r, y + r, fill=color, outline="#CFFAFE", width=1, tags=("robot", "eyes"))
                c.create_oval(x - 2, y - 2, x + 2, y + 2, fill="#ECFEFF", outline="", tags=("robot", "eyes"))
        elif self.state == "crashlog":
            for x in (30, 46):
                c.create_line(x - 4, y, x + 4, y, fill=color, width=2, tags=("robot", "eyes"))
        elif self.state == "noota":
            for x in (30, 46):
                c.create_arc(x - 5, y - 5, x + 5, y + 5, start=200, extent=140, style="arc", outline=color, width=2, tags=("robot", "eyes"))
        elif self.state == "erase":
            for x in (30, 46):
                c.create_line(x - 4, y - 4, x + 4, y + 4, fill=color, width=2, tags=("robot", "eyes"))
                c.create_line(x - 4, y + 4, x + 4, y - 4, fill=color, width=2, tags=("robot", "eyes"))
        elif self.state == "shutdown":
            r = max(1, 4 - (self.tick % 20) // 6)
            for x in (30, 46):
                c.create_oval(x - r, y - r, x + r, y + r, fill=self._shade(color, 0.6), outline="", tags=("robot", "eyes"))
        elif self.state == "alert":
            for x in (30, 46):
                c.create_line(x, y - 4, x, y + 1, fill=color, width=2, tags=("robot", "eyes"))
                c.create_oval(x - 1, y + 4, x + 1, y + 6, fill=color, outline="", tags=("robot", "eyes"))
        elif self.state == "celebrate":
            for x in (30, 46):
                pts = []
                for i in range(10):
                    a = -math.pi / 2 + i * math.pi / 5
                    r = 5 if i % 2 == 0 else 2
                    pts.extend((x + math.cos(a) * r, y + math.sin(a) * r))
                c.create_polygon(pts, fill=color, outline="#FFF7AE", tags=("robot", "eyes"))
        elif self.state == "activate":
            pulse = 1 if self.tick % 8 < 5 else 0
            # Halo ngoài lớn, lõi trắng sáng mạnh + viền vàng để mắt nổi bật rõ trên visor tối.
            halo = "#F5F3FF" if pulse else "#C4B5FD"
            core = "#FFFFFF" if pulse else "#EDE9FE"
            ring = "#FDE68A" if pulse else "#A78BFA"
            for x in (30, 46):
                c.create_oval(x - 9, y - 9, x + 9, y + 9, fill=halo, outline=ring, width=2, tags=("robot", "eyes"))
                c.create_oval(x - 5, y - 5, x + 5, y + 5, fill=color, outline="#FFFFFF", width=1, tags=("robot", "eyes"))
                c.create_oval(x - 2, y - 2, x + 2, y + 2, fill=core, outline="", tags=("robot", "eyes"))
        elif self.state in ("idle_ready", "backup", "install"):
            c.create_arc(25, y - 3, 35, y + 6, start=20, extent=140, style="arc", outline=color, width=2, tags=("robot", "eyes"))
            c.create_arc(41, y - 3, 51, y + 6, start=20, extent=140, style="arc", outline=color, width=2, tags=("robot", "eyes"))
        elif self.state == "restore":
            c.create_line(25, y - 3, 33, y, 25, y + 3, fill=color, width=2, tags=("robot", "eyes"))
            c.create_line(51, y - 3, 43, y, 51, y + 3, fill=color, width=2, tags=("robot", "eyes"))
        else:
            c.create_oval(27, y - 4, 33, y + 4, fill=color, outline="#BAE6FD", tags=("robot", "eyes"))
            c.create_oval(43, y - 4, 49, y + 4, fill=color, outline="#BAE6FD", tags=("robot", "eyes"))

    def set_state(self, state, count=None, progress=None, message=None):
        if state not in self.STATE_STYLES:
            state = "idle_empty"
        if count is not None:
            self._context["count"] = count
        if progress is not None:
            self._context["progress"] = progress
        changed = state != self.state
        self.state = state
        color, variants = self.STATE_STYLES[state]
        self._variants = variants
        if changed:
            self._variant_index = 0
            self._poke_until = 0.0
        if message is not None:
            text = message
        elif not changed and time.time() < self._poke_until:
            # Đang giữ câu đùa sau khi người dùng bấm, không để vòng refresh ghi đè.
            text = self._last_text or variants[0].format(**self._context)
        else:
            self._variant_index %= len(variants)
            text = variants[self._variant_index].format(**self._context)
        self._last_text = text
        self.message.config(text=text, fg=color if state in ("alert", "celebrate", "erase") else COLOR_TEXT_MAIN)
        self.bubble.config(highlightbackground=color)
        self.status_dot.itemconfigure(self.dot_id, fill=color)
        self.canvas.itemconfigure("antenna", fill=color)
        self.canvas.itemconfigure("glow", fill=self._shade(color, 0.28))
        if changed:
            self.canvas.delete("spark")
            self.canvas.delete("fx")
            self._draw_eyes()

    def _shade(self, color, factor):
        values = [int(color[i:i + 2], 16) for i in (1, 3, 5)]
        return "#" + "".join(f"{max(0, min(255, int(v * factor))):02X}" for v in values)

    def _rotate_message(self):
        """Đổi sang câu khác của cùng trạng thái để lời thoại bớt lặp."""
        if not hasattr(self, "message") or not self.winfo_exists():
            return
        if time.time() < self._poke_until:
            return
        if len(self._variants) < 2:
            return
        self._variant_index = (self._variant_index + 1) % len(self._variants)
        color = self.STATE_STYLES[self.state][0]
        text = self._variants[self._variant_index].format(**self._context)
        self._last_text = text
        self.message.config(text=text, fg=color if self.state in ("alert", "celebrate", "erase") else COLOR_TEXT_MAIN)

    def _poke(self, _event=None):
        self._poke_index = (self._poke_index + 1) % len(self.POKE_LINES)
        self._poke_until = time.time() + self.POKE_HOLD_SECONDS
        self.set_state(self.state, message=self.POKE_LINES[self._poke_index])
        self.canvas.move("robot", 0, -3)
        self._bob -= 3

    def _animate_loop(self):
        if not self.winfo_exists():
            return
        self.tick += 1
        target = round(math.sin(self.tick / 5) * 4)
        delta = target - self._bob
        if delta:
            self.canvas.move("robot", 0, delta)
            self._bob = target
        if self.state in getattr(self, "ANIMATED_STATES", ()):
            # Vẽ lại mắt mỗi khung hình để mỗi thao tác có hoạt ảnh riêng.
            self._draw_eyes()
            self._draw_state_effect()
            if self.state == "activate":
                self._draw_electric_sparks()
        elif self.tick % 42 == 0 and self.state in ("idle_empty", "idle_ready"):
            self.canvas.itemconfigure("eyes", state="hidden")
            self.after(120, lambda: self.canvas.itemconfigure("eyes", state="normal") if self.winfo_exists() else None)
        rotate_every = getattr(self, "ROTATE_EVERY_TICKS", 0)
        if rotate_every and self.tick % rotate_every == 0:
            self._rotate_message()
        color = self.STATE_STYLES[self.state][0]
        self.status_dot.itemconfigure(self.dot_id, fill=color if self.tick % 10 < 7 else self._shade(color, 0.55))
        self.after(80, self._animate_loop)

    def _draw_state_effect(self):
        """Hiệu ứng phụ theo trạng thái, vẽ thuần hình học để giữ zero-pip."""
        c = self.canvas
        c.delete("fx")
        color = self.STATE_STYLES[self.state][0]
        y = 29 + self.BOT_Y_OFFSET + self._bob
        if self.state == "devmode":
            r = 16 + (self.tick % 8)
            c.create_oval(38 - r, y - r, 38 + r, y + r, outline=self._shade(color, 0.6), width=1, tags=("robot", "fx"))
        elif self.state == "crashlog":
            x = 18 + (self.tick % 16) * 2
            c.create_line(x, 15 + self.BOT_Y_OFFSET + self._bob, x, 45 + self.BOT_Y_OFFSET + self._bob, fill=color, width=2, tags=("robot", "fx"))
        elif self.state == "noota":
            pad = 2 if self.tick % 8 < 5 else 0
            c.create_arc(22 - pad, y - 12 - pad, 54 + pad, y + 12 + pad, start=200, extent=140, style="arc", outline=color, width=2, tags=("robot", "fx"))
        elif self.state == "erase":
            pad = 0 if self.tick % 6 < 4 else 2
            c.create_rectangle(16 + pad, y - 13 + pad, 60 - pad, y + 13 - pad, outline=color, width=2, tags=("robot", "fx"))
        elif self.state == "shutdown":
            dim = 0.35 + 0.65 * max(0.0, math.sin(self.tick / 18))
            c.create_oval(13, 13, 63, 47, outline=self._shade(color, dim), width=2, tags=("robot", "fx"))
        elif self.state == "backup":
            for i in range(3):
                if (self.tick + i) % 6 < 3:
                    px = 20 + i * 8
                    c.create_oval(px - 2, y - 21, px + 2, y - 17, fill=color, outline="", tags=("robot", "fx"))

    def _draw_electric_sparks(self):
        """Tia lửa điện ngắn, sắc nét bằng hình học xác định để giữ zero-pip."""
        c = self.canvas
        c.delete("spark")
        base_color = self.STATE_STYLES["activate"][0]
        sparks = (
            ((12, 16, 19, 9, 25, 14), 0),
            ((59, 9, 66, 16, 62, 23), 1),
            ((30, 9, 38, 1, 46, 9), 2),
        )
        for points, phase in sparks:
            if (self.tick + phase) % 3 == 0:
                color = "#FDE68A" if phase == 2 else base_color
                c.create_line(*points, fill=color, width=2, tags=("robot", "spark"))
                c.create_oval(points[0] - 2, points[1] - 2, points[0] + 2, points[1] + 2, fill="#FFF7AE", outline="", tags=("robot", "spark"))
        c.move("spark", 0, self.BOT_Y_OFFSET + self._bob)

# ================== MAIN APP (BB MANAGER PRO) ==================
class App(tk.Tk):
    def _bind_context_menu(self, widget):
        menu = tk.Menu(widget, tearoff=0)
        menu.add_command(label="Cut", command=lambda: widget.event_generate("<<Cut>>"))
        menu.add_command(label="Copy", command=lambda: widget.event_generate("<<Copy>>"))
        menu.add_command(label="Paste", command=lambda: widget.event_generate("<<Paste>>"))
        menu.add_separator()
        menu.add_command(label="Select All", command=lambda: widget.select_range(0, 'end'))
        def show_menu(e):
            if str(widget.cget("state")) != "disabled":
                widget.focus_set()
                menu.tk_popup(e.x_root, e.y_root)
        widget.bind("<Button-3>", show_menu)

    def __init__(self):
        super().__init__()

        self._ui_thread_id = threading.get_ident()
        self.ui_queue = queue.Queue()
        self.operations = OperationRegistry()
        self.reboot_tracker = RebootTracker()
        self._reboot_hidden_cards = set()
        self.process_runner = PROCESS_RUNNER
        self.log_file_lock = threading.Lock()
        self.log_file_path = os.path.join(
            LOGS_DIR,
            datetime.now().strftime("tiktool-%Y%m%d-%H%M%S.log"),
        )
        self.configure(bg=COLOR_BG_DARK)

        self.title("TIKTOK PRO - FULL RESTORE & LANGUAGE ENGINE")
        self.geometry("1300x940")
        self.minsize(1180, 820)

        self.rows = {}
        self.lock = threading.Lock()
        self.last_json_mtime = 0
        self.pending_restore_map = []
        self.current_mode = "RESTORE"
        self.licensed = True
        self.restore_done_count = 0  # Bộ đếm restore thành công trong phiên
        self._restore_batch_moved_count = 0  # Worker cập nhật ngay, không chờ UI queue
        self.daily_restore_date = datetime.now().strftime("%Y-%m-%d")
        self.daily_restore_count = 0  # Bộ đếm nick đã restore trong ngày
        self.hourly_restore_stats = HourlyRestoreStats(self.daily_restore_date, {})
        self._last_progress_log = {}  # Lưu % log gần nhất cho mỗi UDID để chống nghẽn log
        self._backup_name_counters = {}  # Đếm STT thư mục backup độc lập cho từng kho
        self._poll_lock = threading.Lock()
        self._poll_sync_pending = False
        self._poll_latest = None
        self._grid_cols = 4  # Số cột thẻ thiết bị tối thiểu 4 (tự động co giãn theo kích thước cửa sổ)

        # Variables
        self.var_lang_locale = tk.StringVar(value=DEFAULT_SETTINGS["langLocale"])
        self.var_set_lang_after_active = tk.BooleanVar(value=DEFAULT_SETTINGS["setLangAfterActive"])
        self.var_auto_activate_after_restore = tk.BooleanVar(value=DEFAULT_SETTINGS["autoActivateAfterRestore"])
        self.var_auto_webclip_after_restore = tk.BooleanVar(value=DEFAULT_SETTINGS["autoWebclipAfterRestore"])
        self.var_auto_block_update_after_restore = tk.BooleanVar(value=DEFAULT_SETTINGS["autoBlockUpdateAfterRestore"])
        self.var_auto_reboot_ios27 = tk.BooleanVar(value=DEFAULT_SETTINGS["autoRebootIos27"])
        self.var_active_store = tk.StringVar(value="A")  # Kho nguồn: A hoặc B
        self.var_custom_webclip_link = tk.StringVar(value=DEFAULT_SETTINGS["customWebclipLink"])
        self.var_custom_webclip_link2 = tk.StringVar(value=DEFAULT_SETTINGS["customWebclipLink2"])
        self.var_show_extra_tabs = tk.BooleanVar(value=DEFAULT_SETTINGS["showBackupIpaTabs"])  # Ẩn/hiện tab Sao Lưu & Cài IPA

        # Theo dõi các tiến trình đang thực hiện để cảnh báo khi tắt app
        self.active_restores = set()
        self._restore_device_absent_since = {}
        self.active_backups = set()
        self.active_activates = set()
        self.auto_activate_queue = []
        self.auto_activate_batch_active = False
        self._pending_restore_reboot_ios27 = []
        self.protocol("WM_DELETE_WINDOW", self._on_app_close)

        self._enable_dark_titlebar()
        self._setup_style()
        self._setup_ui()
        self._load_initial_settings()  # Load settings.json NGAY LẬP TỨC trước khi timer nào chạy
        self.log("SYSTEM", "Bản quyền TikTok Pro đã được kích hoạt thành công.")
        self.after(50, self._drain_ui_queue)
        self._start_json_sync_loop()
        self._start_polling()

    def _enable_dark_titlebar(self):
        try:
            import ctypes
            hwnd = ctypes.windll.user32.GetParent(self.winfo_id())
            value = ctypes.c_int(2)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(value), ctypes.sizeof(value))
        except Exception:
            pass

    def _setup_style(self):
        style = ttk.Style()
        style.theme_use("clam")
        style.configure("WinXP.Horizontal.TProgressbar", troughcolor=COLOR_INNER_DARK, background=COLOR_CYAN_MAIN, borderwidth=0, relief="flat", thickness=6)
        style.configure("Vertical.TScrollbar", background=COLOR_DISABLED, troughcolor=COLOR_BG_DARK, bordercolor=COLOR_WHITE_BORDER, arrowcolor=COLOR_TEXT_MUTED)
        style.map("Vertical.TScrollbar", background=[('active', COLOR_BORDER_LIGHT)])

    def _setup_ui(self):
        # 1. TOP BRANDING & CONTROLS PANEL (Sleek Compact Surface)
        top_card = tk.Frame(self, bg=COLOR_PANEL_BG, highlightbackground=COLOR_WHITE_BORDER, highlightthickness=1)
        top_card.pack(fill="x", side="top", padx=10, pady=(3, 2))

        # --- HÀNG 1: LOGO + NGÔN NGỮ + KÍCH HOẠT THIẾT BỊ ---
        row1 = tk.Frame(top_card, bg=COLOR_PANEL_BG)
        row1.pack(fill="x", padx=8, pady=(3, 2))

        # Logo TikTok Pro
        btn_logo = GradientButton(
            row1,
            text="TikTok Pro",
            width=92,
            height=30,
            radius=6,
            stops=[(0.0, "#2563EB"), (1.0, "#1D4ED8")],
            hover_stops=[(0.0, "#3B82F6"), (1.0, "#2563EB")],
            border_color="#3B82F6",
            font=("Segoe UI", 9, "bold")
        )
        btn_logo.pack(side="left", padx=(0, 8))

        # Cấu hình ngôn ngữ
        box_lang = tk.Frame(row1, bg=COLOR_PANEL_BG)
        box_lang.pack(side="left", padx=(0, 8))

        lbl_lang_ic = tk.Label(box_lang, text=Icons.GLOBE, font=(FONT_MDL2, 9), fg=COLOR_CYAN_ACCENT, bg=COLOR_PANEL_BG)
        lbl_lang_ic.pack(side="left", padx=(0, 3))

        lbl_lang_title = tk.Label(box_lang, text="Ngôn ngữ:", font=("Segoe UI", 9, "bold"), fg=COLOR_TEXT_MUTED, bg=COLOR_PANEL_BG)
        lbl_lang_title.pack(side="left", padx=(0, 4))

        self.lbl_current_lang = tk.Label(box_lang, text=f"[{self.var_lang_locale.get()}]", font=("Consolas", 8, "bold"), fg=COLOR_CYAN_ACCENT, bg=COLOR_SUB_BG, highlightbackground=COLOR_BORDER_LIGHT, highlightthickness=1)
        self.lbl_current_lang.pack(side="left", padx=(0, 4), ipady=2, ipadx=5)

        btn_change_lang = tk.Button(box_lang, text=f"{Icons.GEAR}  Popup", font=("Segoe UI", 8, "bold"), bg=COLOR_BTN_ELEVATED, activebackground=COLOR_WHITE_BORDER, fg=COLOR_TEXT_MAIN, relief="flat", bd=0, cursor="hand2", highlightbackground=COLOR_BORDER_LIGHT, highlightthickness=1, command=self.open_lang_popup)
        btn_change_lang.pack(side="left", padx=(0, 3), ipady=2, ipadx=6)

        btn_only_set_lang = tk.Button(box_lang, text=f"{Icons.REFRESH}  Đổi lệnh", font=("Segoe UI", 8, "bold"), bg=COLOR_BTN_ELEVATED, activebackground=COLOR_WHITE_BORDER, fg=COLOR_TEXT_MAIN, relief="flat", bd=0, cursor="hand2", highlightbackground=COLOR_BORDER_LIGHT, highlightthickness=1, command=self.set_language_locale_all)
        btn_only_set_lang.pack(side="left", ipady=2, ipadx=6)

        # Cụm Kích hoạt thiết bị
        box_act = tk.Frame(row1, bg=COLOR_PANEL_BG)
        box_act.pack(side="left", padx=(8, 0))

        btn_batch_activate = GradientButton(
            box_act,
            text=f"{Icons.LIGHTNING}  BATCH ACTIVATE (ALL)",
            width=215,
            height=30,
            radius=6,
            stops=[(0.0, "#059669"), (1.0, "#0D9488")],
            hover_stops=[(0.0, "#10B981"), (1.0, "#14B8A6")],
            border_color="#34D399",
            font=("Segoe UI", 9, "bold"),
            command=self.batch_activate_all
        )
        btn_batch_activate.pack(side="left", padx=(0, 6))

        chk_lang_after_active = tk.Checkbutton(
            box_act,
            text=f"{Icons.KEY}  Đặt ngôn ngữ sau Active",
            font=("Segoe UI", 8, "bold"),
            fg=COLOR_TEXT_MAIN,
            bg=COLOR_PANEL_BG,
            selectcolor=COLOR_SUB_BG,
            activebackground=COLOR_PANEL_BG,
            activeforeground=COLOR_TEXT_WHITE,
            variable=self.var_set_lang_after_active,
            command=self._save_settings_from_ui
        )
        chk_lang_after_active.pack(side="left", padx=(0, 6))

        # Badge luồng bên phải
        flow_badge = tk.Frame(row1, bg=COLOR_SUB_BG, highlightbackground=COLOR_BORDER_LIGHT, highlightthickness=1)
        flow_badge.pack(side="right")

        # Nút bật/tắt hiển thị Tab Sao Lưu & Cài IPA (thu gọn giao diện khi chỉ dùng Restore)
        self.btn_toggle_extra_tabs = tk.Button(
            row1,
            text=f"{Icons.GEAR}  Tab phụ: Hiện",
            font=("Segoe UI", 8, "bold"),
            bg=COLOR_BTN_ELEVATED,
            activebackground=COLOR_WHITE_BORDER,
            fg=COLOR_TEXT_MAIN,
            relief="flat",
            bd=0,
            cursor="hand2",
            highlightbackground=COLOR_BORDER_LIGHT,
            highlightthickness=1,
            command=self._toggle_extra_tabs
        )
        self.btn_toggle_extra_tabs.pack(side="right", padx=(0, 8), ipady=2, ipadx=6)

        lbl_f1 = tk.Label(flow_badge, text="Activate", font=("Consolas", 8, "bold"), fg=COLOR_EMERALD_ACCENT, bg=COLOR_SUB_BG)
        lbl_f1.pack(side="left", padx=(6, 2), pady=2)
        lbl_farr1 = tk.Label(flow_badge, text=Icons.ARROW_RIGHT, font=(FONT_MDL2, 8), fg=COLOR_TEXT_DIM, bg=COLOR_SUB_BG)
        lbl_farr1.pack(side="left", pady=2)
        lbl_f2 = tk.Label(flow_badge, text="Skip Setup", font=("Consolas", 8, "bold"), fg=COLOR_CYAN_ACCENT, bg=COLOR_SUB_BG)
        lbl_f2.pack(side="left", padx=2, pady=2)
        lbl_farr2 = tk.Label(flow_badge, text=Icons.ARROW_RIGHT, font=(FONT_MDL2, 8), fg=COLOR_TEXT_DIM, bg=COLOR_SUB_BG)
        lbl_farr2.pack(side="left", pady=2)
        lbl_f3 = tk.Label(flow_badge, text="Set Lang", font=("Consolas", 8, "bold"), fg=COLOR_EMERALD_ACCENT, bg=COLOR_SUB_BG)
        lbl_f3.pack(side="left", padx=(2, 6), pady=2)

        # --- HÀNG 2: TẠO WEB APP (COMPACT) ---
        row2 = tk.Frame(top_card, bg=COLOR_PANEL_BG)
        row2.pack(fill="x", padx=8, pady=(2, 4))

        lbl_web_ic = tk.Label(row2, text=Icons.GLOBE, font=(FONT_MDL2, 9), fg=COLOR_CYAN_ACCENT, bg=COLOR_PANEL_BG)
        lbl_web_ic.pack(side="left", padx=(0, 3))

        lbl_web_title = tk.Label(row2, text="WEB APP:", font=("Segoe UI", 9, "bold"), fg=COLOR_TEXT_WHITE, bg=COLOR_PANEL_BG)
        lbl_web_title.pack(side="left", padx=(0, 4))

        for title, variable in (
            ("Link 1:", self.var_custom_webclip_link),
            ("Link 2:", self.var_custom_webclip_link2),
        ):
            tk.Label(row2, text=title, font=("Segoe UI", 8, "bold"), fg=COLOR_TEXT_MUTED, bg=COLOR_PANEL_BG).pack(
                side="left", padx=(0, 3)
            )
            box_link = tk.Frame(row2, bg=COLOR_SUB_BG, highlightbackground=COLOR_BORDER_LIGHT, highlightthickness=1)
            box_link.pack(side="left", padx=(0, 6))
            entry = tk.Entry(
                box_link,
                textvariable=variable,
                font=("Consolas", 9),
                fg=COLOR_TEXT_MAIN,
                bg=COLOR_SUB_BG,
                insertbackground=COLOR_CYAN_ACCENT,
                selectbackground=COLOR_CYAN_MAIN,
                selectforeground="#FFFFFF",
                relief="flat",
                bd=0,
                width=28,
            )
            entry.pack(side="left", padx=4, pady=2)
            self._bind_context_menu(entry)

        btn_create_webapp = GradientButton(
            row2,
            text=f"{Icons.ROCKET}  Tạo Web App",
            width=130,
            height=28,
            radius=6,
            stops=[(0.0, "#0284C7"), (1.0, "#0369A1")],
            hover_stops=[(0.0, "#38BDF8"), (1.0, "#0284C7")],
            border_color=COLOR_CYAN_ACCENT,
            font=("Segoe UI", 8, "bold"),
            command=self.create_custom_webclip_all
        )
        btn_create_webapp.pack(side="left", padx=(0, 8))

        btn_tt_appstore = tk.Button(
            row2,
            text=f"{Icons.PHONE}  TikTok",
            font=("Segoe UI", 8, "bold"),
            bg=COLOR_BTN_ELEVATED,
            activebackground=COLOR_WHITE_BORDER,
            fg=COLOR_TEXT_MAIN,
            relief="flat",
            bd=0,
            cursor="hand2",
            highlightbackground=COLOR_BORDER_LIGHT,
            highlightthickness=1,
            command=self.install_tiktok_webclip_all
        )
        btn_tt_appstore.pack(side="left", padx=(0, 5), ipady=2, ipadx=6)

        btn_ttlite_appstore = tk.Button(
            row2,
            text=f"{Icons.LIGHTNING}  TikTok Lite",
            font=("Segoe UI", 8, "bold"),
            bg=COLOR_BTN_ELEVATED,
            activebackground=COLOR_WHITE_BORDER,
            fg=COLOR_TEXT_MAIN,
            relief="flat",
            bd=0,
            cursor="hand2",
            highlightbackground=COLOR_BORDER_LIGHT,
            highlightthickness=1,
            command=self.install_tiktok_lite_webclip_all
        )
        btn_ttlite_appstore.pack(side="left", ipady=2, ipadx=6)

        btn_ttpro_appstore = tk.Button(
            row2,
            text=f"{Icons.PHONE}  TikTok Pro",
            font=("Segoe UI", 8, "bold"),
            bg=COLOR_BTN_ELEVATED,
            activebackground=COLOR_WHITE_BORDER,
            fg=COLOR_TEXT_MAIN,
            relief="flat",
            bd=0,
            cursor="hand2",
            highlightbackground=COLOR_BORDER_LIGHT,
            highlightthickness=1,
            command=self.install_tiktok_pro_webclip_all,
        )
        btn_ttpro_appstore.pack(side="left", padx=(5, 0), ipady=2, ipadx=6)

        # 2. KHUNG CHUYỂN TAB & CẤU HÌNH (RESTORE & BACKUP) - NỀN NỔI BẬT NÂNG CAO
        self.frame_tab_section = tk.Frame(self, bg=COLOR_KHO_BG, highlightbackground=COLOR_KHO_BORDER, highlightthickness=1)
        self.frame_tab_section.pack(fill="x", padx=10, pady=(1, 2))

        # Thanh nút bấm Tab
        self.frame_tab_control = tk.Frame(self.frame_tab_section, bg=COLOR_KHO_INNER)
        self.frame_tab_control.pack(fill="x", padx=3, pady=(2, 1))

        self.btn_tab_restore = tk.Button(self.frame_tab_control, text=f"{Icons.REFRESH}  KHÔI PHỤC (RESTORE PRO)", font=("Segoe UI", 9, "bold"), bg=COLOR_BLUE_MAIN, activebackground="#1D4ED8", fg="#FFFFFF", relief="flat", bd=0, command=self._switch_to_restore, cursor="hand2")
        self.btn_tab_restore.pack(side="left", padx=(0, 3), ipady=3, expand=True, fill="x")

        self.btn_tab_backup = tk.Button(self.frame_tab_control, text=f"{Icons.SAVE}  SAO LƯU (BACKUP)", font=("Segoe UI", 9, "bold"), bg=COLOR_DISABLED, fg=COLOR_TEXT_MUTED, relief="flat", bd=0, command=self._switch_to_backup, cursor="hand2")
        self.btn_tab_backup.pack(side="left", padx=(0, 3), ipady=3, expand=True, fill="x")

        self.btn_tab_ipa = tk.Button(self.frame_tab_control, text=f"{Icons.PACKAGE}  CÀI IPA", font=("Segoe UI", 9, "bold"), bg=COLOR_DISABLED, fg=COLOR_TEXT_MUTED, relief="flat", bd=0, command=self._switch_to_ipa, cursor="hand2")
        self.btn_tab_ipa.pack(side="left", ipady=3, expand=True, fill="x")

        # Nội dung panel bên trong
        self.panel_content = tk.Frame(self.frame_tab_section, bg=COLOR_KHO_BG)
        self.panel_content.pack(fill="x", padx=4, pady=(1, 3))

        self.frame_restore_panel = tk.Frame(self.panel_content, bg=COLOR_KHO_BG)
        self.frame_backup_panel = tk.Frame(self.panel_content, bg=COLOR_KHO_BG)
        self.frame_ipa_panel = tk.Frame(self.panel_content, bg=COLOR_KHO_BG)

        self._setup_restore_panel()
        self._setup_backup_panel()
        self._setup_ipa_panel()
        self._switch_to_restore()

        # 3. CONTAINER GIỮA (LƯỚI THIẾT BỊ KẾT NỐI / BẢNG PHÂN BỔ)
        self.middle_container = tk.Frame(self, bg=COLOR_BG_DARK)
        self.middle_container.pack(fill="both", expand=True, padx=10, pady=(1, 2))

        # 3A. KHUNG THIẾT BỊ KẾT NỐI
        self.frame_dev_zone = tk.Frame(self.middle_container, bg=COLOR_BG_DARK)
        self.frame_dev_zone.pack(fill="both", expand=True)

        dev_title_bar = tk.Frame(self.frame_dev_zone, bg=COLOR_BG_DARK)
        dev_title_bar.pack(fill="x", padx=2, pady=(0, 3))

        # Cụm BỘ ĐẾM KHO ƯU TIÊN NỔI BẬT (TỔNG KHO, ĐÃ CHUYỂN, CÒN LẠI)
        right_stat_bar = tk.Frame(dev_title_bar, bg=COLOR_BG_DARK)
        right_stat_bar.pack(side="right", padx=4, pady=1)

        # 1. Thẻ TỔNG KHO
        card_tk = tk.Frame(right_stat_bar, bg=COLOR_PANEL_BG, highlightbackground=COLOR_BORDER_LIGHT, highlightthickness=1)
        card_tk.pack(side="left", padx=3, pady=1)
        lbl_c1_t = tk.Label(card_tk, text="Tổng kho:", font=("Segoe UI", 8, "bold"), fg=COLOR_TEXT_MUTED, bg=COLOR_PANEL_BG)
        lbl_c1_t.pack(side="left", padx=(6, 3), pady=2)
        self.lbl_stat_tong_kho = tk.Label(card_tk, text="0", font=("Segoe UI", 12, "bold"), fg=COLOR_TEXT_WHITE, bg=COLOR_PANEL_BG)
        self.lbl_stat_tong_kho.pack(side="left", padx=(0, 6), pady=2)

        # 2. Thẻ ĐÃ CHUYỂN
        card_dc = tk.Frame(right_stat_bar, bg=COLOR_PANEL_BG, highlightbackground="#047857", highlightthickness=1)
        card_dc.pack(side="left", padx=3, pady=1)
        lbl_c2_t = tk.Label(card_dc, text="Đã chuyển:", font=("Segoe UI", 8, "bold"), fg=COLOR_EMERALD_ACCENT, bg=COLOR_PANEL_BG)
        lbl_c2_t.pack(side="left", padx=(6, 3), pady=2)
        self.lbl_stat_da_chuyen = tk.Label(card_dc, text="0", font=("Segoe UI", 12, "bold"), fg=COLOR_EMERALD_ACCENT, bg=COLOR_PANEL_BG)
        self.lbl_stat_da_chuyen.pack(side="left", padx=(0, 6), pady=2)

        # 3. Thẻ CÒN LẠI
        card_cl = tk.Frame(right_stat_bar, bg=COLOR_PANEL_BG, highlightbackground=COLOR_BORDER_LIGHT, highlightthickness=1)
        card_cl.pack(side="left", padx=3, pady=1)
        lbl_c3_t = tk.Label(card_cl, text="Còn lại:", font=("Segoe UI", 8, "bold"), fg=COLOR_TEXT_MUTED, bg=COLOR_PANEL_BG)
        lbl_c3_t.pack(side="left", padx=(6, 3), pady=2)
        self.lbl_stat_con_lai = tk.Label(card_cl, text="0", font=("Segoe UI", 12, "bold"), fg=COLOR_CYAN_ACCENT, bg=COLOR_PANEL_BG)
        self.lbl_stat_con_lai.pack(side="left", padx=(0, 6), pady=2)

        # Nút Reset nhanh cho bộ đếm chuyển
        btn_reset_cnt = tk.Button(right_stat_bar, text=Icons.REFRESH, font=(FONT_MDL2, 8), fg=COLOR_TEXT_MUTED, bg=COLOR_BTN_ELEVATED, activebackground=COLOR_WHITE_BORDER, activeforeground=COLOR_TEXT_WHITE, relief="flat", bd=0, cursor="hand2", highlightbackground=COLOR_BORDER_LIGHT, highlightthickness=1, command=self._reset_restore_counter)
        btn_reset_cnt.pack(side="left", padx=(3, 2), ipady=1, ipadx=4)

        # Cụm đánh giá sản lượng theo khung giờ cố định và tổng trong ngày
        perf_theme = performance_card_theme()
        daily_stat_bar = tk.Frame(dev_title_bar, bg=COLOR_BG_DARK)
        daily_stat_bar.pack(side="left", padx=4, pady=1)

        card_daily = tk.Frame(
            daily_stat_bar,
            bg=perf_theme["surface"],
            highlightbackground="#0E7490",
            highlightthickness=1,
        )
        card_daily.pack(padx=2, pady=1)
        self.card_hourly_performance = card_daily
        card_daily.bind("<Enter>", lambda _e: card_daily.config(highlightbackground=perf_theme["cyan"]))
        card_daily.bind("<Leave>", lambda _e: card_daily.config(highlightbackground="#0E7490"))

        hourly_row = tk.Frame(card_daily, bg=perf_theme["surface"])
        hourly_row.pack(fill="x", padx=(7, 6), pady=(3, 1))

        self.perf_dot = tk.Canvas(
            hourly_row,
            width=5,
            height=5,
            bg=perf_theme["surface"],
            highlightthickness=0,
            bd=0,
        )
        self.perf_dot.create_oval(0, 0, 5, 5, fill=perf_theme["cyan"], outline="")
        self.perf_dot.pack(side="left", padx=(0, 3))

        tk.Label(
            hourly_row,
            text="HIỆU SUẤT",
            font=("Segoe UI", 7, "bold"),
            fg="#94A3B8",
            bg=perf_theme["surface"],
        ).pack(side="left", padx=(0, 4))
        self.lbl_stat_hour_window = tk.Label(
            hourly_row,
            text="00:00–00:59",
            font=("Consolas", 8, "bold"),
            fg=perf_theme["cyan"],
            bg=perf_theme["surface"],
            padx=0,
            pady=0,
        )
        self.lbl_stat_hour_window.pack(side="left", padx=(0, 6))
        self.lbl_stat_hour_count = tk.Label(
            hourly_row,
            text="0 máy",
            font=("Consolas", 9, "bold"),
            fg=COLOR_TEXT_WHITE,
            bg=perf_theme["surface"],
        )
        self.lbl_stat_hour_count.pack(side="left", padx=(0, 4))
        self.rating_box = tk.Frame(
            hourly_row,
            bg=perf_theme["surface"],
            highlightthickness=0,
            bd=0,
        )
        rating_box = self.rating_box
        rating_box.pack(side="left", padx=(0, 2))
        self.lbl_stat_hour_rating = tk.Label(
            rating_box,
            text="★",
            font=("Segoe UI Symbol", 11, "bold"),
            fg=perf_theme["amber"],
            bg=perf_theme["surface"],
            padx=0,
            pady=0,
        )
        self.lbl_stat_hour_rating.pack(side="left")
        self.lbl_stat_hour_rating_empty = tk.Label(
            rating_box,
            text="☆☆☆☆",
            font=("Segoe UI Symbol", 11, "bold"),
            fg="#64748B",
            bg=perf_theme["surface"],
            padx=0,
            pady=0,
        )
        self.lbl_stat_hour_rating_empty.pack(side="left")

        daily_row = tk.Frame(card_daily, bg=perf_theme["surface"])
        daily_row.pack(fill="x", padx=(7, 6), pady=(1, 3))
        self.lbl_stat_daily_restore = tk.Label(
            daily_row,
            text="Tổng hôm nay:",
            font=("Segoe UI", 8, "bold"),
            fg="#CBD5E1",
            bg=perf_theme["surface"],
        )
        self.lbl_stat_daily_restore.pack(side="left", padx=(0, 3))

        daily_value_box = tk.Frame(
            daily_row,
            bg="#2C2508",
            highlightbackground=perf_theme["amber"],
            highlightthickness=1,
        )
        daily_value_box.pack(side="left", padx=(0, 6))
        self.lbl_stat_daily_restore_value = tk.Label(
            daily_value_box,
            text=str(self.daily_restore_count),
            font=("Segoe UI", 14, "bold"),
            fg=perf_theme["amber"],
            bg="#2C2508",
            padx=4,
            pady=0,
        )
        self.lbl_stat_daily_restore_value.pack()

        def _on_val_box_enter(_e):
            daily_value_box.config(highlightbackground="#FDE047")
        def _on_val_box_leave(_e):
            daily_value_box.config(highlightbackground=perf_theme["amber"])
        daily_value_box.bind("<Enter>", _on_val_box_enter)
        daily_value_box.bind("<Leave>", _on_val_box_leave)
        self.lbl_stat_daily_restore_value.bind("<Enter>", _on_val_box_enter)
        self.lbl_stat_daily_restore_value.bind("<Leave>", _on_val_box_leave)

        btn_history = tk.Button(
            daily_row,
            text="Chi tiết",
            font=("Segoe UI", 8, "bold"),
            fg=perf_theme["cyan"],
            bg=perf_theme["surface"],
            activebackground=perf_theme["surface"],
            activeforeground="#7DD3FC",
            relief="flat",
            bd=0,
            cursor="hand2",
            command=self._show_hourly_restore_history,
        )
        btn_history.pack(side="left", padx=(0, 3), ipadx=2)
        btn_history.bind("<Enter>", lambda _e: btn_history.config(fg="#7DD3FC"))
        btn_history.bind("<Leave>", lambda _e: btn_history.config(fg=perf_theme["cyan"]))

        btn_reset_daily = tk.Button(
            daily_row,
            text=Icons.REFRESH,
            font=(FONT_MDL2, 8),
            fg=perf_theme["muted"],
            bg=perf_theme["surface"],
            activebackground=perf_theme["surface"],
            activeforeground=COLOR_TEXT_WHITE,
            relief="flat",
            bd=0,
            cursor="hand2",
            highlightthickness=0,
            command=self._confirm_reset_daily_restore_counter
        )
        btn_reset_daily.pack(side="left", padx=(0, 1), ipadx=2)
        btn_reset_daily.bind("<Enter>", lambda _e: btn_reset_daily.config(fg="#38BDF8"))
        btn_reset_daily.bind("<Leave>", lambda _e: btn_reset_daily.config(fg=perf_theme["muted"]))

        self.astro_bot = AstroBotCompanion(dev_title_bar)
        self.astro_bot.pack(side="left", fill="x", expand=True, padx=12)

        self.dev_canvas = tk.Canvas(self.frame_dev_zone, bg=COLOR_BG_DARK, highlightthickness=0)
        self.dev_scrollbar = ttk.Scrollbar(self.frame_dev_zone, orient="vertical", command=self.dev_canvas.yview)
        self.grid_container = tk.Frame(self.dev_canvas, bg=COLOR_BG_DARK)

        self.dev_canvas.bind('<Configure>', self._on_canvas_configure)
        self.grid_container.bind("<Configure>", lambda e: self.dev_canvas.configure(scrollregion=self.dev_canvas.bbox("all")))
        self.dev_canvas_window = self.dev_canvas.create_window((0, 0), window=self.grid_container, anchor="nw")
        self.dev_canvas.configure(yscrollcommand=self.dev_scrollbar.set)

        self.dev_canvas.pack(side="left", fill="both", expand=True, padx=2, pady=(0, 4))
        self.dev_scrollbar.pack(side="right", fill="y", pady=(0, 4))

        # 3B. KHUNG PHÂN BỔ BẢNG BACKUP DẠNG LIST (2-LAYER MATCHING ENGINE)
        self.frame_confirm_zone = tk.Frame(self.middle_container, bg=COLOR_PANEL_BG, highlightbackground=COLOR_WHITE_BORDER, highlightthickness=1)

        confirm_title_bar = tk.Frame(self.frame_confirm_zone, bg=COLOR_SUB_BG)
        confirm_title_bar.pack(fill="x", padx=10, pady=6)

        lbl_conf_ic = tk.Label(confirm_title_bar, text=Icons.CLIPBOARD, font=(FONT_MDL2, 11), fg=COLOR_CYAN_ACCENT, bg=COLOR_SUB_BG)
        lbl_conf_ic.pack(side="left", padx=(0, 5))

        lbl_conf_title = tk.Label(confirm_title_bar, text="PHÂN BỔ THÔNG MINH (2-LAYER MATCHING ENGINE)", font=("Segoe UI", 11, "bold"), fg=COLOR_CYAN_ACCENT, bg=COLOR_SUB_BG)
        lbl_conf_title.pack(side="left")

        self.conf_scroller_frame = tk.Frame(self.frame_confirm_zone, bg=COLOR_PANEL_BG)
        self.conf_scroller_frame.pack(side="top", fill="both", expand=True, padx=10, pady=4)

        self.conf_canvas = tk.Canvas(self.conf_scroller_frame, bg=COLOR_PANEL_BG, highlightthickness=0)
        self.conf_scrollbar = ttk.Scrollbar(self.conf_scroller_frame, orient="vertical", command=self.conf_canvas.yview)
        self.conf_list_container = tk.Frame(self.conf_canvas, bg=COLOR_PANEL_BG)
        configure_canvas_scroller(
            self.conf_scroller_frame,
            self.conf_canvas,
            self.conf_scrollbar,
            self.conf_list_container,
        )

        self.conf_btn_bar = tk.Frame(self.frame_confirm_zone, bg=COLOR_PANEL_BG)
        self.conf_btn_bar.pack(side="bottom", fill="x", padx=10, pady=8)

        self.btn_run_conf = GradientButton(
            self.conf_btn_bar,
            text=f"{Icons.CHECK}  XÁC NHẬN RESTORE CHUYỂN KHO",
            height=40,
            radius=6,
            stops=[(0.0, "#059669"), (0.5, "#0D9488"), (1.0, "#0369A1")],
            hover_stops=[(0.0, "#10B981"), (0.5, "#14B8A6"), (1.0, "#0284C7")],
            border_color=COLOR_EMERALD_ACCENT,
            font=("Segoe UI", 12, "bold"),
            command=self._execute_confirmed_restore
        )
        self.btn_run_conf.pack(fill="x", pady=(0, 4))

        self.btn_cancel_conf = GradientButton(
            self.conf_btn_bar,
            text=f"{Icons.CANCEL}  HỦY BỎ",
            height=34,
            radius=6,
            stops=[(0.0, "#EF4444"), (1.0, "#DC2626")],
            hover_stops=[(0.0, "#F87171"), (1.0, "#EF4444")],
            border_color="#F87171",
            font=("Segoe UI", 10, "bold"),
            command=self._hide_confirm_frame
        )
        self.btn_cancel_conf.pack(fill="x", pady=(0, 2))

        # 4. KHU VỰC THỐNG KÊ STATUS DƯỚI CÙNG (DẠNG TEXT GỌN GÀNG)
        frame_trust_status = tk.Frame(self, bg=COLOR_PANEL_BG, highlightbackground=COLOR_BORDER_LIGHT, highlightthickness=1)
        frame_trust_status.pack(fill="x", side="bottom", padx=10, pady=(0, 2))

        self.lbl_trust_count = tk.Label(frame_trust_status, text="Trust: 0", font=("Segoe UI", 8, "bold"), fg=COLOR_EMERALD_ACCENT, bg=COLOR_PANEL_BG)
        self.lbl_trust_count.pack(side="left", padx=(8, 4), pady=2)

        tk.Label(frame_trust_status, text="•", font=("Segoe UI", 8), fg=COLOR_TEXT_DIM, bg=COLOR_PANEL_BG).pack(side="left", padx=2)

        self.lbl_dev_count = tk.Label(frame_trust_status, text="Tổng: 0", font=("Segoe UI", 8, "bold"), fg=COLOR_TEXT_WHITE, bg=COLOR_PANEL_BG)
        self.lbl_dev_count.pack(side="left", padx=4, pady=2)

        tk.Label(frame_trust_status, text="•", font=("Segoe UI", 8), fg=COLOR_TEXT_DIM, bg=COLOR_PANEL_BG).pack(side="left", padx=2)

        self.lbl_untrust_count = tk.Label(frame_trust_status, text="Not Trust: 0", font=("Segoe UI", 8, "bold"), fg=COLOR_RED_ERR, bg=COLOR_PANEL_BG)
        self.lbl_untrust_count.pack(side="left", padx=4, pady=2)

        tk.Label(frame_trust_status, text="•", font=("Segoe UI", 8), fg=COLOR_TEXT_DIM, bg=COLOR_PANEL_BG).pack(side="left", padx=2)

        self.lbl_restore_done_status = tk.Label(frame_trust_status, text="Restored: 0", font=("Segoe UI", 8, "bold"), fg=COLOR_CYAN_ACCENT, bg=COLOR_PANEL_BG)
        self.lbl_restore_done_status.pack(side="left", padx=4, pady=2)

        # Hiển thị số phiên bản hiện tại & libimobiledevice ở góc phải thanh trạng thái
        self.lbl_version_status = tk.Label(
            frame_trust_status,
            text=f"v{APP_VERSION}  •  libimobiledevice v{LIBIMOBILE_VERSION}",
            font=("Segoe UI", 8, "bold"),
            fg=COLOR_TEXT_MUTED,
            bg=COLOR_PANEL_BG,
        )
        self.lbl_version_status.pack(side="right", padx=(0, 8), pady=2)

        # 5. NHẬT KÝ HỆ THỐNG (TERMINAL SOFT CHARCOAL BOX)
        frame_log = tk.Frame(self, bg=COLOR_PANEL_BG, height=140, highlightbackground=COLOR_BORDER_LIGHT, highlightthickness=1)
        frame_log.pack(fill="x", side="bottom", padx=10, pady=(0, 3))
        frame_log.pack_propagate(False)

        frame_log_head = tk.Frame(frame_log, bg=COLOR_PANEL_BG)
        frame_log_head.pack(fill="x", padx=2, pady=(2, 0))
        # 3 cột: tiêu đề | badge ở chính giữa | cột trống cân đối
        frame_log_head.columnconfigure(0, weight=1, uniform="log_head_side")
        frame_log_head.columnconfigure(2, weight=1, uniform="log_head_side")

        # Tiêu đề "❯_ NHẬT KÝ HỆ THỐNG"
        lbl_log_head = tk.Label(frame_log_head, text="❯_ NHẬT KÝ HỆ THỐNG", font=("Segoe UI", 9, "bold"), fg=COLOR_CYAN_ACCENT, bg=COLOR_PANEL_BG, anchor="w")
        lbl_log_head.grid(row=0, column=0, sticky="w", padx=8, pady=2)

        # Thông tin thiết bị kết nối (nằm giữa, không khung viền, số to đậm màu vàng sáng nổi bật)
        frame_dev_badge = tk.Frame(frame_log_head, bg=COLOR_PANEL_BG)
        frame_dev_badge.grid(row=0, column=1)
        tk.Label(
            frame_dev_badge,
            text="Số thiết bị đang kết nối:",
            font=("Segoe UI", 9, "bold"),
            fg=COLOR_EMERALD_ACCENT,
            bg=COLOR_PANEL_BG,
        ).pack(side="left")
        self.lbl_log_dev_info = tk.Label(
            frame_dev_badge,
            text="0",
            font=("Segoe UI", 13, "bold"),
            fg="#FBBF24",
            bg=COLOR_PANEL_BG,
        )
        self.lbl_log_dev_info.pack(side="left", padx=(5, 0))

        # Cột phải thanh tiêu đề log: Dọn máy đỏ + Checkbox Tự Reboot iOS 27 + Nút Reboot nhanh thủ công
        frame_ios27_ctrl = tk.Frame(frame_log_head, bg=COLOR_PANEL_BG)
        frame_ios27_ctrl.grid(row=0, column=2, sticky="e", padx=8, pady=1)

        self._clean_heavy_state = (False, 0)
        self.btn_clean_heavy = tk.Button(
            frame_ios27_ctrl,
            text="Dọn máy đỏ (0)",
            font=("Segoe UI", 8, "bold"),
            fg=COLOR_TEXT_DIM,
            disabledforeground=COLOR_TEXT_DIM,
            bg=COLOR_SUB_BG,
            activebackground="#7F1D1D",
            activeforeground=COLOR_TEXT_WHITE,
            relief="flat",
            bd=0,
            cursor="arrow",
            highlightbackground=COLOR_BORDER_LIGHT,
            highlightthickness=1,
            padx=8,
            pady=1,
            state="disabled",
            command=self.batch_clean_heavy_devices,
        )
        self.btn_clean_heavy.pack(side="left", padx=(0, 6))

        self.chk_auto_reboot_ios27 = tk.Checkbutton(
            frame_ios27_ctrl,
            text="Tự Reboot iOS 27",
            font=("Segoe UI", 8, "bold"),
            fg=COLOR_IOS_27_ACCENT,
            bg=COLOR_PANEL_BG,
            selectcolor=COLOR_SUB_BG,
            activebackground=COLOR_PANEL_BG,
            activeforeground=COLOR_TEXT_WHITE,
            cursor="hand2",
            variable=self.var_auto_reboot_ios27,
            command=self._save_settings_from_ui,
        )
        self.chk_auto_reboot_ios27.pack(side="left", padx=(0, 6))

        self._reboot_ios27_state = (False, 0)
        self.btn_reboot_ios27 = tk.Button(
            frame_ios27_ctrl,
            text="↻ Reboot iOS 27 (0)",
            font=("Segoe UI", 8, "bold"),
            fg=COLOR_TEXT_DIM,
            disabledforeground=COLOR_TEXT_DIM,
            bg=COLOR_SUB_BG,
            activebackground=COLOR_WHITE_BORDER,
            activeforeground=COLOR_TEXT_WHITE,
            relief="flat",
            bd=0,
            cursor="arrow",
            highlightbackground=COLOR_BORDER_LIGHT,
            highlightthickness=1,
            padx=8,
            pady=1,
            state="disabled",
            command=self.batch_reboot_ios27,
        )
        self.btn_reboot_ios27.pack(side="left")
        self.btn_reboot_ios27.bind(
            "<Enter>",
            lambda _e: self.btn_reboot_ios27.config(bg="#334155", fg="#FDE68A")
            if getattr(self, "_reboot_ios27_state", (False, 0))[0]
            else None,
        )
        self.btn_reboot_ios27.bind(
            "<Leave>",
            lambda _e: self.btn_reboot_ios27.config(bg=COLOR_BTN_ELEVATED, fg=COLOR_IOS_27_ACCENT)
            if getattr(self, "_reboot_ios27_state", (False, 0))[0]
            else None,
        )

        self.txt_log = tk.Text(frame_log, font=("Consolas", 10), bg=COLOR_CONSOLE_BG, fg="#CBD5E1", bd=0, highlightthickness=0, insertbackground=COLOR_CYAN_ACCENT, selectbackground=COLOR_CYAN_MAIN, selectforeground="#FFFFFF")
        self.txt_log.pack(fill="both", expand=True, padx=6, pady=4)
        self.txt_log.tag_config("log_ts", foreground=COLOR_TEXT_DIM)
        self.txt_log.tag_config("log_udid", foreground=COLOR_CYAN_ACCENT, font=("Consolas", 10, "bold"))
        self.txt_log.tag_config("log_body", foreground="#CBD5E1")
        self.txt_log.tag_config("err", foreground="#F87171")
        self.txt_log.tag_config("alert", foreground="#FBBF24", font=("Consolas", 10, "bold"))  # Vàng cam – cảnh báo rút máy
        self.txt_log.tag_config("ok", foreground=COLOR_EMERALD_ACCENT, font=("Consolas", 10, "bold"))    # Xanh lá – thành công

    # ================== POPUP ĐỔI NGÔN NGỮ ==================
    def open_lang_popup(self):
        """Hiện Popup chọn ngôn ngữ"""
        pop = tk.Toplevel(self)
        pop.title("Cấu Hình Ngôn Ngữ / Locale")
        pop.geometry("480x420")
        pop.configure(bg=COLOR_PANEL_BG)
        pop.resizable(False, False)
        pop.transient(self)
        pop.grab_set()

        lbl_t = tk.Label(pop, text="CHỌN NGÔN NGỮ VÀ LOCALE", font=("Segoe UI", 12, "bold"), fg=COLOR_TEXT_WHITE, bg=COLOR_PANEL_BG)
        lbl_t.pack(pady=(14, 4))

        lbl_sub = tk.Label(pop, text="Chọn ngôn ngữ có sẵn bên dưới hoặc tự nhập định dạng locale|lang:", font=("Segoe UI", 9), fg=COLOR_TEXT_MUTED, bg=COLOR_PANEL_BG, wraplength=440)
        lbl_sub.pack(pady=(0, 10))

        frame_lb = tk.Frame(pop, bg=COLOR_PANEL_BG)
        frame_lb.pack(fill="both", expand=True, padx=20)

        lb = tk.Listbox(frame_lb, bg=COLOR_SUB_BG, fg=COLOR_TEXT_MAIN, selectbackground=COLOR_CYAN_MAIN, selectforeground="#FFFFFF", font=("Segoe UI", 10), bd=0, highlightbackground=COLOR_BORDER_LIGHT, highlightthickness=1)
        lb.pack(fill="both", expand=True)

        for name, code in LANG_PRESETS:
            lb.insert("end", f"  {name}   ->   ({code})")

        frame_custom = tk.Frame(pop, bg=COLOR_PANEL_BG)
        frame_custom.pack(fill="x", padx=20, pady=12)

        lbl_c = tk.Label(frame_custom, text="Tùy chỉnh (locale|lang):", font=("Segoe UI", 10, "bold"), fg=COLOR_TEXT_WHITE, bg=COLOR_PANEL_BG)
        lbl_c.pack(side="left")

        ent_custom = tk.Entry(frame_custom, font=("Consolas", 10), bg=COLOR_INNER_DARK, fg=COLOR_CYAN_ACCENT, insertbackground=COLOR_CYAN_ACCENT, bd=0, highlightbackground=COLOR_BORDER_LIGHT, highlightthickness=1)
        ent_custom.pack(side="right", fill="x", expand=True, padx=(8, 0), ipady=3)
        ent_custom.insert(0, self.var_lang_locale.get())
        self._bind_context_menu(ent_custom)

        def on_select_preset(evt):
            sel = lb.curselection()
            if sel:
                idx = sel[0]
                val = LANG_PRESETS[idx][1]
                ent_custom.delete(0, "end")
                ent_custom.insert(0, val)

        lb.bind("<<ListboxSelect>>", on_select_preset)

        def apply_lang():
            val = ent_custom.get().strip()
            if not val or "|" not in val:
                messagebox.showerror("Định dạng sai", "Vui lòng nhập đúng định dạng: locale|lang\nVí dụ: ja_JP|ja hoặc vi_VN|vi", parent=pop)
                return
            self.var_lang_locale.set(val)
            self.lbl_current_lang.config(text=f"[{val}]")
            self._save_settings_from_ui()
            pop.destroy()

        btn_save = tk.Button(pop, text=f"{Icons.SAVE}  ÁP DỤNG & LƯU", font=("Segoe UI", 11, "bold"), bg=COLOR_EMERALD_MAIN, activebackground="#10B981", fg="#FFFFFF", relief="flat", bd=0, cursor="hand2", command=apply_lang)
        btn_save.pack(fill="x", padx=20, pady=(0, 16), ipady=7)

    # ================== LOGIC SET LANGUAGE / LOCALE WORKER (LỆNH TRỰC TIẾP CHỦ ĐỘNG) ==================
    def _begin_operation(self, udid, kind):
        if self.operations.begin(udid, kind):
            return True
        current = self.operations.snapshot().get(udid, "tác vụ khác")
        self.log(udid, f"Bỏ qua {kind}: thiết bị đang chạy {current}.", is_err=True)
        return False

    def _require_license(self):
        return True

    def _launch_language(self, udid):
        if not self._require_license():
            return False
        if not self._begin_operation(udid, "language"):
            return False
        preset = self.var_lang_locale.get()
        threading.Thread(
            target=self._set_language_locale_worker,
            args=(udid, preset, True),
            daemon=True,
        ).start()
        return True

    def _launch_activate(self, udid):
        if not self._require_license():
            return False
        if not self._begin_operation(udid, "activate"):
            return False
        set_language = bool(self.var_set_lang_after_active.get())
        preset = self.var_lang_locale.get()
        threading.Thread(
            target=self._batch_activate_worker,
            args=(udid, set_language, preset, True, "activate"),
            daemon=True,
        ).start()
        return True

    def _launch_devmode(self, udid):
        if not self._require_license():
            return False
        if not self._begin_operation(udid, "devmode"):
            return False
        threading.Thread(
            target=self._devmode_worker,
            args=(udid, True),
            daemon=True,
        ).start()
        return True

    def _set_language_locale_worker(self, udid, language_preset=None, operation_reserved=False):
        """Hàm đặt ngôn ngữ chủ động bằng lệnh ios.exe qua USB"""
        task = "Set Language"
        row = self.rows.get(udid)
        if not LANG_SEMAPHORE.acquire(timeout=1):
            if row:
                row.set_task("Đang chờ slot…")
            LANG_SEMAPHORE.acquire()
        try:
            locale, lang = _parse_lang_preset(language_preset or DEFAULT_SETTINGS["langLocale"])
            ios_exe = _fixed_ios_exe()
            
            if row:
                row.set_pct(10)
                row.set_task(f"{task} 10%")
                row.push_step(f"Đang đổi sang {lang}/{locale}...")
                
            cmd = [ios_exe, "lang", f"--setlocale={locale}", f"--setlang={lang}", f"--udid={udid}", "--nojson"]
            self.log(udid, "RUN: " + " ".join(cmd))
            
            rc, out = run_capture(cmd)
            self.log(udid, out or f"exit {rc}", is_err=(rc != 0))
            
            if row:
                if rc == 0:
                    row.set_pct(100)
                    row.set_task(f"Đặt {lang}/{locale} thành công")
                    row.push_step(f"Đã đổi {lang}/{locale}")
                else:
                    row.set_task(f"Đặt {lang}/{locale} lỗi (rc={rc})")
                    row.push_step(f"Lỗi Set Lang (rc={rc})")
            return rc == 0
        finally:
            LANG_SEMAPHORE.release()
            if operation_reserved:
                self.operations.end(udid, "language")

    def set_language_locale_all(self):
        """Kích hoạt đổi ngôn ngữ cho tất cả thiết bị bằng lệnh ios.exe"""
        if not self._require_license():
            return
        ok, msg = _ios_usable()
        if not ok:
            messagebox.showerror("Set Language/Locale", f"Không tìm thấy ios.exe hợp lệ.\n\n{msg}")
            return
        udids = self._available_udids()
        if not udids:
            messagebox.showinfo("Set Language/Locale", "Không có thiết bị kết nối.")
            return
                
        preset = self.var_lang_locale.get()
        loc, lng = _parse_lang_preset(preset)
        self.log("SYSTEM", f"Bắt đầu cài đặt ngôn ngữ {lng}/{loc} bằng lệnh cho toàn bộ máy...")
        for udid in udids:
            self._launch_language(udid)

    # ================== BATCH ACTIVATE ENGINE ==================
    def batch_activate_all(self):
        """Kích hoạt hàng loạt tất cả thiết bị: Activate → Skip Setup → Set Lang"""
        if not self._require_license():
            return
        # Kiểm tra ios.exe
        ok, msg = _ios_usable()
        if not ok:
            messagebox.showerror("Batch Activation", f"Không tìm thấy ios.exe hợp lệ để skip setup.\n\n{msg}")
            return

        # Kiểm tra ideviceactivation.exe
        if not which_tool("ideviceactivation"):
            messagebox.showerror("Batch Activation", "Không tìm thấy ideviceactivation.exe")
            return

        udids = self._available_udids()
        if not udids:
            messagebox.showinfo("Batch Activation", "Không có thiết bị.")
            return

        self.log("SYSTEM", "Bắt đầu Batch Activate cho toàn bộ thiết bị...")
        for udid in udids:
            self._launch_activate(udid)

    # ================== BATCH DEVELOPER MODE ENGINE ==================
    def batch_enable_devmode_all(self):
        """Bật Developer Mode (Chế độ nhà phát triển) hàng loạt cho toàn bộ dàn máy (iOS 16+)"""
        if not self._require_license():
            return
        exe = which_tool("idevicedevmodectl")
        if not exe:
            messagebox.showerror("Developer Mode", "Không tìm thấy công cụ idevicedevmodectl.exe trong thư mục ứng dụng.")
            return

        udids = self._available_udids()
        if not udids:
            messagebox.showinfo("Developer Mode", "Không có thiết bị kết nối.")
            return

        self.log("SYSTEM", f"Bắt đầu kiểm tra và kích hoạt Developer Mode cho {len(udids)} thiết bị...")
        started = 0
        for udid in udids:
            if self._launch_devmode(udid):
                started += 1
        if started == 0:
            self.log("SYSTEM", "Tất cả các máy đều đang bận thao tác khác.")

    def _devmode_report_unsupported(self, udid, row, ios_str=""):
        """Báo máy không hỗ trợ Developer Mode (iOS < 16) và không coi là lỗi."""
        detail = f"iOS {ios_str} " if ios_str else ""
        self.log(
            udid,
            f"Thiết bị {detail}không hỗ trợ Developer Mode (chỉ iOS 16+ mới yêu cầu). Bỏ qua.",
            is_ok=True,
        )
        if row:
            row.push_step("iOS < 16 (Không cần)")
            row.set_pct(100)

    def _devmode_wait_for_reconnect(self, udid, timeout=None):
        """Chờ máy quay lại bus USB sau khi reboot để còn chạy được bước confirm."""
        limit = DEVMODE_RECONNECT_WAIT if timeout is None else timeout
        deadline = time.monotonic() + limit
        while time.monotonic() < deadline:
            if udid in get_connected_udids(timeout=8):
                return True
            time.sleep(3)
        return False

    def _devmode_worker(self, udid, operation_reserved=False):
        """Worker xử lý kiểm tra và bật Developer Mode cho một thiết bị"""
        task = "Developer Mode"
        row = self.rows.get(udid)
        armed = False
        if not DEVMODE_SEMAPHORE.acquire(timeout=1):
            if row:
                row.set_task("Đang chờ slot…")
            DEVMODE_SEMAPHORE.acquire()
        try:
            exe = which_tool("idevicedevmodectl")
            if not exe:
                self.log(udid, "Thiếu công cụ idevicedevmodectl.exe", is_err=True)
                if row: row.push_step("Thiếu devmodectl")
                return

            if not pair_validate(udid, log_fn=lambda s, **_: self.log(udid, s)):
                if row: row.push_step("Lỗi Pair")
                self.log(udid, "Cần xác nhận 'Tin Cậy' trên màn hình iPhone!", is_err=True)
                return

            if row:
                row.push_step("Kiểm tra DevMode...")
                row.set_pct(10)

            # 1. Bỏ qua máy iOS < 16 khi đã đọc được phiên bản.
            #    Nếu chưa đọc được (máy Not Trust / chưa poll xong) thì KHÔNG suy
            #    diễn, vẫn chạy tiếp và nhận diện qua thông điệp của công cụ.
            card_obj = self.rows.get(udid, None)
            info_dict = getattr(card_obj, 'info', {}) if card_obj else {}
            ios_str = str(info_dict.get('ios', '') or '')
            ios_major = parse_ios_ver(ios_str)[0] if ios_str else 0
            if 0 < ios_major < 16:
                self._devmode_report_unsupported(udid, row, ios_str)
                return
            if ios_major == 0:
                self.log(udid, "Chưa đọc được phiên bản iOS của máy; vẫn kiểm tra trạng thái Developer Mode.")

            # 2. Kiểm tra trạng thái hiện tại
            rc, out = run_capture([exe, "-u", udid, "list"], timeout=DEVMODE_LIST_TIMEOUT)
            status = parse_devmode_status(out, udid)
            # Luôn ghi lại kết quả thật của `list` để còn chẩn đoán được về sau.
            self.log(udid, f"Trạng thái Developer Mode hiện tại: {status or 'không đọc được'} (rc={rc})")

            if DEVMODE_UNSUPPORTED_HINT in (out or "").lower():
                self._devmode_report_unsupported(udid, row, ios_str)
                return

            if status == "enabled":
                self.log(udid, "✓ Developer Mode đã được bật từ trước trên thiết bị này.", is_ok=True)
                if row:
                    row.push_step("DevMode: Đã Bật ✔")
                    row.set_pct(100)
                return

            if status != "disabled":
                # 'na' hoặc rỗng nghĩa là KHÔNG đọc được trạng thái (lockdownd lỗi,
                # timeout, máy chưa Trust...). Trước đây bị coi như "chưa bật" nên
                # cả dàn máy bị arm + reboot vô ích. Dừng lại và báo rõ.
                self.log(
                    udid,
                    "Không đọc được trạng thái Developer Mode (máy chưa Trust, lockdownd lỗi hoặc quá tải USB). "
                    "Không gửi lệnh reboot để tránh khởi động lại máy vô ích. Hãy thử lại.",
                    is_err=True,
                )
                if row:
                    row.push_step("Không đọc được DevMode")
                return

            # 3. Gửi lệnh bật Developer Mode
            self.log(udid, "Đang gửi lệnh kích hoạt Developer Mode qua USB...")
            if row:
                row.push_step("Đang bật DevMode...")
                row.set_pct(30)

            # Giữ trạng thái reboot lâu hơn tổng thời gian chờ nội bộ của công cụ
            self.reboot_tracker.mark(udid, timeout=DEVMODE_REBOOT_HOLD)
            armed = True

            result = PROCESS_RUNNER.run_capture([exe, "-u", udid, "enable"], timeout=DEVMODE_ENABLE_TIMEOUT)
            rc = result.returncode
            out = "\n".join(part for part in (result.output, result.error) if part)
            out_lower = (out or "").lower()

            if DEVMODE_UNSUPPORTED_HINT in out_lower:
                self.reboot_tracker.clear(udid)
                armed = False
                self._devmode_report_unsupported(udid, row, ios_str)
                return

            if "passcode" in out_lower:
                # Máy có passcode: thiết bị từ chối arm nên KHÔNG reboot.
                # Phải giải phóng khóa reboot, nếu không thẻ bị treo trạng thái.
                self.reboot_tracker.clear(udid)
                armed = False
                self.log(
                    udid,
                    "⚠️ Máy có mật khẩu khóa màn hình (Passcode): Đã mở sẵn mục 'Chế độ nhà phát triển'. "
                    "Vui lòng vào Cài đặt ➔ Quyền riêng tư & Bảo mật ➔ Bật Developer Mode trên iPhone!",
                    is_warn=True
                )
                if row:
                    row.push_step("Vào Cài đặt bật DevMode")
                    row.set_pct(80)
                return

            if rc == 0 or "successfully enabled" in out_lower or "already enabled" in out_lower:
                self.log(udid, "✓ Bật Developer Mode thành công! Thiết bị đã sẵn sàng chạy ứng dụng ngoài App Store.", is_ok=True)
                if row:
                    row.push_step("DevMode: BẬT XONG ✔")
                    row.set_pct(100)
                return

            # 4. Máy đã được arm và đã reboot nhưng lệnh bị timeout hoặc mất kết nối
            #    giữa chừng ➜ chạy bước `confirm` để hoàn tất, thay vì báo lỗi oan.
            reason = "hết thời gian chờ" if result.timed_out else f"rc={rc}"
            self.log(udid, f"Lệnh enable chưa hoàn tất ({reason}). Đang chờ máy cắm lại để xác nhận...", is_warn=True)
            if row:
                row.push_step("Chờ máy cắm lại...")
                row.set_pct(60)

            if not self._devmode_wait_for_reconnect(udid):
                self.log(udid, "Máy không quay lại USB sau khi khởi động lại. Hãy cắm lại máy và bấm Developer Mode lần nữa.", is_err=True)
                if row:
                    row.push_step("Máy chưa cắm lại")
                return

            pair_validate(udid, log_fn=lambda s, **_: self.log(udid, s))
            rc2, out2 = run_capture([exe, "-u", udid, "confirm"], timeout=DEVMODE_CONFIRM_TIMEOUT)
            out2_lower = (out2 or "").lower()
            if rc2 == 0 or "successfully enabled" in out2_lower:
                self.log(udid, "✓ Đã xác nhận bật Developer Mode sau khi máy khởi động lại.", is_ok=True)
                if row:
                    row.push_step("DevMode: BẬT XONG ✔")
                    row.set_pct(100)
                return

            err_msg = (out2 or out or "").strip().splitlines()
            err_msg = err_msg[-1] if err_msg else f"exit code {rc2}"
            self.log(udid, f"Lỗi kích hoạt Developer Mode: {err_msg}", is_err=True)
            if row:
                row.push_step(f"Lỗi DevMode (rc={rc2})")
        except Exception as exc:
            self.log(udid, f"Ngoại lệ khi bật Developer Mode: {exc}", is_err=True)
            if row:
                row.push_step("Lỗi DevMode")
        finally:
            if armed:
                # Chu kỳ reboot đã kết thúc (thành công, confirm xong, hoặc đã chờ
                # hết hạn cắm lại) nên giải phóng khóa để polling phản ánh đúng thực tế.
                self.reboot_tracker.clear(udid)
            DEVMODE_SEMAPHORE.release()
            if operation_reserved:
                self.operations.end(udid, "devmode")

    # ================== CHẶN CẬP NHẬT iOS (NO OTA UPDATE) ==================
    def _get_noota_profile_path(self):
        """Trả về đường dẫn tuyệt đối tới file .mobileconfig chặn update đã ký."""
        p = os.path.join(BASE_DIR, NOOTA_PROFILE_FILENAME)
        if os.path.isfile(p):
            return p
        return None

    def batch_block_update_all(self):
        """Chặn cập nhật iOS hàng loạt cho cả dàn máy bằng profile tvOS Beta đã ký Apple."""
        if not self._require_license():
            return
        profile_path = self._get_noota_profile_path()
        if not profile_path:
            messagebox.showerror(
                "Chặn Update iOS",
                f"Không tìm thấy file {NOOTA_PROFILE_FILENAME} trong thư mục ứng dụng."
            )
            return
        ok, msg = _ios_usable()
        if not ok:
            messagebox.showerror("Chặn Update iOS", f"Không tìm thấy ios.exe hợp lệ.\n\n{msg}")
            return
        udids = self._available_udids()
        if not udids:
            messagebox.showinfo("Chặn Update iOS", "Không có thiết bị kết nối.")
            return
        self.log("SYSTEM", f"Bắt đầu chặn cập nhật iOS cho {len(udids)} thiết bị...")
        threading.Thread(
            target=self._block_update_all_worker,
            args=(profile_path, udids),
            daemon=True,
        ).start()

    def _block_update_all_worker(self, profile_path, udids=None):
        """Worker gửi profile chặn update song song tới toàn bộ thiết bị."""
        ios_exe = _fixed_ios_exe()
        candidates = list(udids if udids is not None else self.rows.keys())
        reserved = [u for u in candidates if self._begin_operation(u, "block_update")]
        total = len(reserved)
        success = 0

        def _run_one(udid):
            try:
                return bool(self._block_update_single(udid, profile_path, ios_exe))
            finally:
                self.operations.end(udid, "block_update")

        if reserved:
            with ThreadPoolExecutor(max_workers=min(total, MAX_CONCURRENCY)) as pool:
                futures = [pool.submit(_run_one, u) for u in reserved]
                success = sum(1 for fut in futures if fut.result())

        self.log(
            None,
            f"Chặn Update iOS: thành công {success}/{total} thiết bị.",
            is_err=(success != total),
        )
        if total == 0:
            self._post_ui(messagebox.showinfo, "Chặn Update iOS", "Không có thiết bị rảnh.")
        elif success == total:
            self._post_ui(
                messagebox.showinfo,
                "Chặn Update iOS",
                f"Đã gửi profile chặn update tới {success}/{total} thiết bị.\n\n"
                f"Trên mỗi iPhone: vào Cài đặt → bấm Install profile → nhập mật khẩu (nếu có) → Restart.",
            )
        else:
            self._post_ui(
                messagebox.showwarning,
                "Chặn Update iOS",
                f"Thành công {success}/{total} thiết bị.\nKiểm tra log để xem máy nào lỗi.",
            )

    def _block_update_single(self, udid, profile_path, ios_exe, max_retries=None):
        """Đẩy profile chặn update lên 1 thiết bị."""
        row = self.rows.get(udid)
        if not NOOTA_SEMAPHORE.acquire(timeout=1):
            if row:
                row.push_step("Chờ slot chặn update...")
            NOOTA_SEMAPHORE.acquire()
        try:
            timeouts = _profile_push_timeouts(max_retries)
            attempts = len(timeouts)
            for attempt, attempt_timeout in enumerate(timeouts, 1):
                cmd = [ios_exe, "profile", "add", profile_path, f"--udid={udid}", "--nojson"]
                self.log(udid, f"Chặn Update iOS (lần {attempt}/{attempts})")
                if row:
                    row.set_task(f"Block Update {attempt}/{attempts}")
                    row.push_step(f"Gửi profile chặn update {attempt}/{attempts}")
                rc, out = run_capture(cmd, timeout=attempt_timeout)
                out = (out or "").strip()
                low = out.lower()
                ok = (rc == 0) and ("level=fatal" not in low) and ("level=error" not in low)
                if out:
                    self.log(udid, out, is_err=(not ok))
                if ok:
                    self.log(udid, "Gửi profile chặn update thành công. Vào Cài đặt trên iPhone bấm Install để hoàn tất.")
                    if row:
                        row.set_task("Block Update ✔")
                        row.set_pct(100)
                        row.push_step("Chờ bấm Install trên iPhone")
                    return True
                self.log(udid, f"Gửi profile chặn update thất bại (exit {rc}).", is_err=True)
                if attempt < attempts:
                    time.sleep(1)
            if row:
                row.set_task("Block Update lỗi")
                row.set_pct(0)
            return False
        finally:
            NOOTA_SEMAPHORE.release()

    def batch_unblock_update_all(self):
        """Gỡ chặn cập nhật iOS hàng loạt bằng cách xóa profile tvOS Beta khỏi toàn bộ dàn máy."""
        if not self._require_license():
            return
        ok, msg = _ios_usable()
        if not ok:
            messagebox.showerror("Gỡ Chặn Update", f"Không tìm thấy ios.exe hợp lệ.\n\n{msg}")
            return
        udids = self._available_udids()
        if not udids:
            messagebox.showinfo("Gỡ Chặn Update", "Không có thiết bị kết nối.")
            return
        self.log("SYSTEM", f"Bắt đầu gỡ chặn cập nhật iOS cho {len(udids)} thiết bị...")
        threading.Thread(
            target=self._unblock_update_all_worker,
            args=(udids,),
            daemon=True,
        ).start()

    def _unblock_update_all_worker(self, udids=None):
        """Worker xóa profile chặn update song song khỏi toàn bộ thiết bị."""
        ios_exe = _fixed_ios_exe()
        candidates = list(udids if udids is not None else self.rows.keys())
        reserved = [u for u in candidates if self._begin_operation(u, "unblock_update")]
        total = len(reserved)
        success = 0

        def _run_one(udid):
            try:
                return bool(self._unblock_update_single(udid, ios_exe))
            finally:
                self.operations.end(udid, "unblock_update")

        if reserved:
            with ThreadPoolExecutor(max_workers=min(total, MAX_CONCURRENCY)) as pool:
                futures = [pool.submit(_run_one, u) for u in reserved]
                success = sum(1 for fut in futures if fut.result())

        self.log(
            None,
            f"Gỡ chặn Update iOS: thành công {success}/{total} thiết bị.",
            is_err=(success != total),
        )
        if total == 0:
            self._post_ui(messagebox.showinfo, "Gỡ Chặn Update", "Không có thiết bị rảnh.")
        elif success == total:
            self._post_ui(
                messagebox.showinfo,
                "Gỡ Chặn Update",
                f"Đã gỡ profile chặn update khỏi {success}/{total} thiết bị.\n\n"
                f"iPhone sẽ nhận thông báo cập nhật iOS bình thường trở lại.",
            )
        else:
            self._post_ui(
                messagebox.showwarning,
                "Gỡ Chặn Update",
                f"Thành công {success}/{total} thiết bị.\nKiểm tra log để xem máy nào lỗi.",
            )

    def _unblock_update_single(self, udid, ios_exe, max_retries=2):
        """Xóa profile chặn update khỏi 1 thiết bị."""
        row = self.rows.get(udid)
        if not NOOTA_SEMAPHORE.acquire(timeout=1):
            if row:
                row.push_step("Chờ slot gỡ chặn update...")
            NOOTA_SEMAPHORE.acquire()
        try:
            # Kiểm tra profile có tồn tại trên máy không
            cmd_list = [ios_exe, "profile", "list", f"--udid={udid}", "--nojson"]
            rc_list, out_list = run_capture(cmd_list, timeout=15)
            out_list_str = (out_list or "").strip()
            if rc_list != 0:
                if out_list_str:
                    self.log(udid, out_list_str, is_err=True)
                self.log(udid, f"Không thể kiểm tra profile chặn update (exit {rc_list}).", is_err=True)
                if row:
                    row.set_task("Unblock Update lỗi")
                    row.push_step(f"Lỗi đọc profile (rc={rc_list})")
                    row.set_pct(0)
                return False
            if NOOTA_PROFILE_IDENTIFIER.lower() not in out_list_str.lower() and "tvos" not in out_list_str.lower():
                self.log(udid, "Máy chưa có profile chặn update (không cần gỡ).", is_ok=True)
                if row:
                    row.push_step("Không có profile chặn")
                    row.set_pct(100)
                return True

            attempts = max(1, int(max_retries) + 1)
            for attempt in range(1, attempts + 1):
                cmd = [ios_exe, "profile", "remove", NOOTA_PROFILE_IDENTIFIER, f"--udid={udid}", "--nojson"]
                self.log(udid, f"Gỡ chặn Update iOS (lần {attempt}/{attempts})")
                if row:
                    row.set_task(f"Unblock Update {attempt}/{attempts}")
                    row.push_step(f"Xóa profile chặn update {attempt}/{attempts}")
                rc, out = run_capture(cmd, timeout=30)
                out = (out or "").strip()
                low = out.lower()
                ok = (rc == 0) and ("level=fatal" not in low) and ("level=error" not in low)
                if out:
                    self.log(udid, out, is_err=(not ok))
                if ok:
                    self.log(udid, "Đã gỡ profile chặn update. iPhone sẽ nhận update iOS bình thường.")
                    if row:
                        row.set_task("Unblock Update ✔")
                        row.set_pct(100)
                        row.push_step("Đã gỡ chặn update")
                    return True
                self.log(udid, f"Gỡ profile chặn update thất bại (exit {rc}).", is_err=True)
                if attempt < attempts:
                    time.sleep(1)
            if row:
                row.set_task("Unblock Update lỗi")
                row.set_pct(0)
            return False
        finally:
            NOOTA_SEMAPHORE.release()

    # ================== XÓA CRASH LOG (CLEAR CRASH REPORTS) ==================
    def _launch_clear_crashlog(self, udid):
        if not self._require_license():
            return False
        if not self._begin_operation(udid, "clear_crashlog"):
            return False
        threading.Thread(
            target=self._clear_crashlog_worker,
            args=(udid, True),
            daemon=True,
        ).start()
        return True

    def batch_clear_crashlogs_all(self):
        """Xóa sạch crash log hàng loạt cho toàn bộ dàn máy đang cắm (không giữ bản sao)."""
        if not self._require_license():
            return
        exe = which_tool("idevicecrashreport")
        if not exe:
            messagebox.showerror("Xóa Crash Log", "Không tìm thấy công cụ idevicecrashreport.exe trong thư mục ứng dụng.")
            return

        udids = self._available_udids()
        if not udids:
            messagebox.showinfo("Xóa Crash Log", "Không có thiết bị kết nối.")
            return

        self.log("SYSTEM", f"Bắt đầu xóa crash log cho {len(udids)} thiết bị (xóa toàn bộ, không giữ bản sao)...")
        started = 0
        for udid in udids:
            if self._launch_clear_crashlog(udid):
                started += 1
        if started == 0:
            self.log("SYSTEM", "Tất cả các máy đều đang bận thao tác khác.")

    def _clear_crashlog_worker(self, udid, operation_reserved=False):
        """Worker xóa toàn bộ crash log của 1 thiết bị bằng idevicecrashreport --remove-all."""
        row = self.rows.get(udid)
        tmp_dir = None
        if not CRASHLOG_SEMAPHORE.acquire(timeout=1):
            if row:
                row.push_step("Chờ slot xóa crash log...")
            CRASHLOG_SEMAPHORE.acquire()
        try:
            exe = which_tool("idevicecrashreport")
            if not exe:
                self.log(udid, "Thiếu công cụ idevicecrashreport.exe", is_err=True)
                if row:
                    row.push_step("Thiếu crashreport tool")
                return

            if not pair_validate(udid, log_fn=lambda s, **_: self.log(udid, s)):
                if row:
                    row.push_step("Lỗi Pair")
                self.log(udid, "Cần xác nhận 'Tin Cậy' trên màn hình iPhone!", is_err=True)
                return

            if row:
                row.push_step("Đang xóa Crash Log...")
                row.set_pct(30)

            tmp_dir = tempfile.mkdtemp(prefix="tiktool_crashlog_")
            cmd = [exe, "-u", udid, "--remove-all", tmp_dir]
            self.log(udid, "Đang xóa toàn bộ crash log trên thiết bị (kể cả của app khác, không chỉ TikTok)...")
            rc, out = run_capture(cmd, timeout=120)
            out = (out or "").strip()
            low = out.lower()
            ok = (rc == 0) or ("no crash reports found" in low)
            if out:
                self.log(udid, out, is_err=(not ok))
            if ok:
                self.log(udid, "✓ Đã xóa sạch crash log trên thiết bị.", is_ok=True)
                if row:
                    row.push_step("Crash Log: Đã xóa ✔")
                    row.set_pct(100)
            else:
                self.log(udid, f"Xóa crash log thất bại (exit {rc}).", is_err=True)
                if row:
                    row.push_step(f"Lỗi xóa Crash Log (rc={rc})")
                    row.set_pct(0)
        except Exception as exc:
            self.log(udid, f"Ngoại lệ khi xóa Crash Log: {exc}", is_err=True)
            if row:
                row.push_step("Lỗi Crash Log")
        finally:
            if tmp_dir:
                shutil.rmtree(tmp_dir, ignore_errors=True)
            CRASHLOG_SEMAPHORE.release()
            if operation_reserved:
                self.operations.end(udid, "clear_crashlog")

    # ================== REBOOT / SHUTDOWN / ERASE (Nguồn & Reset Thiết Bị) ==================
    def _launch_power_worker(self, udid, kind, operation_kind, worker_fn):
        if not self._require_license():
            return False
        if not self._begin_operation(udid, operation_kind):
            return False
        threading.Thread(
            target=worker_fn,
            args=(udid, True),
            daemon=True,
        ).start()
        return True

    def _device_busy_reason_unlocked(self, udid, now=None):
        """Trả về tên tác vụ đang chạy trên thiết bị, hoặc None nếu máy đang nhàn rỗi."""
        operations = getattr(self, "operations", None)
        if operations is not None:
            op_kind = operations.snapshot().get(udid)
            if op_kind:
                return op_kind
        if udid in getattr(self, "active_restores", ()):
            return "restore"
        if udid in getattr(self, "active_backups", ()):
            return "backup"
        if udid in getattr(self, "active_activates", ()):
            return "activate"
        if any(job[0] == udid for job in getattr(self, "auto_activate_queue", ())):
            return "auto_activate"
        tracker = getattr(self, "reboot_tracker", None)
        if tracker is not None and tracker.is_waiting(udid, now=now):
            return "reboot"
        if udid in getattr(self, "_reboot_hidden_cards", ()):
            return "reboot"
        return None

    def _idle_ios27_udids_unlocked(self, now=None):
        """Trả về danh sách UDID đang chạy iOS 27+ và hoàn toàn nhàn rỗi."""
        ready = []
        for udid, card in getattr(self, "rows", {}).items():
            if App._device_busy_reason_unlocked(self, udid, now=now) is not None:
                continue
            info = getattr(card, "info", {}) or {}
            if parse_ios_ver(str(info.get("ios", "") or ""))[0] >= 27:
                ready.append(udid)
        return ready

    def _idle_heavy_udids_unlocked(self, now=None):
        """Trả về danh sách UDID đang báo dung lượng đỏ (nặng) và hoàn toàn nhàn rỗi."""
        ready = []
        for udid, card in getattr(self, "rows", {}).items():
            if App._device_busy_reason_unlocked(self, udid, now=now) is not None:
                continue
            info = getattr(card, "info", {}) or {}
            if _is_heavy_storage(info.get("storage")):
                ready.append(udid)
        return ready

    def _update_clean_heavy_button(self, count):
        btn = getattr(self, "btn_clean_heavy", None)
        if btn is None:
            return
        if hasattr(self, "_is_ui_thread") and not self._is_ui_thread():
            if hasattr(self, "_post_ui"):
                self._post_ui(self._update_clean_heavy_button, count)
            return
        count = max(0, int(count))
        enabled = count > 0
        state_key = (enabled, count)
        if getattr(self, "_clean_heavy_state", None) == state_key:
            return
        self._clean_heavy_state = state_key
        try:
            if not btn.winfo_exists():
                return
            if enabled:
                btn.config(
                    text=f"Dọn máy đỏ ({count})",
                    state="normal",
                    fg="#FCA5A5",
                    bg="#450A0A",
                    highlightbackground="#EF4444",
                    cursor="hand2",
                )
            else:
                btn.config(
                    text="Dọn máy đỏ (0)",
                    state="disabled",
                    fg=COLOR_TEXT_DIM,
                    bg=COLOR_SUB_BG,
                    highlightbackground=COLOR_BORDER_LIGHT,
                    cursor="arrow",
                )
        except Exception:
            pass

    def batch_clean_heavy_devices(self):
        """Gỡ TikTok/TikTok Lite/Pro + xóa Crash Log cho riêng các máy đang báo dung lượng đỏ (chỉ khi nhàn rỗi)."""
        if not self._require_license():
            return False
        if not which_tool("ideviceinstaller") and not which_tool("idevicecrashreport"):
            messagebox.showerror("Dọn máy đỏ", "Thiếu cả ideviceinstaller.exe và idevicecrashreport.exe.")
            return False

        with self.lock:
            targets = App._idle_heavy_udids_unlocked(self)
        if not targets:
            messagebox.showinfo("Dọn máy đỏ", "Không có máy báo dung lượng đỏ nào đang nhàn rỗi.")
            return False

        confirmed = messagebox.askyesno(
            "Xác nhận Dọn nhanh máy đỏ",
            f"Sẽ dọn nhanh {len(targets)} máy đang báo đỏ dung lượng:\n"
            "• Gỡ app TikTok / TikTok Lite / TikTok Pro (xóa cục cache nặng)\n"
            "• Xóa toàn bộ Crash Log\n"
            "• Tự đo lại dung lượng mới ngay sau khi dọn\n\n"
            "Không ảnh hưởng tới các máy bình thường. Tiếp tục?",
        )
        if not confirmed:
            return False

        started = 0
        for udid in targets:
            if not self._begin_operation(udid, "clean_heavy"):
                continue
            started += 1
            threading.Thread(
                target=self._clean_heavy_worker,
                args=(udid, True),
                daemon=True,
            ).start()

        if started == 0:
            self.log("SYSTEM", "Tất cả các máy đỏ đều đang bận thao tác khác.", is_warn=True)
            return False
        self.log("SYSTEM", f"Bắt đầu Dọn nhanh (gỡ TikTok + xóa Crash Log) cho {started} máy báo đỏ...")
        App._update_clean_heavy_button(self, 0)
        return True

    def _clean_heavy_worker(self, udid, operation_reserved=False):
        """Worker dọn nhanh 1 máy báo đỏ: gỡ TikTok/Lite/Pro + xóa Crash Log + đo lại dung lượng."""
        row = self.rows.get(udid)
        tmp_dir = None
        if not CRASHLOG_SEMAPHORE.acquire(timeout=1):
            if row:
                row.push_step("Chờ slot dọn máy...")
            CRASHLOG_SEMAPHORE.acquire()
        try:
            if not pair_validate(udid, log_fn=lambda s, **_: self.log(udid, s)):
                if row:
                    row.push_step("Lỗi Pair")
                self.log(udid, "Cần xác nhận 'Tin Cậy' trên màn hình iPhone!", is_err=True)
                return False

            old_storage = (getattr(row, "info", {}) or {}).get("storage") if row else None
            old_used = old_storage.get("used_gb") if isinstance(old_storage, dict) else None

            if row:
                row.set_pct(15)
                row.push_step("Đang kiểm tra app TikTok...")

            # 1. Gỡ các bản TikTok đang cài (đọc danh sách trước để tránh chạy uninstall thừa)
            inst_exe = which_tool("ideviceinstaller")
            removed_apps = []
            if inst_exe:
                all_tiktok_bids = [
                    ("TikTok", BIDS_TIKTOK),
                    ("TikTok Lite", BIDS_TIKTOK_LITE),
                    ("TikTok Pro", BIDS_TIKTOK_PRO),
                ]
                rc_list, out_list = run_capture([inst_exe, "-u", udid, "list"], timeout=10)
                if rc_list == 0:
                    installed_bids = {
                        ln.split(",", 1)[0].split(" - ", 1)[0].strip().lower()
                        for ln in (out_list or "").splitlines()
                        if ln.strip()
                    }
                else:
                    installed_bids = None
                for label_name, bids in all_tiktok_bids:
                    target_bids = (
                        [b for b in bids if b.lower() in installed_bids]
                        if installed_bids is not None
                        else list(bids)
                    )
                    if not target_bids:
                        continue
                    if row:
                        row.set_pct(35)
                    if uninstall_app_any(udid, target_bids, label_name, row, lambda s, is_err=False: self.log(udid, s, is_err=is_err)):
                        removed_apps.append(label_name)

            # 2. Xóa toàn bộ Crash Log
            crash_exe = which_tool("idevicecrashreport")
            if crash_exe:
                if row:
                    row.set_pct(65)
                    row.push_step("Đang xóa Crash Log...")
                tmp_dir = tempfile.mkdtemp(prefix="tiktool_clean_heavy_")
                rc_cr, out_cr = run_capture([crash_exe, "-u", udid, "--remove-all", tmp_dir], timeout=90)
                out_cr = (out_cr or "").strip()
                if rc_cr == 0 or "no crash reports found" in out_cr.lower():
                    self.log(udid, "✓ Đã xóa Crash Log.", is_ok=True)
                elif out_cr:
                    self.log(udid, f"Xóa Crash Log cảnh báo (exit {rc_cr}): {out_cr}", is_warn=True)

            # 3. Đo lại dung lượng thực sau khi dọn & cập nhật badge trên thẻ
            if row:
                row.set_pct(85)
                row.push_step("Đang đo lại dung lượng...")
            time.sleep(1.0)
            new_storage = get_device_storage_usage(udid)
            if row is not None and new_storage is not None:
                if isinstance(getattr(row, "info", None), dict):
                    row.info["storage"] = new_storage
                if hasattr(row, "update_storage_status"):
                    if hasattr(self, "_post_ui"):
                        self._post_ui(row.update_storage_status, new_storage)
                    else:
                        row.update_storage_status(new_storage)

            removed_desc = ", ".join(removed_apps) if removed_apps else "không có app TikTok"
            if new_storage is not None:
                new_used = new_storage.get("used_gb", 0)
                new_total = new_storage.get("total_gb", 0)
                diff_txt = f"{old_used:.1f}GB ➔ {new_used:.1f}/{new_total}GB" if old_used is not None else f"{new_used:.1f}/{new_total}GB"
                if _is_heavy_storage(new_storage):
                    self.log(
                        udid,
                        f"⚠️ Dọn xong ({removed_desc}) | Dung lượng: {diff_txt} — vẫn còn rác hệ thống, nên chạy Erase D.2 cho máy này.",
                        is_warn=True,
                    )
                    if row:
                        row.set_pct(100)
                        row.push_step("Đã dọn • Vẫn nặng (nên Erase)")
                else:
                    self.log(udid, f"✓ Dọn máy đỏ thành công ({removed_desc}) | Dung lượng: {diff_txt}", is_ok=True)
                    if row:
                        row.set_pct(100)
                        row.push_step("Đã dọn sạch ✔")
            else:
                self.log(udid, f"✓ Đã chạy dọn nhanh ({removed_desc}).", is_ok=True)
                if row:
                    row.set_pct(100)
                    row.push_step("Đã dọn xong ✔")
            return True
        except Exception as exc:
            self.log(udid, f"Ngoại lệ khi dọn máy đỏ: {exc}", is_err=True)
            if row:
                row.push_step("Lỗi dọn máy")
            return False
        finally:
            if tmp_dir and os.path.isdir(tmp_dir):
                shutil.rmtree(tmp_dir, ignore_errors=True)
            CRASHLOG_SEMAPHORE.release()
            if operation_reserved:
                self.operations.end(udid, "clean_heavy")
            lock = getattr(self, "lock", None)
            if lock is not None:
                with lock:
                    rem_heavy = len(App._idle_heavy_udids_unlocked(self))
            else:
                rem_heavy = len(App._idle_heavy_udids_unlocked(self))
            App._update_clean_heavy_button(self, rem_heavy)

    def _update_reboot_ios27_button(self, count):
        btn = getattr(self, "btn_reboot_ios27", None)
        if btn is None:
            return
        if hasattr(self, "_is_ui_thread") and not self._is_ui_thread():
            if hasattr(self, "_post_ui"):
                self._post_ui(self._update_reboot_ios27_button, count)
            return
        count = max(0, int(count))
        enabled = count > 0
        state_key = (enabled, count)
        if getattr(self, "_reboot_ios27_state", None) == state_key:
            return
        self._reboot_ios27_state = state_key
        try:
            if not btn.winfo_exists():
                return
            if enabled:
                btn.config(
                    text=f"↻ Reboot iOS 27 ({count})",
                    state="normal",
                    fg=COLOR_IOS_27_ACCENT,
                    bg=COLOR_BTN_ELEVATED,
                    highlightbackground=COLOR_IOS_27_ACCENT,
                    cursor="hand2",
                )
            else:
                btn.config(
                    text="↻ Reboot iOS 27 (0)",
                    state="disabled",
                    fg=COLOR_TEXT_DIM,
                    bg=COLOR_SUB_BG,
                    highlightbackground=COLOR_BORDER_LIGHT,
                    cursor="arrow",
                )
        except Exception:
            pass

    def batch_reboot_ios27(self):
        """Khởi động lại đồng loạt tất cả thiết bị iOS 27+ đang nhàn rỗi (không đụng iOS 26 hay máy đang bận)."""
        if not self._require_license():
            return False
        exe = which_tool("idevicediagnostics")
        if not exe:
            messagebox.showerror("Khởi động lại iOS 27", "Không tìm thấy công cụ idevicediagnostics.exe.")
            return False
        lock = getattr(self, "lock", None)
        if lock is not None:
            with lock:
                targets = App._idle_ios27_udids_unlocked(self)
        else:
            targets = App._idle_ios27_udids_unlocked(self)
        if not targets:
            App._update_reboot_ios27_button(self, 0)
            self.log("SYSTEM", "Không có thiết bị iOS 27+ nào đang nhàn rỗi để Reboot.", is_warn=True)
            return False
        self.log("SYSTEM", f"Bắt đầu khởi động lại {len(targets)} thiết bị iOS 27+...")
        started = 0
        for udid in targets:
            if self._launch_power_worker(udid, "restart", "reboot", self._reboot_worker):
                started += 1
        App._update_reboot_ios27_button(self, len(targets) - started)
        if started == 0:
            self.log("SYSTEM", "Tất cả các máy iOS 27+ đều đang bận thao tác khác.", is_warn=True)
            return False
        return True

    def _is_ios27_device(self, udid):
        """Kiểm tra thiết bị có đang chạy iOS 27+ dựa trên thông tin thẻ hiện tại hay không."""
        card = getattr(self, "rows", {}).get(udid)
        info = getattr(card, "info", {}) or {}
        return parse_ios_ver(str(info.get("ios", "") or ""))[0] >= 27

    def _auto_reboot_ios27_enabled(self):
        var = getattr(self, "var_auto_reboot_ios27", None)
        if var is None:
            return False
        try:
            return bool(var.get())
        except Exception:
            return False

    def _run_post_restore_ios27_reboot_batch(self, targets):
        """Đợi TẤT CẢ iPhone iOS 27+ trong đợt Restore kết nối lại & sẵn sàng rồi mới khởi động lại đồng loạt."""
        pending = []
        for u in targets:
            if u not in pending:
                pending.append(u)
        if not pending:
            return
        total_targets = len(pending)
        ready_to_reboot = []
        rebooted = []
        first_ready_at = None
        last_connected = set()
        self.log(
            "SYSTEM",
            f"⚡ Tự Reboot iOS 27 sau Restore: đang chờ đủ {total_targets} máy iOS 27+ sáng đèn để khởi động lại cùng lúc...",
        )

        for _ in range(POST_RESTORE_IOS27_REBOOT_MAX_CHECKS):
            if not App._auto_reboot_ios27_enabled(self):
                self.log("SYSTEM", "Tùy chọn Tự Reboot iOS 27 đã tắt; dừng chờ tự reboot.", is_warn=True)
                return
            last_connected = set(get_connected_udids(timeout=8))
            lock = getattr(self, "lock", None)
            if lock is not None:
                with lock:
                    busy_batch = bool(getattr(self, "active_restores", None) or getattr(self, "active_backups", None))
            else:
                busy_batch = bool(getattr(self, "active_restores", None) or getattr(self, "active_backups", None))

            newly_ready = []
            for udid in list(pending):
                if udid not in last_connected:
                    continue
                if lock is not None:
                    with lock:
                        tracker = getattr(self, "reboot_tracker", None)
                        waiting_first_reboot = (
                            (tracker is not None and tracker.is_waiting(udid))
                            or udid in getattr(self, "_reboot_hidden_cards", ())
                        )
                        busy_reason = None if waiting_first_reboot else App._device_busy_reason_unlocked(self, udid)
                else:
                    tracker = getattr(self, "reboot_tracker", None)
                    waiting_first_reboot = (
                        (tracker is not None and tracker.is_waiting(udid))
                        or udid in getattr(self, "_reboot_hidden_cards", ())
                    )
                    busy_reason = None if waiting_first_reboot else App._device_busy_reason_unlocked(self, udid)
                if waiting_first_reboot:
                    continue
                pending.remove(udid)
                if busy_reason is not None:
                    self.log(
                        udid,
                        f"Bỏ qua Tự Reboot iOS 27: thiết bị đang bận ({busy_reason}).",
                        is_warn=True,
                    )
                    continue
                ready_to_reboot.append(udid)
                newly_ready.append(udid)
                if first_ready_at is None:
                    first_ready_at = time.monotonic()

            if not pending and not busy_batch:
                break
            if (
                pending
                and ready_to_reboot
                and not busy_batch
                and first_ready_at is not None
            ):
                if lock is not None:
                    with lock:
                        tracker = getattr(self, "reboot_tracker", None)
                        hidden = getattr(self, "_reboot_hidden_cards", ())
                        any_pending_rebooting = any(
                            (tracker is not None and tracker.is_waiting(u)) or u in hidden
                            for u in pending
                        )
                else:
                    tracker = getattr(self, "reboot_tracker", None)
                    hidden = getattr(self, "_reboot_hidden_cards", ())
                    any_pending_rebooting = any(
                        (tracker is not None and tracker.is_waiting(u)) or u in hidden
                        for u in pending
                    )
                straggler_grace = (
                    max(POST_RESTORE_IOS27_STRAGGLER_GRACE_SECONDS, POST_RESTORE_IOS27_REBOOTING_GRACE_SECONDS)
                    if any_pending_rebooting
                    else POST_RESTORE_IOS27_STRAGGLER_GRACE_SECONDS
                )
                if (time.monotonic() - first_ready_at) >= straggler_grace:
                    break
            if newly_ready and pending:
                rows_map = getattr(self, "rows", {}) or {}
                wait_msg = f"Chờ đủ iOS 27 ({len(ready_to_reboot)}/{total_targets}) để reboot..."
                for u in ready_to_reboot:
                    card = rows_map.get(u)
                    if card is not None and hasattr(card, "push_step"):
                        card.push_step(wait_msg)
                self.log(
                    "SYSTEM",
                    f"⏳ Tự Reboot iOS 27: đã sáng đèn {len(ready_to_reboot)}/{total_targets} máy — chờ {len(pending)} máy còn lại để khởi động lại cùng lúc...",
                )
            time.sleep(POST_RESTORE_IOS27_REBOOT_POLL_INTERVAL)

        if pending:
            self.log(
                "SYSTEM",
                f"⚠️ Tự Reboot iOS 27: không thấy lại {len(pending)} máy trên USB ({', '.join(pending)}); vẫn khởi động lại đồng loạt các máy đã sẵn sàng.",
                is_warn=True,
            )
        if not ready_to_reboot:
            return
        if not App._auto_reboot_ios27_enabled(self):
            self.log("SYSTEM", "Tùy chọn Tự Reboot iOS 27 đã tắt; hủy gửi lệnh khởi động lại.", is_warn=True)
            return
        if not which_tool("idevicediagnostics"):
            self.log("SYSTEM", "Thiếu idevicediagnostics.exe; không thể Tự Reboot iOS 27.", is_err=True)
            return

        lock = getattr(self, "lock", None)
        final_targets = []
        for udid in ready_to_reboot:
            if udid not in last_connected:
                self.log(udid, "Bỏ qua Tự Reboot iOS 27: thiết bị đã rút khỏi USB trước khi cả nhóm sẵn sàng.", is_warn=True)
                continue
            if lock is not None:
                with lock:
                    busy_batch = bool(getattr(self, "active_restores", None) or getattr(self, "active_backups", None))
                    busy_reason = App._device_busy_reason_unlocked(self, udid)
            else:
                busy_batch = bool(getattr(self, "active_restores", None) or getattr(self, "active_backups", None))
                busy_reason = App._device_busy_reason_unlocked(self, udid)
            if busy_batch or busy_reason is not None:
                self.log(
                    udid,
                    f"Bỏ qua Tự Reboot iOS 27: thiết bị đang bận ({busy_reason or 'Restore/Backup đang chạy'}).",
                    is_warn=True,
                )
                continue
            final_targets.append(udid)

        if not final_targets:
            return

        self.log(
            "SYSTEM",
            f"⚡ Tự Reboot iOS 27 sau Restore: đủ {len(final_targets)}/{total_targets} máy sẵn sàng — khởi động lại đồng loạt!",
        )
        launcher = getattr(self, "_launch_power_worker", None)
        for udid in final_targets:
            launched = (
                launcher(udid, "restart", "reboot", self._reboot_worker)
                if launcher is not None
                else App._launch_power_worker(self, udid, "restart", "reboot", self._reboot_worker)
            )
            if launched:
                rebooted.append(udid)
        App._update_reboot_ios27_button(self, 0)

    def batch_reboot_all(self):
        """Khởi động lại toàn bộ dàn máy đang cắm."""
        if not self._require_license():
            return
        exe = which_tool("idevicediagnostics")
        if not exe:
            messagebox.showerror("Khởi động lại", "Không tìm thấy công cụ idevicediagnostics.exe.")
            return
        udids = self._available_udids()
        if not udids:
            messagebox.showinfo("Khởi động lại", "Không có thiết bị kết nối.")
            return
        ans = messagebox.askyesno(
            "XÁC NHẬN KHỞI ĐỘNG LẠI",
            f"Bạn có chắc chắn muốn KHỞI ĐỘNG LẠI (Reboot) {len(udids)} thiết bị đang kết nối?",
            icon="question",
            default="no",
        )
        if not ans:
            return
        self.log("SYSTEM", f"Bắt đầu khởi động lại {len(udids)} thiết bị...")
        started = 0
        for udid in udids:
            if self._launch_power_worker(udid, "restart", "reboot", self._reboot_worker):
                started += 1
        if started == 0:
            self.log("SYSTEM", "Tất cả các máy đều đang bận thao tác khác.")

    def batch_shutdown_all(self):
        """Tắt nguồn toàn bộ dàn máy đang cắm."""
        if not self._require_license():
            return
        exe = which_tool("idevicediagnostics")
        if not exe:
            messagebox.showerror("Tắt nguồn", "Không tìm thấy công cụ idevicediagnostics.exe.")
            return
        udids = self._available_udids()
        if not udids:
            messagebox.showinfo("Tắt nguồn", "Không có thiết bị kết nối.")
            return
        ans = messagebox.askyesno(
            "XÁC NHẬN TẮT NGUỒN",
            f"Bạn có chắc chắn muốn TẮT NGUỒN (Shutdown) {len(udids)} thiết bị đang kết nối?\n\n"
            "Sau khi tắt nguồn, bạn sẽ phải bật lại thủ công bằng nút nguồn trên từng máy.",
            icon="warning",
            default="no",
        )
        if not ans:
            return
        self.log("SYSTEM", f"Bắt đầu tắt nguồn {len(udids)} thiết bị...")
        started = 0
        for udid in udids:
            if self._launch_power_worker(udid, "shutdown", "shutdown", self._shutdown_worker):
                started += 1
        if started == 0:
            self.log("SYSTEM", "Tất cả các máy đều đang bận thao tác khác.")

    def batch_erase_all(self):
        """Xoá tất cả nội dung & cài đặt (Reset dòng 2) cho toàn bộ dàn máy.

        THẬN TRỌNG: Thao tác này xoá sạch máy, mất hết dữ liệu trên thiết bị.
        Tệp backup trên PC không bị ảnh hưởng.
        """
        if not self._require_license():
            return
        ok, msg = _ios_usable()
        if not ok:
            messagebox.showerror("Xoá tất cả dữ liệu", f"Không tìm thấy ios.exe hợp lệ.\n\n{msg}")
            return
        udids = self._available_udids()
        if not udids:
            messagebox.showinfo("Xoá tất cả dữ liệu", "Không có thiết bị kết nối.")
            return
        ans = messagebox.askyesno(
            "XÁC NHẬN XOÁ TOÀN BỘ DỮ LIỆU",
            f"Bạn chuẩn bị XOÁ TẤT CẢ NỘI DUNG & CÀI ĐẶT cho {len(udids)} thiết bị.\n\n"
            "• Máy sẽ trở về màn hình Setup Hello.\n"
            "• File backup trên máy tính KHÔNG bị xoá.\n"
            "• Không thể hoàn tác sau khi lệnh gửi đi.\n\n"
            "Bạn có chắc chắn muốn tiếp tục?",
            icon="warning",
            default="no",
        )
        if not ans:
            return
        pwd = simpledialog.askstring(
            "NHẬP MẬT KHẨU XÁC NHẬN",
            "Nhập mật khẩu xác nhận để tiếp tục Xoá Tất Cả Dữ Liệu:",
            show="*",
            parent=self,
        )
        if pwd is None or pwd.strip().lower() != ERASE_CONFIRM_PASSWORD.lower():
            messagebox.showerror("Xoá tất cả dữ liệu", "Mật khẩu xác nhận không đúng. Đã huỷ thao tác.")
            return
        self.log("SYSTEM", f"Bắt đầu xoá tất cả dữ liệu {len(udids)} thiết bị...")
        started = 0
        for udid in udids:
            if self._launch_power_worker(udid, "erase", "erase", self._erase_worker):
                started += 1
        if started == 0:
            self.log("SYSTEM", "Tất cả các máy đều đang bận thao tác khác.")

    def _reboot_worker(self, udid, operation_reserved=False):
        row = self.rows.get(udid)
        if not POWER_SEMAPHORE.acquire(timeout=1):
            if row:
                row.push_step("Chờ slot nguồn...")
            POWER_SEMAPHORE.acquire()
        try:
            exe = which_tool("idevicediagnostics")
            if not exe:
                self.log(udid, "Thiếu công cụ idevicediagnostics.exe", is_err=True)
                if row:
                    row.push_step("Thiếu diagnostics tool")
                return
            if row:
                row.push_step("Đang khởi động lại...")
                row.set_pct(30)
            self.log(udid, "Gửi lệnh khởi động lại thiết bị...")
            cmd = [exe, "-u", udid, "restart"]
            rc, out = 1, ""
            for attempt in range(1, 4):
                rc, out = run_capture(cmd, timeout=15)
                out = (out or "").strip()
                if rc == 0:
                    break
                low = out.lower()
                if attempt < 3 and (
                    "lockdownd" in low
                    or "could not connect" in low
                    or "failed to connect" in low
                    or "error code -5" in low
                ):
                    self.log(
                        udid,
                        f"⚠️ Lockdownd đang bận khi gửi lệnh reboot, thử lại sau 2s (lần {attempt}/3)...",
                        is_warn=True,
                    )
                    time.sleep(2)
                    continue
                break
            if rc == 0:
                self.log(udid, "✓ Đã gửi lệnh khởi động lại.", is_ok=True)
                if row:
                    row.set_pct(100)
                    row.push_step("Đã khởi động lại ✔")
                # Khóa card trong 45s để polling không xoá card đang reboot.
                self.reboot_tracker.mark(udid, timeout=45.0)
            else:
                self.log(udid, f"Khởi động lại thất bại (exit {rc}): {out}", is_err=True)
                if row:
                    row.set_pct(0)
                    row.push_step(f"Lỗi khởi động lại (rc={rc})")
        except Exception as exc:
            self.log(udid, f"Ngoại lệ khi khởi động lại: {exc}", is_err=True)
            if row:
                row.push_step("Lỗi khởi động lại")
        finally:
            POWER_SEMAPHORE.release()
            if operation_reserved:
                self.operations.end(udid, "reboot")

    def _shutdown_worker(self, udid, operation_reserved=False):
        row = self.rows.get(udid)
        if not POWER_SEMAPHORE.acquire(timeout=1):
            if row:
                row.push_step("Chờ slot nguồn...")
            POWER_SEMAPHORE.acquire()
        try:
            exe = which_tool("idevicediagnostics")
            if not exe:
                self.log(udid, "Thiếu công cụ idevicediagnostics.exe", is_err=True)
                if row:
                    row.push_step("Thiếu diagnostics tool")
                return
            if row:
                row.push_step("Đang tắt nguồn...")
                row.set_pct(30)
            self.log(udid, "Gửi lệnh tắt nguồn thiết bị...")
            cmd = [exe, "-u", udid, "shutdown"]
            rc, out = run_capture(cmd, timeout=15)
            out = (out or "").strip()
            if rc == 0:
                self.log(udid, "✓ Đã gửi lệnh tắt nguồn.", is_ok=True)
                if row:
                    row.set_pct(100)
                    row.push_step("Đã tắt nguồn ✔")
            else:
                self.log(udid, f"Tắt nguồn thất bại (exit {rc}): {out}", is_err=True)
                if row:
                    row.set_pct(0)
                    row.push_step(f"Lỗi tắt nguồn (rc={rc})")
        except Exception as exc:
            self.log(udid, f"Ngoại lệ khi tắt nguồn: {exc}", is_err=True)
            if row:
                row.push_step("Lỗi tắt nguồn")
        finally:
            POWER_SEMAPHORE.release()
            if operation_reserved:
                self.operations.end(udid, "shutdown")

    def _erase_worker(self, udid, operation_reserved=False):
        row = self.rows.get(udid)
        if not POWER_SEMAPHORE.acquire(timeout=1):
            if row:
                row.push_step("Chờ slot xoá dữ liệu...")
            POWER_SEMAPHORE.acquire()
        try:
            ios_exe = _fixed_ios_exe()
            if not ios_exe:
                self.log(udid, "Thiếu công cụ ios.exe", is_err=True)
                if row:
                    row.push_step("Thiếu ios tool")
                return
            if row:
                row.push_step("Đang xoá toàn bộ dữ liệu...")
                row.set_pct(30)
            self.log(udid, "Gửi lệnh xoá tất cả nội dung & cài đặt (Erase All Content & Settings)...")
            cmd = [ios_exe, "erase", "--force", f"--udid={udid}", "--nojson"]
            rc, out = run_capture(cmd, timeout=120)
            out = (out or "").strip()
            if rc == 0:
                self.log(udid, "✓ Đã gửi lệnh xoá dữ liệu. Máy sẽ tự động reboot và về màn hình Hello.", is_ok=True)
                if row:
                    row.set_pct(100)
                    row.push_step("Đã xoá dữ liệu ✔")
                # Xoá dữ liệu sẽ mất sạch bản ghi Trust trên iPhone; bỏ cache Trust ngay.
                TRUSTED_CACHE.discard(udid)
                # Máy sẽ mất kết nối trong thời gian dài; khóa card 180s.
                self.reboot_tracker.mark(udid, timeout=180.0)
            else:
                self.log(udid, f"Xoá dữ liệu thất bại (exit {rc}): {out}", is_err=True)
                if row:
                    row.set_pct(0)
                    row.push_step(f"Lỗi xoá dữ liệu (rc={rc})")
        except Exception as exc:
            self.log(udid, f"Ngoại lệ khi xoá dữ liệu: {exc}", is_err=True)
            if row:
                row.push_step("Lỗi xoá dữ liệu")
        finally:
            POWER_SEMAPHORE.release()
            if operation_reserved:
                self.operations.end(udid, "erase")

    def _run_activate_stage1(self, udid, idevact, task="Batch Activate"):
        """Giai đoạn 1: ideviceactivation activate + xác minh ActivationState trực tiếp từ thiết bị."""
        self._update_card_progress(udid, pct=5, task=f"{task} 5%", step="Đang kích hoạt...")

        cmd = [idevact, "activate", "-u", udid, "-b"]
        self.log(udid, "RUN: " + " ".join(cmd))

        activate_ok = False
        _t_stage = time.monotonic()
        for attempt in range(1, 4):
            rc, out = run_capture(cmd)
            self.log(udid, out or f"exit {rc}", is_err=(rc != 0))

            low = (out or "").lower()
            activate_ok = (rc == 0) or ("already activated" in low) or ("device is already activated" in low)
            if activate_ok:
                break

            if attempt < 3 and ("lockdownd" in low or "could not connect" in low or "failed to connect" in low):
                self.log(udid, f"⚠️ Lockdownd đang bận, thử lại sau 5s (lần {attempt}/3)...")
                self._update_card_progress(udid, step=f"Đợi lockdownd ({attempt}/3)...")
                time.sleep(5)
            else:
                break
        self.log(udid, f"⏱ Giai đoạn 1 Activate: {time.monotonic() - _t_stage:.1f}s")

        if not activate_ok:
            self._update_card_progress(udid, task=f"{task} lỗi", step="Activate thất bại")
            self.log(udid, "Kích hoạt thất bại!", is_err=True)
            return False

        # === XÁC MINH GIAI ĐOẠN 1: hỏi lại chính thiết bị, không tin mỗi exit code ===
        _t_stage = time.monotonic()
        state_after_activate = query_activation_state(udid)
        self.log(udid, f"⏱ Xác minh state sau Activate: {time.monotonic() - _t_stage:.1f}s")
        if state_after_activate:
            self.log(udid, f"Trạng thái kích hoạt sau lệnh Activate: {state_after_activate}")
        if activation_state_is_activated(state_after_activate) is False:
            self._update_card_progress(udid, task=f"{task} lỗi", step=f"Chưa Activate ({state_after_activate})")
            self.log(udid, f"Lệnh Activate báo OK nhưng thiết bị vẫn ở trạng thái {state_after_activate}. Dừng lại để không báo thành công sai.", is_err=True)
            return False

        return True

    def _batch_activate_worker(self, udid, set_language=None, language_preset=None, operation_reserved=False, operation_kind="activate", stage1_done=False):
        """Worker xử lý kích hoạt từng thiết bị: 3 giai đoạn Activate → Skip Setup → Set Lang"""
        with self.lock:
            self.active_activates.add(udid)
            active_count = len(self.active_activates)
        self._set_mascot_state("activate", count=active_count)
        task = "Batch Activate"
        activation_succeeded = False
        row = self.rows.get(udid)
        _t_queued = time.monotonic()

        # Quản lý semaphore kích hoạt song song toàn bộ máy
        if not ACTIVATE_SEMAPHORE.acquire(timeout=1):
            if row:
                row.set_task("Đang chờ slot…")
            ACTIVATE_SEMAPHORE.acquire()

        try:
            # Chỉ đo thời gian, không thay đổi hành vi pipeline.
            _t_worker = time.monotonic()
            self.log(udid, f"⏱ Chờ slot Activate: {_t_worker - _t_queued:.1f}s")
            # === TIỀN KIỂM: CÔNG CỤ BẮT BUỘC PHẢI TỒN TẠI THẬT ===
            # Auto Activate không đi qua hộp thoại kiểm tra của nút Batch thủ công,
            # nên phải tự kiểm tra tại đây thay vì để lệnh chạy lỗi 127 rồi bị bỏ qua.
            idevact = which_tool("ideviceactivation")
            ios_ok, ios_msg = _ios_usable()
            ios_exe = _fixed_ios_exe()
            if (not stage1_done and not idevact) or not ios_ok:
                missing = []
                if not stage1_done and not idevact:
                    missing.append("ideviceactivation.exe")
                if not ios_ok:
                    missing.append("ios.exe")
                self._update_card_progress(udid, pct=0, task=f"{task} lỗi", step="Thiếu công cụ")
                self.log(udid, f"Thiếu công cụ bắt buộc: {', '.join(missing)}. Không thể Activate.", is_err=True)
                if not ios_ok:
                    self.log(udid, ios_msg, is_err=True)
                return False

            # === GIAI ĐOẠN 1: ideviceactivation activate (5% → 40%) ===
            if not stage1_done:
                stage1_runner = getattr(self, "_run_activate_stage1", None)
                if stage1_runner is None:
                    stage1_ok = App._run_activate_stage1(self, udid, idevact, task=task)
                else:
                    stage1_ok = stage1_runner(udid, idevact, task=task)
                if not stage1_ok:
                    return False

            # === GIAI ĐOẠN 2: ios.exe prepare --skip-all (45% → 75%) ===
            self._update_card_progress(udid, pct=45, task=f"{task} 45%", step="Skip Setup Assistant...")

            cmd2 = [ios_exe, "prepare", "--skip-all", f"--udid={udid}", "--nojson"]
            self.log(udid, "RUN: " + " ".join(cmd2))

            # "ok"    = iPhone xác nhận đã bỏ qua Setup Assistant
            # "sent"  = đã gửi lệnh nhưng KHÔNG có phản hồi (timeout) → không được coi là thành công
            # "failed"= lỗi thật, phải báo đỏ và dừng luồng
            skip_state = "failed"
            skip_detail = ""
            _t_stage = time.monotonic()
            for skip_attempt in range(1, 4):
                # Each attempt owns its result; never retain an earlier timeout.
                skip_state = "failed"
                skip_detail = ""
                # prepare writes configuration before finishing. Give it time to
                # finish instead of killing it at 40s and replaying those writes.
                _res2 = PROCESS_RUNNER.run_capture(cmd2, timeout=120)
                rc2 = _res2.returncode
                out2 = _res2.output

                # Lọc bỏ warning go-ios tunnel (không ảnh hưởng chức năng qua USB/lockdownd)
                _skip_display_lines = [
                    ln for ln in (out2 or "").splitlines()
                    if "go-ios agent is not running" not in ln
                    and "failed to get tunnel info" not in ln
                    and ln.strip()
                ]
                if _res2.error and not _res2.timed_out:
                    _skip_display_lines.append(_res2.error)
                _skip_display_out = "\n".join(_skip_display_lines)
                # Lược bỏ mảng byte thô CommandErrorArchive dài hàng nghìn ký tự của go-ios trên UI log.
                _skip_display_out = re.sub(r"CommandErrorArchive:\[[0-9\s]+\]\s*", "", _skip_display_out)
                low2 = (_skip_display_out or "").lower()

                if _skip_display_out:
                    self.log(udid, f"Skip Setup lần {skip_attempt}/3 (exit {rc2}):\n{_skip_display_out}",
                             is_err=(not _res2.timed_out and rc2 != 0),
                             is_warn=_res2.timed_out)

                if _res2.timed_out:
                    # Device writes may already have happened. ActivationState
                    # proves activation only, not completion of Setup Assistant.
                    skip_state = "sent"
                    state_after_timeout = query_activation_state(udid)
                    skip_detail = f"timeout 120s; trạng thái Activate: {state_after_timeout or 'không đọc được'}"
                    self.log(udid, f"⚠️ Skip Setup chưa kết thúc sau 120s. {skip_detail}. Cấu hình có thể đã được ghi; dừng tự gửi lại để tránh ghi trùng.", is_warn=True)
                    break

                if _res2.ok:
                    skip_state = "ok"
                    break

                if "cloud configuration is already present" in low2 or "errorcode:14002" in low2:
                    skip_detail = (
                        "A cloud configuration is already present on this device — "
                        "máy đã có Cloud Config / có thể đã vào màn hình chính từ trước; "
                        "nếu chỉ cần đổi ngôn ngữ hãy dùng nút 'Đổi lệnh'"
                    )
                else:
                    skip_detail = _skip_display_out or f"rc={rc2}"
                # Retry only an explicit connection failure before preparation
                # starts. An ambiguous disconnect may follow a successful write.
                preparation_started = any(marker in low2 for marker in (
                    "device is activated", "send flush request", "get cloud config",
                    "cloud configuration", "cloud config", "add profile", "add response",
                ))
                _retryable = not preparation_started and any(
                    marker in low2
                    for marker in (
                        "could not connect", "failed to connect", "not paired",
                        "not trusted", "no device found", "device not found",
                    )
                )

                if skip_attempt < 3 and _retryable:
                    self.log(udid, f"⚠️ Skip Setup lỗi kết nối/pairing. Xác thực lại pairing rồi thử lại sau 5s (lần {skip_attempt}/3)...", is_warn=True)
                    self._update_card_progress(udid, step=f"Re-pair & retry Skip Setup ({skip_attempt}/3)...")
                    if not pair_validate(udid, log_fn=lambda s, **_: self.log(udid, s)):
                        self.log(udid, "Pairing chưa sẵn sàng; dừng thử lại Skip Setup.", is_warn=True)
                        break
                    time.sleep(5)
                    retry_state = query_activation_state(udid)
                    if activation_state_is_activated(retry_state) is not True:
                        self.log(udid, f"Chưa xác nhận thiết bị sẵn sàng Activate ({retry_state or 'không đọc được'}); dừng thử lại Skip Setup.", is_warn=True)
                        break
                    continue
                break
            self.log(udid, f"⏱ Giai đoạn 2 Skip Setup: {time.monotonic() - _t_stage:.1f}s (kết quả: {skip_state})")

            if skip_state == "failed":
                self._update_card_progress(udid, pct=45, task=f"{task} lỗi", step="Skip Setup thất bại")
                self.log(udid, f"Skip Setup Assistant THẤT BẠI ({skip_detail}). Hãy kiểm tra màn hình iPhone; lỗi này chưa xác định được máy đã qua Setup Assistant hay chưa.", is_err=True)
                return False

            if skip_state != "ok":
                self._update_card_progress(udid, pct=45, task=f"{task} cần kiểm tra", step="Skip Setup chưa xác nhận")
                self.log(udid, f"⚠️ Skip Setup không có phản hồi xác nhận hoàn tất ({skip_detail}). Dừng các bước tiếp theo; hãy kiểm tra màn hình iPhone trước khi chạy lại.", is_warn=True)
                return False

            self._update_card_progress(
                udid,
                pct=80,
                task=f"{task} 80%",
                step="Skip Setup OK",
            )

            # === GIAI ĐOẠN 3: Set Language & Locale (80% → 100%) ===
            if bool(set_language):
                self._update_card_progress(udid, pct=85, task=f"{task} 85%", step="Đang đổi ngôn ngữ...")
                locale, lang = _parse_lang_preset(language_preset or DEFAULT_SETTINGS["langLocale"])

                cmd3 = [ios_exe, "lang", f"--setlocale={locale}", f"--setlang={lang}", f"--udid={udid}", "--nojson"]
                self.log(udid, "RUN: " + " ".join(cmd3))

                # Đổi ngôn ngữ thường mất 5-15s; giới hạn timeout 15s tránh treo luồng.
                # Quá ngắn (8s) có thể cắt lệnh trước khi iPhone kịp nhận → máy vẫn tiếng Anh.
                # Dùng PROCESS_RUNNER trực tiếp để phân biệt timeout vs lỗi thực
                _t_stage = time.monotonic()
                _res3 = PROCESS_RUNNER.run_capture(cmd3, timeout=15)
                rc3 = _res3.returncode
                out3 = _res3.output

                # Lọc bỏ warning go-ios tunnel (không ảnh hưởng chức năng qua USB/lockdownd)
                _display_lines = [
                    ln for ln in (out3 or "").splitlines()
                    if "go-ios agent is not running" not in ln
                    and "failed to get tunnel info" not in ln
                    and ln.strip()
                ]
                if _res3.error and not _res3.timed_out:
                    _display_lines.append(_res3.error)
                _display_out = "\n".join(_display_lines)

                if _res3.timed_out:
                    # SpringBoard reload ngắt kết nối USB tạm thời → timeout là bình thường
                    # iPhone đã nhận lệnh và đổi ngôn ngữ xong trong thực tế
                    self.log(udid, f"⚡ Lệnh đổi ngôn ngữ đã gửi (SpringBoard đang cập nhật, timeout 15s là bình thường).")
                else:
                    if _display_out:
                        self.log(udid, _display_out, is_err=(rc3 != 0))

                    low3 = (_display_out or "").lower()
                    lang_ok = (rc3 == 0) or ('"language"' in low3) or ('"locale"' in low3) or ('"ok"' in low3) or ('supportedlanguages' in low3)
                    if not lang_ok:
                        # Khi iPhone đổi ngôn ngữ, SpringBoard reload làm ngắt kết nối socket tạm thời
                        # khiến lệnh phản hồi trễ; nhưng thực tế iPhone đã nhận lệnh và đổi xong
                        self.log(udid, f"⚡ Lệnh đổi ngôn ngữ đã gửi (SpringBoard đang cập nhật: {_display_out or rc3}).")
                self.log(udid, f"⏱ Giai đoạn 3 Set Language: {time.monotonic() - _t_stage:.1f}s")

            # === KIỂM TRA LẠI LẦN CUỐI TRƯỚC KHI DÁM BÁO THÀNH CÔNG ===
            _t_stage = time.monotonic()
            final_state = query_activation_state(udid)
            self.log(udid, f"⏱ Xác minh state lần cuối: {time.monotonic() - _t_stage:.1f}s")
            if final_state:
                self.log(udid, f"Kiểm tra lại trạng thái kích hoạt: {final_state}")
            if activation_state_is_activated(final_state) is False:
                self._update_card_progress(udid, task=f"{task} lỗi", step=f"Chưa Activate ({final_state})")
                self.log(udid, f"Thiết bị vẫn CHƯA được kích hoạt (state={final_state}).", is_err=True)
                return False

            # === HOÀN TẤT ===
            self._update_card_progress(udid, pct=100, task=f"{task} thành công", step=f"Đã kích hoạt {Icons.CHECK}")
            self.log(udid, "Batch Activate hoàn tất thành công.")
            activation_succeeded = True
            return True

        finally:
            self.log(udid, f"⏱ TỔNG Batch Activate: {time.monotonic() - _t_worker:.1f}s (kể cả chờ slot: {time.monotonic() - _t_queued:.1f}s)")
            ACTIVATE_SEMAPHORE.release()
            if operation_reserved:
                self.operations.end(udid, operation_kind)
            with self.lock:
                pending_rest_27 = getattr(self, "_pending_restore_reboot_ios27", None)
                if isinstance(pending_rest_27, list) and udid in pending_rest_27:
                    pending_rest_27.remove(udid)
                self.active_activates.discard(udid)
                all_activates_done = not self.active_activates
            if activation_succeeded and all_activates_done:
                self._set_mascot_state(
                    "celebrate",
                    message="Astro xác nhận cả đợt đã kích hoạt thành công!",
                    hold_seconds=10,
                )
            elif not activation_succeeded:
                self._set_mascot_state(
                    "alert",
                    count=1,
                    message="Có máy kích hoạt chưa thành công. Sếp xem dòng log đỏ nhé!",
                    hold_seconds=8,
                )

    # ================== TIỆN ÍCH WEB APP (WEBCLIP PROFILE TO IPHONE) ==================
    def _push_webclip_to_device(self, udid, profile_path, label, url, max_retries=None):
        row = self.rows.get(udid)
        ios_exe = _fixed_ios_exe()
        if not ios_exe:
            self.log(udid, "Không tìm thấy ios.exe cạnh tool.", is_err=True)
            if row: row.set_task("Thiếu ios.exe")
            return False

        timeouts = _profile_push_timeouts(max_retries)
        attempts = len(timeouts)
        for attempt, attempt_timeout in enumerate(timeouts, 1):
            cmd = [ios_exe, "profile", "add", profile_path, f"--udid={udid}", "--nojson"]
            self.log(udid, f"Đẩy Web App '{label}' -> {url} (lần {attempt}/{attempts})")
            self.log(udid, "RUN: " + " ".join(cmd))
            if row:
                row.set_task(f"Web App {attempt}/{attempts}")
                row.push_step(f"Đẩy Web App {attempt}/{attempts}")
            rc, out = run_capture(cmd, timeout=attempt_timeout)
            out = (out or "").strip()
            low = out.lower()
            ok = (rc == 0) and ("level=fatal" not in low) and ("level=error" not in low)
            if out:
                self.log(udid, out, is_err=(not ok))
            if ok:
                self.log(udid, f"Gửi WebClip thành công. Hãy bấm Install trên iPhone để thêm '{label}' ra màn hình.")
                if row:
                    row.set_task("Web App đã gửi")
                    row.set_pct(100)
                    row.push_step("Chờ bấm Install trên iPhone")
                return True
            self.log(udid, f"Gửi WebClip thất bại (exit {rc}).", is_err=True)
            if attempt < attempts:
                self.log(udid, "Thử gửi lại WebClip sau 1 giây...")
                time.sleep(1)
        if row:
            row.set_task("Web App lỗi")
            row.set_pct(0)
        return False

    def _push_webclip_profile(self, udid, webclips):
        """Tạo file mobileconfig tạm và gửi cho một thiết bị, dọn file sau khi xong."""
        label = " + ".join(label for label, _ in webclips)
        urls = ", ".join(url for _, url in webclips)
        profile_path = os.path.join(tempfile.gettempdir(), f"webclip_{uuid.uuid4()}.mobileconfig")
        try:
            with open(profile_path, "wb") as f:
                f.write(_make_webclip_mobileconfig(webclips))
            return self._push_webclip_to_device(udid, profile_path, label, urls)
        finally:
            try:
                if os.path.exists(profile_path):
                    os.remove(profile_path)
            except Exception:
                pass

    def _push_webclip_all(self, webclips):
        ok, msg = _ios_usable()
        if not ok:
            self._post_ui(messagebox.showerror, "Web App", f"Không tìm thấy ios.exe hợp lệ.\n\n{msg}")
            return False
        if not self.rows:
            self._post_ui(messagebox.showinfo, "Web App", "Không có thiết bị kết nối.")
            return False

        label = " + ".join(label for label, _ in webclips)
        urls = ", ".join(url for _, url in webclips)
        profile_xml = _make_webclip_mobileconfig(webclips)
        profile_path = os.path.join(tempfile.gettempdir(), f"webclip_{uuid.uuid4()}.mobileconfig")

        try:
            with open(profile_path, "wb") as f:
                f.write(profile_xml)

            has_ops = hasattr(self, "operations")
            reserved = []
            for udid in self._available_udids():
                if has_ops and not self._begin_operation(udid, "webclip"):
                    continue
                reserved.append(udid)

            total = len(reserved)
            success = 0

            def _push_one(udid):
                if not NOOTA_SEMAPHORE.acquire(timeout=1):
                    row = self.rows.get(udid)
                    if row:
                        row.push_step("Chờ slot Web App...")
                    NOOTA_SEMAPHORE.acquire()
                try:
                    return bool(self._push_webclip_to_device(udid, profile_path, label, urls))
                finally:
                    NOOTA_SEMAPHORE.release()
                    if has_ops:
                        self.operations.end(udid, "webclip")

            if reserved:
                with ThreadPoolExecutor(max_workers=min(total, MAX_CONCURRENCY)) as pool:
                    futures = [pool.submit(_push_one, u) for u in reserved]
                    success = sum(1 for fut in futures if fut.result())

            self.log(None, f"Web App '{label}': thành công {success}/{total} thiết bị.", is_err=(success != total))
            if total == 0:
                self._post_ui(messagebox.showinfo, "Web App", "Không có thiết bị rảnh để nhận Web App.")
            elif success == total:
                self._post_ui(
                    messagebox.showinfo,
                    "Web App",
                    f"Đã gửi '{label}' tới {success}/{total} thiết bị.\n\nBấm Install trên từng iPhone để hiện icon ngoài màn hình.",
                )
            else:
                self._post_ui(
                    messagebox.showwarning,
                    "Web App",
                    f"Đã gửi thành công {success}/{total} thiết bị.\nKiểm tra log để xem máy nào lỗi.",
                )
            return total > 0 and success == total
        finally:
            try:
                if os.path.exists(profile_path):
                    os.remove(profile_path)
            except Exception:
                pass

    def _custom_webclips(self):
        webclips = []
        for variable in (self.var_custom_webclip_link, self.var_custom_webclip_link2):
            url = normalize_url(variable.get())
            if not url or any(existing_url == url for _, existing_url in webclips):
                continue
            host = url.split("://", 1)[-1].split("/", 1)[0].strip()
            label = host.upper() if host else "Custom Web App"
            if webclips and webclips[0][0] == label:
                label += " (2)"
            webclips.append((label, url))
        return tuple(webclips)

    def create_custom_webclip_all(self):
        if not self._require_license():
            return
        webclips = self._custom_webclips()
        if not webclips:
            messagebox.showwarning("Thiếu link", "Vui lòng nhập link web app.")
            return

        self._save_settings_from_ui()
        threading.Thread(target=self._push_webclip_all, args=(webclips,), daemon=True).start()

    def install_tiktok_webclip_all(self):
        if not self._require_license():
            return
        threading.Thread(
            target=self._push_webclip_all,
            args=((("TikTok - AppStore", "https://apps.apple.com/jp/app/tiktok-%E3%83%86%E3%82%A3%E3%83%83%E3%82%AF%E3%83%88%E3%83%83%E3%82%AF/id1235601864"),),),
            daemon=True
        ).start()

    def install_tiktok_lite_webclip_all(self):
        if not self._require_license():
            return
        threading.Thread(
            target=self._push_webclip_all,
            args=((("TikTok Lite - AppStore", "https://apps.apple.com/jp/app/tiktok-lite/id6447160980"),),),
            daemon=True
        ).start()

    def install_tiktok_pro_webclip_all(self):
        if not self._require_license():
            return
        threading.Thread(
            target=self._push_webclip_all,
            args=((("TikTok Pro", "https://apps.apple.com/us/app/tiktok-pro-events/id6741796873"),),),
            daemon=True,
        ).start()

    # ================== CHỌN KHO NGUỒN & ĐẾM BACKUP ==================
    def _on_store_switch(self):
        """Cập nhật UI khi đổi kho nguồn A/B và đếm số backup cả 2 kho"""
        active = self.var_active_store.get()
        path_a = self.lbl_path_a.cget("text").strip()
        path_b = self.lbl_path_b.cget("text").strip()
        count_a = self._count_backups_in_dir(path_a)
        count_b = self._count_backups_in_dir(path_b)

        # Cập nhật cụm thống kê TỔNG KHO, ĐÃ CHUYỂN, CÒN LẠI
        curr_src_count = count_a if active == "A" else count_b
        transferred = self.restore_done_count
        total_scope = curr_src_count + transferred
        remaining = curr_src_count

        if hasattr(self, "lbl_stat_tong_kho"):
            self.lbl_stat_tong_kho.config(text=str(total_scope))
        if hasattr(self, "lbl_stat_da_chuyen"):
            self.lbl_stat_da_chuyen.config(text=str(transferred))
        if hasattr(self, "lbl_stat_con_lai"):
            self.lbl_stat_con_lai.config(text=str(remaining))

        if hasattr(self, "btn_label_a"):
            if active == "A":
                # KHO A ĐƯỢC CHỌN (Nguồn Kho A -> Đích Kho B):
                # Kho A: border đậm màu xanh lục (#10B981, dày 2px), badge MỤC NHẬP (KHO A) nền xanh lục
                # Kho B: border màu tối như bản cũ (COLOR_BORDER_LIGHT, dày 1px), badge MỤC XUẤT (KHO B) nền cam
                self.btn_label_a.config(text="MỤC NHẬP (KHO A)", bg="#10B981", activebackground="#059669")
                self.box_a.config(highlightbackground="#10B981", highlightthickness=2)
                self.btn_label_b.config(text="MỤC XUẤT (KHO B)", bg="#F97316", activebackground="#EA580C")
                self.box_b.config(highlightbackground=COLOR_BORDER_LIGHT, highlightthickness=1)
                self.lbl_flow_direction.config(text=f"A {Icons.ARROW_RIGHT} B", fg=COLOR_CYAN_ACCENT)
                self.btn_start_restore.config(
                    text=f"{Icons.LIGHTNING}  BẮT ĐẦU RESTORE PRO (A {Icons.ARROW_RIGHT} B • {count_a} iPhone)", 
                    stops=[(0.0, "#059669"), (0.5, "#0D9488"), (1.0, "#0369A1")],
                    hover_stops=[(0.0, "#10B981"), (0.5, "#14B8A6"), (1.0, "#0284C7")],
                    border_color=COLOR_EMERALD_ACCENT
                )
                self.lbl_store_info.config(text=f"{Icons.PHONE}  Nguồn Kho A ({count_a} iPhone) {Icons.ARROW_RIGHT} Đích Kho B ({count_b} iPhone)", fg=COLOR_EMERALD_ACCENT)
                if hasattr(self, "chk_auto_act"):
                    self.chk_auto_act.config(fg=COLOR_CYAN_ACCENT, activeforeground=COLOR_CYAN_ACCENT)
                if hasattr(self, "box_restore_pill") and hasattr(self, "lbl_restore_done"):
                    self.box_restore_pill.config(bg=COLOR_EMERALD_BG, highlightbackground=COLOR_EMERALD_MAIN)
                    self.lbl_restore_done.config(fg=COLOR_EMERALD_ACCENT, bg=COLOR_EMERALD_BG)
            else:
                # KHO B ĐƯỢC CHỌN (Nguồn Kho B -> Đích Kho A):
                # Kho A: không được chọn -> border màu tối như bản cũ (COLOR_BORDER_LIGHT, dày 1px), badge MỤC XUẤT (KHO A) giữ nguyên màu xanh lục
                # Kho B: border đậm màu cam (#F97316, dày 2px), badge MỤC NHẬP (KHO B) giữ nguyên màu cam
                self.btn_label_a.config(text="MỤC XUẤT (KHO A)", bg="#10B981", activebackground="#059669")
                self.box_a.config(highlightbackground=COLOR_BORDER_LIGHT, highlightthickness=1)
                self.btn_label_b.config(text="MỤC NHẬP (KHO B)", bg="#F97316", activebackground="#EA580C")
                self.box_b.config(highlightbackground="#F97316", highlightthickness=2)
                self.lbl_flow_direction.config(text=f"B {Icons.ARROW_RIGHT} A", fg=COLOR_CYAN_ACCENT)
                self.btn_start_restore.config(
                    text=f"{Icons.LIGHTNING}  BẮT ĐẦU RESTORE PRO (B {Icons.ARROW_RIGHT} A • {count_b} iPhone)",
                    stops=[(0.0, "#2563EB"), (0.5, "#4F46E5"), (1.0, "#0284C7")],
                    hover_stops=[(0.0, "#3B82F6"), (0.5, "#6366F1"), (1.0, "#38BDF8")],
                    border_color=COLOR_CYAN_ACCENT
                )
                self.lbl_store_info.config(text=f"{Icons.PHONE}  Nguồn Kho B ({count_b} iPhone) {Icons.ARROW_RIGHT} Đích Kho A ({count_a} iPhone)", fg=COLOR_CYAN_ACCENT)
                if hasattr(self, "chk_auto_act"):
                    self.chk_auto_act.config(fg=COLOR_CYAN_ACCENT, activeforeground=COLOR_CYAN_ACCENT)
                if hasattr(self, "box_restore_pill") and hasattr(self, "lbl_restore_done"):
                    self.box_restore_pill.config(bg="#0C4A6E", highlightbackground=COLOR_BLUE_MAIN)
                    self.lbl_restore_done.config(fg=COLOR_CYAN_ACCENT, bg="#0C4A6E")

        self._save_settings_from_ui()

    def _count_backups_in_dir(self, dir_path):
        """Đếm số thư mục backup hợp lệ trong một thư mục"""
        if not os.path.isdir(dir_path):
            return 0
        backups = list_valid_backups(dir_path)
        return len(backups)

    def _count_restore_done(self):
        self.restore_done_count += 1

        # Cập nhật số nick restore trong ngày
        now = datetime.now()
        today = now.strftime("%Y-%m-%d")
        if self.daily_restore_date != today:
            self.daily_restore_date = today
            self.daily_restore_count = 0
        self.daily_restore_count += 1
        self.hourly_restore_stats.record(now)
        self._save_daily_restore_stats()

        self._update_restore_counter()
        self._on_store_switch()

    def _reset_restore_counter(self):
        self.restore_done_count = 0
        self._save_daily_restore_stats()
        self._update_restore_counter()
        self._on_store_switch()

    def _reset_daily_restore_counter(self):
        now = datetime.now()
        self.daily_restore_count = 0
        self.daily_restore_date = now.strftime("%Y-%m-%d")
        self.hourly_restore_stats.reset(now)
        self._save_daily_restore_stats()
        self._update_restore_counter()
        self.log("SYSTEM", "Đã đặt lại bộ đếm Restore trong ngày về 0.")

    def _confirm_reset_daily_restore_counter(self):
        if messagebox.askyesno(
            "Đặt lại thống kê",
            "Xóa tổng Restore hôm nay và toàn bộ kết quả theo giờ?",
        ):
            self._reset_daily_restore_counter()

    def _show_hourly_restore_history(self):
        history = format_hourly_restore_history(self.hourly_restore_stats.snapshot())
        if not history:
            history = "Chưa có máy Restore thành công trong hôm nay."
        messagebox.showinfo(
            "Sản lượng Restore theo giờ",
            f"KẾT QUẢ HÔM NAY\n\n{history}\n\n"
            "GIẢI THÍCH SỐ SAO\n"
            "★☆☆☆☆  Dưới 100 máy/giờ  •  Chưa đạt\n"
            "★★☆☆☆  100–109 máy/giờ  •  Đạt\n"
            "★★★☆☆  110–119 máy/giờ  •  Khá\n"
            "★★★★☆  120–129 máy/giờ  •  Tốt\n"
            "★★★★★  130–134: Rất tốt  •  Từ 135: Xuất sắc",
        )

    def _save_daily_restore_stats(self):
        try:
            data = {}
            if os.path.exists(SETTINGS_FP):
                with open(SETTINGS_FP, "r", encoding="utf-8") as f:
                    data = json.load(f)
            data["dailyRestoreDate"] = self.daily_restore_date
            data["dailyRestoreCount"] = self.daily_restore_count
            data["hourlyRestoreDate"] = self.hourly_restore_stats.date
            data["hourlyRestoreCounts"] = self.hourly_restore_stats.snapshot()
            data["restoreDoneCount"] = getattr(self, "restore_done_count", 0)
            _write_json_atomic(SETTINGS_FP, data)
            self.last_json_mtime = os.path.getmtime(SETTINGS_FP)
        except Exception as e:
            pass

    def _apply_performance_star_style(self, stars):
        """Paint the rating badge with the current high-performance glow phase."""
        profile = performance_star_glow_profile(
            stars, getattr(self, "_performance_glow_tick", 0)
        )
        if hasattr(self, "lbl_stat_hour_rating"):
            self.lbl_stat_hour_rating.config(
                fg=profile["star_color"], bg=profile["halo_color"]
            )
        if hasattr(self, "lbl_stat_hour_rating_empty"):
            self.lbl_stat_hour_rating_empty.config(bg=profile["halo_color"])
        if hasattr(self, "rating_box"):
            self.rating_box.config(
                bg=profile["halo_color"],
                highlightthickness=profile["border_width"],
            )

    def _animate_performance_star_glow(self):
        """Keep the halo moving gently while the application is open."""
        self._performance_glow_tick = getattr(self, "_performance_glow_tick", 0) + 1
        if hasattr(self, "_apply_performance_star_style"):
            self._apply_performance_star_style(
                getattr(self, "_performance_star_count", 0)
            )
        if hasattr(self, "perf_dot") and self.perf_dot:
            pulse = self._performance_glow_tick % 2
            dot_color = "#38BDF8" if pulse else "#0284C7"
            try:
                self.perf_dot.delete("all")
                self.perf_dot.create_oval(0, 0, 5, 5, fill=dot_color, outline="")
            except Exception:
                pass
        if hasattr(self, "after"):
            cb = getattr(self, "_animate_performance_star_glow", None)
            if cb:
                self.after(850, cb)

    def _update_restore_counter(self):
        now = datetime.now()
        today = now.strftime("%Y-%m-%d")
        if self.daily_restore_date != today:
            self.daily_restore_date = today
            self.daily_restore_count = 0
            self.hourly_restore_stats.reset(now)
            self._save_daily_restore_stats()
        hour_count = self.hourly_restore_stats.current_count(now)
        _, window_label = hour_window(now)
        star_rating = restore_star_rating(hour_count)
        if hasattr(self, "lbl_restore_done"):
            self.lbl_restore_done.config(text=f"Đã Restore: {self.restore_done_count}")
        if hasattr(self, "lbl_restore_done_status"):
            self.lbl_restore_done_status.config(text=f"Restored: {self.restore_done_count}")
        if hasattr(self, "lbl_stat_da_chuyen"):
            self.lbl_stat_da_chuyen.config(text=str(self.restore_done_count))
        if hasattr(self, "lbl_stat_daily_restore_value"):
            self.lbl_stat_daily_restore_value.config(text=str(self.daily_restore_count))
        if hasattr(self, "lbl_stat_hour_window"):
            self.lbl_stat_hour_window.config(text=window_label)
        if hasattr(self, "lbl_stat_hour_count"):
            self.lbl_stat_hour_count.config(text=f"{hour_count} máy")
        if hasattr(self, "lbl_stat_hour_rating"):
            filled, separator, empty = star_rating.partition("☆")
            self.lbl_stat_hour_rating.config(text=filled or "")
            if hasattr(self, "lbl_stat_hour_rating_empty"):
                self.lbl_stat_hour_rating_empty.config(text=(separator + empty) if separator else "")
            self._performance_star_count = len(filled)
            App._apply_performance_star_style(self, self._performance_star_count)
            if hasattr(self, "after") and not getattr(self, "_performance_glow_started", False):
                self._performance_glow_started = True
                self.after(850, self._animate_performance_star_glow)

    def _on_canvas_configure(self, event):
        self.dev_canvas.itemconfig(self.dev_canvas_window, width=event.width)
        new_cols = self._calculate_columns(event.width)
        if new_cols != getattr(self, "_grid_cols", 4):
            self._relayout_cards(cols=new_cols)

    # ---------------- BẢNG CẤU HÌNH RESTORE ----------------
    def _setup_restore_panel(self):
        f = self.frame_restore_panel
        f.columnconfigure((0, 1), weight=1)

        # === HÀNG 0: CHỌN KHO NGUỒN (RADIO A / B) + THÔNG TIN SỐ LƯỢNG ===
        store_select_bar = tk.Frame(f, bg=COLOR_KHO_INNER, highlightbackground=COLOR_BORDER_LIGHT, highlightthickness=1)
        store_select_bar.grid(row=0, column=0, columnspan=2, sticky="ew", padx=2, pady=(1, 2))

        lbl_store_ic = tk.Label(store_select_bar, text=Icons.PACKAGE, font=(FONT_MDL2, 9), fg=COLOR_CYAN_ACCENT, bg=COLOR_KHO_INNER)
        lbl_store_ic.pack(side="left", padx=(6, 2), pady=2)

        lbl_store_title = tk.Label(store_select_bar, text="CHỌN KHO NGUỒN:", font=("Segoe UI", 9, "bold"), fg=COLOR_TEXT_WHITE, bg=COLOR_KHO_INNER)
        lbl_store_title.pack(side="left", padx=(0, 3), pady=2)

        rb_a = tk.Radiobutton(store_select_bar, text=f"Kho A {Icons.ARROW_RIGHT} B", font=("Segoe UI", 8, "bold"), fg=COLOR_CYAN_ACCENT, bg=COLOR_KHO_INNER, selectcolor=COLOR_SUB_BG, activebackground=COLOR_KHO_INNER, activeforeground=COLOR_CYAN_ACCENT, variable=self.var_active_store, value="A", command=self._on_store_switch)
        rb_a.pack(side="left", padx=4, pady=2)

        rb_b = tk.Radiobutton(store_select_bar, text=f"Kho B {Icons.ARROW_RIGHT} A", font=("Segoe UI", 8, "bold"), fg=COLOR_TEXT_MUTED, bg=COLOR_KHO_INNER, selectcolor=COLOR_SUB_BG, activebackground=COLOR_KHO_INNER, activeforeground=COLOR_CYAN_ACCENT, variable=self.var_active_store, value="B", command=self._on_store_switch)
        rb_b.pack(side="left", padx=4, pady=2)

        # Thông tin số lượng backup trong kho nguồn
        self.lbl_store_info = tk.Label(store_select_bar, text=f"{Icons.PHONE}  Kho nguồn: đang quét...", font=("Segoe UI", 8, "bold"), fg=COLOR_EMERALD_ACCENT, bg=COLOR_KHO_INNER)
        self.lbl_store_info.pack(side="left", padx=8, pady=2)

        # Hiện tại chiều chuyển
        self.lbl_flow_direction = tk.Label(store_select_bar, text=f"A {Icons.ARROW_RIGHT} B", font=("Segoe UI", 9, "bold"), fg=COLOR_CYAN_ACCENT, bg=COLOR_SUB_BG, highlightbackground=COLOR_BORDER_LIGHT, highlightthickness=1, padx=6, pady=1)
        self.lbl_flow_direction.pack(side="right", padx=6, pady=2)

        # === HÀNG 1: KHO A & KHO B (MỤC NHẬP / MỤC XUẤT) ===
        # Ô Kho A
        col_a = tk.Frame(f, bg=COLOR_KHO_BG)
        col_a.grid(row=1, column=0, sticky="ew", padx=2, pady=1)
        col_a.columnconfigure(0, weight=1)

        self.box_a = tk.Frame(col_a, bg="#FFFFFF", highlightbackground="#10B981", highlightthickness=2, bd=0, cursor="hand2")
        self.box_a.pack(fill="x")
        self.box_a.columnconfigure(1, weight=1)

        self.btn_label_a = tk.Button(
            self.box_a,
            text="MỤC NHẬP (KHO A)",
            font=("Segoe UI", 9, "bold"),
            fg="#FFFFFF",
            bg="#10B981",
            activebackground="#059669",
            activeforeground="#FFFFFF",
            relief="flat",
            bd=0,
            padx=8,
            pady=2,
            cursor="hand2",
            command=lambda: self._browse("STORE_A")
        )
        self.btn_label_a.grid(row=0, column=0, padx=(2, 6), pady=2)
        self.lbl_title_a = self.btn_label_a

        self.lbl_path_a = tk.Label(
            self.box_a,
            text=DEFAULT_SETTINGS["storeA"],
            font=("Segoe UI", 10, "bold"),
            fg="#000000",
            bg="#FFFFFF",
            anchor="w",
            cursor="hand2"
        )
        self.lbl_path_a.grid(row=0, column=1, sticky="ew", padx=(0, 6), pady=2)
        self.lbl_path_a.bind("<Button-1>", lambda e: self._browse("STORE_A"))
        self.box_a.bind("<Button-1>", lambda e: self._browse("STORE_A"))

        # Ô Kho B
        col_b = tk.Frame(f, bg=COLOR_KHO_BG)
        col_b.grid(row=1, column=1, sticky="ew", padx=2, pady=1)
        col_b.columnconfigure(0, weight=1)

        self.box_b = tk.Frame(col_b, bg="#FFFFFF", highlightbackground=COLOR_BORDER_LIGHT, highlightthickness=1, bd=0, cursor="hand2")
        self.box_b.pack(fill="x")
        self.box_b.columnconfigure(1, weight=1)

        self.btn_label_b = tk.Button(
            self.box_b,
            text="MỤC XUẤT (KHO B)",
            font=("Segoe UI", 9, "bold"),
            fg="#FFFFFF",
            bg="#F97316",
            activebackground="#EA580C",
            activeforeground="#FFFFFF",
            relief="flat",
            bd=0,
            padx=8,
            pady=2,
            cursor="hand2",
            command=lambda: self._browse("STORE_B")
        )
        self.btn_label_b.grid(row=0, column=0, padx=(2, 6), pady=2)
        self.lbl_title_b = self.btn_label_b

        self.lbl_path_b = tk.Label(
            self.box_b,
            text=DEFAULT_SETTINGS["storeB"],
            font=("Segoe UI", 10, "bold"),
            fg="#000000",
            bg="#FFFFFF",
            anchor="w",
            cursor="hand2"
        )
        self.lbl_path_b.grid(row=0, column=1, sticky="ew", padx=(0, 6), pady=2)
        self.lbl_path_b.bind("<Button-1>", lambda e: self._browse("STORE_B"))
        self.box_b.bind("<Button-1>", lambda e: self._browse("STORE_B"))

        # CHECKBOX AUTO ACTIVATE
        box_opt = tk.Frame(f, bg=COLOR_KHO_BG)
        box_opt.grid(row=2, column=0, columnspan=2, sticky="ew", padx=2, pady=(1, 2))

        self.chk_auto_act = tk.Checkbutton(
            box_opt,
            text=f"{Icons.LIGHTNING}  Tự Activate sau Restore",
            font=("Segoe UI", 8, "bold"),
            fg=COLOR_CYAN_ACCENT,
            bg=COLOR_KHO_BG,
            selectcolor=COLOR_KHO_INNER,
            activebackground=COLOR_KHO_BG,
            activeforeground=COLOR_CYAN_ACCENT,
            variable=self.var_auto_activate_after_restore,
            command=self._save_settings_from_ui
        )
        self.chk_auto_act.pack(side="left", padx=(2, 0))

        self.chk_auto_webclip = tk.Checkbutton(
            box_opt,
            text=f"{Icons.GLOBE}  Tạo Web App + Activate sau Restore",
            font=("Segoe UI", 8, "bold"),
            fg=COLOR_CYAN_ACCENT,
            bg=COLOR_KHO_BG,
            selectcolor=COLOR_KHO_INNER,
            activebackground=COLOR_KHO_BG,
            activeforeground=COLOR_CYAN_ACCENT,
            variable=self.var_auto_webclip_after_restore,
            command=self._save_settings_from_ui
        )
        self.chk_auto_webclip.pack(side="left", padx=(10, 0))

        self.chk_auto_block_update = tk.Checkbutton(
            box_opt,
            text=f"{Icons.SHIELD}  Chặn Update iOS + Activate sau Restore",
            font=("Segoe UI", 8, "bold"),
            fg=COLOR_CYAN_ACCENT,
            bg=COLOR_KHO_BG,
            selectcolor=COLOR_KHO_INNER,
            activebackground=COLOR_KHO_BG,
            activeforeground=COLOR_CYAN_ACCENT,
            variable=self.var_auto_block_update_after_restore,
            command=self._save_settings_from_ui
        )
        self.chk_auto_block_update.pack(side="left", padx=(10, 0))

        # BỘ ĐẾM RESTORE THÀNH CÔNG
        self.box_restore_pill = tk.Frame(box_opt, bg=COLOR_EMERALD_BG, highlightbackground=COLOR_EMERALD_MAIN, highlightthickness=1)
        self.box_restore_pill.pack(side="right", padx=2)

        self.lbl_restore_done = tk.Label(self.box_restore_pill, text="Đã Restore: 0", font=("Segoe UI", 8, "bold"), fg=COLOR_EMERALD_ACCENT, bg=COLOR_EMERALD_BG)
        self.lbl_restore_done.pack(padx=6, pady=1)

        self.btn_start_restore = GradientButton(
            f,
            text=f"{Icons.LIGHTNING}  BẮT ĐẦU RESTORE PRO",
            height=38,
            radius=6,
            stops=[(0.0, "#059669"), (0.5, "#0D9488"), (1.0, "#0369A1")],
            hover_stops=[(0.0, "#10B981"), (0.5, "#14B8A6"), (1.0, "#0284C7")],
            border_color=COLOR_EMERALD_ACCENT,
            font=("Segoe UI", 10, "bold"),
            command=self.start_restore_all
        )
        self.btn_start_restore.grid(row=3, column=0, columnspan=2, sticky="ew", padx=2, pady=(2, 2))

        # Quét số lượng backup ban đầu
        self.after(500, self._on_store_switch)

    # ---------------- BẢNG CÀI IPA ----------------
    def _setup_ipa_panel(self):
        f = self.frame_ipa_panel
        f.columnconfigure(0, weight=1)

        # --- Hàng 1: Đường dẫn thư mục IPA ---
        row_dir = tk.Frame(f, bg=COLOR_KHO_BG)
        row_dir.pack(fill="x", padx=2, pady=(3, 1))
        row_dir.columnconfigure(1, weight=1)

        tk.Label(row_dir, text=f"{Icons.FOLDER} THƯ MỤC IPA:", font=("Segoe UI", 8, "bold"),
                 fg=COLOR_TEXT_MUTED, bg=COLOR_KHO_BG).grid(row=0, column=0, sticky="w", padx=(2, 4))

        self.lbl_ipa_dir = tk.Label(row_dir, text=IPAS_DIR,
                                    font=("Segoe UI", 8), fg="#000000", bg="#FFFFFF",
                                    anchor="w", cursor="hand2", relief="flat")
        self.lbl_ipa_dir.grid(row=0, column=1, sticky="ew", padx=(0, 4))
        self.lbl_ipa_dir.bind("<Button-1>", lambda e: self._browse_ipa_dir())

        btn_browse_ipa = tk.Button(row_dir, text="Chọn",
                                   font=("Segoe UI", 8, "bold"), fg=COLOR_TEXT_WHITE,
                                   bg=COLOR_BTN_ELEVATED, activebackground=COLOR_BORDER_MD,
                                   relief="flat", bd=0, cursor="hand2",
                                   command=self._browse_ipa_dir)
        btn_browse_ipa.grid(row=0, column=2, padx=(0, 2))

        btn_refresh_ipa = tk.Button(row_dir, text=f"{Icons.REFRESH}",
                                    font=(FONT_MDL2, 9), fg=COLOR_CYAN_ACCENT,
                                    bg=COLOR_KHO_BG, activebackground=COLOR_KHO_BG,
                                    relief="flat", bd=0, cursor="hand2",
                                    command=self._refresh_ipa_list)
        btn_refresh_ipa.grid(row=0, column=3, padx=(0, 4))

        # --- Hàng 2: Danh sách file IPA ---
        row_list = tk.Frame(f, bg=COLOR_KHO_BG)
        row_list.pack(fill="x", padx=2, pady=(1, 0))

        self._ipa_vars = {}      # {filename: BooleanVar}
        self._ipa_frame_list = tk.Frame(row_list, bg=COLOR_KHO_INNER,
                                        highlightbackground=COLOR_BORDER_LIGHT,
                                        highlightthickness=1)
        self._ipa_frame_list.pack(fill="x", pady=(0, 2))

        # placeholder — được thay thế bởi _refresh_ipa_list()
        self._ipa_no_file_lbl = tk.Label(self._ipa_frame_list,
                                          text="  Chưa có file .ipa trong thư mục. Thêm file rồi bấm 🔄",
                                          font=("Segoe UI", 8, "italic"), fg=COLOR_TEXT_DIM,
                                          bg=COLOR_KHO_INNER, anchor="w")
        self._ipa_no_file_lbl.pack(fill="x", padx=4, pady=4)

        # --- Hàng 3: Tùy chọn + Chặn/Gỡ Chặn Update (gộp 1 hàng) ---
        row_opts = tk.Frame(f, bg=COLOR_KHO_BG)
        row_opts.pack(fill="x", padx=2, pady=(0, 1))

        self.var_ipa_uninstall_first = tk.BooleanVar(value=True)
        chk_uninst = tk.Checkbutton(
            row_opts,
            text="Gỡ app cũ trước khi cài",
            font=("Segoe UI", 8, "bold"),
            fg=COLOR_TEXT_MAIN, bg=COLOR_KHO_BG,
            selectcolor=COLOR_KHO_INNER,
            activebackground=COLOR_KHO_BG, activeforeground=COLOR_TEXT_WHITE,
            variable=self.var_ipa_uninstall_first
        )
        chk_uninst.pack(side="left", padx=(6, 8))

        btn_reboot = tk.Button(
            row_opts,
            text=f"{Icons.REFRESH}  Khởi Động Lại",
            font=("Segoe UI", 8, "bold"),
            bg=COLOR_BTN_ELEVATED,
            activebackground=COLOR_WHITE_BORDER,
            fg=COLOR_CYAN_ACCENT,
            relief="flat",
            bd=0,
            cursor="hand2",
            highlightbackground=COLOR_BORDER_LIGHT,
            highlightthickness=1,
            command=self.batch_reboot_all
        )
        btn_reboot.pack(side="left", padx=3, ipady=1, ipadx=5)

        btn_shutdown = tk.Button(
            row_opts,
            text=f"{Icons.POWER}  Tắt Nguồn",
            font=("Segoe UI", 8, "bold"),
            bg=COLOR_BTN_ELEVATED,
            activebackground=COLOR_WHITE_BORDER,
            fg="#9CA3AF",
            relief="flat",
            bd=0,
            cursor="hand2",
            highlightbackground=COLOR_BORDER_LIGHT,
            highlightthickness=1,
            command=self.batch_shutdown_all
        )
        btn_shutdown.pack(side="left", padx=3, ipady=1, ipadx=5)

        btn_erase = tk.Button(
            row_opts,
            text=f"{Icons.ERASE}  Xoá Tất Cả D.2",
            font=("Segoe UI", 8, "bold"),
            bg=COLOR_BTN_ELEVATED,
            activebackground=COLOR_WHITE_BORDER,
            fg=COLOR_RED_ERR,
            relief="flat",
            bd=0,
            cursor="hand2",
            highlightbackground=COLOR_BORDER_LIGHT,
            highlightthickness=1,
            command=self.batch_erase_all
        )
        btn_erase.pack(side="left", padx=3, ipady=1, ipadx=5)

        btn_ipa_devmode = tk.Button(
            row_opts,
            text=f"{Icons.DEV}  Dev Mode",
            font=("Segoe UI", 8, "bold"),
            bg=COLOR_BTN_ELEVATED,
            activebackground=COLOR_WHITE_BORDER,
            fg=COLOR_CYAN_ACCENT,
            relief="flat",
            bd=0,
            cursor="hand2",
            highlightbackground=COLOR_BORDER_LIGHT,
            highlightthickness=1,
            command=self.batch_enable_devmode_all
        )
        btn_ipa_devmode.pack(side="right", padx=4, ipady=1, ipadx=5)

        btn_clear_crashlog = tk.Button(
            row_opts,
            text=f"{Icons.TRASH}  Xóa Crash Log",
            font=("Segoe UI", 8, "bold"),
            bg=COLOR_BTN_ELEVATED,
            activebackground=COLOR_WHITE_BORDER,
            fg="#9CA3AF",
            relief="flat",
            bd=0,
            cursor="hand2",
            highlightbackground=COLOR_BORDER_LIGHT,
            highlightthickness=1,
            command=self.batch_clear_crashlogs_all
        )
        btn_clear_crashlog.pack(side="right", padx=4, ipady=1, ipadx=5)

        btn_unblock_update = tk.Button(
            row_opts,
            text=f"{Icons.CHECK}  Gỡ Chặn Update",
            font=("Segoe UI", 8, "bold"),
            bg=COLOR_BTN_ELEVATED,
            activebackground=COLOR_WHITE_BORDER,
            fg="#34D399",
            relief="flat",
            bd=0,
            cursor="hand2",
            highlightbackground=COLOR_BORDER_LIGHT,
            highlightthickness=1,
            command=self.batch_unblock_update_all
        )
        btn_unblock_update.pack(side="right", padx=4, ipady=1, ipadx=5)

        btn_block_update = tk.Button(
            row_opts,
            text=f"{Icons.CANCEL}  Chặn Update iOS",
            font=("Segoe UI", 8, "bold"),
            bg=COLOR_BTN_ELEVATED,
            activebackground=COLOR_WHITE_BORDER,
            fg="#F59E0B",
            relief="flat",
            bd=0,
            cursor="hand2",
            highlightbackground=COLOR_BORDER_LIGHT,
            highlightthickness=1,
            command=self.batch_block_update_all
        )
        btn_block_update.pack(side="right", padx=4, ipady=1, ipadx=5)

        # --- Hàng 4: Nút cài (hàng riêng fill="x") ---
        self.btn_install_ipa = GradientButton(
            f,
            text=f"{Icons.PACKAGE}  CÀI IPA HÀNG LOẠT (ALL)",
            height=38,
            radius=6,
            stops=[(0.0, "#6D28D9"), (0.5, "#7C3AED"), (1.0, "#5B21B6")],
            hover_stops=[(0.0, "#7C3AED"), (0.5, "#8B5CF6"), (1.0, "#6D28D9")],
            border_color="#A78BFA",
            font=("Segoe UI", 10, "bold"),
            command=self.start_install_ipa_all
        )
        self.btn_install_ipa.pack(fill="x", padx=2, pady=(1, 2))

    def _browse_ipa_dir(self):
        p = filedialog.askdirectory(initialdir=self.lbl_ipa_dir.cget("text") or IPAS_DIR)
        if p:
            self.lbl_ipa_dir.config(text=p)
            self._save_settings_from_ui()
            self._refresh_ipa_list()

    def _get_available_signed_ipas(self):
        """Lấy danh sách các file IPA đã ký trong thư mục IPA."""
        ipa_dir = self.lbl_ipa_dir.cget("text").strip() if hasattr(self, "lbl_ipa_dir") else IPAS_DIR
        if not os.path.isdir(ipa_dir):
            return []
        try:
            return [
                fn for fn in os.listdir(ipa_dir)
                if fn.lower().endswith(".ipa")
                and "und3fined" not in fn.lower()
                and "unsigned" not in fn.lower()
            ]
        except Exception:
            return []

    def _check_device_ipa_match(self, udid):
        """Kiểm tra xem máy có UDID này có file IPA đã ký tương ứng hay không."""
        signed_files = self._get_available_signed_ipas()
        udid_clean = udid.lower().replace("-", "")
        for fn in signed_files:
            fn_lower = fn.lower()
            fn_clean = fn_lower.replace("-", "")
            if udid.lower() in fn_lower or udid_clean in fn_clean:
                return True, fn
        return False, None

    def _update_all_cards_ipa_status(self):
        """Cập nhật màu sắc viền và nhãn UDID phân biệt cho toàn bộ thẻ máy theo tình trạng khớp file IPA."""
        if not hasattr(self, "rows"):
            return
        for udid, card in list(self.rows.items()):
            try:
                has_match, fn = self._check_device_ipa_match(udid)
                card.set_ipa_match(has_match, fn or "")
            except Exception:
                pass

    def _refresh_ipa_list(self):
        """Quét thư mục IPA, đối chiếu mã UDID với từng máy đang cắm và rebuild danh sách checkbox."""
        ipa_dir = self.lbl_ipa_dir.cget("text").strip()
        for w in self._ipa_frame_list.winfo_children():
            w.destroy()
        self._ipa_vars.clear()

        try:
            files = sorted(
                [fn for fn in os.listdir(ipa_dir) if fn.lower().endswith(".ipa")]
            )
        except Exception:
            files = []

        if not files:
            lbl = tk.Label(self._ipa_frame_list,
                           text="  Chưa có file .ipa trong thư mục. Thêm file rồi bấm 🔄",
                           font=("Segoe UI", 8, "italic"), fg=COLOR_TEXT_DIM,
                           bg=COLOR_KHO_INNER, anchor="w")
            lbl.pack(fill="x", padx=4, pady=4)
            self._update_all_cards_ipa_status()
            return

        # Lấy danh sách máy đang cắm để đối soát mã UDID khớp với file IPA
        dev_slots = {}
        if hasattr(self, "rows"):
            for idx, (u, c) in enumerate(list(self.rows.items()), 1):
                slot_no = getattr(c, "slot_num", idx)
                dev_slots[u.lower()] = (slot_no, u)

        # Chuẩn bị dữ liệu và tìm slot khớp cho từng file
        file_items = []
        matched_cnt = 0
        unsigned_cnt = 0
        for fn in files:
            full_path = os.path.join(ipa_dir, fn)
            try:
                size_mb = os.path.getsize(full_path) / (1024 * 1024)
            except Exception:
                size_mb = 0.0
            is_unsigned = "und3fined" in fn.lower() or "unsigned" in fn.lower()
            matched_slot = None
            if not is_unsigned:
                fn_lower = fn.lower()
                fn_clean = fn_lower.replace("-", "")
                for u_lower, (slot_no, orig_u) in dev_slots.items():
                    u_clean = u_lower.replace("-", "")
                    if u_lower in fn_lower or u_clean in fn_clean:
                        matched_slot = slot_no
                        break
            if is_unsigned:
                unsigned_cnt += 1
            elif matched_slot is not None:
                matched_cnt += 1

            file_items.append({
                "fn": fn,
                "size_mb": size_mb,
                "is_unsigned": is_unsigned,
                "matched_slot": matched_slot
            })

        # Sắp xếp danh sách thông minh:
        # 1. Các file khớp máy xếp trước theo số thứ tự Slot (Slot 01 -> Slot 10...)
        # 2. Các file đã ký nhưng chưa cắm máy
        # 3. Các file chưa ký (unsigned/undefined) xếp cuối cùng
        def _sort_key(item):
            if item["matched_slot"] is not None:
                return (0, item["matched_slot"], item["fn"])
            if not item["is_unsigned"]:
                return (1, 9999, item["fn"])
            return (2, 9999, item["fn"])

        file_items.sort(key=_sort_key)

        # Header select-all & tóm tắt thống kê
        hdr = tk.Frame(self._ipa_frame_list, bg=COLOR_KHO_INNER)
        hdr.pack(fill="x", padx=6, pady=(4, 2))
        self._var_ipa_all = tk.BooleanVar(value=True)

        def _toggle_all():
            v = self._var_ipa_all.get()
            for bv in self._ipa_vars.values():
                bv.set(v)

        def _on_sub_check(*args):
            if not self._ipa_vars:
                return
            all_on = all(bv.get() for bv in self._ipa_vars.values())
            self._var_ipa_all.set(all_on)

        # Checkbox chọn tất cả
        chk_all = tk.Checkbutton(
            hdr,
            text=f" Chọn tất cả ({len(file_items)} file IPA)",
            font=("Segoe UI", 8, "bold"),
            fg=COLOR_TEXT_WHITE, bg=COLOR_KHO_INNER,
            selectcolor=COLOR_BTN_ELEVATED,
            activebackground=COLOR_KHO_INNER, activeforeground=COLOR_TEXT_WHITE,
            variable=self._var_ipa_all, command=_toggle_all
        )
        chk_all.pack(side="left")

        # Badges tóm tắt bên phải header
        if unsigned_cnt > 0:
            badge_uns = tk.Label(
                hdr,
                text=f"⚠ {unsigned_cnt} chưa ký",
                font=("Segoe UI", 7, "bold"),
                fg="#FCA5A5", bg="#451A1A",
                padx=6, pady=1
            )
            badge_uns.pack(side="right", padx=(3, 2))

        if matched_cnt > 0:
            badge_mat = tk.Label(
                hdr,
                text=f"✔ {matched_cnt} khớp máy",
                font=("Segoe UI", 7, "bold"),
                fg="#34D399", bg="#064E3B",
                padx=6, pady=1
            )
            badge_mat.pack(side="right", padx=(3, 2))

        sep = tk.Frame(self._ipa_frame_list, bg=COLOR_BORDER_LIGHT, height=1)
        sep.pack(fill="x", padx=6, pady=(2, 4))

        # Lưới hiển thị 3 cột (Grid 3 items/hàng)
        grid_frame = tk.Frame(self._ipa_frame_list, bg=COLOR_KHO_INNER)
        grid_frame.pack(fill="x", padx=4, pady=(0, 4))
        for c in range(3):
            grid_frame.columnconfigure(c, weight=1, uniform="ipa_col")

        for idx, item in enumerate(file_items):
            fn = item["fn"]
            size_mb = item["size_mb"]
            is_unsigned = item["is_unsigned"]
            matched_slot = item["matched_slot"]

            bv = tk.BooleanVar(value=not is_unsigned)
            bv.trace_add("write", _on_sub_check)
            self._ipa_vars[fn] = bv

            r = idx // 3
            c = idx % 3

            # Màu sắc phân cấp cho từng thẻ IPA
            if is_unsigned:
                card_bg = "#231B1E"
                border_color = "#7F1D1D"
                icon_color = COLOR_TEXT_DIM
                text_color = COLOR_TEXT_DIM
                badge_text = "Chưa Ký"
                badge_fg = "#EF4444"
                badge_bg = "#451A1A"
            elif matched_slot is not None:
                card_bg = "#162320"
                border_color = "#059669"
                icon_color = "#10B981"
                text_color = "#FFFFFF"
                badge_text = f"✔ Slot {matched_slot:02d}"
                badge_fg = "#10B981"
                badge_bg = "#064E3B"
            else:
                card_bg = COLOR_KHO_INNER
                border_color = COLOR_BORDER_LIGHT
                icon_color = "#A78BFA"
                text_color = COLOR_TEXT_MAIN
                badge_text = "Chưa cắm"
                badge_fg = "#94A3B8"
                badge_bg = "#1E2229"

            cell = tk.Frame(grid_frame, bg=card_bg,
                            highlightbackground=border_color,
                            highlightthickness=1, bd=0)
            cell.grid(row=r, column=c, padx=3, pady=2, sticky="ew")

            # Checkbox
            chk = tk.Checkbutton(
                cell, variable=bv,
                bg=card_bg, selectcolor=COLOR_BTN_ELEVATED,
                activebackground=card_bg,
                relief="flat", bd=0
            )
            chk.pack(side="left", padx=(3, 0))

            # Icon package
            ico = tk.Label(cell, text=f"{Icons.PACKAGE}", font=(FONT_MDL2, 8),
                           fg=icon_color, bg=card_bg)
            ico.pack(side="left", padx=(1, 3))

            # Badge trạng thái bên phải
            badge = tk.Label(
                cell,
                text=badge_text,
                font=("Segoe UI", 7, "bold" if matched_slot is not None else "normal"),
                fg=badge_fg, bg=badge_bg,
                padx=4, pady=1
            )
            badge.pack(side="right", padx=(2, 4), pady=2)

            # Dung lượng file
            lbl_sz = tk.Label(
                cell,
                text=f"{size_mb:.0f}M" if size_mb >= 100 else f"{size_mb:.1f}M",
                font=("Segoe UI", 7),
                fg=COLOR_TEXT_MUTED, bg=card_bg
            )
            lbl_sz.pack(side="right", padx=(2, 2))

            # Tên file rút gọn thông minh
            if len(fn) <= 34:
                name_disp = fn
            else:
                name_disp = fn[:31] + "..."

            lbl_name = tk.Label(
                cell,
                text=name_disp,
                font=("Segoe UI", 8, "bold" if matched_slot is not None else "normal"),
                fg=text_color, bg=card_bg,
                anchor="w"
            )
            lbl_name.pack(side="left", fill="x", expand=True, padx=(0, 2))

            # Nhấp vào bất kỳ đâu trên thẻ để chọn/bỏ chọn
            def _make_toggle(v=bv):
                return lambda e: v.set(not v.get())

            toggle_cmd = _make_toggle(bv)
            for w in (cell, lbl_name, lbl_sz, badge, ico):
                w.bind("<Button-1>", toggle_cmd)
                w.config(cursor="hand2")

        # Đồng bộ màu sắc cho toàn bộ thẻ thiết bị bên dưới
        self._update_all_cards_ipa_status()

    # ---------------- BẢNG CẤU HÌNH BACKUP ----------------
    def _setup_backup_panel(self):
        f = self.frame_backup_panel
        f.columnconfigure(0, weight=1)

        box_top = tk.Frame(f, bg=COLOR_KHO_BG)
        box_top.pack(fill="x", padx=2, pady=1)
        box_top.columnconfigure(0, weight=1)

        col_bk = tk.Frame(box_top, bg=COLOR_KHO_BG)
        col_bk.grid(row=0, column=0, sticky="ew")

        self.box_bk = tk.Frame(col_bk, bg="#FFFFFF", highlightbackground="#7C3AED", highlightthickness=2, bd=0, cursor="hand2")
        self.box_bk.pack(fill="x")
        self.box_bk.columnconfigure(1, weight=1)

        self.btn_label_gen = tk.Button(
            self.box_bk,
            text="KHO BACKUP",
            font=("Segoe UI", 9, "bold"),
            fg="#FFFFFF",
            bg="#7C3AED",
            activebackground="#6D28D9",
            activeforeground="#FFFFFF",
            relief="flat",
            bd=0,
            padx=8,
            pady=2,
            cursor="hand2",
            command=lambda: self._browse("GEN_DIR")
        )
        self.btn_label_gen.grid(row=0, column=0, padx=(2, 6), pady=2)
        self.lbl_title_bk = self.btn_label_gen

        self.lbl_path_gen = tk.Label(
            self.box_bk,
            text=DEFAULT_SETTINGS["generalBackupDir"],
            font=("Segoe UI", 10, "bold"),
            fg="#000000",
            bg="#FFFFFF",
            anchor="w",
            cursor="hand2"
        )
        self.lbl_path_gen.grid(row=0, column=1, sticky="ew", padx=(0, 6), pady=2)
        self.lbl_path_gen.bind("<Button-1>", lambda e: self._browse("GEN_DIR"))
        self.box_bk.bind("<Button-1>", lambda e: self._browse("GEN_DIR"))

        box_chk = tk.Frame(box_top, bg=COLOR_KHO_BG)
        box_chk.grid(row=0, column=1, sticky="e", padx=(8, 0), pady=(4, 0))

        self.var_tik = tk.BooleanVar(value=False)
        tk.Checkbutton(box_chk, text="Gỡ TikTok", font=("Segoe UI", 8, "bold"), fg=COLOR_TEXT_MAIN, bg=COLOR_KHO_BG, selectcolor=COLOR_KHO_INNER, activebackground=COLOR_KHO_BG, activeforeground=COLOR_TEXT_WHITE, variable=self.var_tik, command=self._save_settings_from_ui).pack(side="left", padx=4)

        self.var_lite = tk.BooleanVar(value=True)
        self.var_pro = tk.BooleanVar(value=False)
        tk.Checkbutton(box_chk, text="Gỡ TikTok Lite", font=("Segoe UI", 8, "bold"), fg=COLOR_TEXT_MAIN, bg=COLOR_KHO_BG, selectcolor=COLOR_KHO_INNER, activebackground=COLOR_KHO_BG, activeforeground=COLOR_TEXT_WHITE, variable=self.var_lite, command=self._save_settings_from_ui).pack(side="left", padx=4)
        tk.Checkbutton(box_chk, text="Gỡ TikTok Pro", font=("Segoe UI", 8, "bold"), fg=COLOR_TEXT_MAIN, bg=COLOR_KHO_BG, selectcolor=COLOR_KHO_INNER, activebackground=COLOR_KHO_BG, activeforeground=COLOR_TEXT_WHITE, variable=self.var_pro, command=self._save_settings_from_ui).pack(side="left", padx=4)

        self.btn_start_backup = GradientButton(
            f,
            text=f"{Icons.SAVE}  BẮT ĐẦU SAO LƯU (BACKUP ALL)",
            height=38,
            radius=6,
            stops=[(0.0, "#7C3AED"), (0.5, "#6D28D9"), (1.0, "#2563EB")],
            hover_stops=[(0.0, "#8B5CF6"), (0.5, "#7C3AED"), (1.0, "#3B82F6")],
            border_color="#A78BFA",
            font=("Segoe UI", 10, "bold"),
            command=self.start_backup_all
        )
        self.btn_start_backup.pack(fill="x", padx=2, pady=(1, 2))

    # ---------------- TAB SWITCH ----------------
    def _switch_to_restore(self):
        self.current_mode = "RESTORE"
        self.btn_tab_restore.config(bg=COLOR_BLUE_MAIN, fg="#FFFFFF")
        self.btn_tab_backup.config(bg=COLOR_DISABLED, fg=COLOR_TEXT_MUTED)
        self.btn_tab_ipa.config(bg=COLOR_DISABLED, fg=COLOR_TEXT_MUTED)

        self.frame_backup_panel.pack_forget()
        self.frame_ipa_panel.pack_forget()
        self.frame_restore_panel.pack(fill="x")

    def _switch_to_backup(self):
        self.current_mode = "BACKUP"
        self.btn_tab_backup.config(bg=COLOR_BLUE_MAIN, fg="#FFFFFF")
        self.btn_tab_restore.config(bg=COLOR_DISABLED, fg=COLOR_TEXT_MUTED)
        self.btn_tab_ipa.config(bg=COLOR_DISABLED, fg=COLOR_TEXT_MUTED)

        self.frame_restore_panel.pack_forget()
        self.frame_ipa_panel.pack_forget()
        self.frame_backup_panel.pack(fill="x")

    def _switch_to_ipa(self):
        self.current_mode = "IPA"
        self.btn_tab_ipa.config(bg="#7C3AED", fg="#FFFFFF")
        self.btn_tab_restore.config(bg=COLOR_DISABLED, fg=COLOR_TEXT_MUTED)
        self.btn_tab_backup.config(bg=COLOR_DISABLED, fg=COLOR_TEXT_MUTED)

        self.frame_restore_panel.pack_forget()
        self.frame_backup_panel.pack_forget()
        self.frame_ipa_panel.pack(fill="x")
        self._refresh_ipa_list()

    # ---------------- ẨN/HIỆN TAB PHỤ (SAO LƯU & CÀI IPA) ----------------
    def _toggle_extra_tabs(self):
        """Bật/tắt hiển thị 2 tab Sao Lưu & Cài IPA để thu gọn giao diện khi chỉ dùng Restore."""
        self.var_show_extra_tabs.set(not self.var_show_extra_tabs.get())
        self._apply_extra_tabs_visibility()
        self._save_settings_from_ui()

    def _apply_extra_tabs_visibility(self):
        visible = self.var_show_extra_tabs.get()
        if visible:
            self.btn_tab_backup.pack(side="left", padx=(0, 3), ipady=3, expand=True, fill="x")
            self.btn_tab_ipa.pack(side="left", ipady=3, expand=True, fill="x")
            self.btn_toggle_extra_tabs.config(text=f"{Icons.GEAR}  Tab phụ: Hiện", bg=COLOR_BTN_ELEVATED, fg=COLOR_TEXT_MAIN)
        else:
            self.btn_tab_backup.pack_forget()
            self.btn_tab_ipa.pack_forget()
            self.btn_toggle_extra_tabs.config(text=f"{Icons.GEAR}  Tab phụ: Ẩn", bg=COLOR_SUB_BG, fg=COLOR_CYAN_ACCENT)
            # Nếu đang đứng ở tab bị ẩn thì tự động quay về Restore
            if self.current_mode in ("BACKUP", "IPA"):
                self._switch_to_restore()

    # ---------------- LOAD SETTINGS KHỞI ĐỘNG ----------------
    def _load_initial_settings(self):
        """Load settings.json ĐỒNG BỘ ngay khi khởi động để label paths hiển thị đúng
        trước khi bất kỳ timer nào (500ms) chạy và ghi đè settings."""
        try:
            if os.path.exists(SETTINGS_FP):
                with open(SETTINGS_FP, "r", encoding="utf-8") as f:
                    data = json.load(f)
                repaired = repair_ipas_path(data, BASE_DIR)
                unsafe_key = "patchBackupLang" + "BeforeRestore"
                removed_unsafe_setting = data.pop(unsafe_key, None) is not None
                if repaired or removed_unsafe_setting:
                    _write_json_atomic(SETTINGS_FP, data)
                self.last_json_mtime = os.path.getmtime(SETTINGS_FP)
                self._apply_settings_to_ui(data)
                self.log("SYSTEM", f"Đã load cấu hình từ settings.json thành công.")
        except Exception as e:
            self.log("SYSTEM", f"Không thể load settings.json: {e}", is_err=True)

    # ---------------- JSON SYNC ----------------
    def _start_json_sync_loop(self):
        def _check():
            try:
                if os.path.exists(SETTINGS_FP):
                    mtime = os.path.getmtime(SETTINGS_FP)
                    if mtime > self.last_json_mtime:
                        self.last_json_mtime = mtime
                        with open(SETTINGS_FP, "r", encoding="utf-8") as f:
                            data = json.load(f)
                            self._apply_settings_to_ui(data)
            except Exception: pass
            self._update_restore_counter()
            self.after(1000, _check)

        self.after(500, _check)

    def _apply_settings_to_ui(self, data):
        self._applying_settings = True
        try:
            if "storeA" in data and self.lbl_path_a.cget("text") != data["storeA"]: self.lbl_path_a.config(text=data["storeA"])
            if "storeB" in data and self.lbl_path_b.cget("text") != data["storeB"]: self.lbl_path_b.config(text=data["storeB"])
            if "generalBackupDir" in data and self.lbl_path_gen.cget("text") != data["generalBackupDir"]: self.lbl_path_gen.config(text=data["generalBackupDir"])
            if "ipasDir" in data and data["ipasDir"] and hasattr(self, "lbl_ipa_dir") and self.lbl_ipa_dir.cget("text") != data["ipasDir"]:
                self.lbl_ipa_dir.config(text=data["ipasDir"])
                if getattr(self, "current_mode", "") == "IPA":
                    self._refresh_ipa_list()
            if "removeTikTok" in data: self.var_tik.set(bool(data["removeTikTok"]))
            if "removeTikTokLite" in data: self.var_lite.set(bool(data["removeTikTokLite"]))
            if "removeTikTokPro" in data: self.var_pro.set(bool(data["removeTikTokPro"]))
            if "setLangAfterActive" in data: self.var_set_lang_after_active.set(bool(data["setLangAfterActive"]))
            if "autoActivateAfterRestore" in data: self.var_auto_activate_after_restore.set(bool(data["autoActivateAfterRestore"]))
            if "autoWebclipAfterRestore" in data: self.var_auto_webclip_after_restore.set(bool(data["autoWebclipAfterRestore"]))
            if "autoBlockUpdateAfterRestore" in data and hasattr(self, "var_auto_block_update_after_restore"):
                self.var_auto_block_update_after_restore.set(bool(data["autoBlockUpdateAfterRestore"]))
            if "autoRebootIos27" in data and hasattr(self, "var_auto_reboot_ios27"):
                self.var_auto_reboot_ios27.set(bool(data["autoRebootIos27"]))
            if "active" in data and data["active"] in ("A", "B"): self.var_active_store.set(data["active"])
            if "showBackupIpaTabs" in data:
                new_show_extra = bool(data["showBackupIpaTabs"])
                if new_show_extra != self.var_show_extra_tabs.get():
                    self.var_show_extra_tabs.set(new_show_extra)
                    self._apply_extra_tabs_visibility()
            # Only load once so periodic sync does not overwrite edits in either field.
            if not getattr(self, "_webclip_link_loaded", False):
                self.var_custom_webclip_link.set(data.get("customWebclipLink") or "")
                self.var_custom_webclip_link2.set(data.get("customWebclipLink2") or "")
                self._webclip_link_loaded = True
            if "langLocale" in data and data["langLocale"]:
                self.var_lang_locale.set(data["langLocale"])
                loc, lng = _parse_lang_preset(data["langLocale"])
                self.lbl_current_lang.config(text=f"[{data['langLocale']}]")

            today = datetime.now().strftime("%Y-%m-%d")
            App._load_daily_restore_from_settings(self, data, today)

            saved_hourly_date = str(data.get("hourlyRestoreDate", ""))
            saved_hourly_counts = data.get("hourlyRestoreCounts", {})
            if saved_hourly_date == today:
                saved_stats = HourlyRestoreStats(today, saved_hourly_counts)
                current_counts = (
                    self.hourly_restore_stats.snapshot()
                    if self.hourly_restore_stats.date == today
                    else {}
                )
                merged_counts = saved_stats.snapshot()
                for hour, count in current_counts.items():
                    merged_counts[hour] = max(count, merged_counts.get(hour, 0))
                self.hourly_restore_stats = HourlyRestoreStats(today, merged_counts)
            elif self.hourly_restore_stats.date != today:
                self.hourly_restore_stats = HourlyRestoreStats(today, {})

            self._update_restore_counter()
            self._on_store_switch()
        finally:
            self._applying_settings = False

    def _load_daily_restore_from_settings(self, data, today):
        """Tổng hôm nay chỉ lấy từ dailyRestore*; không suy ra từ restoreDoneCount (bền qua nhiều ngày)."""
        try:
            self.restore_done_count = max(0, int(data.get("restoreDoneCount", self.restore_done_count)))
        except (TypeError, ValueError):
            pass
        if data.get("dailyRestoreDate", "") == today:
            try:
                self.daily_restore_count = max(0, int(data.get("dailyRestoreCount", 0)))
            except (TypeError, ValueError):
                self.daily_restore_count = 0
        else:
            self.daily_restore_count = 0
        self.daily_restore_date = today

    def _save_settings_from_ui(self):
        if getattr(self, "_applying_settings", False):
            return
        try:
            data = DEFAULT_SETTINGS.copy()
            if os.path.exists(SETTINGS_FP):
                with open(SETTINGS_FP, "r", encoding="utf-8") as f: data.update(json.load(f))
            data.pop("patchBackupLang" + "BeforeRestore", None)

            data["storeA"] = self.lbl_path_a.cget("text").strip()
            data["storeB"] = self.lbl_path_b.cget("text").strip()
            data["generalBackupDir"] = self.lbl_path_gen.cget("text").strip()
            if hasattr(self, "lbl_ipa_dir"):
                data["ipasDir"] = self.lbl_ipa_dir.cget("text").strip()
            repair_ipas_path(data, BASE_DIR)
            data["removeTikTok"] = self.var_tik.get()
            data["removeTikTokLite"] = self.var_lite.get()
            data["removeTikTokPro"] = self.var_pro.get()
            data["langLocale"] = self.var_lang_locale.get()
            data["setLangAfterActive"] = self.var_set_lang_after_active.get()
            data["autoActivateAfterRestore"] = self.var_auto_activate_after_restore.get()
            data["autoWebclipAfterRestore"] = self.var_auto_webclip_after_restore.get()
            if hasattr(self, "var_auto_block_update_after_restore"):
                data["autoBlockUpdateAfterRestore"] = self.var_auto_block_update_after_restore.get()
            if hasattr(self, "var_auto_reboot_ios27"):
                data["autoRebootIos27"] = self.var_auto_reboot_ios27.get()
            data["active"] = self.var_active_store.get()
            data["showBackupIpaTabs"] = self.var_show_extra_tabs.get()
            data["customWebclipLink"] = self.var_custom_webclip_link.get().strip()
            data["customWebclipLink2"] = self.var_custom_webclip_link2.get().strip()
            data["dailyRestoreDate"] = self.daily_restore_date
            data["dailyRestoreCount"] = self.daily_restore_count
            data["hourlyRestoreDate"] = self.hourly_restore_stats.date
            data["hourlyRestoreCounts"] = self.hourly_restore_stats.snapshot()
            data["restoreDoneCount"] = self.restore_done_count
            data.pop("performanceStatsHidden", None)

            _write_json_atomic(SETTINGS_FP, data)

            self.last_json_mtime = os.path.getmtime(SETTINGS_FP)
        except Exception as e:
            self.log("SYSTEM", f"Lỗi _save_settings_from_ui: {e}", is_err=True)

    def _browse(self, mode):
        curr = BASE_DIR
        if mode == "STORE_A": curr = self.lbl_path_a.cget("text")
        elif mode == "STORE_B": curr = self.lbl_path_b.cget("text")
        elif mode == "GEN_DIR": curr = self.lbl_path_gen.cget("text")

        p = filedialog.askdirectory(initialdir=curr)
        if p:
            if mode == "STORE_A": self.lbl_path_a.config(text=p)
            elif mode == "STORE_B": self.lbl_path_b.config(text=p)
            elif mode == "GEN_DIR": self.lbl_path_gen.config(text=p)
            self._save_settings_from_ui()
            self._on_store_switch()

    def _is_ui_thread(self):
        return threading.get_ident() == self._ui_thread_id

    def _post_ui(self, callback, *args, **kwargs):
        self.ui_queue.put((callback, args, kwargs))

    def _drain_ui_queue(self):
        deadline = time.monotonic() + UI_QUEUE_SLICE_SECONDS
        try:
            for _ in range(200):
                try:
                    callback, args, kwargs = self.ui_queue.get_nowait()
                except queue.Empty:
                    break
                try:
                    callback(*args, **kwargs)
                except Exception as e:
                    self._append_log_file(f"[{_ts()}] SYSTEM: Lỗi UI queue: {e}\n")
                if time.monotonic() >= deadline:
                    break
        finally:
            try:
                self.after(50, self._drain_ui_queue)
            except Exception:
                pass

    @staticmethod
    def _resolve_mascot_state(operations, connected_count, untrusted_count, auto_batch_active=False):
        kinds = set(operations.values())
        if "erase" in kinds:
            return "erase"
        if "restore" in kinds:
            return "restore"
        if "install_ipa" in kinds:
            return "install"
        if kinds.intersection(("block_update", "unblock_update")):
            return "noota"
        if "devmode" in kinds:
            return "devmode"
        if "clear_crashlog" in kinds:
            return "crashlog"
        if kinds.intersection(("activate", "language", "webclip")):
            return "activate"
        if "backup" in kinds:
            return "backup"
        if "shutdown" in kinds:
            return "shutdown"
        if "reboot" in kinds:
            return "power"
        if "auto_activate" in kinds or auto_batch_active:
            return "reboot"
        if untrusted_count:
            return "alert"
        return "idle_ready" if connected_count else "idle_empty"

    def _set_mascot_state(self, state, count=None, progress=None, message=None, hold_seconds=0):
        if not self._is_ui_thread():
            self._post_ui(self._set_mascot_state, state, count, progress, message, hold_seconds)
            return
        if not hasattr(self, "astro_bot"):
            return
        self.astro_bot.set_state(state, count=count, progress=progress, message=message)
        if hold_seconds:
            self._mascot_hold_until = time.time() + hold_seconds

    def _refresh_mascot_state(self, connected_count, untrusted_count):
        if time.time() < getattr(self, "_mascot_hold_until", 0):
            return
        operations = self.operations.snapshot()
        state = self._resolve_mascot_state(
            operations, connected_count, untrusted_count, self.auto_activate_batch_active
        )
        active_count = sum(1 for kind in operations.values() if kind == "restore")
        if state == "activate":
            active_count = sum(1 for kind in operations.values() if kind in ("activate", "language", "webclip"))
        elif state == "install":
            active_count = sum(1 for kind in operations.values() if kind == "install_ipa")
        elif state == "reboot":
            active_count = sum(1 for kind in operations.values() if kind == "auto_activate")
        elif state == "backup":
            active_count = sum(1 for kind in operations.values() if kind == "backup")
        elif state == "noota":
            active_count = sum(1 for kind in operations.values() if kind in ("block_update", "unblock_update"))
        elif state == "devmode":
            active_count = sum(1 for kind in operations.values() if kind == "devmode")
        elif state == "crashlog":
            active_count = sum(1 for kind in operations.values() if kind == "clear_crashlog")
        elif state == "erase":
            active_count = sum(1 for kind in operations.values() if kind == "erase")
        elif state == "shutdown":
            active_count = sum(1 for kind in operations.values() if kind == "shutdown")
        elif state == "power":
            active_count = sum(1 for kind in operations.values() if kind == "reboot")
        elif state == "alert":
            active_count = untrusted_count
        else:
            active_count = connected_count

        progress_values = []
        if state in ("restore", "install", "backup"):
            wanted_kind = {"restore": "restore", "install": "install_ipa", "backup": "backup"}[state]
            for udid, kind in operations.items():
                row = self.rows.get(udid)
                if kind == wanted_kind and row and hasattr(row, "pb"):
                    try:
                        progress_values.append(float(row.pb["value"]))
                    except (TypeError, ValueError, tk.TclError):
                        pass
        progress = round(sum(progress_values) / len(progress_values)) if progress_values else 0
        self.astro_bot.set_state(state, count=active_count, progress=progress)

    def _queue_poll_sync(self, udids, trust_results, info_results):
        with self._poll_lock:
            self._poll_latest = (udids, trust_results, info_results)
            if self._poll_sync_pending:
                return
            self._poll_sync_pending = True
        self._post_ui(self._apply_latest_poll)

    def _apply_latest_poll(self):
        with self._poll_lock:
            payload = self._poll_latest
            self._poll_latest = None
            self._poll_sync_pending = False
        if payload is not None:
            self._sync_cards(*payload)

    def _append_log_file(self, message):
        try:
            with self.log_file_lock:
                with open(self.log_file_path, "a", encoding="utf-8", newline="") as stream:
                    stream.write(redact_log(message))
        except Exception:
            pass

    def log(self, udid, line, is_err=False, is_warn=False, is_ok=False):
        prefix = f"{udid[:6]}...{udid[-8:]}" if udid and len(udid) > 16 else (udid or "SYSTEM")
        msg = f"[{_ts()}] {prefix}: {line}\n"
        self._append_log_file(f"[{_ts()}] {udid or 'SYSTEM'}: {line}\n")
        # Bound payload size before it enters the UI queue, not only the widget.
        if len(msg) > UI_LOG_ENTRY_MAX_CHARS:
            msg = msg[:UI_LOG_ENTRY_MAX_CHARS] + "… [xem đầy đủ trong file log]\n"
        App._post_ui(self, self._write_log, msg, is_err, is_warn, is_ok)

    def _write_log(self, msg, is_err, is_warn=False, is_ok=False):
        try:
            m = re.match(r"^(\[\d{2}:\d{2}:\d{2}\])\s+([^:]+:)?\s*(.*)$", msg)
            if m:
                ts_part = m.group(1) + " "
                udid_part = (m.group(2) + " ") if m.group(2) else ""
                body_part = m.group(3) + "\n"
                self.txt_log.insert("end", ts_part, "log_ts")
                if udid_part:
                    self.txt_log.insert("end", udid_part, "log_udid")
                tag = "err" if is_err else ("alert" if is_warn else ("ok" if is_ok else "log_body"))
                self.txt_log.insert("end", body_part, tag)
            else:
                tag = "err" if is_err else ("alert" if is_warn else ("ok" if is_ok else "log_body"))
                self.txt_log.insert("end", msg, tag)
            line_count = int(self.txt_log.index("end-1c").split(".")[0])
            if line_count > UI_LOG_MAX_LINES:
                self.txt_log.delete("1.0", f"{line_count - UI_LOG_MAX_LINES + 1}.0")
            char_count = self.txt_log.count("1.0", "end-1c", "chars")
            if char_count and char_count[0] > UI_LOG_MAX_CHARS:
                self.txt_log.delete("1.0", f"1.0 + {char_count[0] - UI_LOG_MAX_CHARS} chars")
            self.txt_log.see("end")
        except Exception: pass

    def _parse_any_percent(self, s):
        try:
            raw = str(s or '').strip()
            if not raw:
                return None
            # Bỏ qua dòng tiến độ transfer file con (có số thập phân như 18.0%, kích thước file KB/MB, hoặc ký tự >)
            if re.search(r'\d+\.\d+\s*%', raw) or re.search(r'\b(?:B|KB|MB|GB)\b', raw, re.I) or '>' in raw:
                return None
            # Chỉ nhận % nguyên (overall progress)
            m = re.findall(r'(?<![\d.])(\d{1,3})\s*%(?!\S)', raw)
            if m:
                val = int(m[-1])
                if 0 <= val <= 100:
                    return val
        except Exception:
            pass
        return None

    def _should_log_stream_line(self, udid, line):
        s = str(line or '').strip()
        if not s:
            return False
        # Bỏ qua dòng thông báo file đang transfer (Sending... / Receiving...), tránh trùng từ khóa trong tên file
        if s.startswith(('Sending', 'Receiving')):
            return False
        low = s.lower()
        important_words = (
            'error', 'fail', 'failed', 'thất bại', 'lỗi',
            'complete', 'completed', 'success', 'successful',
            'restore successful', 'mberrordomain', 'run:',
            'warning', 'disconnect', 'timeout'
        )
        if any(w in low for w in important_words):
            return True
        pct = self._parse_any_percent(s)
        if pct is None:
            return False
        key = udid or 'GENERAL'
        progress_dict = getattr(self, '_last_progress_log', None)
        last = progress_dict.get(key) if progress_dict is not None else None
        if last is not None and pct == last:
            return False
        if pct in (0, 1, 3, 50, 90, 95, 99, 100):
            if progress_dict is not None:
                progress_dict[key] = pct
            return True
        if last is None or abs(pct - last) >= 5:
            if progress_dict is not None:
                progress_dict[key] = pct
            return True
        return False

    def _build_info(self, u, is_trusted=True):
        if not is_trusted:
            return {
                "name": "iPhone (Not Trust)",
                "model": "N/A",
                "ios": "?",
                "ios_t": (0, 0, 0),
                "imei": "—",
                "sn": "—",
                "ecid": "—",
                "storage": None,
                "trusted": False
            }

        ios_str = ideviceinfo_k(u, "ProductVersion")
        dev_name = ideviceinfo_k(u, "DeviceName")
        return {
            "name": dev_name if dev_name else "iPhone",
            "model": ideviceinfo_k(u, "ProductType") or "",
            "ios": ios_str if ios_str else "?",
            "ios_t": parse_ios_ver(ios_str),
            "imei": ideviceinfo_k(u, "InternationalMobileEquipmentIdentity") or ideviceinfo_k(u, "IMEI") or "",
            "sn": ideviceinfo_k(u, "SerialNumber") or "",
            "ecid": ideviceinfo_k(u, "UniqueChipID") or "",
            "storage": get_device_storage_usage(u),
            "trusted": True
        }

    # ================== POLLING SIÊU TỐC TỰ ĐỘNG LÀM SẠCH CACHE KHÔNG DELAY ==================
    def _poll_once(self, executor, info_cache, ios_retry_ts):
        udids = poll_connected_udids()
        if udids is None:
            # idevice_id bị timeout/lỗi tạm thời khi USB tải nặng: giữ nguyên cache, bỏ qua nhịp này.
            return False

        current_set = set(udids)
        now_mono = time.monotonic()
        busy_ops = self.operations.snapshot() if hasattr(self, "operations") else {}
        reboot_tracker = getattr(self, "reboot_tracker", None)

        for cached_u in list(TRUSTED_CACHE):
            if cached_u not in current_set and busy_ops.get(cached_u) not in ("restore", "backup"):
                TRUSTED_CACHE.discard(cached_u)
        for cached_u in list(info_cache.keys()):
            is_rebooting = reboot_tracker.is_waiting(cached_u) if reboot_tracker else False
            if cached_u not in current_set and cached_u not in busy_ops and not is_rebooting:
                info_cache.pop(cached_u, None)
                ios_retry_ts.pop(cached_u, None)

        if udids:
            skip_trust_ops = {"restore", "backup"}
            untrusted_targets = [
                u for u in udids
                if u not in TRUSTED_CACHE and busy_ops.get(u) not in skip_trust_ops
            ]
            futures = {u: executor.submit(check_device_trust, u) for u in untrusted_targets}
            new_results = {u: f.result() for u, f in futures.items()}

            trust_results = {}
            for u in udids:
                if u in TRUSTED_CACHE or busy_ops.get(u) in skip_trust_ops:
                    trust_results[u] = True
                else:
                    trust_results[u] = new_results.get(u, False)
        else:
            trust_results = {}

        has_heavy_transfer = any(op in ("restore", "backup") for op in busy_ops.values())
        info_futures = {}
        for u in udids:
            trusted = trust_results.get(u, False)
            cached = info_cache.get(u)
            is_busy = u in busy_ops
            is_rebooting = reboot_tracker.is_waiting(u) if reboot_tracker else False

            if is_busy:
                if cached is None and not trusted:
                    info_cache[u] = self._build_info(u, is_trusted=False)
                continue
            if is_rebooting and cached is not None:
                continue

            if cached is None or cached.get("trusted") != trusted:
                info_futures[u] = executor.submit(self._build_info, u, trusted)
                ios_retry_ts[u] = now_mono
            elif (
                trusted
                and not has_heavy_transfer
                and parse_ios_ver(cached.get("ios", "")) == (0, 0, 0)
                and (now_mono - ios_retry_ts.get(u, 0.0) >= POLL_IOS_RETRY_INTERVAL)
            ):
                info_futures[u] = executor.submit(self._build_info, u, trusted)
                ios_retry_ts[u] = now_mono

        for u, future in info_futures.items():
            info_cache[u] = future.result()
        info_results = {u: info_cache[u] for u in udids if u in info_cache}

        self._queue_poll_sync(udids, trust_results, info_results)
        return True

    def _start_polling(self):
        def _poll():
            info_cache = {}
            ios_retry_ts = {}
            with ThreadPoolExecutor(max_workers=MAX_CONCURRENCY) as executor:
                while True:
                    try:
                        self._poll_once(executor, info_cache, ios_retry_ts)
                    except Exception:
                        break

                    has_active_ops = bool(hasattr(self, "operations") and self.operations.snapshot())
                    time.sleep(1.0 if has_active_ops else 0.3)

        threading.Thread(target=_poll, daemon=True).start()

    def _calculate_columns(self, width=None):
        """Tính toán số cột thẻ thiết bị tối ưu (tối thiểu 4 thiết bị / hàng):
        - Mặc định & màn hình tiêu chuẩn (width < 1750px): tối thiểu 4 thiết bị trên 1 hàng
        - Khi phóng to Full HD (1750px <= width < 2200px): hiển thị 5 thiết bị trên 1 hàng
        - Màn hình siêu rộng 2K/4K (width >= 2200px): 6 cột
        """
        if width is None:
            try:
                width = self.dev_canvas.winfo_width()
            except Exception:
                width = 0
        if width <= 0:
            return getattr(self, "_grid_cols", 4)
        if width < 1750:
            return 4
        elif width < 2200:
            return 5
        else:
            return 6

    def _relayout_cards(self, cols=None):
        """Co giãn và chia lại lưới thẻ thiết bị linh hoạt (Responsive Grid)"""
        if cols is None:
            cols = self._calculate_columns()
        self._grid_cols = cols

        # Cấu hình lại trọng số các cột linh hoạt (dùng uniform='' để xóa nhóm cột cũ triệt để)
        for col in range(12):
            if col < cols:
                self.grid_container.columnconfigure(col, weight=1, uniform="dev_col")
            else:
                self.grid_container.columnconfigure(col, weight=0, uniform="")

        # Thẻ của máy đang rút USB để reboot được ẩn khỏi lưới (vẫn giữ đối tượng)
        hidden = getattr(self, "_reboot_hidden_cards", ())
        for udid in hidden:
            if udid in self.rows:
                self.rows[udid].grid_forget()
        udid_list = [u for u in self.rows.keys() if u not in hidden]
        for idx, udid in enumerate(udid_list):
            r = idx // cols
            c = idx % cols
            card = self.rows[udid]
            card.set_slot(idx + 1)
            card.grid_forget()
            card.grid(row=r, column=c, padx=4, pady=3, sticky="ew")
        self._update_all_cards_ipa_status()

    def _available_udids(self):
        """Máy thật sự sẵn sàng cho thao tác hàng loạt: đang có trên USB và không
        trong khoá reboot. Thẻ của máy vừa Restore/reboot (kể cả đã rút ra, đang
        ẩn) vẫn nằm trong self.rows nên phải lọc, tránh phân bổ/chạy lệnh vào máy ma
        hoặc Restore đè lên máy vừa nạp xong."""
        hidden = getattr(self, "_reboot_hidden_cards", ())
        ready = []
        skipped = 0
        for udid in list(self.rows.keys()):
            if udid in hidden or self.reboot_tracker.is_waiting(udid):
                skipped += 1
            else:
                ready.append(udid)
        if skipped:
            self.log("SYSTEM", f"Bỏ qua {skipped} máy đang khởi động lại / chưa cắm lại.", is_warn=True)
        return ready

    def _sync_cards(self, current_udids, trust_results, info_results=None):
        info_results = info_results or {}
        with self.lock:
            absent_since = self.__dict__.setdefault("_restore_device_absent_since", {})
            for udid in getattr(self, "active_restores", ()):
                if udid in current_udids:
                    absent_since.pop(udid, None)
                else:
                    absent_since.setdefault(udid, time.monotonic())
            need_relayout = False
            trusted_cnt = 0
            untrusted_cnt = 0
            now_ts = time.time()
            hidden = self.__dict__.setdefault("_reboot_hidden_cards", set())

            for udid in list(self.rows.keys()):
                if udid not in current_udids:
                    if self.reboot_tracker.is_waiting(udid, now=now_ts):
                        # Ghi nhận máy đã thật sự rút khỏi USB để phân biệt
                        # "chưa kịp reboot" với "đã reboot xong và cắm lại".
                        if not self.reboot_tracker.saw_absence(udid):
                            self.log(udid, "Đã ngắt kết nối (iPhone đang khởi động lại)...")
                        self.reboot_tracker.note_absent(udid)
                        self.rows[udid].push_step("Hoàn tất • Đang khởi động lại...")
                        # Ẩn thẻ khỏi lưới cho khớp số máy thật trên USB, nhưng giữ
                        # đối tượng để worker vẫn cập nhật được và không mất tiến độ.
                        if udid not in hidden:
                            hidden.add(udid)
                            need_relayout = True
                        continue
                    hidden.discard(udid)
                    self.rows[udid].destroy()
                    del self.rows[udid]
                    need_relayout = True
                    self.log(udid, "Đã ngắt kết nối.")

            for udid in current_udids:
                if udid in hidden:
                    hidden.discard(udid)
                    need_relayout = True
                is_locked_reboot = self.reboot_tracker.is_waiting(udid, now=now_ts)
                
                if is_locked_reboot:
                    is_trusted = True
                else:
                    is_trusted = trust_results.get(udid, False)

                if is_trusted: trusted_cnt += 1
                else: untrusted_cnt += 1

                if udid not in self.rows:
                    info = info_results.get(udid) or self._build_info(udid, is_trusted=False)
                    card = DeviceCard(self.grid_container, udid, info, app_ref=self)
                    self.rows[udid] = card
                    need_relayout = True
                    self.log(udid, f"Kết nối: {info['name']} • iOS {info['ios']}")
                else:
                    card = self.rows[udid]
                    if is_locked_reboot:
                        card.push_step("Hoàn tất • Đang khởi động lại...")
                        # Chỉ giải phóng khóa reboot khi máy ĐÃ từng rút ra rồi cắm
                        # lại và Trust thật. Nếu clear ngay lúc máy còn đang cắm
                        # (chưa kịp reboot), khóa mất tác dụng và thẻ bị xoá oan.
                        if trust_results.get(udid, False) and self.reboot_tracker.saw_absence(udid):
                            self.reboot_tracker.clear(udid)
                            self.log(udid, f"Đã kết nối lại sau khởi động lại: {card.info.get('name', 'iPhone')} • iOS {card.info.get('ios', '?')}")
                            operations = getattr(self, "operations", None)
                            if operations is None or udid not in operations.snapshot():
                                card.push_step("Hoàn tất • Đã kết nối lại")
                    else:
                        new_info = info_results.get(udid)
                        trust_changed = card.info.get("trusted") != is_trusted
                        ios_recovered = (
                            is_trusted
                            and parse_ios_ver(card.info.get("ios", "")) == (0, 0, 0)
                            and new_info is not None
                            and parse_ios_ver(new_info.get("ios", "")) != (0, 0, 0)
                        )
                        if trust_changed or ios_recovered:
                            info = new_info or self._build_info(udid, is_trusted=is_trusted)
                            card.update_trust_status(is_trusted, info)
                            if trust_changed and is_trusted:
                                self.log(udid, f"Đã xác nhận Trust: {info['name']} • iOS {info['ios']}")

            if need_relayout:
                self._relayout_cards()
                if getattr(self, "current_mode", "") == "IPA":
                    self._refresh_ipa_list()
            else:
                self._update_all_cards_ipa_status()

            idle_ios27_cnt = 0
            idle_heavy_cnt = 0
            for u, card in self.rows.items():
                is_idle = App._device_busy_reason_unlocked(self, u, now=now_ts) is None
                if is_idle:
                    card_info = getattr(card, "info", {}) or {}
                    if parse_ios_ver(str(card_info.get("ios", "") or ""))[0] >= 27:
                        idle_ios27_cnt += 1
                    if _is_heavy_storage(card_info.get("storage")):
                        idle_heavy_cnt += 1
            App._update_reboot_ios27_button(self, idle_ios27_cnt)
            App._update_clean_heavy_button(self, idle_heavy_cnt)

            dev_cnt = len(self.rows)
            # Thẻ của máy đang reboot vẫn được giữ lại, nhưng bộ đếm phải phản ánh
            # số máy thật sự đang cắm USB (giống hành vi trước khi giữ thẻ).
            connected_cnt = trusted_cnt + untrusted_cnt
            self.lbl_dev_count.config(text=f"Tổng: {connected_cnt}")
            self.lbl_trust_count.config(text=f"Trust: {trusted_cnt}")
            self.lbl_untrust_count.config(text=f"Not Trust: {untrusted_cnt}")
            if hasattr(self, "lbl_stat_total_dev"):
                self.lbl_stat_total_dev.config(text=str(connected_cnt))
            if hasattr(self, "lbl_log_dev_info"):
                self.lbl_log_dev_info.config(text=str(connected_cnt))
            self._refresh_mascot_state(dev_cnt, untrusted_cnt)

    # BẢNG PHÂN BỔ HIỂN THỊ CHI TIẾT
    def _show_confirm_frame(self, confirm_items):
        for widget in self.conf_list_container.winfo_children():
            widget.destroy()

        self.btn_run_conf.config(state="normal", bg=COLOR_EMERALD_MAIN)
        self.btn_cancel_conf.config(state="normal", bg=COLOR_RED_ERR)

        for column in range(CONFIRM_GRID_COLUMNS):
            self.conf_list_container.columnconfigure(column, weight=1, uniform="conf_col")

        for idx, item in enumerate(confirm_items):
            r = idx // CONFIRM_GRID_COLUMNS
            c = idx % CONFIRM_GRID_COLUMNS

            cell_f = tk.Frame(self.conf_list_container, bg=COLOR_SUB_BG, highlightbackground=COLOR_WHITE_BORDER, highlightthickness=1, bd=0)
            cell_f.grid(row=r, column=c, padx=5, pady=4, sticky="ew")

            m_color = COLOR_EMERALD_ACCENT if "UDID" in item['match_type'] else COLOR_CYAN_ACCENT

            lbl_line1_stt = tk.Label(cell_f, text=f"{idx + 1}. {Icons.FOLDER}  {item['folder_name']} (iOS {item['bk_ios']})", font=("Segoe UI", 10, "bold"), fg=COLOR_CYAN_ACCENT, bg=COLOR_SUB_BG, anchor="w")
            lbl_line1_stt.pack(side="top", anchor="w", padx=8, pady=(6, 0))

            lbl_line1_dev = tk.Label(cell_f, text=f"   {Icons.ARROW_RIGHT} {Icons.PHONE}  {item['dev_name']} (iOS {item['dev_ios']}) [{item['match_type']}]", font=("Segoe UI", 10, "bold"), fg=m_color, bg=COLOR_SUB_BG, anchor="w")
            lbl_line1_dev.pack(side="top", anchor="w", padx=8, pady=(2, 0))

            lbl_line2_udid = tk.Label(cell_f, text=f"   UDID TARGET: {item['udid']}", font=("Consolas", 9), fg=COLOR_TEXT_MUTED, bg=COLOR_SUB_BG, anchor="w")
            lbl_line2_udid.pack(side="top", anchor="w", padx=8, pady=(2, 6))

        self.frame_dev_zone.pack_forget()
        self.frame_confirm_zone.pack(fill="both", expand=True)

    def _hide_confirm_frame(self):
        self.frame_confirm_zone.pack_forget()
        self.frame_dev_zone.pack(fill="both", expand=True)

    def _execute_confirmed_restore(self):
        if self.active_restores:
            messagebox.showwarning("RESTORE ĐANG CHẠY", "Chờ đợt Restore hiện tại kết thúc trước khi chạy đợt mới.")
            return
        # Xác định kho đích theo lựa chọn radio
        active = self.var_active_store.get()
        if active == "A":
            target_root = self.lbl_path_b.cget("text").strip()
            src_label = "A"
        else:
            target_root = self.lbl_path_a.cget("text").strip()
            src_label = "B"

        auto_activate = bool(self.var_auto_activate_after_restore.get())
        auto_webclip = bool(getattr(self, "var_auto_webclip_after_restore", None) and self.var_auto_webclip_after_restore.get())
        auto_block_update = bool(getattr(self, "var_auto_block_update_after_restore", None) and self.var_auto_block_update_after_restore.get())
        webclips = self._custom_webclips() if auto_webclip else ()
        if auto_webclip and not webclips:
            messagebox.showwarning("THIẾU LINK WEB APP", "Vui lòng nhập ít nhất một link Web App trước khi Restore.")
            return
        # Tạo Web App hoặc Chặn Update sau Restore đều cần chờ máy reboot xong rồi mới Activate.
        auto_activate = auto_activate or auto_webclip or auto_block_update
        set_language = bool(self.var_set_lang_after_active.get())
        language_preset = self.var_lang_locale.get()
        self.btn_run_conf.config(state="disabled", bg="#94A3B8")
        self.btn_cancel_conf.config(state="disabled", bg="#94A3B8")
        jobs = []
        for target_udid, bk_path in self.pending_restore_map:
            if not self._begin_operation(target_udid, "restore"):
                continue
            jobs.append((target_udid, bk_path))
        with self.lock:
            self._restore_batch_moved_count = 0
            self._restore_batch_total = len(jobs)
            # Reserve every member before the first thread can finish.
            self.active_restores.update(udid for udid, _ in jobs)
        self.log("SYSTEM", f"Restore {len(jobs)} máy: khởi động lại ngay từng máy ngay khi nạp xong.")
        for target_udid, bk_path in jobs:
            try:
                threading.Thread(
                    target=self._restore_worker,
                    args=(
                        target_udid, bk_path, target_root, src_label, auto_activate,
                        set_language, language_preset, True, None, webclips, auto_block_update,
                    ),
                    daemon=True,
                ).start()
            except Exception as exc:
                with self.lock:
                    self.active_restores.discard(target_udid)
                self.operations.end(target_udid, "restore")
                self.log(target_udid, f"Không khởi chạy được Restore: {exc}", is_err=True)
        
        self.after(150, self._hide_confirm_frame)

    # ================== WORKER CÀI IPA HÀNG LOẠT ==================
    def start_install_ipa_all(self):
        if not self._require_license():
            return
        udids = self._available_udids()
        if not udids:
            messagebox.showwarning("CẢNH BÁO", "Không có thiết bị kết nối!")
            return

        ipa_dir = self.lbl_ipa_dir.cget("text").strip()
        selected_ipas = [
            os.path.join(ipa_dir, fn)
            for fn, bv in self._ipa_vars.items()
            if bv.get()
        ]

        if not selected_ipas:
            messagebox.showwarning("CẢNH BÁO", "Chưa chọn file .ipa nào!")
            return

        uninstall_first = self.var_ipa_uninstall_first.get()

        started_count = 0
        for udid in udids:
            if not self._begin_operation(udid, "install_ipa"):
                continue
            started_count += 1
            threading.Thread(
                target=self._install_ipa_worker,
                args=(udid, selected_ipas, uninstall_first, True),
                daemon=True,
            ).start()
        if started_count:
            self._set_mascot_state("install", count=started_count, progress=0)

    def _install_ipa_worker(self, udid, ipa_paths, uninstall_first=True, operation_reserved=False):
        row = self.rows.get(udid)
        if not SEMAPHORE.acquire(timeout=1):
            if row: row.push_step("Chờ slot...")
            SEMAPHORE.acquire()
        try:
            if not pair_validate(udid, log_fn=lambda s, **_: self.log(udid, s)):
                if row: row.push_step("Lỗi Pair")
                return

            # TỰ ĐỘNG NHẬN DIỆN THÔNG MINH THEO UDID:
            # Nếu danh sách file IPA có chứa file mang mã UDID của máy này,
            # máy sẽ CHỈ CÀI ĐÚNG FILE ĐÓ (không bao giờ bị cài nhầm file của máy khác).
            udid_clean = udid.lower().replace("-", "")
            matched_ipas = [
                p for p in ipa_paths
                if udid.lower() in os.path.basename(p).lower()
                or udid_clean in os.path.basename(p).lower().replace("-", "")
            ]
            if matched_ipas:
                target_ipas = matched_ipas
                self.log(udid, f"🎯 Khớp file IPA theo UDID: {os.path.basename(matched_ipas[0])}")
            else:
                # Nếu không có file mang UDID của máy này:
                # Chỉ lấy file IPA chung (không mang mã UDID của máy khác trong tên)
                udid_pat = re.compile(r'[0-9a-fA-F]{8}[-_][0-9a-fA-F]{16}|[0-9a-fA-F]{25,}')
                generic_ipas = [
                    p for p in ipa_paths
                    if not udid_pat.search(os.path.basename(p))
                ]
                target_ipas = generic_ipas

            # Lọc bỏ hoàn toàn các file gốc chưa ký (und3fined / unsigned)
            target_ipas = [
                p for p in target_ipas
                if "und3fined" not in os.path.basename(p).lower()
                and "unsigned" not in os.path.basename(p).lower()
            ]
            if not target_ipas:
                self.log(udid, "⚠️ Máy này chưa có file IPA đã ký phù hợp trong danh sách!", is_err=True)
                if row: row.push_step("Thiếu IPA ký")
                return

            total = len(target_ipas)
            for idx, ipa_path in enumerate(target_ipas, 1):
                label = os.path.basename(ipa_path)

                # Gỡ app cũ dựa theo tên file ipa (phát hiện tiktok / tiktok lite)
                if uninstall_first:
                    fn_lower = label.lower()
                    # Chuẩn hóa: đổi dấu gạch dưới, gạch ngang, dấu cách thành dấu chấm
                    fn_norm = fn_lower.replace("_", ".").replace("-", ".").replace(" ", ".")
                    uninstalled = False

                    if "tiktok.lite" in fn_norm or "musicallylite" in fn_norm:
                        uninstall_app_any(udid, BIDS_TIKTOK_LITE, "TikTok Lite", row,
                                          lambda s, is_err=False: self.log(udid, s, is_err=is_err))
                        uninstalled = True
                    elif "tiktok.pro" in fn_norm:
                        bid = _extract_bundle_id_from_ipa(ipa_path)
                        bids = list(dict.fromkeys(([bid] if bid else []) + list(BIDS_TIKTOK_PRO)))
                        uninstall_app_any(udid, bids, "TikTok Pro", row,
                                          lambda s, is_err=False: self.log(udid, s, is_err=is_err))
                        uninstalled = True
                    elif "tiktok" in fn_norm or "musically" in fn_norm or "ugc" in fn_norm:
                        uninstall_app_any(udid, BIDS_TIKTOK, "TikTok", row,
                                          lambda s, is_err=False: self.log(udid, s, is_err=is_err))
                        uninstalled = True

                    # Fallback: Trích xuất bundle ID thực từ file IPA nếu tên file không khớp
                    if not uninstalled:
                        bid = _extract_bundle_id_from_ipa(ipa_path)
                        if bid:
                            self.log(udid, f"Gỡ app cũ (bundle: {bid})...")
                            uninstall_app_any(udid, [bid], bid, row,
                                              lambda s, is_err=False: self.log(udid, s, is_err=is_err))

                short_label = f"[{idx}/{total}] {label[:15]}..."
                if row: row.push_step(f"{short_label} Đang chuẩn bị...")
                ok = install_ipa(
                    udid, ipa_path, short_label,
                    row,
                    lambda s, is_err=False: self.log(udid, s, is_err=is_err)
                )
                status = "✓" if ok else "✗"
                self.log(udid, f"[{idx}/{total}] Cài {label} {status}")

            if row: row.push_step("Cài IPA xong")
        finally:
            SEMAPHORE.release()
            if operation_reserved:
                self.operations.end(udid, "install_ipa")

    # ================== WORKER BACKUP (CƠ CHẾ ĐẶT TÊN 1_iPhone, 2_iPhone...) ==================
    def start_backup_all(self):
        if not self._require_license():
            return
        udids = self._available_udids()
        if not udids:
            messagebox.showwarning("CẢNH BÁO", "Không có thiết bị kết nối!")
            return
        target_root = self.lbl_path_gen.cget("text").strip()
        os.makedirs(target_root, exist_ok=True)
        self._save_settings_from_ui()

        names_by_udid = self._reserve_backup_names(target_root, udids)
        remove_tiktok = bool(self.var_tik.get())
        remove_tiktok_lite = bool(self.var_lite.get())
        remove_tiktok_pro = bool(self.var_pro.get())

        jobs = [udid for udid in udids if self._begin_operation(udid, "backup")]
        total = remaining = len(jobs)
        successful = 0

        def finish_backup(succeeded):
            nonlocal remaining, successful
            with self.lock:
                successful += int(succeeded)
                remaining -= 1
                if remaining:
                    return

            if successful == total:
                message = f"🔔 ĐÃ BACKUP XONG {successful}/{total} MÁY – CÓ THỂ TIẾP TỤC CÔNG VIỆC."
            else:
                message = (
                    f"🔔 ĐỢT BACKUP KẾT THÚC – ĐÃ SAO LƯU {successful}/{total} MÁY. "
                    f"Kiểm tra {total - successful} máy chưa sao lưu được."
                )
            self.log("SYSTEM", message, is_warn=True)

        def run_backup(udid):
            succeeded = False
            try:
                succeeded = self._backup_worker(
                    udid, target_root, names_by_udid.get(udid), remove_tiktok, remove_tiktok_lite,
                    operation_reserved=True, remove_tiktok_pro=remove_tiktok_pro,
                )
            except Exception as exc:
                self.log(udid, f"Lỗi Backup: {exc}", is_err=True)
            finally:
                finish_backup(succeeded)

        for udid in jobs:
            try:
                threading.Thread(target=run_backup, args=(udid,), daemon=True).start()
            except RuntimeError as exc:
                self.operations.end(udid, "backup")
                self.log(udid, f"Không thể bắt đầu Backup: {exc}", is_err=True)
                finish_backup(False)

    def _reserve_backup_names(self, target_root, udids):
        names_by_udid = {}
        used_names = set()
        with self.lock:
            root_key = os.path.abspath(target_root).lower()
            current_max = _max_backup_index(target_root)
            next_index = max(current_max, self._backup_name_counters.get(root_key, 0))
            existing_names = set()
            try:
                existing_names = {name for name in os.listdir(target_root) if os.path.isdir(os.path.join(target_root, name))}
            except Exception:
                pass
            for udid in udids:
                card = self.rows.get(udid)
                dev_name = card.info.get('name') if card else 'iPhone'
                dev_name = re.sub(r'[^\w\-\s]', '', dev_name).strip() or 'iPhone'
                while True:
                    next_index += 1
                    reserved = f"{next_index}_{dev_name}"
                    if reserved not in existing_names and reserved not in used_names:
                        break
                used_names.add(reserved)
                names_by_udid[udid] = reserved
            self._backup_name_counters[root_key] = next_index
        return names_by_udid

    def _generate_next_backup_foldername(self, target_root, base_device_name="iPhone"):
        clean_name = re.sub(r'[^\w\-\s]', '', base_device_name).strip() or "iPhone"
        next_idx = _max_backup_index(target_root) + 1
        candidate = f"{next_idx}_{clean_name}"
        if os.path.exists(os.path.join(target_root, candidate)):
            dup_idx = 1
            while True:
                dup_candidate = f"{candidate}_{dup_idx}"
                if not os.path.exists(os.path.join(target_root, dup_candidate)):
                    candidate = dup_candidate
                    break
                dup_idx += 1
        return candidate

    def _backup_worker(self, udid, target_root, reserved_name=None, remove_tiktok=False, remove_tiktok_lite=False, operation_reserved=False, remove_tiktok_pro=False):
        with self.lock:
            self.active_backups.add(udid)
            active_count = len(self.active_backups)
        slot_held = False
        backup_job = None
        try:
            self._set_mascot_state("backup", count=active_count)
            row = self.rows.get(udid)
            if not SEMAPHORE.acquire(timeout=1):
                if row: row.push_step("Đang chờ slot...")
                SEMAPHORE.acquire()
            slot_held = True

            if not pair_validate(udid, log_fn=lambda s, **_: self.log(udid, s)):
                if row: row.push_step("Lỗi Pair")
                return False

            if row:
                row.push_step("Đang Sao Lưu")
                row.set_pct(0)

            if hasattr(self, "_last_progress_log") and isinstance(self._last_progress_log, dict):
                self._last_progress_log[udid] = None
            last_pct = -1

            def on_line(s, is_err=False):
                nonlocal last_pct
                if is_err or self._should_log_stream_line(udid, s):
                    self.log(udid, s, is_err=is_err)
                pct = self._parse_any_percent(s)
                if pct is not None and pct != last_pct and row:
                    last_pct = pct
                    row.set_pct(pct)
                    row.push_step(f"Sao lưu {pct}%")

            backup_job = create_backup_job(target_root, udid)
            rc, _ = run_stream(
                ["idevicebackup2", "-u", udid, "backup", "--full", backup_job.job_root],
                on_line=on_line,
            )
            created_default_dir = backup_job.output_path

            if rc == 0 and os.path.isdir(created_default_dir) and not verify_backup_layout(created_default_dir):
                info = self._build_info(udid)
                dev_name = info.get('name', 'iPhone')
                
                with self.lock:
                    if not reserved_name:
                        final_name = self._generate_next_backup_foldername(target_root, dev_name)
                    else:
                        final_name = reserved_name
                    final_dst = os.path.join(target_root, final_name)
                    if os.path.exists(final_dst):
                        final_name = f"{final_name}_{int(time.time())}"
                        final_dst = os.path.join(target_root, final_name)
                    os.rename(created_default_dir, final_dst)

                if row:
                    row.set_pct(100)
                    row.push_step("Backup xong")
                self.log(udid, f"Backup hoàn tất ➔ Thư mục: {final_name}")

                if remove_tiktok:
                    uninstall_app_any(udid, BIDS_TIKTOK, "TikTok", row, lambda s, is_err=False: self.log(udid, s, is_err=is_err))

                if remove_tiktok_lite:
                    uninstall_app_any(udid, BIDS_TIKTOK_LITE, "TikTok Lite", row, lambda s, is_err=False: self.log(udid, s, is_err=is_err))

                if remove_tiktok_pro:
                    uninstall_app_any(udid, BIDS_TIKTOK_PRO, "TikTok Pro", row, lambda s, is_err=False: self.log(udid, s, is_err=is_err))
                return True

            if row: row.push_step("Lỗi Backup")
            return False
        finally:
            if backup_job is not None:
                try:
                    cleanup_owned_job(backup_job.job_root, missing_ok=True)
                except Exception as e:
                    self.log(udid, f"Lỗi dọn staging backup: {e}", is_err=True)
            with self.lock:
                self.active_backups.discard(udid)
            if slot_held:
                SEMAPHORE.release()
            if operation_reserved:
                self.operations.end(udid, "backup")

    # ================== WORKER RESTORE PRO ==================
    def start_restore_all(self):
        if not self._require_license():
            return
        if getattr(self, "active_restores", None):
            messagebox.showwarning("RESTORE ĐANG CHẠY", "Chờ đợt Restore hiện tại kết thúc trước khi chạy đợt mới.")
            return
        available = self._available_udids()
        if not available:
            messagebox.showwarning("CẢNH BÁO", "Không có thiết bị kết nối sẵn sàng (máy đợt trước có thể đang khởi động lại)!")
            return
        
        # Xác định kho nguồn / kho đích theo lựa chọn radio
        active = self.var_active_store.get()
        if active == "A":
            source_root = self.lbl_path_a.cget("text").strip()
            target_root = self.lbl_path_b.cget("text").strip()
            src_label = "A"
        else:
            source_root = self.lbl_path_b.cget("text").strip()
            target_root = self.lbl_path_a.cget("text").strip()
            src_label = "B"

        if not os.path.isdir(source_root):
            messagebox.showerror("LỖI", f"Kho {src_label} không tồn tại:\n{source_root}")
            return

        self._save_settings_from_ui()

        if self.var_auto_webclip_after_restore.get() and not self._custom_webclips():
            messagebox.showwarning(
                "THIẾU LINK WEB APP",
                "Đã bật 'Tạo Web App + Activate sau Restore'.\n"
                "Vui lòng nhập ít nhất một link Web App trước khi Restore.",
            )
            return

        if getattr(self, "var_auto_block_update_after_restore", None) and self.var_auto_block_update_after_restore.get():
            if not self._get_noota_profile_path():
                messagebox.showerror(
                    "THIẾU FILE CHẶN UPDATE",
                    f"Đã bật 'Chặn Update iOS + Activate sau Restore' nhưng không tìm thấy file {NOOTA_PROFILE_FILENAME} trong thư mục ứng dụng.",
                )
                return

        all_bks = list_valid_backups(source_root)
        if not all_bks:
            invalid_details = []
            try:
                for entry in sorted(os.listdir(source_root)):
                    if entry == ".tiktool_work":
                        continue
                    full_entry = os.path.join(source_root, entry)
                    if not os.path.isdir(full_entry):
                        continue
                    errs = verify_backup_layout(full_entry)
                    if errs:
                        invalid_details.append(f"• {entry}: {errs[0]}")
            except Exception:
                pass
            if invalid_details:
                preview = "\n".join(invalid_details[:5])
                more = (
                    f"\n... và {len(invalid_details) - 5} thư mục lỗi khác."
                    if len(invalid_details) > 5
                    else ""
                )
                messagebox.showerror(
                    "LỖI",
                    f"Kho {src_label} không chứa bản backup hợp lệ nào!\n\n"
                    f"Phát hiện {len(invalid_details)} thư mục backup bị lỗi:\n{preview}{more}"
                )
            else:
                messagebox.showerror("LỖI", f"Kho {src_label} không chứa bản backup hợp lệ nào!")
            return

        connected_devices = []
        for udid in available:
            row = self.rows.get(udid)
            if row is None or not row.info.get("trusted", True):
                continue
            ios_str = row.info.get("ios", "?")
            ios_t = row.info.get("ios_t") or parse_ios_ver(ios_str)
            if ios_t == (0, 0, 0):
                fresh_ios = ideviceinfo_k(udid, "ProductVersion")
                if fresh_ios:
                    ios_str = fresh_ios
                    ios_t = parse_ios_ver(fresh_ios)
                    row.info["ios"] = ios_str
                    row.info["ios_t"] = ios_t
                if ios_t == (0, 0, 0):
                    self.log(
                        udid,
                        "Chưa đọc được phiên bản iOS của thiết bị (lockdownd đang bận); tạm bỏ qua trong đợt Restore này.",
                        is_warn=True,
                    )
                    continue
            connected_devices.append({
                "udid": udid,
                "name": row.info.get("name", "iPhone"),
                "ios_str": ios_str,
                "ios_t": ios_t,
            })

        if not connected_devices:
            messagebox.showwarning("CẢNH BÁO", "Tất cả các máy kết nối đều NOT TRUST (hoặc chưa đọc được iOS)!\nVui lòng bấm 'Tin Cậy' trên điện thoại trước khi khôi phục.")
            return

        self.pending_restore_map = []
        confirm_items = []
        used_backup_paths = set()
        assigned_by_udid = {}

        # Lượt 1 (Ưu tiên 1): Ghép toàn bộ bản backup trùng UDID trước để máy đứng trước
        # không lấy mất bản backup mang UDID của máy đứng sau.
        for dev in connected_devices:
            matched_udid_bks = [
                bk for bk in all_bks
                if bk["udid"] == dev["udid"]
                and bk["path"] not in used_backup_paths
                and bk["ios_t"] <= dev["ios_t"]
            ]
            if matched_udid_bks:
                chosen = matched_udid_bks[0]
                used_backup_paths.add(chosen["path"])
                assigned_by_udid[dev["udid"]] = (chosen, "UDID Khớp (Ưu tiên 1)")

        # Lượt 2 (Ưu tiên 2): Các máy chưa có cặp mới ghép theo thứ tự kho và tương thích iOS.
        for dev in connected_devices:
            if dev["udid"] not in assigned_by_udid:
                compatible_bks = [
                    bk for bk in all_bks
                    if bk["path"] not in used_backup_paths
                    and bk["ios_t"] <= dev["ios_t"]
                ]
                if compatible_bks:
                    chosen = compatible_bks[0]
                    used_backup_paths.add(chosen["path"])
                    assigned_by_udid[dev["udid"]] = (chosen, "Tương thích iOS (Ưu tiên 2)")

        for dev in connected_devices:
            pair = assigned_by_udid.get(dev["udid"])
            if pair:
                chosen, match_type = pair
                self.pending_restore_map.append((dev["udid"], chosen["path"]))
                confirm_items.append({
                    "folder_name": chosen["folder_name"],
                    "bk_ios": chosen["ios_str"],
                    "dev_name": dev["name"],
                    "dev_ios": dev["ios_str"],
                    "udid": dev["udid"],
                    "match_type": match_type
                })

        if not self.pending_restore_map:
            messagebox.showerror("LỖI", f"Không ghép được bản backup nào tương thích cho các thiết bị đã Trust!")
            return

        self.log("SYSTEM", f"Restore chuyển kho: {src_label} ➜ {'B' if src_label == 'A' else 'A'} | {len(all_bks)} bản backup | {len(self.pending_restore_map)} máy ghép nối")
        self._show_confirm_frame(confirm_items)

    def _restore_worker(self, target_udid, backup_folder_full, target_after_restore, source_store="A",
                        auto_activate=False, set_language=False, language_preset=None,
                        operation_reserved=False, restore_batch=None, webclips=(), auto_block_update=False):
        with self.lock:
            self.active_restores.add(target_udid)
            active_count = len(self.active_restores)
        self._set_mascot_state("restore", count=active_count, progress=0)
        row = self.rows.get(target_udid)
        original_info = None
        restore_ok = False
        slot_held = False
        reboot_marked = False
        if not SEMAPHORE.acquire(timeout=1):
            if row: row.push_step("Đang chờ slot...")
            SEMAPHORE.acquire()
        slot_held = True
        try:
            if not pair_validate(target_udid, log_fn=lambda s, **_: self.log(target_udid, s)):
                if row: row.push_step("Lỗi Pair")
                self.log(target_udid, "Cần xác nhận 'Tin Cậy' trên màn hình iPhone!", is_err=True)
                return

            # Gắn UDID máy đích thẳng vào Info.plist của bản backup rồi nạp ngay tại kho.
            # Không copy staging, không hash toàn bộ file: 14 máy vào lệnh restore tức thì.
            try:
                original_info = prepare_restore_in_place(backup_folder_full, target_udid)
            except Exception as e:
                self.log(target_udid, f"Lỗi chuẩn bị bản backup: {e}", is_err=True)
                return

            base_dir = os.path.dirname(backup_folder_full)
            src_name = os.path.basename(backup_folder_full)
            cmd = ["idevicebackup2", "-u", target_udid, "-s", src_name, "restore", os.path.normpath(base_dir), "--settings", "--remove"]
            if restore_batch is not None:
                cmd.append("--no-reboot")
                self.log(target_udid, f"Bắt đầu Restore: {src_name} | hoãn reboot=True")
            else:
                self.log(target_udid, f"Bắt đầu Restore: {src_name} | reboot ngay khi xong")

            if row:
                row.push_step("Restore 0% • Đang khởi chạy")
                row.set_pct(0)

            if hasattr(self, "_last_progress_log") and isinstance(self._last_progress_log, dict):
                self._last_progress_log[target_udid] = None
            last_pct = -1
            restore_started = time.monotonic()
            last_restore_output = restore_started
            saw_file_activity = False
            last_file_update = float("-inf")

            def on_line(s, is_err=False):
                nonlocal last_pct, last_restore_output, saw_file_activity, last_file_update, reboot_marked
                if not is_err:
                    last_restore_output = time.monotonic()
                    if (
                        restore_batch is None
                        and not reboot_marked
                        and "restore successful" in str(s or "").lower()
                    ):
                        # Khóa thẻ ngay khi iPhone bắt đầu tự reboot trước khi idevicebackup2 thoát.
                        self.reboot_tracker.mark(target_udid, timeout=135.0)
                        reboot_marked = True
                    if last_pct <= 0:
                        file_pct = re.match(r"^\[[=> ]+\]\s*(\d+(?:\.\d+)?)%", s)
                        if file_pct or s.startswith(("Sending ", "Receiving ")):
                            if not saw_file_activity:
                                elapsed = last_restore_output - restore_started
                                self.log(target_udid, f"Bắt đầu thấy hoạt động truyền tệp sau {elapsed:.1f}s.")
                            if row and (not saw_file_activity or
                                        (file_pct and last_restore_output - last_file_update >= 0.5)):
                                detail = f"Tệp hiện tại {file_pct[1]}%" if file_pct else "Đang truyền tệp"
                                row.push_step(f"Restore 0% • {detail}")
                                last_file_update = last_restore_output
                            saw_file_activity = True
                            return
                if is_err or self._should_log_stream_line(target_udid, s):
                    # idevicebackup2.exe LUÔN in nhãn "Backup [...] NN%" cho cả chiều
                    # restore (quirk có sẵn của chính binary, không phải app ghi sai).
                    # Chỉ đổi nhãn hiển thị trong Nhật Ký Hệ Thống, không đụng vào
                    # _parse_any_percent (dựa vào [####...] NN%, không dựa vào chữ).
                    display_s = re.sub(r"(?i)^Backup(?=\s*\[)", "Restore", s)
                    self.log(target_udid, display_s, is_err=is_err)
                pct = self._parse_any_percent(s)
                if pct is not None and pct != last_pct and row:
                    last_pct = pct
                    row.set_pct(pct)
                    if pct > 0:
                        row.push_step(f"Restore {pct}%")
                    elif not saw_file_activity:
                        row.push_step("Restore 0% • Chờ tiến độ từ máy")

            def disconnected_restore():
                with self.lock:
                    absent_at = getattr(self, "_restore_device_absent_since", {}).get(target_udid)
                now = time.monotonic()
                if absent_at is not None and now - absent_at >= 30 and now - last_restore_output >= 30:
                    return "Dừng Restore: máy mất kết nối USB liên tục ít nhất 30s; giữ backup nguồn, giải phóng đợt chờ reboot."
                return ""

            rc, last_lines = run_stream(cmd, on_line=on_line, cancel_check=disconnected_restore)
            self.log(target_udid, f"Restore kết thúc: exit {rc} | backup {src_name}", is_err=rc != 0)
            if rc == 0:
                restore_ok = True
                self.log(target_udid, "Khôi phục dữ liệu Restore hoàn tất thành công.")
                reboot_ok = True
                if restore_batch is not None:
                    # Release USB capacity before waiting, including batches larger
                    # than MAX_CONCURRENCY. Every worker/failure must reach the gate.
                    SEMAPHORE.release()
                    slot_held = False
                    if row:
                        row.push_step("Đã nạp xong • Chờ cả đợt trước khi reboot")
                    restore_batch.complete(target_udid)
                    while not restore_batch.wait(timeout=15):
                        pending = restore_batch.pending_udids()
                        self.log(target_udid, f"Chờ {len(pending)} máy kết thúc Restore trước khi reboot: {', '.join(pending)}", is_warn=True)
                    self.reboot_tracker.mark(target_udid, timeout=135.0)
                    reboot_marked = True
                    try:
                        self.log(target_udid, "Cả đợt đã kết thúc truyền dữ liệu. Gửi lệnh reboot.")
                        reboot_rc, reboot_output = run_capture(
                            [which_tool("idevicediagnostics"), "-u", target_udid, "restart"], timeout=15
                        )
                        reboot_ok = reboot_rc == 0
                        if not reboot_ok:
                            self.log(target_udid, f"Restore đã xong nhưng lệnh reboot lỗi (exit {reboot_rc}): {reboot_output}. Cần khởi động lại iPhone thủ công.", is_err=True)
                    except Exception as exc:
                        reboot_ok = False
                        self.log(target_udid, f"Không gửi được lệnh reboot: {exc}. Cần khởi động lại iPhone thủ công.", is_err=True)
                    if not reboot_ok:
                        self.reboot_tracker.clear(target_udid)
                        restore_batch.reboot_failed(target_udid)
                else:
                    if slot_held:
                        SEMAPHORE.release()
                        slot_held = False
                    if not reboot_marked:
                        self.reboot_tracker.mark(target_udid, timeout=135.0)
                        reboot_marked = True

                try:
                    os.makedirs(target_after_restore, exist_ok=True)
                    dest = move_restored_backup(backup_folder_full, target_after_restore)
                    with self.lock:
                        self._restore_batch_moved_count = getattr(self, "_restore_batch_moved_count", 0) + 1
                        moved_number = self._restore_batch_moved_count

                    self.log(target_udid, f"Đã chuyển kho thành công: {source_store} ➔ Kho đối diện:\n{os.path.basename(dest)}")
                    
                    # Cộng bộ đếm restore thành công và tự động cập nhật lại số lượng kho
                    self._post_ui(self._count_restore_done)
                    self.log(target_udid, f"✓ Đã chuyển iPhone thứ {moved_number} qua Kho đối diện thành công!")
                    
                    if row:
                        row.set_pct(100)
                        if restore_batch is None:
                            row.push_step("Hoàn tất 100% • Đang khởi động lại...")
                        else:
                            row.push_step("Hoàn tất Restore 100%" if reboot_ok else "Đã nạp xong • Cần khởi động lại iPhone")

                    # === TỰ ĐỘNG ACTIVATE SAU RESTORE (nếu bật) ===
                    if auto_activate and reboot_ok:
                        transitioned = operation_reserved and self.operations.transition(
                            target_udid, "restore", "auto_activate"
                        )
                        if transitioned:
                            self._queue_auto_activate(
                                target_udid, set_language, language_preset, transitioned,
                                webclips, auto_block_update,
                            )
                            steps_desc = []
                            if webclips:
                                steps_desc.append(f"gửi {len(webclips)} Web App")
                            if auto_block_update:
                                steps_desc.append("gửi Chặn Update iOS")
                            if steps_desc:
                                self.log(target_udid, f"⚡ Đã đưa vào hàng chờ: {' + '.join(steps_desc)} rồi Activate sau khi máy reboot xong.")
                            else:
                                self.log(target_udid, "⚡ Đã đưa vào hàng chờ Auto Activate của cả đợt Restore.")
                        else:
                            self.log(target_udid, "Không thể đặt Auto Activate: trạng thái Restore đã thay đổi.", is_err=True)
                    elif not auto_activate and reboot_ok and App._auto_reboot_ios27_enabled(self) and App._is_ios27_device(self, target_udid):
                        with self.lock:
                            pending_rest_27 = self.__dict__.setdefault("_pending_restore_reboot_ios27", [])
                            if target_udid not in pending_rest_27:
                                pending_rest_27.append(target_udid)
                        self.log(target_udid, "⚡ Đã đưa vào hàng chờ Tự Reboot iOS 27 sau khi khởi động xong đợt Restore.")
                    # (Thông báo rút máy sẽ hiện sau khi TẤT CẢ máy trong đợt hoàn tất — xem finally bên dưới)

                except Exception as e:
                    if row:
                        row.push_step("Restore xong • Chuyển kho lỗi")
                    self.log(
                        target_udid,
                        f"Restore trên iPhone đã xong nhưng chưa chuyển được backup; "
                        f"bản nguồn vẫn ở Kho {source_store}: {e}",
                        is_err=True,
                    )

            else:
                if row: row.push_step(f"Restore lỗi (exit {rc})")
                for line in last_lines[-10:]:
                    self.log(target_udid, line, is_err=True)
        except Exception as exc:
            self.log(target_udid, f"Ngoại lệ Restore: {exc}", is_err=True)
            if row:
                row.push_step("Lỗi Restore • Xem nhật ký")
        finally:
            if slot_held:
                SEMAPHORE.release()
            if restore_batch is not None:
                restore_batch.complete(target_udid)
            if reboot_marked and not restore_ok:
                self.reboot_tracker.clear(target_udid)
            if original_info and not restore_ok:
                # Restore lỗi: trả Info.plist về đúng nguyên trạng để bản backup
                # không bị mang UDID của máy vừa nạp thất bại.
                try:
                    rollback_restore_info(backup_folder_full, original_info)
                except Exception as e:
                    self.log(target_udid, f"Lỗi hoàn tác Info.plist: {e}", is_warn=True)
            with self.lock:
                self.active_restores.discard(target_udid)
                getattr(self, "_restore_device_absent_since", {}).pop(target_udid, None)
                _all_done = len(self.active_restores) == 0  # Kiểm tra trong lock
                batch_done_count = getattr(self, "_restore_batch_moved_count", 0)
            if operation_reserved:
                self.operations.end(target_udid, "restore")
            if _all_done and auto_activate:
                queued_count = len(self.auto_activate_queue)
                self._set_mascot_state("reboot", count=queued_count)
                self._start_auto_activate_batch_if_ready()
            # === THÔNG BÁO RÚT MÁY KHI TẤT CẢ ĐỢT XONG (chỉ khi Auto Activate TẮT) ===
            if _all_done and not auto_activate:
                with self.lock:
                    pending_rest_27 = getattr(self, "_pending_restore_reboot_ios27", None)
                    ios27_reboot_targets = list(pending_rest_27) if pending_rest_27 else []
                    if pending_rest_27 is not None:
                        pending_rest_27.clear()
                if ios27_reboot_targets and App._auto_reboot_ios27_enabled(self):
                    threading.Thread(
                        target=self._run_post_restore_ios27_reboot_batch,
                        args=(ios27_reboot_targets,),
                        daemon=True,
                    ).start()
                done_count = batch_done_count
                batch_total = restore_batch.total if restore_batch is not None else getattr(self, "_restore_batch_total", done_count)
                reboot_fail_cnt = restore_batch.reboot_failure_count() if restore_batch is not None else 0
                batch_has_errors = (batch_total > 0 and done_count != batch_total) or (reboot_fail_cnt > 0)
                self._set_mascot_state(
                    "alert" if batch_has_errors else "celebrate",
                    count=done_count,
                    message=f"Đã chuyển {done_count} máy; kiểm tra các máy báo lỗi." if batch_has_errors else f"Tuyệt vời! Đã hoàn tất {done_count} máy. Cắm mẻ mới nào!",
                    hold_seconds=12,
                )
                banner = "=" * 58
                self.log("SYSTEM", banner, is_warn=True)
                if batch_has_errors:
                    if reboot_fail_cnt > 0:
                        self.log("SYSTEM", f"ĐỢT RESTORE KẾT THÚC: đã chuyển {done_count}/{batch_total} máy; {reboot_fail_cnt} máy cần reboot thủ công. Kiểm tra máy báo lỗi trước khi chạy tiếp.", is_warn=True)
                    else:
                        self.log("SYSTEM", f"ĐỢT RESTORE KẾT THÚC: đã chuyển {done_count}/{batch_total} máy; có máy nạp lỗi. Kiểm tra máy báo lỗi trước khi chạy tiếp.", is_warn=True)
                else:
                    self.log("SYSTEM", f"🔔 ĐÃ RESTORE XONG {done_count} MÁY – RÚT TẤT CẢ RA & CẮM ĐỢT MỚI!", is_warn=True)
                    self.log("SYSTEM", "   Các lệnh Restore đã hoàn tất; thiết bị đã được yêu cầu reboot.", is_warn=True)
                self.log("SYSTEM", banner, is_warn=True)
                def _beep_all_done():
                    # 1. Nhấp nháy icon TikTool trên thanh taskbar (màu cam) để dù tắt tiếng vẫn biết
                    try:
                        import ctypes
                        hwnd = ctypes.windll.user32.GetParent(self.winfo_id()) or self.winfo_id()
                        ctypes.windll.user32.FlashWindow(hwnd, True)
                    except Exception:
                        pass
                    # 2. Phát file âm thanh tích hợp sẵn trong app (notify.wav)
                    try:
                        import winsound, os
                        app_dir = os.path.dirname(os.path.abspath(__file__))
                        sound_file = os.path.join(app_dir, "notify.wav")
                        if not os.path.exists(sound_file):
                            sound_file = r"C:\Windows\Media\Windows Notify.wav"
                        if os.path.exists(sound_file):
                            winsound.PlaySound(sound_file, winsound.SND_FILENAME)
                            import time; time.sleep(0.5)
                            winsound.PlaySound(sound_file, winsound.SND_FILENAME)
                        else:
                            winsound.PlaySound("SystemAsterisk", winsound.SND_ALIAS)
                    except Exception:
                        pass
                threading.Thread(target=_beep_all_done, daemon=True).start()

    def _update_card_progress(self, udid, pct=None, step=None, task=None):
        """Cập nhật tiến độ và trạng thái card thiết bị an toàn, tự tìm card mới nhất nếu thiết bị vừa cắm lại"""
        try:
            row = self.rows.get(udid)
            if row:
                if pct is not None:
                    row.set_pct(pct)
                if step is not None:
                    row.push_step(step)
                if task is not None:
                    row.set_task(task)
        except Exception:
            pass

    def _update_card_step(self, udid, text):
        """Cập nhật trạng thái card thiết bị an toàn, tự động tìm card mới nhất nếu thiết bị vừa cắm lại"""
        try:
            row = self.rows.get(udid)
            if row:
                row.push_step(text)
        except Exception:
            pass

    def _queue_auto_activate(self, udid, set_language, language_preset, operation_reserved,
                             webclips=(), auto_block_update=False):
        """Giữ máy đã restore trong hàng chờ cho Auto Activate theo cả đợt."""
        with self.lock:
            if any(job[0] == udid for job in self.auto_activate_queue):
                return False
            self.auto_activate_queue.append(
                (udid, set_language, language_preset, operation_reserved, webclips, auto_block_update)
            )
            return True

    def _start_auto_activate_batch_if_ready(self):
        """Chỉ khởi chạy Auto sau khi không còn Restore nào trong đợt."""
        with self.lock:
            if self.active_restores or self.auto_activate_batch_active or not self.auto_activate_queue:
                return False
            jobs = list(self.auto_activate_queue)
            self.auto_activate_queue.clear()
            self.auto_activate_batch_active = True

        threading.Thread(
            target=self._run_auto_activate_batch,
            args=(jobs,),
            daemon=True,
        ).start()
        return True

    def _run_auto_activate_batch(self, jobs):
        """Khởi chạy đúng Batch Activate cho từng máy sau khi USB ổn định."""
        pending = {job[0]: job for job in jobs}
        stable_samples = {udid: 0 for udid in pending}
        launched = set()
        try:
            total = len(pending)
            self._set_mascot_state(
                "reboot",
                count=total,
                message=f"{total} máy đang khởi động lại. Đừng rút cáp nha sếp!",
            )
            self.log("SYSTEM", f"⚡ Auto Activate theo đợt: {total} máy. Chờ {AUTO_ACTIVATE_SETTLE_SECONDS}s để iPhone reboot hoàn toàn...")
            _t_batch = time.monotonic()
            time.sleep(AUTO_ACTIVATE_SETTLE_SECONDS)

            for _ in range(AUTO_ACTIVATE_READY_CHECKS):
                connected = set(get_connected_udids(timeout=8))
                for udid, job in tuple(pending.items()):
                    if udid in connected:
                        stable_samples[udid] += 1
                    else:
                        stable_samples[udid] = 0

                    if stable_samples[udid] < AUTO_ACTIVATE_STABLE_SAMPLES:
                        continue

                    launched.add(udid)
                    pending.pop(udid)
                    self.log(udid, f"USB đã ổn định. Bắt đầu Auto Activate bằng pipeline Batch Activate. ⏱ Chờ reboot + ổn định: {time.monotonic() - _t_batch:.0f}s")
                    threading.Thread(
                        target=self._auto_activate_launch,
                        args=job,
                        daemon=True,
                    ).start()

                if not pending:
                    break
                time.sleep(AUTO_ACTIVATE_READY_INTERVAL_SECONDS)

            for udid, job in pending.items():
                operation_reserved = job[3]
                self.log(udid, "Không thấy lại thiết bị USB đủ ổn định sau Restore. Bỏ qua Auto Activate cho máy này.", is_err=True)
                if operation_reserved:
                    self.operations.end(udid, "auto_activate")

            if pending:
                self.log("SYSTEM", f"⚠️ Không thấy lại {len(pending)} máy; {len(launched)} máy còn lại đã chạy Auto Activate.", is_warn=True)
        finally:
            with self.lock:
                self.auto_activate_batch_active = False
            self._start_auto_activate_batch_if_ready()

    def _auto_activate_launch(self, udid, set_language, language_preset, operation_reserved,
                              webclips=(), auto_block_update=False):
        """Chờ lockdownd và xác thực lại pairing trước khi chạy pipeline Batch Activate.

        Sau Restore + reboot, pairing record cũ có thể bị ghi đè và lockdownd chưa
        sẵn sàng dù thiết bị đã hiện trên USB. Bỏ hai bước này là nguyên nhân
        Auto Activate thất bại trên máy tính chưa từng pair với dàn iPhone đó.
        """
        self._update_card_step(udid, "Chờ lockdownd...")
        lockdown_ready = False
        deadline = time.time() + AUTO_ACTIVATE_LOCKDOWN_TIMEOUT
        while time.time() < deadline:
            if ideviceinfo_k(udid, "DeviceName"):
                lockdown_ready = True
                break
            time.sleep(2)

        if lockdown_ready:
            self._update_card_step(udid, "Xác thực pairing...")
            if not pair_validate(udid, log_fn=lambda s, **_: self.log(udid, s)):
                self.log(udid, "⚠️ Xác thực pairing thất bại, vẫn thử Activate.", is_warn=True)
        else:
            self.log(udid, f"⚠️ lockdownd chưa phản hồi sau {AUTO_ACTIVATE_LOCKDOWN_TIMEOUT}s (thiết bị chưa Activate thường chưa trả lời). Tiếp tục Activate.", is_warn=True)

        current_op = "auto_activate"
        pre_activated = False

        # Khi có gửi profile (Web App / Chặn Update), chạy Giai đoạn 1 (ideviceactivation)
        # trước để gối đầu ~6-8s với thời gian iOS khởi tạo dịch vụ MCInstall/profiled.
        if webclips or auto_block_update:
            stage1_runner = getattr(self, "_run_activate_stage1", None)
            idevact = which_tool("ideviceactivation") if stage1_runner is not None else None
            if stage1_runner is not None and idevact:
                ACTIVATE_SEMAPHORE.acquire()
                try:
                    pre_activated = bool(stage1_runner(udid, idevact, task="Batch Activate"))
                finally:
                    ACTIVATE_SEMAPHORE.release()
                if not pre_activated:
                    self.log(
                        udid,
                        "⚠️ Giai đoạn 1 trước khi gửi profile chưa hoàn tất; sẽ tiếp tục gửi profile rồi chạy lại đầy đủ Batch Activate.",
                        is_warn=True,
                    )

        if webclips:
            if operation_reserved and not self.operations.transition(
                udid, current_op, "webclip"
            ):
                self.log(
                    udid,
                    "Không thể gửi Web App sau Restore: trạng thái thiết bị đã thay đổi.",
                    is_err=True,
                )
                return False
            current_op = "webclip"

            self._update_card_step(udid, "Gửi Web App...")
            if self._push_webclip_profile(udid, webclips):
                self.log(udid, f"✓ Đã gửi {len(webclips)} Web App trước khi Activate.")
            else:
                self.log(udid, "⚠️ Gửi Web App sau Restore thất bại; vẫn tiếp tục các bước sau. Có thể gửi lại thủ công.", is_err=True)

        if auto_block_update:
            if operation_reserved and not self.operations.transition(
                udid, current_op, "block_update"
            ):
                self.log(
                    udid,
                    "Không thể gửi Chặn Update sau Restore: trạng thái thiết bị đã thay đổi.",
                    is_err=True,
                )
                return False
            current_op = "block_update"

            self._update_card_step(udid, "Gửi Chặn Update iOS...")
            get_noota = getattr(self, "_get_noota_profile_path", lambda: App._get_noota_profile_path(self))
            noota_path = get_noota()
            if not noota_path:
                self.log(udid, f"⚠️ Không tìm thấy {NOOTA_PROFILE_FILENAME}; bỏ qua Chặn Update và tiếp tục Activate.", is_err=True)
            elif self._block_update_single(udid, noota_path, _fixed_ios_exe()):
                self.log(udid, "✓ Đã gửi profile Chặn Update iOS trước khi Activate.")
            else:
                self.log(udid, "⚠️ Gửi profile Chặn Update sau Restore thất bại; vẫn tiếp tục Activate. Có thể gửi lại thủ công sau.", is_err=True)

        if operation_reserved and not self.operations.transition(
            udid, current_op, "activate"
        ):
            self.log(
                udid,
                "Không thể bắt đầu Auto Activate: trạng thái thiết bị đã thay đổi.",
                is_err=True,
            )
            return False

        if pre_activated:
            return self._batch_activate_worker(
                udid, set_language, language_preset, operation_reserved, "activate", stage1_done=True
            )
        return self._batch_activate_worker(
            udid, set_language, language_preset, operation_reserved, "activate"
        )

    def _on_app_close(self):
        """Xử lý sự kiện khi người dùng bấm dấu X tắt app.
        Cảnh báo nguy hiểm nếu đang Restore / Backup / Activate dở dang.
        """
        operations = self.operations.snapshot()
        n_rest = sum(kind == "restore" for kind in operations.values())
        n_bk = sum(kind == "backup" for kind in operations.values())
        n_act = sum(kind in ("activate", "auto_activate", "language", "webclip") for kind in operations.values())
        n_erase = sum(kind == "erase" for kind in operations.values())
        n_ipa = sum(kind == "install_ipa" for kind in operations.values())
        n_dev = sum(kind == "devmode" for kind in operations.values())
        n_other = sum(
            kind in ("block_update", "unblock_update", "clear_crashlog", "clean_heavy", "reboot", "shutdown")
            for kind in operations.values()
        )

        if any((n_rest, n_bk, n_act, n_erase, n_ipa, n_dev, n_other)):
            details = []
            if n_erase > 0:
                details.append(f"• {n_erase} máy iPhone đang XOÁ DỮ LIỆU (ERASE D.2)")
            if n_rest > 0:
                details.append(f"• {n_rest} máy iPhone đang RESTORE dữ liệu")
            if n_bk > 0:
                details.append(f"• {n_bk} máy iPhone đang SAO LƯU (BACKUP)")
            if n_ipa > 0:
                details.append(f"• {n_ipa} máy iPhone đang CÀI ĐẶT IPA")
            if n_dev > 0:
                details.append(f"• {n_dev} máy iPhone đang BẬT DEVELOPER MODE")
            if n_act > 0:
                details.append(f"• {n_act} máy iPhone đang KÍCH HOẠT / WEB APP / ĐỔI NGÔN NGỮ")
            if n_other > 0:
                details.append(f"• {n_other} máy iPhone đang chạy tác vụ hệ thống (Update/CrashLog/Nguồn)")

            detail_str = "\n".join(details)
            msg = (
                f"⚠️ CẢNH BÁO: HỆ THỐNG ĐANG CÓ TIẾN TRÌNH HOẠT ĐỘNG!\n\n"
                f"{detail_str}\n\n"
                f"❌ NẾU BẠN TẮT APP NGAY LÚC NÀY:\n"
                f"• Thiết bị đang Restore / Xoá dữ liệu sẽ bị ngắt giữa chừng ➔ RẤT DỄ TREO TÁO / LỖI HĐH!\n"
                f"• Bản Backup đang tạo hoặc IPA đang cài sẽ bị gián đoạn!\n"
                f"• Thiết bị đang kích hoạt / bật DevMode sẽ chưa hoàn tất các bước cấu hình.\n\n"
                f"👉 BẠN CÓ THỰC SỰ MUỐN DỪNG VÀ ÉP TẮT APP NGAY BÂY GIỜ KHÔNG?"
            )
            ans = messagebox.askyesno(
                "CẢNH BÁO TIẾN TRÌNH ĐANG CHẠY",
                msg,
                icon="warning",
                default="no"
            )
            if not ans:
                return  # Người dùng chọn Không: Hủy đóng app, tiếp tục làm việc bình thường

        # Dừng toàn bộ subprocess đã đăng ký trước khi thoát để không để lại tiến trình mồ côi.
        self.process_runner.terminate_all()

        try:
            self._save_settings_from_ui()
        except Exception:
            pass

        try:
            self.destroy()
        except Exception:
            pass
        os._exit(0)

if __name__ == "__main__":
    app = App()
    app.mainloop()
