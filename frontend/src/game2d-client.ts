/* ゲーム素材（2D）の通信の口。画面は Game2dClient だけを使い、相手が本物か見本かを知らない。 */
import * as legacy from "./legacy/workspace.js";
import { createDemoClient, type DemoSettings } from "./game2d-demo.ts";
import type { JobView } from "@forge/kit";
import type { Game2dClient, SpriteProject } from "./game2d-types.ts";
import { standalone, ui } from "./platform";

/** この機能が使えるかを決める capability の名前（backend の /api/v1/capabilities にある）。 */
export const GAME2D_CAPABILITY = "sprite.generate";

/** 見本で動かす合図。E2E は読み込みの前に `window.__MF_GAME2D_DEMO__` を置く。
 *  単体表示（ControlDeck を通さない開発用の表示）では `?game2d=demo` でも開ける。本番の埋め込みでは開けない。 */
function demoSettings(): DemoSettings | null {
  const flag = (window as unknown as { __MF_GAME2D_DEMO__?: DemoSettings | boolean }).__MF_GAME2D_DEMO__;
  if (flag) return typeof flag === "object" ? flag : {};
  if (standalone && new URLSearchParams(location.search).get("game2d") === "demo") return {};
  return null;
}

/* サーバーの口。名前は backend の `sprites.*`（埋め込みは WebSocket RPC、単体表示は POST /workspace-api/sprites/<名前>。
   legacy.call がどちらかへ読み替える）。素材 1 つ = 候補・選んだ 1 枚・動作ごとのシート（backend/mediaforge/sprite_workspace.py）。
   仕事は親 job 1 つで、進み具合・待ち・中止は既存の Jobs（job.changed・jobs.cancel）をそのまま使う。絵は既存の assets.content で取る。 */
function rpcClient(): Game2dClient {
  const listeners = new Set<() => void>();
  const notify = () => { for (const listener of [...listeners]) listener(); };
  // 単体表示には push が無い（legacy の pollJob と同じ）。親 job だけここで問い合わせる。
  const polled = new Map<string, JobView>();
  const polling = new Set<string>();
  async function poll(id: string): Promise<void> {
    if (polling.has(id)) return;
    polling.add(id);
    try {
      for (let attempt = 0; attempt < 3600; attempt += 1) {
        let job: { status: string };
        try { job = await legacy.call("jobs.get", { job_id: id }); } catch { return; }
        polled.set(id, legacy.jobView(job));
        notify();
        if (legacy.TERMINAL.has(job.status)) return;
        await new Promise((resolve) => setTimeout(resolve, 1000));
      }
    } finally { polling.delete(id); }
  }
  const watch = (project: SpriteProject): SpriteProject => {
    if (project.job_id) {
      if (standalone) void poll(project.job_id);
      else { void legacy.call("jobs.watch", { job_ids: [project.job_id] }).catch(() => {}); void legacy.loadActivity(); }
    }
    return project;
  };
  return {
    demo: false,
    options: () => legacy.call("sprites.options"),
    list: async () => (await legacy.call("sprites.list")).items ?? [],
    tools: async () => (await legacy.call("sprites.runtime")).tools ?? [],
    installTool: async (tool) => (await legacy.call("sprites.runtime_install", { tool })).tools ?? [],
    get: async (id) => watch(await legacy.call("sprites.get", { sprite_id: id })),
    create: async (request) => watch(await legacy.call("sprites.create", { request })),
    regenerate: async (id) => watch(await legacy.call("sprites.regenerate", { sprite_id: id })),
    animate: async (id, candidateId, actions) => watch(await legacy.call("sprites.animate", { sprite_id: id, candidate_id: candidateId, actions })),
    saveAnimation: (id, edit) => legacy.call("sprites.update_animation", { sprite_id: id, ...edit }),
    export: (id, request) => legacy.call("sprites.export", { sprite_id: id, ...request }),
    image: async (ref) => {
      const content = await legacy.call("assets.content", { asset_id: ref.asset_id });
      return `data:${content.mime_type};base64,${content.base64}`;
    },
    job: (id) => { const job = legacy.jobById(id); return job ? legacy.jobView(job) : polled.get(id) ?? null; },
    cancel: async (jobId) => { await legacy.call("jobs.cancel", { job_id: jobId }); if (standalone) void poll(jobId); },
    // legacy は job が変わるたびに ui.revision を上げる。単体表示の問い合わせの結果は notify で伝える。
    subscribe: (listener) => { listeners.add(listener); const off = ui.subscribe(listener); return () => { listeners.delete(listener); off(); }; },
  };
}

let client: Game2dClient | null = null;
export function game2dClient(): Game2dClient {
  if (!client) { const demo = demoSettings(); client = demo ? createDemoClient(demo) : rpcClient(); }
  return client;
}
/** 見本で動いているか（入口の出し分けに使う。client を作らずに分かる）。 */
export const game2dDemo = (): boolean => demoSettings() !== null;
/** サーバー生成の画面を開けるか: 見本か、サーバーが「使える」と言っているとき。端末内ツールとは独立。 */
export const game2dUsable = (): boolean => game2dDemo() || ["available", "experimental"].includes(legacy.capabilityState(GAME2D_CAPABILITY));
