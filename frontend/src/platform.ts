import { connectHost, createStore, getLocale, onLocaleChange, type JobView } from "@forge/kit";
import { EN as PHRASES } from "./legacy/en";
import { TEMPLATES_EN } from "./legacy/en-templates";
import { createRpcSocket } from "./transport";

/** 画面の土台。共通の UI キット（ForgeKit）と、MediaForge の中身（legacy/workspace.js）のあいだに立つ。
 *
 *  ここが持つもの: ホストの橋・通信・殻（React）と中身が共有する小さな状態・文の辞書。
 *  legacy/workspace.js は React を使っていない（素の DOM）。殻・入口・進捗・状況はキットの部品で描き、
 *  中身とはこの `ui` を通してだけやり取りする。 */
/** 文の辞書（中身の文 + サーバーが返す選択肢の名前）。 */
const EN: Record<string, string> = { ...TEMPLATES_EN, ...PHRASES };

export const host = connectHost({ title: "MediaForge" });
export const rpc = createRpcSocket({ host });
/** ControlDeck を通さずに開いている（HTTP で動く）か。 */
export const standalone = !rpc.proxied;

export type View = "create" | "library" | "activity" | "settings";
export type Purpose = "image" | "photo" | "video" | "3d" | "game2d";
export const VIEWS: View[] = ["create", "library", "activity", "settings"];
export const PURPOSES: Purpose[] = ["image", "photo", "video", "3d", "game2d"];

export interface UiState {
  ready: boolean;
  view: View;
  purpose: Purpose;
  /** 作る画面で見ている仕事（1 件）。進み具合・待ちの理由をここから描く。 */
  stage: JobView | null;
  /** モデルの取得・評価（設定の外でも帯で見せる）。 */
  modelOperation: (JobView & { operationId: string }) | null;
  /** 中身の状態（capabilities・jobs・batches）が変わるたびに増える。殻はこれを見て描き直す。 */
  revision: number;
  /** 状況を読み込めなかった。 */
  activityError: boolean;
  /** 設定に要対応のことがある（使えるモデルが 1 つも無い、など）。 */
  attention: boolean;
  /** 受付中（送信の最中）。入口の切り替えを止める。 */
  locked: boolean;
  /** ライブラリから「ゲーム素材（2D）の画面で開く」と頼まれた素材の id。画面が開いたら null に戻す。 */
  game2dOpen: string | null;
}

export const ui = createStore<UiState>({
  ready: false, view: "create", purpose: "image", stage: null, modelOperation: null,
  revision: 0, activityError: false, attention: false, locked: false, game2dOpen: null,
});
export const touch = (): void => ui.set((state) => ({ revision: state.revision + 1 }));

/* ── 文の辞書 ─────────────────────────────────────────────────────────────
   中身（legacy）の文は日本語の文そのものを鍵にして、英語を legacy/en.ts に持つ（gettext と同じ形）。
   `{0}` `{1}` は差し込む値。訳が無い文は日本語のまま出る（空欄にしない）——漏れは
   `node frontend/build.mjs --check` が見つけて止める。 */
export function L(text: string, args?: unknown[]): string {
  let out = getLocale() === "en" ? (EN[text] ?? text) : text;
  if (args) for (let index = 0; index < args.length; index += 1) out = out.split(`{${index}}`).join(String(args[index]));
  return out;
}
export const isEnglish = (): boolean => getLocale() === "en";

/* モジュール直下の表（PHASE_TEXT・FAILURES など）は、読み込まれた時点では画面の言語が決まっていない
   （ホストの言語は橋が繋がってから届く）。表ごと包んでおき、文字列を読むたびにその時の言語へ訳す。 */
const tables = new WeakMap<object, object>();
export function localized<T extends object>(table: T): T {
  const cached = tables.get(table);
  if (cached) return cached as T;
  const proxy = new Proxy(table, {
    get(target, key, receiver) {
      const value = Reflect.get(target, key, receiver);
      if (typeof value === "string") return L(value);
      if (value && typeof value === "object" && (Array.isArray(value) || Object.getPrototypeOf(value) === Object.prototype)) return localized(value);
      return value;
    },
  });
  tables.set(table, proxy);
  return proxy as T;
}

/* HTML に直接書いてある文と、モジュールの定数に入っている文（L を通らないもの）を、画面の言語にあわせる。
   文字のまとまり（テキストノード・title・aria-label・placeholder・alt）が辞書の文と一致したときだけ置き換える。 */
const ATTRIBUTES = ["title", "aria-label", "placeholder", "alt"] as const;
const originalText = new WeakMap<Node, string>();
const originalAttr = new WeakMap<Element, Map<string, string>>();
const JAPANESE = /[぀-ヿ㐀-鿿]/;

function localizeText(node: Text): void {
  const english = getLocale() === "en";
  const saved = originalText.get(node);
  if (!english) {
    if (saved !== undefined) { originalText.delete(node); if (node.data !== saved) node.data = saved; }
    return;
  }
  const raw = node.data;
  if (!JAPANESE.test(raw)) return;
  // HTML の中の長い文は途中で折り返してある。空白をならしてから辞書を引く。
  const translated = EN[raw.trim().replace(/\s+/g, " ")];
  if (translated === undefined) return;
  originalText.set(node, raw);
  node.data = `${/^\s/.test(raw) ? " " : ""}${translated}${/\s$/.test(raw) ? " " : ""}`;
}

function localizeAttributes(element: Element): void {
  const english = getLocale() === "en";
  const saved = originalAttr.get(element);
  for (const name of ATTRIBUTES) {
    const value = element.getAttribute(name);
    if (!english) {
      const original = saved?.get(name);
      if (original !== undefined && value !== original) element.setAttribute(name, original);
      continue;
    }
    if (!value || !JAPANESE.test(value)) continue;
    const translated = EN[value.trim().replace(/\s+/g, " ")];
    if (translated === undefined) continue;
    const map = saved ?? new Map<string, string>();
    map.set(name, value);
    originalAttr.set(element, map);
    element.setAttribute(name, translated);
  }
  if (!english && saved) originalAttr.delete(element);
}

export function localizeTree(root: Node): void {
  if (root.nodeType === Node.TEXT_NODE) { localizeText(root as Text); return; }
  if (root.nodeType !== Node.ELEMENT_NODE && root.nodeType !== Node.DOCUMENT_FRAGMENT_NODE) return;
  if (root.nodeType === Node.ELEMENT_NODE) {
    const element = root as Element;
    if (element.tagName === "SCRIPT" || element.tagName === "STYLE") return;
    localizeAttributes(element);
    // <template> の中身は document の外にある。差し込む前に訳しておく。
    if (element.tagName === "TEMPLATE") localizeTree((element as HTMLTemplateElement).content);
  }
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT);
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    if (node.nodeType === Node.TEXT_NODE) localizeText(node as Text);
    else {
      const element = node as Element;
      if (element.tagName === "SCRIPT" || element.tagName === "STYLE") continue;
      localizeAttributes(element);
      if (element.tagName === "TEMPLATE") localizeTree((element as HTMLTemplateElement).content);
    }
  }
}

/** 画面の言語が変わったとき・中身が DOM を足したときに、文をあわせ続ける。 */
export function startLocalizer(root: HTMLElement, onChange: () => void): void {
  localizeTree(root);
  const observer = new MutationObserver((records) => {
    if (getLocale() !== "en") return;
    for (const record of records) {
      if (record.type === "characterData") { if (record.target.nodeType === Node.TEXT_NODE) localizeText(record.target as Text); continue; }
      if (record.type === "attributes") { localizeAttributes(record.target as Element); continue; }
      for (const node of record.addedNodes) localizeTree(node);
    }
  });
  observer.observe(root, { subtree: true, childList: true, characterData: true, attributes: true, attributeFilter: [...ATTRIBUTES] });
  // 中身の一部は <html lang> を見て日英を出し分ける。言い直す前にそろえる（キットが書くのは知らせの後）。
  onLocaleChange(() => { document.documentElement.lang = getLocale(); localizeTree(root); onChange(); });
}
