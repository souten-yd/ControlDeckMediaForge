/* メカ工房 ③: 部品を継ぎ手でつないだ姿を見て、継ぎ手の位置・向き・回転の範囲と、描く順を直す。
 *
 * 継ぎ手は「受ける点（親の部品の上）」と「付く点（子の部品の上）」の組。印を押して選び、ドラッグか矢印キーで動かす（Shift で 10 px）。
 * 受ける点・付く点・向き・回転の範囲は部品に付く値（同じ部品を使うほかの機体にも効く）。付け根の角度・大きさ・手前/奥は設計図の値。
 * 印の並べ方・つまみ・一覧は艦船工廠の取り付け位置の画面と同じ作り（starship.css の .sf-* をそのまま使う）。 */
import { useRef, useState, type CSSProperties, type KeyboardEvent, type PointerEvent } from "react";
import { Badge, Button, Chips, ErrorNotice, Notice, Row, Section, Stack, Switch, t, TextInput, toast, useLocale } from "@forge/kit";
import { assemble, plugAfterShift, plugOf, signedAngle, socketAt, socketOf, updateSocket, type Assembly, type Joint } from "./mech-logic.ts";
import { commit, frameOf, redoEdit, saveAll, undoEdit, workshop } from "./mech-store";
import type { Frame, MechCatalog, MechClient } from "./mech-types.ts";
import { AssembledFigure, BackdropChips, mountName, ZoomChips, type Backdrop } from "./mech-workshop";

const KNOWN_SOCKETS = new Set(["neck", "shoulder", "shoulder_far", "hip", "hip_far", "hip_rear", "hip_rear_far", "waist", "back", "top", "tail", "mount", "elbow", "hand", "knee", "ankle"]);
export const socketName = (id: string): string => (KNOWN_SOCKETS.has(id) ? t(`mechws.socket.${id}`) : id);
const rad = (degrees: number): number => (degrees * Math.PI) / 180;

function Range({ id, label, value, min, max, unit, onChange }: { id: string; label: string; value: number; min: number; max: number; unit: string; onChange: (value: number) => void }) {
  return (
    <div className="sf-range">
      <label htmlFor={id}>{label}</label>
      <input id={id} type="range" min={min} max={max} step={1} value={value} onChange={(event) => onChange(Number(event.target.value))} />
      <output htmlFor={id}>{value}{unit}</output>
    </div>
  );
}
/** 回転の範囲の扇形（選んだ継ぎ手だけに出す）。 */
function arcPath(joint: Joint, offset: number, radius: number): string {
  if (joint.arc >= 360) return `M${joint.x - radius} ${joint.y}a${radius} ${radius} 0 1 0 ${radius * 2} 0a${radius} ${radius} 0 1 0 ${-radius * 2} 0`;
  const from = rad(joint.angle + offset - joint.arc / 2), to = rad(joint.angle + offset + joint.arc / 2);
  return `M${joint.x} ${joint.y}L${joint.x + Math.cos(from) * radius} ${joint.y + Math.sin(from) * radius}A${radius} ${radius} 0 ${joint.arc > 180 ? 1 : 0} 1 ${joint.x + Math.cos(to) * radius} ${joint.y + Math.sin(to) * radius}Z`;
}

type Mode = "socket" | "plug";
interface Drag { key: string; pointer: number; startX: number; startY: number; moved: boolean; tag: string; assembly: Assembly; plug: [number, number] }
let gesture = 0;
/** いまの状態で組み直す（ドラッグ・キーの途中でも最新の値から計算する）。 */
function fresh(): Assembly | null {
  const state = workshop.get(), frame = frameOf(state);
  return state.blueprint && frame ? assemble(state.blueprint, frame, state.parts) : null;
}
const plugPoint = (joint: Joint) => plugOf(workshop.get().parts[joint.part].segments.find((segment) => segment.id === joint.segment)!.hardpoints)!;
const socketPoint = (joint: Joint) => socketOf(workshop.get().parts[joint.parentPart].segments.find((segment) => segment.id === joint.parentSegment)!.hardpoints, joint.socket)!;

export function AssemblyScreen({ client, catalog, frame, assembly }: { client: MechClient; catalog: MechCatalog; frame: Frame; assembly: Assembly }) {
  const locale = useLocale();
  const blueprint = workshop.use((state) => state.blueprint)!;
  const saved = workshop.use((state) => state.saved);
  const canUndo = workshop.use((state) => state.undo.length > 0);
  const canRedo = workshop.use((state) => state.redo.length > 0);
  const [selected, setSelected] = useState<string | null>(null);
  const [mode, setMode] = useState<Mode>("socket");
  const [zoom, setZoom] = useState(1);
  const [backdrop, setBackdrop] = useState<Backdrop>("checker");
  const [marks, setMarks] = useState(true);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<unknown>(null);
  const stage = useRef<HTMLDivElement>(null);
  const drag = useRef<Drag | null>(null);

  const joint = assembly.joints.find((item) => item.key === selected) ?? null;
  const mountOf = (id: string) => frame.mounts.find((item) => item.id === id)!;
  /** 設計図の値を持つ取り付け口（反対側の写しは元の取り付け口）。 */
  const ownerOf = (id: string) => mountOf(id).mirror ?? id;
  const title = (item: Joint) => item.level === "mount"
    ? t("mechws.joint.mount", { child: mountName(catalog, mountOf(item.mount), locale), socket: socketName(item.socket), far: mountOf(item.mount).behind && mountOf(item.mount).mirror ? t("mechws.joint.far") : "" })
    : t("mechws.joint.segment", { child: mountName(catalog, mountOf(item.mount), locale), socket: socketName(item.socket), far: mountOf(item.mount).behind && mountOf(item.mount).mirror ? t("mechws.joint.far") : "" });
  const percent = (x: number, y: number): CSSProperties => ({ left: `${(x / assembly.width) * 100}%`, top: `${(y / assembly.height) * 100}%` });
  const toCanvas = (clientX: number, clientY: number): [number, number] => {
    const rect = stage.current!.getBoundingClientRect();
    return [((clientX - rect.left) / rect.width) * assembly.width, ((clientY - rect.top) / rect.height) * assembly.height];
  };

  /* 継ぎ手の値（部品に付く）。 */
  const setSocket = (item: Joint, patch: { x?: number; y?: number; angle?: number; arc?: number }, tag: string) =>
    commit({ part: updateSocket(workshop.get().parts[item.parentPart], item.parentSegment, item.socket, patch) }, tag);
  const setPlug = (item: Joint, patch: { x?: number; y?: number }, tag: string) =>
    commit({ part: updateSocket(workshop.get().parts[item.part], item.segment, item.plug, patch) }, tag);
  /* 設計図の値（この機体だけ）。 */
  const setMount = (mountId: string, patch: { angle?: number; scale?: number; behind?: boolean; z?: number }, tag: string) => {
    const now = workshop.get().blueprint!;
    commit({ blueprint: { ...now, mounts: { ...now.mounts, [mountId]: { ...now.mounts[mountId], ...patch } } } }, tag);
  };
  const nudge = (key: string, dx: number, dy: number) => {
    const now = fresh(), item = now?.joints.find((entry) => entry.key === key);
    if (!now || !item) return;
    if (mode === "socket") { const [x, y] = socketAt(now, item, item.x + dx, item.y + dy); setSocket(item, { x, y }, `key:${key}`); }
    else { const plug = plugPoint(item); const [x, y] = plugAfterShift(now, item, [plug.x, plug.y], dx, dy); setPlug(item, { x, y }, `key:${key}:plug`); }
  };

  const onDown = (key: string) => (event: PointerEvent<HTMLButtonElement>) => {
    if (event.button !== 0) return;
    setSelected(key);
    const now = fresh(), item = now?.joints.find((entry) => entry.key === key);
    if (!now || !item) return;
    const plug = plugPoint(item);
    gesture += 1;
    drag.current = { key, pointer: event.pointerId, startX: event.clientX, startY: event.clientY, moved: false, tag: `drag:${gesture}`, assembly: now, plug: [plug.x, plug.y] };
    event.currentTarget.setPointerCapture(event.pointerId);
  };
  const onMove = (event: PointerEvent<HTMLButtonElement>) => {
    const active = drag.current;
    if (!active || active.pointer !== event.pointerId) return;
    if (!active.moved && Math.hypot(event.clientX - active.startX, event.clientY - active.startY) < 4) return;
    active.moved = true;
    const item = active.assembly.joints.find((entry) => entry.key === active.key)!;
    if (mode === "socket") { const [x, y] = socketAt(active.assembly, item, ...toCanvas(event.clientX, event.clientY)); setSocket(item, { x, y }, active.tag); }
    else {
      // 子の部品を、指が動いた分だけずらす（押し始めの姿から測るので、丸めの誤差がたまらない）。
      const from = toCanvas(active.startX, active.startY), to = toCanvas(event.clientX, event.clientY);
      const [x, y] = plugAfterShift(active.assembly, item, active.plug, to[0] - from[0], to[1] - from[1]);
      setPlug(item, { x, y }, active.tag);
    }
  };
  const onUp = (event: PointerEvent<HTMLButtonElement>) => { if (drag.current?.pointer === event.pointerId) drag.current = null; };
  const onMarkerKey = (key: string) => (event: KeyboardEvent<HTMLButtonElement>) => {
    const step = event.shiftKey ? 10 : 1;
    const delta: Record<string, [number, number]> = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step] };
    if (!delta[event.key]) return;
    event.preventDefault();
    nudge(key, ...delta[event.key]);
  };
  const onRootKey = (event: KeyboardEvent<HTMLDivElement>) => {
    if (!(event.ctrlKey || event.metaKey) || event.key.toLowerCase() !== "z") return;
    if ((event.target as HTMLElement).closest("input, textarea, select")) return;
    event.preventDefault();
    if (event.shiftKey) redoEdit(); else undoEdit();
  };
  async function save(): Promise<boolean> {
    if (saving) return false;
    setSaving(true); setSaveError(null);
    try { await saveAll(client); setSaving(false); return true; }
    catch (failure) { setSaving(false); setSaveError(failure); return false; }
  }

  /* 描く順: 胴まわりの部品は z で前後を入れ替える。手足は「奥に描く」で胴の向こうへ回す（関節設定の描き方に合わせる）。 */
  const bodyMounts = frame.mounts.filter((mount) => !mount.mirror && assembly.placed.some((item) => item.mount === mount.id && item.layer.kind === "body"))
    .map((mount) => ({ mount, z: blueprint.mounts[mount.id]?.z ?? mount.z })).sort((a, b) => b.z - a.z);
  const limbMounts = frame.mounts.filter((mount) => !mount.mirror && assembly.placed.some((item) => item.mount === mount.id && "mount" in item.layer && item.layer.mount === mount.id));
  const swap = (index: number, other: number) => {
    const a = bodyMounts[index], b = bodyMounts[other];
    if (!a || !b) return;
    const now = workshop.get().blueprint!;
    // 同じ z どうしでも入れ替わるよう、相手の z を 1 つ越える。
    const za = b.z === a.z ? a.z + (other < index ? 1 : -1) : b.z, zb = a.z;
    commit({ blueprint: { ...now, mounts: { ...now.mounts, [a.mount.id]: { ...now.mounts[a.mount.id], z: za }, [b.mount.id]: { ...now.mounts[b.mount.id], z: zb } } } });
  };

  const owner = joint ? ownerOf(joint.mount) : "";
  const offset = joint?.level === "mount" ? blueprint.mounts[owner]?.angle ?? 0 : 0;
  const scale = joint ? Math.round((blueprint.mounts[owner]?.scale ?? frame.scale) * 100) : 0;
  const active = joint ? (mode === "socket" ? socketPoint(joint) : plugPoint(joint)) : null;
  const size = joint ? (mode === "socket" ? assembly.placed.find((item) => item.key === joint.parent)! : assembly.placed.find((item) => item.key === joint.key)!) : null;
  const reach = Math.max(28, assembly.width * 0.07);
  return (
    <div className="fk-stack sf-editor mw-assembly" data-gap="5" data-mw="assembly" onKeyDown={onRootKey}>
      <Row wrap className="sf-back">
        <h2 className="sf-title">{t("mechws.assembly.title")}</h2>
        {!saved && <Badge tone="warn">{t("starship.hp.unsaved")}</Badge>}
      </Row>
      <div className="sf-editor-grid">
        <Stack>
          <p className="fk-hint" data-mw-hint>{t(mode === "socket" ? "mechws.assembly.hint.socket" : "mechws.assembly.hint.plug")}</p>
          <div className="sf-stage-scroll" data-mw-scroll>
            <div ref={stage} className="mw-stage mw-bg" data-bg={backdrop} data-mw-stage
              style={{ width: `min(${zoom * 100}%, calc(${zoom} * var(--sf-fit) * ${(assembly.width / assembly.height).toFixed(4)}))`, aspectRatio: `${assembly.width} / ${assembly.height}` }}>
              <AssembledFigure client={client} assembly={assembly} label={t("mechws.assembly.figure")}>
                {assembly.ground !== null && <path className="mw-ground" d={`M0 ${assembly.ground}H${assembly.width}`} />}
                {marks && joint && (<g className="mw-selected">
                  <path className="sf-arc" d={arcPath(joint, offset, reach)} />
                  <path className="sf-dir-shadow" d={`M${joint.x} ${joint.y}L${joint.x + Math.cos(rad(joint.angle + offset)) * reach * 1.2} ${joint.y + Math.sin(rad(joint.angle + offset)) * reach * 1.2}`} />
                  <path className="sf-dir" d={`M${joint.x} ${joint.y}L${joint.x + Math.cos(rad(joint.angle + offset)) * reach * 1.2} ${joint.y + Math.sin(rad(joint.angle + offset)) * reach * 1.2}`} />
                </g>)}
                {marks && assembly.lights.map((light) => <circle key={`${light.key}.${light.id}`} className="mw-light" cx={light.x} cy={light.y} r={Math.max(3, light.size / 2)} />)}
              </AssembledFigure>
              {marks && assembly.joints.map((item) => (
                <button type="button" key={item.key} className="mw-joint" data-mw-joint={item.key} data-level={item.level} aria-pressed={item.key === selected} style={percent(item.x, item.y)}
                  aria-label={t("mechws.joint.aria", { name: title(item), x: Math.round(item.x), y: Math.round(item.y) })}
                  onPointerDown={onDown(item.key)} onPointerMove={onMove} onPointerUp={onUp} onPointerCancel={onUp} onKeyDown={onMarkerKey(item.key)} onClick={() => setSelected(item.key)}>
                  <i />
                </button>
              ))}
            </div>
          </div>
          <Row wrap justify="between">
            <Row wrap>
              <Button size="sm" data-mw-undo disabled={!canUndo} onClick={undoEdit}>{t("starship.hp.undo")}</Button>
              <Button size="sm" data-mw-redo disabled={!canRedo} onClick={redoEdit}>{t("starship.hp.redo")}</Button>
            </Row>
            <ZoomChips value={zoom} onChange={setZoom} steps={[1, 2, 3]} />
          </Row>
          <Row wrap justify="between">
            <BackdropChips value={backdrop} onChange={setBackdrop} />
            <Switch checked={marks} onChange={setMarks} label={t("mechws.assembly.marks")} />
          </Row>
          <p className="fk-hint sf-keys">{t("mechws.assembly.keys")}</p>
        </Stack>

        <Stack gap={5}>
          <Section title={joint ? title(joint) : t("mechws.joint.none")}>
            {joint && active && size ? (
              <Stack data-mw-selected={joint.key}>
                <div className="sf-field-row">
                  <span className="mw-label">{t("mechws.joint.mode")}</span>
                  <Chips label={t("mechws.joint.mode")} value={mode} onChange={setMode} choices={[{ value: "socket" as Mode, label: t("mechws.joint.mode.socket") }, { value: "plug" as Mode, label: t("mechws.joint.mode.plug") }]} />
                </div>
                <div className="sf-xy">
                  <label htmlFor="mw-x">X</label>
                  <TextInput id="mw-x" type="number" inputMode="numeric" min={0} max={size.width - 1} value={active.x} onChange={(event) => (mode === "socket" ? setSocket : setPlug)(joint, { x: Number(event.target.value) }, `x:${joint.key}:${mode}`)} />
                  <label htmlFor="mw-y">Y</label>
                  <TextInput id="mw-y" type="number" inputMode="numeric" min={0} max={size.height - 1} value={active.y} onChange={(event) => (mode === "socket" ? setSocket : setPlug)(joint, { y: Number(event.target.value) }, `y:${joint.key}:${mode}`)} />
                </div>
                <p className="fk-hint" data-mw-point>{t("mechws.joint.point", { x: active.x, y: active.y, width: size.width, height: size.height })}</p>
                <Range id="mw-angle" label={t("mechws.joint.angle")} value={socketPoint(joint).angle} min={0} max={359} unit="°" onChange={(value) => setSocket(joint, { angle: value }, `angle:${joint.key}`)} />
                <Range id="mw-arc" label={t("mechws.joint.arc")} value={joint.arc} min={0} max={360} unit="°" onChange={(value) => setSocket(joint, { arc: value }, `arc:${joint.key}`)} />
                {joint.level === "mount" && (<>
                  <Range id="mw-offset" label={t("mechws.joint.offset")} value={signedAngle(offset)} min={-180} max={180} unit="°" onChange={(value) => setMount(owner, { angle: value }, `offset:${owner}`)} />
                  <Range id="mw-scale" label={t("mechws.joint.scale")} value={scale} min={30} max={150} unit="%" onChange={(value) => setMount(owner, { scale: value / 100 }, `scale:${owner}`)} />
                </>)}
                <p className="fk-hint">{t("mechws.joint.hint")}</p>
              </Stack>
            ) : <p className="fk-hint">{t("mechws.joint.none.hint")}</p>}
          </Section>

          <Section title={t("mechws.joints", { n: assembly.joints.length })}>
            <ul className="sf-points" data-mw-joints>
              {assembly.joints.map((item) => (
                <li key={item.key} data-on={item.key === selected || undefined}>
                  <button type="button" className="sf-point-row mw-joint-row" data-mw-row={item.key} aria-pressed={item.key === selected} onClick={() => setSelected(item.key)}>
                    <i data-level={item.level} />
                    <b>{title(item)}</b>
                    <span>{Math.round(item.x)}, {Math.round(item.y)} · {item.arc >= 360 ? t("mechws.joint.free") : `±${Math.round(item.arc / 2)}°`}</span>
                  </button>
                </li>
              ))}
            </ul>
          </Section>

          <Section title={t("mechws.order")} hint={t("mechws.order.hint")}>
            <ul className="mw-order" data-mw-order>
              {bodyMounts.map((entry, index) => (
                <li key={entry.mount.id} data-mw-order-item={entry.mount.id}>
                  <b>{mountName(catalog, entry.mount, locale)}</b>
                  <Button size="sm" data-mw-forward disabled={index === 0} aria-label={t("mechws.order.forwardOf", { name: mountName(catalog, entry.mount, locale) })} onClick={() => swap(index, index - 1)}>{t("mechws.order.forward")}</Button>
                  <Button size="sm" data-mw-backward disabled={index === bodyMounts.length - 1} aria-label={t("mechws.order.backwardOf", { name: mountName(catalog, entry.mount, locale) })} onClick={() => swap(index, index + 1)}>{t("mechws.order.backward")}</Button>
                </li>
              ))}
            </ul>
            {limbMounts.map((mount) => (
              <Switch key={mount.id} checked={blueprint.mounts[mount.id]?.behind ?? Boolean(mount.behind)} onChange={(behind) => setMount(mount.id, { behind }, "")} label={t("mechws.order.behind", { name: mountName(catalog, mount, locale) })} />
            ))}
          </Section>

          {assembly.problems.length > 0 && (
            <Notice tone="warn">
              <span data-mw-problems>{assembly.problems.map((problem) => t(`mechws.problem.${problem.code}`, { mount: mountName(catalog, mountOf(problem.mount), locale) })).join(" ")}</span>
            </Notice>
          )}
          {saveError ? <ErrorNotice error={saveError} actions={<Button size="sm" onClick={() => void save()}>{t("fk.retry")}</Button>} /> : null}
          <Row wrap>
            <Button data-mw-save disabled={saving || saved} onClick={() => void save().then((ok) => { if (ok) toast(t("mechws.assembly.saved")); })}>
              {saving ? t("starship.hp.saving") : saved ? t("starship.hp.savedState") : t("mechws.assembly.save")}
            </Button>
            <Button variant="primary" icon="play" data-mw-to-motion disabled={saving} onClick={() => { if (saved) workshop.set({ screen: "motion" }); else void save().then((ok) => { if (ok) workshop.set({ screen: "motion" }); }); }}>{t("mechws.toMotion")}</Button>
          </Row>
        </Stack>
      </div>
    </div>
  );
}
