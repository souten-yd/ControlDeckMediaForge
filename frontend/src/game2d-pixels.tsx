/* ドット絵を出す部品。拡大は必ず整数倍・最近傍（にじませない）。
   絵は data: URL で受け取って canvas へ描く（埋め込みの枠は資産を URL で直接取れない）。 */
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { integerScale } from "./game2d-logic.ts";
import type { Game2dClient, ImageRef } from "./game2d-types.ts";

const cache = new Map<string, Promise<HTMLImageElement>>();
function load(client: Game2dClient, ref: ImageRef): Promise<HTMLImageElement> {
  let pending = cache.get(ref.asset_id);
  if (!pending) {
    pending = client.image(ref).then((url) => new Promise<HTMLImageElement>((resolve, reject) => {
      const image = new Image();
      image.onload = () => resolve(image);
      image.onerror = () => reject(new Error("image_decode_failed"));
      image.src = url;
    }));
    // 失敗は覚えない（次に開いたときにもう一度取りに行く）。
    pending.catch(() => cache.delete(ref.asset_id));
    cache.set(ref.asset_id, pending);
  }
  return pending;
}

/** 絵を読み込む。読み込み中は null、失敗は "failed"。 */
export function usePixelImage(client: Game2dClient, ref: ImageRef | null): HTMLImageElement | null | "failed" {
  const [state, setState] = useState<{ id: string; image: HTMLImageElement | "failed" } | null>(null);
  const id = ref?.asset_id ?? "";
  useEffect(() => {
    if (!ref) return;
    let alive = true;
    load(client, ref).then((image) => { if (alive) setState({ id, image }); }, () => { if (alive) setState({ id, image: "failed" }); });
    return () => { alive = false; };
    // ref は同じ資産なら同じ絵。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [client, id]);
  return state && state.id === id ? state.image : null;
}

/** 絵の一部（sx, sy から size×size）を scale 倍で描く。 */
export function PixelCanvas({ image, sx = 0, sy = 0, size, scale, dim, label }: {
  image: HTMLImageElement | null | "failed"; sx?: number; sy?: number; size: number; scale: number; dim?: boolean; label?: string;
}) {
  const ref = useRef<HTMLCanvasElement>(null);
  useLayoutEffect(() => {
    const canvas = ref.current;
    if (!canvas) return;
    const context = canvas.getContext("2d");
    if (!context) return;
    context.clearRect(0, 0, canvas.width, canvas.height);
    if (!image || image === "failed") return;
    context.imageSmoothingEnabled = false;
    context.drawImage(image, sx, sy, size, size, 0, 0, size * scale, size * scale);
  }, [image, sx, sy, size, scale]);
  const side = size * scale;
  return <canvas ref={ref} className="g2d-pixels" width={side} height={side} style={{ width: side, height: side, opacity: dim ? 0.35 : undefined }}
    role={label ? "img" : undefined} aria-label={label} aria-hidden={label ? undefined : true} data-scale={scale} data-loaded={image && image !== "failed" ? "true" : "false"} />;
}

/** 枠の幅を測る（枠に収まる最大の整数倍を決めるため）。 */
export function useBoxWidth<T extends HTMLElement>(): [React.RefObject<T>, number] {
  const ref = useRef<T>(null);
  const [width, setWidth] = useState(0);
  useLayoutEffect(() => {
    const node = ref.current;
    if (!node) return;
    const measure = () => setWidth(Math.floor(node.clientWidth));
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(node);
    return () => observer.disconnect();
  }, []);
  return [ref, width];
}

/** 1 枚の絵を、決まった枠（box px）に収まる最大の整数倍で出す。 */
export function Sprite({ client, image, box, label }: { client: Game2dClient; image: ImageRef | null; box: number; label?: string }) {
  const loaded = usePixelImage(client, image);
  const size = image ? Math.min(image.width, image.height) : box;
  return (
    <span className="g2d-tile" style={{ width: box, height: box }} data-failed={loaded === "failed" ? "true" : undefined}>
      {image && <PixelCanvas image={loaded} size={size} scale={integerScale(size, box)} label={label} />}
    </span>
  );
}
