/* 艦船工廠（Starship Foundry）: 宇宙艦船を「勢力 × 艦級 × 視点」で揃えて作る画面（作る → ゲーム素材（2D）→ 艦船工廠）。
 *
 * 流れは 4 つ: ① 設計する（勢力・艦級・視点・追加の指定）→ ② 艦隊を見る → ③ 取り付け位置を置く → ④ 書き出す。
 * 開いた時点で既定値が入っていて、「艦隊を作る」を 1 回押せば艦隊ができる。指示文（英語）・seed などはエキスパートで開く。
 * カタログ（勢力・艦級・視点）はサーバーから読み、画面には書かない。相手は starship-client.ts が決める（設計書 §4）。 */
import { useEffect, useMemo, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import {
  Badge, Button, Checkbox, Chips, confirmDialog, describeError, ErrorNotice, ExpertHint, ExpertOnly, Field, isActiveJob, Notice, Progress,
  Row, Section, Select, Stack, Switch, t, TextArea, TextInput, ToggleChips, useLocale, WaitNotice,
} from "@forge/kit";
import * as legacy from "./legacy/workspace.js";
import { starshipClient } from "./starship-client";
import { ShipEditor } from "./starship-hardpoints";
import { foundry, useShipImage, type Fleet } from "./starship-store";
import {
  groupJobs, ladder, lengthText, MAX_COUNT, MAX_EXTRA, parseSeed, pick, requestProblem, validateHardpoints,
} from "./starship-logic.ts";
import { DEFAULT_TYPE, GROUPS } from "./starship-types.ts";
import type { Catalog, Faction, FleetJob, FleetRequest, ShipClass, ShipJob, ShipType, ShipView, StarshipClient } from "./starship-types.ts";

/** 縮小の大きさの候補（長い辺の px）。書き出しの `sizes` に渡す。 */
const EXPORT_SIZES = ["64", "128", "256", "512"];

function loadCatalog(client: StarshipClient): void {
  foundry.set({ catalogError: null });
  client.catalog().then((catalog) => {
    foundry.set((state) => ({
      catalog,
      // 既定値: 先頭の勢力・すべての艦級・先頭の視点。そのまま 1 回押せば艦隊になる。
      faction: catalog.factions.some((item) => item.id === state.faction) ? state.faction : catalog.factions[0]?.id ?? "",
      type: (catalog.types ?? []).some((item) => item.id === state.type) ? state.type : DEFAULT_TYPE,
      classes: state.classes.length ? state.classes.filter((id) => catalog.classes.some((item) => item.id === id)) : catalog.classes.map((item) => item.id),
      view: catalog.views.some((item) => item.id === state.view) ? state.view : catalog.views[0]?.id ?? "",
    }));
  }, (error) => foundry.set({ catalogError: error }));
}

/** 仕事が変わったら描き直す。 */
function useJobs(client: StarshipClient): void {
  const [, setTick] = useState(0);
  useEffect(() => client.subscribe(() => setTick((value) => value + 1)), [client]);
}

/* ── 小さな部品 ─────────────────────────────────────────────────────────── */
/** カード型の 1 つ選ぶ選択肢。矢印キーで隣へ移る（radio と同じ操作）。 */
export function RadioCards<T extends { id: string }>({ label, items, value, onChange, className, render }: {
  label: string; items: T[]; value: string; onChange: (id: string) => void; className: string; render: (item: T) => ReactNode;
}) {
  const onKey = (event: KeyboardEvent<HTMLDivElement>) => {
    const step = event.key === "ArrowRight" || event.key === "ArrowDown" ? 1 : event.key === "ArrowLeft" || event.key === "ArrowUp" ? -1 : 0;
    if (!step || !items.length) return;
    event.preventDefault();
    const index = Math.max(0, items.findIndex((item) => item.id === value));
    const next = items[(index + step + items.length) % items.length];
    onChange(next.id);
    event.currentTarget.querySelector<HTMLElement>(`[data-choice="${CSS.escape(next.id)}"]`)?.focus();
  };
  const active = items.some((item) => item.id === value) ? value : items[0]?.id;
  return (
    <div className={className} role="radiogroup" aria-label={label} onKeyDown={onKey}>
      {items.map((item) => (
        <button type="button" role="radio" key={item.id} data-choice={item.id} aria-checked={item.id === value} tabIndex={item.id === active ? 0 : -1}
          className="sf-card" onClick={() => onChange(item.id)}>
          {render(item)}
        </button>
      ))}
    </div>
  );
}

export const Num = ({ n }: { n: number }) => <span className="g2d-num" aria-hidden="true">{n}</span>;

/** 手順の帯。段の数と言葉の鍵（`<prefix>.steps`・`<prefix>.step.<n>`）は呼ぶ側が決める（メカ工房は 5 段）。 */
export function Steps({ current, reach, onGo, total = 4, prefix = "starship" }: { current: number; reach: number; onGo: (step: number) => void; total?: number; prefix?: string }) {
  const ref = useRef<HTMLOListElement>(null);
  useEffect(() => {
    const strip = ref.current;
    const node = strip?.querySelector<HTMLElement>(`[data-step="${current}"]`);
    if (strip && node) strip.scrollLeft = Math.max(0, node.offsetLeft - strip.offsetLeft - (strip.clientWidth - node.offsetWidth) / 2);
  }, [current]);
  return (
    <ol ref={ref} className="g2d-steps sf-steps" aria-label={t(`${prefix}.steps`)}>
      {Array.from({ length: total }, (_, index) => index + 1).map((step) => (
        <li key={step}>
          <button type="button" data-step={step} data-state={step === current ? "current" : step < current ? "done" : "todo"}
            aria-current={step === current ? "step" : undefined} disabled={step > reach} onClick={() => onGo(step)}>
            <b>{step}</b><span>{t(`${prefix}.step.${step}`)}</span>
          </button>
        </li>
      ))}
    </ol>
  );
}

/** 視点の絵（枠の縦横比はカタログの大きさ。中の船は視点ごとの向き）。 */
function ViewGlyph({ view }: { view: ShipView }) {
  const ratio = view.width > 0 && view.height > 0 ? view.width / view.height : 1;
  const width = ratio >= 1 ? 56 : Math.round(56 * ratio), height = ratio >= 1 ? Math.round(56 / ratio) : 56;
  const hull = view.id === "top_down"
    ? <path d="M12 3l3.2 6.5v8L12 21l-3.2-3.5v-8z" />
    : view.id === "side"
      ? <path d="M3 13.5h12.5L21 11l-5-2.5H9.5L8 6.5H5.5V11H3z" />
      : view.id === "three_quarter"
        ? <path d="M3.5 15.5l9.5 3 7.5-7.5-3-3.5-8.5 1.5z M9 9l-1-3 3 2.6" />
        : <path d="M5 12h14" />;
  return (
    <span className="sf-view-frame" style={{ width, height }} aria-hidden="true">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinejoin="round" strokeLinecap="round">{hull}</svg>
    </span>
  );
}

export function Palette({ faction }: { faction: Pick<Faction, "palette" | "emissive"> }) {
  return (
    <span className="sf-palette" aria-hidden="true">
      {(faction.palette ?? []).slice(0, 5).map((color, index) => <i key={`${color}-${index}`} style={{ background: color }} />)}
      {faction.emissive && <i className="sf-emissive" style={{ background: faction.emissive, boxShadow: `0 0 6px 1px ${faction.emissive}` }} />}
    </span>
  );
}

/** 種類で使える艦級（種類が無いカタログ＝古いサーバーでは全部）。 */
function allowedClasses(catalog: Catalog, typeId: string): ShipClass[] {
  const type = catalog.types?.find((item) => item.id === typeId);
  return type ? catalog.classes.filter((item) => type.classes.includes(item.id)) : catalog.classes;
}
const typeOf = (catalog: Catalog, typeId: string): ShipType | undefined => catalog.types?.find((item) => item.id === typeId);

/* ── ① 設計 ───────────────────────────────────────────────────────────── */
/** 指示文（英語）の見本。エキスパートで見える。 */
function BriefPreview({ client, catalog, locale }: { client: StarshipClient; catalog: Catalog; locale: string }) {
  const faction = foundry.use((state) => state.faction);
  const shipType = foundry.use((state) => state.type);
  const classes = foundry.use((state) => state.classes);
  const view = foundry.use((state) => state.view);
  const extra = foundry.use((state) => state.extra);
  const [chosen, setChosen] = useState("");
  const shipClass = classes.includes(chosen) ? chosen : classes[0] ?? "";
  const [brief, setBrief] = useState<{ key: string; prompt: string; size: string } | null>(null);
  const [error, setError] = useState<unknown>(null);
  const key = JSON.stringify([faction, shipType, shipClass, view, extra]);
  useEffect(() => {
    if (!faction || !shipClass || !view || extra.length > MAX_EXTRA) return;
    let alive = true;
    // 打っている途中に毎回問い合わせない。
    const timer = setTimeout(() => {
      client.brief({ faction, ...(shipType !== DEFAULT_TYPE ? { type: shipType } : {}), ship_class: shipClass, view, ...(extra.trim() ? { extra: extra.trim() } : {}) }).then(
        (result) => { if (alive) { setBrief({ key, prompt: result.prompt, size: `${result.width} × ${result.height}` }); setError(null); } },
        (failure) => { if (alive) setError(failure); },
      );
    }, 350);
    return () => { alive = false; clearTimeout(timer); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [client, key]);
  if (!shipClass) return null;
  return (
    <Field label={t("starship.brief")} hint={t("starship.brief.hint")} htmlFor="sf-brief-class">
      {classes.length > 1 && <Select id="sf-brief-class" value={shipClass} onChange={setChosen}
        options={catalog.classes.filter((item) => classes.includes(item.id)).map((item) => ({ value: item.id, label: pick(item.label, locale, item.id) }))} />}
      {error ? <ErrorNotice error={error} /> : (
        <pre className="sf-brief" data-sf-brief data-stale={brief?.key !== key || undefined} lang="en" tabIndex={0}>{brief ? brief.prompt : t("fk.loading")}</pre>
      )}
      {brief && !error && <p className="fk-hint">{brief.size} px</p>}
    </Field>
  );
}

function DesignScreen({ client, catalog }: { client: StarshipClient; catalog: Catalog }) {
  const locale = useLocale();
  const state = foundry.use((value) => value);
  const { faction, type: shipType, group, classes, view, extra, count, seed, sending, error, fleet } = state;
  const widths = useMemo(() => ladder(catalog.classes), [catalog]);
  const problem = requestProblem({ faction, classes, view, extra, seed });
  const total = classes.length * count;
  const factionItem = catalog.factions.find((item) => item.id === faction);
  const viewItem = catalog.views.find((item) => item.id === view);

  const allowed = useMemo(() => allowedClasses(catalog, shipType), [catalog, shipType]);
  const typeItem = typeOf(catalog, shipType);
  const factions = group === "all" ? catalog.factions : catalog.factions.filter((item) => item.group === group);
  const groups = GROUPS.filter((name) => catalog.factions.some((item) => item.group === name));
  const pickGroup = (next: string) => foundry.set((value) => ({
    group: next,
    faction: next === "all" || catalog.factions.some((item) => item.id === value.faction && item.group === next) ? value.faction : catalog.factions.find((item) => item.group === next)?.id ?? value.faction,
  }));
  const pickType = (id: string) => foundry.set((value) => {
    const next = typeOf(catalog, id);
    const usable = allowedClasses(catalog, id).map((item) => item.id);
    const kept = value.classes.filter((name) => usable.includes(name));
    return { type: id, classes: kept.length ? kept : usable, view: next && catalog.views.some((item) => item.id === next.default_view) ? next.default_view : value.view };
  });
  const toggle = (id: string) => foundry.set({ classes: allowed.map((item) => item.id).filter((item) => (item === id ? !classes.includes(id) : classes.includes(item))) });
  async function submit() {
    if (problem || sending) return;
    if (fleet && !(await confirmDialog({ title: t("starship.replace.title"), body: t("starship.replace.body"), confirmLabel: t("starship.generate"), tone: "primary" }))) return;
    const seedValue = parseSeed(seed);
    const request: FleetRequest = { faction, ...(shipType !== DEFAULT_TYPE ? { type: shipType } : {}), classes, view, count, ...(typeof seedValue === "number" ? { seed: seedValue } : {}), ...(extra.trim() ? { extra: extra.trim() } : {}) };
    foundry.set({ sending: true, error: null });
    try {
      const result = await client.fleet(request);
      client.watch(result.jobs.map((job) => job.job_id));
      foundry.set({
        sending: false, screen: "fleet", ship: null, excluded: [], retrying: [], exported: null, exportError: null,
        fleet: { batchId: result.batch_id, faction, type: shipType, view, extra: request.extra ?? "", seed: request.seed, jobs: result.jobs },
      });
    } catch (failure) {
      foundry.set({ sending: false, error: failure });
    }
  }

  return (
    <Stack gap={5} data-sf="design">
      <p className="sf-lead">{t("starship.lead")}</p>
      <Section title={<><Num n={1} />{t("starship.faction")}</>} hint={t("starship.faction.hint")}>
        {groups.length > 0 && <div className="sf-families" data-sf-groups>
          <Chips label={t("starship.group")} value={group} onChange={pickGroup}
            choices={[{ value: "all", label: t("starship.group.all") }, ...groups.map((name) => ({ value: name, label: t(`starship.group.${name}`) }))]} />
        </div>}
        <RadioCards label={t("starship.faction")} className="sf-factions" items={factions} value={faction} onChange={(id) => foundry.set({ faction: id })}
          render={(item) => (<>
            <Palette faction={item} />
            <b>{pick(item.label, locale, item.id)}</b>
            <span>{pick(item.doctrine, locale)}</span>
          </>)} />
      </Section>

      {catalog.types && catalog.types.length > 0 && (
        <Section title={<><Num n={2} />{t("starship.type")}</>} hint={t("starship.type.hint")}>
          <RadioCards label={t("starship.type")} className="sf-types" items={catalog.types} value={shipType} onChange={pickType}
            render={(item) => (<>
              <b>{pick(item.label, locale, item.id)}</b>
              <span>{pick(item.doctrine, locale)}</span>
            </>)} />
        </Section>
      )}

      <div className="sf-split">
        <Section title={<><Num n={catalog.types?.length ? 3 : 2} />{t("starship.classes")}</>} hint={t("starship.classes.hint")}
          action={<Row>
            <Button size="sm" variant="ghost" data-sf-classes-all disabled={classes.length === allowed.length} onClick={() => foundry.set({ classes: allowed.map((item) => item.id) })}>{t("fk.selectAll")}</Button>
            <Button size="sm" variant="ghost" data-sf-classes-none disabled={classes.length === 0} onClick={() => foundry.set({ classes: [] })}>{t("fk.selectNone")}</Button>
          </Row>}>
          <div className="sf-ladder" role="group" aria-label={t("starship.classes")}>
            {allowed.map((item: ShipClass) => {
              const on = classes.includes(item.id);
              return (
                <button type="button" key={item.id} className="sf-class" data-class={item.id} aria-pressed={on} onClick={() => toggle(item.id)}>
                  <span className="sf-check" aria-hidden="true">{on && <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="3" strokeLinecap="round" strokeLinejoin="round"><path d="M5 12.5l4.5 4.5L19 7.5" /></svg>}</span>
                  <b>{pick(item.label, locale, item.id)}</b>
                  <span className="sf-length">{lengthText(item.length_m)}</span>
                  <span className="sf-hull" aria-hidden="true">
                    <svg viewBox="0 0 100 10" preserveAspectRatio="none" style={{ width: `${Math.round(widths[item.id] * 100)}%` }}>
                      <path d="M0 1.5H68L100 5L68 8.5H0L3 5z" />
                    </svg>
                  </span>
                </button>
              );
            })}
          </div>
          {problem === "classes" && <p className="g2d-problem" role="alert" data-sf-problem>{t("starship.problem.classes")}</p>}
        </Section>

        <Stack gap={5}>
          <Section title={<><Num n={catalog.types?.length ? 4 : 3} />{t("starship.view")}</>} hint={t("starship.view.hint")}>
            <RadioCards label={t("starship.view")} className="sf-views" items={catalog.views} value={view} onChange={(id) => foundry.set({ view: id })}
              render={(item) => (<>
                <ViewGlyph view={item} />
                <b>{pick(item.label, locale, item.id)}</b>
                <span>{item.width} × {item.height}</span>
              </>)} />
          </Section>
          <Section title={<><Num n={catalog.types?.length ? 5 : 4} />{t("starship.extra")}</>}>
            <Field label={t("starship.extra.label")} hint={t("starship.extra.hint")} htmlFor="sf-extra"
              action={extra.length > MAX_EXTRA * 0.8 ? <span className="fk-hint">{extra.length} / {MAX_EXTRA}</span> : undefined}>
              <TextArea id="sf-extra" rows={2} value={extra} maxLength={MAX_EXTRA} placeholder={t("starship.extra.placeholder")}
                onChange={(event) => foundry.set({ extra: event.target.value })} />
            </Field>
            <Field label={t("starship.count")}>
              <Chips label={t("starship.count")} value={count} onChange={(value) => foundry.set({ count: value })}
                choices={Array.from({ length: MAX_COUNT }, (_, index) => ({ value: index + 1, label: t("starship.count.n", { n: index + 1 }) }))} />
            </Field>
            <ExpertOnly mark>
              <Stack data-sf-expert>
                <Field label={t("starship.seed")} hint={t("starship.seed.hint")} htmlFor="sf-seed">
                  <TextInput id="sf-seed" inputMode="numeric" value={seed} placeholder={t("fk.auto")} aria-invalid={problem === "seed" || undefined}
                    onChange={(event) => foundry.set({ seed: event.target.value })} />
                </Field>
                {problem === "seed" && <p className="g2d-problem" role="alert">{t("starship.problem.seed")}</p>}
                <BriefPreview client={client} catalog={catalog} locale={locale} />
              </Stack>
            </ExpertOnly>
            <ExpertHint items={[t("starship.brief"), t("starship.seed")]} />
          </Section>
        </Stack>
      </div>

      {error ? <ErrorNotice error={error} actions={<Button size="sm" onClick={() => void submit()}>{t("fk.retry")}</Button>} /> : null}
      <div className="sf-bar" data-sf-bar>
        <p className="sf-summary" data-sf-summary>
          {problem === "classes" ? t("starship.problem.classes") : (<>
            <b>{factionItem ? pick(factionItem.label, locale, faction) : ""}</b>
            {typeItem && shipType !== DEFAULT_TYPE && <span>{pick(typeItem.label, locale, shipType)}</span>}
            <span>{t("starship.summary", { classes: classes.length, count, total })}</span>
            <span>{viewItem ? pick(viewItem.label, locale, view) : ""}</span>
          </>)}
        </p>
        <Row>
          {fleet && <Button data-sf-to-fleet onClick={() => foundry.set({ screen: "fleet" })}>{t("starship.backToFleet")}</Button>}
          <Button variant="primary" icon="sparkle" data-sf-generate disabled={problem !== null || sending} onClick={() => void submit()}>
            {sending ? t("starship.sending") : t("starship.generate")}
          </Button>
        </Row>
      </div>
    </Stack>
  );
}

/* ── ② 艦隊 ───────────────────────────────────────────────────────────── */
function ShipTile({ client, job, state, view, name, onRetry }: {
  client: StarshipClient; job: FleetJob; state: ShipJob | null; view: ShipView | undefined; name: string; onRetry: () => void;
}) {
  const assetId = state?.view.state === "succeeded" ? state.assetIds[0] : undefined;
  const image = useShipImage(client, assetId);
  const entry = foundry.use((value) => (assetId ? value.docs[assetId] : undefined));
  const excluded = foundry.use((value) => value.excluded.includes(job.job_id));
  const retrying = foundry.use((value) => value.retrying.includes(job.job_id));
  const ratio = view ? `${view.width} / ${view.height}` : "16 / 9";
  const status = state?.view.state ?? "queued";
  const frame = { aspectRatio: ratio };

  if (assetId && !image.error) {
    return (
      <div className="sf-tile" data-sf-tile={job.job_id} data-state="succeeded" data-asset={assetId}>
        <button type="button" className="sf-ship" style={frame} data-sf-open={assetId} aria-label={t("starship.tile.open", { name })}
          onClick={() => foundry.set({ screen: "ship", ship: job.job_id })}>
          {image.url ? <img src={image.url} alt="" draggable={false} /> : <span className="fk-hint">{t("fk.loading")}</span>}
          <span className="sf-tile-cta" aria-hidden="true">{t("starship.tile.place")}</span>
        </button>
        <div className="sf-tile-foot">
          <Checkbox checked={!excluded} onChange={(checked) => foundry.set((value) => ({ excluded: checked ? value.excluded.filter((id) => id !== job.job_id) : [...value.excluded, job.job_id], exported: null }))}>
            {t("starship.tile.export")}
          </Checkbox>
          {entry && entry.doc.points.length > 0 && (
            <Badge tone={entry.saved ? "ok" : "warn"}>{t(entry.saved ? "starship.tile.points" : "starship.tile.pointsUnsaved", { n: entry.doc.points.length })}</Badge>
          )}
        </div>
      </div>
    );
  }
  const failed = status === "failed" || status === "canceled" || (status === "succeeded" && (!assetId || image.error));
  return (
    <div className="sf-tile" data-sf-tile={job.job_id} data-state={failed ? (status === "canceled" ? "canceled" : "failed") : status}>
      <div className="sf-wait" style={frame} data-failed={failed || undefined}>
        {failed ? (<>
          <p role="alert">{status === "canceled" ? t("starship.tile.canceled") : status === "failed" ? describeError(state?.view.error) : t("starship.tile.noImage")}</p>
          <Button size="sm" icon="refresh" data-sf-retry disabled={retrying} onClick={onRetry}>{t(retrying ? "starship.sending" : "starship.tile.retry")}</Button>
        </>) : (<>
          <Progress value={status === "running" ? state?.view.progress ?? null : status === "queued" || status === "waiting" ? 0 : null} tone={status === "waiting" || status === "queued" ? "wait" : undefined} />
          <p>{status === "running" ? state?.view.message || t("fk.job.running") : t(status === "waiting" ? "fk.job.waiting" : "starship.tile.queued")}</p>
        </>)}
      </div>
    </div>
  );
}

function FleetScreen({ client, catalog, fleet }: { client: StarshipClient; catalog: Catalog; fleet: Fleet }) {
  const locale = useLocale();
  useJobs(client);
  const state = foundry.use((value) => value);
  const { excluded, sizes, sheet, exporting, exportError, exported } = state;
  useEffect(() => { client.watch(fleet.jobs.map((job) => job.job_id)); }, [client, fleet]);

  const faction = catalog.factions.find((item) => item.id === fleet.faction);
  const view = catalog.views.find((item) => item.id === fleet.view);
  const jobs = fleet.jobs.map((job) => ({ job, state: client.job(job.job_id) }));
  const total = jobs.length;
  const done = jobs.filter((item) => item.state?.view.state === "succeeded").length;
  const failed = jobs.filter((item) => item.state?.view.state === "failed").length;
  const active = jobs.filter((item) => !item.state || isActiveJob(item.state.view));
  const fraction = total ? jobs.reduce((sum, item) => sum + (!item.state ? 0 : isActiveJob(item.state.view) ? item.state.view.progress ?? 0 : 1), 0) / total : 0;
  const waiting = active.find((item) => item.state?.view.wait)?.state?.view.wait;
  const groups = groupJobs(fleet.jobs, catalog.classes.map((item) => item.id));
  const className = (id: string) => pick(catalog.classes.find((item) => item.id === id)?.label, locale, id);
  const ready = jobs.filter((item) => item.state?.view.state === "succeeded" && item.state.assetIds[0]);
  const chosen = ready.filter((item) => !excluded.includes(item.job.job_id));

  async function retry(job: FleetJob) {
    foundry.set((value) => ({ retrying: [...value.retrying, job.job_id] }));
    try {
      const result = await client.fleet({ faction: fleet.faction, classes: [job.ship_class], view: fleet.view, count: 1, ...(fleet.extra ? { extra: fleet.extra } : {}) });
      const fresh = result.jobs[0];
      if (!fresh) throw { code: "starship_invalid_request" };
      client.watch([fresh.job_id]);
      foundry.set((value) => ({
        retrying: value.retrying.filter((id) => id !== job.job_id),
        fleet: value.fleet && { ...value.fleet, jobs: value.fleet.jobs.map((item) => (item.job_id === job.job_id ? { ...item, job_id: fresh.job_id } : item)) },
      }));
    } catch (failure) {
      foundry.set((value) => ({ retrying: value.retrying.filter((id) => id !== job.job_id), error: failure }));
    }
  }
  async function cancelRest() {
    await Promise.all(active.map((item) => client.cancel(item.job.job_id).catch(() => {})));
  }
  async function runExport() {
    if (!chosen.length || exporting) return;
    const items = chosen.map((item) => {
      const assetId = item.state!.assetIds[0];
      const entry = foundry.get().docs[assetId];
      return { job: item.job, asset_id: assetId, doc: entry?.doc };
    });
    const broken = items.find((item) => item.doc && validateHardpoints(item.doc).length > 0);
    if (broken) { foundry.set({ exportError: { code: "starship_hardpoints_invalid", message: "" }, exported: null }); return; }
    foundry.set({ exporting: true, exportError: null, exported: null });
    try {
      await client.export({
        items: items.map((item) => ({ asset_id: item.asset_id, ...(item.doc ? { hardpoints: item.doc } : {}) })),
        ...(sizes.length ? { sizes: sizes.map(Number).sort((a, b) => a - b) } : {}),
        ...(sheet ? { formats: ["png", "json", "sheet"] } : {}),
      });
      foundry.set({ exporting: false, exported: items.length });
    } catch (failure) {
      foundry.set({ exporting: false, exportError: failure });
    }
  }

  return (
    <Stack gap={5} data-sf="fleet">
      <div className="sf-fleet-head">
        <div>
          <h2 className="sf-title">{t("starship.fleet.title", { faction: faction ? pick(faction.label, locale, fleet.faction) : fleet.faction })}</h2>
          <p className="fk-hint">{view ? pick(view.label, locale, fleet.view) : fleet.view}{fleet.extra ? ` · ${fleet.extra}` : ""}</p>
        </div>
        {faction && <Palette faction={faction} />}
      </div>

      {active.length > 0 ? (
        <div className="sf-progress" data-sf-progress role="status">
          <Row justify="between" wrap>
            <b>{t("starship.fleet.progress", { done, total })}</b>
            <Button size="sm" data-sf-cancel onClick={() => void cancelRest()}>{t("starship.fleet.cancel")}</Button>
          </Row>
          <Progress value={fraction} />
          {waiting ? <WaitNotice wait={waiting} /> : <p className="fk-hint">{t("starship.fleet.progress.hint")}</p>}
        </div>
      ) : (
        <Notice tone={done === 0 ? "danger" : failed > 0 || done < total ? "warn" : "ok"}>
          <span data-sf-done>{done === 0 ? t("starship.fleet.none") : done < total ? t("starship.fleet.partial", { done, total }) : t("starship.fleet.done", { total })}</span>
        </Notice>
      )}
      {state.error ? <ErrorNotice error={state.error} /> : null}

      <div className="sf-families" data-sf-groups>
        {groups.map((group) => (
          <section key={group.shipClass} className="sf-group" data-sf-class={group.shipClass} aria-label={className(group.shipClass)}>
            <h3>{className(group.shipClass)} <small>{lengthText(catalog.classes.find((item) => item.id === group.shipClass)?.length_m)}</small></h3>
            {group.jobs.map((job) => (
              <ShipTile key={job.job_id} client={client} job={job} state={client.job(job.job_id)} view={view}
                name={group.jobs.length > 1 ? `${className(group.shipClass)} ${job.index + 1}` : className(group.shipClass)} onRetry={() => void retry(job)} />
            ))}
          </section>
        ))}
      </div>

      <div id="sf-export">
        <Section title={<><Num n={4} />{t("starship.export")}</>} hint={t("starship.export.hint")}>
          <ExpertOnly mark>
            <Stack data-sf-export-expert>
              <Field label={t("starship.export.sizes")} hint={t("starship.export.sizes.hint")}>
                <ToggleChips label={t("starship.export.sizes")} values={sizes} onChange={(values) => foundry.set({ sizes: values })}
                  choices={EXPORT_SIZES.map((value) => ({ value, label: `${value} px` }))} />
              </Field>
              <Switch checked={sheet} onChange={(value) => foundry.set({ sheet: value })} label={t("starship.export.sheet")} />
            </Stack>
          </ExpertOnly>
          <ExpertHint items={[t("starship.export.sizes"), t("starship.export.sheet")]} />
          {exportError ? <ErrorNotice error={exportError} actions={<Button size="sm" onClick={() => void runExport()}>{t("fk.retry")}</Button>} /> : null}
          {exported !== null && (
            <Notice tone="ok" actions={<Button size="sm" data-sf-library onClick={() => legacy.activate("library")}>{t("starship.export.library")}</Button>}>
              <span data-sf-exported>{t("starship.export.done", { n: exported })}</span>
            </Notice>
          )}
          <Row wrap>
            <Button variant="primary" icon="export" data-sf-export disabled={!chosen.length || exporting} onClick={() => void runExport()}>
              {exporting ? t("starship.export.running") : t("starship.export.run", { n: chosen.length })}
            </Button>
            <Button data-sf-redesign onClick={() => foundry.set({ screen: "design" })}>{t("starship.fleet.redesign")}</Button>
          </Row>
          {ready.length > 0 && chosen.length === 0 && <p className="g2d-problem">{t("starship.export.pick")}</p>}
        </Section>
      </div>
    </Stack>
  );
}

/* ── 画面 ─────────────────────────────────────────────────────────────── */
export function StarshipFoundry({ onClose }: { onClose: () => void }) {
  const client = useMemo(() => starshipClient(), []);
  const locale = useLocale();
  useJobs(client);
  const catalog = foundry.use((state) => state.catalog);
  const catalogError = foundry.use((state) => state.catalogError) as { code?: string } | null;
  const screen = foundry.use((state) => state.screen);
  const fleet = foundry.use((state) => state.fleet);
  const ship = foundry.use((state) => state.ship);
  const exported = foundry.use((state) => state.exported);
  useEffect(() => { if (!foundry.get().catalog) loadCatalog(client); }, [client]);

  const head = (
    <Row justify="between" wrap className="sf-head">
      <Row>
        <Button size="sm" icon="back" variant="ghost" data-sf-close onClick={onClose}>{t("starship.close")}</Button>
        <h1 className="sf-name">{t("starship.name")}</h1>
      </Row>
    </Row>
  );
  if (catalogError) {
    const missing = catalogError.code === "starship_unavailable";
    return (
      <div className="fk-stack sf" data-sf-root="error">
        {head}
        {missing
          ? <Notice tone="warn" actions={<Button size="sm" onClick={() => loadCatalog(client)}>{t("fk.retry")}</Button>}><span data-sf-unavailable>{t("starship.unavailable")}</span></Notice>
          : <ErrorNotice error={catalogError} actions={<Button size="sm" onClick={() => loadCatalog(client)}>{t("fk.retry")}</Button>} />}
      </div>
    );
  }
  if (!catalog) return <div className="fk-stack sf" data-sf-root="loading">{head}<p className="fk-hint">{t("fk.loading")}</p></div>;

  const finished = (fleet?.jobs ?? []).filter((job) => { const state = client.job(job.job_id); return state?.view.state === "succeeded" && state.assetIds[0]; });
  const shipJob = screen === "ship" && fleet ? fleet.jobs.find((job) => job.job_id === ship) : undefined;
  const shipState = shipJob ? client.job(shipJob.job_id) : null;
  const onShip = Boolean(shipJob && shipState?.assetIds[0]);
  const onFleet = !onShip && screen !== "design" && fleet !== null;
  const current = onShip ? 3 : onFleet ? (exported !== null ? 4 : 2) : 1;
  const reach = !fleet ? 1 : finished.length ? 4 : 2;
  const go = (step: number) => {
    if (step === 1) foundry.set({ screen: "design" });
    else if (step === 3 && finished.length) foundry.set({ screen: "ship", ship: finished.some((job) => job.job_id === ship) ? ship : finished[0].job_id });
    else if (fleet) {
      foundry.set({ screen: "fleet" });
      if (step === 4) requestAnimationFrame(() => document.getElementById("sf-export")?.scrollIntoView({ behavior: "smooth", block: "start" }));
    }
  };
  const shipClass = shipJob ? catalog.classes.find((item) => item.id === shipJob.ship_class) : undefined;
  return (
    <div className="fk-stack sf" data-gap="5" data-sf-root={onShip ? "ship" : onFleet ? "fleet" : "design"}>
      {head}
      <Steps current={current} reach={reach} onGo={go} />
      {onShip && shipJob && fleet
        ? <ShipEditor key={shipState!.assetIds[0]} client={client} assetId={shipState!.assetIds[0]} viewId={fleet.view} shipClass={shipClass} hints={typeOf(catalog, fleet.type)?.hardpoint_hints}
            name={pick(shipClass?.label, locale, shipJob.ship_class)} onBack={() => foundry.set({ screen: "fleet" })}
            onExport={() => { foundry.set((state) => ({ screen: "fleet", excluded: state.excluded.filter((id) => id !== shipJob.job_id) })); requestAnimationFrame(() => document.getElementById("sf-export")?.scrollIntoView({ block: "start" })); }} />
        : onFleet && fleet ? <FleetScreen client={client} catalog={catalog} fleet={fleet} />
          : <DesignScreen client={client} catalog={catalog} />}
    </div>
  );
}
