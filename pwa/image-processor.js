/**
 * Client-side image preparation for smART sketcher Projector 2.0.
 *
 * Ports the exact 160x128 contain composition and Floyd-Steinberg RGB565
 * dithering pipeline from app/main.py so the browser prepares identical
 * 40,960-byte payloads locally without any backend.
 */

export const NATIVE_WIDTH = 160;
export const NATIVE_HEIGHT = 128;
export const RGB565_BYTES_PER_PIXEL = 2;
export const RGB565_LINE_BYTES = NATIVE_WIDTH * RGB565_BYTES_PER_PIXEL;
export const RGB565_OUTPUT_BYTES = NATIVE_HEIGHT * RGB565_LINE_BYTES;

function clampChannel(value) {
  if (value < 0.0) return 0.0;
  if (value > 255.0) return 255.0;
  return value;
}

function quantize(value, maxValue) {
  const quantized = Math.floor((clampChannel(value) * maxValue / 255.0) + 0.5);
  if (quantized < 0) return 0;
  if (quantized > maxValue) return maxValue;
  return quantized;
}

/**
 * Convert a 160x128 RGBA byte array into big-endian RGB565 with Floyd-Steinberg
 * dithering, plus an RGBA preview buffer showing the quantized colors.
 *
 * Kept pure (no DOM dependencies) for direct Node.js parity testing.
 *
 * @param {Uint8Array|Uint8ClampedArray} rgbaBytes
 * @returns {{ payload: Uint8Array, previewRgba: Uint8ClampedArray }}
 */
export function encodeRgb565FloydSteinberg(rgbaBytes) {
  const pixelCount = NATIVE_WIDTH * NATIVE_HEIGHT;
  const expectedRgbaLength = pixelCount * 4;
  if (!rgbaBytes || rgbaBytes.length !== expectedRgbaLength) {
    throw new Error(`Expected ${expectedRgbaLength} RGBA bytes for ${NATIVE_WIDTH}x${NATIVE_HEIGHT} image.`);
  }

  const pixels = new Float64Array(pixelCount * 3);
  for (let i = 0; i < pixelCount; i += 1) {
    const srcOffset = i * 4;
    const dstOffset = i * 3;
    pixels[dstOffset] = rgbaBytes[srcOffset];
    pixels[dstOffset + 1] = rgbaBytes[srcOffset + 1];
    pixels[dstOffset + 2] = rgbaBytes[srcOffset + 2];
  }

  const payload = new Uint8Array(RGB565_OUTPUT_BYTES);
  const previewRgba = new Uint8ClampedArray(expectedRgbaLength);

  function addError(xPos, yPos, errR, errG, errB, factor) {
    if (xPos < 0 || xPos >= NATIVE_WIDTH || yPos < 0 || yPos >= NATIVE_HEIGHT) {
      return;
    }
    const base = ((yPos * NATIVE_WIDTH) + xPos) * 3;
    pixels[base] += errR * factor;
    pixels[base + 1] += errG * factor;
    pixels[base + 2] += errB * factor;
  }

  let outIdx = 0;
  for (let y = 0; y < NATIVE_HEIGHT; y += 1) {
    for (let x = 0; x < NATIVE_WIDTH; x += 1) {
      const pixelIndex = (y * NATIVE_WIDTH) + x;
      const base = pixelIndex * 3;

      const oldR = clampChannel(pixels[base]);
      const oldG = clampChannel(pixels[base + 1]);
      const oldB = clampChannel(pixels[base + 2]);

      const r5 = quantize(oldR, 31);
      const g6 = quantize(oldG, 63);
      const b5 = quantize(oldB, 31);

      const newR = r5 * 255.0 / 31.0;
      const newG = g6 * 255.0 / 63.0;
      const newB = b5 * 255.0 / 31.0;

      const errR = oldR - newR;
      const errG = oldG - newG;
      const errB = oldB - newB;

      const packed = (r5 << 11) | (g6 << 5) | b5;
      payload[outIdx] = (packed >> 8) & 0xff;
      payload[outIdx + 1] = packed & 0xff;
      outIdx += 2;

      const previewBase = pixelIndex * 4;
      previewRgba[previewBase] = Math.round(newR);
      previewRgba[previewBase + 1] = Math.round(newG);
      previewRgba[previewBase + 2] = Math.round(newB);
      previewRgba[previewBase + 3] = 255;

      addError(x + 1, y, errR, errG, errB, 7.0 / 16.0);
      addError(x - 1, y + 1, errR, errG, errB, 3.0 / 16.0);
      addError(x, y + 1, errR, errG, errB, 5.0 / 16.0);
      addError(x + 1, y + 1, errR, errG, errB, 1.0 / 16.0);
    }
  }

  return { payload, previewRgba };
}

async function decodeImageSource(file) {
  if (typeof createImageBitmap === "function") {
    try {
      const bitmap = await createImageBitmap(file, { imageOrientation: "from-image" });
      return {
        source: bitmap,
        width: bitmap.width,
        height: bitmap.height,
        cleanup: () => bitmap.close(),
      };
    } catch {
      // Fallback to HTMLImageElement below for formats like SVG or older browsers.
    }
  }

  const objectUrl = URL.createObjectURL(file);
  try {
    const img = await new Promise((resolve, reject) => {
      const image = new Image();
      image.onload = () => resolve(image);
      image.onerror = () => reject(new Error("Could not decode the selected image."));
      image.src = objectUrl;
    });
    return {
      source: img,
      width: img.naturalWidth || img.width,
      height: img.naturalHeight || img.height,
      cleanup: () => URL.revokeObjectURL(objectUrl),
    };
  } catch (error) {
    URL.revokeObjectURL(objectUrl);
    throw error;
  }
}

/**
 * Decode an image File, rotate by quarter-turns, contain-fit onto a white
 * 160x128 canvas, and convert to Floyd-Steinberg RGB565 bytes.
 *
 * @param {File} file
 * @param {number} rotationQuarterTurns
 */
export async function prepareImageFromFile(file, rotationQuarterTurns = 0) {
  if (!file) {
    throw new Error("Please choose an image file first.");
  }

  const decoded = await decodeImageSource(file);
  try {
    const sourceWidth = decoded.width;
    const sourceHeight = decoded.height;
    if (!sourceWidth || !sourceHeight) {
      throw new Error("The selected image has invalid dimensions.");
    }

    const turns = ((rotationQuarterTurns % 4) + 4) % 4;
    const oddTurn = turns % 2 === 1;
    const rotW = oddTurn ? sourceHeight : sourceWidth;
    const rotH = oddTurn ? sourceWidth : sourceHeight;

    const scale = Math.min(1, NATIVE_WIDTH / rotW, NATIVE_HEIGHT / rotH);
    const drawW = Math.max(1, Math.round(rotW * scale));
    const drawH = Math.max(1, Math.round(rotH * scale));
    const unrotDrawW = oddTurn ? drawH : drawW;
    const unrotDrawH = oddTurn ? drawW : drawH;

    const canvas = document.createElement("canvas");
    canvas.width = NATIVE_WIDTH;
    canvas.height = NATIVE_HEIGHT;

    const ctx = canvas.getContext("2d", { willReadFrequently: true });
    if (!ctx) {
      throw new Error("Canvas 2D context is unavailable in this browser.");
    }

    ctx.fillStyle = "#ffffff";
    ctx.fillRect(0, 0, NATIVE_WIDTH, NATIVE_HEIGHT);
    ctx.imageSmoothingEnabled = true;
    ctx.imageSmoothingQuality = "high";

    ctx.save();
    ctx.translate(NATIVE_WIDTH / 2, NATIVE_HEIGHT / 2);
    ctx.rotate((turns * Math.PI) / 2);
    ctx.drawImage(
      decoded.source,
      -unrotDrawW / 2,
      -unrotDrawH / 2,
      unrotDrawW,
      unrotDrawH,
    );
    ctx.restore();

    const imageData = ctx.getImageData(0, 0, NATIVE_WIDTH, NATIVE_HEIGHT);
    const { payload, previewRgba } = encodeRgb565FloydSteinberg(imageData.data);

    return {
      payload,
      previewRgba,
      width: NATIVE_WIDTH,
      height: NATIVE_HEIGHT,
      sourceWidth,
      sourceHeight,
    };
  } finally {
    decoded.cleanup();
  }
}
