// 艦船工廠の結合試験: 画面 → 本物の backend（艦船工廠の口は差し替えない）→ 偽の生成器。
// 画面の通し試験（starship_ui_e2e.mjs）は口を page.route で差し替えるので、ここで本物の契約が合うかを確かめる。
// 使い方:
//   CHROME_BIN=/usr/bin/google-chrome node scripts/starship_live_e2e.mjs [--port 19152] [--data <空のフォルダ>] [--out <写しの置き場>]
import { spawn } from "node:child_process";
import { mkdirSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const arg = (name, fallback) => { const at = process.argv.indexOf(`--${name}`); return at > 0 ? process.argv[at + 1] : fallback; };
const port = arg("port", "19152");
const data = arg("data", mkdtempSync(join(tmpdir(), "sf-live-")));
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
const server = spawn(join(root, ".venv/bin/python"), ["-m", "mediaforge", "--port", port], { cwd: root, env, stdio: ["ignore", "ignore", "pipe"] });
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

const catalog = await api("api/v1/starship/catalog");
check("本物の catalog を返す（勢力 19・種類 8・艦級 6・視点 3）", catalog.status === 200 && catalog.body?.factions?.length === 19 && catalog.body?.types?.length === 8 && catalog.body?.classes?.length === 6 && catalog.body?.views?.length === 3, JSON.stringify(catalog.body)?.slice(0, 200));

const post = (path, body) => fetch(new URL(path, base), { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body) }).then(async (response) => ({ status: response.status, body: await response.json().catch(() => null) }));
const salvage = await post("api/v1/starship/brief", { faction: "fieldwork", ship_class: "corvette", view: "side" });
check("作業機・サルベージ型が横視点の艦に使える", salvage.status === 200 && /civilian orbital recovery craft/.test(salvage.body.prompt));
const plain = await post("api/v1/starship/brief", { faction: "bio", ship_class: "cruiser", view: "side" });
const defaultType = await post("api/v1/starship/brief", { faction: "bio", type: "space_warship", ship_class: "cruiser", view: "side" });
const typed = await post("api/v1/starship/brief", { faction: "bio", type: "lander", ship_class: "cruiser", view: "side" });
const refused = await post("api/v1/starship/brief", { faction: "bio", type: "mobile_fortress", ship_class: "corvette", view: "side" });
check("本物の brief: 既定の宇宙艦と降下艇を区別する", plain.status === 200 && defaultType.status === 200 && plain.body.prompt === defaultType.body.prompt && plain.body.prompt.includes("Vessel type: a spaceship that sails only in the vacuum") && !plain.body.prompt.includes("an atmospheric descent") && typed.status === 200 && typed.body.prompt.includes("Vessel type: an atmospheric descent"));
check("本物の brief: 種類に使えない艦級は 422 ship_class_not_for_type", refused.status === 422 && JSON.stringify(refused.body).includes("ship_class_not_for_type"), JSON.stringify(refused.body));

const browser = await chromium.launch({ executablePath: process.env.CHROME_BIN || undefined });
for (const [tag, viewport] of [["PC", { width: 1280, height: 900 }], ["携帯", { width: 320, height: 700 }]]) {
  const context = await browser.newContext({ viewport, locale: "ja-JP", hasTouch: tag === "携帯" });
  const page = await context.newPage();
  const errors = [];
  page.on("pageerror", (error) => errors.push(String(error).slice(0, 300)));
  page.on("console", (message) => { if (message.type() === "error" && !/Failed to load resource|WebSocket/.test(message.text())) errors.push(message.text().slice(0, 200)); });
  await page.goto(base, { waitUntil: "networkidle" });
  await page.waitForSelector("#app[aria-busy='false']", { timeout: 15000 });
  await page.click("[data-purpose='game2d']");
  await page.click("[data-starship-open]");
  await page.waitForSelector(".sf-factions [role=radio]");
  check(`${tag}: 本物の catalog で勢力が 19 枚出る`, (await page.locator(".sf-factions [role=radio]").count()) === 19);
  await page.click(".sf-factions [data-choice='bio']");
  await page.click("[data-sf-classes-none]");
  await page.click(".sf-class[data-class='cruiser']");
  await page.click(".sf-views [data-choice='top_down']");
  await page.click("[data-sf-generate]");
  await page.waitForSelector("[data-sf-done]", { timeout: 120000 });
  const tiles = await page.locator("[data-sf-tile]").evaluateAll((nodes) => nodes.map((node) => node.dataset.state));
  check(`${tag}: 偽の生成器で艦隊が完成する`, tiles.length === 1 && tiles[0] === "succeeded", JSON.stringify(tiles) + " " + (await page.locator("[data-sf-done]").innerText()));
  const asset = await page.locator("[data-sf-tile]").first().getAttribute("data-asset");
  await page.screenshot({ path: join(out, `live-${tag}-艦隊.png`), fullPage: false });
  if (!asset) { await context.close(); continue; }
  await page.locator("[data-sf-open]").first().click();
  await page.waitForSelector("[data-sf-stage] img");
  await page.locator("[data-sf-stage] img").scrollIntoViewIfNeeded();
  const box = await page.locator("[data-sf-stage] img").boundingBox();
  const hit = await page.evaluate(([x, y]) => document.elementFromPoint(x, y)?.closest("[data-sf-stage]") !== null, [box.x + box.width / 2, box.y + box.height * 0.4]);
  check(`${tag}: 艦の絵の真ん中が他の物（下のタブなど）に隠れていない`, hit);
  await page.mouse.click(box.x + box.width / 2, box.y + box.height * 0.4);
  await page.waitForFunction(() => document.querySelectorAll("[data-sf-row]").length === 1);
  const preview = page.locator("[data-sf-motion]");
  await page.locator("[data-sf-motion-open]").click();
  check(`${tag}: 推進器が無いことを案内する`, await page.locator("[data-sf-motion-no-engines]").isVisible());
  const hull = await page.locator("[data-sf-motion-hull]").getAttribute("href");
  check(`${tag}: 元絵とプレビューが同一素材を使う`, hull === await page.locator("[data-sf-stage] img").getAttribute("src"));
  await page.locator("[data-sf-kind='engine']").click();
  await page.locator("[data-sf-add-center]").click();
  const trail = page.locator("[data-sf-motion-engine] path").first();
  await trail.waitFor();
  const idle = await trail.getAttribute("d");
  await preview.getByText("加速", { exact: true }).click();
  check(`${tag}: 加速はプレビューで長い噴射に変わる`, idle !== await trail.getAttribute("d") && await preview.getAttribute("data-mode") === "boost");
  await page.locator("[data-sf-kind='light']").click();
  await page.locator("[data-sf-add-center]").click();
  check(`${tag}: 灯火の取り付け位置をプレビューに反映する`, (await page.locator("[data-sf-motion-light]").count()) === 1);
  const effect = preview.locator(".sf-motion-trail").first();
  check(`${tag}: 初期は停止`, await effect.evaluate(node => getComputedStyle(node).animationPlayState) === "paused");
  const modifying = [];
  const watchMutations = request => { if (!["GET", "HEAD"].includes(request.method())) modifying.push(request.url()); };
  page.on("request", watchMutations);
  await page.locator("[data-sf-motion-play]").click();
  check(`${tag}: エフェクトだけが再生される`, await effect.evaluate(node => getComputedStyle(node).animationPlayState) === "running" && hull === await page.locator("[data-sf-motion-hull]").getAttribute("href"));
  await page.emulateMedia({ reducedMotion: "reduce" });
  check(`${tag}: 動きを抑える端末では静止する`, await effect.evaluate(node => getComputedStyle(node).animationName) === "none");
  await page.emulateMedia({ reducedMotion: "no-preference" });
  await page.locator("[data-sf-motion-play]").click();
  check(`${tag}: 一時停止できてプレビューがデータを書き換えない`, await effect.evaluate(node => getComputedStyle(node).animationPlayState) === "paused" && modifying.length === 0);
  page.off("request", watchMutations);
  await page.locator("[data-sf-motion-stage]").screenshot({ path: join(out, `live-${tag}-推進.png`) });
  check(`${tag}: 横にはみ出さない`, await page.evaluate(() => document.documentElement.scrollWidth === innerWidth));
  await page.locator("[data-sf-motion-open]").click();
  check(`${tag}: 閉じるとアニメーション要素が消える`, (await effect.count()) === 0);
  await page.click("[data-sf-save]");
  await page.waitForFunction(() => document.querySelector("[data-sf-save]")?.disabled === true && /保存済み/.test(document.querySelector("[data-sf-save]").textContent), null, { timeout: 30000 });
  await page.screenshot({ path: join(out, `live-${tag}-取り付け位置.png`), fullPage: false });
  const saved = await api(`api/v1/starship/hardpoints?asset_id=${encodeURIComponent(asset)}`);
  check(`${tag}: 保存した取り付け位置を本物の口で読み戻せる`, saved.status === 200 && saved.body?.hardpoints?.points?.length === 3, JSON.stringify(saved.body)?.slice(0, 300));
  const missing = await api(`api/v1/starship/hardpoints?asset_id=asset_${"0".repeat(32)}`);
  const malformed = await api("api/v1/starship/hardpoints?asset_id=no-such-asset");
  check(`${tag}: 形の違う id は 422`, malformed.status === 422, String(malformed.status));
  check(`${tag}: 無い素材は 404`, missing.status === 404, `${missing.status} ${JSON.stringify(missing.body)}`);
  await page.click("[data-sf-to-export]");
  await page.waitForSelector("[data-sf-export]");
  await page.click("[data-sf-export]");
  await page.waitForSelector("[data-sf-exported]", { timeout: 120000 });
  check(`${tag}: 本物の export が通り、書き出した数を出す`, /1 隻/.test(await page.locator("[data-sf-exported]").innerText()), await page.locator("[data-sf-exported]").innerText());
  await page.screenshot({ path: join(out, `live-${tag}-書き出し.png`), fullPage: false });
  check(`${tag}: 画面の誤りが無い`, errors.length === 0, errors.join(" | "));
  await context.close();
}
await browser.close();
console.log(`\n合格 ${passed} 件・不合格 ${failures.length} 件（写し: ${out}）`);
process.exit(failures.length ? 1 : 0);
