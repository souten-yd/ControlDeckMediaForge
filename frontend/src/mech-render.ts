/* メカ工房の描画（canvas）。部品の絵を層ごとに重ね、既存の関節設定の描画（game2d-rig の renderRig）へ渡す。
 * 動きの計算も描き方（コマの並び・関節のつなぎ・発光）も renderRig のまま。違いは「層ごとの絵」を渡すことだけで、
 * 別々に作った部品は重なりの下の絵を失わずに動く。 */
import { count, renderRig, walks, type Motion, type RigLayerImages } from "./game2d-rig.ts";
import type { Assembly, Placed, RigExport } from "./mech-logic.ts";

export type Images = Record<string, HTMLImageElement>;
export function loadImage(url: string): Promise<HTMLImageElement> {
  return new Promise((resolve, reject) => { const image = new Image(); image.onload = () => resolve(image); image.onerror = () => reject(new Error("image")); image.src = url; });
}

function canvas(width: number, height: number): HTMLCanvasElement {
  const node = document.createElement("canvas");
  node.width = width; node.height = height;
  return node;
}
/** 部品を 1 つ描く。反対側の写しは、その部品の絵の上だけを暗くする。 */
function drawPiece(target: CanvasRenderingContext2D, item: Placed, images: Images, width: number, height: number): void {
  const image = images[item.assetId];
  if (!image) return;
  const draw = (ctx: CanvasRenderingContext2D) => { ctx.setTransform(...item.matrix); ctx.drawImage(image, 0, 0, item.width, item.height); ctx.setTransform(1, 0, 0, 1, 0, 0); };
  if (item.shade >= 1) { draw(target); return; }
  const sheet = canvas(width, height), ctx = sheet.getContext("2d")!;
  draw(ctx);
  ctx.globalCompositeOperation = "source-atop";
  ctx.fillStyle = `rgba(8, 10, 16, ${1 - item.shade})`;
  ctx.fillRect(0, 0, width, height);
  target.drawImage(sheet, 0, 0);
}
/** 層 1 枚（組んだ姿と同じ大きさ・同じ座標に、その層の部品だけ）。 */
export function composeLayer(assembly: Assembly, keys: string[] | null, images: Images): HTMLCanvasElement {
  const sheet = canvas(assembly.width, assembly.height), ctx = sheet.getContext("2d")!;
  for (const item of assembly.placed) if (!keys || keys.includes(item.key)) drawPiece(ctx, item, images, assembly.width, assembly.height);
  return sheet;
}

export interface MotionSheet { sheet: HTMLCanvasElement; width: number; height: number; columns: number; frames: number }
/** 1 動作 16 コマのシート。車台（戦車・ホバー）は関節設定に無い層なので、各コマの奥へ描き足す（ホバーは上下に揺らす）。 */
export function renderMotion(assembly: Assembly, exported: RigExport, images: Images, action: Motion, hover: boolean): MotionSheet {
  const flat = composeLayer(assembly, null, images);
  const layers: RigLayerImages = {
    body: composeLayer(assembly, exported.layers.body, images),
    legs: exported.layers.legs.map((leg) => ({ upper: composeLayer(assembly, leg.upper, images), lower: composeLayer(assembly, leg.lower, images), foot: composeLayer(assembly, leg.foot, images) })),
    arms: exported.layers.arms.map((arm) => ({ upper: composeLayer(assembly, arm.upper, images), lower: composeLayer(assembly, arm.lower, images) })),
  };
  const { sheet, width, height } = renderRig(flat, exported.rig, action, layers);
  if (exported.layers.chassis.length) {
    const chassis = composeLayer(assembly, exported.layers.chassis, images);
    const ctx = sheet.getContext("2d")!;
    ctx.globalCompositeOperation = "destination-over";
    for (let frame = 0; frame < count; frame += 1) {
      const bob = hover ? Math.round(3 * Math.sin((frame / count) * 2 * Math.PI)) : 0;
      ctx.drawImage(chassis, (frame % 4) * width + assembly.margin, Math.floor(frame / 4) * height + assembly.margin + bob);
    }
    ctx.globalCompositeOperation = "source-over";
  }
  return { sheet, width, height, columns: 4, frames: count };
}

/** 1 コマを画面の canvas へ描く。地面を流すと、接地した足が地面に付いたままかを目で確かめられる。 */
export function drawFrame(target: HTMLCanvasElement, motion: MotionSheet, frame: number, options: { ground: number | null; flow: boolean; action: Motion; step: number; lap: number }): void {
  if (target.width !== motion.width) target.width = motion.width;
  if (target.height !== motion.height) target.height = motion.height;
  const ctx = target.getContext("2d")!;
  ctx.clearRect(0, 0, target.width, target.height);
  if (options.ground !== null) {
    const y = Math.round(options.ground) + 0.5;
    ctx.strokeStyle = "rgba(128, 136, 150, 0.9)"; ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(target.width, y); ctx.stroke();
    if (options.flow) {
      // 機体が進む分だけ、地面の目盛りが後ろへ流れる（1 コマに歩幅ぶん）。
      const gap = 32, travelled = walks(options.action) ? options.step * (options.lap * motion.frames + frame) : 0;
      for (let x = -(((travelled % gap) + gap) % gap); x < target.width; x += gap) { ctx.beginPath(); ctx.moveTo(Math.round(x) + 0.5, y); ctx.lineTo(Math.round(x) + 0.5, y + 7); ctx.stroke(); }
    }
  }
  ctx.drawImage(motion.sheet, (frame % motion.columns) * motion.width, Math.floor(frame / motion.columns) * motion.height, motion.width, motion.height, 0, 0, motion.width, motion.height);
}
