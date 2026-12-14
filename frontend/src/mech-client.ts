/* メカ工房の通信の口。画面は MechClient だけを使う。
 *
 * 相手は設計書 §7 の HTTP（`/api/v1/mech/<名前>`）で、ControlDeck の枠の中では同じ本体を呼ぶ RPC（`mech.<名前>`）。
 * 口の作り・仕事の見張り・絵の取り出しは艦船工廠のもの（starship-client.ts）をそのまま使う（別の仕組みを増やさない）。 */
import { endpoint, jobsAndImages } from "./starship-client";
import type { MechClient } from "./mech-types.ts";

const request = endpoint("/api/v1/mech", "mech", "mech");
const query = (values: Record<string, string | undefined>): string => {
  const pairs = Object.entries(values).filter((pair): pair is [string, string] => Boolean(pair[1]));
  return pairs.length ? `?${pairs.map(([key, value]) => `${key}=${encodeURIComponent(value)}`).join("&")}` : "";
};

let client: MechClient | null = null;
export function mechClient(): MechClient {
  if (!client) client = {
    catalog: () => request("catalog"),
    brief: (body) => request("brief", body),
    parts: (body) => request("parts", body),
    part: (partId) => request(`part${query({ part_id: partId })}`, undefined, "part.get", { part_id: partId }),
    savePart: (partId, segments) => request("part", { part_id: partId, segments }),
    inventory: (filter = {}) => request(`inventory${query(filter)}`, undefined, "inventory", filter),
    assemble: (blueprint) => request("assemble", { blueprint }),
    export: (body) => request("export", body),
    ...jobsAndImages(),
  };
  return client;
}
