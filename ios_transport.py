"""Dual-engine iOS USB transport for TIKTOOL PRO V4.

1. ``UsbmuxClient``: Pure-Python TCP client speaking Apple's ``usbmuxd`` plist
   protocol (``127.0.0.1:27015`` on Windows Apple Mobile Device Service) for
   sub-millisecond USB device listing, pair-record lookup, and basic lockdown
   queries with zero subprocess overhead.
2. ``Pmd3Bridge``: Native ``pymobiledevice3`` (v11+) async bridge providing
   single-session device hydration (all lockdown keys + ``com.apple.disk_usage``)
   and automatic modern-TLS fallback for pairing, activation, language/locale,
   diagnostics (reboot/shutdown), app uninstall, backup, and restore.
"""

from __future__ import annotations

import asyncio
import importlib.metadata
import json
import plistlib
import re
import socket
import struct
import threading
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

try:
    import pymobiledevice3
    from pymobiledevice3.lockdown import create_using_usbmux
    from pymobiledevice3.services.diagnostics import DiagnosticsService
    from pymobiledevice3.services.installation_proxy import InstallationProxyService
    from pymobiledevice3.services.mobile_activation import MobileActivationService
    from pymobiledevice3.services.mobilebackup2 import Mobilebackup2Service
    from pymobiledevice3.services.notification_proxy import NotificationProxyService

    HAS_PMD3 = True
    try:
        PMD3_VERSION = importlib.metadata.version("pymobiledevice3")
    except Exception:
        PMD3_VERSION = str(getattr(pymobiledevice3, "__version__", "installed"))
except ImportError:
    HAS_PMD3 = False
    PMD3_VERSION = ""


UDID_RE = re.compile(r"^[0-9a-fA-F-]{16,}$")

_TLS_OR_LOCKDOWN_MARKERS = (
    "ssl",
    "tls",
    "handshake",
    "gnutls",
    "openssl",
    "could not connect to lockdownd",
    "lockdownd",
    "lockdown error",
    "error code -5",
    "error code -21",
    "invalid hostid",
    "mux error",
    "could not start service",
    "service connection",
)

_BASIC_LOCKDOWN_KEYS = (
    "DeviceName",
    "ProductType",
    "ProductVersion",
    "UniqueChipID",
    "SerialNumber",
    "BuildVersion",
)


def is_tls_or_lockdown_error(text: str) -> bool:
    """Return True when CLI output indicates a TLS/SSL/lockdownd failure
    suitable for pymobiledevice3 fallback (excludes user disconnects / disk errors)."""
    low = (text or "").lower()
    if not low:
        return False
    if "device disconnected" in low or "dừng restore" in low or "not enough space" in low:
        return False
    return any(marker in low for marker in _TLS_OR_LOCKDOWN_MARKERS)


def parse_disk_usage_dict(vals: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Convert raw ``com.apple.disk_usage`` integers into TIKTOOL storage dict."""
    if not isinstance(vals, dict):
        return None

    def _to_int(val: Any) -> Optional[int]:
        if isinstance(val, bool):
            return None
        if isinstance(val, int):
            return val
        if isinstance(val, str) and val.strip().isdigit():
            return int(val.strip())
        return None

    total_disk = _to_int(vals.get("TotalDiskCapacity")) or 0
    total_data = _to_int(vals.get("TotalDataCapacity")) or 0
    avail = _to_int(vals.get("AmountDataAvailable"))
    if avail is None:
        avail = _to_int(vals.get("TotalDataAvailable"))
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


class UsbmuxClient:
    """Pure-Python client for Windows Apple Mobile Device Service (127.0.0.1:27015)."""

    HOST = "127.0.0.1"
    PORT = 27015
    CLIENT_NAME = "tiktool-pro-v4"
    CLIENT_VERSION = "tiktool-pro-v4"

    @staticmethod
    def _configure_socket(sock: Any, timeout: float) -> None:
        sock.settimeout(timeout)
        if hasattr(sock, "setsockopt"):
            try:
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass

    @staticmethod
    def _recv_exact(sock: socket.socket, length: int) -> bytes:
        if length < 0:
            raise ValueError(f"Invalid usbmuxd frame length: {length}")
        chunks: List[bytes] = []
        rem = length
        while rem > 0:
            data = sock.recv(rem)
            if not data:
                raise ConnectionError("usbmuxd closed socket")
            chunks.append(data)
            rem -= len(data)
        return b"".join(chunks)

    @classmethod
    def _send_plist(
        cls, sock: socket.socket, payload: Dict[str, Any], tag: int = 1
    ) -> None:
        body = plistlib.dumps(payload, fmt=plistlib.FMT_XML)
        header = struct.pack("<IIII", 16 + len(body), 1, 8, tag)
        sock.sendall(header + body)

    @classmethod
    def _recv_plist_frame(
        cls, sock: socket.socket, allow_idle_timeout: bool = False
    ) -> Optional[Dict[str, Any]]:
        if allow_idle_timeout:
            try:
                first = sock.recv(16)
            except socket.timeout:
                return None
            if not first:
                raise ConnectionError("usbmuxd closed socket")
            if len(first) < 16:
                raw_hdr = first + cls._recv_exact(sock, 16 - len(first))
            else:
                raw_hdr = first
        else:
            raw_hdr = cls._recv_exact(sock, 16)
        total_len, _ver, msg_type, _rtag = struct.unpack("<IIII", raw_hdr)
        if total_len < 16 or total_len > 16 * 1024 * 1024:
            raise ValueError(f"Unexpected usbmuxd packet length: {total_len}")
        raw_body = cls._recv_exact(sock, total_len - 16)
        if msg_type == 8:
            parsed = plistlib.loads(raw_body)
            if isinstance(parsed, dict):
                return parsed
        return {}

    @classmethod
    def _send_recv_plist(
        cls, sock: socket.socket, payload: Dict[str, Any], tag: int = 1
    ) -> Dict[str, Any]:
        cls._send_plist(sock, payload, tag=tag)
        frame = cls._recv_plist_frame(sock, allow_idle_timeout=False)
        return frame if isinstance(frame, dict) else {}

    @classmethod
    def check_service_health(cls, timeout: float = 1.0) -> Tuple[bool, str]:
        """Quick TCP + ListDevices health check against Apple Mobile Device Service."""
        try:
            with socket.create_connection((cls.HOST, cls.PORT), timeout=timeout) as sock:
                cls._configure_socket(sock, timeout)
                resp = cls._send_recv_plist(
                    sock,
                    {
                        "MessageType": "ListDevices",
                        "ClientVersionString": cls.CLIENT_VERSION,
                        "ProgName": cls.CLIENT_NAME,
                    },
                )
                dev_list = resp.get("DeviceList")
                if not isinstance(dev_list, list):
                    return False, "usbmuxd phản hồi không hợp lệ (thiếu DeviceList)"
                return True, f"usbmuxd OK ({len(dev_list)} thiết bị)"
        except Exception as exc:
            return False, str(exc)

    @classmethod
    def list_usb_devices(cls, timeout: float = 1.5) -> Optional[List[Dict[str, Any]]]:
        """Return list of connected USB devices ``[{udid, device_id}]``.

        Returns ``[]`` when usbmuxd replies cleanly with zero USB devices, and
        returns ``None`` on socket/timeout/protocol error so callers can fall
        back to ``idevice_id -l`` without clearing caches.
        """
        try:
            with socket.create_connection((cls.HOST, cls.PORT), timeout=timeout) as sock:
                cls._configure_socket(sock, timeout)
                resp = cls._send_recv_plist(
                    sock,
                    {
                        "MessageType": "ListDevices",
                        "ClientVersionString": cls.CLIENT_VERSION,
                        "ProgName": cls.CLIENT_NAME,
                    },
                )
                dev_list = resp.get("DeviceList")
                if not isinstance(dev_list, list):
                    return None
                results: List[Dict[str, Any]] = []
                seen = set()
                for entry in dev_list:
                    if not isinstance(entry, dict):
                        continue
                    props = entry.get("Properties") or {}
                    if props.get("ConnectionType", "USB") != "USB":
                        continue
                    udid = str(props.get("SerialNumber", "")).strip()
                    dev_id = entry.get("DeviceID")
                    if udid and UDID_RE.fullmatch(udid) and udid not in seen and dev_id is not None:
                        seen.add(udid)
                        results.append({"udid": udid, "device_id": int(dev_id)})
                return results
        except Exception:
            return None

    @classmethod
    def list_usb_udids(cls, timeout: float = 1.5) -> Optional[List[str]]:
        """Return deduplicated list of USB UDIDs, or ``None`` if usbmuxd failed."""
        devs = cls.list_usb_devices(timeout=timeout)
        if devs is None:
            return None
        return [d["udid"] for d in devs]

    @classmethod
    def has_pair_record(cls, udid: str, timeout: float = 1.5) -> Optional[bool]:
        """Return True/False if usbmuxd answered, or ``None`` on socket error."""
        try:
            with socket.create_connection((cls.HOST, cls.PORT), timeout=timeout) as sock:
                cls._configure_socket(sock, timeout)
                resp = cls._send_recv_plist(
                    sock,
                    {
                        "MessageType": "ReadPairRecord",
                        "PairRecordID": udid,
                        "ClientVersionString": cls.CLIENT_VERSION,
                        "ProgName": cls.CLIENT_NAME,
                    },
                )
                return bool(resp.get("PairRecordData"))
        except Exception:
            return None

    @classmethod
    def query_lockdown_basic(
        cls,
        udid: str,
        keys: Iterable[str] = _BASIC_LOCKDOWN_KEYS,
        device_id: Optional[int] = None,
        timeout: float = 2.0,
    ) -> Dict[str, str]:
        """Query unencrypted basic lockdown keys directly over usbmuxd port 62078."""
        if device_id is None:
            devs = cls.list_usb_devices(timeout=min(timeout, 1.5))
            if not devs:
                return {}
            for d in devs:
                if d["udid"] == udid:
                    device_id = d["device_id"]
                    break
        if device_id is None:
            return {}

        info: Dict[str, str] = {}
        lockdown_port_be = socket.htons(62078)
        try:
            with socket.create_connection((cls.HOST, cls.PORT), timeout=timeout) as sock:
                cls._configure_socket(sock, timeout)
                resp = cls._send_recv_plist(
                    sock,
                    {
                        "MessageType": "Connect",
                        "ClientVersionString": cls.CLIENT_VERSION,
                        "ProgName": cls.CLIENT_NAME,
                        "DeviceID": int(device_id),
                        "PortNumber": int(lockdown_port_be),
                    },
                )
                if resp.get("Number") != 0:
                    return info

                for key in keys:
                    req_bytes = plistlib.dumps(
                        {"Request": "GetValue", "Key": key, "Label": cls.CLIENT_NAME},
                        fmt=plistlib.FMT_XML,
                    )
                    sock.sendall(struct.pack(">I", len(req_bytes)) + req_bytes)
                    hdr = cls._recv_exact(sock, 4)
                    plen = struct.unpack(">I", hdr)[0]
                    if plen <= 0 or plen > 1024 * 1024:
                        break
                    pdata = plistlib.loads(cls._recv_exact(sock, plen))
                    if isinstance(pdata, dict) and pdata.get("Value") is not None:
                        info[key] = str(pdata["Value"])
        except Exception:
            pass
        return info


class UsbmuxMonitor:
    """Event-driven persistent ``usbmuxd`` ``Listen`` monitor.

    Maintains a single TCP connection to ``127.0.0.1:27015`` so USB ``Attached`` /
    ``Detached`` events wake callers immediately with zero per-poll socket churn.
    Automatically reconnects with capped backoff if Apple Mobile Device Service
    restarts; while unhealthy, ``get_usb_udids()`` returns ``None`` so callers
    seamlessly fall back without wiping device caches.
    """

    def __init__(
        self,
        host: str = UsbmuxClient.HOST,
        port: int = UsbmuxClient.PORT,
        read_timeout: float = 0.5,
        connect_timeout: float = 1.5,
    ) -> None:
        self.host = host
        self.port = port
        self.read_timeout = read_timeout
        self.connect_timeout = connect_timeout
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._change_event = threading.Event()
        self._ready_event = threading.Event()
        self._devices: Dict[int, str] = {}
        self._connected = False
        self._consecutive_failures = 0
        self._last_error = ""
        self._last_event_mono = 0.0
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._run_loop, name="usbmuxd-listen", daemon=True
            )
            self._thread.start()

    def stop(self, timeout: float = 1.5) -> None:
        self._stop_event.set()
        self._change_event.set()
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=timeout)

    def is_running(self) -> bool:
        t = self._thread
        return bool(t is not None and t.is_alive() and not self._stop_event.is_set())

    def wait_ready(self, timeout: float = 1.0) -> bool:
        return self._ready_event.wait(timeout=timeout)

    def wait_for_change(self, timeout: float = 0.5) -> bool:
        triggered = self._change_event.wait(timeout=timeout)
        if triggered:
            self._change_event.clear()
        return triggered

    def get_usb_udids(self) -> Optional[List[str]]:
        """Return deduplicated list of currently attached USB UDIDs, or ``None``
        when the Listen stream is not yet ready or disconnected."""
        with self._lock:
            if not self._connected:
                return None
            seen = set()
            out: List[str] = []
            for udid in self._devices.values():
                if udid not in seen:
                    seen.add(udid)
                    out.append(udid)
            return out

    def get_device_id(self, udid: str) -> Optional[int]:
        with self._lock:
            if not self._connected:
                return None
            for dev_id, dev_udid in self._devices.items():
                if dev_udid == udid:
                    return dev_id
            return None

    def health_status(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "connected": self._connected,
                "consecutive_failures": self._consecutive_failures,
                "last_error": self._last_error,
                "device_count": len(set(self._devices.values())),
            }

    def _apply_event(self, msg: Dict[str, Any]) -> bool:
        mtype = msg.get("MessageType")
        if mtype == "Attached":
            props = msg.get("Properties") or {}
            if props.get("ConnectionType", "USB") != "USB":
                return False
            udid = str(props.get("SerialNumber", "")).strip()
            dev_id = msg.get("DeviceID")
            if not udid or not UDID_RE.fullmatch(udid) or dev_id is None:
                return False
            dev_id_int = int(dev_id)
            with self._lock:
                prev = self._devices.get(dev_id_int)
                self._devices[dev_id_int] = udid
                self._last_event_mono = time.monotonic()
                return prev != udid
        if mtype == "Detached":
            dev_id = msg.get("DeviceID")
            if dev_id is None:
                return False
            dev_id_int = int(dev_id)
            with self._lock:
                removed = self._devices.pop(dev_id_int, None)
                self._last_event_mono = time.monotonic()
                return removed is not None
        return False

    def _run_loop(self) -> None:
        backoff = 0.5
        while not self._stop_event.is_set():
            try:
                with socket.create_connection(
                    (self.host, self.port), timeout=self.connect_timeout
                ) as sock:
                    UsbmuxClient._configure_socket(sock, self.connect_timeout)
                    UsbmuxClient._send_plist(
                        sock,
                        {
                            "MessageType": "Listen",
                            "ClientVersionString": UsbmuxClient.CLIENT_VERSION,
                            "ProgName": UsbmuxClient.CLIENT_NAME,
                        },
                        tag=1,
                    )
                    ack = UsbmuxClient._recv_plist_frame(sock, allow_idle_timeout=False)
                    if not isinstance(ack, dict) or ack.get("Number", 0) != 0:
                        raise ConnectionError(f"usbmuxd Listen rejected: {ack}")

                    # Seed current USB devices via ListDevices so initial snapshot is
                    # immediately accurate without waiting for Attached burst timing.
                    initial = UsbmuxClient.list_usb_devices(timeout=self.connect_timeout)
                    seeded: Dict[int, str] = {}
                    if initial is not None:
                        for entry in initial:
                            seeded[int(entry["device_id"])] = entry["udid"]

                    with self._lock:
                        self._devices = seeded
                        self._connected = True
                        self._consecutive_failures = 0
                        self._last_error = ""
                        self._last_event_mono = time.monotonic()
                    self._ready_event.set()
                    self._change_event.set()
                    backoff = 0.5

                    UsbmuxClient._configure_socket(sock, self.read_timeout)
                    while not self._stop_event.is_set():
                        frame = UsbmuxClient._recv_plist_frame(
                            sock, allow_idle_timeout=True
                        )
                        if frame is None:
                            continue
                        if frame and self._apply_event(frame):
                            self._change_event.set()
            except Exception as exc:
                with self._lock:
                    self._connected = False
                    self._consecutive_failures += 1
                    self._last_error = str(exc)
                if self._stop_event.wait(backoff):
                    break
                backoff = min(backoff * 2.0, 3.0)


class Pmd3Bridge:
    """Thread-safe synchronous wrapper over ``pymobiledevice3`` async APIs.

    Fast metadata/control operations run on a single shared background asyncio
    event loop (avoiding per-call loop creation/teardown overhead across 14+
    worker threads). Long-running disk-heavy transfers (backup/restore) run on
    dedicated per-call loops so blocking filesystem I/O never stalls fast calls.
    """

    _loop_lock = threading.Lock()
    _shared_loop: Optional[asyncio.AbstractEventLoop] = None
    _shared_thread: Optional[threading.Thread] = None

    @classmethod
    def is_available(cls) -> bool:
        return HAS_PMD3

    @classmethod
    def _ensure_shared_loop(cls) -> asyncio.AbstractEventLoop:
        loop = cls._shared_loop
        thread = cls._shared_thread
        if loop is not None and not loop.is_closed() and thread is not None and thread.is_alive():
            return loop
        with cls._loop_lock:
            loop = cls._shared_loop
            thread = cls._shared_thread
            if loop is not None and not loop.is_closed() and thread is not None and thread.is_alive():
                return loop
            ready = threading.Event()
            holder: List[asyncio.AbstractEventLoop] = []

            def _loop_runner() -> None:
                new_loop = asyncio.new_event_loop()
                asyncio.set_event_loop(new_loop)
                holder.append(new_loop)
                ready.set()
                try:
                    new_loop.run_forever()
                finally:
                    try:
                        pending = asyncio.all_tasks(new_loop)
                        for task in pending:
                            task.cancel()
                        if pending:
                            new_loop.run_until_complete(
                                asyncio.gather(*pending, return_exceptions=True)
                            )
                    except Exception:
                        pass
                    new_loop.close()

            new_thread = threading.Thread(
                target=_loop_runner, name="pmd3-asyncio-loop", daemon=True
            )
            new_thread.start()
            ready.wait(timeout=2.0)
            if not holder:
                raise RuntimeError("Failed to start shared asyncio loop for Pmd3Bridge")
            cls._shared_loop = holder[0]
            cls._shared_thread = new_thread
            return cls._shared_loop

    @classmethod
    def shutdown_shared_loop(cls, timeout: float = 1.5) -> None:
        with cls._loop_lock:
            loop = cls._shared_loop
            thread = cls._shared_thread
            cls._shared_loop = None
            cls._shared_thread = None
        if loop is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(loop.stop)
            except RuntimeError:
                pass
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)

    @classmethod
    def _run_coro(
        cls, coro: Any, timeout: Optional[float] = None, dedicated_loop: bool = False
    ) -> Any:
        if dedicated_loop:
            loop = asyncio.new_event_loop()
            try:
                if timeout is not None:
                    return loop.run_until_complete(asyncio.wait_for(coro, timeout=timeout))
                return loop.run_until_complete(coro)
            finally:
                loop.close()

        loop = cls._ensure_shared_loop()
        target = asyncio.wait_for(coro, timeout=timeout) if timeout is not None else coro
        fut = asyncio.run_coroutine_threadsafe(target, loop)
        try:
            wait_s = (float(timeout) + 2.0) if timeout is not None else None
            return fut.result(timeout=wait_s)
        except Exception:
            fut.cancel()
            raise

    @classmethod
    def check_or_pair_trust(
        cls, udid: str, attempt_pair: bool = False, timeout: float = 8.0
    ) -> Tuple[bool, str]:
        if not HAS_PMD3:
            return False, "pymobiledevice3 chưa được cài đặt"

        async def _op() -> Tuple[bool, str]:
            async with await create_using_usbmux(serial=udid, autopair=False) as ld:
                # pymobiledevice3 v11+ automatically validates and opens a session
                # when a valid pair record exists; calling validate_pairing() again
                # raises SessionActiveError.
                if getattr(ld, "paired", False):
                    return True, f"SUCCESS: Validated pairing with device {udid} (pmd3)"
                if attempt_pair:
                    await ld.pair()
                    if getattr(ld, "paired", False):
                        return True, f"SUCCESS: Paired with device {udid} (pmd3)"
                    if await ld.validate_pairing():
                        return True, f"SUCCESS: Paired & validated with device {udid} (pmd3)"
                return False, "Thiết bị chưa bấm Tin cậy (Trust) trên màn hình"

        try:
            return cls._run_coro(_op(), timeout=timeout)
        except Exception as exc:
            return False, str(exc)

    @classmethod
    def get_device_details(
        cls, udid: str, include_storage: bool = False, timeout: float = 4.0
    ) -> Tuple[Dict[str, str], Optional[Dict[str, Any]]]:
        """Read all scalar lockdown values (and optional ``com.apple.disk_usage``)
        in a single lockdown session (~90 ms vs 7 separate ``ideviceinfo`` calls)."""
        if not HAS_PMD3:
            return {}, None

        async def _op() -> Tuple[Dict[str, str], Optional[Dict[str, Any]]]:
            async with await create_using_usbmux(serial=udid, autopair=False) as ld:
                vals = await ld.get_value()
                out: Dict[str, str] = {}
                if isinstance(vals, dict):
                    for k, v in vals.items():
                        if v is not None and not isinstance(v, (dict, list, bytes, bytearray)):
                            out[str(k)] = str(v)
                storage = None
                if include_storage and getattr(ld, "paired", False):
                    try:
                        disk_raw = await ld.get_value(domain="com.apple.disk_usage")
                        storage = parse_disk_usage_dict(disk_raw)
                    except Exception:
                        storage = None
                return out, storage

        try:
            return cls._run_coro(_op(), timeout=timeout)
        except Exception:
            return {}, None

    @classmethod
    def get_device_value(
        cls, udid: str, key: str, domain: Optional[str] = None, timeout: float = 3.0
    ) -> str:
        if not HAS_PMD3:
            return ""

        async def _op() -> str:
            async with await create_using_usbmux(serial=udid, autopair=False) as ld:
                val = await ld.get_value(domain=domain, key=key)
                if val is None or isinstance(val, (dict, list, bytes, bytearray)):
                    return ""
                return str(val).strip()

        try:
            return cls._run_coro(_op(), timeout=timeout)
        except Exception:
            return ""

    @classmethod
    def get_storage_usage(cls, udid: str, timeout: float = 4.0) -> Optional[Dict[str, Any]]:
        if not HAS_PMD3:
            return None

        async def _op() -> Optional[Dict[str, Any]]:
            async with await create_using_usbmux(serial=udid, autopair=False) as ld:
                if not getattr(ld, "paired", False):
                    return None
                disk_raw = await ld.get_value(domain="com.apple.disk_usage")
                return parse_disk_usage_dict(disk_raw)

        try:
            return cls._run_coro(_op(), timeout=timeout)
        except Exception:
            return None

    @classmethod
    def query_activation_state(cls, udid: str, timeout: float = 10.0) -> str:
        return cls.get_device_value(udid, "ActivationState", timeout=timeout)

    @classmethod
    def activate(cls, udid: str, timeout: float = 45.0) -> Tuple[bool, str]:
        if not HAS_PMD3:
            return False, "pymobiledevice3 chưa được cài đặt"

        async def _op() -> Tuple[bool, str]:
            async with await create_using_usbmux(serial=udid, autopair=False) as ld:
                act_state = str(await ld.get_value(key="ActivationState") or "")
                if act_state.lower() != "activated":
                    svc = MobileActivationService(ld)
                    cur = str(await svc.state() or "")
                    if cur.lower() != "activated":
                        await svc.wait_for_activation_session()
                        await svc.activate(skip_apple_id_query=True)
                    act_state = str(await ld.get_value(key="ActivationState") or cur)
                return True, f"ActivationState: {act_state} (pmd3)"

        try:
            return cls._run_coro(_op(), timeout=timeout)
        except Exception as exc:
            return False, f"pmd3 activate error: {exc}"

    @classmethod
    def set_language_and_locale(
        cls, udid: str, locale_code: str, lang_code: str, timeout: float = 20.0
    ) -> Tuple[bool, str]:
        if not HAS_PMD3:
            return False, "pymobiledevice3 chưa được cài đặt"

        async def _op() -> Tuple[bool, str]:
            async with await create_using_usbmux(serial=udid, autopair=True) as ld:
                await ld.set_locale(locale_code)
                await ld.set_language(lang_code)
                try:
                    async with NotificationProxyService(ld) as np_svc:
                        await np_svc.notify_post("com.apple.language.changed")
                except Exception:
                    pass
                cur_lang = await ld.get_language()
                cur_loc = await ld.get_locale()
                payload = json.dumps(
                    {"Language": cur_lang or lang_code, "Locale": cur_loc or locale_code}
                )
                return True, f"{payload} (pmd3)"

        try:
            return cls._run_coro(_op(), timeout=timeout)
        except Exception as exc:
            return False, f"pmd3 set_language error: {exc}"

    @classmethod
    def reboot(cls, udid: str, timeout: float = 15.0) -> Tuple[bool, str]:
        if not HAS_PMD3:
            return False, "pymobiledevice3 chưa được cài đặt"

        async def _op() -> Tuple[bool, str]:
            async with await create_using_usbmux(serial=udid, autopair=True) as ld:
                async with DiagnosticsService(ld) as diag:
                    await diag.restart()
            return True, "Đã gửi lệnh Reboot (pmd3)"

        try:
            return cls._run_coro(_op(), timeout=timeout)
        except Exception as exc:
            return False, f"pmd3 reboot error: {exc}"

    @classmethod
    def shutdown(cls, udid: str, timeout: float = 15.0) -> Tuple[bool, str]:
        if not HAS_PMD3:
            return False, "pymobiledevice3 chưa được cài đặt"

        async def _op() -> Tuple[bool, str]:
            async with await create_using_usbmux(serial=udid, autopair=True) as ld:
                async with DiagnosticsService(ld) as diag:
                    await diag.shutdown()
            return True, "Đã gửi lệnh Shutdown (pmd3)"

        try:
            return cls._run_coro(_op(), timeout=timeout)
        except Exception as exc:
            return False, f"pmd3 shutdown error: {exc}"

    @classmethod
    def uninstall_app(cls, udid: str, bundle_id: str, timeout: float = 45.0) -> Tuple[bool, str]:
        if not HAS_PMD3:
            return False, "pymobiledevice3 chưa được cài đặt"

        async def _op() -> Tuple[bool, str]:
            async with await create_using_usbmux(serial=udid, autopair=True) as ld:
                async with InstallationProxyService(ld) as inst:
                    await inst.uninstall(bundle_id)
            return True, f"Uninstalled {bundle_id} (pmd3)"

        try:
            return cls._run_coro(_op(), timeout=timeout)
        except Exception as exc:
            return False, f"pmd3 uninstall error: {exc}"

    @classmethod
    def run_backup(
        cls,
        udid: str,
        backup_dir: str,
        on_line: Optional[Callable[..., None]] = None,
    ) -> Tuple[int, List[str]]:
        if not HAS_PMD3:
            return -1, ["pymobiledevice3 chưa được cài đặt"]

        lines: List[str] = []
        last_pct = [-1]

        def _emit(msg: str, is_err: bool = False) -> None:
            lines.append(msg)
            if len(lines) > 200:
                lines.pop(0)
            if on_line:
                on_line(msg, is_err=is_err)

        def _on_prog(pct: Any) -> None:
            try:
                val = int(min(100, max(0, float(pct))))
            except (TypeError, ValueError):
                return
            if val != last_pct[0]:
                last_pct[0] = val
                _emit(f"Backup [pmd3] {val}%")

        async def _op() -> Tuple[int, List[str]]:
            _emit(f"⚡ [FALLBACK pmd3] Bắt đầu Backup (--full) -> {backup_dir}")
            async with await create_using_usbmux(serial=udid, autopair=True) as ld:
                async with Mobilebackup2Service(ld) as mb2:
                    await mb2.backup(
                        full=True,
                        backup_directory=str(backup_dir),
                        progress_callback=_on_prog,
                    )
            _emit("Backup [pmd3] 100%")
            _emit("Backup Successful (pmd3)")
            return 0, lines

        try:
            return cls._run_coro(_op(), dedicated_loop=True)
        except Exception as exc:
            _emit(f"pmd3 backup error: {exc}", is_err=True)
            return 1, lines

    @classmethod
    def run_restore(
        cls,
        udid: str,
        backup_dir: str,
        source: str,
        no_reboot: bool = False,
        on_line: Optional[Callable[..., None]] = None,
    ) -> Tuple[int, List[str]]:
        """Run MobileBackup2 restore preserving TIKTOOL PRO V4's required flags:
        ``system=True, settings=True, remove=True, skip_apps=True, copy=False``."""
        if not HAS_PMD3:
            return -1, ["pymobiledevice3 chưa được cài đặt"]

        lines: List[str] = []
        last_pct = [-1]

        def _emit(msg: str, is_err: bool = False) -> None:
            lines.append(msg)
            if len(lines) > 200:
                lines.pop(0)
            if on_line:
                on_line(msg, is_err=is_err)

        def _on_prog(pct: Any) -> None:
            try:
                val = int(min(100, max(0, float(pct))))
            except (TypeError, ValueError):
                return
            if val != last_pct[0]:
                last_pct[0] = val
                _emit(f"Restore [pmd3] {val}%")

        async def _op() -> Tuple[int, List[str]]:
            _emit(
                f"⚡ [FALLBACK pmd3] Bắt đầu Restore (--system --settings --remove --skip-apps"
                f"{' --no-reboot' if no_reboot else ''}): {source}"
            )
            async with await create_using_usbmux(serial=udid, autopair=True) as ld:
                async with Mobilebackup2Service(ld) as mb2:
                    await mb2.restore(
                        backup_directory=str(backup_dir),
                        system=True,
                        reboot=not no_reboot,
                        copy=False,
                        settings=True,
                        remove=True,
                        source=source,
                        skip_apps=True,
                        progress_callback=_on_prog,
                    )
            _emit("Restore [pmd3] 100%")
            _emit("Restore Successful (pmd3)")
            return 0, lines

        try:
            return cls._run_coro(_op(), dedicated_loop=True)
        except Exception as exc:
            _emit(f"pmd3 restore error: {exc}", is_err=True)
            return 1, lines
