// フロントのビルド。MediaForge の画面（app.js / app.css）を作る。
//
// 共通の UI キット（vendor/forge-kit.*）はここでは作らない。正本は
// ControlDeckSonicForge/frontend/kit で、ビルド済みの 3 枚（js・css・json）をそのまま写して使う
// （写した側では編集しない。json の sha256 で同じものかを確かめる）。型定義
// （vendor/forge-kit-types/）も同じ版のキットから `tsc --declaration` で作ったものを写してある。
//
// 取得はしない。esbuild・typescript はリポジトリ直下の node_modules から読む
// （ControlDeck 本体の frontend/node_modules への symlink で足りる）。成果物はコミットする。
// three-viewer.js は別のビルド（package.json の build:viewer・esbuild 0.28.2）で、ここでは触らない。
//
//   node frontend/build.mjs            作る
//   node frontend/build.mjs --check    型と辞書（日英の過不足・訳の漏れ）を確かめてから作り、コミット済みの成果物と同じか比べる
import { createHash } from "node:crypto";
import { existsSync, readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { spawnSync } from "node:child_process";

const here = dirname(fileURLToPath(import.meta.url));
const require = createRequire(join(here, "build.mjs"));
let esbuild;
try { esbuild = require("esbuild"); }
catch {
  console.error("esbuild が見つかりません。リポジトリ直下に node_modules を置いてください（ControlDeck の frontend/node_modules への symlink で足ります。取得は不要です）。");
  process.exit(2);
}
const check = process.argv.includes("--check");
const outputs = ["app.js", "app.css"];
const before = Object.fromEntries(outputs.map((name) => [name, existsSync(join(here, name)) ? readFileSync(join(here, name), "utf8") : null]));

// 1) 写したキットが、記録した版・sha256 のものであること。
const kit = JSON.parse(readFileSync(join(here, "vendor/forge-kit.json"), "utf8"));
const sha = (name) => createHash("sha256").update(readFileSync(join(here, name))).digest("hex");
for (const [name, digest] of Object.entries(kit.files)) {
  if (sha(`vendor/${name}`) !== digest) { console.error(`vendor/${name} が forge-kit.json の sha256 と合いません（写した側で編集しない。SonicForge の kit を直して配り直す）`); process.exit(1); }
}

if (check) {
  const tsc = spawnSync(process.execPath, [require.resolve("typescript/bin/tsc"), "-p", join(here, "tsconfig.json")], { stdio: "inherit" });
  if (tsc.status !== 0) process.exit(tsc.status ?? 1);
}

const common = {
  bundle: true, minify: true, legalComments: "none", target: ["es2021", "safari15"], charset: "utf8",
  logLevel: "warning", define: { "process.env.NODE_ENV": '"production"' }, jsx: "automatic",
};
// 2) 画面。React とキットはバンドルに入れず、ForgeKit から受け取る。
const fromKit = {
  name: "forge-kit-globals",
  setup(build) {
    const map = { "react": "ForgeKit.React", "react-dom/client": "ForgeKit.ReactDOMClient", "react/jsx-runtime": "ForgeKit.ReactJsxRuntime", "@forge/kit": "ForgeKit" };
    build.onResolve({ filter: /^(react|react-dom\/client|react\/jsx-runtime|@forge\/kit)$/ }, (args) => ({ path: args.path, namespace: "forge-kit" }));
    build.onLoad({ filter: /.*/, namespace: "forge-kit" }, (args) => ({ contents: `module.exports = ${map[args.path]};`, loader: "js" }));
  },
};
await esbuild.build({ ...common, entryPoints: [join(here, "src/main.tsx")], format: "iife", plugins: [fromKit], outfile: join(here, "app.js") });
await esbuild.build({ ...common, entryPoints: [join(here, "src/app.css")], outfile: join(here, "app.css") });

// サーバーは <script> / <style> の中へそのまま差し込む。閉じタグが混ざると HTML が壊れる。
for (const name of ["vendor/forge-kit.js", "app.js"]) {
  if (/<\/script|<!--/i.test(readFileSync(join(here, name), "utf8"))) { console.error(`${name} に </script か <!-- が含まれています`); process.exit(1); }
}
for (const name of ["vendor/forge-kit.css", "app.css"]) {
  if (/<\/style/i.test(readFileSync(join(here, name), "utf8"))) { console.error(`${name} に </style が含まれています`); process.exit(1); }
}

if (check) {
  // 辞書の検査（frontend/i18n-tool.cjs）。
  //  1) キーの辞書（src/messages.ts）: 日本語にあって英語に無い（またはその逆）キー、t("…") で使っているのに無いキー
  //  2) 文の辞書（src/legacy/en.ts）: 中身の日本語の文（L("…")・index.html の文字）に英語が無いもの
  const phrases = spawnSync(process.execPath, [join(here, "i18n-tool.cjs"), "check"], { stdio: "inherit" });
  if (phrases.status !== 0) process.exit(phrases.status ?? 1);
  const stale = outputs.filter((name) => before[name] !== readFileSync(join(here, name), "utf8"));
  if (stale.length) { console.error(`コミット済みの成果物がソースと合っていません: ${stale.join(", ")}（node frontend/build.mjs を実行してコミットしてください）`); process.exit(1); }
}
for (const name of outputs) console.log(`${name}\t${readFileSync(join(here, name)).length} bytes`);
