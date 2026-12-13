import { useEffect, useRef, useState } from "react";
import {
  Badge, Button, Checkbox, Chips, confirmDialog, createStore, describeError, EmptyState, ExpertOnly, Facts, Field, formatBytes, Notice,
  Progress, Select, Sheet, t, Tabs, TextInput, toast, useLocale,
} from "@forge/kit";
import * as legacy from "./legacy/workspace.js";
import { standalone } from "./platform";

/* モデル・LoRA を探して取り込む（設定の中。普段の画面に出す）。
 *
 *   探す        配布元（Civitai / Hugging Face）を言葉で検索。URL・番号を貼っても取り込める。
 *   カード      名前・作者・土台の系統・大きさ・生成画像の商用利用・この製品での状態・起動語。
 *   取り込み    中身と条件を確かめて承諾 → 進み具合・取り消し・失敗の理由と直し方。鍵が要ると分かったらその場で入れる。
 *   入っているもの  種類ごと・系統順。使える状態・削除。LoRA は載せられる土台と強さの既定。
 *
 * 通信は legacy.call（埋め込みは /ws の RPC、単体表示は /workspace-api の HTTP）だけ。配布元へは画面から直接つながない
 * （作例の画像だけは、配布元が返した URL をそのまま <img> で読む）。鍵の値は保存のときに送るだけで、画面にも state にも残さない。 */

type Source = "civitai" | "huggingface";
type Kind = "checkpoint" | "lora" | "vae" | "embedding";
type Commercial = "allowed" | "not_allowed" | "check";

interface Recommendation { level: "recommended" | "not_recommended" | "none"; source: string; reason: string; commercial_use: Commercial }
interface Candidate {
  recommendation?: Recommendation;
  repo_id: string; display_name: string; author: string; weight_bytes: number; revision: string; base_model: string;
  model_type: string; trigger_words: string[]; nsfw: boolean; commercial_use: Commercial; preview_images: string[];
  page_url: string; license: string; usability: string; catalog_state: "installed" | "listed" | null;
}
interface Resolution {
  repo_id: string; revision: string; license: string; total_bytes: number; within_download_cap: boolean;
  usable_for_generation: boolean; asset_kind: string; base_available: boolean; warnings: string[]; source: Source;
  display_name: string; commercial_use: Commercial; base_model: string; trigger_words: string[];
  base_requirement?: "satisfied" | "dependency" | "manual" | "none" | "missing"; dependency?: Resolution;
}
interface Operation {
  id: string; model_id: string; action: "install" | "remove" | "evaluate"; state: string; bytes_total: number; bytes_done: number;
  error_code: string | null; cancel_requested: boolean;
}
interface LibraryItem {
  recommendation?: Recommendation;
  model_id: string; display_name: string; kind: string; base_model: string; family: string; trigger_words: string[];
  installed: boolean; usable: "ready" | "ready_unevaluated" | "needs_check" | "needs_base" | "stored" | "not_installed"; size_bytes: number;
  source: string; license: string; can_evaluate: boolean; license_acceptance_id: string | null; fits?: string[]; default_weight?: number;
}
interface Failure { code?: string; message?: string }

const SOURCES: Source[] = ["civitai", "huggingface"];
const KINDS: Kind[] = ["checkpoint", "lora", "vae", "embedding"];
const KIND_ORDER = ["checkpoint", "lora", "vae", "embedding", "other"];
/** 土台の系統での絞り込み（Civitai の baseModels の名前そのまま。2026-12-14 に本物の Civitai で、どれも結果が返ることを確かめた。
 *  配布元に無い名前を渡すと、失敗ではなく 0 件が返る。名前を足すときは実際に引いて確かめる）。 */
const FAMILIES: [value: string, label: string][] = [
  ["SD 1.5", "SD 1.5"], ["SDXL 1.0", "SDXL 1.0"], ["Pony", "Pony"], ["Illustrious", "Illustrious"], ["NoobAI", "NoobAI"],
  ["ZImageTurbo", "Z-Image Turbo"], ["ZImageBase", "Z-Image Base"], ["Flux.2 Klein 4B", "FLUX.2 Klein 4B"], ["Flux.2 Klein 9B", "FLUX.2 Klein 9B"],
  ["Flux.1 D", "FLUX.1 D"], ["Flux.1 S", "FLUX.1 S"], ["Qwen", "Qwen"], ["Anima", "Anima"],
];
const ACTIVE = new Set(["queued", "preflight", "downloading", "verifying", "installing", "acquiring_resource", "loading", "generating", "validating"]);
const KEY_CODES = new Set(["custom_model_access_denied", "model_gated"]);
const sourceName = (source: string): string => (source === "huggingface" ? "Hugging Face" : "Civitai");
const asSource = (value: string): Source => (value === "huggingface" ? "huggingface" : "civitai");
const kindName = (kind: string): string => t(`mimp.kind.${KIND_ORDER.includes(kind) ? kind : "other"}`);

/* ── 状態（取り込んだもの・進み具合・鍵）。画面の外（問い合わせの周期）からも書くので React の state に置かない。 ── */
interface ImportState {
  items: LibraryItem[]; ops: Operation[]; keys: Record<Source, boolean>; loaded: boolean; failed: boolean;
  /** 削除を頼んだもの。消し終えたら一覧の登録も外す。 */
  unlist: string[];
}
const store = createStore<ImportState>({ items: [], ops: [], keys: { civitai: false, huggingface: false }, loaded: false, failed: false, unlist: [] });
const isActive = (operation: Operation): boolean => ACTIVE.has(operation.state);
/** そのモデルの、いちばん新しい操作（一覧は新しい順で届く）。 */
const latestOp = (ops: Operation[], modelId: string, action?: Operation["action"]): Operation | undefined =>
  ops.find((operation) => operation.model_id === modelId && (!action || operation.action === action));

/** 検索の行は版なしの ID（civitai/<model>）。取り込んだものは版つき（civitai/<model>@<version>）で入るので、同じ model として突き合わせる。 */
const sameModel = (repoId: string, modelId: string): boolean => modelId === repoId || modelId.startsWith(`${repoId}@`);
/** 配布元のページ。Civitai の版つきの ID は、その版のページを開く。 */
function sourcePage(source: Source, repoId: string): string {
  if (source !== "civitai") return `https://huggingface.co/${repoId}`;
  const [model, version] = (repoId.split("/")[1] ?? "").split("@");
  return `https://civitai.com/models/${model}${version ? `?modelVersionId=${version}` : ""}`;
}

let timer: ReturnType<typeof setTimeout> | null = null;
let refreshing = false;
async function refresh(): Promise<void> {
  if (refreshing) return;
  refreshing = true;
  try {
    const before = store.get().ops;
    // 進み具合を先に、一覧を後に読む。同時に読むと「操作は終わったのに一覧は入る前」の組になり、そこで問い合わせが止まる。
    const operations = await legacy.call("models.operations.list");
    const library = await legacy.call("models.custom.list");
    const ops: Operation[] = operations.items ?? [];
    let items: LibraryItem[] = library.items ?? [];
    // 消し終えたものは、一覧の登録も外す（外さないと「まだ落としていない」として残り続ける）。
    const settled: string[] = [];
    for (const modelId of store.get().unlist) {
      const removal = latestOp(ops, modelId, "remove");
      if (removal && isActive(removal)) continue;
      settled.push(modelId);
      if (removal?.state !== "ready") continue;
      try { await legacy.call("models.custom.remove", { model_id: modelId }); items = items.filter((item) => item.model_id !== modelId); }
      catch { /* 既に外れている */ }
    }
    store.set((state) => ({ items, ops, loaded: true, failed: false, unlist: state.unlist.filter((id) => !settled.includes(id)) }));
    // 終わった操作があれば、設定の表と作る画面の選択肢も読み直す。
    const finished = before.some((old) => isActive(old) && !ops.some((now) => now.id === old.id && isActive(now)));
    if (finished || settled.length) void legacy.loadModelManagement().catch(() => {});
  } catch {
    store.set({ loaded: true, failed: true });
  } finally {
    refreshing = false;
    schedule();
  }
}
function schedule(): void {
  if (timer) { clearTimeout(timer); timer = null; }
  // 進んでいるものがあるあいだだけ問い合わせる（埋め込みでも単体表示でも同じ道）。
  if (store.get().ops.some(isActive)) timer = setTimeout(() => { timer = null; void refresh(); }, 1200);
}
async function loadKeys(): Promise<void> {
  try {
    const status = (await legacy.call("credentials.get")).credentials ?? {};
    store.set({ keys: { civitai: status.civitai?.configured === true, huggingface: status.huggingface?.configured === true } });
  } catch { /* 鍵の状態が読めなくても、探すことはできる */ }
}

/* ── 失敗を、理由と直し方の 1 文にする ─────────────────────────────────── */
const FAILURE_KEYS = new Set([
  "custom_model_access_denied", "model_gated", "custom_model_not_found", "custom_model_source_unreachable", "custom_model_digest_missing",
  "custom_model_family_unknown", "custom_model_type_unsupported", "custom_model_locator_invalid", "custom_model_locator_unsupported",
  "custom_model_too_large", "custom_model_limit", "custom_model_exists", "custom_model_license_not_accepted", "custom_model_revision_unresolved",
  "model_download_failed", "model_verify_failed", "insufficient_disk", "model_in_use", "model_operation_canceled", "external_model_owned",
  "lora_base_required", "lora_base_incompatible", "custom_model_metadata_invalid", "custom_model_no_weights",
]);
function failureText(failure: Failure | null | undefined, source?: string): string {
  const code = failure?.code ?? "";
  if (FAILURE_KEYS.has(code)) return t(`mimp.error.${code}`, { source: sourceName(source ?? "") });
  return describeError(failure) || t("mimp.error.unknown");
}

/* ── 鍵 ───────────────────────────────────────────────────────────────────
   値は保存のときに送るだけ。送ったら欄を空にし、画面には「設定済み」しか出さない（サーバーも値を返さない）。 */
function KeyField({ source, onSaved, prompt }: { source: Source; onSaved?: () => void; prompt?: boolean }) {
  const configured = store.use((state) => state.keys[source]);
  const [value, setValue] = useState("");
  const [problem, setProblem] = useState("");
  const [busy, setBusy] = useState(false);
  const id = `mimp-key-${source}`;
  const save = async () => {
    const token = value.trim();
    setValue("");
    if (!token) { setProblem(t("mimp.key.empty")); return; }
    setBusy(true);
    setProblem("");
    try {
      await legacy.call("credentials.set", { name: source, token });
      await loadKeys();
      onSaved?.();
    } catch (error) {
      setProblem(t((error as Failure)?.code === "credential_value_invalid" ? "mimp.key.invalid" : "mimp.key.failed"));
    } finally { setBusy(false); }
  };
  const remove = async () => {
    if (!(await confirmDialog({ title: t("mimp.key.removeTitle", { source: sourceName(source) }), confirmLabel: t("fk.delete"), tone: "danger" }))) return;
    try { await legacy.call("credentials.delete", { name: source }); await loadKeys(); }
    catch (error) { toast(describeError(error), "danger"); }
  };
  return (
    <div className="mimp-key" data-mimp-key={source} data-configured={configured}>
      <Field label={t("mimp.key.label", { source: sourceName(source) })} htmlFor={id}
        action={<Badge tone={configured ? "ok" : undefined}><span data-mimp-key-state>{t(configured ? "mimp.key.set" : "mimp.key.unset")}</span></Badge>}
        hint={t(prompt ? `mimp.key.where.${source}` : "mimp.key.hint")}>
        <form className="mimp-key-row" onSubmit={(event) => { event.preventDefault(); void save(); }}>
          <TextInput id={id} type="password" autoComplete="off" spellCheck={false} maxLength={512} value={value}
            placeholder={configured ? t("mimp.key.replace") : t("mimp.key.placeholder")} onChange={(event) => setValue(event.target.value)} />
          <Button type="submit" variant={prompt ? "primary" : "default"} disabled={busy} data-mimp-key-save>{t(prompt ? "mimp.key.saveRetry" : "fk.save")}</Button>
          {configured && !prompt && <Button variant="ghost" onClick={() => void remove()} data-mimp-key-remove>{t("fk.delete")}</Button>}
        </form>
      </Field>
      {problem && <p className="mimp-problem" role="alert">{problem}</p>}
    </div>
  );
}

/* ── 印 ───────────────────────────────────────────────────────────────── */
/** おすすめの印と理由。商用可否は別の欄（CommercialBadge）として並べる。非商用を「おすすめ」だけで出さない。 */
function RecommendationLine({ value }: { value?: Recommendation }) {
  if (!value || value.level === "none") return null;
  const good = value.level === "recommended";
  return (
    <p className="mimp-recommendation" data-mimp-recommendation={value.level}>
      <Badge tone={good ? "ok" : "warn"}>{t(good ? "mimp.reco.recommended" : "mimp.reco.not_recommended")}</Badge>
      <span>{value.reason}</span>
    </p>
  );
}
/** 商用可否。おすすめ（台帳）の値が分かっていればそれを、なければ配布元の表記を使う。 */
function effectiveCommercial(value: Commercial, recommendation?: Recommendation): Commercial {
  return recommendation && recommendation.commercial_use !== "check" ? recommendation.commercial_use : value;
}
function CommercialBadge({ value, license }: { value: Commercial; license?: string }) {
  const name = license && !/[぀-ヿ㐀-鿿]/.test(license) && license !== "unknown" ? license : "";
  const label = t(`mimp.commercial.${value}`);
  return (
    <span data-mimp-commercial={value}>
      <Badge tone={value === "allowed" ? "ok" : value === "not_allowed" ? "danger" : "warn"}>
        {value === "not_allowed" ? "⊘ " : ""}{label}{name ? ` · ${name}` : ""}
      </Badge>
    </span>
  );
}
const HAVE_KEYS = new Set(["ready", "ready_unevaluated", "needs_base", "stored"]);
const USABILITY_TONE: Record<string, "ok" | "warn" | undefined> = { ready: "ok", ready_unevaluated: "ok", needs_base: "warn", manual_base: "warn", needs_check: "warn", not_installed: "warn" };
/** have: もう入っているものの行（「取り込めば…」ではなく、いまどうなっているかを言う）。 */
function UsabilityLine({ state, base, detail, have }: { state: string; base?: string; detail?: string; have?: boolean }) {
  const key = ["ready", "ready_unevaluated", "needs_base", "manual_base", "stored", "check", "needs_check", "not_installed"].includes(state) ? state : "check";
  return (
    <p className="mimp-usability" data-mimp-usability={key}>
      <Badge tone={USABILITY_TONE[key]}>{t(`mimp.use.${key}`)}</Badge>
      <span>{detail ?? t(have && HAVE_KEYS.has(key) ? `mimp.have.${key}` : `mimp.use.${key}.detail`, { base: base || t("mimp.family.unknown") })}</span>
    </p>
  );
}
function Triggers({ words }: { words: string[] }) {
  if (!words.length) return null;
  const shown = words.slice(0, 4);
  return (
    <p className="mimp-triggers" data-mimp-triggers>
      <span className="fk-hint">{t("mimp.triggers")}</span>
      {shown.map((word) => <code key={word}>{word}</code>)}
      {words.length > shown.length && <span className="fk-hint">+{words.length - shown.length}</span>}
    </p>
  );
}
const PHASE_KEYS = new Set(["queued", "preflight", "downloading", "verifying", "installing"]);
function OperationProgress({ operation }: { operation: Operation }) {
  const known = operation.bytes_total > 0 && operation.action !== "evaluate";
  const phase = operation.cancel_requested ? "canceling" : operation.action === "remove" ? "removing"
    : operation.action === "evaluate" ? "evaluating" : PHASE_KEYS.has(operation.state) ? operation.state : "installing";
  const cancel = async () => {
    try { await legacy.call("models.operations.cancel", { operation_id: operation.id }); }
    catch (error) { toast(describeError(error), "danger"); }
    void refresh();
  };
  return (
    <div className="mimp-progress" data-mimp-progress={operation.model_id} data-phase={phase}>
      <div className="mimp-progress-head">
        <span role="status">{t(`mimp.phase.${phase}`)}</span>
        {known && <span className="fk-hint">{formatBytes(Math.min(operation.bytes_done, operation.bytes_total))} / {formatBytes(operation.bytes_total)}</span>}
      </div>
      <Progress value={known ? Math.min(1, operation.bytes_done / operation.bytes_total) : null} />
      {operation.action === "install" && !operation.cancel_requested
        && <Button variant="ghost" onClick={() => void cancel()} data-mimp-cancel>{t("mimp.cancel")}</Button>}
    </div>
  );
}

/* ── 取り込みの状況: 進んでいるもの・止まったもの（理由と直し方） ───────── */
async function retryInstall(item: LibraryItem): Promise<void> {
  try {
    await legacy.call("models.install", { model_id: item.model_id, ...(item.license_acceptance_id ? { license_acceptance: item.license_acceptance_id } : {}) });
  } catch (error) { toast(failureText(error as Failure, item.source), "danger"); }
  await refresh();
}
async function unlist(item: LibraryItem): Promise<void> {
  try { await legacy.call("models.custom.remove", { model_id: item.model_id }); }
  catch (error) { toast(failureText(error as Failure, item.source), "danger"); }
  await refresh();
  void legacy.loadModelManagement().catch(() => {});
}
function PendingRow({ item, operation }: { item: LibraryItem; operation?: Operation }) {
  const failed = operation && !isActive(operation) && operation.state !== "ready";
  const needsKey = failed && KEY_CODES.has(operation.error_code ?? "");
  const source = asSource(item.source);
  return (
    <li className="mimp-pending" data-mimp-pending={item.model_id} data-state={operation ? operation.state : "idle"}>
      <div className="mimp-pending-head">
        <b>{item.display_name}</b>
        <span className="fk-hint">{kindName(item.kind)}{item.size_bytes ? ` · ${formatBytes(item.size_bytes)}` : ""}</span>
      </div>
      {operation && isActive(operation) ? <OperationProgress operation={operation} /> : (
        <>
          <Notice tone={failed && operation.state !== "canceled" ? "danger" : "warn"}>
            <span data-mimp-reason>
              {failed ? (operation.state === "canceled" ? t("mimp.pending.canceled") : failureText({ code: operation.error_code ?? "" }, item.source)) : t("mimp.pending.idle")}
            </span>
          </Notice>
          {needsKey && <KeyField source={source} prompt onSaved={() => void retryInstall(item)} />}
          <div className="mimp-actions">
            {!needsKey && <Button variant="primary" onClick={() => void retryInstall(item)} data-mimp-retry>{t(failed && operation.state !== "canceled" ? "mimp.retry" : "mimp.resume")}</Button>}
            <Button variant="ghost" onClick={() => void unlist(item)} data-mimp-unlist>{t("mimp.unlist")}</Button>
          </div>
        </>
      )}
    </li>
  );
}
/** まだ入っていないもの（進行中・失敗・取り消し）。 */
const pendingItems = (state: ImportState): LibraryItem[] => state.items.filter((item) => !item.installed && !state.unlist.includes(item.model_id));
function Pending() {
  const state = store.use((value) => value);
  const pending = pendingItems(state);
  if (!pending.length) return null;
  return (
    <section className="mimp-block" data-mimp-pending-list aria-label={t("mimp.pending.title")}>
      <h3 className="mimp-heading">{t("mimp.pending.title")}</h3>
      <ul className="mimp-rows">
        {pending.map((item) => <PendingRow key={item.model_id} item={item} operation={latestOp(state.ops, item.model_id, "install")} />)}
      </ul>
    </section>
  );
}

/* ── 取り込む前の確認（中身・条件・土台） ─────────────────────────────── */
interface Target {
  source: Source; repo_id: string; revision: string; name: string; page_url?: string;
  /** 検索の行で分かっていた商用利用。版を指定した確認の応答にはこの項目が無い（配布元が版の応答に載せない）ので、同じ model の値として引き継ぐ。 */
  commercial_use?: Commercial;
}
function resolutionUse(resolution: Resolution): { state: string; detail?: string } {
  const base = resolution.base_model || t("mimp.family.unknown");
  if (!resolution.usable_for_generation || !resolution.base_available) return { state: "stored" };
  if (resolution.asset_kind === "lora") {
    if (resolution.base_requirement === "satisfied") return { state: "ready" };
    if (resolution.base_requirement === "dependency" && resolution.dependency) return { state: "needs_base" };
    if (resolution.base_requirement === "manual") return { state: "manual_base" };
    if (resolution.base_requirement === "none") return { state: "stored" };
    return { state: "needs_base", detail: t("mimp.use.missing", { base }) };
  }
  return { state: "ready", detail: t("mimp.use.ready.check") };
}
function ConfirmSheet({ target, onClose }: { target: Target | null; onClose: () => void }) {
  const [resolution, setResolution] = useState<Resolution | null>(null);
  const [failure, setFailure] = useState<Failure | null>(null);
  const [accepted, setAccepted] = useState(false);
  const [busy, setBusy] = useState(false);
  const sequence = useRef(0);
  const resolve = async (next: Target) => {
    const mine = ++sequence.current;
    setResolution(null); setFailure(null); setAccepted(false);
    try {
      const result = await legacy.call<Resolution>("models.custom.resolve", { source: next.source, repo_id: next.repo_id, revision: next.revision });
      if (mine === sequence.current) setResolution(result);
    } catch (error) { if (mine === sequence.current) setFailure(error as Failure); }
  };
  useEffect(() => { if (target) void resolve(target); else sequence.current += 1; }, [target]);
  if (!target) return null;
  const dependency = resolution?.dependency;
  const licenseName = (value: Resolution) => (value.source === "civitai" ? t("mimp.license.civitai") : value.license);
  const add = async () => {
    if (!resolution) return;
    setBusy(true); setFailure(null);
    try {
      await legacy.call("models.custom.add", {
        source: resolution.source, repo_id: resolution.repo_id, revision: resolution.revision,
        display_name: resolution.display_name || target.name, license_acceptance: resolution.license,
        ...(dependency ? { dependency: { repo_id: dependency.repo_id, revision: dependency.revision, display_name: dependency.display_name, license_acceptance: dependency.license } } : {}),
      });
      toast(t("mimp.started", { name: resolution.display_name || target.name }));
      onClose();
    } catch (error) { setFailure(error as Failure); }
    finally { setBusy(false); void refresh(); void legacy.loadModelManagement().catch(() => {}); }
  };
  const use = resolution ? resolutionUse(resolution) : null;
  const commercial: Commercial = resolution && resolution.commercial_use !== "check" ? resolution.commercial_use : target.commercial_use ?? resolution?.commercial_use ?? "check";
  const total = resolution ? resolution.total_bytes + (dependency?.total_bytes ?? 0) : 0;
  const needsKey = failure && KEY_CODES.has(failure.code ?? "");
  const pageUrl = target.page_url || sourcePage(target.source, resolution?.repo_id ?? target.repo_id);
  return (
    <Sheet open onClose={onClose} title={t("mimp.confirm.title")}
      footer={<>
        <Button variant="ghost" onClick={onClose} data-mimp-confirm-cancel>{t("mimp.confirm.cancel")}</Button>
        <Button variant="primary" disabled={!resolution || !resolution.within_download_cap || !accepted || busy} onClick={() => void add()} data-mimp-confirm-add>
          {t("mimp.confirm.add")}
        </Button>
      </>}>
      <div className="mimp mimp-confirm" data-mimp-confirm={target.repo_id}>
        {!resolution && !failure && <p className="fk-hint" role="status">{t("mimp.confirm.resolving")}</p>}
        {failure && <Notice tone="danger"><span data-mimp-confirm-error>{failureText(failure, target.source)}</span></Notice>}
        {needsKey && <KeyField source={target.source} prompt onSaved={() => void resolve(target)} />}
        {failure && !needsKey && !resolution && <Button onClick={() => void resolve(target)}>{t("fk.retry")}</Button>}
        {resolution && use && (
          <>
            <h3 className="mimp-confirm-name">{resolution.display_name || target.name}</h3>
            <Facts items={[
              [t("mimp.fact.source"), sourceName(resolution.source)],
              [t("mimp.fact.kind"), kindName(resolution.asset_kind)],
              [t("mimp.fact.base"), resolution.base_model || t("mimp.family.unknown")],
              [t("mimp.fact.size"), formatBytes(total)],
              [t("mimp.fact.commercial"), <CommercialBadge value={commercial} license={resolution.license} />],
            ]} />
            <UsabilityLine state={use.state} base={resolution.base_model} detail={use.detail} />
            {dependency && (
              <Notice tone="info">
                <span data-mimp-dependency>{t("mimp.confirm.dependency", { name: dependency.display_name, size: formatBytes(dependency.total_bytes), total: formatBytes(total) })}</span>
              </Notice>
            )}
            <Triggers words={resolution.trigger_words} />
            {resolution.trigger_words.length > 0 && <p className="fk-hint">{t("mimp.triggers.hint")}</p>}
            {commercial !== "allowed" && <Notice tone="warn">{t(`mimp.commercial.${commercial}.note`)}</Notice>}
            {!resolution.within_download_cap && <Notice tone="danger">{t("mimp.error.custom_model_too_large")}</Notice>}
            <ExpertOnly mark>
              <div className="mimp-detail" data-mimp-detail>
                <Facts items={[["ID", resolution.repo_id], [t("mimp.fact.revision"), resolution.revision], [t("mimp.fact.license"), resolution.license]]} />
                {resolution.warnings.map((warning) => <p key={warning} className="fk-hint">{warning}</p>)}
              </div>
            </ExpertOnly>
            <p className="mimp-terms">
              <a href={pageUrl} target="_blank" rel="noopener noreferrer" data-mimp-page>{t("mimp.confirm.page", { source: sourceName(resolution.source) })}</a>
            </p>
            {resolution.within_download_cap && (
              <Checkbox id="mimp-accept" checked={accepted} onChange={setAccepted}>
                {dependency
                  ? t("mimp.confirm.acceptBoth", { license: licenseName(resolution), base: licenseName(dependency) })
                  : t("mimp.confirm.accept", { license: licenseName(resolution) })}
              </Checkbox>
            )}
          </>
        )}
      </div>
    </Sheet>
  );
}

/* ── 探す ─────────────────────────────────────────────────────────────── */
/** 貼られたものが URL・番号・repository 名か（そうなら検索せず、そのまま取り込みの確認へ進む）。 */
export function looksLikeLocator(text: string): boolean {
  const value = text.trim();
  return /^https?:\/\//i.test(value) || /^(www\.)?(civitai\.com|huggingface\.co|hf\.co)\//i.test(value)
    || /^\d{1,12}$/.test(value) || /^[A-Za-z0-9][\w.-]*\/[A-Za-z0-9][\w.-]*$/.test(value);
}
function CandidateCard({ candidate, source, onImport }: { candidate: Candidate; source: Source; onImport: (candidate: Candidate) => void }) {
  const state = store.use((value) => value);
  const [imageFailed, setImageFailed] = useState(false);
  // 同じ model の版がいくつか入っていることもある。入っている版があれば「取り込み済み」、進んでいる版があればその進み具合を出す。
  const mine = state.items.filter((entry) => sameModel(candidate.repo_id, entry.model_id));
  const item = mine.find((entry) => entry.installed) ?? mine[0];
  const operation = state.ops.find((entry) => entry.action === "install" && sameModel(candidate.repo_id, entry.model_id));
  const installed = item ? item.installed : candidate.catalog_state === "installed";
  const listed = item ? !item.installed : candidate.catalog_state === "listed";
  const image = candidate.preview_images[0];
  return (
    <li className="mimp-card" data-mimp-card={candidate.repo_id} data-nsfw={candidate.nsfw}>
      {image && !imageFailed && (
        <div className="mimp-card-image"><img src={image} alt="" loading="lazy" referrerPolicy="no-referrer" onError={() => setImageFailed(true)} /></div>
      )}
      <div className="mimp-card-body">
        <div className="mimp-card-title">
          <b title={candidate.display_name}>{candidate.display_name || candidate.repo_id}</b>
          {candidate.author && <span className="fk-hint">{t("mimp.by", { author: candidate.author })}</span>}
        </div>
        <p className="mimp-badges">
          <Badge tone="accent">{kindName(candidate.model_type)}</Badge>
          {candidate.base_model && <span data-mimp-base><Badge>{candidate.base_model}</Badge></span>}
          {candidate.weight_bytes > 0 && <span data-mimp-size><Badge>{formatBytes(candidate.weight_bytes)}</Badge></span>}
          {candidate.nsfw && <Badge tone="warn">{t("mimp.mature")}</Badge>}
          <CommercialBadge value={effectiveCommercial(candidate.commercial_use, candidate.recommendation)} license={source === "huggingface" ? candidate.license : undefined} />
        </p>
        <RecommendationLine value={candidate.recommendation} />
        <UsabilityLine state={candidate.usability} base={candidate.base_model} />
        <Triggers words={candidate.trigger_words} />
        <div className="mimp-card-action">
          {operation && isActive(operation) ? <OperationProgress operation={operation} />
            : installed ? <Badge tone="ok"><span data-mimp-installed>{t("mimp.installed")}</span></Badge>
            : listed ? <span className="fk-hint" data-mimp-listed>{t("mimp.listed")}</span>
            : <Button variant="primary" block onClick={() => onImport(candidate)} data-mimp-import>{t("mimp.import")}</Button>}
        </div>
      </div>
    </li>
  );
}
/** 候補を一度に並べる数。 */
const PAGE = 12;
function Find() {
  const [source, setSource] = useState<Source>("civitai");
  const [kind, setKind] = useState<Kind>("checkpoint");
  const [family, setFamily] = useState("");
  const [sort, setSort] = useState("downloads");
  const [query, setQuery] = useState("");
  const [mature, setMature] = useState(false);
  const [rows, setRows] = useState<Candidate[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<Failure | null>(null);
  const [target, setTarget] = useState<Target | null>(null);
  const [limit, setLimit] = useState(PAGE);
  const sequence = useRef(0);
  const run = async (overrides: { source?: Source; kind?: Kind; family?: string; sort?: string; mature?: boolean } = {}) => {
    const use = { source, kind, family, sort, mature, ...overrides };
    const text = query.trim();
    const mine = ++sequence.current;
    setBusy(true); setFailure(null);
    try {
      if (looksLikeLocator(text)) {
        const found = await legacy.call("models.custom.locate", { text });
        if (mine === sequence.current) setTarget({ source: asSource(found.source), repo_id: found.repo_id, revision: found.revision, name: found.repo_id });
        return;
      }
      const found = await legacy.call("models.custom.search", {
        source: use.source, model_type: use.kind, query: text, sort: use.sort,
        ...(use.source === "civitai" && use.family ? { base_model: use.family } : {}), ...(use.mature ? { include_mature: true } : {}),
      });
      if (mine === sequence.current) { setRows(found.items ?? []); setLimit(PAGE); }
    } catch (error) { if (mine === sequence.current) setFailure(error as Failure); }
    finally { if (mine === sequence.current) setBusy(false); }
  };
  // 絞り込みを変えたら、結果が出ているときだけ探し直す（開いただけ・選んだだけでは配布元へ行かない）。
  const again = (overrides: Parameters<typeof run>[0]) => { if (rows !== null && !looksLikeLocator(query)) void run(overrides); };
  const chooseSource = (value: Source) => {
    const nextKind = value === "huggingface" ? "checkpoint" : kind;
    setSource(value); setKind(nextKind); setRows(null); setFailure(null); sequence.current += 1; setBusy(false);
  };
  const shown = (rows ?? []).filter((row) => mature || !row.nsfw);
  const hidden = (rows ?? []).length - shown.length;
  const needsKey = failure && KEY_CODES.has(failure.code ?? "");
  return (
    <div className="mimp-find" data-mimp-find>
      <Chips label={t("mimp.source")} value={source} onChange={chooseSource} choices={SOURCES.map((value) => ({ value, label: sourceName(value) }))} />
      <Chips label={t("mimp.kind")} value={kind} onChange={(value) => { setKind(value); again({ kind: value }); }}
        choices={KINDS.map((value) => ({ value, label: kindName(value), disabled: source === "huggingface" && value !== "checkpoint" }))} />
      {source === "huggingface" && <p className="fk-hint" data-mimp-hf-note>{t("mimp.hfOnlyCheckpoint")}</p>}
      <form className="mimp-search" role="search" onSubmit={(event) => { event.preventDefault(); void run(); }}>
        <Field label={t("mimp.query")} htmlFor="mimp-query" hint={t(`mimp.query.hint.${source}`)}>
          <div className="mimp-search-row">
            <TextInput id="mimp-query" type="search" maxLength={500} value={query} placeholder={t("mimp.query.placeholder")}
              onChange={(event) => setQuery(event.target.value)} enterKeyHint="search" />
            <Button type="submit" variant="primary" icon="search" disabled={busy} data-mimp-search>
              {t(looksLikeLocator(query) ? "mimp.open" : "mimp.search")}
            </Button>
          </div>
        </Field>
      </form>
      <div className="mimp-filters">
        {source === "civitai" && (
          <Field label={t("mimp.family")} htmlFor="mimp-family">
            <Select id="mimp-family" value={family} onChange={(value) => { setFamily(value); again({ family: value }); }}
              options={[{ value: "", label: t("mimp.family.any") }, ...FAMILIES.map(([value, label]) => ({ value, label }))]} />
          </Field>
        )}
        <Field label={t("mimp.sort")} htmlFor="mimp-sort">
          <Select id="mimp-sort" value={sort} onChange={(value) => { setSort(value); again({ sort: value }); }} options={[
            { value: "downloads", label: t("mimp.sort.downloads") }, { value: "likes", label: t("mimp.sort.likes") }, { value: "createdAt", label: t("mimp.sort.new") },
          ]} />
        </Field>
      </div>
      <ExpertOnly mark>
        <Checkbox id="mimp-mature" checked={mature} onChange={(value) => { setMature(value); again({ mature: value }); }}>{t("mimp.mature.show")}</Checkbox>
      </ExpertOnly>

      {busy && <p className="fk-hint" role="status" data-mimp-busy>{t("mimp.searching")}</p>}
      {failure && <Notice tone="danger"><span data-mimp-search-error>{failureText(failure, source)}</span></Notice>}
      {needsKey && <KeyField source={source} prompt onSaved={() => void run()} />}
      {rows === null && !busy && !failure && <EmptyState>{t("mimp.empty.start")}</EmptyState>}
      {rows !== null && !busy && !failure && shown.length === 0 && <EmptyState>{t(hidden ? "mimp.empty.hidden" : "mimp.empty.none")}</EmptyState>}
      {shown.length > 0 && (
        <>
          <p className="fk-hint" data-mimp-count>
            {t("mimp.count", { n: shown.length })}{hidden > 0 ? ` ${t("mimp.hidden", { n: hidden })}` : ""}
          </p>
          <ul className="mimp-grid" data-mimp-results aria-busy={busy}>
            {shown.slice(0, limit).map((row) => (
              <CandidateCard key={row.repo_id} candidate={row} source={source}
                onImport={(candidate) => setTarget({ source, repo_id: candidate.repo_id, revision: candidate.revision || "main", name: candidate.display_name, page_url: candidate.page_url, commercial_use: candidate.commercial_use })} />
            ))}
          </ul>
          {shown.length > limit && (
            <Button block onClick={() => setLimit(limit + PAGE)} data-mimp-more>{t("mimp.more", { n: shown.length - limit })}</Button>
          )}
        </>
      )}

      <details className="mimp-keys" data-mimp-keys>
        <summary>{t("mimp.keys.title")}</summary>
        <p className="fk-hint">{t("mimp.keys.note")}</p>
        {SOURCES.map((value) => <KeyField key={value} source={value} />)}
      </details>
      {/* 対象ごとに作り直す（前に確かめたものの中身・承諾を、次の確認へ持ち越さない）。 */}
      <ConfirmSheet key={target ? `${target.repo_id}@${target.revision}` : "none"} target={target} onClose={() => setTarget(null)} />
    </div>
  );
}

/* ── 入っているもの ───────────────────────────────────────────────────── */
async function removeItem(item: LibraryItem): Promise<void> {
  const ok = await confirmDialog({
    title: t("mimp.remove.title", { name: item.display_name }),
    body: t(item.kind === "checkpoint" ? "mimp.remove.bodyBase" : "mimp.remove.body", { size: formatBytes(item.size_bytes) }),
    confirmLabel: t("fk.delete"), tone: "danger",
  });
  if (!ok) return;
  try {
    await legacy.call("models.remove", { model_id: item.model_id });
    store.set((state) => ({ unlist: [...state.unlist.filter((id) => id !== item.model_id), item.model_id] }));
  } catch (error) { toast(failureText(error as Failure, item.source), "danger"); }
  await refresh();
}
async function evaluateItem(item: LibraryItem): Promise<void> {
  try { await legacy.call("models.evaluate", { model_id: item.model_id }); }
  catch (error) { toast(failureText(error as Failure, item.source), "danger"); }
  await refresh();
}
function InstalledRow({ item, operation }: { item: LibraryItem; operation?: Operation }) {
  const working = operation && isActive(operation) ? operation : undefined;
  return (
    <li className="mimp-installed" data-mimp-item={item.model_id} data-usable={item.usable}>
      <div className="mimp-installed-main">
        <div className="mimp-card-title">
          <b title={item.display_name}>{item.display_name}</b>
          <span className="fk-hint">
            {[item.base_model || t("mimp.family.unknown"), item.size_bytes ? formatBytes(item.size_bytes) : "", sourceName(item.source)].filter(Boolean).join(" · ")}
          </span>
        </div>
        {item.recommendation && (
          <p className="mimp-badges"><CommercialBadge value={item.recommendation.commercial_use} /></p>
        )}
        <RecommendationLine value={item.recommendation} />
        <UsabilityLine state={item.usable} base={item.base_model} have />
        {item.kind === "lora" && (
          <p className="fk-hint" data-mimp-fits>
            {item.fits?.length ? t("mimp.lora.fits", { bases: item.fits.join(t("hint.separator")) }) : t("mimp.lora.noFit", { base: item.base_model || t("mimp.family.unknown") })}
            {" "}{t("mimp.lora.weight", { weight: (item.default_weight ?? 1).toFixed(1) })}
          </p>
        )}
        <Triggers words={item.trigger_words} />
        {working && <OperationProgress operation={working} />}
      </div>
      {!working && (
        <div className="mimp-installed-side">
          {(item.usable === "needs_check" || item.usable === "ready_unevaluated") && item.can_evaluate && !standalone
            && <Button onClick={() => void evaluateItem(item)} data-mimp-evaluate>{t("mimp.evaluate")}</Button>}
          <Button variant="ghost" icon="trash" onClick={() => void removeItem(item)} data-mimp-remove aria-label={t("mimp.remove.label", { name: item.display_name })}>{t("fk.delete")}</Button>
        </div>
      )}
    </li>
  );
}
function Installed({ onFind }: { onFind: () => void }) {
  const state = store.use((value) => value);
  const installed = state.items.filter((item) => item.installed || state.unlist.includes(item.model_id));
  if (state.failed && !state.items.length) return <Notice tone="danger" actions={<Button onClick={() => void refresh()}>{t("fk.retry")}</Button>}>{t("mimp.list.failed")}</Notice>;
  if (!installed.length) return <EmptyState action={<Button variant="primary" onClick={onFind}>{t("mimp.tab.find")}</Button>}>{t("mimp.list.empty")}</EmptyState>;
  const groups = KIND_ORDER.map((kind) => ({
    kind,
    items: installed.filter((item) => (KIND_ORDER.includes(item.kind) ? item.kind : "other") === kind)
      .sort((a, b) => a.family.localeCompare(b.family) || a.display_name.localeCompare(b.display_name)),
  })).filter((group) => group.items.length);
  return (
    <div className="mimp-list" data-mimp-list>
      {groups.map((group) => (
        <section key={group.kind} className="mimp-block" data-mimp-group={group.kind}>
          <h3 className="mimp-heading">{kindName(group.kind)} <span className="fk-hint">{t("mimp.list.count", { n: group.items.length })}</span></h3>
          <ul className="mimp-rows">
            {group.items.map((item) => <InstalledRow key={item.model_id} item={item} operation={latestOp(state.ops, item.model_id)} />)}
          </ul>
        </section>
      ))}
    </div>
  );
}

/* ── 全体 ─────────────────────────────────────────────────────────────── */
export function ModelImport() {
  useLocale();
  const [tab, setTab] = useState<"find" | "installed">("find");
  const count = store.use((state) => state.items.filter((item) => item.installed).length);
  useEffect(() => { void refresh(); void loadKeys(); return () => { if (timer) { clearTimeout(timer); timer = null; } }; }, []);
  return (
    <div className="mimp fk-stack" data-mimp>
      <div className="mimp-head">
        <h2 className="mimp-title">{t("mimp.title")}</h2>
        <p className="fk-hint">{t("mimp.summary")}</p>
      </div>
      <Tabs label={t("mimp.title")} value={tab} onChange={setTab} tabs={[
        { value: "find", label: t("mimp.tab.find"), icon: "search" },
        { value: "installed", label: count ? t("mimp.tab.installedCount", { n: count }) : t("mimp.tab.installed"), icon: "folder" },
      ]} />
      <Pending />
      <div hidden={tab !== "find"}><Find /></div>
      {tab === "installed" && <Installed onFind={() => setTab("find")} />}
    </div>
  );
}
