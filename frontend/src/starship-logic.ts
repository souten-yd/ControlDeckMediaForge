/* 艦船工廠の計算（画面から切り離して Node で試験できるもの）。
 * 取り付け位置の決まりは docs/design-starship-foundry.md §5: 座標は画像の左上が原点の px、角度は度（0 が右・時計回り）。
 * points は 0〜64 件、id は英数と - _ で一意、座標は画像内、size 1〜512、arc 0〜360（turret・missile のみ）。 */
import { KINDS, type FleetJob, type Hardpoint, type HardpointDoc, type HardpointKind, type Label, type ShipClass } from "./starship-types.ts";

export const MAX_POINTS = 64;
export const MAX_EXTRA = 1500;
export const MAX_COUNT = 4;
export const SIZE_RANGE: [number, number] = [1, 512];
const ID = /^[A-Za-z0-9_-]+$/;
const ARC_KINDS: ReadonlySet<HardpointKind> = new Set(["turret", "missile"]);
export const hasArc = (kind: HardpointKind): boolean => ARC_KINDS.has(kind);

/** カタログの文（ja / en）を画面の言語で選ぶ。無ければもう片方、それも無ければ id。 */
export function pick(label: Label | undefined, locale: string, fallback = ""): string {
  if (!label) return fallback;
  return (locale === "en" ? label.en || label.ja : label.ja || label.en) || fallback;
}

const clamp = (value: number, low: number, high: number): number => Math.min(high, Math.max(low, value));
const whole = (value: number): number => Math.round(Number.isFinite(value) ? value : 0);
/** 0〜359 の整数にそろえる。 */
export const normalAngle = (angle: number): number => ((whole(angle) % 360) + 360) % 360;

/* ── 生成の指定 ─────────────────────────────────────────────────────────── */
export type RequestProblem = "faction" | "classes" | "view" | "extra" | "seed" | null;
export function parseSeed(text: string): number | null | undefined {
  const trimmed = text.trim();
  if (!trimmed) return undefined;
  if (!/^\d{1,10}$/.test(trimmed)) return null;
  const value = Number(trimmed);
  return value <= 4294967295 ? value : null;
}
export function requestProblem(form: { faction: string; classes: string[]; view: string; extra: string; seed: string }): RequestProblem {
  if (!form.faction) return "faction";
  if (form.classes.length < 1) return "classes";
  if (!form.view) return "view";
  if (form.extra.length > MAX_EXTRA) return "extra";
  if (parseSeed(form.seed) === null) return "seed";
  return null;
}

/** 大きさの梯子: いちばん長い艦を 1 としたときの帯の長さ（0〜1）。小さい艦がつぶれないよう平方根でならす。 */
export function ladder(classes: ShipClass[]): Record<string, number> {
  const lengths = classes.map((item) => (typeof item.length_m === "number" && item.length_m > 0 ? item.length_m : 0));
  const longest = Math.max(0, ...lengths);
  const out: Record<string, number> = {};
  classes.forEach((item, index) => {
    // 長さが分からないカタログでは、並び順で段を付ける。
    const ratio = longest > 0 && lengths[index] > 0 ? Math.sqrt(lengths[index] / longest) : (index + 1) / classes.length;
    out[item.id] = clamp(ratio, 0.14, 1);
  });
  return out;
}
export function lengthText(meters: number | undefined): string {
  if (typeof meters !== "number" || !(meters > 0)) return "";
  return meters >= 1000 ? `${(meters / 1000).toFixed(meters % 1000 === 0 ? 0 : 1)} km` : `${Math.round(meters)} m`;
}

/** 艦級ごとに仕事をまとめる（カタログの並び順。カタログに無い艦級は後ろ）。 */
export function groupJobs(jobs: FleetJob[], classOrder: string[]): { shipClass: string; jobs: FleetJob[] }[] {
  const order = [...classOrder];
  for (const job of jobs) if (!order.includes(job.ship_class)) order.push(job.ship_class);
  return order
    .map((shipClass) => ({ shipClass, jobs: jobs.filter((job) => job.ship_class === shipClass).sort((a, b) => a.index - b.index) }))
    .filter((group) => group.jobs.length > 0);
}

/* ── 取り付け位置 ───────────────────────────────────────────────────────── */
const PREFIX: Record<HardpointKind, string> = { turret: "t", missile: "m", engine: "e", light: "l", bridge: "b", hangar: "h", shield: "s" };
/** 画像の幅 1344 px のときの既定の大きさ（px）。画像の大きさに比例させる。 */
const BASE_SIZE: Record<HardpointKind, number> = { turret: 24, missile: 18, engine: 40, light: 10, bridge: 32, hangar: 56, shield: 120 };
const DEFAULT_ARC: Record<string, number> = { turret: 270, missile: 120 };

export function defaultSize(kind: HardpointKind, width: number): number {
  return clamp(whole((BASE_SIZE[kind] * width) / 1344), SIZE_RANGE[0], SIZE_RANGE[1]);
}
/** 艦首の初めの置き場。真上の視点は艦首が上、ほかは右（設計書 §3）。あとで利用者が動かせる。 */
export function defaultBow(viewId: string, width: number, height: number): [number, number] {
  if (viewId === "top_down") return [whole(width / 2), whole(height * 0.1)];
  return [whole(width * 0.9), whole(height / 2)];
}
export function emptyDoc(viewId: string, width: number, height: number): HardpointDoc {
  return { version: 1, width, height, bow: defaultBow(viewId, width, height), points: [] };
}
/** 艦の向き（画像の中心から艦首へ）。度・0 が右・時計回り（y が下向きなので atan2 がそのまま時計回りになる）。 */
export function heading(doc: HardpointDoc): number {
  const dx = doc.bow[0] - doc.width / 2, dy = doc.bow[1] - doc.height / 2;
  if (Math.abs(dx) < 1 && Math.abs(dy) < 1) return 0;
  return normalAngle((Math.atan2(dy, dx) * 180) / Math.PI);
}
/** 新しい点の向き: 推進器は艦尾へ、ほかは艦首へ。 */
export const defaultAngle = (doc: HardpointDoc, kind: HardpointKind): number => normalAngle(heading(doc) + (kind === "engine" ? 180 : 0));

export function nextId(doc: HardpointDoc, kind: HardpointKind): string {
  const used = new Set(doc.points.map((point) => point.id));
  for (let n = 1; ; n += 1) if (!used.has(`${PREFIX[kind]}${n}`)) return `${PREFIX[kind]}${n}`;
}
const inside = (doc: HardpointDoc, x: number, y: number): [number, number] => [clamp(whole(x), 0, doc.width - 1), clamp(whole(y), 0, doc.height - 1)];

/** 点を 1 つ足す。上限（64 件）なら元のまま返す。 */
export function addPoint(doc: HardpointDoc, kind: HardpointKind, x: number, y: number): { doc: HardpointDoc; id: string | null } {
  if (doc.points.length >= MAX_POINTS) return { doc, id: null };
  const [px, py] = inside(doc, x, y);
  const point: Hardpoint = { id: nextId(doc, kind), kind, x: px, y: py, angle: defaultAngle(doc, kind), size: defaultSize(kind, doc.width) };
  if (hasArc(kind)) point.arc = DEFAULT_ARC[kind];
  return { doc: { ...doc, points: [...doc.points, point] }, id: point.id };
}
/** 点の値を書き換える（範囲に収め、整数にそろえる。種類を変えたら id と arc も合わせる）。 */
export function updatePoint(doc: HardpointDoc, id: string, patch: Partial<Omit<Hardpoint, "id">>): HardpointDoc {
  return {
    ...doc,
    points: doc.points.map((point) => {
      if (point.id !== id) return point;
      const kind = patch.kind ?? point.kind;
      const [x, y] = inside(doc, patch.x ?? point.x, patch.y ?? point.y);
      const next: Hardpoint = {
        id: point.id, kind, x, y,
        angle: normalAngle(patch.angle ?? point.angle),
        size: clamp(whole(patch.size ?? point.size), SIZE_RANGE[0], SIZE_RANGE[1]),
      };
      if (hasArc(kind)) next.arc = clamp(whole(patch.arc ?? point.arc ?? DEFAULT_ARC[kind]), 0, 360);
      if (kind !== point.kind) {
        next.id = nextId({ ...doc, points: doc.points.filter((other) => other.id !== id) }, kind);
        next.size = defaultSize(kind, doc.width);
      }
      return next;
    }),
  };
}
export const removePoint = (doc: HardpointDoc, id: string): HardpointDoc => ({ ...doc, points: doc.points.filter((point) => point.id !== id) });
export const moveBow = (doc: HardpointDoc, x: number, y: number): HardpointDoc => ({ ...doc, bow: inside(doc, x, y) });
export function kindCounts(doc: HardpointDoc): Record<HardpointKind, number> {
  const counts = Object.fromEntries(KINDS.map((kind) => [kind, 0])) as Record<HardpointKind, number>;
  for (const point of doc.points) if (point.kind in counts) counts[point.kind] += 1;
  return counts;
}

export interface DocProblem { code: "version" | "size" | "bow" | "too_many" | "id" | "duplicate" | "kind" | "outside" | "angle" | "point_size" | "arc" | "arc_kind"; id?: string }
/** §5 の検証。問題が無ければ空の配列。backend の validate_hardpoints と同じ範囲を画面でも確かめる。 */
export function validateHardpoints(doc: HardpointDoc): DocProblem[] {
  const problems: DocProblem[] = [];
  const number = (value: unknown): value is number => typeof value === "number" && Number.isFinite(value);
  if (doc.version !== 1) problems.push({ code: "version" });
  if (!Number.isInteger(doc.width) || !Number.isInteger(doc.height) || doc.width < 1 || doc.height < 1) problems.push({ code: "size" });
  const within = (x: unknown, y: unknown) => number(x) && number(y) && x >= 0 && y >= 0 && x < doc.width && y < doc.height;
  if (!Array.isArray(doc.bow) || doc.bow.length !== 2 || !within(doc.bow[0], doc.bow[1])) problems.push({ code: "bow" });
  if (!Array.isArray(doc.points)) return [...problems, { code: "too_many" }];
  if (doc.points.length > MAX_POINTS) problems.push({ code: "too_many" });
  const seen = new Set<string>();
  for (const point of doc.points) {
    const id = typeof point.id === "string" ? point.id : "";
    if (!ID.test(id)) problems.push({ code: "id", id });
    else if (seen.has(id)) problems.push({ code: "duplicate", id });
    seen.add(id);
    if (!(KINDS as readonly string[]).includes(point.kind)) problems.push({ code: "kind", id });
    if (!within(point.x, point.y)) problems.push({ code: "outside", id });
    if (!number(point.angle)) problems.push({ code: "angle", id });
    if (!number(point.size) || point.size < SIZE_RANGE[0] || point.size > SIZE_RANGE[1]) problems.push({ code: "point_size", id });
    if (point.arc !== undefined) {
      if (!hasArc(point.kind)) problems.push({ code: "arc_kind", id });
      else if (!number(point.arc) || point.arc < 0 || point.arc > 360) problems.push({ code: "arc", id });
    }
  }
  return problems;
}
