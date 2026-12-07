"""Discover supported server options without loading a model (worker only)."""
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re
import stat
import subprocess
from tempfile import NamedTemporaryFile


_CACHE_VERSION = 1  # Bump when changing the persisted schema or help parser.
_FEATURES = {"reasoning", "reasoning-budget", "kv-cache", "mtp-runtime"}


def _file_identity(path: Path) -> tuple:
    info = path.stat()
    if not stat.S_ISREG(info.st_mode):
        raise OSError("Runtime must be a regular file")
    return str(path), info.st_size, info.st_mtime_ns, info.st_dev, info.st_ino


def runtime_capabilities(executable: str, *, cache_dir: Path | None = None) -> list[str]:
    try:
        path = Path(executable).resolve(strict=True)
        identity = _file_identity(path)
    except (OSError, RuntimeError):
        return []

    cache_file = None
    expected = {"version": _CACHE_VERSION, "file": list(identity)}
    if cache_dir is not None:
        key = hashlib.sha256(str(path).encode("utf-8", errors="surrogatepass")).hexdigest()
        cache_file = cache_dir / f"{key}.json"
        cached = _read_cache(cache_file, expected)
        if cached is not None:
            return cached

    try:
        capabilities = list(_probe(identity))
        if _file_identity(path) != identity:
            return []
    except (OSError, subprocess.SubprocessError):
        return []
    if cache_file is not None:
        _write_cache(cache_file, {**expected, "capabilities": capabilities})
    return capabilities


def _read_cache(path: Path, expected: dict) -> list[str] | None:
    try:
        with path.open(encoding="utf-8") as file:
            row = json.loads(file.read(65536))
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(row, dict) or any(row.get(key) != value for key, value in expected.items()):
        return None
    features = row.get("capabilities")
    if isinstance(features, list) and all(isinstance(item, str) and item in _FEATURES for item in features):
        return features
    return None


def _write_cache(path: Path, row: dict) -> None:
    temporary = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", delete=False) as file:
            temporary = Path(file.name)
            json.dump(row, file)
        temporary.replace(path)
    except OSError:
        pass
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass


@lru_cache(maxsize=32)
def _probe(identity: tuple) -> tuple[str, ...]:
    result = subprocess.run([identity[0], "--help"], capture_output=True,
        text=True, encoding="utf-8", errors="replace", timeout=5,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode != 0:
        raise subprocess.CalledProcessError(result.returncode, result.args)
    help_text = result.stdout + "\n" + result.stderr
    # Only complete option names: --reasoning-format does not enable thinking.
    options = set(re.findall(r"(?<![\w-])--[a-z][a-z0-9-]*(?=[\s,=]|$)", help_text))
    features = []
    if "--reasoning" in options:
        features.append("reasoning")
        if "--reasoning-budget" in options:
            features.append("reasoning-budget")
    if {"--cache-type-k", "--cache-type-v"} <= options:
        features.append("kv-cache")
    if "--spec-draft-n-max" in options and re.search(
            r"(?<![\w-])--spec-type(?=[\s,=]|$)[^\n\r]*\bdraft-mtp(?=[^\w-]|$)", help_text):
        features.append("mtp-runtime")
    return tuple(features)
