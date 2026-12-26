# Windows folder build

The tested build produces `dist/ModelStudio/ModelStudio.exe` with its Qt and
Python dependencies in the same folder. Copy the **whole** `ModelStudio` folder;
the `.exe` alone is not sufficient. GGUF weights, llama-server, Ollama, OpenCode,
user settings, and the SQLite database are not bundled. By default, user data
is written under `%LOCALAPPDATA%/ModelStudio`.

## Rebuild

Use uv from the repository root in PowerShell. The Python version is pinned in
`.python-version`. The app and the `build` dependency group share `uv.lock`.
Use the locked group for packaging so PyInstaller and its hooks stay in sync
with Qt. The project needs only PySide6 Essentials for its QML and SVG imports.

```powershell
uv sync --locked --group build
powershell -NoProfile -ExecutionPolicy Bypass -File tools\build_windows.ps1
```

The script checks the local environment against the lock before packaging. It builds from `packaging/ModelStudio.spec` and starts the
packaged app with `--demo`, an
isolated `--data-dir`, software rendering, and `--capture`. It requires a
nonempty screenshot before declaring success. Use `-SkipSmoke` only when the
offscreen capture is intentionally unavailable. Successful builds remove the smoke
data, image and PyInstaller analysis directory. A failed smoke test leaves its
`build/pyinstaller/smoke-*` folder for diagnosis.

The spec derives source paths from its own location, so the checkout folder may
be renamed or moved. The build script temporarily restricts `PATH` to the
venv, Python, and Windows directories. This prevents unrelated DLLs already on
the developer's `PATH` from being included in the distribution. It restores
the original environment afterward.

## Optional build without Electron

Keep the full installation in `dist/ModelStudio`. Build this variant only on
explicit request. An absent `build/staged-core` directory is expected during
normal development, including Python package checks.

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File tools\build_windows.ps1 -WithoutBrowserHost
```

The output in `build/staged-core/ModelStudio` keeps the model launcher, chat
and OpenCode Web. It disables built-in browser tools and requires neither Node
nor npm. It has a separate staging inventory and cannot reuse `-UseBuiltBrowserHost`.
Check that the smoke capture passes and the output has no `browser-host` directory.
For a test-only request, verify the generated files against `.modelstudio.sha256`
and remove the temporary output and inventory after the check.

## Why PyInstaller

The architecture proposed `pyside6-deploy` as the first candidate. Its
standalone dry run on this machine required Nuitka and reported that `dumpbin`
was unavailable; no C compiler was present on `PATH`. PyInstaller provided a
Windows folder build using pinned wheels from the Python package index, without
installing a compiler or changing the system Python. The distribution includes Qt Quick, QML modules and, by default, the Electron companion. This is a verified
developer build, not a signed installer. Run a final build after UI/QML changes
before distributing it.

## Verification scope

### OpenCode browser companion

Full Windows packaging builds `browser-host` with Node/npm and its committed
lockfile in a temporary directory under `build/pyinstaller`. It moves the
companion into the output and removes the temporary npm dependencies even
on failure. The companion contains the pinned OpenCode Desktop browser implementation and
Electron. This is a direct folder distribution, not a self-extracting executable.
Keep `browser-host/` beside `ModelStudio.exe` when copying the application.
See [browser-host](../browser-host/README.md) for Node requirements, build checks,
third-party provenance and licensing.

With an existing installation, the default command keeps it in place and switches
to the fixed staging directory. Select the same directory explicitly for QA.

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File tools/build_windows.ps1 -OutputRoot build/staged-release
```

Only the matching staged `ModelStudio` folder is reusable. The script compares it with
`.modelstudio.sha256` from the previous successful build. A change, missing
inventory, link or existing custom destination stops replacement for inspection.
Keep user files, measurements and logs outside this generated bundle.

For a local update, close Studio and its companion after the staged checks pass.
Check that the working release can be rebuilt from its Git commit. Keep the
current installation temporarily during the swap. Move the complete staged
folder into `dist/ModelStudio` and repeat the isolated smoke test. Restore the
original folder if the test fails. After success, remove the temporary copy
once you have verified it contains only generated application files.
For a later rollback, check out the required commit in a separate Git worktree
and follow that revision's build instructions. Git does not restore user data.
Keep database backups separate from application builds.

When running from source, Studio uses an explicit development build in
`browser-host/dist/win-unpacked` if it has the executable, app and gate.
Otherwise it shares `dist/ModelStudio/browser-host` with the installed build.
A portable build always uses its adjacent companion. Staging and rollback
directories are never searched. Use `-UseBuiltBrowserHost` to copy the same
companion selected by the source launcher into a new build only after checking
that it matches the intended browser sources and lockfile.
The regular Python tests do not start Chromium or a model. Browser integration
requires a separate isolated acceptance run; Qt capture alone cannot prove it.

The automated smoke proves that the packaged process starts, loads the QML
view and SVG/Qt resources, renders a page, writes to an isolated SQLite data
directory, captures an image, and exits. Live model startup and GPU behavior
must be checked separately on the target computer with its chosen runtime.
The executable was also smoke-launched with a working directory under Windows
`%TEMP%`, outside the Python checkout, with `PYTHONPATH` unset.

## Launching from an MSIX development host

Use `powershell -NoProfile -ExecutionPolicy Bypass -File tools/start_windows.ps1`
to open the installed app through Explorer and the normal application shortcut.
Starting the EXE directly as a child of an MSIX host can inherit AppData
virtualization. In Codex this produced a separate stale database under
`Packages/OpenAI.Codex_*/LocalCache/Local/ModelStudio` while displaying the usual
`%LOCALAPPDATA%/ModelStudio` path. The normal desktop launch retained the user's
completed research. Never replace the desktop database with that stale copy.
For diagnosis, `GetFinalPathNameByHandleW` reveals the actual opened path;
a read-only SQLite snapshot taken by a helper launched through Explorer can
be inspected from the development workspace without changing the original.

Explicit `--data-dir` directories inside the workspace remain appropriate for
isolated build smoke tests.


## Application icon and shortcuts

The editable brand mark is `src/model_studio/desktop/icons/model-studio.svg`;
`model-studio.ico` contains 16, 24, 32, 48, 64, 128 and 256 pixel frames.
Bootstrap loads the ICO as the Qt window icon and sets the Windows identity
`ModelStudio.Desktop`; the PyInstaller spec embeds the same icon in the EXE.

After building, create shortcuts with:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File tools/create_shortcuts.ps1
```

The script finds the Windows desktop through SpecialFolder and creates
`Модельная студия.lnk` there and in the repository root. The shortcuts target
`dist/ModelStudio/ModelStudio.exe`, use the source ICO directly and carry the same
`System.AppUserModel.ID` as the running application. They contain local paths
and are not committed. Using the source ICO avoids the generic icon of an older installed EXE while a new build is staged. The script notifies the Windows shell about the updated shortcut. An existing shortcut pointing elsewhere is not overwritten.
Windows taskbar pinning remains a user action: pin the updated running app;
if an old pin keeps a cached icon, unpin it and pin the updated shortcut.
