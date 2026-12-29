// Run only against a disposable MediaForge with an empty model store.
// On-device inputs are original geometric PNGs; capability stub is UI-only.
import assert from "node:assert/strict";
import { readFile, writeFile } from "node:fs/promises";
import { chromium } from "playwright";
const base = new URL(process.argv[2]);
assert.equal(base.hostname, "127.0.0.1");
assert.ok(base.port && base.port !== "9130");
const out = process.argv[3];
const browser = await chromium.launch({ executablePath: process.env.CHROME_BIN, args: ["--disable-gpu", "--no-sandbox", "--disable-dev-shm-usage"] });
const prefs = async (expert) => {
  assert.equal((await fetch(new URL("workspace-api/preferences", base), {method:"PUT", headers:{"content-type":"application/json"},
    body:JSON.stringify({values:{expert,locale:"",mode:"simple",last_view:"create",create_media:"image"}})})).status, 200);
};
async function run({width, locale, expert, kind}) {
  await prefs(expert);
  const context = await browser.newContext({ viewport:{width,height:900}, locale, acceptDownloads:true, reducedMotion:"reduce"});
  const tag = [kind, width, locale, expert].join("-");
  const requests = [], external = [], errors = [];
  try {
    await context.route(/^https?:/, async route => {
      const url = new URL(route.request().url());
      if (url.origin !== base.origin) { external.push(url.href); await route.abort(); return; }
      if (kind === "available-stub" && url.pathname === "/api/v1/capabilities") {
        const response = await route.fetch(), json = await response.json();
        json.capabilities["sprite.generate"] = {...json.capabilities["sprite.generate"],state:"available"};
        await route.fulfill({response,json}); return;
      }
      await route.continue();
    });
    const page = await context.newPage();
    page.on("pageerror",error=>errors.push(error.message));
    page.on("request",req=>requests.push([req.method(),new URL(req.url()).pathname,req.postData()]));
    if (kind === "demo") await page.addInitScript(() => {window.__MF_GAME2D_DEMO__ = true;});
    await page.goto(base.href,{waitUntil:"networkidle"});
    await page.waitForSelector("#app[aria-busy='false']");
    assert.equal(await page.locator("[data-purpose=game2d]").count(),1,"the local-only entry must be visible in normal mode");
    await page.click("[data-purpose=game2d]");
    await page.locator("[data-g2d-local]").waitFor();
    assert.equal(await page.locator("[data-review-open]").count(),1);
    assert.equal(await page.locator("[data-ship-open]").count(),1);
    assert.match(await page.locator("[data-g2d-local]").innerText(),locale==="ja-JP"?/生成モデルは不要/:/No generation model is needed/);
    if (kind === "unavailable") {
      await page.locator("[data-g2d-unavailable]").waitFor();
      assert.equal(await page.locator("[data-concept-open],[data-g2d-submit],[data-g2d-demo-note]").count(),0);
      assert.equal(requests.filter(([,p])=>p.includes("/sprites/")).length,0);
    } else {
      await page.locator("[data-g2d-submit]").waitFor();
      assert.equal(await page.locator("[data-concept-open]").count(),1);
      assert.equal(await page.locator("[data-g2d-demo-note]").count(),kind==="demo"?1:0);
      assert.equal(await page.locator("[data-g2d-unavailable]").count(),0);
      if (kind === "available-stub")
        assert.ok(requests.some(([,p])=>p==="/workspace-api/sprites/options"), "ordinary server options loaded");
    }
    await page.waitForLoadState("networkidle");
    const start = requests.length;
    const png = async (name, color, x=0) => {
      const url = await page.evaluate(({color,x})=>{
        const c=document.createElement("canvas");c.width=128;c.height=128;
        c.getContext("2d").fillStyle=color;c.getContext("2d").fillRect(x,8,24,24);
        return c.toDataURL("image/png");
      },{color,x});
      return {name,mimeType:"image/png",buffer:Buffer.from(url.split(",")[1],"base64")};
    };
    await page.click("[data-review-open]");
    const a=await png("1.png","red"), b=await png("2.png","blue",16);
    if (kind === "unavailable") {
      await page.setInputFiles("#review-files",a);
      const source=page.locator("[data-lamp-source]");await source.waitFor();
      await source.click({position:{x:5,y:12}});
      await page.click("[data-lamp-bake]");
      await page.waitForSelector("[data-review-frame]");
      const [idle]=await Promise.all([page.waitForEvent("download"),page.click("[data-review-save=png]")]);
      const bytes=await readFile(await idle.path());assert.ok(bytes.readUInt32BE(16)>=128);
    }
    await page.setInputFiles("#review-files",[b,a]);
    await page.waitForSelector('[aria-label="2.png"]');
    const [download]=await Promise.all([page.waitForEvent("download"),page.click("[data-review-save=html]")]);
    const bytes=await readFile(await download.path());
    if(out) await writeFile(out+"/"+tag+".html",bytes);
    const offline=await context.newPage();
    await offline.setContent(bytes.toString());
    await offline.waitForFunction(()=>document.images[0]?.naturalWidth===256);
    await offline.check("#hold");
    assert.equal(await offline.locator("img").evaluate(el=>getComputedStyle(el).animationPlayState),"paused");
    await offline.close();
    await page.click("[data-review-open]");
    await page.click("[data-ship-open]");
    await page.setInputFiles("#ship-local-file",a);
    await page.waitForSelector('[data-ship-status="ready"]');
    await page.click('[data-ship-mode="boost"]');
    const [ship]=await Promise.all([page.waitForEvent("download"),page.click("[data-ship-save]")]);
    const shipBytes=await readFile(await ship.path());assert.deepEqual([shipBytes.readUInt32BE(16),shipBytes.readUInt32BE(20)],[640,400]);
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),width);
    if(out) await page.screenshot({path:out+"/"+tag+".png",fullPage:true});
    await page.click("[data-ship-clear]");
    await page.waitForSelector('[data-ship-status="empty"]');
    // Local operations neither upload nor trigger new sprite server calls.
    assert.deepEqual(requests.slice(start).filter(([m,p])=>m!=="GET"&&m!=="HEAD"||p.includes("/sprites/")),[]);
    assert.deepEqual(external,[]);assert.deepEqual(errors,[]);
    console.log("PASS",tag);
  } finally {await context.close();}
}
try {
  for (const [width,locale] of [[1280,"ja-JP"],[320,"en-US"]]) {
    for (const expert of [false,true]) await run({width,locale,expert,kind:"unavailable"});
    await run({width,locale,expert:false,kind:"demo"});
    await run({width,locale,expert:false,kind:"available-stub"});
  }
} finally {await browser.close();}
