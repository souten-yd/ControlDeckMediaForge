/* 艦船工廠の状態。画面を離れても（ライブラリ・状況へ移っても）入力・艦隊・置いた取り付け位置を保つため、React の外に置く。
 * iframe の中では localStorage を使えないので、覚えているのは開いている間だけ（保存した取り付け位置はサーバーにある）。 */
import { useEffect, useState } from "react";
import { createStore } from "@forge/kit";
import type { Catalog, FleetJob, HardpointDoc, StarshipClient } from "./starship-types.ts";

/** 取り付け位置 1 枚分。undo / redo は編集の前の姿を持つ。tag と at は、続けた同じ操作（スライダー・矢印キー）を 1 回の取り消しにまとめるため。 */
export interface DocEntry { doc: HardpointDoc; saved: boolean; undo: HardpointDoc[]; redo: HardpointDoc[]; tag: string; at: number }
export interface Fleet { batchId: string; faction: string; type: string; view: string; extra: string; seed?: number; jobs: FleetJob[] }
export interface Foundry {
  open: boolean;
  catalog: Catalog | null; catalogError: unknown;
  faction: string; type: string; group: string; classes: string[]; view: string; extra: string; count: number; seed: string;
  screen: "design" | "fleet" | "ship";
  fleet: Fleet | null; sending: boolean; error: unknown;
  /** 取り付け位置を開いている艦（仕事の id）。 */
  ship: string | null;
  /** 取り付け位置（素材の id ごと）。 */
  docs: Record<string, DocEntry>;
  /** 書き出しから外した艦（仕事の id）。 */
  excluded: string[];
  retrying: string[];
  sizes: string[]; sheet: boolean;
  exporting: boolean; exportError: unknown;
  /** 書き出しが済んだ艦の数（まだなら null）。 */
  exported: number | null;
}
export const foundry = createStore<Foundry>({
  open: false, catalog: null, catalogError: null,
  faction: "", type: "space_warship", group: "all", classes: [], view: "", extra: "", count: 1, seed: "",
  screen: "design", fleet: null, sending: false, error: null, ship: null, docs: {}, excluded: [], retrying: [],
  sizes: [], sheet: false, exporting: false, exportError: null, exported: null,
});

const UNDO_LIMIT = 100;
const MERGE_MS = 900;
const setEntry = (assetId: string, entry: DocEntry): void => foundry.set((state) => ({ docs: { ...state.docs, [assetId]: entry }, exported: null }));

/** 初めて開いた絵の取り付け位置を用意する。 */
export function initDoc(assetId: string, doc: HardpointDoc): void {
  if (!foundry.get().docs[assetId]) foundry.set((state) => ({ docs: { ...state.docs, [assetId]: { doc, saved: true, undo: [], redo: [], tag: "", at: 0 } } }));
}
/** 編集を 1 つ確定する。同じ tag の操作が続いている間は、取り消しの 1 回分にまとめる。 */
export function commitDoc(assetId: string, next: HardpointDoc, tag = ""): void {
  const entry = foundry.get().docs[assetId];
  if (!entry || next === entry.doc) return;
  const now = Date.now();
  const merge = tag !== "" && tag === entry.tag && now - entry.at < MERGE_MS;
  setEntry(assetId, { doc: next, saved: false, undo: merge ? entry.undo : [...entry.undo, entry.doc].slice(-UNDO_LIMIT), redo: [], tag, at: now });
}
export function undoDoc(assetId: string): void {
  const entry = foundry.get().docs[assetId];
  if (!entry || !entry.undo.length) return;
  setEntry(assetId, { doc: entry.undo[entry.undo.length - 1], saved: false, undo: entry.undo.slice(0, -1), redo: [...entry.redo, entry.doc], tag: "", at: 0 });
}
export function redoDoc(assetId: string): void {
  const entry = foundry.get().docs[assetId];
  if (!entry || !entry.redo.length) return;
  setEntry(assetId, { doc: entry.redo[entry.redo.length - 1], saved: false, undo: [...entry.undo, entry.doc], redo: entry.redo.slice(0, -1), tag: "", at: 0 });
}
/** サーバーが保存した（正規化した）形に置き換える。その間に利用者が先へ進めていたら、未保存のままにする。 */
export function markSaved(assetId: string, sent: HardpointDoc, stored: HardpointDoc | null): void {
  const entry = foundry.get().docs[assetId];
  if (!entry) return;
  if (entry.doc !== sent) return;
  foundry.set((state) => ({ docs: { ...state.docs, [assetId]: { ...entry, doc: stored ?? sent, saved: true, tag: "", at: 0 } } }));
}

/** 素材の絵（data URL）。読めなければ error。 */
export function useShipImage(client: StarshipClient, assetId: string | undefined): { url: string | null; error: unknown } {
  const [state, setState] = useState<{ id: string; url: string | null; error: unknown }>({ id: "", url: null, error: null });
  useEffect(() => {
    if (!assetId) return;
    let alive = true;
    client.image(assetId).then((url) => { if (alive) setState({ id: assetId, url, error: null }); }, (error) => { if (alive) setState({ id: assetId, url: null, error }); });
    return () => { alive = false; };
  }, [client, assetId]);
  return state.id === assetId ? state : { url: null, error: null };
}
