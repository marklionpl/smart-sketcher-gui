"""FastAPI backend for the local smART sketcher GUI.

The upstream ``smart_sketcher_tools`` CLI is intentionally treated as an
external dependency. This module only registers import paths and exposes a
safe service boundary for future BLE/upload integration.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import logging
import os
import sys
import threading
import uuid
import warnings
import webbrowser
from dataclasses import dataclass
from datetime import datetime, timezone
from email import policy
from email.parser import BytesParser
from io import BytesIO
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates

try:  # BLE must remain optional at startup so missing adapters never crash UI.
    from bleak import BleakScanner
    from bleak.exc import BleakError
except ImportError:  # pragma: no cover - depends on local environment.
    BleakError = Exception  # type: ignore[assignment]
    BleakScanner = None  # type: ignore[assignment]

try:
    from PIL import Image, ImageOps, UnidentifiedImageError
except ImportError:  # pragma: no cover - dependency is provided by pyproject.
    Image = None  # type: ignore[assignment]
    ImageOps = None  # type: ignore[assignment]
    UnidentifiedImageError = OSError  # type: ignore[assignment]


PROJECT_ROOT = Path(__file__).resolve().parents[1]
APP_DIR = Path(__file__).resolve().parent
TEMPLATE_DIR = APP_DIR / "templates"
UPSTREAM_DIR = PROJECT_ROOT / "smart_sketcher_tools"
UPSTREAM_SKETCHER = UPSTREAM_DIR / "sketcher.py"

NATIVE_WIDTH = 160
NATIVE_HEIGHT = 128
RGB565_BYTES_PER_PIXEL = 2
RGB565_LINE_BYTES = NATIVE_WIDTH * RGB565_BYTES_PER_PIXEL
RGB565_OUTPUT_BYTES = NATIVE_HEIGHT * RGB565_LINE_BYTES

DEFAULT_SCAN_TIMEOUT_SECONDS = 5.0
MIN_SCAN_TIMEOUT_SECONDS = 1.0
MAX_SCAN_TIMEOUT_SECONDS = 30.0

MAX_IMAGE_UPLOAD_BYTES = 8 * 1024 * 1024
MAX_MULTIPART_BYTES = MAX_IMAGE_UPLOAD_BYTES + (64 * 1024)
MAX_SOURCE_PIXELS = 40_000_000

ALLOWED_DEVICE_ACTIONS = {"next", "previous", "replay"}


def _configure_logging() -> logging.Logger:
    level_name = os.getenv("SMART_SKETCHER_LOG_LEVEL", "INFO").upper()
    level = getattr(logging, level_name, logging.INFO)
    if not logging.getLogger().handlers:
        logging.basicConfig(
            level=level,
            format="%(asctime)s %(levelname)s %(name)s %(message)s",
        )
    logger = logging.getLogger("smart_sketcher_gui.backend")
    logger.setLevel(level)
    return logger


logger = _configure_logging()


def register_upstream_paths() -> list[str]:
    """Register paths needed for the untouched upstream CLI, when present."""

    added: list[str] = []
    for candidate in (PROJECT_ROOT, UPSTREAM_DIR):
        if not candidate.exists():
            continue
        candidate_str = str(candidate)
        if candidate_str not in sys.path:
            sys.path.insert(0, candidate_str)
            added.append(candidate_str)
    return added


def _detect_upstream() -> dict[str, Any]:
    """Detect importability without importing/running the upstream CLI."""

    candidates = ("smart_sketcher_tools.sketcher", "sketcher")
    for import_name in candidates:
        try:
            spec = importlib.util.find_spec(import_name)
        except ModuleNotFoundError:
            continue
        except (ImportError, AttributeError, ValueError) as exc:
            logger.warning(
                "upstream.detect_failed",
                extra={"event": "upstream_detect_failed", "import_name": import_name},
                exc_info=True,
            )
            continue
        if spec is not None:
            return {
                "available": True,
                "module": import_name,
                "path": str(UPSTREAM_SKETCHER) if UPSTREAM_SKETCHER.exists() else None,
                "path_present": UPSTREAM_SKETCHER.exists(),
            }
    return {
        "available": False,
        "module": None,
        "path": str(UPSTREAM_SKETCHER),
        "path_present": UPSTREAM_SKETCHER.exists(),
    }


REGISTERED_UPSTREAM_PATHS = register_upstream_paths()
UPSTREAM_STATUS = _detect_upstream()

if Image is not None:
    Image.MAX_IMAGE_PIXELS = MAX_SOURCE_PIXELS


@dataclass(frozen=True)
class QueuedImage:
    payload: bytes
    metadata: dict[str, Any]


class ExecutionState:
    """Thread-safe local singleton for the active app context."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._scanning = False
        self._connection_state = "disconnected"
        self._active_address: str | None = None
        self._queued_image: QueuedImage | None = None

    def begin_scan(self) -> bool:
        with self._lock:
            if self._scanning:
                return False
            self._scanning = True
            return True

    def end_scan(self) -> None:
        with self._lock:
            self._scanning = False

    def queue_image(self, payload: bytes, metadata: dict[str, Any]) -> None:
        with self._lock:
            self._queued_image = QueuedImage(payload=payload, metadata=dict(metadata))

    def is_connected(self) -> bool:
        with self._lock:
            return self._connection_state == "connected" and self._active_address is not None

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            queued_metadata = (
                dict(self._queued_image.metadata) if self._queued_image is not None else None
            )
            return {
                "scanning": self._scanning,
                "connection_state": self._connection_state,
                "active_address": self._active_address,
                "queued_image": queued_metadata,
            }


state = ExecutionState()

templates = Jinja2Templates(directory=str(TEMPLATE_DIR))
app = FastAPI(title="smART sketcher GUI", version="0.1.0")

logger.info(
    "backend.initialized",
    extra={
        "event": "backend_initialized",
        "registered_upstream_paths": REGISTERED_UPSTREAM_PATHS,
        "upstream_available": UPSTREAM_STATUS["available"],
        "template_dir": str(TEMPLATE_DIR),
    },
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json_error(
    status_code: int,
    code: str,
    message: str,
    *,
    details: dict[str, Any] | None = None,
) -> JSONResponse:
    payload: dict[str, Any] = {
        "ok": False,
        "error": {
            "code": code,
            "message": message,
        },
    }
    if details:
        payload["error"]["details"] = details
    return JSONResponse(status_code=status_code, content=payload)


def _health_payload() -> dict[str, Any]:
    snapshot = state.snapshot()
    return {
        "status": "ok",
        "scanning": snapshot["scanning"],
        "connection": {
            "state": snapshot["connection_state"],
            "active_address": snapshot["active_address"],
        },
        "queued_image": snapshot["queued_image"],
        "upstream": UPSTREAM_STATUS,
    }


@app.get("/", response_class=HTMLResponse)
async def dashboard(request: Request) -> HTMLResponse:
    if not (TEMPLATE_DIR / "index.html").exists():
        logger.warning(
            "dashboard.template_missing",
            extra={"event": "dashboard_template_missing", "template_dir": str(TEMPLATE_DIR)},
        )
        return HTMLResponse(
            "<!doctype html><html><head><title>smART sketcher GUI</title></head>"
            "<body><h1>smART sketcher GUI</h1>"
            "<p>Frontend template is not installed yet.</p></body></html>"
        )
    return templates.TemplateResponse("index.html", {"request": request, "health": _health_payload()})


@app.get("/api/health")
async def health() -> dict[str, Any]:
    return _health_payload()


async def _scan_timeout_from_request(request: Request) -> float:
    timeout = DEFAULT_SCAN_TIMEOUT_SECONDS
    content_type = request.headers.get("content-type", "")
    if content_type.startswith("application/json"):
        try:
            body = await request.json()
        except ValueError as exc:
            raise ValueError("Request JSON is invalid.") from exc
        if isinstance(body, dict) and body.get("timeout") is not None:
            timeout = float(body["timeout"])
    query_timeout = request.query_params.get("timeout")
    if query_timeout is not None:
        timeout = float(query_timeout)
    if not MIN_SCAN_TIMEOUT_SECONDS <= timeout <= MAX_SCAN_TIMEOUT_SECONDS:
        raise ValueError(
            f"Scan timeout must be between {MIN_SCAN_TIMEOUT_SECONDS:g} and "
            f"{MAX_SCAN_TIMEOUT_SECONDS:g} seconds."
        )
    return timeout


def _device_to_dict(device: Any) -> dict[str, Any]:
    details = getattr(device, "details", None)
    rssi = getattr(device, "rssi", None)
    if rssi is None and isinstance(details, dict):
        rssi = details.get("rssi") or details.get("RSSI")
    return {
        "name": getattr(device, "name", None) or "Unknown device",
        "address": getattr(device, "address", None),
        "rssi": rssi,
    }


@app.post("/api/scan")
async def scan_devices(request: Request) -> JSONResponse:
    if BleakScanner is None:
        logger.error("scan.bleak_unavailable", extra={"event": "scan_bleak_unavailable"})
        return _json_error(
            503,
            "bleak_unavailable",
            "The bleak Bluetooth package is unavailable. Install dependencies with uv.",
        )

    try:
        timeout = await _scan_timeout_from_request(request)
    except (TypeError, ValueError) as exc:
        logger.warning(
            "scan.invalid_request",
            extra={"event": "scan_invalid_request", "reason": str(exc)},
        )
        return _json_error(400, "invalid_scan_request", str(exc))

    if not state.begin_scan():
        logger.info("scan.already_running", extra={"event": "scan_already_running"})
        return _json_error(409, "scan_in_progress", "A Bluetooth scan is already in progress.")

    logger.info("scan.started", extra={"event": "scan_started", "timeout": timeout})
    try:
        devices = await BleakScanner.discover(timeout=timeout)
        normalized = [_device_to_dict(device) for device in devices]
        logger.info(
            "scan.completed",
            extra={"event": "scan_completed", "device_count": len(normalized)},
        )
        return JSONResponse(
            content={
                "ok": True,
                "devices": normalized,
                "count": len(normalized),
                "timeout": timeout,
            }
        )
    except BleakError as exc:
        logger.exception("scan.bluetooth_unavailable", extra={"event": "scan_bleak_error"})
        return _json_error(
            503,
            "bluetooth_unavailable",
            "Bluetooth scanning is unavailable. Check that Bluetooth is enabled and permitted.",
            details={"exception": exc.__class__.__name__},
        )
    except (OSError, RuntimeError) as exc:
        logger.exception("scan.adapter_error", extra={"event": "scan_adapter_error"})
        return _json_error(
            503,
            "bluetooth_adapter_error",
            "Bluetooth adapter could not be used for scanning.",
            details={"exception": exc.__class__.__name__},
        )
    finally:
        state.end_scan()


class UploadValidationError(ValueError):
    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code


async def _read_limited_body(request: Request) -> bytes:
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            declared_length = int(content_length)
        except ValueError as exc:
            raise UploadValidationError("invalid_content_length", "Content-Length is invalid.") from exc
        if declared_length > MAX_MULTIPART_BYTES:
            raise UploadValidationError(
                "upload_too_large",
                f"Upload exceeds the {MAX_IMAGE_UPLOAD_BYTES // (1024 * 1024)} MiB limit.",
                413,
            )

    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > MAX_MULTIPART_BYTES:
            raise UploadValidationError(
                "upload_too_large",
                f"Upload exceeds the {MAX_IMAGE_UPLOAD_BYTES // (1024 * 1024)} MiB limit.",
                413,
            )
    return bytes(body)


def _extract_image_part(content_type: str, body: bytes) -> tuple[bytes, dict[str, Any]]:
    if not content_type.lower().startswith("multipart/form-data"):
        raise UploadValidationError(
            "invalid_content_type",
            "Upload must be multipart/form-data with an image file field.",
            415,
        )

    raw_message = (
        f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("utf-8")
        + body
    )
    try:
        message = BytesParser(policy=policy.default).parsebytes(raw_message)
    except Exception as exc:
        raise UploadValidationError("invalid_multipart", "Multipart upload is malformed.") from exc

    if not message.is_multipart():
        raise UploadValidationError("invalid_multipart", "Multipart upload is malformed.")

    selected_payload: bytes | None = None
    selected_info: dict[str, Any] | None = None

    for part in message.iter_parts():
        if part.get_content_disposition() != "form-data":
            continue
        filename = part.get_filename()
        field_name = part.get_param("name", header="content-disposition")
        if filename is None and field_name not in {"file", "image", "upload"}:
            continue

        payload = part.get_payload(decode=True)
        if payload is None:
            raw_payload = part.get_payload(decode=False)
            if isinstance(raw_payload, str):
                payload = raw_payload.encode(part.get_content_charset() or "utf-8")
            else:
                payload = bytes(raw_payload)

        selected_payload = bytes(payload)
        selected_info = {
            "filename": filename or "uploaded-image",
            "field_name": field_name,
            "content_type": part.get_content_type(),
        }
        break

    if selected_payload is None or selected_info is None:
        raise UploadValidationError("missing_file", "No image file was found in the upload.")
    if not selected_payload:
        raise UploadValidationError("empty_file", "Uploaded image file is empty.")
    if len(selected_payload) > MAX_IMAGE_UPLOAD_BYTES:
        raise UploadValidationError(
            "upload_too_large",
            f"Image exceeds the {MAX_IMAGE_UPLOAD_BYTES // (1024 * 1024)} MiB limit.",
            413,
        )
    selected_info["input_bytes"] = len(selected_payload)
    return selected_payload, selected_info


def _compose_native_image(image: Any) -> Any:
    image = ImageOps.exif_transpose(image)
    source = image.convert("RGBA")
    resampling = getattr(Image, "Resampling", Image).LANCZOS
    source.thumbnail((NATIVE_WIDTH, NATIVE_HEIGHT), resampling)
    canvas = Image.new("RGBA", (NATIVE_WIDTH, NATIVE_HEIGHT), (255, 255, 255, 255))
    offset = ((NATIVE_WIDTH - source.width) // 2, (NATIVE_HEIGHT - source.height) // 2)
    canvas.alpha_composite(source, offset)
    return canvas.convert("RGB")


def _clamp_channel(value: float) -> float:
    if value < 0.0:
        return 0.0
    if value > 255.0:
        return 255.0
    return value


def _quantize(value: float, max_value: int) -> int:
    quantized = int((_clamp_channel(value) * max_value / 255.0) + 0.5)
    if quantized < 0:
        return 0
    if quantized > max_value:
        return max_value
    return quantized


def _rgb565_with_floyd_steinberg(image: Any) -> bytes:
    pixels = [[float(channel) for channel in pixel] for pixel in image.getdata()]
    output = bytearray()

    def add_error(x_pos: int, y_pos: int, error: tuple[float, float, float], factor: float) -> None:
        if 0 <= x_pos < NATIVE_WIDTH and 0 <= y_pos < NATIVE_HEIGHT:
            index = (y_pos * NATIVE_WIDTH) + x_pos
            pixels[index][0] += error[0] * factor
            pixels[index][1] += error[1] * factor
            pixels[index][2] += error[2] * factor

    for y in range(NATIVE_HEIGHT):
        for x in range(NATIVE_WIDTH):
            index = (y * NATIVE_WIDTH) + x
            old_r, old_g, old_b = (_clamp_channel(channel) for channel in pixels[index])

            r5 = _quantize(old_r, 31)
            g6 = _quantize(old_g, 63)
            b5 = _quantize(old_b, 31)

            new_r = r5 * 255.0 / 31.0
            new_g = g6 * 255.0 / 63.0
            new_b = b5 * 255.0 / 31.0
            error = (old_r - new_r, old_g - new_g, old_b - new_b)

            packed = (r5 << 11) | (g6 << 5) | b5
            output.append((packed >> 8) & 0xFF)
            output.append(packed & 0xFF)

            add_error(x + 1, y, error, 7.0 / 16.0)
            add_error(x - 1, y + 1, error, 3.0 / 16.0)
            add_error(x, y + 1, error, 5.0 / 16.0)
            add_error(x + 1, y + 1, error, 1.0 / 16.0)

    if len(output) != RGB565_OUTPUT_BYTES:
        raise RuntimeError("RGB565 conversion produced an unexpected byte count.")
    return bytes(output)


def _process_image_upload(image_bytes: bytes, file_info: dict[str, Any]) -> tuple[bytes, dict[str, Any]]:
    if Image is None or ImageOps is None:
        raise UploadValidationError(
            "pillow_unavailable",
            "The Pillow image package is unavailable. Install dependencies with uv.",
            503,
        )

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(image_bytes)) as source_image:
                source_image.load()
                source_width, source_height = source_image.size
                source_format = source_image.format
                if source_width * source_height > MAX_SOURCE_PIXELS:
                    raise UploadValidationError(
                        "image_too_large",
                        f"Image exceeds the {MAX_SOURCE_PIXELS:,} pixel safety limit.",
                        413,
                    )
                native_image = _compose_native_image(source_image)
    except UploadValidationError:
        raise
    except Image.DecompressionBombError as exc:
        raise UploadValidationError(
            "image_too_large",
            f"Image exceeds the {MAX_SOURCE_PIXELS:,} pixel safety limit.",
            413,
        ) from exc
    except Image.DecompressionBombWarning as exc:
        raise UploadValidationError(
            "image_too_large",
            f"Image exceeds the {MAX_SOURCE_PIXELS:,} pixel safety limit.",
            413,
        ) from exc
    except UnidentifiedImageError as exc:
        raise UploadValidationError(
            "invalid_image",
            "Uploaded file is not a supported image.",
            400,
        ) from exc
    except OSError as exc:
        raise UploadValidationError(
            "corrupt_image",
            "Uploaded image is corrupt or could not be decoded.",
            400,
        ) from exc

    rgb565 = _rgb565_with_floyd_steinberg(native_image)
    digest = hashlib.sha256(rgb565).hexdigest()
    metadata = {
        "id": str(uuid.uuid4()),
        "filename": file_info["filename"],
        "content_type": file_info["content_type"],
        "source_format": source_format,
        "source_width": source_width,
        "source_height": source_height,
        "target_width": NATIVE_WIDTH,
        "target_height": NATIVE_HEIGHT,
        "fit_mode": "contain",
        "dithering": "floyd_steinberg_rgb565",
        "rgb565_byte_order": "big_endian",
        "line_count": NATIVE_HEIGHT,
        "bytes_per_line": RGB565_LINE_BYTES,
        "input_bytes": file_info["input_bytes"],
        "output_bytes": len(rgb565),
        "sha256": digest,
        "processed_at": _utc_now_iso(),
    }
    return rgb565, metadata


@app.post("/api/upload")
async def upload_image(request: Request) -> JSONResponse:
    logger.info("upload.started", extra={"event": "upload_started"})
    try:
        content_type = request.headers.get("content-type", "")
        body = await _read_limited_body(request)
        image_bytes, file_info = _extract_image_part(content_type, body)
        rgb565, metadata = await asyncio.to_thread(_process_image_upload, image_bytes, file_info)
        state.queue_image(rgb565, metadata)
        logger.info(
            "upload.completed",
            extra={
                "event": "upload_completed",
                "input_bytes": metadata["input_bytes"],
                "output_bytes": metadata["output_bytes"],
            },
        )
        return JSONResponse(
            content={
                "ok": True,
                "metadata": metadata,
                "byte_counts": {
                    "input": metadata["input_bytes"],
                    "output": metadata["output_bytes"],
                    "lines": metadata["line_count"],
                    "bytes_per_line": metadata["bytes_per_line"],
                },
            }
        )
    except UploadValidationError as exc:
        logger.warning(
            "upload.rejected",
            extra={"event": "upload_rejected", "code": exc.code, "reason": str(exc)},
        )
        return _json_error(exc.status_code, exc.code, str(exc))
    except Exception as exc:
        logger.exception("upload.failed", extra={"event": "upload_failed"})
        return _json_error(
            500,
            "image_processing_failed",
            "Image upload could not be processed.",
            details={"exception": exc.__class__.__name__},
        )


@app.post("/api/device/{action}")
async def device_action(action: str) -> JSONResponse:
    normalized_action = action.lower()
    logger.info(
        "device.action_requested",
        extra={"event": "device_action_requested", "action": normalized_action},
    )

    if normalized_action not in ALLOWED_DEVICE_ACTIONS:
        return _json_error(
            400,
            "invalid_device_action",
            "Device action must be one of: next, previous, replay.",
            details={"allowed_actions": sorted(ALLOWED_DEVICE_ACTIONS)},
        )

    if not state.is_connected():
        logger.info(
            "device.action_not_connected",
            extra={"event": "device_action_not_connected", "action": normalized_action},
        )
        return _json_error(
            409,
            "not_connected",
            "No smART sketcher device is connected yet.",
            details={"action": normalized_action},
        )

    return _json_error(
        501,
        "not_implemented",
        "Device command bridge is reserved for a later implementation step.",
        details={"action": normalized_action},
    )


def run() -> None:
    """Run Uvicorn with the standard asyncio loop, never uvloop."""

    import uvicorn

    host = os.getenv("SMART_SKETCHER_HOST", "127.0.0.1")
    port = int(os.getenv("SMART_SKETCHER_PORT", "8000"))
    url = f"http://{host}:{port}"
    open_browser = os.getenv("SMART_SKETCHER_OPEN_BROWSER", "1").strip().lower()
    logger.info(
        "server.starting",
        extra={
            "event": "server_starting",
            "host": host,
            "port": port,
            "loop": "asyncio",
            "url": url,
        },
    )
    print(f"Smart Sketcher GUI running at {url}")
    if open_browser not in {"0", "false", "no", "off"}:
        threading.Timer(1.0, webbrowser.open, args=(url,)).start()
    uvicorn.run("app.main:app", host=host, port=port, loop="asyncio")


def main() -> None:
    """Console-script entry point used by ``uv run smart-sketcher-gui``."""

    run()


if __name__ == "__main__":
    main()
