// 砕けたゲージ: 線の側から割れが走り、縁も区画も全部が砕けて宙に浮く。線の側ほど遠くへ飛び、高値の側ほど近くに残る（砕けきっても、ゲージの形が読める）。
// 板ガラスの破片・細かい片・粉・粉じんと、奥に残る熱い芯。縁のかけらは gauge_body.js の createRim が、ここの動き（FLY）で飛ばす。
import { THREE, ease, random } from './live.js';

const RUN = 0.26; // 割れが、線の側の端から高値の側の端まで走る秒数
export const CALM = 1.45; // 砕け始めてから、飛んだかけらが止まるまでの秒数
const limit = (x) => Math.max(0, Math.min(1, x));

/** 区画の左右の辺の傾き [左, 右]（上へ 1 進むごとの横のずれ）。区切りは斜めで、四角い縁に接する端の辺だけまっすぐ。区切りの真ん中は等間隔なので、端の台形も広さはほかと同じ */
export const sides = (i, count, slope) => [i > 0 ? slope : 0, i < count - 1 ? slope : 0];
/** まっすぐな区画（幅 w）の中の座標 (u, v) から、辺を傾けた区画の中の位置へ */
export const lean = (w, [left, right]) => ([u, v]) => [u + v * (left + (right - left) * (u / w + 0.5)), v];

/** 物の中の x から、割れが届くまでの秒数と、飛ばす強さ */
export const spread = (long) => ({ delay: (x) => RUN * limit(x / long + 0.5), force: (x) => 0.92 - 0.8 * limit(x / long + 0.5) ** 0.38, along: (x) => limit(x / long + 0.5) });
/** 飛んだ先の高さを、下の判定の語（floor）と上の札（cap）に掛からない所で止める。同じ高さにそろうと線に見えるので、止まる所をばらす */
export const settle = (y, home, floor, cap, dice) => (y > home ? Math.min(y, Math.max(cap, home) + dice * 0.08) : Math.max(y, Math.min(floor, home) + dice * 0.12));

// かけら 1 つの動き。since は砕け始めてからの秒数。届いた瞬間に半分まで飛び、残りはゆっくり漂って止まる（全部を同じ速さで飛ばすと、すぐ止まって見える）
const FLING = `uniform float since, drift;
  float fling(float late){ float s = since - late; return s <= 0. ? 0. : .52*(1. - exp(-s/.045)) + .48*(1. - pow(1. - min(1., s/(${CALM.toFixed(2)} - late)), 3.)); }`;
/** home: 元の位置・away: 飛んだ先・axis: 回る軸・turn: x が漂う間の回る速さ、y が飛ぶ間に回る角度、z が揺れの位相・late: 割れが届くまでの秒数 */
export const FLY = `attribute vec3 home, away, axis, turn; attribute float late; ${FLING}
  mat3 spun(vec3 k, float a){ float c = cos(a), s = sin(a), o = 1. - c; return mat3(c+k.x*k.x*o, k.y*k.x*o+k.z*s, k.z*k.x*o-k.y*s, k.x*k.y*o-k.z*s, c+k.y*k.y*o, k.z*k.y*o+k.x*s, k.x*k.z*o+k.y*s, k.y*k.z*o-k.x*s, c+k.z*k.z*o); }
  vec3 flown(float b){ return mix(home, away, b) + vec3(0., sin(drift*.7 + turn.z)*.018*b, 0.); }
  float angle(float b){ return b*(turn.y + turn.x*drift); }`;
/** three.js の材質の頂点の計算に、FLY を差し込む。gone は、割れが届く前は消しておく（ガラスの破片。縁のかけらは、つながった縁として見せておく） */
export const flying = (shader, { gone = false } = {}) => {
  shader.vertexShader = shader.vertexShader.replace('#include <common>', `#include <common>\n${FLY}`)
    .replace('#include <beginnormal_vertex>', 'float b = fling(late); mat3 spin = spun(axis, angle(b)); vec3 objectNormal = spin*normal;')
    .replace('#include <begin_vertex>', `vec3 transformed = ${gone ? 'b <= 0. ? vec3(0.) : ' : ''}spin*position + flown(b);`);
};

/** 頂点の属性の列から形を作る（late だけ 1 つ、ほかは 3 つずつ） */
export const buffer = (parts) => { const g = new THREE.BufferGeometry(); for (const [name, values] of Object.entries(parts)) g.setAttribute(name, new THREE.Float32BufferAttribute(values, name === 'late' ? 1 : 3)); return g; };

/**
 * 区画の板ガラスの破片: 割れ始めの点に向かって尖った、薄くて細長い破片。区画の縁を等間隔に割って作る
 * （角度で等分すると、縦長の区画では似た大きさの粒ばかりになり、砂利に見える）。全部の区画を 1 つの形にまとめ、かけらごとの動きは頂点の属性で持つ
 */
function plateGeometry({ long, high, deep, slope, cells, wide, step }, count, floor, cap) {
  const next = random(29);
  const flow = spread(long);
  const solid = { position: [], normal: [], home: [], away: [], axis: [], turn: [], late: [] };
  const edges = { position: [], home: [], away: [], axis: [], turn: [], late: [] };
  const [halfW, halfH] = [wide / 2 - 0.02, high / 2 - 0.02];
  const round = 4 * (halfW + halfH);
  const rim = (s) => { // 区画の縁の上の、左下の角から時計回りに長さ s の点
    let d = ((s % round) + round) % round;
    for (const [length, at] of [[2 * halfH, (v) => [-halfW, -halfH + v]], [2 * halfW, (v) => [-halfW + v, halfH]], [2 * halfH, (v) => [halfW, halfH - v]], [2 * halfW, (v) => [halfW - v, -halfH]]]) { if (d <= length) return at(d); d -= length; }
    return [-halfW, -halfH];
  };
  for (let i = 0; i < cells; i++) {
    const x0 = -long / 2 + wide / 2 + i * step;
    const [late, force, right] = [flow.delay(x0 - wide / 2), flow.force(x0), flow.along(x0)]; // 区画が消える時刻（gauge_kit.js）と同じ。ずらすと、その間だけ穴が空く
    const center = [halfW * (next() - 0.4) * 0.5, halfH * (next() - 0.4) * 0.5]; // 割れ始めの点
    const bend = lean(wide, sides(i, cells, slope));
    const slanted = (p, z) => { const [x, y] = bend(p); return [x0 + x, y, z]; };
    const coarse = i > 1; // 線の側の 2 区画だけを細かく砕き、そこから先は厚い塊のまま割る（全部を細かくすると、砂利の山に見える）
    const add = (points, z0, z1, reach) => { // points は斜めにする前の座標の多角形。手前から見て反時計回りにそろえる（逆だと、表の面が消えて中が見える）
      const n = points.length;
      const area = points.reduce((sum, p, k) => { const q = points[(k + 1) % n]; return sum + p[0] * q[1] - q[0] * p[1]; }, 0);
      const outline = area > 0 ? points : [...points].reverse();
      const mid = [0, 1].map((k) => outline.reduce((sum, p) => sum + p[k], 0) / n);
      const home = new THREE.Vector3(...slanted(mid, (z0 + z1) / 2));
      const ring = (z) => outline.map((p) => new THREE.Vector3(...slanted(p, z)).sub(home));
      const [front, back] = [ring(z1), ring(z0)];
      const out = [(mid[0] - center[0]) * 1.6, (mid[1] - center[1]) * 1.6];
      const go = reach * (0.4 + next() * 1.1) * force;
      const away = home.clone().add(new THREE.Vector3(-(0.05 + go * (0.15 + next() * 0.85)) * (1 - right * 1.25) + out[0] * go, out[1] * go * 1.3 + (next() - 0.5) * 0.7 * go, (z0 + z1) * go * 1.8 + (next() - 0.4) * 0.8 * go));
      away.y = settle(away.y, home.y, floor, cap, next());
      const axis = new THREE.Vector3(next() - 0.5, next() - 0.5, next() - 0.5).normalize();
      const way = next() < 0.5 ? -1 : 1;
      const turn = coarse ? [(next() - 0.5) * 0.03, way * (0.06 + next() * 0.5) * force * 1.6, next() * 9] : [(next() - 0.5) * 0.5, way * (0.5 + next() * 2.4) * Math.min(1.5, 0.4 + go), next() * 9]; // 塊は、傾くだけで回り続けない
      const vertex = (parts, v) => { parts.position.push(v.x, v.y, v.z); parts.home.push(home.x, home.y, home.z); parts.away.push(away.x, away.y, away.z); parts.axis.push(axis.x, axis.y, axis.z); parts.turn.push(...turn); parts.late.push(late); };
      const face = (...v) => { const normal = v[1].clone().sub(v[0]).cross(v[2].clone().sub(v[0])).normalize(); for (const p of v) { vertex(solid, p); solid.normal.push(normal.x, normal.y, normal.z); } };
      for (let k = 1; k < n - 1; k++) { face(front[0], front[k], front[k + 1]); face(back[0], back[k + 1], back[k]); }
      for (let k = 0; k < n; k++) {
        const j = (k + 1) % n;
        face(back[k], back[j], front[j]);
        face(back[k], front[j], front[k]);
        for (const [p, q] of [[front[k], front[j]], [back[k], back[j]], [front[k], back[k]]]) { vertex(edges, p); vertex(edges, q); }
      }
    };
    const rays = coarse ? 3 + Math.floor(next() * 2.6 * (1 - right * 0.5)) : i ? 11 : 17;
    for (const side of coarse ? [1] : [1, -1]) { // 細かく砕ける所は、手前の面と奥の面で別々に割れる
      const cuts = Array.from({ length: rays }, (_, k) => ((k + (next() - 0.5) * 0.7 + (side > 0 ? 0 : 0.5)) / rays) * round);
      const inner = cuts.map((s) => { const [p, f] = [rim(s), 0.3 + next() * 0.32]; return [center[0] + (p[0] - center[0]) * f, center[1] + (p[1] - center[1]) * f]; });
      cuts.forEach((s, k) => {
        const [from, to] = [s, cuts[(k + 1) % rays] + (k === rays - 1 ? round : 0)];
        const corners = [0, 2 * halfH, 2 * halfH + 2 * halfW, 4 * halfH + 2 * halfW, round].filter((c) => c > from + 0.01 && c < to - 0.01).map(rim);
        const [a, b] = [inner[k], inner[(k + 1) % rays]];
        if (coarse) { add([center, rim(from), ...corners, rim(to)], -deep / 2, deep / 2, 0.30 + next() * 0.34); return; }
        const thick = 0.045 + next() * 0.075;
        const plate = (outline, reach) => add(outline, side > 0 ? deep / 2 - thick : -deep / 2, side > 0 ? deep / 2 : -deep / 2 + thick, reach);
        if (next() < 0.16) { plate([center, rim(from), ...corners, rim(to)], 0.36 + next() * 0.3); return; } // 割れ始めの点まで届く、いちばん長い破片。少しだけ混ぜる
        const cut = (p, q, f) => [p[0] + (q[0] - p[0]) * f, p[1] + (q[1] - p[1]) * f];
        const [f, g] = [0.35 + next() * 0.35, 0.35 + next() * 0.35];
        const [c, d] = [cut(a, rim(from), f), cut(b, rim(to), g)]; // 外側も 2 つに割る
        plate([c, rim(from), ...corners, rim(to), d], 0.4 + next() * 0.45);
        plate([a, c, d, b], 0.6 + next() * 0.5);
        plate([center, a, b], 1.0);
      });
    }
    for (let k = 0; k < (i === 0 ? count : coarse ? 3 : count / 3); k++) { // 細かい欠片
      const at = [(next() - 0.5) * wide * 0.7, (next() - 0.5) * high * 0.8];
      const s = 0.012 + next() ** 2 * 0.05;
      const from = (next() - 0.5) * deep * 0.7;
      add([0, 1, 2].map((q) => [at[0] + Math.cos(q * 2.1 + next()) * s, at[1] + Math.sin(q * 2.1 + next()) * s * 1.5]), from - s * 0.35, from + s * 0.35, 1.25);
    }
  }
  return { solid: buffer(solid), edges: buffer(edges) };
}

const CORES = 6;
/**
 * 砕けたゲージの、縁のほかの全部。body は区画の並び（long・high・deep・slope・cells・wide・step）、
 * splinters は細かい欠片の数（小さく見えるゲージでは減らす）、floor と cap は、かけらが下がって・上がってよい高さ、haze は芯のまわりのにじみの強さ
 */
export function createBreak(live, body, { grain, room, splinters, floor, cap, haze }) {
  const { long, high, deep, slope, wide } = body;
  const shear = (x) => slope * limit(Math.min(x + long / 2, long / 2 - x) / wide); // その場所の傾き。端の区画の中で、まっすぐへ戻る
  const { keep } = live;
  const next = random(53);
  const flow = spread(long);
  const amount = splinters / 46;
  const group = new THREE.Group();
  // 熱い芯: 線の側の端がいちばん強く、奥へ点々と続く
  const cores = [[0.035, 0.02, 1], [0.15, -0.13, 0.55], [0.31, 0.12, 0.34], [0.50, -0.05, 0.27], [0.70, 0.10, 0.2], [0.90, -0.06, 0.2]].map(([f, y, power]) => ({ at: new THREE.Vector3((f - 0.5) * long + y * shear((f - 0.5) * long), y, 0), power }));
  const shared = { since: { value: -1 }, drift: { value: 0 }, heat: { value: 0 }, flash: { value: 0 }, cores: { value: cores.map((c) => c.at.clone()) } }; // cores の z は、いまの強さ
  const HOT = `uniform vec3 cores[${CORES}]; float hot(vec3 p, float tight){ float sum = 0.; for (int i = 0; i < ${CORES}; i++) { vec2 d = (p.xy - cores[i].xy)*vec2(1.15, .85); sum += cores[i].z*exp(-dot(d, d)*tight); } return min(sum, 1.2); }`;

  // 板ガラスの破片
  const plates = plateGeometry(body, splinters, floor, cap);
  // 消えた区画の板。透けさせない（透けると、後ろの場面の色と混ざって、ゲージの形が読めなくなる）
  const pane = keep(new THREE.MeshPhysicalMaterial({ color: live.tone(0.035).lerp(new THREE.Color(0.03, 0.036, 0.05), 0.6), roughness: 0.3, metalness: 0.1, specularIntensity: 0.6, clearcoat: 0.28, clearcoatRoughness: 0.05 }));
  pane.onBeforeCompile = (shader) => {
    Object.assign(shader.uniforms, shared);
    flying(shader, { gone: true });
    shader.vertexShader = shader.vertexShader.replace('#include <project_vertex>', 'lit = hot(transformed, 2.6); was = home + position;\n#include <project_vertex>').replace('void main() {', `${HOT}\nvarying float lit; varying vec3 was;\nvoid main() {`);
    // 朱の光に近い欠片ほど、割れ口（横から見える面）が光を拾う
    shader.fragmentShader = shader.fragmentShader.replace('void main() {', 'varying float lit; varying vec3 was; uniform float heat, flash;\nvoid main() {')
      // 表の面には、割れる前の区画と同じ、ななめの市松を残す（映り込みにも模様が出る）。was は、割れる前の位置
      .replace('#include <opaque_fragment>', `{ float u = was.x - was.y*${slope.toFixed(5)}; vec2 d = vec2(u + was.y, u - was.y)*8.2; float f = clamp(max(fwidth(d.x), fwidth(d.y))*3.6, .02, 1.), check = mix(smoothstep(-f, f, sin(d.x*3.14159)*sin(d.y*3.14159)), .5, smoothstep(.45, 1., f));
          float front = step(${(deep / 2 - 0.004).toFixed(4)}, abs(was.z)), far = was.x/${long.toFixed(4)} + .5;
          outgoingLight *= 1. + front*(check - .5)*.9;
          // 塊の割れ口: 奥の朱が、割れ目から漏れる（奥ほど明るい）
          outgoingLight += (1. - front)*smoothstep(.16, .26, far)*(heat + flash)*vec3(1., .17, .04)*(.24 + 1.05*exp(-(far - .2)*3.2))*(.10 + .90*pow(clamp(.5 - was.z/${deep.toFixed(4)}, 0., 1.), 1.7)); } // 面の端では、補間した値が 0 をわずかに割る（そのままだと計算が壊れて、白く飛ぶ）
        #include <opaque_fragment>`)
      .replace('#include <emissivemap_fragment>', 'float side = 1. - abs(dot(normal, normalize(vViewPosition))); totalEmissiveRadiance += vec3(1., .17, .05)*lit*(heat + flash)*(.02 + 1.1*side*side*side);');
  };
  pane.customProgramCacheKey = () => 'plates';
  const line = keep(new THREE.ShaderMaterial({ transparent: true, depthWrite: false, blending: THREE.AdditiveBlending, uniforms: shared,
    vertexShader: `${FLY} ${HOT} varying float near; void main(){ float b = fling(late); vec3 p = b <= 0. ? vec3(0.) : spun(axis, angle(b))*position + flown(b); near = hot(p, 3.2); gl_Position = projectionMatrix*modelViewMatrix*vec4(p, 1.); }`,
    fragmentShader: 'varying float near; uniform float heat, flash; void main(){ gl_FragColor = vec4(mix(vec3(.05,.02,.015), vec3(1.4,.55,.3), min(1., near*near*near))*(heat*.5 + flash*.6), 1.); }' })); // 縁の光は、熱い所の近くだけ（全部に付けると、線画に見える）
  group.add(new THREE.Mesh(keep(plates.solid), pane), new THREE.LineSegments(keep(plates.edges), line));

  // 芯のまわりのにじみ
  const glare = new THREE.Mesh(keep(new THREE.PlaneGeometry(long + 1.6, 2.2)), keep(new THREE.ShaderMaterial({ transparent: true, depthWrite: false, blending: THREE.AdditiveBlending, uniforms: shared,
    vertexShader: 'varying vec2 at; void main(){ at = position.xy; gl_Position = projectionMatrix*modelViewMatrix*vec4(position, 1.); }',
    fragmentShader: `varying vec2 at; uniform vec3 cores[${CORES}]; uniform float heat, flash, drift;
      void main(){ vec3 c = vec3(0.); float beat = 1. + sin(drift*5.2)*.05 + sin(drift*13.)*.025;
        for (int i = 0; i < ${CORES}; i++) { vec2 d = at - cores[i].xy, q = vec2(d.x - d.y*.283, d.y*.62); float r = dot(q, q), k = cores[i].z, size = mix(2.2, 1., min(1., k));
          c += (vec3(1., .15, .035)*exp(-r*9.*size)*${(0.85 * haze).toFixed(3)} + vec3(1.4, .40, .12)*exp(-r*46.*size)*1.2 + vec3(1.6, 1.05, .7)*exp(-r*260.*size)*1.5)*k; }
        gl_FragColor = vec4(c*(heat + flash*2.4)*beat*(1. - smoothstep(.6, 1.08, abs(at.y)))*(1. - smoothstep(${(long / 2 + 0.3).toFixed(3)}, ${(long / 2 + 0.78).toFixed(3)}, abs(at.x))), 1.); }` })));
  glare.position.z = 0.04;
  glare.renderOrder = 2;
  group.add(glare);

  if (splinters) {
    // 細かい片・粉・粉じん。1 粒ごとに「元の位置・飛ぶ先」を持ち、動きは GPU でまとめて計算する（描く命令は 3 回）
    const scatter = (reach) => { // 近くに濃く、遠くへ行くほどまばら。線の側（左）へ多めに
      const u = (next() ** 2.6 - 0.5) * long; // ほとんどは線の側
      const [force, right] = [flow.force(u), flow.along(u)];
      const home = [u, (next() - 0.5) * high * 0.98, (next() - 0.5) * deep * 0.8];
      const [turn, tilt] = [next() * Math.PI * 2, Math.acos(2 * next() - 1)];
      const far = reach * force * (0.10 + 1.0 * next() ** 2.1);
      const away = [home[0] + (Math.sin(tilt) * Math.cos(turn) * 0.95 - 0.42 * (1 - right * 1.25)) * far, home[1] * 1.06 + Math.cos(tilt) * far * 0.72, home[2] + Math.sin(tilt) * Math.sin(turn) * far * 0.95 + far * 0.16];
      const [from, to] = [home, away].map(([x, y, z]) => [x + y * shear(u), y, z]);
      to[1] = settle(to[1], from[1], floor, cap, next());
      return [from, to, flow.delay(u)];
    };
    const MOVE = `${FLING} vec3 moved(vec3 home, vec3 away, float seed, float b){ return mix(home, away, b) + vec3(sin(drift*.5 + seed*40.), sin(drift*.6 + seed*70.), cos(drift*.4 + seed*90.))*.02*b; }`;
    const add = { transparent: true, depthWrite: false, blending: THREE.AdditiveBlending };

    const chips = keep(new THREE.InstancedBufferGeometry()); // 尖った薄い三角の板
    {
      const [a, b, c] = [[-0.5, -0.35], [0.62, -0.18], [-0.12, 0.6]];
      const face = (z, flip) => (flip ? [a, c, b] : [a, b, c]).map(([x, y]) => [x, y, z]);
      const side = (p, q) => [[...p, -0.07], [...q, -0.07], [...q, 0.07], [...p, -0.07], [...q, 0.07], [...p, 0.07]];
      chips.setAttribute('position', new THREE.Float32BufferAttribute([...face(0.07), ...face(-0.07, true), ...side(a, b), ...side(b, c), ...side(c, a)].flat(), 3));
      chips.computeVertexNormals();
    }
    chips.instanceCount = Math.round(1500 * amount);
    const own = { home: [], away: [], spin: [], look: [], late: [] };
    for (let i = 0; i < chips.instanceCount; i++) {
      const [home, away, late] = scatter(1.55);
      own.home.push(...home);
      own.away.push(...away);
      own.late.push(late);
      own.spin.push(next() - 0.5, next() - 0.5, next() - 0.5, (next() - 0.5) * 16);
      own.look.push(0.012 + 0.085 * next() ** 4.2, next(), 0.5 + next() * 1.3); // 大きさ（小さいものほど多い）・種・細長さ
    }
    for (const [name, size] of [['home', 3], ['away', 3], ['spin', 4], ['look', 3], ['late', 1]]) chips.setAttribute(name, new THREE.InstancedBufferAttribute(new Float32Array(own[name]), size));
    const shard = new THREE.Mesh(chips, keep(new THREE.ShaderMaterial({ ...add, side: THREE.DoubleSide, uniforms: { ...shared, room: { value: room } },
      vertexShader: `attribute vec3 home, away, look; attribute vec4 spin; attribute float late; varying vec3 n, eye; varying float near; ${MOVE} ${HOT}
        void main(){ float b = fling(late); vec3 k = normalize(spin.xyz + 1e-4), v = position*vec3(1., look.z, 1.)*look.x*step(.0001, b), m = normal; float a = spin.w*b + (look.y - .5)*1.6*drift + look.y*9., c = cos(a), s = sin(a);
          v = v*c + cross(k, v)*s + k*dot(k, v)*(1. - c); m = m*c + cross(k, m)*s + k*dot(k, m)*(1. - c);
          vec3 go = away - home; float rush = length(go)*(1. - smoothstep(.12, .62, b))*step(.001, b); go = normalize(go + 1e-5); v += go*dot(v, go)*rush*16.; // 飛んでいる間は、向きに沿って伸びて見える
          vec3 p = moved(home, away, look.y, b); near = hot(p, 2.4);
          vec4 at = modelViewMatrix*vec4(p + v, 1.); eye = at.xyz; n = normalMatrix*m; gl_Position = projectionMatrix*at; }`,
      fragmentShader: `varying vec3 n, eye; varying float near; uniform float heat, flash; uniform sampler2D room;
        void main(){ vec3 e = normalize(eye), m = normalize(n); m *= -sign(dot(e, m)); vec3 d = reflect(e, m); float az = atan(d.x, d.z)*57.2958, el = asin(clamp(d.y, -1., 1.))*57.2958, thin = pow(1. - abs(dot(e, m)), 4.);
          vec3 c = vec3(1., .97, .94)*(smoothstep(20., 32., az)*(1. - smoothstep(96., 116., az))*smoothstep(-20., -8., el)*(1. - smoothstep(26., 40., el))*.9 + smoothstep(48., 54., el)*(1. - smoothstep(68., 74., el))*1.3);
          c += texture2D(room, vec2(.5 + atan(d.x, -d.z)/6.28319, .5 + el/180.)).rgb*.9;
          c *= .14 + .86*thin;
          c += mix(vec3(1., .13, .03), vec3(1.7, .66, .26), near*near)*near*(heat*1.1 + flash*2.2)*(.10 + .90*pow(abs(dot(m, normalize(vec3(.2, .3, 1.)))), 3.));
          gl_FragColor = vec4(c, 1.); }` })));

    const dust = { position: [], away: [], salt: [], late: [] };
    for (let i = 0; i < 2600 * amount; i++) { const [home, away, late] = scatter(2.1); dust.position.push(...home); dust.away.push(...away); dust.salt.push(next(), next(), 0); dust.late.push(late); }
    const powder = new THREE.Points(keep(buffer(dust)), keep(new THREE.ShaderMaterial({ ...add, uniforms: { ...shared, ratio: live.ratio },
      vertexShader: `attribute vec3 away, salt; attribute float late; uniform float ratio, heat, flash; varying vec3 tint; ${MOVE} ${HOT}
        void main(){ float b = fling(late); vec3 p = moved(position, away, salt.x, b); float near = hot(p, 1.7), blink = pow(.5 + .5*sin(drift*(1.2 + salt.x*2.6) + salt.y*40.), 6.); // 向きが変わるたびに、一瞬だけ光る
          tint = (mix(vec3(.34, .36, .42), vec3(1.6, .42, .12), min(1., near))*(.10 + 1.5*blink) + vec3(1.8, .7, .3)*flash*near*2.)*(.35 + .65*heat)*smoothstep(0., .02, b);
          vec4 at = modelViewMatrix*vec4(p, 1.); gl_PointSize = ratio*(1.6 + 6.5*salt.y*salt.y*salt.y)*3.5/-at.z; gl_Position = projectionMatrix*at; }`,
      fragmentShader: 'varying vec3 tint; void main(){ float r = length(gl_PointCoord - .5)*2.; if (r > 1.) discard; gl_FragColor = vec4(tint*(1. - r*r), 1.); }' })));

    const puffs = keep(new THREE.InstancedBufferGeometry());
    puffs.setAttribute('position', new THREE.Float32BufferAttribute([-1, -1, 0, 1, -1, 0, 1, 1, 0, -1, -1, 0, 1, 1, 0, -1, 1, 0], 3));
    puffs.instanceCount = 20;
    const cloud = { home: [], away: [], salt: [] };
    for (let i = 0; i < 20; i++) { const u = (next() ** 1.3 - 0.5) * long; cloud.home.push(u, 0, 0); cloud.away.push(u - 0.25 * (1 - flow.along(u)) + (next() - 0.6) * 1.2, (next() - 0.5) * 1.25 * flow.force(u), (next() - 0.4) * 0.7); cloud.salt.push(next(), (0.34 + next() * 0.42) * (0.6 + 0.4 * flow.force(u)), flow.delay(u)); }
    for (const [name, values] of Object.entries(cloud)) puffs.setAttribute(name, new THREE.InstancedBufferAttribute(new Float32Array(values), 3));
    const smoke = new THREE.Mesh(puffs, keep(new THREE.ShaderMaterial({ ...add, uniforms: { ...shared, grain: { value: grain } },
      vertexShader: `attribute vec3 home, away, salt; varying vec2 at; varying float near, seed; ${FLING} ${HOT} void main(){ float b = fling(salt.z); at = position.xy; seed = salt.x; vec3 p = mix(home, away, b); near = hot(p, 1.3); vec4 m = modelViewMatrix*vec4(p, 1.); m.xy += position.xy*salt.y*(.35 + .65*b)*step(.0001, b); gl_Position = projectionMatrix*m; }`,
      fragmentShader: `varying vec2 at; varying float near, seed; uniform float heat, flash, drift; uniform sampler2D grain;
        void main(){ float r = dot(at, at); if (r > 1.) discard; vec2 u = at*.16 + seed*3.; float puff = texture2D(grain, u + vec2(drift*.006, -drift*.009)).a*texture2D(grain, u*2.3 - vec2(drift*.01, 0.) + .4).a;
          gl_FragColor = vec4(mix(vec3(.30, .035, .012), vec3(.95, .30, .10), min(1., near))*(puff*.75 + .10)*(1. - r)*(1. - r)*(heat*.22 + flash*.9)*${haze.toFixed(3)}, 1.); }` })));
    for (const o of [smoke, powder, shard]) { o.renderOrder = 4; group.add(o); }
  }
  for (const o of group.children) o.frustumCulled = false; // 飛んだ先まで含めた範囲は、形からは分からない

  return {
    group,
    /** since: 砕け始めてからの秒数（負なら砕ける前）・t: 漂う動きの時刻・heat: 芯の熱・flash: 砕けた瞬間の強い光 */
    set(since, t, heat, flash) {
      group.visible = since > 0;
      Object.assign(shared.since, { value: since });
      shared.drift.value = t;
      shared.heat.value = heat;
      shared.flash.value = flash;
      cores.forEach(({ at, power }, i) => { shared.cores.value[i].z = power * ease((since - flow.delay(at.x)) / 0.05) * (1 + 0.18 * Math.sin(t * (1.1 + i * 0.37) + i * 2.1)); }); // 芯は、割れが届いた順に点き、ばらばらに息をする
    },
  };
}
