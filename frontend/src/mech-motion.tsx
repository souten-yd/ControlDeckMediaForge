/* メカ工房 ④: 組んだ機体を今の 4 動作（待機・歩行・攻撃・移動攻撃）で動かして確かめる。
 *
 * 動きは既存の関節設定の計算（game2d-rig の pose・2 節 IK）と描画（renderRig）をそのまま使う。ここは再生と質の確かめだけ:
 * コマ送り・速さ・ループ・拡大・背景（チェッカー／黒／白）・地面の目盛り（足が滑っていないかを目で見る）・全コマの一覧、
 * それと数値の目安（足の滑り・脚の届かなさ・回転の範囲・ループの継ぎ目）。 */
import { useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { Badge, Button, Chips, Notice, Row, Section, Stack, Switch, t } from "@forge/kit";
import { actions, count, walks, type Motion } from "./game2d-rig.ts";
import { motionReport, toRig, type Assembly } from "./mech-logic.ts";
import { drawFrame, loadImage, renderMotion, type Images, type MotionSheet } from "./mech-render";
import { commit, useImages, workshop } from "./mech-store";
import type { Frame, MechClient, MotionSettings } from "./mech-types.ts";
import { BackdropChips, ZoomChips, type Backdrop } from "./mech-workshop";

const SPEEDS = [6, 12, 24];
function Range({ id, label, value, min, max, unit, onChange }: { id: string; label: string; value: number; min: number; max: number; unit: string; onChange: (value: number) => void }) {
  return (
    <div className="sf-range">
      <label htmlFor={id}>{label}</label>
      <input id={id} type="range" min={min} max={max} step={1} value={value} onChange={(event) => onChange(Number(event.target.value))} />
      <output htmlFor={id}>{value}{unit}</output>
    </div>
  );
}

export function MotionScreen({ client, frame, assembly }: { client: MechClient; frame: Frame; assembly: Assembly }) {
  const blueprint = workshop.use((state) => state.blueprint)!;
  const exported = useMemo(() => toRig(assembly, frame, blueprint), [assembly, frame, blueprint]);
  const report = useMemo(() => motionReport(exported.rig, exported.arcs), [exported]);
  const urls = useImages(client, assembly.placed.map((item) => item.assetId));
  const [images, setImages] = useState<Images | null>(null);
  const [action, setAction] = useState<Motion>("walk");
  const [at, setAt] = useState({ frame: 0, lap: 0 });
  const [playing, setPlaying] = useState(() => !(typeof matchMedia === "function" && matchMedia("(prefers-reduced-motion: reduce)").matches));
  const [fps, setFps] = useState(12);
  const [loop, setLoop] = useState(true);
  const [flow, setFlow] = useState(true);
  const [zoom, setZoom] = useState(1);
  const [backdrop, setBackdrop] = useState<Backdrop>("checker");
  const [all, setAll] = useState(false);
  const [failed, setFailed] = useState(false);
  const screen = useRef<HTMLCanvasElement>(null);
  const strip = useRef<HTMLCanvasElement>(null);

  // 部品の絵がすべて読めてから描く。
  const wanted = [...new Set(assembly.placed.map((item) => item.assetId))];
  const ready = wanted.every((id) => urls[id]);
  const key = wanted.join("|");
  useEffect(() => {
    if (!ready) return;
    let alive = true;
    Promise.all(wanted.map(async (id) => [id, await loadImage(urls[id])] as const)).then((pairs) => { if (alive) setImages(Object.fromEntries(pairs)); }, () => { if (alive) setFailed(true); });
    return () => { alive = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ready, key]);
  const sheet = useMemo<MotionSheet | null>(() => {
    if (!images) return null;
    try { return renderMotion(assembly, exported, images, action, frame.id === "hover"); } catch { return null; }
  }, [assembly, exported, images, action, frame.id]);

  useEffect(() => {
    if (!playing || !sheet) return;
    const timer = setInterval(() => setAt((now) => {
      if (now.frame + 1 < count) return { frame: now.frame + 1, lap: now.lap };
      if (!loop) { setPlaying(false); return now; }
      return { frame: 0, lap: now.lap + 1 };
    }), 1000 / fps);
    return () => clearInterval(timer);
  }, [playing, sheet, fps, loop]);
  const ground = assembly.ground === null ? null : assembly.ground + assembly.margin;
  useEffect(() => {
    if (sheet && screen.current) drawFrame(screen.current, sheet, at.frame, { ground, flow, action, step: exported.rig.step, lap: at.lap });
  }, [sheet, at, ground, flow, action, exported.rig.step, all]);
  useEffect(() => {
    const node = strip.current;
    if (!all || !sheet || !node) return;
    // 一覧は半分の大きさで足りる（1 コマずつ大きく見るのは上の再生で）。
    node.width = sheet.sheet.width / 2; node.height = sheet.sheet.height / 2;
    node.getContext("2d")!.drawImage(sheet.sheet, 0, 0, node.width, node.height);
  }, [all, sheet]);

  const step = (delta: number) => { setPlaying(false); setAt((now) => ({ frame: (now.frame + delta + count) % count, lap: now.lap })); };
  const pickAction = (next: Motion) => { setAction(next); setAt({ frame: 0, lap: 0 }); };
  const onKey = (event: KeyboardEvent<HTMLDivElement>) => {
    if ((event.target as HTMLElement).closest("input, button, select, textarea")) return;
    if (event.key === "ArrowLeft") { event.preventDefault(); step(-1); }
    else if (event.key === "ArrowRight") { event.preventDefault(); step(1); }
    else if (event.key === " ") { event.preventDefault(); setPlaying(!playing); }
  };
  const setMotion = (patch: Partial<MotionSettings>, tag: string) => { const now = workshop.get().blueprint!; commit({ blueprint: { ...now, motion: { ...now.motion, ...patch } } }, tag); };
  const current = report.find((item) => item.action === action)!;
  const legged = exported.rig.legs.length > 0;
  const good = (value: boolean) => <Badge tone={value ? "ok" : "warn"}>{value ? t("mechws.motion.ok") : t("mechws.motion.check")}</Badge>;
  return (
    <Stack gap={5} data-mw="motion">
      <div className="sf-editor-grid">
        <Stack>
          <div className="mw-actions" data-mw-actions>
            <Chips label={t("mechws.motion.action")} value={action} onChange={pickAction} choices={actions.map((item) => ({ value: item as Motion, label: t(`mech.rig.${item}`) }))} />
          </div>
          <div className="sf-stage-scroll mw-player" data-mw-player data-frame={at.frame} data-playing={playing || undefined} tabIndex={0} role="group" aria-label={t("mechws.motion.player")} onKeyDown={onKey}>
            <div className="mw-screen mw-bg" data-bg={backdrop} style={{ width: `min(${zoom * 100}%, calc(${zoom} * var(--sf-fit)))` }}>
              <canvas ref={screen} data-mw-canvas role="img" aria-label={t("mechws.motion.canvas", { action: t(`mech.rig.${action}`), frame: at.frame + 1, total: count })} />
              {!sheet && <p className="fk-hint mw-screen-note">{failed ? t("mechws.motion.failed") : t("fk.loading")}</p>}
            </div>
          </div>
          <div className="mw-transport">
            <Button size="sm" data-mw-prev aria-label={t("mechws.motion.prev")} onClick={() => step(-1)}>◀</Button>
            <Button size="sm" variant="primary" data-mw-play aria-pressed={playing} onClick={() => { if (!playing && !loop && at.frame === count - 1) setAt({ frame: 0, lap: 0 }); setPlaying(!playing); }}>{playing ? t("mechws.motion.pause") : t("fk.play")}</Button>
            <Button size="sm" data-mw-next aria-label={t("mechws.motion.next")} onClick={() => step(1)}>▶</Button>
            <input id="mw-frame" className="mw-scrub" type="range" min={0} max={count - 1} step={1} value={at.frame} aria-label={t("mechws.motion.frame")} onChange={(event) => { setPlaying(false); setAt({ frame: Number(event.target.value), lap: at.lap }); }} />
            <output htmlFor="mw-frame" data-mw-frame-no>{at.frame + 1} / {count}</output>
          </div>
          <Row wrap justify="between">
            <Row className="sf-zoom"><span>{t("mechws.motion.speed")}</span><Chips label={t("mechws.motion.speed")} value={fps} onChange={setFps} choices={SPEEDS.map((value) => ({ value, label: `${value} fps` }))} /></Row>
            <ZoomChips value={zoom} onChange={setZoom} steps={[1, 2, 3]} />
          </Row>
          <Row wrap justify="between">
            <BackdropChips value={backdrop} onChange={setBackdrop} />
            <Row wrap>
              <Switch checked={loop} onChange={setLoop} label={t("mechws.motion.loop")} />
              <Switch checked={flow} onChange={setFlow} label={t("mechws.motion.flow")} />
            </Row>
          </Row>
          <Switch checked={all} onChange={setAll} label={t("mechws.motion.all")} />
          {all && <div className="sf-stage-scroll mw-bg" data-bg={backdrop} data-mw-strip><canvas ref={strip} className="mw-strip" role="img" aria-label={t("mechws.motion.all")} /></div>}
          <p className="fk-hint sf-keys">{t("mechws.motion.keys")}</p>
        </Stack>

        <Stack gap={5}>
          <Section title={t("mechws.motion.quality")} hint={t("mechws.motion.quality.hint")}>
            <dl className="mw-facts mw-quality" data-mw-quality>
              <dt>{t("mechws.motion.slip")}</dt>
              <dd data-mw-slip>{legged ? <>{current.slip.toFixed(1)} px {good(current.slip < 0.05)}</> : t("mechws.motion.noLegs")}</dd>
              <dt>{t("mechws.motion.reach")}</dt>
              <dd data-mw-reach>{legged ? <>{current.reach.toFixed(1)} px {good(current.reach < 0.05)}</> : t("mechws.motion.noLegs")}</dd>
              <dt>{t("mechws.motion.range")}</dt>
              <dd data-mw-range>{current.exceeded.length ? <>{t("mechws.motion.range.over", { n: current.exceeded.length })} {good(false)}</> : <>{t("mechws.motion.range.in")} {good(true)}</>}</dd>
              <dt>{t("mechws.motion.seam")}</dt>
              <dd data-mw-seam>{current.seam.toFixed(1)} px <small>{t("mechws.motion.seam.peak", { peak: current.peak.toFixed(1) })}</small> {good(current.seam <= current.peak + 0.05)}</dd>
            </dl>
            {current.reach >= 0.05 && <Notice tone="warn"><span data-mw-reach-note>{t("mechws.motion.reach.note")}</span></Notice>}
            {current.exceeded.length > 0 && <p className="fk-hint" data-mw-exceeded>{t("mechws.motion.range.note", { joints: current.exceeded.join(", ") })}</p>}
            {!exported.compatible && <Notice tone="info"><span data-mw-no-rig>{t(legged ? "mechws.motion.rigProblem" : "mechws.export.noRig")}</span></Notice>}
          </Section>
          <Section title={t("mechws.motion.settings")} hint={t("mechws.motion.settings.hint")}>
            {legged && <Range id="mw-step" label={t("mechws.motion.step")} value={blueprint.motion.step} min={1} max={24} unit=" px" onChange={(value) => setMotion({ step: value }, "motion:step")} />}
            {legged && <Range id="mw-lift" label={t("mechws.motion.lift")} value={blueprint.motion.lift} min={1} max={48} unit=" px" onChange={(value) => setMotion({ lift: value }, "motion:lift")} />}
            <Range id="mw-joint" label={t("mechws.motion.joint")} value={blueprint.motion.joint} min={1} max={24} unit=" px" onChange={(value) => setMotion({ joint: value }, "motion:joint")} />
            {walks(action) && legged && <p className="fk-hint">{t("mechws.motion.stride", { px: blueprint.motion.step * count })}</p>}
          </Section>
          <Row wrap>
            <Button data-mw-back-assembly onClick={() => workshop.set({ screen: "assembly" })}>{t("mechws.motion.back")}</Button>
            <Button variant="primary" icon="export" data-mw-to-export onClick={() => workshop.set({ screen: "export" })}>{t("mechws.toExport")}</Button>
          </Row>
        </Stack>
      </div>
    </Stack>
  );
}
