// メカ工房の結合試験: 画面 → 本物の backend（メカ工房の口は差し替えない）→ 偽の生成器。
// 画面の通し試験（mech_workshop_ui_e2e.mjs）は口を page.route で差し替えるので、ここで本物の契約（部品の生成・継ぎ手の保存・組み立て・書き出し）が合うかを確かめる。
// 使い方:
//   CHROME_BIN=/usr/bin/google-chrome node scripts/mech_workshop_live_e2e.mjs [--port 19154] [--data <空のフォルダ>] [--out <写しの置き場>]
// 別ポート・別 data dir の MediaForge を自分で起こし、終わったら止める（稼働中の 9130 には触らない）。GPU もモデルも使わない（偽の生成器）。
import { spawn } from "node:child_process";
import { mkdirSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const arg = (name, fallback) => { const at = process.argv.indexOf(`--${name}`); return at > 0 ? process.argv[at + 1] : fallback; };
const port = arg("port", "19154");
if (port === "9130") { console.error("稼働中の 9130 には向けない"); process.exit(2); }
const data = arg("data", mkdtempSync(join(tmpdir(), "mw-live-")));
const out = arg("out", join(data, "shots"));
mkdirSync(out, { recursive: true });
const base = `http://127.0.0.1:${port}/`;

for (const name of ["data", "models", "hf"]) mkdirSync(join(data, name), { recursive: true });
// 全モデルを experimental にすると、実モデル無しで偽の生成器が動く（tests/conftest.py と同じ作り方）。
const manifest = JSON.parse(readFileSync(join(root, "worker_packs/image/models.json"), "utf8"));
for (const model of manifest.models) { model.state = "experimental"; model.measurements = null; model.measurement_confidence = "low"; }
writeFileSync(join(data, "models.json"), JSON.stringify(manifest));
const env = { ...process.env, MEDIA_FORGE_MODEL_MANIFEST: join(data, "models.json"), MEDIA_FORGE_DATA_DIR: join(data, "data"), MEDIA_FORGE_MODEL_STORE_ROOT: join(data, "models"), HF_HOME: join(data, "hf"), MEDIA_FORGE_CONTROLDECK_URL: "http://127.0.0.1:9", PYTHONPATH: "backend:." };
delete env.CONTROL_DECK_CONFIG; delete env.CONTROL_DECK_REPO;
// 目録の生成の組の土台（Klein 4B）はこの偽の環境に入っていない。manual 指定は model_unavailable で止まるのが本番の決まりなので、
// この通し試験だけ土台なし（auto）にして偽の生成器へ回す（tests/test_mech_api.py の autouse と同じ）。
const launcher = "import sys, runpy; from mediaforge import mech; mech._recipe_base = lambda cat, recipe_id: None; sys.argv = ['mediaforge', '--port', sys.argv[1]]; runpy.run_module('mediaforge', run_name='__main__')";
const server = spawn(join(root, ".venv/bin/python"), ["-c", launcher, port], { cwd: root, env, stdio: ["ignore", "ignore", "pipe"] });
let log = "";
server.stderr.on("data", (chunk) => { log = (log + chunk).slice(-6000); });
process.on("exit", () => { if (server.exitCode === null) server.kill("SIGKILL"); });
let up = false;
for (let attempt = 0; attempt < 120 && !up; attempt += 1) {
  await new Promise((resolve) => setTimeout(resolve, 500));
  if (server.exitCode !== null) break;
  up = await fetch(new URL("api/v1/capabilities", base)).then((response) => response.ok, () => false);
}
if (!up) { console.error("MediaForge を起こせませんでした\n" + log); process.exit(2); }

const failures = [];
let passed = 0;
const check = (name, ok, detail = "") => { if (ok) passed += 1; else { failures.push(`${name} ${detail}`); console.log("FAIL", name, detail); } };
const api = (path) => fetch(new URL(path, base)).then(async (response) => ({ status: response.status, body: await response.json().catch(() => null) }));
const post = (path, body) => fetch(new URL(path, base), { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body) }).then(async (response) => ({ status: response.status, body: await response.json().catch(() => null) }));

const catalog = await api("api/v1/mech/catalog");
check("本物の catalog を返す（文明 19・型 5・枠 9・部品 66）", catalog.status === 200 && catalog.body?.civilizations?.length === 19 && catalog.body?.frames?.length === 5 && catalog.body?.slots?.length === 9 && catalog.body?.parts?.length === 66, JSON.stringify(catalog.body)?.slice(0, 200));
const brief = await post("api/v1/mech/brief", { civilization: "bio", template: "arm_heavy" });
check("本物の brief: 文明の題材が入り、機体全体の文は別に返る", brief.status === 200 && /chitin/.test(brief.body.prompt) && !!brief.body.mech_prompt && !brief.body.prompt.includes(brief.body.mech_prompt), JSON.stringify(brief.body)?.slice(0, 200));
const field = await post("api/v1/mech/brief", { civilization: "fieldwork", template: "arm_standard" });
check("作業機の部品と基準絵が同じ文明から選べる", field.status === 200 && /rigid ivory panels/.test(field.body.prompt) && /exactly two distinguishable/.test(field.body.mech_prompt));
const refused = await post("api/v1/mech/brief", { civilization: "bio", template: "nope" });
check("本物の brief: 未知の部品の型は 422 unknown_part_template", refused.status === 422 && refused.body?.detail?.code === "unknown_part_template", JSON.stringify(refused.body));
check("無い部品は 404 part_not_found", (await api(`api/v1/mech/part?part_id=part_${"0".repeat(32)}`)).status === 404);

const browser = await chromium.launch({ executablePath: process.env.CHROME_BIN || undefined });
for (const [tag, viewport] of [["PC", { width: 1280, height: 900 }], ["携帯", { width: 320, height: 700 }]]) {
  await fetch(new URL("workspace-api/preferences", base), { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify({ values: { expert: false, mode: "simple", locale: "", create_media: "image", last_view: "create" } }) });
  const context = await browser.newContext({ viewport, locale: "ja-JP", hasTouch: tag === "携帯" });
  const page = await context.newPage();
  const errors = [];
  page.on("pageerror", (error) => errors.push(String(error).slice(0, 300)));
  page.on("console", (message) => { if (message.type() === "error" && !/Failed to load resource|WebSocket/.test(message.text())) errors.push(message.text().slice(0, 200)); });
  const calls = { parts: 0, part: 0, assemble: 0, export: 0 };
  page.on("request", (request) => { const path = new URL(request.url()).pathname; if (request.method() === "POST") { if (path === "/api/v1/mech/parts") calls.parts += 1; if (path === "/api/v1/mech/assemble") calls.assemble += 1; if (path === "/api/v1/mech/export") calls.export += 1; } if (path === "/api/v1/mech/part" && request.method() === "GET") calls.part += 1; });
  await page.goto(base, { waitUntil: "networkidle" });
  await page.waitForSelector("#app[aria-busy='false']", { timeout: 15000 });
  await page.click("[data-purpose='game2d']");
  await page.click("[data-mechws-open]");
  await page.waitForSelector("[data-mw='design']");
  check(`${tag}: 本物の catalog で文明 19・型 5 が出る`, (await page.locator(".mw-civilizations [role=radio]").count()) === 19 && (await page.locator(".mw-frames [role=radio]").count()) === 5);
  await page.click(".mw-civilizations [data-choice='machine']");
  await page.click("[data-mw-generate]");
  await page.waitForSelector("[data-mw='parts']");
  await page.waitForFunction(() => { const slots = [...document.querySelectorAll("[data-mw-slot]")]; return slots.length > 0 && slots.filter((s) => ["ready", "failed"].includes(s.dataset.state)).length >= 1 && !document.querySelector("[data-mw-slot][data-state='generating']"); }, null, { timeout: 120000 });
  const states = await page.locator("[data-mw-slot]").evaluateAll((nodes) => nodes.map((node) => `${node.dataset.mwSlot}:${node.dataset.state}`));
  check(`${tag}: 偽の生成器で部品が揃う（失敗なし）`, states.length > 0 && states.filter((s) => /:(failed|generating)$/.test(s)).length === 0 && states.some((s) => s.endsWith(":ready")), states.join(" "));
  check(`${tag}: 本物の parts・part を呼んだ`, calls.parts === 1 && calls.part >= 4, JSON.stringify(calls));
  await page.screenshot({ path: join(out, `live-${tag}-部品.png`), fullPage: false });
  const stock = await api("api/v1/mech/inventory?civilization=machine");
  check(`${tag}: 作った部品が在庫に出る（素材の検索）`, stock.status === 200 && stock.body.parts.length >= 4 && stock.body.parts.every((p) => p.state === "ready" && p.segments.length >= 1), JSON.stringify(stock.body)?.slice(0, 200));
  await page.waitForFunction(() => !document.querySelector("[data-mw-to-assembly]")?.disabled, null, { timeout: 30000 });
  await page.click("[data-mw-to-assembly]");
  await page.waitForSelector("[data-mw='assembly'] [data-mw-stage] image");
  const joints = await page.locator("[data-mw-joint]").count();
  check(`${tag}: 本物の部品の継ぎ手の印が出る`, joints >= 4, String(joints));
  const limb = "arm";
  await page.locator(`[data-mw-joint='${limb}.upper']`).focus();
  await page.keyboard.press("Shift+ArrowRight");
  await page.click("[data-mw-save]");
  await page.waitForFunction(() => document.querySelector("[data-mw-save]")?.disabled === true && /保存済み/.test(document.querySelector("[data-mw-save]").textContent), null, { timeout: 30000 });
  check(`${tag}: 直した継ぎ手と設計図の保存が本物の口を通る`, calls.assemble >= 1);
  const stockAfter = await api("api/v1/mech/inventory?civilization=machine");
  const arm = stockAfter.body.parts.find((p) => p.slot === "arm");
  const elbow = arm?.segments[0]?.hardpoints.points.find((p) => p.id === "elbow");
  check(`${tag}: 保存した継ぎ手を読み戻せる（版を重ねても部品は 1 件）`, stockAfter.body.parts.length === stock.body.parts.length && !!elbow, JSON.stringify(elbow));
  await page.screenshot({ path: join(out, `live-${tag}-組み立て.png`), fullPage: false });
  await page.click("[data-mw-to-motion]");
  await page.waitForFunction(() => { const node = document.querySelector("[data-mw-canvas]"); return node && node.width > 300; }, null, { timeout: 15000 });
  const ink = await page.locator("[data-mw-canvas]").evaluate((node) => { const d = node.getContext("2d").getImageData(0, 0, node.width, node.height).data; let n = 0; for (let i = 3; i < d.length; i += 4) if (d[i] > 200) n += 1; return n; });
  check(`${tag}: 本物の部品の絵で動きが描かれる`, ink > 2000, String(ink));
  await page.screenshot({ path: join(out, `live-${tag}-動き.png`), fullPage: false });
  await page.click("[data-mw-to-export]");
  await page.waitForSelector("[data-mw='export']");
  await page.click("[data-mw-export]");
  await page.waitForSelector("[data-mw-exported]", { timeout: 120000 });
  check(`${tag}: 本物の export が通り、書き出したと知らせる`, calls.export === 1);
  await page.screenshot({ path: join(out, `live-${tag}-書き出し.png`), fullPage: false });
  check(`${tag}: 画面の誤りが無い`, errors.length === 0, errors.join(" | "));
  await context.close();
}
await browser.close();
console.log(`\n合格 ${passed} 件・不合格 ${failures.length} 件（写し: ${out}）`);
process.exit(failures.length ? 1 : 0);
