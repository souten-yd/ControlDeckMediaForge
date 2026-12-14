/* メカ工房の計算（画面から切り離して Node で試験できるもの）。決まりは docs/design-mech-workshop.md。
 *
 * - assemble: 設計図（どの部品をどの取り付け口へ）と部品の継ぎ手から、組んだ姿（部品ごとの置き場所と関節の座標）を出す。
 * - toRig: 組んだ姿を今の関節設定（game2d-rig の Rig v1）へ書き出す。動きは同じ pose()（2 節 IK）がそのまま使う。
 * - motionReport: 4 動作の質の目安（足の滑り・脚の届かなさ・回転の範囲・ループの継ぎ目）。
 * 座標は px、角度は度（0 が右・時計回り）。部品の絵の座標は部品の絵の左上が原点、組んだ姿は canvas の左上が原点。 */
import { actions, count, pose, walks, type Motion, type Rig } from "./game2d-rig.ts";
import type {
  Blueprint, Frame, FrameMount, MechCatalog, MechPoint, PartRecord, PartSegment, PartTemplate, SegmentDoc, TemplateSegment,
} from "./mech-types.ts";

type Point = [number, number];
/** [a, b, c, d, e, f]: x' = a·x + c·y + e、y' = b·x + d·y + f（CSS / SVG の matrix と同じ並び）。 */
export type Mat = [number, number, number, number, number, number];
const rad = (degrees: number): number => (degrees * Math.PI) / 180;
const r2 = (value: number): number => Math.round(value * 100) / 100;
const clamp = (value: number, low: number, high: number): number => Math.min(high, Math.max(low, value));
export const normalAngle = (angle: number): number => ((Math.round(Number.isFinite(angle) ? angle : 0) % 360) + 360) % 360;
/** −180〜180 にそろえる（角度の足し引きの表示用）。 */
export const signedAngle = (angle: number): number => { const value = normalAngle(angle); return value > 180 ? value - 360 : value; };

/** pivot（部品の絵の中の点）を anchor（canvas）へ置き、そこを中心に回して縮める行列。 */
export function matrix(anchor: Point, rotation: number, scale: number, pivot: Point): Mat {
  const a = scale * Math.cos(rad(rotation)), b = scale * Math.sin(rad(rotation));
  return [a, b, -b, a, anchor[0] - (a * pivot[0] - b * pivot[1]), anchor[1] - (b * pivot[0] + a * pivot[1])];
}
export const apply = (m: Mat, x: number, y: number): Point => [m[0] * x + m[2] * y + m[4], m[1] * x + m[3] * y + m[5]];
export function invert(m: Mat): Mat {
  const det = m[0] * m[3] - m[1] * m[2];
  const a = m[3] / det, b = -m[1] / det, c = -m[2] / det, d = m[0] / det;
  return [a, b, c, d, -(a * m[4] + c * m[5]), -(b * m[4] + d * m[5])];
}

/* ── 目録 ─────────────────────────────────────────────────────────────── */
/** 型が決める枠（胴と脚）は、型の variant だけを出す。ほかの枠（武器など）は variant を利用者が選ぶ。 */
const STRUCTURAL = new Set(["torso", "leg"]);
export function templatesFor(catalog: MechCatalog, mount: FrameMount): PartTemplate[] {
  return catalog.parts.filter((part) => part.slot === mount.slot && (!STRUCTURAL.has(mount.slot) || !mount.variant || part.variant === mount.variant));
}
/** 取り付け口の既定の部品の型: 既定の系統 → 標準 → 先頭。 */
export function defaultTemplate(catalog: MechCatalog, mount: FrameMount): string {
  const list = templatesFor(catalog, mount);
  const same = mount.variant ? list.filter((part) => part.variant === mount.variant) : list;
  const pool = same.length ? same : list;
  return (pool.find((part) => part.family === mount.default?.family) ?? pool.find((part) => part.family === "standard") ?? pool[0])?.id ?? "";
}
/** 利用者が部品を選ぶ取り付け口（反対側の写しを除く）。 */
export const ownMounts = (frame: Frame): FrameMount[] => frame.mounts.filter((mount) => !mount.mirror);
/** 生成の組: 枠と系統がともに合う行 → 枠 → 系統 → "*" の順（設計書 §6）。 */
export function recipeFor(catalog: MechCatalog, slot: string, family: string): string {
  const table = catalog.recipe_table ?? [];
  const find = (s: string, f: string) => table.find((row) => row.slot === s && row.family === f)?.recipe;
  return find(slot, family) ?? find(slot, "*") ?? find("*", family) ?? find("*", "*") ?? "default";
}
export function templateDoc(segment: TemplateSegment): SegmentDoc {
  return { version: 1, width: segment.width, height: segment.height, bow: [segment.width - 1, Math.round(segment.height / 2)], points: segment.points.map((point) => ({ ...point })) };
}
export function emptyBlueprint(civilization: string, frame: Frame): Blueprint {
  return { version: 1, civilization, frame: frame.id, mounts: Object.fromEntries(ownMounts(frame).map((mount) => [mount.id, { part: null }])), motion: { ...frame.motion } };
}

/* ── 継ぎ手（部品の絵 1 枚分）────────────────────────────────────────── */
export const plugOf = (doc: SegmentDoc): MechPoint | undefined => doc.points.find((point) => point.kind === "socket" && point.role === "plug");
export const socketOf = (doc: SegmentDoc, id: string): MechPoint | undefined => doc.points.find((point) => point.kind === "socket" && point.role === "socket" && point.id === id);

export type SegmentProblem = "version" | "size" | "id" | "duplicate" | "outside" | "angle" | "point_size" | "arc" | "role" | "plugs";
const ID = /^[A-Za-z0-9_-]{1,32}$/;
/** hardpoints v1 に socket を足した形の検証（設計書 §4）。問題が無ければ空。 */
export function validateSegment(doc: SegmentDoc): { code: SegmentProblem; id?: string }[] {
  const problems: { code: SegmentProblem; id?: string }[] = [];
  const number = (value: unknown): value is number => typeof value === "number" && Number.isFinite(value);
  if (doc.version !== 1) problems.push({ code: "version" });
  if (!Number.isInteger(doc.width) || !Number.isInteger(doc.height) || doc.width < 1 || doc.height < 1) problems.push({ code: "size" });
  const seen = new Set<string>();
  let plugs = 0;
  for (const point of doc.points ?? []) {
    const id = typeof point.id === "string" ? point.id : "";
    if (!ID.test(id)) problems.push({ code: "id", id });
    else if (seen.has(id)) problems.push({ code: "duplicate", id });
    seen.add(id);
    if (!number(point.x) || !number(point.y) || point.x < 0 || point.y < 0 || point.x > doc.width - 1 || point.y > doc.height - 1) problems.push({ code: "outside", id });
    if (!number(point.angle)) problems.push({ code: "angle", id });
    if (!number(point.size) || point.size < 1 || point.size > 512) problems.push({ code: "point_size", id });
    if (point.arc !== undefined && (!number(point.arc) || point.arc < 0 || point.arc > 360)) problems.push({ code: "arc", id });
    if (point.kind === "socket") {
      if (point.role !== "plug" && point.role !== "socket") problems.push({ code: "role", id });
      if (point.role === "plug") plugs += 1;
    } else if (point.role !== undefined || point.accepts !== undefined || point.layer !== undefined) problems.push({ code: "role", id });
  }
  if (plugs > 1) problems.push({ code: "plugs" });
  return problems;
}
/** 継ぎ手の値を書き換える（絵の中に収め、整数にそろえる）。 */
export function updateSocket(record: PartRecord, segmentId: string, pointId: string, patch: Partial<Pick<MechPoint, "x" | "y" | "angle" | "arc" | "size">>): PartRecord {
  return {
    ...record,
    segments: record.segments.map((segment) => segment.id !== segmentId ? segment : {
      ...segment,
      hardpoints: {
        ...segment.hardpoints,
        points: segment.hardpoints.points.map((point) => {
          if (point.id !== pointId) return point;
          const next: MechPoint = {
            ...point,
            x: clamp(Math.round(patch.x ?? point.x), 0, segment.hardpoints.width - 1),
            y: clamp(Math.round(patch.y ?? point.y), 0, segment.hardpoints.height - 1),
            angle: normalAngle(patch.angle ?? point.angle),
            size: clamp(Math.round(patch.size ?? point.size), 1, 512),
          };
          if (patch.arc !== undefined || point.arc !== undefined) next.arc = clamp(Math.round(patch.arc ?? point.arc ?? 360), 0, 360);
          return next;
        }),
      },
    }),
  };
}

/* ── 組み立て ─────────────────────────────────────────────────────────── */
export interface Placed {
  /** "<取り付け口>.<節>"。 */
  key: string; mount: string; segment: string; index: number; part: string; assetId: string; width: number; height: number;
  matrix: Mat; rotation: number; scale: number; behind: boolean; /** 明るさ（反対側の写しは暗く）。 */ shade: number; z: number;
  /** 関節設定のどの層になるか。 */
  layer: { kind: "body" | "chassis" } | { kind: "leg" | "arm"; mount: string; index: number };
}
export interface Joint {
  /** 子の Placed の key。 */
  key: string; mount: string; segment: string; /** 親の Placed の key と、その継ぎ手。 */ parent: string; socket: string; plug: string;
  x: number; y: number; /** 子が伸びる向き（canvas・度）。 */ angle: number; /** 回転の範囲（度・360 は制限なし）。 */ arc: number;
  parentPart: string; parentSegment: string; part: string; /** 取り付け口どうしの継ぎ手か、同じ部品の中の関節か。 */ level: "mount" | "segment";
}
export type AssemblyProblem = { code: "missing" | "not_ready" | "no_socket" | "no_plug" | "rejected" | "outside" | "uneven_feet" | "segments"; mount: string };
export interface Assembly {
  width: number; height: number; margin: number; placed: Placed[]; joints: Joint[];
  lights: { key: string; id: string; x: number; y: number; size: number }[];
  problems: AssemblyProblem[]; /** 足の裏（いちばん下）の y。 */ ground: number | null;
}
const FAR_SHADE = 0.62;

/** 部品の節を鎖でつないで置く。先頭の節の置き方（anchor・回転・縮尺）は呼ぶ側が決める。 */
function chain(segments: PartSegment[], anchor: Point, rotation: number, scale: number, rootPivot: Point): { segment: PartSegment; matrix: Mat; rotation: number; joint?: { socket: MechPoint; plug: MechPoint; parent: number; at: Point } }[] | null {
  const out: { segment: PartSegment; matrix: Mat; rotation: number; joint?: { socket: MechPoint; plug: MechPoint; parent: number; at: Point } }[] = [];
  for (const [index, segment] of segments.entries()) {
    if (index === 0) { out.push({ segment, matrix: matrix(anchor, rotation, scale, rootPivot), rotation }); continue; }
    const plug = plugOf(segment.hardpoints);
    // 付く先は、前にある節のうち、その名前の継ぎ手を持つもの（近い順）。
    let parent = -1, socket: MechPoint | undefined;
    for (let at = index - 1; at >= 0 && !socket; at -= 1) { socket = socketOf(segments[at].hardpoints, segment.attach ?? ""); if (socket) parent = at; }
    if (!plug || !socket) return null;
    const at = apply(out[parent].matrix, socket.x, socket.y);
    const turn = out[parent].rotation + socket.angle - plug.angle;
    out.push({ segment, matrix: matrix(at, turn, scale, [plug.x, plug.y]), rotation: turn, joint: { socket, plug, parent, at } });
  }
  return out;
}

export function assemble(blueprint: Blueprint, frame: Frame, parts: Record<string, PartRecord | undefined>): Assembly {
  const placed: Placed[] = [], joints: Joint[] = [], problems: AssemblyProblem[] = [];
  const done = new Map<string, Placed[]>();
  const skipped = new Set<string>();
  const pending = [...frame.mounts];
  const limbs = new Map<string, "leg" | "arm">([...frame.legs.map((id) => [id, "leg"] as [string, "leg"]), ...frame.arms.map((id) => [id, "arm"] as [string, "arm"])]);
  const fail = (mount: FrameMount, code: AssemblyProblem["code"]) => { problems.push({ code, mount: mount.id }); skipped.add(mount.id); };

  for (let guard = 0; pending.length && guard < 200; guard += 1) {
    const mount = pending.shift()!;
    if (mount.parent && !done.has(mount.parent)) {
      // 親がまだなら後へ回す。親が付いていない（任意の枠を外した）なら、この取り付け口も付けない。
      if (skipped.has(mount.parent) || !frame.mounts.some((item) => item.id === mount.parent)) skipped.add(mount.id); else pending.push(mount);
      continue;
    }
    const chosen = blueprint.mounts[mount.mirror ?? mount.id];
    const record = chosen?.part ? parts[chosen.part] : undefined;
    if (!chosen?.part) { if (mount.required) fail(mount, "missing"); else skipped.add(mount.id); continue; }
    if (!record || record.state !== "ready" || !record.segments.length) { fail(mount, "not_ready"); continue; }
    const scale = chosen.scale ?? frame.scale;
    const offset = chosen.angle ?? 0;
    const behind = mount.mirror ? Boolean(mount.behind) : chosen.behind ?? Boolean(mount.behind);
    let anchor: Point, rotation: number, pivot: Point, link: { parent: Placed; socket: MechPoint; plug: MechPoint } | null = null;
    if (!mount.parent) {
      const at = socketOf(record.segments[0].hardpoints, frame.root.socket);
      if (!at) { fail(mount, "no_socket"); continue; }
      anchor = frame.root.at; rotation = offset; pivot = [at.x, at.y];
    } else {
      const host = done.get(mount.parent)!;
      const parentRecord = parts[host[0].part]!;
      let socket: MechPoint | undefined, parent: Placed | undefined;
      for (const item of host) { socket = socketOf(parentRecord.segments[item.index].hardpoints, mount.socket ?? ""); if (socket) { parent = item; break; } }
      const plug = plugOf(record.segments[0].hardpoints);
      if (!socket || !parent) { fail(mount, "no_socket"); continue; }
      if (!plug) { fail(mount, "no_plug"); continue; }
      if (socket.accepts && !socket.accepts.includes(record.slot)) problems.push({ code: "rejected", mount: mount.id });
      anchor = apply(parent.matrix, socket.x, socket.y); rotation = parent.rotation + socket.angle - plug.angle + offset; pivot = [plug.x, plug.y];
      link = { parent, socket, plug };
    }
    const links = chain(record.segments, anchor, rotation, scale, pivot);
    if (!links) { fail(mount, "no_plug"); continue; }
    const limb = limbs.get(mount.id);
    // 手に持つ武器などは、付いた先の腕・脚の節と一緒に動く。
    const carried = link && "mount" in link.parent.layer ? link.parent.layer : null;
    const z = chosen.z ?? mount.z;
    const items = links.map((item, index): Placed => ({
      key: `${mount.id}.${item.segment.id}`, mount: mount.id, segment: item.segment.id, index, part: record.part_id, assetId: item.segment.asset_id,
      width: item.segment.hardpoints.width, height: item.segment.hardpoints.height, matrix: item.matrix, rotation: item.rotation, scale,
      behind: carried ? link!.parent.behind : behind, shade: mount.mirror && mount.behind ? FAR_SHADE : 1,
      // 持たせた物は、付いた節のすぐ手前（上の節よりは奥）に描く。関節設定の描き方（下の節 → 上の節）と同じになる。
      z: carried ? link!.parent.z + 0.5 - index * 0.01 : z * 10 - index,
      layer: limb ? { kind: limb, mount: mount.id, index } : carried ?? { kind: frame.gait === "chassis" && mount.slot === "leg" ? "chassis" : "body" },
    }));
    if (link) joints.push({
      key: items[0].key, mount: mount.id, segment: items[0].segment, parent: link.parent.key, socket: link.socket.id, plug: link.plug.id,
      x: r2(anchor[0]), y: r2(anchor[1]), angle: normalAngle(link.parent.rotation + link.socket.angle), arc: link.socket.arc ?? 360,
      parentPart: link.parent.part, parentSegment: link.parent.segment, part: record.part_id, level: "mount",
    });
    links.forEach((item, index) => {
      if (!item.joint) return;
      joints.push({
        key: items[index].key, mount: mount.id, segment: item.segment.id, parent: items[item.joint.parent].key, socket: item.joint.socket.id, plug: item.joint.plug.id,
        x: r2(item.joint.at[0]), y: r2(item.joint.at[1]), angle: normalAngle(links[item.joint.parent].rotation + item.joint.socket.angle), arc: item.joint.socket.arc ?? 360,
        parentPart: record.part_id, parentSegment: items[item.joint.parent].segment, part: record.part_id, level: "segment",
      });
    });
    done.set(mount.id, items);
    placed.push(...items);
  }

  const lights: Assembly["lights"] = [];
  for (const item of placed) {
    const doc = parts[item.part]!.segments[item.index].hardpoints;
    for (const point of doc.points) if (point.kind === "light") { const [x, y] = apply(item.matrix, point.x, point.y); lights.push({ key: item.key, id: point.id, x: r2(x), y: r2(y), size: point.size * item.scale }); }
  }
  const { width, height, margin } = frame.canvas;
  for (const joint of joints) if (joint.x < 0 || joint.y < 0 || joint.x >= width || joint.y >= height) problems.push({ code: "outside", mount: joint.mount });
  // 足の裏: 脚（か車台）の最後の節の下の端。脚ごとに高さが違えば知らせる。
  const soles = frame.mounts.filter((mount) => mount.slot === "leg" && done.has(mount.id)).map((mount) => { const items = done.get(mount.id)!, last = items[items.length - 1]; return { mount: mount.id, y: bounds([last])[3] }; });
  const ground = soles.length ? Math.max(...soles.map((sole) => sole.y)) : null;
  for (const sole of soles) if (ground !== null && ground - sole.y > 3) problems.push({ code: "uneven_feet", mount: sole.mount });
  // 描く順: 奥の手足 → 胴まわり → 手前の手足（関節設定の描き方と同じ）。同じ組の中は z。
  placed.sort((a, b) => Number(b.behind) - Number(a.behind) || a.z - b.z);
  return { width, height, margin, placed, joints, lights, problems, ground: ground === null ? null : r2(ground) };
}

/** 置いた部品の外接の箱 [x0, y0, x1, y1]。 */
export function bounds(items: Pick<Placed, "matrix" | "width" | "height">[]): [number, number, number, number] {
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
  for (const item of items) for (const [x, y] of [[0, 0], [item.width, 0], [item.width, item.height], [0, item.height]]) {
    const [px, py] = apply(item.matrix, x, y);
    x0 = Math.min(x0, px); y0 = Math.min(y0, py); x1 = Math.max(x1, px); y1 = Math.max(y1, py);
  }
  return [x0, y0, x1, y1];
}
/** 部品 1 つだけを、その部品の中の関節でつないで置く（一覧の絵用）。 */
export function layoutPart(record: PartRecord): { items: { segment: string; assetId: string; width: number; height: number; matrix: Mat; index: number }[]; box: [number, number, number, number] } | null {
  if (!record.segments.length) return null;
  const links = chain(record.segments, [0, 0], 0, 1, [0, 0]);
  if (!links) return null;
  const items = links.map((item, index) => ({ segment: item.segment.id, assetId: item.segment.asset_id, width: item.segment.hardpoints.width, height: item.segment.hardpoints.height, matrix: item.matrix, index }));
  return { items, box: bounds(items) };
}

/* ── 継ぎ手を画面で動かす ─────────────────────────────────────────────── */
/** 受ける点（親の継ぎ手）を canvas の位置へ動かしたときの、親の絵の中の座標。 */
export function socketAt(assembly: Assembly, joint: Joint, x: number, y: number): Point {
  const parent = assembly.placed.find((item) => item.key === joint.parent)!;
  const [px, py] = apply(invert(parent.matrix), x, y);
  return [clamp(Math.round(px), 0, parent.width - 1), clamp(Math.round(py), 0, parent.height - 1)];
}
/** 子の部品を canvas で (dx, dy) ずらしたときの、付く点（子の継ぎ手）の新しい座標。 */
export function plugAfterShift(assembly: Assembly, joint: Joint, plug: Point, dx: number, dy: number): Point {
  const child = assembly.placed.find((item) => item.key === joint.key)!;
  const inverse = invert(child.matrix);
  // 行列の線形の部分だけを使う（ずれは向きと縮尺だけに依る）。
  const lx = inverse[0] * dx + inverse[2] * dy, ly = inverse[1] * dx + inverse[3] * dy;
  return [clamp(Math.round(plug[0] - lx), 0, child.width - 1), clamp(Math.round(plug[1] - ly), 0, child.height - 1)];
}

/* ── 関節設定（Rig v1）への書き出し ───────────────────────────────────── */
type Box = [number, number, number, number];
/** 重なった箱を、重なりの無い箱の集まりにしてパスにする（関節設定のマスクは evenodd で切り抜くので、重なると穴になる）。 */
export function unionMask(boxes: Box[]): string {
  const rects = boxes.map(([x0, y0, x1, y1]): Box => [Math.floor(x0), Math.floor(y0), Math.ceil(x1), Math.ceil(y1)]).filter(([x0, y0, x1, y1]) => x1 > x0 && y1 > y0);
  const ys = [...new Set(rects.flatMap((rect) => [rect[1], rect[3]]))].sort((a, b) => a - b);
  const bands: { y0: number; y1: number; spans: [number, number][] }[] = [];
  for (let at = 0; at + 1 < ys.length; at += 1) {
    const spans = rects.filter((rect) => rect[1] <= ys[at] && rect[3] >= ys[at + 1]).map((rect): [number, number] => [rect[0], rect[2]]).sort((a, b) => a[0] - b[0]);
    const merged: [number, number][] = [];
    for (const span of spans) { const last = merged[merged.length - 1]; if (last && span[0] <= last[1]) last[1] = Math.max(last[1], span[1]); else merged.push([...span]); }
    if (!merged.length) continue;
    const before = bands[bands.length - 1];
    // 同じ幅の帯が続くときは 1 つにまとめる（パスを短くする）。
    if (before && before.y1 === ys[at] && JSON.stringify(before.spans) === JSON.stringify(merged)) before.y1 = ys[at + 1];
    else bands.push({ y0: ys[at], y1: ys[at + 1], spans: merged });
  }
  return bands.flatMap((band) => band.spans.map(([x0, x1]) => `M${x0} ${band.y0}H${x1}V${band.y1}H${x0}Z`)).join("");
}
const maskOf = (items: Placed[]): string => unionMask(items.map((item) => bounds([item])));

export interface RigLayers { body: string[]; chassis: string[]; legs: { upper: string[]; lower: string[]; foot: string[] }[]; arms: { upper: string[]; lower: string[] }[] }
export interface RigExport {
  rig: Rig; /** 層ごとの部品（Placed の key）。重なりの下の絵を失わずに描くために、層ごとの絵を別に持つ。 */ layers: RigLayers;
  /** 回転の範囲（度）。脚は [付け根, 膝]、腕は [肩, 肘]。 */ arcs: { legs: [number, number][]; arms: [number, number][] };
  /** Rig v1 の検証（parseRig）を通る形か。脚が 2 本・4 本でない型（戦車・ホバー）は通らない。 */ compatible: boolean;
  problems: { code: "legs" | "segments" | "outside" | "size"; mount?: string }[];
}
export function toRig(assembly: Assembly, frame: Frame, blueprint: Blueprint): RigExport {
  const { width, height, margin } = assembly;
  const problems: RigExport["problems"] = [];
  const of = (mount: string) => assembly.placed.filter((item) => item.mount === mount).sort((a, b) => a.index - b.index);
  const joint = (key: string): Point => { const found = assembly.joints.find((item) => item.key === key); return found ? [found.x, found.y] : [0, 0]; };
  const arc = (key: string): number => assembly.joints.find((item) => item.key === key)?.arc ?? 360;
  const layer = (mount: string, index: number) => assembly.placed.filter((item) => "mount" in item.layer && item.layer.mount === mount && item.layer.index === index);
  const layers: RigLayers = { body: [], chassis: [], legs: [], arms: [] };
  const arcs: RigExport["arcs"] = { legs: [], arms: [] };
  const keys = (items: Placed[]) => items.map((item) => item.key);

  const body = assembly.placed.filter((item) => item.layer.kind === "body");
  layers.body = keys(body);
  layers.chassis = keys(assembly.placed.filter((item) => item.layer.kind === "chassis"));
  const torso = of(frame.root.mount)[0];
  const origins = torso ? frame.origin.map((id) => assembly.joints.find((item) => item.parent === torso.key && item.socket === id)).filter((item): item is Joint => Boolean(item)) : [];
  const origin: Point = origins.length ? [r2(origins.reduce((sum, item) => sum + item.x, 0) / origins.length), r2(origins.reduce((sum, item) => sum + item.y, 0) / origins.length)] : [...frame.root.at];
  const eyeLight = assembly.lights.find((light) => light.id === "eye") ?? assembly.lights[0];
  const eye: Point = eyeLight ? [eyeLight.x, eyeLight.y] : origin;

  const legs: Rig["legs"] = [];
  for (const id of frame.legs) {
    const parts = of(id);
    if (!parts.length) continue;
    if (parts.length < 3) { problems.push({ code: "segments", mount: id }); continue; }
    const groups = [layer(id, 0), layer(id, 1), parts.slice(2).flatMap((item) => layer(id, item.index))];
    legs.push({ hip: joint(parts[0].key), knee: joint(parts[1].key), ankle: joint(parts[2].key), upper: maskOf(groups[0]), lower: maskOf(groups[1]), foot: maskOf(groups[2]), behind: parts[0].behind });
    layers.legs.push({ upper: keys(groups[0]), lower: keys(groups[1]), foot: keys(groups[2]) });
    arcs.legs.push([arc(parts[0].key), arc(parts[1].key)]);
  }
  const arms: Rig["arms"] = [];
  for (const id of frame.arms) {
    const parts = of(id);
    if (!parts.length) continue;
    if (parts.length < 2) { problems.push({ code: "segments", mount: id }); continue; }
    const groups = [layer(id, 0), parts.slice(1).flatMap((item) => layer(id, item.index))];
    arms.push({ shoulder: joint(parts[0].key), elbow: joint(parts[1].key), upper: maskOf(groups[0]), lower: maskOf(groups[1]), behind: parts[0].behind });
    layers.arms.push({ upper: keys(groups[0]), lower: keys(groups[1]) });
    arcs.arms.push([arc(parts[0].key), arc(parts[1].key)]);
  }
  const motion = blueprint.motion;
  const rig: Rig = {
    version: 1, width, height, margin, body: maskOf(body), origin, eye, legs, arms,
    step: clamp(Math.round(motion.step) || 1, 1, 64), lift: clamp(Math.round(motion.lift) || 1, 1, Math.floor(height / 3)), joint: clamp(Math.round(motion.joint) || 1, 1, 80),
  };
  const inside = (point: Point) => point[0] >= 0 && point[1] >= 0 && point[0] < width && point[1] < height;
  const points = [origin, eye, ...legs.flatMap((leg) => [leg.hip, leg.knee, leg.ankle]), ...arms.flatMap((arm) => [arm.shoulder, arm.elbow])];
  if (!points.every(inside)) problems.push({ code: "outside" });
  if (legs.length !== 2 && legs.length !== 4) problems.push({ code: "legs" });
  if (Math.max(width, height) + 2 * margin > 1024) problems.push({ code: "size" });
  return { rig, layers, arcs, compatible: problems.length === 0 && Boolean(rig.body), problems };
}

/* ── 動きの質の目安 ───────────────────────────────────────────────────── */
export interface MotionReport {
  action: Motion;
  /** 接地している足の滑り（px・最大）。0 が目標。 */ slip: number;
  /** 脚が届かない長さ（px・最大）。0 より大きいと関節が離れて見える。 */ reach: number;
  /** ループの継ぎ目（最後のコマ → 最初のコマ）の動きと、ほかのコマ間の最大の動き（px）。 */ seam: number; peak: number;
  /** 回転の範囲を超えた関節（"leg0.hip" など）。 */ exceeded: string[];
}
const turn = (radians: number): number => { const degrees = (radians * 180) / Math.PI; return Math.abs(((degrees + 540) % 360) - 180); };
export function motionReport(rig: Rig, arcs: RigExport["arcs"]): MotionReport[] {
  const distance = (a: Point, b: Point) => Math.hypot(a[0] - b[0], a[1] - b[1]);
  return actions.map((action) => {
    const poses = Array.from({ length: count }, (_, frame) => pose(rig, action, frame));
    const shift = walks(action) ? rig.step : 0;
    let slip = 0, reach = 0, seam = 0, peak = 0;
    const exceeded = new Set<string>();
    poses.forEach((now, frame) => {
      const next = poses[(frame + 1) % count];
      let moved = 0;
      now.legs.forEach((leg, index) => {
        const other = next.legs[index], rest = rig.legs[index];
        if (!leg.lift && !other.lift) slip = Math.max(slip, Math.abs(other.foot[0] + shift - leg.foot[0]), Math.abs(other.foot[1] - leg.foot[1]));
        reach = Math.max(reach, distance(leg.hip, leg.foot) - distance(rest.hip, rest.knee) - distance(rest.knee, rest.ankle));
        moved = Math.max(moved, distance(leg.knee, other.knee), distance(leg.hip, other.hip));
        const limit = arcs.legs[index];
        if (limit && limit[0] < 360 && turn(leg.upper) > limit[0] / 2 + 0.5) exceeded.add(`leg${index}.hip`);
        if (limit && limit[1] < 360 && turn(leg.lower - leg.upper) > limit[1] / 2 + 0.5) exceeded.add(`leg${index}.knee`);
      });
      now.arms.forEach((arm, index) => {
        moved = Math.max(moved, distance(arm.elbow, next.arms[index].elbow), distance(arm.shoulder, next.arms[index].shoulder));
        const limit = arcs.arms[index];
        if (limit && limit[0] < 360 && turn(arm.upper) > limit[0] / 2 + 0.5) exceeded.add(`arm${index}.shoulder`);
        if (limit && limit[1] < 360 && turn(arm.lower - arm.upper) > limit[1] / 2 + 0.5) exceeded.add(`arm${index}.elbow`);
      });
      moved = Math.max(moved, distance(now.root, next.root));
      if (frame === count - 1) seam = moved; else peak = Math.max(peak, moved);
    });
    return { action, slip: r2(slip), reach: r2(Math.max(0, reach)), seam: r2(seam), peak: r2(peak), exceeded: [...exceeded].sort() };
  });
}

/** 作りたての部品の記録: 継ぎ手は目録の型の値から始める（絵に合わせて利用者が直す）。backend の生成後の記録と同じ形。 */
export function templateRecord(template: PartTemplate, civilization: string, partId: string, asset: (segment: string) => string = (segment) => `${partId}-${segment}`): PartRecord {
  return {
    part_id: partId, template: template.id, civilization, slot: template.slot, ...(template.variant ? { variant: template.variant } : {}), family: template.family, state: "ready",
    segments: template.segments.map((segment) => ({ id: segment.id, asset_id: asset(segment.id), ...(segment.attach ? { attach: segment.attach } : {}), hardpoints: templateDoc(segment) })),
  };
}
