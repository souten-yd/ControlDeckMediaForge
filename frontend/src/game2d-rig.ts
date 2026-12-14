// Coordinates are in source pixels. Paths only select pixels, never execute SVG documents.
type Point = [number, number];
type Leg = { hip: Point; knee: Point; ankle: Point; upper: string; lower: string; foot: string; footPivot?: Point; behind: boolean };
type Arm = { shoulder: Point; elbow: Point; upper: string; lower: string; behind: boolean };
export type Rig = {
  version: 1; width: number; height: number; margin: number; body: string;
  origin: Point; eye: Point; legs: Leg[]; arms: Arm[]; step: number; lift: number; joint: number;
};
export const actions = ["idle", "walk", "attack", "walkAttack"] as const;
export type Motion = typeof actions[number];
export function walks(action: Motion) {
  return action === "walk" || action === "walkAttack";
}
export function attacks(action: Motion) {
  return action === "attack" || action === "walkAttack";
}
export const count = 16;
export const release = 8;

function requireValue(ok: unknown): asserts ok {
  if (!ok) throw Error("rig");
}

export function parseRig(text: string, width: number, height: number): Rig {
  const r: Rig = JSON.parse(text);
  const point = (p: Point) => Array.isArray(p) && p.length === 2 && p.every(Number.isFinite)
    && p[0] >= 0 && p[0] < width && p[1] >= 0 && p[1] < height;
  const mask = (s: string) => typeof s === "string" && s.length <= 4096 && /^M[MLQCHVZ0-9.,\s-]+Z$/.test(s)
    && s.split("M").slice(1).every(d => {
      const tokens = d.match(/[MLQCHVZ]|-?\d+(?:\.\d+)?/g);
      if (!tokens || tokens.join("") !== d.replace(/[,\s]/g, "")) return false;
      let i = 0;
      function coords(n: number) {
        for (let j = 0; j < n; j++) {
          const v = Number(tokens![i++]);
          if (!Number.isFinite(v) || Math.abs(v) > 2048) return false;
        }
        return true;
      }
      if (!coords(2)) return false;
      let edges = 0;
      while (i < tokens.length) {
        const op = tokens[i++];
        if (op === "Z") return i === tokens.length && edges >= 2;
        const size = op === "L" ? 2 : op === "Q" ? 4 : op === "C" ? 6 : op === "H" || op === "V" ? 1 : 0;
        if (!size || !coords(size)) return false;
        edges++;
      }
      return false;
    });
  requireValue(r?.version === 1 && r.width === width && r.height === height && Number.isInteger(r.margin)
    && r.margin >= 0 && Math.max(width,height) + 2*r.margin <= 1024);
  requireValue(point(r.origin) && point(r.eye) && mask(r.body));
  requireValue(Number.isInteger(r.step) && Math.abs(r.step) >= 1 && Math.abs(r.step) <= 64
    && Number.isInteger(r.lift) && r.lift > 0 && r.lift <= height/3
    && Number.isInteger(r.joint) && r.joint >= 1 && r.joint <= 80);
  requireValue(Array.isArray(r.legs) && [2,4].includes(r.legs.length) && Array.isArray(r.arms) && r.arms.length <= 4);
  for (const l of r.legs) {
    requireValue(point(l.hip) && point(l.knee) && point(l.ankle) && length(l.hip,l.knee) >= 2 && length(l.knee,l.ankle) >= 2
      && mask(l.upper) && mask(l.lower) && mask(l.foot) && (l.footPivot === undefined || point(l.footPivot)) && typeof l.behind === "boolean");
  }
  for (const a of r.arms) {
    requireValue(point(a.shoulder) && point(a.elbow) && length(a.shoulder,a.elbow) >= 2
      && mask(a.upper) && mask(a.lower) && typeof a.behind === "boolean");
  }
  return r;
}

const { sin, cos, PI, atan2, hypot } = Math;
const length = (a: Point,b: Point) => hypot(a[0]-b[0],a[1]-b[1]);
const angle = (a: Point,b: Point) => atan2(b[1]-a[1],b[0]-a[0]);
function move(p: Point, a: Point, b: Point, turn: number): Point {
  const x=p[0]-a[0], y=p[1]-a[1];
  return [b[0]+x*cos(turn)-y*sin(turn),b[1]+y*cos(turn)+x*sin(turn)];
}
const smooth = (t: number) => t*t*(3-2*t);
export function pose(r: Rig, action: Motion, frame: number) {
  const cycle = frame/count, phase = cycle*2*PI;
  const walking = walks(action);
  const attack = attacks(action);
  const prep = attack ? smooth(Math.min(1,frame/6))*smooth(Math.min(1,Math.max(0,(8-frame)/2))) : 0;
  const recoil = attack && frame >= 7 ? (frame === 7 ? .4 : smooth((15-frame)/7)) : 0;
  const dir = Math.sign(r.step);
  const scale = Math.min(r.width,r.height)/512;
  // Keep the gait unchanged underneath a shorter, upper-body-only action.
  // The first and last frames must match the same frames in the walk cycle.
  const sway = action === "attack" ? 0 : .016*sin(phase);
  const pitch = sway + dir*(prep*.12-recoil*.076)*(walking ? .75 : 1);
  const offset = walking ? 7-6*cos(phase*r.legs.length) : attack ? prep*32-recoil*3 : 3*sin(phase);
  const base: Point = [r.origin[0],r.origin[1]+offset*scale];
  const root: Point = [base[0]+scale*dir*(recoil*28-prep*17)*(walking ? .36 : 1),base[1]];
  const anchor = (p: Point) => move(p,r.origin,root,pitch);
  const targets = r.legs.map((l,j) => {
    const t = (cycle + j/r.legs.length)%1;
    const u = Math.min(1,t*r.legs.length);
    const stride = r.step*count;
    const dx = walking ? stride*(smooth(u)-t-(1-1/r.legs.length)/2) : 0;
    const lift = walking && u < 1 ? r.lift*sin(PI*u)**2 : 0;
    const foot: Point = [l.ankle[0]+dx,l.ankle[1]-lift];
    return {foot,lift,a:length(l.hip,l.knee),b:length(l.knee,l.ankle)};
  });
  // Preserve the exact foot trajectory and root motion on X. A small vertical adjustment
  // eliminates visible joint separation on wide but attainable steps. Do not push the hip
  // below a lifted foot or hide an anatomically impossible stride with a giant body drop.
  if (walking && targets.length) {
    let drop = 0, limit = 24*scale;
    targets.forEach(({foot,a,b},j) => {
      const hip = anchor(r.legs[j].hip);
      const dy = foot[1]-hip[1], dx = Math.abs(foot[0]-hip[0]);
      const reach = a+b;
      if (dy <= 0) { limit = 0; return; }
      // Near the inner reach limit, do not collapse the links when shortening the distance.
      const inner = Math.abs(a-b);
      limit = Math.min(limit, dy-Math.sqrt(Math.max(0,inner*inner-dx*dx)));
      if (dx < reach) drop = Math.max(drop, dy-Math.sqrt(reach*reach-dx*dx));
    });
    root[1] += Math.max(0,Math.min(drop,limit));
  }
  const legs = r.legs.map((l,j) => {
    const {foot,lift,a,b} = targets[j];
    const hip = anchor(l.hip);
    const d = Math.max(.001,length(hip,foot));
    const side = Math.sign(sin(angle(l.hip,l.knee)-angle(l.hip,l.ankle))) || 1;
    const cosine = (a*a+d*d-b*b)/(2*a*d);
    // At a full extension, stabilize angular rounding across Canvas and Pillow.
    const bend = Math.acos(cosine > 1-1e-12 ? 1 : cosine < -1+1e-12 ? -1 : cosine);
    const theta = angle(hip,foot)+side*bend;
    const knee: Point = [hip[0]+a*cos(theta),hip[1]+a*sin(theta)];
    return {hip,knee,foot,lift,upper:theta-angle(l.hip,l.knee),lower:angle(knee,foot)-angle(l.knee,l.ankle)};
  });
  const arms = r.arms.map((a,j) => {
    const shoulder = anchor(a.shoulder);
    const swing = (j%2 ? 1 : -1)*(walking ? .19 : attack ? 0 : .032)*sin(phase);
    const upper = pitch+swing+dir*(prep*.42-recoil*.27);
    const elbow = move(a.elbow,a.shoulder,shoulder,upper);
    return {shoulder,elbow,upper,lower:upper+dir*(-prep*.35+recoil*.65)};
  });
  return {root,pitch,legs,arms,eye:anchor(r.eye),power:Math.min(1,prep*.71+recoil)};
}

/** 層ごとの絵（任意）。部品を別々の絵で持つとき（メカ工房）に渡す。どれも source と同じ大きさ・同じ座標で、その層の絵だけを描いたもの。
 *  渡した層は source の代わりにその絵から切り抜くので、重なりの下に隠れた絵を失わない。省いた層と、渡さない呼び出しは今までどおり。 */
export type RigLayerImages = { body?: CanvasImageSource; legs?: { upper?: CanvasImageSource; lower?: CanvasImageSource; foot?: CanvasImageSource }[]; arms?: { upper?: CanvasImageSource; lower?: CanvasImageSource }[] };
export function renderRig(source: HTMLCanvasElement, rig: Rig, action: Motion, layers?: RigLayerImages) {
  const w=rig.width+rig.margin*2, h=rig.height+rig.margin*2;
  const sheet=document.createElement("canvas");
  sheet.width=w*4; sheet.height=h*4;
  const ctx=sheet.getContext("2d",{willReadFrequently:true})!;
  const paths=new Map<string,Path2D>();
  function draw(mask: string, from: Point, to: Point, turn: number, image: CanvasImageSource = source) {
    if (!paths.has(mask)) paths.set(mask,new Path2D(mask));
    ctx.save();
    ctx.translate(...to); ctx.rotate(turn); ctx.translate(-from[0],-from[1]);
    ctx.clip(paths.get(mask)!,"evenodd"); ctx.drawImage(image,0,0);
    ctx.restore();
  }
  function link(a: Point,b: Point) {
    ctx.lineCap="round";
    for (const [i,color] of ["#171518","#504740","#252528"].entries()) {
      ctx.lineWidth=rig.joint*[1.5,.87,.48][i]; ctx.strokeStyle=color;
      ctx.beginPath(); ctx.moveTo(...a); ctx.lineTo(...b); ctx.stroke();
    }
  }
  for(let i=0;i<count;i++){
    const p=pose(rig,action,i);
    ctx.save(); ctx.translate(i%4*w,Math.floor(i/4)*h);
    ctx.beginPath(); ctx.rect(0,0,w,h); ctx.clip(); ctx.translate(rig.margin,rig.margin);
    for(const behind of [true,false]){
      if(!behind) draw(rig.body,rig.origin,p.root,p.pitch,layers?.body);
      rig.legs.forEach((l,j)=>{
        if(l.behind!==behind) return;
        const v=p.legs[j];
        link(v.hip,v.hip);
        link(v.knee,move(l.knee,l.ankle,v.foot,v.lower));
        draw(l.foot,l.footPivot ?? l.ankle,v.foot,0,layers?.legs?.[j]?.foot);
        draw(l.lower,l.ankle,v.foot,v.lower,layers?.legs?.[j]?.lower);
        draw(l.upper,l.hip,v.hip,v.upper,layers?.legs?.[j]?.upper);
      });
      rig.arms.forEach((a,j)=>{
        if(a.behind!==behind) return;
        const v=p.arms[j];
        link(v.shoulder,v.elbow);
        draw(a.lower,a.elbow,v.elbow,v.lower,layers?.arms?.[j]?.lower);
        draw(a.upper,a.shoulder,v.shoulder,v.upper,layers?.arms?.[j]?.upper);
      });
    }
    if(p.power){
      const [x,y]=p.eye;
      const g=ctx.createRadialGradient(x,y,0,x,y,4*rig.joint);
      g.addColorStop(0,"white"); g.addColorStop(.17,"#ffa331ab"); g.addColorStop(1,"#ff540000");
      ctx.globalCompositeOperation="lighter"; ctx.globalAlpha=p.power;
      ctx.fillStyle=g; ctx.fillRect(0,0,rig.width,rig.height);
    }
    ctx.restore();
  }
  return {sheet,width:w,height:h};
}
