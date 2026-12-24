import hashlib
import json
import os
import plistlib
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from tiktool_core import (  # noqa: E402
    APP_VERSION,
    LIBIMOBILE_VERSION,
    SOFTWARE_UPDATE_PREF_REL,
    WEBCLIP_SLOT_UUIDS,
    OperationRegistry,
    ProcessRunner,
    HourlyRestoreStats,
    backup_fingerprint,
    check_license_file,
    cleanup_owned_job,
    ensure_auto_ota_disabled_in_backup,
    load_concurrency,
    format_hourly_restore_history,
    hour_window,
    inject_webclips_into_backup,
    make_license_key,
    move_restored_backup,
    normalize_url,
    prepare_restore_in_place,
    repair_ipas_path,
    redact_log,
    restore_performance_rating,
    restore_star_rating,
    rollback_restore_info,
    transfer_backup_immutable,
    validate_license_key,
    validate_backup,
)


def make_backup(parent, name="1_iPhone", udid="OLD-UDID", include_status=True):
    backup = Path(parent, name)
    backup.mkdir(parents=True)
    with open(backup / "Info.plist", "wb") as stream:
        plistlib.dump(
            {
                "UniqueDeviceID": udid,
                "Product Version": "18.0",
                "Last Backup Date": "2026-09-04",
            },
            stream,
        )
    with open(backup / "Manifest.plist", "wb") as stream:
        plistlib.dump({"Version": "9.1"}, stream)
    (backup / "Manifest.db").write_bytes(b"sqlite-placeholder")
    data_dir = backup / "ab"
    data_dir.mkdir()
    (data_dir / "abcdef").write_bytes(b"valuable user data")
    if include_status:
        with open(backup / "Status.plist", "wb") as stream:
            plistlib.dump({"SnapshotState": "Finished", "IsFullBackup": True}, stream)
    return str(backup)


def read_udid(backup):
    with open(Path(backup, "Info.plist"), "rb") as stream:
        return plistlib.load(stream)["UniqueDeviceID"]


class BackupSafetyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.store_a = self.root / "store_a"
        self.store_b = self.root / "store_b"
        self.store_a.mkdir()
        self.store_b.mkdir()

    def tearDown(self):
        self.temp.cleanup()

    def test_missing_status_is_rejected_without_creating_it(self):
        """Catches validators that mutate an incomplete backup to make it look valid."""
        backup = make_backup(self.store_a, include_status=False)

        ok, errors = validate_backup(backup)

        self.assertFalse(ok)
        self.assertIn("Status.plist", " ".join(errors))
        self.assertFalse(Path(backup, "Status.plist").exists())

    def test_non_finished_status_is_rejected(self):
        """Catches acceptance of interrupted backups whose snapshot never finished."""
        backup = make_backup(self.store_a)
        with open(Path(backup, "Status.plist"), "wb") as stream:
            plistlib.dump({"SnapshotState": "Uploading"}, stream)

        ok, errors = validate_backup(backup)

        self.assertFalse(ok)
        self.assertIn("not finished", " ".join(errors).lower())

    def test_zero_filled_or_corrupt_info_plist_is_rejected(self):
        """Catches zero-byte or corrupt Info.plist silently passing backup validation."""
        backup = make_backup(self.store_a)
        Path(backup, "Info.plist").write_bytes(b"\x00" * 4096)

        ok, errors = validate_backup(backup)

        self.assertFalse(ok)
        self.assertIn("Info.plist", " ".join(errors))
        self.assertIn("zero-filled", " ".join(errors).lower())

        Path(backup, "Info.plist").write_bytes(b"not-a-valid-plist")
        ok_bad, errors_bad = validate_backup(backup)
        self.assertFalse(ok_bad)
        self.assertIn("Invalid Info.plist", " ".join(errors_bad))

    def test_restore_preparation_flushes_info_plist_to_disk_before_replace(self):
        """Catches atomic replace without fsync leaving zero-filled Info.plist after crash."""
        backup = make_backup(self.store_a, udid="ORIGINAL-UDID")
        with patch("tiktool_core.os.fsync") as fsync_mock:
            prepare_restore_in_place(backup, "TARGET-UDID")
        self.assertEqual(1, fsync_mock.call_count)
        self.assertEqual("TARGET-UDID", read_udid(backup))

    def test_restore_preparation_stamps_udid_without_copying_the_backup(self):
        """Catches preparation copying or rewriting payload files instead of Info.plist."""
        backup = make_backup(self.store_a, udid="ORIGINAL-UDID")
        payload = Path(backup, "ab", "abcdef")
        payload_before = payload.read_bytes()

        original = prepare_restore_in_place(backup, "TARGET-UDID")

        self.assertEqual("TARGET-UDID", read_udid(backup))
        self.assertEqual(payload_before, payload.read_bytes())
        self.assertEqual([], list(Path(self.store_a, ".tiktool_work").glob("*"))
                         if Path(self.store_a, ".tiktool_work").exists() else [])
        self.assertEqual("ORIGINAL-UDID", plistlib.loads(original)["UniqueDeviceID"])

    def test_failed_restore_rolls_back_the_source_udid(self):
        """Catches a failed restore leaving a foreign UDID inside the stored backup."""
        backup = make_backup(self.store_a, udid="ORIGINAL-UDID")
        before = backup_fingerprint(backup)

        original = prepare_restore_in_place(backup, "TARGET-UDID")
        rollback_restore_info(backup, original)

        self.assertEqual("ORIGINAL-UDID", read_udid(backup))
        self.assertEqual(before, backup_fingerprint(backup))

    def test_restore_preparation_rejects_an_unfinished_backup(self):
        """Catches restore starting on a backup whose snapshot never finished."""
        backup = make_backup(self.store_a, include_status=False)

        with self.assertRaises(ValueError):
            prepare_restore_in_place(backup, "TARGET-UDID")

    def test_cleanup_rejects_a_real_backup_path(self):
        """Catches broad cleanup code that can recursively delete user backups."""
        backup = make_backup(self.store_a)

        with self.assertRaises(ValueError):
            cleanup_owned_job(backup)

        self.assertTrue(Path(backup, "ab", "abcdef").is_file())

    def test_transfer_preserves_every_file_byte(self):
        """Catches transfers that silently alter backup contents."""
        backup = make_backup(self.store_a)
        before = backup_fingerprint(backup)

        destination = transfer_backup_immutable(backup, str(self.store_b))

        self.assertFalse(os.path.exists(backup))
        self.assertEqual(before, backup_fingerprint(destination))
        self.assertTrue(Path(destination, "ab", "abcdef").is_file())

    def test_source_and_destination_stores_must_differ(self):
        """Catches same-store transfers that report success without moving inventory."""
        backup = make_backup(self.store_a)

        with self.assertRaises(ValueError):
            transfer_backup_immutable(backup, str(self.store_a))

        self.assertTrue(os.path.isdir(backup))

    def test_restored_move_keeps_existing_destinations_and_uses_unique_name(self):
        source = make_backup(self.store_a)
        existing = make_backup(self.store_b, udid="EXISTING-UDID")
        suffix = datetime.now().strftime("%Y%m%d_%H%M%S")
        occupied = make_backup(self.store_b, name=f"1_iPhone_{suffix}", udid="SECOND-UDID")

        destination = move_restored_backup(source, str(self.store_b))

        self.assertFalse(os.path.exists(source))
        self.assertNotIn(destination, (existing, occupied))
        self.assertEqual("OLD-UDID", read_udid(destination))
        self.assertEqual("EXISTING-UDID", read_udid(existing))
        self.assertEqual("SECOND-UDID", read_udid(occupied))

    def test_restored_move_permission_error_keeps_source(self):
        source = make_backup(self.store_a)
        with patch("tiktool_core.os.rename", side_effect=PermissionError("access denied")), patch(
            "tiktool_core.time.sleep"
        ) as pause:
            with self.assertRaises(PermissionError):
                move_restored_backup(source, str(self.store_b))
        self.assertEqual(9, pause.call_count)
        self.assertEqual("OLD-UDID", read_udid(source))

    def test_restored_move_recovers_after_temporary_access_denied(self):
        source = make_backup(self.store_a)
        real_rename = os.rename
        calls = []

        def rename_after_lock(src, dst):
            calls.append(dst)
            if len(calls) == 1:
                raise PermissionError("file temporarily in use")
            return real_rename(src, dst)

        with patch("tiktool_core.os.rename", side_effect=rename_after_lock), patch(
            "tiktool_core.time.sleep"
        ) as pause:
            destination = move_restored_backup(source, str(self.store_b))
        self.assertEqual(1, pause.call_count)
        self.assertEqual("OLD-UDID", read_udid(destination))
        self.assertFalse(os.path.exists(source))

    def test_cross_volume_move_retries_raced_destination_without_deleting_it(self):
        source = make_backup(self.store_a)
        real_rename = os.rename
        raced = []

        def rename_with_collision(src, dst):
            if not raced:
                Path(dst).mkdir()
                raced.append(dst)
                raise FileExistsError(dst)
            return real_rename(src, dst)

        with patch("tiktool_core._same_volume", return_value=False), patch(
            "tiktool_core.os.rename", side_effect=rename_with_collision
        ):
            destination = move_restored_backup(source, str(self.store_b))

        self.assertTrue(Path(raced[0]).is_dir())
        self.assertNotEqual(raced[0], destination)
        self.assertEqual("OLD-UDID", read_udid(destination))
        self.assertFalse(os.path.exists(source))

    def test_restore_prepare_permission_error_keeps_original_info_and_cleans_temp(self):
        source = make_backup(self.store_a)
        original = Path(source, "Info.plist").read_bytes()
        with patch("tiktool_core.os.replace", side_effect=PermissionError("access denied")):
            with self.assertRaisesRegex(PermissionError, "quyền Modify"):
                prepare_restore_in_place(source, "NEW-UDID")
        self.assertEqual(original, Path(source, "Info.plist").read_bytes())
        self.assertEqual([], list(Path(source).glob("Info.plist.*.tmp")))


class RegistryConfigTests(unittest.TestCase):
    def test_registry_rejects_overlap_and_tracks_transition(self):
        """Catches duplicate device workers and untracked restore-to-activate gaps."""
        registry = OperationRegistry()

        self.assertTrue(registry.begin("u1", "restore"))
        self.assertFalse(registry.begin("u1", "backup"))
        self.assertTrue(registry.transition("u1", "restore", "auto_activate"))
        self.assertEqual({"u1": "auto_activate"}, registry.snapshot())
        registry.end("u1", "auto_activate")
        self.assertEqual({}, registry.snapshot())

    def test_registry_does_not_end_a_different_owner(self):
        """Catches an old worker clearing the busy state of a newer operation."""
        registry = OperationRegistry()
        registry.begin("u1", "restore")

        registry.end("u1", "backup")

        self.assertEqual({"u1": "restore"}, registry.snapshot())

    def test_concurrency_reads_configured_value_and_clamps_extremes(self):
        """Catches the hard-coded twenty-worker USB overload regression."""
        with tempfile.TemporaryDirectory() as temp_dir:
            config = Path(temp_dir, "apps_config.json")
            config.write_text(json.dumps({"threads": 4}), encoding="utf-8")
            self.assertEqual(4, load_concurrency(str(config)))
            config.write_text(json.dumps({"threads": 999}), encoding="utf-8")
            self.assertEqual(32, load_concurrency(str(config)))
            config.write_text(json.dumps({"threads": 0}), encoding="utf-8")
            self.assertEqual(1, load_concurrency(str(config)))


class HourlyRestoreStatsTests(unittest.TestCase):
    def test_rating_uses_the_approved_hourly_thresholds(self):
        """Catches boundary mistakes that assign a production count to the wrong tier."""
        cases = (
            (0, "Chưa đạt"),
            (129, "Chưa đạt"),
            (130, "Đạt"),
            (149, "Đạt"),
            (150, "Khá"),
            (169, "Khá"),
            (170, "Tốt"),
            (189, "Tốt"),
            (190, "Rất tốt"),
            (209, "Rất tốt"),
            (210, "Xuất sắc"),
            (280, "Xuất sắc"),
        )

        for count, expected in cases:
            with self.subTest(count=count):
                self.assertEqual(expected, restore_performance_rating(count))

    def test_star_rating_replaces_pressure_labels_with_one_to_five_stars(self):
        """Catches the compact UI showing a harsh text label or the wrong star tier."""
        cases = (
            (0, "★☆☆☆☆"),
            (129, "★☆☆☆☆"),
            (130, "★★☆☆☆"),
            (149, "★★☆☆☆"),
            (150, "★★★☆☆"),
            (169, "★★★☆☆"),
            (170, "★★★★☆"),
            (189, "★★★★☆"),
            (190, "★★★★★"),
            (210, "★★★★★"),
        )

        for count, expected in cases:
            with self.subTest(count=count):
                self.assertEqual(expected, restore_star_rating(count))

    def test_records_restore_in_fixed_clock_hour_buckets(self):
        """Catches rolling-window logic or an hour change overwriting the previous hour."""
        stats = HourlyRestoreStats("2026-09-08", {})

        self.assertEqual(1, stats.record(datetime(2026, 9, 8, 10, 59, 59)))
        self.assertEqual(2, stats.record(datetime(2026, 9, 8, 10, 59, 59)))
        self.assertEqual(1, stats.record(datetime(2026, 9, 8, 11, 0, 0)))

        self.assertEqual({"10": 2, "11": 1}, stats.snapshot())
        self.assertEqual(("11", "11:00–11:59"), hour_window(datetime(2026, 9, 8, 11, 0)))

    def test_previous_day_hourly_counts_are_discarded(self):
        """Catches yesterday's hourly production leaking into today's evaluation."""
        stats = HourlyRestoreStats("2026-09-07", {"23": 125})

        self.assertEqual(0, stats.current_count(datetime(2026, 9, 8, 0, 5)))
        self.assertEqual({}, stats.snapshot())
        self.assertEqual("2026-09-08", stats.date)

    def test_history_lists_completed_hour_buckets_in_time_order(self):
        """Catches saved hourly results being inaccessible or sorted lexicographically wrong."""
        history = format_hourly_restore_history({"14": 210, "09": 120, "10": 130})

        self.assertEqual(
            "09:00–09:59  •  120 máy  •  CHƯA ĐẠT\n"
            "10:00–10:59  •  130 máy  •  ĐẠT\n"
            "14:00–14:59  •  210 máy  •  XUẤT SẮC",
            history,
        )


class SettingsLicenseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base_dir = Path(self.temp.name, "app")
        self.base_dir.mkdir()
        (self.base_dir / "ipas").mkdir()

    def tearDown(self):
        self.temp.cleanup()

    def test_explicit_https_fun_url_is_not_downgraded(self):
        """Catches transport-security code that converts HTTPS to HTTP."""
        self.assertEqual(
            "https://example.fun/path",
            normalize_url("https://example.fun/path"),
        )
        self.assertEqual("https://example.fun", normalize_url("example.fun"))

    def test_missing_ipa_path_falls_back_to_bundled_directory(self):
        """Catches stale machine-specific IPA paths surviving startup."""
        settings = {"ipasDir": str(self.base_dir / "missing")}

        changed = repair_ipas_path(settings, str(self.base_dir))

        self.assertTrue(changed)
        self.assertEqual(str(self.base_dir / "ipas"), settings["ipasDir"])

    def test_license_key_is_bound_to_exact_machine_fingerprint(self):
        """Catches the application treating every installation as licensed."""
        key = make_license_key("machine-A")

        self.assertTrue(validate_license_key(key, "machine-A"))
        self.assertFalse(validate_license_key(key, "machine-B"))

    def test_license_file_accepts_valid_key_and_rejects_invalid_key(self):
        """Catches license.json being ignored or compared unsafely."""
        license_path = self.base_dir / "license.json"
        license_path.write_text(
            json.dumps({"key": make_license_key("machine-A")}),
            encoding="utf-8",
        )
        self.assertTrue(check_license_file(str(license_path), "machine-A"))
        license_path.write_text(json.dumps({"key": "invalid"}), encoding="utf-8")
        self.assertFalse(check_license_file(str(license_path), "machine-A"))

    def test_durable_log_redacts_license_keys(self):
        """Catches accidental persistence of machine-bound activation secrets."""
        message = "license=IPTP-abcdefghijklmnopqrstuvwxyz012345"

        redacted = redact_log(message)

        self.assertNotIn("IPTP-", redacted)
        self.assertIn("[REDACTED-LICENSE]", redacted)


class ProcessRunnerTests(unittest.TestCase):
    def setUp(self):
        self.runner = ProcessRunner()

    def tearDown(self):
        self.runner.terminate_all()

    def test_capture_timeout_terminates_and_unregisters_process(self):
        """Catches external tools hanging forever outside close protection."""
        result = self.runner.run_capture(
            [sys.executable, "-c", "import time; time.sleep(2)"],
            timeout=0.1,
        )

        self.assertTrue(result.timed_out)
        self.assertNotEqual(0, result.returncode)
        self.assertEqual({}, self.runner.active_snapshot())

    def test_capture_timeout_never_waits_unbounded_for_output_pipe(self):
        """Catches timeout cleanup hanging forever when a child keeps the output pipe open."""
        class OutputPipe:
            def __init__(self):
                self.closed = False

            def close(self):
                self.closed = True

        class StuckProcess:
            pid = 12345
            returncode = None

            def __init__(self):
                self.stdout = OutputPipe()
                self.calls = 0

            def communicate(self, timeout=None):
                self.calls += 1
                raise subprocess.TimeoutExpired("fake", timeout)

        process = StuckProcess()
        with patch.object(self.runner, "_start", return_value=process), patch.object(
            self.runner, "_stop_process"
        ) as stop_process:
            result = self.runner.run_capture(["fake.exe"], timeout=0.1)

        self.assertTrue(result.timed_out)
        self.assertEqual(2, process.calls)
        self.assertEqual(2, stop_process.call_count)
        self.assertTrue(process.stdout.closed)
        self.assertEqual({}, self.runner.active_snapshot())

    def test_stream_preserves_unterminated_final_output_line(self):
        """Catches the final subprocess error disappearing without a newline."""
        seen = []

        result = self.runner.run_stream(
            [sys.executable, "-c", "print('tail', end='')"],
            lambda line, is_err=False: seen.append((line, is_err)),
            timeout=2,
        )

        self.assertEqual(0, result.returncode)
        self.assertEqual(("tail",), result.lines)
        self.assertEqual([("tail", False)], seen)
        self.assertEqual({}, self.runner.active_snapshot())

    def test_stream_cancellation_reaps_child_and_cannot_report_success(self):
        result = self.runner.run_stream(
            [sys.executable, "-c", "import time; time.sleep(60)"],
            timeout=90, cancel_check=lambda: "device disconnected",
        )
        self.assertFalse(result.ok)
        self.assertNotEqual(0, result.returncode)
        self.assertEqual("device disconnected", result.error)
        self.assertEqual({}, self.runner.active_snapshot())

    def test_stream_marks_error_lines(self):
        """Catches streamed failure text being presented as a normal success line."""
        seen = []

        self.runner.run_stream(
            [sys.executable, "-c", "print('operation failed')"],
            lambda line, is_err=False: seen.append((line, is_err)),
            timeout=2,
        )

        self.assertEqual([("operation failed", True)], seen)

    def test_stream_strips_ansi_escape_codes(self):
        """Catches VT100 / ANSI escape sequences from modern CLI tools corrupting log stream."""
        seen = []

        self.runner.run_stream(
            [sys.executable, "-c", "import sys; sys.stdout.write('\\x1b[2K\\x1b[1GBackup [######] 21%\\n')"],
            lambda line, is_err=False: seen.append((line, is_err)),
            timeout=2,
        )

        self.assertEqual([("Backup [######] 21%", False)], seen)

    def test_app_version(self):
        """Verifies that APP_VERSION and LIBIMOBILE_VERSION are defined and follow semantic versioning."""
        self.assertIsInstance(APP_VERSION, str)
        self.assertTrue(len(APP_VERSION) > 0)
        parts = APP_VERSION.split(".")
        self.assertTrue(len(parts) >= 3)
        self.assertTrue(all(p.isdigit() for p in parts[:3]))

        self.assertIsInstance(LIBIMOBILE_VERSION, str)
        self.assertTrue(len(LIBIMOBILE_VERSION) > 0)
        lib_parts = LIBIMOBILE_VERSION.split(".")
        self.assertTrue(len(lib_parts) >= 3)
        self.assertTrue(all(p.isdigit() for p in lib_parts[:3]))

    def test_inject_webclips_into_backup_updates_manifest_and_iconstate(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            bk = Path(make_backup(tmpdir, name="1_iPhone", udid="UDID-WC"))
            (bk / "Manifest.db").unlink(missing_ok=True)
            conn = sqlite3.connect(str(bk / "Manifest.db"))
            try:
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS Files (fileID TEXT PRIMARY KEY, domain TEXT, relativePath TEXT, flags INTEGER, file BLOB)"
                )
                istate_rel = "Library/SpringBoard/IconState.plist"
                istate_fid = hashlib.sha1(f"HomeDomain-{istate_rel}".encode("utf-8")).hexdigest()
                istate_bytes = plistlib.dumps(
                    {"iconLists": [["com.apple.weather", "com.ss.iphone.ugc.tiktok.lite"]]},
                    fmt=plistlib.FMT_BINARY,
                )
                (bk / istate_fid[:2]).mkdir(parents=True, exist_ok=True)
                (bk / istate_fid[:2] / istate_fid).write_bytes(istate_bytes)
                conn.execute(
                    "INSERT OR REPLACE INTO Files (fileID, domain, relativePath, flags, file) VALUES (?, ?, ?, ?, ?)",
                    (istate_fid, "HomeDomain", istate_rel, 1, sqlite3.Binary(b"placeholder")),
                )
                conn.commit()
            finally:
                conn.close()

            clips = [("LINKM.SITE", "https://linkm.site/"), ("SMS.GHICHU.DEV", "https://sms.ghichu.dev/")]
            injected = inject_webclips_into_backup(bk, clips)
            self.assertEqual(clips, injected)

            conn = sqlite3.connect(str(bk / "Manifest.db"))
            try:
                for idx, (label, url) in enumerate(clips):
                    uid = WEBCLIP_SLOT_UUIDS[idx]
                    info_rel = f"Library/WebClips/{uid}.webclip/Info.plist"
                    info_fid = hashlib.sha1(f"HomeDomain-{info_rel}".encode("utf-8")).hexdigest()
                    info_fp = bk / info_fid[:2] / info_fid
                    self.assertTrue(info_fp.is_file())
                    raw = info_fp.read_bytes()
                    pl = plistlib.loads(raw)
                    self.assertEqual(label, pl["Title"])
                    self.assertEqual(url, pl["URL"])

                    row = conn.execute("SELECT file FROM Files WHERE fileID = ?", (info_fid,)).fetchone()
                    self.assertIsNotNone(row)
                    meta = plistlib.loads(row[0])["$objects"][1]
                    self.assertEqual(len(raw), meta["Size"])
                    dig_idx = meta["Digest"].data
                    self.assertEqual(hashlib.sha1(raw).digest(), plistlib.loads(row[0])["$objects"][dig_idx])

                    icon_rel = f"Library/WebClips/{uid}.webclip/icon.png"
                    icon_fid = hashlib.sha1(f"HomeDomain-{icon_rel}".encode("utf-8")).hexdigest()
                    icon_fp = bk / icon_fid[:2] / icon_fid
                    self.assertTrue(icon_fp.is_file())
                    self.assertTrue(icon_fp.read_bytes().startswith(b"\x89PNG"))

                updated_istate = plistlib.loads((bk / istate_fid[:2] / istate_fid).read_bytes())
                self.assertIn(WEBCLIP_SLOT_UUIDS[0], updated_istate["iconLists"][0])
                self.assertIn(WEBCLIP_SLOT_UUIDS[1], updated_istate["iconLists"][0])
            finally:
                conn.close()

            # Re-injecting only 1 link must remove slot 2 cleanly from Manifest.db, disk, and IconState.plist
            inject_webclips_into_backup(bk, [("LINKM.SITE", "https://linkm.site/")])
            conn = sqlite3.connect(str(bk / "Manifest.db"))
            try:
                slot2_rows = conn.execute(
                    "SELECT COUNT(*) FROM Files WHERE relativePath LIKE ?",
                    (f"Library/WebClips/{WEBCLIP_SLOT_UUIDS[1]}.webclip%",),
                ).fetchone()[0]
                self.assertEqual(0, slot2_rows)
                slot2_info_fid = hashlib.sha1(
                    f"HomeDomain-Library/WebClips/{WEBCLIP_SLOT_UUIDS[1]}.webclip/Info.plist".encode("utf-8")
                ).hexdigest()
                self.assertFalse((bk / slot2_info_fid[:2] / slot2_info_fid).exists())
                updated_istate = plistlib.loads((bk / istate_fid[:2] / istate_fid).read_bytes())
                self.assertIn(WEBCLIP_SLOT_UUIDS[0], updated_istate["iconLists"][0])
                self.assertNotIn(WEBCLIP_SLOT_UUIDS[1], updated_istate["iconLists"][0])
            finally:
                conn.close()

    def test_ensure_auto_ota_disabled_in_backup_patches_once_and_skips_next_time(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            stub_bk = Path(make_backup(tmpdir, name="1_stub", udid="UDID-STUB"))
            self.assertFalse(ensure_auto_ota_disabled_in_backup(stub_bk))

            bk = Path(make_backup(tmpdir, name="2_real", udid="UDID-REAL"))
            (bk / "Manifest.db").unlink(missing_ok=True)
            su_fid = hashlib.sha1(f"HomeDomain-{SOFTWARE_UPDATE_PREF_REL}".encode("utf-8")).hexdigest()
            su_fp = bk / su_fid[:2] / su_fid
            su_fp.parent.mkdir(parents=True, exist_ok=True)
            init_bytes = plistlib.dumps({"SUAutomaticUpdateV2Enabled": False}, fmt=plistlib.FMT_BINARY)
            su_fp.write_bytes(init_bytes)

            conn = sqlite3.connect(str(bk / "Manifest.db"))
            try:
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS Files (fileID TEXT PRIMARY KEY, domain TEXT, relativePath TEXT, flags INTEGER, file BLOB)"
                )
                conn.execute(
                    "INSERT INTO Files (fileID, domain, relativePath, flags, file) VALUES (?, ?, ?, ?, ?)",
                    (su_fid, "HomeDomain", SOFTWARE_UPDATE_PREF_REL, 1, sqlite3.Binary(b"")),
                )
                conn.commit()
            finally:
                conn.close()

            # First run must patch all 4 keys and update Manifest.db metadata
            self.assertTrue(ensure_auto_ota_disabled_in_backup(bk))
            patched_bytes = su_fp.read_bytes()
            patched_pl = plistlib.loads(patched_bytes)
            for k in (
                "SUAutomaticDownloadEnabled",
                "SUAutomaticUpdateV2Enabled",
                "SUAutomaticUpdateEnabled",
                "SUAutoInstallSystemDataFiles",
            ):
                self.assertIs(patched_pl.get(k), False)

            conn = sqlite3.connect(str(bk / "Manifest.db"))
            try:
                row = conn.execute("SELECT file FROM Files WHERE fileID = ?", (su_fid,)).fetchone()
                meta = plistlib.loads(row[0])["$objects"][1]
                self.assertEqual(len(patched_bytes), meta["Size"])
                dig_idx = meta["Digest"].data
                self.assertEqual(hashlib.sha1(patched_bytes).digest(), plistlib.loads(row[0])["$objects"][dig_idx])
            finally:
                conn.close()

            mtime_before = su_fp.stat().st_mtime_ns
            # Second run must skip immediately and return False without rewriting
            self.assertFalse(ensure_auto_ota_disabled_in_backup(bk))
            self.assertEqual(mtime_before, su_fp.stat().st_mtime_ns)

    def test_inject_webclips_into_backup_skips_disk_writes_when_already_up_to_date(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            bk = Path(make_backup(tmpdir, name="1_idempotent", udid="UDID-IDEM"))
            (bk / "Manifest.db").unlink(missing_ok=True)
            conn = sqlite3.connect(str(bk / "Manifest.db"))
            try:
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS Files (fileID TEXT PRIMARY KEY, domain TEXT, relativePath TEXT, flags INTEGER, file BLOB)"
                )
                istate_rel = "Library/SpringBoard/IconState.plist"
                istate_fid = hashlib.sha1(f"HomeDomain-{istate_rel}".encode("utf-8")).hexdigest()
                istate_bytes = plistlib.dumps(
                    {"iconLists": [["com.apple.weather", "com.ss.iphone.ugc.tiktok.lite"]]},
                    fmt=plistlib.FMT_BINARY,
                )
                (bk / istate_fid[:2]).mkdir(parents=True, exist_ok=True)
                (bk / istate_fid[:2] / istate_fid).write_bytes(istate_bytes)
                conn.execute(
                    "INSERT OR REPLACE INTO Files (fileID, domain, relativePath, flags, file) VALUES (?, ?, ?, ?, ?)",
                    (istate_fid, "HomeDomain", istate_rel, 1, sqlite3.Binary(b"placeholder")),
                )
                conn.commit()
            finally:
                conn.close()

            clips = [("LINKM.SITE", "https://linkm.site/"), ("SMS.GHICHU.DEV", "https://sms.ghichu.dev/")]
            self.assertEqual(clips, inject_webclips_into_backup(bk, clips))

            # Repeat call with identical clips must short-circuit with zero blob writes
            with patch("tiktool_core._write_backup_blob") as write_mock:
                again = inject_webclips_into_backup(bk, clips)
            self.assertEqual(clips, again)
            write_mock.assert_not_called()

            # Changing URL must bypass fast-path and rewrite Info.plist + Manifest.db
            changed = [("LINKM.SITE", "https://new-linkm.site/"), ("SMS.GHICHU.DEV", "https://sms.ghichu.dev/")]
            self.assertEqual(changed, inject_webclips_into_backup(bk, changed))
            info_rel = f"Library/WebClips/{WEBCLIP_SLOT_UUIDS[0]}.webclip/Info.plist"
            info_fid = hashlib.sha1(f"HomeDomain-{info_rel}".encode("utf-8")).hexdigest()
            pl = plistlib.loads((bk / info_fid[:2] / info_fid).read_bytes())
            self.assertEqual("https://new-linkm.site/", pl["URL"])


if __name__ == "__main__":
    unittest.main()
