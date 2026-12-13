// メカ工房の計算（frontend/src/mech-logic.ts と game2d-rig.ts）の結果を fixture に書き出す。
// Python の backend（backend/mediaforge/mech.py・mech_rig.py）が同じ値を出すことを tests/test_mech.py が突き合わせる。正は TS 側。
// 使い方: node scripts/mech_fixture.mjs [--out tests/fixtures/mech/logic.json]   （--check で今の fixture と同じかだけ確かめる）
import { readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { pose } from "../frontend/src/game2d-rig.ts";
import { assemble, defaultTemplate, emptyBlueprint, motionReport, ownMounts, recipeFor, templateRecord, templatesFor, toRig, unionMask, validateSegment } from "../frontend/src/mech-logic.ts";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const arg = (name, fallback) => { const at = process.argv.indexOf(`--${name}`); return at > 0 ? process.argv[at + 1] : fallback; };
const out = arg("out", join(root, "tests/fixtures/mech/logic.json"));
const catalog = { ...JSON.parse(readFileSync(join(root, "creative/parts.json"), "utf8")), civilizations: JSON.parse(readFileSync(join(root, "creative/civilizations.json"), "utf8")).civilizations };
const frameOf = (id) => catalog.frames.find((frame) => frame.id === id);

function build(frameId, { all = false, tweak } = {}) {
  const frame = frameOf(frameId), parts = {}, blueprint = emptyBlueprint("imperial", frame);
  for (const mount of ownMounts(frame)) {
    if (!mount.required && !mount.default?.on && !all) continue;
    const template = catalog.parts.find((part) => part.id === defaultTemplate(catalog, mount));
    const record = templateRecord(template, "imperial", `p-${mount.id}`);
    parts[record.part_id] = record;
    blueprint.mounts[mount.id] = { part: record.part_id };
  }
  if (tweak) tweak(blueprint, parts);
  const assembly = assemble(blueprint, frame, parts);
  const exported = toRig(assembly, frame, blueprint);
  return { frame: frameId, blueprint, parts, assembly, exported, report: motionReport(exported.rig, exported.arcs) };
}
const cases = {};
for (const frame of catalog.frames) {
  cases[`${frame.id}/default`] = build(frame.id);
  cases[`${frame.id}/all`] = build(frame.id, { all: true });
}
// 設計図の値（角度・縮尺・手前/奥・z）と、継ぎ手を動かした部品（付く位置・回転の範囲を変える）の経路
cases["biped/tweaked"] = build("biped", {
  all: true,
  tweak(blueprint, parts) {
    blueprint.mounts.arm = { part: "p-arm", angle: -12, scale: 0.66, behind: true, z: 90 };
    blueprint.mounts.torso = { part: "p-torso", angle: 3 };
    blueprint.motion = { step: 6, lift: 20, joint: 10 };
    const arm = parts["p-arm"];
    arm.segments[0].hardpoints.points.find((point) => point.id === "elbow").arc = 80;
    arm.segments[1].hardpoints.points.find((point) => point.id === "elbow").x += 4;
    parts["p-leg"].segments[0].hardpoints.points.find((point) => point.id === "knee").y -= 9;
  },
});
cases["biped/missing-and-unready"] = build("biped", { tweak(blueprint, parts) { blueprint.mounts.head = { part: null }; parts["p-arm"].state = "generating"; delete blueprint.mounts.back; } });
cases["quad/rejected"] = build("quad", { all: true, tweak(blueprint, parts) {
  const hand = parts["p-arm"].segments[1].hardpoints.points.find((point) => point.id === "hand");
  hand.accepts = ["back"];
} });

const poses = {};
for (const key of ["biped/default", "quad/default", "biped/tweaked"]) {
  const item = cases[key];
  if (!item) continue;
  poses[key] = {};
  for (const action of ["idle", "walk", "attack", "walkAttack"]) poses[key][action] = [0, 1, 4, 7, 8, 11, 15].map((frame) => pose(item.exported.rig, action, frame));
}
const boxes = [
  [[0, 0, 10, 10], [5, 5, 20, 20], [30, 0, 40, 30]],
  [[0.4, 0.2, 10.6, 9.1], [10, 0, 22, 9], [3, 9, 8, 30]],
  [[10, 10, 10, 20], [1, 1, 3, 3]],
  [[0, 0, 100, 50], [20, 10, 60, 40], [20, 60, 60, 90]],
];
const masks = boxes.map((list) => ({ boxes: list, mask: unionMask(list) }));
const doc = (points, extra = {}) => ({ version: 1, width: 100, height: 60, bow: [99, 30], points, ...extra });
const validate = [
  ["ok", doc([{ id: "hip", kind: "socket", role: "plug", x: 10, y: 10, angle: 90, size: 20 }, { id: "knee", kind: "socket", role: "socket", x: 50, y: 59, angle: 130, size: 24, arc: 150, accepts: ["leg.lower"], layer: "under" }, { id: "eye", kind: "light", x: 99, y: 0, angle: 0, size: 5 }])],
  ["two-plugs", doc([{ id: "a", kind: "socket", role: "plug", x: 1, y: 1, angle: 0, size: 4 }, { id: "b", kind: "socket", role: "plug", x: 2, y: 2, angle: 0, size: 4 }])],
  ["role-missing", doc([{ id: "a", kind: "socket", x: 1, y: 1, angle: 0, size: 4 }])],
  ["role-on-light", doc([{ id: "a", kind: "light", role: "plug", x: 1, y: 1, angle: 0, size: 4 }])],
  ["accepts-on-light", doc([{ id: "a", kind: "light", accepts: ["arm"], x: 1, y: 1, angle: 0, size: 4 }])],
  ["outside", doc([{ id: "a", kind: "light", x: 100, y: 1, angle: 0, size: 4 }])],
  ["duplicate", doc([{ id: "a", kind: "light", x: 1, y: 1, angle: 0, size: 4 }, { id: "a", kind: "light", x: 2, y: 1, angle: 0, size: 4 }])],
  ["size", doc([{ id: "a", kind: "light", x: 1, y: 1, angle: 0, size: 513 }])],
  ["arc", doc([{ id: "a", kind: "socket", role: "socket", x: 1, y: 1, angle: 0, size: 4, arc: 361 }])],
  ["bad-id", doc([{ id: "a b", kind: "light", x: 1, y: 1, angle: 0, size: 4 }])],
].map(([name, value]) => ({ name, doc: value, problems: validateSegment(value).map((problem) => problem.code) }));
const recipes = {
  table: [{ slot: "*", family: "*", recipe: "d" }, { slot: "*", family: "bio", recipe: "f" }, { slot: "leg", family: "*", recipe: "s" }, { slot: "leg", family: "bio", recipe: "sf" }],
  asks: [["leg", "bio"], ["leg", "heavy"], ["arm", "bio"], ["arm", "heavy"]].map(([slot, family]) => ({ slot, family, recipe: recipeFor({ recipe_table: [{ slot: "*", family: "*", recipe: "d" }, { slot: "*", family: "bio", recipe: "f" }, { slot: "leg", family: "*", recipe: "s" }, { slot: "leg", family: "bio", recipe: "sf" }] }, slot, family) })),
};
const defaults = Object.fromEntries(catalog.frames.map((frame) => [frame.id, Object.fromEntries(frame.mounts.map((mount) => [mount.id, defaultTemplate(catalog, mount)]))]));
const templates = Object.fromEntries(catalog.frames.map((frame) => [frame.id, Object.fromEntries(frame.mounts.map((mount) => [mount.id, templatesFor(catalog, mount).map((part) => part.id)]))]));
const text = JSON.stringify({ cases, poses, masks, validate, recipes, defaults, templates }) + "\n";
if (process.argv.includes("--check")) {
  const same = readFileSync(out, "utf8") === text;
  console.log(same ? "fixture is up to date" : "fixture is STALE: run node scripts/mech_fixture.mjs");
  process.exit(same ? 0 : 1);
}
writeFileSync(out, text);
console.log(`wrote ${out} (${text.length} bytes, ${Object.keys(cases).length} cases)`);
