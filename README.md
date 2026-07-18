# smART sketcher GUI

Local FastAPI web GUI for exploring smART sketcher workflows. The app provides a browser dashboard, Bluetooth scan plumbing, image upload processing, and placeholder device-action endpoints while keeping the upstream tools isolated.

## Setup

Requires Python 3.11+ and [uv](https://docs.astral.sh/uv/).

```powershell
uv sync
```

Dependencies are pinned in `pyproject.toml` and locked in `uv.lock`.

## Run

```powershell
uv run smart-sketcher-gui
```

By default the server binds to `127.0.0.1:8000` and opens a browser. To run without opening a browser:

```powershell
$env:SMART_SKETCHER_OPEN_BROWSER = "0"; uv run smart-sketcher-gui
```

Optional runtime settings:

- `SMART_SKETCHER_HOST` (default: `127.0.0.1`)
- `SMART_SKETCHER_PORT` (default: `8000`)
- `SMART_SKETCHER_LOG_LEVEL` (default: `INFO`)

## Endpoints and features

- `GET /` - dashboard served from `app\templates\index.html`.
- `GET /api/health` - service status, connection state, queued image metadata, and upstream availability.
- `POST /api/scan` - Bluetooth LE scan with optional `timeout` query or JSON value from 1 to 30 seconds.
- `POST /api/upload` - accepts an image upload, fits it to 160x128, converts it to RGB565, and queues it for device use.
- `POST /api/device/{next|previous|replay}` - reserved device command bridge for later upstream/device integration.

## Upstream boundary

`smart_sketcher_tools\` is treated as an optional external upstream checkout. This GUI may detect it when present, but upstream files should remain untouched and upstream changes should stay in the upstream project.
