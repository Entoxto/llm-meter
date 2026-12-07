"""Session invariants without a server or GPU."""
from __future__ import annotations

import sys
import base64
import socket
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from engine import Cancelled
from model_studio.configuration import LaunchConfig, effective_context_matches
from model_studio.domain import SessionBusy, StreamChunk
from model_studio.session import SessionController
from model_studio.backends.process import ManagedRuntime


class FakeBackend:
    stream_timeout = 300
    backend = "llama.cpp"
    host = "http://127.0.0.1:8081"
    context = 4096
    local = False
    model_info = {"context_limit": 4096}

    def __init__(self, *args, **kwargs):
        self.started = threading.Event()
        self.cancelled = False
        self.fail_chat = False
        self.connected = True

    def prepare(self, model):
        return {"server_version": "fake"}

    def cancel(self):
        self.cancelled = True

    def chat(self, model, messages, max_tokens, temperature, stop):
        yield StreamChunk("text", "partial")
        self.started.set()
        if messages[0]["content"] == "block":
            while not stop.wait(.01):
                pass
            raise Cancelled()
        if self.fail_chat:
            raise RuntimeError("truncated stream")
        yield StreamChunk("reasoning", "why")
        yield {"output_tokens": 2, "tokens_per_second": None}

    def generate(self, model, prompt, tokens, stop):
        if stop.is_set():
            raise Cancelled()
        return {"tokens": tokens, "output_tokens": tokens,
                "generation_seconds": 1, "tokens_per_second": tokens}

    def resident(self, model):
        return {"context_length": 4096}

    def loaded_models(self):
        return [{"name": "C:/models/a.gguf", "context_length": 4096}]

    def request(self, path, timeout=2):
        if not self.connected:
            raise RuntimeError("connection lost")
        return {}


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.events = []
        self.patcher = patch("model_studio.session.LlamaCppBackend", FakeBackend)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        self.addCleanup(self.temp.cleanup)
        self.session = SessionController(self.temp.name, lambda event, payload: self.events.append((event, payload)))
        self.config = LaunchConfig(model="C:/models/a.gguf", managed=False, context=4096)

    def start(self):
        self.session.start(self.config)

    def test_active_configuration_and_chat(self):
        self.start()
        desired = LaunchConfig(model="C:/models/b.gguf", managed=False, context=8192)
        self.assertEqual(desired.context, 8192)
        self.assertEqual(self.session.snapshot["context"], 4096)
        result = self.session.chat([{"role": "user", "content": "hello"}])
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["text"], "partial")
        self.assertEqual(result["reasoning"], "why")
        self.assertEqual(self.session.snapshot["busy"], "idle")
        self.assertIsNone(self.session.snapshot["operation_id"])
        self.assertEqual(self.session.client.stream_timeout, 300)
        self.assertTrue(any(event == "text" and payload["text"] == "partial" for event, payload in self.events))

    def test_cancel_does_not_clear_during_request(self):
        self.start()
        result = []
        worker = threading.Thread(target=lambda: result.append(self.session.chat(
            [{"role": "user", "content": "block"}])))
        worker.start()
        self.assertTrue(self.session.client.started.wait(1))
        self.assertIsNone(self.session.client.stream_timeout)
        self.assertEqual(self.session.snapshot["busy"], "chat")
        with self.assertRaises(SessionBusy):
            self.session.benchmark(runs=1)
        self.assertTrue(self.session.cancel())
        worker.join(2)
        self.assertFalse(worker.is_alive())
        self.assertEqual(result[0]["status"], "cancelled")
        self.assertEqual(result[0]["text"], "partial")
        self.assertEqual(self.session.snapshot["status"], "ready")
        self.assertEqual(self.session.client.stream_timeout, 300)
        self.assertFalse(self.session.cancel())

    def test_chat_error_and_benchmark_cleanup(self):
        self.start()
        self.session.client.fail_chat = True
        result = self.session.chat([{"role": "user", "content": "hello"}])
        self.assertEqual(result["status"], "error")
        self.assertIn("truncated", result["metrics"]["error"])
        with patch("model_studio.session.run_agent_benchmark", return_value={"status": "completed", "runs": [{}, {}]}):
            report = self.session.benchmark(runs=2)
        self.assertEqual(report["status"], "completed")
        self.assertEqual(len(report["runs"]), 2)
        self.assertEqual(report["config"]["context"], 4096)
        self.assertEqual(self.session.snapshot["busy"], "idle")

    def test_chat_disables_deadline_and_restores_transport_after_error(self):
        self.start()
        client = self.session.client
        def thinking_stream(*args):
            self.assertIsNone(client.stream_timeout)
            yield StreamChunk("reasoning", "thinking")
            raise RuntimeError("stream failed")
        with patch.object(client, "chat", side_effect=thinking_stream):
            result = self.session.chat([{"role": "user", "content": "Hello"}], max_tokens=3500)
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["reasoning"], "thinking")
        self.assertEqual(client.stream_timeout, 300)
        self.assertEqual(self.session.snapshot["busy"], "idle")

    def test_benchmark_disables_generation_deadline_and_restores_it_on_error(self):
        self.start()
        client = self.session.client
        def failing_measurement(*args, **kwargs):
            self.assertIsNone(client.stream_timeout)
            raise RuntimeError("measurement failed")
        with patch("model_studio.session.run_agent_benchmark", side_effect=failing_measurement):
            with self.assertRaisesRegex(RuntimeError, "measurement failed"):
                self.session.benchmark()
        self.assertEqual(client.stream_timeout, 300)
        self.assertEqual(self.session.snapshot["busy"], "idle")

    def test_external_llama_unload_only_disconnects(self):
        self.start()
        self.assertEqual(self.session.unload()["status"], "stopped")
        self.assertIsNone(self.session.client)

    def test_lost_external_connection_marks_disconnected(self):
        self.start()
        self.session.client.fail_chat = True
        self.session.client.connected = False
        self.assertEqual(self.session.chat([{"role": "user", "content": "hello"}])["status"], "error")
        self.assertEqual(self.session.snapshot["status"], "disconnected")
        self.assertEqual(self.session.unload()["status"], "stopped")

    def test_emitter_failure_still_releases_busy_state(self):
        self.start()
        def broken_emit(event, payload):
            if event in ("text", "error", "chat_finished"):
                raise RuntimeError("UI delivery failed")
        self.session.emit = broken_emit
        with self.assertRaises(RuntimeError):
            self.session.chat([{"role": "user", "content": "hello"}])
        self.assertEqual(self.session.snapshot["busy"], "idle")

    def test_external_connection_recovers_without_restarting(self):
        self.start()
        client = self.session.client
        client.connected = False
        self.assertEqual(self.session.refresh_status()["status"], "disconnected")
        client.connected = True
        with patch.object(client, "prepare", wraps=client.prepare) as prepare:
            self.assertEqual(self.session.refresh_status()["status"], "ready")
            prepare.assert_called_once_with(self.config.model)
        self.assertIs(self.session.client, client)
        self.assertIsNone(self.session.snapshot["error"])

    def test_ollama_presence_context_and_connection_are_distinct(self):
        self.start()
        client = self.session.client
        client.backend = "ollama"
        with patch.object(client, "loaded_models", return_value=[{"name": self.config.model, "context_length": 4096}]) as loaded:
            self.assertEqual(self.session.refresh_status()["status"], "ready")
            loaded.return_value = [{"name": self.config.model, "context_length": 32768}]
            snapshot = self.session.refresh_status()
            self.assertEqual(snapshot["status"], "context_changed")
            self.assertEqual(snapshot["effective_context"], 32768)
            self.assertEqual(snapshot["context"], 4096)
            with self.assertRaises(RuntimeError):
                self.session.chat([{"role": "user", "content": "hello"}])
            loaded.return_value = []
            self.assertEqual(self.session.refresh_status()["status"], "model_unloaded")
            client.connected = False
            self.assertEqual(self.session.refresh_status()["status"], "disconnected")
            client.connected = True
            loaded.return_value = [{"name": self.config.model, "context_length": 4096}]
            self.assertEqual(self.session.refresh_status()["status"], "ready")
            self.assertIsNone(self.session.snapshot["error"])

    def test_status_poll_does_not_probe_during_an_operation(self):
        self.start()
        with patch.object(self.session.client, "request") as request:
            with self.session.research_operation():
                self.session.refresh_status()
            request.assert_not_called()

    def test_refresh_marks_unexpected_owned_exit_failed(self):
        self.start()
        class ExitedOwner:
            running = False
        self.session._owned = ExitedOwner()
        self.assertEqual(self.session.refresh_status()["status"], "failed")
        self.assertIn("exited", self.session.snapshot["error"])

    def test_conflicting_flags_rejected(self):
        with self.assertRaises(ValueError):
            LaunchConfig(model="C:/a.gguf", executable="C:/server.exe", extra_args=("--port", "8082"))
        with self.assertRaises(ValueError):
            LaunchConfig(model="C:/a.gguf", executable="C:/server.exe", mtp=True)
        with self.assertRaises(ValueError):
            LaunchConfig(model="C:/a.gguf", executable="C:/server.exe", kv_type="q8_0")
        with self.assertRaises(ValueError):
            LaunchConfig(model="C:/a.gguf", executable="C:/server.exe", reasoning="off")
        with self.assertRaises(ValueError):
            LaunchConfig(model="C:/a.gguf", executable="C:/server.exe",
                         extra_args=("--mmproj", "other.gguf"))
        with self.assertRaises(ValueError):
            LaunchConfig(model="tag", backend="ollama", managed=False, mmproj="image.gguf")
        with self.assertRaises(ValueError):
            LaunchConfig(model="C:/a.gguf", managed=False, mmproj="image.gguf")
        self.assertEqual(LaunchConfig.from_dict(self.config.to_dict()).mmproj, "")

    def test_image_chat_requires_confirmed_vision(self):
        self.start()
        image = base64.b64encode(b"\x89PNG\r\n\x1a\nunit-test").decode("ascii")
        messages = [{"role": "user", "content": "hello", "images": [image]}]
        with self.assertRaisesRegex(ValueError, "not confirmed"):
            self.session.chat(messages)
        self.session.client.vision_available = True
        self.assertTrue(self.session.snapshot["vision_available"])
        self.assertEqual(self.session.chat(messages)["status"], "complete")
        with self.assertRaisesRegex(ValueError, "PNG or JPEG"):
            self.session.chat([{"role": "user", "content": "hello", "images": [base64.b64encode(b"GIF89a").decode()]}])

    def test_readiness_timeout_bounds_one_candidate_without_cancelling_the_lease(self):
        config = LaunchConfig("model.gguf", executable="llama-server.exe")
        with patch("model_studio.session.ManagedRuntime") as runtime:
            runtime.return_value.start.side_effect = RuntimeError("runtime startup timed out")
            with self.session.research_operation() as lease:
                with self.assertRaisesRegex(RuntimeError, "timed out"):
                    lease.start(config, readiness_timeout=120)
                self.assertEqual(runtime.return_value.start.call_args.kwargs["timeout"], 120)
                self.assertFalse(lease.cancel_event.is_set())
                lease.start(self.config)
                self.assertEqual(lease.snapshot["status"], "ready")

    def test_research_lease_keeps_exclusivity_and_restores_with_new_token(self):
        with self.session.research_operation() as lease:
            self.assertEqual(lease.snapshot["busy"], "research")
            lease.start(self.config)
            self.assertEqual(lease.snapshot["busy"], "research")
            old_stop = lease.cancel_event
            self.assertTrue(lease.cancel())
            self.assertEqual(lease.benchmark(runs=1)["status"], "cancelled")
            self.assertTrue(old_stop.is_set())
            fresh_stop = lease.begin_restoration()
            self.assertIsNot(old_stop, fresh_stop)
            self.assertFalse(fresh_stop.is_set())
            lease.unload()
            self.assertEqual(lease.snapshot["busy"], "research")
        self.assertEqual(self.session.snapshot["busy"], "idle")
        self.assertEqual(self.session.snapshot["status"], "stopped")

    def test_managed_server_accepts_small_upward_context_adjustment(self):
        model = Path(self.temp.name) / "selected.gguf"
        server = Path(self.temp.name) / "llama-server.exe"
        model.write_bytes(b"gguf")
        server.write_bytes(b"exe")
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        args_seen = []

        class Process:
            ended = False
            def __init__(self, args, cwd, log):
                args_seen.extend(args)
            def poll(self):
                return 0 if self.ended else None
            def terminate(self):
                self.ended = True
            def wait(self, timeout=None):
                return 0
            def close(self):
                pass

        class Backend:
            def __init__(self, host, context):
                self.client = self
                self.host, self.context = host, context
                self.model_info = {"model_path": str(model), "context_limit": 100096}
            def request(self, path, timeout=None):
                return {"modalities": {"vision": False}} if path == "/props" else {}
            def list_models(self):
                return [{"name": str(model)}]
            def prepare(self, model_id):
                return {}

        config = LaunchConfig(model=str(model), executable=str(server), context=100000,
                              host=f"http://127.0.0.1:{port}", reasoning="off", kv_type="q8_0",
                              capabilities=("reasoning", "kv-cache"), extra_args=("--moe-cache-mib", "5120"))
        runtime = ManagedRuntime(Path(self.temp.name) / "logs")
        with patch("model_studio.backends.process.OwnedProcess", Process), \
             patch("model_studio.backends.process.LlamaCppBackend", Backend):
            client, selected = runtime.start(config, threading.Event(), lambda *_: None)
        self.assertEqual(selected, str(model))
        self.assertEqual(client.context_rounding_tolerance, 255)
        self.assertEqual(args_seen[args_seen.index("-c") + 1], "100000")
        self.assertEqual(args_seen[args_seen.index("--reasoning") + 1], "off")
        self.assertEqual(args_seen[args_seen.index("--cache-type-k") + 1], "q8_0")
        self.assertEqual(args_seen[args_seen.index("--cache-type-v") + 1], "q8_0")
        self.assertEqual(args_seen[args_seen.index("--moe-cache-mib") + 1], "5120")
        self.assertNotIn("--reasoning-budget", args_seen)
        runtime.stop()
        args_seen.clear()
        budget_config = LaunchConfig.from_dict({**config.to_dict(), "reasoning": "on",
            "reasoning_budget": 4096, "capabilities": ["reasoning", "reasoning-budget", "kv-cache"]})
        with patch("model_studio.backends.process.OwnedProcess", Process), \
             patch("model_studio.backends.process.LlamaCppBackend", Backend):
            with patch("model_studio.backends.process.time.monotonic", side_effect=AssertionError("No wall clock limit")):
                runtime.start(budget_config, threading.Event(), lambda *_: None, timeout=None)
        self.assertEqual(args_seen[args_seen.index("--reasoning") + 1], "on")
        self.assertEqual(args_seen[args_seen.index("--reasoning-budget") + 1], "4096")
        runtime.stop()
        cancel = threading.Event()
        def still_loading(*args, **kwargs):
            cancel.set()
            raise RuntimeError("loading")
        with patch("model_studio.backends.process.OwnedProcess", Process), \
             patch("model_studio.backends.process.LlamaCppBackend", Backend), \
             patch.object(Backend, "request", side_effect=still_loading):
            with self.assertRaises(Cancelled):
                runtime.start(config, cancel, lambda *_: None, timeout=None)
        self.assertFalse(runtime.running)

    def test_reasoning_budget_validation_and_legacy_config(self):
        base = {"model": "selected.gguf", "executable": "server.exe",
                "reasoning": "on", "capabilities": ["reasoning", "reasoning-budget"]}
        self.assertIsNone(LaunchConfig.from_dict(base).reasoning_budget)
        for budget in (2048, 4096, 8192):
            config = LaunchConfig(**base, reasoning_budget=budget)
            self.assertEqual(LaunchConfig.from_dict(config.to_dict()), config)
        for value in (0, -1, True, 2.5, "2048"):
            with self.assertRaises(ValueError):
                LaunchConfig(**base, reasoning_budget=value)
        for overrides in ({"capabilities": ["reasoning"]}, {"reasoning": "off"},
                          {"managed": False}, {"backend": "ollama", "managed": False, "executable": ""}):
            with self.assertRaises(ValueError):
                LaunchConfig(**{**base, **overrides}, reasoning_budget=2048)
        with self.assertRaises(ValueError):
            LaunchConfig(**base, extra_args=("--reasoning-budget=2048",))

    def test_effective_context_rounding_boundaries(self):
        managed = LaunchConfig(model="C:/a.gguf", executable="C:/server.exe", context=100000)
        self.assertTrue(effective_context_matches(managed, 100000))
        self.assertTrue(effective_context_matches(managed, 100096))
        self.assertTrue(effective_context_matches(managed, 100255))
        for actual in (99999, 100256, None, True, 100096.0):
            self.assertFalse(effective_context_matches(managed, actual))
        external = LaunchConfig(model="C:/a.gguf", managed=False, context=100000)
        ollama = LaunchConfig(model="tag", backend="ollama", managed=False, context=100000)
        self.assertFalse(effective_context_matches(external, 100096))
        self.assertFalse(effective_context_matches(ollama, 100096))
        self.assertTrue(effective_context_matches(external, 100000))
        self.assertTrue(effective_context_matches(ollama, 100000))


if __name__ == "__main__":
    unittest.main()
