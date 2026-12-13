// Flag substantial changes in 8-bit RGBA, ignoring color noise in transparent areas.
// A low ratio is a review hint, not proof that the pose or identity is correct.
export function frameDifference(previous: Uint8ClampedArray, current: Uint8ClampedArray): number {
  if (!current.length || current.length !== previous.length || current.length % 4) throw Error("RGBA dimensions");
  let changed = 0;
  for (let p = 0; p < current.length; p += 4) {
    const a = previous[p + 3], b = current[p + 3];
    if (Math.abs(a - b) > 32) {
      changed++;
      continue;
    }
    for (let c = p; c < p + 3; c++) {
      if (Math.abs(previous[c] * a - current[c] * b) > 32 * 255) {
        changed++;
        break;
      }
    }
  }
  return changed / (current.length / 4);
}
