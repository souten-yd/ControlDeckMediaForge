import { useEffect, useRef, useState } from "react";
import { Button, Chips, Row, Stack, t } from "@forge/kit";

const colors = { amber: [255, 150, 44], cyan: [56, 228, 255], red: [255, 65, 38] };
type Color = keyof typeof colors;
export type Lamp = { x: number; y: number; radius: number; color: Color };
export const LIGHT_FRAMES = 16;

// All edits are local to the lens and its short horizontal flare. Source alpha is immutable.
export function illuminate(ctx: CanvasRenderingContext2D, lamp: Lamp, power: number) {
  if (power <= 0) return;
  const { x, y, radius: r, color } = lamp;
  const left = Math.max(0, x - r * 2), top = Math.max(0, y - r);
  const right = Math.min(ctx.canvas.width, x + r * 2 + 1), bottom = Math.min(ctx.canvas.height, y + r + 1);
  const patch = ctx.getImageData(left, top, right - left, bottom - top);
  const data = patch.data;
  for (let j = top; j < bottom; j++) {
    for (let i = left; i < right; i++) {
      const offset = ((j - top) * patch.width + i - left) * 4;
      if (!data[offset + 3]) continue;
      const dx = (i - x) / r, dy = (j - y) / r;
      const d = dx * dx + dy * dy;
      const core = Math.exp(-d * 72);
      const bloom = Math.exp(-d * 5) * 0.65;
      const streak = Math.exp(-dx * dx - dy * dy * 680) * 0.7;
      for (let c = 0; c < 3; c++) {
        const strength = core * 0.85 + (bloom + streak) * colors[color][c] / 255;
        data[offset + c] += (255 - data[offset + c]) * Math.min(1, strength * power);
      }
    }
  }
  ctx.putImageData(patch, left, top);
}

export function lightSheet(source: HTMLCanvasElement, lamps: Lamp[]) {
  const { width, height } = source;
  const sheet = document.createElement("canvas");
  sheet.width = width * 4;
  sheet.height = height * 4;
  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  const frame = canvas.getContext("2d", { willReadFrequently: true })!;
  const target = sheet.getContext("2d")!;
  for (let i = 0; i < LIGHT_FRAMES; i++) {
    // Rebuild from the exact original so no brightness accumulates between frames.
    frame.clearRect(0, 0, width, height);
    frame.drawImage(source, 0, 0);
    const phase = i * Math.PI / LIGHT_FRAMES;
    lamps.forEach((lamp, j) => illuminate(frame, lamp, Math.sin(phase) ** (2 + (j % 3) * 2)));
    target.drawImage(canvas, i % 4 * width, Math.floor(i / 4) * height);
  }
  return sheet;
}

export function LightEditor({ source, bake }: { source: HTMLCanvasElement; bake: (lights: Lamp[]) => void }) {
  const [lamps, setLamps] = useState<Lamp[]>([]);
  const [color, setColor] = useState<Color>("amber");
  const [percent, setPercent] = useState(8);
  const ref = useRef<HTMLCanvasElement>(null);
  const { width, height } = source;
  const size = Math.min(width, height);
  useEffect(() => {
    const ctx = ref.current!.getContext("2d", { willReadFrequently: true })!;
    ctx.clearRect(0, 0, width, height);
    ctx.drawImage(source, 0, 0);
    lamps.forEach(lamp => illuminate(ctx, lamp, 1));
  }, [source, width, height, lamps]);

  return <Stack>
    <p className="fk-hint">{t("mech.lightHint")}</p>
    <Chips label={t("mech.lightColor")} value={color}
      choices={(Object.keys(colors) as Color[]).map(value => ({value, label: t(`mech.${value}`)}))}
      onChange={setColor} />
    <Chips label={t("mech.lightSize")} value={percent}
      choices={[2, 4, 8, 14].map(value => ({ value, label: value + "%" }))} onChange={setPercent} />
    <div className="g2d-stage" style={{ gridTemplateColumns: "minmax(0, 1fr)" }}>
      <canvas ref={ref} data-lamp-source aria-label={t("mech.lightHint")} width={width} height={height}
        style={{ maxWidth: "100%", maxHeight: "60dvh", width: "auto", height: "auto", cursor: "crosshair" }}
        onClick={event => {
          if (lamps.length >= 8) return;
          const box = event.currentTarget.getBoundingClientRect();
          const x = Math.min(width - 1, Math.floor((event.clientX - box.left) * width / box.width));
          const y = Math.min(height - 1, Math.floor((event.clientY - box.top) * height / box.height));
          setLamps([...lamps, { x, y, color, radius: Math.max(1, Math.round(size * percent / 100)) }]);
        }} />
    </div>
    <Row wrap>
      <span>{lamps.length} / 8</span>
      <Button disabled={!lamps.length} onClick={() => setLamps(lamps.slice(0, -1))}>{t("mech.undo")}</Button>
      <Button data-lamp-bake disabled={!lamps.length} onClick={() => bake(lamps)}>{t("mech.bake")}</Button>
    </Row>
  </Stack>;
}
