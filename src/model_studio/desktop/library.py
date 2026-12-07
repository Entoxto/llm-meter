"""Desktop commands for explicit imports into a chosen GGUF library."""

from threading import Event
from pathlib import Path

from PySide6.QtWidgets import QFileDialog


def _library_folder(studio):
    root = studio.settings.get("library_root")
    if root and Path(root).is_dir():
        return root
    return QFileDialog.getExistingDirectory(None, "Выберите общую папку для моделей GGUF")


def choose_library_import(studio, model_id=""):
    if "library_import" in studio._pending:
        return
    if model_id:
        row = next((row for row in studio.models if row["id"] == model_id), {})
        source = row.get("path", "")
    else:
        source, _ = QFileDialog.getOpenFileName(None, "Комплект GGUF для импорта", "", "GGUF (*.gguf)")
    if not source:
        return
    folder = _library_folder(studio)
    if not folder:
        return

    _submit_transfer(studio, lambda cancel, progress: studio.catalog.import_model(
        source, folder, model_id, lambda done, total: progress("Импорт комплекта", done, total), cancel))


def choose_library_download(studio, urls, projector_url):
    if "library_import" in studio._pending:
        return
    sources = [line.strip() for line in urls.splitlines() if line.strip()]
    if not sources:
        studio._update(error="Укажите HTTPS-ссылки на файлы GGUF.")
        return
    folder = _library_folder(studio)
    if folder:
        _submit_transfer(studio, lambda cancel, progress: studio.catalog.download_model(
            sources, folder, projector_url.strip(), progress, cancel))


def cancel_library_transfer(studio):
    cancel = getattr(studio, "_library_cancel", None)
    if cancel is not None and "library_import" in studio._pending:
        cancel.set()


def _submit_transfer(studio, operation):
    cancel = studio._library_cancel = Event()

    def publish(**state):
        studio.workers.events.put(("library_progress", state))

    def progress(label, done, total):
        publish(active=True, cancelable=not cancel.is_set(), label=label,
                done=float(done), total=float(total))

    def run():
        try:
            row = operation(cancel, progress)
        except InterruptedError:
            publish(active=False, status="cancelled", label="Операция отменена.")
            return None
        except Exception:
            publish(active=False, status="error", label="Операция завершилась ошибкой.")
            raise
        publish(active=False, status="complete", label=f"{row['name']} · готова к запуску.")
        return row

    def finished(row):
        if row:
            studio.refresh()

    studio._submit("library_import", run, finished)
