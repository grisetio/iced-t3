"""Filesystem, crash recovery, coordination, and CLI tests for t3-reconcile."""

from __future__ import annotations

import hashlib
import json
import os
import select
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import closing, contextmanager
from pathlib import Path

from reconciler.errors import LockError, PathSafetyError, RecoveryError, ValidationError
from reconciler.locking import ProfileLock
from reconciler.reconcile import apply_manifest

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "manifest" / "examples"
MINIMAL = EXAMPLES / "minimal-compiled.json"
FULL = EXAMPLES / "full-compiled.json"
BIN = os.environ.get("T3_RECONCILE_BIN")
if BIN and os.sep in BIN:
    BIN = str(Path(BIN).absolute())
CLI = [BIN] if BIN else [sys.executable, "-m", "reconciler"]

LOCK = ".iced-t3.lock"
LEDGER = ".iced-t3-ledger.json"
JOURNAL = ".iced-t3-commit.json"
LEGACY = ".nix-defaults-seeded.json"
SERVER = "settings.json"
DESKTOP = "desktop-settings.json"
CLIENT = "client-settings.json"
KEYS = "keybindings.json"
THEME = "themes/frost.json"
THEME_BYTES = b'{"name": "Frost", "accent": "#456abc"}\n'
SEED_ID = "server.sidebarAutoSettleAfterDays"
MIGRATION_ID = "import-legacy-nix-defaults"


def read_json(path):
    return json.loads(path.read_bytes())


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def snapshot(root):
    """Include stages, directories and inode identity. Never open links or FIFOs."""
    entries = {}
    for path in (root, *root.rglob("*")):
        info = path.lstat()
        data = None
        if stat.S_ISREG(info.st_mode):
            data = path.read_bytes()
        elif stat.S_ISLNK(info.st_mode):
            data = os.readlink(path)
        entries[str(path.relative_to(root))] = (
            info.st_ino,
            info.st_mode,
            info.st_mtime_ns,
            data,
        )
    return entries


@contextmanager
def running(command, *, cwd=None):
    """Bound the lifetime of a child even when an assertion fails mid-handshake."""
    with subprocess.Popen(
        command,
        cwd=cwd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    ) as proc:
        try:
            yield proc
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()


class InjectedCrash(Exception):
    pass


class ProfileCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).absolute()
        self.state = self.root / "profile"
        self.db = self.root / "server-owner.sqlite"
        self.manifest = FULL
        # A packaged CLI must find its own modules, not import the source checkout.
        self.cwd = self.root if BIN else ROOT

    def save_manifest(self, manifest):
        self.manifest = self.root / "compiled.json"
        write_json(self.manifest, manifest)

    def themed(self, mode="default", data=THEME_BYTES):
        source = self.root / "frost.json"
        source.write_bytes(data)
        manifest = read_json(FULL)
        manifest["themes"]["frost"] = {
            "mode": mode,
            "sourcePath": str(source),
            "contentHash": "sha256:" + digest(data),
        }
        return manifest

    def read(self, name):
        return read_json(self.state / name)

    def write(self, name, value):
        write_json(self.state / name, value)

    def apply(self, **kwargs):
        return apply_manifest(self.state, self.manifest, **kwargs)

    def command(self, command, *args):
        return [*CLI, command, "--state-dir", self.state, "--manifest", self.manifest, *args]

    def cli(self, command, *args, code=0, timeout=10):
        proc = subprocess.run(
            self.command(command, *args),
            cwd=self.cwd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        self.assertEqual(proc.returncode, code, (proc.stdout, proc.stderr))
        if code:
            self.assertEqual(proc.stdout, "")
            self.assertIn("t3-reconcile:", proc.stderr)
            self.assertNotIn("Traceback", proc.stderr)
        return proc

    def crash(self, checkpoint, **kwargs):
        seen = []

        def hook(name):
            seen.append(name)
            if name == checkpoint:
                raise InjectedCrash

        with self.assertRaises(InjectedCrash, msg=f"missed {checkpoint}"):
            self.apply(crash_hook=hook, **kwargs)
        return seen

    def assert_clean(self):
        self.assertFalse((self.state / JOURNAL).exists())
        self.assertEqual(list(self.state.rglob(".iced-t3-stage.*")), [])
        self.assertEqual(list(self.state.rglob(".iced-t3-commit.*")), [])

    def assert_modes(self, expected):
        for name, mode in expected.items():
            with self.subTest(path=name):
                info = (self.state / name).lstat()
                kind = stat.S_ISDIR if name in (".", "themes") else stat.S_ISREG
                self.assertTrue(kind(info.st_mode))
                self.assertEqual(oct(stat.S_IMODE(info.st_mode)), oct(mode))

    def assert_rejected(self, error, code):
        before = snapshot(self.root)
        with self.assertRaises(error):
            self.apply()
        self.assertEqual(snapshot(self.root), before)
        self.cli("apply", code=code)
        self.assertEqual(snapshot(self.root), before)

    def make_db(self):
        with closing(sqlite3.connect(self.db)) as conn:
            conn.execute("CREATE TABLE marker(value TEXT)")
            conn.execute("INSERT INTO marker VALUES ('untouched')")
            conn.commit()
        return self.db.read_bytes()


class TransactionCase(ProfileCase):
    def setUp(self):
        super().setUp()
        manifest = self.themed(mode="enforce")
        # Give the first rename a known, nonempty before-state and leave several
        # other targets pending. The golden example itself orders client first.
        targets = manifest["targets"]
        server = targets.pop("serverSettings")
        manifest["targets"] = {"serverSettings": server, **targets}
        manifest["migrations"][0]["params"]["deleteAfterImport"] = True
        self.save_manifest(manifest)
        self.write(SERVER, {"unmanaged": 42})
        self.write(DESKTOP, {})
        self.write(CLIENT, {})
        self.write(KEYS, [])
        self.write(LEGACY, ["oldSetting"])
        self.originals = {
            name: (self.state / name).read_bytes()
            for name in (SERVER, DESKTOP, CLIENT, KEYS, LEGACY)
        }

    def assert_originals(self, *except_names):
        for name, data in self.originals.items():
            if name not in except_names:
                self.assertEqual((self.state / name).read_bytes(), data, name)
        self.assertFalse((self.state / THEME).exists())
        self.assertFalse((self.state / LEDGER).exists())

    def assert_published(self, entry):
        path = self.state / entry["relativePath"]
        self.assertEqual(digest(path.read_bytes()), entry["afterSha256"], path)
        self.assertFalse((self.state / entry["stagedRelativePath"]).exists())
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), int(entry["permissions"], 8))

    def assert_roll_forward(self):
        journal = self.read(JOURNAL)
        result = self.apply()
        self.assertTrue(result.recovered)
        # A fresh plan must not have to repair anything missed by recovery.
        self.assertFalse(result.has_changes)
        for entry in [*journal["replacements"], journal["ledger"]]:
            self.assert_published(entry)
        for entry in journal["removals"]:
            self.assertFalse((self.state / entry["relativePath"]).exists())
        self.assert_clean()
        before = snapshot(self.state)
        repeat = self.apply()
        self.assertFalse(repeat.recovered)
        self.assertFalse(repeat.has_changes)
        self.assertEqual(snapshot(self.state), before)

    def retire_theme(self, checkpoint):
        self.apply()
        self.manifest = MINIMAL
        self.crash(checkpoint)
        (removal,) = self.read(JOURNAL)["removals"]
        self.assertEqual((removal["relativePath"], removal["phase"]), (THEME, "beforeLedger"))


class CrashRecoveryTests(TransactionCase):
    def test_after_stage_files_cleans_only_orphans(self):
        files = ["notes.tmp", "settings.json.tmp", "themes/custom.tmp"]
        for name in files:
            self.write(name, {"leave": name})
        self.crash("after_stage_files")
        self.assertFalse((self.state / JOURNAL).exists())
        self.assert_originals()
        stages = list(self.state.rglob(".iced-t3-stage.*"))
        self.assertEqual(len(stages), 6)
        self.assertIn(self.state / "themes", {p.parent for p in stages})
        before = snapshot(self.state)
        result = self.apply()
        self.assertFalse(result.recovered)
        self.assertTrue(result.has_changes)
        self.assert_clean()
        after = snapshot(self.state)
        for name in files:
            self.assertEqual(after[name], before[name])
        self.assertEqual(self.read(SERVER)["unmanaged"], 42)

    def test_after_journal_write_stages_every_file_before_first_rename(self):
        self.crash("after_journal_write")
        self.assert_originals()
        journal = self.read(JOURNAL)
        self.assert_modes({JOURNAL: 0o600})
        self.assertEqual(
            {e["relativePath"] for e in journal["replacements"]},
            {SERVER, DESKTOP, CLIENT, KEYS, THEME},
        )
        for entry in [*journal["replacements"], journal["ledger"]]:
            path = self.state / entry["stagedRelativePath"]
            self.assertEqual(path.parent, (self.state / entry["relativePath"]).parent)
            self.assertEqual(digest(path.read_bytes()), entry["afterSha256"])
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), int(entry["permissions"], 8))
        self.assert_roll_forward()
        self.assertEqual((self.state / THEME).read_bytes(), THEME_BYTES)
        self.assertEqual(self.read(LEDGER)["legacySeeded"], [["serverSettings", ["oldSetting"]]])

    def test_partial_target_replace_resumes_at_next_target(self):
        self.crash("after_replace:settings.json")
        self.assert_originals(SERVER)
        first = self.read(JOURNAL)["replacements"][0]
        self.assertEqual(first["relativePath"], SERVER)
        self.assert_published(first)
        self.assertIn("providerInstances", self.read(SERVER))
        before = snapshot(self.state)[SERVER]
        self.assert_roll_forward()
        self.assertEqual(snapshot(self.state)[SERVER], before)
        self.assertEqual(self.read(DESKTOP), {"confirmQuit": "hold"})
        self.assertEqual(self.read(KEYS), [{"command": "commandPalette.toggle", "key": "mod+k"}])

    def test_after_theme_replace_does_not_rewrite_theme(self):
        self.crash(f"after_replace:{THEME}")
        before = snapshot(self.state)[THEME]
        self.assertFalse((self.state / LEDGER).exists())
        self.assert_roll_forward()
        self.assertEqual(snapshot(self.state)[THEME], before)

    def test_after_targets_before_ledger_uses_staged_ledger(self):
        self.crash("after_targets_before_ledger")
        journal = self.read(JOURNAL)
        for entry in journal["replacements"]:
            self.assert_published(entry)
        self.assertFalse((self.state / LEDGER).exists())
        self.assertTrue((self.state / LEGACY).exists())
        staged = (self.state / journal["ledger"]["stagedRelativePath"]).read_bytes()
        self.assert_roll_forward()
        self.assertEqual((self.state / LEDGER).read_bytes(), staged)

    def test_after_ledger_before_journal_unlink_finishes_legacy_removal(self):
        self.crash("after_ledger_before_journal_unlink")
        journal = self.read(JOURNAL)
        self.assert_published(journal["ledger"])
        (removal,) = journal["removals"]
        self.assertEqual((removal["relativePath"], removal["phase"]), (LEGACY, "afterLedger"))
        self.assertEqual(self.read(LEGACY), ["oldSetting"])
        self.assertEqual(
            self.read(LEDGER)["completedMigrations"], [{"id": MIGRATION_ID, "version": 1}]
        )
        before = snapshot(self.state)[LEDGER]
        self.assert_roll_forward()
        self.assertEqual(snapshot(self.state)[LEDGER], before)
        self.assertFalse((self.state / LEGACY).exists())

    def test_after_ledger_post_commit_user_target_edit_recovers_cleanly(self):
        self.crash("after_ledger_before_journal_unlink")
        self.assert_published(self.read(JOURNAL)["ledger"])
        # Simulate T3 writing a new user edit after ledger commit before journal unlink.
        edited = self.read(SERVER)
        edited["userPostCommitEdit"] = "kept"
        write_json(self.state / SERVER, edited)
        result = self.apply()
        self.assertTrue(result.recovered)
        self.assertFalse((self.state / JOURNAL).exists())
        self.assertFalse((self.state / LEGACY).exists())
        self.assertEqual(self.read(SERVER)["userPostCommitEdit"], "kept")

    def test_after_post_ledger_remove_already_absent_is_success(self):
        self.crash(f"after_post_ledger_remove:{LEGACY}")
        self.assertFalse((self.state / LEGACY).exists())
        self.assert_published(self.read(JOURNAL)["ledger"])
        self.assert_roll_forward()

    def test_after_remove_theme_before_ledger(self):
        self.retire_theme(f"after_remove:{THEME}")
        self.assertFalse((self.state / THEME).exists())
        self.assertIn("frost", self.read(LEDGER)["themes"])
        self.assert_roll_forward()
        self.assertEqual(self.read(LEDGER)["themes"], {})

    def test_second_crash_during_recovery_after_replace(self):
        self.crash("after_journal_write")
        journal = snapshot(self.state)[JOURNAL]
        self.crash("recovery_after_replace:settings.json")
        self.assert_published(self.read(JOURNAL)["replacements"][0])
        self.assert_originals(SERVER)
        self.assertEqual(snapshot(self.state)[JOURNAL], journal)
        self.assert_roll_forward()

    def test_second_crash_during_recovery_after_ledger(self):
        self.crash("after_replace:settings.json")
        seen = self.crash("recovery_after_ledger")
        self.assertNotIn("recovery_after_replace:settings.json", seen)
        self.assert_published(self.read(JOURNAL)["ledger"])
        self.assertTrue((self.state / LEGACY).exists())
        self.assert_roll_forward()

    def test_missing_and_empty_files_have_distinct_before_fingerprints(self):
        (self.state / CLIENT).unlink()
        (self.state / THEME).parent.mkdir()
        (self.state / THEME).touch()
        self.crash("after_journal_write")
        entries = {item["relativePath"]: item for item in self.read(JOURNAL)["replacements"]}
        self.assertIs(entries[CLIENT]["beforeExists"], False)
        self.assertIsNone(entries[CLIENT]["beforeSha256"])
        self.assertIs(entries[THEME]["beforeExists"], True)
        self.assertEqual(entries[THEME]["beforeSha256"], digest(b""))
        self.assert_roll_forward()

    def test_recover_before_applying_a_different_manifest(self):
        self.crash("after_journal_write")
        self.manifest = MINIMAL
        result = self.apply()
        self.assertTrue(result.recovered)
        self.assertGreater(result.summary["retired"], 0)
        self.assertFalse((self.state / THEME).exists())
        self.assertFalse((self.state / LEGACY).exists())
        self.assertEqual(self.read(SERVER)["branchNamePrefix"], "t3")
        self.assertEqual(set(self.read(LEDGER)["targets"]), {"serverSettings"})
        self.assert_clean()

    def test_cli_reports_recovery_only_once(self):
        self.crash("after_replace:settings.json")
        journal = self.read(JOURNAL)
        first = self.cli("apply")
        self.assertIn("Recovered pending commit.", first.stdout)
        self.assertIn("applied=0", first.stdout.split())
        self.assert_published(journal["ledger"])
        self.assert_clean()
        second = self.cli("apply")
        self.assertNotIn("Recovered pending commit.", second.stdout)
        self.assertIn("applied=0", second.stdout.split())


class FailClosedTests(TransactionCase):
    def assert_recovery_blocked(self):
        self.assertTrue((self.state / JOURNAL).is_file())
        self.assert_rejected(RecoveryError, 4)

    def test_edit_to_late_target_does_not_publish_earlier_targets(self):
        self.crash("after_journal_write")
        self.write(KEYS, [{"key": "alt+n", "command": "user"}])
        self.assert_recovery_blocked()

    def test_edit_to_already_published_target(self):
        self.crash("after_replace:settings.json")
        self.write(SERVER, {"independent": True})
        self.assert_recovery_blocked()

    def test_independent_theme_edit(self):
        self.write(THEME, {"name": "old"})
        self.crash("after_journal_write")
        self.write(THEME, {"name": "independent"})
        self.assert_recovery_blocked()

    def test_scheduled_theme_removal_changed(self):
        self.retire_theme("after_journal_write")
        self.write(THEME, {"name": "user"})
        self.assert_recovery_blocked()

    def test_scheduled_legacy_removal_changed_before_any_rename(self):
        self.crash("after_journal_write")
        self.write(LEGACY, ["additionalKey"])
        self.assert_recovery_blocked()

    def test_scheduled_legacy_removal_changed_after_ledger(self):
        self.crash("after_ledger_before_journal_unlink")
        self.write(LEGACY, ["additionalKey"])
        self.assert_recovery_blocked()

    def test_independent_edit_to_previous_ledger(self):
        self.retire_theme("after_journal_write")
        self.write(LEDGER, {**self.read(LEDGER), "runtimeVersion": "independent"})
        self.assert_recovery_blocked()

    def test_missing_target_replaced_by_zero_bytes(self):
        (self.state / CLIENT).unlink()
        self.crash("after_journal_write")
        (self.state / CLIENT).touch()
        self.assert_recovery_blocked()

    def test_zero_byte_theme_disappears(self):
        (self.state / THEME).parent.mkdir()
        (self.state / THEME).touch()
        self.crash("after_journal_write")
        (self.state / THEME).unlink()
        self.assert_recovery_blocked()

    def test_missing_stage(self):
        self.crash("after_journal_write")
        entry = self.read(JOURNAL)["replacements"][-1]
        (self.state / entry["stagedRelativePath"]).unlink()
        self.assert_recovery_blocked()

    def test_tampered_target_stage(self):
        self.crash("after_journal_write")
        entry = self.read(JOURNAL)["replacements"][1]
        self.write(entry["stagedRelativePath"], {"different": 1})
        self.assert_recovery_blocked()

    def test_missing_staged_ledger(self):
        self.crash("after_journal_write")
        (self.state / self.read(JOURNAL)["ledger"]["stagedRelativePath"]).unlink()
        self.assert_recovery_blocked()

    def test_staged_ledger_hash_mismatch_even_if_valid(self):
        self.crash("after_journal_write")
        path = self.read(JOURNAL)["ledger"]["stagedRelativePath"]
        self.write(path, {**self.read(path), "runtimeVersion": "independent"})
        self.assert_recovery_blocked()

    def corrupt_ledger_with_matching_hash(self, path):
        journal = self.read(JOURNAL)
        self.write(path, {**self.read(path), "schemaVersion": 2})
        journal["ledger"]["afterSha256"] = digest((self.state / path).read_bytes())
        self.write(JOURNAL, journal)
        self.assert_recovery_blocked()

    def test_staged_ledger_invalid_schema_even_if_hash_matches(self):
        self.crash("after_journal_write")
        self.corrupt_ledger_with_matching_hash(self.read(JOURNAL)["ledger"]["stagedRelativePath"])

    def test_invalid_published_ledger_must_not_destroy_legacy_import(self):
        self.crash("after_ledger_before_journal_unlink")
        self.corrupt_ledger_with_matching_hash(LEDGER)
        self.assertTrue((self.state / LEGACY).exists())

    def test_unknown_journal_version(self):
        self.crash("after_journal_write")
        self.write(JOURNAL, {**self.read(JOURNAL), "schemaVersion": 2})
        self.assert_recovery_blocked()

    def test_duplicate_journal_key(self):
        self.crash("after_journal_write")
        path = self.state / JOURNAL
        path.write_bytes(b'{"schemaVersion":1,' + path.read_bytes()[1:])
        self.assert_recovery_blocked()

    def test_journal_destination_collision(self):
        self.crash("after_journal_write")
        journal = self.read(JOURNAL)
        # Both originals are {}, so the before-hash cannot detect the collision.
        for item in journal["replacements"]:
            if item["relativePath"] == DESKTOP:
                item["relativePath"] = CLIENT
        self.write(JOURNAL, journal)
        self.assert_recovery_blocked()

    def test_journal_stage_symlink_even_to_identical_bytes(self):
        self.crash("after_journal_write")
        stage = self.state / self.read(JOURNAL)["replacements"][-1]["stagedRelativePath"]
        other = self.root / "identical"
        stage.rename(other)
        stage.symlink_to(other)
        self.assert_recovery_blocked()
        self.assertEqual(other.read_bytes(), THEME_BYTES)

    def test_prepublication_target_drift_discards_stages_without_rollback_of_edit(self):
        def edit(checkpoint):
            if checkpoint == "after_stage_files":
                self.write(KEYS, [{"key": "a", "command": "concurrent"}])

        with self.assertRaises(RecoveryError):
            self.apply(crash_hook=edit)
        self.assert_originals(KEYS)
        self.assertEqual(self.read(KEYS), [{"key": "a", "command": "concurrent"}])
        self.assert_clean()

    def test_prepublication_legacy_edit_aborts_import_and_deletion(self):
        def edit(checkpoint):
            if checkpoint == "after_stage_files":
                self.write(LEGACY, ["newSetting"])

        with self.assertRaises(RecoveryError):
            self.apply(crash_hook=edit)
        self.assert_originals(LEGACY)
        self.assertEqual(self.read(LEGACY), ["newSetting"])
        self.assert_clean()


class PathSafetyTests(ProfileCase):
    def assert_rejects_symlink(self, relative, *, directory=False):
        outside = self.root / "outside"
        if directory:
            outside.mkdir()
            write_json(outside / "keep.json", {"never": "touch"})
        else:
            write_json(outside, [] if relative == KEYS else {})
        link = self.state / relative
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(outside, target_is_directory=directory)
        if relative not in (".", LOCK):
            (self.state / LOCK).touch(mode=0o600)
        self.assert_rejected(PathSafetyError, 6)

    def test_symlink_state_dir(self):
        self.assert_rejects_symlink(".", directory=True)

    def test_symlink_theme_parent(self):
        self.save_manifest(self.themed())
        self.assert_rejects_symlink("themes", directory=True)

    def test_symlink_intermediate_target_parent(self):
        manifest = read_json(MINIMAL)
        manifest["targets"]["serverSettings"]["relativePath"] = (
            "profiles/active/state/settings.json"
        )
        self.save_manifest(manifest)
        self.assert_rejects_symlink("profiles/active", directory=True)

    def test_symlink_server_settings(self):
        self.assert_rejects_symlink(SERVER)

    def test_symlink_desktop_settings(self):
        self.assert_rejects_symlink(DESKTOP)

    def test_symlink_client_settings(self):
        self.assert_rejects_symlink(CLIENT)

    def test_symlink_keybindings(self):
        self.assert_rejects_symlink(KEYS)

    def test_symlink_theme_destination(self):
        self.save_manifest(self.themed())
        self.assert_rejects_symlink(THEME)

    def test_symlink_ledger(self):
        self.assert_rejects_symlink(LEDGER)

    def test_symlink_lock(self):
        self.assert_rejects_symlink(LOCK)

    def test_symlink_journal(self):
        self.assert_rejects_symlink(JOURNAL)

    def test_symlink_legacy_ledger(self):
        self.assert_rejects_symlink(LEGACY)

    def test_lock_hard_link_must_not_chmod_another_file(self):
        outside = self.root / "outside"
        outside.write_bytes(b"keep")
        outside.chmod(0o644)
        self.state.mkdir()
        os.link(outside, self.state / LOCK)
        before = snapshot(self.root)
        with self.assertRaises(PathSafetyError):
            self.apply()
        self.assertEqual(snapshot(self.root), before)

    def test_orphan_cleanup_skips_nonregular_entries(self):
        self.state.mkdir()
        outside = self.root / "outside"
        outside.write_bytes(b"keep")
        link = self.state / ".iced-t3-stage.orphan"
        link.symlink_to(outside)
        directory = self.state / ".iced-t3-commit.orphan"
        directory.mkdir()
        self.apply()
        self.assertTrue(link.is_symlink())
        self.assertTrue(directory.is_dir())
        self.assertEqual(outside.read_bytes(), b"keep")

    def assert_rejects_fifo(self, name):
        self.state.mkdir()
        path = self.state / name
        os.mkfifo(path)
        # Keep a regression to a blocking open out of the unittest process.
        self.cli("apply", code=6, timeout=3)
        self.assertTrue(stat.S_ISFIFO(path.lstat().st_mode))
        self.assertFalse((self.state / DESKTOP).exists())
        self.assert_clean()

    def test_fifo_target(self):
        self.assert_rejects_fifo(SERVER)

    def test_fifo_ledger(self):
        self.assert_rejects_fifo(LEDGER)

    def test_fifo_lock(self):
        self.assert_rejects_fifo(LOCK)

    def test_fifo_legacy_ledger(self):
        self.assert_rejects_fifo(LEGACY)

    def check_creation_modes(self, mask):
        self.save_manifest(self.themed())
        old = os.umask(mask)
        try:
            self.apply()
        finally:
            os.umask(old)
        self.assert_modes(
            {
                ".": 0o700,
                "themes": 0o755,
                SERVER: 0o600,
                DESKTOP: 0o600,
                CLIENT: 0o600,
                LEDGER: 0o600,
                LOCK: 0o600,
                KEYS: 0o644,
                THEME: 0o644,
            }
        )
        self.assertEqual((self.state / THEME).read_bytes(), THEME_BYTES)

    def test_modes_restrictive_umask(self):
        self.check_creation_modes(0o077)

    def test_modes_permissive_umask(self):
        self.check_creation_modes(0o000)


class ValidationTests(ProfileCase):
    def assert_invalid(self):
        if self.state.exists() and not (self.state / LOCK).exists():
            (self.state / LOCK).touch(mode=0o600)
        self.assert_rejected(ValidationError, 7)

    def test_duplicate_manifest_key(self):
        self.manifest = self.root / "duplicate.json"
        self.manifest.write_bytes(b'{"schemaVersion":1,' + FULL.read_bytes()[1:])
        self.assert_invalid()

    def test_duplicate_nested_target_key(self):
        self.state.mkdir()
        (self.state / SERVER).write_bytes(b'{"outer":{"k":1,"k":2}}')
        self.assert_invalid()

    def test_duplicate_ledger_key(self):
        self.apply()
        path = self.state / LEDGER
        path.write_bytes(b'{"schemaVersion":1,' + path.read_bytes()[1:])
        self.assert_invalid()

    def test_duplicate_legacy_key(self):
        self.state.mkdir()
        (self.state / LEGACY).write_bytes(b'{"seeded":["a"],"seeded":["b"]}')
        self.assert_invalid()

    def test_duplicate_theme_key_with_correct_source_hash(self):
        self.write(SERVER, {"user": "keep"})
        self.save_manifest(self.themed(data=b'{"name":"one","name":"two"}'))
        self.assert_invalid()

    def check_ledger_version(self, version):
        self.apply()
        self.write(LEDGER, {**self.read(LEDGER), "schemaVersion": version})
        self.assert_invalid()

    def test_ledger_version_zero(self):
        self.check_ledger_version(0)

    def test_ledger_version_future(self):
        self.check_ledger_version(2)

    def test_ledger_version_string(self):
        self.check_ledger_version("1")

    def test_ledger_version_bool(self):
        self.check_ledger_version(True)

    def test_ledger_version_missing(self):
        self.apply()
        ledger = self.read(LEDGER)
        del ledger["schemaVersion"]
        self.write(LEDGER, ledger)
        self.assert_invalid()

    def test_ledger_unknown_field(self):
        self.apply()
        self.write(LEDGER, {**self.read(LEDGER), "unknown": None})
        self.assert_invalid()

    def test_ledger_unknown_unit_field(self):
        self.apply()
        ledger = self.read(LEDGER)
        next(iter(ledger["units"].values()))["unknown"] = {}
        self.write(LEDGER, ledger)
        self.assert_invalid()

    def check_reserved(self, name):
        for location in ("target", "legacy"):
            with self.subTest(location=location, name=name):
                manifest = read_json(FULL)
                if location == "target":
                    manifest["targets"]["serverSettings"]["relativePath"] = name
                else:
                    manifest["migrations"][0]["params"]["legacyRelativePath"] = name
                self.save_manifest(manifest)
                self.assert_invalid()

    def test_reserved_lock(self):
        self.check_reserved(LOCK)

    def test_reserved_ledger_case_insensitive(self):
        self.check_reserved(LEDGER.upper())

    def test_reserved_commit(self):
        self.check_reserved(JOURNAL)

    def test_reserved_stage_prefix(self):
        self.check_reserved(".iced-t3-stage.foo")

    def test_reserved_parent_case_insensitive(self):
        self.check_reserved("other/.ICED-T3-COMMIT.temp/child.json")

    def test_traversal_outside_state(self):
        self.check_reserved("../other.json")


class ValueRedactionTests(ProfileCase):
    DECLARED = "CANARY_SECRET_9f8e7d6c"
    LIVE = "CANARY_LIVE_USER_VAL_12345"
    EXTRA = "CANARY_UNMANAGED_f73b5"

    def setUp(self):
        super().setUp()
        manifest = read_json(MINIMAL)
        op = next(op for op in manifest["operations"] if op["id"] == "server.branchNamePrefix")
        op.update(value=self.DECLARED, expectedPersistedForms=[self.DECLARED])
        self.save_manifest(manifest)
        self.write(
            SERVER,
            {
                "branchNamePrefix": self.LIVE,
                "automaticGitFetchInterval": 45000,
                "extra": self.EXTRA,
            },
        )

    def assert_redacted(self, *outputs):
        for output in outputs:
            for canary in (self.DECLARED, self.LIVE, self.EXTRA):
                self.assertNotIn(canary, output)

    def check_output(self, *args, code=0):
        proc = self.cli(*args, code=code)
        self.assertTrue(proc.stdout or proc.stderr)
        self.assert_redacted(proc.stdout, proc.stderr)
        return proc

    def test_verbose_apply(self):
        proc = self.check_output("apply", "--verbose")
        self.assertIn("preserved-user-edit", proc.stdout)
        self.assertEqual(self.read(SERVER)["automaticGitFetchInterval"], 45000)
        self.assertEqual(self.read(SERVER)["branchNamePrefix"], self.DECLARED)
        ledger = (self.state / LEDGER).read_text()
        self.assertNotIn(self.LIVE, ledger)
        self.assertNotIn(self.EXTRA, ledger)

    def test_text_diff(self):
        self.check_output("diff")

    def test_json_diff(self):
        proc = self.check_output("diff", "--json")
        self.assertEqual(json.loads(proc.stdout)["summary"]["preserved-user-edit"], 1)

    def test_verbose_adopt(self):
        self.check_output("adopt", "--all", "--verbose")
        self.assertEqual(self.read(SERVER)["automaticGitFetchInterval"], 30000)
        self.assertEqual(self.read(SERVER)["branchNamePrefix"], self.DECLARED)

    def test_verbose_exec(self):
        proc = self.check_output("exec", "--verbose", "--", sys.executable, "-c", "pass")
        self.assertIn("applied=", proc.stderr)
        self.assertEqual(proc.stdout, "")

    def test_conflict_error(self):
        self.write(SERVER, [self.LIVE, self.EXTRA])
        self.check_output("apply", "--verbose", code=5)

    def test_validation_error(self):
        self.save_manifest({**read_json(self.manifest), self.DECLARED: self.LIVE})
        self.check_output("apply", "--verbose", code=7)

    def test_journal_and_recovery_error(self):
        self.crash("after_journal_write")
        journal = self.read(JOURNAL)
        (target,) = journal["replacements"]
        staged = self.read(target["stagedRelativePath"])
        self.assertEqual(staged["branchNamePrefix"], self.DECLARED)
        self.assertEqual(staged["extra"], self.EXTRA)
        self.assertEqual(self.read(SERVER)["branchNamePrefix"], self.LIVE)
        self.assert_redacted((self.state / JOURNAL).read_text())
        self.write(SERVER, {"independent": self.LIVE})
        before = snapshot(self.state)
        self.check_output("apply", "--verbose", code=4)
        self.assertEqual(snapshot(self.state), before)


# SQLite locks are process-wide. Always contend from a separate interpreter, and
# signal readiness only after the requested lock is held, not on process start.
HOLD_LOCK = """
import fcntl, sqlite3, sys
kind, path = sys.argv[1:]
if kind == "profile":
    lock = open(path, "a+b")
    fcntl.flock(lock, fcntl.LOCK_EX)
else:
    db = sqlite3.connect(path, timeout=0)
    db.execute("BEGIN EXCLUSIVE")
print("locked", flush=True)
sys.stdin.readline()
if kind == "profile":
    lock.close()
else:
    db.rollback()
    db.close()
"""

PROBE_LOCKS = """
import fcntl, sqlite3, sys
with open(sys.argv[1], "r+b") as lock:
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("profile locked")
db = sqlite3.connect(sys.argv[2], timeout=0)
try:
    db.execute("BEGIN EXCLUSIVE")
except sqlite3.OperationalError as exc:
    print(exc)
finally:
    db.close()
"""


class CoordinationTests(ProfileCase):
    def setUp(self):
        super().setUp()
        self.manifest = MINIMAL
        self.state.mkdir()

    @contextmanager
    def held_by_child(self, kind):
        path = self.state / LOCK if kind == "profile" else self.db
        with running([sys.executable, "-c", HOLD_LOCK, kind, path]) as holder:
            self.assertTrue(select.select([holder.stdout], [], [], 5)[0], "lock holder stalled")
            self.assertEqual(holder.stdout.readline(), "locked\n")

            def release():
                _, err = holder.communicate(input="release\n", timeout=5)
                self.assertEqual(holder.returncode, 0, err)

            yield release
            if holder.poll() is None:
                release()

    def test_profile_lock_bounded_wait_raises_lock_error(self):
        with self.held_by_child("profile"):
            fd = os.open(self.state, os.O_RDONLY | os.O_DIRECTORY)
            try:
                with (
                    self.assertRaises(LockError),
                    ProfileLock(fd, timeout=0.05, poll_interval=0.01),
                ):
                    self.fail("overlapping profile locks")
            finally:
                os.close(fd)

    def test_apply_reads_target_only_after_profile_lock_release(self):
        with (
            self.held_by_child("profile") as release,
            running(self.command("apply"), cwd=self.cwd) as proc,
        ):
            with self.assertRaises(subprocess.TimeoutExpired):
                proc.wait(timeout=0.2)
            self.assertFalse((self.state / LEDGER).exists())
            self.write(SERVER, {"lateEdit": True})
            release()
            out, err = proc.communicate(timeout=5)
            self.assertEqual(proc.returncode, 0, (out, err))
        self.assertEqual(self.read(SERVER), {"lateEdit": True, "branchNamePrefix": "t3"})

    def test_missing_database_never_created(self):
        self.cli("apply", "--server-owner-db", self.db)
        self.assertFalse(self.db.exists())
        self.assertTrue((self.state / LEDGER).exists())
        self.assertEqual(list(self.root.glob("server-owner.sqlite*")), [])

    def test_existing_database_not_modified(self):
        self.db = self.root / "owner #1 ?test.sqlite"
        before = self.make_db()
        info = self.db.stat()
        self.cli("apply", "--server-owner-db", self.db)
        self.assertEqual(self.db.read_bytes(), before)
        self.assertEqual(self.db.stat().st_ino, info.st_ino)
        self.assertEqual(self.db.stat().st_mtime_ns, info.st_mtime_ns)
        self.assertEqual(set(self.root.iterdir()), {self.db, self.state})

    def test_busy_database_times_out_before_recovery(self):
        self.make_db()
        self.crash("after_journal_write")
        before = snapshot(self.state)
        with self.held_by_child("database"):
            with self.assertRaises(LockError):
                self.apply(server_owner_db=self.db, db_lock_timeout=0.05)
            self.assertEqual(snapshot(self.state), before)
            start = time.monotonic()
            self.cli("apply", "--server-owner-db", self.db, code=3, timeout=12)
            self.assertGreaterEqual(time.monotonic() - start, 4.9)
            self.assertEqual(snapshot(self.state), before)
        self.assertTrue(self.apply(server_owner_db=self.db).recovered)

    def test_busy_database_released_before_timeout(self):
        before = self.make_db()
        with (
            self.held_by_child("database") as release,
            running(self.command("apply", "--server-owner-db", self.db), cwd=self.cwd) as proc,
        ):
            # The CLI creates its profile lock just before attempting SQLite.
            deadline = time.monotonic() + 3
            while not (self.state / LOCK).exists():
                self.assertLess(time.monotonic(), deadline, "CLI never started locking")
                time.sleep(0.01)
            with self.assertRaises(subprocess.TimeoutExpired):
                proc.wait(timeout=0.15)
            self.assertFalse((self.state / SERVER).exists())
            self.assertFalse((self.state / LEDGER).exists())
            release()
            out, err = proc.communicate(timeout=5)
            self.assertEqual(proc.returncode, 0, (out, err))
        self.assertEqual(self.read(SERVER), {"branchNamePrefix": "t3"})
        self.assertEqual(self.db.read_bytes(), before)

    def test_guards_held_through_recovery_and_new_commit(self):
        before = self.make_db()
        self.crash("after_journal_write", server_owner_db=self.db)
        self.manifest = FULL
        expected = {
            "recovery_after_replace:settings.json",
            "recovery_after_ledger",
            "after_stage_files",
            "after_journal_write",
            "after_targets_before_ledger",
            "after_ledger_before_journal_unlink",
        }
        seen = set()

        def probe(name):
            if name in expected:
                proc = subprocess.run(
                    [sys.executable, "-c", PROBE_LOCKS, self.state / LOCK, self.db],
                    capture_output=True,
                    text=True,
                    timeout=5,
                    check=True,
                )
                self.assertEqual(
                    proc.stdout.splitlines(), ["profile locked", "database is locked"], name
                )
                seen.add(name)

        result = self.apply(server_owner_db=self.db, crash_hook=probe)
        self.assertTrue(result.recovered)
        self.assertTrue(result.has_changes)
        self.assertEqual(seen, expected)
        self.assertEqual(self.db.read_bytes(), before)
        self.assert_clean()

    def test_symlink_database(self):
        before = self.make_db()
        link = self.root / "alias.sqlite"
        link.symlink_to(self.db)
        with self.assertRaises(PathSafetyError):
            self.apply(server_owner_db=link)
        self.cli("apply", "--server-owner-db", link, code=6)
        self.assertTrue(link.is_symlink())
        self.assertEqual(self.db.read_bytes(), before)
        self.assertFalse((self.state / SERVER).exists())

    def test_database_cannot_alias_target_even_if_missing(self):
        self.cli("apply", "--server-owner-db", self.state / SERVER.upper(), code=7)
        self.assertEqual(list(self.state.iterdir()), [])

    def test_database_cannot_alias_a_pending_destination(self):
        self.manifest = FULL
        self.crash("after_journal_write")
        self.manifest = MINIMAL
        before = snapshot(self.state)
        self.cli("apply", "--server-owner-db", self.state / CLIENT, code=4)
        self.assertEqual(snapshot(self.state), before)


# Independent golden objects. Sparse default values are deliberately absent;
# enforced and first-use seed values are present even at the runtime default.
FULL_SERVER = {
    "providerInstances": {
        "codex": {
            "driver": "codex",
            "enabled": True,
            "config": {"binaryPath": "/usr/bin/codex", "launchArgs": ""},
        },
        "claudeAgent": {
            "driver": "claudeAgent",
            "enabled": True,
            "config": {"binaryPath": "/usr/bin/claude"},
        },
    },
    "defaultModelSelection": {
        "instanceId": "codex",
        "model": "gpt-6-luna",
        "options": [{"id": "reasoningEffort", "value": "high"}],
    },
    "storageCleanup": {"logsAfterDays": 14},
    "mcpServers": {
        "github": {
            "enabled": True,
            "transport": {
                "type": "stdio",
                "command": "npx",
                "args": ["-y", "@modelcontextprotocol/server-github"],
                "env": [],
            },
        },
    },
    "sourceControlHosts": {"github.com": {"provider": "github"}},
    "disabledSkills": ["example-skill"],
    "sidebarAutoSettleAfterDays": 7,
}
FULL_DOCUMENTS = {
    SERVER: FULL_SERVER,
    DESKTOP: {"confirmQuit": "hold"},
    CLIENT: {"timestampFormat": "24-hour"},
    KEYS: [{"command": "commandPalette.toggle", "key": "mod+k"}],
}


class GoldenExampleTests(ProfileCase):
    def assert_idle_apply(self):
        before = snapshot(self.state)
        proc = self.cli("apply")
        self.assertIn("applied=0", proc.stdout.split())
        self.assertIn("retired=0", proc.stdout.split())
        self.assertEqual(snapshot(self.state), before)

    def check_fresh(self, example, expected):
        self.manifest = example
        self.assertFalse(self.state.exists())
        self.cli("apply")
        self.assertEqual(
            {p.name for p in self.state.iterdir() if p.is_file()},
            {*expected, LOCK, LEDGER},
        )
        self.assert_modes(
            {
                ".": 0o700,
                LOCK: 0o600,
                LEDGER: 0o600,
                **{name: 0o644 if name == KEYS else 0o600 for name in expected},
            }
        )
        for name, value in expected.items():
            with self.subTest(target=name):
                self.assertEqual(self.read(name), value)
        manifest = read_json(example)
        ledger = self.read(LEDGER)
        self.assertEqual(ledger["schemaVersion"], 1)
        self.assertEqual(ledger["runtimeVersion"], manifest["runtimeVersion"])
        self.assertEqual(ledger["targets"], manifest["targets"])
        self.assertEqual(
            {(record["operationId"], tuple(record["path"])) for record in ledger["units"].values()},
            {
                (op["id"], tuple(unit["path"]))
                for op in manifest["operations"]
                if op["mode"] != "seedOnce"
                for unit in op.get("leafUnits", [op])
            },
        )
        self.assert_clean()
        self.assert_idle_apply()

    def test_minimal_fresh_and_idempotent(self):
        self.check_fresh(MINIMAL, {SERVER: {"branchNamePrefix": "t3"}})

    def test_full_fresh_and_idempotent(self):
        self.check_fresh(FULL, FULL_DOCUMENTS)
        ledger = self.read(LEDGER)
        self.assertEqual([u["operationId"] for u in ledger["seededUnits"].values()], [SEED_ID])
        self.assertEqual(ledger["themes"], {})
        self.assertEqual(ledger["themeTarget"]["relativePath"], "themes")

    def test_full_preserves_user_defaults_and_repairs_enforced_records(self):
        self.cli("apply")
        server = self.read(SERVER)
        server["providerInstances"]["codex"] = {"enabled": False, "local": True}
        server["mcpServers"]["github"]["enabled"] = False
        server["storageCleanup"]["logsAfterDays"] = 91
        self.write(SERVER, server)
        self.write(DESKTOP, {"confirmQuit": "never"})
        self.write(CLIENT, {"timestampFormat": "12-hour"})
        proc = self.cli("apply")
        self.assertIn("applied=2", proc.stdout.split())
        self.assertIn("preserved-user-edit=3", proc.stdout.split())
        self.assertEqual(
            self.read(SERVER), {**FULL_SERVER, "storageCleanup": {"logsAfterDays": 91}}
        )
        self.assertEqual(self.read(DESKTOP), {"confirmQuit": "never"})
        self.assertEqual(self.read(CLIENT), {"timestampFormat": "12-hour"})
        self.assert_idle_apply()

    def test_full_to_minimal_retires_owned_units_but_keeps_seed(self):
        self.cli("apply")
        self.manifest = MINIMAL
        proc = self.cli("apply")
        self.assertIn("retired=15", proc.stdout.split())
        self.assertEqual(
            self.read(SERVER),
            {
                "branchNamePrefix": "t3",
                "sidebarAutoSettleAfterDays": 7,
                "providerInstances": {},
                "mcpServers": {},
                "sourceControlHosts": {},
                "disabledSkills": [],
            },
        )
        self.assertEqual(self.read(DESKTOP), {})
        self.assertEqual(self.read(CLIENT), {})
        self.assertEqual(self.read(KEYS), [])
        ledger = self.read(LEDGER)
        self.assertEqual(ledger["targets"], read_json(MINIMAL)["targets"])
        self.assertIsNone(ledger["themeTarget"])
        self.assertEqual(ledger["createdParents"], {})
        self.assertEqual(
            {u["operationId"] for u in ledger["units"].values()},
            {"server.branchNamePrefix", "server.automaticGitFetchInterval"},
        )
        self.assertEqual([u["operationId"] for u in ledger["seededUnits"].values()], [SEED_ID])
        self.assert_idle_apply()

    def test_full_to_minimal_preserves_user_files_members_and_edits(self):
        self.cli("apply")
        server = self.read(SERVER)
        server["storageCleanup"]["logsAfterDays"] = 88
        server["disabledSkills"].append("user-skill")
        server["providerInstances"]["user"] = {"enabled": True}
        self.write(SERVER, server)
        self.write(CLIENT, {"timestampFormat": "12-hour"})
        self.write(DESKTOP, {"confirmQuit": "hold", "other": 1})
        rule = {"key": "mod+p", "command": "user"}
        self.write(KEYS, [rule, *self.read(KEYS)])
        self.manifest = MINIMAL
        self.cli("apply")
        server = self.read(SERVER)
        self.assertEqual(server["storageCleanup"], {"logsAfterDays": 88})
        self.assertEqual(server["disabledSkills"], ["user-skill"])
        self.assertEqual(server["providerInstances"], {"user": {"enabled": True}})
        self.assertEqual(self.read(CLIENT), {"timestampFormat": "12-hour"})
        self.assertEqual(self.read(DESKTOP), {"other": 1})
        self.assertEqual(self.read(KEYS), [rule])
        self.assert_idle_apply()


class DiffTests(ProfileCase):
    def diff_both(self):
        before = snapshot(self.root)
        text = self.cli("diff").stdout
        self.assertEqual(snapshot(self.root), before)
        report = json.loads(self.cli("diff", "--json").stdout)
        self.assertEqual(snapshot(self.root), before)
        return text, report

    def test_missing_state_is_not_created(self):
        self.manifest = MINIMAL
        text, report = self.diff_both()
        self.assertFalse(self.state.exists())
        self.assertIn('applied unit "server.branchNamePrefix"', text)
        self.assertTrue(report["hasChanges"])
        self.assertFalse(report["pendingRecovery"])
        self.assertEqual(report["summary"]["applied"], 1)
        self.assertIn(
            {
                "kind": "unit",
                "id": "server.branchNamePrefix",
                "target": "serverSettings",
                "relativePath": SERVER,
                "path": ["branchNamePrefix"],
                "mode": "enforce",
                "strategy": "atomic",
                "action": "applied",
            },
            report["events"],
        )

    def test_existing_unmanaged_profile_stays_lock_and_ledger_free(self):
        self.write(SERVER, {"unmanaged": True})
        _, report = self.diff_both()
        self.assertTrue(report["hasChanges"])
        self.assertFalse((self.state / LOCK).exists())
        self.assertFalse((self.state / LEDGER).exists())

    def test_pending_recovery_does_not_inspect_or_finish_partial_state(self):
        self.crash("after_replace:client-settings.json")
        text, report = self.diff_both()
        self.assertIn("Pending recovery", text)
        self.assertIs(report["pendingRecovery"], True)
        self.assertFalse(report["recovered"])
        self.assertTrue(report["hasChanges"])
        self.assertEqual(report["events"], [])
        self.assertTrue((self.state / JOURNAL).exists())

    def test_diff_never_cleans_orphan_stages(self):
        self.crash("after_stage_files")
        self.assertTrue(list(self.state.rglob(".iced-t3-stage.*")))
        _, report = self.diff_both()
        self.assertFalse(report["pendingRecovery"])
        self.assertTrue(report["hasChanges"])

    def test_diff_reports_diverged_leaf_not_a_pending_write(self):
        self.apply()
        server = self.read(SERVER)
        server["storageCleanup"]["logsAfterDays"] = 1234567
        self.write(SERVER, server)
        text, report = self.diff_both()
        self.assertIn('preserved-user-edit unit "server.storageCleanup"', text)
        self.assertFalse(report["hasChanges"])
        edited = [e for e in report["events"] if e["action"] == "preserved-user-edit"]
        self.assertEqual([e["path"] for e in edited], [["storageCleanup", "logsAfterDays"]])
        self.assertNotIn("1234567", text + json.dumps(report))

    def test_diff_reports_pending_retirements_including_theme(self):
        self.save_manifest(self.themed())
        self.apply()
        self.manifest = MINIMAL
        text, report = self.diff_both()
        self.assertTrue(report["hasChanges"])
        self.assertIn('retired theme "frost"', text)
        retired = {e["id"] for e in report["events"] if e["action"] == "retired"}
        self.assertTrue({"keybindings.defaults", "desktop.confirmQuit", "frost"} <= retired)
        self.assertNotIn(SEED_ID, retired)

    def test_diff_reports_pending_migration_and_theme(self):
        manifest = self.themed()
        manifest["migrations"][0]["params"]["deleteAfterImport"] = True
        self.save_manifest(manifest)
        self.write(LEGACY, {"oldKey": "CANARY_LEGACY_VAL"})
        text, report = self.diff_both()
        self.assertIn(f'migrated migration "{MIGRATION_ID}"', text)
        self.assertIn('applied theme "frost"', text)
        events = {(e["kind"], e["id"], e["action"]) for e in report["events"]}
        self.assertIn(("migration", MIGRATION_ID, "migrated"), events)
        self.assertIn(("theme", "frost", "applied"), events)
        self.assertNotIn("CANARY_LEGACY_VAL", text + json.dumps(report))
        self.assertNotIn("#456abc", text + json.dumps(report))
        self.assertTrue((self.state / LEGACY).exists())
        self.assertFalse((self.state / "themes").exists())

    def test_diff_clean_profile(self):
        self.apply()
        text, report = self.diff_both()
        self.assertIn("applied=0", text.split())
        self.assertFalse(report["hasChanges"])
        self.assertEqual({e["action"] for e in report["events"]}, {"unchanged"})


class AdoptTests(ProfileCase):
    def diverge(self):
        manifest = self.themed()
        manifest["themes"]["seed"] = {**manifest["themes"]["frost"], "mode": "seedOnce"}
        self.save_manifest(manifest)
        self.apply()
        self.write(DESKTOP, {"confirmQuit": "never"})
        self.write(CLIENT, {"timestampFormat": "12-hour"})
        server = self.read(SERVER)
        server["storageCleanup"] = {"logsAfterDays": 71, "worktreeOnMerge": True}
        server["disabledSkills"] = []
        server["sidebarAutoSettleAfterDays"] = 91
        self.write(SERVER, server)
        self.write(KEYS, [])
        self.write(THEME, {"name": "local"})
        self.write("themes/seed.json", {"name": "mine"})

    def test_select_one_default_keeps_other_divergences(self):
        self.diverge()
        before = snapshot(self.state)
        self.cli("adopt", "--operation-id", "desktop.confirmQuit")
        self.assertEqual(self.read(DESKTOP), {"confirmQuit": "hold"})
        after = snapshot(self.state)
        for name in (SERVER, CLIENT, THEME, KEYS):
            self.assertEqual(after[name], before[name], name)
        report = json.loads(self.cli("diff", "--json").stdout)
        diverged = {e["id"] for e in report["events"] if e["action"] == "preserved-user-edit"}
        self.assertNotIn("desktop.confirmQuit", diverged)
        self.assertTrue({"client.timestampFormat", "frost", "server.storageCleanup"} <= diverged)

    def test_multiple_ids_adopt_all_selected_leaves_and_theme(self):
        self.diverge()
        self.cli("adopt", "--operation-id", "server.storageCleanup", "--operation-id", "frost")
        self.assertEqual(
            self.read(SERVER)["storageCleanup"],
            {"logsAfterDays": 14, "worktreeOnMerge": False},
        )
        self.assertEqual((self.state / THEME).read_bytes(), THEME_BYTES)
        self.assertEqual(self.read(DESKTOP), {"confirmQuit": "never"})
        self.assertEqual(self.read(CLIENT), {"timestampFormat": "12-hour"})
        self.assertEqual(self.read(SERVER)["sidebarAutoSettleAfterDays"], 91)

    def test_all_restores_defaults_and_theme_but_never_reseeds(self):
        self.diverge()
        self.cli("adopt", "--all", "--verbose")
        manifest = read_json(self.manifest)
        for op in manifest["operations"]:
            if op["mode"] == "default":
                with self.subTest(operation=op["id"]):
                    value = self.read(manifest["targets"][op["target"]]["relativePath"])
                    for segment in op["path"]:
                        value = value[segment]
                    self.assertEqual(value, op["value"])
        self.assertEqual((self.state / THEME).read_bytes(), THEME_BYTES)
        self.assertEqual(self.read(SERVER)["sidebarAutoSettleAfterDays"], 91)
        self.assertEqual(self.read("themes/seed.json"), {"name": "mine"})
        self.assertFalse(self.apply().has_changes)

    def test_neither_selection(self):
        self.cli("adopt", code=2)
        self.assertFalse(self.state.exists())

    def test_mutually_exclusive_selections(self):
        self.cli("adopt", "--all", "--operation-id", "desktop.confirmQuit", code=2)
        self.assertFalse(self.state.exists())

    def test_unknown_id_rejects_entire_selection(self):
        self.diverge()
        before = snapshot(self.state)
        self.cli(
            "adopt", "--operation-id", "desktop.confirmQuit", "--operation-id", "unknown", code=7
        )
        self.assertEqual(snapshot(self.state), before)

    def test_cannot_adopt_seed_once(self):
        self.cli("adopt", "--operation-id", SEED_ID, code=7)
        self.assertFalse(self.state.exists())

    def test_cannot_adopt_seed_once_theme(self):
        self.save_manifest(self.themed(mode="seedOnce"))
        self.cli("adopt", "--operation-id", "theme:frost", code=7)
        self.assertFalse(self.state.exists())


class ExecTests(ProfileCase):
    def test_exec_replaces_process_and_applies_before_child(self):
        script = """
import json, os, pathlib, sys
root = pathlib.Path(sys.argv[1])
print(json.dumps([os.getpid(), json.loads((root / "desktop-settings.json").read_bytes())]))
"""
        command = self.command("exec", "--", sys.executable, "-c", script, self.state)
        with running(command, cwd=self.cwd) as proc:
            out, err = proc.communicate(timeout=10)
            self.assertEqual(proc.returncode, 0, err)
            self.assertEqual(json.loads(out), [proc.pid, FULL_DOCUMENTS[DESKTOP]])
        self.assert_clean()

    def test_exec_child_immediately_acquires_both_guards(self):
        before = self.make_db()
        child = """
import fcntl, sqlite3, sys
with open(sys.argv[1], "r+b") as lock:
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    db = sqlite3.connect(sys.argv[2], timeout=0)
    db.execute("BEGIN EXCLUSIVE")
    print(db.execute("SELECT value FROM marker").fetchone()[0])
    db.rollback()
    db.close()
"""
        proc = self.cli(
            "exec",
            "--server-owner-db",
            self.db,
            "--",
            sys.executable,
            "-c",
            child,
            self.state / LOCK,
            self.db,
        )
        self.assertEqual(proc.stdout.strip(), "untouched")
        self.assertEqual(self.db.read_bytes(), before)

    def test_exec_passes_arguments_after_separator_verbatim(self):
        args = ["--verbose", "--help", "--manifest", "with spaces", "--", ""]
        proc = self.cli(
            "exec",
            "--",
            sys.executable,
            "-c",
            "import json,sys; print(json.dumps(sys.argv[1:]))",
            *args,
        )
        self.assertEqual(json.loads(proc.stdout), args)
        self.assertEqual(proc.stderr, "")

    def assert_no_child(self, code):
        sentinel = self.root / "ran"
        self.cli(
            "exec",
            "--",
            sys.executable,
            "-c",
            "import pathlib,sys; pathlib.Path(sys.argv[1]).touch()",
            sentinel,
            code=code,
        )
        self.assertFalse(sentinel.exists())

    def test_exec_invalid_manifest_does_not_run_child(self):
        self.save_manifest({"schemaVersion": 99})
        self.assert_no_child(7)

    def test_exec_unsafe_target_does_not_run_child(self):
        self.state.mkdir()
        (self.state / SERVER).symlink_to(self.root / "outside")
        self.assert_no_child(6)

    def test_exec_failed_recovery_does_not_run_child(self):
        self.crash("after_journal_write")
        self.write(SERVER, {"independent": 42})
        before = snapshot(self.state)
        self.assert_no_child(4)
        self.assertEqual(snapshot(self.state), before)

    def test_exec_missing_separator(self):
        self.cli("exec", sys.executable, "-c", "pass", code=2)
        self.assertFalse(self.state.exists())

    def test_exec_empty_command(self):
        self.cli("exec", "--", code=2)
        self.assertFalse(self.state.exists())

    def test_exec_empty_program_name(self):
        self.cli("exec", "--", "", code=2)
        self.assertFalse(self.state.exists())


if __name__ == "__main__":
    unittest.main()
