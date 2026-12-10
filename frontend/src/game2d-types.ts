/* ゲーム素材（2D）— 画面が使う形（Game2dClient）。
 *
 * 契約の正は docs/design-game-asset-authoring.md §8（media.sprite.generate / animate / postprocess / vfx）。言葉と選択肢（動作の名前・パレット・
 * 輪郭線・ディザ・出力の種類）は §8.3 に合わせてある。素材 1 つを束ねる単位（候補 → 選んだ 1 枚 → 動作ごとのシート）・一覧・コマの編集・書き出しは
 * backend の `sprites.*`（backend/mediaforge/sprite_workspace.py）が返す。結線は game2d-client.ts の `rpcClient` だけ。
 */
import type { JobView } from "@forge/kit";

/** 何を作るか。 */
export type SubjectKind = "ship" | "character" | "prop" | "effect";
export const SUBJECTS: SubjectKind[] = ["ship", "character", "prop", "effect"];

/** 動作の名前（サーバーが返す一覧にあるもの）。 */
export type ActionId = string;

export interface PaletteInfo {
  id: string;
  /** サーバーが返す名前（日本語）。英語は name_en。 */
  name: string;
  name_en?: string;
  /** "#rrggbb" の並び。 */
  colors: string[];
}

export interface ActionInfo {
  id: ActionId;
  /** 既定のコマ数とループするか（待機・歩行はループ、攻撃・爆発は 1 回）。 */
  frames: number;
  loop: boolean;
  /** どの種類で選べるか。 */
  subjects: SubjectKind[];
  /** その種類で最初から選んでおくか。 */
  preset?: boolean;
  /** 出来た絵をドット単位で動かすだけの動き（§8.3 の bob・bounce・breathe・shake・flash）。モデルも GPU も使わない。 */
  procedural?: boolean;
}

/** 手続き型のエフェクト（media.sprite.vfx の preset）。 */
export interface EffectPreset { id: string; description: string; description_en?: string }

/** 選べるものと上限。画面は数字を決め打ちしないで、ここから出す。 */
export interface Game2dOptions {
  sizes: number[];
  default_size: number;
  palettes: PaletteInfo[];
  default_palette: string;
  /** 自分のパレットの色数の上限。 */
  custom_palette_max: number;
  /** 「自動」（絵から色を選ぶ）のときの色数の選択肢と既定。 */
  auto_colors: number[];
  default_auto_colors: number;
  directions: number[];
  actions: ActionInfo[];
  candidate_counts: number[];
  default_candidates: number;
  outlines: string[];
  dithers: string[];
  /** エフェクトで選べる preset。空なら、エフェクトも説明の文から作る。 */
  effect_presets: EffectPreset[];
  /** 画面から入れられる道具（Node = エフェクトの型、SpriteKiln = 3D モデル）の状態。 */
  tools?: ToolStatus[];
  export_formats: ExportFormat[];
  export_scales: number[];
}

export interface SpriteRequest {
  subject: SubjectKind;
  description: string;
  size: number;
  /** 自動（絵から n 色を選ぶ）・同梱のパレットの名前・自分のパレット。 */
  palette: { auto: number } | { preset: string } | { colors: string[] };
  /** エフェクトで preset を選んだとき（説明は要らない）。 */
  effect_preset?: string | null;
  directions: number;
  actions: ActionId[];
  /** ここから下はエキスパート。送らなければサーバーの既定。 */
  candidates?: number;
  outline?: string;
  dither?: string;
  seed?: number | null;
  frames_per_action?: number | null;
}

/** 絵 1 枚（ライブラリの資産）。 */
export interface ImageRef { asset_id: string; width: number; height: number }

export interface Candidate { id: string; image: ImageRef }

export interface Frame {
  id: string;
  /** シートの中の左上（px）。大きさは素材の size。 */
  x: number;
  y: number;
  duration_ms: number;
  /** false は「外した」コマ（再生・書き出しに入れない。消してはいない）。 */
  enabled: boolean;
}

export interface Animation {
  action: ActionId;
  /** 0 から directions-1。 */
  direction: number;
  loop: boolean;
  sheet: ImageRef;
  frames: Frame[];
}

export type SpriteState = "generating" | "choosing" | "animating" | "ready" | "failed";

/** どこから作ったか。画面・OpenCode（エージェント）・CLI のどれで作っても同じ一覧に並ぶ。 */
export type SpriteOrigin = "workspace" | "agent" | "cli";

export interface SpriteSummary {
  id: string;
  title: string;
  subject: SubjectKind;
  size: number;
  state: SpriteState;
  origin: SpriteOrigin;
  updated_at: string;
  thumbnail: ImageRef | null;
  action_count: number;
}

export interface SpriteProject extends SpriteSummary {
  request: SpriteRequest;
  /** 効いているパレット（プリセットでも色の並びで返す）。 */
  colors: string[];
  directions: number;
  /** いま走っている仕事（候補作り・動き作り）。無ければ null。 */
  job_id: string | null;
  candidates: Candidate[];
  chosen_candidate_id: string | null;
  animations: Animation[];
  error_code?: string | null;
}

/** rgb565 は M5Stack 向けの生バイト（§8.3）。エキスパートで出す。 */
export type ExportFormat = "sheet" | "gif" | "apng" | "rgb565";
export interface ExportRequest {
  format: ExportFormat;
  /** 整数倍（最近傍）。 */
  scale: number;
  /** 空なら全部の動作。 */
  actions: ActionId[];
}
/** 書き出したファイル。asset_id があればライブラリの資産（既存のダウンロード・書き出しの道を通る）。 */
export interface ExportFile { filename: string; mime_type: string; asset_id?: string; data_url?: string }
export interface ExportResult { files: ExportFile[] }

export interface AnimationEdit {
  action: ActionId;
  direction: number;
  loop: boolean;
  frames: { id: string; duration_ms: number; enabled: boolean }[];
}

export type ToolId = "node" | "spritekiln" | "sam3" | "joyai-diffusers";
export interface ToolStatus {
  id: ToolId;
  state: "ready" | "missing" | "installing" | "failed";
  /** 入れるときの取得の大きさの目安（バイト）。 */
  bytes: number;
  phase?: string;
  message?: string;
}

export interface Game2dClient {
  /** 見本（サーバーに繋がず、その場で描いた絵で流れだけを確かめる）か。 */
  readonly demo: boolean;
  options(): Promise<Game2dOptions>;
  list(): Promise<SpriteSummary[]>;
  /** 道具の状態を取り直す。 */
  tools(): Promise<ToolStatus[]>;
  /** 道具を入れる仕事を始める。 */
  installTool(tool: ToolId): Promise<ToolStatus[]>;
  get(id: string): Promise<SpriteProject>;
  /** 候補を作る仕事を始める。 */
  create(request: SpriteRequest): Promise<SpriteProject>;
  /** 同じ設定で候補を作り直す。 */
  regenerate(id: string): Promise<SpriteProject>;
  /** 候補を 1 つ選び、選んである動作のコマを作る仕事を始める。 */
  animate(id: string, candidateId: string, actions: ActionId[]): Promise<SpriteProject>;
  /** コマの並び・外す/戻す・長さ・ループを保存する。 */
  saveAnimation(id: string, edit: AnimationEdit): Promise<SpriteProject>;
  export(id: string, request: ExportRequest): Promise<ExportResult>;
  /** 絵を data: URL で取る（埋め込みの枠は資産を直接 URL で取れない）。 */
  image(ref: ImageRef): Promise<string>;
  /** 仕事の進み具合（キットの JobCard が描ける形）。知らない id は null。 */
  job(id: string): JobView | null;
  cancel(jobId: string): Promise<void>;
  /** 仕事・素材が変わったら呼ばれる。 */
  subscribe(listener: () => void): () => void;
}
