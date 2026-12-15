import { useEffect, useRef, useState, type ChangeEvent } from "react";
import { Button, Card, Field, Row, t, useLocale } from "@forge/kit";

const LIMIT = 8 * 1024 * 1024;
const SIDE = 2048;
const SIGNATURE = [137, 80, 78, 71, 13, 10, 26, 10];
const MODES = { idle: [10, 4], cruise: [44, 10], boost: [104, 16] } as const;
type Mode = keyof typeof MODES;
type Status = "empty" | "reading" | "ready" | "invalid" | "size" | "decode" | "saveError";

async function pngHeader(file: File) {
  if (file.size < 33) return { error: "invalid" } as const;
  if (file.size > LIMIT) return { error: "size" } as const;
  const bytes = new Uint8Array(await file.slice(0, 33).arrayBuffer());
  if (bytes.length !== 33 || !SIGNATURE.every((byte, i) => byte === bytes[i])) return { error: "invalid" } as const;
  const header = new DataView(bytes.buffer);
  if (header.getUint32(8) !== 13 || header.getUint32(12) !== 0x49484452) return { error: "invalid" } as const;
  const width = header.getUint32(16), height = header.getUint32(20);
  if (!width || !height || width > SIDE || height > SIDE) return { error: "size" } as const;
  return { width, height } as const;
}

function paint(canvas: HTMLCanvasElement, ship: ImageBitmap | null, mode: Mode, time: number) {
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  ctx.clearRect(0, 0, canvas.width, canvas.height);
  if (!ship) return;
  const [reach, radius] = MODES[mode];
  const scale = Math.min(390 / ship.width, 270 / ship.height, 1.5);
  const w = ship.width * scale, h = ship.height * scale;
  const x = (canvas.width - w) / 2 + 48, y = (canvas.height - h) / 2, cy = y + h / 2;
  const stern = x + 1, tail = stern - reach * (1 + 0.07 * Math.sin(time / 100));
  const glow = ctx.createLinearGradient(tail, cy, stern, cy);
  glow.addColorStop(0, "rgba(56,156,255,0)");
  glow.addColorStop(.56, "rgba(49,179,255,.73)");
  glow.addColorStop(1, "#c8f8ff");
  ctx.fillStyle = glow;
  ctx.beginPath();
  ctx.moveTo(tail, cy);
  ctx.quadraticCurveTo((tail + stern) / 2, cy - radius, stern, cy - radius);
  ctx.lineTo(stern, cy + radius);
  ctx.quadraticCurveTo((tail + stern) / 2, cy + radius, tail, cy);
  ctx.closePath();
  ctx.fill();
  ctx.drawImage(ship, x, y, w, h);
}

/** Independent from Jobs, Library, Host bridge and model capabilities: selected PNG stays in tab memory. */
export function ShipLocalPreview() {
  useLocale();
  const [open, setOpen] = useState(false);
  return <div className="fk-stack" data-ship-motion>
    <Row wrap><Button data-ship-open aria-expanded={open} aria-controls={open ? "ship-local-preview" : undefined}
      onClick={() => setOpen((value) => !value)}>{t("shipLocal.title")}</Button></Row>
    {open && <ShipCanvas />}
  </div>;
}

function ShipCanvas() {
  useLocale();
  const picker = useRef<HTMLInputElement>(null), canvas = useRef<HTMLCanvasElement>(null);
  const bitmap = useRef<ImageBitmap | null>(null), version = useRef(0), busy = useRef(false);
  const [status, setStatus] = useState<Status>("empty");
  const [mode, setMode] = useState<Mode>("idle");

  function drop() {
    version.current += 1;
    bitmap.current?.close();
    bitmap.current = null;
  }
  function clear() {
    drop();
    if (picker.current) picker.current.value = "";
    setStatus("empty");
  }
  useEffect(() => {
    window.addEventListener("pagehide", clear);
    return () => { window.removeEventListener("pagehide", clear); drop(); };
  }, []);

  useEffect(() => {
    if (canvas.current) paint(canvas.current, bitmap.current, mode, 0);
    if (status !== "ready") return;
    const motion = matchMedia("(prefers-reduced-motion: reduce)");
    let frame = 0, last = 0;
    const animate = (time: number) => {
      if (time - last >= 1000 / 30 && canvas.current && bitmap.current) {
        paint(canvas.current, bitmap.current, mode, time);
        last = time;
      }
      frame = requestAnimationFrame(animate);
    };
    const sync = () => {
      cancelAnimationFrame(frame);
      if (!motion.matches && !document.hidden && bitmap.current) frame = requestAnimationFrame(animate);
      else if (canvas.current) paint(canvas.current, bitmap.current, mode, 0);
    };
    motion.addEventListener("change", sync);
    document.addEventListener("visibilitychange", sync);
    sync();
    return () => {
      cancelAnimationFrame(frame);
      motion.removeEventListener("change", sync);
      document.removeEventListener("visibilitychange", sync);
    };
  }, [mode, status]);

  async function choose(event: ChangeEvent<HTMLInputElement>) {
    const file = event.currentTarget.files?.[0];
    if (!file || busy.current) return;
    drop();
    const request = version.current;
    busy.current = true;
    setStatus("reading");
    try {
      const header = await pngHeader(file);
      if (version.current !== request) return;
      if (header.error) { setStatus(header.error); return; }
      const result = await createImageBitmap(file.slice(0, file.size, "image/png"));
      if (version.current !== request || result.width !== header.width || result.height !== header.height) {
        result.close();
        if (version.current === request) setStatus("decode");
        return;
      }
      bitmap.current = result;
      setStatus("ready");
    } catch {
      if (version.current === request) setStatus("decode");
    } finally {
      busy.current = false;
      if (picker.current) picker.current.value = "";
    }
  }

  function save() {
    if (!bitmap.current) return;
    const output = document.createElement("canvas");
    output.width = 640;
    output.height = 400;
    paint(output, bitmap.current, mode, 0);
    try {
      const url = output.toDataURL("image/png");  // Fixed small canvas; no persistent or temporary object URL.
      if (!url.startsWith("data:image/png;base64,") || url.length > 2_800_000) { setStatus("saveError"); return; }
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = "ship-preview.png";
      anchor.click(); // Same user gesture; does not use the Host bridge or create a server asset.
    } catch { setStatus("saveError"); }
  }

  const equipped = status === "ready" || status === "saveError";
  return <Card id="ship-local-preview" data-ship-panel>
    <div className="fk-stack" data-gap="3">
      <p className="fk-hint">{t("shipLocal.hint")}</p>
      <Field label={t("shipLocal.file")} htmlFor="ship-local-file">
        <input id="ship-local-file" ref={picker} type="file" accept="image/png,.png" disabled={status === "reading"} onChange={choose} />
      </Field>
      <canvas ref={canvas} className="mf-ship-canvas" width="640" height="400" role="img" aria-label={t("shipLocal.canvas")} />
      <Row wrap>
        {(Object.keys(MODES) as Mode[]).map((name) => <Button key={name} disabled={!equipped} aria-pressed={mode === name}
          variant={mode === name ? "primary" : "default"} data-ship-mode={name} onClick={() => { setMode(name); if (status === "saveError") setStatus("ready"); }}>
          {t(`shipLocal.${name}`)}
        </Button>)}
      </Row>
      <Row wrap>
        <Button data-ship-save disabled={!equipped} icon="download" onClick={save}>{t("shipLocal.save")}</Button>
        <Button data-ship-clear disabled={status === "empty" || status === "reading"} variant="ghost" onClick={clear}>{t("shipLocal.clear")}</Button>
      </Row>
      <p className="fk-hint" role="status" data-ship-status={status}>{t(`shipLocal.status.${status}`)}</p>
    </div>
  </Card>;
}
