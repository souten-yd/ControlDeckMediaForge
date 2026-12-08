/* ゲーム素材（2D）の、画面に依らない計算。node --test で確かめる（tests/game2d-logic.test.mjs）。 */
import type { Animation, Frame, Game2dOptions, SpriteRequest, SubjectKind } from "./game2d-types.ts";

/** 枠に収まる最大の整数倍。ドット絵は必ず整数倍で出す（半端な倍率はにじむ・ドットの幅が不ぞろいになる）。 */
export function integerScale(spritePx: number, boxPx: number, max = 16): number {
  if (!(spritePx > 0) || !(boxPx > 0)) return 1;
  return Math.max(1, Math.min(max, Math.floor(boxPx / spritePx)));
}

/** 再生・書き出しに入るコマ（外したものを除く）。 */
export const playable = (frames: Frame[]): Frame[] => frames.filter((frame) => frame.enabled);

/** 経過時間から、いま出すコマの番号（playable の中の）。ループしないものは最後のコマで止まる。 */
export function frameAt(frames: Pick<Frame, "duration_ms">[], elapsedMs: number, loop: boolean): number {
  if (frames.length === 0) return -1;
  const total = frames.reduce((sum, frame) => sum + Math.max(1, frame.duration_ms), 0);
  let at = Math.max(0, elapsedMs);
  if (at >= total) { if (!loop) return frames.length - 1; at %= total; }
  for (let index = 0; index < frames.length; index += 1) {
    at -= Math.max(1, frames[index].duration_ms);
    if (at < 0) return index;
  }
  return frames.length - 1;
}

/** コマを左右へ 1 つ動かす。端では何もしない（同じ配列を返す）。 */
export function moveFrame<T>(frames: T[], index: number, delta: -1 | 1): T[] {
  const to = index + delta;
  if (index < 0 || index >= frames.length || to < 0 || to >= frames.length) return frames;
  const next = frames.slice();
  [next[index], next[to]] = [next[to], next[index]];
  return next;
}

/** 1 秒あたりのコマ数 → 1 コマの長さ（ms）。 */
export const fpsToMs = (fps: number): number => Math.round(1000 / Math.max(1, fps));
/** コマの長さがそろっていれば、その fps（速さの札でどれを選んであるかを出すため）。そろっていなければ null。 */
export function uniformFps(frames: Pick<Frame, "duration_ms">[], choices: number[]): number | null {
  if (frames.length === 0) return null;
  const first = frames[0].duration_ms;
  if (frames.some((frame) => frame.duration_ms !== first)) return null;
  return choices.find((fps) => fpsToMs(fps) === first) ?? null;
}

/** 自分のパレットの入力（#RGB・#RRGGBB・空白/カンマ/改行区切り）を色の並びにする。読めないものは bad に返す。 */
export function parsePalette(text: string, max: number): { colors: string[]; bad: string[]; over: boolean } {
  const colors: string[] = [];
  const bad: string[] = [];
  for (const raw of text.split(/[\s,;]+/)) {
    if (!raw) continue;
    const hex = raw.replace(/^#/, "").toLowerCase();
    let value = "";
    if (/^[0-9a-f]{6}$/.test(hex)) value = `#${hex}`;
    else if (/^[0-9a-f]{3}$/.test(hex)) value = `#${hex[0]}${hex[0]}${hex[1]}${hex[1]}${hex[2]}${hex[2]}`;
    else { bad.push(raw); continue; }
    if (!colors.includes(value)) colors.push(value);
  }
  return { colors: colors.slice(0, max), bad, over: colors.length > max };
}

export type RequestProblem = "description" | "palette" | "actions" | null;
/** 送る前に足りないものを 1 つ返す（ブラウザの吹き出しではなく、その欄の下に文で出す）。 */
export function requestProblem(request: SpriteRequest): RequestProblem {
  if (!request.description.trim() && !request.effect_preset) return "description";
  if ("colors" in request.palette && request.palette.colors.length < 2) return "palette";
  if (request.actions.length === 0) return "actions";
  return null;
}

/** その種類で選べる動作。 */
export const actionsFor = (options: Game2dOptions, subject: SubjectKind) =>
  options.actions.filter((action) => action.subjects.includes(subject));
/** その種類で最初から選んでおく動作。 */
export const presetActions = (options: Game2dOptions, subject: SubjectKind): string[] =>
  actionsFor(options, subject).filter((action) => action.preset).map((action) => action.id);

/** 書き出すシートの並び: 1 行 = 1 つの動作×方向、外したコマは入れない。JSON の中身にもなる。 */
export interface SheetLayout {
  width: number;
  height: number;
  rows: { action: string; direction: number; loop: boolean; frames: { from: Frame; x: number; y: number; duration_ms: number }[] }[];
}
export function sheetLayout(animations: Animation[], size: number): SheetLayout {
  const rows = animations.map((animation, row) => ({
    action: animation.action, direction: animation.direction, loop: animation.loop,
    frames: playable(animation.frames).map((from, column) => ({ from, x: column * size, y: row * size, duration_ms: from.duration_ms })),
  })).filter((row) => row.frames.length > 0).map((row, index) => ({ ...row, frames: row.frames.map((frame) => ({ ...frame, y: index * size })) }));
  return { width: Math.max(1, ...rows.map((row) => row.frames.length)) * size, height: Math.max(1, rows.length) * size, rows };
}

/** 方向の名前の鍵（messages の game2d.dir.*）。1 方向は横向き、4 方向は下・左・右・上、8 方向は斜めを足す。 */
export function directionKeys(count: number): string[] {
  if (count >= 8) return ["down", "downleft", "left", "upleft", "up", "upright", "right", "downright"];
  if (count >= 4) return ["down", "left", "right", "up"];
  return ["side"];
}
