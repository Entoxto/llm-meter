"""Local model discovery and identity, without UI or full-weight scan reads."""

from __future__ import annotations

import hashlib
import json
import ntpath
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp
from typing import Callable
from urllib.parse import unquote, urlsplit
from urllib.request import HTTPRedirectHandler, build_opener

from inventory import (delete_gguf, delete_ollama, gguf_metadata, gguf_parts, gguf_stamp, linked,
                       local_model_processes, scan_gguf, testable_gguf)
from model_aliases import alias_for, display_name
from runtime_profiles import model_key

from .storage import Store
from .backends.ollama import is_context_profile


class Catalog:
    def __init__(self, store: Store, ollama_client_factory: Callable | None = None,
                 llama_client_factory: Callable | None = None):
        self.store = store
        self.ollama_client_factory = ollama_client_factory
        self.llama_client_factory = llama_client_factory
        self.errors: list[str] = []
        self.connections: dict[str, bool] = {}

    def scan(self, settings: dict) -> list[dict]:
        """Reconcile observed installations, retaining disappeared history."""
        self.errors = []
        self.connections = {}
        known = self.store.models()
        known_installations = self.store.installations()
        seen_installations: set[tuple[str, str, str]] = set()
        observed_gguf_locators: set[str] = set()
        inspected_ollama_hosts: set[str] = set()
        inspected_llama_hosts: set[str] = set()
        library_files = set(settings.get("library_files", []))
        gguf = sorted(self._gguf_sets(settings), key=lambda item: item["path"] in library_files)
        for item in gguf:
            locator = item["path"]
            observed_gguf_locators.update(item["parts"])
            stamp = item["fingerprint"]
            seen_installations.add(("gguf", locator, json.dumps(stamp)))
            row = self._existing(known, known_installations, "gguf", locator, stamp)
            upgrade = None
            if row is None and item["available"] and item["part_count"] > 1:
                # Older versions recorded each shard independently. Preserve the
                # primary card's history when its full file stamp still matches.
                upgrade = next((old for old in known if old["backend"] == "gguf"
                                and old["locator"] == locator and old.get("path") == locator
                                and not old.get("parts") and old.get("fingerprint") == stamp[0]), None)
                row = upgrade
            if row is None:
                row = next((old for old in known if old["backend"] == "gguf"
                            and old["locator"] == locator and old.get("fingerprint") is None), None)
            record = dict(row or {})
            alias = alias_for(settings, "gguf", locator)
            record.update(item, **{"backend": "gguf", "locator": locator, "path": locator,
                           "name": alias or record.get("alias") or item["name"],
                           "filename": item["name"], "size_bytes": item["size"],
                           "fingerprint": stamp, "quantization": item.get("quant"),
                           "architecture": item.get("architecture"),
                           "mtp_model_status": item.get("mtp_model_status", "unknown"),
                           "mtp_model_evidence": item.get("mtp_model_evidence", {}),
                           "testable": testable_gguf({"name": item["name"],
                                                      "architecture": item.get("architecture")}),
                           "metadata_error": item.get("error", "")})
            if alias:
                record["alias"] = alias
            if row and row.get("projector_fingerprint") != item.get("projector_fingerprint"):
                record.pop("projector_digest", None)
            if not row or upgrade:
                record.update(identity_verified=False, digest=None)
            self.store.upsert_model(record)

        host = (settings.get("backend_hosts") or {}).get("Ollama") or settings.get("ollama_host")
        if host:
            try:
                client = self._ollama(host)
                items = client.list_models()
                self.connections["ollama"] = True
                inspected_ollama_hosts.add(client.host)
                for item in items:
                    name = item.get("name")
                    if not name or is_context_profile(name):
                        continue
                    locator = f"{client.host}/{name}"
                    digest = item.get("digest")
                    seen_installations.add(("ollama", locator, json.dumps(digest)))
                    # A changed tag digest is a new artifact; old results retain the old ID.
                    row = self._existing(known, known_installations, "ollama", locator, digest)
                    record = dict(row or {})
                    metadata = item.get("model_info") or {}
                    details = item.get("details") or {}
                    architecture = metadata.get("general.architecture") or details.get("family")
                    context = metadata.get(f"{architecture}.context_length")
                    record.update({"backend": "ollama", "locator": locator, "host": client.host,
                                   "path": "", "tag": name,
                                   "name": display_name(settings, "ollama", name, client.host),
                                   "size_bytes": item.get("size"), "digest": digest,
                                   "context_limit": context if type(context) is int and context > 0 else record.get("context_limit"),
                                   "fingerprint": digest, "identity_verified": bool(digest),
                                   "available": True})
                    self.store.upsert_model(record)
            except Exception as exc:
                self.connections["ollama"] = False
                # Discovery failure is reported, never interpreted as removal.
                self.errors.append(f"Ollama {host}: {exc}")

        if settings.get("enable_external_llama"):
            llama_host = settings.get("external_host") or (settings.get("backend_hosts") or {}).get("llama.cpp")
            if llama_host:
                try:
                    client = self._llama(llama_host)
                    items = client.list_models()
                    self.connections["external_llama"] = True
                    inspected_llama_hosts.add(client.host)
                    for item in items:
                        name = item.get("name") or item.get("id")
                        if not name:
                            continue
                        locator = f"{client.host}/{name}"
                        digest = item.get("digest")
                        seen_installations.add(("llama.cpp", locator, json.dumps(digest)))
                        row = self._existing(known, known_installations, "llama.cpp", locator, digest)
                        meta = item.get("meta") or {}
                        record = dict(row or {})
                        record.update({"backend": "llama.cpp", "locator": locator,
                                       "host": client.host, "tag": name, "path": "", "name": record.get("alias") or name,
                                       "size_bytes": meta.get("size") or item.get("size"),
                                       "context_limit": meta.get("n_ctx"),
                                       "digest": digest, "fingerprint": digest,
                                       "identity_verified": bool(digest), "available": True})
                        self.store.upsert_model(record)
                except Exception as exc:
                    self.connections["external_llama"] = False
                    self.errors.append(f"External llama.cpp {llama_host}: {exc}")

        for old in known_installations:
            if not old["available"]:
                continue
            key = (old["backend"], old["locator"], json.dumps(old["fingerprint"]))
            if key in seen_installations:
                continue
            if old["backend"] == "gguf":
                if old["locator"] not in observed_gguf_locators and Path(old["locator"]).is_file():
                    # A removed search directory is not evidence of file deletion.
                    continue
            elif old["backend"] == "ollama":
                if not any(old["locator"].startswith(host + "/") for host in inspected_ollama_hosts):
                    continue
            elif old["backend"] == "llama.cpp":
                if not any(old["locator"].startswith(host + "/") for host in inspected_llama_hosts):
                    continue
            self.store.mark_installation_missing(old["id"])
        return self.store.models()

    def _gguf_sets(self, settings):
        rows, errors = scan_gguf(settings.get("model_dirs", []),
                                 [*settings.get("known_files", []), *settings.get("library_files", [])])
        self.errors.extend(errors)
        by_path = {model_key(row["path"]): row for row in rows}
        seen = set()
        associations = {model_key(path): projector for path, projector
                        in settings.get("model_projectors", {}).items()}
        for row in rows:
            try:
                paths = gguf_parts(Path(row["path"]).resolve())
            except ValueError as exc:
                self.errors.append(str(exc))
                continue
            primary = str(paths[0])
            if model_key(primary) in seen:
                continue
            seen.add(model_key(primary))
            found = [by_path.get(model_key(path)) for path in paths]
            unscanned = [str(path) for path, part in zip(paths, found) if part is None]
            if unscanned:
                extra, errors = scan_gguf([], unscanned)
                self.errors.extend(errors)
                by_path.update((model_key(part["path"]), part) for part in extra)
                found = [by_path.get(model_key(path)) for path in paths]
            first = found[0] or row
            problem = ""
            for index, (path, part) in enumerate(zip(paths, found)):
                if part is None:
                    problem = f"Отсутствует часть {path.name}"
                elif part.get("error"):
                    problem = f"{path.name}: {part['error']}"
                elif len(paths) > 1 and (part["split_no"] != index or part["split_count"] != len(paths)
                                         or (part["architecture"] and first["architecture"]
                                             and part["architecture"] != first["architecture"])):
                    problem = f"Метаданные части не совпадают: {path.name}"
                elif len(paths) == 1 and (part["split_count"] or 1) != 1:
                    problem = f"Не удалось определить имена частей: {path.name}"
                if problem:
                    break
            expected_tensors = first.get("split_tensors")
            if not problem and len(paths) > 1 and expected_tensors is not None:
                if (expected_tensors != sum(part["tensor_count"] for part in found)
                        or any(part["split_tensors"] not in (None, expected_tensors) for part in found)):
                    problem = "Число тензоров не совпадает с метаданными комплекта GGUF."
            projector = next((associations[model_key(path)] for path in paths
                              if model_key(path) in associations), "")
            projector_path = Path(projector)
            projector_stamp = None
            if projector:
                try:
                    projector_stamp = gguf_stamp([projector_path])
                    architecture = gguf_metadata(projector_path).get("general.architecture")
                    if testable_gguf({"name": projector_path.name, "architecture": architecture}):
                        projector_stamp = None
                except (OSError, ValueError, RuntimeError):
                    projector_stamp = None
            projector_available = projector_stamp is not None
            stamps = [list(part["fingerprint"]) for part in found if part]
            mtp = next((part for part in found if part and part["mtp_model_status"] == "supported"), first)
            yield {**first, "path": primary, "name": paths[0].name, "error": problem,
                   "size": sum(part["size"] for part in found if part),
                   "fingerprint": (stamps[0] if len(paths) == 1 else stamps) if not problem else None,
                   "parts": [str(path) for path in paths], "part_count": len(paths), "available": not problem,
                   "mtp_model_status": mtp.get("mtp_model_status"),
                   "mtp_model_evidence": mtp.get("mtp_model_evidence"),
                   "projector_path": str(projector_path.resolve()) if projector_available else projector,
                   "projector_available": projector_available, "projector_fingerprint": projector_stamp,
                   "context_limit": first["context_limit"] if type(first.get("context_limit")) is int
                   and first["context_limit"] > 0 else None}

    @staticmethod
    def _existing(rows: list[dict], installations: list[dict], backend: str,
                  locator: str, identity) -> dict | None:
        if identity is None:
            return None
        for row in rows:
            if row.get("backend") == backend and row.get("locator") == locator:
                prior = row.get("fingerprint") if backend == "gguf" else row.get("digest")
                if prior == identity:
                    return row
        for installation in installations:
            if installation["backend"] == backend and installation["locator"] == locator \
                    and installation["fingerprint"] == identity:
                return next((row for row in rows if row["id"] == installation["model_id"]), None)
        return None

    def _ollama(self, host: str):
        if self.ollama_client_factory:
            return self.ollama_client_factory(host)
        from engine import Client
        return Client(host)

    def _llama(self, host: str):
        if self.llama_client_factory:
            return self.llama_client_factory(host)
        from llama_cpp import LlamaCppClient
        return LlamaCppClient(host)

    def hash_model(self, model_id: str, cancel=None) -> dict:
        """Stream SHA-256 only on explicit/background verification; abort on change."""
        row = self._model(model_id)
        if row["backend"] != "gguf":
            raise ValueError("Only GGUF files are hashed locally")
        row["digest"] = self._read_weights(row, cancel=cancel)
        if row.get("projector_path") and row.get("projector_available"):
            projector = Path(row["projector_path"])
            if gguf_stamp([projector]) != row["projector_fingerprint"]:
                raise RuntimeError("Модуль изображений изменился. Обновите каталог.")
            row["projector_digest"] = self._read_member(projector, None, cancel, lambda _: None)
            if gguf_stamp([projector]) != row["projector_fingerprint"]:
                raise RuntimeError("Модуль изображений изменился при проверке.")
            self.check_weights(row)
        row["identity_verified"] = True
        saved = self.store.upsert_model(row)
        return self.store.reconcile_verified_model(saved["id"])

    @staticmethod
    def check_weights(row):
        paths = row.get("parts") or gguf_parts(row["path"])
        if not row.get("available") or gguf_stamp(paths) != row.get("fingerprint"):
            raise RuntimeError("Файлы модели изменились. Обновите каталог.")
        return paths

    def _read_weights(self, row, cancel=None, destination=None, progress=lambda _: None):
        paths = self.check_weights(row)
        digests = []
        for path in map(Path, paths):
            digests.append(self._read_member(path, destination, cancel, progress))
        self.check_weights(row)
        if len(digests) == 1:
            return digests[0]
        return hashlib.sha256(b"GGUF-shards\0" + b"".join(bytes.fromhex(d) for d in digests)).hexdigest()

    @staticmethod
    def _read_member(path, destination, cancel, progress):
        from contextlib import nullcontext
        h = hashlib.sha256()
        target = (destination / path.name).open("xb") if destination else nullcontext()
        with target as output, path.open("rb") as source:
            while chunk := source.read(4 * 1024 * 1024):
                if cancel is not None and (cancel.is_set() if hasattr(cancel, "is_set") else cancel()):
                    raise InterruptedError("Model hash cancelled")
                h.update(chunk)
                if output is not None:
                    output.write(chunk)
                progress(len(chunk))
        return h.hexdigest()

    def import_model(self, source, library, model_id="", progress=lambda _done, _total: None,
                     cancel=None, projector_source=None):
        return self._import_model(source, library, model_id, progress, cancel, projector_source)

    def _import_model(self, source, library, model_id, progress, cancel, projector_source, staging=None):
        """Copy the complete kit, then register it atomically under its existing ID."""
        settings = self.store.settings()
        source = str(Path(source).absolute())
        primary = str(gguf_parts(Path(source).resolve())[0])
        if projector_source:
            settings["model_projectors"] = {**settings.get("model_projectors", {}),
                                            primary: str(projector_source)}
        known = self._model(model_id) if model_id else None
        if known is None:
            known = next((r for r in self.store.models() if r.get("path") == primary
                          and r.get("available")), None)
        row = next((item for item in self._gguf_sets({**settings, "model_dirs": [],
                    "known_files": [source], "library_files": []}) if item["path"] == primary), None)
        if not row or not row["available"] or not testable_gguf(row):
            raise ValueError((row or {}).get("error") or "Выберите доступный комплект GGUF.")
        if known and known.get("fingerprint") != row["fingerprint"]:
            raise RuntimeError("Исходный комплект изменился. Обновите каталог.")
        projector = Path(row["projector_path"]) if row.get("projector_path") else None
        if projector and not row["projector_available"]:
            raise RuntimeError("Модуль изображений mmproj недоступен.")
        projector_stamp = gguf_stamp([projector]) if projector else None
        total = row["size"] + (projector_stamp[2] if projector_stamp else 0)
        copied = 0
        reported = 0

        def chunk(size):
            nonlocal copied, reported
            copied += size
            if copied == total or copied - reported >= max(1, total // 100):
                progress(copied, total)
                reported = copied

        root = Path(library).resolve(strict=True)
        if not root.is_dir():
            raise ValueError("Выберите папку библиотеки.")
        destination = staging or Path(mkdtemp(prefix=".studio-import-", dir=root))
        copy_target = destination if staging is None else None
        try:
            progress(0, total)
            digest = self._read_weights(row, destination=copy_target, progress=chunk, cancel=cancel)
            if known and known.get("identity_verified") and known["digest"] != digest:
                raise RuntimeError("Содержимое комплекта изменилось.")
            projector_digest = None
            if projector:
                projector_digest = self._read_member(projector, copy_target, cancel, chunk)
                if gguf_stamp([projector]) != projector_stamp:
                    raise RuntimeError("Модуль изображений изменился при копировании.")
            final = root / Path(primary).stem
            if final.exists():
                raise FileExistsError(f"В библиотеке уже есть папка {final.name}")
            if cancel is not None and cancel.is_set():
                raise InterruptedError("Импорт отменён.")
            destination.rename(final)
            destination = final
            target = str(final / Path(primary).name)
            parts = [str(final / Path(part).name) for part in row["parts"]]
            row.update(known or {}, path=target, locator=target, parts=parts,
                       filename=Path(primary).name, fingerprint=gguf_stamp(parts), digest=digest,
                       size_bytes=total - (projector_stamp[2] if projector_stamp else 0),
                       projector_path=str(final / projector.name) if projector else "",
                       projector_fingerprint=gguf_stamp([final / projector.name]) if projector else None,
                       projector_digest=projector_digest,
                       identity_verified=True, available=True)
            return self.store.register_library_model(row, known)
        except Exception:
            shutil.rmtree(destination)
            raise

    def download_model(self, urls, library, projector_url="", progress=lambda *_: None,
                       cancel=None, transport=None):
        """Download a declared HTTPS kit into staging, then use verified library import."""
        names = [_download_name(url) for url in urls]
        if not names or len(set(name.casefold() for name in names)) != len(names):
            raise ValueError("Укажите по одной HTTPS-ссылке на каждую часть GGUF.")
        expected = gguf_parts(names[0])
        if {path.name.casefold() for path in expected} != {name.casefold() for name in names}:
            raise ValueError("В списке ссылок должны быть все части одного комплекта GGUF.")
        downloads = list(zip(urls, names))
        projector_name = _download_name(projector_url) if projector_url else ""
        if projector_name:
            if projector_name.casefold() in {name.casefold() for name in names}:
                raise ValueError("Имя модуля mmproj совпадает с именем части модели.")
            downloads.append((projector_url, projector_name))
        transport = transport or build_opener(_HttpsRedirect()).open
        root = Path(library).resolve(strict=True)
        with TemporaryDirectory(prefix=".studio-import-download-", dir=root) as staging:
            folder = Path(staging)
            for index, (url, name) in enumerate(downloads):
                if cancel is not None and cancel.is_set():
                    raise InterruptedError("Скачивание отменено.")
                label = f"Скачивание {index + 1} из {len(downloads)} · {name}"
                progress(label, 0, 0)
                try:
                    response = transport(url, timeout=15)
                except OSError as exc:
                    raise RuntimeError(f"Не удалось скачать {name}.") from exc
                with response, (folder / name).open("xb") as output:
                    raw = response.headers.get("Content-Length", "")
                    total = int(raw) if raw.isdecimal() else 0
                    done = reported = 0
                    progress(label, done, total)
                    while True:
                        if cancel is not None and cancel.is_set():
                            raise InterruptedError("Скачивание отменено.")
                        try:
                            data = response.read(1024 * 1024)
                        except OSError as exc:
                            if cancel is not None and cancel.is_set():
                                raise InterruptedError("Скачивание отменено.") from exc
                            raise RuntimeError(f"Не удалось скачать {name}.") from exc
                        if not data:
                            break
                        output.write(data)
                        done += len(data)
                        if done - reported >= max(1024 * 1024, total // 100):
                            progress(label, done, total)
                            reported = done
                    if total and done != total:
                        raise RuntimeError(f"Скачивание {name} прервано. Получено {done} из {total} байт.")
                    progress(label, done, total)
            return self._import_model(folder / names[0], root, "",
                                      lambda done, total: progress("Проверка и импорт", done, total),
                                      cancel, folder / projector_name if projector_name else None,
                                      staging=folder)

    def delete_model(self, model_id: str, settings: dict, client=None,
                     allow_unload: bool = False, active_guard=None) -> int:
        """Delete only the selected installation after fresh validation."""
        row = self._model(model_id)
        if not row.get("available"):
            raise RuntimeError("Model installation is already absent")
        if active_guard and active_guard(row):
            raise RuntimeError("Model is active; stop its session before deletion")
        if row["backend"] == "gguf":
            if row.get("part_count", 1) > 1:
                raise RuntimeError("Удаление отдельных частей комплекта заблокировано.")
            running = local_model_processes(row["path"])
            if running:
                raise RuntimeError(f"Model is used by process {running[0]}")
            legacy_row = {"path": row["path"], "fingerprint": row["fingerprint"]}
            freed = delete_gguf(legacy_row, settings.get("model_dirs", []),
                                [*settings.get("known_files", []), *settings.get("library_files", [])])
        elif row["backend"] == "ollama":
            client = client or self._ollama(row["host"])
            delete_ollama(client, {"name": row["tag"], "digest": row["digest"],
                                   "size": row["size_bytes"]}, allow_unload)
            freed = int(row.get("size_bytes") or 0)
        elif row["backend"] == "llama.cpp":
            raise RuntimeError("External llama.cpp weights cannot be deleted by this application")
        else:
            raise ValueError(f"Unknown model backend: {row['backend']}")
        self.store.mark_missing(model_id)
        return freed

    def _model(self, model_id: str) -> dict:
        return next((row for row in self.store.models() if row["id"] == model_id), None) or self._missing(model_id)

    @staticmethod
    def _missing(model_id: str):
        raise KeyError(model_id)


def _download_name(url):
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        raise ValueError("Укажите прямую HTTPS-ссылку на файл GGUF.")
    name = unquote(parts.path.rsplit("/", 1)[-1])
    forbidden = '<>:"/\\|?*'
    if not name.lower().endswith(".gguf") or any(char in forbidden or ord(char) < 32 for char in name):
        raise ValueError("HTTPS-ссылка должна содержать имя файла GGUF.")
    if getattr(ntpath, "isreserved", lambda value: Path(value).is_reserved())(name):
        raise ValueError("Имя файла GGUF зарезервировано системой.")
    return name


class _HttpsRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parts = urlsplit(newurl)
        if parts.scheme != "https" or parts.username or parts.password:
            raise ValueError("Скачивание допускает только HTTPS-переадресацию.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)
