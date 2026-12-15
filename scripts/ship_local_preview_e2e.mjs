// Real workspace entry point; run against an isolated loopback MediaForge only.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { chromium } from "playwright";

const base = new URL(process.argv[2]);
assert.equal(base.hostname, "127.0.0.1");
assert.ok(base.port && base.port !== "9130");
const browser = await chromium.launch({ executablePath: process.env.CHROME_BIN });
try {
  for (const [width, locale, iframe, scheme] of [[1180, "ja-JP", false, "light"], [320, "en-US", false, "dark"], [320, "ja-JP", true, "dark"]]) {
    const context = await browser.newContext({ viewport: { width, height: 950 }, locale, colorScheme: scheme, acceptDownloads: true, reducedMotion: width === 320 ? "reduce" : "no-preference" });
    try {
      await context.addInitScript(() => { window.__MF_GAME2D_DEMO__ = true; });
      const page = await context.newPage();
      const exceptions = [], after = [];
      page.on("pageerror", (error) => exceptions.push(error.message));
      let target;
      if (iframe) {
        // This reproduces the browser-enforced storage/origin boundary, not an authenticated installed ControlDeck.
        const parent = new URL("/ship-qa-opaque-parent", base);
        await page.route(parent.href, (route) => route.fulfill({ contentType: "text/html", body: `<style>html,body{margin:0}iframe{width:100%;height:950px;border:0}</style><iframe sandbox="allow-scripts allow-forms allow-popups allow-downloads" src="${base.href}"></iframe>` }));
        await page.goto(parent.href);
        target = page.frameLocator("iframe");
        await target.locator("html").waitFor();
        const frame = page.frames().find((f) => f !== page.mainFrame());
        assert.equal(await frame.evaluate(() => self.origin), "null");
      } else { await page.goto(base.href); target = page; }
      await target.locator("[data-purpose=game2d]").click();
      await target.locator("[data-ship-open]").click();
      const status = target.locator("[data-ship-status]");
      await status.waitFor();
      assert.equal(await status.getAttribute("data-ship-status"), "empty");
      assert.match(await target.locator("[data-ship-open]").innerText(), locale === "ja-JP" ? /艦船/ : /Ship motion preview/);
      assert.equal(await target.locator("[data-ship-panel]").evaluate((el) => el.ownerDocument.documentElement.scrollWidth), width);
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
      await context.setOffline(true);
      await input.setInputFiles({ name: "synthetic-ship.png", mimeType: "image/png", buffer: bytes });
      await target.locator('[data-ship-status="ready"]').waitFor();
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
      const oversized = Buffer.from(bytes); oversized.writeUInt32BE(2049, 16);
      await input.setInputFiles({ name: "large.png", mimeType: "image/png", buffer: oversized });
      await target.locator('[data-ship-status="size"]').waitFor();
      assert.deepEqual(await pixel(210,200), [0,0,0,0]); // Rejecting a new pick must not retain the old hull.
      assert.equal(await target.locator("[data-ship-save]").isDisabled(), true);
      await input.setInputFiles({ name: "masquerade.png", mimeType: "image/png", buffer: Buffer.from("<svg>".repeat(15)) });
      await target.locator('[data-ship-status="invalid"]').waitFor();
      await input.setInputFiles({ name: "truncated.png", mimeType: "image/png", buffer: bytes.subarray(0,33) });
      await target.locator('[data-ship-status="decode"]').waitFor();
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
      console.log(`PASS ${locale} ${width}px ${iframe ? "opaque sandbox" : "standalone"}: local-only read/preview/reject/download/discard`);
    } finally { await context.close(); }
  }
} finally { await browser.close(); }
