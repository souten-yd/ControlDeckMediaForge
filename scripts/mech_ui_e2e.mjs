// Run on an isolated MediaForge with image generation and single-reference editing.
// Exercise handoff only; a user must still review the settings and submit a job.
import { readFile } from "node:fs/promises";
import assert from "node:assert/strict";
import { chromium } from "playwright";

const base = new URL(process.argv[2]);
assert.equal(base.hostname, "127.0.0.1");
assert.notEqual(base.port, "9130");
const browser = await chromium.launch({ executablePath: process.env.CHROME_BIN });
try {
  for (const width of [1280, 320]) {
    const page = await browser.newPage({ viewport: { width, height: 900 }, locale: "ja-JP" });
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.goto(base.href, { waitUntil: "networkidle" });
    const prompt = page.locator("#create-intent");
    const panel = page.locator("[data-concept]");
    async function open() {
      await page.click("[data-purpose=game2d]");
      await page.click("[data-concept-open]");
      await panel.waitFor();
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
    }
    await open();
    await page.click("[data-review-open]");
    async function png(name, color, size = 512, x = 0) {
      const url = await page.evaluate(({ color, size, x }) => {
        const canvas = document.createElement("canvas");
        canvas.width = canvas.height = size;
        const ctx = canvas.getContext("2d");
        ctx.fillStyle = color;
        ctx.fillRect(x, 0, 10, 10);
        return canvas.toDataURL();
      }, { color, size, x });
      return { name, mimeType: "image/png", buffer: Buffer.from(url.split(",")[1], "base64") };
    }
    const a = await png("2.png", "red"), b = await png("10.png", "blue");
    await page.setInputFiles("#review-files", a);
    const source = page.locator("[data-lamp-source]");
    await source.waitFor();
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
    await source.click({ position: { x: 2, y: 2 } });
    await page.click("[data-lamp-bake]");
    await page.waitForSelector("[data-review-frame]");
    const [idle] = await Promise.all([page.waitForEvent("download"), page.click("[data-review-save=png]")]);
    const idlePng = await readFile(await idle.path());
    const samples = await page.evaluate(async data => {
      const img = new Image();
      img.src = "data:image/png;base64," + data;
      await img.decode();
      const canvas = document.createElement("canvas");
      canvas.width = canvas.height = 2048;
      const ctx = canvas.getContext("2d");
      ctx.drawImage(img, 0, 0);
      return [5, 1029, 1040].map(y => [...ctx.getImageData(5, y, 1, 1).data]);
    }, idlePng.toString("base64"));
    assert.deepEqual(samples[0], [255, 0, 0, 255]);
    assert.ok(samples[1][1] > 0);
    assert.deepEqual(samples[2], [0, 0, 0, 0]);
    await page.getByText("光の位置を調整する").click();
    await source.waitFor();
    await page.setInputFiles("#review-files", [a, await png("other.png", "blue", 64)]);
    await page.waitForSelector("[data-review-error]");
    await page.setInputFiles("#review-files", [a, await png("3.png", "red")]);
    await page.waitForSelector("[data-review-similar]");
    await page.setInputFiles("#review-files", [b, a]);
    await page.waitForSelector('[aria-label="10.png"]');
    assert.equal(await page.locator("[data-review-similar]").count(), 0);
    assert.match(await page.locator("[data-review-diff]").innerText(), /0.04%/);
    const canvas = page.locator("[data-review-frame] canvas");
    await canvas.waitFor();
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
    assert.equal(await canvas.getAttribute("aria-label"), "10.png");
    const pixel = () => canvas.evaluate(el => [...el.getContext("2d").getImageData(0, 0, 1, 1).data]);
    assert.deepEqual(await pixel(), [0, 0, 255, 255]);
    await page.getByText("先頭の絵を重ねる").click();
    await page.waitForFunction(() => document.querySelector("[data-review-frame] canvas").getContext("2d").getImageData(0,0,1,1).data[0] > 100);
    assert.ok((await pixel())[2] > 100);
    for (const format of ["json", "png", "html"]) {
      const [download] = await Promise.all([page.waitForEvent("download"), page.click(`[data-review-save=${format}]`)]);
      const data = await readFile(await download.path());
      if (format === "json") assert.deepEqual(JSON.parse(data).frames.map(f => f.name), ["2.png", "10.png"]);
      else if (format === "html") {
        const offline = await browser.newPage();
        await offline.setContent(data.toString());
        await offline.waitForFunction(() => document.images[0]?.naturalWidth === 1024);
        await offline.check("#hold");
        assert.equal(await offline.locator("img").evaluate(el => getComputedStyle(el).animationPlayState), "paused");
        await offline.close();
      } else assert.deepEqual([data.readUInt32BE(16), data.readUInt32BE(20)], [1024, 512]);
    }
    await page.click("[data-review-step]");
    assert.deepEqual(await pixel(), [255, 0, 0, 255]);
    await page.click("[data-review-play]");
    await page.waitForSelector('[data-review-frame="1"]');
    const walk = await Promise.all([36, 28, 20, 12].map((x, i) => png(i + ".png", "red", 64, x)));
    await page.setInputFiles("#review-files", walk);
    await page.click("[data-review-estimate]");
    assert.equal(await page.inputValue("#review-step-x"), "8");
    await page.getByText("8 fps", { exact: true }).click();
    const [motion] = await Promise.all([page.waitForEvent("download"), page.click("[data-review-save=json]")]);
    const info = JSON.parse(await readFile(await motion.path(), "utf8"));
    assert.equal(info.stepX, 8);
    assert.equal(info.fps, 8);
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
    await page.click("[data-review-open]");
    await page.fill("#concept-extra", "塗装は黒");
    await page.click("[data-concept-send]");
    await prompt.waitFor();
    assert.match(await prompt.inputValue(), /industrial crane.*\n塗装は黒$/);
    assert.doesNotMatch(await prompt.inputValue(), /limited palette/);
    await prompt.fill("existing draft");
    await open();
    assert.equal(await page.inputValue("#concept-extra"), "塗装は黒");
    await page.fill("#concept-extra", "");
    await panel.getByText("探査チームの整備士").click();
    await page.click("[data-concept-send]");
    assert.equal(await prompt.inputValue(), "existing draft");
    await page.click("[data-concept-replace]");
    assert.match(await prompt.inputValue(), /expedition engineer/);
    await prompt.fill("");
    await open();
    await panel.getByText("四脚輸送機").click();
    await panel.getByText("歩行・接地").click();
    await page.click("[data-concept-send]");
    assert.match(await prompt.inputValue(), /attached image.*four-legged cargo carrier.*opposite diagonal/);
    assert.deepEqual(errors, []);
    console.log(width, "OK");
    await page.close();
  }
} finally {
  await browser.close();
}
