// ゲーム素材（2D）の画面の計算（frontend/src/game2d-logic.ts）。
// 目的: 拡大が必ず整数倍になること、外したコマが再生・書き出しに入らないこと、自分のパレットの読み取り。
// 根拠: 利用者の依頼（2026-12-08）「拡大は整数倍・にじませない」「書き出しはシート PNG＋JSON」。
import assert from "node:assert/strict";
import test from "node:test";
import {
  directionKeys, fpsToMs, frameAt, integerScale, moveFrame, parsePalette, playable, requestProblem, sheetLayout, uniformFps,
} from "../frontend/src/game2d-logic.ts";

test("拡大は枠に収まる最大の整数倍で、1 倍より小さくしない", () => {
  assert.equal(integerScale(32, 384), 12);
  assert.equal(integerScale(32, 230), 7);
  assert.equal(integerScale(48, 100), 2);
  assert.equal(integerScale(128, 100), 1);
  assert.equal(integerScale(16, 4000), 16);
  assert.equal(integerScale(0, 100), 1);
});

test("コマは長さに応じて進み、ループしない動きは最後のコマで止まる", () => {
  const frames = [{ duration_ms: 100 }, { duration_ms: 300 }, { duration_ms: 100 }];
  assert.deepEqual([0, 99, 100, 399, 400, 499].map((at) => frameAt(frames, at, true)), [0, 0, 1, 1, 2, 2]);
  assert.equal(frameAt(frames, 500, true), 0);
  assert.equal(frameAt(frames, 650, true), 1);
  assert.equal(frameAt(frames, 5000, false), 2);
  assert.equal(frameAt([], 10, true), -1);
});

test("コマの並べ替えは端で何もしない", () => {
  assert.deepEqual(moveFrame(["a", "b", "c"], 0, 1), ["b", "a", "c"]);
  assert.deepEqual(moveFrame(["a", "b", "c"], 2, -1), ["a", "c", "b"]);
  const same = ["a", "b"];
  assert.equal(moveFrame(same, 0, -1), same);
  assert.equal(moveFrame(same, 1, 1), same);
});

test("速さの札は、コマの長さがそろっているときだけ選ばれる", () => {
  assert.equal(fpsToMs(8), 125);
  assert.equal(uniformFps([{ duration_ms: 125 }, { duration_ms: 125 }], [4, 8, 12]), 8);
  assert.equal(uniformFps([{ duration_ms: 125 }, { duration_ms: 250 }], [4, 8, 12]), null);
  assert.equal(uniformFps([{ duration_ms: 90 }], [4, 8, 12]), null);
});

test("自分のパレット: #RGB と # なしを読み、重複を除き、読めないものを返す", () => {
  const parsed = parsePalette("#102040, 3B5DC9\n#fff #FFFFFF zzz #12", 8);
  assert.deepEqual(parsed.colors, ["#102040", "#3b5dc9", "#ffffff"]);
  assert.deepEqual(parsed.bad, ["zzz", "#12"]);
  assert.equal(parsed.over, false);
  const many = parsePalette("#000 #111 #222 #333", 3);
  assert.equal(many.colors.length, 3);
  assert.equal(many.over, true);
});

test("送る前に足りないものを 1 つ返す", () => {
  const base = { subject: "ship", description: "青い機体", size: 32, palette: { preset: "retro16" }, directions: 1, actions: ["idle"] };
  assert.equal(requestProblem(base), null);
  assert.equal(requestProblem({ ...base, description: "  " }), "description");
  assert.equal(requestProblem({ ...base, palette: { colors: ["#000000"] } }), "palette");
  assert.equal(requestProblem({ ...base, actions: [] }), "actions");
});

test("シートの並び: 1 行 = 1 つの動作、外したコマと空の行は入れない", () => {
  const frame = (id, enabled = true) => ({ id, x: 0, y: 0, duration_ms: 100, enabled });
  const sheet = { asset_id: "a", width: 96, height: 32 };
  const layout = sheetLayout([
    { action: "idle", direction: 0, loop: true, sheet, frames: [frame("a"), frame("b", false), frame("c")] },
    { action: "hit", direction: 0, loop: false, sheet, frames: [frame("d", false)] },
    { action: "walk", direction: 0, loop: true, sheet, frames: [frame("e"), frame("f"), frame("g")] },
  ], 32);
  assert.equal(playable([frame("a"), frame("b", false)]).length, 1);
  assert.deepEqual(layout.rows.map((row) => [row.action, row.frames.length]), [["idle", 2], ["walk", 3]]);
  assert.deepEqual(layout.rows[0].frames.map((item) => [item.from.id, item.x, item.y]), [["a", 0, 0], ["c", 32, 0]]);
  assert.equal(layout.rows[1].frames[2].y, 32);
  assert.deepEqual([layout.width, layout.height], [96, 64]);
});

test("向きの名前は方向数で決まる", () => {
  assert.deepEqual(directionKeys(1), ["side"]);
  assert.equal(directionKeys(4).length, 4);
  assert.equal(directionKeys(8).length, 8);
});
