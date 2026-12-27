// 心証ゲージの本体の形と材質: 削り出しの白い縁・区画の中身（市松の地が光る板）・表のガラス・縁からあふれる光。砕けた後は gauge_break.js。
// 原作のゲージ（太い白縁・青の詰まった面・ななめの市松・区切りの線）を、厚みのある物にする。
import { buffer, flying, lean, settle, spread } from './gauge_break.js';
import { THREE } from './live.js';

/**
 * 質感の元になる、つながる模様を 1 枚焼く: R と G は水面の集光模様（光の筋）・B は細かい傷・A は指の跡のむら。
 * 集光模様の式は、WebGL の作例で広く使われている「tileable water caustic」（反復 5 回）。
 * シェーダーの組み立てに時間がかかるので、場面の絵を読んでいる間に、並行して始めておく。
 * 待つ間に場面が捨てられたら焼かずに null を返す（捨てた後に描くと、資源がもう一度作られて残る）
 */
export async function createGrain(live) {
  const { renderer } = live;
  const target = live.keep(new THREE.WebGLRenderTarget(512, 512, { wrapS: THREE.RepeatWrapping, wrapT: THREE.RepeatWrapping, minFilter: THREE.LinearMipmapLinearFilter, generateMipmaps: true, depthBuffer: false, anisotropy: 4 }));
  const m = new THREE.ShaderMaterial({ depthTest: false, depthWrite: false,
    vertexShader: 'varying vec2 vUv; void main(){ vUv = uv; gl_Position = vec4(position.xy, 0., 1.); }',
    fragmentShader: `varying vec2 vUv;
      float hash(vec2 p){ p = fract(p*vec2(123.34, 456.21)); p += dot(p, p + 45.32); return fract(p.x*p.y); }
      float noise(vec2 p, float n){ vec2 i = floor(p), f = fract(p); f = f*f*(3. - 2.*f); // n ますでつながる
        return mix(mix(hash(mod(i, n)), hash(mod(i + vec2(1., 0.), n)), f.x), mix(hash(mod(i + vec2(0., 1.), n)), hash(mod(i + 1., n)), f.x), f.y); }
      float caustic(vec2 uv, float time){ vec2 p = mod(uv*6.2831853, 6.2831853) - 250., i = p; float c = 1.;
        for (int n = 0; n < 5; n++) { float t = time*(1. - 3.5/float(n + 1)); i = p + vec2(cos(t - i.x) + sin(t + i.y), sin(t - i.y) + cos(t + i.x)); c += 1./length(vec2(p.x/(sin(i.x + t)/.005), p.y/(cos(i.y + t)/.005))); }
        return clamp(pow(abs(1.17 - pow(c/5., 1.4)), 8.), 0., 1.); }
      void main(){ float mark = 0.;
        for (int i = 0; i < 46; i++) { float n = float(i); vec2 o = vec2(hash(vec2(n, 1.)), hash(vec2(n, 2.))), d = fract(vUv - o + .5) - .5; float a = hash(vec2(n, 3.))*6.283, len = .03 + .16*pow(hash(vec2(n, 4.)), 3.); // 向きのばらばらな、細い傷
          vec2 u = vec2(cos(a), sin(a)); float along = dot(d, u), off = abs(dot(d, vec2(-u.y, u.x)) - along*along*.6); mark = max(mark, (1. - smoothstep(.0006, .0018, off))*(1. - smoothstep(len*.5, len, abs(along)))*(.3 + .7*hash(vec2(n, 5.)))); }
        float smudge = noise(vUv*4., 4.)*.5 + noise(vUv*9., 9.)*.3 + noise(vUv*32., 32.)*.2;
        gl_FragColor = vec4(caustic(vUv, 23.7), caustic(vUv, 41.3), mark, smoothstep(.42, .72, smudge)); }` });
  const quad = new THREE.Mesh(new THREE.PlaneGeometry(2, 2), m);
  quad.frustumCulled = false;
  const [flat, eye] = [new THREE.Scene(), new THREE.Camera()];
  flat.add(quad);
  try {
    renderer.setRenderTarget(target);
    const ready = renderer.compileAsync(flat, eye);
    renderer.setRenderTarget(null);
    await ready;
    if (live.gone()) return null;
    renderer.setRenderTarget(target);
    renderer.render(flat, eye);
    renderer.setRenderTarget(null);
    return target.texture;
  } finally {
    quad.geometry.dispose();
    m.dispose();
  }
}

/** 幅 w・高さ h の四角の角。左下から反時計回り */
const box = (w, h) => [[-w / 2, -h / 2], [w / 2, -h / 2], [w / 2, h / 2], [-w / 2, h / 2]];

/** 角を丸めた多角形。points は順に並んだ頂点、r は角の丸み（頂点ごとに変えられる） */
export function rounded(points, r, Type = THREE.Shape) {
  const path = new Type();
  points.forEach((a, i) => {
    const [b, c] = [points[(i + 1) % points.length], points[(i + points.length - 1) % points.length]];
    const size = Math.min(Array.isArray(r) ? r[i] : r, a.distanceTo(b) / 2.1, a.distanceTo(c) / 2.1);
    const [u, v] = [b.clone().sub(a).setLength(size), c.clone().sub(a).setLength(size)];
    if (i === 0) path.moveTo(a.x + v.x, a.y + v.y); else path.lineTo(a.x + v.x, a.y + v.y);
    path.quadraticCurveTo(a.x, a.y, a.x + u.x, a.y + u.y);
  });
  path.closePath();
  return path;
}

/** 区画の形（幅 w・高さ h・左右の辺の傾き） */
const cellShape = (w, h, edges, r) => rounded(box(w, h).map((p) => new THREE.Vector2(...lean(w, edges)(p))), r);

/** 角を丸めた多角形（反時計回り）の輪郭を、点 p と外向きの向き n と、そこまでの長さ s の列にする */
function outline(corners, r, steps = 9) {
  const out = [];
  corners.forEach((a, i) => {
    const u = a.clone().sub(corners[(i + corners.length - 1) % corners.length]).normalize(); // 角へ入る向き
    const v = corners[(i + 1) % corners.length].clone().sub(a).normalize(); // 角から出る向き
    const turn = Math.atan2(u.x * v.y - u.y * v.x, u.dot(v));
    const center = a.clone().addScaledVector(u, -r * Math.tan(turn / 2)).add(new THREE.Vector2(-u.y, u.x).multiplyScalar(r));
    for (let k = 0; k <= steps; k++) {
      const angle = Math.atan2(-u.x, u.y) + (turn * k) / steps;
      const n = new THREE.Vector2(Math.cos(angle), Math.sin(angle));
      out.push({ p: center.clone().addScaledVector(n, r), n });
    }
  });
  out.forEach((o, i) => { o.s = i === 0 ? 0 : out[i - 1].s + o.p.distanceTo(out[i - 1].p); });
  return Object.assign(out, { total: out.at(-1).s + out.at(-1).p.distanceTo(out[0].p) });
}

/** 輪郭の from から to まで（長さ。1 周を超えてよい）を切り出す */
function stretch(path, from, to) {
  const at = (s) => {
    const m = ((s % path.total) + path.total) % path.total;
    let i = path.length - 1;
    while (path[i].s > m) i--;
    const [a, b] = [path[i], path[(i + 1) % path.length]];
    const f = (m - a.s) / ((i + 1 < path.length ? b.s : path.total) - a.s || 1);
    return { p: a.p.clone().lerp(b.p, f), n: a.n.clone().lerp(b.n, f).normalize() };
  };
  const inside = [0, 1].flatMap((lap) => path.map((o) => ({ ...o, s: o.s + lap * path.total }))).filter((o) => o.s > from + 1e-4 && o.s < to - 1e-4);
  return [at(from), ...inside, at(to)];
}

/**
 * 断面（section）を輪郭に沿って通した形。断面は [材質の番号, [[外へ d, 手前へ z, 向きの d, 向きの z], …]] の列で、合わせて 1 周する。
 * 向きを計算で持たせるので、磨いた曲面に光が途切れずに映る。torn のときは両端が割れ口になる（断面の点ごとに、端の位置がずれる）。
 */
function sweep(ring, section, { closed = false, torn = 0, next = null } = {}) {
  const [position, normal, uv, faces] = [[], [], [], [[], [], []]]; // uv は、輪郭に沿った長さと、断面の何番目の面か（磨き筋と溝に使う）
  const push = (p, z, n, u = 0, v = 0) => { position.push(p.x, p.y, z); normal.push(n.x, n.y, n.z); uv.push(u, v); return position.length / 3 - 1; };
  let gone = 0;
  const reach = ring.map(({ p }, i) => (gone += i ? p.distanceTo(ring[i - 1].p) : 0));
  const last = ring.length - 1;
  const loop = section.flatMap(([, points]) => points);
  const jag = [0, 1].map(() => loop.map(() => (torn ? (next() - 0.5) * 2 * torn : 0)));
  const spot = (i, k) => { // 輪郭の i 番目・断面の k 番目の点
    const { p, n } = ring[i];
    const q = p.clone().addScaledVector(n, loop[k][0]);
    if (torn && (i === 0 || i === last)) q.addScaledVector(ring[Math.min(i + 1, last)].p.clone().sub(ring[Math.max(i - 1, 0)].p).normalize(), jag[i === 0 ? 0 : 1][k]);
    return q;
  };
  let k = 0;
  for (const [index, [material, points]] of section.entries()) {
    const rows = ring.map(({ n }, i) => points.map(([, z, nd, nz], j) => push(spot(i, k + j), z, { x: n.x * nd, y: n.y * nd, z: nz }, reach[i], index + (j / (points.length - 1)) * 0.99)));
    for (let i = 0; i < (closed ? ring.length : last); i++) {
      const [a, b] = [rows[i], rows[(i + 1) % ring.length]];
      for (let j = 0; j < points.length - 1; j++) faces[material].push(a[j], a[j + 1], b[j], b[j], a[j + 1], b[j + 1]);
    }
    k += points.length;
  }
  if (torn) for (const i of [0, last]) { // 割れ口
    const along = ring[Math.min(i + 1, last)].p.clone().sub(ring[Math.max(i - 1, 0)].p).normalize().multiplyScalar(i === 0 ? -1 : 1);
    const spots = loop.map((_, j) => spot(i, j));
    const [middle, z] = [spots.reduce((m, q) => m.addScaledVector(q, 1 / spots.length), new THREE.Vector2()), loop.reduce((m, q) => m + q[1] / loop.length, 0)];
    spots.forEach((q, j) => {
      const h = (j + 1) % spots.length;
      const n = new THREE.Vector3(along.x + (next() - 0.5) * 0.7, along.y + (next() - 0.5) * 0.7, (next() - 0.5) * 0.7).normalize();
      faces[2].push(push(middle, z, n), push(q, loop[j][1], n), push(spots[h], loop[h][1], n));
    });
  }
  const g = new THREE.BufferGeometry();
  g.setAttribute('position', new THREE.Float32BufferAttribute(position, 3));
  g.setAttribute('normal', new THREE.Float32BufferAttribute(normal, 3));
  g.setAttribute('uv', new THREE.Float32BufferAttribute(uv, 2));
  g.setIndex(faces.flat());
  let start = 0;
  faces.forEach((f, i) => { if (f.length) g.addGroup(start, f.length, i); start += f.length; });
  return g;
}

/** 楕円の弧の点と向き（断面の丸み）。角度は度で、0 が外、90 が手前 */
const arc = (d, z, rd, rz, from, to, n = 7) => Array.from({ length: n + 1 }, (_, i) => {
  const a = ((from + ((to - from) * i) / n) * Math.PI) / 180;
  const v = new THREE.Vector2(Math.cos(a) / rd, Math.sin(a) / rz).normalize();
  return [d + Math.cos(a) * rd, z + Math.sin(a) * rz, v.x, v.y];
});

/**
 * 縁の映り込みだけに使う撮影の部屋。磨いた金属の質感は、何が映るかで決まる: 正面から右へ続く大きな白い板（表の面が拾う。右ほど明るいので、揺れると光が流れる）・天井の細い板（上の丸みに走る線）・
 * 左の板（端の側面が拾う）・その間の暗い隙間・タブの色の床。
 */
function studioFor(live, picture) {
  const room = new THREE.Scene();
  room.add(new THREE.Mesh(new THREE.SphereGeometry(10, 48, 32), new THREE.ShaderMaterial({ side: THREE.BackSide, defines: picture ? { ROOM: 1 } : {}, uniforms: { ground: { value: live.tone(0.4) }, picture: { value: picture } },
    vertexShader: 'varying vec3 d; void main(){ d = position; gl_Position = projectionMatrix*modelViewMatrix*vec4(position, 1.); }',
    fragmentShader: `varying vec3 d; uniform vec3 ground; uniform sampler2D picture; // picture は、ゲージの所から見た部屋（場面の絵と一緒に描いたもの）。真ん中がカメラの向き
      float box(float v, float a, float b, float s){ return smoothstep(a - s, a + s, v)*(1. - smoothstep(b - s, b + s, v)); }
      void main(){ vec3 n = normalize(d); float az = atan(n.x, n.z)*57.2958, el = asin(clamp(n.y, -1., 1.))*57.2958; // az: 0 が手前・90 が右
        #ifdef ROOM
        vec3 c = texture2D(picture, vec2(.5 + atan(n.x, -n.z)/6.28319, .5 + el/180.)).rgb*1.15;
        #else
        vec3 c = vec3(.012, .014, .02) + ground*(.10 + .75*(1. - smoothstep(-52., -4., el)));
        #endif
        c += vec3(1., .985, .96)*1.42*box(az, -58., 124., 9.)*box(el, -44., 34., 5.)*mix(.62, 1., smoothstep(-52., 16., az))*mix(1., .56, smoothstep(40., 118., az))*mix(.74, 1., smoothstep(-40., 12., el));
        c += vec3(.92, .97, 1.)*1.7*box(el, 52., 70., 2.5);
        c += vec3(.86, .93, 1.)*1.15*box(az, -112., -86., 3.)*box(el, -46., 40., 7.);
        gl_FragColor = vec4(c, 1.); }` })));
  const pmrem = new THREE.PMREMGenerator(live.renderer);
  const target = live.keep(pmrem.fromScene(room, 0));
  pmrem.dispose();
  room.children[0].geometry.dispose();
  room.children[0].material.dispose();
  return target.texture;
}

/**
 * 縁: 磨いた白い金属の帯を手前と奥に 2 本、その間に黒い胴、内側に黒いガラスの細い縁。1 つの断面にして、輪郭に沿って通す。
 * 砕けるときは、同じ帯を割って飛ばす（別の形の板を飛ばすと、縁が壊れたように見えない）。
 */
export function createRim(live, { long, high, deep, next, wide, room, grain, floor }) { // floor は、かけらが下がってよい高さ
  const [bezel, h] = [0.045, deep / 2]; // 黒いガラスの縁の幅。wide は金属の帯の幅
  const path = outline(box(long + 2 * (0.012 + bezel), high + 2 * (0.012 + bezel)).map((p) => new THREE.Vector2(...p)), 0.075); // 帯の内側
  const [band, waist] = [0.115, 0.016]; // 帯の厚み・胴のへこみ
  const section = [
    [1, [[-bezel, -h + 0.03, -1, 0], [-bezel, h - 0.05, -1, 0]]], // 内側の壁
    [1, [[-bezel, h - 0.05, 0, 1], [0.004, h - 0.05, 0, 1]]], // 黒いガラスの縁
    [0, [...arc(0.03, h - 0.026, 0.03, 0.026, 180, 90, 5), ...arc(wide - 0.05, h - 0.05, 0.05, 0.05, 90, 0), [wide, h - band, 1, 0]]], // 手前の帯
    [1, [[wide, h - band, 0, -1], [wide - waist, h - band, 0, -1]]],
    [1, [[wide - waist, h - band, 1, 0], [wide - waist, -h + band * 0.8, 1, 0]]], // 胴
    [1, [[wide - waist, -h + band * 0.8, 0, 1], [wide, -h + band * 0.8, 0, 1]]],
    [0, [[wide, -h + band * 0.8, 1, 0], ...arc(wide - 0.04, -h + 0.04, 0.04, 0.04, 0, -90), [-bezel, -h, 0, -1]]], // 奥の帯
  ];
  const studio = studioFor(live, room);
  // 金属: 輪郭に沿った磨き筋と、角に近いほど多い小さな当たり傷。胴: 縦の細かい溝。fly は、かけらとして飛ばす版の動きの値
  const finish = (values, code, fly) => {
    const m = live.keep(new THREE.MeshPhysicalMaterial({ envMap: studio, ...values }));
    m.onBeforeCompile = (shader) => {
      Object.assign(shader.uniforms, { grain: { value: grain } }, fly);
      if (fly) flying(shader);
      shader.vertexShader = shader.vertexShader.replace('void main() {', 'varying vec2 made;\nvoid main() { made = uv;');
      shader.fragmentShader = shader.fragmentShader.replace('void main() {', 'varying vec2 made; uniform sampler2D grain;\nvoid main() {').replace('#include <normal_fragment_maps>', `#include <normal_fragment_maps>\n${code}`);
    };
    m.customProgramCacheKey = () => `${code}${Boolean(fly)}`;
    return m;
  };
  const surfaces = (fly) => [finish({ color: 0xf6f8fc, roughness: 0.14, metalness: 1 }, `{ float brush = texture2D(grain, vec2(made.x*.05, made.y*2.7)).a - .5, fine = texture2D(grain, vec2(made.x*.11, made.y*9.3)).a - .5, nick = texture2D(grain, vec2(made.x*.9, made.y*.35)).b;
    vec3 across = normalize(cross(dFdx(vViewPosition)*dFdy(made.x) - dFdy(vViewPosition)*dFdx(made.x), normal)); across = dot(across, across) > .5 ? across : vec3(0.);
    normal = normalize(normal + cross(normal, across)*(fine*.050 + brush*.03) + across*nick*.10); roughnessFactor = clamp(roughnessFactor + brush*.10 + nick*.25, .06, .6); }`, fly),
  finish({ color: 0x05070b, roughness: 0.42, metalness: 0.2 }, `if (made.y > 4. && made.y < 5.) { float w = fwidth(made.x)*17.; vec3 along = normalize(dFdx(vViewPosition)*dFdy(made.y) - dFdy(vViewPosition)*dFdx(made.y)); normal = normalize(normal + along*sin(made.x*17.*6.2832)*.75*(1. - smoothstep(.25, .6, w))); }`, fly)];
  const coats = [surfaces()]; // 使っている材質の組: [金属, 胴, 割れ口]。砕けたゲージは、動きの値が別々なので、1 本ごとに持つ
  let whole = null;
  // 縁を 1 周ぶん割って、かけらを 1 つの形にまとめる（かけらの数だけ描く命令を出さない）
  const shatter = (cap) => {
    const flow = spread(long);
    const out = { position: [], normal: [], home: [], away: [], axis: [], turn: [], late: [] };
    const [uv, faces] = [[], [[], [], []]];
    let from = 0;
    while (from < path.total) { // 線の側は短く、高値の側は長いまま折れる。長さをばらす（そろうと、切り分けたように見える）
      const here = flow.along(stretch(path, from, from + 1e-3)[0].p.x);
      const reach = from + (0.14 + 1.5 * here ** 0.8) * (0.55 + next() * 0.9);
      const to = path.total - reach < 0.12 ? path.total : reach;
      const g = sweep(stretch(path, from, to), section, { torn: 0.028, next });
      from = to;
      g.computeBoundingBox();
      const home = g.boundingBox.getCenter(new THREE.Vector3());
      g.translate(-home.x, -home.y, -home.z);
      const [force, right] = [flow.force(home.x), flow.along(home.x)];
      const away = home.clone().add(new THREE.Vector3(
        -(0.06 + next() ** 1.6 * 0.95) * (1 - right * 1.15) + (next() - 0.4) * 0.2,
        home.y * (0.10 + next() * 0.62) + (next() - 0.5) * 0.24,
        (next() - 0.28) * 1.05).multiplyScalar(force));
      away.y = settle(away.y, home.y, floor, cap, next());
      const axis = new THREE.Vector3(next() - 0.5, next() - 0.5, next() - 0.5).normalize();
      const turn = [(next() - 0.5) * 0.12, (next() < 0.5 ? -1 : 1) * (0.25 + next() * 1.7) * force, next() * 9];
      const base = out.late.length;
      const [p, n, u] = ['position', 'normal', 'uv'].map((name) => g.getAttribute(name).array);
      for (let i = 0; i < p.length / 3; i++) {
        out.position.push(p[i * 3], p[i * 3 + 1], p[i * 3 + 2]);
        out.normal.push(n[i * 3], n[i * 3 + 1], n[i * 3 + 2]);
        out.home.push(home.x, home.y, home.z);
        out.away.push(away.x, away.y, away.z);
        out.axis.push(axis.x, axis.y, axis.z);
        out.turn.push(...turn);
        out.late.push(flow.delay(home.x));
        uv.push(u[i * 2], u[i * 2 + 1]);
      }
      for (const { start, count, materialIndex } of g.groups) for (let i = start; i < start + count; i++) faces[materialIndex].push(base + g.index.array[i]);
      g.dispose();
    }
    const all = live.keep(buffer(out));
    all.setAttribute('uv', new THREE.Float32BufferAttribute(uv, 2));
    all.setIndex(faces.flat());
    let start = 0;
    faces.forEach((f, i) => { all.addGroup(start, f.length, i); start += f.length; });
    return all;
  };
  return {
    /** 映り込みの強さ（0〜1）と、割れ口の熱 */
    light(power, heat = 0) { for (const [metal, dark, raw] of coats) { metal.envMapIntensity = power; dark.envMapIntensity = power * 0.6; if (raw) { raw.envMapIntensity = power; raw.emissiveIntensity = heat; } } },
    /** 縁を 1 つ。broken なら、砕けたかけらも持つ。cap は、かけらが上がってよい高さ */
    rim(broken, cap) {
      const group = new THREE.Group();
      const closed = new THREE.Mesh(whole ??= live.keep(sweep(path, section, { closed: true })), coats[0]);
      group.add(closed);
      if (!broken) return { group, set() {} };
      const fly = { since: { value: -1 }, drift: { value: 0 } };
      coats.push([...surfaces(fly), finish({ color: 0xaab4c4, roughness: 0.42, metalness: 1, side: THREE.DoubleSide, emissive: 0xff3a10 }, '', fly)]);
      const bits = new THREE.Mesh(shatter(cap), coats.at(-1));
      bits.frustumCulled = false; // 飛んだ先まで含めた範囲は、形からは分からない
      group.add(bits);
      return { group, set(since, t) { fly.since.value = since; fly.drift.value = t; closed.visible = since <= 0; bits.visible = since > 0; } };
    },
  };
}

/**
 * 区画の中身: 厚いガラスの箱。手前の面 1 枚の上で、画素ごとに視線を屈折させて箱の中を進め、当たった所（奥の市松の板・横の壁）の色を出す。
 * three.js の透過の材質（写した絵を貼る）を使わないので、密度のとおりに細かく描け、傾けると奥の板がずれて見える。
 * on: 点いている割合・glow: 光の強さ・heat: 朱に変わる割合・fog: 曇り（まだ判定できない）・ember: ひびの奥の熱
 */
export function createCore(live, { high, deep, slope, grain, room }) {
  const shapes = new Map();
  const shape = (w, h, edges, z) => {
    const key = `${w}/${h}/${edges}`;
    if (!shapes.has(key)) shapes.set(key, live.keep(new THREE.ShapeGeometry(cellShape(w, h, edges, 0.022), 5).translate(0, 0, z)));
    return shapes.get(key);
  };
  const off = live.tone(0.05).lerp(new THREE.Color(0.05, 0.055, 0.068), 0.5); // 消えた区画の地。タブの色を少しだけ残す
  const back = live.keep(new THREE.MeshBasicMaterial({ color: 0x030407 })); // 区画の間に見える黒い地
  return (w, gap, edges, { fog = false } = {}) => { // edges は、左右の辺の傾き（gauge_break.js の sides）
    const uniforms = { edges: { value: new THREE.Vector2(...edges) }, on: { value: 0 }, glow: { value: 0 }, heat: { value: 0 }, ember: { value: 0 }, time: { value: 0 }, over: { value: 0 }, span: { value: new THREE.Vector2(0, 1) }, base: { value: off }, size: { value: new THREE.Vector2(w / 2, high / 2) }, grain: { value: grain }, room: { value: room }, seed: { value: shapes.size * 0.37 + (shapes.count = (shapes.count ?? 0) + 1) * 0.618 } };
    const m = live.keep(new THREE.ShaderMaterial({ uniforms, defines: { ...(fog ? { FOG: 1 } : {}), ...(room ? { ROOM: 1 } : {}) },
      vertexShader: 'varying vec3 at, ray, eye, face; void main(){ at = position; ray = position - (inverse(modelViewMatrix)*vec4(0., 0., 0., 1.)).xyz; vec4 m = modelViewMatrix*vec4(position, 1.); eye = m.xyz; face = normalMatrix*vec3(0., 0., 1.); gl_Position = projectionMatrix*m; }',
      fragmentShader: `varying vec3 at, ray, eye, face; uniform float on, glow, heat, ember, time, seed, over; uniform vec3 base; uniform vec2 size, span, edges; uniform sampler2D grain, room; // size は区画の幅と高さの半分。span は、ゲージ全体の中の場所（区画の真ん中・区画の幅の半分。0〜1）
        float slit(float v, float a, float b){ return smoothstep(a - .9, a + .9, v)*(1. - smoothstep(b - .9, b + .9, v)); }
        // 表のガラスに映る物: その部屋の絵と、画面の外の窓（斜めの細い帯 2 本）。指の跡の所は、ぼけて少し明るい
        vec3 surface(vec2 p){
          vec3 e = normalize(eye), n = normalize(face), d = reflect(e, n); float smudge = texture2D(grain, p*.33).a;
          float az = atan(d.x, d.z)*57.2958, el = asin(clamp(d.y, -1., 1.))*57.2958, lean = az + el*.55;
          vec3 c = vec3(1., .97, .93)*(slit(lean, 76., 82.) + slit(lean, 84., 86.)*.7)*smoothstep(-34., -6., el)*(1. - smoothstep(12., 34., el))*.9;
          #ifdef ROOM
          c += texture2D(room, vec2(.5 + atan(d.x, -d.z)/6.28319, .5 + el/180.), 1.5 + smudge*2.5).rgb*1.6;
          #endif
          return (c*(1. - smudge*.35) + smudge*.05)*(.05 + .95*pow(1. - abs(dot(e, n)), 5.)); }
        vec2 fold(vec2 p){ return abs(mod(p - size, size*4.) - size*2.) - size; } // 横の壁は光を全部はね返すので、はみ出した位置を折り返す
        // 光の筋: 2 枚の集光模様が、逆向きにゆっくり流れて重なる。bias は、奥の層をぼかす量
        float flow(vec2 p, float n, float bias){
          vec2 u = p*vec2(.95, .72) + vec2(n*.37 + seed, n*.61), drift = vec2(time*.016, time*.024)*(1. + n*.4);
          return sqrt(texture2D(grain, u + drift, bias).r*texture2D(grain, u*1.31 - drift*1.2 + .43, bias).g); }
        const float S = ${slope.toFixed(5)}, DEEP = ${(deep * 0.62).toFixed(4)};
        float line(float x, float w){ float f = fwidth(x)*.75; return 1. - smoothstep(w - f, w + f, x); } // 太さ w の筋。画素の大きさに合わせてなめらかにする
        vec2 walls(vec2 p){ return vec2(size.x + p.x - edges.x*p.y, size.x - p.x + edges.y*p.y); } // 左と右の壁までの、横の長さ
        vec2 inner(vec2 w, float y){ return vec2((w.x/(w.x + w.y) - .5)*2.*size.x, y); } // 辺を傾ける前の、まっすぐな区画の中の座標
        void main(){
          float y = clamp(at.y, -size.y + 1e-4, size.y - 1e-4); // 面の端の画素では、補間した位置が外へはみ出す（そのままだと計算が壊れて、白くにじむ）
          vec2 w = max(walls(vec2(at.x, y)), 1e-4), q = inner(w, y);
          float edge = min(min(w.x, w.y), size.y - abs(y)), up = y/size.y*.5 + .5;
          vec3 v = normalize(ray), r = refract(v, vec3(0., 0., 1.), 1./1.46);
          #ifdef FOG
          // 曇り: 中が見えない。すりガラスの細かい粒と、上からの淡い光だけ
          float grit = fract(sin(dot(floor(q*170.), vec2(12.9898, 78.233)))*43758.5453);
          vec3 c = vec3(.15, .175, .222)*(.50 + .72*up*up + .22*exp(-edge/.05))*(.95 + .10*grit)*(.35 + .65*glow);
          #else
          vec2 go = vec2(r.x - edges.x*r.y, edges.y*r.y - r.x); // 1 進むごとに、左と右の壁までの長さが増える量
          float tz = DEEP/-r.z, tx = min(go.x < 0. ? -w.x/go.x : 1e3, go.y < 0. ? -w.y/go.y : 1e3), ty = ((r.y > 0. ? size.y : -size.y) - y)/r.y;
          float t = min(tz, min(tx, ty)), wall = step(t + 1e-4, tz);
          vec3 hit = vec3(at.x, y, 0.) + r*t;
          vec2 d = vec2(hit.x - hit.y*S + hit.y, hit.x - hit.y*S - hit.y)*8.2; // ななめの市松（原作のゲージの地）。奥の板に描く。端の区画でも、模様は隣から同じ傾きで続く
          hit.xy = inner(max(walls(hit.xy), 1e-5), hit.y);
          float far = clamp(-hit.z/DEEP, 0., 1.), high = clamp(hit.y/size.y*.5 + .5, 0., 1.); // far: 0 が手前・1 が奥
          float s = sin(d.x*3.14159)*sin(d.y*3.14159), f = clamp(max(fwidth(d.x), fwidth(d.y))*3.6, .02, 1.);
          float check = mix(smoothstep(-f, f, s), .5, smoothstep(.45, 1., f));
          float near = exp(-min(size.x - abs(hit.x), size.y - abs(hit.y))/.07); // 奥の板の、壁の際
          float floorward = wall*step(ty, tx)*step(r.y, 0.); // 下の壁
          vec3 cold = base*mix((.20 + .55*high*high)*(.86 + .28*check)*(1. - .45*near), .30 + .75*(1. - far) + .5*floorward, wall);
          // 点いた区画: 奥の光源（上寄りの明るい帯）と、手前・中ほど・奥の 3 層を流れる光の筋。どれも視線の先の位置で読むので、傾けると層ごとにずれる
          float span1 = w.x + w.y;
          vec2 step1 = vec2(2.*size.x*(go.x*span1 - w.x*(go.x + go.y))/(span1*span1), r.y)/-r.z*DEEP; // 奥の板まで進む間の、まっすぐな座標での動き
          vec2 a = fold(q + step1*.12), b = fold(q + step1*.52), e = fold(q + step1*.95);
          float bar = exp(-pow((e.y/size.y - .30)/.62, 2.)), side = exp(-(size.x - abs(e.x))/.055);
          float near1 = flow(a*.72, 0., 0.), near2 = flow(b*.40, 1., 2.2), near3 = flow(e*.27, 2., 3.2); // 手前は細い筋、奥ほど大きくうねる光の塊
          float cloud = smoothstep(.10, .62, near2*.62 + near3*.62);
          float body = (.05 + .60*bar + .26*side)*(.55 + .9*cloud), veins = near1*near1*1.05 + cloud*cloud*.62;
          float etch = (check - .5)*(.07 + .20*near3); // 奥の板の市松は、光の筋の当たる所でだけ見える
          vec3 lit = vec3(.002, .034, .36)*(.40 + body) + vec3(.010, .25, .98)*(body*.55 + veins*.9 + etch) + vec3(.34, .84, 1.2)*(pow(near1, 3.6)*1.3 + cloud*cloud*cloud*bar*.42);
          lit = mix(lit, lit*1.15 + vec3(.03, .20, .46)*(1. - far), wall*.7);
          // あふれる: 全部の区画が白く詰まり（右の端ほど強い）、光の波が線の側から右へ押し寄せる
          float gx = span.x + e.x/size.x*span.y, wave = exp(-pow((fract(gx*.8 - time*.42 + near3*.10) - .5)/.13, 2.)), press = over*(.46 + .54*gx*gx);
          lit += press*(vec3(.03, .34, .80)*(.45 + body*.8) + vec3(.35, .80, 1.05)*(near1*near1*.8 + cloud*.12 + pow(gx, 9.)*.55)) + over*wave*vec3(.06, .30, .55)*(.3 + cloud*.5);
          vec3 hot = vec3(.50, .016, .003)*(.45 + body) + vec3(1.25, .17, .035)*(body*.5 + veins + etch) + vec3(1.9, 1., .5)*pow(near1, 3.6)*1.3;
          hot = mix(hot, hot*1.15 + vec3(.6, .13, .03)*(1. - far), wall*.7);
          vec3 c = mix(cold, mix(lit, hot, heat)*1.1, on*glow);
          c += vec3(.62, .055, .012)*ember*exp(-dot(hit.xy*vec2(1.3, 1.15), hit.xy*vec2(1.3, 1.15))*3.2)*(.7 + .4*check);
          #endif
          // 手前の角: 光を集める細い線。上の辺がいちばん明るい
          vec3 rimlight = mix(vec3(.10, .115, .14), mix(vec3(.55, .95, 1.35), vec3(1.9, .95, .6), heat), on*glow);
          c += rimlight*line(edge, .007)*(.45 + .75*up*up)*(.3 + .7*glow);
          c += surface(at.xy + seed*.13)*(.12 + .88*glow);
          gl_FragColor = vec4(c, 1.); }` }));
    const mesh = new THREE.Mesh(shape(w, high, edges, deep / 2 - 0.012), m);
    mesh.add(new THREE.Mesh(shape(w + gap + 0.012, high + 0.04, edges, deep / 2 - 0.03), back));
    return { mesh, set(values) { for (const [k, v] of Object.entries(values)) uniforms[k].value = v; } };
  };
}

/** 表のガラスの面: ゲージ全体を斜めに横切る窓のような映り込み（傾けると動く）と、区画の間の白い破線（原作のゲージの区切り）。step は区画の間隔 */
export function createSheen(live, { long, high, deep, slope }) {
  const g = live.keep(new THREE.ShapeGeometry(cellShape(long, high, [0, 0], 0.03), 4));
  g.translate(0, 0, deep / 2 + 0.006);
  return (step) => {
    const uniforms = { power: { value: 0 }, step1: { value: step } };
    const m = live.keep(new THREE.ShaderMaterial({ transparent: true, depthWrite: false, blending: THREE.AdditiveBlending, uniforms,
      vertexShader: 'varying vec2 at; varying float side; void main(){ at = position.xy; vec4 m = modelViewMatrix*vec4(position, 1.); vec3 n = normalize(normalMatrix*vec3(0., 0., 1.)); vec3 r = reflect(normalize(m.xyz), n); side = r.x*1.7 + r.y*.6; gl_Position = projectionMatrix*m; }',
      fragmentShader: `varying vec2 at; varying float side; uniform float power, step1;
        float band(float x, float a, float b, float s){ return smoothstep(a - s, a + s, x)*(1. - smoothstep(b - s, b + s, x)); }
        void main(){ float s = at.x*.62 - at.y*.50 + side*1.35 - .55; // 斜めの帯。見る向きで流れる
          float up = at.y/${(high / 2).toFixed(3)}*.5 + .5;
          float a = band(s, -.62, -.12, .05)*.040 + band(s, -.02, .06, .03)*.030;
          a = a*(.45 + .75*up) + smoothstep(.90, 1., up)*.05;
          float u = at.x - at.y*${slope.toFixed(5)}, x = (u + ${(long / 2).toFixed(4)} + .017)/step1, near = abs(fract(x + .5) - .5)*step1; // いちばん近い区切りまでの長さ
          float thin = fwidth(u)*.75, cut = fwidth(up*3.)*.75;
          float dash = (1. - smoothstep(.0085 - thin, .0085 + thin, near))*step(.5, x)*step(x, ${long.toFixed(4)}/step1 - .4)*(1. - smoothstep(.37 - cut, .37 + cut, abs(fract(up*3.) - .5)));
          a += dash*.95;
          gl_FragColor = vec4(vec3(.86, .93, 1.)*a*power, 1.); }` }));
    const mesh = new THREE.Mesh(g, m);
    mesh.renderOrder = 3;
    return { mesh, set(power) { uniforms.power.value = power; } };
  };
}

/**
 * 大きく伸びて高値を更新したときに、縁の全周から外へあふれる光。光の束と、昇っていく粒。高値の側（右）と上ほど高く、下は低く舐める。
 * amount は粒の量（0〜1。小さく見えるゲージでは減らす）
 */
export function createSpill(live, { long, high, deep, next, grain }) {
  // 炎の根元は縁の輪郭に沿って 1 周し、外へ出てから上へなびく。奥行きの違う面を重ねて、厚みのある光にする（正面からでも斜めからでも、板に見えない）
  const [right, top] = [long / 2 + 0.06, high / 2 + 0.05];
  const path = outline(box(right * 2, top * 2).map((p) => new THREE.Vector2(...p)), 0.2);
  const [ROWS, STEPS] = [10, 170];
  const fire = { position: [], way: [], at: [], force: [] };
  const index = [];
  const roots = Array.from({ length: STEPS + 1 }, (_, i) => stretch(path, (path.total * i) / STEPS, (path.total * i) / STEPS + 1e-3)[0]); // 左の下の角から、反時計回りに 1 周
  [-0.42, 0, 0.42].forEach((f) => {
    const first = fire.at.length / 3;
    roots.forEach(({ p, n }, i) => {
      const [x, up] = [p.x / right / 2 + 0.5, n.y]; // 0 が線の側・1 が高値の側／1 が上の縁・-1 が下の縁
      const [over, end, under] = [0.62 + 0.38 * x, x > 0.5 ? 0.95 : 0.58, 0.22 + 0.16 * x]; // 上の縁・両端・下の縁の強さ。角では、間をつなぐ
      const force = THREE.MathUtils.lerp(end, up > 0 ? over : under, Math.abs(up));
      const way = new THREE.Vector2(n.x, n.y + 0.42 * (1 - Math.abs(up))).normalize(); // 両端の炎は、斜め上へ
      for (let j = 0; j <= ROWS; j++) {
        fire.position.push(p.x, p.y, f * deep);
        fire.way.push(way.x, way.y, 0);
        fire.at.push((path.total * i) / STEPS, j / ROWS, f);
        fire.force.push(force);
        if (i < STEPS && j < ROWS) { const a = first + i * (ROWS + 1) + j; index.push(a, a + ROWS + 1, a + 1, a + 1, a + ROWS + 1, a + ROWS + 2); }
      }
    });
  });
  const jet = live.keep(new THREE.BufferGeometry());
  for (const [name, values] of Object.entries(fire)) jet.setAttribute(name, new THREE.Float32BufferAttribute(values, name === 'force' ? 1 : 3));
  jet.setIndex(index);
  const COUNT = 260;
  const points = live.keep(new THREE.BufferGeometry());
  points.setAttribute('position', new THREE.Float32BufferAttribute(new Float32Array(COUNT * 3), 3));
  points.setAttribute('seed', new THREE.Float32BufferAttribute(Array.from({ length: COUNT * 4 }, () => next()), 4));
  return (amount = 1, rise = 1) => { // rise は上へ伸びる割合（一覧では、上の行の文字に掛からないように、横へ流す）
    const uniforms = { climb: { value: rise }, over: { value: 0 }, flash: { value: 0 }, time: { value: 0 }, grain: { value: grain }, amount: { value: amount }, ratio: live.ratio };
    // 色だけを足し、不透明度は足さない（床の映り込みは不透明度を「物がある割合」として使うので、重ねた光で 1 を超えると床が反転する）
    const add = { transparent: true, depthWrite: false, blending: THREE.CustomBlending, blendSrc: THREE.OneFactor, blendDst: THREE.OneFactor, blendSrcAlpha: THREE.ZeroFactor, blendDstAlpha: THREE.OneFactor, uniforms };
    const beam = new THREE.Mesh(jet, live.keep(new THREE.ShaderMaterial({ ...add, blendDst: THREE.OneMinusSrcAlphaFactor, side: THREE.DoubleSide, // 炎は後ろを少し隠す（紅い場面に光を足すだけだと、白く飛ぶ）
      vertexShader: `attribute vec3 way, at; attribute float force; varying vec3 v; varying float side; uniform float over, flash, time, climb; void main(){ v = at; side = force; float h = at.y, tall = 1.25*(.25 + .75*over + flash*.15)*(.30 + .70*force); // at.x は輪郭に沿った長さ・y は根元から先（0〜1）
        vec3 p = position + way*vec3(1., climb, 1.)*h*tall + vec3(sin(time*2.1 + at.x*2.6 + h*3.)*.05*h, h*h*tall*.45*climb, at.z*h*.5); gl_Position = projectionMatrix*modelViewMatrix*vec4(p, 1.); }`,
      fragmentShader: `varying vec3 v; varying float side; uniform float over, flash, time; uniform sampler2D grain;
        float hash(vec2 p){ p = fract(p*vec2(123.34, 456.21)); p += dot(p, p + 45.32); return fract(p.x*p.y); }
        float noise(vec2 p){ vec2 i = floor(p), f = fract(p); f = f*f*(3. - 2.*f); return mix(mix(hash(i), hash(i + vec2(1., 0.)), f.x), mix(hash(i + vec2(0., 1.)), hash(i + 1.), f.x), f.y); }
        void main(){ float h = v.y;
          vec2 p = vec2(v.x*3.7 + v.z*4.3, h*2.3 - time*1.9 + noise(vec2(v.x*2.9 + v.z*5., time*.25))*2.2); // 根元から先へ流れる。場所ごとに高さをずらす（そろうと、模様の段が横一線に見える）
          p.x += (noise(p*vec2(.45, .8) + 3.) - .5)*1.5*h; // 先ほど左右に揺れる
          float n = noise(p)*.55 + noise(p*vec2(2.1, 1.9) + vec2(5.2, -time*.7))*.30 + noise(p*vec2(4.3, 3.6) + vec2(1.7, -time*1.3))*.15;
          float f = (1.12 - h)*(.30 + .70*side) + (n - .5)*(.55 + 1.5*h) - .30; // 高いほど細り、舌に分かれる
          // 先ほど柔らかく消す（正面からは、はっきりした端が丸い輪郭に見える）
          float tip = smoothstep(0., .16 + .62*h*h, f)*smoothstep(0., .25, side)*(1. - smoothstep(.55, 1., h)), mid = smoothstep(.14, .46, f)*tip, root1 = smoothstep(.46, .92, f + .12*exp(-h*7.))*tip; // 先の青・中ほどの水色・根元の白
          float streak = texture2D(grain, vec2(v.x*.37 + v.z*.2, h*.35 - time*.42)).r;
          vec3 light = vec3(.004, .080, .60)*tip + vec3(.016, .30, .84)*mid*(.45 + streak*.8) + vec3(.22, .42, .46)*root1*(.22 + streak*.9);
          float strong = min(1., over) + max(0., over - 1.)*.3 + flash*.2;
          gl_FragColor = vec4(light*strong, tip*(.30 + .45*mid)*min(1., strong)); }` })));
    const sparks = new THREE.Points(points, live.keep(new THREE.ShaderMaterial({ ...add,
      vertexShader: `attribute vec4 seed; uniform float over, time, ratio, amount, climb; varying float a, h;
        void main(){ float life = fract(time*(.14 + seed.x*.26) + seed.w), rise = life*(.5 + seed.y*1.6)*climb, edge = pow(seed.z, .8); // 高値の側ほど、少し多い
          vec3 p = vec3(mix(${(-right).toFixed(4)}, ${right.toFixed(4)}, edge) + rise*(.12 + .30*edge) + sin(time*(1. + seed.y*2.) + seed.z*20.)*.05, ${top.toFixed(4)} - step(.8, seed.x)*(seed.y*${(high * 0.7).toFixed(4)}) + rise, (fract(seed.z*31.) - .5)*${(deep * 1.4).toFixed(4)}*(1. + life));
          a = smoothstep(0., .06, life)*pow(1. - life, 1.4)*over*step(fract(seed.w*7.), amount); h = 1. - life; vec4 m = modelViewMatrix*vec4(p, 1.); gl_PointSize = ratio*(5. + 11.*seed.y*seed.y*seed.y)/-m.z; gl_Position = projectionMatrix*m; }`,
      fragmentShader: 'varying float a, h; void main(){ float r = length(gl_PointCoord - .5)*2.; if (r > 1.) discard; gl_FragColor = vec4(mix(vec3(.05, .35, 1.3), vec3(1.3, 1.9, 2.2), h*h)*(1. - r*r)*a, 1.); }' })));
    const group = new THREE.Group();
    group.add(beam, sparks);
    for (const o of group.children) { o.frustumCulled = false; o.renderOrder = 2; }
    beam.layers.enable(1); // 床にも映る
    return { group, set(over, time, flash) { uniforms.over.value = over; uniforms.time.value = time; uniforms.flash.value = flash; group.visible = over > 0 || flash > 0; } };
  };
}