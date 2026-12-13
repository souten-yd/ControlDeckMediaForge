// 艦船工廠の画面の計算（frontend/src/starship-logic.ts）。
// 目的: 取り付け位置（hardpoints v1）を画面でも設計書 §5 の範囲で検証すること、置く・動かす・種類を変える操作が必ず範囲内の値を作ること、
//       生成の指定の誤り（艦級なし・seed）を送る前に見つけること。
// 根拠: docs/design-starship-foundry.md §5（points 0〜64・id は英数と - _ で一意・座標は画像内・size 1〜512・arc 0〜360 は turret/missile のみ）と
//       §4（classes 1〜6・count 1〜4・extra ≤1500 字）。見本のカタログは tests/fixtures/starship-catalog.json（画面には書かない）。
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import {
  addPoint, defaultAngle, defaultBow, emptyDoc, groupJobs, heading, kindCounts, ladder, lengthText, MAX_POINTS, moveBow, nextId,
  normalAngle, parseSeed, pick, removePoint, requestProblem, updatePoint, validateHardpoints,
} from "../frontend/src/starship-logic.ts";

const catalog = JSON.parse(readFileSync(new URL("./fixtures/starship-catalog.json", import.meta.url), "utf8"));
const codes = (doc) => validateHardpoints(doc).map((problem) => problem.code);

test("設計書 §5 の例はそのまま通る", () => {
  const doc = { version: 1, width: 1344, height: 768, bow: [1200, 384], points: [
    { id: "t1", kind: "turret", x: 820, y: 300, angle: 0, size: 24, arc: 270 },
    { id: "e1", kind: "engine", x: 140, y: 384, angle: 180, size: 40 },
  ] };
  assert.deepEqual(validateHardpoints(doc), []);
});

test("範囲の外・重複・種類違いを見つける", () => {
  const base = emptyDoc("side", 1344, 768);
  const point = (patch) => ({ id: "t1", kind: "turret", x: 10, y: 10, angle: 0, size: 24, ...patch });
  assert.deepEqual(codes({ ...base, points: [point({ x: 1344 })] }), ["outside"]);
  assert.deepEqual(codes({ ...base, points: [point({ y: -1 })] }), ["outside"]);
  assert.deepEqual(codes({ ...base, points: [point({ size: 0 })] }), ["point_size"]);
  assert.deepEqual(codes({ ...base, points: [point({ size: 513 })] }), ["point_size"]);
  assert.deepEqual(codes({ ...base, points: [point({ arc: 361 })] }), ["arc"]);
  assert.deepEqual(codes({ ...base, points: [point({ kind: "engine", arc: 90 })] }), ["arc_kind"]);
  assert.deepEqual(codes({ ...base, points: [point({ kind: "laser" })] }), ["kind"]);
  assert.deepEqual(codes({ ...base, points: [point({ id: "t 1" })] }), ["id"]);
  assert.deepEqual(codes({ ...base, points: [point({}), point({})] }), ["duplicate"]);
  assert.deepEqual(codes({ ...base, bow: [2000, 10] }), ["bow"]);
  assert.deepEqual(codes({ ...base, version: 2 }), ["version"]);
  const many = Array.from({ length: MAX_POINTS + 1 }, (_, index) => point({ id: `t${index}` }));
  assert.deepEqual(codes({ ...base, points: many }), ["too_many"]);
});

test("置いた点は画像の中に収まり、id は種類ごとに空いている番号を使う", () => {
  let doc = emptyDoc("side", 1344, 768);
  let result = addPoint(doc, "turret", 5000.4, -20);
  doc = result.doc;
  assert.equal(result.id, "t1");
  assert.deepEqual([doc.points[0].x, doc.points[0].y], [1343, 0]);
  assert.equal(doc.points[0].arc, 270);
  doc = addPoint(doc, "turret", 10.6, 10.4).doc;
  doc = addPoint(doc, "engine", 20, 20).doc;
  assert.deepEqual(doc.points.map((point) => point.id), ["t1", "t2", "e1"]);
  assert.equal(doc.points[2].arc, undefined);
  doc = removePoint(doc, "t1");
  assert.equal(nextId(doc, "turret"), "t1");
  assert.deepEqual(validateHardpoints(doc), []);
  assert.deepEqual(kindCounts(doc), { turret: 1, missile: 0, engine: 1, light: 0, bridge: 0, hangar: 0, shield: 0 });
});

test("64 件を超えては置けない", () => {
  let doc = emptyDoc("side", 1344, 768);
  for (let index = 0; index < MAX_POINTS; index += 1) doc = addPoint(doc, "light", index, index).doc;
  const result = addPoint(doc, "light", 1, 1);
  assert.equal(result.id, null);
  assert.equal(result.doc, doc);
  assert.deepEqual(validateHardpoints(doc), []);
});

test("向き: 推進器は艦尾へ、ほかは艦首へ。真上の視点は艦首が上", () => {
  const side = emptyDoc("side", 1344, 768);
  assert.deepEqual(side.bow, [1210, 384]);
  assert.equal(heading(side), 0);
  assert.equal(defaultAngle(side, "turret"), 0);
  assert.equal(defaultAngle(side, "engine"), 180);
  const top = emptyDoc("top_down", 1024, 1024);
  assert.deepEqual(defaultBow("top_down", 1024, 1024), [512, 102]);
  assert.equal(heading(top), 270);
  assert.equal(defaultAngle(top, "engine"), 90);
  assert.equal(heading(moveBow(top, 512, 5000)), 90);
  assert.equal(normalAngle(-90), 270);
  assert.equal(normalAngle(360), 0);
});

test("値の書き換えは範囲に収める。種類を変えると id と arc も合わせる", () => {
  let doc = addPoint(emptyDoc("side", 1344, 768), "turret", 100, 100).doc;
  doc = updatePoint(doc, "t1", { angle: 725, size: 9999, arc: 999, x: -5, y: 767.6 });
  assert.deepEqual(doc.points[0], { id: "t1", kind: "turret", x: 0, y: 767, angle: 5, size: 512, arc: 360 });
  doc = updatePoint(doc, "t1", { kind: "engine" });
  assert.equal(doc.points[0].id, "e1");
  assert.equal(doc.points[0].arc, undefined);
  assert.deepEqual(validateHardpoints(doc), []);
  doc = updatePoint(doc, "e1", { kind: "missile" });
  assert.deepEqual([doc.points[0].id, doc.points[0].arc], ["m1", 120]);
});

test("生成の指定: 艦級なし・長すぎる追加の指定・seed の誤りを送る前に見つける", () => {
  const form = { faction: "imperial", classes: ["corvette"], view: "side", extra: "", seed: "" };
  assert.equal(requestProblem(form), null);
  assert.equal(requestProblem({ ...form, classes: [] }), "classes");
  assert.equal(requestProblem({ ...form, faction: "" }), "faction");
  assert.equal(requestProblem({ ...form, extra: "x".repeat(1501) }), "extra");
  assert.equal(requestProblem({ ...form, seed: "12a" }), "seed");
  assert.equal(requestProblem({ ...form, seed: "4294967296" }), "seed");
  assert.equal(parseSeed(" 42 "), 42);
  assert.equal(parseSeed(""), undefined);
});

test("大きさの梯子: 長い艦ほど帯が長く、いちばん小さい艦もつぶれない", () => {
  const widths = ladder(catalog.classes);
  const values = catalog.classes.map((item) => widths[item.id]);
  assert.deepEqual([...values].sort((a, b) => a - b), values);
  assert.equal(values.at(-1), 1);
  assert.ok(values[0] >= 0.14);
  assert.deepEqual(Object.values(ladder([{ id: "a", label: {} }, { id: "b", label: {} }])), [0.5, 1]);
  assert.equal(lengthText(900), "900 m");
  assert.equal(lengthText(2400), "2.4 km");
  assert.equal(lengthText(undefined), "");
});

test("結果は艦級ごと（カタログの並び順）にまとめる。文は画面の言語で選ぶ", () => {
  const jobs = [
    { job_id: "c", ship_class: "battleship", index: 1 }, { job_id: "a", ship_class: "corvette", index: 0 },
    { job_id: "b", ship_class: "battleship", index: 0 }, { job_id: "d", ship_class: "unknown", index: 0 },
  ];
  const groups = groupJobs(jobs, catalog.classes.map((item) => item.id));
  assert.deepEqual(groups.map((group) => [group.shipClass, group.jobs.map((job) => job.job_id)]), [["corvette", ["a"]], ["battleship", ["b", "c"]], ["unknown", ["d"]]]);
  assert.equal(pick(catalog.factions[0].label, "ja"), "銀河帝国型");
  assert.equal(pick(catalog.factions[0].label, "en"), "Imperial");
  assert.equal(pick({ ja: "だけ" }, "en"), "だけ");
  assert.equal(pick(undefined, "ja", "id"), "id");
});
