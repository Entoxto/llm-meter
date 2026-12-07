"""Named launch profile persistence and Qt behavior without a runtime process."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from model_studio.configuration import LaunchConfig
from model_studio.platform.paths import ensure_data_dirs
from model_studio.storage import Store

try:
    from PySide6.QtWidgets import QApplication
    from model_studio.desktop.controllers import Studio
except ImportError:
    QApplication = None


class LaunchProfileStoreTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = Store(self.root / "studio.db")
        self.model = self.store.upsert_model({"backend": "ollama", "locator": "host/a", "tag": "a",
                                              "name": "a", "host": "http://127.0.0.1:11434", "digest": "a", "identity_verified": True})
        self.other = self.store.upsert_model({"backend": "ollama", "locator": "host/b", "tag": "b",
                                              "name": "b", "host": "http://127.0.0.1:11434", "digest": "b", "identity_verified": True})
        self.config = LaunchConfig("a", backend="ollama", managed=False, model_id=self.model["id"])

    def test_scoped_names_and_explicit_replacement_keep_identity(self):
        old = self.store.save_launch_profile(self.model["id"], "  Straße  ", self.config)
        self.assertEqual(old["name"], "Straße")
        with self.assertRaisesRegex(ValueError, "уже существует"):
            self.store.save_launch_profile(self.model["id"], "STRASSE", self.config)
        replacement = self.store.save_launch_profile(self.model["id"], "straße", replace(self.config, context=98304),
                                                     replace_existing=True, expected_profile_id=old["id"])
        self.assertEqual((replacement["id"], replacement["created_at"]), (old["id"], old["created_at"]))
        self.assertEqual(replacement["config"]["context"], 98304)
        other = self.store.save_launch_profile(self.other["id"], "STRASSE",
                                              replace(self.config, model_id=self.other["id"], model="b"))
        self.assertFalse(self.store.delete_launch_profile(self.model["id"], other["id"]))
        with self.assertRaises(ValueError):
            self.store.save_launch_profile(self.other["id"], "wrong model", self.config)
        self.store.rename_model(self.model["id"], "Aliased")
        self.assertEqual(Store(self.store.path).launch_profiles(self.model["id"]), [replacement])

    def test_concurrent_names_do_not_overwrite_and_backup_keeps_profiles(self):
        def save(name):
            try:
                return self.store.save_launch_profile(self.model["id"], name, self.config)
            except ValueError:
                return None

        with ThreadPoolExecutor(max_workers=2) as executor:
            outcomes = list(executor.map(save, ["Shared", " shared "]))
        written = next(row for row in outcomes if row)
        self.assertEqual(sum(row is not None for row in outcomes), 1)
        backup = self.store.backup(self.root / "save.studio-backup")
        self.assertTrue(self.store.delete_launch_profile(self.model["id"], written["id"]))
        recreated = self.store.save_launch_profile(self.model["id"], "Shared", replace(self.config, context=4096))
        with self.assertRaisesRegex(ValueError, "изменился"):
            self.store.save_launch_profile(self.model["id"], "Shared", self.config,
                                           replace_existing=True, expected_profile_id=written["id"])
        self.assertEqual(self.store.launch_profiles(self.model["id"]), [recreated])
        self.store.restore_backup(backup)
        self.assertEqual(self.store.launch_profiles(self.model["id"]), [written])

    def test_v2_database_migrates_without_changing_existing_models(self):
        with self.store._connection(write=True) as db:
            db.execute("DROP TABLE launch_profiles")
            db.execute("DELETE FROM schema_migrations WHERE version=3")
        reopened = Store(self.store.path)
        self.assertEqual(reopened.launch_profiles(), [])
        self.assertIn(self.model["id"], {row["id"] for row in reopened.models()})
        reopened.save_launch_profile(self.model["id"], "one", self.config)
        self.assertEqual(len(reopened.launch_profiles()), 1)


@unittest.skipIf(QApplication is None, "PySide6 is not installed")
class LaunchProfileStudioTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.paths = ensure_data_dirs(self.root / "studio")
        self.store = Store(self.paths["database"])
        files = [self.root / name for name in ("model.gguf", "other.gguf", "projector.gguf", "default.exe", "exact.exe")]
        model_path, other_path, self.projector, default, self.exact = files
        for path in files:
            path.touch()
        self.model, self.other = [
            self.store.upsert_model({"backend": "gguf", "locator": str(path), "path": str(path),
                                     "name": path.stem, "digest": path.stem, "identity_verified": True,
                                     "available": True, "testable": True})
            for path in (model_path, other_path)
        ]
        self.settings = self.store.save_settings({"server_exe": str(default), "managed_host": "http://127.0.0.1:8081"})
        self.capabilities = ("mtp", "kv-cache", "reasoning", "reasoning-budget")
        self.snapshot = LaunchConfig(str(model_path), model_id=self.model["id"], context=131072,
            backend="llama.cpp", host="http://127.0.0.1:8089", executable=str(self.exact), gpu_layers=31,
            kv_type="q8_0", mtp=True, draft=4, reasoning="on", reasoning_budget=4096,
            capabilities=self.capabilities, runtime_name="Exact runtime",
            mmproj=str(self.projector), extra_args=("--moe-cache-mib", "5120", "--other-flag"))
        self.studio = self.make_studio()

    def make_studio(self):
        studio = Studio(self.store, self.paths, self.root, initialize=False)
        studio._timer.stop()
        self.addCleanup(studio.deleteLater)
        self.addCleanup(studio.workers.shutdown)
        with (patch.object(studio.catalog, "scan", return_value=[self.model, self.other]),
              patch("model_studio.backends.capabilities.runtime_capabilities", return_value=list(self.capabilities)),
              patch.object(studio, "_capture_environment"), patch.object(studio, "_load_recommendation_results")):
            studio._loaded(studio._load())
        studio._capture_environment = lambda: None
        studio._load_recommendation_results = lambda: None
        studio.selectModel(self.model["id"])
        return studio

    def wait(self, predicate):
        expires = time.monotonic() + 5
        while not predicate() and time.monotonic() < expires:
            self.studio._last_telemetry = time.monotonic()
            self.studio._pump()
            time.sleep(.005)
        self.assertTrue(predicate())

    def test_select_round_trips_full_manual_config_without_changing_live_session_or_settings(self):
        row = self.store.save_launch_profile(self.model["id"], "Общее", self.snapshot)
        self.studio = self.make_studio()
        default_draft = self.studio._config()
        live = {"status": "ready", "config": default_draft.to_dict(), "session_id": "already-live"}
        self.studio._values["session"] = live
        with patch.object(self.studio.core, "start") as launch:
            self.assertTrue(self.studio.selectLaunchProfile(row["id"]))
            self.assertEqual(self.studio._config(), self.snapshot)
            self.assertEqual(self.studio.selectedModel["mmproj_path"], str(self.projector))
            self.assertEqual(self.studio.session, live)
            self.assertTrue(self.studio.userLaunchProfiles[0]["current"])
            self.assertFalse(self.studio.userLaunchProfiles[0]["active"])
            self.studio._values["session"] = {**live, "config": self.snapshot.to_dict()}
            self.assertTrue(self.studio.userLaunchProfiles[0]["active"])
            self.studio.setDraft("context", 196608)
            self.assertTrue(self.studio.saveLaunchProfile(" Longer ", False))
            self.wait(lambda: not self.studio.launchProfilesBusy)
            saved = {profile["name"]: profile for profile in self.studio.userLaunchProfiles}
            self.assertEqual(saved["Longer"]["config"], replace(self.snapshot, context=196608).to_dict())
            self.assertEqual(self.studio.launchProfileNameConflict("  LONGER "), "Longer")
            self.assertFalse(self.studio.saveLaunchProfile("longer", False))
            self.studio.selectModel(self.other["id"])
            self.assertEqual(self.studio.userLaunchProfiles, [])
            self.assertFalse(self.studio.selectLaunchProfile(row["id"]))
            self.assertFalse(self.studio.deleteLaunchProfile(row["id"]))
            self.assertEqual(self.studio._config().extra_args, default_draft.extra_args)
            self.assertEqual(self.studio._config().host, default_draft.host)
            self.assertEqual(self.studio._config().context, default_draft.context)
            self.assertEqual(self.studio.session["config"], self.snapshot.to_dict())
            launch.assert_not_called()
        self.assertEqual(self.store.settings(), self.settings)

    def test_explicit_launch_consumes_profile_without_mutating_global_default(self):
        row = self.store.save_launch_profile(self.model["id"], "Launch", self.snapshot)
        self.studio = self.make_studio()
        self.assertTrue(self.studio.selectLaunchProfile(row["id"]))
        with patch.object(self.studio.core, "start", return_value={"status": "ready"}) as start:
            self.studio.startModel()
            self.wait(lambda: not self.studio.busy)
        start.assert_called_once_with(self.snapshot)
        self.assertEqual(self.store.settings(), self.settings)

    def test_unavailable_runtime_or_projector_does_not_apply_partial_snapshot(self):
        row = self.store.save_launch_profile(self.model["id"], "Unavailable", self.snapshot)
        self.studio = self.make_studio()
        draft = self.studio._config()
        for missing in (self.exact, self.projector):
            missing.unlink()
            self.assertFalse(self.studio.userLaunchProfiles[0]["available"])
            self.assertFalse(self.studio.selectLaunchProfile(row["id"]))
            self.assertEqual(self.studio._config(), draft)
            missing.touch()

    def test_serialized_capability_errors_are_localized_without_mutating_draft(self):
        base = replace(self.snapshot, reasoning="auto", reasoning_budget=None, mtp=False, kv_type="f16")
        for field, capability, phrase in (
            ("kv_type", "kv-cache", "формата KV"),
            ("mtp", "mtp", "поддержка MTP"),
            ("reasoning", "reasoning", "ручного режима рассуждений"),
        ):
            with self.subTest(field=field):
                row = self.store.save_launch_profile(self.model["id"], field, base)
                saved = base.to_dict()
                saved[field] = getattr(self.snapshot, field)
                saved["capabilities"].remove(capability)
                with self.store._connection(write=True) as db:
                    db.execute("UPDATE launch_profiles SET config=? WHERE id=?", (json.dumps(saved), row["id"]))
                self.studio = self.make_studio()
                draft = self.studio._config()
                profile = next(profile for profile in self.studio.userLaunchProfiles if profile["id"] == row["id"])
                self.assertFalse(profile["available"])
                self.assertIn(phrase, profile["unavailable_reason"])
                self.assertFalse(self.studio.selectLaunchProfile(row["id"]))
                self.assertEqual(self.studio.error, profile["unavailable_reason"])
                self.assertEqual(self.studio._config(), draft)

    def test_immediate_close_waits_for_profile_commit(self):
        writing, release = threading.Event(), threading.Event()
        unload_seen = []
        save = self.store.save_launch_profile
        def delayed(*args, **kwargs):
            writing.set()
            if not release.wait(5):
                raise TimeoutError("test timed out waiting to release save")
            return save(*args, **kwargs)

        def unload():
            unload_seen.append(self.store.launch_profiles(self.model["id"]))

        self.studio._unload_session = unload
        with patch.object(self.store, "save_launch_profile", side_effect=delayed):
            self.assertTrue(self.studio.saveLaunchProfile("Saved before close", False))
            self.assertTrue(writing.wait(2))
            self.assertFalse(self.studio.requestClose(True))
            self.assertNotIn("shutdown", self.studio._pending)
            release.set()
            self.wait(lambda: self.studio._closed)
        self.assertEqual(unload_seen[0][0]["name"], "Saved before close")
        self.assertEqual(Store(self.store.path).launch_profiles(self.model["id"]), unload_seen[0])
