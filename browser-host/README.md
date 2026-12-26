# Model Studio browser companion

This is a separate Electron process for OpenCode V2's native browser. It bundles the official OpenCode desktop browser pane and Chromium implementation from [OpenCode v2.0.15, commit `6f3639d`](https://github.com/anomalyco/opencode/tree/6f3639d82ed0760091792189b78f8eeb44f699b1). The copied files retain OpenCode's MIT license in `vendor/opencode/LICENSE`. The companion adds only process lifecycle, an explicit localhost endpoint, private tab state, and a readiness gate; it does not reimplement browser tools.

## Build

The [Windows build](../docs/BUILD.md#opencode-browser-companion) packages the companion
in a temporary workspace. The source launcher can use the installed copy directly.
Run the following commands here only for standalone companion development.
Use Windows with Node.js 22.19 or later. Tested with Node.js 26 LTS and npm 12.

```powershell
npm ci --ignore-scripts
npm test
npm run package:win
npm ls --all
npm audit
```

The package script downloads Electron if npm omitted its postinstall, builds two JavaScript bundles, and copies the Electron distribution directly into `dist/win-unpacked`. `ModelStudioBrowser.exe` is the Electron executable itself, without a launcher or self-extracting wrapper. It is owned by the launching Studio process and can be shut down by stdin EOF.

## Protocol

The first stdin line is JSON `{ "url": "http://127.0.0.1:PORT/", "password": "...", "project": "ABSOLUTE_PATH", "data_dir": "ABSOLUTE_PATH", "parent_pid": 123 }`. Credentials stay in this pipe and are never printed. Subsequent lines may be `{ "type": "focus", "session_id": "..." }` or `{ "type": "stop" }`. The companion emits newline-delimited JSON: `attached` and `detached` events with `session_id`, then `ready` after at least one official browser pane registration completes. `warning` is recoverable; `error` is fatal for the launcher. A session created in another project is ignored. The Electron window opens only on a browser tab focus request.

`dist/win-unpacked/gate` is an OpenCode plugin. Configure it with `owner_id` and `ready_file`. Its prompt hook waits up to eight seconds for an atomic lease `{ "owner_id": "...", "sessions": ["session-id"], "updated_at": 1234567890 }`, with a timestamp no older than six seconds. Studio publishes a session only after attachment and removes it on detach. OpenCode 2.4 and later own browser permissions. Studio passes `native_permissions: true` so the gate only waits for attachment. Earlier versions require a Studio-owned allow rule. The gate repairs that rule with a fresh lease and revokes a stale marked rule without touching subsequent user rules. Explicit user denies remain in force in both modes. The gate does not register browser tools.

## Source inventory

The 13 unmodified upstream source files and SHA-256 hashes are listed in [UPSTREAM.sha256](UPSTREAM.sha256). Paths under `vendor/opencode/packages/desktop/src/main/browser`, plus `browser-chromium.ts` and `browser-pane.ts`, are from the pinned commit. `ipc-events.ts`, `service/sidecar-credentials.ts`, and `shared/ipc-rpc/events.ts` in that tree are local adapters, not upstream copies. The OpenCode npm packages are pinned separately in `package.json` and `package-lock.json`. Their Effect peer version also determines both platform packages. `build.mjs` resolves the former HTTP import and provides `src/effect-encoding.ts` only to the pinned network module. Check these adapters and verify `UPSTREAM.sha256` before changing the desktop snapshot.

The npm overrides keep glob, minimatch and tar on patched releases while the upstream transitive ranges still select older majors. Review them on upgrade. Run the [live browser tests](../docs/OPENCODE.md) against a local test page after packaging. These cover cold startup, attachment, explicit denial, recovery and shutdown.
