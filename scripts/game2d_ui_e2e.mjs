// ゲーム素材（2D）の画面の E2E と写し。
//
// 稼働中の Add-on（9130）と ControlDeck には触らない。scripts/ui_e2e.mjs と同じく、別ポート・別 data dir の MediaForge を
// 起こしておき、そこへ向ける（GPU もモデルも使わない。絵は画面の中の見本 = src/game2d-demo.ts が描く）:
//
//   env -u CONTROL_DECK_CONFIG -u CONTROL_DECK_REPO MEDIA_FORGE_DATA_DIR=<空のフォルダ> MEDIA_FORGE_MODEL_STORE_ROOT=<空のフォルダ> \
//     HF_HOME=<空のフォルダ> MEDIA_FORGE_CONTROLDECK_URL=http://127.0.0.1:9 PYTHONPATH=backend:. .venv/bin/python -m mediaforge --port 19141
//   node scripts/game2d_ui_e2e.mjs --base http://127.0.0.1:19141/ --out <写しの置き場>
//
// playwright はリポジトリ直下の node_modules から読む。**`playwright install` はしない**。
import { mkdirSync, readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const require = createRequire(join(root, "frontend/build.mjs"));
const { chromium } = require("playwright");

const arg = (name, fallback = "") => { const index = process.argv.indexOf(`--${name}`); return index >= 0 ? process.argv[index + 1] : fallback; };
const base = arg("base", "http://127.0.0.1:19141/");
const out = arg("out", join(root, "ui-e2e-shots"));
mkdirSync(out, { recursive: true });

const failures = [];
const passes = [];
const check = (name, ok, detail = "") => { (ok ? passes : failures).push(name + (detail ? ` — ${detail}` : "")); if (!ok) console.log("FAIL", name, detail); };
const JAPANESE = /[぀-ヿ㐀-鿿]/;
const browser = await chromium.launch();
const setPrefs = (values) => fetch(new URL("workspace-api/preferences", base), { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify({ values }) });

async function open({ width, height, scheme = "light", locale = "ja", demo = { speed: 6 }, expert = false, withoutCapability = false }) {
  await setPrefs({ expert, mode: "simple", locale: "", create_media: "image", last_view: "create" });
  const context = await browser.newContext({ viewport: { width, height }, colorScheme: scheme, locale: locale === "en" ? "en-US" : "ja-JP", acceptDownloads: true, deviceScaleFactor: width < 500 ? 2 : 1 });
  // 機能がまだ入っていないサーバーのまね（capability を抜いて返す）。
  if (withoutCapability) await context.route("**/api/v1/capabilities", async (route) => {
    const response = await route.fetch();
    const json = await response.json();
    delete json.capabilities["sprite.generate"];
    await route.fulfill({ response, json });
  });
  const page = await context.newPage();
  const errors = [];
  page.on("console", (message) => { if (message.type() === "error" && !/Failed to load resource|WebSocket/.test(message.text())) errors.push(message.text().slice(0, 200)); });
  page.on("pageerror", (error) => errors.push(String(error).slice(0, 300)));
  if (demo) await page.addInitScript((settings) => { window.__MF_GAME2D_DEMO__ = settings; }, demo);
  await page.goto(base, { waitUntil: "networkidle" });
  await page.waitForSelector("#app[aria-busy='false']", { timeout: 15000 });
  await page.waitForTimeout(300);
  return { context, page, errors };
}
async function fits(page, label) {
  const result = await page.evaluate(() => {
    const width = window.innerWidth;
    const wide = [...document.querySelectorAll("body *")].filter((node) => {
      const rect = node.getBoundingClientRect();
      if (!rect.width || !rect.height) return false;
      // 横へ送れる帯（入口・手順・タブ・再生の枠）の中身は、帯の外へ出ていなければよい。
      if (node.closest(".fk-purposes, .fk-tabs[data-scroll], .g2d-steps, .g2d-stage, dialog:not([open])")) return false;
      return rect.right > width + 1 || rect.left < -1;
    }).slice(0, 3).map((node) => `${node.tagName.toLowerCase()}.${String(node.className).slice(0, 40)}`);
    return { overflow: document.documentElement.scrollWidth - width, wide };
  });
  check(`はみ出しなし: ${label}`, result.overflow <= 0 && result.wide.length === 0, JSON.stringify(result));
}
async function shot(page, name, { top = true } = {}) {
  if (top) await page.evaluate(() => window.scrollTo(0, 0));
  await page.waitForTimeout(250);
  await page.screenshot({ path: join(out, `${name}.png`), fullPage: true });
}
/** ドット絵がにじんでいないか: canvas の大きさが元の絵の整数倍で、色の数が増えていない（補間すると中間色が出る）。 */
const pixelFacts = (page, selector) => page.evaluate((target) => {
  const canvas = document.querySelector(target);
  if (!canvas) return null;
  const data = canvas.getContext("2d").getImageData(0, 0, canvas.width, canvas.height).data;
  const scale = Number(canvas.dataset.scale);
  const colors = new Set();
  let blocky = true;
  for (let y = 0; y < canvas.height; y += 1) for (let x = 0; x < canvas.width; x += 1) {
    const at = (y * canvas.width + x) * 4;
    const key = `${data[at]},${data[at + 1]},${data[at + 2]},${data[at + 3]}`;
    colors.add(key);
    // 同じドットの中（scale×scale の升）は 1 色のはず。
    const home = ((y - (y % scale)) * canvas.width + (x - (x % scale))) * 4;
    if (data[at] !== data[home] || data[at + 1] !== data[home + 1] || data[at + 2] !== data[home + 2] || data[at + 3] !== data[home + 3]) blocky = false;
  }
  const style = getComputedStyle(canvas);
  return { width: canvas.width, cssWidth: parseFloat(style.width), scale, colors: colors.size, blocky, rendering: style.imageRendering, alphaSteps: [...colors].filter((key) => !/,(0|255)$/.test(key)).length };
}, selector);
const frameNow = (page) => page.getAttribute("[data-g2d-stage]", "data-frame");

/** 通しの流れ。width ごとに同じことを確かめ、段ごとに写しを残す。 */
async function flow(tag, viewport, { locale = "ja", scheme = "light" } = {}) {
  const { context, page, errors } = await open({ ...viewport, locale, scheme });
  check(`${tag}: 入口は「作る」の中に 1 つ（画像を作る・画像を直す・3D と並ぶ）`, (await page.locator("[data-purpose='game2d']").count()) === 1 && (await page.locator("[data-purpose]").count()) === 4);
  await page.click("[data-purpose='game2d']");
  await page.waitForSelector("[data-g2d='form']");
  await page.waitForSelector("[data-g2d-list] [data-sprite]");
  check(`${tag}: 既存の「作る」の中身は出さない（画面を重ねない）`, !(await page.locator("#view-create").isVisible()) && !(await page.locator("#view-web-blender, [data-view='web-blender']").first().isVisible()));
  check(`${tag}: 手順の帯に 5 段。いまは 1 段目`, (await page.locator(".g2d-steps [data-step]").count()) === 5 && (await page.getAttribute(".g2d-steps [data-step='1']", "data-state")) === "current");
  check(`${tag}: 普段は細かい設定を出さず、名前を知らせる`, (await page.locator("[data-g2d-expert]").count()) === 0 && (await page.locator("[data-g2d-card='settings'] [data-fk-expert-hint]").count()) === 1);
  check(`${tag}: OpenCode・CLI で作ったものも同じ一覧に並ぶ`, (await page.locator("[data-sprite][data-origin='agent']").count()) >= 1 && (await page.locator("[data-sprite][data-origin='cli']").count()) >= 1);
  await fits(page, `${tag} 設定`);
  await shot(page, `01-設定-${tag}`);

  // 空のままでは送らず、その欄で知らせる
  await page.click("[data-g2d-submit]");
  check(`${tag}: 説明が空なら送らずに知らせる`, await page.locator("[data-g2d-field='description'] [role='alert']").isVisible());
  // 種類を変えると、選べる動作が変わる
  await page.click("[data-g2d-card='describe'] .fk-chip >> nth=1");
  const characterActions = await page.locator("[data-g2d-field='actions'] .fk-chip").count();
  await page.click("[data-g2d-card='describe'] .fk-chip >> nth=0");
  check(`${tag}: 種類で選べる動作が変わる`, characterActions !== (await page.locator("[data-g2d-field='actions'] .fk-chip").count()));
  // 自分のパレット
  await page.selectOption("#g2d-palette", "custom");
  await page.fill("#g2d-palette-text", "#102040 #3b5dc9 41a6f6 #fff zzz");
  check(`${tag}: 自分のパレット: 読めた色を数え、読めないものを知らせる`, /4/.test(await page.textContent("[data-g2d-palette-count]")) && (await page.locator("[data-g2d-field='palette'] .g2d-problem").count()) === 1);
  await page.fill("#g2d-palette-text", "#102040 #3b5dc9 #41a6f6 #f4f4f4 #ef7d57");
  await page.fill("#g2d-description", locale === "en" ? "A small blue fighter" : "青い小型の戦闘機");
  check(`${tag}: 説明を書くと 2 段目へ進む`, (await page.getAttribute(".g2d-steps [data-step='2']", "data-state")) === "current");
  await shot(page, `02-設定-自分のパレット-${tag}`);

  // 候補を作る → 進み具合 → 候補
  await page.click("[data-g2d-submit]");
  await page.waitForSelector("[data-g2d-job] .fk-job");
  check(`${tag}: 作成中は進み具合と中止を出す`, (await page.locator("[data-g2d-job] .fk-track").count()) >= 1 && (await page.locator("[data-g2d-job] button").count()) >= 1);
  await page.waitForSelector("[data-g2d-card='candidates'] [data-candidate]", { timeout: 20000 });
  await page.waitForFunction(() => [...document.querySelectorAll("[data-candidate] canvas")].every((node) => node.dataset.loaded === "true"));
  check(`${tag}: 候補が 4 枚並ぶ。選ぶまで先へ進めない`, (await page.locator("[data-candidate]").count()) === 4 && (await page.isDisabled("[data-g2d-animate]")) && (await page.locator("[data-g2d-pick-hint]").isVisible()));
  const candidate = await pixelFacts(page, "[data-candidate] canvas");
  check(`${tag}: 候補は整数倍・にじみなし`, candidate && Number.isInteger(candidate.scale) && candidate.scale >= 1 && candidate.width === 32 * candidate.scale && candidate.cssWidth === candidate.width && candidate.blocky && candidate.alphaSteps === 0 && candidate.rendering === "pixelated", JSON.stringify(candidate));
  await page.click("[data-candidate] >> nth=1");
  await fits(page, `${tag} 候補`);
  await shot(page, `03-候補-${tag}`);

  // 動きを作る → 確かめる
  await page.click("[data-g2d-animate]");
  await page.waitForSelector("[data-g2d-card='editor']", { timeout: 20000 });
  await page.waitForFunction(() => document.querySelector("[data-g2d-stage] canvas")?.dataset.loaded === "true");
  const first = await frameNow(page);
  await page.waitForFunction((before) => document.querySelector("[data-g2d-stage]")?.dataset.frame !== before, first, { timeout: 5000 });
  check(`${tag}: 動きは開いたときからループで再生している`, (await page.getAttribute("[data-g2d-stage]", "data-playing")) === "true");
  const stage = await pixelFacts(page, "[data-g2d-stage] canvas");
  check(`${tag}: 再生は整数倍・にじみなし`, stage && stage.scale >= 2 && stage.width === 32 * stage.scale && stage.cssWidth === stage.width && stage.blocky && stage.alphaSteps === 0, JSON.stringify(stage));
  check(`${tag}: いまの段が帯の中で見えている`, await page.evaluate(() => { const strip = document.querySelector(".g2d-steps").getBoundingClientRect(); const now = document.querySelector(".g2d-steps [data-state='current']").getBoundingClientRect(); return now.left >= strip.left - 1 && now.right <= strip.right + 1; }));
  check(`${tag}: 手順は 4 段目。書き出しへも進める`, (await page.getAttribute(".g2d-steps [data-step='4']", "data-state")) === "current" && !(await page.isDisabled(".g2d-steps [data-step='5']")));
  await fits(page, `${tag} 動き`);
  await shot(page, `04-動きを確かめる-${tag}`);

  // コマを押すと止まる・外す・並べ替える
  await page.click("[data-g2d-frames] [data-frame-id] >> nth=1");
  check(`${tag}: コマを押すと止めて、そのコマを出す`, (await page.getAttribute("[data-g2d-stage]", "data-playing")) === "false" && (await frameNow(page)) === "1");
  const ids = () => page.locator("[data-g2d-frames] [data-frame-id]").evaluateAll((nodes) => nodes.map((node) => node.dataset.frameId));
  const before = await ids();
  await page.click("[data-g2d-move='1']");
  const moved = await ids();
  check(`${tag}: コマを後ろへ動かせる`, moved[2] === before[1] && moved[1] === before[2]);
  await page.click("[data-g2d-toggle]");
  check(`${tag}: コマを外すと印が付き、使う数が減る（消えはしない）`, (await page.locator("[data-g2d-frames] [data-enabled='false']").count()) === 1 && (await page.locator("[data-g2d-frames] [data-frame-id]").count()) === before.length);
  // 拡大は選んだ整数倍になる
  await page.click("[data-g2d-card='editor'] .fk-chip:has-text('×2')");
  check(`${tag}: 拡大 ×2 は 2 倍ちょうど`, (await pixelFacts(page, "[data-g2d-stage] canvas")).width === 64);
  await page.locator("[data-g2d-card='editor'] .fk-chip", { hasText: /自動（|Auto \(/ }).click();
  await page.click("[data-g2d-play]");
  await shot(page, `05-コマを外す-${tag}`);

  // 書き出し（見本はシートだけ）
  await page.click(".g2d-steps [data-step='5']");
  await page.waitForTimeout(500);
  const downloads = [];
  page.on("download", (item) => downloads.push(item));
  await page.click("[data-g2d-download]");
  await page.waitForFunction(() => (document.querySelector("[data-g2d-export-note]")?.textContent || "").includes(".json"), null, { timeout: 10000 });
  await page.waitForTimeout(500);
  const names = downloads.map((item) => item.suggestedFilename()).sort();
  check(`${tag}: シートは PNG と JSON の 2 つが出る`, names.length === 2 && names[0].endsWith(".json") && names[1].endsWith(".png"), names.join(","));
  const json = downloads.find((item) => item.suggestedFilename().endsWith(".json"));
  if (json) {
    const meta = JSON.parse(readFileSync(await json.path(), "utf8"));
    const idle = meta.animations.find((item) => item.action === "idle");
    check(`${tag}: JSON に動作ごとのコマの位置と長さが入り、外したコマは入らない`, meta.animations.length === 3 && idle && idle.frames.length === before.length - 1 && idle.frames.every((frame) => frame.duration_ms > 0), JSON.stringify(meta.animations.map((item) => [item.action, item.frames.length])));
  }
  await page.click("[data-g2d-card='export'] .fk-chip:has-text('GIF')");
  await page.click("[data-g2d-download]");
  await page.waitForSelector("[data-g2d-card='export'] .fk-notice");
  await shot(page, `06-書き出し-${tag}`, { top: false });

  // 一覧へ戻ると、いま作ったものが並んでいて、開き直せる
  await page.click("[data-g2d-back]");
  await page.waitForSelector("[data-g2d='form']");
  check(`${tag}: 作ったものが一覧に並ぶ`, (await page.locator("[data-sprite][data-origin='workspace']").count()) === 1);
  await page.click("[data-sprite][data-origin='agent'] >> nth=0");
  await page.waitForSelector("[data-g2d-card='editor']");
  check(`${tag}: OpenCode で作ったものを開いて、動きを確かめられる`, (await page.locator(".g2d-head .fk-badge").count()) === 1 && (await page.locator("[data-g2d-frames] [data-frame-id]").count()) >= 2);
  await shot(page, `07-OpenCodeで作った素材-${tag}`);

  // ほかの入口へ移って戻っても、開いていた素材が残る。既存の画面はそのまま。
  await page.click("[data-purpose='image']");
  check(`${tag}: 画像を作る へ戻ると、元の画面が出て 2D の画面は消える`, (await page.locator("#view-create").isVisible()) && (await page.locator(".g2d").count()) === 0);
  await page.click("[data-purpose='3d']");
  check(`${tag}: 3D の画面もそのまま`, await page.locator("[data-view='web-blender']").first().isVisible());
  await page.click("[data-purpose='game2d']");
  check(`${tag}: 戻ると、開いていた素材が残っている`, (await page.locator("[data-g2d-card='editor']").count()) === 1);
  if (locale === "en") {
    const text = await page.evaluate(() => document.querySelector(".fk-main")?.innerText || "");
    const left = text.split("\n").filter((line) => JAPANESE.test(line)).slice(0, 4);
    check(`${tag}: 英語の画面に日本語が残っていない`, left.length === 0, left.join(" / "));
  }
  check(`${tag}: コンソールにエラーなし`, errors.length === 0, errors.join(" | "));
  await context.close();
}

await flow("pc-ja", { width: 1280, height: 900 });
await flow("phone-ja", { width: 390, height: 844 });
await flow("phone-320-dark-en", { width: 320, height: 700 }, { locale: "en", scheme: "dark" });

/* 待ちの理由（GPU をほかが使っている）と、中止。 */
{
  const { context, page, errors } = await open({ width: 390, height: 844, demo: { speed: 1, wait: true } });
  await page.click("[data-purpose='game2d']");
  await page.fill("#g2d-description", "木の宝箱");
  await page.click("[data-g2d-submit]");
  await page.waitForSelector("[data-g2d-job] .fk-wait");
  const wait = await page.innerText("[data-g2d-job]");
  check("待ち: 理由・順番・見込み・使用中の相手を出す（既存の JobCard）", /GPU/.test(wait) && /2/.test(wait) && /LLM/.test(wait), wait.replace(/\n/g, " / ").slice(0, 160));
  await shot(page, "08-順番待ち-phone-ja");
  await page.click("[data-g2d-job] button:has-text('中止')");
  await page.waitForSelector("[data-g2d='form']");
  check("中止: 設定へ戻り、書いた内容は残る", (await page.inputValue("#g2d-description")) === "木の宝箱" && /中止/.test(await page.innerText("[data-g2d='form']")));
  check("待ち: コンソールにエラーなし", errors.length === 0, errors.join(" | "));
  await context.close();
}

/* 失敗（GPU の順番待ちの時間切れ）: 何が起きたかを 1 文で出し、やり直せる。 */
{
  const { context, page } = await open({ width: 1280, height: 900, demo: { speed: 8, fail: "resource_wait_expired" } });
  await page.click("[data-purpose='game2d']");
  await page.fill("#g2d-description", "青い爆発");
  await page.click("[data-g2d-submit]");
  await page.waitForSelector("[data-g2d-failed]", { timeout: 15000 });
  check("失敗: GPU の順番待ちの時間切れを 1 文で出し、やり直しと設定への戻りを出す", /GPU/.test(await page.innerText("[data-g2d-failed]")) && (await page.locator("[data-g2d-retry]").count()) === 1);
  await shot(page, "09-失敗-pc-ja");
  await context.close();
}

/* エキスパート: 細かい設定が開く。切ったあとも、変えた設定が効いていることを見せる。 */
{
  const { context, page } = await open({ width: 1280, height: 900, expert: true });
  await page.click("[data-purpose='game2d']");
  await page.waitForSelector("[data-g2d-expert]");
  check("エキスパート: 候補の数・視点・輪郭線・コマ数・シードが出る", (await page.locator("[data-g2d-expert] .fk-field").count()) === 5);
  await page.fill("#g2d-seed", "42");
  await shot(page, "10-エキスパート-pc-ja");
  await page.click("[data-fk-expert]");
  await page.waitForSelector("[data-g2d-card='settings'] [data-hidden-active]");
  check("エキスパートを切っても、変えた設定が効いていることを見せる", /シード/.test(await page.innerText("[data-g2d-card='settings'] [data-hidden-active]")));
  await page.click("[data-g2d-reset]");
  check("「おまかせに戻す」で既定へ戻る", (await page.locator("[data-g2d-card='settings'] [data-hidden-active]").count()) === 0);
  await context.close();
}

/* 実サーバー（見本ではない。fake worker）: 画面 → `sprites.*` → job → asset → 画面。動きは GPU を使わない動作（待機・点滅）だけ選ぶ。 */
async function realFlow(tag, viewport, { locale = "ja" } = {}) {
  // 画面の外（agent の道）で作った素材が、同じ一覧に並ぶことを見せるために 1 つ作っておく。
  const api = async (path, body) => (await fetch(new URL(path, base), { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body) })).json();
  const made = await api("api/v1/jobs", { operation: "image.generate", intent: "a small robot", constraints: { width: 512, height: 512, seed: 7 } });
  let terminal;
  for (let i = 0; i < 100; i += 1) { terminal = await (await fetch(new URL(`api/v1/jobs/${made.id}`, base))).json(); if (["succeeded", "failed", "canceled"].includes(terminal.status)) break; await new Promise((r) => setTimeout(r, 100)); }
  await api("api/v1/sprite/postprocess", { asset_ids: [terminal.asset_ids[0]], name: "robot", sprite: { size: 16 } });

  const { context, page, errors } = await open({ ...viewport, locale, demo: null });
  await page.click("[data-purpose='game2d']");
  await page.waitForSelector("[data-g2d='form']");
  await page.waitForSelector("[data-g2d-list] [data-sprite]");
  check(`${tag} 実サーバー: 見本の注意書きは出ない`, (await page.locator("[data-g2d-demo-note]").count()) === 0);
  check(`${tag} 実サーバー: 画面の外で作った素材が同じ一覧に並ぶ`, (await page.locator("[data-sprite][data-origin='agent']").count()) >= 1);
  check(`${tag} 実サーバー: 同梱のパレットがサーバーの一覧から出る`, (await page.locator("#g2d-palette option", { hasText: "PICO-8" }).count()) === 1);
  await page.fill("#g2d-description", locale === "en" ? "A small red potion" : "小さな赤い薬びん");
  // 動作は GPU を使わないものだけ（待機・点滅）。種類を「物」にして、先に選んである動作を外す。
  await page.click("[data-g2d-card='describe'] .fk-chip >> nth=2");
  for (const chip of await page.locator("[data-g2d-field='actions'] .fk-chip[aria-pressed='true']").all()) {
    if (!/待機|Idle/.test(await chip.innerText())) await chip.click();
  }
  await page.locator("[data-g2d-field='actions'] .fk-chip", { hasText: /点滅|Flash/ }).click();
  await page.click("[data-g2d-submit]");
  await page.waitForSelector("[data-g2d-card='candidates'] [data-candidate]", { timeout: 30000 });
  await page.waitForFunction(() => [...document.querySelectorAll("[data-candidate] canvas")].every((node) => node.dataset.loaded === "true"));
  check(`${tag} 実サーバー: 候補が 4 枚（サーバーが作った絵）`, (await page.locator("[data-candidate]").count()) === 4);
  await shot(page, `20-実サーバー-候補-${tag}`);
  await page.click("[data-candidate] >> nth=2");
  await page.click("[data-g2d-animate]");
  await page.waitForSelector("[data-g2d-card='editor']", { timeout: 30000 });
  await page.waitForFunction(() => document.querySelector("[data-g2d-stage] canvas")?.dataset.loaded === "true");
  const frameIds = () => page.locator("[data-g2d-frames] [data-frame-id]").evaluateAll((nodes) => nodes.map((node) => node.dataset.frameId));
  const before = await frameIds();
  check(`${tag} 実サーバー: 動きのコマが届き再生している`, before.length >= 2 && (await page.getAttribute("[data-g2d-stage]", "data-playing")) === "true", before.join(","));
  await page.click("[data-g2d-frames] [data-frame-id] >> nth=1");
  await page.click("[data-g2d-move='1']");
  await page.click("[data-g2d-toggle]");
  await page.waitForTimeout(800);
  check(`${tag} 実サーバー: 保存に失敗していない`, (await page.locator("[data-g2d-card='editor'] [role='alert']").count()) === 0);
  await shot(page, `21-実サーバー-コマを外す-${tag}`);
  // 読み込み直しても、外した・並べ替えた結果が残る（asset の版として保存されている）。
  await page.reload({ waitUntil: "networkidle" });
  await page.waitForSelector("#app[aria-busy='false']");
  await page.click("[data-purpose='game2d']");
  await page.waitForSelector("[data-sprite][data-origin='workspace']");
  await page.click("[data-sprite][data-origin='workspace'] >> nth=0");
  await page.waitForSelector("[data-g2d-card='editor']");
  const after = await frameIds();
  check(`${tag} 実サーバー: 読み直しても、並べ替えと「外した」が残る`, after.length === before.length && after[1] === before[2] && (await page.locator("[data-g2d-frames] [data-enabled='false']").count()) === 1, `${before} -> ${after}`);
  // 書き出し: シート（PNG + JSON）。asset として届き、既存の保存の道（ダウンロード）で取れる。
  await page.click(".g2d-steps [data-step='5']");
  const downloads = [];
  page.on("download", (item) => downloads.push(item));
  await page.click("[data-g2d-download]");
  for (let i = 0; i < 60 && downloads.length < 2; i += 1) await page.waitForTimeout(250);
  const names = downloads.map((item) => item.suggestedFilename());
  check(`${tag} 実サーバー: シートの PNG とコマの JSON が届く`, names.some((n) => n.endsWith(".png")) && names.some((n) => n.endsWith("-bundle.zip")), names.join(","));
  await shot(page, `22-実サーバー-書き出し-${tag}`, { top: false });
  // ライブラリの sprite のカードから、同じ素材の画面で開ける。
  await page.click("[data-nav='library']");
  await page.waitForSelector("#library-grid .card");
  const cards = await page.locator("#library-grid .card").count();
  let opened = false;
  for (let i = 0; i < Math.min(cards, 12) && !opened; i += 1) {
    await page.locator("#library-grid .card").nth(i).click();
    opened = await page.waitForSelector("[data-g2d-card='editor']", { timeout: 1500 }).then(() => true, () => false);
    if (!opened) { await page.keyboard.press("Escape"); await page.click("[data-nav='library']"); await page.waitForSelector("#library-grid .card"); }
  }
  check(`${tag} 実サーバー: ライブラリのカードから素材の画面で開ける`, opened);
  await fits(page, `${tag} 実サーバー`);
  check(`${tag} 実サーバー: コンソールにエラーなし`, errors.length === 0, errors.join(" | "));
  await context.close();
}
await realFlow("real-pc-ja", { width: 1280, height: 900 });
await realFlow("real-phone-en", { width: 390, height: 844 }, { locale: "en" });

/* 機能がまだ入っていないサーバー（見本なし）: 普段も端末内ツールが使え、生成は出さない。 */
{
  const { context, page, errors } = await open({ width: 1280, height: 900, demo: null, withoutCapability: true });
  check("生成機能が無いあいだも普段の 2D 入口で端末内ツールが使える", (await page.locator("[data-purpose='game2d']").count()) === 1 && (await page.locator("[data-purpose]").count()) === 4);
  await page.click("[data-purpose='game2d']");
  await page.waitForSelector("[data-g2d='unavailable']");
  check("生成機能が無いときは案内と端末内ツールを出す（生成ボタンは出さない）", (await page.locator("[data-g2d-unavailable]").isVisible()) &&
        (await page.locator("[data-g2d-submit], [data-concept-open]").count()) === 0 &&
        (await page.locator("[data-review-open]").isVisible()) && (await page.locator("[data-ship-open]").isVisible()));
  await page.click("[data-fk-expert]");
  check("エキスパートに切り替えた後も端末内ツールは残る", (await page.locator("[data-g2d-local]").isVisible()) && (await page.locator("[data-g2d-submit]").count()) === 0);
  await shot(page, "11-機能がまだ無い-pc-ja");
  check("機能が無いあいだ: コンソールにエラーなし", errors.length === 0, errors.join(" | "));
  await context.close();
  await setPrefs({ expert: false });
}

await browser.close();
console.log(`\n合格 ${passes.length} 件 / 不合格 ${failures.length} 件`);
for (const failure of failures) console.log(" ✗", failure);
console.log(`写し: ${out}`);
process.exit(failures.length ? 1 : 0);
