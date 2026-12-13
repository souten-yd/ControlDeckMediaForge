/* legacy/workspace.js（React を使っていない中身）が殻へ出している口。 */
import type { JobView } from "@forge/kit";
export const state: any;
export const TERMINAL: Set<string>;
export const PHASE_TEXT: Record<string, string>;
export const FAILURES: Record<string, { text: string; exit: string; action: string }>;
export function start(): Promise<boolean>;
export function rerenderAll(): void;
export function call<T = any>(method: string, params?: Record<string, unknown>): Promise<T>;
export function activate(view: string, options?: { sync?: boolean }): void;
export function setPurpose(purpose: string, options?: { persist?: boolean }): void;
export function setMode(mode: "simple" | "advanced"): void;
export function attachToJob(jobId: string): void;
export function runExit(action: string, job: any): void;
export function failure(code: string | undefined | null): { text: string; exit: string; action: string };
export function loadActivity(): Promise<void>;
export function jobById(id: string): any;
export function jobView(job: any): JobView;
export function openViewCandidateBatch(batch: any): Promise<void>;
export function cancelModelOperation(operationId: string): Promise<void>;
export function cancelStage(): void;
export function anythingInstalled(): boolean;
export function capabilityState(name: string): string;
export function hiddenCreateSettings(): string[];
export function resetHiddenCreateSettings(): void;
/** この端末へ保存する（共有シートかダウンロード）。経過は note の文に出す。 */
export function saveToDevice(assetId: string, options?: { note?: HTMLElement; name?: string }): Promise<boolean>;
/** ControlDeck のプロジェクトへ書き出す。経過は note の文に出す。 */
export function exportAsset(assetId: string, options?: { note?: HTMLElement; name?: string }): Promise<void>;
/** モデルの一覧・取得の進み具合を読み直す（設定の表と、作る画面の選択肢）。 */
export function loadModelManagement(): Promise<void>;
