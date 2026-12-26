import base64
import json
import io
import os
import sys
from pathlib import Path
import socket
import subprocess
import secrets
import tempfile
import time
import unittest
from urllib.request import Request, urlopen
from unittest.mock import patch, Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from model_studio.integrations.opencode import _web_url, connection_config, executable, launch


class OpenCodeTests(unittest.TestCase):
    def setUp(self):
        available = patch("model_studio.integrations.opencode.browser_host.available", return_value=False)
        available.start()
        self.addCleanup(available.stop)
        owned = patch("model_studio.integrations.opencode._owned_web", None)
        owned.start()
        self.addCleanup(owned.stop)

    def test_windows_npm_text_shim_resolves_to_platform_binary(self):
        from model_studio.integrations.opencode import _windows_executable
        with tempfile.TemporaryDirectory() as folder, patch(
                "model_studio.integrations.opencode.platform.machine", return_value="AMD64"):
            root = Path(folder)
            shim = root / "node_modules/@opencode/cli/bin/opencode.exe"
            shim.parent.mkdir(parents=True)
            shim.write_text('echo "Error: no binary"')
            self.assertIsNone(_windows_executable(shim))
            native = shim.parent.parent / "node_modules/@opencode/cli-windows-x64/bin/opencode.exe"
            native.parent.mkdir(parents=True)
            native.write_bytes(b"MZ")
            wrapper = root / "opencode.cmd"
            wrapper.write_text("@echo off")
            self.assertEqual(_windows_executable(shim), native.resolve())
            self.assertEqual(_windows_executable(wrapper), native.resolve())

    def test_web_url_uses_owned_server_reported_ephemeral_port(self):
        process = Mock()
        process.poll.return_value = None
        process.stdout = io.StringIO("server listening on http://127.0.0.1:65432\n")
        with patch("model_studio.integrations.opencode.socket.create_connection") as connect:
            self.assertEqual(_web_url(process), "http://127.0.0.1:65432")
        connect.assert_called_once_with(("127.0.0.1", 65432), timeout=2)

    def test_v2_ollama_uses_runtime_model_and_native_provider(self):
        session = dict(status="ready", backend="ollama", model="outdated",
                       model_id="a/b:q4", host="http://127.0.0.1:11434/v1",
                       context=98304, effective_context=65536)
        config = connection_config(session)
        self.assertEqual(config["model"], {"providerID": "ollama", "model": "a/b:q4"})
        self.assertEqual(config["providers"]["ollama"]["settings"]["baseURL"],
                         "http://127.0.0.1:11434/v1")
        self.assertEqual(config["providers"]["ollama"]["models"]["a/b:q4"]["limit"],
                         {"context": 65536, "output": 65536})
        self.assertEqual(config["permissions"], [
            {"action": "browser", "resource": "*", "effect": "deny"},
            {"action": "subagent", "resource": "*", "effect": "deny"},
        ])
        self.assertEqual(config["policies"], [
            {"action": "tool.use", "resource": "subagent:*", "effect": "deny"},
        ])
        self.assertNotIn("provider", config)
        self.assertEqual(config["providers"]["ollama"]["package"], "@opencode/ai/providers/openai-compatible")

    def test_v2_llama_cpp_uses_explicit_compatible_provider(self):
        config = connection_config(dict(status="ready", backend="llama.cpp", model="test",
                                        host="http://127.0.0.1:8081", context=32768))
        self.assertEqual(config["model"], {"providerID": "studio-local", "model": "test"})
        provider = config["providers"]["studio-local"]
        self.assertEqual(provider["package"], "@opencode/ai/providers/openai-compatible")
        self.assertEqual(provider["settings"]["baseURL"], "http://127.0.0.1:8081/v1")
        self.assertIn("test", provider["models"])

    def test_subagent_opt_in_leaves_open_code_permission_defaults(self):
        session = dict(status="ready", model="fixture", host="http://127.0.0.1:8081")
        self.assertEqual(connection_config(session, 1)["permission"], {"task": "deny"})
        self.assertNotIn("permission", connection_config(session, 1, allow_subagents=True))
        opted_in = connection_config(session, 2, allow_subagents=True)
        self.assertNotIn("policies", opted_in)
        self.assertEqual(opted_in["permissions"],
                         [{"action": "browser", "resource": "*", "effect": "deny"}])

    def test_only_matching_explicit_project_model_aliases_are_reinstated(self):
        from model_studio.integrations.opencode import _include_project_model_aliases
        model = "D:/models/example.gguf"
        session = dict(status="ready", backend="llama.cpp", model_id=model,
                       host="http://127.0.0.1:8081", context=32768)
        local = {
            "package": "@opencode/ai/providers/openai-compatible",
            "settings": {"baseURL": "http://127.0.0.1:8081/v1", "apiKey": "ignore-fixture"},
            "models": {
                "qwen4": {"modelID": model, "limit": {"context": 1}},
                "other": {"modelID": "D:/models/other.gguf"},
                model: {},
                "disabled": {"modelID": model, "disabled": True},
            },
        }
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            path = folder / "opencode.json"
            original = json.dumps({"providers": {"local": local}, "permissions": [{"untrusted": True}]})
            path.write_text(original, encoding="utf-8")
            config = connection_config(session)
            _include_project_model_aliases(config, folder)
            source = config["providers"]["studio-local"]
            restored = config["providers"]["local"]
            self.assertEqual(restored["models"], {
                "qwen4": {**source["models"][model], "name": f"{model} (local/qwen4)"},
            })
            self.assertEqual(restored["settings"], {"baseURL": local["settings"]["baseURL"]})
            self.assertEqual(config["model"], {"providerID": "studio-local", "model": model})
            self.assertEqual(path.read_text(encoding="utf-8"), original)

            for other in (
                {**local, "settings": {"baseURL": "http://127.0.0.1:8082/v1"}},
                {**local, "package": "@opencode/ai/providers/elsewhere"},
                {**local, "models": {"qwen4": {"modelID": "elsewhere.gguf"}}},
            ):
                path.write_text(json.dumps({"providers": {"local": other}}), encoding="utf-8")
                config = connection_config(session)
                _include_project_model_aliases(config, folder)
                self.assertNotIn("local", config["providers"])
            path.write_text("{", encoding="utf-8")
            _include_project_model_aliases(config, folder)
            self.assertNotIn("local", config["providers"])

    def test_project_gguf_alias_confirms_every_local_shard_through_link(self):
        from model_studio.integrations.opencode import _same_local_gguf
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            current = root / "current"
            current.mkdir()
            older = root / "older"
            if os.name == "nt":
                subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(older), str(current)],
                               check=True, capture_output=True)
            else:
                older.symlink_to(current, target_is_directory=True)
            shard1, shard2 = "a-00001-of-00002.gguf", "a-00002-of-00002.gguf"
            (current / shard1).touch()
            (current / shard2).touch()
            endpoint = "http://127.0.0.1:8081/v1"
            self.assertTrue(_same_local_gguf(str(older / shard1), str(current / shard1), endpoint))
            self.assertFalse(_same_local_gguf(str(older / shard2), str(current / shard1), endpoint))
            self.assertFalse(_same_local_gguf(str(older / shard1), str(current / shard1),
                                              "http://192.0.2.1:8081/v1"))
            self.assertFalse(_same_local_gguf(r"\\server\share\a.gguf", str(current / shard1), endpoint))
            (current / shard2).unlink()
            self.assertFalse(_same_local_gguf(str(older / shard1), str(current / shard1), endpoint))

    def test_stopped_session_cannot_open_client(self):
        with self.assertRaises(ValueError):
            connection_config({"status": "stopped"})

    def test_v2_launch_uses_private_app_config_without_project_writes(self):
        with tempfile.TemporaryDirectory(prefix="Проект & ") as folder, \
             tempfile.TemporaryDirectory(prefix="Studio-data-") as data:
            with patch.dict(os.environ, {"MODEL_STUDIO_DATA_DIR": data,
                                      "OPENCODE_CONFIG_CONTENT": "stale",
                                      "OPENCODE_CONFIG_DIR": "stale"}), \
                 patch("model_studio.integrations.opencode.executable", return_value=Path("C:/opencode.exe")), \
                 patch("model_studio.integrations.opencode.subprocess.run",
                       side_effect=[Mock(returncode=0, stdout="opencode v2.0.15"),
                                    Mock(returncode=0, stdout="--hostname --port")]), \
                 patch("model_studio.integrations.opencode.subprocess.Popen", return_value=Mock(pid=123)) as popen, \
                 patch("model_studio.integrations.opencode._web_url",
                       return_value="http://127.0.0.1:65432"), \
                 patch("model_studio.integrations.opencode.HTTPConnection") as connection, \
                 patch("model_studio.integrations.opencode.webbrowser.open", return_value=True) as browser:
                connection.return_value.getresponse.return_value = Mock(status=404)
                result = launch(folder, dict(status="ready", backend="ollama", model_id="test",
                                             context=32768, host="http://127.0.0.1:11434"))
            args, kwargs = popen.call_args
            self.assertEqual(args[0], [str(Path("C:/opencode.exe")), "serve", "--hostname",
                                        "127.0.0.1", "--port", "0"])
            self.assertEqual(kwargs["cwd"], Path(folder).resolve())
            self.assertEqual(kwargs["creationflags"], getattr(subprocess, "CREATE_NO_WINDOW", 0))
            self.assertEqual(kwargs["stdout"], subprocess.PIPE)
            self.assertEqual(result["url"], "http://127.0.0.1:65432")
            self.assertTrue(kwargs["env"]["OPENCODE_PASSWORD"])
            opened = browser.call_args.args[0]
            self.assertTrue(opened.startswith("http://127.0.0.1:65432/connect#"))
            code = opened.split("#", 1)[1]
            pairing = json.loads(base64.urlsafe_b64decode(code + "=" * (-len(code) % 4)))
            self.assertEqual(pairing, {"username": "opencode",
                                       "password": kwargs["env"]["OPENCODE_PASSWORD"]})
            self.assertNotIn(kwargs["env"]["OPENCODE_PASSWORD"], result["url"])
            self.assertNotIn("shell", kwargs)
            self.assertEqual(kwargs["env"]["OPENCODE_DISABLE_PROJECT_CONFIG"], "1")
            self.assertNotIn("OPENCODE_CONFIG_CONTENT", kwargs["env"])
            self.assertNotIn("OPENCODE_CONFIG_DIR", kwargs["env"])
            config_root = Path(kwargs["env"]["XDG_CONFIG_HOME"])
            self.assertTrue(config_root.is_relative_to(Path(data)))
            config = json.loads((config_root / "opencode" / "opencode.json").read_text(encoding="utf-8"))
            self.assertIn("-opencode.browser", config["plugins"])
            self.assertEqual(config["model"], {"providerID": "ollama", "model": "test"})
            self.assertEqual(config["providers"]["ollama"]["models"]["test"]["limit"]["output"], 8192)
            self.assertEqual(list(Path(folder).iterdir()), [])

    def test_host_failure_disables_plugin_without_stopping_model(self):
        from model_studio.integrations import opencode
        with tempfile.TemporaryDirectory() as folder, \
             patch.dict(os.environ, {"MODEL_STUDIO_DATA_DIR": folder}), \
             patch.object(opencode, "executable", return_value=Path("C:/opencode.exe")), \
             patch.object(opencode, "_version", return_value=(2, 4)), \
             patch.object(opencode.subprocess, "run", return_value=Mock(returncode=0, stdout="--hostname --port")), \
             patch.object(opencode.subprocess, "Popen") as popen, \
             patch.object(opencode, "_web_url", return_value="http://127.0.0.1:65432"), \
             patch.object(opencode.webbrowser, "open", return_value=True), \
             patch.object(opencode, "_browser_url", return_value="http://127.0.0.1:65432"), \
             patch.object(opencode.browser_host, "available", return_value=True), \
             patch.object(opencode.browser_host, "BrowserHost") as host, \
             patch.object(opencode, "_disable_browser") as disable:
            popen.return_value.pid = 123
            popen.return_value.poll.return_value = None
            host.return_value.start.side_effect = RuntimeError("not attached")
            result = launch(folder, dict(status="ready", model="test", context=32768,
                                        host="http://127.0.0.1:8080"))
            self.assertEqual(result["browser"]["status"], "unavailable")
            disable.assert_called_once()
            config = disable.call_args.args[1]
            self.assertTrue(host.call_args.kwargs["native_permissions"])
            self.assertTrue(config["plugins"][0]["options"]["native_permissions"])
            self.assertEqual(config["permissions"], [{"action": "subagent", "resource": "*", "effect": "deny"}])
            popen.return_value.terminate.assert_not_called()
            opencode.stop_web()
            host.return_value.close.assert_called_once()

    def test_v2_terminal_uses_private_standalone_config_and_owns_no_web_process(self):
        from model_studio.integrations import opencode

        existing_web = {"process": Mock()}
        with tempfile.TemporaryDirectory() as folder, tempfile.TemporaryDirectory() as data, \
             patch.dict(os.environ, {"MODEL_STUDIO_DATA_DIR": data}), \
             patch.object(opencode, "_owned_web", existing_web), \
             patch.object(opencode, "executable", return_value=Path("C:/opencode.exe")), \
             patch.object(opencode, "_version", return_value=(2, 4)), \
             patch.object(opencode.subprocess, "run", return_value=Mock(returncode=0, stdout="--standalone")), \
             patch.object(opencode.subprocess, "Popen", return_value=Mock(pid=321)) as popen, \
             patch.object(opencode.webbrowser, "open") as browser:
            result = launch(folder, {"status": "ready", "model": "fixture",
                                     "context": 32768, "host": "http://127.0.0.1:8081"}, mode="tui")
            self.assertIs(opencode._owned_web, existing_web)
            args, kwargs = popen.call_args
            self.assertEqual(args[0], [str(Path("C:/opencode.exe")), "--standalone", str(Path(folder).resolve())])
            self.assertEqual(kwargs["cwd"], Path(folder).resolve())
            self.assertEqual(kwargs["creationflags"], getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
            self.assertTrue(all(kwargs[name] is None for name in ("stdin", "stdout", "stderr")))
            config_path = Path(kwargs["env"]["XDG_CONFIG_HOME"]) / "opencode" / "opencode.json"
            config = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertEqual(config["model"], {"providerID": "studio-local", "model": "fixture"})
            self.assertEqual(config["providers"]["studio-local"]["models"]["fixture"]["limit"],
                             {"context": 32768, "output": 32768})
            self.assertEqual(config["providers"]["studio-local"]["settings"]["baseURL"], "http://127.0.0.1:8081/v1")
            self.assertEqual(config["plugins"], ["-opencode.browser"])
            self.assertIn({"action": "subagent", "resource": "*", "effect": "deny"},
                          config["permissions"])
            self.assertEqual(result["mode"], "tui")
            self.assertNotIn("url", result)
            browser.assert_not_called()
            existing_web["process"].terminate.assert_not_called()

    def test_v1_launch_keeps_inline_configuration(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch("model_studio.integrations.opencode.executable", return_value=Path("C:/opencode.exe")), \
                 patch("model_studio.integrations.opencode.subprocess.run",
                       side_effect=[Mock(returncode=0, stdout="opencode 1.9.0"),
                                    Mock(returncode=0, stdout="OpenCode")]), \
                 patch("model_studio.integrations.opencode.subprocess.Popen", return_value=Mock(pid=321)) as popen:
                launch(folder, dict(status="ready", model="test", context=32768,
                                    host="http://127.0.0.1:8080"), mode="tui")
            args, kwargs = popen.call_args
            self.assertNotIn("--standalone", args[0])
            config = json.loads(kwargs["env"]["OPENCODE_CONFIG_CONTENT"])
            self.assertEqual(config["model"], "studio-local/test")
            self.assertEqual(config["provider"]["studio-local"]["models"]["test"]["limit"]["output"], 8192)
            self.assertIn("provider", config)
            self.assertEqual(config["permission"], {"task": "deny"})

    def test_web_launch_failure_terminates_only_owned_child(self):
        with tempfile.TemporaryDirectory() as folder, \
             patch("model_studio.integrations.opencode.executable", return_value=Path("C:/opencode.exe")), \
             patch("model_studio.integrations.opencode.subprocess.run",
                   side_effect=[Mock(returncode=0, stdout="opencode v2.0.15"),
                                Mock(returncode=0, stdout="--hostname --port")]), \
             patch("model_studio.integrations.opencode.subprocess.Popen") as popen, \
             patch("model_studio.integrations.opencode._web_url",
                   side_effect=RuntimeError("web failed")):
            popen.return_value.poll.return_value = None
            with self.assertRaisesRegex(RuntimeError, "web failed"):
                launch(folder, dict(status="ready", model="test", context=32768,
                                    host="http://127.0.0.1:8080"))
        popen.return_value.terminate.assert_called_once()
        popen.return_value.wait.assert_called_once_with(timeout=5)

    def test_repeated_web_launch_reuses_owned_process_and_stop_is_scoped(self):
        from model_studio.integrations import opencode
        with tempfile.TemporaryDirectory() as folder, \
             patch.object(opencode, "_owned_web", None), \
             patch("model_studio.integrations.opencode.executable", return_value=Path("C:/opencode.exe")), \
             patch("model_studio.integrations.opencode.subprocess.run",
                   side_effect=[Mock(returncode=0, stdout="opencode v2.4.5"),
                                Mock(returncode=0, stdout="--hostname --port"),
                                Mock(returncode=0, stdout="opencode v2.4.5")]), \
             patch("model_studio.integrations.opencode.subprocess.Popen") as popen, \
             patch("model_studio.integrations.opencode._web_url",
                   return_value="http://127.0.0.1:65432"), \
             patch.object(opencode, "HTTPConnection") as connection, \
             patch("model_studio.integrations.opencode.webbrowser.open", return_value=True) as browser:
            codes = ["A" * 22, "B" * 22]
            connection.return_value.getresponse.side_effect = [
                Mock(status=200, read=Mock(return_value=json.dumps({"code": code, "expires_in": 300}).encode()))
                for code in codes
            ]
            popen.return_value.pid = 123
            popen.return_value.poll.return_value = None
            snapshot = dict(status="ready", model="test", context=32768,
                            host="http://127.0.0.1:8080", session_id="s1")
            first = launch(folder, snapshot)
            second = launch(folder, snapshot)
            self.assertEqual(first, second)
            self.assertEqual(popen.call_count, 1)
            self.assertEqual([call.args[0] for call in browser.call_args_list],
                             ["http://127.0.0.1:65432/auth/connect/" + code for code in codes])
            self.assertEqual(connection.call_count, 2)
            self.assertEqual(first["url"], "http://127.0.0.1:65432")
            self.assertNotIn("auth_url", first)
            self.assertNotIn("password", first)
            opencode.stop_web()
            popen.return_value.terminate.assert_called_once()
            popen.return_value.wait.assert_called_once_with(timeout=5)

    def test_pairing_auth_failure_does_not_open_a_legacy_link(self):
        from model_studio.integrations import opencode
        with patch.object(opencode, "HTTPConnection") as connection:
            connection.return_value.getresponse.return_value = Mock(status=401)
            with self.assertRaisesRegex(RuntimeError, r"HTTP 401"):
                opencode._browser_url("http://127.0.0.1:65432", "fixture")
        connection.assert_called_once_with("127.0.0.1", 65432, timeout=5)
        connection.return_value.close.assert_called_once()

    def test_pairing_rejects_non_local_endpoint_and_malformed_code(self):
        from model_studio.integrations import opencode
        with patch.object(opencode, "HTTPConnection") as connection:
            with self.assertRaisesRegex(RuntimeError, "частный локальный сервер"):
                opencode._browser_url("http://example.test:65432", "fixture")
            connection.assert_not_called()
            connection.return_value.getresponse.return_value = Mock(
                status=200, read=Mock(return_value=b'{"code":"//evil.test/path"}'))
            with self.assertRaisesRegex(RuntimeError, "одноразовый код"):
                opencode._browser_url("http://127.0.0.1:65432", "fixture")

    @unittest.skipUnless(os.environ.get("MODEL_STUDIO_LIVE_OPENCODE") == "1",
                         "requires installed OpenCode and running Ollama")
    def test_installed_v2_private_server_registers_both_provider_modes(self):
        with urlopen("http://127.0.0.1:11434/api/tags", timeout=2) as response:
            tag = json.load(response)["models"][0]["name"]
        for backend, provider in (("ollama", "ollama"), ("llama.cpp", "studio-local")):
            with self.subTest(backend=backend):
                self._assert_private_provider(tag, backend, provider)

    def _assert_private_provider(self, tag, backend, provider):
        with tempfile.TemporaryDirectory(prefix="studio-opencode-live-") as root:
            config_dir = Path(root) / "opencode"
            config_dir.mkdir()
            config = connection_config(dict(status="ready", backend=backend, model_id=tag,
                                            host="http://127.0.0.1:11434", context=32768))
            (config_dir / "opencode.json").write_text(json.dumps(config), encoding="utf-8")
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            env = os.environ.copy()
            password = secrets.token_urlsafe(24)
            env.update(XDG_CONFIG_HOME=root, OPENCODE_DISABLE_PROJECT_CONFIG="1",
                       OPENCODE_PASSWORD=password)
            proc = subprocess.Popen([str(executable()), "serve", "--hostname", "127.0.0.1",
                                     "--port", str(port)], cwd=root, env=env,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            try:
                models = []
                deadline = time.monotonic() + 12
                while time.monotonic() < deadline:
                    try:
                        token = base64.b64encode(f"opencode:{password}".encode()).decode()
                        request = Request(f"http://127.0.0.1:{port}/api/model",
                                          headers={"Authorization": "Basic " + token})
                        with urlopen(request, timeout=2) as response:
                            models = json.load(response).get("data") or []
                    except OSError:
                        pass
                    if any(row.get("id") == tag and row.get("providerID") == provider
                           for row in models):
                        break
                    time.sleep(0.3)
                self.assertTrue(any(row.get("id") == tag and row.get("providerID") == provider
                                    for row in models), models[:2])
            finally:
                proc.terminate()
                proc.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
