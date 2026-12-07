# Tauri shell (Phase C of native `.app` packaging)

Wraps the Phase A static frontend build in a native macOS shell, and
spawns the Phase B PyInstaller bundle (`backend/packaging/dist/
localist-sidecar/`) twice on launch — `localist-sidecar backend` and
`localist-sidecar mcp`, one child process per service — killing both on
quit. (Until 2026-12-04 these were two separate bundles,
`localist-backend/` and `localist-mcp/`, each with its own copy of Python.)

## Prerequisite: build the sidecars first

Tauri doesn't build these itself — `bundle.resources` in `tauri.conf.json`
just references `../../backend/packaging/dist/` directly, so it must
already exist:

```bash
cd backend/packaging
source ../.venv-packaging/bin/activate   # see backend/packaging/README.md
pyinstaller -y --clean localist-sidecar.spec   # --clean: see backend/packaging/README.md
```

## Why not Tauri's sidecar/`externalBin` mechanism

Checked against Tauri's own docs before building this: `externalBin` is
single-binary only. Our PyInstaller builds are onedir (an executable plus
a large `_internal/` dependency folder it needs alongside it) — that
doesn't fit. Instead, the onedir folder is bundled whole via the more
general `bundle.resources` (which does support directory-structure-
preserving folder bundling), resolved to a real path at runtime via
`app.path().resolve(..., BaseDirectory::Resource)`, and spawned with
plain Rust `std::process::Command` — not the shell plugin's JS-invokable
`Command`/sidecar API, whose capability system only allow-lists fixed
command names, not runtime-resolved paths. Nothing here is invoked from
JavaScript — spawning is app-lifecycle-driven — so no shell plugin or
capability JSON is needed at all; see `src/lib.rs`.

## Build

```bash
cd localist-ui
npx tauri build           # release — also produces a .dmg
npx tauri build --debug   # debug — same bundling, unoptimized, faster
```

Output: `src-tauri/target/{release,debug}/bundle/macos/Localist.app`.
Before using or shipping it, restore the sidecar symlinks Tauri's resource
copy loses and re-sign — see "Bundling into Localist.app" in
`backend/packaging/README.md`.

## A real bug this caught: `RunEvent::ExitRequested` doesn't fire here

`src/lib.rs`'s cleanup handler originally matched only on
`RunEvent::ExitRequested` — Tauri's docs describe it as the normal
"about to exit" hook. Live-tested (AppleScript `tell application
"Localist" to quit`, the same Apple Event Cmd+Q/Dock-quit send): this
app's default configuration goes straight to `RunEvent::Exit` with no
`ExitRequested` at all. Confirmed by adding temporary `eprintln!`
instrumentation and watching a real quit — both sidecar processes were
left running (`ps aux` showed them still alive after the app itself had
exited) until the handler was changed to match both events. Fixed; kept
matching both since `.take()` on the stored `Option<Child>` makes
handling either (or both) harmless.

## What's verified so far (Phase C)

Both debug and release `.app` builds: launched via `open` (the real user
flow, not a dev shortcut) and directly, both sidecars start automatically
and respond on their real ports, the real webview makes genuine periodic
`GET /health`/`GET /agents` calls that reach the packaged backend with no
CORS errors (confirms `main.py`'s `tauri://localhost` origin fix), a
screenshot confirmed the real frontend renders correctly (not blank), and
quitting via AppleScript reliably leaves zero orphaned processes. Not yet
covered: first-run config UX (Phase D — a fresh `.app` still defaults to
`omlx`, unreachable without setup, same as source-tree today), and wiring
`tauri build` to trigger the PyInstaller build itself rather than assuming
it's already done.

Code signing/notarization (Phase E) is a deliberate scope decision, not a
gap: no Apple Developer ID certificate is available for this project, so
the `.dmg`/`.app` ship unsigned. Gatekeeper blocks the first launch; users
allow it once in System Settings → Privacy & Security → **Open Anyway**, as
documented in the root `README.md`'s "Get the Mac app" section. `tauri.conf.json`'s `bundle` block has no signing identity or
entitlements config for the same reason.

## A real bug this caught: `tauri build`'s ad-hoc signature breaks once resources are added

`tauri build` ad-hoc-signs `Localist.app` before `bundle.resources`
(the sidecar folders) are copied in, which invalidates the signature's
resource seal — `codesign --verify --deep --strict` fails with "code has
no resources but signature indicates they must be present". Live-tested:
a `.dmg` built from that broken signature triggers macOS's **"is damaged
and can't be opened"** error on a real quarantined download — the harsher
failure mode current macOS uses for an invalid signature, distinct from
(and not fixable by) the normal "unidentified developer" gate that
Privacy & Security → **Open Anyway** gets past. The fix is to re-sign ad-hoc *after* resources are
in place and rebuild the DMG from the corrected `.app`:

```bash
APP=target/release/bundle/macos/Localist.app
DMG=target/release/bundle/dmg/Localist_0.1.0_aarch64.dmg
codesign --force --deep --sign - "$APP"
codesign --verify --deep --strict --verbose=4 "$APP"   # should report "valid on disk"
rm -f "$DMG"
hdiutil create -volname "Localist" -srcfolder "$APP" -ov -format UDZO "$DMG"
```

This is automated as a build step in `.github/workflows/release-macos.yml`
("Re-sign .app and rebuild DMG") — a local `tauri build` still needs this
run manually afterward, same as before CI picked it up.

## Logs

The sidecars' stdout/stderr go to `/dev/null` on purpose (see `spawn_sidecar` in `src/lib.rs`), so
logging goes to files instead, all in `~/Library/Logs/Localist/`:

- `backend.log` and `mcp.log`, written by the frozen launchers (`backend/packaging/run_*.py`) through
  `localist.log_file`
- `app.log`, written by this shell's `tauri_plugin_log` in debug and release builds

Each file rotates at 5 MB, keeping 3 old copies. The shell passes the folder to both sidecars as
`LOCALIST_LOG_DIR`. Settings → Logs → **Show logs** opens it in Finder. The level comes from
`LOCALIST_LOG_LEVEL` in the packaged `.env`. Details are in architecture §7.30.

## Releasing a new version

No auto-update path exists yet — every release is a fresh manual
download/install for users (drag to Applications, relaunch; only the very
first install needs **Open Anyway**). To cut a new one:

1. Add a bullet for each user-visible change to the root `CHANGELOG.md`,
   each one containing the exact tag, e.g. `(vX.Y.Z)` — the workflow builds
   the release notes from those lines (see `CONTRIBUTING.md`'s "Releasing").
2. Bump the version number in **both** `localist-ui/package.json` and
   `localist-ui/src-tauri/tauri.conf.json` (`"version"` field in each —
   they must match).
3. Commit that bump.
4. Tag the commit and push the tag: `git tag vX.Y.Z && git push origin vX.Y.Z`.
   This is what triggers `.github/workflows/release-macos.yml` — pushing
   the branch alone does not.
5. The workflow builds the sidecars, builds + re-signs the `.app`/`.dmg`,
   and creates (or updates) a **draft** release for that tag. It does not
   publish automatically.
6. Review the draft on GitHub (download and test the DMG if in doubt),
   then click **Publish release** when satisfied.

Re-running the workflow against a tag that already has a draft release
updates that draft's assets. `softprops/action-gh-release` alone keeps the
draft's old title/body (seen live on 2026-11-14, when v0.1.7's draft missed
a bullet), so the workflow's "Refresh draft release notes" step overwrites
the notes while the release is still a draft. A published release's notes
are left alone, so edits made by hand after publishing survive.
