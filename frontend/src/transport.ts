import { ForgeError, proxyRoot, type HostBridge } from "@forge/kit";

/** MediaForge の通信。ControlDeck の枠の中では WebSocket 1 本の RPC（/ws）で、
 *  失敗はキットの ForgeError（code・message・status）にそろえる。
 *
 *  単体表示（ControlDeck を通さずに開いたとき）は /ws を使えない（ホストの service token が要る）ので、
 *  同じメソッド名を HTTP へ読み替える（legacy/standalone.js）。画面はどちらで動いているかを知らず、
 *  `call(method, params)` だけを使う。 */
export interface RpcError extends ForgeError { field?: string }

export function toRpcError(value: unknown, fallback = "workspace_request_rejected"): RpcError {
  if (value instanceof ForgeError) return value;
  const source = (value ?? {}) as { code?: unknown; message?: unknown; field?: unknown; status?: unknown };
  const error = new ForgeError(
    typeof source.code === "string" && source.code ? source.code : fallback,
    typeof source.message === "string" ? source.message : "",
    typeof source.status === "number" ? source.status : 0,
  ) as RpcError;
  if (typeof source.field === "string") error.field = source.field;
  return error;
}

export interface RpcSocket {
  /** ControlDeck のプロキシ（/addon-frame/<id>/）の下で開かれているか。false なら単体表示。 */
  readonly proxied: boolean;
  /** プロキシの下の 2 段（無ければ空）。追加で取りに行く資産の URL の頭に付ける。 */
  readonly root: string;
  call<T = any>(method: string, params?: Record<string, unknown>): Promise<T>;
  isOpen(): boolean;
  connect(): Promise<void>;
  /** 繋がりを捨てる。待っている要求は `workspace_transport_closed` で落とす。 */
  drop(): void;
  /** 画面へ戻ったとき・nonce が変わったときに呼ぶ。死んだ接続を捨てて張り直す。 */
  revive(force?: boolean): void;
  /** サーバーの知らせ（job.changed / session.changed / model.operation.changed）。 */
  onEvent(listener: (message: { event?: string; data?: any }) => void): () => void;
  /** 繋がりを捨てたとき（プレビューの下書きなど、接続に紐づくものを無効にする）。 */
  onDrop(listener: () => void): () => void;
}

/* 別のアプリから戻ると、OS が経路を切っても socket は OPEN のまま残る。判断と間隔は
   ControlDeck 本体の src/lib/liveConnection.ts に合わせてある（キットの createEventSocket と同じ値）。 */
const RETURN_GRACE_MS = 11_000;
const REVIVE_THROTTLE_MS = 3_000;

export function createRpcSocket(options: { host: HostBridge }): RpcSocket {
  const root = proxyRoot();
  const proxied = root !== "";
  const pending = new Map<string, { resolve: (value: any) => void; reject: (error: RpcError) => void }>();
  const eventListeners = new Set<(message: { event?: string; data?: any }) => void>();
  const dropListeners = new Set<() => void>();
  let socket: WebSocket | null = null;
  let ready: Promise<void> | null = null;
  let sequence = 0;
  let lastMessageAt = Date.now();
  let lastReviveAt = 0;

  const isOpen = () => socket !== null && socket.readyState === WebSocket.OPEN;

  function drop(): void {
    for (const listener of [...dropListeners]) { try { listener(); } catch { /* 片付けの失敗で接続の捨て直しを止めない */ } }
    for (const waiter of pending.values()) waiter.reject(toRpcError({ code: "workspace_transport_closed" }));
    pending.clear();
    if (socket) {
      // 捨てる側で onclose を走らせない。走らせると待ちを二重に落とす。
      socket.onopen = socket.onmessage = socket.onerror = socket.onclose = null;
      try { socket.close(); } catch { /* 既に閉じている */ }
    }
    ready = null;
    socket = null;
  }

  function connect(): Promise<void> {
    if (ready && isOpen()) return ready;
    if (ready && socket && socket.readyState === WebSocket.CONNECTING) return ready;
    drop();
    ready = new Promise<void>((resolve, reject) => {
      const scheme = location.protocol === "https:" ? "wss" : "ws";
      let next: WebSocket;
      try {
        // 単体表示の socket は素材のプレビューだけを受ける（ほかは HTTP）。
        next = proxied
          ? new WebSocket(`${scheme}://${location.host}${root}/ws`, [`control-deck-bridge.${options.host.nonce()}`])
          : new WebSocket(`${scheme}://${location.host}/workspace-api/material-preview/ws`);
      } catch {
        reject(toRpcError({ code: "workspace_transport_unavailable" }));
        return;
      }
      socket = next;
      next.onopen = () => { lastMessageAt = Date.now(); resolve(); };
      next.onerror = () => { if (socket === next) drop(); reject(toRpcError({ code: "workspace_transport_unavailable" })); };
      // 次の呼び出しで張り直せるようにする。持ったままにすると、以後のすべての要求が閉じた socket へ送られて黙って失敗する。
      next.onclose = () => { if (socket === next) drop(); };
      next.onmessage = (event) => {
        lastMessageAt = Date.now();
        if (typeof event.data !== "string") return;
        let message: any;
        try { message = JSON.parse(event.data); } catch { return; }
        if (!message?.id) {
          for (const listener of [...eventListeners]) { try { listener(message); } catch (error) { console.error("[media-forge] event listener failed", error); } }
          return;
        }
        const waiter = pending.get(message.id);
        if (!waiter) return;
        pending.delete(message.id);
        if (message.ok) waiter.resolve(message.result);
        else waiter.reject(toRpcError(message.error));
      };
    });
    return ready;
  }

  async function call<T>(method: string, params: Record<string, unknown> = {}): Promise<T> {
    await connect();
    if (!isOpen()) {
      // connect の直後でも閉じていることがある。閉じた socket への send は例外にならず、応答が永遠に来ない。
      drop();
      await connect();
    }
    return new Promise<T>((resolve, reject) => {
      const id = `media-forge-workspace-${++sequence}`;
      pending.set(id, { resolve, reject });
      try {
        socket!.send(JSON.stringify({ id, method, params }));
      } catch {
        pending.delete(id);
        drop();
        reject(toRpcError({ code: "workspace_transport_closed" }));
      }
    });
  }

  function revive(force = false): void {
    if (document.visibilityState !== "visible") return;
    // ControlDeck の枠の中では、親から nonce が届くまで繋げない。読み込み直後は pageshow と focus が先に来る。
    if (proxied && !options.host.nonce()) return;
    if (!proxied && !socket) return; // 単体表示の socket は、使うときにだけ張る
    const now = Date.now();
    if (!force && now - lastReviveAt < REVIVE_THROTTLE_MS) return;
    lastReviveAt = now;
    if (!force && socket && socket.readyState === WebSocket.CONNECTING) return;
    if (!force && socket && socket.readyState === WebSocket.OPEN && now - lastMessageAt < RETURN_GRACE_MS) return;
    drop();
    void connect().catch(() => { /* 次の操作でまた試す */ });
  }

  if (typeof document !== "undefined") {
    document.addEventListener("visibilitychange", () => revive());
    for (const signal of ["pageshow", "online", "focus"]) window.addEventListener(signal, () => revive());
  }

  return {
    proxied, root, call, isOpen, connect, drop, revive,
    onEvent(listener) { eventListeners.add(listener); return () => { eventListeners.delete(listener); }; },
    onDrop(listener) { dropListeners.add(listener); return () => { dropListeners.delete(listener); }; },
  };
}
