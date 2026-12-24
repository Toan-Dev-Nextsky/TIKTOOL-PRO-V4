"""Safety-critical, Tkinter-independent primitives for TIKTOOL PRO V4."""

from __future__ import annotations

import hashlib
import base64
import codecs
import hmac
import io
import json
import os
import platform
import plistlib
import re
import shutil
import sqlite3
import struct
import subprocess
import tempfile
import threading
import time
import uuid
import zlib
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path


REQUIRED_BACKUP_FILES = (
    "Manifest.db",
    "Info.plist",
    "Manifest.plist",
    "Status.plist",
)
WORK_DIR_NAME = ".tiktool_work"
OWNED_JOB_PREFIXES = ("restore-", "backup-", "transfer-")
LICENSE_SECRET = base64.b64decode("J1+EGe8rOjhrROIE5Dygj2nnHTKH/9Bval0PMWI2w5E=")
LICENSE_PREFIX = "IPTP-"
ANSI_ESCAPE_RE = re.compile(r"\x1b(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")
APP_VERSION = "4.9.8"
LIBIMOBILE_VERSION = "1.4.0"


class IntegrityError(RuntimeError):
    """Raised when a backup changes during a supposedly immutable operation."""


@dataclass(frozen=True)
class CommandResult:
    returncode: int
    output: str
    lines: tuple[str, ...]
    timed_out: bool = False
    error: str = ""

    @property
    def ok(self) -> bool:
        return self.returncode == 0 and not self.timed_out and not self.error


def _no_window_kwargs() -> dict:
    if os.name != "nt":
        return {}
    startupinfo = subprocess.STARTUPINFO()
    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    return {"startupinfo": startupinfo, "creationflags": 0x08000000}


class ProcessRunner:
    """Run and track external tools with bounded lifetimes."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._active: dict[int, tuple[subprocess.Popen, tuple[str, ...]]] = {}

    def _register(self, process: subprocess.Popen, command) -> None:
        with self._lock:
            self._active[process.pid] = (process, tuple(str(part) for part in command))

    def _unregister(self, process: subprocess.Popen) -> None:
        with self._lock:
            self._active.pop(process.pid, None)

    def active_snapshot(self) -> dict[int, tuple[str, ...]]:
        with self._lock:
            return {pid: command for pid, (_, command) in self._active.items()}

    @staticmethod
    def _stop_process(process: subprocess.Popen) -> None:
        if process.poll() is not None:
            return
        try:
            process.terminate()
            process.wait(timeout=2)
        except (OSError, subprocess.TimeoutExpired):
            try:
                process.kill()
                process.wait(timeout=2)
            except (OSError, subprocess.TimeoutExpired):
                pass

    def _start(self, command) -> subprocess.Popen:
        process = subprocess.Popen(
            list(command),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            bufsize=0,
            **_no_window_kwargs(),
        )
        self._register(process, command)
        return process

    def run_capture(self, command, timeout: float) -> CommandResult:
        try:
            process = self._start(command)
        except (OSError, ValueError) as exc:
            return CommandResult(127, "", (), error=str(exc))
        try:
            try:
                output_bytes, _ = process.communicate(timeout=timeout)
                timed_out = False
            except subprocess.TimeoutExpired:
                timed_out = True
                self._stop_process(process)
                try:
                    output_bytes, _ = process.communicate(timeout=3)
                except subprocess.TimeoutExpired:
                    output_bytes = b""
                    self._stop_process(process)
            output = (output_bytes or b"").decode("utf-8", errors="replace").strip()
            lines = tuple(line.strip() for line in output.splitlines() if line.strip())
            return CommandResult(
                process.returncode if process.returncode is not None else -1,
                output,
                lines,
                timed_out=timed_out,
                error="Command timed out" if timed_out else "",
            )
        finally:
            if process.stdout is not None:
                process.stdout.close()
            self._unregister(process)

    def run_stream(self, command, on_line=None, timeout: float = 3600, cancel_check=None) -> CommandResult:
        try:
            process = self._start(command)
        except (OSError, ValueError) as exc:
            return CommandResult(127, "", (), error=str(exc))

        lines: list[str] = []
        read_errors: list[str] = []

        def emit(line: str) -> None:
            clean = ANSI_ESCAPE_RE.sub("", line).strip()
            if not clean:
                return
            lines.append(clean)
            if on_line:
                lowered = clean.lower()
                is_error = any(
                    marker in lowered
                    for marker in ("error", "failed", "mberrordomain", "timed out")
                )
                try:
                    on_line(clean, is_err=is_error)
                except Exception as exc:
                    read_errors.append(str(exc))

        def reader() -> None:
            decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
            pending = ""
            try:
                while True:
                    chunk = process.stdout.read(4096)
                    if not chunk:
                        break
                    pending += decoder.decode(chunk)
                    while True:
                        positions = [pos for pos in (pending.find("\n"), pending.find("\r")) if pos >= 0]
                        if not positions:
                            break
                        position = min(positions)
                        emit(pending[:position])
                        pending = pending[position + 1 :]
                pending += decoder.decode(b"", final=True)
                emit(pending)
            except Exception as exc:
                read_errors.append(str(exc))

        reader_thread = threading.Thread(target=reader, daemon=True)
        reader_thread.start()
        timed_out = False
        cancel_reason = ""
        try:
            try:
                deadline = time.monotonic() + timeout
                while True:
                    if process.poll() is not None:
                        break
                    if cancel_check:
                        cancel_reason = cancel_check() or ""
                        if cancel_reason:
                            self._stop_process(process)
                            break
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise subprocess.TimeoutExpired(command, timeout)
                    try:
                        process.wait(timeout=min(0.5, remaining))
                        break
                    except subprocess.TimeoutExpired:
                        continue
            except subprocess.TimeoutExpired:
                timed_out = True
                self._stop_process(process)
            reader_thread.join(timeout=3)
            if reader_thread.is_alive():
                read_errors.append("Output reader did not stop")
            return CommandResult(
                -1 if cancel_reason else (process.returncode if process.returncode is not None else -1),
                "\n".join(lines),
                tuple(lines),
                timed_out=timed_out,
                error=cancel_reason or "; ".join(read_errors) or ("Command timed out" if timed_out else ""),
            )
        finally:
            if process.stdout is not None:
                process.stdout.close()
            self._unregister(process)

    def terminate_all(self) -> None:
        with self._lock:
            processes = [process for process, _ in self._active.values()]
        for process in processes:
            self._stop_process(process)


class OperationRegistry:
    """Own at most one mutating operation per device UDID."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._operations: dict[str, str] = {}

    def begin(self, udid: str, kind: str) -> bool:
        with self._lock:
            if udid in self._operations:
                return False
            self._operations[udid] = kind
            return True

    def transition(self, udid: str, expected: str, new_kind: str) -> bool:
        with self._lock:
            if self._operations.get(udid) != expected:
                return False
            self._operations[udid] = new_kind
            return True

    def end(self, udid: str, kind: str) -> None:
        with self._lock:
            if self._operations.get(udid) == kind:
                del self._operations[udid]

    def snapshot(self) -> dict[str, str]:
        with self._lock:
            return dict(self._operations)


class RestoreBatchGate:
    """Do not reboot a restored device while any batch member is transferring.

    Workers must release their transfer semaphore before waiting. Completion is
    idempotent so early failures and thread-start failures also release the gate.
    """

    def __init__(self, udids):
        self._pending = set(udids)
        self.total = len(self._pending)
        self._lock = threading.Lock()
        self._ready = threading.Event()
        self._reboot_failures = set()
        if not self._pending:
            self._ready.set()

    def complete(self, udid):
        with self._lock:
            self._pending.discard(udid)
            if not self._pending:
                self._ready.set()

    def wait(self, timeout=None):
        return self._ready.wait(timeout)

    def pending_udids(self):
        with self._lock:
            return tuple(sorted(self._pending))

    def reboot_failed(self, udid):
        with self._lock:
            self._reboot_failures.add(udid)

    def reboot_failure_count(self):
        with self._lock:
            return len(self._reboot_failures)


class RebootTracker:
    """Keep temporary reboot state independent from USB presence polling.

    A device is marked while it is still plugged in, because the reboot is only
    requested at that point and the actual USB disconnect happens seconds later.
    Polling must therefore not treat "still present and trusted" as a completed
    reboot cycle, otherwise the mark is dropped before the device ever leaves.
    ``note_absent()`` records the observed disconnect and ``saw_absence()`` lets
    the caller clear the mark only after a real disconnect/reconnect round trip.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._deadlines: dict[str, float] = {}
        self._absent: set[str] = set()

    def mark(self, udid: str, timeout: float, now: float | None = None) -> None:
        import time

        current = time.time() if now is None else now
        with self._lock:
            self._deadlines[udid] = current + max(0, timeout)
            self._absent.discard(udid)

    def is_waiting(self, udid: str, now: float | None = None) -> bool:
        import time

        current = time.time() if now is None else now
        with self._lock:
            deadline = self._deadlines.get(udid)
            if deadline is None:
                return False
            if deadline < current:
                del self._deadlines[udid]
                self._absent.discard(udid)
                return False
            return True

    def note_absent(self, udid: str) -> None:
        """Record that polling really observed the device leaving the USB bus."""
        with self._lock:
            if udid in self._deadlines:
                self._absent.add(udid)

    def saw_absence(self, udid: str) -> bool:
        """True once the marked device has actually disappeared at least once."""
        with self._lock:
            return udid in self._absent

    def clear(self, udid: str) -> None:
        with self._lock:
            self._deadlines.pop(udid, None)
            self._absent.discard(udid)


def hour_window(now: datetime) -> tuple[str, str]:
    """Return the fixed clock-hour key and its user-facing time range."""
    hour = now.strftime("%H")
    return hour, f"{hour}:00–{hour}:59"


def restore_performance_rating(count: int) -> str:
    """Classify hourly restores, with passing starting at 130 and excellence at 210."""
    value = max(0, int(count))
    if value >= 210:
        return "Xuất sắc"
    if value >= 190:
        return "Rất tốt"
    if value >= 170:
        return "Tốt"
    if value >= 150:
        return "Khá"
    if value >= 130:
        return "Đạt"
    return "Chưa đạt"


def restore_star_rating(count: int) -> str:
    """Return a friendly one-to-five-star hourly production rating."""
    value = max(0, int(count))
    if value >= 190:
        stars = 5
    elif value >= 170:
        stars = 4
    elif value >= 150:
        stars = 3
    elif value >= 130:
        stars = 2
    else:
        stars = 1
    return "★" * stars + "☆" * (5 - stars)


def format_hourly_restore_history(counts: dict[str, int]) -> str:
    """Format saved hourly production as a compact, chronological summary."""
    rows = []
    for hour in sorted(counts, key=lambda value: int(value)):
        count = max(0, int(counts[hour]))
        rows.append(
            f"{int(hour):02d}:00–{int(hour):02d}:59  •  {count} máy  •  "
            f"{restore_performance_rating(count).upper()}"
        )
    return "\n".join(rows)


@dataclass
class HourlyRestoreStats:
    """Track successful restores in fixed clock-hour buckets for one day."""

    date: str
    counts: dict[str, int]

    def __post_init__(self) -> None:
        cleaned = {}
        if isinstance(self.counts, dict):
            for key, value in self.counts.items():
                hour = str(key).zfill(2)
                if hour not in {f"{item:02d}" for item in range(24)}:
                    continue
                try:
                    cleaned[hour] = max(0, int(value))
                except (TypeError, ValueError):
                    continue
        self.counts = cleaned

    def _ensure_day(self, now: datetime) -> None:
        today = now.strftime("%Y-%m-%d")
        if self.date != today:
            self.date = today
            self.counts.clear()

    def record(self, now: datetime) -> int:
        self._ensure_day(now)
        hour, _ = hour_window(now)
        self.counts[hour] = self.counts.get(hour, 0) + 1
        return self.counts[hour]

    def current_count(self, now: datetime) -> int:
        self._ensure_day(now)
        hour, _ = hour_window(now)
        return self.counts.get(hour, 0)

    def reset(self, now: datetime) -> None:
        self.date = now.strftime("%Y-%m-%d")
        self.counts.clear()

    def snapshot(self) -> dict[str, int]:
        return dict(self.counts)


@dataclass(frozen=True)
class BackupJob:
    job_root: str
    output_path: str


def create_backup_job(target_root: str, udid: str) -> BackupJob:
    target = _resolved_dir(target_root)
    work_root = _work_root(target)
    job_root = tempfile.mkdtemp(prefix="backup-", dir=work_root)
    return BackupJob(job_root=job_root, output_path=os.path.join(job_root, udid))


def load_concurrency(path: str, default: int = 20) -> int:
    try:
        with open(path, "r", encoding="utf-8") as stream:
            value = int(json.load(stream).get("threads", default))
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        value = default
    return max(1, min(32, value))


def normalize_url(url: str) -> str:
    raw = (url or "").strip()
    if not raw:
        return ""
    if re.match(r"^(?:https?|itms-apps)://", raw, flags=re.I):
        return raw
    return "https://" + raw


def redact_log(message: str) -> str:
    """Remove activation keys before a message is persisted to disk."""
    return re.sub(
        r"IPTP-[A-Za-z0-9_-]+",
        "[REDACTED-LICENSE]",
        str(message),
        flags=re.I,
    )


def repair_ipas_path(settings: dict, base_dir: str) -> bool:
    configured = str(settings.get("ipasDir") or "").strip()
    if configured and os.path.isdir(configured):
        return False
    bundled = os.path.join(os.path.abspath(base_dir), "ipas")
    os.makedirs(bundled, exist_ok=True)
    changed = os.path.normcase(os.path.abspath(configured or ".")) != os.path.normcase(bundled)
    settings["ipasDir"] = bundled
    return changed


def _read_windows_machine_guid() -> str:
    if os.name != "nt":
        return ""
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SOFTWARE\Microsoft\Cryptography",
        ) as key:
            value, _ = winreg.QueryValueEx(key, "MachineGuid")
        return str(value)
    except (OSError, ImportError):
        return ""


def machine_fingerprint() -> str:
    parts = []
    machine_guid = _read_windows_machine_guid()
    if machine_guid:
        parts.append(machine_guid)
    parts.append(platform.node() or "")
    parts.append(platform.system() + "-" + platform.release())
    if not any(parts):
        parts.append(str(uuid.getnode()))
    return "|".join(parts)


def make_license_key(fingerprint: str) -> str:
    signature = hmac.new(
        LICENSE_SECRET,
        str(fingerprint).encode("utf-8"),
        digestmod="sha256",
    ).digest()
    token = base64.urlsafe_b64encode(signature).decode("utf-8")[:24]
    return LICENSE_PREFIX + token


def validate_license_key(key: str, fingerprint: str) -> bool:
    return hmac.compare_digest((key or "").strip(), make_license_key(fingerprint))


def check_license_file(path: str, fingerprint: str | None = None) -> bool:
    try:
        with open(path, "r", encoding="utf-8") as stream:
            key = str(json.load(stream).get("key") or "").strip()
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        return False
    return validate_license_key(key, fingerprint or machine_fingerprint())


def _resolved_dir(path: str) -> str:
    resolved = os.path.realpath(os.path.abspath(path))
    if not os.path.isdir(resolved):
        raise ValueError(f"Directory does not exist: {path}")
    return resolved


def _work_root(store_root: str) -> str:
    store = _resolved_dir(store_root)
    work = os.path.join(store, WORK_DIR_NAME)
    os.makedirs(work, exist_ok=True)
    return os.path.realpath(work)


def _is_owned_job_root(path: str) -> bool:
    resolved = os.path.realpath(os.path.abspath(path))
    parent = os.path.dirname(resolved)
    return (
        os.path.basename(parent) == WORK_DIR_NAME
        and os.path.basename(resolved).startswith(OWNED_JOB_PREFIXES)
    )


def _is_inside(path: str, parent: str) -> bool:
    resolved_path = os.path.realpath(os.path.abspath(path))
    resolved_parent = os.path.realpath(os.path.abspath(parent))
    try:
        return os.path.commonpath((resolved_path, resolved_parent)) == resolved_parent
    except ValueError:
        return False


def validate_and_load_backup_info(path: str) -> tuple[bool, list[str], bytes, dict | None]:
    """Validate an iOS backup and return its raw + parsed Info.plist in a single pass."""
    backup = os.path.realpath(os.path.abspath(path))
    if not os.path.isdir(backup):
        return False, [f"Backup directory does not exist: {path}"], b"", None

    errors = [
        f"Missing {name}"
        for name in REQUIRED_BACKUP_FILES
        if not os.path.isfile(os.path.join(backup, name))
    ]
    if errors:
        return False, errors, b"", None

    try:
        with open(os.path.join(backup, "Status.plist"), "rb") as stream:
            status = plistlib.load(stream)
    except (OSError, plistlib.InvalidFileException, ValueError, TypeError) as exc:
        return False, [f"Invalid Status.plist: {exc}"], b"", None

    if not isinstance(status, dict) or str(status.get("SnapshotState", "")).strip().lower() != "finished":
        return False, ["Status.plist snapshot is not finished"], b"", None

    info_path = os.path.join(backup, "Info.plist")
    try:
        with open(info_path, "rb") as stream:
            raw_info = stream.read()
        if not raw_info or not raw_info.strip(b"\x00"):
            return False, ["Invalid Info.plist: file is empty or zero-filled"], b"", None
        info = plistlib.loads(raw_info)
        if not isinstance(info, dict):
            return False, ["Invalid Info.plist: root object is not a dictionary"], b"", None
    except (OSError, plistlib.InvalidFileException, ValueError, TypeError) as exc:
        return False, [f"Invalid Info.plist: {exc}"], b"", None
    return True, [], raw_info, info


def validate_backup(path: str) -> tuple[bool, list[str]]:
    """Validate an iOS backup without creating or modifying any file."""
    ok, errors, _, _ = validate_and_load_backup_info(path)
    return ok, errors


def backup_fingerprint(path: str) -> str:
    """Hash the complete relative tree and every file byte deterministically."""
    backup = _resolved_dir(path)
    digest = hashlib.sha256()
    digest.update(b"TIKTOOL-BACKUP-FINGERPRINT-V1\0")

    for root, dir_names, file_names in os.walk(backup):
        dir_names.sort()
        file_names.sort()
        relative_root = os.path.relpath(root, backup)
        relative_root = "" if relative_root == "." else relative_root.replace(os.sep, "/")
        for directory in dir_names:
            relative = "/".join(part for part in (relative_root, directory) if part)
            digest.update(b"D\0" + relative.encode("utf-8", errors="surrogatepass") + b"\0")
        for filename in file_names:
            full_path = os.path.join(root, filename)
            if os.path.islink(full_path):
                raise IntegrityError(f"Symbolic links are not allowed in backups: {full_path}")
            relative = "/".join(part for part in (relative_root, filename) if part)
            size = os.path.getsize(full_path)
            digest.update(b"F\0" + relative.encode("utf-8", errors="surrogatepass") + b"\0")
            digest.update(str(size).encode("ascii") + b"\0")
            with open(full_path, "rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
    return digest.hexdigest()


def _write_info_bytes(info_path: str, payload: bytes) -> None:
    descriptor, temporary = tempfile.mkstemp(
        prefix="Info.plist.", suffix=".tmp", dir=os.path.dirname(info_path)
    )
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.replace(temporary, info_path)
        except PermissionError as exc:
            raise PermissionError(
                f"Không thể thay thế {info_path}. Tài khoản Windows hiện tại cần quyền "
                "Modify trên kho backup (bao gồm quyền xóa tệp). Kiểm tra quyền NTFS "
                "sau khi cài lại Windows."
            ) from exc
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def prepare_restore_in_place(source_backup: str, target_udid: str) -> bytes:
    """Validate the backup and stamp the target UDID straight into its Info.plist.

    Returns the original Info.plist bytes so a failed restore can roll it back.
    No copy and no byte hashing is performed, so preparation is instant even
    with a dozen iPhones starting at once.
    """
    source = _resolved_dir(source_backup)
    valid, errors, original, info = validate_and_load_backup_info(source)
    if not valid or info is None:
        raise ValueError("Invalid backup: " + "; ".join(errors))

    info_path = os.path.join(source, "Info.plist")
    if info.get("UniqueDeviceID") != target_udid:
        info["UniqueDeviceID"] = target_udid
        buffer = io.BytesIO()
        plistlib.dump(info, buffer)
        _write_info_bytes(info_path, buffer.getvalue())
    return original


def rollback_restore_info(source_backup: str, original_info: bytes) -> None:
    """Put the untouched Info.plist back after a failed restore."""
    if not original_info:
        return
    info_path = os.path.join(source_backup, "Info.plist")
    if not os.path.isfile(info_path):
        return
    with open(info_path, "rb") as stream:
        if stream.read() == original_info:
            return
    _write_info_bytes(info_path, original_info)


def cleanup_owned_job(job_root: str, missing_ok: bool = False) -> None:
    """Remove only a direct, recognized child of a `.tiktool_work` directory.
    After the job folder is deleted, the parent `.tiktool_work` dir is also
    removed when it becomes empty so it never lingers in the store.
    """
    resolved = os.path.realpath(os.path.abspath(job_root))
    if not _is_owned_job_root(resolved):
        raise ValueError(f"Refusing to delete a non-owned path: {job_root}")
    if not os.path.exists(resolved):
        if missing_ok:
            return
        raise FileNotFoundError(resolved)
    shutil.rmtree(resolved)

    # Clean up the parent .tiktool_work dir if it is now empty
    work_dir = os.path.dirname(resolved)
    try:
        if os.path.basename(work_dir) == WORK_DIR_NAME and os.path.isdir(work_dir):
            if not os.listdir(work_dir):  # empty → safe to remove
                os.rmdir(work_dir)
    except Exception:
        pass  # Non-critical: leave it if something prevents removal


def _validate_distinct_stores(source: str, destination_root: str) -> tuple[str, str]:
    source_parent = os.path.realpath(os.path.dirname(source))
    destination = _resolved_dir(destination_root)
    try:
        common = os.path.commonpath((source_parent, destination))
    except ValueError:
        return source_parent, destination
    if source_parent == destination or common in (source_parent, destination):
        raise ValueError("Source and destination stores must be different and non-nested")
    return source_parent, destination


def _unique_destination(destination_root: str, name: str) -> str:
    candidate = os.path.join(destination_root, name)
    if not os.path.exists(candidate):
        return candidate
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    for index in range(1, 10000):
        suffix = f"_{stamp}" if index == 1 else f"_{stamp}_{index}"
        candidate = os.path.join(destination_root, name + suffix)
        if not os.path.exists(candidate):
            return candidate
    raise FileExistsError(f"Could not reserve a unique destination for {name}")


def _same_volume(first: str, second: str) -> bool:
    first_drive = os.path.splitdrive(os.path.abspath(first))[0].lower()
    second_drive = os.path.splitdrive(os.path.abspath(second))[0].lower()
    return first_drive == second_drive


def move_restored_backup(source: str, destination_root: str) -> str:
    """Move a restored backup without overwriting an existing destination.

    On the same volume a directory rename is fast and atomic. A name taken by
    another worker is retried with a fresh suffix. Cross-volume moves use the
    verified copy path so the source remains available on copy failure.
    """
    source_path = _resolved_dir(source)
    _, destination_store = _validate_distinct_stores(source_path, destination_root)
    if not _same_volume(source_path, destination_store):
        return transfer_backup_immutable(source_path, destination_store)

    permission_failures = 0
    for _ in range(10000):
        destination = _unique_destination(destination_store, os.path.basename(source_path))
        try:
            os.rename(source_path, destination)
            return destination
        except FileExistsError:
            continue
        except PermissionError:
            # Windows can retain a short-lived handle after idevicebackup2 exits.
            # Keep the source untouched and retry a bounded number of times.
            permission_failures += 1
            if permission_failures >= 10:
                raise
            time.sleep(1)
    raise FileExistsError(f"Could not move backup to a unique destination: {source_path}")


def transfer_backup_immutable(source: str, destination_root: str) -> str:
    """Transfer a whole verified backup without editing anything inside it."""
    source_path = _resolved_dir(source)
    _, destination_store = _validate_distinct_stores(source_path, destination_root)
    original_fingerprint = backup_fingerprint(source_path)
    destination = _unique_destination(destination_store, os.path.basename(source_path))

    if _same_volume(source_path, destination_store):
        os.rename(source_path, destination)
        try:
            if backup_fingerprint(destination) != original_fingerprint:
                raise IntegrityError("Transferred backup fingerprint mismatch")
        except Exception:
            if not os.path.exists(source_path) and os.path.exists(destination):
                os.rename(destination, source_path)
            raise
        return destination

    work_root = _work_root(destination_store)
    job_root = tempfile.mkdtemp(prefix="transfer-", dir=work_root)
    staged_destination = os.path.join(job_root, os.path.basename(source_path))
    final_created = False
    try:
        shutil.copytree(source_path, staged_destination, copy_function=shutil.copy2)
        if backup_fingerprint(staged_destination) != original_fingerprint:
            raise IntegrityError("Destination fingerprint mismatch")
        if backup_fingerprint(source_path) != original_fingerprint:
            raise IntegrityError("Source backup changed during transfer")
        for _ in range(10000):
            destination = _unique_destination(destination_store, os.path.basename(source_path))
            try:
                os.rename(staged_destination, destination)
                final_created = True
                break
            except FileExistsError:
                continue
        else:
            raise FileExistsError(f"Could not reserve a unique destination for {source_path}")
        if backup_fingerprint(destination) != original_fingerprint:
            raise IntegrityError("Final destination fingerprint mismatch")
        shutil.rmtree(source_path)
        return destination
    except Exception:
        if final_created and os.path.exists(destination) and os.path.exists(source_path):
            shutil.rmtree(destination)
        raise
    finally:
        cleanup_owned_job(job_root, missing_ok=True)


WEBCLIP_SLOT_UUIDS = (
    "A1B2C3D4E5F64789A0B1C2D3E4F50001",
    "A1B2C3D4E5F64789A0B1C2D3E4F50002",
)
_WEBCLIP_COLORS = (
    (14, 165, 233),
    (16, 185, 129),
)


def _backup_file_id(domain: str, rel_path: str) -> str:
    return hashlib.sha1(f"{domain}-{rel_path}".encode("utf-8")).hexdigest()


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    body = chunk_type + data
    return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)


def _make_solid_png(width: int, height: int, rgb: tuple[int, int, int]) -> bytes:
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    row = b"\x00" + (bytes(rgb) * width)
    idat = zlib.compress(row * height, level=6)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", idat)
        + _png_chunk(b"IEND", b"")
    )


def _make_mbfile_blob(
    rel_path: str,
    *,
    is_dir: bool,
    data: bytes = b"",
    inode: int = 94100,
    now_ts: int | None = None,
) -> bytes:
    ts = int(now_ts if now_ts is not None else time.time())
    if is_dir:
        objects: list[object] = [
            "$null",
            {
                "LastModified": ts,
                "Flags": 0,
                "GroupID": 501,
                "$class": plistlib.UID(3),
                "LastStatusChange": ts,
                "RelativePath": plistlib.UID(2),
                "Birth": ts,
                "Size": 0,
                "InodeNumber": int(inode),
                "Mode": 16877,
                "UserID": 501,
                "ProtectionClass": 0,
            },
            rel_path,
            {"$classname": "MBFile", "$classes": ["MBFile", "NSObject"]},
        ]
    else:
        digest = hashlib.sha1(data).digest()
        objects = [
            "$null",
            {
                "LastModified": ts,
                "Flags": 0,
                "GroupID": 501,
                "$class": plistlib.UID(4),
                "LastStatusChange": ts,
                "RelativePath": plistlib.UID(2),
                "Birth": ts,
                "Size": len(data),
                "InodeNumber": int(inode),
                "Mode": 33188,
                "UserID": 501,
                "Digest": plistlib.UID(3),
                "ProtectionClass": 4,
            },
            rel_path,
            digest,
            {"$classname": "MBFile", "$classes": ["MBFile", "NSObject"]},
        ]
    archiver = {
        "$version": 100000,
        "$archiver": "NSKeyedArchiver",
        "$top": {"root": plistlib.UID(1)},
        "$objects": objects,
    }
    return plistlib.dumps(archiver, fmt=plistlib.FMT_BINARY)


def _update_existing_file_blob(old_blob: bytes, rel_path: str, data: bytes, now_ts: int) -> bytes:
    digest = hashlib.sha1(data).digest()
    try:
        archiver = plistlib.loads(old_blob)
        objects = archiver.get("$objects")
        if isinstance(objects, list) and len(objects) > 1 and isinstance(objects[1], dict):
            meta = objects[1]
            meta["Size"] = len(data)
            meta["LastModified"] = now_ts
            meta["LastStatusChange"] = now_ts
            d_uid = meta.get("Digest")
            if isinstance(d_uid, plistlib.UID) and 0 <= d_uid.data < len(objects):
                objects[d_uid.data] = digest
            else:
                objects.append(digest)
                meta["Digest"] = plistlib.UID(len(objects) - 1)
            return plistlib.dumps(archiver, fmt=plistlib.FMT_BINARY)
    except Exception:
        pass
    return _make_mbfile_blob(rel_path, is_dir=False, data=data, now_ts=now_ts)


def _write_backup_blob(backup_dir: Path, file_id: str, data: bytes) -> None:
    sub_dir = backup_dir / file_id[:2]
    sub_dir.mkdir(parents=True, exist_ok=True)
    target = sub_dir / file_id
    fd, tmp_name = tempfile.mkstemp(prefix=".wc_tmp_", dir=str(sub_dir))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(tmp_name, target)
    except Exception:
        if os.path.exists(tmp_name):
            os.remove(tmp_name)
        raise


def _upsert_manifest_row(
    conn: sqlite3.Connection,
    file_id: str,
    domain: str,
    rel_path: str,
    flags: int,
    blob_bytes: bytes,
) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO Files (fileID, domain, relativePath, flags, file) VALUES (?, ?, ?, ?, ?)",
        (file_id, domain, rel_path, flags, sqlite3.Binary(blob_bytes)),
    )


def _update_icon_state(
    istate: object,
    active_uuids: list[str],
    remove_uuids: list[str],
) -> tuple[object, bool]:
    if not isinstance(istate, dict):
        return istate, False
    icon_lists = istate.get("iconLists")
    if not isinstance(icon_lists, list) or not icon_lists:
        return istate, False

    changed = False
    remove_set = set(remove_uuids)
    present: set[str] = set()
    anchor_loc: tuple[int, int] | None = None
    tiktok_loc: tuple[int, int] | None = None

    for page_idx, page in enumerate(icon_lists):
        if not isinstance(page, list):
            continue
        if remove_set:
            new_page = [item for item in page if not (isinstance(item, str) and item in remove_set)]
            if len(new_page) != len(page):
                page[:] = new_page
                changed = True
        for item_idx, item in enumerate(page):
            if not isinstance(item, str):
                continue
            if item in active_uuids:
                present.add(item)
            if anchor_loc is None and item == WEBCLIP_SLOT_UUIDS[0]:
                anchor_loc = (page_idx, item_idx)
            if tiktok_loc is None and item == "com.ss.iphone.ugc.tiktok.lite":
                tiktok_loc = (page_idx, item_idx)

    for clip_uuid in active_uuids:
        if clip_uuid in present:
            continue
        if isinstance(icon_lists[0], list) and len(icon_lists[0]) < 20:
            icon_lists[0].append(clip_uuid)
        elif anchor_loc is not None:
            p_idx, i_idx = anchor_loc
            icon_lists[p_idx].insert(i_idx + 1, clip_uuid)
            anchor_loc = (p_idx, i_idx + 1)
        elif tiktok_loc is not None:
            p_idx, i_idx = tiktok_loc
            icon_lists[p_idx].insert(i_idx + 1, clip_uuid)
            tiktok_loc = (p_idx, i_idx + 1)
        else:
            last_page = icon_lists[-1]
            if isinstance(last_page, list):
                last_page.append(clip_uuid)
        present.add(clip_uuid)
        changed = True

    return istate, changed


def _mbfile_matches_bytes(blob_bytes: object, expected_data: bytes) -> bool:
    if not isinstance(blob_bytes, (bytes, bytearray, memoryview)):
        return False
    try:
        archiver = plistlib.loads(bytes(blob_bytes))
        objects = archiver.get("$objects")
        if not isinstance(objects, list) or len(objects) <= 1 or not isinstance(objects[1], dict):
            return False
        meta = objects[1]
        if meta.get("Size") != len(expected_data):
            return False
        d_uid = meta.get("Digest")
        if not isinstance(d_uid, plistlib.UID) or not (0 <= d_uid.data < len(objects)):
            return False
        return objects[d_uid.data] == hashlib.sha1(expected_data).digest()
    except Exception:
        return False


def _commit_and_ensure_delete_journal(conn: sqlite3.Connection) -> None:
    conn.commit()
    row = conn.execute("PRAGMA journal_mode").fetchone()
    mode = str(row[0] if row else "").strip().lower()
    if mode != "delete":
        conn.execute("PRAGMA journal_mode=DELETE")
        conn.commit()


def _webclips_already_injected(bk: Path, items: list[tuple[str, str]]) -> bool:
    """Fast read-only check so repeat restores skip rewriting Manifest.db and disk."""
    for suffix in ("-wal", "-shm"):
        if (bk / f"Manifest.db{suffix}").exists():
            return False

    active_uuids = [WEBCLIP_SLOT_UUIDS[idx] for idx in range(len(items))]
    unused_uuids = list(WEBCLIP_SLOT_UUIDS[len(items) :])

    expected_slots: list[tuple[str, str, bytes, str, bytes]] = []
    for idx, (label, url) in enumerate(items):
        clip_uuid = WEBCLIP_SLOT_UUIDS[idx]
        clip_dir_rel = f"Library/WebClips/{clip_uuid}.webclip"
        info_rel = f"{clip_dir_rel}/Info.plist"
        icon_rel = f"{clip_dir_rel}/icon.png"
        info_fid = _backup_file_id("HomeDomain", info_rel)
        icon_fid = _backup_file_id("HomeDomain", icon_rel)
        info_fp = bk / info_fid[:2] / info_fid
        icon_fp = bk / icon_fid[:2] / icon_fid
        if not info_fp.is_file() or not icon_fp.is_file():
            return False
        try:
            info_raw = info_fp.read_bytes()
            pl = plistlib.loads(info_raw)
            if not isinstance(pl, dict):
                return False
            if (
                pl.get("Title") != label
                or pl.get("URL") != url
                or pl.get("FullScreen") is not True
                or pl.get("ConfigurationIsManaged") is not False
            ):
                return False
            icon_raw = icon_fp.read_bytes()
        except Exception:
            return False
        expected_slots.append(
            (_backup_file_id("HomeDomain", clip_dir_rel), info_fid, info_raw, icon_fid, icon_raw)
        )

    for stale_uuid in unused_uuids:
        stale_dir = f"Library/WebClips/{stale_uuid}.webclip"
        for sub in ("Info.plist", "icon.png"):
            stale_fid = _backup_file_id("HomeDomain", f"{stale_dir}/{sub}")
            if (bk / stale_fid[:2] / stale_fid).exists():
                return False

    manifest_db = bk / "Manifest.db"
    try:
        conn = sqlite3.connect(f"file:{manifest_db.as_posix()}?mode=ro", uri=True)
    except Exception:
        try:
            conn = sqlite3.connect(str(manifest_db))
        except Exception:
            return False

    try:
        wc_parent_fid = _backup_file_id("HomeDomain", "Library/WebClips")
        parent_row = conn.execute(
            "SELECT flags FROM Files WHERE fileID = ? AND domain = 'HomeDomain'",
            (wc_parent_fid,),
        ).fetchone()
        if not parent_row or parent_row[0] != 2:
            return False

        for dir_fid, info_fid, info_raw, icon_fid, icon_raw in expected_slots:
            dir_row = conn.execute(
                "SELECT flags FROM Files WHERE fileID = ? AND domain = 'HomeDomain'",
                (dir_fid,),
            ).fetchone()
            if not dir_row or dir_row[0] != 2:
                return False
            info_row = conn.execute(
                "SELECT flags, file FROM Files WHERE fileID = ? AND domain = 'HomeDomain'",
                (info_fid,),
            ).fetchone()
            if not info_row or info_row[0] != 1 or not _mbfile_matches_bytes(info_row[1], info_raw):
                return False
            icon_row = conn.execute(
                "SELECT flags, file FROM Files WHERE fileID = ? AND domain = 'HomeDomain'",
                (icon_fid,),
            ).fetchone()
            if not icon_row or icon_row[0] != 1 or not _mbfile_matches_bytes(icon_row[1], icon_raw):
                return False

        for stale_uuid in unused_uuids:
            prefix = f"Library/WebClips/{stale_uuid}.webclip"
            stale_in_db = conn.execute(
                "SELECT 1 FROM Files WHERE domain = 'HomeDomain' AND (relativePath = ? OR relativePath LIKE ?) LIMIT 1",
                (prefix, f"{prefix}/%"),
            ).fetchone()
            if stale_in_db:
                return False

        istate_row = conn.execute(
            "SELECT fileID, file FROM Files WHERE domain = 'HomeDomain' AND relativePath = 'Library/SpringBoard/IconState.plist'",
        ).fetchone()
        if istate_row:
            istate_fid, istate_blob = istate_row
            istate_fp = bk / istate_fid[:2] / istate_fid
            if istate_fp.is_file():
                istate_raw = istate_fp.read_bytes()
                if not _mbfile_matches_bytes(istate_blob, istate_raw):
                    return False
                istate_obj = plistlib.loads(istate_raw)
                _, would_change = _update_icon_state(istate_obj, list(active_uuids), unused_uuids)
                if would_change:
                    return False
    except Exception:
        return False
    finally:
        conn.close()

    return True


def inject_webclips_into_backup(
    backup_dir: str | Path,
    webclips,
) -> list[tuple[str, str]]:
    """Inject 1-2 dynamic WebClip icons directly into a backup before idevicebackup2 restore."""
    items: list[tuple[str, str]] = []
    for entry in webclips or ():
        if not isinstance(entry, (tuple, list)) or len(entry) != 2:
            continue
        label = str(entry[0] or "").strip()
        url = str(entry[1] or "").strip()
        if label and url:
            items.append((label, url))
        if len(items) >= len(WEBCLIP_SLOT_UUIDS):
            break
    if not items:
        return []

    bk = Path(backup_dir)
    manifest_db = bk / "Manifest.db"
    if not manifest_db.is_file():
        raise FileNotFoundError(f"Thiếu Manifest.db trong {bk}")

    if _webclips_already_injected(bk, items):
        return items

    now_ts = int(time.time())
    conn = sqlite3.connect(str(manifest_db))
    try:
        wc_parent_rel = "Library/WebClips"
        wc_parent_fid = _backup_file_id("HomeDomain", wc_parent_rel)
        existing_parent = conn.execute(
            "SELECT 1 FROM Files WHERE fileID = ? AND domain = 'HomeDomain'",
            (wc_parent_fid,),
        ).fetchone()
        if not existing_parent:
            _upsert_manifest_row(
                conn,
                wc_parent_fid,
                "HomeDomain",
                wc_parent_rel,
                2,
                _make_mbfile_blob(wc_parent_rel, is_dir=True, inode=94050, now_ts=now_ts),
            )

        base_inode = 94200
        active_uuids: list[str] = []
        for idx, (label, url) in enumerate(items):
            clip_uuid = WEBCLIP_SLOT_UUIDS[idx]
            active_uuids.append(clip_uuid)
            clip_dir_rel = f"Library/WebClips/{clip_uuid}.webclip"
            clip_dir_fid = _backup_file_id("HomeDomain", clip_dir_rel)
            _upsert_manifest_row(
                conn,
                clip_dir_fid,
                "HomeDomain",
                clip_dir_rel,
                2,
                _make_mbfile_blob(clip_dir_rel, is_dir=True, inode=base_inode + idx * 10, now_ts=now_ts),
            )

            info_rel = f"{clip_dir_rel}/Info.plist"
            info_fid = _backup_file_id("HomeDomain", info_rel)
            info_payload = {
                "ApplicationBundleVersion": 1,
                "ClassicMode": False,
                "ConfigurationIsManaged": False,
                "ContentMode": "UIWebClipContentModeRecommended",
                "Eligibility": 0,
                "FullScreen": True,
                "IconIsPrecomposed": True,
                "IconIsScreenShotBased": False,
                "IgnoreManifestScope": False,
                "IsAppClip": False,
                "Orientations": 0,
                "PlaceholderBundleIdentifier": f"com.apple.WebKit.PushBundle.{clip_uuid}",
                "ScenelessBackgroundLaunch": False,
                "Title": label,
                "TrustedClientBundleIdentifiers": ["com.apple.mobilesafari"],
                "URL": url,
                "WebClipStatusBarStyle": "UIWebClipStatusBarStyleLegacyBlackTranslucent",
            }
            info_bytes = plistlib.dumps(info_payload, fmt=plistlib.FMT_BINARY)
            _write_backup_blob(bk, info_fid, info_bytes)
            existing_info = conn.execute(
                "SELECT file FROM Files WHERE fileID = ? AND domain = 'HomeDomain'",
                (info_fid,),
            ).fetchone()
            info_blob = (
                _update_existing_file_blob(existing_info[0], info_rel, info_bytes, now_ts)
                if existing_info and existing_info[0]
                else _make_mbfile_blob(info_rel, is_dir=False, data=info_bytes, inode=base_inode + idx * 10 + 1, now_ts=now_ts)
            )
            _upsert_manifest_row(conn, info_fid, "HomeDomain", info_rel, 1, info_blob)

            icon_rel = f"{clip_dir_rel}/icon.png"
            icon_fid = _backup_file_id("HomeDomain", icon_rel)
            icon_disk = bk / icon_fid[:2] / icon_fid
            if icon_disk.is_file():
                icon_bytes = icon_disk.read_bytes()
            else:
                icon_bytes = _make_solid_png(120, 120, _WEBCLIP_COLORS[idx % len(_WEBCLIP_COLORS)])
                _write_backup_blob(bk, icon_fid, icon_bytes)
            existing_icon = conn.execute(
                "SELECT file FROM Files WHERE fileID = ? AND domain = 'HomeDomain'",
                (icon_fid,),
            ).fetchone()
            if not (existing_icon and existing_icon[0] and icon_disk.is_file()):
                icon_blob = _make_mbfile_blob(
                    icon_rel, is_dir=False, data=icon_bytes, inode=base_inode + idx * 10 + 2, now_ts=now_ts
                )
                _upsert_manifest_row(conn, icon_fid, "HomeDomain", icon_rel, 1, icon_blob)

        unused_uuids = list(WEBCLIP_SLOT_UUIDS[len(items) :])
        for stale_uuid in unused_uuids:
            prefix = f"Library/WebClips/{stale_uuid}.webclip"
            stale_rows = conn.execute(
                "SELECT fileID FROM Files WHERE domain = 'HomeDomain' AND (relativePath = ? OR relativePath LIKE ?)",
                (prefix, f"{prefix}/%"),
            ).fetchall()
            for (stale_fid,) in stale_rows:
                stale_fp = bk / stale_fid[:2] / stale_fid
                if stale_fp.is_file():
                    try:
                        stale_fp.unlink()
                    except OSError:
                        pass
            conn.execute(
                "DELETE FROM Files WHERE domain = 'HomeDomain' AND (relativePath = ? OR relativePath LIKE ?)",
                (prefix, f"{prefix}/%"),
            )

        istate_rel = "Library/SpringBoard/IconState.plist"
        istate_row = conn.execute(
            "SELECT fileID, file FROM Files WHERE domain = 'HomeDomain' AND relativePath = ?",
            (istate_rel,),
        ).fetchone()
        if istate_row:
            istate_fid, istate_blob = istate_row
            istate_fp = bk / istate_fid[:2] / istate_fid
            if istate_fp.is_file():
                try:
                    istate_obj = plistlib.loads(istate_fp.read_bytes())
                    updated_obj, istate_changed = _update_icon_state(istate_obj, active_uuids, unused_uuids)
                    if istate_changed:
                        new_istate_bytes = plistlib.dumps(updated_obj, fmt=plistlib.FMT_BINARY)
                        _write_backup_blob(bk, istate_fid, new_istate_bytes)
                        new_istate_blob = _update_existing_file_blob(
                            istate_blob or b"", istate_rel, new_istate_bytes, now_ts
                        )
                        _upsert_manifest_row(conn, istate_fid, "HomeDomain", istate_rel, 1, new_istate_blob)
                except Exception:
                    pass

        _commit_and_ensure_delete_journal(conn)
    finally:
        conn.close()

    for suffix in ("-wal", "-shm"):
        wal_fp = bk / f"Manifest.db{suffix}"
        if wal_fp.is_file():
            try:
                wal_fp.unlink()
            except OSError:
                pass
    return items


SOFTWARE_UPDATE_PREF_REL = "Library/Preferences/com.apple.softwareupdateservicesd.plist"
SOFTWARE_UPDATE_DISABLED_KEYS = {
    "SUAutomaticDownloadEnabled": False,
    "SUAutomaticUpdateV2Enabled": False,
    "SUAutomaticUpdateEnabled": False,
    "SUAutoInstallSystemDataFiles": False,
}


def ensure_auto_ota_disabled_in_backup(backup_dir: str | Path) -> bool:
    """Idempotently disable iOS automatic OTA download/install inside a backup once."""
    bk = Path(backup_dir)
    su_fid = _backup_file_id("HomeDomain", SOFTWARE_UPDATE_PREF_REL)
    su_fp = bk / su_fid[:2] / su_fid
    existing_pl: dict = {}
    if su_fp.is_file():
        try:
            loaded = plistlib.loads(su_fp.read_bytes())
            if isinstance(loaded, dict):
                existing_pl = loaded
                if all(existing_pl.get(k) is v for k, v in SOFTWARE_UPDATE_DISABLED_KEYS.items()):
                    return False
        except Exception:
            pass

    manifest_db = bk / "Manifest.db"
    if not manifest_db.is_file():
        return False
    try:
        with open(manifest_db, "rb") as handle:
            if handle.read(16) != b"SQLite format 3\x00":
                return False
    except OSError:
        return False

    now_ts = int(time.time())
    merged_pl = dict(existing_pl)
    merged_pl.update(SOFTWARE_UPDATE_DISABLED_KEYS)
    new_bytes = plistlib.dumps(merged_pl, fmt=plistlib.FMT_BINARY)
    _write_backup_blob(bk, su_fid, new_bytes)

    conn = sqlite3.connect(str(manifest_db))
    try:
        for parent_rel, inode in (("Library", 94010), ("Library/Preferences", 94011)):
            parent_fid = _backup_file_id("HomeDomain", parent_rel)
            if not conn.execute(
                "SELECT 1 FROM Files WHERE fileID = ? AND domain = 'HomeDomain'",
                (parent_fid,),
            ).fetchone():
                _upsert_manifest_row(
                    conn,
                    parent_fid,
                    "HomeDomain",
                    parent_rel,
                    2,
                    _make_mbfile_blob(parent_rel, is_dir=True, inode=inode, now_ts=now_ts),
                )

        existing_row = conn.execute(
            "SELECT file FROM Files WHERE fileID = ? AND domain = 'HomeDomain'",
            (su_fid,),
        ).fetchone()
        blob = (
            _update_existing_file_blob(existing_row[0], SOFTWARE_UPDATE_PREF_REL, new_bytes, now_ts)
            if existing_row and existing_row[0]
            else _make_mbfile_blob(
                SOFTWARE_UPDATE_PREF_REL, is_dir=False, data=new_bytes, inode=94250, now_ts=now_ts
            )
        )
        _upsert_manifest_row(conn, su_fid, "HomeDomain", SOFTWARE_UPDATE_PREF_REL, 1, blob)
        _commit_and_ensure_delete_journal(conn)
    finally:
        conn.close()

    for suffix in ("-wal", "-shm"):
        wal_fp = bk / f"Manifest.db{suffix}"
        if wal_fp.is_file():
            try:
                wal_fp.unlink()
            except OSError:
                pass
    return True
