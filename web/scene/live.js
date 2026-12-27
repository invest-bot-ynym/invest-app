// 動く場面の土台: 描く準備・指とスクロールへの反応・点く／消える・止める・重いときの手当て・仕上げ（にじみ・奥のぼけ・色の分かれ・粒子の粗さ・周辺の暗がり）。
// 動かすのは画面に見えている間だけ。OS の「視差効果を減らす」が有効なときは、止まった 1 コマにする。
import * as THREE from './vendor/three/three.module.js';

const QUAD = 'varying vec2 vUv; void main(){ vUv = uv; gl_Position = vec4(position.xy, 0., 1.); }';
const DOWN = `varying vec2 vUv; uniform sampler2D map; uniform vec2 px; uniform float cut;
void main(){ vec3 c = vec3(0.);
  for (int x=-1;x<=1;x++) for (int y=-1;y<=1;y++) { float w = (x==0?2.:1.)*(y==0?2.:1.); c += min(texture2D(map, vUv + vec2(float(x),float(y))*px).rgb, vec3(24.))*w; }
  c /= 16.; float l = max(c.r, max(c.g, c.b)); gl_FragColor = vec4(c * smoothstep(cut, cut + .7, l + (cut == 0. ? 1. : 0.)), 1.); }`;
const UP = `varying vec2 vUv; uniform sampler2D map; uniform sampler2D low; uniform vec2 px; uniform float mixLow;
void main(){ vec3 c = vec3(0.);
  for (int x=-1;x<=1;x++) for (int y=-1;y<=1;y++) { float w = (x==0?2.:1.)*(y==0?2.:1.); c += texture2D(low, vUv + vec2(float(x),float(y))*px).rgb*w; }
  gl_FragColor = vec4(texture2D(map, vUv).rgb + c/16.*mixLow, 1.); }`;
// 奥のぼけ: 深さから「どれだけぼかすか」（0〜1）を出す
const COC = `uniform sampler2D depth; uniform vec2 lens; uniform vec2 focus;
float coc(vec2 uv){ float d = texture2D(depth, uv).x; if (d > .99999) return 0.; float z = lens.x*lens.y / (lens.y - d*(lens.y - lens.x)); return clamp((z - focus.x)/focus.y, 0., 1.); }`; // 物の無い所（後ろの場面）は、絵の中でもうぼけている
const SOFT = `varying vec2 vUv; uniform sampler2D map; ${COC}
void main(){ gl_FragColor = vec4(min(texture2D(map, vUv).rgb, vec3(12.)), coc(vUv)); }`;
const GATHER = `varying vec2 vUv; uniform sampler2D map; uniform vec2 px; uniform float radius;
void main(){ vec4 here = texture2D(map, vUv); vec3 sum = here.rgb; float n = 1.;
  for (int i=1;i<=26;i++) { float k = float(i); float r = sqrt(k/26.); float a = k*2.39996; vec2 o = vec2(cos(a), sin(a))*r*radius; vec4 s = texture2D(map, vUv + o*px); float w = smoothstep(r - .14, r + .06, s.a); sum += s.rgb*w; n += w; } // 相手のぼけがここまで届くときだけ混ぜる
  gl_FragColor = vec4(sum/n, here.a); }`;
const FINISH = (dof) => `varying vec2 vUv; uniform sampler2D map; uniform sampler2D glow; uniform float time, power, split, dim, exposure;
uniform vec2 size; uniform vec4 labels[4]; uniform float words;
${dof ? `uniform sampler2D soft; ${COC}` : ''}
float hash(vec2 p){ p = fract(p*vec2(443.897,441.423)); p += dot(p, p.yx+19.19); return fract((p.x+p.y)*p.x); }
vec3 tone(vec3 x){ // 明るい所をなだらかに抑え、色味を残す
  float l = max(x.r, max(x.g, x.b)); float t = l/(1.+l*.72)*1.12; vec3 c = x*(t/max(l,1e-4)); return mix(c, vec3(t), smoothstep(1.2, 5., l)*.75); }
void main(){ vec2 d = vUv-.5; float r = dot(d,d); vec2 s = d*r*split;
  vec3 c = vec3(texture2D(map, vUv-s).r, texture2D(map, vUv).g, texture2D(map, vUv+s).b);
  ${dof ? 'c = mix(c, texture2D(soft, vUv).rgb, smoothstep(.03, .4, coc(vUv)));' : ''}
  c += texture2D(glow, vUv).rgb*power; c = tone(c*exposure*dim); c *= 1.-smoothstep(.12,.85,r)*.55;
  vec2 p = vec2(vUv.x, 1.-vUv.y)*size; float hush = 0.; // 札・見出し・文の下では、明るさに上限を掛ける（破片や火の粉が重なっても、文字が読める）
  for (int i=0;i<4;i++) hush = max(hush, 1.-smoothstep(2., 13., length(max(abs(p-labels[i].xy)-labels[i].zw, 0.))));
  float quiet = words > 9000. ? 0. : max(smoothstep(words-84., words-5., p.y), 1.-smoothstep(38., 104., p.y));
  float most = min(exp2(mix(3., -4.8, quiet)), exp2(mix(3., -2.95, hush))); // 倍々で下げる（同じ幅で下げると、境目が線に見える）
  c *= min(1., most/max(dot(c, vec3(.2126, .7152, .0722)), 1e-4));
  c = mix(c*12.92, 1.055*pow(max(c,vec3(0.)), vec3(1./2.4))-.055, step(.0031308, c));
  gl_FragColor = vec4(c + (hash(vUv*913.+fract(time))-.5)*.028, 1.); }`;

function finisher(renderer, camera, width, height, look, page, labels) {
  const target = (w, h, samples = 0) => new THREE.WebGLRenderTarget(Math.max(1, w | 0), Math.max(1, h | 0), { type: THREE.HalfFloatType, samples, depthBuffer: samples > 0 });
  const main = target(width, height, width * height > 2e6 ? 2 : 4); // 画素が細かいときは、輪郭の重ね描きを減らしてメモリを抑える
  if (look.dof) main.depthTexture = new THREE.DepthTexture(main.width, main.height);
  const sizes = [2, 4, 8, 16, 32].map((n) => [width / n, height / n]);
  const downs = sizes.map(([w, h]) => target(w, h));
  const ups = sizes.slice(0, -1).map(([w, h]) => target(w, h));
  const softs = look.dof ? [0, 1].map(() => target(width / 2, height / 2)) : [];
  const pass = (fragmentShader, uniforms) => new THREE.ShaderMaterial({ vertexShader: QUAD, fragmentShader, uniforms, depthTest: false, depthWrite: false, toneMapped: false });
  const u = (value) => ({ value });
  const lens = look.dof ? { depth: u(main.depthTexture), lens: u(new THREE.Vector2(camera.near, camera.far)), focus: u(new THREE.Vector2(look.dof.from, look.dof.range)) } : {};
  const down = pass(DOWN, { map: u(null), px: u(new THREE.Vector2()), cut: u(0) });
  const up = pass(UP, { map: u(null), low: u(null), px: u(new THREE.Vector2()), mixLow: u(1) });
  const soft = look.dof && pass(SOFT, { map: u(main.texture), ...lens });
  const gather = look.dof && pass(GATHER, { map: u(null), px: u(new THREE.Vector2(2 / width, 2 / height)), radius: u(0) });
  const end = pass(FINISH(!!look.dof), { map: u(main.texture), glow: u(ups[0].texture), time: u(0), power: u(look.bloom), split: u(look.split), dim: u(1), exposure: u(look.exposure), size: u(new THREE.Vector2(...page)), labels: u(labels), words: u(9999), ...(look.dof ? { soft: u(softs[0].texture), ...lens } : {}) });
  const quad = new THREE.Mesh(new THREE.PlaneGeometry(2, 2), down);
  quad.frustumCulled = false;
  const flat = new THREE.Scene();
  flat.add(quad);
  const eye = new THREE.Camera();
  const run = (material, to) => { quad.material = material; renderer.setRenderTarget(to); renderer.render(flat, eye); };
  return {
    /** シェーダーを全部まとめて組み立てて、そろうのを待つ */
    async compile(scene) {
      renderer.setRenderTarget(main); // 描く先の色の扱いで中身が変わるので、本番と同じ先にしてから組み立てる
      const jobs = [renderer.compileAsync(scene, camera)];
      for (const [material, to] of [[down, downs[0]], [up, ups[0]], ...(look.dof ? [[soft, softs[0]], [gather, softs[0]]] : []), [end, null]]) { quad.material = material; renderer.setRenderTarget(to); jobs.push(renderer.compileAsync(flat, eye)); }
      renderer.setRenderTarget(null);
      await Promise.all(jobs);
    },
    /** words は、判定の語が始まる所（画面の px。これより下は文字） */
    render(scene, time, dim, words) {
      end.uniforms.words.value = words;
      renderer.setRenderTarget(main);
      renderer.render(scene, camera);
      let from = main;
      downs.forEach((to, i) => { down.uniforms.map.value = from.texture; down.uniforms.px.value.set(1 / from.width, 1 / from.height); down.uniforms.cut.value = i === 0 ? look.cut : 0; run(down, to); from = to; });
      for (let i = ups.length - 1; i >= 0; i--) { up.uniforms.map.value = downs[i].texture; up.uniforms.low.value = from.texture; up.uniforms.px.value.set(1 / from.width, 1 / from.height); up.uniforms.mixLow.value = 0.95; run(up, ups[i]); from = ups[i]; }
      if (look.dof) { // 大きくぼかした後、小さくもう 1 回ぼかす（1 回だけだと、明るい線が何本もの筋に分かれて見える）
        const wide = (look.dof.blur * width) / 780;
        run(soft, softs[0]);
        for (const [i, r] of [wide, wide * 0.32].entries()) { gather.uniforms.map.value = softs[i].texture; gather.uniforms.radius.value = r; run(gather, softs[1 - i]); }
      }
      end.uniforms.time.value = time;
      end.uniforms.dim.value = dim;
      run(end, null);
    },
    dispose() { main.depthTexture?.dispose(); for (const t of [main, ...downs, ...ups, ...softs]) t.dispose(); for (const m of [down, up, soft, gather, end]) if (m) m.dispose(); quad.geometry.dispose(); },
  };
}

const RATIOS = [3, 2, 1.5, 1.25]; // 描く密度。端末の密度（3 まで）で始め、重いときに順に下げる
const PIXELS = 3.2e6; // 描く画素の総数の上限。390×844 を密度 3 で描く大きさ（行の多い一覧は縦に長く、密度 3 のままだと端末のメモリが足りなくなる）
const SLOW = 24; // 1 コマの間隔（ミリ秒）の中央値がこれを超えたら重い
const SPARE = 15; // 最後の操作からこの秒数で、描くコマを 1 秒に 30 へ減らす（ゆっくりした動きなので見た目は変わらず、電池の減りが半分になる）
const REST = 180; // 最後の操作からこの秒数で、動きを止める（見ていないまま開きっぱなしの画面で、電池を使い続けない）
const EASE_OUT = 1.5; // 止まるまでの秒数
const RISE = 0.4; // 点く秒数
const FALL = 0.12; // 消える秒数
const EDGE = 0.3; // 縁が見えてくる秒数

/**
 * 動く場面を開く。hue はタブの場面の光の色（#RRGGBB）。look は { fov, exposure, bloom, cut, split, dim, dof? }。
 *   dim: スクロールしたときに暗くする割合。dof: { from（ここより奥をぼかす）, range（この奥行きで最大）, blur（最大のぼけ。幅 780 での px） }
 * follow: 場面を文字と同じ速さで上へ送る（画面に固定した canvas）。false は、canvas が頁と一緒に流れる場面。
 * update(time, input, dt) を毎コマ呼ぶ。input は { x, y（-1〜1。指か傾き）, scroll（0〜1。最初の画面を過ぎた割合）, lamp（0〜1。点灯の進み）, edge（0〜1。縁が見えてくる進み） }。
 */
export function openLive(canvas, { width, height, pixelRatio, hue, look: given, follow = true }) {
  const look = { cut: 1.3, ...given }; // にじみが始まる明るさ。白い縁（1.2 前後）はにじませず、光る物だけをにじませる
  const renderer = new THREE.WebGLRenderer({ canvas, antialias: false, powerPreference: 'high-performance' });
  renderer.transmissionResolutionScale = 1; // 透けるのは、ひびの面と破片だけ
  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(look.fov, width / height, 0.1, 60);
  const ratios = [Math.min(pixelRatio, RATIOS[0], Math.sqrt(PIXELS / (width * height))), ...RATIOS.slice(1)].filter((r, i, all) => i === 0 || r < all[0]);
  const ratio = { value: 0 }; // 点の大きさを密度に合わせる uniform としても使う
  const labels = Array.from({ length: 4 }, () => new THREE.Vector4(0, 0, -999, -999)); // 札の場所（画面の px。中心の x と y・幅と高さの半分）。札の下の明るい所を抑えるのに使う
  let finish = null;
  const setRatio = (value) => {
    if (ratio.value === value) return;
    ratio.value = value;
    renderer.setPixelRatio(value);
    renderer.setSize(width, height, false);
    finish?.dispose();
    finish = finisher(renderer, camera, width * value, height * value, look, [width, height], labels);
  };
  setRatio(ratios[0]);
  const garbage = [];
  const keep = (x) => { garbage.push(x); return x; };
  // タブの色。明るさをそろえて返す（黄や金は、同じ強さの青や紫よりずっと明るく見えるため）
  const tone = (luminance) => {
    const c = new THREE.Color(hue);
    return c.multiplyScalar(luminance / Math.max(0.01, 0.2126 * c.r + 0.7152 * c.g + 0.0722 * c.b));
  };
  const input = { x: 0, y: 0, scroll: 0, lamp: 0, edge: 0 };
  const goal = { x: 0, y: 0, scroll: 0 };
  let update = () => {};
  let busy = () => false; // 演出の途中か（途中では止めない）
  let time = 0;
  let speed = 1; // 漂う動きの速さ。0 で止まる
  let raf = 0;
  let gone = false; // 捨てたか
  let on = false;
  let last = 0;
  let touched = 0; // 最後の操作の時刻
  let level = 0; // ratios の何番目か
  let gaps = []; // コマの間隔
  let skip = 6; // 測り始める前に捨てるコマ（最初の描画の準備が混ざるため）
  let shift = 0; // 場面を文字と同じ速さで上へ送る量（px）。固定したままだと、流れる文字が主役に重なって読めない
  const still = matchMedia('(prefers-reduced-motion: reduce)').matches;
  let calm = still; // 漂わせず、要るときだけ 1 コマ描く
  const pins = []; // [DOM の要素, 物, 物の中の位置, 置き方]
  const spot = new THREE.Vector3();
  const place = (object, at) => { // 物の中の点が、頁のどこに見えるか（px。頁は文字と一緒に流れる側なので、送った分を足し戻す）
    object.updateWorldMatrix(true, false);
    spot.copy(at).applyMatrix4(object.matrixWorld).project(camera);
    return [((spot.x + 1) / 2) * width, ((1 - spot.y) / 2) * height + shift];
  };
  let words = null; // 判定の語が始まる所（頁の上からの px）
  const placePins = () => {
    pins.forEach(([el, object, at, { limit, align, side, reach }], i) => {
      const [px, py] = place(object, at);
      const [w, h] = [el.offsetWidth, el.offsetHeight];
      const left = Math.max(8, Math.min(px - w * align, (limit?.() ?? width - 8) - w));
      const top = py + side * reach + ((side - 1) / 2) * h;
      labels[i]?.set(left + w / 2, top + h / 2 - shift, w / 2, h / 2);
      el.style.transform = `translate(${left.toFixed(1)}px, ${top.toFixed(1)}px)`;
      el.style.setProperty('--tick', `${Math.max(0, Math.min(w - 1, px - left)).toFixed(1)}px`); // 札が画面の端で止まっても、目盛りは指す所に残す
      el.style.opacity = String(Math.max(0, Math.min(1, input.edge * 3 - 2) * (1 - input.scroll * 2)));
    });
  };
  let lift = 0; // 場面の中心を、文字の上に空いている範囲の中心へ合わせる量（px）
  let slide = 0; // 同じく横
  let drawn = 0; // 描いたコマの数（確かめ用）
  const draw = (dt = 0) => {
    drawn++;
    shift = follow ? Math.max(0, scrollY) : 0;
    camera.setViewOffset(width, height, slide, shift + lift, width, height);
    update(time, input, dt);
    camera.updateMatrixWorld();
    placePins();
    finish.render(scene, time, 1 - input.scroll * look.dim, words === null ? 9999 : words - shift);
  };
  // 重いかを見る。点いた後の 30 コマの中央値で決め、密度を下げる。最後まで下げても重ければ、漂わせるのをやめて元の密度の 1 コマにする
  const weigh = (gap) => {
    if (skip > 0) { skip--; return; }
    gaps.push(gap);
    if (gaps.length < 30) return;
    const middle = gaps.sort((a, b) => a - b)[15];
    gaps = [];
    if (middle <= SLOW) { skip = 90; return; } // 途中から重くなることがあるので、間をあけて見続ける
    level++;
    skip = 6;
    if (level < ratios.length) setRatio(ratios[level]);
    else { calm = true; level = ratios.length - 1; }
  };
  const stop = () => { cancelAnimationFrame(raf); raf = 0; };
  const loop = (now) => {
    raf = requestAnimationFrame(loop);
    if (document.hidden) { last = now; return; }
    const gap = now - last;
    const idle = on && !busy() ? (now - touched) / 1000 : 0;
    if (idle > SPARE && gap < 26) return;
    const dt = Math.min(gap / 1000, 0.05);
    last = now;
    const resting = idle > REST;
    speed = Math.max(0, Math.min(1, speed + (resting ? -dt / EASE_OUT : dt / 0.4)));
    time += dt * speed;
    const k = 1 - Math.exp(-dt * 6);
    input.x += (goal.x - input.x) * k;
    input.y += (goal.y - input.y) * k;
    input.scroll += (goal.scroll - input.scroll) * (1 - Math.exp(-dt * 12));
    input.lamp = Math.max(0, Math.min(1, input.lamp + (on ? dt / RISE : -dt / FALL)));
    input.edge = Math.min(1, input.edge + dt / EDGE);
    if (on && input.lamp === 1 && !busy() && idle <= SPARE) weigh(gap);
    if (calm && !busy() && input.lamp === (on ? 1 : 0)) { stop(); setRatio(ratios[0]); Object.assign(input, { x: 0, y: 0, scroll: goal.scroll }); draw(); return; }
    draw(dt);
    if ((speed === 0 && Math.abs(goal.scroll - input.scroll) < 0.002) || (!on && input.lamp === 0)) stop();
  };
  const start = () => { if (!raf) { last = performance.now(); raf = requestAnimationFrame(loop); } };
  const wake = () => { touched = performance.now(); if (on && !calm) start(); };
  const move = (e) => { goal.x = (e.clientX / innerWidth) * 2 - 1; goal.y = (e.clientY / innerHeight) * 2 - 1; wake(); };
  let held = null; // 傾きの最後の値。机に置いた端末の細かい揺れでは起こさない
  const tilt = (e) => {
    if (e.gamma === null) return;
    goal.x = Math.max(-1, Math.min(1, e.gamma / 28));
    goal.y = Math.max(-1, Math.min(1, (e.beta - 45) / 28));
    if (!held || Math.hypot(e.gamma - held[0], e.beta - held[1]) > 2.5) { held = [e.gamma, e.beta]; wake(); }
  };
  const far = () => Math.min(1, Math.max(0, scrollY) / (innerHeight * 0.6)); // 最初の画面を過ぎた割合
  const scrolled = () => {
    goal.scroll = far();
    if (calm && !raf && on) { input.scroll = goal.scroll; draw(); } else wake();
  };
  if (!still) { addEventListener('pointermove', move, { passive: true }); addEventListener('pointerdown', wake, { passive: true }); addEventListener('deviceorientation', tilt); }
  addEventListener('scroll', scrolled, { passive: true });
  return {
    THREE, renderer, scene, camera, keep, input, still, place, labels, tone, ratio, width, height,
    /** 頁の上からの px を、canvas の上からの px に直す量（場面を文字と一緒に送った分） */
    shift: () => shift,
    /** もう捨てたか。待つ処理が、待った後に見る */
    gone: () => gone,
    /** いまの様子（確かめ用） */
    status: () => ({ running: raf !== 0, speed, time, ratio: ratio.value, calm, on, drawn }),
    mesh(geometry, material, parent = scene) { const m = new THREE.Mesh(keep(geometry), keep(material)); parent.add(m); return m; },
    environment(room, blur = 0.03) {
      const pmrem = new THREE.PMREMGenerator(renderer);
      scene.environment = keep(pmrem.fromScene(room, blur)).texture;
      pmrem.dispose();
      room.traverse((o) => { o.geometry?.dispose(); o.material?.dispose(); });
    },
    onUpdate(f, isBusy = () => false) { update = f; busy = isBusy; },
    /** 場面を組み終えたら、描く前に 1 回待つ。待たずに描くと、1 コマ目でシェーダーを 1 つずつ組み立てて、その間ずっと画面が固まる */
    prepare: () => finish.compile(scene),
    /**
     * 物の範囲を実際に測って、頁の中の area（px の { left, right, top, bottom }）に収める。画面の大きさと文字の量が変わっても重ならない。
     * boxes(x) は、傾き x のときの範囲を返す（傾けた両端でも収まるように、3 つの傾きで測る）。bias は高さが余ったときの置き場所（0 が上、1 が下）。
     * カメラを動かさずに画角だけを変えると、画面の中の位置は中心からの距離が比例して変わるだけなので、1 回で決まる。
     */
    fit(boxes, area, bias = 0.5) {
      camera.clearViewOffset();
      const all = [-1, 0, 1].flatMap(boxes);
      const [left, top] = ['left', 'top'].map((k) => Math.min(...all.map((b) => b[k])));
      const [right, bottom] = ['right', 'bottom'].map((k) => Math.max(...all.map((b) => b[k])));
      const s = Math.min((area.bottom - area.top) / (bottom - top), (area.right - area.left) / (right - left));
      camera.fov = 2 * THREE.MathUtils.radToDeg(Math.atan(Math.tan(THREE.MathUtils.degToRad(camera.fov / 2)) / s));
      slide = width / 2 + ((left + right) / 2 - width / 2) * s - (area.left + area.right) / 2;
      const spare = area.bottom - area.top - (bottom - top) * s;
      lift = height / 2 + ((top + bottom) / 2 - height / 2) * s - (area.top + spare * bias + ((bottom - top) * s) / 2);
      return slide; // 描くまでは place に入らない、横へずらす量
    },
    /**
     * 物の中の点に、頁の文字を付ける。
     *   align: 文字のどこを点に合わせるか（0 左の端・0.5 真ん中・1 右の端）・side: 点の上（-1）・横（0）・下（1）
     *   reach: 点から文字までの目盛りの長さ（px）・limit: 文字の右端を止める位置（px）を返す
     */
    pin(el, object, at, { limit = null, align = 0, side = 0, reach = 0 } = {}) {
      if (!el) return;
      el.style.setProperty('--reach', `${reach}px`);
      pins.push([el, object, at, { limit, align, side, reach }]);
    },
    /** 文字が始まる所（頁の上からの px）を伝える。それより下と見出しの行では、描いた物の明るさを抑える */
    quiet(y) { words = y; },
    /** 点ける・消す。最初の setLamp(false) は、縁も見えない暗がりの 1 コマを描くだけ */
    setLamp(value) {
      on = value;
      goal.scroll = far(); // 送った位置のまま開く（「戻る」など）と、送った知らせが来ない。見て合わせないと、文字の下で場面が明るいままになる
      if (input.edge === 0) input.scroll = goal.scroll;
      if (still) { Object.assign(input, { lamp: value ? 1 : 0, edge: value ? 1 : input.edge }); time = 6; draw(); return; }
      touched = performance.now();
      if (value) speed = 1;
      if (!value && input.edge === 0) draw(); else start();
    },
    /** 決まった時刻の 1 コマを描いて止める（撮影と計測） */
    freeze(at, lamp = 1, values = {}) { stop(); time = at; Object.assign(input, { x: 0, y: 0, lamp, edge: 1 }, values); draw(); },
    dispose() {
      if (gone) return;
      gone = true;
      stop();
      removeEventListener('pointermove', move);
      removeEventListener('pointerdown', wake);
      removeEventListener('deviceorientation', tilt);
      removeEventListener('scroll', scrolled);
      for (const x of garbage) x.dispose();
      finish.dispose();
      renderer.dispose();
      renderer.forceContextLoss();
    },
  };
}

export const ease = (x) => 1 - (1 - Math.min(1, Math.max(0, x))) ** 3;
export const random = (seed) => () => { seed = (seed * 16807) % 2147483647; return seed / 2147483647; };
export { THREE };
