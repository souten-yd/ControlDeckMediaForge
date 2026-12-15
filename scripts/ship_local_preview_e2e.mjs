// Real workspace entry point; run against an isolated loopback MediaForge only.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { deflateSync } from "node:zlib";
import { chromium, webkit } from "playwright";

const base = new URL(process.argv[2]);
assert.equal(base.hostname, "127.0.0.1");
assert.ok(base.port && base.port !== "9130");
const useWebkit = process.env.SHIP_WEBKIT === "1";
const browser = useWebkit ? await webkit.launch({ executablePath: process.env.SHIP_WEBKIT_BIN }) : await chromium.launch({ executablePath: process.env.CHROME_BIN });
const pngSignature = Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]);
const crcTable = Array.from({ length: 256 }, (_, i) => {
  for (let k = 0; k < 8; k += 1) i = (i >>> 1) ^ ((i & 1) ? 0xedb88320 : 0);
  return i;
});
function chunk(name, payload = Buffer.alloc(0)) {
  const b = Buffer.alloc(payload.length + 12);
  b.writeUInt32BE(payload.length); b.write(name, 4, "ascii"); payload.copy(b, 8);
  let crc = 0xffffffff;
  for (const v of b.subarray(4, b.length - 4)) crc = (crc >>> 8) ^ crcTable[(crc ^ v) & 255];
  b.writeUInt32BE((crc ^ 0xffffffff) >>> 0, b.length - 4);
  return b;
}
function insertAfterHeader(bytes, ...chunks) {
  return Buffer.concat([bytes.subarray(0,33), ...chunks, bytes.subarray(33)]);
}
function indexedPng() {
  const head = Buffer.alloc(13); head.writeUInt32BE(80); head.writeUInt32BE(76, 4);
  head[8] = 8; head[9] = 3;
  const rows = Buffer.alloc(81 * 76);
  for (let y = 0; y < 76; ++y) rows.fill(1, 81*y + 1, 81*y + 41);
  return Buffer.concat([pngSignature, chunk("IHDR", head), chunk("sRGB", Buffer.from([0])),
    chunk("PLTE", Buffer.from([0,0,0, 220,111,32])), chunk("tRNS", Buffer.from([0,255])),
    chunk("IDAT", Buffer.alloc(0)), chunk("IDAT", deflateSync(rows)), chunk("IEND")]);
}
try {
  for (const [width, locale, iframe, scheme] of [[1180, "ja-JP", false, "light"], [320, "en-US", false, "dark"], [320, "ja-JP", true, "dark"]]) {
    if (process.env.SHIP_ONLY_WIDTH && width !== Number(process.env.SHIP_ONLY_WIDTH)) continue;
    const context = await browser.newContext({ viewport: { width, height: 950 }, locale, colorScheme: scheme, acceptDownloads: true, reducedMotion: width === 320 ? "reduce" : "no-preference" });
    try {
      await context.addInitScript(() => { window.__MF_GAME2D_DEMO__ = true; });
      const page = await context.newPage();
      const exceptions = [], after = [];
      page.on("pageerror", (error) => exceptions.push(error.message));
      let target;
      if (iframe) {
        // This reproduces the browser-enforced storage/origin boundary, not an authenticated installed ControlDeck.
        // Permit only fixture boot against this isolated API; the child is still an opaque browsing context.
        await context.route(/\/(?:workspace-api|api\/v1)\//, async (route) => {
          if (new URL(route.request().url()).origin !== base.origin) { await route.abort(); return; }
          const cors = { "access-control-allow-origin": "null", "access-control-allow-credentials": "true",
            "access-control-allow-methods": "GET, POST, PUT, OPTIONS", "access-control-allow-headers": "content-type" };
          if (route.request().method() === "OPTIONS") { await route.fulfill({ status: 204, headers: cors }); return; }
          const response = await route.fetch();
          await route.fulfill({ response, headers: { ...response.headers(), ...cors } });
        });
        const parent = new URL("/ship-qa-opaque-parent", base);
        await page.route(parent.href, (route) => route.fulfill({ contentType: "text/html", body: `<style>html,body{margin:0}iframe{width:100%;height:950px;border:0}</style><iframe sandbox="allow-scripts allow-forms allow-popups allow-downloads" src="${base.href}"></iframe>` }));
        await page.goto(parent.href);
        target = page.frameLocator("iframe");
        await target.locator("html").waitFor();
        const frame = page.frames().find((f) => f !== page.mainFrame());
        assert.equal(await frame.evaluate(() => self.origin), "null");
      } else { await page.goto(base.href); target = page; }
      await target.locator("[data-purpose=game2d]").click();
      const initialWidth = await target.locator("[data-ship-motion]").evaluate(el => el.ownerDocument.documentElement.scrollWidth);
      await target.locator("[data-ship-open]").click();
      const status = target.locator("[data-ship-status]");
      await status.waitFor();
      assert.equal(await status.getAttribute("data-ship-status"), "empty");
      assert.match(await target.locator("[data-ship-open]").innerText(), locale === "ja-JP" ? /艦船/ : /Ship motion preview/);
      const metrics = await target.locator("[data-ship-panel]").evaluate((el) => ({
        pageWidth: el.ownerDocument.documentElement.scrollWidth,
        right: el.getBoundingClientRect().right,
        clientWidth: el.clientWidth,
        scrollWidth: el.scrollWidth,
      }));
      assert.equal(metrics.pageWidth, initialWidth, "the preview must not widen the workspace");
      assert.ok(metrics.right <= width && metrics.scrollWidth <= metrics.clientWidth, JSON.stringify(metrics));
      // In WebKit the base English 320px workspace currently scrolls to 346px before this panel opens (30f6e4c).
      if (!useWebkit || locale !== "en-US") assert.equal(metrics.pageWidth, width);
      const input = target.locator("#ship-local-file"), canvas = target.locator(".mf-ship-canvas");
      const payload = await canvas.evaluate(() => {
        const c = document.createElement("canvas");
        c.width = 256; c.height = 96;
        c.getContext("2d").fillStyle = "#d45c18";
        c.getContext("2d").fillRect(0, 16, 200, 64);
        return c.toDataURL("image/png").split(",")[1];
      });
      const bytes = Buffer.from(payload, "base64");
      await page.waitForLoadState("networkidle");
      const traffic = (req) => after.push([req.method(), req.url(), req.postData()]);
      page.on("request", traffic);
      await context.route(/^https?:/, (route) => route.abort());
      await input.setInputFiles({ name: "synthetic-ship.png", mimeType: "image/png", buffer: bytes });
      try { await target.locator('[data-ship-status="ready"]').waitFor({ timeout: 5000 }); }
      catch (error) {
        const context = await canvas.evaluate(() => ({ bitmap: typeof createImageBitmap, blob: typeof Blob, status: document.querySelector("[data-ship-status]")?.getAttribute("data-ship-status") }));
        const chunkTypes = [];
        for (let at = 8; at + 12 <= bytes.length; at += bytes.readUInt32BE(at) + 12) chunkTypes.push(bytes.toString("ascii", at + 4, at + 8));
        console.error({ context, chunkTypes, head: bytes.subarray(16,29) });
        throw error;
      }
      const pixel = (x, y) => canvas.evaluate((el, [px,py]) => [...el.getContext("2d").getImageData(px, py, 1, 1).data], [x,y]);
      assert.deepEqual(await pixel(210, 200), [212,92,24,255]);
      assert.deepEqual(await pixel(112, 200), [0,0,0,0]);
      await target.locator("[data-ship-mode=cruise]").click();
      assert.equal(await target.locator("[data-ship-mode=cruise]").getAttribute("aria-pressed"), "true");
      assert.ok((await pixel(155,200))[3] > 0);
      await target.locator("[data-ship-mode=boost]").click();
      assert.ok((await pixel(112,200))[3] > 0);
      assert.deepEqual(await pixel(0,0), [0,0,0,0]);
      const [download] = await Promise.all([page.waitForEvent("download"), target.locator("[data-ship-save]").click()]);
      assert.equal(download.suggestedFilename(), "ship-preview.png");
      const png = await readFile(await download.path());
      assert.equal(png.readUInt32BE(16), 640);
      assert.equal(png.readUInt32BE(20), 400);
      assert.equal(png[25], 6); // RGBA
      if (width === 320) {
        const snapshot = await canvas.evaluate((c) => c.toDataURL());
        await page.waitForTimeout(160);
        assert.equal(await canvas.evaluate((c) => c.toDataURL()), snapshot); // Reduced motion never runs an animation loop.
      } else {
        const snapshot = await canvas.evaluate((c) => c.toDataURL());
        await page.waitForTimeout(160);
        assert.notEqual(await canvas.evaluate((c) => c.toDataURL()), snapshot);
      }
      const head = Buffer.from(bytes.subarray(16,29)); head.writeUInt32BE(2049);
      const oversized = Buffer.concat([pngSignature, chunk("IHDR", head), bytes.subarray(33)]);
      await input.setInputFiles({ name: "large.png", mimeType: "image/png", buffer: oversized });
      await target.locator('[data-ship-status="size"]').waitFor();
      assert.deepEqual(await pixel(210,200), [0,0,0,0]); // Rejecting a new pick must not retain the old hull.
      assert.equal(await target.locator("[data-ship-save]").isDisabled(), true);
      await input.setInputFiles({ name: "masquerade.png", mimeType: "image/png", buffer: Buffer.from("<svg>".repeat(15)) });
      await target.locator('[data-ship-status="invalid"]').waitFor();
      await input.setInputFiles({ name: "truncated.png", mimeType: "image/png", buffer: bytes.subarray(0,33) });
      await target.locator('[data-ship-status="invalid"]').waitFor();
      if (width === 1180) {
        async function checkPng(buffer, expected) {
          await input.setInputFiles({ name: "fixture.png", mimeType: "image/png", buffer });
          await target.locator(`[data-ship-status="${expected}"]`).waitFor();
        }
        const corruptData = Buffer.concat([bytes.subarray(0,33), chunk("IDAT", Buffer.from([1,2,3])), chunk("IEND")]);
        await checkPng(corruptData, "invalid");
        await checkPng(insertAfterHeader(bytes, chunk("acTL", Buffer.from([0,0,0,2,0,0,0,0]))), "invalid");
        await checkPng(insertAfterHeader(bytes, chunk("fcTL", Buffer.alloc(26))), "invalid");
        await checkPng(insertAfterHeader(bytes, chunk("fdAT", Buffer.alloc(8))), "invalid");
        await checkPng(insertAfterHeader(bytes, chunk("iCCP", Buffer.concat([Buffer.from("mock\0\0"), deflateSync("profile")]))), "invalid");
        await checkPng(insertAfterHeader(bytes, chunk("zTXt", Buffer.concat([Buffer.from("title\0\0"), deflateSync("text")]))), "invalid");
        await checkPng(insertAfterHeader(bytes, chunk("iTXt", Buffer.concat([Buffer.from([84,0,1,0,0,0]), deflateSync("text")]))), "invalid");
        await checkPng(insertAfterHeader(bytes, chunk("tEXt", Buffer.alloc(16385))), "size");
        await checkPng(insertAfterHeader(bytes, ...Array.from({ length: 9 }, () => chunk("tEXt", Buffer.alloc(16384)))), "size");
        await checkPng(insertAfterHeader(bytes, ...Array.from({ length: 513 }, () => chunk("tEXt"))), "size");
        await checkPng(Buffer.concat([bytes, Buffer.from([0])]), "invalid");
        const badCrc = Buffer.from(bytes); badCrc[badCrc.length - 1] ^= 1;
        await checkPng(badCrc, "invalid");
        await checkPng(insertAfterHeader(bytes, chunk("tEXt", Buffer.from("title\0Ignored")), chunk("iTXt", Buffer.from([84,0,0,0,0,0,72]))), "ready");
        assert.deepEqual(await pixel(210, 200), [212,92,24,255]);
        await checkPng(indexedPng(), "ready");
        assert.deepEqual(await pixel(320, 200), [220,111,32,255]);
        assert.deepEqual(await pixel(400, 200), [0,0,0,0]); // Indexed transparency retained.
      }
      await input.setInputFiles({ name: "synthetic-ship.png", mimeType: "image/png", buffer: bytes });
      await target.locator('[data-ship-status="ready"]').waitFor();
      await target.locator("[data-ship-clear]").click();
      await target.locator('[data-ship-status="empty"]').waitFor();
      assert.deepEqual(await pixel(210,200), [0,0,0,0]);
      await target.locator("[data-ship-open]").click();
      assert.equal(await target.locator("[data-ship-panel]").count(), 0);
      page.off("request", traffic);
      assert.deepEqual(after.filter(([method, url, body]) => !["GET", "HEAD"].includes(method) || !!body || !url.startsWith(base.origin)), []);
      assert.deepEqual(exceptions, []);
      console.log(`PASS ${useWebkit ? "WebKit" : "Chromium"} ${locale} ${width}px ${iframe ? "opaque sandbox" : "standalone"}: local-only read/preview/reject/download/discard`);
    } finally { await context.close(); }
  }
} finally { await browser.close(); }
