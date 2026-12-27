"""Public active-session contract; no GPU or running model required."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from model_studio.integrations.codex import publish_session, open_switcher
from model_studio.session import SessionController


class CodexSessionTests(unittest.TestCase):
    def test_native_switcher_launch_from_workspace_and_override(self):
        from model_studio.integrations import codex

        with tempfile.TemporaryDirectory() as tmp, patch("subprocess.Popen") as launch:
            root = Path(tmp).resolve()
            exe = root / "Конфиги/bin/CodexSwitcher.exe"
            exe.parent.mkdir(parents=True)
            exe.touch()
            studio = root / "Локальные модели/ollama-meter/dist/ModelStudio/ModelStudio.exe"
            with patch.dict(os.environ, CODEX_SWITCHER_SCRIPT=""), patch.object(sys, "frozen", True, create=True), \
                    patch.object(sys, "executable", str(studio)):
                codex.open_switcher(root / "logs", "native-session")
            self.assertEqual(launch.call_args.args[0], [str(exe), "-InitialProfile", "local_models"])
            self.assertEqual(launch.call_args.kwargs["env"]["CODEX_SWITCHER_SESSION"], "native-session")
            self.assertEqual(launch.call_args.kwargs["env"]["MODEL_STUDIO_DATA_DIR"], str(root))
            with patch.dict(os.environ, CODEX_SWITCHER_SCRIPT=str(exe)):
                codex.open_switcher(root / "logs", "override")
                self.assertEqual(launch.call_args.args[0][0], str(exe))
                exe.unlink()
                with self.assertRaises(FileNotFoundError):
                    codex.open_switcher(root / "logs", "missing")
            self.assertEqual(launch.call_count, 2)

    def test_switcher_targets_confirmed_session_without_applying_profile(self):
        with tempfile.TemporaryDirectory() as root:
            script = Path(root) / "switcher.ps1"
            script.touch()
            with patch.dict(os.environ, CODEX_SWITCHER_SCRIPT=str(script)), patch("subprocess.Popen") as run:
                open_switcher(Path(root) / "logs", "test-session")
                self.assertEqual(run.call_args.args[0][-2:], ["-InitialProfile", "local_models"])
                self.assertEqual(run.call_args.kwargs["env"]["CODEX_SWITCHER_SESSION"], "test-session")
                self.assertEqual(run.call_args.kwargs["env"]["MODEL_STUDIO_DATA_DIR"], str(Path(root).resolve()))
                script.unlink()
                with self.assertRaises(FileNotFoundError):
                    open_switcher(Path(root) / "logs", "test-session")

    def test_exports_only_connection_fields_and_replaces_old_state(self):
        with tempfile.TemporaryDirectory() as root:
            snapshot = dict(status="ready", busy="idle", backend="ollama",
                            host="http://127.0.0.1:11434", model_id="actual-api-tag",
                            session_id="one", context=8192, config={"secret": "never-export"},
                            model="draft-not-the-api-tag", access_token="never-export")
            target = publish_session(root, snapshot)
            payload = json.loads(target.read_text(encoding="utf-8"))
            self.assertEqual(payload["model"], "actual-api-tag")
            self.assertEqual(payload["owner_pid"], os.getpid())
            self.assertEqual(payload["context"], 8192)
            self.assertNotIn("never-export", target.read_text(encoding="utf-8"))
            publish_session(root, dict(snapshot, status="stopped", model_id=None))
            self.assertEqual(json.loads(target.read_text())["status"], "stopped")
            self.assertFalse(list(Path(root).glob(".codex-session-*")))

    def test_session_state_publishes_runtime_identity_and_invalidates_stop(self):
        with tempfile.TemporaryDirectory() as root:
            session = SessionController(root, lambda *args: None)
            session._status, session._busy = "ready", "idle"
            session._session_id, session._model_id = "active", "launched-tag"
            session._state()
            path = Path(root) / "codex-session.json"
            self.assertEqual(json.loads(path.read_text())["model"], "launched-tag")
            session._status, session._model_id = "stopped", None
            session._state()
            self.assertEqual(json.loads(path.read_text())["status"], "stopped")

    def test_export_failure_does_not_break_runtime_state_delivery(self):
        events = []
        with tempfile.TemporaryDirectory() as root:
            session = SessionController(root, lambda event, payload: events.append(event))
            with patch("model_studio.session.publish_session", side_effect=OSError("read-only")):
                session._state()
        self.assertEqual(events, ["error", "session"])
