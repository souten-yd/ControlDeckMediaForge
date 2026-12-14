/* メカ工房（Mech Workshop）: ロボを部品ごとに作り、継ぎ手で組み、動かして確かめる画面（作る → ゲーム素材（2D）→ メカ工房）。
 *
 * 流れは 5 つ: ① 文明と型 → ② 部品を選ぶ（枠ごとに候補を作り、入れ替え・ロック・作り直し）→ ③ 組み立てる（継ぎ手・描く順）
 * → ④ 動きを確かめる（今の 4 動作）→ ⑤ 書き出す。作った部品は在庫に残り、別の機体へ使い回せる。
 * 目録（文明・型・枠・部品）はサーバーから読み、画面には書かない。相手は mech-client.ts が決める（設計書 §7）。
 * 並べ方・選び方の部品は艦船工廠のもの（RadioCards・Palette・Steps）を使う。 */
import { useEffect, useMemo, useState, type ReactNode } from "react";
import {
  Badge, Button, Chips, describeError, ErrorNotice, ExpertHint, ExpertOnly, Field, Notice, Progress, Row, Section, Select, Sheet, Stack, Switch, t, TextArea, TextInput,
  toast, ToggleChips, useLocale,
} from "@forge/kit";
import * as legacy from "./legacy/workspace.js";
import { actions as MOTIONS } from "./game2d-rig.ts";
import { AssemblyScreen } from "./mech-assembly";
import { mechClient } from "./mech-client";
import { assemble, layoutPart, ownMounts, recipeFor, templatesFor, toRig, type Assembly, type Mat } from "./mech-logic.ts";
import { MotionScreen } from "./mech-motion";
import { attachPart, chooseCivilization, chooseFrame, frameOf, jobIdsOf, patchSlot, saveAll, useImages, usePartJobs, workshop, type Screen } from "./mech-store";
import type { Frame, FrameMount, MechCatalog, MechClient, PartRecord, PartTemplate } from "./mech-types.ts";
import { Num, Palette, RadioCards, Steps } from "./starship-foundry";
import { MAX_EXTRA, parseSeed, pick } from "./starship-logic.ts";
import { GROUPS } from "./starship-types.ts";

const MAX_COUNT = 3;
const EXPORT_SIZES = ["64", "128", "256"];
export const BACKDROPS = ["checker", "black", "white"] as const;
export type Backdrop = typeof BACKDROPS[number];

function loadCatalog(client: MechClient): void {
  workshop.set({ catalogError: null });
  client.catalog().then((catalog) => {
    const state = workshop.get();
    workshop.set({ catalog, civilization: catalog.civilizations.some((item) => item.id === state.civilization) ? state.civilization : catalog.civilizations[0]?.id ?? "" });
    // 既定値: 先頭の文明・先頭の型（二脚）・枠ごとの標準の部品。そのまま 1 回押せば部品ができる。
    if (!catalog.frames.some((item) => item.id === workshop.get().frame)) chooseFrame(catalog.frames[0]?.id ?? "");
  }, (error) => workshop.set({ catalogError: error }));
}
/** 仕事が変わったら描き直す。 */
function useJobs(client: MechClient): void {
  const [, setTick] = useState(0);
  useEffect(() => client.subscribe(() => setTick((value) => value + 1)), [client]);
}
/** いまの設計図を組んだ姿。 */
export function useAssembly(frame: Frame | undefined): Assembly | null {
  const blueprint = workshop.use((state) => state.blueprint);
  const parts = workshop.use((state) => state.parts);
  return useMemo(() => (blueprint && frame ? assemble(blueprint, frame, parts) : null), [blueprint, frame, parts]);
}
export const mountName = (catalog: MechCatalog, mount: FrameMount, locale: string): string => {
  const slot = catalog.slots.find((item) => item.id === mount.slot);
  const variant = (mount.slot === "leg" || mount.slot === "torso") && mount.variant ? slot?.variants?.find((item) => item.id === mount.variant) : undefined;
  return variant ? `${pick(slot?.label, locale, mount.slot)}（${pick(variant.label, locale, mount.variant)}）` : pick(slot?.label, locale, mount.slot);
};
const templateOf = (catalog: MechCatalog, id: string | undefined): PartTemplate | undefined => catalog.parts.find((item) => item.id === id);

/* ── 絵 ───────────────────────────────────────────────────────────────── */
/** 部品の絵を行列で置いた図（SVG）。組んだ姿にも、部品 1 つの絵にも使う。 */
export function Figure({ items, urls, box, label, children }: {
  items: { key: string; assetId: string; width: number; height: number; matrix: Mat; shade?: number }[]; urls: Record<string, string>;
  box: [number, number, number, number]; label: string; children?: ReactNode;
}) {
  return (
    <svg className="mw-figure" viewBox={`${box[0]} ${box[1]} ${Math.max(1, box[2] - box[0])} ${Math.max(1, box[3] - box[1])}`} role="img" aria-label={label}>
      {items.map((item) => urls[item.assetId] && (
        <image key={item.key} href={urls[item.assetId]} width={item.width} height={item.height} preserveAspectRatio="none" transform={`matrix(${item.matrix.join(" ")})`}
          style={item.shade !== undefined && item.shade < 1 ? { filter: `brightness(${item.shade})` } : undefined} />
      ))}
      {children}
    </svg>
  );
}
/** 部品 1 つの絵（節を関節でつないだ姿）。 */
export function PartFigure({ client, record, label }: { client: MechClient; record: PartRecord; label: string }) {
  const layout = useMemo(() => layoutPart(record), [record]);
  const urls = useImages(client, record.segments.map((segment) => segment.asset_id));
  if (!layout) return null;
  const pad = 8;
  return <Figure label={label} urls={urls} box={[layout.box[0] - pad, layout.box[1] - pad, layout.box[2] + pad, layout.box[3] + pad]}
    items={layout.items.map((item) => ({ key: item.segment, assetId: item.assetId, width: item.width, height: item.height, matrix: item.matrix }))} />;
}
export function BackdropChips({ value, onChange }: { value: Backdrop; onChange: (value: Backdrop) => void }) {
  return <Chips label={t("mechws.backdrop")} value={value} onChange={onChange} choices={BACKDROPS.map((item) => ({ value: item, label: t(`mechws.backdrop.${item}`) }))} />;
}
export function ZoomChips({ value, onChange, steps = [1, 2, 4] }: { value: number; onChange: (value: number) => void; steps?: number[] }) {
  return <Row className="sf-zoom"><span>{t("mechws.zoom")}</span><Chips label={t("mechws.zoom")} value={value} onChange={onChange} choices={steps.map((item) => ({ value: item, label: `${item}×` }))} /></Row>;
}

/** 部品を大きく見る（拡大・背景の切り替え）。生成物の質を確かめるための窓。 */
function PartViewer({ client, catalog, record, onClose }: { client: MechClient; catalog: MechCatalog; record: PartRecord | null; onClose: () => void }) {
  const locale = useLocale();
  const [zoom, setZoom] = useState(1);
  const [backdrop, setBackdrop] = useState<Backdrop>("checker");
  if (!record) return null;
  const template = templateOf(catalog, record.template);
  const name = pick(template?.label, locale, record.template);
  const civilization = catalog.civilizations.find((item) => item.id === record.civilization);
  return (
    <Sheet open onClose={onClose} title={name} size="lg">
      <Stack data-mw-viewer={record.part_id}>
        <div className="mw-view-scroll mw-bg" data-bg={backdrop} data-mw-view-scroll>
          <div style={{ width: `${zoom * 100}%` }}><PartFigure client={client} record={record} label={name} /></div>
        </div>
        <Row wrap justify="between">
          <BackdropChips value={backdrop} onChange={setBackdrop} />
          <ZoomChips value={zoom} onChange={setZoom} />
        </Row>
        <dl className="mw-facts">
          <dt>{t("mechws.civilization")}</dt><dd>{pick(civilization?.label, locale, record.civilization)}</dd>
          <dt>{t("mechws.family")}</dt><dd>{pick(catalog.families.find((item) => item.id === record.family)?.label, locale, record.family)}</dd>
          <dt>{t("mechws.viewer.pieces")}</dt><dd>{record.segments.map((segment) => `${segment.id} ${segment.hardpoints.width}×${segment.hardpoints.height}`).join(" · ")}</dd>
          <dt>{t("mechws.viewer.sockets")}</dt><dd>{record.segments.reduce((sum, segment) => sum + segment.hardpoints.points.filter((point) => point.kind === "socket").length, 0)}</dd>
          <dt>{t("mechws.recipe")}</dt><dd>{record.recipe ?? recipeFor(catalog, record.slot, record.family)}{record.seed !== undefined ? ` · seed ${record.seed}` : ""}</dd>
        </dl>
      </Stack>
    </Sheet>
  );
}

/** 候補 1 つ（作成中は進み具合、失敗は直し方）。押すと選ぶ。 */
function Candidate({ client, catalog, record, selected, onPick, onView, onRetry }: {
  client: MechClient; catalog: MechCatalog; record: PartRecord; selected: boolean; onPick: () => void; onView: () => void; onRetry?: () => void;
}) {
  const locale = useLocale();
  const name = pick(templateOf(catalog, record.template)?.label, locale, record.template);
  const civilization = pick(catalog.civilizations.find((item) => item.id === record.civilization)?.label, locale, record.civilization);
  if (record.state !== "ready") {
    // 節ごとの仕事のうち、失敗したもの → 動いているもの → 先頭、の順に代表を選ぶ（進みの表示）。
    const views = jobIdsOf(record).map((id) => client.job(id)).filter((view): view is NonNullable<typeof view> => Boolean(view));
    const job = views.find((view) => view.view.state === "failed" || view.view.state === "canceled") ?? views.find((view) => view.view.state === "running") ?? views.find((view) => view.view.state !== "succeeded") ?? views[0] ?? null;
    const failed = record.state === "failed";
    const status = job?.view.state ?? "queued";
    return (
      <div className="mw-candidate" data-mw-candidate={record.part_id} data-state={failed ? "failed" : "generating"}>
        <div className="sf-wait mw-thumb" data-failed={failed || undefined}>
          {failed ? (<>
            <p role="alert">{job?.view.state === "canceled" ? t("mechws.part.canceled") : job?.view.error ? describeError(job.view.error) : t("mechws.part.failed")}</p>
            {onRetry && <Button size="sm" icon="refresh" data-mw-retry onClick={onRetry}>{t("mechws.slot.regenerate")}</Button>}
          </>) : (<>
            <Progress value={status === "running" ? job?.view.progress ?? null : 0} tone={status === "running" ? undefined : "wait"} />
            <p>{status === "running" ? job?.view.message || t("fk.job.running") : t(status === "waiting" ? "fk.job.waiting" : "mechws.part.queued")}</p>
          </>)}
        </div>
        <span className="mw-candidate-name">{name}</span>
      </div>
    );
  }
  return (
    <div className="mw-candidate" data-mw-candidate={record.part_id} data-state="ready" data-on={selected || undefined}>
      <button type="button" className="mw-thumb mw-bg" data-bg="checker" role="radio" aria-checked={selected} data-mw-pick={record.part_id} aria-label={t("mechws.part.pick", { name, civilization })} onClick={onPick}>
        <PartFigure client={client} record={record} label="" />
        {selected && <span className="mw-using" aria-hidden="true">{t("mechws.part.using")}</span>}
      </button>
      <span className="mw-candidate-name">{name}<small>{civilization}</small></span>
      <Button size="sm" variant="ghost" data-mw-view={record.part_id} onClick={onView}>{t("mechws.part.view")}</Button>
    </div>
  );
}

/* ── ① 文明と型 ───────────────────────────────────────────────────────── */
const FRAME_GLYPHS: Record<string, ReactNode> = {
  biped: <path d="M9 3h6v6H9z M10 9l-1.5 6 1 6h-3 M14 9l1.500 6-1 6h3" />,
  reverse: <path d="M9 3h6v6H9z M10 9l3 5-4 4 1 3h-3 M14 9l3 5-4 4 1 3h3" />,
  quad: <path d="M4 8h14l2-3 M6 8l-2 6 1.500 6 M9 8l-1 6 1.500 6 M15 8l1 6-1.500 6 M18 8l2 6-1.500 6" />,
  tank: <><path d="M9 3h6v8H9z" /><path d="M5 14h14a3 3 0 010 6H5a3 3 0 010-6z" /><path d="M8 17h.01M12 17h.01M16 17h.01" /></>,
  hover: <><path d="M9 3h6v8H9z" /><path d="M4 14h16l-2 4H6z" /><path d="M7 21h2M11 21h2M15 21h2" /></>,
};
function FrameGlyph({ id }: { id: string }) {
  return <svg className="mw-frame-glyph" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">{FRAME_GLYPHS[id] ?? <path d="M6 6h12v12H6z" />}</svg>;
}

function DesignScreen({ catalog, onGenerate }: { catalog: MechCatalog; onGenerate: () => void }) {
  const locale = useLocale();
  const group = workshop.use((state) => state.group);
  const civilization = workshop.use((state) => state.civilization);
  const frameId = workshop.use((state) => state.frame);
  const slots = workshop.use((state) => state.slots);
  const blueprint = workshop.use((state) => state.blueprint);
  const sending = workshop.use((state) => state.sending);
  const groups = GROUPS.filter((name) => catalog.civilizations.some((item) => item.group === name));
  const shown = group === "all" ? catalog.civilizations : catalog.civilizations.filter((item) => item.group === group);
  const pickGroup = (next: string) => {
    workshop.set({ group: next });
    if (next !== "all" && !catalog.civilizations.some((item) => item.id === civilization && item.group === next)) chooseCivilization(catalog.civilizations.find((item) => item.group === next)?.id ?? civilization);
  };
  const frame = catalog.frames.find((item) => item.id === frameId);
  const civ = catalog.civilizations.find((item) => item.id === civilization);
  const wanted = Object.values(slots).filter((slot) => slot.on).length;
  const made = Object.values(blueprint?.mounts ?? {}).filter((mount) => mount.part).length;
  return (
    <Stack gap={5} data-mw="design">
      <p className="sf-lead">{t("mechws.lead")}</p>
      <Section title={<><Num n={1} />{t("mechws.civilization")}</>} hint={t("mechws.civilization.hint")}>
        {groups.length > 0 && <div className="sf-families" data-mw-groups>
          <Chips label={t("starship.group")} value={group} onChange={pickGroup}
            choices={[{ value: "all", label: t("starship.group.all") }, ...groups.map((name) => ({ value: name as string, label: t(`starship.group.${name}`) }))]} />
        </div>}
        <RadioCards label={t("mechws.civilization")} className="sf-factions mw-civilizations" items={shown} value={civilization} onChange={chooseCivilization}
          render={(item) => (<>
            <Palette faction={item} />
            <b>{pick(item.label, locale, item.id)}</b>
            <span>{pick(item.doctrine, locale)}</span>
          </>)} />
      </Section>
      <Section title={<><Num n={2} />{t("mechws.frame")}</>} hint={t("mechws.frame.hint")}>
        <RadioCards label={t("mechws.frame")} className="mw-frames" items={catalog.frames} value={frameId} onChange={chooseFrame}
          render={(item) => (<>
            <FrameGlyph id={item.id} />
            <b>{pick(item.label, locale, item.id)}</b>
            <span>{pick(item.doctrine, locale)}</span>
          </>)} />
      </Section>
      <div className="sf-bar" data-mw-bar>
        <p className="sf-summary" data-mw-summary>
          <b>{pick(civ?.label, locale, civilization)}</b>
          <span>{pick(frame?.label, locale, frameId)}</span>
          <span>{t("mechws.summary.parts", { n: wanted })}</span>
        </p>
        <Row>
          <Button variant={made === 0 ? undefined : "primary"} data-mw-to-parts onClick={() => workshop.set({ screen: "parts" })}>{t("mechws.toParts")}</Button>
          {made === 0 && <Button variant="primary" icon="sparkle" data-mw-generate disabled={sending || wanted === 0} onClick={onGenerate}>{sending ? t("mechws.sending") : t("mechws.generate", { n: wanted })}</Button>}
        </Row>
      </div>
    </Stack>
  );
}

/* ── ② 部品を選ぶ ─────────────────────────────────────────────────────── */
function SlotRow({ client, catalog, mount, open, onToggle, onGenerate, onView, onStock }: {
  client: MechClient; catalog: MechCatalog; mount: FrameMount; open: boolean; onToggle: () => void; onGenerate: () => void; onView: (id: string) => void; onStock: () => void;
}) {
  const locale = useLocale();
  const slot = workshop.use((state) => state.slots[mount.id]);
  const partId = workshop.use((state) => state.blueprint?.mounts[mount.id]?.part ?? null);
  const parts = workshop.use((state) => state.parts);
  const sending = workshop.use((state) => state.sending);
  const [family, setFamily] = useState("all");
  if (!slot) return null;
  const templates = templatesFor(catalog, mount);
  const families = catalog.families.filter((item) => templates.some((part) => part.family === item.id));
  const listed = family === "all" ? templates : templates.filter((part) => part.family === family);
  const chosen = partId ? parts[partId] : undefined;
  const name = mountName(catalog, mount, locale);
  const template = templateOf(catalog, slot.template);
  const status = !slot.on ? "off" : !chosen ? "empty" : chosen.state;
  const candidates = slot.candidates.map((id) => parts[id]).filter((record): record is PartRecord => Boolean(record));
  return (
    <section className="mw-slot" data-mw-slot={mount.id} data-state={status} data-open={open || undefined} aria-label={name}>
      <button type="button" className="mw-slot-head" aria-expanded={open} data-mw-slot-toggle onClick={onToggle}>
        <span className="mw-slot-thumb mw-bg" data-bg="checker" aria-hidden="true">{chosen?.state === "ready" && <PartFigure client={client} record={chosen} label="" />}</span>
        <span className="mw-slot-text">
          <b>{name}{slot.locked && <i className="mw-lock" aria-label={t("mechws.slot.locked")}>{t("mechws.slot.locked")}</i>}</b>
          <span>{status === "off" ? t("mechws.slot.off") : pick(templateOf(catalog, chosen?.template ?? slot.template)?.label, locale, slot.template)}</span>
        </span>
        <Badge tone={status === "ready" ? "ok" : status === "failed" ? "danger" : status === "generating" ? "accent" : undefined}>{t(`mechws.slot.state.${status}`)}</Badge>
        <svg className="mw-chevron" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M6 9l6 6 6-6" /></svg>
      </button>
      {open && (
        <div className="mw-slot-body">
          {!mount.required && <Switch checked={slot.on} onChange={(on) => patchSlot(mount.id, { on })} label={t("mechws.slot.on", { name })} />}
          {slot.on && (<>
            <Field label={t("mechws.slot.template")} hint={t("mechws.slot.template.hint")}>
              {families.length > 1 && <div className="sf-families">
                <Chips label={t("mechws.family")} value={family} onChange={setFamily}
                  choices={[{ value: "all", label: t("starship.group.all") }, ...families.map((item) => ({ value: item.id, label: pick(item.label, locale, item.id) }))]} />
              </div>}
              <RadioCards label={t("mechws.slot.template")} className="mw-templates" items={listed} value={slot.template} onChange={(id) => patchSlot(mount.id, { template: id })}
                render={(item) => (<>
                  <b>{pick(item.label, locale, item.id)}</b>
                  <span>{pick(catalog.families.find((entry) => entry.id === item.family)?.doctrine, locale)}</span>
                </>)} />
            </Field>
            <Field label={t("mechws.slot.candidates")} hint={candidates.length ? t("mechws.slot.candidates.hint") : t("mechws.slot.candidates.empty")}>
              {candidates.length > 0 && <div className="mw-candidates" role="radiogroup" aria-label={t("mechws.slot.candidates")}>
                {candidates.map((record) => (
                  <Candidate key={record.part_id} client={client} catalog={catalog} record={record} selected={record.part_id === partId}
                    onPick={() => attachPart(mount.id, record.part_id)} onView={() => onView(record.part_id)} onRetry={onGenerate} />
                ))}
              </div>}
            </Field>
            <Row wrap>
              <Button icon={candidates.length ? "refresh" : "sparkle"} variant={candidates.length ? undefined : "primary"} data-mw-slot-generate disabled={sending} onClick={onGenerate}>
                {candidates.length ? t("mechws.slot.regenerate") : t("mechws.slot.generate")}
              </Button>
              <Button aria-pressed={slot.locked} data-mw-slot-lock onClick={() => patchSlot(mount.id, { locked: !slot.locked })}>{slot.locked ? t("mechws.slot.unlock") : t("mechws.slot.lock")}</Button>
              <Button variant="ghost" data-mw-slot-stock onClick={onStock}>{t("mechws.slot.stock")}</Button>
            </Row>
            <ExpertOnly mark>
              <p className="fk-hint" data-mw-recipe>{t("mechws.slot.recipe", { recipe: recipeFor(catalog, mount.slot, template?.family ?? ""), sockets: template?.segments.reduce((sum, segment) => sum + segment.points.filter((point) => point.kind === "socket").length, 0) ?? 0, pieces: template?.segments.length ?? 0 })}</p>
            </ExpertOnly>
          </>)}
        </div>
      )}
    </section>
  );
}

function PartsScreen({ client, catalog, frame, generate, onView, assembly }: {
  client: MechClient; catalog: MechCatalog; frame: Frame; generate: (mounts: string[]) => void; onView: (id: string) => void; assembly: Assembly | null;
}) {
  const locale = useLocale();
  useJobs(client);
  const state = workshop.use((value) => value);
  const { slots, expanded, count, extra, seed, sending, error, blueprint, parts } = state;
  const mounts = ownMounts(frame);
  const wanted = mounts.filter((mount) => slots[mount.id]?.on);
  const partOf = (id: string) => { const part = blueprint?.mounts[id]?.part; return part ? parts[part] : undefined; };
  const todo = wanted.filter((mount) => { const record = partOf(mount.id); return !record || record.state === "failed"; });
  const unlocked = wanted.filter((mount) => !slots[mount.id].locked);
  const ready = wanted.filter((mount) => partOf(mount.id)?.state === "ready");
  const busy = wanted.some((mount) => partOf(mount.id)?.state === "generating");
  const complete = assembly !== null && !assembly.problems.some((problem) => problem.code === "missing" || problem.code === "not_ready") && ready.length === wanted.length;
  const seedBad = parseSeed(seed) === null;
  const civ = catalog.civilizations.find((item) => item.id === state.civilization);
  return (
    <Stack gap={5} data-mw="parts">
      <div className="sf-fleet-head">
        <div>
          <h2 className="sf-title">{t("mechws.parts.title", { civilization: pick(civ?.label, locale, state.civilization), frame: pick(frame.label, locale, frame.id) })}</h2>
          <p className="fk-hint">{t("mechws.parts.hint")}</p>
        </div>
        {civ && <Palette faction={civ} />}
      </div>
      <div className="mw-parts-grid">
        <div className="mw-slots" data-mw-slots>
          {mounts.map((mount) => (
            <SlotRow key={mount.id} client={client} catalog={catalog} mount={mount} open={expanded === mount.id} onToggle={() => workshop.set({ expanded: expanded === mount.id ? null : mount.id })}
              onGenerate={() => generate([mount.id])} onView={onView} onStock={() => workshop.set({ screen: "inventory", before: "parts", stockSlot: mount.slot, inventory: null })} />
          ))}
        </div>
        <Stack gap={5}>
          <Section title={t("mechws.preview")} hint={complete ? undefined : t("mechws.preview.hint")}>
            <div className="mw-preview mw-bg" data-bg="checker" data-mw-preview>
              {assembly && <AssembledFigure client={client} assembly={assembly} label={t("mechws.preview")} />}
            </div>
          </Section>
          <Section title={t("mechws.options")}>
            <Field label={t("mechws.count")} hint={t("mechws.count.hint")}>
              <Chips label={t("mechws.count")} value={count} onChange={(value) => workshop.set({ count: value })}
                choices={Array.from({ length: MAX_COUNT }, (_, index) => ({ value: index + 1, label: t("mechws.count.n", { n: index + 1 }) }))} />
            </Field>
            <Field label={t("mechws.extra")} hint={t("mechws.extra.hint")} htmlFor="mw-extra">
              <TextArea id="mw-extra" rows={2} value={extra} maxLength={MAX_EXTRA} placeholder={t("mechws.extra.placeholder")} onChange={(event) => workshop.set({ extra: event.target.value })} />
            </Field>
            <ExpertOnly mark>
              <Stack data-mw-expert>
                <Field label={t("starship.seed")} hint={t("starship.seed.hint")} htmlFor="mw-seed">
                  <TextInput id="mw-seed" inputMode="numeric" value={seed} placeholder={t("fk.auto")} aria-invalid={seedBad || undefined} onChange={(event) => workshop.set({ seed: event.target.value })} />
                </Field>
                {seedBad && <p className="g2d-problem" role="alert">{t("starship.problem.seed")}</p>}
                <BriefPreview client={client} catalog={catalog} frame={frame} />
              </Stack>
            </ExpertOnly>
            <ExpertHint items={[t("starship.seed"), t("starship.brief"), t("mechws.recipe")]} />
          </Section>
        </Stack>
      </div>
      {error ? <ErrorNotice error={error} /> : null}
      <div className="sf-bar" data-mw-bar>
        <p className="sf-summary" data-mw-summary role="status">
          <b>{t("mechws.parts.progress", { done: ready.length, total: wanted.length })}</b>
          {busy && <span>{t("mechws.parts.busy")}</span>}
        </p>
        <Row>
          {todo.length > 0
            ? <Button variant={complete ? undefined : "primary"} icon="sparkle" data-mw-generate disabled={sending || seedBad} onClick={() => generate(todo.map((mount) => mount.id))}>{sending ? t("mechws.sending") : t("mechws.generate", { n: todo.length })}</Button>
            : <Button icon="refresh" data-mw-regenerate disabled={sending || seedBad || busy || unlocked.length === 0} onClick={() => generate(unlocked.map((mount) => mount.id))}>{t("mechws.regenerate", { n: unlocked.length })}</Button>}
          <Button variant={complete ? "primary" : undefined} data-mw-to-assembly disabled={!complete} onClick={() => workshop.set({ screen: "assembly" })}>{t("mechws.toAssembly")}</Button>
        </Row>
      </div>
    </Stack>
  );
}

/** 組んだ姿（部品が揃っていない所は空く）。 */
export function AssembledFigure({ client, assembly, label, children }: { client: MechClient; assembly: Assembly; label: string; children?: ReactNode }) {
  const urls = useImages(client, assembly.placed.map((item) => item.assetId));
  return <Figure label={label} urls={urls} box={[0, 0, assembly.width, assembly.height]} items={assembly.placed}>{children}</Figure>;
}

/** 指示文（英語）の見本。エキスパートで見える。開いている枠の部品の型について出す。 */
function BriefPreview({ client, catalog, frame }: { client: MechClient; catalog: MechCatalog; frame: Frame }) {
  const locale = useLocale();
  const civilization = workshop.use((state) => state.civilization);
  const expanded = workshop.use((state) => state.expanded);
  const slots = workshop.use((state) => state.slots);
  const extra = workshop.use((state) => state.extra);
  const mount = ownMounts(frame).find((item) => item.id === expanded) ?? ownMounts(frame)[0];
  const template = mount ? slots[mount.id]?.template : "";
  const [brief, setBrief] = useState<{ key: string; prompt: string } | null>(null);
  const [error, setError] = useState<unknown>(null);
  const key = JSON.stringify([civilization, template, extra]);
  useEffect(() => {
    if (!civilization || !template) return;
    let alive = true;
    const timer = setTimeout(() => {
      client.brief({ civilization, template, ...(extra.trim() ? { extra: extra.trim() } : {}) }).then(
        (result) => { if (alive) { setBrief({ key, prompt: result.prompt }); setError(null); } }, (failure) => { if (alive) setError(failure); });
    }, 350);
    return () => { alive = false; clearTimeout(timer); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [client, key]);
  if (!template) return null;
  return (
    <Field label={t("starship.brief")} hint={t("mechws.brief.hint", { part: pick(templateOf(catalog, template)?.label, locale, template) })}>
      {error ? <ErrorNotice error={error} /> : <pre className="sf-brief" data-mw-brief data-stale={brief?.key !== key || undefined} lang="en" tabIndex={0}>{brief ? brief.prompt : t("fk.loading")}</pre>}
    </Field>
  );
}

/* ── 部品の在庫 ───────────────────────────────────────────────────────── */
function InventoryScreen({ client, catalog, frame, onView }: { client: MechClient; catalog: MechCatalog; frame: Frame | undefined; onView: (id: string) => void }) {
  const locale = useLocale();
  const inventory = workshop.use((state) => state.inventory);
  const error = workshop.use((state) => state.inventoryError);
  const civilization = workshop.use((state) => state.stockCivilization);
  const slot = workshop.use((state) => state.stockSlot);
  const parts = workshop.use((state) => state.parts);
  const blueprint = workshop.use((state) => state.blueprint);
  const mine = workshop.use((state) => state.civilization);
  const load = () => {
    workshop.set({ inventoryError: null });
    client.inventory({ ...(civilization ? { civilization } : {}), ...(slot !== "all" ? { slot } : {}) }).then((result) => {
      workshop.set((state) => {
        const merged = { ...state.parts };
        for (const record of result.parts) {
          // 手元で直している部品・作成中の部品は、サーバーの写しで上書きしない。
          const known = state.parts[record.part_id];
          if (known && (state.dirty.includes(record.part_id) || known.state === "generating")) continue;
          merged[record.part_id] = { ...record, state: record.state ?? "ready" };
        }
        return { inventory: result.parts.map((record) => record.part_id), parts: merged };
      });
    }, (failure) => workshop.set({ inventoryError: failure, inventory: [] }));
  };
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(load, [client, civilization, slot]);
  const list = (inventory ?? []).map((id) => parts[id]).filter((record): record is PartRecord => Boolean(record) && record.state === "ready");
  const mountFor = (record: PartRecord): FrameMount | undefined => frame && ownMounts(frame).find((mount) => templatesFor(catalog, mount).some((part) => part.id === record.template));
  return (
    <Stack gap={5} data-mw="inventory">
      <div>
        <h2 className="sf-title">{t("mechws.stock.title")}</h2>
        <p className="fk-hint">{t("mechws.stock.hint")}</p>
      </div>
      <div className="mw-stock-filters">
        <div className="sf-field-row">
          <label htmlFor="mw-stock-civilization">{t("mechws.civilization")}</label>
          <Select id="mw-stock-civilization" value={civilization} onChange={(value) => workshop.set({ stockCivilization: value, inventory: null })}
            options={[{ value: "", label: t("mechws.stock.allCivilizations") }, ...catalog.civilizations.map((item) => ({ value: item.id, label: pick(item.label, locale, item.id) }))]} />
        </div>
        <div className="sf-families" data-mw-stock-slots>
          <Chips label={t("mechws.stock.slot")} value={slot} onChange={(value) => workshop.set({ stockSlot: value, inventory: null })}
            choices={[{ value: "all", label: t("starship.group.all") }, ...catalog.slots.map((item) => ({ value: item.id, label: pick(item.label, locale, item.id) }))]} />
        </div>
      </div>
      {error ? <ErrorNotice error={error} actions={<Button size="sm" onClick={load}>{t("fk.retry")}</Button>} /> : null}
      {inventory === null ? <p className="fk-hint">{t("fk.loading")}</p> : list.length === 0 ? <p className="fk-hint" data-mw-stock-empty>{t("mechws.stock.empty")}</p> : (
        <div className="mw-stock" data-mw-stock>
          {list.map((record) => {
            const mount = mountFor(record);
            const name = pick(templateOf(catalog, record.template)?.label, locale, record.template);
            const used = mount ? blueprint?.mounts[mount.id]?.part === record.part_id : false;
            return (
              <div key={record.part_id} className="mw-stock-item" data-mw-stock-item={record.part_id} data-slot={record.slot} data-civilization={record.civilization}>
                <button type="button" className="mw-thumb mw-bg" data-bg="checker" aria-label={t("mechws.part.viewOf", { name })} onClick={() => onView(record.part_id)}>
                  <PartFigure client={client} record={record} label="" />
                </button>
                <span className="mw-candidate-name">{name}<small>{pick(catalog.civilizations.find((item) => item.id === record.civilization)?.label, locale, record.civilization)}{record.civilization !== mine ? ` · ${t("mechws.stock.other")}` : ""}</small></span>
                <Button size="sm" data-mw-stock-use disabled={!mount || used}
                  onClick={() => { if (!mount) return; attachPart(mount.id, record.part_id); toast(t("mechws.stock.used", { name, mount: mountName(catalog, mount, locale) })); }}>
                  {used ? t("mechws.part.using") : mount ? t("mechws.stock.use") : t("mechws.stock.unfit")}
                </Button>
              </div>
            );
          })}
        </div>
      )}
    </Stack>
  );
}

/* ── ⑤ 書き出し ───────────────────────────────────────────────────────── */
function ExportScreen({ client, frame, assembly }: { client: MechClient; frame: Frame; assembly: Assembly }) {
  const blueprint = workshop.use((state) => state.blueprint)!;
  const chosen = workshop.use((state) => state.actions);
  const sizes = workshop.use((state) => state.sizes);
  const exporting = workshop.use((state) => state.exporting);
  const exportError = workshop.use((state) => state.exportError);
  const exported = workshop.use((state) => state.exported);
  const rig = useMemo(() => toRig(assembly, frame, blueprint), [assembly, frame, blueprint]);
  async function run() {
    if (exporting) return;
    workshop.set({ exporting: true, exportError: null, exported: false });
    try {
      await saveAll(client);
      const sent = workshop.get().blueprint!;
      await client.export({ blueprint: sent, actions: MOTIONS.filter((action) => chosen.includes(action)), ...(sizes.length ? { sizes: sizes.map(Number).sort((a, b) => a - b) } : {}), formats: ["blueprint", "parts", ...(rig.compatible ? ["rig"] : []), "sheet"] });
      workshop.set({ exporting: false, exported: true });
    } catch (failure) {
      workshop.set({ exporting: false, exportError: failure });
    }
  }
  return (
    <Stack gap={5} data-mw="export">
      <div className="mw-export-grid">
        <div className="mw-preview mw-bg" data-bg="checker"><AssembledFigure client={client} assembly={assembly} label={t("mechws.preview")} /></div>
        <Stack gap={5}>
          <Section title={<><Num n={5} />{t("mechws.export")}</>} hint={t("mechws.export.hint")}>
            <ul className="mw-contents" data-mw-contents>
              <li>{t("mechws.export.blueprint")}</li>
              <li>{t("mechws.export.parts", { n: new Set(assembly.placed.map((item) => item.part)).size })}</li>
              <li data-mw-rig={rig.compatible ? "yes" : "no"}>{rig.compatible ? t("mechws.export.rig") : t("mechws.export.noRig")}</li>
              <li>{t("mechws.export.sheet", { n: chosen.length })}</li>
            </ul>
            <Field label={t("mechws.export.actions")}>
              <ToggleChips label={t("mechws.export.actions")} values={chosen} min={1} onChange={(values) => workshop.set({ actions: values, exported: false })}
                choices={MOTIONS.map((action) => ({ value: action as string, label: t(`mech.rig.${action}`) }))} />
            </Field>
            <ExpertOnly mark>
              <Stack data-mw-export-expert>
                <Field label={t("starship.export.sizes")} hint={t("mechws.export.sizes.hint")}>
                  <ToggleChips label={t("starship.export.sizes")} values={sizes} onChange={(values) => workshop.set({ sizes: values, exported: false })} choices={EXPORT_SIZES.map((value) => ({ value, label: `${value} px` }))} />
                </Field>
                <Field label={t("mechws.export.rigJson")} hint={t("mechws.export.rigJson.hint")}>
                  <pre className="sf-brief" data-mw-rig-json tabIndex={0}>{JSON.stringify(rig.rig)}</pre>
                </Field>
              </Stack>
            </ExpertOnly>
            <ExpertHint items={[t("starship.export.sizes"), t("mechws.export.rigJson")]} />
            {exportError ? <ErrorNotice error={exportError} actions={<Button size="sm" onClick={() => void run()}>{t("fk.retry")}</Button>} /> : null}
            {exported && (
              <Notice tone="ok" actions={<Button size="sm" data-mw-library onClick={() => legacy.activate("library")}>{t("starship.export.library")}</Button>}>
                <span data-mw-exported>{t("mechws.export.done")}</span>
              </Notice>
            )}
            <Row wrap>
              <Button variant="primary" icon="export" data-mw-export disabled={exporting} onClick={() => void run()}>{exporting ? t("starship.export.running") : t("mechws.export.run")}</Button>
              <Button data-mw-back-motion onClick={() => workshop.set({ screen: "motion" })}>{t("mechws.export.back")}</Button>
            </Row>
          </Section>
        </Stack>
      </div>
    </Stack>
  );
}

/* ── 画面 ─────────────────────────────────────────────────────────────── */
const ORDER: Screen[] = ["design", "parts", "assembly", "motion", "export"];
export function MechWorkshop({ onClose }: { onClose: () => void }) {
  const client = useMemo(() => mechClient(), []);
  usePartJobs(client);
  const catalog = workshop.use((state) => state.catalog);
  const catalogError = workshop.use((state) => state.catalogError) as { code?: string } | null;
  const screen = workshop.use((state) => state.screen);
  const frameId = workshop.use((state) => state.frame);
  const [viewing, setViewing] = useState<string | null>(null);
  const parts = workshop.use((state) => state.parts);
  useEffect(() => { if (!workshop.get().catalog) loadCatalog(client); }, [client]);
  const frame = catalog?.frames.find((item) => item.id === frameId);
  const assembly = useAssembly(frame);

  /** 枠ごとに候補を作る。先頭の候補をその枠に付ける（前の候補は残り、入れ替えられる）。 */
  async function generate(mountIds: string[]) {
    const state = workshop.get();
    if (!state.catalog || !frameOf(state) || state.sending || !mountIds.length) return;
    const seed = parseSeed(state.seed);
    if (seed === null) return;
    const items = mountIds.map((id) => ({ mount: id, template: state.slots[id].template, count: state.count }));
    workshop.set({ sending: true, error: null, screen: state.screen === "design" ? "parts" : state.screen });
    try {
      const result = await client.parts({ civilization: state.civilization, items: items.map(({ template, count }) => ({ template, count })), ...(typeof seed === "number" ? { seed } : {}), ...(state.extra.trim() ? { extra: state.extra.trim() } : {}) });
      const jobs = [...result.jobs];
      client.watch(jobs.flatMap((job) => job.job_ids?.length ? job.job_ids : [job.job_id]));
      workshop.set((now) => {
        const records = { ...now.parts }, slots = { ...now.slots }, mounts = { ...now.blueprint!.mounts };
        for (const item of items) {
          const template = now.catalog!.parts.find((part) => part.id === item.template);
          const mine = jobs.filter((job) => job.template === item.template).splice(0, item.count);
          for (const job of mine) {
            jobs.splice(jobs.indexOf(job), 1);
            records[job.part_id] = { part_id: job.part_id, template: item.template, civilization: state.civilization, slot: template?.slot ?? "", variant: template?.variant, family: template?.family ?? "", seed: job.seed, state: "generating", job_id: job.job_id, ...(job.job_ids?.length ? { job_ids: job.job_ids } : {}), segments: [] };
          }
          if (!mine.length || !slots[item.mount]) continue;
          // 失敗した候補は並びから外す（作り直したものに置き換わる）。
          const kept = slots[item.mount].candidates.filter((id) => records[id]?.state !== "failed");
          slots[item.mount] = { ...slots[item.mount], candidates: [...kept, ...mine.map((job) => job.part_id)] };
          mounts[item.mount] = { ...mounts[item.mount], part: mine[0].part_id };
        }
        return { sending: false, parts: records, slots, blueprint: { ...now.blueprint!, mounts }, saved: false, exported: false };
      });
    } catch (failure) {
      workshop.set({ sending: false, error: failure });
    }
  }

  const head = (
    <Row justify="between" wrap className="sf-head">
      <Row>
        <Button size="sm" icon="back" variant="ghost" data-mw-close onClick={onClose}>{t("starship.close")}</Button>
        <h1 className="sf-name">{t("mechws.name")}</h1>
      </Row>
      {catalog && <Button size="sm" aria-pressed={screen === "inventory"} data-mw-stock-open
        onClick={() => workshop.set((state) => (state.screen === "inventory" ? { screen: state.before } : { screen: "inventory", before: state.screen, inventory: null }))}>
        {screen === "inventory" ? t("mechws.stock.close") : t("mechws.stock.open")}
      </Button>}
    </Row>
  );
  if (catalogError) {
    const missing = catalogError.code === "mech_unavailable";
    return (
      <div className="fk-stack sf mw" data-mw-root="error">
        {head}
        {missing
          ? <Notice tone="warn" actions={<Button size="sm" onClick={() => loadCatalog(client)}>{t("fk.retry")}</Button>}><span data-mw-unavailable>{t("mechws.unavailable")}</span></Notice>
          : <ErrorNotice error={catalogError} actions={<Button size="sm" onClick={() => loadCatalog(client)}>{t("fk.retry")}</Button>} />}
      </div>
    );
  }
  if (!catalog || !frame) return <div className="fk-stack sf mw" data-mw-root="loading">{head}<p className="fk-hint">{t("fk.loading")}</p></div>;

  const complete = assembly !== null && assembly.placed.length > 0 && !assembly.problems.some((problem) => problem.code === "missing" || problem.code === "not_ready" || problem.code === "no_socket" || problem.code === "no_plug");
  // 部品が揃う前は、組み立てより先の段へは進めない（開いていたら部品の画面へ戻す）。
  const shown: Screen = !complete && (screen === "assembly" || screen === "motion" || screen === "export") ? "parts" : screen;
  const current = shown === "inventory" ? 0 : ORDER.indexOf(shown) + 1;
  const go = (step: number) => workshop.set({ screen: ORDER[step - 1] });
  return (
    <div className="fk-stack sf mw" data-gap="5" data-mw-root={shown}>
      {head}
      {shown !== "inventory" && <Steps current={current} reach={complete ? 5 : 2} onGo={go} total={5} prefix="mechws" />}
      {shown === "inventory" ? <InventoryScreen client={client} catalog={catalog} frame={frame} onView={setViewing} />
        : shown === "design" ? <DesignScreen catalog={catalog} onGenerate={() => void generate(ownMounts(frame).filter((mount) => workshop.get().slots[mount.id]?.on).map((mount) => mount.id))} />
          : shown === "parts" ? <PartsScreen client={client} catalog={catalog} frame={frame} generate={(mounts) => void generate(mounts)} onView={setViewing} assembly={assembly} />
            : shown === "assembly" && assembly ? <AssemblyScreen client={client} catalog={catalog} frame={frame} assembly={assembly} />
              : shown === "motion" && assembly ? <MotionScreen client={client} frame={frame} assembly={assembly} />
                : assembly ? <ExportScreen client={client} frame={frame} assembly={assembly} /> : null}
      <PartViewer client={client} catalog={catalog} record={viewing ? parts[viewing] ?? null : null} onClose={() => setViewing(null)} />
    </div>
  );
}
