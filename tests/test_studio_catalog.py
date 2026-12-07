from io import BytesIO
import hashlib
from pathlib import Path
import struct
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from model_studio.catalog import Catalog
from model_studio.storage import Store
from inventory import fingerprint


def gguf(path, split=None, header=True, context=None):
    def string(value):
        raw = value.encode()
        return struct.pack("<Q", len(raw)) + raw
    count = (3 if header else 0) + (2 if split else 0) + (2 if context else 0)
    data = b"GGUF" + struct.pack("<IQQ", 3, 0, count)
    if header:
        for key, value in [("general.architecture", "test"), ("general.name", "test model")]:
            data += string(key) + struct.pack("<I", 8) + string(value)
        data += string("general.file_type") + struct.pack("<II", 4, 15)
    if split:
        for key, value in zip(("split.no", "split.count"), split):
            data += string(key) + struct.pack("<II", 4, value)
    if context:
        for key, value in (("other.context_length", context * 2), ("test.context_length", context)):
            data += string(key) + struct.pack("<II", 4, value)
    path.write_bytes(data)


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.model = self.root / "модель.gguf"
        gguf(self.model)
        self.store = Store(self.root / "studio.db")
        self.catalog = Catalog(self.store)
        self.settings = {"model_dirs": [str(self.root)], "known_files": []}

    def test_selecting_any_shard_checks_the_whole_model(self):
        first = self.root / "kit-00001-of-00002.gguf"
        second = self.root / "kit-00002-of-00002.gguf"
        gguf(second, (1, 2), header=False)
        settings = {"known_files": [str(second)]}
        incomplete, = self.catalog.scan(settings)
        self.assertFalse(incomplete["available"])
        self.assertIn(first.name, incomplete["metadata_error"])
        gguf(first, (0, 2))
        ready, = self.catalog.scan(settings)
        self.assertEqual(ready["path"], str(first))
        self.assertEqual(ready["parts"], [str(first), str(second)])
        self.assertEqual(ready["size_bytes"], first.stat().st_size + second.stat().st_size)
        verified = self.catalog.hash_model(ready["id"])
        self.assertTrue(verified["identity_verified"])
        second.write_bytes(second.read_bytes() + b"changed shard")
        with self.assertRaises(RuntimeError):
            self.catalog.hash_model(ready["id"])
        newer, = [r for r in self.catalog.scan(settings) if r["available"]]
        self.assertNotEqual(newer["id"], verified["id"])
        self.assertFalse(newer["identity_verified"])

    def test_upgrading_legacy_primary_shard_keeps_history_and_rechecks_full_identity(self):
        first = self.root / "kit-00001-of-00002.gguf"
        second = self.root / "kit-00002-of-00002.gguf"
        gguf(first, (0, 2))
        gguf(second, (1, 2), header=False)
        old_digest = hashlib.sha256(first.read_bytes()).hexdigest()
        legacy = self.store.upsert_model({"path": str(first), "fingerprint": list(fingerprint(first)),
            "identity_verified": True, "digest": old_digest, "alias": "Исходная Qwen"})
        old_result = self.store.save_result({"model_id": legacy["id"], "status": "completed",
                                            "artifact": {"digest": old_digest, "identity_verified": True}})
        settings = {"known_files": [str(second)]}
        current, = self.catalog.scan(settings)
        self.assertEqual(current["id"], legacy["id"])
        self.assertEqual(current["name"], legacy["alias"])
        self.assertFalse(current["identity_verified"])
        self.assertIsNone(current["digest"])
        self.assertEqual(len(current["fingerprint"]), 2)
        self.assertEqual(self.store.results(legacy["id"])[0]["id"], old_result["id"])
        rescanned, = self.catalog.scan(settings)
        self.assertEqual(rescanned["id"], current["id"])
        self.assertIsNone(rescanned["digest"])
        verified = self.catalog.hash_model(current["id"])
        self.assertEqual(verified["id"], legacy["id"])
        self.assertNotEqual(verified["digest"], old_digest)
        self.assertEqual(self.store.results(legacy["id"])[0]["artifact"]["digest"], old_digest)
        after_verify, = self.catalog.scan(settings)
        self.assertEqual(after_verify["digest"], verified["digest"])

    def test_replaced_legacy_primary_shard_does_not_inherit_history(self):
        first = self.root / "kit-00001-of-00002.gguf"
        second = self.root / "kit-00002-of-00002.gguf"
        gguf(first, (0, 2))
        gguf(second, (1, 2))
        legacy = self.store.upsert_model({"path": str(first), "fingerprint": list(fingerprint(first))})
        first.write_bytes(first.read_bytes() + b"replacement")
        current, = [r for r in self.catalog.scan({"known_files": [str(first)]}) if r["available"]]
        self.assertNotEqual(current["id"], legacy["id"])

    def test_import_verified_kit_and_projector_retains_source_and_history(self):
        first = self.root / "kit-00001-of-00002.gguf"
        second = self.root / "kit-00002-of-00002.gguf"
        projector = self.root / "kit-mmproj.gguf"
        gguf(first, (0, 2))
        gguf(second, (1, 2))
        gguf(projector)
        self.store.save_settings({"known_files": [str(second)], "model_projectors": {str(first): str(projector)}})
        row, = self.catalog.scan(self.store.settings())
        verified = self.catalog.hash_model(row["id"])
        self.store.save_result({"model_id": row["id"], "status": "complete"})
        root = self.root / "library"
        root.mkdir()
        progress = []
        imported = self.catalog.import_model(second, root, row["id"], lambda *args: progress.append(args))
        self.assertEqual(imported["id"], row["id"])
        self.assertEqual(imported["digest"], verified["digest"])
        self.assertEqual(progress[-1][0], progress[-1][1])
        self.assertEqual(Path(imported["parts"][1]).read_bytes(), second.read_bytes())
        self.assertEqual(Path(imported["projector_path"]).read_bytes(), projector.read_bytes())
        self.assertTrue(first.exists())
        rescanned, = self.catalog.scan(self.store.settings())
        self.assertEqual(rescanned["path"], imported["path"])
        self.assertEqual(len(self.store.results(row["id"])), 1)
        self.assertEqual(len(self.store.installations()), 2)

    def test_import_failure_removes_staging_and_keeps_source(self):
        root = self.root / "library"
        root.mkdir()
        row, = self.catalog.scan(self.settings)
        with patch.object(self.store, "register_library_model", side_effect=RuntimeError("DB")):
            with self.assertRaisesRegex(RuntimeError, "DB"):
                self.catalog.import_model(self.model, root, row["id"])
        self.assertEqual(list(root.iterdir()), [])
        self.assertTrue(self.model.is_file())
        self.assertEqual(self.store.models()[0]["id"], row["id"])

    def test_https_download_checks_kit_and_publishes_only_after_verification(self):
        first = self.root / "kit-00001-of-00002.gguf"
        second = self.root / "kit-00002-of-00002.gguf"
        projector = self.root / "kit-mmproj.gguf"
        gguf(first, (0, 2))
        gguf(second, (1, 2), header=False)
        gguf(projector)
        origin = "https://fixtures.invalid/"
        bodies = {origin + path.name: path.read_bytes() for path in (first, second, projector)}
        root = self.root / "library"
        root.mkdir()
        received = []

        def fake_transport(url, timeout):
            self.assertEqual(timeout, 15)
            received.append(url)
            stream = BytesIO(bodies[url])
            stream.headers = {"Content-Length": str(len(bodies[url]))} if url.endswith(first.name) else {}
            return stream

        progress = []

        def track(label, done, total):
            self.assertEqual(self.store.models(), [])
            progress.append((label, done, total))

        with self.assertRaisesRegex(ValueError, "все части"):
            self.catalog.download_model([origin + first.name], root, transport=fake_transport)
        self.assertEqual(received, [])
        row = self.catalog.download_model([origin + second.name, origin + first.name], root,
                                          origin + projector.name, track, transport=fake_transport)
        self.assertTrue(row["identity_verified"])
        self.assertTrue(row["projector_digest"])
        self.assertEqual(len(row["parts"]), 2)
        self.assertEqual(sorted(received), sorted(bodies))
        self.assertTrue(any(total == 0 and done > 0 for _, done, total in progress))
        self.assertEqual(progress[-1][1], progress[-1][2])
        self.assertEqual(list(root.iterdir()), [Path(row["path"]).parent])

    def test_https_download_failure_and_cancellation_leave_no_files_or_history(self):
        root = self.root / "library"
        root.mkdir()
        flag = threading.Event()
        url = "https://fixtures.invalid/model.gguf"

        def transport(_url, timeout):
            stream = BytesIO(self.model.read_bytes())
            stream.headers = {"Content-Length": str(self.model.stat().st_size + 1)}
            return stream

        def cancel(_, _done, _total):
            flag.set()

        with self.assertRaises(InterruptedError):
            self.catalog.download_model([url], root, progress=cancel, cancel=flag, transport=transport)
        with self.assertRaisesRegex(RuntimeError, "Скачивание .* прервано"):
            self.catalog.download_model([url], root, transport=transport)
        with self.assertRaises(ValueError):
            self.catalog.download_model(["http://fixtures.invalid/model.gguf"], root, transport=transport)
        self.assertEqual(list(root.iterdir()), [])
        self.assertEqual(self.store.models(), [])

    def test_user_alias_survives_scan_and_can_be_reset_without_changing_results(self):
        self.store.save_settings(self.settings)
        first = self.catalog.scan(self.settings)[0]
        verified = self.catalog.hash_model(first["id"])
        result = self.store.save_result({"model_id": first["id"], "status": "completed"})
        renamed = self.store.rename_model(first["id"], "  Моя модель  ")
        self.assertEqual(renamed["name"], "Моя модель")
        scanned = self.catalog.scan(self.store.settings())[0]
        for key in ("id", "locator", "path", "digest", "identity_verified"):
            self.assertEqual(scanned[key], verified[key])
        self.assertEqual(scanned["name"], "Моя модель")
        self.assertEqual(self.store.results(first["id"])[0]["id"], result["id"])
        self.store.rename_model(first["id"], "")
        self.assertEqual(self.catalog.scan(self.store.settings())[0]["name"], self.model.name)

    def test_ollama_alias_keeps_tag_and_host_scoping(self):
        from unittest.mock import Mock
        host = "http://127.0.0.1:11434"
        client = Mock(host=host)
        client.list_models.return_value = [{"name": "tag-32k:latest", "digest": "abc",
                                           "model_info": {"general.architecture": "qwen",
                                                          "qwen.context_length": 32768}}]
        self.catalog.ollama_client_factory = lambda _: client
        settings = {"backend_hosts": {"Ollama": host}}
        self.store.save_settings(settings)
        original = self.catalog.scan(settings)[0]
        self.assertEqual(original["context_limit"], 32768)
        self.store.rename_model(original["id"], "Моя LLM")
        renamed = self.catalog.scan(self.store.settings())[0]
        self.assertEqual(renamed["name"], "Моя LLM")
        self.assertEqual(renamed["tag"], "tag-32k:latest")
        self.assertEqual(renamed["id"], original["id"])
        self.store.rename_model(original["id"], "")
        self.assertEqual(self.catalog.scan(self.store.settings())[0]["name"], "tag-32k:latest")

    def test_scan_reappear_and_replacement_preserve_historical_identity(self):
        first = self.catalog.scan(self.settings)[0]
        self.assertEqual(first["quantization"], "Q4_K_M")
        verified = self.catalog.hash_model(first["id"])
        self.assertTrue(verified["identity_verified"])
        self.assertEqual(len(verified["digest"]), 64)
        self.store.save_result({"model_id": first["id"], "runs": []})
        self.model.unlink()
        self.assertFalse(self.catalog.scan(self.settings)[0]["available"])
        gguf(self.model)
        rows = self.catalog.scan(self.settings)
        # If the filesystem stamp changes, do not silently attach the old history.
        available = [r for r in rows if r["available"]]
        self.assertEqual(len(available), 1)
        self.assertEqual(len(self.store.results(first["id"])), 1)
        self.model.write_bytes(self.model.read_bytes() + b"replacement")
        rows = self.catalog.scan(self.settings)
        current = next(r for r in rows if r["available"])
        self.assertNotEqual(current["id"], available[0]["id"])
        self.assertFalse(current["identity_verified"])

    def test_native_gguf_context_uses_model_architecture(self):
        gguf(self.model, context=32768)
        row, = self.catalog.scan(self.settings)
        self.assertEqual(row["context_limit"], 32768)

    def test_cancel_hash_and_failed_ollama_scan_do_not_remove_prior_ollama(self):
        row = self.catalog.scan(self.settings)[0]
        flag = threading.Event(); flag.set()
        with self.assertRaises(InterruptedError):
            self.catalog.hash_model(row["id"], flag)
        self.assertFalse(self.store.models()[0]["identity_verified"])
        self.store.upsert_model({"backend": "ollama", "locator": "http://localhost:11434/a",
                                 "host": "http://localhost:11434", "tag": "a", "name": "a",
                                 "digest": "abc", "available": True})
        self.catalog.ollama_client_factory = lambda host: (_ for _ in ()).throw(RuntimeError("offline"))
        self.catalog.scan({**self.settings, "backend_hosts": {"Ollama": "http://localhost:11434"}})
        self.assertTrue(next(r for r in self.store.models() if r["backend"] == "ollama")["available"])
        self.assertTrue(self.catalog.errors)

    def test_delete_blocks_active_process_and_preserves_result(self):
        row = self.catalog.scan(self.settings)[0]
        self.store.save_result({"model_id": row["id"], "status": "complete"})
        with patch("model_studio.catalog.local_model_processes", return_value=[123]):
            with self.assertRaises(RuntimeError):
                self.catalog.delete_model(row["id"], self.settings)
        self.assertTrue(self.model.exists())
        self.assertTrue(self.store.models()[0]["available"])
        with patch("model_studio.catalog.local_model_processes", return_value=[]):
            self.catalog.delete_model(row["id"], self.settings)
        self.assertFalse(self.model.exists())
        self.assertEqual(len(self.store.results(row["id"])), 1)

    def test_digest_proven_move_relinks_installation_and_history(self):
        settings = {**self.settings, "model_aliases": {"gguf": {str(self.model.resolve()).casefold(): "Старое имя"}}}
        first = self.catalog.scan(settings)[0]
        self.catalog.hash_model(first["id"])
        self.store.save_result({"model_id": first["id"], "status": "completed"})
        moved = self.root / "другая-папка"
        moved.mkdir()
        target = moved / self.model.name
        self.model.rename(target)
        rows = self.catalog.scan(settings)
        provisional = next(r for r in rows if r["available"])
        self.assertNotEqual(provisional["id"], first["id"])
        self.assertFalse(provisional["identity_verified"])
        linked = self.catalog.hash_model(provisional["id"])
        self.assertEqual(linked["id"], first["id"])
        self.assertEqual(linked["name"], "Старое имя")
        self.assertEqual(len(self.store.models()), 1)
        self.assertEqual(len(self.store.results(first["id"])), 1)
        installs = self.store.installations()
        self.assertEqual(len(installs), 2)
        self.assertEqual(sum(i["available"] for i in installs), 1)
        self.assertEqual(self.catalog.scan(settings)[0]["id"], first["id"])

    def test_external_llama_is_discovered_without_ownership_or_deletion(self):
        class FakeLlama:
            host = "http://127.0.0.1:8081"

            def list_models(self):
                return [{"id": "loaded-model", "name": "loaded-model",
                         "meta": {"n_ctx": 8192, "size": 123}}]

        catalog = Catalog(self.store, llama_client_factory=lambda host: FakeLlama())
        settings = {**self.settings, "enable_external_llama": True,
                    "external_host": "http://127.0.0.1:8081"}
        row = next(r for r in catalog.scan(settings) if r["backend"] == "llama.cpp")
        self.assertEqual(row["context_limit"], 8192)
        self.assertEqual(row["tag"], "loaded-model")
        self.assertFalse(row["identity_verified"])
        with self.assertRaises(RuntimeError):
            catalog.delete_model(row["id"], settings)
        catalog.llama_client_factory = lambda host: (_ for _ in ()).throw(RuntimeError("offline"))
        catalog.scan(settings)
        self.assertTrue(next(r for r in self.store.models() if r["id"] == row["id"])["available"])
        self.assertTrue(catalog.errors)

    def test_mmproj_sidecar_is_present_but_not_testable(self):
        sidecar = self.root / "vision-mmproj.gguf"
        gguf(sidecar)
        rows = self.catalog.scan(self.settings)
        self.assertFalse(next(r for r in rows if r["path"] == str(sidecar.resolve()))["testable"])
        self.assertTrue(next(r for r in rows if r["path"] == str(self.model.resolve()))["testable"])
