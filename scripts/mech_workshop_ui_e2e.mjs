// メカ工房（Mech Workshop）の画面の通し試験と写し。
//
// 目的: 文明と型 → 部品（候補・入れ替え・ロック・作り直し）→ 組み立て（継ぎ手・描く順）→ 動き（4 動作・コマ送り・質の目安）→ 書き出し、
//       それと部品の在庫（別の文明の部品の使い回し）を、1280 px と 320 px の実画面（Chrome）で通し、画面が設計書 §7 の口へ送る中身を確かめる。
// 根拠: docs/design-mech-workshop.md §4（継ぎ手）・§5（設計図）・§7（口）・§8（画面）。
//
// 稼働中の Add-on（9130）と ControlDeck には触らない。別ポート・別 data dir の MediaForge を自分で起こし、終わったら止める:
//
//   CHROME_BIN=/usr/bin/google-chrome node scripts/mech_workshop_ui_e2e.mjs [--port 19153] [--data <空のフォルダ>] [--out <写しの置き場>]
//
// backend の mech の口はまだ無いので、Playwright の page.route で /api/v1/mech/* の応答を差し替える（目録は同梱の creative/parts.json と
// creative/civilizations.json をそのまま使う）。生成の仕事（/api/v1/jobs/mwjob-*）と絵（/api/v1/assets/mwasset-*/content）も差し替え、
// 部品の絵は目録の継ぎ手に合わせて描いた見本（文明の配色の透過 PNG）。GPU もモデルも使わない。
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
const { templateRecord, validateSegment } = await import("../frontend/src/mech-logic.ts");
const { parseRig } = await import("../frontend/src/game2d-rig.ts");

const arg = (name, fallback = "") => { const index = process.argv.indexOf(`--${name}`); return index >= 0 ? process.argv[index + 1] : fallback; };
const port = arg("port", "19153");
const data = arg("data", "/tmp/claude-1000/s/443891149261/scratchpad/mech-ws-ui");
const out = arg("out", "/tmp/claude-1000/s/443891149261/scratchpad/mech-ws-shots");
let base = arg("base");
if (port === "9130" || /:9130\b/.test(base)) { console.error("稼働中の 9130 には向けない"); process.exit(2); }
mkdirSync(out, { recursive: true });
const civilizations = JSON.parse(readFileSync(join(root, "creative/civilizations.json"), "utf8")).civilizations;
const catalog = { ...JSON.parse(readFileSync(join(root, "creative/parts.json"), "utf8")), civilizations: civilizations.map(({ id, group, label, doctrine, palette, emissive }) => ({ id, group, label, doctrine, palette, emissive })) };
const templateOf = (id) => catalog.parts.find((part) => part.id === id);

/* ── MediaForge を起こす（艦船工廠の通し試験と同じ作り）──────────────── */
let server = null;
if (!base) {
  base = `http://127.0.0.1:${port}/`;
  for (const name of ["data", "models", "hf"]) mkdirSync(join(data, name), { recursive: true });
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

/* ── 見本の部品の絵（透過 PNG）: 目録の継ぎ手の位置に関節の円、発光の部位に光を描く ───── */
function crc32(buffer) { let crc = ~0; for (const byte of buffer) { crc ^= byte; for (let bit = 0; bit < 8; bit += 1) crc = (crc >>> 1) ^ (0xedb88320 & -(crc & 1)); } return ~crc >>> 0; }
function chunk(type, body) { const head = Buffer.alloc(8); head.writeUInt32BE(body.length, 0); head.write(type, 4, "ascii"); const tail = Buffer.alloc(4); tail.writeUInt32BE(crc32(Buffer.concat([head.subarray(4), body])), 0); return Buffer.concat([head, body, tail]); }
const rgb = (hex) => [1, 3, 5].map((at) => parseInt(hex.slice(at, at + 2), 16));
const pngCache = new Map();
function partPng(template, segment, civilization, seed) {
  const key = [template.id, segment.id, civilization.id, seed].join();
  if (pngCache.has(key)) return pngCache.get(key);
  const { width: w, height: h } = segment, family = template.family, slot = template.slot;
  const main = rgb(civilization.palette[0]), accent = rgb(civilization.palette[1]), dark = rgb(civilization.palette[2]), glow = rgb(civilization.emissive ?? "#ffffff");
  const shell = family === "bio" ? main.map((value, index) => Math.round(value * 0.6 + accent[index] * 0.4)) : main;
  const jitter = ((seed * 9301 + 49297) % 233280) / 233280;
  const cut = { simple: 0, standard: 0.16, heavy: 0.1, bio: 0.5, advanced: 0.3, experimental: 0.22 }[family] ?? 0.15;
  // 形: [試す関数, 色]。後のものが上。
  const shapes = [];
  const box = (x0, y0, x1, y1, color, c = cut) => shapes.push([(u, v) => {
    if (u < x0 || u > x1 || v < y0 || v > y1) return false;
    const du = Math.min(u - x0, x1 - u) * w, dv = Math.min(v - y0, y1 - v) * h, r = c * Math.min((x1 - x0) * w, (y1 - y0) * h) * 0.5;
    if (family === "bio" && c > 0.4) { const a = (u - (x0 + x1) / 2) / ((x1 - x0) / 2), b = (v - (y0 + y1) / 2) / ((y1 - y0) / 2); return a * a * a * a + b * b * b * b <= 1; }
    return du + dv >= r;
  }, color]);
  const disc = (cx, cy, radius, color) => shapes.push([(u, v) => Math.hypot(u * w - cx, v * h - cy) <= radius, color]);
  const oval = (x0, y0, x1, y1, color) => shapes.push([(u, v) => ((u - (x0 + x1) / 2) / ((x1 - x0) / 2)) ** 2 + ((v - (y0 + y1) / 2) / ((y1 - y0) / 2)) ** 2 <= 1, color]);
  const light = (id) => segment.points.find((point) => point.id === id);
  if (slot === "weapon") {
    const muzzle = segment.points.find((point) => point.kind === "light"), my = muzzle.y / h;
    if (template.variant === "melee") { box(0.04, 0.38, 0.26, 0.78, dark, 0.2); box(0.2, 0.2, 0.3, 0.95, accent, 0.1); shapes.push([(u, v) => u > 0.28 && u < 0.98 && v > 0.18 + (u - 0.28) * 0.28 && v < 0.72 - (u - 0.28) * 0.2, shell]); }
    else if (template.variant === "missile") { box(0.06, 0.08, 0.95, 0.64, shell); box(0.24, 0.6, 0.5, 0.98, dark, 0.2); for (const [cx, cy] of [[0.72, 0.2], [0.72, 0.38], [0.72, 0.54], [0.86, 0.2], [0.86, 0.38], [0.86, 0.54]]) disc(cx * w, cy * h, h * 0.065, dark); }
    else {
      const thick = template.variant === "cannon" ? 0.17 : template.variant === "optical" ? 0.09 : 0.07;
      box(0.42, my - thick, 0.97, my + thick, template.variant === "optical" ? accent : dark, 0.1);
      box(0.06, 0.12, 0.56, 0.72, shell); box(0.2, 0.66, 0.36, 0.98, dark, 0.2);
      if (template.variant === "cannon") box(0.84, my - thick - 0.07, 0.98, my + thick + 0.07, accent, 0.2);
      if (template.variant === "ballistic") box(0.4, 0.66, 0.5, 0.94, accent, 0.1);
    }
  } else if (slot === "turret") { box(0.42, 0.24, 0.98, 0.48, dark, 0.1); oval(0.06, 0.12, 0.76, 1.1, shell); box(0.12, 0.76, 0.76, 0.98, dark, 0.1); box(0.2, 0.36, 0.5, 0.62, accent); }
  else if (slot === "back") { box(0.1, 0.04, 0.96, 0.78, shell); box(0.02, 0.62, 0.36, 0.98, dark, 0.2); box(0.3, 0.14, 0.8, 0.46, accent); }
  else if (slot === "bio") {
    if (template.variant === "tail") shapes.push([(u, v) => Math.abs(v - (0.28 + (1 - u) ** 2 * 0.5)) < 0.05 + u * 0.16, shell]);
    else if (template.variant === "sac") { oval(0.04, 0.1, 0.96, 0.96, shell); oval(0.2, 0.3, 0.7, 0.8, accent); }
    else for (let n = 0; n < 5; n += 1) shapes.push([(u, v) => { const t = (0.95 - u) / 0.9, line = 0.72 - t * (0.66 - n * 0.14); return t > 0 && t < 1 && Math.abs(v - line) < 0.035 * (1.2 - t); }, n % 2 ? accent : shell]);
  } else if (slot === "special") {
    box(0.02, 0.42, 0.3, 0.58, dark, 0.1);
    if (template.variant === "resonator") { oval(0.2, 0.1, 0.96, 0.9, shell); oval(0.34, 0.24, 0.82, 0.76, [0, 0, 0, 0]); }
    else if (template.variant === "anchor") shapes.push([(u, v) => u > 0.22 && u < 0.96 && Math.abs(v - 0.5) < 0.1 + (u - 0.22) * 0.5, shell]);
    else { box(0.24, 0.04, 0.96, 0.96, dark, 0.1); box(0.36, 0.1, 0.9, 0.42, shell); box(0.36, 0.56, 0.9, 0.9, shell); }
  } else if (slot === "leg" && template.variant === "tank") { box(0.02, 0.3, 0.98, 0.98, dark, 0.7); box(0.3, 0.02, 0.7, 0.4, shell); for (let n = 0; n < 5; n += 1) disc((0.14 + n * 0.18) * w, 0.66 * h, h * 0.17, n % 2 ? shell : accent); }
  else if (slot === "leg" && template.variant === "hover") { shapes.push([(u, v) => v > 0.1 && v < 0.82 && Math.abs(u - 0.5) < 0.3 + v * 0.22, shell]); box(0.36, 0.02, 0.64, 0.3, dark, 0.2); box(0.12, 0.5, 0.88, 0.66, accent, 0.3); }
  else if (slot === "head") { box(0.08, 0.06, 0.94, 0.82, shell); box(0.3, 0.74, 0.58, 0.98, dark, 0.1); box(0.5, 0.3, 0.96, 0.54, dark, 0.3); if (family === "heavy" || family === "experimental") box(0.1, 0.0, 0.3, 0.3, accent, 0.1); }
  else if (slot === "torso") {
    box(0.06, 0.06, 0.94, 0.96, shell); box(0.5, 0.14, 0.92, 0.52, accent); box(0.12, 0.6, 0.88, 0.8, dark, 0.2);
    if (family === "heavy") { box(0.02, 0.1, 0.4, 0.44, accent, 0.1); box(0.3, 0.84, 0.72, 0.99, dark, 0.1); }
  } else if (segment.id === "foot") { box(0.02, 0.3, 0.98, 0.98, dark, 0.3); box(0.16, 0.04, 0.62, 0.6, shell); box(0.6, 0.5, 0.96, 0.9, accent, 0.3); }
  else { box(0.14, 0.02, 0.86, 0.98, shell); box(0.26, 0.3 + jitter * 0.1, 0.74, 0.7 + jitter * 0.1, accent); if (family === "heavy") box(0.04, 0.36, 0.96, 0.6, shell, 0.2); }
  if (family === "advanced") box(0.46, 0.08, 0.54, 0.92, glow, 0);
  if (family === "experimental") shapes.push([(u, v) => u > 0.2 && u < 0.8 && v > 0.42 && v < 0.56 && Math.floor((u * w + v * h) / 9) % 2 === 0, [240, 190, 40]]);
  for (const point of segment.points) if (point.kind === "socket") { disc(point.x, point.y, Math.max(7, Math.min(w, h) * 0.13), dark); disc(point.x, point.y, Math.max(3, Math.min(w, h) * 0.06), accent); }
  for (const point of segment.points) if (point.kind === "light") { disc(point.x, point.y, point.size * 0.7, glow); disc(point.x, point.y, point.size * 0.3, [255, 255, 255]); }
  void light;
  const filled = new Uint8Array(w * h), color = new Uint8Array(w * h * 3);
  for (let y = 0; y < h; y += 1) for (let x = 0; x < w; x += 1) {
    const u = (x + 0.5) / w, v = (y + 0.5) / h, at = y * w + x;
    for (const [test, tint] of shapes) if (test(u, v)) {
      if (tint.length === 4) { filled[at] = 0; continue; }
      const flat = tint === glow || tint[0] === 255;
      const shade = flat ? 1 : (1.1 - 0.3 * v) * (0.97 + jitter * 0.08) * ((y + Math.floor(jitter * 9)) % 23 === 0 || (x + 3) % 31 === 0 ? 0.8 : 1);
      filled[at] = 1; for (let c = 0; c < 3; c += 1) color[at * 3 + c] = Math.min(255, tint[c] * shade);
    }
  }
  const raw = Buffer.alloc((w * 4 + 1) * h);
  const edge = (x, y) => x < 0 || y < 0 || x >= w || y >= h || !filled[y * w + x];
  for (let y = 0; y < h; y += 1) for (let x = 0; x < w; x += 1) {
    const at = y * w + x, to = y * (w * 4 + 1) + 1 + x * 4;
    if (!filled[at]) continue;
    const rim = edge(x - 2, y) || edge(x + 2, y) || edge(x, y - 2) || edge(x, y + 2);
    raw[to] = rim ? 22 : color[at * 3]; raw[to + 1] = rim ? 22 : color[at * 3 + 1]; raw[to + 2] = rim ? 28 : color[at * 3 + 2]; raw[to + 3] = 255;
  }
  const head = Buffer.alloc(13); head.writeUInt32BE(w, 0); head.writeUInt32BE(h, 4); head[8] = 8; head[9] = 6;
  const png = Buffer.concat([Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]), chunk("IHDR", head), chunk("IDAT", deflateSync(raw)), chunk("IEND", Buffer.alloc(0))]);
  pngCache.set(key, png);
  return png;
}

/* ── 差し替える backend（設計書 §7 の HTTP の形）────────────────────── */
function mockBackend() {
  const calls = { catalog: 0, brief: [], parts: [], part: [], savePart: [], inventory: [], assemble: [], export: [] };
  const jobs = new Map(), records = new Map();
  let sequence = 0;
  const settings = { failNext: false, speed: 1 };
  const record = (template, civilization, seed, jobId) => {
    sequence += 1;
    const id = `mwpart-${sequence}`;
    const made = { ...templateRecord(templateOf(template), civilization, id, (segment) => `mwasset-${id}-${segment}`), seed, recipe: "default", job_id: jobId, created_at: new Date().toISOString() };
    records.set(id, made);
    return made;
  };
  // 在庫: 前に別の文明で作った部品（使い回しの確認用）。
  for (const [template, civilization] of [["weapon_cannon_heavy", "pirate"], ["head_bio", "hive"], ["back_advanced", "far_future"], ["arm_heavy", "dictatorship"], ["weapon_melee_bio", "hive"], ["turret_heavy", "dictatorship"]]) record(template, civilization, 7, undefined);
  const jobState = (job) => {
    const age = (Date.now() - job.createdAt) * settings.speed;
    const startAt = 300 + job.order * 260, endAt = startAt + 700;
    const body = { id: job.id, phase: null, progress: 0, request: { operation: "image.generate", intent: job.template }, asset_ids: [], error: null, record_state: "ok", created_at: new Date(job.createdAt).toISOString(), updated_at: new Date().toISOString() };
    if (job.canceled) return { ...body, status: "canceled" };
    if (age < startAt) return { ...body, status: "queued" };
    if (age < endAt) return { ...body, status: "running", phase: "generating", progress: Math.round(((age - startAt) / (endAt - startAt)) * 100) / 100 };
    if (job.fails) return { ...body, status: "failed", progress: 0, error: { code: "resource_wait_expired", message: "" } };
    return { ...body, status: "succeeded", progress: 1, asset_ids: records.get(job.part).segments.map((segment) => segment.asset_id) };
  };
  async function install(context) {
    await context.route("**/api/v1/mech/**", async (route) => {
      const request = route.request(), url = new URL(request.url());
      const name = url.pathname.split("/").pop();
      const body = request.method() === "POST" ? request.postDataJSON() : null;
      if (name === "catalog") { calls.catalog += 1; return route.fulfill({ json: catalog }); }
      if (name === "brief") { calls.brief.push(body); return route.fulfill({ json: { prompt: `[${body.civilization}] [${body.template}] ${catalog.common.prompt}${body.extra ? `, ${body.extra}` : ""}`, width: 1024, height: 1024, recipe: "default" } }); }
      if (name === "parts") {
        calls.parts.push(body);
        if (!Array.isArray(body.items) || !body.items.length || body.items.some((item) => !templateOf(item.template) || item.count < 1 || item.count > 3)) return route.fulfill({ status: 422, json: { detail: { code: "invalid_mech_request" } } });
        const created = [];
        for (const item of body.items) for (let index = 0; index < item.count; index += 1) {
          const jobId = `mwjob-${sequence + 1}`, seed = (body.seed ?? 1000 + sequence) + created.length;
          const made = record(item.template, body.civilization, seed, jobId);
          jobs.set(jobId, { id: jobId, part: made.part_id, template: item.template, order: created.length, createdAt: Date.now(), fails: settings.failNext && created.length === 1, canceled: false });
          created.push({ job_id: jobId, part_id: made.part_id, template: item.template, index, seed });
        }
        settings.failNext = false;
        return route.fulfill({ json: { batch_id: `mech_${sequence}`, jobs: created } });
      }
      if (name === "part" && request.method() === "GET") { calls.part.push(url.searchParams.get("part_id")); const found = records.get(url.searchParams.get("part_id")); return found ? route.fulfill({ json: found }) : route.fulfill({ status: 404, json: { detail: { code: "part_not_found" } } }); }
      if (name === "part") {
        calls.savePart.push(body);
        const found = records.get(body.part_id);
        for (const segment of body.segments) found.segments.find((item) => item.id === segment.id).hardpoints = segment.hardpoints;
        return route.fulfill({ json: found });
      }
      if (name === "inventory") {
        const filter = { civilization: url.searchParams.get("civilization"), slot: url.searchParams.get("slot") };
        calls.inventory.push(filter);
        const done = [...records.values()].filter((item) => !item.job_id || jobState(jobs.get(item.job_id)).status === "succeeded");
        return route.fulfill({ json: { parts: done.filter((item) => (!filter.civilization || item.civilization === filter.civilization) && (!filter.slot || item.slot === filter.slot)) } });
      }
      if (name === "assemble") { calls.assemble.push(body); return route.fulfill({ json: { blueprint: { ...body.blueprint, id: body.blueprint.id ?? "mwbp-1" }, problems: [] } }); }
      if (name === "export") { calls.export.push(body); return route.fulfill({ json: { bundle_asset_id: "mwasset-bundle", files: ["blueprint.json"] } }); }
      return route.fulfill({ status: 404, json: { detail: { code: "not_found" } } });
    });
    await context.route("**/api/v1/jobs/mwjob-*", async (route) => {
      const job = jobs.get(new URL(route.request().url()).pathname.split("/").pop());
      if (!job) return route.fulfill({ status: 404, json: { detail: { code: "job_not_found" } } });
      if (route.request().method() === "DELETE") job.canceled = true;
      return route.fulfill({ json: jobState(job) });
    });
    await context.route("**/api/v1/assets/mwasset-*/content", async (route) => {
      const [, part, segment] = /mwasset-(mwpart-\d+)-(.+)$/.exec(new URL(route.request().url()).pathname.split("/").at(-2));
      const found = records.get(part), template = templateOf(found.template);
      return route.fulfill({ contentType: "image/png", body: partPng(template, template.segments.find((item) => item.id === segment), catalog.civilizations.find((item) => item.id === found.civilization), found.seed ?? 1) });
    });
  }
  return { calls, jobs, records, settings, install };
}

const browser = await chromium.launch({ executablePath: process.env.CHROME_BIN || undefined });

async function open({ width, height, scheme = "light", locale = "ja", mock = true, expert = false }) {
  await setPrefs({ expert, mode: expert ? "expert" : "simple", locale: "", create_media: "image", last_view: "create" });
  const context = await browser.newContext({ viewport: { width, height }, colorScheme: scheme, locale: locale === "en" ? "en-US" : "ja-JP", deviceScaleFactor: width < 500 ? 2 : 1 });
  const backend = mockBackend();
  if (mock) await backend.install(context);
  else await context.route("**/api/v1/mech/**", (route) => route.fulfill({ status: 404, json: { detail: "Not Found" } }));
  const page = await context.newPage();
  const errors = [];
  page.on("console", (message) => { if (message.type() === "error" && !/Failed to load resource|WebSocket/.test(message.text())) errors.push(message.text().slice(0, 200)); });
  page.on("pageerror", (error) => errors.push(String(error).slice(0, 300)));
  await page.goto(base, { waitUntil: "networkidle" });
  await page.waitForSelector("#app[aria-busy='false']", { timeout: 15000 });
  await page.click("[data-purpose='game2d']");
  await page.click("[data-mechws-open]");
  return { context, page, errors, backend };
}
async function fits(page, label) {
  const result = await page.evaluate(() => {
    const width = window.innerWidth;
    const wide = [...document.querySelectorAll("body *")].filter((node) => {
      const rect = node.getBoundingClientRect();
      if (!rect.width || !rect.height) return false;
      // 横へ送れる帯（入口・手順・選択肢・拡大した絵の枠）の中身は、帯の外へ出ていなければよい。
      if (node.closest(".fk-purposes, .fk-tabs[data-scroll], .fk-track, .g2d-steps, .sf-stage-scroll, .sf-families, .mw-actions, .mw-view-scroll, dialog:not([open])")) return false;
      return rect.right > width + 1 || rect.left < -1;
    }).slice(0, 3).map((node) => `${node.tagName.toLowerCase()}.${String(node.className?.baseVal ?? node.className).slice(0, 40)}`);
    return { overflow: document.documentElement.scrollWidth - width, wide };
  });
  check(`はみ出しなし: ${label}`, result.overflow <= 0 && result.wide.length === 0, JSON.stringify(result));
}
/** 押せるものの的が 44 px あるか（メカ工房の中だけ）。 */
async function targets(page, label) {
  const small = await page.evaluate(() => [...document.querySelectorAll(".mw button, .mw select, .mw input:not([type=checkbox]), .mw textarea, .mw label.fk-check, .mw label.fk-switch")].filter((node) => {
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
const chosen = (page, selector) => page.locator(selector).evaluateAll((nodes) => nodes.filter((node) => node.getAttribute("aria-checked") === "true").map((node) => node.dataset.choice));
const setRange = (page, selector, value) => page.locator(selector).evaluate((node, next) => {
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(node, String(next));
  node.dispatchEvent(new Event("input", { bubbles: true }));
}, value);
const slotState = (page, id) => page.getAttribute(`[data-mw-slot='${id}']`, "data-state");
const openSlot = async (page, id) => { if ((await page.getAttribute(`[data-mw-slot='${id}'] [data-mw-slot-toggle]`, "aria-expanded")) !== "true") await page.click(`[data-mw-slot='${id}'] [data-mw-slot-toggle]`); };
const allReady = (page, ids) => page.waitForFunction((list) => list.every((id) => document.querySelector(`[data-mw-slot='${id}']`)?.dataset.state === "ready"), ids, { timeout: 30000 });
/** 再生の canvas の中身（不透明な画素の数と、中身の要約）。 */
const canvasInk = (page) => page.locator("[data-mw-canvas]").evaluate((node) => {
  const pixels = node.getContext("2d").getImageData(0, 0, node.width, node.height).data;
  let count = 0, hash = 0;
  for (let at = 3; at < pixels.length; at += 4) if (pixels[at] > 200) { count += 1; hash = (hash * 31 + pixels[at - 3] + pixels[at - 2] * 3 + at) | 0; }
  return { count, hash, width: node.width };
});
const jointPoint = async (page) => { const match = /(\d+), (\d+)/.exec(await page.locator("[data-mw-point]").innerText()); return [Number(match[1]), Number(match[2])]; };

/** 通しの流れ。幅ごとに同じことを確かめ、段ごとに写しを残す。 */
async function flow(tag, viewport, frameId) {
  const { context, page, errors, backend } = await open(viewport);
  const { calls } = backend;
  const frame = catalog.frames.find((item) => item.id === frameId);
  const own = frame.mounts.filter((mount) => !mount.mirror);
  const wanted = own.filter((mount) => mount.required || mount.default?.on).map((mount) => mount.id);

  /* ① 文明と型 */
  await page.waitForSelector("[data-mw='design']");
  check(`${tag}: 目録は口から読む（文明 19・型 5）`, calls.catalog === 1 && (await page.locator(".mw-civilizations [role=radio]").count()) === 19 && (await page.locator(".mw-frames [role=radio]").count()) === 5);
  check(`${tag}: 既定値が入っている（先頭の文明・二脚）`, (await chosen(page, ".mw-civilizations [role=radio]")).join() === "imperial" && (await chosen(page, ".mw-frames [role=radio]")).join() === "biped");
  check(`${tag}: 手順の帯に 5 段。いまは 1 段目`, (await page.locator(".sf-steps [data-step]").count()) === 5 && (await page.getAttribute(".sf-steps [data-step='1']", "data-state")) === "current");
  check(`${tag}: 「部品を作る」は最初の画面の中に見えている`, await page.locator("[data-mw-generate]").evaluate((node) => { const rect = node.getBoundingClientRect(); return rect.top >= 0 && rect.bottom <= window.innerHeight; }));
  await fits(page, `${tag} 文明と型`);
  await targets(page, `${tag} 文明と型`);
  await shot(page, `01-文明と型-${tag}`);
  await page.locator("[data-mw-groups] .fk-chip", { hasText: "異星" }).click();
  check(`${tag}: 系統で絞れる（異星 6・外れた選びは先頭へ）`, (await page.locator(".mw-civilizations [role=radio]").count()) === 6 && (await chosen(page, ".mw-civilizations [role=radio]")).join() === "bio");
  await page.locator("[data-mw-groups] .fk-chip", { hasText: "すべて" }).click();
  await page.click(".mw-civilizations [data-choice='machine']");
  await page.click(".mw-frames [data-choice='biped']");
  await page.keyboard.press("ArrowRight");
  check(`${tag}: 型はキーボードの矢印で隣へ移れる`, (await chosen(page, ".mw-frames [role=radio]")).join() === "reverse");
  await page.click(`.mw-frames [data-choice='${frameId}']`);
  check(`${tag}: まとめの帯に部品の数が出る`, new RegExp(`部品 ${wanted.length} 個`).test(await page.locator("[data-mw-summary]").innerText()), await page.locator("[data-mw-summary]").innerText());

  /* ② 部品 */
  backend.settings.failNext = true; // 2 つめの部品を失敗させる
  await page.click("[data-mw-generate]");
  await page.waitForSelector("[data-mw='parts']");
  const first = calls.parts[0];
  check(`${tag}: parts へ送る中身は §7 の形（文明・枠ごとの型と数）`, first.civilization === "machine" && JSON.stringify(Object.keys(first).sort()) === JSON.stringify(["civilization", "items"]) && first.items.length === wanted.length
    && first.items.every((item) => templateOf(item.template) && item.count === 1) && JSON.stringify(first.items.map((item) => templateOf(item.template).slot)) === JSON.stringify(wanted.map((id) => own.find((mount) => mount.id === id).slot)), JSON.stringify(first));
  check(`${tag}: 枠ごとの行が並ぶ（${own.length} 行）`, (await page.locator("[data-mw-slot]").count()) === own.length);
  await page.waitForSelector("[data-mw-slot][data-state='generating']");
  check(`${tag}: 待ち時間に進み具合が見える`, /部品 \d+ 個中 \d+ 個/.test(await page.locator("[data-mw-summary]").innerText()) && (await page.locator("[data-mw-to-assembly]").isDisabled()));
  await shot(page, `02-部品-作成中-${tag}`);
  const failedId = wanted[1];
  await page.waitForFunction((id) => document.querySelector(`[data-mw-slot='${id}']`)?.dataset.state === "failed", failedId, { timeout: 20000 });
  await allReady(page, wanted.filter((id) => id !== failedId));
  await openSlot(page, failedId);
  const failedText = await page.locator(`[data-mw-slot='${failedId}'] [data-mw-candidate]`).innerText();
  check(`${tag}: 失敗は直し方の分かる文で出し、組み立てへは進めない`, /GPU の順番待ちが時間切れ/.test(failedText) && /作り直す/.test(failedText) && (await page.locator("[data-mw-to-assembly]").isDisabled()), failedText.replace(/\s+/g, " "));
  await fits(page, `${tag} 部品（一部失敗）`);
  await shot(page, `03-部品-一部失敗-${tag}`);
  await page.click(`[data-mw-slot='${failedId}'] [data-mw-retry]`);
  await allReady(page, wanted);
  check(`${tag}: 作り直しはその枠だけを頼む`, calls.parts[1].items.length === 1 && calls.parts[1].items[0].template === first.items[1].template, JSON.stringify(calls.parts[1]));
  check(`${tag}: 部品が揃うと、組んだ姿が出て組み立てへ進める`, (await page.locator("[data-mw-preview] image").count()) >= wanted.length && (await page.locator("[data-mw-to-assembly]").isEnabled()));
  check(`${tag}: できた部品の記録を口から読む`, calls.part.length >= wanted.length);

  // 入れ替え: 型を変えて候補を足す → 前の候補へ戻す → ロック → まとめての作り直しから外れる
  const swapId = wanted.includes("weapon") ? "weapon" : "turret";
  const swapTo = swapId === "weapon" ? "weapon_optical_advanced" : "turret_advanced";
  await openSlot(page, swapId);
  check(`${tag}: 枠を開くと、系統の chip と部品の型が並ぶ`, (await page.locator(`[data-mw-slot='${swapId}'] .mw-templates [role=radio]`).count()) >= 4 && (await page.locator(`[data-mw-slot='${swapId}'] .sf-families .fk-chip`).count()) >= 3);
  await page.locator(`[data-mw-slot='${swapId}'] .sf-families .fk-chip`, { hasText: "先進" }).click();
  await page.click(`[data-mw-slot='${swapId}'] .mw-templates [data-choice='${swapTo}']`);
  await page.click(`[data-mw-slot='${swapId}'] [data-mw-slot-generate]`);
  await page.waitForFunction((id) => document.querySelectorAll(`[data-mw-slot='${id}'] [data-mw-candidate][data-state='ready']`).length === 2, swapId, { timeout: 20000 });
  const picks = await page.locator(`[data-mw-slot='${swapId}'] [data-mw-pick]`).evaluateAll((nodes) => nodes.map((node) => [node.dataset.mwPick, node.getAttribute("aria-checked")]));
  check(`${tag}: 作り直すと候補が増え、新しい候補が付く（前の候補も残る）`, picks.length === 2 && picks[0][1] === "false" && picks[1][1] === "true" && calls.parts.at(-1).items[0].template === swapTo, JSON.stringify(picks));
  await fits(page, `${tag} 部品（候補 2 つ）`);
  await targets(page, `${tag} 部品`);
  await shot(page, `04-部品-候補-${tag}`);
  await page.click(`[data-mw-slot='${swapId}'] [data-mw-pick='${picks[0][0]}']`);
  check(`${tag}: 前の候補へ入れ替えられる`, (await page.getAttribute(`[data-mw-slot='${swapId}'] [data-mw-pick='${picks[0][0]}']`, "aria-checked")) === "true");
  await page.click(`[data-mw-slot='${swapId}'] [data-mw-pick='${picks[1][0]}']`);
  await page.click(`[data-mw-slot='${swapId}'] [data-mw-slot-lock]`);
  check(`${tag}: ロックの印が行に出る`, /ロック中/.test(await page.locator(`[data-mw-slot='${swapId}'] .mw-slot-head`).innerText()));
  check(`${tag}: まとめての作り直しは、ロックした枠を数に入れない`, new RegExp(`（${wanted.length - 1} 個）`).test(await page.locator("[data-mw-regenerate]").innerText()), await page.locator("[data-mw-regenerate]").innerText());

  // 拡大の窓: 背景と倍率
  await page.click(`[data-mw-slot='${swapId}'] [data-mw-view='${picks[1][0]}']`);
  await page.waitForSelector("[data-mw-viewer] image");
  await page.locator("[data-mw-viewer] .fk-chip", { hasText: "黒" }).click();
  await page.locator("[data-mw-viewer] .fk-chip", { hasText: "4×" }).click();
  const viewer = await page.locator("[data-mw-view-scroll]").evaluate((node) => ({ bg: node.dataset.bg, inner: node.scrollWidth, box: node.clientWidth }));
  check(`${tag}: 部品を拡大して黒い背景で見られる（枠の中で送る）`, viewer.bg === "black" && viewer.inner > viewer.box * 3, JSON.stringify(viewer));
  check(`${tag}: 拡大の窓に文明・系統・継ぎ手の数が出る`, /機械知性/.test(await page.locator("[data-mw-viewer]").innerText()) && /先進/.test(await page.locator("[data-mw-viewer]").innerText()));
  await fits(page, `${tag} 拡大の窓`);
  await shot(page, `05-部品-拡大-${tag}`, { top: false, full: false });
  await page.keyboard.press("Escape");
  await page.waitForSelector("[data-mw-viewer]", { state: "detached" });

  // 任意の枠を足す（生体部品）
  await openSlot(page, "bio");
  await page.locator("[data-mw-slot='bio'] .fk-switch, [data-mw-slot='bio'] [role=switch]").first().click();
  await page.click("[data-mw-slot='bio'] [data-mw-slot-generate]");
  await allReady(page, ["bio"]);
  check(`${tag}: 任意の枠（生体部品）を足せる`, (await slotState(page, "bio")) === "ready" && templateOf(calls.parts.at(-1).items[0].template).slot === "bio");

  /* ③ 組み立て */
  await page.click("[data-mw-to-assembly]");
  await page.waitForSelector("[data-mw='assembly'] [data-mw-stage] image");
  check(`${tag}: 手順の帯は 3 段目`, (await page.getAttribute(".sf-steps [data-step='3']", "data-state")) === "current");
  const jointCount = await page.locator("[data-mw-joint]").count();
  check(`${tag}: 継ぎ手の印と一覧が同じ数だけ出る`, jointCount >= wanted.length && (await page.locator("[data-mw-row]").count()) === jointCount, String(jointCount));
  check(`${tag}: 問題が無ければ知らせを出さない`, (await page.locator("[data-mw-problems]").count()) === 0);
  const limb = frameId === "quad" ? "leg" : "arm";
  await page.click(`[data-mw-row='${limb}.upper']`);
  check(`${tag}: 一覧から継ぎ手を選べ、調整の欄が出る`, (await page.getAttribute("[data-mw-selected]", "data-mw-selected")) === `${limb}.upper` && (await page.locator("#mw-offset").count()) === 1);
  const before = await jointPoint(page);
  // ドラッグ: 受ける点が親（胴）の絵の上を動く
  await page.locator(`[data-mw-joint='${limb}.upper']`).scrollIntoViewIfNeeded();
  const marker = await page.locator(`[data-mw-joint='${limb}.upper']`).boundingBox();
  const stageBox = await page.locator("[data-mw-stage]").boundingBox();
  const perPx = stageBox.width / frame.canvas.width;
  await page.mouse.move(marker.x + marker.width / 2, marker.y + marker.height / 2);
  await page.mouse.down();
  await page.mouse.move(marker.x + marker.width / 2 + 9 * perPx, marker.y + marker.height / 2 - 3 * perPx, { steps: 3 });
  await page.mouse.move(marker.x + marker.width / 2 + 18 * perPx, marker.y + marker.height / 2 - 6 * perPx, { steps: 3 });
  await page.mouse.up();
  const dragged = await jointPoint(page);
  // 18 px（canvas）は、縮尺 0.6 の胴の絵の中では 30 px。
  check(`${tag}: 印をドラッグすると、受ける点が親の絵の中で動く`, Math.abs(dragged[0] - before[0] - 30) <= 3 && Math.abs(dragged[1] - before[1] + 10) <= 3, JSON.stringify([before, dragged]));
  await page.locator(`[data-mw-joint='${limb}.upper']`).focus();
  await page.keyboard.press("Shift+ArrowLeft");
  const keyed = await jointPoint(page);
  check(`${tag}: 矢印キー（Shift で 10 px）でも動く`, Math.abs(keyed[0] - dragged[0] + 17) <= 1 && keyed[1] === dragged[1], JSON.stringify([dragged, keyed]));
  await page.click("[data-mw-undo]");
  check(`${tag}: 取り消しで戻り、やり直せる`, JSON.stringify(await jointPoint(page)) === JSON.stringify(dragged) && (await page.locator("[data-mw-redo]").isEnabled()));
  await page.click("[data-mw-undo]");
  check(`${tag}: 1 回のドラッグは 1 回の取り消し`, JSON.stringify(await jointPoint(page)) === JSON.stringify(before));
  await page.click("[data-mw-redo]");
  // 付く点（子）: 子の絵だけがずれる
  await page.locator("[data-mw-selected] .fk-chip", { hasText: "付く点" }).click();
  const plugBefore = await jointPoint(page);
  await page.locator(`[data-mw-joint='${limb}.upper']`).focus();
  await page.keyboard.press("Shift+ArrowDown");
  const plugAfter = await jointPoint(page);
  check(`${tag}: 付く点へ切り替えると、子の部品の側の点が動く`, plugAfter[0] !== plugBefore[0] || plugAfter[1] !== plugBefore[1], JSON.stringify([plugBefore, plugAfter]));
  await page.locator("[data-mw-selected] .fk-chip", { hasText: "受ける点" }).click();
  await setRange(page, "#mw-arc", 96);
  await setRange(page, "#mw-offset", -12);
  await setRange(page, "#mw-scale", 66);
  check(`${tag}: 回転の範囲・付け根の角度・大きさを変えられる`, /±48°/.test(await page.locator(`[data-mw-row='${limb}.upper']`).innerText()) && (await page.locator("output[for='mw-scale']").innerText()) === "66%");
  // 描く順
  const orderBefore = await page.locator("[data-mw-order-item]").evaluateAll((nodes) => nodes.map((node) => node.dataset.mwOrderItem));
  await page.locator("[data-mw-order-item] [data-mw-backward]").first().click();
  const orderAfter = await page.locator("[data-mw-order-item]").evaluateAll((nodes) => nodes.map((node) => node.dataset.mwOrderItem));
  check(`${tag}: 描く順を入れ替えられる`, orderAfter[0] === orderBefore[1] && orderAfter[1] === orderBefore[0], JSON.stringify([orderBefore, orderAfter]));
  await fits(page, `${tag} 組み立て`);
  await targets(page, `${tag} 組み立て`);
  await shot(page, `06-組み立て-${tag}`);
  await page.locator("[data-mw='assembly'] .fk-chip", { hasText: "3×" }).click();
  const zoomed = await page.locator("[data-mw-scroll]").evaluate((node) => ({ inner: node.scrollWidth, box: node.clientWidth }));
  check(`${tag}: 拡大は枠の中で送る`, zoomed.inner > zoomed.box * 2.5, JSON.stringify(zoomed));
  await fits(page, `${tag} 組み立て（3 倍）`);
  await page.locator("[data-mw='assembly'] .fk-chip", { hasText: "黒" }).click();
  await shot(page, `07-組み立て-拡大-黒-${tag}`);
  await page.locator("[data-mw='assembly'] .fk-chip", { hasText: "1×" }).click();
  await page.click("[data-mw-save]");
  await page.waitForFunction(() => document.querySelector("[data-mw-save]")?.disabled === true && /保存済み/.test(document.querySelector("[data-mw-save]").textContent));
  const savedParts = calls.savePart, savedBlueprint = calls.assemble.at(-1)?.blueprint;
  check(`${tag}: 直した継ぎ手は部品ごとに保存する（hardpoints v1 ＋ socket の形）`, savedParts.length === 2 && savedParts.every((item) => /^mwpart-/.test(item.part_id) && item.segments.every((segment) => segment.hardpoints.version === 1 && validateSegment(segment.hardpoints).length === 0)), JSON.stringify(savedParts.map((item) => item.part_id)));
  const owner = savedBlueprint?.mounts[limb];
  check(`${tag}: assemble へ送る設計図は §5 の形`, savedBlueprint?.version === 1 && savedBlueprint.civilization === "machine" && savedBlueprint.frame === frameId && owner?.angle === -12 && owner.scale === 0.66 && /^mwpart-/.test(owner.part)
    && JSON.stringify(Object.keys(savedBlueprint.mounts).sort()) === JSON.stringify(own.map((mount) => mount.id).sort()) && Number.isInteger(savedBlueprint.motion.step), JSON.stringify(savedBlueprint));

  /* ④ 動き */
  await page.click("[data-mw-to-motion]");
  await page.waitForSelector("[data-mw='motion']");
  await page.waitForFunction(() => { const node = document.querySelector("[data-mw-canvas]"); return node && node.width > 300; }, null, { timeout: 15000 });
  if ((await page.getAttribute("[data-mw-play]", "aria-pressed")) === "true") await page.click("[data-mw-play]");
  await setRange(page, "#mw-frame", 0);
  const ink0 = await canvasInk(page);
  check(`${tag}: 組んだ機体が描かれる（コマは余白込み ${frame.canvas.width + 2 * frame.canvas.margin} px）`, ink0.width === frame.canvas.width + 2 * frame.canvas.margin && ink0.count > 8000, JSON.stringify(ink0));
  await page.click("[data-mw-next]");
  const ink1 = await canvasInk(page);
  check(`${tag}: コマ送りで次のコマになり、絵が変わる`, (await page.locator("[data-mw-frame-no]").innerText()) === "2 / 16" && ink1.hash !== ink0.hash);
  await page.locator("[data-mw-player]").focus();
  await page.keyboard.press("ArrowLeft");
  check(`${tag}: 矢印キーでもコマ送りできる`, (await page.locator("[data-mw-frame-no]").innerText()) === "1 / 16");
  check(`${tag}: 動作は今の 4 つ`, (await page.locator("[data-mw-actions] .fk-chip").allInnerTexts()).join() === "待機,歩行,攻撃,歩行しながら攻撃");
  const quality = (await page.locator("[data-mw-quality]").innerText()).replace(/\s+/g, " ");
  check(`${tag}: 歩行の足の滑りは 0 px と出る`, /足の滑り 0\.0 px 良好/.test(quality), quality);
  await page.locator("[data-mw-actions] .fk-chip", { hasText: /^攻撃$/ }).click();
  await setRange(page, "#mw-frame", 8);
  const inkAttack = await canvasInk(page);
  check(`${tag}: 攻撃へ切り替えると別の絵になる`, inkAttack.hash !== ink0.hash && inkAttack.count > 8000);
  await page.locator("[data-mw-actions] .fk-chip", { hasText: /^歩行$/ }).click();
  await page.click("[data-mw-play]");
  await page.waitForFunction(() => Number(document.querySelector("[data-mw-player]").dataset.frame) >= 3);
  check(`${tag}: 再生するとコマが進む`, true);
  await page.click("[data-mw-play]");
  const plantedStep = frameId === "quad" ? 11 : 17;
  await setRange(page, "#mw-step", plantedStep);
  await page.waitForFunction(() => /0\.0 px/.test(document.querySelector("[data-mw-reach]")?.textContent ?? ""));
  check(`${tag}: 広めの歩幅も接地と継ぎ手を保つ`, (await page.locator("[data-mw-reach-note]").count()) === 0 && /0\.0 px/.test(await page.locator("[data-mw-slip]").innerText()));
  // 補正で収まらない歩幅は表示する（回転が重なるほうの動作で確かめる）。
  await page.locator("[data-mw-actions] .fk-chip", { hasText: /^歩行しながら攻撃$/ }).click();
  await setRange(page, "#mw-step", 24);
  await page.waitForSelector("[data-mw-reach-note]");
  check(`${tag}: 歩幅を広げすぎると「脚の届かなさ」が要確認になる`, /要確認/.test(await page.locator("[data-mw-reach]").innerText()), await page.locator("[data-mw-reach]").innerText());
  await setRange(page, "#mw-step", frame.motion.step);
  check(`${tag}: 歩幅を戻すと知らせが消える`, (await page.locator("[data-mw-reach-note]").count()) === 0);
  await page.locator("[data-mw-actions] .fk-chip", { hasText: /^歩行$/ }).click();
  await page.locator("[data-mw='motion'] .fk-chip", { hasText: "黒" }).click();
  await setRange(page, "#mw-frame", 5);
  await fits(page, `${tag} 動き`);
  await targets(page, `${tag} 動き`);
  await shot(page, `08-動き-${tag}`);
  await page.locator("[data-mw='motion'] .fk-chip", { hasText: "2×" }).click();
  await page.locator("[data-mw='motion'] .fk-chip", { hasText: "チェッカー" }).click();
  await page.locator("[data-mw='motion'] .fk-switch, [data-mw='motion'] [role=switch]").filter({ hasText: "全コマ" }).click().catch(() => page.getByText("全コマを並べる").click());
  await page.waitForSelector("[data-mw-strip] canvas");
  await fits(page, `${tag} 動き（2 倍・全コマ）`);
  await shot(page, `09-動き-全コマ-${tag}`);
  await page.locator("[data-mw='motion'] .fk-chip", { hasText: "1×" }).click();

  /* ⑤ 書き出し */
  await page.click("[data-mw-to-export]");
  await page.waitForSelector("[data-mw='export']");
  check(`${tag}: 脚のある型は関節設定も書き出すと出る`, (await page.getAttribute("[data-mw-rig]", "data-mw-rig")) === "yes");
  await page.click("[data-mw-export]");
  await page.waitForSelector("[data-mw-exported]");
  const sent = calls.export.at(-1);
  check(`${tag}: export へ送る中身は §7 の形`, sent.blueprint.id === "mwbp-1" && sent.blueprint.frame === frameId && JSON.stringify(sent.actions) === JSON.stringify(["idle", "walk", "attack", "walkAttack"]) && JSON.stringify(sent.formats) === JSON.stringify(["blueprint", "parts", "rig", "sheet"]) && !("sizes" in sent), JSON.stringify(sent).slice(0, 300));
  check(`${tag}: 書き出したと知らせ、ライブラリへ行ける。手順の帯は 5 段目`, (await page.locator("[data-mw-library]").isVisible()) && (await page.getAttribute(".sf-steps [data-step='5']", "data-state")) === "current");
  await fits(page, `${tag} 書き出し`);
  await targets(page, `${tag} 書き出し`);
  await shot(page, `10-書き出し-${tag}`);

  /* 部品の在庫 */
  await page.click("[data-mw-stock-open]");
  await page.waitForSelector("[data-mw-stock]");
  const stockCount = await page.locator("[data-mw-stock-item]").count();
  check(`${tag}: 在庫に、作った部品と前に作った別の文明の部品が並ぶ`, stockCount >= wanted.length + 6 && (await page.locator("[data-mw-stock-item][data-civilization='hive']").count()) === 2, String(stockCount));
  await page.locator("[data-mw-stock-slots] .fk-chip", { hasText: "頭" }).click();
  await page.waitForFunction(() => [...document.querySelectorAll("[data-mw-stock-item]")].every((node) => node.dataset.slot === "head") && document.querySelectorAll("[data-mw-stock-item]").length >= 2);
  check(`${tag}: 枠で絞ると、口へ slot を付けて問い合わせる`, calls.inventory.at(-1).slot === "head");
  await fits(page, `${tag} 在庫`);
  await targets(page, `${tag} 在庫`);
  await shot(page, `11-在庫-${tag}`);
  await page.click("[data-mw-stock-item][data-civilization='hive'] [data-mw-stock-use]");
  await page.click("[data-mw-stock-open]");
  await page.click(".sf-steps [data-step='2']");
  await page.waitForSelector("[data-mw='parts']");
  await openSlot(page, "head");
  check(`${tag}: 別の文明の部品を今の機体の頭に使い回せる`, /群体/.test(await page.locator("[data-mw-slot='head'] [data-mw-candidate][data-on]").innerText()) && (await page.locator("[data-mw-slot='head'] [data-mw-candidate]").count()) === 2, await page.locator("[data-mw-slot='head'] .mw-candidates").innerText());
  await shot(page, `12-部品-使い回し-${tag}`);

  // 画面を離れて戻っても、機体は残る
  await page.click("[data-mw-close]");
  await page.waitForSelector("[data-g2d]");
  await page.click("[data-mechws-open]");
  check(`${tag}: 閉じて開き直しても部品と機体が残る`, (await page.locator("[data-mw='parts'] [data-mw-slot][data-state='ready']").count()) === wanted.length + 1 && calls.catalog === 1);
  check(`${tag}: コンソールにエラーなし`, errors.length === 0, errors.join(" | "));
  await context.close();
}

await flow("PC-1280", { width: 1280, height: 900 }, "biped");
await flow("携帯-320", { width: 320, height: 640 }, "quad");

{ // 英語・ダーク・エキスパート: 戦車（脚の無い型）。日本語が残らない・関節設定に書けないことを知らせる・指示文と関節設定を見られる
  const { context, page, errors, backend } = await open({ width: 390, height: 844, locale: "en", scheme: "dark", expert: true });
  await page.waitForSelector("[data-mw='design']");
  await page.click(".mw-frames [data-choice='tank']");
  const design = await page.locator(".mw").innerText();
  check("英語: 文明と型の画面に日本語が残らない", !JAPANESE.test(design), (design.match(/[^\n]*[぀-ヿ㐀-鿿][^\n]*/) ?? [""])[0]);
  await fits(page, "英語・ダーク 文明と型");
  await shot(page, "13-文明と型-英語ダーク-390");
  backend.settings.speed = 6;
  await page.click("[data-mw-generate]");
  await page.waitForSelector("[data-mw='parts']");
  await page.waitForSelector("[data-mw-to-assembly]:not([disabled])", { timeout: 30000 });
  check("既定値のまま 1 回押すと部品が揃う（戦車は 6 個・脚は履帯）", backend.calls.parts.length === 1 && backend.calls.parts[0].items.length === 6 && backend.calls.parts[0].items.some((item) => item.template === "leg_tank_heavy"), JSON.stringify(backend.calls.parts[0]));
  if ((await page.locator("[data-mw-expert]").count()) === 0) await page.locator(".mw [data-fk-expert-hint] button, .mw .fk-expert-hint button").first().click();
  await page.waitForSelector("[data-mw-brief]:not([data-stale])");
  const brief = await page.locator("[data-mw-brief]").innerText();
  check("エキスパート: 指示文（英語）が見え、brief へ文明と部品の型を送る", /\[imperial\] \[torso_upright_standard\]/.test(brief) && JSON.stringify(backend.calls.brief.at(-1)) === JSON.stringify({ civilization: "imperial", template: "torso_upright_standard" }), brief.slice(0, 80));
  const parts = await page.locator(".mw").innerText();
  check("英語: 部品の画面に日本語が残らない", !JAPANESE.test(parts), (parts.match(/[^\n]*[぀-ヿ㐀-鿿][^\n]*/) ?? [""])[0]);
  await fits(page, "英語・ダーク 部品");
  await shot(page, "14-部品-英語ダーク-390");
  await page.click("[data-mw-to-assembly]");
  await page.waitForSelector("[data-mw='assembly'] [data-mw-stage] image");
  await page.click("[data-mw-row='leg.main']");
  const assembly = await page.locator(".mw").innerText();
  check("英語: 組み立ての画面に日本語が残らない", !JAPANESE.test(assembly), (assembly.match(/[^\n]*[぀-ヿ㐀-鿿][^\n]*/) ?? [""])[0]);
  await fits(page, "英語・ダーク 組み立て");
  await shot(page, "15-組み立て-英語ダーク-390");
  await page.click("[data-mw-to-motion]");
  await page.waitForSelector("[data-mw='motion']");
  await page.waitForFunction(() => { const node = document.querySelector("[data-mw-canvas]"); return node && node.width > 300; }, null, { timeout: 15000 });
  if ((await page.getAttribute("[data-mw-play]", "aria-pressed")) === "true") await page.click("[data-mw-play]");
  await page.locator("[data-mw-actions] .fk-chip", { hasText: /^Attack$/ }).click();
  await setRange(page, "#mw-frame", 8);
  const ink = await canvasInk(page);
  const motion = await page.locator(".mw").innerText();
  check("戦車: 車台と上半身が描かれ、脚の無い型だと知らせる", ink.count > 8000 && (await page.locator("[data-mw-no-rig]").count()) === 1 && /No legs/.test(await page.locator("[data-mw-slip]").innerText()), JSON.stringify(ink));
  check("英語: 動きの画面に日本語が残らない", !JAPANESE.test(motion), (motion.match(/[^\n]*[぀-ヿ㐀-鿿][^\n]*/) ?? [""])[0]);
  await fits(page, "英語・ダーク 動き");
  await shot(page, "16-動き-戦車-英語ダーク-390");
  await page.click("[data-mw-to-export]");
  await page.waitForSelector("[data-mw='export']");
  const rigText = await page.locator("[data-mw-rig-json]").innerText();
  check("戦車: 関節設定 v1 には書けないと出し、書き出しの formats から rig を外す", (await page.getAttribute("[data-mw-rig]", "data-mw-rig")) === "no" && JSON.parse(rigText).legs.length === 0);
  await page.click("[data-mw-export]");
  await page.waitForSelector("[data-mw-exported]");
  check("戦車: export の formats に rig が無い", JSON.stringify(backend.calls.export.at(-1).formats) === JSON.stringify(["blueprint", "parts", "sheet"]));
  const exportText = await page.locator(".mw").innerText();
  check("英語: 書き出しの画面に日本語が残らない", !JAPANESE.test(exportText), (exportText.match(/[^\n]*[぀-ヿ㐀-鿿][^\n]*/) ?? [""])[0]);
  await fits(page, "英語・ダーク 書き出し");
  await shot(page, "17-書き出し-英語ダーク-390");
  // 二脚へ切り替えると、画面の関節設定が既存の検証（parseRig）を通る
  await page.click(".sf-steps [data-step='1']");
  await page.click(".mw-frames [data-choice='biped']");
  await page.click("[data-mw-to-parts]");
  await page.click("[data-mw-generate]");
  await page.waitForSelector("[data-mw-to-assembly]:not([disabled])", { timeout: 30000 });
  check("型を変えると、合う部品（胴・頭・腕など）は引き継ぎ、脚だけ作り直す", backend.calls.parts.at(-1).items.length === 1 && backend.calls.parts.at(-1).items[0].template === "leg_biped_standard", JSON.stringify(backend.calls.parts.at(-1)));
  await page.click(".sf-steps [data-step='5']");
  await page.waitForSelector("[data-mw-rig='yes']");
  let parsed = null;
  try { parsed = parseRig(await page.locator("[data-mw-rig-json]").innerText(), 512, 512); } catch (error) { parsed = String(error); }
  check("画面が出す関節設定は、既存の parseRig をそのまま通る（脚 2・腕 2）", parsed?.legs?.length === 2 && parsed.arms.length === 2, String(parsed).slice(0, 80));
  check("英語・ダーク: コンソールにエラーなし", errors.length === 0, errors.join(" | "));
  await context.close();
}

{ // backend にメカ工房が無いサーバー（404）: 直し方の分かる文を出す
  const { context, page } = await open({ width: 320, height: 640, mock: false });
  await page.waitForSelector("[data-mw-root='error']");
  check("口が無いサーバーでは、更新を案内する", /まだ入っていません/.test(await page.locator(".mw").innerText()), await page.locator(".mw").innerText());
  await fits(page, "口が無いサーバー");
  await shot(page, "18-未導入-320");
  await context.close();
}

await browser.close();
stopServer();
console.log(`\n合格 ${passes.length} 件・不合格 ${failures.length} 件（写し: ${out}）`);
for (const failure of failures) console.log("  ✗", failure);
process.exit(failures.length ? 1 : 0);
