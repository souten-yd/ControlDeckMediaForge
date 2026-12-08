/* ゲーム素材（2D）の見本。サーバーに繋がず、その場で描いたドット絵で画面の流れだけを動かす。
 *
 * 使うのは (1) 画面の E2E と写し、(2) core の API が入るまでの画面の開発。本番の利用者には出さない
 * （game2d-client.ts が、明示の合図があるときだけこれを選ぶ）。絵は生成モデルの出力ではなく、乱数で描いた図形である。
 * 待ち → 実行 → 完了の順に仕事を進めて、JobCard・待ちの理由の出方も同じ形で確かめられるようにしてある。 */
import { t, type JobView } from "@forge/kit";
import { sheetLayout } from "./game2d-logic.ts";
import type {
  ActionInfo, Animation, AnimationEdit, Candidate, ExportRequest, ExportResult, Frame, Game2dClient, Game2dOptions, ImageRef,
  SpriteOrigin, SpriteProject, SpriteRequest, SpriteSummary, SubjectKind,
} from "./game2d-types.ts";

/* 動作の名前は §8.3（media.sprite.animate の action）と同じ。 */
const ACTIONS: ActionInfo[] = [
  { id: "idle", frames: 4, loop: true, subjects: ["ship", "character", "prop"], preset: true },
  { id: "walk", frames: 6, loop: true, subjects: ["character"], preset: true },
  { id: "run", frames: 6, loop: true, subjects: ["character"] },
  { id: "attack", frames: 4, loop: false, subjects: ["ship", "character"], preset: true },
  { id: "hit", frames: 3, loop: false, subjects: ["ship", "character", "prop"] },
  { id: "die", frames: 5, loop: false, subjects: ["character"] },
  { id: "explode", frames: 6, loop: false, subjects: ["ship", "prop", "effect"], preset: true },
  { id: "bob", frames: 4, loop: true, subjects: ["ship", "character", "prop"], procedural: true },
  { id: "bounce", frames: 4, loop: true, subjects: ["character", "prop"], procedural: true },
  { id: "breathe", frames: 4, loop: true, subjects: ["character"], procedural: true },
  { id: "shake", frames: 4, loop: false, subjects: ["ship", "character", "prop"], procedural: true },
  { id: "flash", frames: 4, loop: false, subjects: ["ship", "character", "prop", "effect"], procedural: true },
];
const AUTO_COLORS = ["#1a1c2c", "#f4f4f4", "#3b5dc9", "#ef7d57", "#41a6f6", "#ffcd75", "#b13e53", "#38b764", "#5d275d", "#a7f070", "#257179", "#73eff7", "#29366f", "#94b0c2", "#566c86", "#333c57",
  "#7a3045", "#c2c3c7", "#ffa300", "#008751", "#83769c", "#ff77a8", "#ffccaa", "#5f574f", "#ab5236", "#00e436", "#29adff", "#fff1e8", "#1d2b53", "#7e2553", "#ffec27", "#ff004d"];
export const DEMO_OPTIONS: Game2dOptions = {
  sizes: [16, 24, 32, 48, 64, 96, 128], default_size: 32,
  // 同梱のパレットの名前は §8.3（pico8・gameboy）。
  palettes: [
    { id: "pico8", name: "PICO-8", name_en: "PICO-8", colors: ["#000000", "#1d2b53", "#7e2553", "#008751", "#ab5236", "#5f574f", "#c2c3c7", "#fff1e8", "#ff004d", "#ffa300", "#ffec27", "#00e436", "#29adff", "#83769c", "#ff77a8", "#ffccaa"] },
    { id: "gameboy", name: "ゲームボーイ風", name_en: "Game Boy style", colors: ["#0f380f", "#306230", "#8bac0f", "#9bbc0f"] },
  ],
  default_palette: "auto", custom_palette_max: 64, auto_colors: [4, 8, 16, 32], default_auto_colors: 16,
  directions: [1, 4, 8], actions: ACTIONS,
  candidate_counts: [2, 4, 6, 8], default_candidates: 4,
  outlines: ["none", "auto"], dithers: ["none", "floyd", "bayer"],
  effect_presets: [
    { id: "fire-explosion", description: "火の爆発", description_en: "Fire explosion" },
    { id: "spark-burst", description: "火花が散る", description_en: "Burst of sparks" },
    { id: "smoke-puff", description: "煙がふわっと出る", description_en: "Puff of smoke" },
  ],
  export_formats: ["sheet", "gif", "apng", "rgb565"], export_scales: [1, 2, 4, 8],
};

/* ── 乱数と色 ─────────────────────────────────────────────────────────── */
function rng(seed: number): () => number {
  let a = seed >>> 0;
  return () => { a = (a + 0x6d2b79f5) >>> 0; let t = a; t = Math.imul(t ^ (t >>> 15), t | 1); t ^= t + Math.imul(t ^ (t >>> 7), t | 61); return ((t ^ (t >>> 14)) >>> 0) / 4294967296; };
}
const rgb = (hex: string): [number, number, number] => [parseInt(hex.slice(1, 3), 16), parseInt(hex.slice(3, 5), 16), parseInt(hex.slice(5, 7), 16)];
const luma = (hex: string): number => { const [r, g, b] = rgb(hex); return 0.299 * r + 0.587 * g + 0.114 * b; };

/** 升目の絵。-1 は透明、ほかはパレットの番号。 */
interface Grid { size: number; cells: Int16Array }
const blank = (size: number): Grid => ({ size, cells: new Int16Array(size * size).fill(-1) });
const at = (grid: Grid, x: number, y: number): number => (x < 0 || y < 0 || x >= grid.size || y >= grid.size ? -1 : grid.cells[y * grid.size + x]);
const put = (grid: Grid, x: number, y: number, value: number): void => { if (x >= 0 && y >= 0 && x < grid.size && y < grid.size) grid.cells[y * grid.size + x] = value; };

/** 種類ごとの輪郭（u は左右 -1〜1、v は上下 0〜1）。 */
function inside(subject: SubjectKind, u: number, v: number, random: () => number, shape: number[]): boolean {
  const a = Math.abs(u);
  if (subject === "ship") {
    const body = a < 0.12 + 0.3 * v + shape[0] * 0.12 && v > 0.08 && v < 0.9;
    const wing = v > 0.45 + shape[1] * 0.15 && v < 0.8 && a < 0.5 + shape[2] * 0.4 && a > 0.1;
    const fin = v > 0.78 && v < 0.94 && a > 0.2 && a < 0.36 + shape[3] * 0.15;
    return body || wing || fin;
  }
  if (subject === "character") {
    const head = Math.hypot(u, (v - 0.26) * 1.6) < 0.3 + shape[0] * 0.06;
    const body = v > 0.4 && v < 0.74 && a < 0.3 + shape[1] * 0.1;
    const arm = v > 0.44 && v < 0.66 && a > 0.3 && a < 0.46 + shape[2] * 0.08;
    const leg = v >= 0.74 && v < 0.95 && a > 0.06 && a < 0.3;
    return head || body || arm || leg;
  }
  if (subject === "prop") {
    const box = a < 0.5 + shape[0] * 0.15 && v > 0.3 - shape[1] * 0.1 && v < 0.92;
    const lid = a < 0.3 && v > 0.18 - shape[1] * 0.08 && v <= 0.3;
    return box || lid;
  }
  const radius = Math.hypot(u, (v - 0.5) * 2);
  const angle = Math.atan2(v - 0.5, u);
  return radius < 0.45 + 0.3 * Math.abs(Math.sin(angle * (3 + Math.round(shape[0] * 3)))) * (0.6 + 0.4 * random());
}

/** 元の絵 1 枚。左右対称に描き、暗い色でふちを取る。 */
function baseSprite(subject: SubjectKind, size: number, seed: number, colors: string[], outline: boolean): Grid {
  const random = rng(seed);
  const order = colors.map((_, index) => index).sort((left, right) => luma(colors[left]) - luma(colors[right]));
  const dark = order[0];
  const pick = () => order[Math.min(order.length - 1, 1 + Math.floor(random() * Math.max(1, order.length - 1)))];
  const main = pick();
  let shade = pick(); if (shade === main) shade = order[Math.max(0, order.indexOf(main) - 1)];
  let accent = pick(); if (accent === main) accent = order[order.length - 1];
  const light = order[order.length - 1];
  const shape = [random(), random(), random(), random()];
  const grid = blank(size);
  const half = Math.ceil(size / 2);
  for (let y = 0; y < size; y += 1) {
    for (let x = 0; x < half; x += 1) {
      const u = (x + 0.5) / size * 2 - 1;
      const v = (y + 0.5) / size;
      if (!inside(subject, u * 1.08, v, random, shape)) continue;
      const roll = random();
      let color = main;
      if (subject === "effect") color = Math.hypot(u, (v - 0.5) * 2) < 0.3 ? light : roll < 0.5 ? accent : main;
      else if (v > 0.62 && roll < 0.55) color = shade;
      else if (roll < 0.12) color = accent;
      else if (Math.abs(u) < 0.16 && v < 0.4 && roll < 0.6) color = light;
      put(grid, x, y, color);
      put(grid, size - 1 - x, y, color);
    }
  }
  if (subject === "character") { // 目
    const eyeY = Math.round(size * 0.26); const eyeX = Math.max(1, Math.round(size * 0.1));
    put(grid, half - 1 - eyeX, eyeY, dark); put(grid, size - half + eyeX, eyeY, dark);
  }
  if (!outline || subject === "effect" || colors.length < 3) return grid;
  const edged = blank(size);
  edged.cells.set(grid.cells);
  for (let y = 0; y < size; y += 1) for (let x = 0; x < size; x += 1) {
    if (at(grid, x, y) !== -1) {
      if (x === 0 || y === 0 || x === size - 1 || y === size - 1) put(edged, x, y, dark);
      continue;
    }
    if (at(grid, x - 1, y) !== -1 || at(grid, x + 1, y) !== -1 || at(grid, x, y - 1) !== -1 || at(grid, x, y + 1) !== -1) put(edged, x, y, dark);
  }
  return edged;
}

const shift = (grid: Grid, dx: number, dy: number, fromRow = 0, toRow = grid.size): Grid => {
  const out = blank(grid.size);
  for (let y = 0; y < grid.size; y += 1) for (let x = 0; x < grid.size; x += 1) {
    const value = at(grid, x, y);
    if (value === -1) continue;
    if (y >= fromRow && y < toRow) put(out, x + dx, y + dy, value); else put(out, x, y, value);
  }
  return out;
};
const mirror = (grid: Grid): Grid => { const out = blank(grid.size); for (let y = 0; y < grid.size; y += 1) for (let x = 0; x < grid.size; x += 1) put(out, grid.size - 1 - x, y, at(grid, x, y)); return out; };
const recolor = (grid: Grid, to: number): Grid => { const out = blank(grid.size); grid.cells.forEach((value, index) => { out.cells[index] = value === -1 ? -1 : to; }); return out; };
/** 中心から外へ散らす（爆発・はじける）。 */
function scatter(grid: Grid, amount: number, seed: number, warm: number[]): Grid {
  const random = rng(seed);
  const out = blank(grid.size);
  const center = (grid.size - 1) / 2;
  for (let y = 0; y < grid.size; y += 1) for (let x = 0; x < grid.size; x += 1) {
    const value = at(grid, x, y);
    if (value === -1 || random() < amount * 0.75) continue;
    const dx = x - center, dy = y - center;
    const push = amount * (0.35 + random() * 0.5);
    put(out, Math.round(x + dx * push), Math.round(y + dy * push), amount > 0.25 && random() < 0.7 ? warm[Math.floor(random() * warm.length)] : value);
  }
  return out;
}

/** 動作ごとのコマ。元の絵をずらす・光らせる・散らす（見本なので単純な動き）。 */
function actionFrames(base: Grid, action: string, count: number, seed: number, colors: string[]): Grid[] {
  const size = base.size;
  const step = Math.max(1, Math.round(size / 24));
  const order = colors.map((_, index) => index).sort((left, right) => luma(colors[left]) - luma(colors[right]));
  const light = order[order.length - 1];
  const warm = [light, order[Math.max(0, order.length - 2)], order[Math.floor(order.length / 2)]];
  const frames: Grid[] = [];
  for (let index = 0; index < count; index += 1) {
    const phase = index / count;
    const wave = Math.round(Math.sin(phase * Math.PI * 2));
    if (action === "idle" || action === "bob" || action === "breathe") frames.push(shift(base, 0, index >= count / 2 ? step : 0, 0, Math.round(size * 0.72)));
    else if (action === "walk" || action === "run") {
      const legs = Math.round(size * 0.74);
      const stride = (action === "run" ? 2 : 1) * step * wave;
      frames.push(shift(shift(base, stride, 0, legs, size), 0, index % 2 ? -step : 0, 0, legs));
    } else if (action === "bounce") frames.push(shift(base, 0, -step * Math.abs(wave) * 2));
    else if (action === "shake") frames.push(shift(base, index % 2 ? step : -step, 0));
    else if (action === "flash") frames.push(index % 2 ? recolor(base, light) : base);
    else if (action === "attack") {
      const lunge = index === 1 || index === 2 ? -2 * step : 0;
      const frame = shift(base, 0, lunge);
      if (index === 1 || index === 2) for (let y = 0; y < step * (index === 1 ? 2 : 4); y += 1) { put(frame, Math.floor(size / 2), y, light); put(frame, Math.ceil(size / 2) - 1, y, light); }
      frames.push(frame);
    } else if (action === "hit") frames.push(index % 2 === 0 ? shift(recolor(base, light), index ? -step : step, 0) : base);
    else if (action === "die") frames.push(shift(base, 0, Math.round(phase * size * 0.5)));
    else if (action === "explode") frames.push(scatter(base, (index + 0.2) / count, seed + index, warm));
    else frames.push(base);
  }
  return frames;
}

/* ── 絵にする ─────────────────────────────────────────────────────────── */
function paint(context: CanvasRenderingContext2D, grid: Grid, colors: string[], ox: number, oy: number): void {
  const image = context.createImageData(grid.size, grid.size);
  grid.cells.forEach((value, index) => {
    if (value === -1) return;
    const [r, g, b] = rgb(colors[value % colors.length]);
    image.data.set([r, g, b, 255], index * 4);
  });
  context.putImageData(image, ox, oy);
}
function canvas(width: number, height: number): [HTMLCanvasElement, CanvasRenderingContext2D] {
  const element = document.createElement("canvas");
  element.width = width; element.height = height;
  return [element, element.getContext("2d")!];
}

export interface DemoSettings {
  /** 仕事の速さ（1 = 見て分かる速さ。E2E は大きくして早く終わらせる）。 */
  speed?: number;
  /** 最初の仕事を GPU の順番待ちから始める（待ちの理由の出方を確かめる）。 */
  wait?: boolean;
  /** 候補作りを失敗させる（失敗の案内の出方を確かめる）。 */
  fail?: string;
}

export function createDemoClient(settings: DemoSettings = {}): Game2dClient {
  const speed = settings.speed ?? 1;
  const images = new Map<string, string>();
  const projects = new Map<string, SpriteProject>();
  const jobs = new Map<string, JobView>();
  const timers = new Map<string, number[]>();
  const listeners = new Set<() => void>();
  let serial = 0;
  let waited = false;
  const notify = () => { for (const listener of [...listeners]) listener(); };
  const store = (element: HTMLCanvasElement): ImageRef => {
    serial += 1;
    const asset_id = `demo:${serial}`;
    images.set(asset_id, element.toDataURL("image/png"));
    return { asset_id, width: element.width, height: element.height };
  };
  const colorsOf = (request: SpriteRequest): string[] => "colors" in request.palette ? request.palette.colors
    : "auto" in request.palette ? AUTO_COLORS.slice(0, Math.max(2, request.palette.auto))
    : (DEMO_OPTIONS.palettes.find((item) => item.id === (request.palette as { preset: string }).preset) ?? DEMO_OPTIONS.palettes[0]).colors;
  const summary = (project: SpriteProject): SpriteSummary => ({
    id: project.id, title: project.title, subject: project.subject, size: project.size, state: project.state, origin: project.origin,
    updated_at: project.updated_at, thumbnail: project.thumbnail, action_count: new Set(project.animations.map((item) => item.action)).size,
  });
  const touch = (project: SpriteProject, patch: Partial<SpriteProject>): SpriteProject => {
    const next = { ...project, ...patch, updated_at: new Date().toISOString() };
    projects.set(next.id, next);
    return next;
  };
  const seedOf = (project: SpriteProject, index: number): number => (project.request.seed ?? 1) * 7919 + index * 104729 + project.id.length;

  function drawCandidates(project: SpriteProject): Candidate[] {
    const count = project.request.candidates ?? DEMO_OPTIONS.default_candidates;
    return Array.from({ length: count }, (_, index) => {
      const [element, context] = canvas(project.size, project.size);
      paint(context, baseSprite(project.subject, project.size, seedOf(project, index + project.candidates.length), project.colors, project.request.outline === "auto"), project.colors, 0, 0);
      return { id: `c${serial + 1}`, image: store(element) };
    });
  }
  function drawAnimations(project: SpriteProject, candidateIndex: number, actions: string[]): Animation[] {
    const base = baseSprite(project.subject, project.size, seedOf(project, candidateIndex), project.colors, project.request.outline === "auto");
    const out: Animation[] = [];
    for (const action of actions) {
      const info = ACTIONS.find((item) => item.id === action);
      const count = project.request.frames_per_action ?? info?.frames ?? 4;
      for (let direction = 0; direction < project.directions; direction += 1) {
        // 見本の向きは、左右反転と 1 ドットのずらしで違いが分かる程度に作る。
        const turned = direction % 2 ? mirror(shift(base, Math.max(1, Math.round(project.size / 16)), 0, 0, Math.round(project.size * 0.4))) : direction >= 2 ? shift(base, -Math.max(1, Math.round(project.size / 16)), 0, 0, Math.round(project.size * 0.4)) : base;
        const grids = actionFrames(turned, action, count, seedOf(project, candidateIndex) + direction, project.colors);
        const [element, context] = canvas(project.size * grids.length, project.size);
        grids.forEach((grid, index) => paint(context, grid, project.colors, index * project.size, 0));
        const frames: Frame[] = grids.map((_, index) => ({ id: `${action}-${direction}-${index}`, x: index * project.size, y: 0, duration_ms: action === "idle" ? 250 : 125, enabled: true }));
        out.push({ action, direction, loop: info?.loop ?? true, sheet: store(element), frames });
      }
    }
    return out;
  }

  /** 仕事を 待ち → 実行（進み具合つき）→ 完了 の順に進める。 */
  function run(project: SpriteProject, title: string, stages: string[], finish: (current: SpriteProject) => Partial<SpriteProject>): SpriteProject {
    serial += 1;
    const id = `demo-job-${serial}`;
    const base: JobView = { id, title, subtitle: project.title, state: "queued", progress: null };
    const startWaiting = settings.wait && !waited;
    waited = true;
    jobs.set(id, startWaiting ? { ...base, state: "waiting", wait: { reason: "held_by_other_owner", queue_position: 2, eta_sec: 40, eta_confidence: "estimated", blocking: ["llm"] } } : base);
    const mine: number[] = [];
    timers.set(id, mine);
    const later = (ms: number, action: () => void) => mine.push(window.setTimeout(action, ms / speed));
    const lead = startWaiting ? 2600 : 300;
    const steps = 8;
    for (let step = 1; step <= steps; step += 1) {
      later(lead + step * 260, () => {
        jobs.set(id, { ...base, state: "running", progress: step / (steps + 1), message: stages[Math.min(stages.length - 1, Math.floor((step - 1) / steps * stages.length))] });
        notify();
      });
    }
    later(lead + (steps + 1) * 260, () => {
      const current = projects.get(project.id);
      if (!current) return;
      if (settings.fail && current.state === "generating") {
        jobs.set(id, { ...base, state: "failed", progress: null, error: { code: settings.fail } });
        touch(current, { state: "failed", job_id: null, error_code: settings.fail });
      } else {
        jobs.set(id, { ...base, state: "succeeded", progress: 1 });
        touch(current, { ...finish(current), job_id: null });
      }
      notify();
    });
    return touch(project, { job_id: id });
  }

  const stages = (kind: "c" | "f"): string[] => [1, 2, 3].map((step) => t(`game2d.demo.stage.${kind}${step}`));
  const startCandidates = (project: SpriteProject): SpriteProject =>
    run(touch(project, { state: "generating", error_code: null }), t("game2d.job.candidates"), stages("c"), (current) => {
      const candidates = [...drawCandidates(current)];
      return { state: "choosing", candidates, thumbnail: candidates[0]?.image ?? null };
    });

  function make(request: SpriteRequest, origin: SpriteOrigin, title?: string): SpriteProject {
    serial += 1;
    const id = `demo-sprite-${serial}`;
    const project: SpriteProject = {
      id, title: title ?? (request.description.trim().slice(0, 40) || request.effect_preset || ""), subject: request.subject, size: request.size, state: "generating", origin,
      updated_at: new Date().toISOString(), thumbnail: null, action_count: 0, request, colors: colorsOf(request), directions: request.directions,
      job_id: null, candidates: [], chosen_candidate_id: null, animations: [], error_code: null,
    };
    projects.set(id, project);
    return project;
  }
  /** 画面の外（OpenCode・CLI）で作った素材が同じ一覧に並ぶ様子の見本。 */
  function seedLibrary(): void {
    const samples: [SubjectKind, SpriteOrigin, number, string][] = [["ship", "agent", 32, "pico8"], ["character", "cli", 48, "pico8"], ["effect", "agent", 32, "gameboy"]];
    samples.forEach(([subject, origin, size, preset], index) => {
      const info = ACTIONS.filter((item) => item.subjects.includes(subject) && item.preset).map((item) => item.id);
      const project = make({ subject, description: t(`game2d.sample.${subject}`), size, palette: { preset }, directions: 1, actions: info, seed: 11 + index }, origin);
      const candidates = drawCandidates({ ...project, request: { ...project.request, candidates: 1 } });
      touch(project, { state: "ready", candidates, chosen_candidate_id: candidates[0].id, thumbnail: candidates[0].image, animations: drawAnimations(project, 0, info), updated_at: new Date(Date.now() - (index + 1) * 5400_000).toISOString() });
    });
  }
  let seeded = false;
  const ensure = (id: string): SpriteProject => { const project = projects.get(id); if (!project) throw { code: "not_found" }; return project; };

  return {
    demo: true,
    options: async () => DEMO_OPTIONS,
    tools: async () => [],
    installTool: async () => [],
    list: async () => { if (!seeded) { seeded = true; seedLibrary(); } return [...projects.values()].map(summary).sort((left, right) => right.updated_at.localeCompare(left.updated_at)); },
    get: async (id) => ensure(id),
    create: async (request) => startCandidates(make(request, "workspace")),
    regenerate: async (id) => startCandidates(touch(ensure(id), { chosen_candidate_id: null, animations: [] })),
    animate: async (id, candidateId, actions) => {
      const project = ensure(id);
      const index = Math.max(0, project.candidates.findIndex((item) => item.id === candidateId));
      const chosen = project.candidates[index];
      return run(touch(project, { state: "animating", chosen_candidate_id: chosen.id, thumbnail: chosen.image, request: { ...project.request, actions } }), t("game2d.job.frames"), stages("f"), (current) => {
        const keep = current.animations.filter((item) => !actions.includes(item.action));
        return { state: "ready", animations: [...keep, ...drawAnimations(current, index, actions)] };
      });
    },
    saveAnimation: async (id, edit: AnimationEdit) => {
      const project = ensure(id);
      const animations = project.animations.map((animation) => {
        if (animation.action !== edit.action || animation.direction !== edit.direction) return animation;
        const byId = new Map(animation.frames.map((frame) => [frame.id, frame]));
        return { ...animation, loop: edit.loop, frames: edit.frames.flatMap((item) => { const frame = byId.get(item.id); return frame ? [{ ...frame, duration_ms: item.duration_ms, enabled: item.enabled }] : []; }) };
      });
      return touch(project, { animations });
    },
    export: async (id, request: ExportRequest): Promise<ExportResult> => {
      // 見本はシート（PNG + JSON）だけをその場で作る。GIF・APNG の符号化はサーバーの仕事で、見本では作らない。
      if (request.format !== "sheet") throw { code: "game2d_demo_export_unavailable" };
      const project = ensure(id);
      const chosen = project.animations.filter((item) => request.actions.length === 0 || request.actions.includes(item.action));
      const layout = sheetLayout(chosen, project.size);
      const [element, context] = canvas(layout.width * request.scale, layout.height * request.scale);
      context.imageSmoothingEnabled = false;
      const sheets = new Map<string, HTMLImageElement>();
      for (const animation of chosen) {
        const image = new Image();
        image.src = images.get(animation.sheet.asset_id) ?? "";
        await image.decode();
        sheets.set(`${animation.action}/${animation.direction}`, image);
      }
      for (const row of layout.rows) for (const frame of row.frames) {
        context.drawImage(sheets.get(`${row.action}/${row.direction}`)!, frame.from.x, frame.from.y, project.size, project.size, frame.x * request.scale, frame.y * request.scale, project.size * request.scale, project.size * request.scale);
      }
      const name = `sprite-${project.id.replace(/^demo-sprite-/, "")}`;
      const meta = {
        meta: { image: `${name}.png`, size: { w: element.width, h: element.height }, scale: request.scale, frame: { w: project.size * request.scale, h: project.size * request.scale } },
        animations: layout.rows.map((row) => ({ action: row.action, direction: row.direction, loop: row.loop, frames: row.frames.map((frame) => ({ x: frame.x * request.scale, y: frame.y * request.scale, duration_ms: frame.duration_ms })) })),
      };
      return { files: [
        { filename: `${name}.png`, mime_type: "image/png", data_url: element.toDataURL("image/png") },
        { filename: `${name}.json`, mime_type: "application/json", data_url: `data:application/json;charset=utf-8,${encodeURIComponent(JSON.stringify(meta, null, 2))}` },
      ] };
    },
    image: async (ref) => { const url = images.get(ref.asset_id); if (!url) throw { code: "not_found" }; return url; },
    job: (id) => jobs.get(id) ?? null,
    cancel: async (jobId) => {
      for (const timer of timers.get(jobId) ?? []) window.clearTimeout(timer);
      const job = jobs.get(jobId);
      if (job) jobs.set(jobId, { ...job, state: "canceled", progress: null, wait: null });
      for (const project of projects.values()) if (project.job_id === jobId) touch(project, { job_id: null, state: project.chosen_candidate_id ? (project.animations.length ? "ready" : "choosing") : project.candidates.length ? "choosing" : "failed", error_code: "canceled" });
      notify();
    },
    subscribe: (listener) => { listeners.add(listener); return () => listeners.delete(listener); },
  };
}
