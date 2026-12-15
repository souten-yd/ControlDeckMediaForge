/* Only bounded static PNG bytes reach the native decoder.
 * Keep chunks required for pixel/alpha/color fidelity; do not decode profiles, text or animation. */
const MAX_BYTES = 8 * 1024 * 1024;
const MAX_SIDE = 2048;
const MAX_CHUNKS = 512;
const MAX_METADATA = 128 * 1024;
const MAX_METADATA_CHUNK = 16 * 1024;
const SIGNATURE = [137, 80, 78, 71, 13, 10, 26, 10];
const COLOR_SIZE = { gAMA: 4, cHRM: 32, sRGB: 1 } as const;
const DEPTHS: Readonly<Record<number, readonly number[]>> = { 0: [1, 2, 4, 8, 16], 2: [8, 16], 3: [1, 2, 4, 8], 4: [8, 16], 6: [8, 16] };
const CRC_TABLE = Uint32Array.from({ length: 256 }, (_, i) => {
  for (let bit = 0; bit < 8; bit += 1) i = (i >>> 1) ^ ((i & 1) ? 0xedb88320 : 0);
  return i;
});
function crc32(bytes: Uint8Array, start: number, end: number): number {
  let crc = 0xffffffff;
  for (let i = start; i < end; i += 1) crc = (crc >>> 8) ^ CRC_TABLE[(crc ^ bytes[i]) & 255];
  return (crc ^ 0xffffffff) >>> 0;
}

type StillPng = { width: number; height: number; blob: Blob; error?: never } | { error: "invalid" | "size" };
const INVALID = { error: "invalid" } as const;
const SIZE = { error: "size" } as const;

export async function staticShipPng(file: Blob): Promise<StillPng> {
  if (file.size < 33) return INVALID;
  if (file.size > MAX_BYTES) return SIZE;
  const buffer = await file.arrayBuffer();
  const bytes = new Uint8Array(buffer);
  const view = new DataView(buffer);
  if (bytes.length !== file.size || !SIGNATURE.every((value, i) => bytes[i] === value)) return INVALID;
  const chunks: BlobPart[] = [bytes.subarray(0, SIGNATURE.length)];
  let width = 0, height = 0, depth = 0, color = 0, palette = 0, transparency = false;
  let data = 0, dataStarted = false, dataEnded = false, count = 0, metadata = 0;
  const colors = new Set<string>();
  const zlibHeader: number[] = [];

  for (let at = SIGNATURE.length; at + 12 <= bytes.length;) {
    if (++count > MAX_CHUNKS) return SIZE;
    const length = view.getUint32(at);
    if (length > bytes.length - at - 12) return INVALID;
    const name = String.fromCharCode(bytes[at + 4], bytes[at + 5], bytes[at + 6], bytes[at + 7]);
    // PNG reserved third letter is uppercase. Unknown critical chunks cannot be ignored.
    if (!/^[A-Za-z]{2}[A-Z][A-Za-z]$/.test(name)) return INVALID;
    const end = at + 8 + length, next = end + 4, body = at + 8;
    if (view.getUint32(end) !== crc32(bytes, at + 4, end)) return INVALID;
    if ((count === 1) !== (name === "IHDR")) return INVALID;
    if (dataStarted && name !== "IDAT") dataEnded = true;
    let keep = true;
    if (name === "IHDR") {
      if (length !== 13) return INVALID;
      width = view.getUint32(body);
      height = view.getUint32(body + 4);
      if (!width || !height || width > MAX_SIDE || height > MAX_SIDE) return SIZE;
      depth = bytes[body + 8]; color = bytes[body + 9];
      if (!DEPTHS[color]?.includes(depth) || bytes[body + 10] || bytes[body + 11] || bytes[body + 12] > 1) return INVALID;
    } else if (name === "PLTE") {
      if (dataStarted || palette || transparency || color === 0 || color === 4 || length < 3 || length > 768 || length % 3) return INVALID;
      palette = length / 3;
      if (color === 3 && palette > (1 << depth)) return INVALID;
    } else if (name === "tRNS") {
      if (dataStarted || transparency || (color === 0 ? length !== 2 : color === 2 ? length !== 6 :
          color === 3 ? !palette || !length || length > palette : true)) return INVALID;
      transparency = true;
    } else if (name === "IDAT") {
      if (dataEnded || (color === 3 && !palette)) return INVALID;
      dataStarted = true;
      for (let i = body; i < end && zlibHeader.length < 2; i += 1) zlibHeader.push(bytes[i]);
      data += length;
    } else if (name === "IEND") {
      if (length || data < 6 || next !== bytes.length) return INVALID;
      // PNG requires a zlib stream: DEFLATE, at most 32 KiB window, valid FCHECK, no dictionary.
      const [cmf, flg] = zlibHeader;
      if ((cmf & 15) !== 8 || (cmf >> 4) > 7 || ((cmf << 8) + flg) % 31 || (flg & 32)) return INVALID;
    } else {
      if (name[0] === name[0].toUpperCase() || ["acTL", "fcTL", "fdAT", "iCCP", "zTXt"].includes(name)) return INVALID;
      metadata += length;
      if (length > MAX_METADATA_CHUNK || metadata > MAX_METADATA) return SIZE;
      if (name === "iTXt") {
        // Do not hand compressed international text to the browser. Inert uncompressed text is discarded.
        let offset = body;
        while (offset < end && offset < body + 80 && bytes[offset] !== 0) offset += 1;
        if (offset === body || offset >= body + 80 || offset + 2 >= end || bytes[offset + 1] || bytes[offset + 2]) return INVALID;
      }
      if (Object.prototype.hasOwnProperty.call(COLOR_SIZE, name)) {
        if (palette || dataStarted || colors.has(name) || length !== COLOR_SIZE[name as keyof typeof COLOR_SIZE]) return INVALID;
        if ((name === "sRGB" && bytes[body] > 3) || (name === "gAMA" && !view.getUint32(body))) return INVALID;
        colors.add(name);
      } else keep = false; // Discard personal/inert text, EXIF, pixel-density and novel ancillary chunks.
    }
    if (keep) chunks.push(bytes.subarray(at, next));
    if (name === "IEND") return { width, height, blob: new Blob(chunks, { type: "image/png" }) };
    at = next;
  }
  return INVALID;
}
