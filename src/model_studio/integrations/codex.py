"""Publish the active runtime connection for the external Codex switcher.

The manifest contains no credentials, prompts, or persistent catalog data.
It describes a running session, never the unlaunched settings draft.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def _switcher_path() -> Path:
    configured = os.environ.get("CODEX_SWITCHER_SCRIPT")
    if configured:
        return Path(configured)
    # A portable copy outside this workspace must explicitly choose its launcher.
    anchor = Path(sys.executable if getattr(sys, "frozen", False) else __file__).resolve()
    for folder in anchor.parents:
        if folder.name == "ollama-meter" and folder.parent.name == "Локальные модели":
            switcher = folder.parent.parent / "Конфиги"
            native = switcher / "bin" / "CodexSwitcher.exe"
            return native if native.is_file() else switcher / "src" / "codex-switcher-gui.ps1"
    raise FileNotFoundError("Укажите полный путь к CodexSwitcher.exe в CODEX_SWITCHER_SCRIPT.")


def open_switcher(logs_dir: Path, session_id: str) -> None:
    """Preselect the running session. Applying changes requires confirmation in the picker."""
    target = _switcher_path()
    if not target.is_absolute() or not target.is_file():
        raise FileNotFoundError(f"Проверьте CODEX_SWITCHER_SCRIPT. Файл не найден — {target}")
    if target.suffix.lower() == ".exe":
        command = [str(target)]
    elif target.suffix.lower() == ".ps1":
        shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        command = [str(shell), "-NoProfile", "-STA", "-WindowStyle", "Hidden",
                   "-ExecutionPolicy", "Bypass", "-File", str(target)]
    else:
        raise ValueError("Для CODEX_SWITCHER_SCRIPT нужен файл .exe или .ps1.")
    env = os.environ.copy()
    env.update(MODEL_STUDIO_DATA_DIR=str(Path(logs_dir).resolve().parent), CODEX_SWITCHER_SESSION=session_id)
    subprocess.Popen([*command, "-InitialProfile", "local_models"], cwd=target.parent,
                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), env=env)


def publish_session(logs_dir: str | Path, snapshot: dict) -> Path:
    root = Path(logs_dir)
    root.mkdir(parents=True, exist_ok=True)
    target = root / "codex-session.json"
    payload = {
        "schema_version": 1,
        "owner_pid": os.getpid(),
        "published_at": datetime.now(timezone.utc).isoformat(),
        "status": snapshot.get("status", "stopped"),
        "busy": snapshot.get("busy", "idle"),
        "session_id": snapshot.get("session_id"),
        "backend": snapshot.get("backend"),
        "host": snapshot.get("host"),
        "model": snapshot.get("model_id"),
        "context": snapshot.get("effective_context") or snapshot.get("context"),
    }
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=root,
                                         prefix=".codex-session-", delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(payload, stream, ensure_ascii=False)
        temporary.replace(target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return target
