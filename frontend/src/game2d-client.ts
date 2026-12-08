/* ゲーム素材（2D）の通信の口。画面は Game2dClient だけを使い、相手が本物か見本かを知らない。 */
import * as legacy from "./legacy/workspace.js";
import { createDemoClient, type DemoSettings } from "./game2d-demo.ts";
import type { Game2dClient, SpriteProject } from "./game2d-types.ts";
import { standalone, ui } from "./platform";

/** この機能が使えるかを決める capability の名前（**提案**。core の契約が決まったら合わせる）。 */
export const GAME2D_CAPABILITY = "game2d.sprite_generate";

/** 見本で動かす合図。E2E は読み込みの前に `window.__MF_GAME2D_DEMO__` を置く。
 *  単体表示（ControlDeck を通さない開発用の表示）では `?game2d=demo` でも開ける。本番の埋め込みでは開けない。 */
function demoSettings(): DemoSettings | null {
  const flag = (window as unknown as { __MF_GAME2D_DEMO__?: DemoSettings | boolean }).__MF_GAME2D_DEMO__;
  if (flag) return typeof flag === "object" ? flag : {};
  if (standalone && new URLSearchParams(location.search).get("game2d") === "demo") return {};
  return null;
}

/* サーバーの口（**提案**。名前と形は game2d-types.ts）。仕事は既存の Jobs に載る前提で、進み具合・待ちの理由・
   中止は legacy が持つ job（job.changed で届く）をそのまま使う。絵は既存の assets.content で取る。 */
function rpcClient(): Game2dClient {
  const watch = (project: SpriteProject): SpriteProject => {
    if (project.job_id) {
      void legacy.call("jobs.watch", { job_ids: [project.job_id] }).catch(() => {});
      void legacy.loadActivity();
    }
    return project;
  };
  return {
    demo: false,
    options: () => legacy.call("game2d.options"),
    list: async () => (await legacy.call("game2d.sprites.list")).items ?? [],
    get: (id) => legacy.call("game2d.sprites.get", { sprite_id: id }),
    create: async (request) => watch(await legacy.call("game2d.sprites.create", { request })),
    regenerate: async (id) => watch(await legacy.call("game2d.sprites.regenerate", { sprite_id: id })),
    animate: async (id, candidateId, actions) => watch(await legacy.call("game2d.sprites.animate", { sprite_id: id, candidate_id: candidateId, actions })),
    saveAnimation: (id, edit) => legacy.call("game2d.sprites.update_animation", { sprite_id: id, ...edit }),
    export: (id, request) => legacy.call("game2d.sprites.export", { sprite_id: id, ...request }),
    image: async (ref) => {
      const content = await legacy.call("assets.content", { asset_id: ref.asset_id });
      return `data:${content.mime_type};base64,${content.base64}`;
    },
    job: (id) => { const job = legacy.jobById(id); return job ? legacy.jobView(job) : null; },
    cancel: async (jobId) => { await legacy.call("jobs.cancel", { job_id: jobId }); },
    // legacy は job が変わるたびに ui.revision を上げる。
    subscribe: (listener) => ui.subscribe(listener),
  };
}

let client: Game2dClient | null = null;
export function game2dClient(): Game2dClient {
  if (!client) { const demo = demoSettings(); client = demo ? createDemoClient(demo) : rpcClient(); }
  return client;
}
/** 見本で動いているか（入口の出し分けに使う。client を作らずに分かる）。 */
export const game2dDemo = (): boolean => demoSettings() !== null;
/** 普段の入口に出してよいか: 見本か、サーバーが「使える」と言っているとき。 */
export const game2dUsable = (): boolean => game2dDemo() || ["available", "experimental"].includes(legacy.capabilityState(GAME2D_CAPABILITY));
