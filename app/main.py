"""FastAPI backend for the local smART sketcher GUI.

The upstream ``smart_sketcher_tools`` CLI is intentionally treated as an
external dependency. This module only registers import paths and exposes a
safe service boundary for future BLE/upload integration.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import ipaddress
import importlib.util
import logging
import os
import socket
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
    from bleak import BleakClient, BleakScanner
    from bleak.exc import BleakError
except ImportError:  # pragma: no cover - depends on local environment.
    BleakError = Exception  # type: ignore[assignment]
    BleakClient = None  # type: ignore[assignment]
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

PROJECTOR_CHARACTERISTIC_UUID = "0000ffe3-0000-1000-8000-00805f9b34fb"
DEFAULT_PROJECTOR_NAME = "smART_sketcher2.0"
SEND_IMAGE_COMMAND_BYTES = bytes([0x01, 0x00, 0x00, 0x00, 0x50, 0x00, 0x01, 0x00])
PROJECTOR_LINE_DELAY_SECONDS = 0.05
PROJECTOR_WRITE_TIMEOUT_SECONDS = 10.0
DEVICE_COMMAND_IDS = {"next": 0x05, "previous": 0x06, "replay": 0x07}
DEVICE_COMMAND_BYTES = {
    action: command_id.to_bytes(4, "little") + b"\x00\x00\x00\x00"
    for action, command_id in DEVICE_COMMAND_IDS.items()
}

MAX_IMAGE_UPLOAD_BYTES = 8 * 1024 * 1024
MAX_MULTIPART_BYTES = MAX_IMAGE_UPLOAD_BYTES + (64 * 1024)
MAX_SOURCE_PIXELS = 40_000_000

ALLOWED_DEVICE_ACTIONS = set(DEVICE_COMMAND_BYTES)
ALL_INTERFACES_HOSTS = {"0.0.0.0", "::"}
DEFAULT_HOST = "0.0.0.0"
LOCAL_ONLY_HOST = "127.0.0.1"
DISABLED_BROWSER_VALUES = {"0", "false", "no", "off"}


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
        self._active_name: str | None = None
        self._queued_image: QueuedImage | None = None
        self._device_operation: str | None = None
        self._transfer: dict[str, Any] = self._empty_transfer()

    def _empty_transfer(self) -> dict[str, Any]:
        return {
            "id": None,
            "state": "idle",
            "current_line": 0,
            "total_lines": NATIVE_HEIGHT,
            "percent": 0.0,
            "started_at": None,
            "completed_at": None,
            "elapsed_seconds": 0.0,
            "message": "No transfer has been started.",
            "cancellation_requested": False,
            "error": None,
            "image": None,
        }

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
            if self._transfer.get("state") != "transferring":
                self._transfer = self._empty_transfer()

    def queued_image(self) -> QueuedImage | None:
        with self._lock:
            if self._queued_image is None:
                return None
            return QueuedImage(
                payload=self._queued_image.payload,
                metadata=dict(self._queued_image.metadata),
            )

    def is_connected(self) -> bool:
        with self._lock:
            return self._connection_state == "connected" and self._active_address is not None

    def set_connecting(self, address: str, name: str | None) -> None:
        with self._lock:
            self._connection_state = "connecting"
            self._active_address = address
            self._active_name = name

    def set_connected(self, address: str, name: str | None) -> None:
        with self._lock:
            self._connection_state = "connected"
            self._active_address = address
            self._active_name = name

    def set_disconnected(self) -> None:
        with self._lock:
            self._connection_state = "disconnected"
            self._active_address = None
            self._active_name = None

    def begin_device_operation(self, operation: str) -> bool:
        with self._lock:
            if self._device_operation is not None:
                return False
            self._device_operation = operation
            return True

    def end_device_operation(self, operation: str | None = None) -> None:
        with self._lock:
            if operation is None or self._device_operation == operation:
                self._device_operation = None

    def begin_transfer(self, transfer_id: str, image_metadata: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._transfer = {
                "id": transfer_id,
                "state": "transferring",
                "current_line": 0,
                "total_lines": NATIVE_HEIGHT,
                "percent": 0.0,
                "started_at": _utc_now_iso(),
                "completed_at": None,
                "elapsed_seconds": 0.0,
                "message": "Transfer started.",
                "cancellation_requested": False,
                "error": None,
                "image": dict(image_metadata),
            }
            return dict(self._transfer)

    def update_transfer(self, current_line: int, message: str) -> dict[str, Any]:
        with self._lock:
            current_line = max(0, min(current_line, NATIVE_HEIGHT))
            self._transfer["current_line"] = current_line
            self._transfer["percent"] = round((current_line / NATIVE_HEIGHT) * 100.0, 2)
            self._transfer["elapsed_seconds"] = self._transfer_elapsed_seconds_locked()
            self._transfer["message"] = message
            return dict(self._transfer)

    def finish_transfer(
        self,
        transfer_state: str,
        message: str,
        *,
        error: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            completed_at = _utc_now_iso()
            self._transfer["state"] = transfer_state
            self._transfer["completed_at"] = completed_at
            self._transfer["elapsed_seconds"] = self._transfer_elapsed_seconds_locked()
            self._transfer["message"] = message
            self._transfer["error"] = error
            if transfer_state == "completed":
                self._transfer["current_line"] = NATIVE_HEIGHT
                self._transfer["percent"] = 100.0
            return dict(self._transfer)

    def request_transfer_cancel(self) -> bool:
        with self._lock:
            if self._transfer.get("state") != "transferring":
                return False
            self._transfer["cancellation_requested"] = True
            self._transfer["message"] = "Transfer cancellation requested."
            return True

    def transfer_snapshot(self) -> dict[str, Any]:
        with self._lock:
            snapshot = dict(self._transfer)
            if snapshot["state"] == "transferring":
                snapshot["elapsed_seconds"] = self._transfer_elapsed_seconds_locked()
            return snapshot

    def _transfer_elapsed_seconds_locked(self) -> float:
        started_at = self._transfer.get("started_at")
        if not isinstance(started_at, str):
            return 0.0
        try:
            started = datetime.fromisoformat(started_at)
        except ValueError:
            return 0.0
        return round((datetime.now(timezone.utc) - started).total_seconds(), 3)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            queued_metadata = (
                dict(self._queued_image.metadata) if self._queued_image is not None else None
            )
            return {
                "scanning": self._scanning,
                "connection_state": self._connection_state,
                "active_address": self._active_address,
                "active_name": self._active_name,
                "queued_image": queued_metadata,
                "device_operation": self._device_operation,
                "transfer": self.transfer_snapshot(),
            }


state = ExecutionState()


class ProjectorError(RuntimeError):
    """Product-shaped error for BLE projector operations."""

    def __init__(
        self,
        code: str,
        message: str,
        status_code: int = 400,
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code
        self.details = details


class TransferCancelled(RuntimeError):
    """Raised internally when an active projector transfer is cancelled."""


class ProjectorRuntime:
    """Owns the optional Bleak client and projector protocol writes."""

    def __init__(self, execution_state: ExecutionState) -> None:
        self._state = execution_state
        self._client: Any | None = None
        self._device_name: str | None = None
        self._write_with_response = False
        self._transfer_task: asyncio.Task[None] | None = None
        self._transfer_cancel_event: asyncio.Event | None = None
        self._notifications: list[str] = []

    @property
    def available(self) -> bool:
        return BleakClient is not None

    def connection_payload(self) -> dict[str, Any]:
        snapshot = self._state.snapshot()
        return {
            "state": snapshot["connection_state"],
            "active_address": snapshot["active_address"],
            "name": snapshot["active_name"],
            "characteristic_uuid": PROJECTOR_CHARACTERISTIC_UUID,
            "expected_name": DEFAULT_PROJECTOR_NAME,
            "notification_count": len(self._notifications),
            "last_notification": self._notifications[-1] if self._notifications else None,
        }

    async def connect(self, address: str, name: str | None) -> dict[str, Any]:
        normalized_address = self._validate_address(address)
        normalized_name = self._validate_name(name)
        if BleakClient is None:
            raise ProjectorError(
                "bleak_unavailable",
                "The bleak Bluetooth package is unavailable. Install dependencies with uv.",
                503,
            )
        if not self._state.begin_device_operation("connect"):
            raise ProjectorError(
                "device_busy",
                "A device operation is already running. Wait for it to finish or cancel it.",
                409,
            )

        client: Any | None = None
        self._state.set_connecting(normalized_address, normalized_name)
        logger.info(
            "projector.connect_started",
            extra={"event": "projector_connect_started", "address": normalized_address},
        )
        try:
            if self._client is not None:
                await self._disconnect_client(log_failures=True)

            client = BleakClient(normalized_address)
            await client.connect()
            if not self._is_client_connected(client):
                raise ProjectorError(
                    "device_not_found",
                    "The selected projector could not be reached. Wake it, move closer, and retry.",
                    404,
                )
            await self._validate_projector_characteristic(client)
            await client.start_notify(PROJECTOR_CHARACTERISTIC_UUID, self._handle_notification)

            self._client = client
            self._device_name = normalized_name
            self._notifications.clear()
            self._state.set_connected(normalized_address, normalized_name)
            warnings_list = self._connection_warnings(normalized_name)
            logger.info(
                "projector.connect_completed",
                extra={
                    "event": "projector_connect_completed",
                    "address": normalized_address,
                    "device_name": normalized_name,
                },
            )
            return {
                "ok": True,
                "connection": self.connection_payload(),
                "warnings": warnings_list,
            }
        except ProjectorError:
            if client is not None:
                await self._cleanup_failed_client(client)
            self._state.set_disconnected()
            raise
        except BleakError as exc:
            if client is not None:
                await self._cleanup_failed_client(client)
            self._state.set_disconnected()
            logger.exception("projector.connect_bleak_failed", extra={"event": "projector_connect_bleak_failed"})
            raise ProjectorError(
                "bluetooth_adapter_error",
                "Bluetooth could not connect to the projector. Check Bluetooth, wake the device, and retry.",
                503,
                details={"exception": exc.__class__.__name__},
            ) from exc
        except (OSError, RuntimeError) as exc:
            if client is not None:
                await self._cleanup_failed_client(client)
            self._state.set_disconnected()
            logger.exception("projector.connect_failed", extra={"event": "projector_connect_failed"})
            raise ProjectorError(
                "connect_failed",
                "The projector connection failed. Check that the projector is on and nearby.",
                503,
                details={"exception": exc.__class__.__name__},
            ) from exc
        finally:
            self._state.end_device_operation("connect")

    async def disconnect(self) -> dict[str, Any]:
        if self._state.transfer_snapshot().get("state") == "transferring":
            raise ProjectorError(
                "transfer_in_progress",
                "A transfer is in progress. Cancel it before disconnecting.",
                409,
            )
        if not self._state.begin_device_operation("disconnect"):
            raise ProjectorError(
                "device_busy",
                "A device operation is already running. Wait for it to finish or cancel it.",
                409,
            )
        try:
            try:
                await self._disconnect_client(log_failures=False)
            finally:
                self._state.set_disconnected()
            logger.info("projector.disconnected", extra={"event": "projector_disconnected"})
            return {"ok": True, "connection": self.connection_payload()}
        finally:
            self._state.end_device_operation("disconnect")

    async def send_command(self, action: str) -> dict[str, Any]:
        command_bytes = DEVICE_COMMAND_BYTES[action]
        if not self._state.begin_device_operation("command"):
            raise ProjectorError(
                "device_busy",
                "A transfer or another device operation is already running.",
                409,
                details={"action": action},
            )
        try:
            client = self._connected_client()
            logger.info(
                "projector.command_started",
                extra={"event": "projector_command_started", "action": action},
            )
            try:
                await self._write_projector_bytes(
                    client,
                    command_bytes,
                    timeout_code="command_write_failed",
                    timeout_message="The command timed out while writing to the connected projector.",
                )
            except ProjectorError:
                logger.warning(
                    "projector.command_rejected",
                    extra={"event": "projector_command_rejected", "action": action},
                )
                raise
            except (BleakError, OSError, RuntimeError) as exc:
                logger.exception(
                    "projector.command_failed",
                    extra={"event": "projector_command_failed", "action": action},
                )
                raise ProjectorError(
                    "command_write_failed",
                    "The command could not be written to the connected projector.",
                    502,
                    details={"action": action, "exception": exc.__class__.__name__},
                ) from exc
            logger.info(
                "projector.command_completed",
                extra={"event": "projector_command_completed", "action": action},
            )
            return {
                "ok": True,
                "action": action,
                "bytes_written": len(command_bytes),
                "connection": self.connection_payload(),
            }
        finally:
            self._state.end_device_operation("command")

    def start_transfer(self, queued_image: QueuedImage) -> dict[str, Any]:
        self._validate_queued_payload(queued_image)
        self._connected_client()
        if not self._state.begin_device_operation("transfer"):
            raise ProjectorError(
                "device_busy",
                "A transfer or another device operation is already running.",
                409,
            )

        transfer_id = str(uuid.uuid4())
        transfer = self._state.begin_transfer(transfer_id, queued_image.metadata)
        self._transfer_cancel_event = asyncio.Event()
        self._transfer_task = asyncio.create_task(
            self._run_transfer(transfer_id, queued_image.payload),
            name=f"projector-transfer-{transfer_id}",
        )
        logger.info(
            "projector.transfer_scheduled",
            extra={"event": "projector_transfer_scheduled", "transfer_id": transfer_id},
        )
        return transfer

    def transfer_snapshot(self) -> dict[str, Any]:
        return self._state.transfer_snapshot()

    def cancel_transfer(self) -> dict[str, Any]:
        requested = self._state.request_transfer_cancel()
        if requested and self._transfer_cancel_event is not None:
            self._transfer_cancel_event.set()
        return {
            "ok": True,
            "cancellation_requested": requested,
            "transfer": self.transfer_snapshot(),
        }

    async def _run_transfer(self, transfer_id: str, payload: bytes) -> None:
        client: Any | None = None
        try:
            client = self._connected_client()
            await self._write_projector_bytes(client, SEND_IMAGE_COMMAND_BYTES)
            self._state.update_transfer(0, "Projector upload command sent.")
            for line_index in range(NATIVE_HEIGHT):
                self._raise_if_cancelled()
                start = line_index * RGB565_LINE_BYTES
                end = start + RGB565_LINE_BYTES
                await self._write_projector_bytes(client, payload[start:end])
                current_line = line_index + 1
                self._state.update_transfer(
                    current_line,
                    f"Transferred line {current_line} of {NATIVE_HEIGHT}.",
                )
                await self._paced_delay()
            self._state.finish_transfer("completed", "Image transfer completed.")
            logger.info(
                "projector.transfer_completed",
                extra={"event": "projector_transfer_completed", "transfer_id": transfer_id},
            )
        except TransferCancelled:
            self._state.finish_transfer(
                "cancelled",
                "Transfer cancelled. Retry will restart from the first line.",
                error={"code": "transfer_cancelled"},
            )
            logger.info(
                "projector.transfer_cancelled",
                extra={"event": "projector_transfer_cancelled", "transfer_id": transfer_id},
            )
        except ProjectorError as exc:
            self._state.finish_transfer(
                "failed",
                str(exc),
                error={"code": exc.code, "details": exc.details},
            )
            logger.warning(
                "projector.transfer_rejected",
                extra={"event": "projector_transfer_rejected", "code": exc.code},
            )
        except (BleakError, OSError, RuntimeError) as exc:
            self._state.finish_transfer(
                "failed",
                "Image transfer failed while writing to the projector.",
                error={"code": "transfer_failed", "exception": exc.__class__.__name__},
            )
            logger.exception("projector.transfer_failed", extra={"event": "projector_transfer_failed"})
        except Exception as exc:  # pragma: no cover - protects background task visibility.
            self._state.finish_transfer(
                "failed",
                "Image transfer failed unexpectedly.",
                error={"code": "transfer_failed", "exception": exc.__class__.__name__},
            )
            logger.exception("projector.transfer_unexpected", extra={"event": "projector_transfer_unexpected"})
        finally:
            self._transfer_cancel_event = None
            self._transfer_task = None
            self._state.end_device_operation("transfer")

    async def _paced_delay(self) -> None:
        cancel_event = self._transfer_cancel_event
        if cancel_event is None:
            await asyncio.sleep(PROJECTOR_LINE_DELAY_SECONDS)
            return
        try:
            await asyncio.wait_for(cancel_event.wait(), timeout=PROJECTOR_LINE_DELAY_SECONDS)
        except asyncio.TimeoutError:
            return
        self._raise_if_cancelled()

    def _raise_if_cancelled(self) -> None:
        cancel_event = self._transfer_cancel_event
        if cancel_event is not None and cancel_event.is_set():
            raise TransferCancelled()

    def _connected_client(self) -> Any:
        if self._client is None or not self._state.is_connected() or not self._is_client_connected(self._client):
            self._state.set_disconnected()
            raise ProjectorError(
                "not_connected",
                "No smART sketcher projector is connected yet.",
                409,
            )
        return self._client

    async def _write_projector_bytes(
        self,
        client: Any,
        payload: bytes,
        *,
        timeout_code: str = "transfer_timeout",
        timeout_message: str = "The projector did not respond in time while receiving image data.",
    ) -> None:
        try:
            await asyncio.wait_for(
                client.write_gatt_char(
                    PROJECTOR_CHARACTERISTIC_UUID,
                    payload,
                    response=self._write_with_response,
                ),
                timeout=PROJECTOR_WRITE_TIMEOUT_SECONDS,
            )
        except asyncio.TimeoutError as exc:
            raise ProjectorError(
                timeout_code,
                timeout_message,
                504,
                details={"timeout_seconds": PROJECTOR_WRITE_TIMEOUT_SECONDS},
            ) from exc

    async def _validate_projector_characteristic(self, client: Any) -> None:
        characteristic = await self._find_projector_characteristic(client)
        if characteristic is None:
            raise ProjectorError(
                "incompatible_device",
                "The selected BLE device does not expose the smART sketcher projector characteristic.",
                409,
                details={"characteristic_uuid": PROJECTOR_CHARACTERISTIC_UUID},
            )
        properties = {str(prop).lower() for prop in getattr(characteristic, "properties", [])}
        if "write" not in properties and "write-without-response" not in properties:
            raise ProjectorError(
                "incompatible_device",
                "The projector characteristic does not support command or image writes.",
                409,
                details={"characteristic_uuid": PROJECTOR_CHARACTERISTIC_UUID},
            )
        if "notify" not in properties and "indicate" not in properties:
            raise ProjectorError(
                "incompatible_device",
                "The projector characteristic does not support notifications.",
                409,
                details={"characteristic_uuid": PROJECTOR_CHARACTERISTIC_UUID},
            )
        self._write_with_response = "write-without-response" not in properties

    async def _find_projector_characteristic(self, client: Any) -> Any | None:
        services = getattr(client, "services", None)
        if services is None and hasattr(client, "get_services"):
            services = await client.get_services()

        characteristics = getattr(services, "characteristics", None)
        if isinstance(characteristics, dict):
            candidates = list(characteristics.values())
        elif characteristics is not None:
            try:
                candidates = list(characteristics)
            except TypeError:
                candidates = []
        else:
            candidates = []
            if services is not None:
                try:
                    for service in services:
                        candidates.extend(getattr(service, "characteristics", []))
                except TypeError:
                    candidates = []

        for characteristic in candidates:
            if str(getattr(characteristic, "uuid", "")).lower() == PROJECTOR_CHARACTERISTIC_UUID:
                return characteristic
        return None

    async def _disconnect_client(self, *, log_failures: bool) -> None:
        client = self._client
        self._client = None
        self._device_name = None
        self._notifications.clear()
        if client is None:
            return
        if self._is_client_connected(client):
            try:
                await client.stop_notify(PROJECTOR_CHARACTERISTIC_UUID)
            except (BleakError, OSError, RuntimeError) as exc:
                log_method = logger.warning if log_failures else logger.info
                log_method(
                    "projector.stop_notify_failed",
                    extra={
                        "event": "projector_stop_notify_failed",
                        "exception": exc.__class__.__name__,
                    },
                    exc_info=log_failures,
                )
            try:
                await client.disconnect()
            except (BleakError, OSError, RuntimeError) as exc:
                logger.exception("projector.disconnect_failed", extra={"event": "projector_disconnect_failed"})
                if not log_failures:
                    raise ProjectorError(
                        "disconnect_failed",
                        "The projector did not disconnect cleanly.",
                        503,
                        details={"exception": exc.__class__.__name__},
                    ) from exc

    async def _cleanup_failed_client(self, client: Any) -> None:
        try:
            if self._is_client_connected(client):
                await client.disconnect()
        except (BleakError, OSError, RuntimeError):
            logger.warning(
                "projector.cleanup_failed_client_failed",
                extra={"event": "projector_cleanup_failed_client_failed"},
                exc_info=True,
            )

    def _handle_notification(self, _sender: Any, data: bytearray | bytes) -> None:
        decoded = bytes(data[:16]).hex()
        self._notifications.append(decoded)
        if len(self._notifications) > 20:
            del self._notifications[:-20]

    def _validate_queued_payload(self, queued_image: QueuedImage) -> None:
        if len(queued_image.payload) != RGB565_OUTPUT_BYTES:
            raise ProjectorError(
                "invalid_queued_payload",
                "The queued image payload is not a complete 160 x 128 RGB565 image.",
                409,
                details={"expected_bytes": RGB565_OUTPUT_BYTES, "actual_bytes": len(queued_image.payload)},
            )
        if queued_image.metadata.get("line_count") != NATIVE_HEIGHT:
            raise ProjectorError(
                "invalid_queued_payload",
                "The queued image metadata has an invalid line count.",
                409,
                details={
                    "expected_lines": NATIVE_HEIGHT,
                    "actual_lines": queued_image.metadata.get("line_count"),
                },
            )
        if queued_image.metadata.get("bytes_per_line") != RGB565_LINE_BYTES:
            raise ProjectorError(
                "invalid_queued_payload",
                "The queued image metadata has an invalid line size.",
                409,
                details={
                    "expected_bytes_per_line": RGB565_LINE_BYTES,
                    "actual_bytes_per_line": queued_image.metadata.get("bytes_per_line"),
                },
            )

    def _validate_address(self, address: str) -> str:
        if not isinstance(address, str):
            raise ProjectorError("invalid_address", "Projector address must be a string.", 400)
        normalized = address.strip()
        if not normalized or len(normalized) > 256 or any(ord(char) < 32 for char in normalized):
            raise ProjectorError("invalid_address", "Projector address is invalid or empty.", 400)
        return normalized

    def _validate_name(self, name: str | None) -> str | None:
        if name is None:
            return None
        if not isinstance(name, str):
            raise ProjectorError("invalid_device_name", "Projector name must be a string.", 400)
        normalized = name.strip()
        if len(normalized) > 128:
            raise ProjectorError("invalid_device_name", "Projector name is too long.", 400)
        return normalized or None

    def _connection_warnings(self, name: str | None) -> list[str]:
        if name is None or name == DEFAULT_PROJECTOR_NAME:
            return []
        return [f"Device name does not exactly match {DEFAULT_PROJECTOR_NAME}."]

    def _is_client_connected(self, client: Any) -> bool:
        is_connected = getattr(client, "is_connected", False)
        return bool(is_connected() if callable(is_connected) else is_connected)


projector = ProjectorRuntime(state)

templates = Jinja2Templates(directory=str(TEMPLATE_DIR))
app = FastAPI(title="smART sketcher GUI", version="1.0.0")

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
        "device_operation": snapshot["device_operation"],
        "ble": {
            "available": projector.available,
            "projector_characteristic_uuid": PROJECTOR_CHARACTERISTIC_UUID,
            "default_projector_name": DEFAULT_PROJECTOR_NAME,
        },
        "connection": {
            "state": snapshot["connection_state"],
            "active_address": snapshot["active_address"],
            "name": snapshot["active_name"],
            "characteristic_uuid": PROJECTOR_CHARACTERISTIC_UUID,
        },
        "transfer": snapshot["transfer"],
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
    return templates.TemplateResponse(request, "index.html", {"health": _health_payload()})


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
    name = getattr(device, "name", None) or "Unknown device"
    return {
        "name": name,
        "address": getattr(device, "address", None),
        "rssi": rssi,
        "is_projector_candidate": name == DEFAULT_PROJECTOR_NAME,
        "expected_projector_name": DEFAULT_PROJECTOR_NAME,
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
    if not state.begin_device_operation("scan"):
        state.end_scan()
        logger.info("scan.device_busy", extra={"event": "scan_device_busy"})
        return _json_error(
            409,
            "device_busy",
            "A device operation is already running. Wait for it to finish or cancel it.",
        )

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
        state.end_device_operation("scan")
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


def _projector_error_response(exc: ProjectorError) -> JSONResponse:
    return _json_error(exc.status_code, exc.code, str(exc), details=exc.details)


async def _read_json_object(request: Request) -> dict[str, Any]:
    try:
        payload = await request.json()
    except ValueError as exc:
        raise ProjectorError("invalid_json", "Request JSON is invalid.", 400) from exc
    if not isinstance(payload, dict):
        raise ProjectorError("invalid_json", "Request body must be a JSON object.", 400)
    return payload


@app.post("/api/projector/connect")
async def projector_connect(request: Request) -> JSONResponse:
    try:
        payload = await _read_json_object(request)
        address = payload.get("address")
        if not isinstance(address, str):
            raise ProjectorError("invalid_address", "Projector address must be provided as a string.", 400)
        name = payload.get("name")
        if name is not None and not isinstance(name, str):
            raise ProjectorError("invalid_device_name", "Projector name must be a string.", 400)
        result = await projector.connect(address, name)
        return JSONResponse(content=result)
    except ProjectorError as exc:
        logger.warning(
            "projector.connect_rejected",
            extra={"event": "projector_connect_rejected", "code": exc.code},
        )
        return _projector_error_response(exc)


@app.post("/api/projector/disconnect")
async def projector_disconnect() -> JSONResponse:
    try:
        result = await projector.disconnect()
        return JSONResponse(content=result)
    except ProjectorError as exc:
        logger.warning(
            "projector.disconnect_rejected",
            extra={"event": "projector_disconnect_rejected", "code": exc.code},
        )
        return _projector_error_response(exc)


@app.post("/api/projector/transfer")
async def projector_transfer_start() -> JSONResponse:
    queued_image = state.queued_image()
    if queued_image is None:
        return _json_error(
            409,
            "no_queued_image",
            "Choose and upload artwork before transferring to the projector.",
        )
    try:
        transfer = projector.start_transfer(queued_image)
        return JSONResponse(
            content={
                "ok": True,
                "endpoint": "/api/projector/transfer",
                "transfer": transfer,
            },
            status_code=202,
        )
    except ProjectorError as exc:
        logger.warning(
            "projector.transfer_start_rejected",
            extra={"event": "projector_transfer_start_rejected", "code": exc.code},
        )
        return _projector_error_response(exc)


@app.get("/api/projector/transfer")
async def projector_transfer_status() -> dict[str, Any]:
    return {"ok": True, "transfer": projector.transfer_snapshot()}


@app.post("/api/projector/transfer/cancel")
async def projector_transfer_cancel() -> dict[str, Any]:
    return projector.cancel_transfer()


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

    try:
        result = await projector.send_command(normalized_action)
        return JSONResponse(content=result)
    except ProjectorError as exc:
        logger.warning(
            "device.action_rejected",
            extra={
                "event": "device_action_rejected",
                "action": normalized_action,
                "code": exc.code,
            },
        )
        return _projector_error_response(exc)


def _binds_to_all_interfaces(host: str) -> bool:
    return host.strip().lower() in ALL_INTERFACES_HOSTS


def _format_url(host: str, port: int) -> str:
    url_host = host
    if ":" in url_host and not url_host.startswith("["):
        url_host = f"[{url_host}]"
    return f"http://{url_host}:{port}"


def _browser_url(host: str, port: int) -> str:
    if host == "0.0.0.0":
        return _format_url("127.0.0.1", port)
    if host == "::":
        return _format_url("::1", port)
    return _format_url(host, port)


def _is_network_ipv4_address(address: str) -> bool:
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        logger.info(
            "network.local_address_ignored",
            extra={"event": "local_address_ignored", "address": address},
        )
        return False
    return (
        parsed.version == 4
        and not parsed.is_loopback
        and not parsed.is_link_local
        and not parsed.is_multicast
        and not parsed.is_unspecified
    )


def _discover_lan_addresses() -> list[str]:
    addresses: set[str] = set()
    hostnames = {socket.gethostname(), socket.getfqdn()}
    for hostname in sorted(hostnames):
        if not hostname:
            continue
        try:
            infos = socket.getaddrinfo(hostname, None, socket.AF_INET, socket.SOCK_STREAM)
        except OSError as exc:
            logger.info(
                "network.local_address_lookup_failed",
                extra={
                    "event": "local_address_lookup_failed",
                    "hostname": hostname,
                    "error": str(exc),
                },
            )
            continue
        for info in infos:
            sockaddr = info[4]
            if not sockaddr:
                continue
            address = sockaddr[0]
            if _is_network_ipv4_address(address):
                addresses.add(address)
    return sorted(addresses, key=lambda address: int(ipaddress.ip_address(address)))


def _lan_urls(host: str, port: int) -> list[str]:
    if not _binds_to_all_interfaces(host):
        return []
    return [_format_url(address, port) for address in _discover_lan_addresses()]


def _port_arg(value: str) -> int:
    try:
        port = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be an integer") from exc
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("must be between 1 and 65535")
    return port


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the smART sketcher GUI server.")
    host_group = parser.add_mutually_exclusive_group()
    host_group.add_argument("--host", help="Bind to this host instead of SMART_SKETCHER_HOST.")
    host_group.add_argument(
        "--local-only",
        action="store_true",
        help="Bind to 127.0.0.1 so only this PC can open the dashboard.",
    )
    host_group.add_argument(
        "--lan",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    parser.add_argument("--port", type=_port_arg, help="Bind to this port instead of SMART_SKETCHER_PORT.")
    parser.add_argument("--no-browser", action="store_true", help="Do not open the dashboard browser tab.")
    parser.add_argument(
        "--reload",
        action="store_true",
        default=None,
        help="Restart the Uvicorn server automatically when files under app\\ change.",
    )
    return parser.parse_args(argv)


def run(
    *,
    host: str | None = None,
    port: int | None = None,
    open_browser: bool | None = None,
    reload: bool | None = None,
) -> None:
    """Run Uvicorn with the standard asyncio loop, never uvloop."""

    import uvicorn

    resolved_host = (host or os.getenv("SMART_SKETCHER_HOST", DEFAULT_HOST)).strip()
    if not resolved_host:
        resolved_host = DEFAULT_HOST
    resolved_port = port if port is not None else int(os.getenv("SMART_SKETCHER_PORT", "8000"))
    url = _browser_url(resolved_host, resolved_port)
    network_urls = _lan_urls(resolved_host, resolved_port)
    if open_browser is None:
        open_browser_setting = os.getenv("SMART_SKETCHER_OPEN_BROWSER", "1").strip().lower()
        should_open_browser = open_browser_setting not in DISABLED_BROWSER_VALUES
    else:
        should_open_browser = open_browser
    if reload is None:
        reload_setting = os.getenv("SMART_SKETCHER_RELOAD", "").strip().lower()
        should_reload = bool(reload_setting) and reload_setting not in DISABLED_BROWSER_VALUES
    else:
        should_reload = reload
    logger.info(
        "server.starting",
        extra={
            "event": "server_starting",
            "host": resolved_host,
            "port": resolved_port,
            "loop": "asyncio",
            "reload": should_reload,
            "url": url,
            "network_urls": network_urls,
        },
    )
    print(f"Smart Sketcher GUI running at {url}")
    if should_reload:
        print(f"Auto-reload enabled for changes under {APP_DIR}")
    if _binds_to_all_interfaces(resolved_host):
        if network_urls:
            print("Phone/LAN URLs:")
            for network_url in network_urls:
                print(f"  {network_url}")
        else:
            print("Phone/LAN access is enabled, but no LAN IPv4 address was detected.")
    if should_open_browser:
        threading.Timer(1.0, webbrowser.open, args=(url,)).start()
    uvicorn.run(
        "app.main:app",
        host=resolved_host,
        port=resolved_port,
        loop="asyncio",
        reload=should_reload,
        reload_dirs=[str(APP_DIR)] if should_reload else None,
    )


def main() -> None:
    """Console-script entry point used by ``uv run smart-sketcher-gui``."""

    args = _parse_args()
    if args.local_only:
        host = LOCAL_ONLY_HOST
    elif args.lan:
        host = DEFAULT_HOST
    else:
        host = args.host
    run(host=host, port=args.port, open_browser=False if args.no_browser else None, reload=args.reload)


if __name__ == "__main__":
    main()
