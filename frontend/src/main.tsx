import { useEffect, useLayoutEffect, useRef } from "react";
import { createRoot } from "react-dom/client";
import {
  Button, Card, createPrefs, getLocale, ExpertHint, expertStore, Field, isActiveJob, JobCard, localeFromHost, MiniProgress, mount, Notice,
  PurposeBar, Select, setExpert, setLocale, Shell, t, useExpert, useLocale,
  type JobView, type NavItem, type Purpose as KitPurpose,
} from "@forge/kit";
import { ActivityView, activeCount } from "./activity";
import { game2dUsable } from "./game2d-client";
import { Game2dStudio, game2dWatchingJob } from "./game2d-studio";
import { ShipLocalPreview } from "./ship-local-preview";
import { ModelImport } from "./model-import";
import * as legacy from "./legacy/workspace.js";
import "./messages";
import { host, L, startLocalizer, ui, type Purpose, type View } from "./platform";

/* ── 好み ─────────────────────────────────────────────────────────────────
   エキスパートと、自分で選んだ言語。localStorage ではなくサーバーの preferences に置く
   （埋め込みの枠は不透明 origin で、ブラウザには何も残せない）。キーの名前は SonicForge と同じ。 */
interface UiPrefs { expert: boolean; locale: string }
const prefs = createPrefs<UiPrefs>({
  defaults: { expert: false, locale: "" },
  load: async () => {
    await host.ready;
    const values = (await legacy.call("preferences.get")).values || {};
    return {
      // 0.33 までの「詳細」で使っていた人は、最初の 1 回だけエキスパート入りで迎える。
      expert: typeof values.expert === "boolean" ? values.expert : values.mode === "advanced",
      locale: values.locale === "ja" || values.locale === "en" ? values.locale : "",
    };
  },
  save: (value) => legacy.call("preferences.set", { values: { expert: value.expert, locale: value.locale } }),
});

/* ── 入口（目的ごと） ─────────────────────────────────────────────────── */
function videoEveryday(): boolean {
  // 動画は、採用済み（available）の実行環境があるときだけ普段の入口に出す。試験中のものはエキスパートで開く。
  return ["video.text_to_video", "video.image_to_video"].some((name) => legacy.capabilityState(name) === "available");
}

function Purposes() {
  useLocale();
  ui.use((state) => state.revision);
  const purpose = ui.use((state) => state.purpose);
  const expert = useExpert();
  const everyday = videoEveryday();
  const showVideo = expert || everyday;
  // エキスパートを切ったときに、エキスパートだけの入口に取り残されないようにする。
  useEffect(() => { if (purpose === "video" && !showVideo && ui.get().ready) legacy.setPurpose("image"); }, [purpose, showVideo]);
  // ゲーム素材（2D）は、サーバーにその機能があるときだけ普段の入口に出す。まだ無いあいだはエキスパートで開く（案内だけが出る）。
  const game2d = game2dUsable();
  const showGame2d = expert || game2d;
  useEffect(() => { if (purpose === "game2d" && !showGame2d && ui.get().ready) legacy.setPurpose("image"); }, [purpose, showGame2d]);
  const items: KitPurpose<Purpose>[] = [
    { id: "image", label: t("purpose.image"), icon: "image" },
    { id: "photo", label: t("purpose.photo"), icon: "edit" },
    ...(showVideo ? [{ id: "video" as const, label: t("purpose.video"), icon: "video", expert: !everyday }] : []),
    { id: "3d", label: t("purpose.3d"), icon: "cube" },
    ...(showGame2d ? [{ id: "game2d" as const, label: t("purpose.game2d"), icon: "sparkle", expert: !game2d }] : []),
  ];
  const hiddenEntries = [...(showVideo ? [] : [t("purpose.video")]), ...(showGame2d ? [] : [t("purpose.game2d")])];
  return (
    <div className="fk-stack" data-gap="2" data-purposes>
      <PurposeBar label={t("purpose.label")} value={purpose} onChange={(id) => legacy.setPurpose(id)} items={items}
        hidden={hiddenEntries} />
      <p className="fk-hint" style={{ padding: "0 4px" }} data-purpose-summary>{t(`purpose.${purpose}.summary`)}</p>
    </div>
  );
}

/** 中身（素の DOM）を殻の main の中へ移す。React はこの中を描かない。 */
function LegacyViews() {
  const ref = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const node = document.getElementById("legacy-views");
    if (node && ref.current && node.parentElement !== ref.current) {
      ref.current.append(node);
      node.hidden = false;
    }
  }, []);
  return <div ref={ref} className="mf-views" />;
}

function App() {
  useLocale();
  const view = ui.use((state) => state.view);
  const purpose = ui.use((state) => state.purpose);
  const stage = ui.use((state) => state.stage);
  const modelOperation = ui.use((state) => state.modelOperation);
  const ready = ui.use((state) => state.ready);
  ui.use((state) => state.revision);
  const active = activeCount();
  const nav: NavItem<Exclude<View, "settings">>[] = [
    { id: "create", label: t("fk.create"), icon: "create" },
    { id: "library", label: t("fk.library"), icon: "library" },
    { id: "activity", label: t("fk.activity"), icon: "activity", count: active || undefined },
  ];
  // いま見ている画面にその仕事の進み具合が出ているなら、下の帯は出さない（同じものを 2 か所に出さない）。
  const stageVisible = view === "create" && purpose !== "3d" && purpose !== "game2d";
  // 作る画面で見ている仕事が無くても（複数走っていて、どれを見るか決めていないとき）、
  // 走っているものがある限り帯で知らせる。押すと状況へ行く。
  const firstActive = (legacy.state.jobs || []).find((job: any) => !legacy.TERMINAL.has(job.status));
  // ゲーム素材（2D）の画面は、見ている素材の仕事を自分で出している。
  const shownInGame2d = view === "create" && purpose === "game2d" && firstActive && firstActive.id === game2dWatchingJob();
  const fromActivity = !stage && firstActive && view !== "activity" && !shownInGame2d ? legacy.jobView(firstActive) : null;
  const stageMini = stage && isActiveJob(stage) && !stageVisible ? stage : null;
  const modelMini = !stageMini && !fromActivity && modelOperation && view !== "settings" ? modelOperation : null;
  const mini = stageMini
    ? <MiniProgress job={stageMini} count={Math.max(1, active)} onOpen={() => { if (ui.get().purpose === "3d" || ui.get().purpose === "game2d") legacy.setPurpose("image"); legacy.activate("create"); }}
        onCancel={(stageMini as JobView & { preparing?: boolean }).preparing ? undefined : () => legacy.cancelStage()} />
    : fromActivity
      ? <MiniProgress job={fromActivity} count={Math.max(1, active)} onOpen={() => legacy.activate("activity")} />
    : modelMini
      ? <MiniProgress job={modelMini} count={1} onOpen={() => legacy.activate("settings")}
          onCancel={() => void legacy.cancelModelOperation(modelMini.operationId)} />
      : undefined;
  return (
    <Shell title="MediaForge" nav={nav} current={view === "settings" ? null : view} onNavigate={(id) => legacy.activate(id)}
      settingsActive={view === "settings"} settingsAttention={ready && !legacy.anythingInstalled()}
      onSettings={() => legacy.activate(view === "settings" ? (legacy.state.lastNonSettingsView || "create") : "settings")}
      mini={mini}>
      {view === "create" && <Purposes />}
      {view === "create" && purpose === "game2d" && <><ShipLocalPreview /><Game2dStudio /></>}
      <LegacyViews />
    </Shell>
  );
}

/* ── 中身の中へ差し込む部品 ───────────────────────────────────────────── */
/** 作る画面の、いま頼んだ仕事。実行中は進捗と中止、待ちは理由・順番・見込み。 */
function StageJob() {
  useLocale();
  const stage = ui.use((state) => state.stage);
  if (!stage) return null;
  const preparing = (stage as JobView & { preparing?: boolean }).preparing === true;
  return <Card data-stage-job={stage.id}><JobCard job={stage} onCancel={preparing ? undefined : () => legacy.cancelStage()} /></Card>;
}

/** エキスパートが切のあいだ隠している設定の名前を 1 行で知らせる。既定から変えてあるものは、効いていることを必ず見せる。 */
function CreateHint() {
  useLocale();
  ui.use((state) => state.revision);
  const purpose = ui.use((state) => state.purpose);
  const expert = useExpert();
  if (expert || purpose === "3d" || purpose === "game2d") return null;
  const active = legacy.hiddenCreateSettings();
  const names = purpose === "image"
    ? [t("hint.director"), t("hint.framing"), t("hint.profiles"), t("hint.model"), t("hint.advanced")]
    : purpose === "video" ? [t("hint.model"), t("hint.advancedVideo")] : [t("hint.advancedEdit")];
  if (purpose === "image" && active.length > 0) {
    return (
      <Notice tone="warn" actions={<>
        <Button size="sm" onClick={() => setExpert(true)}>{t("fk.expertOpen")}</Button>
        <Button size="sm" variant="ghost" data-reset-hidden onClick={() => legacy.resetHiddenCreateSettings()}>{t("hint.reset")}</Button>
      </>}>
        <span data-hidden-active>{t("hint.active", { items: active.map((item: string) => L(item)).join(t("hint.separator")) })}</span>
      </Notice>
    );
  }
  return <ExpertHint items={names} />;
}

/** 設定で、エキスパートのあいだだけ出すものの名前。 */
function SettingsHint() {
  useLocale();
  return <ExpertHint items={[t("hint.pack"), t("hint.allModels"), t("hint.diagnostics")]} />;
}

/** 設定の先頭: 画面の言語と、保存できていないときの知らせ。 */
function DisplaySettings() {
  const locale = useLocale();
  const chosen = prefs.use((state) => state.locale);
  const choose = (value: string) => {
    prefs.set({ locale: value });
    if (value === "ja" || value === "en") setLocale(value);
    else void host.call<{ locale?: string }>("host.theme.get")
      .then((theme) => { if (theme?.locale) setLocale(theme.locale, { fromHost: true }); })
      .catch(() => setLocale((navigator.language || "ja").toLowerCase().startsWith("en") ? "en" : "ja"));
  };
  return (
    <div className="fk-stack" data-display-settings>
      <Field label={t("settings.language")} htmlFor="display-language"
        hint={chosen ? undefined : t(localeFromHost() ? "settings.languageFromHost" : "settings.languageFromBrowser", { language: t(`settings.language.${locale}`) })}>
        <Select id="display-language" value={chosen} onChange={choose} options={[
          { value: "", label: t("settings.language.auto") },
          { value: "ja", label: "日本語" },
          { value: "en", label: "English" },
        ]} />
      </Field>
      {!prefs.persistent() && <Notice tone="warn">{t("fk.prefsNotSaved")}</Notice>}
    </div>
  );
}

function boot(container: HTMLElement): void {
  // 中身の一部（3D・Blender）は <html lang> を見て日英を出し分ける。最初からキットの言語にそろえておく。
  document.documentElement.lang = getLocale();
  const root = document.getElementById("root") ?? container;
  createRoot(root).render(<App />);
  // 中身の中の置き場へ、キットの部品を 1 つずつ差し込む（段階的な移行。3D と設定の表は旧い DOM のまま）。
  const slots: [string, JSX.Element][] = [
    ["stage-progress", <StageJob />], ["activity-root", <ActivityView />],
    ["create-expert-hint", <CreateHint />], ["settings-display", <DisplaySettings />],
    ["settings-expert-hint", <SettingsHint />], ["model-import-root", <ModelImport />],
  ];
  for (const [id, node] of slots) {
    const slot = document.getElementById(id);
    if (slot) mount(node, slot);
  }
  startLocalizer(container, () => legacy.rerenderAll());

  // ControlDeck の検索（Ctrl/⌘+K）を枠の中からも開けるようにする。橋の口はキットが持つので、同じ口を借りて送る。
  let port: MessagePort | null = null;
  window.addEventListener("message", (event) => {
    if (event.source === window.parent && event.data?.type === "control-deck-host.connected" && event.ports[0]) port = event.ports[0];
  });
  window.addEventListener("keydown", (event) => {
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k" && port && host.isConnected()) {
      event.preventDefault();
      port.postMessage({ type: "shortcut", shortcut: "command_palette", session_nonce: host.nonce() });
    }
  });

  // ControlDeck が言語を変えても、自分で選んだ言語は保つ。
  const keepChosen = () => { const chosen = prefs.get().locale; if (chosen === "ja" || chosen === "en") setLocale(chosen); };
  host.on("locale.changed", keepChosen);
  host.on("theme.changed", keepChosen);

  void (async () => {
    await host.ready;
    await prefs.ready;
    setExpert(prefs.get().expert);
    keepChosen();
    expertStore.subscribe(() => { if (prefs.get().expert !== expertStore.get().on) prefs.set({ expert: expertStore.get().on }); });
    const started = await legacy.start();
    document.getElementById("skeleton")?.remove();
    container.setAttribute("aria-busy", "false");
    if (!started) ui.set({ ready: true, activityError: true });
  })();
}

if (typeof document !== "undefined") {
  const container = document.getElementById("app");
  if (container) boot(container);
}
