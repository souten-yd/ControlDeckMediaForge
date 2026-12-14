/* 艦船工廠（Starship Foundry）の型。形の正は docs/design-starship-foundry.md の §3（カタログ）・§4（HTTP）・§5（取り付け位置）。 */
import type { JobView } from "@forge/kit";

export interface Label { ja?: string; en?: string }
export const KINDS = ["turret", "missile", "engine", "light", "bridge", "hangar", "shield"] as const;
export type HardpointKind = typeof KINDS[number];

export type FactionGroup = "human" | "future" | "ancient" | "alien";
export const GROUPS: FactionGroup[] = ["human", "future", "ancient", "alien"];
export const DEFAULT_TYPE = "space_warship";
export interface Faction { id: string; group?: FactionGroup; label: Label; doctrine: Label; prompt?: string; palette: string[]; emissive?: string }
export interface ShipClass {
  id: string; label: Label; prompt?: string; length_m?: number;
  /** 種類ごとの数の目安 [少, 多]。 */
  hardpoints?: Partial<Record<HardpointKind, [number, number]>>;
}
/** 艦の種類（宇宙戦闘艦・着陸艦・地上戦艦など）。艦級は種類ごとに使えるものが決まる。 */
export interface ShipType {
  id: string; label: Label; doctrine: Label; prompt?: string; classes: string[]; default_view: string;
  /** 取り付け位置の種類ごとの置き場所の目安（例: 地上物の engine は車輪・脚の位置）。 */
  hardpoint_hints?: Partial<Record<HardpointKind, Label>>;
}
export interface ShipView { id: string; label: Label; prompt?: string; width: number; height: number }
export interface Catalog { version: number; factions: Faction[]; types?: ShipType[]; classes: ShipClass[]; views: ShipView[]; common?: { prompt?: string } }

export interface BriefRequest { faction: string; type?: string; ship_class: string; view: string; extra?: string }
export interface Brief { prompt: string; width: number; height: number }
export interface FleetRequest { faction: string; type?: string; classes: string[]; view: string; count: number; seed?: number; extra?: string; model_id?: string }
export interface FleetJob { job_id: string; ship_class: string; index: number }
export interface FleetResponse { batch_id: string; jobs: FleetJob[] }

export interface Hardpoint { id: string; kind: HardpointKind; x: number; y: number; angle: number; size: number; arc?: number }
export interface HardpointDoc { version: 1; width: number; height: number; bow: [number, number]; points: Hardpoint[] }

export interface ExportItem { asset_id: string; hardpoints?: HardpointDoc }
export interface ExportRequest { items: ExportItem[]; sizes?: number[]; formats?: string[] }

/** 生成の仕事 1 件の見え方。絵は asset_ids の先頭。 */
export interface ShipJob { view: JobView; assetIds: string[] }

/** 画面が使う口。相手は §4 の HTTP（埋め込みでは同じ名前の RPC）で、試験では応答を差し替える。 */
export interface StarshipClient {
  catalog(): Promise<Catalog>;
  brief(request: BriefRequest): Promise<Brief>;
  fleet(request: FleetRequest): Promise<FleetResponse>;
  saveHardpoints(assetId: string, doc: HardpointDoc): Promise<HardpointDoc>;
  export(request: ExportRequest): Promise<unknown>;
  /** 仕事を見張り始める（何度呼んでもよい）。 */
  watch(jobIds: string[]): void;
  job(jobId: string): ShipJob | null;
  cancel(jobId: string): Promise<void>;
  /** 絵を <img src> に使える形で返す。 */
  image(assetId: string): Promise<string>;
  subscribe(listener: () => void): () => void;
}
