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

// Track the horizontal centres of opaque soles near the lowest contact line.
// Reject cropped backgrounds, ambiguous matches and irregular motion.
export function estimateStep(rows: Uint8ClampedArray[]): number | null {
  if (rows.length < 4) return null;
  const soles = rows.map(row => {
    const spans: { center: number; length: number }[] = [];
    let start = 0;
    for (let x = 0; x < row.length; x++) {
      if (row[x] >= 128) continue;
      if (start > 0 && x - start >= 4) spans.push({ center: (start + x) / 2, length: x - start });
      start = x + 1;
    }
    return spans;
  });
  const votes = new Map<number, number>();
  soles.forEach((feet, i) => {
    const next = soles[(i + 1) % soles.length];
    const shifts = new Set<number>();
    for (const a of feet) {
      const matches = next.filter(b => Math.abs(a.length - b.length) <= 2 && Math.abs(a.center - b.center) <= 64);
      if (matches.length === 1) shifts.add(Math.round(a.center - matches[0].center));
    }
    if (shifts.size === 1) {
      const [shift] = shifts;
      votes.set(shift, (votes.get(shift) ?? 0) + 1);
    }
  });
  for (const [step, votesForStep] of votes) {
    if (step && votesForStep > rows.length / 2) return step;
  }
  return null;
}
