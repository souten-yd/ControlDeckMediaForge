// 新しい画面の E2E と写し。
//
// 稼働中の Add-on（9130）と ControlDeck には触らない。別ポート・別 data dir・fake worker の MediaForge を起こしておき、そこへ向ける:
//
//   MEDIA_FORGE_DATA_DIR=<空のフォルダ> MEDIA_FORGE_MODEL_STORE_ROOT=<空のフォルダ> HF_HOME=<空のフォルダ> \
//   MEDIA_FORGE_MODEL_MANIFEST=<全モデルを experimental にした models.json> MEDIA_FORGE_CONTROLDECK_URL=http://127.0.0.1:9 \
//   PYTHONPATH=backend:. .venv/bin/python -m mediaforge --port 19131
//   node scripts/ui_e2e.mjs --base http://127.0.0.1:19131/ --out <写しの置き場> [--host http://127.0.0.1:19132/ui_e2e_host.html]
//
// （models.json の全モデルを experimental にすると、実モデル無しで fake worker が画像を返す。tests/conftest.py と同じ作り方。）
// playwright はリポジトリ直下の node_modules（ControlDeck の frontend/node_modules への symlink）から読み、
// ブラウザは PLAYWRIGHT_BROWSERS_PATH にあるものを使う。**`playwright install` はしない**（共有の置き場の他の版を消す）。
// --host は、ControlDeck の橋をまねる親ページ（scripts/ui_e2e_host.html を静的に配ったもの）。渡すと埋め込みの確認も行う。
import { mkdirSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { deflateSync } from "node:zlib";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const require = createRequire(join(root, "frontend/build.mjs"));
const { chromium } = require("playwright");

const arg = (name, fallback = "") => { const index = process.argv.indexOf(`--${name}`); return index >= 0 ? process.argv[index + 1] : fallback; };
const base = arg("base", "http://127.0.0.1:19131/");
const out = arg("out", join(root, "ui-e2e-shots"));
const hostPage = arg("host");
const only = arg("only"); // main / waits / matrix / host のどれか 1 つだけ走らせる（作業中の確認用）
const run = (name) => !only || only === name;
mkdirSync(out, { recursive: true });

const failures = [];
const passes = [];
const check = (name, ok, detail = "") => { (ok ? passes : failures).push(name + (detail ? ` — ${detail}` : "")); if (!ok) console.log("FAIL", name, detail); };
const JAPANESE = /[぀-ヿ㐀-鿿]/;

const PNG = join(out, "fixture.png");
{ // 「画像を直す」に渡す 64×64 の絵。
  const size = 64, raw = Buffer.alloc((size * 3 + 1) * size);
  for (let y = 0; y < size; y += 1) for (let x = 0; x < size; x += 1) { const at = y * (size * 3 + 1) + 1 + x * 3; raw[at] = 240; raw[at + 1] = 100 + y * 2; raw[at + 2] = 40 + x * 3; }
  const table = Array.from({ length: 256 }, (_, n) => { let c = n; for (let k = 0; k < 8; k += 1) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1; return c >>> 0; });
  const crc = (buffer) => { let c = 0xffffffff; for (const byte of buffer) c = table[(c ^ byte) & 0xff] ^ (c >>> 8); return (c ^ 0xffffffff) >>> 0; };
  const chunk = (kind, data) => { const body = Buffer.concat([Buffer.from(kind), data]); const length = Buffer.alloc(4); length.writeUInt32BE(data.length); const sum = Buffer.alloc(4); sum.writeUInt32BE(crc(body)); return Buffer.concat([length, body, sum]); };
  const header = Buffer.alloc(13); header.writeUInt32BE(size, 0); header.writeUInt32BE(size, 4); header[8] = 8; header[9] = 2;
  writeFileSync(PNG, Buffer.concat([Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]), chunk("IHDR", header), chunk("IDAT", deflateSync(raw)), chunk("IEND", Buffer.alloc(0))]));
}

const browser = await chromium.launch();
const api = async (path, init) => (await fetch(new URL(path, base), init)).json();
const setPrefs = (values) => api("workspace-api/preferences", { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify({ values }) });
const resetPrefs = () => setPrefs({ expert: false, mode: "simple", locale: "", create_media: "image", last_view: "create", last_creative_spec: {}, director_mode: "refine" });

async function open({ width, height, scheme, locale, url = base, prepare }) {
  const context = await browser.newContext({ viewport: { width, height }, colorScheme: scheme, locale: locale === "en" ? "en-US" : "ja-JP", acceptDownloads: true });
  // ゲーム素材（2D）は実サーバーでは使える（scripts/game2d_ui_e2e.mjs が通しで確かめる）。ここは既存の画面の確認なので、
  // 「機能がまだ無いサーバー」の形（端末内ツールは利用可）で見る。
  await context.route("**/api/v1/capabilities", async (route) => {
    const response = await route.fetch();
    const json = await response.json();
    delete json.capabilities["sprite.generate"];
    await route.fulfill({ response, json });
  });
  const page = await context.newPage();
  const errors = [];
  page.on("console", (message) => { if (message.type() === "error" && !/Failed to load resource|WebSocket/.test(message.text())) errors.push(message.text().slice(0, 200)); });
  page.on("pageerror", (error) => errors.push(String(error).slice(0, 300)));
  if (prepare) await prepare(page);
  await page.goto(url, { waitUntil: "networkidle" });
  await page.waitForSelector("#app[aria-busy='false']", { timeout: 15000 });
  await page.waitForTimeout(400);
  return { context, page, errors };
}

/** 横にはみ出していないか。ページ全体と、画面より広い要素の両方を見る。 */
async function fits(page, label) {
  const result = await page.evaluate(() => {
    const width = window.innerWidth;
    const wide = [...document.querySelectorAll("body *")].filter((node) => {
      const rect = node.getBoundingClientRect();
      if (!rect.width || !rect.height) return false;
      // 横へ送れる帯（入口の並び・絞り込みの札・表）の中身は、帯の外へ出ていなければよい。
      if (node.closest(".fk-purposes, .fk-table-wrap, .table-wrap, .fk-tabs[data-scroll], .fk-track, .view-head.one-line .chips, .library-media-kinds, dialog:not([open])")) return false;
      return rect.right > width + 1 || rect.left < -1;
    }).slice(0, 3).map((node) => `${node.tagName.toLowerCase()}#${node.id}.${String(node.className).slice(0, 40)}`);
    return { overflow: document.documentElement.scrollWidth - width, wide };
  });
  check(`はみ出しなし: ${label}`, result.overflow <= 0 && result.wide.length === 0, JSON.stringify(result));
}

async function shot(page, name, { full = true } = {}) {
  await page.evaluate(() => window.scrollTo(0, 0));
  await page.waitForTimeout(250);
  await page.screenshot({ path: join(out, `${name}.png`), fullPage: full });
}
const purpose = async (page, id) => { await page.click(`[data-purpose="${id}"]`); await page.waitForTimeout(250); };
const nav = async (page, id) => { await page.click(`[data-nav="${id}"]`); await page.waitForTimeout(450); };
const expertOn = async (page, on) => { if ((await page.getAttribute("[data-fk-expert]", "data-fk-expert")) !== (on ? "on" : "off")) await page.click("[data-fk-expert]"); await page.waitForTimeout(300); };
const visibleText = (page, selector = ".fk-main") => page.evaluate((target) => document.querySelector(target)?.innerText || "", selector);
/** 利用者の文（頼んだ内容）を除いて、日本語が残っていないか。 */
const leftoverJapanese = (text, allow = []) => allow.reduce((value, item) => value.split(item).join(""), text).split("\n").filter((line) => JAPANESE.test(line)).slice(0, 4);

/* ── 1. 単体表示・PC・日本語: 操作を通しで確かめる ───────────────────── */
if (run("main")) {
  await resetPrefs();
  const { context, page, errors } = await open({ width: 1280, height: 860, scheme: "light", locale: "ja" });
  const tag = "pc-light-ja";
  check("殻: 作る / ライブラリ / 状況 と、歯車の設定・エキスパート", (await page.locator(".fk-nav [data-nav]").count()) === 3 && (await page.locator("[data-nav='settings']").count()) === 1 && (await page.locator("[data-fk-expert]").count()) === 1);
  check("入口は 4 つ（画像を作る・画像を直す・3D・ゲーム素材（2D））。試験中の動画はエキスパートで開く", (await page.locator("[data-purpose]").count()) === 4 && (await page.locator("[data-fk-expert-more]").count()) === 1);
  check("3D の入口は 1 つ", (await page.locator("[data-purpose='3d']").count()) === 1 && (await page.locator("[data-nav='web-blender'], #nav-web-blender, #create-media-3d").count()) === 0);
  check("普段は細かい設定を出さない（演出・シーン・キャラ・モデル）", (await page.locator("#director-control, #scene-framing, #profile-choice, #model-choice").evaluateAll((nodes) => nodes.filter((node) => node.offsetParent !== null).length)) === 0);
  check("隠した設定の名前を知らせる", (await page.locator("#create-expert-hint [data-fk-expert-hint]").count()) === 1);
  await shot(page, `01-作る-画像-${tag}`);

  // 空の入力は送らない
  await page.click("#create-submit");
  check("作る: 空の指示は送らずに知らせる", await page.locator("#create-error").isVisible());
  // 画像を作る
  await page.fill("#create-intent", "夜の机に置かれた、小さな青いロボット");
  const request = page.waitForRequest((item) => item.url().endsWith("/api/v1/jobs") && item.method() === "POST");
  await page.click("#create-submit");
  const body = (await request).postDataJSON();
  check("作る: モデルを押し付けない（おまかせ）・ローカルのみ", body.operation === "image.generate" && (body.model_policy ?? "auto") === "auto" && body.model_id == null && body.local_only !== false, JSON.stringify({ policy: body.model_policy }));
  await page.waitForSelector("#stage-result:not([hidden])", { timeout: 25000 });
  await page.waitForFunction(() => document.querySelector("#result-image")?.complete && document.querySelector("#result-image").naturalWidth > 0, null, { timeout: 15000 });
  check("作る: 結果にダウンロード・直す・詳細が出る", (await page.locator("#stage-result .actions button:visible").count()) >= 3);
  await shot(page, `02-作る-画像-結果-${tag}`);
  const download = page.waitForEvent("download", { timeout: 15000 }).catch(() => null);
  await page.click("#result-download");
  check("結果: ダウンロードできる", (await download) !== null);

  // 作った画像を「画像を直す」へ
  await page.click("#result-edit");
  await page.waitForFunction(() => document.querySelector("[data-purpose='photo']")?.getAttribute("aria-pressed") === "true" && /\.png/i.test(document.querySelector("#attach-label")?.textContent || ""), null, { timeout: 15000 });
  // できる直し方は capability から出す（fake worker の環境では 0 件のこともある）。ここでは画像が入ったことを見る。
  check("結果: 「この画像を直す」で、画像を直す入口にその画像が入る", (await page.locator("#edit-block").isVisible()) && /1024/.test(await page.textContent("#create-status")));
  await shot(page, `03-作る-画像を直す-${tag}`);
  await page.click("#attach-clear");

  // 手持ちの画像を選ぶ
  await page.setInputFiles("#source-file", PNG);
  await page.waitForFunction(() => /fixture/.test(document.querySelector("#attach-label")?.textContent || ""), null, { timeout: 10000 });
  check("画像を直す: 手持ちの画像を選べる", await page.locator("#edit-block").isVisible());
  await page.click("#attach-clear");

  // エキスパート: 入口が増え、細かい設定が出る。サーバーに覚える。
  await purpose(page, "image");
  await expertOn(page, true);
  check("エキスパート: 動画の入口が出る（試験中の印つき）", (await page.locator("[data-purpose]:not([data-purpose='game2d'])").count()) === 4 && (await page.getAttribute("[data-purpose='video']", "data-expert")) === "true");
  // ゲーム素材（2D）は生成機能がなくても端末内ツールを使える。
  check("エキスパート: ゲーム素材（2D）への通常入口は残る", (await page.locator("[data-purpose='game2d']").count()) === 1 && (await page.getAttribute("[data-purpose='game2d']", "data-expert")) !== "true");
  check("エキスパート: 細かい設定が DOM に出る", (await page.locator("#advanced-create").count()) === 1 && (await page.locator("#director-control").isVisible()));
  await shot(page, `04-作る-画像-エキスパート-${tag}`);
  await purpose(page, "video");
  await shot(page, `05-作る-動画-エキスパート-${tag}`);
  await purpose(page, "image");
  await page.waitForTimeout(700);
  check("エキスパート: サーバー側の好みに保存される", (await api("workspace-api/preferences")).values.expert === true);
  await page.reload({ waitUntil: "networkidle" });
  await page.waitForSelector("#app[aria-busy='false']");
  await page.waitForTimeout(600);
  check("読み込み直してもエキスパートのまま（ブラウザではなくサーバーが覚える）", (await page.getAttribute("[data-fk-expert]", "data-fk-expert")) === "on");
  // 隠す設定を既定から変えて、エキスパートを切る → 効いていることを見せる
  await page.evaluate(() => { document.querySelector("#scene-framing").open = true; });
  await page.selectOption("#creative-scene", { index: 2 });
  await expertOn(page, false);
  check("エキスパートを切ると細かい設定は DOM から外れる", (await page.locator("#advanced-create").count()) === 0 && !(await page.locator("#director-control").isVisible()));
  check("隠した設定が既定と違うときは、効いていることを見せる", (await page.locator("[data-hidden-active]").count()) === 1);
  await shot(page, `06-作る-隠した設定が効いている-${tag}`);
  await page.click("[data-reset-hidden]");
  await page.waitForTimeout(300);
  check("「おまかせに戻す」で既定へ戻る", (await page.locator("[data-hidden-active]").count()) === 0 && (await page.inputValue("#creative-scene")) === "auto");

  // 3D
  await purpose(page, "3d");
  check("3D: 作るの入口として開き、URL は /web-blender", (await page.locator("#view-web-blender").isVisible()) && !(await page.locator("#view-create").isVisible()) && new URL(page.url()).pathname === "/web-blender");
  check("3D: 作業は 3 つ（画像から作る・作った 3D を編集・ファイルを取り込む）", (await page.locator("#scene-workflow-tabs button").count()) === 3);
  await shot(page, `07-作る-3D-${tag}`);
  await page.click("[data-scene-task='import']");
  await page.waitForTimeout(250);
  await shot(page, `08-作る-3D-取り込む-${tag}`);
  await page.click("[data-scene-task='create']");

  // ライブラリ
  await nav(page, "library");
  await page.waitForSelector("#library-grid .card");
  check("ライブラリ: 絞り込みは すべて・画像・動画・3D（形式の絞り込みはエキスパート）", (await page.locator("#library-media-kinds button:visible").count()) === 4);
  check("ライブラリ: 選んでいる絞り込みが分かる", (await page.locator("#library-media-kinds button[aria-pressed='true']").count()) === 1);
  await shot(page, `10-ライブラリ-${tag}`);
  await page.click("#library-select");
  await page.locator("#library-grid .card").first().click();
  check("ライブラリ: 選択の帯にまとめての操作が出る", (await page.locator("#library-selection").isVisible()) && !(await page.locator("#library-download").isDisabled()));
  await shot(page, `11-ライブラリ-選択-${tag}`);
  await page.click("#library-select");
  await page.locator("#library-grid .card").first().click();
  await page.waitForSelector("dialog#viewer[open]");
  await page.waitForTimeout(500);
  check("ビューア: ダウンロード・詳細・編集が出る。書き出しは ControlDeck の中だけ", (await page.locator("#viewer-save").isVisible()) && (await page.locator("#viewer-detail").isVisible()) && !(await page.locator("#viewer-export").isVisible()));
  await shot(page, `12-ビューア-${tag}`, { full: false });
  await page.click("#viewer-detail");
  await page.waitForSelector("dialog#detail-dialog[open]");
  await page.waitForTimeout(400);
  await shot(page, `13-詳細-${tag}`, { full: false });
  await page.keyboard.press("Escape");
  if (await page.locator("dialog#viewer[open]").count()) await page.click("#viewer-close");

  // 状況
  await nav(page, "activity");
  check("状況: 履歴に頼んだ内容と結果が出る", (await page.locator("[data-activity] .fk-list-item").count()) >= 1 && /夜の机/.test(await visibleText(page)));
  await shot(page, `20-状況-${tag}`);
  await page.click("[data-activity-clear]");
  await page.waitForSelector("dialog[open] [data-fk-confirm]");
  await shot(page, `21-履歴を消す確認-${tag}`, { full: false });
  await page.click("[data-fk-confirm]");
  await page.waitForFunction(() => document.querySelectorAll("[data-activity] .fk-list-item").length === 0, null, { timeout: 10000 });
  check("状況: 履歴を消せる（確認つき）", true);

  // 設定
  await nav(page, "settings");
  await page.waitForTimeout(500);
  check("設定: 普段は 表示・モデル・探して取り込む・Blender。配布まとめは出さない", (await page.locator("#pack-section").isVisible()) === false && (await page.locator("#catalog-section").isVisible()) === false && (await page.locator("#model-import-root [data-mimp]").isVisible()) && (await page.locator("#blender-settings").isVisible()) && (await page.locator("#settings-expert-hint [data-fk-expert-hint]").count()) === 1);
  check("設定: モデルの絞り込みは 導入済み・おすすめ だけ", (await page.locator("#model-filters .chip:visible").count()) === 2);
  await shot(page, `30-設定-${tag}`);
  await expertOn(page, true);
  check("設定: エキスパートでも以前の検索は出さない（探して取り込むへ移した）", (await page.locator("#catalog-section").isVisible()) === false && (await page.locator("#model-import-root [data-mimp]").isVisible()));
  await shot(page, `31-設定-エキスパート-${tag}`);
  await expertOn(page, false);
  // 言語を自分で選ぶ
  await page.selectOption("#display-language", "en");
  await page.waitForTimeout(600);
  check("言語: 自分で英語を選べる", (await page.textContent("[data-nav='library']")).includes("Library"));
  check("英語: 設定に日本語が残っていない", leftoverJapanese(await visibleText(page), ["日本語"]).length === 0, JSON.stringify(leftoverJapanese(await visibleText(page), ["日本語"])));
  await page.selectOption("#display-language", "");
  await page.waitForTimeout(500);
  check("言語: 「合わせる」に戻すと元の言語へ戻る", (await page.textContent("[data-nav='library']")).includes("ライブラリ"));
  await fits(page, tag);
  check(`コンソールの誤りなし: ${tag}`, errors.length === 0, errors.join(" | "));
  await context.close();
}

/* ── 2. 待ち・失敗の見せ方（サーバーの返事を差し替えて確かめる） ──────── */
if (run("waits")) {
  const now = new Date().toISOString();
  const job = (id, status, extra = {}) => ({ id, status, phase: null, progress: 0, asset_ids: [], error: null, record_state: "ok", created_at: now, updated_at: now,
    request: { operation: "image.generate", intent: extra.intent || "夜の街", inputs: [], constraints: {}, output: { format: "png", count: 1 }, model_policy: "auto", local_only: true }, ...extra });
  const fake = [
    job("job_wait_gpu", "running", { intent: "夕暮れの港に停まる帆船", phase: "waiting_resource", progress: 0.03, wait: { reason: "yield_minimum_uptime", queue_position: 2, eta_sec: 95, eta_confidence: "estimated", blocking: ["llm", "sonic-forge"] } }),
    job("job_wait_local", "queued", { intent: "雪の森の小屋" }),
    job("job_expired", "failed", { intent: "壮大な山脈", error: { code: "resource_wait_expired", message: "ControlDeck admission failed: expired" } }),
    job("job_unreach", "failed", { intent: "雨の路地", error: { code: "host_unreachable", message: "ControlDeck Host API is unreachable (ReadTimeout: /opt/x/y.py)" } }),
    job("job_cancel", "canceled", { intent: "砂漠の遺跡" }),
  ];
  for (const [locale, scheme, width, height] of [["ja", "light", 1280, 860], ["ja", "dark", 320, 700], ["en", "light", 1280, 860]]) {
    await resetPrefs();
    const { context, page, errors } = await open({ width, height, scheme, locale, prepare: async (target) => {
      await target.route("**/api/v1/jobs", (route) => (route.request().method() === "GET" ? route.fulfill({ json: { items: fake } }) : route.continue()));
      await target.route("**/api/v1/jobs/job_**", (route) => { const id = route.request().url().split("/jobs/")[1]; route.fulfill({ json: fake.find((item) => item.id === id) || fake[0] }); });
    } });
    const tag = `${width === 320 ? "320" : "pc"}-${scheme}-${locale}`;
    await nav(page, "activity");
    await page.waitForSelector("[data-fk-wait]");
    const text = await visibleText(page);
    check(`待ち: 生の英語・enum を出さない (${tag})`, !/waiting_resource|yield_minimum_uptime|local_queue|queue_position|held_by/.test(text));
    check(`待ち: 理由・順番・見込み・使用中の相手が出る (${tag})`, locale === "ja"
      ? /最低常駐時間/.test(text) && /順番: 2 番目/.test(text) && /見込み/.test(text) && /言語モデル/.test(text) && /SonicForge/.test(text)
      : /minimum/i.test(text) && /2/.test(text) && /SonicForge/.test(text), text.slice(0, 300));
    check(`待ち: Add-on の中の順番待ちを区別して出す (${tag})`, (await page.locator("[data-fk-wait='local_queue']").count()) === 1);
    check(`待ち: 中止できる (${tag})`, (await page.locator("[data-job-state='waiting'] button").count()) >= 2);
    check(`失敗: 順番待ちの時間切れを「届かない」と区別する (${tag})`, locale === "ja" ? /順番待ちが時間切れ/.test(text) && /繋がりませんでした/.test(text) : /timed out/.test(text) && /reach ControlDeck/.test(text), text.slice(-400));
    check(`失敗: 内部の例外文を出さない (${tag})`, !/ReadTimeout|\/opt\/x|admission failed/.test(text));
    check(`ナビ: 実行中の件数の印が出る (${tag})`, (await page.locator("[data-nav='activity'] .fk-count").count()) === 1);
    if (locale === "en") check(`英語: 状況に日本語が残っていない (${tag})`, leftoverJapanese(text, fake.map((item) => item.request.intent)).length === 0, JSON.stringify(leftoverJapanese(text, fake.map((item) => item.request.intent))));
    await fits(page, `待ち ${tag}`);
    await shot(page, `50-待ちと失敗-状況-${tag}`);
    await nav(page, "library");
    check(`待ち: ほかの画面では下の帯に出る (${tag})`, (await page.locator("[data-fk-mini]").count()) === 1);
    await shot(page, `51-待ち-下の帯-${tag}`, { full: false });
    check(`コンソールの誤りなし: 待ち ${tag}`, errors.length === 0, errors.join(" | "));
    await context.close();
  }
}

/* ── 3. 幅・配色・言語の組み合わせで主な画面を写す ───────────────────── */
for (const [width, height, scheme, locale] of !run("matrix") ? [] : [[1280, 860, "dark", "ja"], [1280, 860, "light", "en"], [390, 844, "light", "ja"], [390, 844, "dark", "en"], [320, 700, "light", "ja"], [320, 700, "dark", "ja"], [320, 700, "light", "en"]]) {
  await resetPrefs();
  const { context, page, errors } = await open({ width, height, scheme, locale });
  const tag = `${width === 1280 ? "pc" : width}-${scheme}-${locale}`;
  const small = width < 720;
  check(`携帯: ナビは下のタブ (${tag})`, !small || (await page.evaluate(() => { const rect = document.querySelector(".fk-nav").getBoundingClientRect(); return rect.top > window.innerHeight / 2; })));
  for (const id of ["image", "photo", "3d"]) {
    await purpose(page, id);
    await fits(page, `${id} ${tag}`);
    await shot(page, `60-作る-${id}-${tag}`, { full: !small });
    if (small) { await page.evaluate(() => window.scrollTo(0, 560)); await page.waitForTimeout(150); await page.screenshot({ path: join(out, `60-作る-${id}-${tag}-下.png`) }); }
    if (locale === "en") check(`英語: 日本語が残っていない（作る・${id}） ${tag}`, leftoverJapanese(await visibleText(page)).length === 0, JSON.stringify(leftoverJapanese(await visibleText(page))));
  }
  await expertOn(page, true);
  for (const id of ["image", "video", "3d"]) {
    await purpose(page, id);
    await fits(page, `${id} エキスパート ${tag}`);
    await shot(page, `62-作る-${id}-エキスパート-${tag}`);
    if (locale === "en") check(`英語: 日本語が残っていない（作る・${id}・エキスパート） ${tag}`, leftoverJapanese(await visibleText(page)).length === 0, JSON.stringify(leftoverJapanese(await visibleText(page))));
  }
  await expertOn(page, false);
  await purpose(page, "image");
  await nav(page, "library");
  await fits(page, `ライブラリ ${tag}`);
  await shot(page, `63-ライブラリ-${tag}`, { full: !small });
  if ((await page.locator("#library-grid .card").count()) > 0) {
    await page.locator("#library-grid .card").first().click();
    await page.waitForSelector("dialog#viewer[open]");
    await page.waitForTimeout(500);
    await fits(page, `ビューア ${tag}`);
    await page.screenshot({ path: join(out, `64-ビューア-${tag}.png`) });
    await page.click("#viewer-close");
  }
  await nav(page, "activity");
  await fits(page, `状況 ${tag}`);
  await shot(page, `65-状況-${tag}`, { full: !small });
  await nav(page, "settings");
  await page.waitForTimeout(500);
  await fits(page, `設定 ${tag}`);
  await shot(page, `66-設定-${tag}`);
  if (locale === "en") check(`英語: 日本語が残っていない（設定） ${tag}`, leftoverJapanese(await visibleText(page), ["日本語"]).length === 0, JSON.stringify(leftoverJapanese(await visibleText(page), ["日本語"])));
  await expertOn(page, true);
  await page.waitForTimeout(300);
  await fits(page, `設定 エキスパート ${tag}`);
  await shot(page, `67-設定-エキスパート-${tag}`);
  if (locale === "en") check(`英語: 日本語が残っていない（設定・エキスパート） ${tag}`, leftoverJapanese(await visibleText(page), ["日本語"]).length === 0, JSON.stringify(leftoverJapanese(await visibleText(page), ["日本語"])));
  await expertOn(page, false);
  check(`コンソールの誤りなし: ${tag}`, errors.length === 0, errors.join(" | "));
  await context.close();
}

/* ── 4. ControlDeck の中（橋をまねた親ページ） ───────────────────────── */
if (hostPage && run("host")) {
  await resetPrefs();
  const context = await browser.newContext({ viewport: { width: 1280, height: 860 }, colorScheme: "light", locale: "ja-JP" });
  const outer = await context.newPage();
  const target = `${hostPage}?scheme=dark&accent=%23f97316&locale=ja&radius_md=6&radius_sm=4&density=compact&motion=reduce&unit=3&src=${encodeURIComponent(base)}`;
  await outer.goto(target, { waitUntil: "networkidle" });
  const page = outer.frames().find((frame) => frame.url().startsWith(base));
  await page.waitForSelector("#app[aria-busy='false']");
  await outer.waitForTimeout(600);
  const tokens = await page.evaluate(() => {
    const style = getComputedStyle(document.documentElement);
    const value = (name) => style.getPropertyValue(name).trim();
    return { accent: value("--fk-accent"), bg: value("--fk-bg"), radius: value("--fk-radius"), radiusSm: value("--fk-radius-sm"), unit: value("--fk-unit"), control: value("--fk-control"), motion: value("--fk-motion"),
      scheme: document.documentElement.dataset.fkScheme, density: document.documentElement.dataset.fkDensity, bridge: document.documentElement.dataset.bridge,
      panel: getComputedStyle(document.querySelector("#create-form")).backgroundColor, submit: getComputedStyle(document.querySelector("#create-submit")).backgroundColor };
  });
  check("ホストのテーマ: 6 色・radius・radius_sm・spacing_unit・density・motion を全部使う",
    tokens.accent === "#f97316" && tokens.bg === "#09090b" && tokens.radius === "6px" && tokens.radiusSm === "4px" && tokens.unit === "3px" && tokens.control === "36px" && tokens.motion === "0ms" && tokens.scheme === "dark" && tokens.density === "compact" && tokens.bridge === "ready", JSON.stringify(tokens));
  check("ホストのテーマ: 中身（旧い DOM）にも同じ色が効く", tokens.panel === "rgb(24, 24, 27)" && tokens.submit === "rgb(249, 115, 22)", JSON.stringify({ panel: tokens.panel, submit: tokens.submit }));
  await outer.screenshot({ path: join(out, "70-ControlDeckの中-ダーク-橙-compact.png") });
  const calls = () => outer.evaluate(() => window.__calls);
  check("橋: タイトルを伝える", (await calls()).some((call) => call.method === "host.title.set"));
  // 画面を移ると、ホストの URL に伝える
  await page.click("[data-nav='library']");
  await outer.waitForTimeout(400);
  check("橋: 画面の移動を route.sync で伝える", (await calls()).some((call) => call.method === "host.route.sync" && call.params.path === "/library"));
  // 書き出し先を ControlDeck で選ぶ: 名前は単数形の host.file.export、suggested_name は空にしない
  await page.click("[data-nav='create']");
  await page.fill("#create-intent", "書き出し先の確認用の絵");
  await page.click("#create-submit");
  await page.waitForSelector("#stage-result:not([hidden])", { timeout: 25000 });
  await page.click("[data-nav='library']");
  await page.waitForSelector("#library-grid .card");
  await page.locator("#library-grid .card").first().click();
  await page.waitForSelector("dialog#viewer[open]");
  check("ビューア: ControlDeck の中では書き出しが出る", await page.locator("#viewer-export").isVisible());
  await page.click("#viewer-export");
  await outer.waitForTimeout(800);
  const exportCalls = (await calls()).filter((call) => call.method.includes("export"));
  check("橋: 書き出しは host.file.export（単数形）で呼ぶ", exportCalls.length === 1 && exportCalls[0].method === "host.file.export", JSON.stringify(exportCalls));
  check("橋: suggested_name を空で送らない", typeof exportCalls[0]?.params?.suggested_name === "string" && exportCalls[0].params.suggested_name.length > 0);
  check("橋: ホストに無い名前を呼んでいない", !(await calls()).some((call) => call.method === "host.files.export"));
  await outer.screenshot({ path: join(out, "71-ControlDeckの中-ビューアの書き出し.png") });
  await page.click("#viewer-close");
  // 言語とテーマ: ControlDeck が変えたら従う
  await outer.evaluate(() => window.__event("locale.changed", { locale: "en" }));
  await outer.waitForTimeout(500);
  check("言語: ControlDeck の変更に従う（reload なし）", (await page.textContent("[data-nav='library']")).includes("Library") && (await page.textContent("#library-select")).trim() === "Select");
  await outer.evaluate(() => window.__event("theme.changed", { color_scheme: "light", bg: "#fafafa", surface: "#ffffff", text: "#18181b", border: "#e4e4e7", muted: "#71717a", accent: "#e11d48", radius_md: 12, radius_sm: 8, spacing_unit: 4, density: "comfortable", motion_reduced: false }));
  await outer.waitForTimeout(300);
  check("テーマ: 途中の変更に従う", (await page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue("--fk-accent").trim())) === "#e11d48");
  // ホストの戻る/進む: 旧い /web-blender は 3D の入口を開く
  await outer.evaluate(() => window.__event("route.changed", { path: "/web-blender" }));
  await outer.waitForTimeout(400);
  check("経路: /web-blender は 作る → 3D を開く", (await page.locator("#view-web-blender").isVisible()) && (await page.getAttribute("[data-purpose='3d']", "aria-pressed")) === "true");
  await outer.screenshot({ path: join(out, "72-ControlDeckの中-ライト-英語-rose-3D.png") });
  await context.close();
  await resetPrefs();
}

await browser.close();
console.log(`\n合格 ${passes.length} / 不合格 ${failures.length}`);
for (const item of failures) console.log(" ✗", item);
process.exit(failures.length ? 1 : 0);
