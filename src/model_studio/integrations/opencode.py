"""Open OpenCode on the active local server without editing user or project config."""
from __future__ import annotations

import json
import base64
import ctypes
from http.client import HTTPConnection, HTTPException
import os
from pathlib import Path
import platform
from queue import Empty, Full, Queue
import re
import secrets
import shutil
import socket
import subprocess
import threading
import time
import webbrowser
from uuid import uuid4
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from inventory import gguf_parts
from model_studio.platform.paths import data_dir
from model_studio.backends.ollama import is_context_profile
from . import browser_host


_web_lock = threading.RLock()
_owned_web: dict | None = None


def _stop_owned(owner: dict | None) -> None:
    if owner is None:
        return
    if owner.get("stopping"):
        owner["stopping"].set()
    if owner.get("browser_host"):
        owner["browser_host"].close()
    process = owner["process"]
    try:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        pass
    finally:
        stream = getattr(process, "stdout", None)
        if stream:
            stream.close()


def stop_web() -> None:
    """Stop only the web server started by this Studio process."""
    global _owned_web
    with _web_lock:
        owner, _owned_web = _owned_web, None
        _stop_owned(owner)


def status() -> dict | None:
    """Read cached companion status without waiting on the launch lock or network."""
    owner = _owned_web
    if owner is None:
        return None
    result = dict(owner["result"])
    host = owner.get("browser_host")
    if host:
        result["browser"] = host.snapshot()
    if owner["process"].poll() is not None:
        result["pid"] = 0
        result["browser"] = {"status": "stopped", "message": "OpenCode остановлен"}
    return result


def _disable_browser(root: Path, config: dict, url: str, password: str):
    """Remove the native plugin, even if an old session carries an allow rule."""
    disabled = dict(config, plugins=["-opencode.browser"])
    target = root / "opencode" / "opencode.json"
    temporary = target.with_suffix(".tmp")
    temporary.write_text(json.dumps(disabled, ensure_ascii=False), encoding="utf-8")
    temporary.replace(target)
    auth = base64.b64encode(("opencode:" + password).encode()).decode()
    request = Request(url + "/api/location/reload", data=b"", method="POST",
                      headers={"Authorization": "Basic " + auth})
    with urlopen(request, timeout=10):
        pass


def _native_windows_binary(candidate: Path) -> bool:
    if candidate.suffix.lower() != ".exe":
        return False
    try:
        with candidate.open("rb") as file:
            return file.read(2) == b"MZ"
    except OSError:
        return False


def _windows_executable(candidate: Path) -> Path | None:
    if _native_windows_binary(candidate):
        return candidate.resolve()
    # npm may leave a text shim named opencode.exe. Resolve its installed
    # platform package directly, so Studio owns the real server process.
    npm_root = candidate.parent / "node_modules"
    cli_root = npm_root / "@opencode" / "cli"
    if candidate.parent.name == "bin" and candidate.parent.parent.name == "cli":
        cli_root = candidate.parent.parent
        npm_root = cli_root.parent.parent
    arch = platform.machine().lower()
    packages = ("cli-windows-arm64",) if arch == "arm64" else (
        "cli-windows-x64", "cli-windows-x64-baseline")
    for package in packages:
        for modules in (cli_root / "node_modules" / "@opencode", npm_root / "@opencode"):
            native = modules / package / "bin" / "opencode.exe"
            if _native_windows_binary(native):
                return native.resolve()
    legacy = npm_root / "opencode-ai" / "node_modules" / "opencode-windows-x64" / "bin" / "opencode.exe"
    if arch != "arm64" and _native_windows_binary(legacy):
        return legacy.resolve()
    return None


def executable(configured: str = "") -> Path:
    discovered = configured or shutil.which("opencode") or shutil.which("opencode.exe")
    if discovered:
        candidate = Path(discovered)
        if os.name == "nt":
            binary = _windows_executable(candidate)
            if binary:
                return binary
            if candidate.is_file():
                raise ValueError("Найден файл запуска OpenCode, но рядом нет исполняемого файла для Windows. "
                                 "Выберите настоящий opencode.exe в настройках.")
        elif candidate.is_file():
            return candidate.resolve()
    raise ValueError("OpenCode не найден. Укажите путь к opencode.exe в настройках.")


def _session_details(session: dict) -> tuple[str, str, int]:
    if session.get("status") != "ready":
        raise ValueError("Сначала запустите модель.")
    # snapshot.model_id is the API model name; snapshot.config.model_id is
    # the persistent catalog UUID.
    model = str(session.get("model_id") or session.get("model") or "")
    host = str(session.get("host") or "").rstrip("/")
    if not model or not host.startswith(("http://", "https://")):
        raise ValueError("Сессия не содержит подтверждённого адреса или модели.")
    context = int(session.get("effective_context") or session.get("context") or 32768)
    if context < 2:
        raise ValueError("Контекст активной модели не определён.")
    return model, host if host.endswith("/v1") else host + "/v1", context


def connection_config(session: dict, major: int = 2, *, minor: int = 1, allow_subagents: bool = False,
                      native_permissions: bool = False) -> dict:
    model, base_url, context = _session_details(session)
    name = session.get("model_name") or session.get("model") or model
    # From 2.1 OpenCode fits each request to the space left after its input.
    # Older clients subtract the advertised output from the history budget.
    output = context if (major, minor) >= (2, 1) else max(1, context // 4)
    if major < 2:
        config = {"$schema": "https://opencode.ai/config.json",
                "model": "studio-local/" + model,
                "provider": {"studio-local": {
                    "npm": "@ai-sdk/openai-compatible", "name": "Модельная студия",
                    "options": {"baseURL": base_url},
                    "models": {model: {"name": name, "limit": {
                        "context": context, "output": output}}}}}}
        if not allow_subagents:
            config["permission"] = {"task": "deny"}
        return config

    # V2 ignores OPENCODE_CONFIG_CONTENT and uses a plural providers map.
    # Ollama's native provider understands its model metadata and capabilities;
    # llama.cpp exposes OpenAI-compatible /v1 endpoints with an explicit model.
    provider = "ollama" if session.get("backend") == "ollama" else "studio-local"
    # A stable catalog key lets an existing OpenCode conversation follow the new
    # session profile on its next launch, instead of retaining a deleted UUID tag.
    catalog_model = str((session.get("config") or {}).get("model") or model) if (
        provider == "ollama" and is_context_profile(model)) else model
    model_info = {"name": name, "modelID": model, "limit": {"context": context, "output": output}}
    if provider == "ollama":
        capabilities = session.get("model_capabilities")
        if isinstance(capabilities, list):
            model_info["capabilities"] = {"tools": "tools" in capabilities,
                "input": ["text", "image"] if "vision" in capabilities else ["text"],
                "output": ["text"]}
        definition = {"package": "@opencode/ai/providers/openai-compatible",
                      "settings": {"baseURL": base_url}, "models": {catalog_model: model_info}}
        if catalog_model != model:
            definition["models"][model] = {"disabled": True}
    else:
        definition = {"name": "Модельная студия",
                      "package": "@opencode/ai/providers/openai-compatible",
                      "settings": {"baseURL": base_url}, "models": {model: model_info}}
    config = {"$schema": "https://opencode.ai/config.json",
            "model": {"providerID": provider, "model": catalog_model},
            "providers": {provider: definition},
            "permissions": []}
    # Since 2.4 the browser plugin denies before attach and rechecks configured
    # denies after granting access. An unconditional deny would block every call.
    if not native_permissions:
        config["permissions"].append({"action": "browser", "resource": "*", "effect": "deny"})
    if not allow_subagents:
        config["permissions"].append({"action": "subagent", "resource": "*", "effect": "deny"})
        # A session rule can override ordinary permissions. The policy still
        # blocks delegating from an existing session with its own allow rule.
        config["policies"] = [{"action": "tool.use", "resource": "subagent:*", "effect": "deny"}]
    return config


def _same_local_gguf(first: str, second: str, endpoint: str) -> bool:
    def local_path(path: Path) -> bool:
        if not path.is_absolute() or path.suffix.casefold() != ".gguf":
            return False
        if os.name == "nt":
            # Require a drive-letter path on local media. This excludes UNC,
            # redirected network drives, devices and alternate data streams.
            return (re.fullmatch(r"[A-Za-z]:", path.drive) is not None
                    and ":" not in str(path)[2:]
                    and ctypes.windll.kernel32.GetDriveTypeW(str(path.anchor)) in (2, 3, 5, 6))
        return not str(path).startswith("//")

    def canonical(path: Path) -> Path:
        if not local_path(path):
            raise ValueError("Expected a local GGUF path")
        resolved = path.resolve(strict=True)
        if not local_path(resolved) or not resolved.is_file():
            raise ValueError("Expected a local GGUF file")
        return resolved

    if not isinstance(first, str) or not isinstance(second, str):
        return False
    try:
        address = urlsplit(endpoint)
        if (address.scheme not in ("http", "https")
                or address.hostname not in ("localhost", "127.0.0.1", "::1")
                or address.username is not None or address.password is not None):
            return False
        a, b = Path(first), Path(second)
        return (canonical(a) == canonical(b)
                and [canonical(part) for part in gguf_parts(a)]
                == [canonical(part) for part in gguf_parts(b)])
    except (OSError, ValueError, RuntimeError):
        return False


def _include_project_model_aliases(config: dict, folder: Path) -> None:
    """Keep local model references that are explicitly bound to this runtime."""
    provider = config["providers"].get("studio-local")
    if not provider:
        return
    try:
        with (folder / "opencode.json").open(encoding="utf-8-sig") as file:
            project = json.loads(file.read(1024 * 1024))
        local = project["providers"]["local"]
        if (local["package"] != provider["package"]
                or local["settings"]["baseURL"].rstrip("/") != provider["settings"]["baseURL"]):
            return
        models = local["models"]
        if not isinstance(models, dict):
            return
    except (OSError, ValueError, RecursionError, KeyError, TypeError, AttributeError):
        return

    active_model = provider["models"][config["model"]["model"]]
    aliases = {
        key: {**active_model, "name": f"{active_model['name']} (local/{key})"}
        for key, model in models.items()
        if key and isinstance(model, dict) and not model.get("disabled")
        and (model.get("modelID") == active_model["modelID"]
             or _same_local_gguf(model.get("modelID"), active_model["modelID"],
                                 provider["settings"]["baseURL"]))
    }
    if aliases:
        # Keep the active runtime's endpoint and limits. Project instructions,
        # credentials, and unrelated provider settings stay outside this launch.
        config["providers"]["local"] = {**provider, "models": aliases}


def _version(binary: Path) -> tuple[int, int]:
    try:
        result = subprocess.run([str(binary), "--version"], capture_output=True,
                                text=True, encoding="utf-8", errors="replace", timeout=10,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError as exc:
        if getattr(exc, "winerror", None) in (193, 216):
            raise RuntimeError("Выбранный OpenCode несовместим с этой версией Windows. "
                               "Проверьте путь к исполняемому файлу в настройках.") from exc
        raise
    match = re.search(r"\bv?(\d+)\.(\d+)\.\d+\b", result.stdout)
    if result.returncode or not match:
        raise RuntimeError("Не удалось определить версию установленного OpenCode.")
    return int(match.group(1)), int(match.group(2))


def _write_v2_config(config: dict) -> Path:
    # Per-launch XDG root avoids races between concurrently opened projects.
    # Keep it while OpenCode runs: the private server can reload configuration.
    root = data_dir() / "opencode" / "launches" / uuid4().hex
    target = root / "opencode" / "opencode.json"
    target.parent.mkdir(parents=True, exist_ok=False)
    temporary = target.with_suffix(".tmp")
    temporary.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(target)
    return root


def _web_url(process: subprocess.Popen, timeout: float = 12) -> str:
    lines: Queue[str] = Queue(maxsize=32)
    def read_output():
        try:
            for line in process.stdout:
                try:
                    lines.put_nowait(line)
                except Full:
                    pass
        except (OSError, ValueError):
            pass
        finally:
            try:
                lines.put_nowait("")
            except Full:
                pass
    threading.Thread(target=read_output, daemon=True).start()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError("OpenCode завершился до открытия веб-интерфейса.")
        try:
            line = lines.get(timeout=min(.2, max(.01, deadline - time.monotonic())))
        except Empty:
            continue
        match = re.search(r"^server listening on http://127\.0\.0\.1:(\d+)\b", line.strip())
        if match:
            port = int(match.group(1))
            with socket.create_connection(("127.0.0.1", port), timeout=2):
                return f"http://127.0.0.1:{port}"
    raise RuntimeError("Веб-интерфейс OpenCode не запустился вовремя.")


def _browser_url(url: str, password: str | None) -> str:
    if password is None:
        return url
    address = urlsplit(url)
    if address.scheme != "http" or address.hostname != "127.0.0.1" or not address.port:
        raise RuntimeError("Ссылка OpenCode не указывает на частный локальный сервер.")
    auth = base64.b64encode(f"opencode:{password}".encode()).decode("ascii")
    # Mint on the owned instance. The CLI pair command talks to the shared
    # service, whose one-time codes do not work on a private Studio server.
    connection = HTTPConnection("127.0.0.1", address.port, timeout=5)
    try:
        connection.request("POST", "/api/pair", headers={"Authorization": f"Basic {auth}"})
        response = connection.getresponse()
        if response.status == 200:
            try:
                payload = json.loads(response.read(4096))
            except (UnicodeError, ValueError):
                payload = {}
            code = payload.get("code") if isinstance(payload, dict) else None
            if type(code) is not str or re.fullmatch(r"[A-Za-z0-9_-]{20,128}", code) is None:
                raise RuntimeError("OpenCode не вернул корректный одноразовый код подключения.")
            return f"{url}/auth/connect/{code}"
        if response.status not in (404, 405):
            raise RuntimeError(f"OpenCode не создал ссылку подключения (HTTP {response.status}).")
    except (OSError, HTTPException):
        raise RuntimeError("Частный сервер OpenCode не ответил на запрос подключения.") from None
    finally:
        connection.close()

    # Versions before the pairing API read credentials from the fragment.
    payload = json.dumps({"username": "opencode", "password": password}, separators=(",", ":"))
    encoded = base64.urlsafe_b64encode(payload.encode()).decode("ascii").rstrip("=")
    return f"{url}/connect#{encoded}"


def launch(project: str, session: dict, configured: str = "", mode: str = "web", *,
           allow_subagents: bool = False) -> dict:
    if mode == "web":
        with _web_lock:
            return _launch(project, session, configured, mode, allow_subagents=allow_subagents)
    return _launch(project, session, configured, mode, allow_subagents=allow_subagents)


def _launch(project: str, session: dict, configured: str, mode: str, *, allow_subagents: bool) -> dict:
    global _owned_web
    if mode not in ("web", "tui"):
        raise ValueError("Неизвестный режим запуска OpenCode.")
    folder = Path(project).expanduser().resolve()
    if not folder.is_dir():
        raise ValueError("Папка проекта больше не существует. Выберите её заново.")
    binary = executable(configured)
    major, minor = _version(binary)
    host_available = major >= 2 and mode == "web" and browser_host.available()
    native_permissions = host_available and (major, minor) >= (2, 4)
    config = connection_config(session, major, minor=minor, allow_subagents=allow_subagents,
                               native_permissions=native_permissions)
    if major >= 2:
        _include_project_model_aliases(config, folder)
    if major >= 2 and not host_available:
        config["plugins"] = ["-opencode.browser"]
    identity = (str(folder), str(binary), session.get("session_id"),
                json.dumps(config, sort_keys=True, ensure_ascii=False))
    if mode == "web":
        with _web_lock:
            if (_owned_web is not None and _owned_web["identity"] == identity
                    and _owned_web["process"].poll() is None):
                if not webbrowser.open(_browser_url(_owned_web["url"], _owned_web["password"])):
                    raise RuntimeError("Не удалось открыть браузер с OpenCode.")
                return status() or dict(_owned_web["result"])
    quiet = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    web_command = "serve" if major >= 2 else "web"
    help_args = [str(binary), web_command, "--help"] if mode == "web" else [str(binary), "--help"]
    help_result = subprocess.run(help_args, capture_output=True,
                                 text=True, encoding="utf-8", errors="replace",
                                 timeout=10, creationflags=quiet)
    if help_result.returncode:
        raise RuntimeError("Не удалось проверить установленный OpenCode.")
    standalone = "--standalone" in help_result.stdout
    if mode == "web":
        if "--hostname" not in help_result.stdout or "--port" not in help_result.stdout:
            raise RuntimeError("Установленный OpenCode не поддерживает локальный веб-сервер. Обновите OpenCode.")
        args = [str(binary), web_command, "--hostname", "127.0.0.1", "--port", "0"]
    else:
        if major >= 2 and not standalone:
            raise RuntimeError("OpenCode V2 не поддерживает отдельный сервер в этой сборке.")
        args = [str(binary)]
        if standalone:
            args.append("--standalone")
        args.append(str(folder))
    environment = os.environ.copy()
    browser_owner_id = uuid4().hex
    if major >= 2:
        root = _write_v2_config(config)
        if host_available:
            config["plugins"] = [{"package": str(browser_host.bundle_root() / "gate"),
                "options": {"owner_id": browser_owner_id, "ready_file": str(root / "browser-ready.json"),
                            "native_permissions": native_permissions}}]
            (root / "opencode" / "opencode.json").write_text(
                json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
        # V2 loads opencode.json from XDG_CONFIG_HOME. A private server is
        # essential: the shared background service has a different environment.
        environment["XDG_CONFIG_HOME"] = str(root)
        environment["OPENCODE_DISABLE_PROJECT_CONFIG"] = "1"
        environment.pop("OPENCODE_CONFIG_DIR", None)
        environment.pop("OPENCODE_CONFIG", None)
        environment.pop("OPENCODE_CONFIG_CONTENT", None)
    else:
        environment["OPENCODE_CONFIG_CONTENT"] = json.dumps(config, ensure_ascii=False)
    password = secrets.token_urlsafe(24) if mode == "web" and major >= 2 else None
    if password is not None:
        environment["OPENCODE_PASSWORD"] = password
    process = subprocess.Popen(args, cwd=folder, env=environment,
                               stdin=subprocess.DEVNULL if mode == "web" else None,
                               stdout=subprocess.PIPE if mode == "web" else None,
                               stderr=subprocess.STDOUT if mode == "web" else None,
                               text=mode == "web", encoding="utf-8" if mode == "web" else None,
                               errors="replace" if mode == "web" else None,
                               creationflags=(getattr(subprocess, "CREATE_NO_WINDOW", 0) if mode == "web"
                                              else getattr(subprocess, "CREATE_NEW_CONSOLE", 0)))
    result = {"pid": process.pid, "project": str(folder), "executable": str(binary), "mode": mode}
    if mode == "web":
        owner = {"process": process, "stopping": threading.Event()}
        try:
            url = _web_url(process)
            browser_state = {"status": "unavailable", "message": "Браузер модели недоступен в этой сборке; browser-инструменты отключены."}
            if host_available:
                host = browser_host.BrowserHost(owner_id=browser_owner_id, ready_file=root / "browser-ready.json",
                                                native_permissions=native_permissions)
                owner["browser_host"] = host
                disabled = threading.Event()
                def host_failed():
                    if owner["stopping"].is_set() or disabled.is_set():
                        return
                    disabled.set()
                    try:
                        _disable_browser(root, config, url, password)
                    except Exception:
                        # Do not leave an owned server advertising a dead tool.
                        _stop_owned(owner)
                host.on_failure = host_failed
                try:
                    browser_state = host.start(url, password, str(folder))
                except Exception:
                    host_failed()
                    browser_state = {"status": "unavailable", "message": "Не удалось подключить браузер модели; browser-инструменты отключены."}
                if process.poll() is not None:
                    raise RuntimeError("Не удалось безопасно настроить браузер модели. OpenCode остановлен; модель продолжает работать.")
            result["browser"] = browser_state
            if not webbrowser.open(_browser_url(url, password)):
                raise RuntimeError("Не удалось открыть браузер с OpenCode.")
            result["url"] = url
            with _web_lock:
                previous = _owned_web
                owner.update(identity=identity, url=url, password=password, result=dict(result))
                _owned_web = owner
                _stop_owned(previous)
        except Exception:
            _stop_owned(owner)
            raise
    return result
