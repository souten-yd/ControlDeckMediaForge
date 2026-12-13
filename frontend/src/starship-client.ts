/* 艦船工廠の通信の口。画面は StarshipClient だけを使う。
 *
 * 相手は設計書 §4 の HTTP（`/api/v1/starship/<名前>`）。ControlDeck の枠の中（opaque sandbox の iframe）からは HTTP を
 * 直接呼べないので、既存の機能（sprites.* など）と同じく WebSocket の RPC に同じ名前（`starship.<名前>`・同じ本体）で頼む。
 * 生成の仕事の進み具合・中止・絵の取り出しは、既存の Jobs と assets をそのまま使う（新しい基盤を作らない）。 */
import type { JobView } from "@forge/kit";
import * as legacy from "./legacy/workspace.js";
import { rpc, standalone, ui } from "./platform";
import { toRpcError } from "./transport";
import type { StarshipClient } from "./starship-types.ts";

/** 口を 1 組作る（メカ工房も同じ作りで使う）。`name` は HTTP の道の最後（GET は ?問い合わせ付き可）、`method` は RPC の名前（省くと name と同じ）。 */
export function endpoint(root: string, prefix: string, family: string) {
  async function http<T>(name: string, body?: unknown): Promise<T> {
    let response: Response;
    try {
      response = await fetch(`${root}/${name}`, body === undefined
        ? { headers: { Accept: "application/json" } }
        : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    } catch {
      throw toRpcError({ code: "network" });
    }
    if (!response.ok) {
      const payload = await response.json().catch(() => ({}));
      const detail = payload?.detail;
      // FastAPI の入力の検証（422）は detail が配列で届く。
      if (detail && typeof detail === "object" && !Array.isArray(detail)) throw toRpcError({ status: response.status, ...detail });
      throw toRpcError({ code: response.status === 404 ? `${family}_unavailable` : response.status === 422 ? `${family}_invalid_request` : `http_${response.status}`, status: response.status });
    }
    return response.json() as Promise<T>;
  }
  return async function request<T>(name: string, body?: unknown, method?: string, params?: Record<string, unknown>): Promise<T> {
    if (standalone) return http<T>(name, body);
    try {
      return await rpc.call<T>(`${prefix}.${method ?? name}`, (params ?? body ?? {}) as Record<string, unknown>);
    } catch (error) {
      const failure = toRpcError(error);
      // 古いサーバーは名前を知らない。「まだ入っていない」として案内する。
      if (/method|unsupported|unknown/.test(failure.code)) throw toRpcError({ code: `${family}_unavailable` });
      throw failure;
    }
  };
}
const request = endpoint("/api/v1/starship", "starship", "starship");

interface RawJob { id: string; status: string; asset_ids?: string[] }

/** 仕事の見張り・中止・絵の取り出し（既存の Jobs と assets）。艦船工廠とメカ工房が同じものを使う。 */
export function jobsAndImages(): Pick<StarshipClient, "watch" | "job" | "cancel" | "image" | "subscribe"> {
  const listeners = new Set<() => void>();
  const notify = () => { for (const listener of [...listeners]) listener(); };
  // 単体表示には push が無い。見張っている仕事を 1 つの周期でまとめて問い合わせる。
  const polled = new Map<string, RawJob>();
  const watching = new Set<string>();
  let timer: ReturnType<typeof setTimeout> | null = null;
  async function tick(): Promise<void> {
    timer = null;
    const ids = [...watching];
    let changed = false;
    await Promise.all(ids.map(async (id) => {
      try {
        const job = await legacy.call("jobs.get", { job_id: id }) as RawJob;
        const before = polled.get(id);
        if (!before || JSON.stringify(before) !== JSON.stringify(job)) { polled.set(id, job); changed = true; }
        if (legacy.TERMINAL.has(job.status)) watching.delete(id);
      } catch { /* 次の周期でまた試す */ }
    }));
    if (changed) notify();
    if (watching.size && !timer) timer = setTimeout(() => void tick(), 1200);
  }
  const raw = (id: string): RawJob | null => (legacy.jobById(id) as RawJob | null) ?? polled.get(id) ?? null;
  const images = new Map<string, Promise<string>>();

  return {
    watch(jobIds) {
      if (!jobIds.length) return;
      if (standalone) {
        for (const id of jobIds) if (!legacy.TERMINAL.has(polled.get(id)?.status ?? "")) watching.add(id);
        if (watching.size && !timer) timer = setTimeout(() => void tick(), 0);
      } else {
        void legacy.call("jobs.watch", { job_ids: jobIds }).catch(() => {});
        void legacy.loadActivity();
      }
    },
    job(id) {
      const job = raw(id);
      if (!job) return null;
      return { view: legacy.jobView(job) as JobView, assetIds: Array.isArray(job.asset_ids) ? job.asset_ids : [] };
    },
    async cancel(id) {
      await legacy.call("jobs.cancel", { job_id: id });
      if (standalone) { watching.add(id); if (!timer) timer = setTimeout(() => void tick(), 0); }
    },
    image(assetId) {
      let pending = images.get(assetId);
      if (!pending) {
        pending = legacy.call("assets.content", { asset_id: assetId }).then((content: { mime_type: string; base64: string }) => `data:${content.mime_type};base64,${content.base64}`);
        images.set(assetId, pending);
        pending.catch(() => images.delete(assetId));
      }
      return pending;
    },
    subscribe(listener) { listeners.add(listener); const off = ui.subscribe(listener); return () => { listeners.delete(listener); off(); }; },
  };
}

function createClient(): StarshipClient {
  return {
    catalog: () => request("catalog"),
    brief: (body) => request("brief", body),
    fleet: (body) => request("fleet", body),
    saveHardpoints: (assetId, doc) => request("hardpoints", { asset_id: assetId, doc }),
    export: (body) => request("export", body),
    ...jobsAndImages(),
  };
}

let client: StarshipClient | null = null;
export function starshipClient(): StarshipClient {
  if (!client) client = createClient();
  return client;
}
