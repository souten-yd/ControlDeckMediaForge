import assert from "node:assert/strict";
import test from "node:test";
import { frameDifference } from "../frontend/src/game2d-difference.ts";

test("ignore transparent RGB and differences up to 32, count a changed pixel once", () => {
  const a = Uint8ClampedArray.of(0,0,0,0, 0,0,0,255, 0,0,0,255);
  const b = Uint8ClampedArray.of(255,255,255,0, 32,32,32,255, 33,33,33,255);
  assert.equal(frameDifference(a, b), 1 / 3);
  assert.equal(frameDifference(b, b), 0);
  assert.equal(frameDifference(b, a), frameDifference(a, b));
});

test("an alpha-only change matters and mismatched frames are rejected", () => {
  const a = Uint8ClampedArray.of(0,0,0,0);
  assert.equal(frameDifference(a, Uint8ClampedArray.of(0,0,0,255)), 1);
  assert.throws(() => frameDifference(a, a.slice(1)));
  assert.throws(() => frameDifference(a.slice(1), a.slice(1)));
});
