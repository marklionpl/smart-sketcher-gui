# smART sketcher GUI

Local FastAPI web GUI for exploring smART sketcher workflows. The app provides a browser dashboard, Bluetooth scan plumbing, image upload processing, and placeholder device-action endpoints while keeping the upstream tools isolated.

## Setup

Requires Python 3.11+ and [uv](https://docs.astral.sh/uv/).

```powershell
uv sync
```

Dependencies are pinned in `pyproject.toml` and locked in `uv.lock`.

## Run

For one-click startup on Windows, double-click:

```powershell
.\Start Smart Sketcher GUI.cmd
```

The launcher uses `uv` when it is installed. If `uv` is not available, it falls back to a local `.venv` created with Python 3.11+, installs the app there, starts the local server, and keeps the command window open while the app is running. The app opens the dashboard in your default browser.

From a terminal, you can run the same app directly:

```powershell
uv run smart-sketcher-gui
```

By default the server binds to `127.0.0.1:8000` and opens a browser. To expose it to phones or tablets on the same trusted LAN:

```powershell
uv run smart-sketcher-gui --lan
```

LAN mode binds to `0.0.0.0`, opens the local dashboard on the PC, and prints phone-ready network URLs. To run without opening a browser:

```powershell
uv run smart-sketcher-gui --no-browser
```

For development, restart the Uvicorn server automatically when files under `app\` change:

```powershell
uv run smart-sketcher-gui --reload
```

Optional runtime settings:

- `SMART_SKETCHER_HOST` (default: `127.0.0.1`)
- `SMART_SKETCHER_PORT` (default: `8000`)
- `SMART_SKETCHER_LOG_LEVEL` (default: `INFO`)
- `SMART_SKETCHER_RELOAD` (set to `1`, `true`, `yes`, or `on` to enable auto-reload)

## Endpoints and features

- `GET /` - dashboard served from `app\templates\index.html`.
- `GET /api/health` - service status, connection state, queued image metadata, and upstream availability.
- `POST /api/scan` - Bluetooth LE scan with optional `timeout` query or JSON value from 1 to 30 seconds.
- `POST /api/upload` - accepts an image upload, fits it to 160x128, converts it to RGB565, and queues it for device use.
- `POST /api/device/{next|previous|replay}` - reserved device command bridge for later upstream/device integration.

## Upstream boundary

`smart_sketcher_tools\` is treated as an optional external upstream checkout. This GUI may detect it when present, but upstream files should remain untouched and upstream changes should stay in the upstream project.

Current integration points:

- `app\main.py` defines `UPSTREAM_DIR = PROJECT_ROOT / "smart_sketcher_tools"` and `UPSTREAM_SKETCHER = UPSTREAM_DIR / "sketcher.py"`.
- At backend startup, `register_upstream_paths()` adds the project root and optional upstream checkout to `sys.path` only when those paths exist.
- `_detect_upstream()` checks whether `smart_sketcher_tools.sketcher` or `sketcher` is importable, without importing or running the upstream CLI.
- `GET /api/health` exposes that detection result under the `upstream` field so the dashboard and diagnostics can tell whether the optional tools checkout is present.
- Upload handling is implemented locally: images are normalized to 160x128 and converted to big-endian RGB565 bytes in `app\main.py`. The BLE scan endpoint uses `bleak` directly, and the device command bridge is still reserved for a later implementation step.
