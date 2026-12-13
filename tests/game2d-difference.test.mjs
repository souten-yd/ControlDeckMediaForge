import assert from "node:assert/strict";
import test from "node:test";
import { estimateStep, frameDifference } from "../frontend/src/game2d-difference.ts";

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

test("sole displacement accounts for direction and rejects stationary or opaque sequences", () => {
  const row = x => new Uint8ClampedArray(96).fill(255, x, x + 8);
  const right = [36, 28, 20, 12].map(row);
  assert.equal(estimateStep(right), 8);
  assert.equal(estimateStep(right.toReversed()), -8);
  assert.equal(estimateStep([row(12), row(12), row(12), row(12)]), null);
  assert.equal(estimateStep(right.map(r => r.fill(255))), null);
  assert.equal(estimateStep([2, 8, 27, 35].map(row)), null);
});
