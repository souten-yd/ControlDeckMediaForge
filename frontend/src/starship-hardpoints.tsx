/* 艦船工廠 ③: 1 枚の艦に取り付け位置（砲塔・推進器・灯火など）を置く。
 *
 * 画像の上を押すと、選んである種類の点を置く。点は押して選び、ドラッグか矢印キーで動かす（Shift で 10 px）。
 * 向き・大きさ・射界は下のつまみで変える。取り消し・やり直しがあり、Delete で消せる。
 * 座標は画像の px（左上が原点）、角度は度（0 が右・時計回り）——設計書 §5 の形のまま持ち、検証も同じ範囲で行う。 */
import { useEffect, useRef, useState, type CSSProperties, type KeyboardEvent, type MouseEvent, type PointerEvent, type ReactNode } from "react";
import { Badge, Button, Chips, confirmDialog, ErrorNotice, IconButton, Notice, Row, Section, Select, Stack, t, TextInput, toast, useLocale } from "@forge/kit";
import {
  addPoint, emptyDoc, hasArc, kindCounts, MAX_POINTS, moveBow, pick, removePoint, SIZE_RANGE, updatePoint, validateHardpoints,
} from "./starship-logic.ts";
import { commitDoc, foundry, initDoc, markSaved, redoDoc, undoDoc, useShipImage } from "./starship-store";
import { StarshipMotionPreview } from "./starship-motion-preview";
import { KINDS, type Hardpoint, type HardpointDoc, type HardpointKind, type Label, type ShipClass, type StarshipClient } from "./starship-types.ts";

/** 種類ごとの絵（色だけに頼らず、形でも見分けられるようにする）。 */
const KIND_PATHS: Record<HardpointKind, ReactNode> = {
  turret: <><circle cx="10" cy="12" r="5" /><path d="M14.5 12H22" /></>,
  missile: <path d="M4 16.5L15 5.5l4.5-1-1 4.5L7.5 20z M4 16.5l3.5 3.5" />,
  engine: <><path d="M9 6h6l2.5 6H6.5z" /><path d="M9.5 15.5l2.5 5 2.5-5" /></>,
  light: <><circle cx="12" cy="12" r="3" /><path d="M12 3.5v3M12 17.5v3M3.5 12h3M17.5 12h3M6 6l2 2M16 16l2 2M18 6l-2 2M8 16l-2 2" /></>,
  bridge: <><path d="M5 19V10l7-5 7 5v9z" /><path d="M9 13h6" /></>,
  hangar: <><path d="M3.5 18V9.5L12 5l8.5 4.5V18" /><path d="M7.5 18v-5.5h9V18" /></>,
  shield: <path d="M12 3.5l7 2.5v5.5c0 4.5-3 7.5-7 9-4-1.5-7-4.500-7-9V6z" />,
};
export function KindIcon({ kind }: { kind: HardpointKind }) {
  return <svg className="sf-kind-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">{KIND_PATHS[kind]}</svg>;
}

const rad = (degrees: number): number => (degrees * Math.PI) / 180;
/** 向きの線の長さ（画像の px）。 */
const reach = (point: Hardpoint, doc: HardpointDoc): number => Math.max(point.size * 0.9, doc.width * 0.035);

/** 射界の扇形（選んでいる点だけに出す）。 */
function arcPath(point: Hardpoint, radius: number): string {
  const arc = point.arc ?? 0;
  if (arc >= 360) return `M${point.x - radius} ${point.y}a${radius} ${radius} 0 1 0 ${radius * 2} 0a${radius} ${radius} 0 1 0 ${-radius * 2} 0`;
  const from = rad(point.angle - arc / 2), to = rad(point.angle + arc / 2);
  const x1 = point.x + Math.cos(from) * radius, y1 = point.y + Math.sin(from) * radius;
  const x2 = point.x + Math.cos(to) * radius, y2 = point.y + Math.sin(to) * radius;
  return `M${point.x} ${point.y}L${x1} ${y1}A${radius} ${radius} 0 ${arc > 180 ? 1 : 0} 1 ${x2} ${y2}Z`;
}

function Range({ id, label, value, min, max, unit, onChange }: { id: string; label: string; value: number; min: number; max: number; unit: string; onChange: (value: number) => void }) {
  return (
    <div className="sf-range">
      <label htmlFor={id}>{label}</label>
      <input id={id} type="range" min={min} max={max} step={1} value={value} onChange={(event) => onChange(Number(event.target.value))} />
      <output htmlFor={id}>{value}{unit}</output>
    </div>
  );
}

type Selection = { type: "point"; id: string } | { type: "bow" } | null;
interface Drag { target: "bow" | string; pointer: number; startX: number; startY: number; moved: boolean; tag: string }
let gesture = 0;

export function ShipEditor({ client, assetId, viewId, shipClass, hints, name, onBack, onExport }: {
  client: StarshipClient; assetId: string; viewId: string; shipClass: ShipClass | undefined; hints?: Partial<Record<HardpointKind, Label>>; name: string; onBack: () => void; onExport: () => void;
}) {
  const locale = useLocale();
  const image = useShipImage(client, assetId);
  const entry = foundry.use((state) => state.docs[assetId]);
  const [kind, setKind] = useState<HardpointKind>("turret");
  const [selection, setSelection] = useState<Selection>(null);
  const [zoom, setZoom] = useState(1);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<unknown>(null);
  const stage = useRef<HTMLDivElement>(null);
  const drag = useRef<Drag | null>(null);
  const focusPoint = useRef<string | null>(null);
  const pressAt = useRef<[number, number] | null>(null);

  const doc = entry?.doc;
  const selected = doc && selection?.type === "point" ? doc.points.find((point) => point.id === selection.id) ?? null : null;
  // 置いた・種類を変えた直後は、その点へフォーカスを移す（すぐ矢印キーで動かせる）。
  useEffect(() => {
    if (!focusPoint.current) return;
    stage.current?.querySelector<HTMLElement>(`[data-point="${CSS.escape(focusPoint.current)}"]`)?.focus({ preventScroll: true });
    focusPoint.current = null;
  });

  if (image.error) return <Stack><BackRow onBack={onBack} name={name} /><ErrorNotice error={image.error} /></Stack>;
  if (!image.url) return <Stack><BackRow onBack={onBack} name={name} /><p className="fk-hint">{t("fk.loading")}</p></Stack>;
  if (!doc) {
    // 絵の本当の大きさを取り付け位置の基準にする（カタログの大きさと違っていても、絵に合わせる）。
    return (
      <Stack>
        <BackRow onBack={onBack} name={name} />
        <img className="sf-probe" src={image.url} alt="" onLoad={(event) => initDoc(assetId, emptyDoc(viewId, event.currentTarget.naturalWidth, event.currentTarget.naturalHeight))} />
      </Stack>
    );
  }

  const full = doc.points.length >= MAX_POINTS;
  const problems = validateHardpoints(doc);
  const counts = kindCounts(doc);
  const percent = (x: number, y: number): CSSProperties => ({ left: `${(x / doc.width) * 100}%`, top: `${(y / doc.height) * 100}%` });
  const toImage = (clientX: number, clientY: number): [number, number] => {
    const rect = stage.current!.getBoundingClientRect();
    return [((clientX - rect.left) / rect.width) * doc.width, ((clientY - rect.top) / rect.height) * doc.height];
  };
  const place = (x: number, y: number) => {
    const result = addPoint(doc, kind, x, y);
    if (!result.id) { toast(t("starship.hp.full", { max: MAX_POINTS }), "danger"); return; }
    commitDoc(assetId, result.doc);
    setSelection({ type: "point", id: result.id });
    focusPoint.current = result.id;
  };
  const onStageClick = (event: MouseEvent<HTMLDivElement>) => {
    if ((event.target as HTMLElement).closest("[data-point], [data-bow]")) return;
    // 押した所から離れて放したとき（絵を送ろうとして引きずった）は置かない。
    const down = pressAt.current;
    if (down && Math.hypot(event.clientX - down[0], event.clientY - down[1]) > 8) return;
    place(...toImage(event.clientX, event.clientY));
  };
  const remove = (id: string) => {
    commitDoc(assetId, removePoint(doc, id));
    if (selection?.type === "point" && selection.id === id) setSelection(null);
  };
  const change = (id: string, patch: Partial<Omit<Hardpoint, "id">>, tag: string) => {
    const next = updatePoint(doc, id, patch);
    commitDoc(assetId, next, tag);
    if (patch.kind) {
      // 種類を変えると id も変わる（t1 → e1）。選択を付け替える。
      const index = doc.points.findIndex((point) => point.id === id);
      const fresh = next.points[index]?.id;
      if (fresh) { setSelection({ type: "point", id: fresh }); focusPoint.current = fresh; }
    }
  };

  /* ドラッグ: 押した点を掴み、少し動いたら移動を始める。1 回のドラッグは 1 回の取り消しになる。 */
  const onDown = (target: "bow" | string) => (event: PointerEvent<HTMLButtonElement>) => {
    if (event.button !== 0) return;
    setSelection(target === "bow" ? { type: "bow" } : { type: "point", id: target });
    gesture += 1;
    drag.current = { target, pointer: event.pointerId, startX: event.clientX, startY: event.clientY, moved: false, tag: `drag:${gesture}` };
    event.currentTarget.setPointerCapture(event.pointerId);
  };
  const onMove = (event: PointerEvent<HTMLButtonElement>) => {
    const active = drag.current;
    if (!active || active.pointer !== event.pointerId) return;
    if (!active.moved && Math.hypot(event.clientX - active.startX, event.clientY - active.startY) < 4) return;
    active.moved = true;
    const [x, y] = toImage(event.clientX, event.clientY);
    const current = foundry.get().docs[assetId]?.doc ?? doc;
    commitDoc(assetId, active.target === "bow" ? moveBow(current, x, y) : updatePoint(current, active.target, { x, y }), active.tag);
  };
  const onUp = (event: PointerEvent<HTMLButtonElement>) => {
    if (drag.current?.pointer === event.pointerId) drag.current = null;
  };
  const onMarkerKey = (target: "bow" | string) => (event: KeyboardEvent<HTMLButtonElement>) => {
    const step = event.shiftKey ? 10 : 1;
    const delta: Record<string, [number, number]> = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step] };
    if (delta[event.key]) {
      event.preventDefault();
      const [dx, dy] = delta[event.key];
      if (target === "bow") commitDoc(assetId, moveBow(doc, doc.bow[0] + dx, doc.bow[1] + dy), "key:bow");
      else {
        const point = doc.points.find((item) => item.id === target);
        if (point) commitDoc(assetId, updatePoint(doc, target, { x: point.x + dx, y: point.y + dy }), `key:${target}`);
      }
    } else if ((event.key === "Delete" || event.key === "Backspace") && target !== "bow") {
      event.preventDefault();
      remove(target);
    }
  };
  const onRootKey = (event: KeyboardEvent<HTMLDivElement>) => {
    if (!(event.ctrlKey || event.metaKey) || event.key.toLowerCase() !== "z") return;
    if ((event.target as HTMLElement).closest("input, textarea, select")) return;
    event.preventDefault();
    if (event.shiftKey) redoDoc(assetId); else undoDoc(assetId);
  };

  async function save(): Promise<boolean> {
    const sent = foundry.get().docs[assetId]?.doc;
    if (!sent || saving) return false;
    if (validateHardpoints(sent).length) return false;
    setSaving(true); setSaveError(null);
    try {
      const stored = await client.saveHardpoints(assetId, sent);
      markSaved(assetId, sent, stored && Array.isArray((stored as HardpointDoc).points) && validateHardpoints(stored).length === 0 ? stored : null);
      setSaving(false);
      return true;
    } catch (failure) {
      setSaving(false); setSaveError(failure);
      return false;
    }
  }
  async function clearAll() {
    if (!doc || !doc.points.length) return;
    if (!(await confirmDialog({ title: t("starship.hp.clear.title"), body: t("starship.hp.clear.body"), confirmLabel: t("starship.hp.clear"), tone: "danger" }))) return;
    commitDoc(assetId, { ...doc, points: [] });
    setSelection(null);
  }

  const recommended = shipClass?.hardpoints ?? {};
  return (
    <div className="fk-stack sf-editor" data-gap="5" data-sf="ship" data-asset={assetId} onKeyDown={onRootKey}>
      <BackRow onBack={onBack} name={name}>
        {!entry.saved && <Badge tone="warn">{t("starship.hp.unsaved")}</Badge>}
      </BackRow>
      <div className="sf-editor-grid">
        <Stack>
          <div className="sf-kinds" role="radiogroup" aria-label={t("starship.hp.kind")}>
            {KINDS.map((item) => (
              <button type="button" role="radio" key={item} className="sf-kind" data-kind={item} data-sf-kind={item} aria-checked={kind === item} onClick={() => setKind(item)}>
                <i><KindIcon kind={item} /></i>{t(`starship.kind.${item}`)}
              </button>
            ))}
          </div>
          <p className="fk-hint" data-sf-hint>{full ? t("starship.hp.full", { max: MAX_POINTS }) : t("starship.hp.hint", { kind: t(`starship.kind.${kind}`) })}</p>
          {hints?.[kind] && <p className="fk-hint" data-sf-type-hint>{pick(hints[kind], locale, "")}</p>}
          <div className="sf-stage-scroll" data-sf-scroll>
            <div ref={stage} className="sf-stage" data-sf-stage data-kind={kind} style={{ width: `min(${zoom * 100}%, calc(${zoom} * var(--sf-fit) * ${(doc.width / doc.height).toFixed(4)}))`, aspectRatio: `${doc.width} / ${doc.height}` }} onClick={onStageClick}
              onPointerDown={(event) => { pressAt.current = [event.clientX, event.clientY]; }}>
              <img src={image.url} alt={t("starship.hp.imageAlt", { name })} draggable={false} />
              <svg className="sf-overlay" viewBox={`0 0 ${doc.width} ${doc.height}`} aria-hidden="true">
                <path className="sf-axis" d={`M${doc.width / 2} ${doc.height / 2}L${doc.bow[0]} ${doc.bow[1]}`} />
                {doc.points.map((point) => {
                  const length = reach(point, doc), on = selected?.id === point.id;
                  return (
                    <g key={point.id} data-kind={point.kind} data-on={on || undefined}>
                      {on && hasArc(point.kind) && <path className="sf-arc" d={arcPath(point, length * 1.5)} />}
                      {on && <circle className="sf-size" cx={point.x} cy={point.y} r={point.size / 2} />}
                      <path className="sf-dir-shadow" d={`M${point.x} ${point.y}L${point.x + Math.cos(rad(point.angle)) * length} ${point.y + Math.sin(rad(point.angle)) * length}`} />
                      <path className="sf-dir" d={`M${point.x} ${point.y}L${point.x + Math.cos(rad(point.angle)) * length} ${point.y + Math.sin(rad(point.angle)) * length}`} />
                    </g>
                  );
                })}
              </svg>
              <button type="button" className="sf-bow" data-bow aria-pressed={selection?.type === "bow"} style={percent(doc.bow[0], doc.bow[1])}
                aria-label={t("starship.hp.bow.aria", { x: doc.bow[0], y: doc.bow[1] })} title={t("starship.hp.bow")}
                onPointerDown={onDown("bow")} onPointerMove={onMove} onPointerUp={onUp} onPointerCancel={onUp} onKeyDown={onMarkerKey("bow")}>
                <i>{t("starship.hp.bow")}</i>
              </button>
              {doc.points.map((point) => (
                <button type="button" key={point.id} className="sf-point" data-point={point.id} data-kind={point.kind} aria-pressed={selected?.id === point.id}
                  style={percent(point.x, point.y)} aria-label={t("starship.hp.point.aria", { kind: t(`starship.kind.${point.kind}`), id: point.id, x: point.x, y: point.y })}
                  onPointerDown={onDown(point.id)} onPointerMove={onMove} onPointerUp={onUp} onPointerCancel={onUp} onKeyDown={onMarkerKey(point.id)}
                  onClick={() => setSelection({ type: "point", id: point.id })}>
                  <i><KindIcon kind={point.kind} /></i>
                </button>
              ))}
            </div>
          </div>
          <Row wrap justify="between">
            <Row wrap>
              <Button size="sm" data-sf-undo disabled={!entry.undo.length} onClick={() => undoDoc(assetId)}>{t("starship.hp.undo")}</Button>
              <Button size="sm" data-sf-redo disabled={!entry.redo.length} onClick={() => redoDoc(assetId)}>{t("starship.hp.redo")}</Button>
              <Button size="sm" icon="plus" data-sf-add-center disabled={full} onClick={() => place(doc.width / 2, doc.height / 2)}>{t("starship.hp.addCenter")}</Button>
            </Row>
            <Row className="sf-zoom"><span>{t("starship.hp.zoom")}</span><Chips label={t("starship.hp.zoom")} value={zoom} onChange={setZoom} choices={[1, 2, 3].map((value) => ({ value, label: `${value}×` }))} /></Row>
          </Row>
          <p className="fk-hint sf-keys">{t("starship.hp.keys")}</p>
          <StarshipMotionPreview doc={doc} image={image.url} />
        </Stack>

        <Stack gap={5}>
          <Section title={selected ? t("starship.hp.selected", { kind: t(`starship.kind.${selected.kind}`), id: selected.id }) : selection?.type === "bow" ? t("starship.hp.bow") : t("starship.hp.none")}
            action={selected ? <Button size="sm" variant="danger" icon="trash" data-sf-delete onClick={() => remove(selected.id)}>{t("fk.delete")}</Button> : undefined}>
            {selected ? (
              <Stack data-sf-selected={selected.id}>
                <div className="sf-field-row">
                  <label htmlFor="sf-point-kind">{t("starship.hp.kind.change")}</label>
                  <Select id="sf-point-kind" value={selected.kind} onChange={(value) => change(selected.id, { kind: value }, "")}
                    options={KINDS.map((item) => ({ value: item, label: t(`starship.kind.${item}`) }))} />
                </div>
                <Range id="sf-angle" label={t("starship.hp.angle")} value={selected.angle} min={0} max={359} unit="°" onChange={(value) => change(selected.id, { angle: value }, `angle:${selected.id}`)} />
                <Range id="sf-size" label={t("starship.hp.size")} value={selected.size} min={SIZE_RANGE[0]} max={SIZE_RANGE[1]} unit=" px" onChange={(value) => change(selected.id, { size: value }, `size:${selected.id}`)} />
                {hasArc(selected.kind) && <Range id="sf-arc" label={t("starship.hp.arc")} value={selected.arc ?? 0} min={0} max={360} unit="°" onChange={(value) => change(selected.id, { arc: value }, `arc:${selected.id}`)} />}
                <div className="sf-xy">
                  <label htmlFor="sf-x">X</label>
                  <TextInput id="sf-x" type="number" inputMode="numeric" min={0} max={doc.width - 1} value={selected.x} onChange={(event) => change(selected.id, { x: Number(event.target.value) }, `x:${selected.id}`)} />
                  <label htmlFor="sf-y">Y</label>
                  <TextInput id="sf-y" type="number" inputMode="numeric" min={0} max={doc.height - 1} value={selected.y} onChange={(event) => change(selected.id, { y: Number(event.target.value) }, `y:${selected.id}`)} />
                </div>
                <p className="fk-hint">{t("starship.hp.angle.hint")}</p>
              </Stack>
            ) : <p className="fk-hint">{selection?.type === "bow" ? t("starship.hp.bow.hint") : t("starship.hp.none.hint")}</p>}
          </Section>

          <Section title={t("starship.hp.list", { n: doc.points.length, max: MAX_POINTS })}
            action={doc.points.length > 0 ? <Button size="sm" variant="ghost" data-sf-clear onClick={() => void clearAll()}>{t("starship.hp.clear")}</Button> : undefined}>
            <div className="sf-counts" data-sf-counts>
              {KINDS.filter((item) => counts[item] > 0 || recommended[item]).map((item) => {
                const range = recommended[item];
                return (
                  <span key={item} className="sf-count" data-kind={item} data-short={range && counts[item] < range[0] ? true : undefined}>
                    <i><KindIcon kind={item} /></i>{t(`starship.kind.${item}`)} <b>{counts[item]}</b>
                    {range && <small>{t("starship.hp.recommended", { low: range[0], high: range[1] })}</small>}
                  </span>
                );
              })}
            </div>
            {doc.points.length === 0 ? <p className="fk-hint">{t("starship.hp.empty")}</p> : (
              <ul className="sf-points" data-sf-points>
                {doc.points.map((point) => (
                  <li key={point.id} data-on={selected?.id === point.id || undefined}>
                    <button type="button" className="sf-point-row" data-sf-row={point.id} data-kind={point.kind} aria-pressed={selected?.id === point.id} onClick={() => setSelection({ type: "point", id: point.id })}>
                      <i><KindIcon kind={point.kind} /></i>
                      <b>{t(`starship.kind.${point.kind}`)} {point.id}</b>
                      <span>{point.x}, {point.y} · {point.angle}°</span>
                    </button>
                    <IconButton label={t("starship.hp.delete", { id: point.id })} icon="trash" data-sf-row-delete={point.id} onClick={() => remove(point.id)} />
                  </li>
                ))}
              </ul>
            )}
          </Section>

          {problems.length > 0 && <Notice tone="danger"><span data-sf-problems>{t("starship.hp.invalid")}</span></Notice>}
          {saveError ? <ErrorNotice error={saveError} actions={<Button size="sm" onClick={() => void save()}>{t("fk.retry")}</Button>} /> : null}
          <Row wrap>
            <Button variant="primary" data-sf-save disabled={saving || entry.saved || problems.length > 0} onClick={() => void save().then((ok) => { if (ok) toast(t("starship.hp.saved")); })}>
              {saving ? t("starship.hp.saving") : entry.saved ? t("starship.hp.savedState") : t("starship.hp.save")}
            </Button>
            <Button icon="export" data-sf-to-export disabled={saving || problems.length > 0}
              onClick={() => { if (entry.saved) onExport(); else void save().then((ok) => { if (ok) onExport(); }); }}>{t("starship.hp.toExport")}</Button>
          </Row>
        </Stack>
      </div>
    </div>
  );
}

function BackRow({ onBack, name, children }: { onBack: () => void; name: string; children?: ReactNode }) {
  return (
    <Row wrap className="sf-back">
      <Button size="sm" icon="back" data-sf-back onClick={onBack}>{t("starship.hp.back")}</Button>
      <h2 className="sf-title">{t("starship.hp.title", { name })}</h2>
      {children}
    </Row>
  );
}
