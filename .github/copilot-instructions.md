# Copilot instructions for smart-sketcher-gui

## Commands

- Install/sync dependencies: `uv sync`
- Clean launcher-equivalent dependency sync: `uv sync --frozen`
- Run the local web app: `uv run smart-sketcher-gui`
- Run with Uvicorn auto-reload for development: `uv run smart-sketcher-gui --reload`
- Run privately on only this PC: `uv run smart-sketcher-gui --local-only`
- Windows launcher script: `.\Start Smart Sketcher GUI.ps1`
- Build a compact Windows executable: `.\build_exe.ps1`
- Run without opening a browser: `uv run smart-sketcher-gui --no-browser`
- Override runtime settings with CLI flags or `SMART_SKETCHER_HOST`, `SMART_SKETCHER_PORT`, `SMART_SKETCHER_OPEN_BROWSER`, `SMART_SKETCHER_LOG_LEVEL`, and `SMART_SKETCHER_RELOAD`.
- Check all Python syntax: `python -m py_compile app\__init__.py app\main.py`
- Check one changed Python module: `python -m py_compile app\main.py`
- Check lockfile consistency: `uv lock --check`

Dependencies are pinned in `pyproject.toml` and locked in `uv.lock`. The console script `smart-sketcher-gui` maps to `app.main:main`.

## Architecture

- This is a local hybrid FastAPI app: `app\main.py` owns the backend API, BLE scan plumbing, image processing, in-memory state, and Uvicorn startup; `app\templates\index.html` is a self-contained Tailwind CDN dashboard with inline JavaScript.
- The backend exposes `GET /`, `GET /api/health`, `POST /api/scan`, `POST /api/upload`, `POST /api/projector/connect`, `POST /api/projector/disconnect`, `POST /api/projector/transfer`, `GET /api/projector/transfer`, `POST /api/projector/transfer/cancel`, and `POST /api/device/{action}`. The frontend calls those same endpoints directly with `fetch`.
- Runtime state is intentionally process-local. `ExecutionState` in `app\main.py` uses `threading.RLock` to track scanning, connection state, active address/name, queued processed image metadata, transfer progress, and the single active device operation. Do not add a database for this local-only context.
- `ProjectorRuntime` in `app\main.py` owns the optional Bleak client, characteristic validation, command writes, background image transfer task, cancellation event, and notification tracking; keep projector protocol state behind this backend boundary.
- Image uploads are never written to disk. The backend reads multipart bodies with explicit size limits, uses Pillow to normalize/fit images to 160x128, converts to big-endian RGB565 with Floyd-Steinberg dithering, stores bytes plus metadata in memory, and returns metadata only to the browser.
- BLE is optional at server startup. `BleakScanner` import failures and adapter/runtime scan failures are converted to JSON errors so the dashboard can still load.
- Keep default hosting LAN-friendly (`0.0.0.0`) for phone/tablet control on trusted home networks; PC-only access must be explicit through `--local-only`, `--host 127.0.0.1`, or `SMART_SKETCHER_HOST=127.0.0.1`.
- Uvicorn must keep `loop="asyncio"` in `run()` because BLE integration relies on the standard asyncio event loop.
- The upstream `smart_sketcher_tools\sketcher.py` checkout is treated as an optional external protocol source. `app\main.py` only registers/detects its path; upstream files must remain untouched and are ignored by `.gitignore`.
- `PRD\smart-sketcher-projector-upload-prd.html` is the protocol reference for projector upload work; if protocol orchestration grows, prefer product-owned adapter modules such as `app\projector\protocol.py`, `app\projector\ble_adapter.py`, and `app\projector\service.py` rather than putting BLE protocol logic in the UI.

## Project conventions

- Build changes on a feature branch rather than directly on `master`; open a pull request and enable automatic merge so the branch merges only after required tests/checks pass.
- Keep backend boundary errors JSON-shaped through `_json_error(...)` with `{"ok": false, "error": {"code": ..., "message": ...}}`; the dashboard's `explicitError(...)` expects this shape.
- Log backend lifecycle and hardware/image boundary events with the `smart_sketcher_gui.backend` logger and `extra={"event": "..."}` fields.
- Keep device actions limited to `next`, `previous`, and `replay` unless the UI and `ALLOWED_DEVICE_ACTIONS` are updated together.
- Keep dashboard changes self-contained in `app\templates\index.html`; there is no frontend build pipeline. The page uses direct `fetch` calls, `localStorage` for remembered projector state, and Tailwind via CDN.
- Do not expose raw Bleak objects, upstream modules, or raw image bytes to the browser; API responses should stay JSON metadata/status shaped.
- For physical projector upload work, preserve the protocol facts from the PRDs unless hardware testing proves otherwise: target device name `smART_sketcher2.0`, characteristic `0000ffe3-0000-1000-8000-00805f9b34fb`, image payload `128` lines x `320` bytes/line = `40960` bytes, and one active device operation at a time.
- Preserve the PRD in `PRD\smart-sketcher-gui-prd.html` as the product reference. If upstream integration changes, reconcile the current `smart_sketcher_tools\` detection with the PRD's pinned repo-in-repo guidance before implementing.
- Playwright MCP is configured in `.vscode\mcp.json` for browser/dashboard investigation.
- Use Windows-style paths in docs and commands for this repository.
