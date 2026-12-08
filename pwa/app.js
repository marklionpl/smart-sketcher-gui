import { BleProjector, isWebBluetoothSupported } from "./ble-projector.js";
import { NATIVE_HEIGHT, NATIVE_WIDTH, prepareImageFromFile } from "./image-processor.js";

const $ = (id) => document.getElementById(id);

const connectionPill = $("connection-pill");
const unsupportedBanner = $("unsupported-banner");
const connectButton = $("connect-button");
const disconnectButton = $("disconnect-button");
const showAllBtButton = $("show-all-bt-button");
const connectStatus = $("connect-status");

const dropZone = $("drop-zone");
const fileInput = $("file-input");
const previewArea = $("preview-area");
const previewCanvas = $("preview-canvas");
const fileNameLabel = $("file-name");
const rotateButton = $("rotate-button");
const pictureStatus = $("picture-status");

const sendButton = $("send-button");
const cancelButton = $("cancel-button");
const progressWrap = $("progress-wrap");
const progressBar = $("progress-bar");
const progressPercent = $("progress-percent");
const sendStatus = $("send-status");

const actionButtons = [...document.querySelectorAll("[data-action]")];
const actionStatus = $("action-status");

let selectedFile = null;
let rotationTurns = 0;
let preparedPayload = null;
let transferAbortController = null;
let prepareToken = 0;
let connecting = false;
let transferring = false;
let commandBusy = false;

const projector = new BleProjector({
  onDisconnect: () => {
    if (transferAbortController) {
      transferAbortController.abort();
    }
    connecting = false;
    transferring = false;
    commandBusy = false;
    setStatus(connectStatus, "Projector disconnected. Tap Connect to reconnect.");
    if (preparedPayload) {
      setStatus(sendStatus, "Projector disconnected. Reconnect to send.");
    }
    syncUi();
  },
});

function setStatus(element, text, tone = "neutral") {
  element.textContent = text || "";
  element.className = "helper-text";
  if (tone === "good") element.classList.add("helper-text--good");
  if (tone === "bad") element.classList.add("helper-text--bad");
}

function updatePill() {
  if (connecting) {
    connectionPill.textContent = "Connecting…";
    connectionPill.className = "status-pill status-pill--busy";
  } else if (projector.connected) {
    connectionPill.textContent = "Connected";
    connectionPill.className = "status-pill status-pill--connected";
  } else {
    connectionPill.textContent = "Not connected";
    connectionPill.className = "status-pill status-pill--idle";
  }
}

function syncUi() {
  const supported = isWebBluetoothSupported();
  const connected = projector.connected;
  const busy = connecting || transferring || commandBusy;

  unsupportedBanner.classList.toggle("hidden", supported);
  updatePill();

  connectButton.disabled = !supported || busy;
  connectButton.textContent = connecting
    ? "Connecting…"
    : connected
      ? "Switch Projector"
      : "Connect Projector";
  disconnectButton.classList.toggle("hidden", !connected);
  disconnectButton.disabled = busy;
  showAllBtButton.disabled = !supported || busy;
  showAllBtButton.classList.toggle("hidden", connected);

  rotateButton.disabled = !selectedFile || transferring;

  sendButton.disabled = !connected || !preparedPayload || busy;
  cancelButton.classList.toggle("hidden", !transferring);
  cancelButton.disabled = !transferring;

  actionButtons.forEach((button) => {
    button.disabled = !connected || busy;
  });

  if (!connected && !commandBusy) {
    setStatus(actionStatus, "Connect the projector to use these buttons.");
  } else if (connected && !transferring && !commandBusy && actionStatus.textContent === "Connect the projector to use these buttons.") {
    setStatus(actionStatus, "Ready.");
  }
}

function renderPreview(previewRgba) {
  const ctx = previewCanvas.getContext("2d");
  if (!ctx) return;
  const imageData = new ImageData(previewRgba, NATIVE_WIDTH, NATIVE_HEIGHT);
  ctx.putImageData(imageData, 0, 0);
}

async function prepareCurrentImage() {
  if (!selectedFile) return;
  const token = ++prepareToken;
  preparedPayload = null;
  setStatus(pictureStatus, "Preparing picture…");
  syncUi();

  try {
    const result = await prepareImageFromFile(selectedFile, rotationTurns);
    if (token !== prepareToken) return;
    preparedPayload = result.payload;
    renderPreview(result.previewRgba);
    dropZone.classList.add("hidden");
    previewArea.classList.remove("hidden");
    fileNameLabel.textContent = selectedFile.name;
    setStatus(pictureStatus, "");
    if (!transferring) {
      progressWrap.classList.add("hidden");
      setStatus(
        sendStatus,
        projector.connected ? "Ready to send." : "Picture is ready. Connect your projector to send.",
      );
    }
  } catch (error) {
    if (token !== prepareToken) return;
    preparedPayload = null;
    setStatus(pictureStatus, error.message || "Could not prepare this picture.", "bad");
  } finally {
    if (token === prepareToken) {
      syncUi();
    }
  }
}

function handleFileChoice(file) {
  if (!file) return;
  if (file.type && !file.type.startsWith("image/")) {
    setStatus(pictureStatus, "Please choose an image file.", "bad");
    return;
  }
  selectedFile = file;
  rotationTurns = 0;
  prepareCurrentImage();
}

async function handleConnect({ acceptAll = false } = {}) {
  if (!isWebBluetoothSupported() || connecting || transferring) return;
  connecting = true;
  setStatus(connectStatus, "Choose your projector in the Bluetooth popup…");
  syncUi();

  try {
    const info = await projector.connect({ acceptAll });
    setStatus(connectStatus, `Connected to ${info.name}.`, "good");
    if (preparedPayload) {
      setStatus(sendStatus, "Ready to send.");
    }
  } catch (error) {
    if (error && error.name === "NotFoundError") {
      setStatus(connectStatus, "No projector selected. Turn it on nearby and try again.");
    } else if (error && error.name === "SecurityError") {
      setStatus(connectStatus, "Bluetooth permission was blocked by the browser.", "bad");
    } else {
      setStatus(connectStatus, (error && error.message) || "Could not connect to projector.", "bad");
    }
  } finally {
    connecting = false;
    syncUi();
  }
}

async function handleDisconnect() {
  if (!projector.connected || transferring) return;
  try {
    await projector.disconnect();
    setStatus(connectStatus, "Disconnected.");
  } catch (error) {
    setStatus(connectStatus, (error && error.message) || "Could not disconnect cleanly.", "bad");
  } finally {
    syncUi();
  }
}

async function handleSend() {
  if (!projector.connected || !preparedPayload || transferring) return;
  transferring = true;
  transferAbortController = new AbortController();
  progressWrap.classList.remove("hidden");
  progressBar.style.width = "0%";
  progressPercent.textContent = "0%";
  setStatus(sendStatus, "Sending picture to projector…");
  syncUi();

  try {
    await projector.sendImage(preparedPayload, {
      signal: transferAbortController.signal,
      onProgress: (line, total) => {
        const pct = Math.round((line / total) * 100);
        progressBar.style.width = `${pct}%`;
        progressPercent.textContent = `${pct}%`;
      },
    });
    progressBar.style.width = "100%";
    progressPercent.textContent = "100%";
    setStatus(sendStatus, "Done! Ready to trace.", "good");
  } catch (error) {
    if (error && error.name === "AbortError") {
      setStatus(sendStatus, "Send cancelled.");
    } else {
      setStatus(sendStatus, (error && error.message) || "Send failed. Stay close and try again.", "bad");
    }
  } finally {
    transferring = false;
    transferAbortController = null;
    syncUi();
  }
}

function handleCancel() {
  if (transferAbortController) {
    cancelButton.disabled = true;
    setStatus(sendStatus, "Cancelling…");
    transferAbortController.abort();
  }
}

async function handleDeviceAction(action) {
  if (!projector.connected || transferring || commandBusy) return;
  commandBusy = true;
  setStatus(actionStatus, "Sending command…");
  syncUi();

  try {
    await projector.sendCommand(action);
    const labels = { previous: "Previous", replay: "Replay", next: "Next" };
    setStatus(actionStatus, `${labels[action] || "Command"} sent.`, "good");
  } catch (error) {
    setStatus(actionStatus, (error && error.message) || "Command failed.", "bad");
  } finally {
    commandBusy = false;
    syncUi();
  }
}

connectButton.addEventListener("click", () => handleConnect({ acceptAll: false }));
showAllBtButton.addEventListener("click", () => handleConnect({ acceptAll: true }));
disconnectButton.addEventListener("click", handleDisconnect);

dropZone.addEventListener("click", (event) => {
  if (event.target !== fileInput && !event.target.closest("label")) {
    fileInput.click();
  }
});
dropZone.addEventListener("keydown", (event) => {
  if (event.key === "Enter" || event.key === " ") {
    event.preventDefault();
    fileInput.click();
  }
});
["dragenter", "dragover"].forEach((eventName) => {
  dropZone.addEventListener(eventName, (event) => {
    event.preventDefault();
    dropZone.classList.add("is-dragover");
  });
});
["dragleave", "drop"].forEach((eventName) => {
  dropZone.addEventListener(eventName, (event) => {
    event.preventDefault();
    dropZone.classList.remove("is-dragover");
  });
});
dropZone.addEventListener("drop", (event) => {
  const file = event.dataTransfer && event.dataTransfer.files && event.dataTransfer.files[0];
  handleFileChoice(file);
});

fileInput.addEventListener("change", (event) => {
  const file = event.target.files && event.target.files[0];
  handleFileChoice(file);
});

rotateButton.addEventListener("click", () => {
  if (!selectedFile || transferring) return;
  rotationTurns = (rotationTurns + 1) % 4;
  prepareCurrentImage();
});

sendButton.addEventListener("click", handleSend);
cancelButton.addEventListener("click", handleCancel);

actionButtons.forEach((button) => {
  button.addEventListener("click", () => handleDeviceAction(button.dataset.action));
});

if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => {
    navigator.serviceWorker.register("/sw.js").catch(() => {
      // Service worker registration is non-blocking.
    });
  });
}

syncUi();
