// メカ工房の計算（frontend/src/mech-logic.ts）の試験。
// 目的: 部品を継ぎ手でつないだ姿の座標が合うこと、関節設定（Rig v1）へ書き出した形を既存の parseRig / pose がそのまま受けること。
// 根拠: docs/design-mech-workshop.md §4（継ぎ手）・§5（設計図）・§6（関節設定への変換）。目録は同梱の creative/parts.json をそのまま使う。
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { actions, count, walks, parseRig, pose } from "../frontend/src/game2d-rig.ts";
import {
  apply, assemble, defaultTemplate, emptyBlueprint, invert, layoutPart, matrix, motionReport, ownMounts, plugAfterShift, plugOf, recipeFor, socketAt, socketOf,
  templateRecord, templatesFor, toRig, unionMask, updateSocket, validateSegment,
} from "../frontend/src/mech-logic.ts";

const catalog = { ...JSON.parse(readFileSync(new URL("../creative/parts.json", import.meta.url), "utf8")), civilizations: JSON.parse(readFileSync(new URL("../creative/civilizations.json", import.meta.url), "utf8")).civilizations };
const frameOf = (id) => catalog.frames.find((frame) => frame.id === id);
/** 型の既定の部品で組んだ設計図（任意の枠は on のものだけ。all なら全部）。 */
function build(frameId, { all = false } = {}) {
  const frame = frameOf(frameId), parts = {}, blueprint = emptyBlueprint("imperial", frame);
  for (const mount of ownMounts(frame)) {
    if (!mount.required && !mount.default?.on && !all) continue;
    const template = catalog.parts.find((part) => part.id === defaultTemplate(catalog, mount));
    const record = templateRecord(template, "imperial", `p-${mount.id}`);
    parts[record.part_id] = record;
    blueprint.mounts[mount.id] = { part: record.part_id };
  }
  return { frame, parts, blueprint, assembly: assemble(blueprint, frame, parts) };
}
const near = (a, b, eps = 0.011) => Math.abs(a[0] - b[0]) <= eps && Math.abs(a[1] - b[1]) <= eps;
const placedOf = (assembly, key) => assembly.placed.find((item) => item.key === key);

test("目録: 型・枠・系統・部品の形が設計書どおりで、継ぎ手はどれも検証を通る", () => {
  assert.deepEqual(catalog.frames.map((frame) => frame.id), ["biped", "reverse", "quad", "tank", "hover"]);
  assert.deepEqual(catalog.slots.map((slot) => slot.id), ["torso", "head", "arm", "leg", "back", "weapon", "turret", "bio", "special"]);
  assert.deepEqual(catalog.families.map((family) => family.id), ["simple", "standard", "heavy", "bio", "advanced", "experimental"]);
  assert.deepEqual(catalog.slots.find((slot) => slot.id === "weapon").variants.map((item) => item.id), ["ballistic", "cannon", "missile", "optical", "melee"]);
  const ids = new Set();
  for (const part of catalog.parts) {
    assert.ok(!ids.has(part.id), part.id); ids.add(part.id);
    assert.ok(part.label.ja && part.label.en && part.prompt, part.id);
    part.segments.forEach((segment, index) => {
      const doc = templateRecord(part, "x", "p").segments[index].hardpoints;
      assert.deepEqual(validateSegment(doc), [], `${part.id}.${segment.id}`);
      // 先頭の節は親へ付く点を 1 つ持つ（胴は土台なので持たない）。2 つめ以降は前の節の継ぎ手に付く。
      if (part.slot !== "torso") assert.ok(plugOf(doc), `${part.id}.${segment.id} plug`);
      if (index > 0) assert.ok(part.segments.slice(0, index).some((before) => before.points.some((point) => point.id === segment.attach && point.role === "socket")), `${part.id}.${segment.id} attach`);
    });
  }
  // どの型のどの取り付け口にも、既定の部品があり、付く先の継ぎ手が親の部品にある。
  for (const frame of catalog.frames) for (const mount of frame.mounts) {
    assert.ok(templatesFor(catalog, mount).length > 0, `${frame.id}.${mount.id}`);
    if (!mount.parent) continue;
    const parent = frame.mounts.find((item) => item.id === mount.parent);
    for (const template of templatesFor(catalog, parent)) assert.ok(template.segments.some((segment) => segment.points.some((point) => point.id === mount.socket && point.role === "socket")), `${frame.id}.${mount.id} → ${template.id}.${mount.socket}`);
  }
  // 特定の作品・会社を連想させる語を目録に書かない。
  assert.ok(!/gundam|zaku|armored core|macross|evangelion|transformer|metal gear|titanfall|battletech|warhammer|zoid/i.test(JSON.stringify(catalog.parts) + JSON.stringify(catalog.frames)));
});

test("生成の組: 枠と系統が合う行 → 枠 → 系統 → * の順に選ぶ", () => {
  const table = { recipe_table: [{ slot: "*", family: "*", recipe: "d" }, { slot: "*", family: "bio", recipe: "f" }, { slot: "leg", family: "*", recipe: "s" }, { slot: "leg", family: "bio", recipe: "sf" }] };
  assert.equal(recipeFor(table, "leg", "bio"), "sf");
  assert.equal(recipeFor(table, "leg", "heavy"), "s");
  assert.equal(recipeFor(table, "arm", "bio"), "f");
  assert.equal(recipeFor(table, "arm", "heavy"), "d");
  assert.equal(recipeFor(catalog, "weapon", "advanced"), "default");
});

test("行列: 継ぎ手を置いた点が中心になり、逆行列で元へ戻る", () => {
  const m = matrix([100, 50], 30, 0.5, [20, 10]);
  assert.ok(near(apply(m, 20, 10), [100, 50], 1e-9));
  // 右へ 10 px の点は、30° 回して半分に縮めた先（時計回り・y は下向き）。
  assert.ok(near(apply(m, 30, 10), [100 + 5 * Math.cos(Math.PI / 6), 50 + 5 * Math.sin(Math.PI / 6)], 1e-9));
  assert.ok(near(apply(invert(m), ...apply(m, 7, 3)), [7, 3], 1e-9));
});

test("組み立て: 子の付く点が親の受ける点に重なり、向きは継ぎ手の角度の差で決まる", () => {
  for (const frameId of ["biped", "reverse", "quad", "tank", "hover"]) {
    const { frame, parts, blueprint, assembly } = build(frameId, { all: true });
    assert.deepEqual(assembly.problems, [], frameId);
    // 胴は型が決めた場所に、型が決めた継ぎ手で置かれる。
    const torso = placedOf(assembly, "torso.main"), root = socketOf(parts["p-torso"].segments[0].hardpoints, frame.root.socket);
    assert.ok(near(apply(torso.matrix, root.x, root.y), frame.root.at, 1e-9));
    assert.equal(assembly.joints.length, assembly.placed.length - 1);
    for (const joint of assembly.joints) {
      const child = placedOf(assembly, joint.key), parent = placedOf(assembly, joint.parent);
      const socket = socketOf(parts[joint.parentPart].segments[parent.index].hardpoints, joint.socket);
      const plug = plugOf(parts[joint.part].segments[child.index].hardpoints);
      assert.ok(near(apply(parent.matrix, socket.x, socket.y), [joint.x, joint.y]), `${frameId} ${joint.key} 受ける点`);
      assert.ok(near(apply(child.matrix, plug.x, plug.y), [joint.x, joint.y]), `${frameId} ${joint.key} 付く点`);
      assert.ok(Math.abs(((child.rotation - (parent.rotation + socket.angle - plug.angle)) % 360)) < 1e-9, `${frameId} ${joint.key} 向き`);
      assert.equal(child.scale, frame.scale);
    }
    // 反対側の写しは同じ部品を暗く・奥に置く。
    for (const mount of frame.mounts.filter((item) => item.mirror)) {
      const copy = assembly.placed.filter((item) => item.mount === mount.id), source = assembly.placed.filter((item) => item.mount === mount.mirror);
      assert.equal(copy.length, source.length, `${frameId} ${mount.id}`);
      assert.ok(copy.every((item, index) => item.part === source[index].part && item.behind === Boolean(mount.behind) && (item.shade < 1) === Boolean(mount.behind)));
    }
    // 描く順: 奥の手足が先、手前の手足が後。足は同じ高さ。全体が canvas に収まる。
    const firstFront = assembly.placed.findIndex((item) => !item.behind);
    assert.ok(assembly.placed.slice(firstFront).every((item) => !item.behind), frameId);
    assert.ok(assembly.ground > frame.root.at[1] && assembly.ground < frame.canvas.height, `${frameId} ground ${assembly.ground}`);
    assert.equal(blueprint.frame, frameId);
  }
});

test("組み立て: 付け根の角度・大きさ・手前/奥は設計図の値で変わり、足りない部品は知らせる", () => {
  const { frame, parts, blueprint } = build("biped");
  const base = assemble(blueprint, frame, parts);
  const turned = assemble({ ...blueprint, mounts: { ...blueprint.mounts, arm: { ...blueprint.mounts.arm, angle: 40, scale: 0.9, behind: true } } }, frame, parts);
  const before = placedOf(base, "arm.upper"), after = placedOf(turned, "arm.upper");
  assert.equal(after.rotation - before.rotation, 40);
  assert.equal(after.scale, 0.9);
  assert.ok(after.behind && placedOf(turned, "weapon.main").behind, "持たせた武器は腕と同じ側");
  assert.deepEqual([base.joints.find((joint) => joint.key === "arm.upper").x, base.joints.find((joint) => joint.key === "arm.upper").y], [turned.joints.find((joint) => joint.key === "arm.upper").x, turned.joints.find((joint) => joint.key === "arm.upper").y]);
  // 反対側の腕は、同じ部品・同じ角度の足し引きを使う。
  assert.equal(placedOf(turned, "arm_far.upper").rotation - placedOf(base, "arm_far.upper").rotation, 40);

  const missing = assemble({ ...blueprint, mounts: { ...blueprint.mounts, leg: { part: null }, arm: { part: null } } }, frame, parts);
  assert.deepEqual(missing.problems.map((problem) => `${problem.code}:${problem.mount}`).sort(), ["missing:arm", "missing:leg"]);
  assert.ok(!missing.placed.some((item) => item.mount === "weapon"), "腕が無ければ手の武器も付かない");
  const waiting = assemble(blueprint, frame, { ...parts, "p-head": { ...parts["p-head"], state: "generating" } });
  assert.deepEqual(waiting.problems, [{ code: "not_ready", mount: "head" }]);
});

test("継ぎ手を動かす: 受ける点は親の絵の座標へ、付く点は子をずらした分だけ動く", () => {
  const { frame, parts, blueprint, assembly } = build("biped");
  const joint = assembly.joints.find((item) => item.key === "arm.upper");
  // 受ける点を canvas で (+12, −6) へ。胴は回っていないので、絵の中では縮尺で割った分だけ動く。
  const socket = socketOf(parts["p-torso"].segments[0].hardpoints, "shoulder");
  assert.deepEqual(socketAt(assembly, joint, joint.x + 12, joint.y - 6), [socket.x + 20, socket.y - 10]);
  const movedTorso = updateSocket(parts["p-torso"], "main", "shoulder", { x: socket.x + 20, y: socket.y - 10 });
  const moved = assemble(blueprint, frame, { ...parts, "p-torso": movedTorso });
  assert.ok(near([moved.joints.find((item) => item.key === "arm.upper").x, moved.joints.find((item) => item.key === "arm.upper").y], [joint.x + 12, joint.y - 6]));
  // 子（上腕）を canvas で右へ 6 px ずらす: 付く点は絵の中で逆向きに動き、組み直すと絵が 6 px 右へ出る。
  const plug = plugOf(parts["p-arm"].segments[0].hardpoints);
  const [px, py] = plugAfterShift(assembly, joint, [plug.x, plug.y], 6, 0);
  const shifted = assemble(blueprint, frame, { ...parts, "p-arm": updateSocket(parts["p-arm"], "upper", "shoulder", { x: px, y: py }) });
  const was = apply(placedOf(assembly, "arm.upper").matrix, 0, 0), now = apply(placedOf(shifted, "arm.upper").matrix, 0, 0);
  assert.ok(Math.abs(now[0] - was[0] - 6) < 0.7 && Math.abs(now[1] - was[1]) < 0.7, JSON.stringify([was, now]));
  // 絵の外へは出さない。回転の範囲は 0〜360、向きは 0〜359。
  const clamped = updateSocket(parts["p-arm"], "upper", "elbow", { x: 9999, y: -5, angle: 725, arc: 999 });
  const elbow = socketOf(clamped.segments[0].hardpoints, "elbow");
  assert.deepEqual([elbow.x, elbow.y, elbow.angle, elbow.arc], [clamped.segments[0].hardpoints.width - 1, 0, 5, 360]);
  assert.deepEqual(validateSegment(clamped.segments[0].hardpoints), []);
});

test("継ぎ手の検証: 範囲の外・重なった id・付く点が 2 つ・socket でない点の role を拒む", () => {
  const doc = templateRecord(catalog.parts.find((part) => part.id === "arm_standard"), "x", "p").segments[0].hardpoints;
  const codes = (points) => validateSegment({ ...doc, points }).map((problem) => problem.code);
  assert.deepEqual(codes([...doc.points, { ...doc.points[0], id: "second" }]), ["plugs"]);
  assert.deepEqual(codes([{ ...doc.points[0], x: doc.width }]), ["outside"]);
  assert.deepEqual(codes([doc.points[0], doc.points[0]]), ["duplicate", "plugs"]);
  assert.deepEqual(codes([{ ...doc.points[0], role: "pin" }]), ["role"]);
  assert.deepEqual(codes([{ id: "l", kind: "light", x: 1, y: 1, angle: 0, size: 4, role: "plug" }]), ["role"]);
  assert.deepEqual(codes([{ ...doc.points[1], arc: 361 }]), ["arc"]);
});

test("マスク: 重なった箱を重なりの無い箱に分け、関節設定のマスクの書式に合う", () => {
  assert.equal(unionMask([[0, 0, 10, 10]]), "M0 0H10V10H0Z");
  assert.equal(unionMask([[0, 0, 10, 10], [5, 0, 20, 10]]), "M0 0H20V10H0Z");
  // 十字に重なる 2 つ: 3 つの帯（上・中・下）になり、重なりを二重に数えない。
  assert.equal(unionMask([[4, 0, 6, 10], [0, 4, 10, 6]]), "M4 0H6V4H4ZM0 4H10V6H0ZM4 6H6V10H4Z");
  assert.equal(unionMask([[0.2, 0.2, 3.1, 2.9]]), "M0 0H4V3H0Z");
});

test("関節設定への書き出し: 継ぎ手の座標が関節の座標になり、既存の parseRig と pose がそのまま受ける", () => {
  for (const [frameId, legs, arms] of [["biped", 2, 2], ["reverse", 2, 2], ["quad", 4, 0]]) {
    const { frame, blueprint, assembly } = build(frameId);
    const exported = toRig(assembly, frame, blueprint);
    assert.deepEqual(exported.problems, [], frameId);
    assert.ok(exported.compatible, frameId);
    const { rig } = exported;
    // 形は既存の関節設定 v1 と同じ鍵だけ（追加の鍵を持たない）。
    assert.deepEqual(Object.keys(rig).sort(), ["arms", "body", "eye", "height", "joint", "legs", "lift", "margin", "origin", "step", "version", "width"]);
    assert.deepEqual(Object.keys(rig.legs[0]).sort(), ["ankle", "behind", "foot", "hip", "knee", "lower", "upper"]);
    assert.equal(rig.legs.length, legs); assert.equal(rig.arms.length, arms);
    // 既存の検証をそのまま通る（座標は絵の中・マスクの書式・脚は 2 か 4 本・大きさの上限）。
    const parsed = parseRig(JSON.stringify(rig), frame.canvas.width, frame.canvas.height);
    assert.deepEqual(parsed, rig);
    // 関節の座標 = 組んだ姿の継ぎ手の座標。
    frame.legs.forEach((mount, index) => {
      const at = (segment) => { const joint = assembly.joints.find((item) => item.key === `${mount}.${segment}`); return [joint.x, joint.y]; };
      assert.deepEqual(rig.legs[index].hip, at("upper")); assert.deepEqual(rig.legs[index].knee, at("lower")); assert.deepEqual(rig.legs[index].ankle, at("foot"));
      assert.equal(rig.legs[index].behind, Boolean(frame.mounts.find((item) => item.id === mount).behind));
    });
    if (arms) frame.arms.forEach((mount, index) => {
      const at = (segment) => { const joint = assembly.joints.find((item) => item.key === `${mount}.${segment}`); return [joint.x, joint.y]; };
      assert.deepEqual(rig.arms[index].shoulder, at("upper")); assert.deepEqual(rig.arms[index].elbow, at("lower"));
    });
    // 目は頭の発光の部位、傾きの中心は胴の付け根の平均。歩幅などは設計図の値。
    const eye = assembly.lights.find((light) => light.id === "eye");
    assert.deepEqual(rig.eye, [eye.x, eye.y]);
    assert.equal(rig.step, blueprint.motion.step); assert.equal(rig.lift, blueprint.motion.lift); assert.equal(rig.joint, blueprint.motion.joint);
    // 層: どの部品もちょうど 1 つの層に入る。手の武器は前腕の層。
    const all = [...exported.layers.body, ...exported.layers.chassis, ...exported.layers.legs.flatMap((leg) => [...leg.upper, ...leg.lower, ...leg.foot]), ...exported.layers.arms.flatMap((arm) => [...arm.upper, ...arm.lower])];
    assert.deepEqual([...all].sort(), assembly.placed.map((item) => item.key).sort());
    if (arms) assert.ok(exported.layers.arms[0].lower.includes("weapon.main") && !exported.layers.body.includes("weapon.main"));
    // 既存の IK がそのまま動かす: 4 動作 16 コマで値が有限・接地した足は滑らない・腰は胴に付いたまま。
    for (const action of actions) for (let frameNo = 0; frameNo < count; frameNo += 1) {
      const now = pose(parsed, action, frameNo);
      assert.ok([...now.root, now.pitch, ...now.legs.flatMap((leg) => [...leg.hip, ...leg.knee, ...leg.foot, leg.upper, leg.lower])].every(Number.isFinite), `${frameId} ${action} ${frameNo}`);
    }
    const report = motionReport(parsed, exported.arcs);
    assert.deepEqual(report.map((item) => item.action), [...actions]);
    for (const item of report) {
      assert.ok(item.slip < 1e-6, `${frameId} ${item.action} 滑り ${item.slip}`);
      assert.equal(item.reach, 0, `${frameId} ${item.action} 脚が届く`);
      assert.deepEqual(item.exceeded, [], `${frameId} ${item.action} 回転の範囲`);
      assert.ok(item.seam <= item.peak + 1e-6, `${frameId} ${item.action} 継ぎ目 ${item.seam} > ${item.peak}`);
    }
  }
});

test("戦車・ホバー: 脚の無い型は関節設定 v1 に書けない（脚 2・4 本の決まり）ことを知らせ、車台は別の層にする", () => {
  for (const frameId of ["tank", "hover"]) {
    const { frame, blueprint, assembly } = build(frameId);
    const exported = toRig(assembly, frame, blueprint);
    assert.ok(!exported.compatible);
    assert.deepEqual(exported.problems, [{ code: "legs" }]);
    assert.deepEqual(exported.layers.chassis, ["leg.main"]);
    assert.ok(!exported.layers.body.includes("leg.main"));
    assert.throws(() => parseRig(JSON.stringify(exported.rig), frame.canvas.width, frame.canvas.height));
    // 腕と胴の動きは同じ pose で出せる（脚が無いだけ）。
    assert.ok(Number.isFinite(pose(exported.rig, "attack", 8).arms[0].elbow[0]));
  }
});

test("動きの目安: 歩幅を広げすぎると脚が届かず、回転の範囲を狭めると超えた関節を挙げる", () => {
  const { frame, parts, blueprint } = build("biped");
  const quad = build("quad");
  const wide = toRig(quad.assembly, quad.frame, { ...quad.blueprint, motion: { ...quad.blueprint.motion, step: 24 } });
  const walk = motionReport(wide.rig, wide.arcs).find((item) => item.action === "walk");
  assert.ok(walk.reach > 1, `reach ${walk.reach}`);
  assert.ok(walk.slip < 1e-6);
  const tight = { ...parts, "p-torso": updateSocket(parts["p-torso"], "main", "hip", { arc: 4 }) };
  const narrow = toRig(assemble(blueprint, frame, tight), frame, blueprint);
  assert.deepEqual(narrow.arcs.legs[0], [4, 150]);
  assert.ok(motionReport(narrow.rig, narrow.arcs).find((item) => item.action === "walk").exceeded.includes("leg0.hip"));
});

test("足を動かさず腰の高さを合わせ、広めの歩幅でも継ぎ手とループを安定させる", () => {
  for (const [frameId, step] of [["biped", 17], ["reverse", 17], ["quad", 11]]) {
    const { frame, assembly, blueprint } = build(frameId);
    const { rig, arcs } = toRig(assembly, frame, { ...blueprint, motion: { ...blueprint.motion, step } });
    const reports = motionReport(rig, arcs).filter((item) => walks(item.action));
    for (const result of reports) {
      assert.equal(result.reach, 0, `${frameId} ${result.action}: reach`);
      assert.equal(result.slip, 0, `${frameId} ${result.action}: slip`);
      assert.ok(result.seam <= result.peak, `${frameId} ${result.action}: seam`);
    }
    for (let i = 0; i < count; i++) {
      const walk = pose(rig, "walk", i), moving = pose(rig, "walkAttack", i);
      assert.deepEqual(moving.legs.map((leg) => leg.foot), walk.legs.map((leg) => leg.foot));
      if (i === 0 || i === count-1) assert.deepEqual(moving, walk);
      for (const [index, leg] of moving.legs.entries()) {
        const rest = rig.legs[index];
        const dist = (a, b) => Math.hypot(a[0]-b[0], a[1]-b[1]);
        assert.ok(Math.abs(dist(leg.hip,leg.knee)-dist(rest.hip,rest.knee)) < 1e-6);
        assert.ok(Math.abs(dist(leg.knee,leg.foot)-dist(rest.knee,rest.ankle)) < 1e-6);
      }
    }
  }
});

test("部品 1 つの並べ方: 節を関節でつなぎ、外接の箱を返す", () => {
  const leg = templateRecord(catalog.parts.find((part) => part.id === "leg_biped_standard"), "x", "p");
  const layout = layoutPart(leg);
  assert.deepEqual(layout.items.map((item) => item.segment), ["upper", "lower", "foot"]);
  const knee = socketOf(leg.segments[0].hardpoints, "knee"), plug = plugOf(leg.segments[1].hardpoints);
  assert.ok(near(apply(layout.items[1].matrix, plug.x, plug.y), [knee.x, knee.y], 1e-9));
  assert.ok(layout.box[3] - layout.box[1] > 300 && layout.box[0] <= 0);
});
