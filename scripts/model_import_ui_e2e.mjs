// 「モデル・LoRA を探して取り込む」（設定の中・src/model-import.tsx）の E2E と写し。
//
// 目的: 探す → カード → 取り込む前の確認 → 取り込み（進み具合）→ 鍵が要る（401）→ 鍵を入れて再開 → 入っているもの → 削除、
//       URL を貼って取り込む・取り消す、を 1280 と 320 で通す。英語とダークも 1 本。
// 根拠: 配布元（Civitai / Hugging Face）へは出ない。画面が呼ぶ口（/workspace-api/models/…）の応答と取り込みの進みを
//       page.route で模擬する（配布元の応答の読み取りは tests/test_model_import_ui_backend.py が httpx の模擬で確かめる）。
//       鍵の保存だけは本物の口（別 data dir の MediaForge）へ通し、値が返らないことを見る。外へ出る要求は全部止めて数える。
//
// 稼働中の Add-on（9130）と ControlDeck には触らない。別ポート・別 data dir の MediaForge を起こしておき、そこへ向ける:
//
//   env -u CONTROL_DECK_CONFIG -u CONTROL_DECK_REPO -u CIVITAI_TOKEN -u HF_TOKEN MEDIA_FORGE_DATA_DIR=<空のフォルダ> \
//     MEDIA_FORGE_MODEL_STORE_ROOT=<空のフォルダ> HF_HOME=<空のフォルダ> MEDIA_FORGE_CONTROLDECK_URL=http://127.0.0.1:9 \
//     PYTHONPATH=backend:. .venv/bin/python -m mediaforge --port 19147
//   CHROME_BIN=/usr/bin/google-chrome node scripts/model_import_ui_e2e.mjs --base http://127.0.0.1:19147/ --out <写しの置き場>
//
// playwright はリポジトリ直下の node_modules から読む。**`playwright install` はしない**（CHROME_BIN のブラウザを使う）。
import { mkdirSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const require = createRequire(join(root, "frontend/build.mjs"));
const { chromium } = require("playwright");

const arg = (name, fallback = "") => { const index = process.argv.indexOf(`--${name}`); return index >= 0 ? process.argv[index + 1] : fallback; };
const base = arg("base", "http://127.0.0.1:19147/");
const out = arg("out", join(root, "ui-e2e-shots"));
mkdirSync(out, { recursive: true });

const failures = [];
const passes = [];
const check = (name, ok, detail = "") => { (ok ? passes : failures).push(name + (detail ? ` — ${detail}` : "")); if (!ok) console.log("FAIL", name, detail); };
const JAPANESE = /[぀-ヿ㐀-鿿]/;
const SECRET = "e2e-KEY-0123456789abcdefSECRET";
const browser = await chromium.launch(process.env.CHROME_BIN ? { executablePath: process.env.CHROME_BIN } : {});
const api = (path, init) => fetch(new URL(path, base), init);
const setPrefs = (values) => api("workspace-api/preferences", { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify({ values }) });
const clearKeys = async () => { for (const name of ["civitai", "huggingface"]) await api(`workspace-api/credentials/${name}`, { method: "DELETE" }); };
// 1×1 の PNG（作例の画像の代わり）。
const PNG = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==", "base64");
const GB = 1024 ** 3;
const MB = 1024 ** 2;

/* ── 模擬の配布元とサーバー（1 つの画面につき 1 つ） ─────────────────────── */
function candidate(id, fields) {
  return {
    repo_id: `civitai/${id}`, display_name: "", author: "maker", downloads: 1000, likes: 100, last_modified: "2026-01-01T00:00:00Z",
    pipeline_tag: "text-to-image", library_name: "single-file", gated: false, license: "配布元の表記に従う", tags: [], weight_bytes: 150 * MB,
    weight_precision: "fp16", revision: String(id * 10), base_model: "SDXL 1.0", model_type: "lora", trigger_words: [], nsfw: false,
    commercial_use: "allowed", preview_images: [], page_url: `https://civitai.com/models/${id}`, already_added: false, catalog_state: null, usability: "ready",
    ...fields,
  };
}
const LORAS = [
  candidate(101, { display_name: "Pixel Hero LoRA", author: "dotsmith", trigger_words: ["pixelhero", "8bit", "sprite", "retro", "chibi"], preview_images: ["https://image.civitai.com/demo/pixel-hero.jpeg"], usability: "needs_base" }),
  candidate(102, { display_name: "Ink Sketch for a very long model name that has to wrap inside a narrow card", author: "inkworks", base_model: "Flux.1 D", commercial_use: "not_allowed", weight_bytes: 310 * MB, usability: "stored", preview_images: ["https://image.civitai.com/demo/ink.jpeg"] }),
  candidate(103, { display_name: "Z Style", author: "zlab", base_model: "ZImageTurbo", commercial_use: "check", weight_bytes: 82 * MB, usability: "manual_base", trigger_words: ["zstyle"] }),
  candidate(104, { display_name: "After Dark", author: "night", nsfw: true, gated: true, usability: "needs_base" }),
];
const CHECKPOINTS = [
  candidate(4384, { display_name: "DreamShaper XL", author: "Lykon", model_type: "checkpoint", weight_bytes: 6.5 * GB, usability: "ready", preview_images: ["https://image.civitai.com/demo/dream.jpeg"] }),
  candidate(201, { display_name: "Qwen Remix", author: "remix", model_type: "checkpoint", base_model: "Qwen", weight_bytes: 19 * GB, usability: "stored", commercial_use: "check" }),
];
const HF = [{
  ...candidate(0, { display_name: "sdxl-turbo", author: "stabilityai", model_type: "checkpoint", base_model: "", weight_bytes: 6.9 * GB, usability: "check", commercial_use: "not_allowed" }),
  repo_id: "stabilityai/sdxl-turbo", revision: "main", license: "sai-nc-community", library_name: "diffusers", page_url: "https://huggingface.co/stabilityai/sdxl-turbo",
}];
/** 本物と同じ形: 検索の行は版なしの ID、確かめたあと（resolve）と取り込んだものは版つき（civitai/<model>@<version>）。 */
const V = { 101: "civitai/101@9001", 102: "civitai/102@9001", 4384: "civitai/4384@128713" };
const same = (repoId, modelId) => modelId === repoId || modelId.startsWith(`${repoId}@`);
function resolution(repoId, fields) {
  return {
    repo_id: repoId, revision: "9001", requested_revision: "main", license: "配布元の表記に従う", license_notice: "", gated: false, pipeline_tag: "text-to-image",
    library_name: "lora", weight_count: 1, required_file_count: 0, total_bytes: 150 * MB, max_download_bytes: 32 * GB, within_download_cap: true,
    usable_for_generation: true, asset_kind: "lora", base_available: true, warnings: ["SDXL 1.0 の checkpoint に載せる LoRA です。"], source: "civitai",
    display_name: repoId, commercial_use: "allowed", base_model: "SDXL 1.0", trigger_words: [], ...fields,
  };
}

function mockServer() {
  const server = {
    searches: [], locates: [], adds: [], installs: [], cancels: [], removes: [], unlisted: [], external: [], keyBodies: [],
    keySaved: false, library: [], ops: [], sequence: 0, gateOnce: true,
  };
  const now = () => new Date(Date.now()).toISOString();
  const operation = (modelId, action, total) => {
    const op = { id: `op_${++server.sequence}`, model_id: modelId, action, state: action === "remove" ? "installing" : "downloading", bytes_total: total, bytes_done: 0,
      error_code: null, error_message: null, host_job_id: null, result: null, cancel_requested: false, created_at: now(), updated_at: now() };
    server.ops.unshift(op);
    return op;
  };
  const active = (op) => !["ready", "failed", "canceled"].includes(op.state);
  /** 問い合わせのたびに少し進める。LoRA（civitai/101）は、鍵が無いあいだ 1 度だけ 401 で止まる。 */
  const advance = () => {
    for (const op of server.ops.filter(active)) {
      if (op.cancel_requested) { op.state = "canceled"; op.error_code = "model_operation_canceled"; continue; }
      if (op.action === "remove") {
        op.state = "ready";
        const item = server.library.find((entry) => entry.model_id === op.model_id);
        if (item) { item.installed = false; item.usable = "not_installed"; }
        continue;
      }
      if (op.state === "verifying") {
        op.state = "ready";
        const item = server.library.find((entry) => entry.model_id === op.model_id);
        if (item) {
          item.installed = true;
          item.usable = item.kind === "checkpoint" ? "needs_check" : "ready";
        }
        for (const lora of server.library.filter((entry) => entry.kind === "lora")) {
          lora.fits = server.library.filter((entry) => entry.kind === "checkpoint" && entry.installed && entry.family === lora.family).map((entry) => entry.display_name);
          if (lora.installed) lora.usable = lora.fits.length ? "ready" : "needs_base";
        }
        continue;
      }
      op.bytes_done = Math.min(op.bytes_total, op.bytes_done + Math.ceil(op.bytes_total / 3));
      if (op.model_id === V[101] && !server.keySaved && server.gateOnce && op.bytes_done >= op.bytes_total / 3) {
        op.state = "failed"; op.error_code = "model_gated"; op.error_message = "model source requires authorization";
        continue;
      }
      if (op.bytes_done >= op.bytes_total) op.state = "verifying";
    }
  };
  const entry = (modelId, fields) => ({
    model_id: modelId, display_name: modelId, kind: "lora", base_model: "SDXL 1.0", family: "sdxl", trigger_words: [], installed: false, usable: "not_installed",
    size_bytes: 150 * MB, source: "civitai", license: "配布元の表記に従う", can_evaluate: false, license_acceptance_id: null, ...fields,
  });
  const json = (route, body, status = 200) => route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });

  server.install = async (context) => {
    // 外へ出る要求は全部止める。作例の画像だけ、配布元が返した URL として模擬で返す。
    await context.route((url) => !url.href.startsWith(base), async (route) => {
      const url = route.request().url();
      if (url.startsWith("https://image.civitai.com/")) return route.fulfill({ status: 200, contentType: "image/png", body: PNG });
      server.external.push(url);
      return route.abort();
    });
    await context.route("**/workspace-api/models/search", async (route) => {
      const body = route.request().postDataJSON();
      server.searches.push(body);
      if (body.query === "boom") return json(route, { detail: { code: "custom_model_source_unreachable", message: "配布元を検索できませんでした" } }, 502);
      let items = body.source === "huggingface" ? HF : body.model_type === "lora" ? LORAS : body.model_type === "checkpoint" ? CHECKPOINTS : [];
      if (body.query === "many") items = Array.from({ length: 14 }, (_, index) => candidate(900 + index, { display_name: `Many ${index + 1}` }));
      if (body.base_model) items = items.filter((item) => item.base_model === body.base_model);
      if (!body.include_mature) items = items.filter((item) => !item.nsfw || body.query === "keep-mature");
      items = items.map((item) => {
        const mine = server.library.find((value) => same(item.repo_id, value.model_id));
        return { ...item, catalog_state: mine ? (mine.installed ? "installed" : "listed") : null, already_added: Boolean(mine) };
      });
      return json(route, { items, sort: body.sort, source: body.source, model_type: body.model_type, installed_families: [] });
    });
    await context.route("**/workspace-api/models/custom", (route) => json(route, { items: server.library, management_available: true }));
    await context.route("**/workspace-api/models/custom/*", async (route) => {
      const action = new URL(route.request().url()).pathname.split("/").at(-1);
      const body = route.request().postDataJSON();
      if (action === "locate") {
        server.locates.push(body.text);
        if (/civitai\.com\/models\/4384/.test(body.text)) return json(route, { source: "civitai", repo_id: V[4384], revision: "128713" });
        return json(route, { detail: { code: "custom_model_locator_invalid", message: "URL か番号を貼ってください" } }, 422);
      }
      if (action === "resolve") {
        if (same("civitai/101", body.repo_id)) {
          return json(route, resolution(V[101], {
            display_name: "Pixel Hero LoRA", trigger_words: ["pixelhero", "8bit", "sprite", "retro", "chibi"], base_satisfied: false, base_requirement: "dependency",
            dependency: resolution(V[4384], { display_name: "DreamShaper XL", asset_kind: "checkpoint", library_name: "single-file", total_bytes: 6.5 * GB, revision: "128713" }),
          }));
        }
        if (same("civitai/4384", body.repo_id)) {
          return json(route, resolution(V[4384], { display_name: "DreamShaper XL", asset_kind: "checkpoint", library_name: "single-file", total_bytes: 6.5 * GB, revision: "128713", commercial_use: "check" }));
        }
        if (same("civitai/102", body.repo_id)) {
          return json(route, resolution(V[102], { display_name: "Ink Sketch", base_model: "Flux.1 D", base_available: false, commercial_use: "check", base_satisfied: false, base_requirement: "none" }));
        }
        return json(route, { detail: { code: "custom_model_not_found", message: "その model は見つかりませんでした" } }, 422);
      }
      if (action === "add") {
        server.adds.push(body);
        const operations = [];
        const put = (modelId, fields, total) => {
          if (!server.library.some((item) => item.model_id === modelId)) server.library.push(entry(modelId, fields));
          const current = server.library.find((item) => item.model_id === modelId);
          if (!current.installed) operations.push(operation(modelId, "install", total));
        };
        if (body.repo_id === V[101]) {
          put(V[101], { display_name: "Pixel Hero LoRA", trigger_words: ["pixelhero", "8bit", "sprite", "retro", "chibi"], default_weight: 1.0, fits: [] }, 150 * MB);
          if (body.dependency) put(body.dependency.repo_id, { display_name: "DreamShaper XL", kind: "checkpoint", size_bytes: 6.5 * GB }, 6.5 * GB);
        } else if (body.repo_id === V[4384]) {
          put(V[4384], { display_name: "DreamShaper XL", kind: "checkpoint", size_bytes: 6.5 * GB }, 6.5 * GB);
        } else if (body.repo_id === V[102]) {
          put(V[102], { display_name: "Ink Sketch", base_model: "Flux.1 D", family: "flux1d", default_weight: 1.0, fits: [] }, 310 * MB);
        }
        return json(route, { model_id: body.repo_id, operations });
      }
      if (action === "remove") {
        server.unlisted.push(body.model_id);
        server.library = server.library.filter((item) => item.model_id !== body.model_id);
        return json(route, { removed: true });
      }
      return json(route, { detail: { code: "invalid_model_action" } }, 422);
    });
    await context.route("**/workspace-api/models/operations", async (route) => {
      if (route.request().method() === "GET") {
        if (server.polls === undefined) server.polls = 0;
        server.polls += 1;
        if (!server.paused) advance();
        return json(route, { items: server.ops });
      }
      const body = route.request().postDataJSON();
      if (body.action === "install") {
        server.installs.push(body.model_id);
        const item = server.library.find((value) => value.model_id === body.model_id);
        if (!item) return json(route, { detail: { code: "model_not_found", message: "" } }, 422);
        return json(route, operation(body.model_id, "install", item.size_bytes));
      }
      if (body.action === "cancel") {
        server.cancels.push(body.operation_id);
        const op = server.ops.find((value) => value.id === body.operation_id);
        if (op) op.cancel_requested = true;
        return json(route, op ?? {});
      }
      if (body.action === "remove") {
        server.removes.push(body.model_id);
        const item = server.library.find((value) => value.model_id === body.model_id);
        return json(route, operation(body.model_id, "remove", item?.size_bytes ?? 0));
      }
      return json(route, { removed: 0 });
    });
    // 鍵は本物の口へ通す（値が返らないことを見る）。保存できたら、模擬の配布元が通すようにする。
    await context.route("**/workspace-api/credentials/*", async (route) => {
      const request = route.request();
      if (request.method() === "PUT") server.keyBodies.push(request.postData() ?? "");
      const response = await route.fetch();
      const text = await response.text();
      server.keyResponses = (server.keyResponses ?? "") + text;
      if (request.method() === "PUT" && response.ok()) server.keySaved = true;
      return route.fulfill({ response, body: text });
    });
  };
  return server;
}

async function open({ width, height, scheme = "light", locale = "ja", expert = false }) {
  await setPrefs({ expert, mode: "simple", locale: "", create_media: "image", last_view: "create" });
  await clearKeys();
  const context = await browser.newContext({ viewport: { width, height }, colorScheme: scheme, locale: locale === "en" ? "en-US" : "ja-JP", deviceScaleFactor: width < 500 ? 2 : 1 });
  const server = mockServer();
  await server.install(context);
  const page = await context.newPage();
  const errors = [];
  page.on("console", (message) => { if (message.type() === "error" && !/Failed to load resource|WebSocket|net::ERR/.test(message.text())) errors.push(message.text().slice(0, 200)); });
  page.on("pageerror", (error) => errors.push(String(error).slice(0, 300)));
  await page.goto(base, { waitUntil: "networkidle" });
  await page.waitForSelector("#app[aria-busy='false']", { timeout: 15000 });
  await page.click("[data-nav='settings'], [data-fk-settings], button[aria-label='設定'], button[aria-label='Settings']");
  await page.waitForSelector("[data-mimp]", { timeout: 10000 });
  await page.locator("[data-mimp]").scrollIntoViewIfNeeded();
  await page.waitForTimeout(300);
  return { context, page, errors, server };
}
async function fits(page, label) {
  const result = await page.evaluate(() => {
    const width = window.innerWidth;
    const wide = [...document.querySelectorAll("body *")].filter((node) => {
      const rect = node.getBoundingClientRect();
      if (!rect.width || !rect.height) return false;
      if (node.closest(".fk-purposes, .fk-tabs[data-scroll], dialog:not([open]), .table-wrap")) return false;
      return rect.right > width + 1 || rect.left < -1;
    }).slice(0, 3).map((node) => `${node.tagName.toLowerCase()}.${String(node.className).slice(0, 40)}`);
    return { overflow: document.documentElement.scrollWidth - width, wide };
  });
  check(`はみ出しなし: ${label}`, result.overflow <= 0 && result.wide.length === 0, JSON.stringify(result));
}
/** 押す的（ボタン・入力・選択・チェック・リンク・折りたたみ）が 44px 以上あるか。見えているものだけ。 */
async function targets(page, label, scope = "[data-mimp]") {
  const small = await page.evaluate((target) => {
    const found = [];
    for (const holder of document.querySelectorAll(target)) {
      for (const node of holder.querySelectorAll("button, input:not([type='checkbox']), select, summary, a[href], label.fk-check")) {
        const rect = node.getBoundingClientRect();
        if (!rect.width || !rect.height) continue;
        if (rect.height < 43.5 || rect.width < 43.5) found.push(`${node.tagName.toLowerCase()}[${(node.textContent || node.getAttribute("aria-label") || "").trim().slice(0, 14)}] ${Math.round(rect.width)}×${Math.round(rect.height)}`);
      }
    }
    return found.slice(0, 5);
  }, scope);
  check(`押す的は 44px 以上: ${label}`, small.length === 0, small.join(" / "));
}
/** 文字と背景のコントラスト比の最小値（地の色は親をたどって決める）。 */
const contrast = (page, selector) => page.evaluate((target) => {
  const parse = (value) => { const m = value.match(/rgba?\(([^)]+)\)/); if (!m) return null; const p = m[1].split(/[ ,/]+/).map(Number); return { r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1 }; };
  const lum = ({ r, g, b }) => { const f = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; }; return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b); };
  const over = (top, under) => ({ r: top.r * top.a + under.r * (1 - top.a), g: top.g * top.a + under.g * (1 - top.a), b: top.b * top.a + under.b * (1 - top.a), a: 1 });
  const canvas = document.createElement("canvas").getContext("2d");
  const toRgb = (value) => { canvas.fillStyle = "#000"; canvas.fillStyle = value; canvas.clearRect(0, 0, 1, 1); canvas.fillRect(0, 0, 1, 1); const d = canvas.getImageData(0, 0, 1, 1).data; return { r: d[0], g: d[1], b: d[2], a: d[3] / 255 }; };
  const background = (node) => {
    const layers = [];
    for (let at = node; at; at = at.parentElement) { const color = toRgb(getComputedStyle(at).backgroundColor); if (color.a > 0) { layers.push(color); if (color.a >= 1) break; } }
    let result = toRgb(getComputedStyle(document.documentElement).colorScheme.includes("dark") ? "#000" : "#fff");
    for (const layer of layers.reverse()) result = over(layer, result);
    return result;
  };
  let worst = { ratio: 99, text: "" };
  for (const node of document.querySelectorAll(target)) {
    const rect = node.getBoundingClientRect();
    if (!rect.width || !rect.height || !(node.textContent || "").trim()) continue;
    const back = background(node);
    const fore = over(toRgb(getComputedStyle(node).color), back);
    const [a, b] = [lum(fore), lum(back)].sort((x, y) => y - x);
    const ratio = (a + 0.05) / (b + 0.05);
    if (ratio < worst.ratio) worst = { ratio: Math.round(ratio * 100) / 100, text: `${node.className}: ${(node.textContent || "").trim().slice(0, 24)}` };
  }
  void parse;
  return worst;
}, selector);
async function shot(page, name, { top = false, full = true } = {}) {
  if (top) await page.evaluate(() => window.scrollTo(0, 0));
  await page.waitForTimeout(250);
  await page.screenshot({ path: join(out, `${name}.png`), fullPage: full });
}
const card = (page, id) => page.locator(`[data-mimp-card="civitai/${id}"]`);
const text = (locator) => locator.innerText();

/** 通しの流れ。width ごとに同じことを確かめ、段ごとに写しを残す。 */
async function flow(tag, viewport, { locale = "ja", scheme = "light" } = {}) {
  const en = locale === "en";
  const { context, page, errors, server } = await open({ ...viewport, locale, scheme });

  /* 1. 普段の画面に出ている（エキスパートは切）。開いただけでは配布元へ行かない。 */
  check(`${tag}: 普段の設定に「探して取り込む」が出る。以前の検索と鍵の欄は出ない`,
    (await page.locator("[data-mimp]").isVisible()) && !(await page.locator("#catalog-section").isVisible()) && !(await page.locator("#credentials-section").isVisible())
    && (await page.getAttribute("#app", "data-mode")) === "simple");
  check(`${tag}: 開いただけでは探しに行かない`, server.searches.length === 0 && (await page.locator("[data-mimp-find] .fk-empty").isVisible()));
  check(`${tag}: 配布元は Civitai と Hugging Face、種類は 4 つ`, (await page.locator("[data-mimp-find] .fk-chip").count()) === 6);
  await fits(page, `${tag} 探す（最初）`);
  await targets(page, `${tag} 探す（最初）`);
  await shot(page, `01-探す-最初-${tag}`);

  /* 2. LoRA を言葉で探す（キーボードだけで: 種類を選ぶ → 欄に打つ → Enter）。 */
  await page.locator("[data-mimp-find] .fk-chip", { hasText: "LoRA" }).focus();
  await page.keyboard.press("Enter");
  await page.focus("#mimp-query");
  await page.keyboard.type("pixel");
  await page.keyboard.press("Enter");
  await page.waitForSelector("[data-mimp-results] [data-mimp-card]");
  const search = server.searches.at(-1);
  check(`${tag}: キーボードで探せる。種類と言葉が届き、成人向けは頼まない`, search.model_type === "lora" && search.query === "pixel" && search.source === "civitai" && !search.include_mature, JSON.stringify(search));
  check(`${tag}: カードが 3 枚（成人向けの印のものは既定で出ない）`, (await page.locator("[data-mimp-card]").count()) === 3 && (await card(page, 104).count()) === 0);
  const hero = await text(card(page, 101));
  check(`${tag}: カードに名前・作者・土台の系統・大きさ`, /Pixel Hero LoRA/.test(hero) && /dotsmith/.test(hero) && /SDXL 1\.0/.test(hero) && /150/.test(hero), hero.replace(/\n/g, " | "));
  check(`${tag}: 生成画像の商用利用が一目で分かる（可・非商用の印・要確認）`,
    (await card(page, 101).locator("[data-mimp-commercial]").getAttribute("data-mimp-commercial")) === "allowed"
    && (await card(page, 102).locator("[data-mimp-commercial]").getAttribute("data-mimp-commercial")) === "not_allowed"
    && /⊘/.test(await text(card(page, 102).locator("[data-mimp-commercial]")))
    && (await card(page, 103).locator("[data-mimp-commercial]").getAttribute("data-mimp-commercial")) === "check");
  check(`${tag}: この製品での状態（土台が要る・保存だけ・土台は別に取り込む）`,
    (await card(page, 101).locator("[data-mimp-usability]").getAttribute("data-mimp-usability")) === "needs_base"
    && (await card(page, 102).locator("[data-mimp-usability]").getAttribute("data-mimp-usability")) === "stored"
    && (await card(page, 103).locator("[data-mimp-usability]").getAttribute("data-mimp-usability")) === "manual_base"
    && /Flux\.1 D/.test(await text(card(page, 102).locator("[data-mimp-usability]")))
    && /Hugging Face/.test(await text(card(page, 103).locator("[data-mimp-usability]"))));
  check(`${tag}: 起動語を出す（多いときは数で）`, /pixelhero/.test(await text(card(page, 101).locator("[data-mimp-triggers]"))) && /\+1/.test(await text(card(page, 101).locator("[data-mimp-triggers]"))) && (await card(page, 102).locator("[data-mimp-triggers]").count()) === 0);
  await page.waitForFunction(() => [...document.querySelectorAll(".mimp-card-image img")].every((image) => image.complete && image.naturalWidth > 0));
  check(`${tag}: 作例は配布元が返したものだけ（無ければ出さない）`, (await card(page, 101).locator("img").count()) === 1 && (await card(page, 103).locator("img").count()) === 0
    && (await card(page, 101).locator("img").getAttribute("src")) === "https://image.civitai.com/demo/pixel-hero.jpeg");
  await fits(page, `${tag} 候補`);
  await targets(page, `${tag} 候補`);
  await shot(page, `02-候補のカード-${tag}`);

  // 土台の系統で絞る
  await page.selectOption("#mimp-family", "Flux.1 D");
  await page.waitForFunction(() => document.querySelectorAll("[data-mimp-card]").length === 1);
  check(`${tag}: 土台の系統で絞れる`, server.searches.at(-1).base_model === "Flux.1 D" && (await card(page, 102).count()) === 1);
  await page.selectOption("#mimp-family", "");
  await page.waitForFunction(() => document.querySelectorAll("[data-mimp-card]").length === 3);

  // 探せなかったときは、理由と次の手を出す
  await page.fill("#mimp-query", "boom");
  await page.click("[data-mimp-search]");
  await page.waitForSelector("[data-mimp-search-error]");
  check(`${tag}: 探せなかったら理由と次の手を言う`, /Civitai/.test(await text(page.locator("[data-mimp-search-error]"))) && (await page.locator("[data-mimp-find] [data-mimp-key]:not(.mimp-keys *)").count()) === 0);
  await page.fill("#mimp-query", "pixel");
  await page.click("[data-mimp-search]");
  await page.waitForSelector("[data-mimp-results] [data-mimp-card]");

  /* 3. 取り込む前の確認（キーボードで開く）。土台も一緒に取り込むことと合計を見せ、承諾するまで進めない。 */
  await card(page, 101).locator("[data-mimp-import]").focus();
  await page.keyboard.press("Enter");
  await page.waitForSelector("[data-mimp-confirm] .fk-facts");
  const confirm = page.locator("[data-mimp-confirm]");
  const confirmText = await text(confirm);
  check(`${tag}: 確認に 名前・種類・土台・合計の大きさ・商用利用`, /Pixel Hero LoRA/.test(confirmText) && /LoRA/.test(confirmText) && /SDXL 1\.0/.test(confirmText) && /6\.6/.test(confirmText) && (await confirm.locator("[data-mimp-commercial]").getAttribute("data-mimp-commercial")) === "allowed", confirmText.replace(/\n/g, " | "));
  check(`${tag}: 要る土台と、一緒に落とす量を先に言う`, /DreamShaper XL/.test(await text(confirm.locator("[data-mimp-dependency]"))) && (await confirm.locator("[data-mimp-usability]").getAttribute("data-mimp-usability")) === "needs_base");
  check(`${tag}: 承諾するまで取り込めない。細かい値はエキスパートだけ`, (await page.isDisabled("[data-mimp-confirm-add]")) && (await confirm.locator("[data-mimp-detail]").count()) === 0 && (await confirm.locator("[data-mimp-page]").getAttribute("href")) === "https://civitai.com/models/101");
  await fits(page, `${tag} 確認`);
  await targets(page, `${tag} 確認`, "dialog[open]");
  await shot(page, `03-取り込む前の確認-${tag}`, { full: false });
  // Esc で閉じられる。閉じても何も始まらない。
  await page.keyboard.press("Escape");
  await page.waitForFunction(() => !document.querySelector("[data-mimp-confirm]"));
  check(`${tag}: Esc でやめられる（何も始まらない）`, server.adds.length === 0);
  await card(page, 101).locator("[data-mimp-import]").click();
  await page.waitForSelector("[data-mimp-confirm] .fk-facts");
  await page.locator("#mimp-accept").focus();
  await page.keyboard.press("Space");
  check(`${tag}: 承諾すると取り込める`, !(await page.isDisabled("[data-mimp-confirm-add]")));
  await page.click("[data-mimp-confirm-add]");

  /* 4. 進み具合と取り消し → 鍵が要る（401）→ 鍵を入れて再開。 */
  await page.waitForSelector("[data-mimp-pending-list] [data-mimp-progress]");
  const add = server.adds.at(-1);
  check(`${tag}: 取り込みは、確かめた版・承諾した条件・土台を添えて頼む`, add.repo_id === V[101] && add.revision === "9001" && add.license_acceptance === "配布元の表記に従う" && add.dependency?.repo_id === V[4384] && add.dependency?.revision === "128713", JSON.stringify(add));
  check(`${tag}: 進み具合と取り消しが出る（LoRA と土台の 2 件。カードにも進み具合）`, (await page.locator("[data-mimp-pending]").count()) === 2 && (await page.locator("[data-mimp-pending-list] [data-mimp-cancel]").count()) >= 1 && (await page.locator("[data-mimp-pending-list] .fk-track").count()) >= 1);
  await page.locator("[data-mimp-pending-list]").scrollIntoViewIfNeeded();
  await shot(page, `04-取り込み中-${tag}`, { full: false });
  const lora = page.locator(`[data-mimp-pending="${V[101]}"]`);
  await lora.locator("[data-mimp-key='civitai']").waitFor({ timeout: 15000 });
  const reason = await text(lora.locator("[data-mimp-reason]"));
  check(`${tag}: 鍵が要ると分かったら、理由とその場の鍵の欄を出す`, /Civitai/.test(reason) && (await lora.locator("input").getAttribute("type")) === "password" && (await lora.locator("input").getAttribute("autocomplete")) === "off" && (await lora.locator("[data-mimp-retry]").count()) === 0, reason);
  check(`${tag}: 鍵はまだ「未設定」`, (await lora.locator("[data-mimp-key]").getAttribute("data-configured")) === "false");
  await lora.scrollIntoViewIfNeeded();
  await fits(page, `${tag} 鍵が要る`);
  await targets(page, `${tag} 鍵が要る`);
  await shot(page, `05-鍵が要る-${tag}`, { full: false });
  // 空では保存しない
  await lora.locator("[data-mimp-key-save]").click();
  check(`${tag}: 空の鍵は送らず、その欄で知らせる`, (await lora.locator(".mimp-problem").isVisible()) && server.keyBodies.length === 0);
  await lora.locator("input").fill(SECRET);
  await lora.locator("input").press("Enter");
  await page.waitForFunction((id) => document.querySelector(`[data-mimp-pending="${id}"] [data-mimp-progress]`) || !document.querySelector(`[data-mimp-pending="${id}"]`), V[101], { timeout: 15000 });
  check(`${tag}: 鍵を保存すると、同じものを続きから取り込み直す`, server.keySaved && server.installs.at(-1) === V[101] && server.keyBodies.length === 1 && server.keyBodies[0].includes(SECRET));
  const html = await page.content();
  check(`${tag}: 鍵の値は画面にもサーバーの応答にも残らない`, !html.includes(SECRET) && !(server.keyResponses ?? "").includes(SECRET)
    && (await page.evaluate((secret) => [...document.querySelectorAll("input")].every((input) => !input.value.includes(secret)), SECRET)));
  await page.waitForFunction(() => !document.querySelector("[data-mimp-pending-list]"), null, { timeout: 30000 })
  check(`${tag}: 終わると「取り込みの状況」は消え、カードは取り込み済みになる`, (await card(page, 101).locator("[data-mimp-installed]").count()) === 1 && (await card(page, 101).locator("[data-mimp-import]").count()) === 0);
  await page.locator("[data-mimp-keys] summary").click();
  check(`${tag}: 鍵は「設定済み」とだけ出る（値は出さない・欄は空・パスワード型）`,
    (await page.locator("[data-mimp-keys] [data-mimp-key='civitai']").getAttribute("data-configured")) === "true"
    && (await page.locator("[data-mimp-keys] [data-mimp-key='huggingface']").getAttribute("data-configured")) === "false"
    && (await page.locator("#mimp-key-civitai").inputValue()) === "" && (await page.locator("#mimp-key-civitai").getAttribute("type")) === "password");
  await page.locator("[data-mimp-keys]").scrollIntoViewIfNeeded();
  await targets(page, `${tag} 鍵の欄`);
  await shot(page, `06-鍵は設定済みだけ-${tag}`, { full: false });
  await page.locator("[data-mimp-keys] summary").click();

  /* 5. URL を貼って取り込む → 取り消す → やめて一覧から外す。 */
  await page.click("[data-mimp-tab-find], .mimp .fk-tabs button >> nth=0");
  await page.fill("#mimp-query", "https://civitai.com/models/4384/dreamshaper-xl?modelVersionId=128713");
  check(`${tag}: URL を貼ると、探すのではなく確かめるになる`, /確かめる|Check/.test(await text(page.locator("[data-mimp-search]"))));
  // 土台は LoRA と一緒に入っている。先に消して、URL から入れ直す。
  server.library = server.library.filter((item) => item.model_id !== V[4384]);
  const searchesBefore = server.searches.length;
  await page.click("[data-mimp-search]");
  await page.waitForSelector(`[data-mimp-confirm="${V[4384]}"] .fk-facts`);
  check(`${tag}: 貼った URL から、検索せずに確認へ進む`, server.searches.length === searchesBefore && /4384/.test(server.locates.at(-1)) && /DreamShaper XL/.test(await text(page.locator("[data-mimp-confirm]")))
    && (await page.locator("[data-mimp-confirm] [data-mimp-page]").getAttribute("href")) === "https://civitai.com/models/4384?modelVersionId=128713");
  check(`${tag}: 商用利用が分からないときは、確かめるよう言う`, (await page.locator("[data-mimp-confirm] [data-mimp-commercial]").getAttribute("data-mimp-commercial")) === "check" && (await page.locator("[data-mimp-confirm] .fk-notice").count()) >= 1);
  await page.click("#mimp-accept");
  server.paused = true;
  await page.click("[data-mimp-confirm-add]");
  const base4384 = page.locator(`[data-mimp-pending="${V[4384]}"]`);
  await base4384.locator("[data-mimp-cancel]").waitFor();
  check(`${tag}: URL から取り込むと、貼った版で頼む`, server.adds.at(-1).repo_id === V[4384] && server.adds.at(-1).revision === "128713" && !server.adds.at(-1).dependency);
  await base4384.locator("[data-mimp-cancel]").click();
  server.paused = false;
  await base4384.locator("[data-mimp-unlist]").waitFor({ timeout: 15000 });
  check(`${tag}: 取り消せる。取り消したあとは、続きから・やめる、を選べる`, server.cancels.length === 1 && (await base4384.locator("[data-mimp-retry]").count()) === 1 && (await base4384.getAttribute("data-state")) === "canceled");
  await base4384.scrollIntoViewIfNeeded();
  await shot(page, `07-取り消したあと-${tag}`, { full: false });
  // 続きから取り込む → 終わりまで
  await base4384.locator("[data-mimp-retry]").click();
  await page.waitForFunction(() => !document.querySelector("[data-mimp-pending-list]"), null, { timeout: 30000 });
  check(`${tag}: 続きから取り込み直せる`, server.installs.at(-1) === V[4384]);

  /* 6. 保存だけのもの（まだ動かせない系統）も取り込める。 */
  await page.fill("#mimp-query", "pixel");
  await page.click("[data-mimp-search]");
  await page.waitForSelector('[data-mimp-card="civitai/102"] [data-mimp-import]');
  await card(page, 102).locator("[data-mimp-import]").click();
  await page.waitForSelector('[data-mimp-confirm="civitai/102"] .fk-facts');
  // 版を指定した確認の応答には商用利用の項目が無い（模擬も「要確認」を返す）。カードで分かっていた「非商用」を引き継ぐ。
  check(`${tag}: まだ動かせないものは「保存だけ」と言い、非商用も知らせたうえで取り込める`, (await page.locator("[data-mimp-confirm] [data-mimp-usability]").getAttribute("data-mimp-usability")) === "stored" && (await page.locator("[data-mimp-confirm] [data-mimp-commercial]").getAttribute("data-mimp-commercial")) === "not_allowed" && (await page.locator("[data-mimp-confirm] [data-mimp-triggers]").count()) === 0,
    [await page.locator("[data-mimp-confirm] [data-mimp-usability]").getAttribute("data-mimp-usability"), await page.locator("[data-mimp-confirm] [data-mimp-commercial]").getAttribute("data-mimp-commercial"), await page.locator("[data-mimp-confirm] [data-mimp-triggers]").count()].join(","));
  await shot(page, `08-保存だけの確認-${tag}`, { full: false });
  await page.click("#mimp-accept");
  await page.click("[data-mimp-confirm-add]");
  await page.waitForFunction((id) => document.querySelector(`[data-mimp-pending="${id}"]`), V[102]);
  // 保存だけの LoRA は、模擬では「入ったが動かせない」にする。
  await page.waitForFunction(() => !document.querySelector("[data-mimp-pending-list]"), null, { timeout: 30000 });
  server.library.find((item) => item.model_id === V[102]).usable = "stored";

  /* 7. 入っているもの: 種類ごと・状態・LoRA の土台と強さ → 削除。 */
  await page.locator(".mimp .fk-tabs button").nth(1).focus();
  await page.keyboard.press("Enter");
  await page.waitForSelector("[data-mimp-list] [data-mimp-item]");
  check(`${tag}: タブに件数が出る`, /3/.test(await text(page.locator(".mimp .fk-tabs button").nth(1))));
  check(`${tag}: 種類ごとに並ぶ（モデル本体 → LoRA）`, (await page.locator("[data-mimp-group]").evaluateAll((nodes) => nodes.map((node) => node.dataset.mimpGroup).join(","))) === "checkpoint,lora");
  // 模擬の一覧を読み直させる（保存だけへ変えた分）。
  await page.locator(".mimp .fk-tabs button").nth(0).click();
  await page.locator(".mimp .fk-tabs button").nth(1).click();
  const mine = page.locator(`[data-mimp-item="${V[101]}"]`);
  const mineText = await text(mine);
  check(`${tag}: LoRA は、載せられる土台・強さの既定・起動語・使える状態を出す`, /DreamShaper XL/.test(await text(mine.locator("[data-mimp-fits]"))) && /1\.0/.test(await text(mine.locator("[data-mimp-fits]"))) && /pixelhero/.test(mineText) && (await mine.getAttribute("data-usable")) === "ready", mineText.replace(/\n/g, " | "));
  check(`${tag}: モデル本体は、使う前の確認が要ることを言う`, (await page.locator(`[data-mimp-item="${V[4384]}"]`).getAttribute("data-usable")) === "needs_check" && /6\.5/.test(await text(page.locator(`[data-mimp-item="${V[4384]}"]`))));
  check(`${tag}: 系統の順に並ぶ（flux1d → sdxl）`, (await page.locator('[data-mimp-group="lora"] [data-mimp-item]').evaluateAll((nodes) => nodes.map((node) => node.dataset.mimpItem).join(","))) === `${V[102]},${V[101]}`);
  await page.locator("[data-mimp]").scrollIntoViewIfNeeded();
  await fits(page, `${tag} 入っているもの`);
  await targets(page, `${tag} 入っているもの`);
  await shot(page, `09-入っているもの-${tag}`);
  // 削除は確認つき。やめられる。
  await mine.locator("[data-mimp-remove]").focus();
  await page.keyboard.press("Enter");
  await page.waitForSelector("[data-fk-confirm]");
  await shot(page, `10-削除の確認-${tag}`, { full: false });
  await page.keyboard.press("Escape");
  await page.waitForFunction(() => !document.querySelector("[data-fk-confirm]"));
  check(`${tag}: 削除は確認つきで、やめられる`, server.removes.length === 0 && (await mine.count()) === 1);
  await mine.locator("[data-mimp-remove]").click();
  await page.click("[data-fk-confirm]");
  await page.waitForFunction((id) => !document.querySelector(`[data-mimp-item="${id}"]`), V[101], { timeout: 20000 });
  check(`${tag}: 削除すると、ファイルを消してから一覧の登録も外す`, server.removes.join() === V[101] && server.unlisted.includes(V[101]) && (await page.locator("[data-mimp-item]").count()) === 2 && (await page.locator("[data-mimp-pending-list]").count()) === 0);

  /* 候補が多いときは 12 枚ずつ。 */
  await page.locator(".mimp .fk-tabs button").nth(0).click();
  await page.fill("#mimp-query", "many");
  await page.click("[data-mimp-search]");
  await page.waitForSelector("[data-mimp-more]");
  const firstPage = await page.locator("[data-mimp-card]").count();
  await page.locator("[data-mimp-more]").scrollIntoViewIfNeeded();
  await targets(page, `${tag} さらに表示`);
  await page.click("[data-mimp-more]");
  check(`${tag}: 候補は 12 枚ずつ出し、残りの数を言う`, firstPage === 12 && (await page.locator("[data-mimp-card]").count()) === 14 && (await page.locator("[data-mimp-more]").count()) === 0 && /14/.test(await text(page.locator("[data-mimp-count]"))));

  /* 8. Hugging Face: モデル本体だけ。ライセンスの名前と非商用の印。 */
  await page.locator(".mimp .fk-tabs button").nth(0).click();
  await page.locator("[data-mimp-find] .fk-chip", { hasText: "Hugging Face" }).click();
  check(`${tag}: Hugging Face はモデル本体だけ（選べない種類は押せず、理由を言う）。土台の絞り込みは出さない`,
    (await page.locator("[data-mimp-find] .fk-chip:disabled").count()) === 3 && (await page.locator("[data-mimp-hf-note]").isVisible()) && (await page.locator("#mimp-family").count()) === 0);
  await page.fill("#mimp-query", "turbo");
  await page.click("[data-mimp-search]");
  await page.waitForSelector('[data-mimp-card="stabilityai/sdxl-turbo"]');
  const hf = page.locator('[data-mimp-card="stabilityai/sdxl-turbo"]');
  check(`${tag}: Hugging Face のカードはライセンスの名前と非商用の印を出す`, server.searches.at(-1).source === "huggingface" && server.searches.at(-1).model_type === "checkpoint" && /sai-nc-community/.test(await text(hf.locator("[data-mimp-commercial]"))) && (await hf.locator("[data-mimp-commercial]").getAttribute("data-mimp-commercial")) === "not_allowed" && (await hf.locator("[data-mimp-usability]").getAttribute("data-mimp-usability")) === "check");
  await fits(page, `${tag} Hugging Face`);
  await shot(page, `11-HuggingFace-${tag}`);

  /* 9. エキスパート: 成人向けの印のものを探す切り替えが出る（普段は無い）。 */
  check(`${tag}: 成人向けを探す切り替えは普段は出さない`, (await page.locator("#mimp-mature").count()) === 0);
  await page.click("[data-fk-expert]");
  await page.waitForSelector("#mimp-mature");
  await page.locator("[data-mimp-find] .fk-chip", { hasText: "Civitai" }).click();
  await page.locator("[data-mimp-find] .fk-chip", { hasText: "LoRA" }).click();
  await page.fill("#mimp-query", "keep-mature");
  await page.click("[data-mimp-search]");
  await page.waitForSelector("[data-mimp-count]");
  check(`${tag}: 配布元が印の付いたものを返しても、頼むまで隠し、隠した数を言う`, (await card(page, 104).count()) === 0 && /1/.test(await text(page.locator("[data-mimp-count]"))) && (await page.locator("[data-mimp-card]").count()) === 3);
  await page.click("#mimp-mature");
  await page.waitForSelector('[data-mimp-card="civitai/104"]');
  check(`${tag}: エキスパートで頼むと出る（印つき・作例なし）`, server.searches.at(-1).include_mature === true && (await card(page, 104).getAttribute("data-nsfw")) === "true" && (await card(page, 104).locator("img").count()) === 0);
  await page.click("#mimp-mature");
  await page.click("[data-fk-expert]");

  /* 言語・配色・外への要求。 */
  if (en) {
    const visible = await page.evaluate(() => document.querySelector("[data-mimp]").innerText);
    const left = visible.split("\n").filter((line) => JAPANESE.test(line)).slice(0, 4);
    check(`${tag}: 英語のとき、この画面に日本語が残らない`, left.length === 0, left.join(" | "));
  }
  if (scheme === "dark") {
    await page.fill("#mimp-query", "pixel");
    await page.click("[data-mimp-search]");
    await page.waitForSelector('[data-mimp-card="civitai/101"]');
    const body = await contrast(page, "[data-mimp] b, [data-mimp] .mimp-usability > span:last-child, [data-mimp] .fk-hint, [data-mimp] label, [data-mimp] code");
    const badges = await contrast(page, "[data-mimp] .fk-badge, [data-mimp] .fk-btn, [data-mimp] .fk-chip");
    check(`${tag}: ダークでも読める（文字 4.5 以上・印とボタン 3 以上）`, body.ratio >= 4.5 && badges.ratio >= 3, JSON.stringify({ body, badges }));
    console.log(`  コントラスト（${tag}）: 文字の最小 ${body.ratio}（${body.text}）・印とボタンの最小 ${badges.ratio}（${badges.text}）`);
    await shot(page, `12-ダーク-候補-${tag}`);
  }
  check(`${tag}: 配布元へは画面から直接つながない（作例の画像以外に外への要求なし）`, server.external.length === 0, server.external.slice(0, 3).join(" | "));
  check(`${tag}: コンソールにエラーなし`, errors.length === 0, errors.join(" | "));
  await context.close();
}

await flow("pc-ja", { width: 1280, height: 900 });
await flow("phone-ja", { width: 320, height: 720 });
await flow("pc-en-dark", { width: 1280, height: 900 }, { locale: "en", scheme: "dark" });
await flow("phone-en-dark", { width: 320, height: 720 }, { locale: "en", scheme: "dark" });

await clearKeys();
await setPrefs({ expert: false });
await browser.close();
console.log(`\n合格 ${passes.length} 件 / 不合格 ${failures.length} 件`);
for (const failure of failures) console.log(" ✗", failure);
console.log(`写し: ${out}`);
process.exit(failures.length ? 1 : 0);
