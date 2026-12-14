// 艦船工廠（Starship Foundry）の画面の通し試験と写し。
//
// 目的: 勢力選択 → 生成 → 取り付け位置の配置・移動・削除 → 書き出しを、1280 px と 320 px の実画面（Chrome）で通し、
//       画面が設計書 §4 の HTTP（/api/v1/starship/*）へ送る中身と、§5 の範囲に収まる取り付け位置を確かめる。
// 根拠: docs/design-starship-foundry.md §4・§5・§7・§8（320 px 幅で横にはみ出さない）。
//
// 稼働中の Add-on（9130）と ControlDeck には触らない。別ポート・別 data dir の MediaForge を自分で起こし、終わったら止める:
//
//   CHROME_BIN=/usr/bin/google-chrome node scripts/starship_ui_e2e.mjs [--port 19151] [--data <空のフォルダ>] [--out <写しの置き場>]
//   （起動済みのものへ向けるときは --base http://127.0.0.1:19151/）
//
// backend の starship の口はまだ無い前提で、Playwright の page.route で /api/v1/starship/* の応答を差し替える
// （見本のカタログは tests/fixtures/starship-catalog.json）。生成の仕事（/api/v1/jobs/sfjob-*）と絵（/api/v1/assets/sfasset-*/content）も
// 同じく差し替え、時間で「順番待ち → 実行中 → 完了 / 失敗」と進める。GPU もモデルも使わない。
// playwright はリポジトリ直下の node_modules から読む。**`playwright install` はしない**。
import { spawn } from "node:child_process";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { deflateSync } from "node:zlib";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const require = createRequire(join(root, "frontend/build.mjs"));
const { chromium } = require("playwright");
const { validateHardpoints } = await import("../frontend/src/starship-logic.ts");

const arg = (name, fallback = "") => { const index = process.argv.indexOf(`--${name}`); return index >= 0 ? process.argv[index + 1] : fallback; };
const port = arg("port", "19151");
const data = arg("data", "/tmp/claude-1000/s/443891149261/scratchpad/sf-ui");
const out = arg("out", "/tmp/claude-1000/s/443891149261/scratchpad/sf-ui-shots");
let base = arg("base");
if (port === "9130" || /:9130\b/.test(base)) { console.error("稼働中の 9130 には向けない"); process.exit(2); }
mkdirSync(out, { recursive: true });
const catalog = JSON.parse(readFileSync(join(root, "tests/fixtures/starship-catalog.json"), "utf8"));

/* ── MediaForge を起こす ─────────────────────────────────────────────── */
let server = null;
if (!base) {
  base = `http://127.0.0.1:${port}/`;
  for (const name of ["data", "models", "hf"]) mkdirSync(join(data, name), { recursive: true });
  // 全モデルを experimental にすると、実モデル無しで fake worker が動き、入口（ゲーム素材（2D））が出る（tests/conftest.py と同じ作り方）。
  const manifest = JSON.parse(readFileSync(join(root, "worker_packs/image/models.json"), "utf8"));
  for (const model of manifest.models) { model.state = "experimental"; model.measurements = null; model.measurement_confidence = "low"; }
  writeFileSync(join(data, "models.json"), JSON.stringify(manifest));
  const env = { ...process.env, MEDIA_FORGE_MODEL_MANIFEST: join(data, "models.json"), MEDIA_FORGE_DATA_DIR: join(data, "data"), MEDIA_FORGE_MODEL_STORE_ROOT: join(data, "models"), HF_HOME: join(data, "hf"), MEDIA_FORGE_CONTROLDECK_URL: "http://127.0.0.1:9", PYTHONPATH: "backend:." };
  delete env.CONTROL_DECK_CONFIG; delete env.CONTROL_DECK_REPO;
  server = spawn(join(root, ".venv/bin/python"), ["-m", "mediaforge", "--port", port], { cwd: root, env, stdio: ["ignore", "ignore", "pipe"] });
  let log = "";
  server.stderr.on("data", (chunk) => { log = (log + chunk).slice(-4000); });
  let up = false;
  for (let attempt = 0; attempt < 120 && !up; attempt += 1) {
    await new Promise((resolve) => setTimeout(resolve, 500));
    if (server.exitCode !== null) break;
    up = await fetch(new URL("api/v1/capabilities", base)).then((response) => response.ok, () => false);
  }
  if (!up) { console.error("MediaForge を起こせませんでした\n" + log); server.kill("SIGKILL"); process.exit(2); }
}
const stopServer = () => { if (server && server.exitCode === null) server.kill("SIGKILL"); };
process.on("exit", stopServer);

const failures = [];
const passes = [];
const check = (name, ok, detail = "") => { (ok ? passes : failures).push(name + (detail ? ` — ${detail}` : "")); if (!ok) console.log("FAIL", name, detail); };
const JAPANESE = /[぀-ヿ㐀-鿿]/;
const setPrefs = (values) => fetch(new URL("workspace-api/preferences", base), { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify({ values }) });

/* ── 見本の絵（PNG）: 暗い背景に、勢力の色の船体。向きは視点に合わせる ─────────── */
function crc32(buffer) { let crc = ~0; for (const byte of buffer) { crc ^= byte; for (let bit = 0; bit < 8; bit += 1) crc = (crc >>> 1) ^ (0xedb88320 & -(crc & 1)); } return ~crc >>> 0; }
function chunk(type, body) { const head = Buffer.alloc(8); head.writeUInt32BE(body.length, 0); head.write(type, 4, "ascii"); const tail = Buffer.alloc(4); tail.writeUInt32BE(crc32(Buffer.concat([head.subarray(4), body])), 0); return Buffer.concat([head, body, tail]); }
const pngCache = new Map();
function shipPng(width, height, hex, scale, vertical) {
  const key = [width, height, hex, scale, vertical].join();
  if (pngCache.has(key)) return pngCache.get(key);
  const color = [1, 3, 5].map((at) => parseInt(hex.slice(at, at + 2), 16));
  const raw = Buffer.alloc((width * 3 + 1) * height);
  for (let y = 0; y < height; y += 1) for (let x = 0; x < width; x += 1) {
    const at = y * (width * 3 + 1) + 1 + x * 3;
    // 船体: 艦首（右、真上の視点では上）へ細くなる形。
    const u = vertical ? 1 - y / height : x / width, v = Math.abs((vertical ? x / width : y / height) - 0.5);
    const from = 0.5 - scale * 0.42, to = 0.5 + scale * 0.42;
    const half = u < from || u > to ? 0 : 0.11 * scale * (1 - ((u - from) / (to - from)) ** 2.2) + 0.012;
    const inside = v < half;
    const shade = inside ? 0.75 + 0.25 * Math.sin(u * 60) * (v < half * 0.4 ? 1 : 0.3) : 0;
    raw[at] = inside ? color[0] * shade : 26; raw[at + 1] = inside ? color[1] * shade : 29; raw[at + 2] = inside ? color[2] * shade : 36;
  }
  const head = Buffer.alloc(13); head.writeUInt32BE(width, 0); head.writeUInt32BE(height, 4); head[8] = 8; head[9] = 2;
  const png = Buffer.concat([Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]), chunk("IHDR", head), chunk("IDAT", deflateSync(raw)), chunk("IEND", Buffer.alloc(0))]);
  pngCache.set(key, png);
  return png;
}

/* ── 差し替える backend（§4 の HTTP の形）────────────────────────────── */
function mockBackend() {
  const calls = { catalog: 0, brief: [], fleet: [], hardpoints: [], export: [] };
  const jobs = new Map();
  let sequence = 0;
  const settings = { failIndex: null, speed: 1 };
  const jobState = (job) => {
    const age = (Date.now() - job.createdAt) * settings.speed;
    const startAt = 500 + job.order * 700, endAt = startAt + 1400;
    const body = { id: job.id, phase: null, progress: 0, request: { operation: "image.generate", intent: job.prompt }, asset_ids: [], error: null, record_state: "ok", created_at: new Date(job.createdAt).toISOString(), updated_at: new Date().toISOString() };
    if (job.canceled) return { ...body, status: "canceled" };
    if (age < startAt) return { ...body, status: "queued" };
    if (age < endAt) return { ...body, status: "running", phase: "generating", progress: Math.round(((age - startAt) / (endAt - startAt)) * 100) / 100 };
    if (job.fails) return { ...body, status: "failed", progress: 0, error: { code: "resource_wait_expired", message: "" } };
    return { ...body, status: "succeeded", progress: 1, asset_ids: [`sfasset-${job.id}`] };
  };
  async function install(context) {
    await context.route("**/api/v1/starship/**", async (route) => {
      const request = route.request();
      const name = new URL(request.url()).pathname.split("/").pop();
      const body = request.method() === "POST" ? request.postDataJSON() : null;
      if (name === "catalog") { calls.catalog += 1; return route.fulfill({ json: catalog }); }
      if (name === "brief") {
        calls.brief.push(body);
        const view = catalog.views.find((item) => item.id === body.view);
        return route.fulfill({ json: { prompt: `[${body.faction}] [${body.ship_class}] [${body.view}] ${catalog.common.prompt}${body.extra ? `, ${body.extra}` : ""}`, width: view.width, height: view.height } });
      }
      if (name === "fleet") {
        calls.fleet.push(body);
        if (!Array.isArray(body.classes) || body.classes.length < 1 || body.count < 1 || body.count > 4) return route.fulfill({ status: 422, json: { detail: { code: "starship_invalid_request" } } });
        const created = [];
        let order = 0;
        for (const shipClass of body.classes) for (let index = 0; index < body.count; index += 1) {
          sequence += 1;
          const id = `sfjob-${sequence}`;
          jobs.set(id, { id, shipClass, index, order: order++, faction: body.faction, view: body.view, createdAt: Date.now(), prompt: `${body.faction} ${shipClass}`, fails: settings.failIndex === created.length, canceled: false });
          created.push({ job_id: id, ship_class: shipClass, index });
        }
        settings.failIndex = null; // 作り直しは成功させる
        return route.fulfill({ json: { batch_id: `sfbatch-${sequence}`, jobs: created } });
      }
      if (name === "hardpoints") { calls.hardpoints.push(body); return route.fulfill({ json: body.doc }); }
      if (name === "export") {
        calls.export.push(body);
        return route.fulfill({ json: { items: body.items.map((item) => ({ asset_id: item.asset_id, outputs: [{ kind: "png", asset_id: `${item.asset_id}-png` }, ...(item.hardpoints ? [{ kind: "json", asset_id: `${item.asset_id}-json` }] : [])] })) } });
      }
      return route.fulfill({ status: 404, json: { detail: { code: "not_found" } } });
    });
    await context.route("**/api/v1/jobs/sfjob-*", async (route) => {
      const job = jobs.get(new URL(route.request().url()).pathname.split("/").pop());
      if (!job) return route.fulfill({ status: 404, json: { detail: { code: "job_not_found" } } });
      if (route.request().method() === "DELETE") job.canceled = true;
      return route.fulfill({ json: jobState(job) });
    });
    await context.route("**/api/v1/assets/sfasset-*/content", async (route) => {
      const job = jobs.get(new URL(route.request().url()).pathname.split("/").at(-2).replace("sfasset-", ""));
      const view = catalog.views.find((item) => item.id === job.view);
      const faction = catalog.factions.find((item) => item.id === job.faction);
      const scale = 0.35 + 0.65 * Math.sqrt(catalog.classes.find((item) => item.id === job.shipClass).length_m / 2400);
      return route.fulfill({ contentType: "image/png", body: shipPng(view.width, view.height, faction.palette[job.index % faction.palette.length === 2 ? 1 : 0], scale, job.view === "top_down") });
    });
  }
  return { calls, jobs, settings, install };
}

const browser = await chromium.launch({ executablePath: process.env.CHROME_BIN || undefined });

async function open({ width, height, scheme = "light", locale = "ja", mock = true }) {
  await setPrefs({ expert: false, mode: "simple", locale: "", create_media: "image", last_view: "create" });
  const context = await browser.newContext({ viewport: { width, height }, colorScheme: scheme, locale: locale === "en" ? "en-US" : "ja-JP", deviceScaleFactor: width < 500 ? 2 : 1 });
  const backend = mockBackend();
  if (mock) await backend.install(context);
  // 口が無いサーバーのまね（この版より前の MediaForge は 404 を返す）。
  else await context.route("**/api/v1/starship/**", (route) => route.fulfill({ status: 404, json: { detail: "Not Found" } }));
  const page = await context.newPage();
  const errors = [];
  page.on("console", (message) => { if (message.type() === "error" && !/Failed to load resource|WebSocket/.test(message.text())) errors.push(message.text().slice(0, 200)); });
  page.on("pageerror", (error) => errors.push(String(error).slice(0, 300)));
  await page.goto(base, { waitUntil: "networkidle" });
  await page.waitForSelector("#app[aria-busy='false']", { timeout: 15000 });
  await page.click("[data-purpose='game2d']");
  await page.click("[data-starship-open]");
  return { context, page, errors, backend };
}
async function fits(page, label) {
  const result = await page.evaluate(() => {
    const width = window.innerWidth;
    const wide = [...document.querySelectorAll("body *")].filter((node) => {
      const rect = node.getBoundingClientRect();
      if (!rect.width || !rect.height) return false;
      // 横へ送れる帯（入口・手順・拡大した絵の枠）の中身は、帯の外へ出ていなければよい。
      if (node.closest(".fk-purposes, .fk-tabs[data-scroll], .fk-track, .g2d-steps, .sf-stage-scroll, dialog:not([open])")) return false;
      return rect.right > width + 1 || rect.left < -1;
    }).slice(0, 3).map((node) => `${node.tagName.toLowerCase()}.${String(node.className).slice(0, 40)}`);
    return { overflow: document.documentElement.scrollWidth - width, wide };
  });
  check(`はみ出しなし: ${label}`, result.overflow <= 0 && result.wide.length === 0, JSON.stringify(result));
}
/** 押せるものの的が 44 px あるか（艦船工廠の中だけ）。 */
async function targets(page, label) {
  const small = await page.evaluate(() => [...document.querySelectorAll(".sf button, .sf select, .sf input:not([type=checkbox]), .sf textarea, .sf label.fk-check")].filter((node) => {
    const rect = node.getBoundingClientRect();
    if (!rect.width || !rect.height || node.closest("[hidden]")) return false;
    return rect.height < 43.5 || rect.width < 43.5;
  }).slice(0, 5).map((node) => `${node.tagName.toLowerCase()}.${String(node.className).slice(0, 30)}[${node.textContent.trim().slice(0, 12)}] ${Math.round(node.getBoundingClientRect().width)}×${Math.round(node.getBoundingClientRect().height)}`));
  check(`押す的は 44 px 以上: ${label}`, small.length === 0, small.join(" / "));
}
async function shot(page, name, { top = true, full = true } = {}) {
  if (top) await page.evaluate(() => window.scrollTo(0, 0));
  await page.waitForTimeout(250);
  await page.screenshot({ path: join(out, `${name}.png`), fullPage: full });
}
const pressed = (page, selector) => page.locator(selector).evaluateAll((nodes) => nodes.filter((node) => node.getAttribute("aria-pressed") === "true" || node.getAttribute("aria-checked") === "true").map((node) => node.dataset.class || node.dataset.choice));
/** 絵の上の座標（画像の px）を画面の座標へ。 */
async function stagePoint(page, x, y, scroll = true) {
  return page.locator("[data-sf-stage]").evaluate((node, [px, py, scroll]) => {
    const [, , width, height] = node.querySelector("svg").getAttribute("viewBox").split(" ").map(Number);
    const where = () => { const rect = node.getBoundingClientRect(); return { x: rect.left + (px / width) * rect.width, y: rect.top + (py / height) * rect.height, scale: rect.width / width }; };
    // 押す所が画面の外（下の帯の裏）にならないよう、縦の真ん中へ寄せる。
    if (scroll) window.scrollBy(0, where().y - window.innerHeight / 2);
    return where();
  }, [x, y, scroll]);
}
const rows = (page) => page.locator("[data-sf-row]").evaluateAll((nodes) => nodes.map((node) => `${node.dataset.sfRow}:${node.querySelector("span").textContent}`));
const pointOf = async (page, id) => { const text = (await rows(page)).find((row) => row.startsWith(`${id}:`)); const match = /:(\d+), (\d+) · (\d+)°/.exec(text ?? ""); return match ? { x: Number(match[1]), y: Number(match[2]), angle: Number(match[3]) } : null; };

/** 通しの流れ。幅ごとに同じことを確かめ、段ごとに写しを残す。 */
async function flow(tag, viewport) {
  const { context, page, errors, backend } = await open(viewport);
  const { calls } = backend;
  const narrow = viewport.width < 500;

  /* ① 設計 */
  await page.waitForSelector("[data-sf='design']");
  check(`${tag}: カタログは口から読む（勢力 19・艦級 6・視点 3）`, calls.catalog === 1 && (await page.locator(".sf-factions [role=radio]").count()) === 19 && (await page.locator(".sf-class").count()) === 6 && (await page.locator(".sf-views [role=radio]").count()) === 3);
  check(`${tag}: 既定値が入っている（先頭の勢力・全艦級・先頭の視点）`, (await pressed(page, ".sf-factions [role=radio]")).join() === "imperial" && (await pressed(page, ".sf-class")).length === 6 && (await pressed(page, ".sf-views [role=radio]")).join() === "three_quarter");
  check(`${tag}: そのまま押せる（「艦隊を作る」が有効）`, await page.locator("[data-sf-generate]").isEnabled());
  check(`${tag}: 「艦隊を作る」は最初の画面の中に見えている`, await page.locator("[data-sf-generate]").evaluate((node) => { const rect = node.getBoundingClientRect(); return rect.top >= 0 && rect.bottom <= window.innerHeight; }));
  check(`${tag}: 手順の帯に 4 段。いまは 1 段目`, (await page.locator(".sf-steps [data-step]").count()) === 4 && (await page.getAttribute(".sf-steps [data-step='1']", "data-state")) === "current");
  check(`${tag}: 指示文と seed は普段は出さない（名前だけ知らせる）`, (await page.locator("[data-sf-expert]").count()) === 0 && (await page.locator("[data-sf-brief]").count()) === 0);
  const hulls = await page.locator(".sf-hull svg").evaluateAll((nodes) => nodes.map((node) => node.getBoundingClientRect().width));
  check(`${tag}: 大きさの梯子（帯がコルベットから旗艦へ長くなる）`, hulls.every((value, index) => index === 0 || value > hulls[index - 1]), hulls.map(Math.round).join());
  await fits(page, `${tag} 設計`);
  await targets(page, `${tag} 設計`);
  await shot(page, `01-設計-${tag}`);
  await shot(page, `01-設計-最初の画面-${tag}`, { full: false });

  // 勢力: 押して選ぶ・矢印キーで隣へ
  await page.click(".sf-factions [data-choice='pirate']");
  await page.keyboard.press("ArrowRight");
  check(`${tag}: 勢力はキーボードの矢印で隣へ移れる`, (await pressed(page, ".sf-factions [role=radio]")).join() === "machine" && (await page.evaluate(() => document.activeElement?.dataset.choice)) === "machine");
  // 系統の絞り込み: 古代で 3 枚・選びが範囲外なら先頭へ・すべてで 19 枚へ戻る
  check(`${tag}: 系統の chip が 5 つ（すべて・人類・未来・古代・異星）`, (await page.locator("[data-sf-groups] .fk-chip").allInnerTexts()).join() === "すべて,人類,未来,古代,異星");
  await page.locator("[data-sf-groups] .fk-chip", { hasText: "古代" }).click();
  check(`${tag}: 古代で 3 枚に絞られ、外れた選びは先頭へ移る`, (await page.locator(".sf-factions [role=radio]").count()) === 3 && (await pressed(page, ".sf-factions [role=radio]")).join() === "precursor");
  await fits(page, `${tag} 古代`);
  await page.locator("[data-sf-groups] .fk-chip", { hasText: "すべて" }).click();
  check(`${tag}: すべてで 19 枚へ戻る`, (await page.locator(".sf-factions [role=radio]").count()) === 19);
  await page.click(".sf-factions [data-choice='machine']");
  // 艦の種類: 8 枚・選ぶと艦級の梯子が使えるものだけになり、視点が既定へ移る。戻すと元の指定で続けられる
  check(`${tag}: 艦の種類が 8 枚・既定は宇宙戦闘艦`, (await page.locator(".sf-types [role=radio]").count()) === 8 && (await pressed(page, ".sf-types [role=radio]")).join() === "space_warship");
  await page.click(".sf-types [data-choice='mobile_fortress']");
  check(`${tag}: 移動要塞は戦艦以上の 3 艦級・視点は横`, (await page.locator(".sf-class").count()) === 3 && (await pressed(page, ".sf-views [role=radio]")).join() === "side");
  await page.click(".sf-types [data-choice='lander']");
  check(`${tag}: 降下艦はコルベット〜巡洋艦の 3 艦級・選びは使えるものだけ`, (await page.locator(".sf-class").count()) === 3 && (await page.locator(".sf-class[data-class='corvette']").count()) === 1 && (await pressed(page, ".sf-class")).length === 3);
  await fits(page, `${tag} 降下艦`);
  await targets(page, `${tag} 種類`);
  await shot(page, `01-設計-種類-${tag}`);
  await page.click(".sf-types [data-choice='space_warship']");
  await page.click("[data-sf-classes-all]");
  check(`${tag}: 宇宙戦闘艦へ戻すと 6 艦級を選べる`, (await page.locator(".sf-class").count()) === 6 && (await pressed(page, ".sf-class")).length === 6);
  // 艦級: 全部外すと送れず、その場で知らせる
  await page.click("[data-sf-classes-none]");
  check(`${tag}: 艦級が空なら送れず、理由を出す`, (await page.locator("[data-sf-generate]").isDisabled()) && (await page.locator("[data-sf-problem]").isVisible()));
  await page.click(".sf-class[data-class='battleship']");
  await page.locator(".sf-class[data-class='corvette']").focus();
  await page.keyboard.press("Space");
  check(`${tag}: 艦級は複数選べる（キーボードでも）`, (await pressed(page, ".sf-class")).join() === "corvette,battleship");
  await page.click(".sf-views [data-choice='top_down']");
  await page.fill("#sf-extra", "red identification stripes");
  await page.locator(".sf .fk-chip", { hasText: "2 枚" }).click();
  check(`${tag}: まとめの帯に指定が出る`, /2 艦級 × 2 枚 = 4 枚/.test(await page.locator("[data-sf-summary]").innerText()), await page.locator("[data-sf-summary]").innerText());
  // エキスパート: 指示文（英語）と seed
  await page.locator(".sf [data-fk-expert-hint] button, .sf .fk-expert-hint button").first().click();
  await page.waitForSelector("[data-sf-brief]:not([data-stale])");
  const brief = await page.locator("[data-sf-brief]").innerText();
  check(`${tag}: エキスパートで指示文（英語）が見える`, /\[machine\] \[corvette\] \[top_down\].*red identification stripes/.test(brief) && !JAPANESE.test(brief), brief.slice(0, 80));
  check(`${tag}: brief へ送る中身は §4 の形`, JSON.stringify(calls.brief.at(-1)) === JSON.stringify({ faction: "machine", ship_class: "corvette", view: "top_down", extra: "red identification stripes" }), JSON.stringify(calls.brief.at(-1)));
  await page.fill("#sf-seed", "abc");
  check(`${tag}: seed の誤りは送る前に知らせる`, await page.locator("[data-sf-generate]").isDisabled());
  await page.fill("#sf-seed", "7");
  await fits(page, `${tag} 設計（エキスパート）`);
  await shot(page, `02-設計-エキスパート-${tag}`);

  /* ② 生成 → 艦隊 */
  backend.settings.failIndex = 3; // 戦艦の 2 枚目を失敗させる
  await page.click("[data-sf-generate]");
  await page.waitForSelector("[data-sf='fleet']");
  check(`${tag}: fleet へ送る中身は §4 の形`, JSON.stringify(calls.fleet[0]) === JSON.stringify({ faction: "machine", classes: ["corvette", "battleship"], view: "top_down", count: 2, seed: 7, extra: "red identification stripes" }), JSON.stringify(calls.fleet[0]));
  check(`${tag}: 艦級ごとの列に並ぶ（2 列 × 2 枚）`, (await page.locator("[data-sf-class]").evaluateAll((nodes) => nodes.map((node) => `${node.dataset.sfClass}:${node.querySelectorAll("[data-sf-tile]").length}`))).join() === "corvette:2,battleship:2");
  check(`${tag}: 待ち時間に進み具合が見える`, (await page.locator("[data-sf-progress]").isVisible()) && /4 枚中 \d 枚/.test(await page.locator("[data-sf-progress]").innerText()));
  await page.waitForSelector("[data-sf-tile][data-state='running']");
  await fits(page, `${tag} 艦隊（生成中）`);
  await shot(page, `03-艦隊-生成中-${tag}`);
  await page.waitForSelector("[data-sf-done]", { timeout: 20000 });
  check(`${tag}: 一部が失敗したら、できた数と直し方を出す`, /4 枚中 3 枚/.test(await page.locator("[data-sf-done]").innerText()) && (await page.locator("[data-sf-tile][data-state='failed']").count()) === 1);
  const failedText = await page.locator("[data-sf-tile][data-state='failed']").innerText();
  check(`${tag}: 失敗は直し方の分かる文で出す`, /GPU の順番待ちが時間切れ/.test(failedText) && /作り直す/.test(failedText), failedText.replace(/\s+/g, " "));
  await page.waitForFunction(() => document.querySelectorAll(".sf-ship img").length === 3);
  await fits(page, `${tag} 艦隊（一部失敗）`);
  await targets(page, `${tag} 艦隊`);
  await shot(page, `04-艦隊-一部失敗-${tag}`);
  await page.click("[data-sf-retry]");
  await page.waitForFunction(() => document.querySelectorAll(".sf-ship img").length === 4, null, { timeout: 20000 });
  check(`${tag}: 作り直しはその艦級だけを 1 枚頼む`, JSON.stringify(calls.fleet[1]) === JSON.stringify({ faction: "machine", classes: ["battleship"], view: "top_down", count: 1, extra: "red identification stripes" }), JSON.stringify(calls.fleet[1]));
  check(`${tag}: 全部できたら次にすることを知らせる`, /取り付け位置/.test(await page.locator("[data-sf-done]").innerText()));
  await shot(page, `05-艦隊-完成-${tag}`);

  /* ③ 取り付け位置 */
  const firstAsset = await page.locator("[data-sf-class='battleship'] [data-sf-tile]").first().getAttribute("data-asset");
  await page.locator("[data-sf-class='battleship'] [data-sf-open]").first().click();
  await page.waitForSelector("[data-sf-stage] img");
  check(`${tag}: 手順の帯は 3 段目`, (await page.getAttribute(".sf-steps [data-step='3']", "data-state")) === "current");
  check(`${tag}: 種類は 7 つ`, (await page.locator("[data-sf-kind]").count()) === 7);
  // 置く: 砲塔を 1 つ、推進器を 1 つ、灯火を 1 つ（絵は 1024×1024・艦首が上）
  let at = await stagePoint(page, 512, 400);
  await page.mouse.click(at.x, at.y);
  await page.click("[data-sf-kind='engine']");
  at = await stagePoint(page, 512, 850);
  await page.mouse.click(at.x, at.y);
  await page.click("[data-sf-kind='light']");
  at = await stagePoint(page, 300, 300);
  if (narrow) await page.touchscreen.tap(at.x, at.y).catch(() => page.mouse.click(at.x, at.y)); else await page.mouse.click(at.x, at.y);
  await page.waitForFunction(() => document.querySelectorAll("[data-sf-row]").length === 3);
  const tolerance = Math.ceil(1 / at.scale) + 1;
  const near = (point, x, y) => point && Math.abs(point.x - x) <= tolerance && Math.abs(point.y - y) <= tolerance;
  let t1 = await pointOf(page, "t1"), e1 = await pointOf(page, "e1");
  const l1 = await pointOf(page, "l1");
  check(`${tag}: 画像の上を押した所に、選んだ種類で置かれる`, near(t1, 512, 400) && near(e1, 512, 850) && near(l1, 300, 300), JSON.stringify(await rows(page)));
  check(`${tag}: 向きの既定は艦首（上）へ、推進器は艦尾（下）へ`, t1?.angle === 270 && e1?.angle === 90);
  check(`${tag}: 置いた印がそのまま選ばれ、調整の欄が出る`, (await page.getAttribute("[data-sf-selected]", "data-sf-selected")) === "l1");
  // ドラッグで動かす
  const from = await stagePoint(page, t1.x, t1.y), to = await stagePoint(page, 700, 200, false);
  await page.mouse.move(from.x, from.y);
  await page.mouse.down();
  await page.mouse.move((from.x + to.x) / 2, (from.y + to.y) / 2, { steps: 4 });
  await page.mouse.move(to.x, to.y, { steps: 4 });
  await page.mouse.up();
  t1 = await pointOf(page, "t1");
  check(`${tag}: ドラッグで動く`, near(t1, 700, 200), JSON.stringify(t1));
  check(`${tag}: ドラッグしても点は増えない`, (await page.locator("[data-sf-row]").count()) === 3);
  // 何も無い所を引きずっても（絵を送ろうとした指の動き）、点は置かれない
  const blank = await stagePoint(page, 200, 700, false);
  await page.mouse.move(blank.x, blank.y);
  await page.mouse.down();
  await page.mouse.move(blank.x + 30, blank.y - 20, { steps: 3 });
  await page.mouse.up();
  check(`${tag}: 何も無い所を引きずっても置かれない`, (await page.locator("[data-sf-row]").count()) === 3);
  // キーボードで動かす（矢印 1 px・Shift で 10 px）
  await page.locator("[data-point='t1']").focus();
  for (let n = 0; n < 3; n += 1) await page.keyboard.press("ArrowRight");
  await page.keyboard.press("Shift+ArrowDown");
  const moved = await pointOf(page, "t1");
  check(`${tag}: 矢印キーで 1 px、Shift で 10 px 動く`, moved.x === t1.x + 3 && moved.y === t1.y + 10, JSON.stringify(moved));
  // 角度・大きさ・射界
  await page.locator("#sf-angle").focus();
  await page.keyboard.press("End");
  await page.keyboard.press("ArrowLeft");
  check(`${tag}: 角度をつまみで変えられる（0〜359）`, (await pointOf(page, "t1")).angle === 358);
  check(`${tag}: 射界は砲塔・ミサイルにだけ出る`, (await page.locator("#sf-arc").count()) === 1);
  await page.locator("#sf-size").focus();
  await page.keyboard.press("Home");
  await page.click("[data-sf-row='e1']");
  check(`${tag}: 推進器には射界を出さない`, (await page.locator("#sf-arc").count()) === 0 && (await page.getAttribute("[data-sf-selected]", "data-sf-selected")) === "e1");
  // 種類の切り替え（選んだ印の種類を変える）
  await page.selectOption("#sf-point-kind", "missile");
  check(`${tag}: 置いた印の種類を変えられる（id も付け替わる）`, (await rows(page)).some((row) => row.startsWith("m1:")) && (await page.getAttribute("[data-sf-selected]", "data-sf-selected")) === "m1");
  // 削除と取り消し
  await page.locator("[data-point='l1']").focus();
  await page.keyboard.press("Delete");
  check(`${tag}: Delete で消える`, (await page.locator("[data-sf-row]").count()) === 2 && (await page.locator("[data-point='l1']").count()) === 0);
  await page.click("[data-sf-undo]");
  check(`${tag}: 取り消しで戻る`, (await page.locator("[data-sf-row]").count()) === 3 && (await page.locator("[data-point='l1']").count()) === 1);
  await page.click("[data-sf-redo]");
  check(`${tag}: やり直せる`, (await page.locator("[data-sf-row]").count()) === 2);
  await page.click("[data-sf-add-center]");
  check(`${tag}: キーボードだけでも置ける（中央に置く → その印にフォーカス）`, (await page.locator("[data-sf-row]").count()) === 3 && (await page.evaluate(() => document.activeElement?.dataset.point)) === "l1");
  await page.click("[data-sf-row-delete='l1']");
  check(`${tag}: 一覧からも消せる`, (await page.locator("[data-sf-row]").count()) === 2);
  check(`${tag}: 艦級の目安の数と比べられる`, /砲塔 1\s*目安 4〜8/.test((await page.locator("[data-sf-counts]").innerText()).replace(/\n/g, " ")), await page.locator("[data-sf-counts]").innerText());
  await fits(page, `${tag} 取り付け位置`);
  await targets(page, `${tag} 取り付け位置`);
  await page.click("[data-point='t1']");
  await shot(page, `06-取り付け位置-${tag}`);
  // 拡大しても横にはみ出さない（枠の中で送る）
  await page.locator(".sf-editor .fk-chip", { hasText: "3×" }).click();
  const zoomed = await page.locator("[data-sf-scroll]").evaluate((node) => ({ inner: node.scrollWidth, box: node.clientWidth }));
  check(`${tag}: 拡大は枠の中で送る`, zoomed.inner > zoomed.box * 2.5, JSON.stringify(zoomed));
  await fits(page, `${tag} 取り付け位置（3 倍）`);
  await shot(page, `07-取り付け位置-拡大-${tag}`);
  await page.locator(".sf-editor .fk-chip", { hasText: "1×" }).click();
  // 保存
  await page.click("[data-sf-save]");
  await page.waitForFunction(() => document.querySelector("[data-sf-save]")?.disabled === true && /保存済み/.test(document.querySelector("[data-sf-save]").textContent));
  const saved = calls.hardpoints.at(-1);
  check(`${tag}: hardpoints へ送る中身は §4・§5 の形`, saved?.asset_id === firstAsset && saved.doc.version === 1 && saved.doc.width === 1024 && saved.doc.height === 1024 && saved.doc.bow.length === 2 && validateHardpoints(saved.doc).length === 0
    && JSON.stringify(saved.doc.points.map((point) => [point.id, point.kind, Object.keys(point).sort().join()])) === JSON.stringify([["t1", "turret", "angle,arc,id,kind,size,x,y"], ["m1", "missile", "angle,arc,id,kind,size,x,y"]]), JSON.stringify(saved));
  check(`${tag}: 保存した値は画面で動かした値`, saved.doc.points[0].x === moved.x && saved.doc.points[0].y === moved.y && saved.doc.points[0].angle === 358 && saved.doc.points[0].size === 1);

  /* ④ 書き出し */
  await page.click("[data-sf-to-export]");
  await page.waitForSelector("[data-sf='fleet']");
  check(`${tag}: 艦隊の並びに取り付け位置の数が出る`, /取り付け位置 2/.test(await page.locator(`[data-sf-tile][data-asset='${firstAsset}']`).innerText()));
  await page.locator("[data-sf-class='corvette'] [data-sf-tile] .fk-check").first().click();
  check(`${tag}: 書き出す艦を選べる（1 隻外して 3 隻）`, /3 隻/.test(await page.locator("[data-sf-export]").innerText()), await page.locator("[data-sf-export]").innerText());
  await page.click("[data-sf-export]");
  await page.waitForSelector("[data-sf-exported]");
  const sent = calls.export.at(-1);
  const withDoc = sent.items.filter((item) => item.hardpoints);
  check(`${tag}: export へ送る中身は §4 の形（選んだ 3 隻・置いた艦にだけ hardpoints）`, sent.items.length === 3 && sent.items.every((item) => /^sfasset-/.test(item.asset_id)) && withDoc.length === 1 && withDoc[0].asset_id === firstAsset
    && JSON.stringify(withDoc[0].hardpoints) === JSON.stringify(saved.doc) && !("sizes" in sent) && !("formats" in sent), JSON.stringify(sent).slice(0, 300));
  check(`${tag}: 書き出した数を知らせ、ライブラリへ行ける`, /3 隻/.test(await page.locator("[data-sf-exported]").innerText()) && (await page.locator("[data-sf-library]").isVisible()));
  check(`${tag}: 手順の帯は 4 段目`, (await page.getAttribute(".sf-steps [data-step='4']", "data-state")) === "current");
  await fits(page, `${tag} 書き出し`);
  await page.locator("#sf-export").scrollIntoViewIfNeeded();
  await shot(page, `08-書き出し-${tag}`, { top: false });

  // 画面を離れて戻っても、艦隊と取り付け位置は残る
  await page.click("[data-sf-close]");
  await page.waitForSelector("[data-g2d]");
  await page.click("[data-starship-open]");
  check(`${tag}: 閉じて開き直しても艦隊が残る`, (await page.locator("[data-sf='fleet'] .sf-ship img").count()) === 4 && calls.catalog === 1);
  check(`${tag}: コンソールにエラーなし`, errors.length === 0, errors.join(" | "));
  await context.close();
}

await flow("PC-1280", { width: 1280, height: 900 });
await flow("携帯-320", { width: 320, height: 640 });

{ // 英語・ダーク: 画面の文とカタログの文が英語になり、日本語が残らない
  const { context, page, errors, backend } = await open({ width: 390, height: 844, locale: "en", scheme: "dark" });
  await page.waitForSelector("[data-sf='design']");
  const text = await page.locator(".sf").innerText();
  check("英語: 設計の画面に日本語が残らない", !JAPANESE.test(text), (text.match(/[^\n]*[぀-ヿ㐀-鿿][^\n]*/) ?? [""])[0]);
  await fits(page, "英語・ダーク 設計");
  await shot(page, "09-設計-英語ダーク-390");
  backend.settings.speed = 8;
  await page.click("[data-sf-generate]");
  await page.waitForSelector("[data-sf-done]", { timeout: 30000 });
  check("既定値のまま 1 回押すと艦隊ができる（6 艦級 × 1 枚）", backend.calls.fleet.length === 1 && JSON.stringify(backend.calls.fleet[0]) === JSON.stringify({ faction: "imperial", classes: catalog.classes.map((item) => item.id), view: "three_quarter", count: 1 }), JSON.stringify(backend.calls.fleet[0]));
  await page.waitForFunction(() => document.querySelectorAll(".sf-ship img").length === 6);
  await page.locator("[data-sf-open]").first().click();
  await page.waitForSelector("[data-sf-stage] img");
  const at = await stagePoint(page, 900, 384);
  await page.mouse.click(at.x, at.y);
  const editor = await page.locator(".sf").innerText();
  check("英語: 艦隊・取り付け位置の画面に日本語が残らない", !JAPANESE.test(editor), (editor.match(/[^\n]*[぀-ヿ㐀-鿿][^\n]*/) ?? [""])[0]);
  check("横長の絵（1344×768）: 艦首は右、砲塔の向きは 0°", /· 0°/.test((await rows(page))[0] ?? ""), JSON.stringify(await rows(page)));
  await fits(page, "英語・ダーク 取り付け位置");
  await shot(page, "10-取り付け位置-英語ダーク-390");
  check("英語・ダーク: コンソールにエラーなし", errors.length === 0, errors.join(" | "));
  await context.close();
}

{ // backend に艦船工廠が無いサーバー（404）: 直し方の分かる文を出す
  const { context, page } = await open({ width: 320, height: 640, mock: false });
  await page.waitForSelector("[data-sf-root='error']");
  check("口が無いサーバーでは、更新を案内する", /まだ入っていません/.test(await page.locator(".sf").innerText()), await page.locator(".sf").innerText());
  await fits(page, "口が無いサーバー");
  await shot(page, "11-未導入-320");
  await context.close();
}

await browser.close();
stopServer();
console.log(`\n合格 ${passes.length} 件・不合格 ${failures.length} 件（写し: ${out}）`);
for (const failure of failures) console.log("  ✗", failure);
process.exit(failures.length ? 1 : 0);
