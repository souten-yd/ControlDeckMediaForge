/* メカ工房の状態。画面を離れても選んだ部品・組み立て・直した継ぎ手を保つため、React の外に置く（艦船工廠と同じ作り）。
 * iframe の中では localStorage を使えないので、覚えているのは開いている間だけ（保存した部品と設計図はサーバーにある）。 */
import { useEffect } from "react";
import { createStore } from "@forge/kit";
import { defaultTemplate, emptyBlueprint, ownMounts, templatesFor } from "./mech-logic.ts";
import type { Blueprint, Frame, MechCatalog, MechClient, PartRecord } from "./mech-types.ts";

export type Screen = "design" | "parts" | "assembly" | "motion" | "export" | "inventory";
/** 取り付け口ごとの選び: 付けるか・部品の型・作った候補・ロック（まとめての作り直しから外す）。 */
export interface SlotChoice { on: boolean; template: string; candidates: string[]; locked: boolean; /** 利用者が触った枠か（型を変えたとき、触っていない枠はその型の既定に戻す）。 */ touched: boolean }
/** 取り消し・やり直しの 1 回分（設計図と、直した継ぎ手を持つ部品）。 */
interface Snapshot { blueprint: Blueprint; parts: Record<string, PartRecord> }
export interface Workshop {
  open: boolean; catalog: MechCatalog | null; catalogError: unknown;
  group: string; civilization: string; frame: string; screen: Screen; /** 在庫を閉じたときに戻る画面。 */ before: Screen;
  slots: Record<string, SlotChoice>; expanded: string | null; count: number; extra: string; seed: string;
  /** 知っている部品（この機体の候補と、在庫から読んだもの）。 */
  parts: Record<string, PartRecord>;
  blueprint: Blueprint | null;
  /** 継ぎ手を直してまだ保存していない部品。 */
  dirty: string[]; saved: boolean; undo: Snapshot[]; redo: Snapshot[]; tag: string; at: number;
  sending: boolean; error: unknown;
  inventory: string[] | null; inventoryError: unknown; stockCivilization: string; stockSlot: string;
  actions: string[]; sizes: string[]; exporting: boolean; exportError: unknown; exported: boolean;
}
export const workshop = createStore<Workshop>({
  open: false, catalog: null, catalogError: null, group: "all", civilization: "", frame: "", screen: "design", before: "design",
  slots: {}, expanded: null, count: 1, extra: "", seed: "", parts: {}, blueprint: null,
  dirty: [], saved: true, undo: [], redo: [], tag: "", at: 0, sending: false, error: null,
  inventory: null, inventoryError: null, stockCivilization: "", stockSlot: "all",
  actions: ["idle", "walk", "attack", "walkAttack"], sizes: [], exporting: false, exportError: null, exported: false,
});

export const frameOf = (state: Pick<Workshop, "catalog" | "frame">): Frame | undefined => state.catalog?.frames.find((item) => item.id === state.frame);

/** 型を選ぶ（選び直す）。同じ名前の取り付け口で、今の部品がそのまま使えるものは引き継ぐ。 */
export function chooseFrame(frameId: string): void {
  const state = workshop.get();
  const frame = state.catalog?.frames.find((item) => item.id === frameId);
  if (!state.catalog || !frame) return;
  const blueprint = emptyBlueprint(state.civilization, frame);
  const slots: Record<string, SlotChoice> = {};
  for (const mount of ownMounts(frame)) {
    const usable = new Set(templatesFor(state.catalog, mount).map((part) => part.id));
    const before = state.slots[mount.id];
    const fits = (id: string) => usable.has(state.parts[id]?.template ?? "");
    const kept = before && usable.has(before.template) && (before.touched || before.candidates.length > 0);
    slots[mount.id] = {
      on: kept ? before.on : Boolean(mount.required || mount.default?.on), template: kept ? before.template : defaultTemplate(state.catalog, mount),
      candidates: before ? before.candidates.filter(fits) : [], locked: kept ? before.locked : false, touched: kept ? before.touched : false,
    };
    const part = state.blueprint?.mounts[mount.id]?.part;
    if (part && fits(part) && slots[mount.id].on) blueprint.mounts[mount.id] = { ...state.blueprint!.mounts[mount.id] };
  }
  workshop.set({ frame: frameId, slots, blueprint, expanded: null, undo: [], redo: [], saved: true, exported: false });
}
export function chooseCivilization(id: string): void {
  workshop.set((state) => ({ civilization: id, blueprint: state.blueprint && { ...state.blueprint, civilization: id }, exported: false }));
}

const UNDO_LIMIT = 100;
const MERGE_MS = 900;
/** 組み立ての編集を 1 つ確定する。同じ tag の操作が続く間（ドラッグ・つまみ・矢印キー）は、取り消しの 1 回分にまとめる。 */
export function commit(next: { blueprint?: Blueprint; part?: PartRecord }, tag = ""): void {
  const state = workshop.get();
  if (!state.blueprint) return;
  const now = Date.now();
  const merge = tag !== "" && tag === state.tag && now - state.at < MERGE_MS;
  const snapshot: Snapshot = { blueprint: state.blueprint, parts: state.parts };
  workshop.set({
    blueprint: next.blueprint ?? state.blueprint,
    parts: next.part ? { ...state.parts, [next.part.part_id]: next.part } : state.parts,
    dirty: next.part && !state.dirty.includes(next.part.part_id) ? [...state.dirty, next.part.part_id] : state.dirty,
    undo: merge ? state.undo : [...state.undo, snapshot].slice(-UNDO_LIMIT), redo: [], tag, at: now, saved: false, exported: false,
  });
}
function travel(from: "undo" | "redo"): void {
  const state = workshop.get();
  const stack = state[from];
  if (!state.blueprint || !stack.length) return;
  const target = stack[stack.length - 1];
  const here: Snapshot = { blueprint: state.blueprint, parts: state.parts };
  // 戻した先と違う部品は、保存し直す対象に入れる（生成が進んで増えた部品は消さない）。
  const changed = Object.keys(target.parts).filter((id) => state.parts[id] && state.parts[id] !== target.parts[id] && state.parts[id].state === "ready" && target.parts[id].state === "ready");
  workshop.set({
    blueprint: target.blueprint, parts: { ...state.parts, ...Object.fromEntries(changed.map((id) => [id, target.parts[id]])) },
    dirty: [...new Set([...state.dirty, ...changed])],
    undo: from === "undo" ? stack.slice(0, -1) : [...state.undo, here], redo: from === "redo" ? stack.slice(0, -1) : [...state.redo, here],
    tag: "", at: 0, saved: false, exported: false,
  });
}
export const undoEdit = (): void => travel("undo");
export const redoEdit = (): void => travel("redo");

/** 取り付け口に部品を付ける（候補にも入れる）。 */
export function attachPart(mountId: string, partId: string): void {
  workshop.set((state) => {
    if (!state.blueprint || !state.slots[mountId]) return {};
    const slot = state.slots[mountId];
    return {
      slots: { ...state.slots, [mountId]: { ...slot, on: true, touched: true, candidates: slot.candidates.includes(partId) ? slot.candidates : [...slot.candidates, partId] } },
      blueprint: { ...state.blueprint, mounts: { ...state.blueprint.mounts, [mountId]: { ...state.blueprint.mounts[mountId], part: partId } } },
      saved: false, exported: false,
    };
  });
}
export function patchSlot(mountId: string, patch: Partial<SlotChoice>): void {
  workshop.set((state) => {
    const slot = state.slots[mountId];
    if (!slot || !state.blueprint) return {};
    const next = { ...slot, ...patch, touched: true };
    // 外した枠は設計図からも外す。付け直したら、前に選んでいた候補へ戻す。
    const part = !next.on ? null : state.blueprint.mounts[mountId]?.part ?? next.candidates[next.candidates.length - 1] ?? null;
    return { slots: { ...state.slots, [mountId]: next }, blueprint: { ...state.blueprint, mounts: { ...state.blueprint.mounts, [mountId]: { ...state.blueprint.mounts[mountId], part } } }, saved: false, exported: false };
  });
}

/** 部品の生成の仕事（節ごとに 1 件。古い記録は job_id だけ）。 */
export const jobIdsOf = (record: PartRecord): string[] => (record.job_ids?.length ? record.job_ids : record.job_id ? [record.job_id] : []);

/** 生成の仕事が全部終わった部品の記録を取りに行く（どれかが失敗・中止なら失敗として記録に残す）。 */
const fetching = new Set<string>();
export function usePartJobs(client: MechClient): void {
  useEffect(() => {
    const check = () => {
      for (const record of Object.values(workshop.get().parts)) {
        const ids = jobIdsOf(record);
        if (record.state !== "generating" || !ids.length || fetching.has(record.part_id)) continue;
        const views = ids.map((id) => client.job(id));
        if (views.some((job) => !job)) continue;
        const put = (next: PartRecord) => workshop.set((state) => ({ parts: { ...state.parts, [next.part_id]: next } }));
        if (views.some((job) => job!.view.state === "failed" || job!.view.state === "canceled")) put({ ...record, state: "failed" });
        else if (views.every((job) => job!.view.state === "succeeded")) {
          fetching.add(record.part_id);
          client.part(record.part_id).then((fresh) => put({ ...fresh, state: fresh.state === "failed" || !fresh.segments?.length ? "failed" : "ready", job_id: record.job_id, job_ids: ids }), () => put({ ...record, state: "failed" }));
        }
      }
    };
    check();
    return client.subscribe(check);
  }, [client]);
}

/** 部品の絵（data URL）。読めたものから入る。 */
const urls = createStore<{ map: Record<string, string> }>({ map: {} });
const asked = new Set<string>();
export function useImages(client: MechClient, assetIds: string[]): Record<string, string> {
  const map = urls.use((state) => state.map);
  const key = assetIds.join("|");
  useEffect(() => {
    for (const id of assetIds) {
      if (!id || asked.has(id)) continue;
      asked.add(id);
      client.image(id).then((url) => urls.set((state) => ({ map: { ...state.map, [id]: url } })), () => asked.delete(id));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [client, key]);
  return map;
}

/** 直した継ぎ手（部品ごと）と設計図を保存する。保存の間に利用者が先へ進めていたら、未保存のままにする。 */
export async function saveAll(client: MechClient): Promise<void> {
  const sent = workshop.get();
  if (!sent.blueprint) return;
  for (const id of sent.dirty) {
    const record = sent.parts[id];
    if (record?.state === "ready") await client.savePart(id, record.segments.map((segment) => ({ id: segment.id, hardpoints: segment.hardpoints })));
  }
  const stored = await client.assemble(sent.blueprint);
  workshop.set((state) => {
    const same = state.blueprint === sent.blueprint && sent.dirty.every((id) => state.parts[id] === sent.parts[id]);
    const id = stored?.blueprint?.id ?? state.blueprint?.id;
    return {
      dirty: state.dirty.filter((item) => !sent.dirty.includes(item) || state.parts[item] !== sent.parts[item]), saved: same,
      // サーバーが付けた id だけを受け取る（取り消しの履歴と同じ参照を保つため、中身は置き換えない）。
      blueprint: state.blueprint && id && state.blueprint.id !== id && same ? { ...state.blueprint, id } : state.blueprint,
    };
  });
}
