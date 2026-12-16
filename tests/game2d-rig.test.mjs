import test from "node:test";
import assert from "node:assert/strict";
import { walks, attacks, release, parseRig, pose, count, actions } from "../frontend/src/game2d-rig.ts";

const mask = "M0 0L10 0L10 10Z";
const leg = { hip:[34,26], knee:[18,50], ankle:[38,78], upper:mask, lower:mask, foot:mask, behind:false };
const fixture = { version:1, width:96, height:96, margin:16, joint:4, step:-2, lift:9,
  body:mask, origin:[48,24], eye:[35,18], legs:[leg,leg], arms:[{ shoulder:[48,20], elbow:[34,40], upper:mask, lower:mask, behind:false }] };
const parse = r => parseRig(JSON.stringify(r),96,96);

test("reject incompatible images, malformed masks and unbounded sheets", () => {
  for (const change of [{version:2},{height:98},{margin:513},{legs:[leg]}, {step:0}, {eye:[-1,2]},
    {body:"M0 0L1 0L2 Z"}, {body:"M0 0L3 3L2 3Z<script>Z"}, {arms:[{}]}]) {
    assert.throws(()=>parse({...fixture,...change}));
  }
});

test("planted feet advance against game translation across the loop", () => {
  for (const n of [2,4]) for (const step of [-2,2]) {
    const rig=parse({...fixture,step,legs:Array(n).fill(leg)});
    let checked=0;
    for (let i=0;i<count;i++) {
      const p=pose(rig,"walk",i), q=pose(rig,"walk",(i+1)%count);
      assert.ok(p.legs.filter(v=>v.lift>0).length<=1);
      p.legs.forEach((v,j)=>{
        const w=q.legs[j];
        if (!v.lift && !w.lift) {
          assert.equal(w.foot[0]+step,v.foot[0]);
          assert.equal(w.foot[1],v.foot[1]);
          checked++;
        }
      });
    }
    assert.equal(checked,(n-1)*count);
  }
});

test("idle and attack hold feet still, including the release and recovery", () => {
  const rig=parse(fixture);
  for (const a of actions) for(let i=0;i<count;i++){
    const p=pose(rig,a,i);
    for(const v of p.legs) {
      if(!walks(a)) assert.deepEqual(v.foot,leg.ankle);
      assert.ok([...v.knee,v.upper,v.lower].every(Number.isFinite));
    }
  }
  assert.deepEqual(pose(rig,"attack",0),pose(rig,"attack",15));
});

test("moving attacks keep the walking feet, keep hips on the torso and blend at the walk boundaries", () => {
  assert.ok(attacks("walkAttack") && walks("walkAttack"));
  for (const n of [2, 4]) for (const step of [-2, 2]) {
    const r = parse({ ...fixture, step, legs: Array(n).fill(leg) });
    for (let i = 0; i < count; i++) {
      const walk = pose(r, "walk", i);
      const moving = pose(r, "walkAttack", i);
      assert.deepEqual(moving.legs.map(l => l.foot), walk.legs.map(l => l.foot));
      moving.legs.forEach((l, j) => {
        const [x, y] = [r.legs[j].hip[0]-r.origin[0], r.legs[j].hip[1]-r.origin[1]];
        const body = [moving.root[0]+x*Math.cos(moving.pitch)-y*Math.sin(moving.pitch), moving.root[1]+x*Math.sin(moving.pitch)+y*Math.cos(moving.pitch)];
        assert.ok(Math.hypot(body[0]-l.hip[0], body[1]-l.hip[1]) < 1e-9);
      });
      if (i === 0 || i === count - 1) assert.deepEqual(moving, walk);
      if (i === release) {
        assert.equal(moving.power, 1);
        assert.notDeepEqual(moving.arms, walk.arms);
      }
    }
  }
});

test("corrects attainable stride extension without moving the planted feet", () => {
  const extended = { ...leg, knee: [15, 50] };
  const rig = parse({ ...fixture, legs: [extended, extended], step: 10 });
  const lower = Math.hypot(extended.knee[0] - extended.ankle[0], extended.knee[1] - extended.ankle[1]);
  for (let i = 0; i < count; i++) {
    const current = pose(rig, "walk", i), next = pose(rig, "walk", (i + 1) % count);
    current.legs.forEach((v, j) => {
      assert.ok(Math.abs(Math.hypot(v.knee[0]-v.foot[0], v.knee[1]-v.foot[1]) - lower) < 1e-6);
      if (!v.lift && !next.legs[j].lift) {
        assert.equal(v.foot[0], next.legs[j].foot[0] + rig.step);
        assert.equal(v.foot[1], next.legs[j].foot[1]);
      }
    });
  }
});
