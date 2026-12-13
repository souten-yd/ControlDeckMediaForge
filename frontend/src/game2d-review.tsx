import { useEffect, useRef, useState } from "react";
import { Button, Card, Chips, Field, Notice, Row, Stack, Switch, t } from "@forge/kit";

import { LightEditor, lightSheet, LIGHT_FRAMES, type Lamp } from "./game2d-lights";
import { actions, attacks, walks, count, parseRig, release, renderRig, type Motion, type Rig } from "./game2d-rig.ts";
import { estimateStep, frameDifference } from "./game2d-difference.ts";

type Strip = { motion?: Motion; stepX?: number; suggested: number | null; changes: number[]; sheet: HTMLCanvasElement; columns: number; width: number; height: number; names: string[] };
const MAX_FRAMES = 16;
const MAX_SIDE = 1024;

// Accept a bounded sequence of equal-sized PNGs. No resize, palette conversion or server upload.
async function readStrip(files: File[]): Promise<Strip> {
  if (files.length < 1 || files.length > MAX_FRAMES) throw Error("count");
  const names: string[] = [];
  const sheet = document.createElement("canvas");
  const columns = Math.ceil(Math.sqrt(files.length));
  const ctx = sheet.getContext("2d", { willReadFrequently: true })!;
  let width = 0, height = 0;
  for (const file of files.sort((a, b) => a.name.localeCompare(b.name, "en", { numeric: true }))) {
    if (file.size > 8 * 1024 * 1024) throw Error("file");
    const header = new DataView(await file.slice(0, 24).arrayBuffer());
    if (header.getUint32(0) !== 0x89504e47 || header.getUint32(4) !== 0x0d0a1a0a ||
        header.getUint32(12) !== 0x49484452) throw Error("png");
    const w = header.getUint32(16), h = header.getUint32(20);
    if (!w || !h || w > MAX_SIDE || h > MAX_SIDE) throw Error("size");
    if (!names.length) {
      width = w;
      height = h;
      sheet.width = w * columns;
      sheet.height = h * Math.ceil(files.length / columns);
    } else if (w !== width || h !== height) throw Error("mismatch");
    const image = await createImageBitmap(file);
    try {
      if (image.width !== w || image.height !== h) throw Error("orientation");
      ctx.drawImage(image, names.length % columns * w, Math.floor(names.length / columns) * h);
    } finally {
      image.close();
    }
    names.push(file.name);
  }
  return analyze(sheet, columns, width, height, names);
}

function analyze(sheet: HTMLCanvasElement, columns: number, width: number, height: number, names: string[]): Strip {
  const ctx = sheet.getContext("2d", { willReadFrequently: true })!;
  // Compare each adjacent pair once, including the wrap back to frame zero.
  const read = (i: number) => ctx.getImageData(i % columns * width, Math.floor(i / columns) * height, width, height).data;
  let last = read(names.length - 1);
  let baseline = -1;
  const changes = names.map((_, i) => {
    const current = read(i);
    for (let y = height - 1; y > baseline; y--) {
      const start = y * width * 4;
      for (let p = start + 3; p < start + width * 4; p += 4) {
        if (current[p] >= 128) { baseline = y; break; }
      }
    }
    const ratio = frameDifference(last, current);
    last = current;
    return ratio;
  });
  const suggested = baseline < 3 ? null : estimateStep(names.map((_, i) => {
    const line = ctx.getImageData(i % columns * width, Math.floor(i / columns) * height + baseline - 2, width, 1);
    return line.data.filter((_, p) => p % 4 === 3);
  }));
  return { sheet, columns, width, height, names, changes, suggested };
}

// Standalone flipbook. Only generated numeric geometry and PNG pixels go into HTML.
// In particular, neither local filenames nor user-entered text are executable markup.
function flipbook(strip: Strip, fps: number, step: number): string {
  const { width, height, columns, sheet, names } = strip;
  const frames = names.map((_, i) => {
    const x = -(i % columns) * 100 / columns;
    const y = -Math.floor(i / columns) * 100 * height / sheet.height;
    return `${100 * i / names.length}%{transform:translate(${x}%,${y}%)}`;
  });
  const grid = step ? `
main{position:relative;isolation:isolate;container-type:inline-size}
main::before{content:"";position:absolute;inset:0;z-index:-1;background-image:linear-gradient(90deg,#81909d 1px,transparent 1px);background-size:${100 * Math.abs(step) * names.length / width}% 100%;
animation:ground ${names.length / fps}s steps(${names.length},end) infinite}
@keyframes ground{to{background-position-x:${-100 * step * names.length / width}cqw}}
input:checked~main::before{animation-play-state:paused}` : "";
  return `<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>MediaForge · Motion</title><style>
body{color:#ecf1fe;background:#111724;font:16px system-ui;margin:3vh auto;width:min(94vw,${width}px)}
main{aspect-ratio:${width}/${height};overflow:hidden;background:#252d3c;margin-top:12px}
img{display:block;width:${columns * 100}%;animation:play ${names.length / fps}s steps(1,end) infinite}
@keyframes play{${frames.join("")}100%{transform:translate(0,0)}}
input:checked~main img{animation-play-state:paused}
${grid}
</style><input id="hold" type="checkbox"><label for="hold">Pause · ${fps} fps</label>
<main><img alt="Animation" src="${sheet.toDataURL()}"></main></html>`;
}

type Format = "png" | "json" | "html";

function download(strip: Strip, fps: number, step: number, format: Format) {
  const { sheet, width, height, columns, names } = strip;
  const frames = names.map((name, i) => ({
    name, x: i % columns * width, y: Math.floor(i / columns) * height, width, height,
  }));
  const link = document.createElement("a");
  link.download = "motion." + format;
  let data: Blob;
  if (format === "png") {
    link.href = sheet.toDataURL();
    link.click();
    return;
  }
  if (format === "json") {
    const motion = strip.motion;
    const metadata = {
      image: "motion.png", fps, frames,
      ...(motion ? { motion, loop: !attacks(motion) } : {}),
      ...(motion && attacks(motion) ? { releaseFrame: release } : {}),
      ...(step ? { stepX: step } : {}),
    };
    data = new Blob([JSON.stringify(metadata, null, 2)], { type: "application/json" });
  } else {
    data = new Blob([flipbook(strip, fps, step)], { type: "text/html;charset=utf-8" });
  }
  const url = URL.createObjectURL(data);
  link.href = url;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 30000);
}

function ReviewPlayer({ strip, idle = false }: { strip: Strip; idle?: boolean }) {
  const { sheet, width, height, names, columns } = strip;
  const canvas = useRef<HTMLCanvasElement>(null);
  const [playing, setPlaying] = useState(idle || !!strip.motion);
  const [overlay, setOverlay] = useState(false);
  const [step, setStep] = useState(strip.stepX ?? 0);
  const [fps, setFps] = useState(strip.motion ? 12 : 6);
  const [index, setIndex] = useState(idle || strip.motion ? 0 : 1);
  useEffect(() => {
    if (!playing) return;
    const timer = setInterval(() => setIndex(i => (i + 1) % names.length), 1000 / fps);
    return () => clearInterval(timer);
  }, [playing, fps, names]);
  useEffect(() => {
    const ctx = canvas.current!.getContext("2d")!;
    ctx.clearRect(0, 0, width, height);
    if (step) {
      const period = Math.abs(step) * names.length;
      ctx.fillStyle = "#81909d";
      for (let x = (period - index * step) % period; x < width; x += period) {
        ctx.fillRect(x, 0, 1, height);
      }
    }
    ctx.drawImage(sheet, index % columns * width, Math.floor(index / columns) * height, width, height, 0, 0, width, height);
    if (overlay && index !== 0) {
      ctx.globalAlpha = 0.5;
      ctx.drawImage(sheet, 0, 0, width, height, 0, 0, width, height);
      ctx.globalAlpha = 1;
    }
  }, [index, overlay, sheet, columns, width, height, step, names.length]);
  return (
    <Stack>
      <div className="g2d-stage" style={{ gridTemplateColumns: "minmax(0, 1fr)" }} data-review-frame={index}>
        <canvas ref={canvas} aria-label={names[index]} width={width} height={height} style={{ maxWidth: "100%", maxHeight: "60dvh", objectFit: "contain" }} />
      </div>
      <span className="fk-hint" style={{overflowWrap: "anywhere"}}>{index + 1} / {names.length} · {names[index]}</span>
      <span data-review-diff className="fk-hint">{t("mech.difference", { percent: (strip.changes[index] * 100).toFixed(2) })}</span>
      {strip.changes.every(n => n === 0) && <Notice tone="warn"><span data-review-similar>{t("mech.similar")}</span></Notice>}
      <Row wrap>
        <Button data-review-play onClick={() => setPlaying(!playing)}>{playing ? t("game2d.editor.pause") : t("fk.play")}</Button>
        <Button data-review-step onClick={() => { setPlaying(false); setIndex((index + 1) % names.length); }}>{t("mech.step")}</Button>
        <Switch label={t("mech.overlay")} checked={overlay} onChange={setOverlay} />
      </Row>
      <Chips label={t("game2d.editor.speed")} value={fps} choices={[2, 6, 8, 12, 24].map(value => ({value, label: value + " fps"}))} onChange={setFps} />
      {!idle && <Field label={t("mech.stepX")} htmlFor="review-step-x"
        hint={t("mech.ground", { speed: step * fps, distance: step * names.length })}>
        <input id="review-step-x" type="range" min="-64" max="64" step="1" value={step}
          onChange={e => setStep(Number(e.target.value))} />
        <output htmlFor="review-step-x"> {step} px</output>
      </Field>}
      {!idle && strip.suggested !== null && <Row wrap>
        <Button data-review-estimate onClick={() => setStep(strip.suggested!)}>
          {t("mech.estimate", { step: strip.suggested })}
        </Button>
      </Row>}
      <Row wrap>
        {(["png", "json", "html"] as const).map(ext =>
          <Button key={ext} icon="download" data-review-save={ext} onClick={() => download(strip, fps, step, ext)}>{ext.toUpperCase()}</Button>)}
      </Row>
    </Stack>
  );
}

function RigEditor({ source }: { source: HTMLCanvasElement }) {
  const [rig, setRig] = useState<Rig | null>(null);
  const [result, setResult] = useState<Strip | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(false);
  async function read(file: File) {
    setBusy(true);
    setError(false);
    setRig(null);
    setResult(null);
    try {
      if (file.size > 256 * 1024) throw Error("size");
      setRig(parseRig(await file.text(),source.width,source.height));
    } catch { setError(true); }
    finally { setBusy(false); }
  }
  function generate(motion: Motion) {
    if (!rig) return;
    setError(false);
    try {
      const { sheet, width, height } = renderRig(source,rig,motion);
      const names = Array.from({length:count},(_,i) => motion+"-"+String(i).padStart(2,"0")+".png");
      setResult({ ...analyze(sheet,4,width,height,names), motion, stepX:walks(motion) ? rig.step : 0 });
    } catch { setResult(null); setError(true); }
  }
  return <Stack>
    <Field label={t("mech.rig")} htmlFor="review-rig" hint={t("mech.rigHint")}>
      <input id="review-rig" type="file" accept=".json" disabled={busy} style={{maxWidth:"100%"}}
        onChange={e => {
          const file = e.target.files?.[0];
          e.target.value = "";
          if (file) void read(file);
        }} />
    </Field>
    {error && <Notice tone="warn"><span data-rig-error>{t("mech.rigError")}</span></Notice>}
    {rig && <Row wrap>{actions.map(motion =>
      <Button key={motion} data-rig-motion={motion} onClick={() => generate(motion)}>{t(`mech.rig.${motion}`)}</Button>
    )}</Row>}
    {result && <ReviewPlayer key={result.motion} strip={result} />}
  </Stack>;
}

export function ReviewFrames() {
  const [strip, setStrip] = useState<Strip | null>(null);
  const [idle, setIdle] = useState<Strip | null>(null);
  const [rigMode,setRigMode] = useState(false);
  function bake(lamps: Lamp[]) {
    if (!strip) return;
    try {
      const sheet = lightSheet(strip.sheet, lamps);
      const names = Array.from({ length: LIGHT_FRAMES }, (_, i) => "idle-" + String(i).padStart(2, "0") + ".png");
      setIdle(analyze(sheet, 4, strip.width, strip.height, names));
      setFailed(false);
    } catch { setFailed(true); }
  }
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  async function load(files: File[]) {
    setBusy(true);
    setFailed(false);
    setStrip(null);
    setIdle(null);
    try { setStrip(await readStrip(files)); }
    catch { setFailed(true); }
    finally { setBusy(false); }
  }
  return <Card>
    <Stack>
      <Field label={t("mech.review")} htmlFor="review-files" hint={t("mech.files")}>
        <input id="review-files" type="file" accept="image/png" multiple disabled={busy} style={{maxWidth: "100%"}}
          onChange={event => {
            const files = Array.from(event.target.files ?? []);
            event.target.value = "";
            if (files.length) void load(files);
          }} />
      </Field>
      {failed && <Notice tone="warn"><span data-review-error>{t("mech.failed")}</span></Notice>}
      {strip && strip.names.length > 1 && <ReviewPlayer strip={strip} />}
      {strip && strip.names.length === 1 && <>
        <Switch label={t("mech.rigMode")} checked={rigMode} onChange={value => { setIdle(null); setRigMode(value); }} />
        {rigMode ? <RigEditor source={strip.sheet} /> : <div hidden={!!idle}><LightEditor source={strip.sheet} bake={bake} /></div>}
        {idle && <>
          <Button onClick={() => setIdle(null)}>{t("mech.adjust")}</Button>
          <ReviewPlayer strip={idle} idle />
        </>}
      </>}
    </Stack>
  </Card>;
}
