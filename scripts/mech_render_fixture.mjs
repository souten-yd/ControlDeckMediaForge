// メカ工房の動きのシート（frontend の renderMotion）を実際の Chrome で描き、基準の画像として書き出す。
// backend の mech_outputs.render_motion が、同じ入力（部品の絵・設計図・動作）で近い画素になることを tests/test_mech_render.py が確かめる。正は TS（Chrome の canvas）側。
// 入力の部品の絵は、ここで決まった絵（色・縁がなめらかな角丸・目印）を節ごとに描いて PNG にする（Python 側はその PNG を読む）。
// 使い方: CHROME_BIN=/usr/bin/google-chrome node scripts/mech_render_fixture.mjs      （tests/fixtures/mech/render/ へ書く。logic.json を先に作っておく）
import { build } from "esbuild";
import { mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const dir = join(root, "tests/fixtures/mech/render");
rmSync(dir, { recursive: true, force: true });
mkdirSync(dir, { recursive: true });
const logic = JSON.parse(readFileSync(join(root, "tests/fixtures/mech/logic.json"), "utf8"));
const catalog = JSON.parse(readFileSync(join(root, "creative/parts.json"), "utf8"));
// 描く組: [fixture の鍵, 動作]。攻撃（発光）・歩き・戦車（車台は関節設定の外）・ホバー（車台が揺れる）を含める。
const jobs = [["biped/tweaked", "walkAttack"], ["quad/default", "walk"], ["hover/default", "walk"]];

const bundle = await build({
  stdin: { contents: `import { renderMotion } from "./mech-render.ts"; import { assemble, toRig } from "./mech-logic.ts"; window.mech = { renderMotion, assemble, toRig };`, resolveDir: join(root, "frontend/src"), loader: "ts" },
  bundle: true, write: false, format: "iife", platform: "browser", target: "es2022",
});
const browser = await chromium.launch({ executablePath: process.env.CHROME_BIN || "/usr/bin/google-chrome" });
const page = await browser.newPage();
await page.setContent("<!doctype html><body></body>");
await page.addScriptTag({ content: bundle.outputFiles[0].text });
const result = await page.evaluate(async ({ logic, catalog, jobs }) => {
  const hue = (text) => { let h = 0; for (const c of text) h = (h * 31 + c.charCodeAt(0)) % 360; return h; };
  /** 節の絵: 角丸の本体（縁は不透明度がなめらかに落ちる）・上から下へ明るさの勾配・左上の目印。 */
  function drawSegment(width, height, key) {
    const node = document.createElement("canvas");
    node.width = width; node.height = height;
    const ctx = node.getContext("2d");
    const grad = ctx.createLinearGradient(0, 0, width, height);
    grad.addColorStop(0, `hsl(${hue(key)} 70% 70%)`); grad.addColorStop(1, `hsl(${(hue(key) + 40) % 360} 60% 35%)`);
    ctx.fillStyle = grad;
    ctx.beginPath(); ctx.roundRect(3, 3, width - 6, height - 6, Math.min(width, height) / 4); ctx.fill();
    ctx.fillStyle = "rgba(255,255,255,0.9)"; ctx.fillRect(width * 0.25, height * 0.2, Math.max(2, width * 0.1), Math.max(2, height * 0.1));
    return node;
  }
  const out = [];
  for (const [key, action] of jobs) {
    const item = logic.cases[key];
    const frame = catalog.frames.find((f) => f.id === item.frame);
    const assembly = window.mech.assemble(item.blueprint, frame, item.parts);
    const exported = window.mech.toRig(assembly, frame, item.blueprint);
    const images = {}, assets = {};
    for (const placed of assembly.placed) {
      if (assets[placed.assetId]) continue;
      const canvas = drawSegment(placed.width, placed.height, placed.assetId);
      assets[placed.assetId] = canvas.toDataURL("image/png");
      images[placed.assetId] = await new Promise((resolve) => { const image = new Image(); image.onload = () => resolve(image); image.src = assets[placed.assetId]; });
    }
    const motion = window.mech.renderMotion(assembly, exported, images, action, frame.id === "hover");
    out.push({ key, action, hover: frame.id === "hover", assets, sheet: motion.sheet.toDataURL("image/png"), width: motion.width, height: motion.height });
  }
  return out;
}, { logic, catalog, jobs });
await browser.close();
const decode = (url) => Buffer.from(url.split(",")[1], "base64");
const index = [];
for (const item of result) {
  const name = `${item.key.replace("/", "_")}_${item.action}`;
  writeFileSync(join(dir, `${name}.png`), decode(item.sheet));
  const assetFiles = {};
  for (const [id, url] of Object.entries(item.assets)) { const file = `${item.key.replace("/", "_")}__${id}.png`; writeFileSync(join(dir, file), decode(url)); assetFiles[id] = file; }
  index.push({ key: item.key, action: item.action, hover: item.hover, sheet: `${name}.png`, assets: assetFiles, width: item.width, height: item.height });
}
writeFileSync(join(dir, "index.json"), JSON.stringify(index, null, 1) + "\n");
console.log(`wrote ${index.length} sheets to ${dir}`);
