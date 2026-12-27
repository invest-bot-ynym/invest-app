// 心証ゲージの部品: 四角い白い縁と斜めの区切りのゲージ（原作のゲージの形）を組み立て、状態に合わせて動かす。本体の形と材質は gauge_body.js。
// 左の端が合図の線の側、右の端が高値の側。全体が砕けるのは売りの合図だけ、ひびは見直しの合図だけ、消えるのは余裕が無い所と確認済みの合図（off）、曇るのはまだ判定できない所。
// 大きく伸びて高値を更新したときだけ、縁の全周から光があふれる。
// 区画の数と状態は DOM から受け取り、ここでは数を計算しない（設計書 2 節）。
import { THREE, random } from './live.js';
import { createCore, createRim, createSheen, createSpill } from './gauge_body.js';
import { createBreak, lean, sides, spread } from './gauge_break.js';

export const CELLS = 10; // 余裕のゲージの区画の数
const [W, H, D, GAP] = [0.4, 1.2, 0.34, 0.034];
export const SLANT = 0.34; // 原作のゲージの斜めの区切り
export const RIM = 0.145; // 縁の外側まで
export const LONG = CELLS * (W + GAP) - GAP; // ゲージの長さ。区画の数が違っても同じ
export const HALF = H / 2;
export const DEPTH = D;
const FLOOR = -HALF - 0.42; // 砕けたかけらが下がってよい高さ（下の判定の語に掛からない）

const limit = (x) => Math.max(0, Math.min(1, x));

/** 場面の DOM から、ゲージごとの値を読む。文字列を分けて数に直すだけ */
export function readGauges(root) {
  return [...root.querySelectorAll('[data-kind]')].map((el) => {
    const { kind, state, ticker, lit, cells, over } = el.dataset;
    return { el, kind, state, ticker, over: over !== undefined, lit: kind === 'margin' && /^\d+$/.test(lit) ? Number(lit) : null, cells: kind === 'rules' ? cells.split(',') : [] };
  });
}

const buffer = (parts, wide) => { const g = new THREE.BufferGeometry(); for (const [name, values] of Object.entries(parts)) g.setAttribute(name, new THREE.Float32BufferAttribute(values, wide.test(name) ? 3 : 1)); return g; };

/** 割れ目の節: 区画の中ほどの 1 点から縁へ放射状に走る rays 本を、rings の割合で区切った点。種から決まる */
function fracture(w, seed, rays, rings) {
  const next = random(seed);
  const [halfW, halfH] = [w / 2 - 0.02, H / 2 - 0.02];
  const reach = Math.min(halfW, 0.88); // 広い区画では、端まで走らせずに途中で止める
  const center = [(next() - 0.5) * w * 0.14, (next() - 0.5) * 0.26];
  // 中心から数えて j 番目・k 本目の割れ目の節（斜めにする前の座標）
  const node = Array.from({ length: rays }, (_, k) => {
    const angle = ((k + (next() - 0.5) * 0.62) / rays) * Math.PI * 2;
    const dir = [Math.cos(angle), Math.sin(angle)];
    const edge = Math.min(...[[dir[0], reach, center[0] * (halfW > reach ? 0 : 1)], [dir[1], halfH, center[1]]].map(([d, half, c]) => (Math.abs(d) < 1e-6 ? Infinity : (half - Math.sign(d) * c) / Math.abs(d)))); // 縁に当たるまでの長さ
    return rings.map((f, j) => {
      if (j === 0) return center;
      const r = edge * (j === rings.length - 1 ? 1 : f * (0.8 + next() * 0.4));
      const side = j === rings.length - 1 ? 0 : (next() - 0.5) * 0.11 * edge * f;
      return [center[0] + dir[0] * r - dir[1] * side, center[1] + dir[1] * r + dir[0] * side];
    });
  });
  // 縁の上の隣どうしの節の間に区画の角があれば、その角も返す
  const corner = (a, b) => (reach < halfW || Math.abs(Math.abs(a[0]) - halfW) < 1e-6 === Math.abs(Math.abs(b[0]) - halfW) < 1e-6 ? [] : [[Math.sign(a[0] + b[0]) * halfW, Math.sign(a[1] + b[1]) * halfH]]);
  return { next, node, center, corner, far: Math.hypot(reach, halfH), force: 1 };
}

/**
 * 1 区画だけのゲージのように横に長い区画の割れ目。1 か所から割ると、筋が真ん中の 3 分の 1 で止まり、左右が平らなまま残る。
 * 真ん中の大きな 1 か所と、端の小さな 1 か所から割り、筋は区画の端か、隣の割れ目とぶつかる所（2 つの中心から同じ遠さの線）まで走らせる。
 * 同じ大きさで等間隔に並べると、判を押したように見える。
 */
function fractureWide(w, seed, rays, rings) {
  const next = random(seed);
  const [halfW, halfH] = [w / 2 - 0.02, H / 2 - 0.02];
  const centers = [[-0.04, -0.07], [0.37, 0.2]].map(([x, y]) => [x * w, y]);
  return centers.map((center, own) => {
    const rest = centers.filter((_, i) => i !== own);
    // どの隣よりも、この中心に近い所。凸の多角形を、隣ごとに切り詰める
    const area = rest.reduce((shape, other) => {
      const near = (p) => Math.hypot(p[0] - other[0], p[1] - other[1]) ** 2 - Math.hypot(p[0] - center[0], p[1] - center[1]) ** 2; // 0 以上なら、この中心の側
      return shape.flatMap((p, i) => {
        const q = shape[(i + 1) % shape.length];
        const [a, b] = [near(p), near(q)];
        const cut = a >= 0 === b >= 0 ? [] : [[p[0] + ((q[0] - p[0]) * a) / (a - b), p[1] + ((q[1] - p[1]) * a) / (a - b)]];
        return a >= 0 ? [p, ...cut] : cut;
      });
    }, [[-halfW, -halfH], [halfW, -halfH], [halfW, halfH], [-halfW, halfH]]);
    const turn = (p) => (Math.atan2(p[1] - center[1], p[0] - center[0]) + Math.PI * 2) % (Math.PI * 2);
    const node = Array.from({ length: rays }, (_, k) => {
      const angle = ((k + 0.5 + (next() - 0.5) * 0.62) / rays) * Math.PI * 2;
      const dir = [Math.cos(angle), Math.sin(angle)];
      const edge = Math.min(...area.map((p, i) => { // 多角形の辺に当たるまでの長さ
        const q = area[(i + 1) % area.length];
        const [ex, ey] = [q[0] - p[0], q[1] - p[1]];
        const cross = dir[0] * ey - dir[1] * ex;
        if (Math.abs(cross) < 1e-9) return Infinity;
        const [t, s] = [((p[0] - center[0]) * ey - (p[1] - center[1]) * ex) / cross, ((p[0] - center[0]) * dir[1] - (p[1] - center[1]) * dir[0]) / cross];
        return t > 0 && s >= -1e-6 && s <= 1 + 1e-6 ? t : Infinity;
      }));
      return rings.map((f, j) => {
        if (j === 0) return center;
        const last = j === rings.length - 1;
        const r = edge * (last ? 1 : f * (0.8 + next() * 0.4));
        const side = last ? 0 : (next() - 0.5) * 0.11 * edge * f;
        return [center[0] + dir[0] * r - dir[1] * side, center[1] + dir[1] * r + dir[0] * side];
      });
    });
    // 隣どうしの筋の間にある、多角形の角（回る順）
    const corner = (a, b) => {
      const [from, to] = [turn(a), turn(b)];
      const past = (p) => (turn(p) - from + Math.PI * 2) % (Math.PI * 2);
      return area.filter((p) => past(p) > 1e-6 && past(p) < (to - from + Math.PI * 2) % (Math.PI * 2)).sort((p, q) => past(p) - past(q));
    };
    return { next, node, center, corner, far: Math.max(...area.map((p) => Math.hypot(p[0] - center[0], p[1] - center[1]))), force: own === 0 ? 1 : 0.55 };
  });
}

/**
 * ひびの形を 2 つ返す: light（手前の面の明るい筋と、ガラスの中へ続く割れ目の淡い面）と、panes（割れて向きが少しずつずれた面。
 * 面ごとに背景の見える位置がずれるので、線を増やさなくても割れたガラスに見える）。
 * along は中心からの距離（0〜1）で、走っている途中を描くのに使う。
 */
function crackGeometry(w, seed, edges) {
  const bend = lean(w, edges);
  const slanted = (p, z) => [...bend(p), z];
  const [rays, rings] = [9, [0, 0.16, 0.4, 0.7, 1]];
  const light = { position: [], along: [], deep: [], force: [] }; // deep は 0 が手前の筋、1〜0 が割れ目の面。force は筋ごとの強さ
  const panes = { position: [], normal: [] };
  for (const part of w > 3 ? fractureWide(w, seed, rays, rings) : [fracture(w, seed, rays, rings)]) crackOne(w, rays, rings, part, slanted, light, panes);
  return { light: buffer(light, /position/), panes: buffer(panes, /./) };
}

/** 1 か所の割れ目の筋と面を、light と panes に足す */
function crackOne(w, rays, rings, { next, node, center, corner, far, force: whole }, slanted, light, panes) {
  const away = (p) => limit(Math.hypot(p[0] - center[0], p[1] - center[1]) / far);
  const push = (p, z, deep, force) => { light.position.push(...slanted(p, z)); light.along.push(away(p)); light.deep.push(deep); light.force.push(force); };
  const quad = (corners, force) => { for (const i of [0, 1, 2, 1, 3, 2]) push(...corners[i], force); };
  const line = (p, q, strength, deep) => {
    const force = strength * whole;
    const n = new THREE.Vector2(-(q[1] - p[1]), q[0] - p[0]).setLength((w < 0.6 ? 0.0085 : 0.0052) * force); // 狭い区画は斜めから細く見えるので、筋を太くする
    const [wa, wb] = [1.45 - away(p) * 1.1, 1.45 - away(q) * 1.1];
    const front = D / 2 + 0.008;
    quad([[[p[0] + n.x * wa, p[1] + n.y * wa], front, 0], [[p[0] - n.x * wa, p[1] - n.y * wa], front, 0], [[q[0] + n.x * wb, q[1] + n.y * wb], front, 0], [[q[0] - n.x * wb, q[1] - n.y * wb], front, 0]], force);
    if (!deep) return;
    const back = (v) => [v[0] * 0.8 + center[0] * 0.2, v[1] * 0.8 + center[1] * 0.2]; // 割れ目は奥へ少しすぼむ
    quad([[p, D / 2 - 0.01, 1], [q, D / 2 - 0.01, 1], [back(p), -D / 2 + 0.03, 0.02], [back(q), -D / 2 + 0.03, 0.02]], force);
  };
  const pane = (...corners) => { // 割れた面。向きを少しずつずらす
    const tilt = new THREE.Vector3((next() - 0.5) * 0.62, (next() - 0.5) * 0.62, 1).normalize();
    const [a, b, c] = corners;
    const faced = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]) > 0 ? corners : [a, c, b]; // 手前を向くように並べる（両面で描くと、裏の面の分まで描くことになる）
    for (const p of faced) { panes.position.push(...slanted(p, D / 2 + 0.004)); panes.normal.push(...tilt); }
  };
  node.forEach((a, k) => {
    const b = node[(k + 1) % rays];
    const strong = 0.55 + next() * 0.45;
    for (let j = 1; j < rings.length; j++) {
      line(a[j - 1], a[j], strong * (j === 4 ? 0.72 : 1), next() < 0.7);
      if (j === 1) { pane(center, a[1], b[1]); if (next() < 0.8) line(a[1], b[1], 0.5, false); continue; }
      const flip = next() < 0.5;
      if (flip) { pane(a[j - 1], a[j], b[j]); pane(a[j - 1], b[j], b[j - 1]); } else { pane(a[j - 1], a[j], b[j - 1]); pane(a[j], b[j], b[j - 1]); }
      if (next() < 0.46) line(...(flip ? [a[j - 1], b[j]] : [b[j - 1], a[j]]), 0.5, false); // 枝分かれ
      if (j < rings.length - 1 && next() < 0.62) line(a[j], b[j], 0.42, false); // 隣とつなぐ
      else if (j === rings.length - 1) { let from = a[j]; for (const c of corner(a[j], b[j])) { pane(from, c, b[j]); from = c; } }
    }
  });
}

/** 形と材質を 1 回だけ作り、ゲージの数だけ使い回す。slant は、区切りの下の端から上の端までの横のずれ（低くつぶして置く所では、寝て見えるので小さくする） */
export function createGaugeKit(live, { slant = SLANT, band = 0.085, room, grain }) { // band は、縁の金属の帯の幅。room は、縁に映す部屋の全方位の絵。grain は、質感のもとの模様
  const { keep } = live;
  const next = random(41);
  const body = { long: LONG, high: H, deep: D, slope: slant / H };
  const rims = createRim(live, { ...body, deep: D + 0.07, next: random(17), wide: band, room, grain, floor: FLOOR });
  const core = createCore(live, { ...body, grain, room });
  const sheen = createSheen(live, body);
  let spills = null; // 高値を更新したゲージがあるときだけ作る
  const glass = (tint, reach, extra = {}) => keep(new THREE.MeshPhysicalMaterial({
    color: 0xffffff, transmission: 1, thickness: 0.3, ior: 1.46, roughness: 0.02, dispersion: 3.2, attenuationColor: tint, attenuationDistance: reach,
    clearcoat: 1, clearcoatRoughness: 0.02, envMapIntensity: 1.25, ...extra }));
  let shattered = null; // ひびの入った面

  const crackMaterial = () => keep(new THREE.ShaderMaterial({ side: THREE.DoubleSide, blending: THREE.AdditiveBlending, depthWrite: true, uniforms: { grow: { value: 0 }, power: { value: 0 } },
    vertexShader: 'attribute float along, deep, force; varying float a, d, s; void main(){ a = along; d = deep; s = force; gl_Position = projectionMatrix*modelViewMatrix*vec4(position,1.); }',
    fragmentShader: `varying float a, d, s; uniform float grow, power;
      void main(){ if (a > grow) discard; float tip = grow < 1. ? smoothstep(grow - .14, grow, a)*2.5 : 0.;
        vec3 c = d > 0. ? vec3(1., .15, .04)*.2*d*d*d*(1. - a*.6) : mix(vec3(1., .2, .07), vec3(1., .66, .46), clamp(tip*.4 + (1. - a*2.6)*.7, 0., 1.))*(.35 + s*s*2.4)*(1.25 - a*.75 + tip);
        gl_FragColor = vec4(c*power, 1.); }` }));

  /** ゲージを 1 本作る。splinters は細かい欠片の数（小さく見えるゲージでは減らす）。cap は、破片が上がってよい高さ。climb は、あふれた光が上へ伸びる割合。haze は、砕けた芯のまわりのにじみの強さ */
  function make(model, { splinters = 46, cap = Infinity, climb = 1, haze = 1 } = {}) {
    const group = new THREE.Group();
    const { state } = model;
    const rules = model.kind === 'rules';
    const count = rules ? model.cells.length : CELLS;
    const w = (LONG - GAP * (count - 1)) / count;
    const at = (i) => -LONG / 2 + w / 2 + i * (w + GAP); // 区画の中心（線の側が 0）
    const broken = state === 'sell';
    // ひびの入る区画: 決まりは当たった合図の区画。余裕は光っている最後の区画（1 つも光らない・数が出せないときは線の側の端）
    const cracked = new Set(rules ? model.cells.flatMap((c, i) => (c === 'hit' ? [i] : [])) : state === 'review' ? [Math.max(0, (model.lit ?? 0) - 1)] : []);
    // 点く順: 線の側から。まだ判定できない区画（wait）と、消えた区画（off）は点かない
    let turn = 0;
    const order = Array.from({ length: count }, (_, i) => (rules && ['wait', 'off'].includes(model.cells[i]) ? null : turn++));
    const full = rules ? turn : (model.lit ?? 0);
    const blind = (i) => (rules ? model.cells[i] === 'wait' : model.lit === null && state !== 'sell'); // まだ判定できない区画
    const shine = { lit: 0, blue: 0, hot: 0 }; // 後ろの場面に落とす光: 光っている割合・青の強さ・朱の強さ
    const cells = order.map((k, i) => {
      const edges = sides(i, count, slant / H);
      const body = new THREE.Group();
      body.position.x = at(i);
      group.add(body);
      const inside = core(w, GAP, edges, { fog: blind(i) });
      inside.set({ span: new THREE.Vector2(at(i) / LONG + 0.5, w / LONG / 2) });
      body.add(inside.mesh);
      let crack = null;
      let panes = null;
      if (cracked.has(i)) {
        const shape = crackGeometry(w, 7 + i * 13, edges);
        crack = new THREE.Mesh(keep(shape.light), crackMaterial());
        shattered ??= glass(0xffb9a4, 3, { thickness: 0.5, ior: 1.5, dispersion: 1.2, envMapIntensity: 1.6 });
        panes = new THREE.Mesh(keep(shape.panes), shattered);
        body.add(crack, panes);
      }
      return { k, body, inside, crack, panes };
    });

    const rim = rims.rim(broken, cap);
    const gleam = sheen(w + GAP);
    group.add(rim.group, gleam.mesh);
    for (const part of [rim.group, ...cells.map((c) => c.inside.mesh)]) part.traverse((o) => o.layers.enable(1)); // 床に映る物（walls.js）。ガラスと火の粉は映さない
    const wreck = broken ? createBreak(live, { ...body, cells: count, wide: w, step: w + GAP }, { grain, room, splinters, floor: FLOOR, cap, haze }) : null;
    if (wreck) group.add(wreck.group);
    const late = spread(LONG);
    const spill = model.over && state === 'none' ? (spills ??= createSpill(live, { ...body, grain, next: random(61) }))(splinters / 46, climb) : null; // 合図があるときは、合図を優先する
    if (spill) group.add(spill.group);

    return {
      model, group, broken, cracked: [...cracked], over: Boolean(spill), full, count, shine, blind: order.every((_, i) => blind(i)),
      /**
       * lit: 点いている区画の数（線の側から。小数の端は途中の明るさ）・heat: 線の側の区画が朱に変わる（0〜1）・surge: 朱が線の側から全部の区画へ走った割合・
       * since: 砕け始めてからの秒数（負なら砕ける前）・crack: ひびが走った割合・glow: 光の強さ（0〜1）・flash: 砕けた（あふれた）瞬間の強い光・ember: ひびの光の強さ・
       * t: 漂う動きの時刻・press: あふれるとき、区画の光が詰まる強さ・over: 縁を越えてあふれた光の量
       */
      set({ lit = 0, heat = 0, surge = 0, since = -1, crack = 0, glow = 1, flash = 0, ember = glow, t = 0, over = 0, press = over }) {
        for (const [i, c] of cells.entries()) {
          const f = c.k === null ? 0 : limit(lit - c.k) * (c.crack ? limit(1 - crack * 4) : 1);
          const run = i ? limit(surge * (count + 2) - i) : 0; // 朱が、この区画まで来た割合
          c.inside.set({ on: Math.max(f, run), glow, heat: !broken ? 0 : i ? run : heat, ember: c.crack ? crack * ember : 0, over: spill ? press + flash * 0.5 : 0, time: t });
          if (c.crack) { c.crack.visible = crack > 0; c.panes.visible = crack > 0.5; c.crack.material.uniforms.grow.value = crack >= 1 ? 1.01 : crack; c.crack.material.uniforms.power.value = ember; }
          if (broken) c.body.visible = since <= late.delay(at(i) - w / 2);
        }
        shine.lit = limit(lit / count) * (rules && cracked.size ? (count - cracked.size) / count : 1);
        shine.blue = limit(lit) * glow * (broken ? 1 - heat : 1) * (spill ? 1 + press * 0.55 + over * 0.65 + flash * 0.7 : 1); // あふれると、部屋全体が青く明るくなる
        shine.hot = broken ? heat * glow * 0.62 + flash * 0.35 : cracked.size ? crack * ember * 0.22 : 0;
        spill?.set(over * glow, t, flash);
        gleam.mesh.visible = since <= 0;
        gleam.set(0.25 + 0.75 * glow);
        rim.set(since, t);
        wreck?.set(since, t, heat * glow, flash);
      },
      /** 区画の中心 */
      cell: (i) => new THREE.Vector3(at(i), 0, 0),
      /** ゲージ全体が頁のどこに見えるか（px） */
      box() {
        const p = [-1, 1].flatMap((end) => [-1, 1].flatMap((side) => [-1, 1].map((face) => live.place(group, new THREE.Vector3(end * (LONG / 2 + RIM), side * (H / 2 + RIM), (face * D) / 2)))));
        return { left: Math.min(...p.map((v) => v[0])), right: Math.max(...p.map((v) => v[0])), top: Math.min(...p.map((v) => v[1])), bottom: Math.max(...p.map((v) => v[1])) };
      },
      dispose() { group.removeFromParent(); },
    };
  }
  return { make, next, light: rims.light };
}
