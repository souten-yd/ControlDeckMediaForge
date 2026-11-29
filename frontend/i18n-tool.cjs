// 画面の文の日英をそろえるための道具（ビルドの検査と、文を足したときの下ごしらえ）。
//
//   node frontend/i18n-tool.cjs check          辞書の漏れを確かめる（node frontend/build.mjs --check が呼ぶ）
//   node frontend/i18n-tool.cjs missing        英語が無い文を JSON の配列で出す
//   node frontend/i18n-tool.cjs wrap           legacy/workspace.js の日本語の文を L("…") で包む（何度走らせても同じ結果）
//   node frontend/i18n-tool.cjs merge <json>   {"日本語": "English"} の JSON を legacy/en.ts へ足す
//
// 文の持ち方は 2 つある。
//   1) 殻（React）: キーの辞書 src/messages.ts。t("activity.running") のように使う。
//   2) 中身（legacy/workspace.js・index.html）: 日本語の文そのものが鍵で、英語は src/legacy/en.ts（gettext と同じ形）。
//      関数の中の文は L("…") / L("…{0}…", [値]) を通す。モジュール直下の表（PHASE_TEXT など）は localized({...}) で包み、
//      読むたびに画面の言語へ訳す。HTML に直接書いた文は、platform.ts の localizeTree が同じ辞書で置き換える。
const fs = require("node:fs");
const path = require("node:path");
const ts = require("typescript");

const here = __dirname;
const WORKSPACE = path.join(here, "src/legacy/workspace.js");
const EN_FILE = path.join(here, "src/legacy/en.ts");
const HTML = path.join(here, "index.html");
const MESSAGES = path.join(here, "src/messages.ts");
const JA = /[぀-ヿ㐀-鿿]/;

/* ── 包まない場所 ─────────────────────────────────────────────────────── */
// 自分で訳す関数の引数。
const SELF_TRANSLATING = new Set(["L", "labelled", "localized"]);
// 文を「見せる」のではなく「比べる・探す」ための呼び出し。
const MATCHING_METHODS = new Set(["includes", "startsWith", "endsWith", "indexOf", "test", "match", "replace", "replaceAll", "split", "has", "get", "set", "delete", "querySelector", "querySelectorAll", "closest", "matches", "getElementById"]);
const NON_DISPLAY_CALLEES = new Set(["Error", "TypeError", "RangeError", "RegExp"]);

function calleeName(call) {
  const callee = call.expression;
  if (ts.isIdentifier(callee)) return callee.text;
  if (ts.isPropertyAccessExpression(callee)) return callee.name.text;
  return "";
}

/** すでに日英を自前で持っている式（`lang.startsWith("en") ? … : …` など）の中か。 */
function inBilingual(node) {
  for (let current = node.parent; current; current = current.parent) {
    if (ts.isConditionalExpression(current) && /startsWith\(\s*["']en["']\s*\)|\benglish\b|isEnglish\(\)/i.test(current.condition.getText())) return true;
    if (ts.isPropertyAssignment(current) && ts.isIdentifier(current.name) && (current.name.text === "ja" || current.name.text === "en")
        && ts.isObjectLiteralExpression(current.parent) && current.parent.properties.some((item) => ts.isPropertyAssignment(item) && ts.isIdentifier(item.name) && item.name.text === "en")) return true;
  }
  return false;
}

function topLevelStatement(node) {
  let current = node;
  while (current.parent && !ts.isSourceFile(current.parent)) current = current.parent;
  return current;
}
/** 関数の中にあるか（モジュールが読み込まれたときではなく、呼ばれるたびに評価されるか）。 */
function inFunction(node) {
  for (let current = node.parent; current; current = current.parent) {
    if (ts.isFunctionLike(current)) return true;
  }
  return false;
}

function skipContext(node) {
  const parent = node.parent;
  if (!parent) return true;
  if (ts.isImportDeclaration(parent) || ts.isExportDeclaration(parent)) return true;
  if ((ts.isPropertyAssignment(parent) || ts.isMethodDeclaration(parent)) && parent.name === node) return true;
  if (ts.isElementAccessExpression(parent) && parent.argumentExpression === node) return true;
  if (ts.isCaseClause(parent)) return true;
  if (ts.isBinaryExpression(parent)) {
    const kind = parent.operatorToken.kind;
    if ([ts.SyntaxKind.EqualsEqualsToken, ts.SyntaxKind.EqualsEqualsEqualsToken, ts.SyntaxKind.ExclamationEqualsToken, ts.SyntaxKind.ExclamationEqualsEqualsToken].includes(kind)) return true;
  }
  if (ts.isCallExpression(parent) || ts.isNewExpression(parent)) {
    const name = calleeName(parent);
    if (SELF_TRANSLATING.has(name) || NON_DISPLAY_CALLEES.has(name)) return true;
    if (MATCHING_METHODS.has(name) && parent.arguments && parent.arguments.includes(node)) return true;
    if (ts.isPropertyAccessExpression(parent.expression) && ts.isIdentifier(parent.expression.expression) && parent.expression.expression.text === "console") return true;
  }
  if (ts.isArrayLiteralExpression(parent) && parent.parent && ts.isCallExpression(parent.parent) && calleeName(parent.parent) === "L") return true;
  return inBilingual(node);
}

const parse = (text) => ts.createSourceFile("workspace.js", text, ts.ScriptTarget.ES2022, true, ts.ScriptKind.JS);
const isPlain = (node) => ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node);
function ownText(node) {
  if (isPlain(node)) return node.text;
  if (ts.isTemplateExpression(node)) return node.head.text + node.templateSpans.map((span) => span.literal.text).join("");
  return "";
}
/** モジュール直下の表（オブジェクト・配列のリテラル）で、中に日本語の文があるもの。 */
function tableOf(node) {
  if (inFunction(node)) return null;
  const statement = topLevelStatement(node);
  if (!ts.isVariableStatement(statement)) return null;
  for (const declaration of statement.declarationList.declarations) {
    let init = declaration.initializer;
    if (!init || node.pos < init.pos || node.end > init.end) continue;
    if (ts.isCallExpression(init) && calleeName(init) === "localized") init = init.arguments[0];
    if (ts.isObjectLiteralExpression(init) || ts.isArrayLiteralExpression(init)) return { declaration, init };
  }
  return null;
}

/* ── 包む ─────────────────────────────────────────────────────────────── */
function wrapOnce(text) {
  const source = parse(text);
  const edits = [];
  const tables = new Map();
  const visit = (node) => {
    ts.forEachChild(node, visit);
    if (!(isPlain(node) || ts.isTemplateExpression(node)) || !JA.test(ownText(node)) || skipContext(node)) return;
    const table = tableOf(node);
    if (table) {
      const init = table.declaration.initializer;
      if (!(ts.isCallExpression(init) && calleeName(init) === "localized")) tables.set(init.pos, init);
      return;
    }
    if (!inFunction(node)) return; // モジュール直下の単独の文は、表にするか、使う所で L を通す（check が知らせる）
    // 中にまだ包んでいない文があるなら、そちらを先に（次の回で外側を包む）。
    let pending = false;
    const inner = (child) => { if (pending) return; if (child !== node && (isPlain(child) || ts.isTemplateExpression(child)) && JA.test(ownText(child)) && !skipContext(child)) pending = true; ts.forEachChild(child, inner); };
    ts.forEachChild(node, inner);
    if (pending) return;
    if (isPlain(node)) {
      edits.push([node.getStart(), node.end, `L(${JSON.stringify(node.text)})`]);
    } else {
      let phrase = node.head.text;
      const args = [];
      node.templateSpans.forEach((span, index) => { args.push(span.expression.getText()); phrase += `{${index}}${span.literal.text}`; });
      edits.push([node.getStart(), node.end, `L(${JSON.stringify(phrase)}, [${args.join(", ")}])`]);
    }
  };
  visit(source);
  for (const init of tables.values()) edits.push([init.getStart(), init.end, `localized(${init.getText()})`]);
  if (!edits.length) return null;
  // 重なる編集（表の中の文など）は外側だけを当てる。
  edits.sort((left, right) => right[0] - left[0] || right[1] - left[1]);
  let out = text;
  let floor = Infinity;
  for (const [start, end, replacement] of edits) {
    if (end > floor) continue;
    out = out.slice(0, start) + replacement + out.slice(end);
    floor = start;
  }
  return out === text ? null : out;
}

function wrap() {
  let text = fs.readFileSync(WORKSPACE, "utf8");
  let passes = 0;
  for (;;) {
    const next = wrapOnce(text);
    if (!next) break;
    text = next;
    if (++passes > 12) throw new Error("wrap did not converge");
  }
  fs.writeFileSync(WORKSPACE, text);
  console.log(`wrap: ${passes} pass(es)`);
}

/* ── 集める ───────────────────────────────────────────────────────────── */
function phrasesInWorkspace() {
  const source = parse(fs.readFileSync(WORKSPACE, "utf8"));
  const phrases = new Map(); // 文 → 行
  const loose = [];          // L を通らない、モジュール直下の単独の文
  const line = (node) => source.getLineAndCharacterOfPosition(node.getStart()).line + 1;
  const visit = (node) => {
    ts.forEachChild(node, visit);
    if (ts.isCallExpression(node) && calleeName(node) === "labelled" && node.arguments[1] && isPlain(node.arguments[1])) {
      if (JA.test(node.arguments[1].text) && !phrases.has(node.arguments[1].text)) phrases.set(node.arguments[1].text, line(node));
      return;
    }
    if (ts.isCallExpression(node) && calleeName(node) === "L" && node.arguments[0] && isPlain(node.arguments[0])) {
      if (JA.test(node.arguments[0].text) && !phrases.has(node.arguments[0].text)) phrases.set(node.arguments[0].text, line(node));
      return;
    }
    if (!(isPlain(node) || ts.isTemplateExpression(node)) || !JA.test(ownText(node)) || skipContext(node)) return;
    const table = tableOf(node);
    if (table) {
      // 表の中で "…" + "…" と分けて書いた文は、つないだ 1 文が値になる。
      let top = node;
      while (ts.isBinaryExpression(top.parent) && top.parent.operatorToken.kind === ts.SyntaxKind.PlusToken) top = top.parent;
      if (top !== node) {
        const leaves = [];
        const flatten = (item) => { if (ts.isBinaryExpression(item)) { flatten(item.left); flatten(item.right); } else leaves.push(item); };
        flatten(top);
        if (leaves.every(isPlain)) {
          const joined = leaves.map((leaf) => leaf.text).join("");
          if (!phrases.has(joined)) phrases.set(joined, line(top));
          return;
        }
      }
      if (isPlain(node)) { if (!phrases.has(node.text)) phrases.set(node.text, line(node)); }
      else loose.push(`${line(node)}: 表の中のテンプレート文字列は訳せません（関数にして L を通す）: ${node.getText().slice(0, 60)}`);
      return;
    }
    loose.push(`${line(node)}: L を通っていない文: ${node.getText().slice(0, 60)}`);
  };
  visit(source);
  return { phrases, loose };
}

function phrasesInHtml() {
  const html = fs.readFileSync(HTML, "utf8").replace(/<!--[\s\S]*?-->/g, "").replace(/<script[\s\S]*?<\/script>/g, "").replace(/<svg[\s\S]*?<\/svg>/g, "");
  const phrases = new Set();
  for (const match of html.matchAll(/>([^<>]+)</g)) {
    const value = match[1].trim().replace(/\s+/g, " ");
    if (JA.test(value)) phrases.add(decode(value));
  }
  for (const match of html.matchAll(/\b(?:title|aria-label|placeholder|alt)="([^"]*)"/g)) {
    const value = match[1].trim().replace(/\s+/g, " ");
    if (JA.test(value)) phrases.add(decode(value));
  }
  return phrases;
}
const decode = (value) => value.replace(/&amp;/g, "&").replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&quot;/g, '"').replace(/&#39;/g, "'");

function readEn() {
  const text = fs.readFileSync(EN_FILE, "utf8");
  const start = text.indexOf("{", text.indexOf("export const EN"));
  const end = text.lastIndexOf("}");
  return new Function(`return (${text.slice(start, end + 1)});`)();
}

function writeEn(dictionary) {
  const lines = Object.entries(dictionary).map(([ja, en]) => `  ${JSON.stringify(ja)}: ${JSON.stringify(en)},`);
  fs.writeFileSync(EN_FILE, `/** 中身（legacy/workspace.js・index.html）の日本語の文 → 英語。\n *  文を足したら \`node frontend/i18n-tool.cjs missing\` で漏れを見て、ここへ足す（\`{0}\` は差し込む値）。\n *  \`node frontend/build.mjs --check\` が、英語の無い文と差し込みの数の違いを見つけて止める。 */\nexport const EN: Record<string, string> = {\n${lines.join("\n")}\n};\n`);
}

function allPhrases() {
  const { phrases, loose } = phrasesInWorkspace();
  const all = new Map(phrases);
  for (const phrase of phrasesInHtml()) if (!all.has(phrase)) all.set(phrase, 0);
  return { all, loose };
}

function missing() {
  const en = readEn();
  const { all } = allPhrases();
  return [...all.keys()].filter((phrase) => !(phrase in en));
}

/* ── キーの辞書（messages.ts） ────────────────────────────────────────── */
function checkMessages() {
  const text = fs.readFileSync(MESSAGES, "utf8");
  const section = (name) => {
    const start = text.indexOf(`  ${name}: {`);
    const end = text.indexOf("\n  },", start);
    return new Set([...text.slice(start, end).matchAll(/^\s*"([^"]+)":/gm)].map((match) => match[1]));
  };
  const ja = section("ja");
  const en = section("en");
  const problems = [];
  for (const key of ja) if (!en.has(key)) problems.push(`英語に無いキー: ${key}`);
  for (const key of en) if (!ja.has(key)) problems.push(`日本語に無いキー: ${key}`);
  const kit = fs.readFileSync(path.join(here, "vendor/forge-kit.js"), "utf8");
  for (const name of fs.readdirSync(path.join(here, "src"))) {
    if (!/\.tsx?$/.test(name)) continue;
    for (const match of fs.readFileSync(path.join(here, "src", name), "utf8").matchAll(/\bt\(\s*"([^"]+)"/g)) {
      const key = match[1];
      if (ja.has(key)) continue;
      if (key.startsWith("fk.") && kit.includes(`"${key}"`)) continue;
      problems.push(`辞書に無いキー: ${key}（${name}）`);
    }
  }
  return problems;
}

function check() {
  const problems = checkMessages();
  const en = readEn();
  const { all, loose } = allPhrases();
  problems.push(...loose);
  for (const [phrase, line] of all) {
    if (!(phrase in en)) { problems.push(`英語が無い文${line ? `（workspace.js:${line}）` : "（index.html）"}: ${phrase.slice(0, 70)}`); continue; }
    const want = new Set(phrase.match(/\{\d+\}/g) || []);
    const got = new Set(String(en[phrase]).match(/\{\d+\}/g) || []);
    if ([...want].some((slot) => !got.has(slot)) || [...got].some((slot) => !want.has(slot))) problems.push(`差し込みの数が違う: ${phrase.slice(0, 60)}`);
    if (JA.test(en[phrase])) problems.push(`英語の側に日本語が残っている: ${phrase.slice(0, 60)}`);
  }
  // サーバーが返す選択肢の名前（creative/templates.json の label）。
  const templatesText = fs.readFileSync(path.join(here, "src/legacy/en-templates.ts"), "utf8");
  const templates = new Function(`return (${templatesText.slice(templatesText.indexOf("{", templatesText.indexOf("export const")), templatesText.lastIndexOf("}") + 1)});`)();
  const collect = (value) => {
    if (Array.isArray(value)) value.forEach(collect);
    else if (value && typeof value === "object") for (const [key, item] of Object.entries(value)) { if (key === "label" && typeof item === "string" && JA.test(item) && !(item in templates) && !(item in en)) problems.push(`英語が無い選択肢（creative/templates.json）: ${item}`); collect(item); }
  };
  collect(JSON.parse(fs.readFileSync(path.join(here, "../creative/templates.json"), "utf8")));
  if (problems.length) {
    console.error(`辞書の検査: ${problems.length} 件\n` + problems.slice(0, 60).join("\n") + (problems.length > 60 ? `\n…ほか ${problems.length - 60} 件` : ""));
    process.exit(1);
  }
  console.log(`辞書の検査: 文 ${all.size} 件・訳 ${Object.keys(en).length} 件・過不足なし`);
}

const command = process.argv[2];
if (command === "wrap") wrap();
else if (command === "missing") process.stdout.write(JSON.stringify(missing(), null, 1) + "\n");
else if (command === "merge") {
  const dictionary = readEn();
  const added = JSON.parse(fs.readFileSync(process.argv[3], "utf8"));
  const { all } = allPhrases();
  for (const [ja, english] of Object.entries(added)) dictionary[ja] = english;
  // 画面に出る順（出どころの順）に並べ、使われなくなった文は落とす。
  const ordered = {};
  for (const phrase of all.keys()) if (phrase in dictionary) ordered[phrase] = dictionary[phrase];
  writeEn(ordered);
  console.log(`merge: ${Object.keys(ordered).length} 件（残り ${[...all.keys()].filter((phrase) => !(phrase in ordered)).length} 件）`);
} else if (command === "check") check();
else { console.error("usage: i18n-tool.cjs check | missing | wrap | merge <json>"); process.exit(2); }
