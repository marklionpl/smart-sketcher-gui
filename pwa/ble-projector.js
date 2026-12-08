/**
 * Direct Web Bluetooth client for smART sketcher Projector 2.0.
 *
 * Implements the exact GATT characteristic and 160x128 RGB565 line-transfer
 * protocol from app/main.py directly in the browser.
 */

import { NATIVE_HEIGHT, RGB565_LINE_BYTES, RGB565_OUTPUT_BYTES } from "./image-processor.js";

export const PROJECTOR_CHARACTERISTIC_UUID = "0000ffe3-0000-1000-8000-00805f9b34fb";
export const CANDIDATE_SERVICES = [0xffe0, 0xffe1, 0xffe2, 0xffe3, 0xffe4, 0xffe5, 0xfff0, 0xff00];
export const SEND_IMAGE_COMMAND = new Uint8Array([0x01, 0x00, 0x00, 0x00, 0x50, 0x00, 0x01, 0x00]);
export const DEVICE_COMMANDS = {
  next: new Uint8Array([0x05, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00]),
  previous: new Uint8Array([0x06, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00]),
  replay: new Uint8Array([0x07, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00]),
};
export const LINE_DELAY_MS = 50;
export const WRITE_TIMEOUT_MS = 10000;

export function isWebBluetoothSupported() {
  return Boolean(typeof navigator !== "undefined" && navigator.bluetooth);
}

function createAbortError() {
  return new DOMException("Transfer cancelled.", "AbortError");
}

function sleepAbortable(ms, signal) {
  if (signal && signal.aborted) {
    return Promise.reject(createAbortError());
  }
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      if (signal) signal.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    function onAbort() {
      clearTimeout(timer);
      reject(createAbortError());
    }
    if (signal) {
      signal.addEventListener("abort", onAbort, { once: true });
    }
  });
}

function withTimeout(promise, timeoutMs, message) {
  let timer = null;
  const timeoutPromise = new Promise((_, reject) => {
    timer = setTimeout(() => reject(new Error(message)), timeoutMs);
  });
  return Promise.race([promise, timeoutPromise]).finally(() => {
    if (timer !== null) clearTimeout(timer);
  });
}

export class BleProjector {
  constructor({ onDisconnect } = {}) {
    this.device = null;
    this.server = null;
    this.characteristic = null;
    this.useWriteWithoutResponse = false;
    this.busy = false;
    this.onDisconnect = typeof onDisconnect === "function" ? onDisconnect : () => {};
    this._handleGattDisconnect = this._handleGattDisconnect.bind(this);
    this._handleNotification = () => {};
  }

  get connected() {
    return Boolean(this.device && this.device.gatt && this.device.gatt.connected && this.characteristic);
  }

  get deviceName() {
    return (this.device && this.device.name) || "smART sketcher";
  }

  _clearConnectionState() {
    if (this.device) {
      this.device.removeEventListener("gattserverdisconnected", this._handleGattDisconnect);
    }
    if (this.characteristic) {
      this.characteristic.removeEventListener("characteristicvaluechanged", this._handleNotification);
    }
    this.device = null;
    this.server = null;
    this.characteristic = null;
    this.useWriteWithoutResponse = false;
  }

  _handleGattDisconnect() {
    const wasConnected = Boolean(this.device);
    this._clearConnectionState();
    if (wasConnected) {
      this.onDisconnect();
    }
  }

  async connect({ acceptAll = false } = {}) {
    if (!isWebBluetoothSupported()) {
      throw new Error("Web Bluetooth is not supported in this browser.");
    }
    if (this.busy) {
      throw new Error("A projector operation is already in progress.");
    }

    const requestOptions = acceptAll
      ? { acceptAllDevices: true, optionalServices: CANDIDATE_SERVICES }
      : { filters: [{ namePrefix: "smART" }], optionalServices: CANDIDATE_SERVICES };

    const device = await navigator.bluetooth.requestDevice(requestOptions);

    this.busy = true;
    try {
      if (this.device && this.device !== device) {
        await this._disconnectSilently();
      }

      device.removeEventListener("gattserverdisconnected", this._handleGattDisconnect);
      device.addEventListener("gattserverdisconnected", this._handleGattDisconnect);

      const server = await device.gatt.connect();
      const characteristic = await this._findProjectorCharacteristic(server);
      if (!characteristic) {
        try {
          server.disconnect();
        } catch {
          // Ignore cleanup errors.
        }
        throw new Error("This Bluetooth device is not a compatible smART sketcher projector.");
      }

      const props = characteristic.properties;
      if (!props.writeWithoutResponse && !props.write) {
        try {
          server.disconnect();
        } catch {
          // Ignore cleanup errors.
        }
        throw new Error("The projector characteristic does not support image writes.");
      }

      this.device = device;
      this.server = server;
      this.characteristic = characteristic;
      this.useWriteWithoutResponse = Boolean(props.writeWithoutResponse);

      if (props.notify || props.indicate) {
        try {
          characteristic.addEventListener("characteristicvaluechanged", this._handleNotification);
          await characteristic.startNotifications();
        } catch {
          // Soft fallback: some devices still accept writes even if notify subscription fails.
        }
      }

      return { name: this.deviceName };
    } catch (error) {
      this._clearConnectionState();
      throw error;
    } finally {
      this.busy = false;
    }
  }

  async _findProjectorCharacteristic(server) {
    const services = await server.getPrimaryServices();
    for (const service of services) {
      try {
        const characteristic = await service.getCharacteristic(PROJECTOR_CHARACTERISTIC_UUID);
        if (characteristic) return characteristic;
      } catch {
        // Characteristic not on this service; continue searching.
      }
    }
    return null;
  }

  async _disconnectSilently() {
    const device = this.device;
    const characteristic = this.characteristic;
    this._clearConnectionState();
    if (characteristic) {
      try {
        await characteristic.stopNotifications();
      } catch {
        // Ignore stopNotifications errors on disconnect.
      }
    }
    if (device && device.gatt && device.gatt.connected) {
      try {
        device.gatt.disconnect();
      } catch {
        // Ignore disconnect errors.
      }
    }
  }

  async disconnect() {
    if (this.busy) {
      throw new Error("Cancel the current transfer before disconnecting.");
    }
    await this._disconnectSilently();
  }

  async _writeBytes(bytes) {
    const characteristic = this.characteristic;
    if (!this.connected || !characteristic) {
      throw new Error("Projector is not connected.");
    }

    const writeOnce = async (withoutResponse) => {
      if (withoutResponse && typeof characteristic.writeValueWithoutResponse === "function") {
        return withTimeout(
          characteristic.writeValueWithoutResponse(bytes),
          WRITE_TIMEOUT_MS,
          "Projector did not respond in time.",
        );
      }
      if (typeof characteristic.writeValueWithResponse === "function") {
        return withTimeout(
          characteristic.writeValueWithResponse(bytes),
          WRITE_TIMEOUT_MS,
          "Projector did not respond in time.",
        );
      }
      return withTimeout(
        characteristic.writeValue(bytes),
        WRITE_TIMEOUT_MS,
        "Projector did not respond in time.",
      );
    };

    if (this.useWriteWithoutResponse && typeof characteristic.writeValueWithoutResponse === "function") {
      try {
        await writeOnce(true);
        return;
      } catch (error) {
        // Some Android devices with small ATT MTU reject 320-byte write-without-response;
        // fall back to write-with-response (BLE Long Write) if supported.
        if (characteristic.properties && characteristic.properties.write) {
          this.useWriteWithoutResponse = false;
          await writeOnce(false);
          return;
        }
        throw error;
      }
    }

    await writeOnce(false);
  }

  async sendImage(payload, { signal, onProgress } = {}) {
    if (!this.connected) {
      throw new Error("Connect the projector first.");
    }
    if (this.busy) {
      throw new Error("Another projector operation is already running.");
    }
    if (!(payload instanceof Uint8Array) || payload.length !== RGB565_OUTPUT_BYTES) {
      throw new Error("Prepared picture payload is invalid.");
    }

    this.busy = true;
    try {
      if (signal && signal.aborted) {
        throw createAbortError();
      }
      await this._writeBytes(SEND_IMAGE_COMMAND);

      for (let line = 0; line < NATIVE_HEIGHT; line += 1) {
        if (signal && signal.aborted) {
          throw createAbortError();
        }
        const start = line * RGB565_LINE_BYTES;
        const end = start + RGB565_LINE_BYTES;
        await this._writeBytes(payload.subarray(start, end));
        if (typeof onProgress === "function") {
          onProgress(line + 1, NATIVE_HEIGHT);
        }
        await sleepAbortable(LINE_DELAY_MS, signal);
      }
    } finally {
      this.busy = false;
    }
  }

  async sendCommand(action) {
    const commandBytes = DEVICE_COMMANDS[action];
    if (!commandBytes) {
      throw new Error(`Unsupported projector action: ${action}`);
    }
    if (!this.connected) {
      throw new Error("Connect the projector first.");
    }
    if (this.busy) {
      throw new Error("Wait for the current transfer to finish.");
    }

    this.busy = true;
    try {
      await this._writeBytes(commandBytes);
    } finally {
      this.busy = false;
    }
  }
}
