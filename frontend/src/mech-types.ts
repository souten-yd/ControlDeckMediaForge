/* メカ工房（Mech Workshop）の型。形の正は docs/design-mech-workshop.md（§3 部品の目録・§4 継ぎ手・§5 設計図・§7 口）。
 * 継ぎ手は艦船工廠の取り付け位置（hardpoints v1）に kind "socket" を足した形で、座標・角度の決まりは同じ
 * （部品の絵の左上が原点の px・角度は度・0 が右・時計回り）。 */
import type { Hardpoint, HardpointKind, Label, StarshipClient } from "./starship-types.ts";

export type { Label };
export type SocketRole = "plug" | "socket";
/** 継ぎ手（kind "socket"）か、艦船工廠と同じ種類の点（発光の部位は "light"）。 */
export interface MechPoint extends Omit<Hardpoint, "kind"> {
  kind: HardpointKind | "socket";
  /** plug = 親へ付く点（1 枚に 1 つ）、socket = 子を受ける点。kind が socket のときだけ。 */
  role?: SocketRole;
  /** 受けられる枠（"arm"）か、同じ部品の中の節（"leg.lower"）。 */
  accepts?: string[];
  /** 受けた子を、この部品の手前（over・既定）に描くか奥（under）に描くか。 */
  layer?: "over" | "under";
}
/** 部品の絵 1 枚分の継ぎ手（hardpoints v1 と同じ入れ物）。 */
export interface SegmentDoc { version: 1; width: number; height: number; bow: [number, number]; points: MechPoint[] }

export interface TemplateSegment { id: string; width: number; height: number; points: MechPoint[]; /** 前の節のどの継ぎ手に付くか。 */ attach?: string }
/** 目録の部品（型）。文明を掛けて生成する。 */
export interface PartTemplate { id: string; slot: string; variant?: string; family: string; label: Label; prompt?: string; segments: TemplateSegment[] }
export interface Slot { id: string; label: Label; group: "frame" | "weapon" | "special"; variants?: { id: string; label: Label }[] }
export interface Family { id: string; label: Label; doctrine: Label; prompt?: string }
export interface FrameMount {
  id: string; slot: string; z: number; variant?: string; parent?: string; socket?: string;
  /** 反対側の写し: この取り付け口は、指した取り付け口と同じ部品を使う（奥は暗く描く）。 */
  mirror?: string; behind?: boolean; required?: boolean; default?: { on: boolean; family: string };
}
export interface MotionSettings { step: number; lift: number; joint: number }
/** 機体の型（二脚・逆関節・四脚・戦車・ホバー）。どの枠をどの継ぎ手へ付けるかを決める。 */
export interface Frame {
  id: string; label: Label; doctrine: Label; prompt?: string; gait: "legs" | "chassis";
  canvas: { width: number; height: number; margin: number }; scale: number;
  root: { mount: string; socket: string; at: [number, number] };
  /** 関節設定の origin（胴の傾きの中心）にする、胴の継ぎ手。平均を取る。 */
  origin: string[];
  /** 関節設定の脚・腕になる取り付け口（歩く順）。 */
  legs: string[]; arms: string[];
  motion: MotionSettings; mounts: FrameMount[];
}
export interface Civilization { id: string; group?: string; label: Label; doctrine: Label; palette: string[]; emissive?: string }
export interface Recipe { id: string; label: Label; base: string; loras: { id: string; strength: number }[]; template: string; license: string; trial: boolean }
export interface MechCatalog {
  version: number; civilizations: Civilization[]; slots: Slot[]; families: Family[]; frames: Frame[]; parts: PartTemplate[];
  recipes?: Recipe[]; recipe_table?: { slot: string; family: string; recipe: string }[];
}

/** 作った部品（在庫の 1 件）。節ごとに絵と継ぎ手を持つ。 */
export interface PartSegment { id: string; asset_id: string; attach?: string; hardpoints: SegmentDoc }
export interface PartRecord {
  part_id: string; template: string; civilization: string; slot: string; variant?: string; family: string;
  recipe?: string; seed?: number; state: "generating" | "ready" | "failed"; job_id?: string; /** 節ごとの生成の仕事（部品 1 個 = 節の数だけ）。無ければ job_id だけ。 */ job_ids?: string[]; segments: PartSegment[]; created_at?: string;
}

export interface BlueprintMount { part: string | null; /** 付け根の角度の足し引き（度）。 */ angle?: number; scale?: number; behind?: boolean; z?: number }
/** 機体の設計図: どの部品をどの取り付け口に付けたか。 */
export interface Blueprint { version: 1; id?: string; name?: string; civilization: string; frame: string; mounts: Record<string, BlueprintMount>; motion: MotionSettings }

export interface PartsRequest { civilization: string; items: { template: string; count: number }[]; seed?: number; extra?: string; model_id?: string }
export interface PartJob { job_id: string; job_ids?: string[]; part_id: string; template: string; index: number; seed?: number }
export interface PartsResponse { batch_id: string; jobs: PartJob[] }
export interface MechBrief { prompt: string; width: number; height: number; recipe?: string }
export interface AssembleResponse { blueprint: Blueprint; rig?: unknown; problems?: { code: string; mount?: string }[] }
export interface MechExportRequest { blueprint: Blueprint; actions?: string[]; sizes?: number[]; formats?: string[] }

/** 画面が使う口（設計書 §7）。仕事の見張り・中止・絵の取り出しは艦船工廠と同じもの（既存の Jobs と assets）。 */
export interface MechClient extends Pick<StarshipClient, "watch" | "job" | "cancel" | "image" | "subscribe"> {
  catalog(): Promise<MechCatalog>;
  brief(request: { civilization: string; template: string; extra?: string }): Promise<MechBrief>;
  parts(request: PartsRequest): Promise<PartsResponse>;
  part(partId: string): Promise<PartRecord>;
  savePart(partId: string, segments: { id: string; hardpoints: SegmentDoc }[]): Promise<PartRecord>;
  inventory(filter?: { civilization?: string; slot?: string }): Promise<{ parts: PartRecord[] }>;
  assemble(blueprint: Blueprint): Promise<AssembleResponse>;
  export(request: MechExportRequest): Promise<unknown>;
}
