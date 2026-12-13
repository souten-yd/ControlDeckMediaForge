/* ゲーム素材（2D）: ドット絵のスプライトとアニメーションを作る画面（作る → ゲーム素材（2D））。
 *
 * 流れは 5 つ: ① 何を作るか → ② 大きさ・パレット・向き・動作 → ③ 候補を選ぶ → ④ 動きを確かめる → ⑤ 書き出す。
 * 上の帯がいまの場所を示し、各段はその場で 1 文の説明を持つ（使い方が分からない状態にしない）。
 * 普段は使うものだけを出し、細かい設定はエキスパートで開く。待ち・進み具合・失敗はキットの JobCard が出す。
 * 相手（本物の API か見本か）は game2d-client.ts が決め、この画面は知らない。 */
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import {
  Badge, Button, Card, Chips, createStore, EmptyState, ErrorNotice, ExpertHint, ExpertOnly, Field, getLocale, Icon, IconButton, isActiveJob, JobCard, Notice,
  Row, Section, Select, setExpert, Stack, Switch, t, Tabs, TextArea, TextInput, ToggleChips, useExpert, useLocale,
  type JobView,
} from "@forge/kit";
import { ReviewFrames } from "./game2d-review";
import { ConceptArt } from "./game2d-concept";
import { MechWorkshop } from "./mech-workshop";
import { workshop } from "./mech-store";
import { StarshipFoundry } from "./starship-foundry";
import { foundry } from "./starship-store";
import { game2dClient, game2dUsable } from "./game2d-client";
import {
  actionsFor, directionKeys, fpsToMs, frameAt, integerScale, moveFrame, parsePalette, playable, presetActions, requestProblem, uniformFps,
  type RequestProblem,
} from "./game2d-logic.ts";
import { PixelCanvas, Sprite, useBoxWidth, usePixelImage } from "./game2d-pixels";
import type {
  Animation, ExportFormat, Game2dClient, Game2dOptions, PaletteInfo, SpriteProject, SpriteRequest, SpriteSummary, SubjectKind, ToolStatus,
} from "./game2d-types.ts";
import { SUBJECTS } from "./game2d-types.ts";
import * as legacy from "./legacy/workspace.js";
import { ui } from "./platform";

/* ── 状態 ─────────────────────────────────────────────────────────────────
   画面を離れても（ライブラリ・状況へ移っても）入力と開いている素材を保つため、React の外に置く。 */
interface Form {
  subject: SubjectKind; description: string; size: number;
  /** "auto"（絵から色を選ぶ）・同梱のパレットの id・"custom"（自分のパレット）。 */
  palette: string; autoColors: number; customText: string; effect: string;
  directions: number; actions: string[];
  candidates: number; outline: string; dither: string; frames: number; seed: string;
}
interface Studio {
  options: Game2dOptions | null; optionsError: unknown;
  form: Form | null;
  list: SpriteSummary[] | null; listFailed: boolean;
  screen: "form" | "project";
  project: SpriteProject | null;
  /** 動きまで出来ている素材で、候補を選び直しているあいだ。 */
  picking: boolean;
  picked: string | null;
  busy: boolean; error: unknown; problem: RequestProblem;
  /** 中止した直後の知らせ。 */
  canceled: boolean;
}
const studio = createStore<Studio>({
  options: null, optionsError: null, form: null, list: null, listFailed: false, screen: "form", project: null,
  picking: false, picked: null, busy: false, error: null, problem: null, canceled: false,
});

const defaultForm = (options: Game2dOptions, subject: SubjectKind = "ship"): Form => ({
  subject, description: "", size: options.default_size, palette: options.default_palette, autoColors: options.default_auto_colors, customText: "", effect: "",
  directions: options.directions[0] ?? 1, actions: presetActions(options, subject),
  candidates: options.default_candidates, outline: options.outlines[0] ?? "", dither: options.dithers[0] ?? "", frames: 0, seed: "",
});
function formFromRequest(options: Game2dOptions, request: SpriteRequest): Form {
  const base = defaultForm(options, request.subject);
  const palette = request.palette;
  return {
    ...base, description: request.description, size: request.size, effect: request.effect_preset ?? "",
    palette: "colors" in palette ? "custom" : "auto" in palette ? "auto" : palette.preset,
    autoColors: "auto" in palette ? palette.auto : base.autoColors,
    customText: "colors" in palette ? palette.colors.join(" ") : "",
    directions: request.directions, actions: request.actions,
    candidates: request.candidates ?? base.candidates, outline: request.outline ?? base.outline, dither: request.dither ?? base.dither,
    frames: request.frames_per_action ?? 0, seed: request.seed == null ? "" : String(request.seed),
  };
}
function toRequest(options: Game2dOptions, form: Form): SpriteRequest {
  const seed = form.seed.trim() === "" ? null : Number(form.seed);
  return {
    subject: form.subject, description: form.description.trim(), size: form.size,
    palette: form.palette === "custom" ? { colors: parsePalette(form.customText, options.custom_palette_max).colors }
      : form.palette === "auto" ? { auto: form.autoColors } : { preset: form.palette },
    effect_preset: form.subject === "effect" && form.effect ? form.effect : null,
    directions: form.directions, actions: form.actions,
    candidates: form.candidates, outline: form.outline, dither: form.dither,
    seed: seed !== null && Number.isFinite(seed) ? Math.trunc(seed) : null, frames_per_action: form.frames || null,
  };
}
/** エキスパートの設定のうち、既定から変えてあるものの名前（隠していても送信には効くので、必ず見せる）。 */
function changedExpert(options: Game2dOptions, form: Form): string[] {
  const base = defaultForm(options, form.subject);
  const names: string[] = [];
  if (form.candidates !== base.candidates) names.push(t("game2d.candidates.count"));
  if (form.outline !== base.outline) names.push(t("game2d.outline"));
  if (form.dither !== base.dither) names.push(t("game2d.dither"));
  if (form.frames !== 0) names.push(t("game2d.frames"));
  if (form.seed.trim() !== "") names.push(t("game2d.seed"));
  return names;
}
const setForm = (patch: Partial<Form>): void => studio.set((state) => ({ form: state.form ? { ...state.form, ...patch } : state.form, problem: null }));

async function loadList(client: Game2dClient): Promise<void> {
  try { studio.set({ list: await client.list(), listFailed: false }); }
  catch { studio.set({ listFailed: true }); }
}
function showProject(project: SpriteProject): void {
  const options = studio.get().options;
  studio.set({
    project, screen: "project", picking: false, picked: project.chosen_candidate_id, error: null, canceled: false,
    ...(options ? { form: formFromRequest(options, project.request) } : {}),
  });
}
async function openSprite(client: Game2dClient, id: string): Promise<void> {
  studio.set({ busy: true, error: null });
  try { showProject(await client.get(id)); }
  catch (error) { studio.set({ error }); }
  finally { studio.set({ busy: false }); }
}
/** 仕事を始める操作をまとめて包む（二重に送らない・失敗を 1 文で出す）。 */
async function act(run: () => Promise<SpriteProject>, patch: Partial<Studio> = {}): Promise<void> {
  if (studio.get().busy) return;
  studio.set({ busy: true, error: null, canceled: false });
  try { const project = await run(); studio.set({ project, screen: "project", ...patch }); }
  catch (error) { studio.set({ error }); }
  finally { studio.set({ busy: false }); }
}

/** 見ている素材の仕事の id（下の帯が同じ仕事を二重に出さないよう、殻が読む）。 */
export const game2dWatchingJob = (): string | null => (studio.get().screen === "project" ? studio.get().project?.job_id ?? null : null);

const paletteName = (palette: PaletteInfo): string => (getLocale() === "en" && palette.name_en ? palette.name_en : palette.name);
const actionName = (id: string): string => { const key = `game2d.action.${id}`; const text = t(key); return text === key ? id : text; };

/* ── 上の帯: いまどこにいるか ─────────────────────────────────────────── */
function Steps({ current, reach, onGo }: { current: number; reach: number; onGo: (step: number) => void }) {
  // 携帯では帯を横へ送る。いまの段が画面の外に隠れないよう、段が変わるたびに見える位置へ寄せる（縦には動かさない）。
  const ref = useRef<HTMLOListElement>(null);
  useEffect(() => {
    const strip = ref.current;
    const node = strip?.querySelector<HTMLElement>(`[data-step="${current}"]`);
    if (strip && node) strip.scrollLeft = Math.max(0, node.offsetLeft - strip.offsetLeft - (strip.clientWidth - node.offsetWidth) / 2);
  }, [current]);
  return (
    <ol ref={ref} className="g2d-steps" aria-label={t("game2d.steps")}>
      {[1, 2, 3, 4, 5].map((step) => (
        <li key={step}>
          <button type="button" data-step={step} data-state={step === current ? "current" : step < current ? "done" : "todo"}
            aria-current={step === current ? "step" : undefined} disabled={step > reach} onClick={() => onGo(step)}>
            <b>{step}</b><span>{t(`game2d.step.${step}`)}</span>
          </button>
        </li>
      ))}
    </ol>
  );
}

function Swatches({ colors, onRemove }: { colors: string[]; onRemove?: (color: string) => void }) {
  return (
    <span className="g2d-swatches" role={onRemove ? "list" : "img"} aria-label={t("game2d.palette.colors", { n: colors.length })}>
      {colors.map((color) => onRemove
        ? <button type="button" role="listitem" key={color} style={{ background: color }} title={t("game2d.palette.remove", { color })} aria-label={t("game2d.palette.remove", { color })} onClick={() => onRemove(color)} />
        : <i key={color} style={{ background: color }} />)}
    </span>
  );
}

/* ── 道具を入れる（Node・SpriteKiln。CPU だけ・MediaForge の中だけ） ───────────
   普段は、エフェクトを作るのに Node が無いときだけ出す。エキスパートでは未導入の道具をすべて出す。 */
function ToolsNotice({ client, options, subject }: { client: Game2dClient; options: Game2dOptions; subject: SubjectKind }) {
  const expert = useExpert();
  const tools = options.tools ?? [];
  const missing = tools.filter((tool) => tool.state !== "ready" && (expert || (subject === "effect" && tool.id === "node")));
  const busy = tools.some((tool) => tool.state === "installing");
  const apply = (next: ToolStatus[]) => studio.set((state) => state.options ? { options: { ...state.options, tools: next } } : {});
  useEffect(() => {
    if (!busy) return undefined;
    const timer = setInterval(() => {
      void client.tools().then((next) => {
        const finished = (studio.get().options?.tools ?? []).some((old) => old.state === "installing" && next.find((n) => n.id === old.id)?.state === "ready");
        if (finished) void client.options().then((loaded) => studio.set({ options: loaded })); else apply(next);
      }).catch(() => {});
    }, 3000);
    return () => clearInterval(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [busy, client]);
  if (missing.length === 0) return null;
  return (
    <Notice tone="info" data-g2d-tools>
      <Stack gap={2}>
        <strong>{t("game2d.tools.title")}</strong>
        {missing.map((tool) => (
          <Row key={tool.id} data-g2d-tool={tool.id}>
            <span>{t(`game2d.tools.${tool.id}`, { mb: Math.round(tool.bytes / 1e6) })}</span>
            <Button size="sm" type="button" disabled={tool.state === "installing"} onClick={() => void client.installTool(tool.id).then(apply).catch(() => {})}>
              {tool.state === "installing" ? t("game2d.tools.installing") : tool.state === "failed" ? t("game2d.tools.retry") : t("game2d.tools.install")}
            </Button>
            {tool.state === "failed" && <span className="g2d-problem">{t("game2d.tools.failed", { message: tool.message ?? "" })}</span>}
          </Row>
        ))}
        <p className="fk-hint">{t("game2d.tools.hint")}</p>
      </Stack>
    </Notice>
  );
}

/* ── ①② 何を作るか・大きさと動き ─────────────────────────────────────── */
function FormScreen({ client, options, form }: { client: Game2dClient; options: Game2dOptions; form: Form }) {
  const expert = useExpert();
  const problem = studio.use((state) => state.problem);
  const busy = studio.use((state) => state.busy);
  const error = studio.use((state) => state.error);
  const canceled = studio.use((state) => state.canceled);
  const usable = game2dUsable();
  const actions = actionsFor(options, form.subject);
  const custom = form.palette === "custom";
  const auto = form.palette === "auto";
  const effects = form.subject === "effect" ? options.effect_presets : [];
  const proceduralNames = actions.filter((action) => action.procedural).map((action) => actionName(action.id));
  const parsed = parsePalette(form.customText, options.custom_palette_max);
  const preset = options.palettes.find((item) => item.id === form.palette);
  const changed = changedExpert(options, form);
  const submit = () => {
    const request = toRequest(options, form);
    const found = requestProblem(request);
    if (found) { studio.set({ problem: found }); document.querySelector(`[data-g2d-field="${found}"]`)?.scrollIntoView({ block: "center" }); return; }
    void act(() => client.create(request), { picking: false, picked: null }).then(() => loadList(client));
  };
  return (
    <form className="fk-stack" data-gap="5" noValidate onSubmit={(event) => { event.preventDefault(); submit(); }}>
      <Card data-g2d-card="describe">
        <Stack>
          <h2 className="fk-h2"><span className="g2d-num">1</span>{t("game2d.describe.title")}</h2>
          <Chips label={t("game2d.subject")} value={form.subject} choices={SUBJECTS.map((id) => ({ value: id, label: t(`game2d.subject.${id}`) }))}
            onChange={(subject) => setForm({ subject, actions: presetActions(options, subject), effect: "" })} />
          {effects.length > 0 && (
            <Field label={t("game2d.effect")} htmlFor="g2d-effect" hint={t("game2d.effect.hint")}>
              <Select id="g2d-effect" value={form.effect} onChange={(effect) => setForm({ effect })} options={[
                { value: "", label: t("game2d.effect.none") },
                ...effects.map((item) => ({ value: item.id, label: getLocale() === "en" && item.description_en ? item.description_en : item.description })),
              ]} />
            </Field>
          )}
          <div data-g2d-field="description">
            <Field label={t("game2d.description")} htmlFor="g2d-description" hint={t("game2d.description.hint")}>
              <TextArea id="g2d-description" rows={3} maxLength={2000} value={form.description} placeholder={t(`game2d.sample.${form.subject}`)}
                aria-invalid={problem === "description" || undefined} onChange={(event) => setForm({ description: event.target.value })} />
            </Field>
            {problem === "description" && <p className="g2d-problem" role="alert">{t("game2d.problem.description")}</p>}
          </div>
        </Stack>
      </Card>

      <Card data-g2d-card="settings">
        <Stack gap={5}>
          <h2 className="fk-h2"><span className="g2d-num">2</span>{t("game2d.settings.title")}</h2>
          <Field label={t("game2d.size")} hint={t("game2d.size.hint")}>
            <Chips label={t("game2d.size")} value={form.size} choices={options.sizes.map((size) => ({ value: size, label: `${size}px` }))} onChange={(size) => setForm({ size })} />
          </Field>

          <div data-g2d-field="palette">
            <Field label={t("game2d.palette")} htmlFor="g2d-palette" hint={custom ? t("game2d.palette.customHint", { max: options.custom_palette_max }) : auto ? t("game2d.palette.autoHint") : t("game2d.palette.hint")}>
              <Select id="g2d-palette" value={form.palette} onChange={(palette) => setForm({ palette })} options={[
                { value: "auto", label: t("game2d.palette.auto") },
                ...options.palettes.map((item) => ({ value: item.id, label: t("game2d.palette.option", { name: paletteName(item), n: item.colors.length }) })),
                { value: "custom", label: t("game2d.palette.custom") },
              ]} />
            </Field>
            {auto && <div className="g2d-gap"><Chips label={t("game2d.palette.autoCount")} value={form.autoColors} choices={options.auto_colors.map((count) => ({ value: count, label: t("game2d.palette.colors", { n: count }) }))} onChange={(autoColors) => setForm({ autoColors })} /></div>}
            {!custom && preset && <Swatches colors={preset.colors} />}
            {custom && (
              <Stack gap={2}>
                <Row wrap>
                  <TextInput id="g2d-palette-text" value={form.customText} placeholder="#1a1c2c #5d275d #b13e53 …" aria-label={t("game2d.palette.customInput")}
                    onChange={(event) => setForm({ customText: event.target.value })} />
                  <label className="fk-btn g2d-color-add" data-size="sm">
                    <Icon name="plus" />{t("game2d.palette.add")}
                    <input type="color" aria-label={t("game2d.palette.add")} onChange={(event) => setForm({ customText: `${form.customText} ${event.target.value}`.trim() })} />
                  </label>
                </Row>
                {parsed.colors.length > 0 && <Swatches colors={parsed.colors} onRemove={(color) => setForm({ customText: parsed.colors.filter((item) => item !== color).join(" ") })} />}
                <p className="fk-hint" data-g2d-palette-count>{t("game2d.palette.count", { n: parsed.colors.length, max: options.custom_palette_max })}</p>
                {parsed.bad.length > 0 && <p className="g2d-problem">{t("game2d.palette.bad", { items: parsed.bad.slice(0, 3).join(" ") })}</p>}
                {parsed.over && <p className="g2d-problem">{t("game2d.palette.over", { max: options.custom_palette_max })}</p>}
              </Stack>
            )}
            {problem === "palette" && <p className="g2d-problem" role="alert">{t("game2d.problem.palette")}</p>}
          </div>

          <Field label={t("game2d.directions")} hint={t("game2d.directions.hint")}>
            <Chips label={t("game2d.directions")} value={form.directions} choices={options.directions.map((count) => ({ value: count, label: t(`game2d.directions.${count}`) }))} onChange={(directions) => setForm({ directions })} />
          </Field>

          <div data-g2d-field="actions">
            <Field label={t("game2d.actions")} hint={proceduralNames.length ? `${t("game2d.actions.hint")} ${t("game2d.actions.procedural", { items: proceduralNames.join(t("hint.separator")) })}` : t("game2d.actions.hint")}>
              <ToggleChips label={t("game2d.actions")} values={form.actions} choices={actions.map((action) => ({ value: action.id, label: actionName(action.id) }))} onChange={(next) => setForm({ actions: next })} />
            </Field>
            {problem === "actions" && <p className="g2d-problem" role="alert">{t("game2d.problem.actions")}</p>}
          </div>

          <ExpertOnly mark>
            <Stack data-g2d-expert>
              <Field label={t("game2d.candidates.count")}>
                <Chips label={t("game2d.candidates.count")} value={form.candidates} choices={options.candidate_counts.map((count) => ({ value: count, label: String(count) }))} onChange={(candidates) => setForm({ candidates })} />
              </Field>
              <div className="fk-cols">
                <Field label={t("game2d.outline")} htmlFor="g2d-outline">
                  <Select id="g2d-outline" value={form.outline} onChange={(outline) => setForm({ outline })} options={options.outlines.map((id) => ({ value: id, label: t(`game2d.outline.${id}`) }))} />
                </Field>
                <Field label={t("game2d.dither")} htmlFor="g2d-dither" hint={t("game2d.dither.hint")}>
                  <Select id="g2d-dither" value={form.dither} onChange={(dither) => setForm({ dither })} options={options.dithers.map((id) => ({ value: id, label: t(`game2d.dither.${id}`) }))} />
                </Field>
                <Field label={t("game2d.frames")} htmlFor="g2d-frames" hint={t("game2d.frames.hint")}>
                  <Select id="g2d-frames" value={String(form.frames)} onChange={(frames) => setForm({ frames: Number(frames) })}
                    options={[{ value: "0", label: t("fk.auto") }, ...[2, 4, 6, 8, 12].map((count) => ({ value: String(count), label: t("game2d.frames.n", { n: count }) }))]} />
                </Field>
                <Field label={t("game2d.seed")} htmlFor="g2d-seed" hint={t("game2d.seed.hint")}>
                  <TextInput id="g2d-seed" inputMode="numeric" value={form.seed} placeholder={t("fk.auto")} onChange={(event) => setForm({ seed: event.target.value.replace(/[^0-9]/g, "").slice(0, 9) })} />
                </Field>
              </div>
            </Stack>
          </ExpertOnly>
          {!expert && (changed.length > 0
            ? <Notice tone="warn" actions={<>
                <Button size="sm" onClick={() => setExpert(true)}>{t("fk.expertOpen")}</Button>
                <Button size="sm" variant="ghost" data-g2d-reset onClick={() => { const base = defaultForm(options, form.subject); setForm({ candidates: base.candidates, outline: base.outline, dither: base.dither, frames: 0, seed: "" }); }}>{t("hint.reset")}</Button>
              </>}><span data-hidden-active>{t("hint.active", { items: changed.join(t("hint.separator")) })}</span></Notice>
            : <ExpertHint items={[t("game2d.candidates.count"), t("game2d.outline"), t("game2d.dither"), t("game2d.frames"), t("game2d.seed")]} />)}
        </Stack>
      </Card>

      <ToolsNotice client={client} options={options} subject={form.subject} />
      {!usable && <Notice tone="warn" actions={<Button size="sm" onClick={() => legacy.activate("settings")}>{t("fk.openSettings")}</Button>}><span data-g2d-unavailable>{t("game2d.unavailable")}</span></Notice>}
      {canceled && <Notice tone="info">{t("fk.error.canceled")}</Notice>}
      <ErrorNotice error={error} />
      <Button type="submit" variant="primary" block icon="sparkle" disabled={busy || !usable} data-g2d-submit>{t("game2d.submit")}</Button>
      <p className="fk-hint g2d-center">{t("game2d.submit.hint", { n: form.candidates })}</p>
    </form>
  );
}

/* ── 一覧（この画面・OpenCode・CLI のどれで作ったものも並ぶ） ─────────── */
function relativeTime(value: string): string {
  const seconds = Math.max(0, (Date.now() - Date.parse(value)) / 1000);
  if (!Number.isFinite(seconds)) return "";
  if (seconds < 60) return t("time.now");
  if (seconds < 3600) return t("time.minutes", { n: Math.floor(seconds / 60) });
  if (seconds < 86400) return t("time.hours", { n: Math.floor(seconds / 3600) });
  return t("time.days", { n: Math.floor(seconds / 86400) });
}
function SpriteList({ client }: { client: Game2dClient }) {
  const list = studio.use((state) => state.list);
  const failed = studio.use((state) => state.listFailed);
  const current = studio.use((state) => state.project?.id ?? null);
  return (
    <Section title={t("game2d.list.title")} hint={t("game2d.list.hint")}>
      {failed && <Notice tone="warn" actions={<Button size="sm" onClick={() => void loadList(client)}>{t("fk.retry")}</Button>}>{t("fk.loadFailed")}</Notice>}
      {!failed && list === null && <p className="fk-hint">{t("fk.loading")}</p>}
      {list !== null && list.length === 0 && <EmptyState>{t("game2d.list.empty")}</EmptyState>}
      {list !== null && list.length > 0 && (
        <div className="g2d-list" data-g2d-list>
          {list.map((item) => (
            <button type="button" key={item.id} className="g2d-item" data-sprite={item.id} data-origin={item.origin} aria-current={item.id === current || undefined} onClick={() => void openSprite(client, item.id)}>
              <Sprite client={client} image={item.thumbnail} box={64} />
              <span className="g2d-item-body">
                <b>{item.title || t(`game2d.subject.${item.subject}`)}</b>
                <span className="fk-hint">{[`${item.size}px`, item.action_count ? t("game2d.list.actions", { n: item.action_count }) : "", relativeTime(item.updated_at)].filter(Boolean).join(" · ")}</span>
                <span className="g2d-item-badges">
                  {item.origin !== "workspace" && <Badge>{t(`game2d.origin.${item.origin}`)}</Badge>}
                  {/* 要対応の印は、エキスパートが切でも出す。 */}
                  {item.state === "choosing" && <Badge tone="warn">{t("game2d.state.choosing")}</Badge>}
                  {(item.state === "generating" || item.state === "animating") && <Badge tone="accent">{t("game2d.state.working")}</Badge>}
                  {item.state === "failed" && <Badge tone="danger">{t("fk.job.failed")}</Badge>}
                </span>
              </span>
            </button>
          ))}
        </div>
      )}
    </Section>
  );
}

/** はじめての人向けの、流れの説明（素材がまだ無いとき・一覧の上に出す）。 */
function Guide() {
  return (
    <Card tone="sunk" data-g2d-guide>
      <Stack gap={2}>
        <h3 className="fk-h3">{t("game2d.guide.title")}</h3>
        <ol className="g2d-guide">
          {[1, 2, 3, 4].map((line) => <li key={line}>{t(`game2d.guide.${line}`)}</li>)}
        </ol>
      </Stack>
    </Card>
  );
}

/* ── ③ 候補を選ぶ ─────────────────────────────────────────────────────── */
function Candidates({ client, options, project }: { client: Game2dClient; options: Game2dOptions; project: SpriteProject }) {
  const picked = studio.use((state) => state.picked);
  const picking = studio.use((state) => state.picking);
  const busy = studio.use((state) => state.busy);
  const [actions, setActions] = useState<string[]>(project.request.actions);
  const choices = actionsFor(options, project.subject);
  // 候補は枠に収まる最大の整数倍で出す。狭い画面では 2 列、絵が枠より大きいときは 1 列にして等倍で見せる。
  const [gridRef, gridWidth] = useBoxWidth<HTMLDivElement>();
  let columns = gridWidth >= 560 ? Math.min(4, Math.max(2, project.candidates.length)) : 2;
  let box = Math.min(160, Math.floor((gridWidth - 8 * (columns - 1)) / columns) - 20);
  if (box < project.size) { columns = 1; box = Math.max(project.size, Math.min(256, gridWidth - 20)); }
  return (
    <Card data-g2d-card="candidates">
      <Stack>
        <div>
          <h2 className="fk-h2"><span className="g2d-num">3</span>{t("game2d.candidates.title")}</h2>
          <p className="fk-hint">{t("game2d.candidates.hint")}</p>
        </div>
        <div ref={gridRef} className="g2d-candidates" role="radiogroup" aria-label={t("game2d.candidates.title")} style={{ gridTemplateColumns: `repeat(${columns}, minmax(0, 1fr))` }}>
          {project.candidates.map((candidate, index) => (
            <button type="button" key={candidate.id} role="radio" aria-checked={picked === candidate.id} className="g2d-candidate" data-candidate={candidate.id}
              onClick={() => studio.set({ picked: candidate.id })}>
              {gridWidth > 0 && <Sprite client={client} image={candidate.image} box={box} label={t("game2d.candidates.n", { n: index + 1 })} />}
              <span>{t("game2d.candidates.n", { n: index + 1 })}</span>
            </button>
          ))}
        </div>
        <Field label={t("game2d.candidates.actions")} hint={t("game2d.candidates.actionsHint")}>
          <ToggleChips label={t("game2d.candidates.actions")} values={actions} min={1} choices={choices.map((action) => ({ value: action.id, label: actionName(action.id) }))} onChange={setActions} />
        </Field>
        <Row wrap>
          <Button variant="primary" icon="play" disabled={!picked || busy} data-g2d-animate
            onClick={() => picked && void act(() => client.animate(project.id, picked, actions), { picking: false })}>{t("game2d.candidates.go")}</Button>
          <Button icon="refresh" disabled={busy} data-g2d-regenerate onClick={() => void act(() => client.regenerate(project.id), { picking: false, picked: null })}>{t("game2d.candidates.again")}</Button>
          {picking && <Button variant="ghost" onClick={() => studio.set({ picking: false, picked: project.chosen_candidate_id })}>{t("game2d.candidates.keep")}</Button>}
        </Row>
        {!picked && <p className="fk-hint" data-g2d-pick-hint>{t("game2d.candidates.pickFirst")}</p>}
      </Stack>
    </Card>
  );
}

/* ── ④ 動きを確かめる ─────────────────────────────────────────────────── */
const FPS_CHOICES = [4, 8, 12];
const ONE_SHOT_PAUSE_MS = 700;

/** いま出すコマの番号を進める。ループしない動きは、最後のコマで少し止めてから繰り返して見せる。 */
function usePlayback(frames: { duration_ms: number }[], loop: boolean, playing: boolean, resetKey: string): number {
  const [index, setIndex] = useState(0);
  const durations = frames.map((frame) => frame.duration_ms).join(",");
  useEffect(() => {
    setIndex(0);
    if (!playing || frames.length < 2) return;
    const total = frames.reduce((sum, frame) => sum + Math.max(1, frame.duration_ms), 0);
    const cycle = total + (loop ? 0 : ONE_SHOT_PAUSE_MS);
    const started = performance.now();
    let handle = 0;
    const step = (now: number) => {
      const next = frameAt(frames, (now - started) % cycle, false);
      setIndex((current) => (current === next ? current : next));
      handle = requestAnimationFrame(step);
    };
    handle = requestAnimationFrame(step);
    return () => cancelAnimationFrame(handle);
    // frames は中身（長さの並び）で見分ける。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [durations, loop, playing, resetKey]);
  return Math.min(index, Math.max(0, frames.length - 1));
}

type Zoom = "auto" | "1" | "2" | "4" | "8";
type Backdrop = "checker" | "dark" | "light";

function Editor({ client, options, project }: { client: Game2dClient; options: Game2dOptions; project: SpriteProject }) {
  const expert = useExpert();
  const busy = studio.use((state) => state.busy);
  const made = useMemo(() => [...new Set(project.animations.map((item) => item.action))], [project.animations]);
  const [action, setAction] = useState(made[0] ?? "");
  const [direction, setDirection] = useState(0);
  const [playing, setPlaying] = useState(true);
  const [selected, setSelected] = useState<string | null>(null);
  const [zoom, setZoom] = useState<Zoom>("auto");
  const [backdrop, setBackdrop] = useState<Backdrop>("checker");
  const [more, setMore] = useState<string[]>([]);
  const [saveError, setSaveError] = useState<unknown>(null);
  const [stageRef, stageWidth] = useBoxWidth<HTMLDivElement>();
  const currentAction = made.includes(action) ? action : made[0] ?? "";
  const animation: Animation | undefined = project.animations.find((item) => item.action === currentAction && item.direction === direction)
    ?? project.animations.find((item) => item.action === currentAction);
  const sheet = usePixelImage(client, animation?.sheet ?? null);
  const frames = animation?.frames ?? [];
  const shown = playable(frames);
  const playIndex = usePlayback(shown, animation?.loop ?? true, playing, `${currentAction}/${direction}`);
  const selectedFrame = frames.find((frame) => frame.id === selected) ?? null;
  // 止めているあいだは、選んだコマ（無ければ最初のコマ）を出す。
  const frame = playing ? shown[playIndex] : selectedFrame ?? shown[0];
  const size = project.size;
  const fit = integerScale(size, Math.min(Math.max(0, stageWidth - 24), 384));
  const scale = zoom === "auto" ? fit : Number(zoom);
  const directions = directionKeys(project.directions);
  const missing = actionsFor(options, project.subject).filter((item) => !made.includes(item.id));

  const save = (next: Animation) => {
    // 先に画面へ反映し、保存に失敗したらサーバーの状態へ戻す。
    studio.set({ project: { ...project, animations: project.animations.map((item) => (item === animation ? next : item)) } });
    setSaveError(null);
    client.saveAnimation(project.id, { action: next.action, direction: next.direction, loop: next.loop, frames: next.frames.map(({ id, duration_ms, enabled }) => ({ id, duration_ms, enabled })) })
      .catch((error) => { setSaveError(error); void client.get(project.id).then((fresh) => studio.set({ project: fresh })).catch(() => {}); });
  };
  const selectedIndex = selectedFrame ? frames.indexOf(selectedFrame) : -1;
  const fps = uniformFps(frames, FPS_CHOICES);

  if (!animation) return <Notice tone="warn">{t("game2d.editor.none")}</Notice>;
  return (
    <Card data-g2d-card="editor">
      <Stack>
        <div>
          <h2 className="fk-h2"><span className="g2d-num">4</span>{t("game2d.editor.title")}</h2>
          <p className="fk-hint">{t("game2d.editor.hint")}</p>
        </div>
        <Tabs label={t("game2d.actions")} scroll value={currentAction} tabs={made.map((id) => ({ value: id, label: actionName(id) }))} onChange={(next) => { setAction(next); setSelected(null); setPlaying(true); }} />
        {directions.length > 1 && (
          <Chips label={t("game2d.directions")} value={direction} choices={directions.map((key, index) => ({ value: index, label: t(`game2d.dir.${key}`) }))} onChange={(next) => { setDirection(next); setSelected(null); }} />
        )}

        <div className="g2d-editor">
          <Stack gap={2}>
            <div ref={stageRef} className="g2d-stage" data-backdrop={backdrop} data-g2d-stage data-frame={frame ? frames.indexOf(frame) : -1} data-playing={playing ? "true" : "false"}>
              {frame
                ? <PixelCanvas image={sheet} sx={frame.x} sy={frame.y} size={size} scale={scale} label={t("game2d.editor.preview", { action: actionName(currentAction) })} />
                : <p className="fk-hint">{t("game2d.editor.allExcluded")}</p>}
            </div>
            <Row wrap justify="between">
              <Row>
                <IconButton variant="soft" icon={playing ? "stop" : "play"} label={playing ? t("game2d.editor.pause") : t("fk.play")} data-g2d-play onClick={() => setPlaying(!playing)} />
                <span className="fk-hint" data-g2d-counter>{t("game2d.editor.counter", { n: frame ? shown.indexOf(frame) + 1 || "–" : "–", total: shown.length })} · ×{scale}</span>
              </Row>
              <Switch label={t("game2d.editor.loop")} checked={animation.loop} onChange={(loop) => save({ ...animation, loop })} />
            </Row>
            {!animation.loop && <p className="fk-hint">{t("game2d.editor.oneShot")}</p>}
          </Stack>

          <Stack gap={2}>
            <div>
              <h3 className="fk-h3">{t("game2d.frames.title", { n: shown.length, total: frames.length })}</h3>
              <p className="fk-hint">{t("game2d.frames.pick")}</p>
            </div>
            <div className="g2d-frames" role="listbox" aria-label={t("game2d.frames.title", { n: shown.length, total: frames.length })} data-g2d-frames>
              {frames.map((item, index) => (
                <button type="button" key={item.id} role="option" aria-selected={item.id === selected} className="g2d-frame" data-frame-id={item.id} data-enabled={item.enabled ? "true" : "false"}
                  data-now={playing && frame === item ? "true" : undefined}
                  onClick={() => { setSelected(item.id); setPlaying(false); }}>
                  <span className="g2d-tile" style={{ width: Math.max(56, size), height: Math.max(56, size) }}>
                    <PixelCanvas image={sheet} sx={item.x} sy={item.y} size={size} scale={integerScale(size, 56)} dim={!item.enabled} />
                  </span>
                  <span>{item.enabled ? index + 1 : t("game2d.frames.excluded")}</span>
                </button>
              ))}
            </div>
            {selectedFrame ? (
              <Stack gap={2} data-g2d-frame-tools>
                <Row wrap>
                  <Button size="sm" icon="back" disabled={selectedIndex <= 0} data-g2d-move="-1" onClick={() => save({ ...animation, frames: moveFrame(frames, selectedIndex, -1) })}>{t("game2d.frames.earlier")}</Button>
                  <Button size="sm" disabled={selectedIndex >= frames.length - 1} data-g2d-move="1" onClick={() => save({ ...animation, frames: moveFrame(frames, selectedIndex, 1) })}>{t("game2d.frames.later")}</Button>
                  <Button size="sm" data-g2d-toggle onClick={() => save({ ...animation, frames: frames.map((item) => (item === selectedFrame ? { ...item, enabled: !item.enabled } : item)) })}>
                    {selectedFrame.enabled ? t("game2d.frames.exclude") : t("game2d.frames.include")}
                  </Button>
                </Row>
                <ExpertOnly mark>
                  <Field label={t("game2d.frames.duration")} htmlFor="g2d-duration" hint={t("game2d.frames.durationHint")}>
                    <TextInput id="g2d-duration" type="number" min={20} max={5000} step={10} value={selectedFrame.duration_ms}
                      onChange={(event) => { const value = Math.round(Number(event.target.value)); if (value >= 20 && value <= 5000) save({ ...animation, frames: frames.map((item) => (item === selectedFrame ? { ...item, duration_ms: value } : item)) }); }} />
                  </Field>
                </ExpertOnly>
                <p className="fk-hint">{t("game2d.frames.excludeHint")}</p>
              </Stack>
            ) : null}
            <hr className="fk-divider" />
            <Field label={t("game2d.editor.speed")}>
              <Chips label={t("game2d.editor.speed")} value={fps ?? 0}
                choices={[...FPS_CHOICES.map((value) => ({ value, label: t(`game2d.editor.fps.${value}`) })), ...(fps === null ? [{ value: 0, label: t("game2d.editor.fps.mixed"), disabled: true }] : [])]}
                onChange={(value) => { if (value) save({ ...animation, frames: frames.map((item) => ({ ...item, duration_ms: fpsToMs(value) })) }); }} />
            </Field>
            <Field label={t("game2d.editor.zoom")} hint={t("game2d.editor.zoomHint")}>
              <Chips label={t("game2d.editor.zoom")} value={zoom} onChange={setZoom}
                choices={[{ value: "auto" as Zoom, label: t("game2d.editor.zoomAuto", { n: fit }) }, ...(["1", "2", "4", "8"] as Zoom[]).map((value) => ({ value, label: `×${value}` }))]} />
            </Field>
            <ExpertOnly mark>
              <Field label={t("game2d.editor.backdrop")}>
                <Chips label={t("game2d.editor.backdrop")} value={backdrop} onChange={setBackdrop}
                  choices={(["checker", "dark", "light"] as Backdrop[]).map((value) => ({ value, label: t(`game2d.editor.backdrop.${value}`) }))} />
              </Field>
            </ExpertOnly>
            {!expert && <ExpertHint items={[t("game2d.editor.backdrop"), t("game2d.frames.duration")]} />}
            <ErrorNotice error={saveError} />
          </Stack>
        </div>

        <hr className="fk-divider" />
        <Row wrap justify="between">
          {missing.length > 0 ? (
            <Stack gap={2} className="fk-grow">
              <Field label={t("game2d.more.title")} hint={t("game2d.more.hint")}>
                <ToggleChips label={t("game2d.more.title")} values={more} choices={missing.map((item) => ({ value: item.id, label: actionName(item.id) }))} onChange={setMore} />
              </Field>
              {more.length > 0 && project.chosen_candidate_id && (
                <Row><Button size="sm" variant="primary" disabled={busy} data-g2d-more onClick={() => { const chosen = project.chosen_candidate_id; if (chosen) void act(() => client.animate(project.id, chosen, more)); }}>{t("game2d.more.go", { n: more.length })}</Button></Row>
              )}
            </Stack>
          ) : <span />}
          {project.candidates.length > 1 && <Button size="sm" variant="ghost" data-g2d-repick onClick={() => studio.set({ picking: true })}>{t("game2d.editor.repick")}</Button>}
        </Row>
      </Stack>
    </Card>
  );
}

/* ── ⑤ 書き出す ───────────────────────────────────────────────────────── */
function Export({ client, options, project }: { client: Game2dClient; options: Game2dOptions; project: SpriteProject }) {
  const [format, setFormat] = useState<ExportFormat>(options.export_formats[0] ?? "sheet");
  const [scale, setScale] = useState(options.export_scales[0] ?? 1);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const note = useRef<HTMLParagraphElement>(null);
  const say = (text: string) => { if (note.current) note.current.textContent = text; };
  const run = async (target: "device" | "host") => {
    if (working) return;
    setWorking(true); setError(null); say(t("game2d.export.working"));
    try {
      const result = await client.export(project.id, { format, scale, actions: [] });
      for (const file of result.files) {
        if (file.asset_id && note.current) {
          // ライブラリの資産は、既存の「ダウンロード（この端末へ）」「書き出し（ControlDeck のプロジェクトへ）」の道を通す。
          if (target === "device") await legacy.saveToDevice(file.asset_id, { note: note.current, name: file.filename });
          else await legacy.exportAsset(file.asset_id, { note: note.current, name: file.filename });
        } else if (file.data_url && target === "device") {
          const anchor = document.createElement("a");
          anchor.href = file.data_url; anchor.download = file.filename;
          document.body.append(anchor); anchor.click(); anchor.remove();
          say(t("game2d.export.done", { names: result.files.map((item) => item.filename).join(t("hint.separator")) }));
        } else say(t("fk.error.bridge_unavailable"));
      }
    } catch (failure) { say(""); setError(failure); }
    finally { setWorking(false); }
  };
  const side = project.size * scale;
  const expert = useExpert();
  // M5Stack 向けの生バイト（RGB565）は使う人が限られるので、エキスパートで出す。選んであるあいだは切っても出したままにする。
  const formats = options.export_formats.filter((value) => value !== "rgb565" || expert || format === "rgb565");
  return (
    <Card id="g2d-export" data-g2d-card="export">
      <Stack>
        <div>
          <h2 className="fk-h2"><span className="g2d-num">5</span>{t("game2d.export.title")}</h2>
          <p className="fk-hint">{t("game2d.export.hint")}</p>
        </div>
        <Field label={t("game2d.export.format")} hint={t(`game2d.export.format.${format}.hint`)}>
          <Chips label={t("game2d.export.format")} value={format} onChange={setFormat} choices={formats.map((value) => ({ value, label: t(`game2d.export.format.${value}`) }))} />
        </Field>
        <Field label={t("game2d.export.scale")} hint={t("game2d.export.scaleHint", { w: side, h: side })}>
          <Chips label={t("game2d.export.scale")} value={scale} onChange={setScale} choices={options.export_scales.map((value) => ({ value, label: `×${value}` }))} />
        </Field>
        <Row wrap>
          <Button variant="primary" icon="download" disabled={working} data-g2d-download onClick={() => void run("device")}>{t("fk.download")}</Button>
          <Button icon="export" disabled={working} data-g2d-export-host onClick={() => void run("host")}>{t("fk.export")}</Button>
        </Row>
        <p className="fk-hint">{t("game2d.export.targets")}</p>
        {!expert && format !== "rgb565" && options.export_formats.includes("rgb565") && <ExpertHint items={[t("game2d.export.format.rgb565")]} />}
        <p ref={note} className="fk-hint" role="status" data-g2d-export-note />
        {(error as { code?: string } | null)?.code === "game2d_demo_export_unavailable"
          ? <Notice tone="info">{t("game2d.demo.exportUnavailable")}</Notice>
          : <ErrorNotice error={error} />}
      </Stack>
    </Card>
  );
}

/* ── 素材 1 つ（③〜⑤） ────────────────────────────────────────────────── */
function ProjectScreen({ client, options, project }: { client: Game2dClient; options: Game2dOptions; project: SpriteProject }) {
  const picking = studio.use((state) => state.picking);
  const error = studio.use((state) => state.error);
  const working = project.state === "generating" || project.state === "animating";
  const job: JobView | null = project.job_id
    ? client.job(project.job_id) ?? { id: project.job_id, title: t(project.state === "animating" ? "game2d.job.frames" : "game2d.job.candidates"), state: "queued", progress: null }
    : null;
  let body: ReactNode;
  if (working && job) {
    body = (
      <Stack>
        <Card data-g2d-job={job.id}><JobCard job={job} onCancel={isActiveJob(job) ? (id) => void client.cancel(id).catch((failure) => studio.set({ error: failure })) : undefined} /></Card>
        <p className="fk-hint g2d-center">{t("game2d.job.leaveHint")}</p>
      </Stack>
    );
  } else if (project.state === "failed") {
    body = (
      <Notice tone="danger" actions={<>
        <Button size="sm" data-g2d-retry onClick={() => void act(() => client.regenerate(project.id), { picked: null })}>{t("fk.retry")}</Button>
        <Button size="sm" variant="ghost" onClick={() => studio.set({ screen: "form" })}>{t("game2d.back.settings")}</Button>
      </>}><span data-g2d-failed>{legacy.failure(project.error_code).text}</span></Notice>
    );
  } else if (project.state === "choosing" || picking) {
    body = <Candidates key={project.id} client={client} options={options} project={project} />;
  } else {
    body = <><Editor key={project.id} client={client} options={options} project={project} /><Export key={`export-${project.id}`} client={client} options={options} project={project} /></>;
  }
  return (
    <Stack gap={5}>
      <div className="g2d-head" data-g2d-project={project.id}>
        <IconButton icon="back" label={t("game2d.back.list")} data-g2d-back onClick={() => studio.set({ screen: "form", error: null })} />
        <Sprite client={client} image={project.thumbnail} box={48} />
        <div className="g2d-head-body">
          <b className="mf-clamp">{project.title || t(`game2d.subject.${project.subject}`)}</b>
          <span className="fk-hint">{[t(`game2d.subject.${project.subject}`), `${project.size}px`, t(`game2d.directions.${project.directions}`), t("game2d.palette.colors", { n: project.colors.length })].join(" · ")}</span>
          <Swatches colors={project.colors} />
        </div>
        {project.origin !== "workspace" && <Badge>{t(`game2d.origin.${project.origin}`)}</Badge>}
      </div>
      <ErrorNotice error={error} />
      {body}
    </Stack>
  );
}

/* ── 画面 ─────────────────────────────────────────────────────────────── */
export function Game2dStudio() {
  useLocale();
  const client = game2dClient();
  const options = studio.use((state) => state.options);
  const optionsError = studio.use((state) => state.optionsError);
  const form = studio.use((state) => state.form);
  const screen = studio.use((state) => state.screen);
  const project = studio.use((state) => state.project);
  const list = studio.use((state) => state.list);
  const picking = studio.use((state) => state.picking);
  const open = ui.use((state) => state.game2dOpen);
  const usable = game2dUsable();
  const starship = foundry.use((state) => state.open);
  const mech = workshop.use((state) => state.open);
  const [review, setReview] = useState(false);
  const [concept, setConcept] = useState(false);
  const [tick, setTick] = useState(0);
  const refreshing = useRef(false);

  const loadOptions = () => {
    studio.set({ optionsError: null });
    client.options().then((loaded) => studio.set((state) => ({ options: loaded, form: state.form ?? defaultForm(loaded) })), (error) => studio.set({ optionsError: error }));
  };
  useEffect(() => {
    // 機能がまだ入っていないサーバーへは問い合わせない（入口はエキスパートでだけ開け、案内だけを出す）。
    if (!usable) return;
    if (!studio.get().options) loadOptions();
    void loadList(client);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [client, usable]);
  useEffect(() => client.subscribe(() => setTick((value) => value + 1)), [client]);
  // 仕事が終わったら、素材と一覧を取り直す。
  useEffect(() => {
    const current = studio.get().project;
    if (!current?.job_id || refreshing.current) return;
    const job = client.job(current.job_id);
    if (!job || isActiveJob(job)) return;
    refreshing.current = true;
    client.get(current.id).then((fresh) => {
      if (studio.get().project?.id !== fresh.id) return;
      const canceled = job.state === "canceled";
      // 候補が 1 つも無いまま中止・失敗したら、設定へ戻す（空の画面に取り残さない）。
      if (canceled && fresh.candidates.length === 0) studio.set({ project: null, screen: "form", canceled: true });
      else studio.set({ project: fresh, picked: fresh.chosen_candidate_id });
    }).catch(() => {}).finally(() => { refreshing.current = false; void loadList(client); });
  }, [tick, client]);
  // ライブラリから「2D の画面で開く」。
  useEffect(() => {
    if (!open || !usable) return;
    ui.set({ game2dOpen: null });
    void openSprite(client, open);
  }, [open, client, usable]);

  // 艦船工廠は 1 画面まるごと（設計 → 艦隊 → 取り付け位置 → 書き出し）。開いている間は 2D 素材の画面と入れ替える。
  if (starship) return <StarshipFoundry onClose={() => foundry.set({ open: false })} />;
  // メカ工房も 1 画面まるごと（文明と型 → 部品 → 組み立て → 動き → 書き出し）。
  if (mech) return <MechWorkshop onClose={() => workshop.set({ open: false })} />;
  if (!usable) {
    return (
      <div className="fk-stack g2d" data-g2d="unavailable">
        <Notice tone="warn" actions={<Button size="sm" onClick={() => legacy.activate("settings")}>{t("fk.openSettings")}</Button>}><span data-g2d-unavailable>{t("game2d.unavailable")}</span></Notice>
        <Guide />
      </div>
    );
  }
  if (optionsError) return <div className="g2d"><ErrorNotice error={optionsError} actions={<Button size="sm" onClick={loadOptions}>{t("fk.retry")}</Button>} /></div>;
  if (!options || !form) return <p className="fk-hint g2d">{t("fk.loading")}</p>;

  const onProject = screen === "project" && project !== null;
  const ready = project?.state === "ready";
  const current = !onProject ? (form.description.trim() ? 2 : 1) : project.state === "ready" && !picking ? 4 : project.state === "animating" ? 4 : 3;
  const reach = !project ? 2 : ready ? 5 : project.candidates.length > 0 ? 3 : 2;
  const go = (step: number) => {
    if (step <= 2) studio.set({ screen: "form", error: null });
    else if (step === 3 && project) studio.set({ screen: "project", picking: ready });
    else if (project) {
      studio.set({ screen: "project", picking: false });
      if (step === 5) requestAnimationFrame(() => document.getElementById("g2d-export")?.scrollIntoView({ behavior: "smooth", block: "start" }));
    }
  };
  return (
    <div className="fk-stack g2d" data-gap="5" data-g2d={onProject ? "project" : "form"} data-g2d-demo={client.demo ? "true" : undefined}>
      {client.demo && <Notice tone="info"><span data-g2d-demo-note>{t("game2d.demo.note")}</span></Notice>}
      {!onProject && <Row wrap>
        <Button data-concept-open aria-expanded={concept} onClick={() => setConcept(!concept)}>{t("mech.concept")}</Button>
        <Button data-review-open aria-expanded={review} onClick={() => setReview(!review)}>{t("mech.review")}</Button>
        <Button data-starship-open onClick={() => foundry.set({ open: true })}>{t("starship.open")}</Button>
        <Button data-mechws-open onClick={() => workshop.set({ open: true })}>{t("mechws.open")}</Button>
      </Row>}
      {!onProject && review && <ReviewFrames />}
      {!onProject && concept && <ConceptArt />}
      <Steps current={current} reach={reach} onGo={go} />
      {onProject
        ? <ProjectScreen client={client} options={options} project={project} />
        : (
          <div className="g2d-split">
            <FormScreen client={client} options={options} form={form} />
            <Stack gap={5}>
              {(list === null || list.length === 0) && <Guide />}
              <SpriteList client={client} />
            </Stack>
          </div>
        )}
    </div>
  );
}
