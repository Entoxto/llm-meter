import json
from pathlib import Path
import struct
import tempfile
import threading
import unittest
from unittest.mock import Mock
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from engine import Client
from inventory import (gguf_metadata, scan_gguf, delete_gguf, fingerprint,
                       delete_ollama, testable_gguf)
from model_studio.storage import Store
from runtime_profiles import runtime_for
from model_aliases import alias_for, display_name, set_alias, unique_labels


def gguf(path):
    def string(value):
        data = value.encode()
        return struct.pack("<Q", len(data)) + data
    data = b"GGUF" + struct.pack("<IQQ", 3, 0, 3)
    for key, value in [("general.architecture", "test"), ("general.name", "test model")]:
        data += string(key) + struct.pack("<I", 8) + string(value)
    data += string("general.file_type") + struct.pack("<II", 4, 15)
    path.write_bytes(data)


class InventoryTests(unittest.TestCase):
    def test_gguf_labels_hide_duplicate_paths_but_keep_exact_selection(self):
        paths = [r"C:\models\bonsai.gguf", r"D:\other\bonsai.gguf", r"C:\models\other.gguf"]
        labels = unique_labels((path, display_name({}, "gguf", path)) for path in paths)
        self.assertEqual(set(labels.values()), set(paths))
        self.assertIn("other.gguf", labels)
        self.assertEqual(len(labels), 3)
        self.assertNotIn("C:\\models", " ".join(labels))

    def test_projector_is_not_offered_as_a_language_model(self):
        self.assertFalse(testable_gguf({"name": "vision-mmproj.gguf", "architecture": "clip"}))
        self.assertTrue(testable_gguf({"name": "ternary-model.gguf", "architecture": "qwen35"}))
        self.assertTrue(testable_gguf({"name": "unknown.gguf", "architecture": None}))

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_metadata_and_scoped_single_file_deletion(self):
        models = self.root / "models"
        models.mkdir()
        chosen, companion = models / "test.gguf", models / "mmproj.gguf"
        gguf(chosen)
        gguf(companion)
        outside = self.root / "outside.gguf"
        gguf(outside)
        rows, errors = scan_gguf([str(models)])
        self.assertFalse(errors)
        self.assertEqual(len(rows), 2)
        row = next(r for r in rows if r["path"] == str(chosen))
        self.assertEqual(row["quant"], "Q4_K_M")
        self.assertEqual(row["architecture"], "test")
        delete_gguf(row, [str(models)])
        self.assertFalse(chosen.exists())
        self.assertTrue(companion.exists())
        self.assertTrue(outside.exists())

    def test_changed_file_and_outside_root_cannot_be_deleted(self):
        path = self.root / "test.gguf"
        gguf(path)
        row = scan_gguf([str(self.root)])[0][0]
        with self.assertRaises(RuntimeError):
            delete_gguf(row, [str(self.root / "other")])
        path.write_bytes(path.read_bytes() + b"changed")
        with self.assertRaisesRegex(RuntimeError, "изменился"):
            delete_gguf(row, [str(self.root)])
        self.assertTrue(path.exists())

    def test_malformed_metadata_is_bounded_and_still_listed(self):
        path = self.root / "broken.gguf"
        path.write_bytes(b"GGUF" + struct.pack("<IQQQ", 3, 0, 1, 2**60))
        rows, errors = scan_gguf([str(self.root)])
        self.assertEqual(len(rows), 1)
        self.assertIn("error", rows[0])
        with self.assertRaises(ValueError):
            gguf_metadata(path)

    def test_tokenizer_string_array_preserves_the_following_metadata(self):
        path = self.root / "tokenizer.gguf"

        def string(value):
            return struct.pack("<Q", len(value)) + value

        header = b"GGUF" + struct.pack("<IQQ", 3, 0, 2)
        array = string(b"tokenizer.ggml.tokens") + struct.pack("<IIQ", 9, 8, 3)
        array += b"".join(string(token) for token in (b"", b"token", b"x" * 8193))
        architecture = string(b"general.architecture") + struct.pack("<I", 8) + string(b"test")
        path.write_bytes(header + array + architecture)
        self.assertEqual(gguf_metadata(path)["general.architecture"], "test")

        path.write_bytes(header + array[:-1])
        rows, errors = scan_gguf([], [path])
        self.assertFalse(errors)
        self.assertIn("Неполный GGUF metadata", rows[0]["error"])

    def test_settings_preserve_removed_default_folder(self):
        store = Store(self.root / "studio.db")
        store.save_settings({"model_dirs": [], "server_exe": "test"})
        self.assertEqual(store.settings()["model_dirs"], [])

    def test_aliases_are_persistent_labels_not_model_identifiers(self):
        model = self.root / "original.gguf"
        gguf(model)
        settings = {"model_dirs": [str(self.root)], "server_exe": ""}
        set_alias(settings, "gguf", model, "Моя модель")
        set_alias(settings, "ollama", "org/model:latest", "Локальная модель",
                  "http://127.0.0.1:11434")
        store = Store(self.root / "studio.db")
        store.save_settings(settings)
        loaded = store.settings()
        labels = unique_labels([(str(model), display_name(loaded, "gguf", model))])
        self.assertEqual(labels["Моя модель"], str(model))
        self.assertTrue(model.is_file())
        self.assertEqual(display_name(loaded, "ollama", "org/model:latest",
                                      "http://localhost:11434"), "org/model:latest")
        self.assertEqual(alias_for(loaded, "ollama", "org/model:latest",
                                   "http://127.0.0.1:11434"), "Локальная модель")
        self.assertEqual(unique_labels([("one", "Alias"), ("two", "Alias")]),
                         {"Alias": "one", "Alias (2)": "two"})
        set_alias(loaded, "gguf", model, "")
        self.assertEqual(display_name(loaded, "gguf", model), "original.gguf")

    def test_local_runtime_registry_survives_older_settings_file(self):
        path = self.root / "settings.json"
        path.write_text(json.dumps({"model_dirs": [], "server_exe": "normal.exe"}), encoding="utf-8")
        path.with_name("runtime_profiles.local.json").write_text(json.dumps({
            "runtime_profiles": {"mtp": {"executable": "mtp.exe"}},
            "model_profiles": {"C:/models/test.gguf": "mtp"}}), encoding="utf-8")
        store = Store(self.root / "studio.db")
        store.import_legacy(self.root)
        settings = store.settings()
        self.assertEqual(settings["runtime_profiles"]["mtp"]["executable"], "mtp.exe")
        self.assertEqual(settings["server_exe"], "normal.exe")

        profile = runtime_for(settings, "C:/models/test.gguf", settings["server_exe"])
        self.assertEqual(profile["executable"], "mtp.exe")
        self.assertEqual(profile["id"], "mtp")
        fallback = runtime_for(settings, "C:/models/other.gguf", settings["server_exe"])
        self.assertEqual(fallback["executable"], "normal.exe")

    def test_ollama_unloads_then_deletes_only_selected_tag(self):
        row = {"name": "test:tag", "digest": "abc", "size": 100}
        other = {"name": "other", "digest": "def", "size": 200}
        client = Mock()
        client.list_models.side_effect = [[row, other], [other]]
        client.loaded_models.side_effect = [[row], []]
        delete_ollama(client, row, True)
        calls = client.request.call_args_list
        self.assertEqual(calls[0].args, ("/api/generate", {"model": "test:tag", "keep_alive": 0, "stream": False}))
        self.assertEqual(calls[1].args, ("/api/delete", {"model": "test:tag"}))
        self.assertEqual(calls[1].kwargs["method"], "DELETE")

    def test_newly_loaded_ollama_requires_new_confirmation(self):
        row = {"name": "test", "digest": "abc", "size": 100}
        client = Mock()
        client.list_models.return_value = [row]
        client.loaded_models.return_value = [row]
        with self.assertRaises(RuntimeError):
            delete_ollama(client, row, False)
        client.request.assert_not_called()

    def test_delete_transport_empty_success_and_shared_tag_preserved(self):
        row = {"name": "selected", "digest": "same-weights", "size": 100}
        shared = dict(row, name="shared-tag")
        models, loaded, calls = [row, shared], [row], []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, value=None):
                body = json.dumps(value).encode() if value is not None else b""
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                self.reply({"models": models if self.path == "/api/tags" else loaded})

            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                calls.append((self.path, payload))
                loaded.clear()
                self.reply({"done": True})

            def do_DELETE(self):
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                calls.append((self.path, payload))
                models[:] = [m for m in models if m["name"] != payload["model"]]
                self.reply()

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .05}, daemon=True)
        thread.start()
        try:
            delete_ollama(Client(f"http://127.0.0.1:{server.server_port}"), row, True)
            self.assertEqual(models, [shared])
            self.assertEqual(calls[-1], ("/api/delete", {"model": "selected"}))
            self.assertFalse(loaded)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


if __name__ == "__main__":
    unittest.main()
