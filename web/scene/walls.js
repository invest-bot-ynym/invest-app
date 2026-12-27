// ゲージの後ろの場面。画面いっぱいの 1 枚で、どこまで送っても続く。タブごとに、その色の人物の場面を敷く（顔・ロゴ・紋章は描かない）。
// 場面は光線追跡で描いた絵（blender/plates.py が書き出す tex/plates/）で、ここでは、いまのゲージの光を足し、床に映り込みを描き、中の物を動かす。
import { THREE } from './live.js';

const HASH = 'float hash(vec2 p){ p = fract(p*vec2(123.34, 456.21)); p += dot(p, p + 45.32); return fract(p.x*p.y); }';
const NOISE = `${HASH}
      float noise(vec2 p){ vec2 i = floor(p), f = fract(p); f = f*f*(3. - 2.*f); return mix(mix(hash(i), hash(i + vec2(1.,0.)), f.x), mix(hash(i + vec2(0.,1.)), hash(i + 1.), f.x), f.y); }`;

/**
 * 部屋の光・ゲージの青い光・砕けた朱の光の 3 枚を、いまの状態の強さで足し合わせる（光は足し算が成り立つ）。
 * floor は、床に映り込みを描く場面だけが持つ（plates.py が VALUES と出す値）: ground は絵の px から床の上の位置（ます目の単位）へ移す 3×3、up と height はカメラから見た床の面、
 * tile はます目の大きさ、rows は床が板の並び（目地が横だけ）か
 */
const FRAME = [480, 1060]; // 絵の大きさ（頁の px）。plates.py と同じ
const [FOCAL, CENTER, MIDDLE] = [888.3, [204, 560], [239.5, 450.2]]; // 絵を描いたカメラの焦点距離・光軸の所・ゲージの中心（絵の px）
const PLATES = {
  naruhodo: {}, // 床の無い場面
  mitsurugi: { floor: { ground: [-0.0024502, 0, 0.4998311, 0, 0.0051576, -3.7258735, 0, -0.0010736, 0.300548], up: [0, 0.95372, 0.30069], height: 1.64444, tile: 1.7 } },
  chihiro: { floor: { ground: [-0.0012251, 0, 0.2499156, 0, 0.0025788, -1.8629367, 0, -0.0010736, 0.300548], up: [0, 0.95372, 0.30069], height: 1.64444, tile: 3.4, rows: true } },
  mayoi: { floor: { ground: [-0.0027768, 0, 0.5664753, 0, 0.0058453, -4.2226572, 0, -0.0010736, 0.300548], up: [0, 0.95372, 0.30069], height: 1.64444, tile: 1.5, rows: true } },
  odoroki: { floor: { ground: [-0.0017355, 0, 0.3540471, 0, 0.0036533, -2.6391604, 0, -0.0010736, 0.300548], up: [0, 0.95372, 0.30069], height: 1.64444, tile: 2.4 } },
  kokone: { floor: { ground: [-0.0013884, 0, 0.2832377, 0, 0.0029227, -2.1113286, 0, -0.0010736, 0.300548], up: [0, 0.95372, 0.30069], height: 1.64444, tile: 3 } },
};

/**
 * 場面の中の小さな動き。絵は 1 枚のまま、所ごとに明るさを変え、湯気や霊気は上から光として描き足す（light）。
 * 絵を読む所はゆらさない（近くの桟・石・金属の形が歪む）
 * 使えるもの: q（絵の px。480×1060）・time・lean（傾き。-1〜1）・c（いまの色）。決めるもの: c
 */
const LIFE = {
  // 鎖と錠: 磨かれた鎖の上を、ときどき光が走る
  naruhodo: { light: 'c += c*gleam(q, vec2(.86, .5), 900., 70., 34.)*1.5;' },
  // ロジックチェス: 光が、ます目を手前から奥へ走っていく。駒のガラスの縁を、ときどき照りが横切る
  mitsurugi: { light: `float board = smoothstep(352., 372., q.y), deep = 900./max(20., q.y - 292.);
    c += c*board*pow(.5 + .5*cos(deep*1.15 - time*1.5), 14.)*1.1;
    c += c*(1. - board)*gleam(q, vec2(.9, .42), 1100., 90., 40.)*1.1;` },
  // 事務所: コーヒーの湯気がほどけ、窓の外の街の灯がまたたき、机上灯がわずかに息をする
  chihiro: { light: `float up = (404. - q.y)/150., mid = 271. + (noise(vec2(q.y*.021 + time*.42, 3.)) - .5)*46.*clamp(up, 0., 1.); // 湯気
    c += vec3(.36, .28, .20)*wisp(vec2((q.x - mid)*.05, q.y*.021 + time*.42))*exp(-pow((q.x - mid)/(5. + 22.*max(up, 0.)), 2.))*smoothstep(0., .10, up)*(1. - smoothstep(.35, 1., up));
    float pane = smoothstep(330., 338., q.x)*(1. - smoothstep(330., 342., q.y))*smoothstep(110., 122., q.y);
    c *= 1. + pane*smoothstep(.16, .5, dot(c, LUMA))*(noise(q*.085 + vec2(time*.45, -time*.3)) - .55)*1.3;
    c *= 1. + .10*(noise(vec2(time*1.6, 9.)) - .5)*exp(-dot(q - vec2(330., 400.), q - vec2(330., 400.))/16000.);` },
  // 首飾りと霊気: 霊気が下から上へ流れ、石のまわりを巡り、石は内から明るんでは沈む
  mayoi: { light: `vec2 g = q - vec2(186., 332.); float d = length(g*vec2(1., .76)), turn = atan(g.y, g.x), beat = .5 + .5*sin(time*.9), out1 = smoothstep(30., 46., d);
    float rise = noise(vec2(q.x*.020 + q.y*.007, q.y*.0085 + time*.34))*.65 + noise(vec2(q.x*.052 + q.y*.016 + 7., q.y*.019 + time*.62))*.35;
    c *= 1. + out1*smoothstep(.02, .10, c.b - c.g)*(rise - .5)*(q.y < 432. ? 2.3 : 1.3); // 紫の所だけを、明るい波が昇る
    float veil = wisp(vec2(turn*1.4 + d*.030 - time*.20, d*.045 - time*.34))*smoothstep(44., 62., d)*(1. - smoothstep(72., 135., d)); // 石の外側だけを巡る
    c += mix(vec3(.62, .30, 1.05), vec3(.22, .95, .50), smoothstep(.55, .75, noise(vec2(turn*1.2 - time*.15, 4.))))*veil*.40;
    c += c*vec3(-.1, .55, .1)*(1. - out1)*beat*.8 + vec3(.05, .46, .15)*out1*exp(-pow(max(0., d - 37.)/22., 2.))*(.30 + .30*beat); // 石は内から明るみ、まわりへ緑の光がにじむ` },
  // 見抜く目: 光の輪が、腕輪から奥の 1 点へ絞られていく。金の面の照りは、傾きで回る
  odoroki: { light: `float t = fract(time*.2), far = 1. - t; vec2 eye = mix(vec2(131., 276.), vec2(165., 251.), far); float d = length(q - eye);
    c += (c*2.2 + vec3(.20, .022, .006))*exp(-pow((d - 132.*far*far - 6.)/(3. + 9.*far), 2.))*smoothstep(0., .12, t)*(1. - smoothstep(.8, 1., t));
    vec2 r = q - vec2(166., 251.); float a = atan(r.y, r.x), band = smoothstep(150., 158., length(r))*(1. - smoothstep(214., 222., length(r)));
    c += c*band*(pow(max(0., cos(a - time*.22 - lean*1.4)), 40.) + pow(max(0., cos(a - time*.22 - lean*1.4 + 2.7)), 70.)*.6)*1.5;` },
  // ココロスコープ: 声の棒が跳ね、輪の中を声の波が流れ、光の帯が巡り、4 つの玉が順に息をする
  kokone: { light: `vec2 r = q - vec2(256., 234.); float d = length(r), a = atan(r.y, r.x)/6.2832;
    float jump = noise(vec2(cos(a*6.2832), sin(a*6.2832))*5. + vec2(time*1.1, -time*.8)); c *= mix(1., .45 + 1.35*jump, smoothstep(70., 84., d)*(1. - smoothstep(128., 134., d))*smoothstep(.10, .35, dot(c, LUMA)));
    float y = q.y - 236. - (sin(q.x*.050 - time*1.6)*.7 + sin(q.x*.023 + time*.8)*.5)*30.*(1. - smoothstep(60., 92., d));
    c += vec3(1., .80, .34)*(exp(-y*y/2.2)*.75 + exp(-y*y/70.)*.16)*(1. - smoothstep(76., 90., d));
    c += c*smoothstep(138., 144., d)*(1. - smoothstep(168., 174., d))*pow(.5 + .5*cos((a - time*.09)*6.2832), 10.)*.8;
    for (int i = 0; i < 4; i++) { vec2 o = q - ORBS[i]; c += c*exp(-dot(o, o)/900.)*(.5 + .5*sin(time*1.3 + float(i)*1.57))*.9; }
    c *= 1. + .5*(noise(vec2(floor(q.x/11.), time*1.8)) - .5)*smoothstep(330., 345., q.y)*(1. - smoothstep(430., 445., q.y));` },
};
const LIFE_TOOLS = `
      const vec3 LUMA = vec3(.2126, .7152, .0722);
      const vec2 ORBS[4] = vec2[4](vec2(433., 110.), vec2(30., 165.), vec2(73., 325.), vec2(415., 337.));
      float wisp(vec2 p){ float a = noise(p + (noise(p*1.7) - .5)*1.6), b = noise(p*2.3 + a*1.8 + 9.); return pow(1. - abs(a*2. - 1.), 4.)*.7 + pow(1. - abs(b*2. - 1.), 7.)*.6*a; } // 煙の筋
      // 画面を横切る光の帯。way: 進む向き・every: 次の帯までの長さ・speed: 1 秒に進む長さ・wide: 帯の幅
      float gleam(vec2 q, vec2 way, float every, float speed, float wide){ float s = dot(q, normalize(way)); return exp(-pow((mod(time*speed - s + 200., every) - 200.)/wide, 2.)); }`;

/** タブ（tone）の場面の絵を読む。locked は解錠の画面で、錠が真ん中に下りた絵と、解けた後の絵を使う */
export async function loadPlate(live, tone, { locked = false } = {}) {
  const name = locked ? `${tone}-lock` : tone;
  const loader = new THREE.TextureLoader();
  const load = async (file) => { const map = await loader.loadAsync(new URL(`./tex/plates/${file}.webp`, import.meta.url).href); map.colorSpace = THREE.SRGBColorSpace; map.generateMipmaps = false; map.minFilter = THREE.LinearFilter; return live.keep(map); };
  const [key, blue, red, room, open] = await Promise.all([load(`${name}-key`), load(`${name}-blue`), load(`${name}-red`), load(`${tone}-room`), locked ? load(`${tone}-open-key`) : null]);
  return { ...PLATES[tone], life: LIFE[tone], key, blue, red, room, open };
}

/**
 * 床に映ったゲージ: ゲージだけを、床の面で折り返して、別の絵に描く。点いた区画も砕けた縁も、そのまま映る。
 * camera は、傾けていないときの位置にしてから呼ぶ（床は動かない）
 */
function createMirror(live, group, { up, height }) {
  const { renderer, scene, camera, width, height: tall } = live;
  const n = new THREE.Vector3(...up).transformDirection(camera.matrixWorld);
  const on = new THREE.Vector3().setFromMatrixPosition(camera.matrixWorld).addScaledVector(n, -height); // 床の上の 1 点
  const d = 2 * n.dot(on);
  const flip = new THREE.Matrix4().set(1 - 2 * n.x * n.x, -2 * n.x * n.y, -2 * n.x * n.z, d * n.x, -2 * n.x * n.y, 1 - 2 * n.y * n.y, -2 * n.y * n.z, d * n.y, -2 * n.x * n.z, -2 * n.y * n.z, 1 - 2 * n.z * n.z, d * n.z, 0, 0, 0, 1);
  const target = live.keep(new THREE.WebGLRenderTarget(Math.round(width * 1.5), Math.round(tall * 1.5), { type: THREE.HalfFloatType, samples: 2 }));
  return {
    texture: target.texture,
    draw() {
      const { background } = scene;
      scene.background = null;
      group.updateMatrix();
      group.matrix.premultiply(flip);
      group.matrixAutoUpdate = false;
      camera.layers.set(1);
      renderer.setRenderTarget(target);
      renderer.setClearColor(0, 0);
      renderer.clear();
      renderer.render(scene, camera);
      camera.layers.set(0);
      group.matrixAutoUpdate = true;
      group.updateMatrixWorld(true);
      scene.background = background;
    },
  };
}

/**
 * 場面の絵を敷く。
 *   stage: 場面の高さ（px。文字はこれより下）・light: 部屋の光の強さ・align: 絵をゲージの位置に合わせるか（1 本を大きく置く画面だけ）・spill: ゲージの光を場面に落とす強さ
 */
export function addPlate(live, gauges, plate, { stage = 440, light = 1, align = false, spill = 1 }) {
  const { width, height } = live;
  const u = (value) => ({ value });
  const { floor, life } = plate;
  const mirror = align && floor ? createMirror(live, gauges[0].group, floor) : null;
  // 絵のどこを、画面のどこに置くか。align のときは、絵の中のゲージの位置を、本物に重ねる
  const place = align
    ? { mid: MIDDLE, at: live.place(gauges[0].group, new THREE.Vector3()), zoom: height / 2 / Math.tan((live.camera.fov * Math.PI) / 360) / FOCAL }
    : { mid: [FRAME[0] / 2, 0], at: [width / 2, 0], zoom: Math.max(width / FRAME[0], height / FRAME[1]) };
  // ゲージを片側へ寄せた画面でも、絵の端が見えない所で止める（6px は、傾きでずれる分）
  if (align) place.at[0] = Math.min(place.mid[0] * place.zoom - 6, Math.max(width + 6 - (FRAME[0] - place.mid[0]) * place.zoom, place.at[0]));
  const uniforms = { key: u(plate.key), blue: u(plate.blue), red: u(plate.red), size: u(new THREE.Vector2(width, height)), mid: u(new THREE.Vector2(...place.mid)), at: u(new THREE.Vector2()), zoom: u(place.zoom),
    labels: u(live.labels), stage: u(stage), away: u(0), time: u(0), lean: u(0), day: u(0), cold: u(0), hot: u(0), deep: u(live.tone(0.0095)), ...(plate.open ? { open: u(plate.open), pull: u(0) } : {}), ...(mirror ? { mirror: u(mirror.texture), near: u(1), ground: u(new THREE.Matrix3().set(...floor.ground)), tile: u(floor.tile) } : {}) };
  const m = live.mesh(new THREE.PlaneGeometry(2, 2), new THREE.ShaderMaterial({ depthWrite: false, depthTest: false, uniforms, defines: { ...(mirror ? { MIRROR: 1 } : {}), ...(plate.open ? { OPEN: 1 } : {}) },
    vertexShader: 'varying vec2 vUv; void main(){ vUv = uv; gl_Position = vec4(position.xy, 1., 1.); }',
    fragmentShader: `varying vec2 vUv; uniform sampler2D key, blue, red; uniform vec2 size, mid, at; uniform vec4 labels[4]; uniform float zoom, stage, away, time, lean, day, cold, hot; uniform vec3 deep;
      ${NOISE}
      ${LIFE_TOOLS}
      #ifdef OPEN
      uniform sampler2D open; uniform float pull;
      #endif
      #ifdef MIRROR
      uniform sampler2D mirror; uniform mat3 ground; uniform float tile, near;
      #endif
      void main(){
        vec2 p = vec2(vUv.x, 1. - vUv.y)*size, q = (p - at)/zoom + mid, s = vec2(q.x/${FRAME[0]}., 1. - q.y/${FRAME[1]}.);
        vec3 c = texture2D(key, s).rgb;
        { ${life.light ?? ''}
        } // 改行を入れる（差し込む式の最後に注釈があっても、閉じ括弧が消えない）
        #ifdef OPEN
        c = mix(c, texture2D(open, s).rgb, smoothstep(0., .22, pull*1.25 - distance(p, size*vec2(.5, .45))/size.y*.45)); // 錠の所から外へ、鎖が消えて光が満ちる
        #endif
        c = c*day + texture2D(blue, s).rgb*cold + texture2D(red, s).rgb*hot;
        #ifdef MIRROR
        vec3 g = ground*vec3(q, 1.);
        if (g.z < 0.) { // 床を見下ろしている所
          vec2 b = g.xy/g.z + .5, e = min(fract(b), 1. - fract(b))*tile; ${floor?.rows ? 'b.x = 0.; e.x = 1.; ' : ''}// ます目の中の位置と、目地までの長さ
          float down = -g.z/length(vec3((q - vec2(${CENTER.join('., ')}.))/${FOCAL}, 1.));
          float sheen = min(.8, (.05 + .95*pow(1. - down, 5.))*1.75)*mix(.35, 1., smoothstep(.008, .034, min(e.x, e.y))); // 浅い角度ほどよく映る。目地では弱まる
          vec2 bend = (vec2(hash(floor(b)), hash(floor(b) + 7.)) - .5)*vec2(.006, .004); // ますごとのわずかな傾き
          float soft = mix(.8, 7., smoothstep(470., 700., q.y)); // 離れるほどぼける
          vec4 seen = vec4(0.);
          for (int i = 0; i < 9; i++) { float k = float(i); seen += texture2D(mirror, vUv + bend + vec2(cos(k*2.4), sin(k*2.4))*sqrt(k/8.)*soft/size); }
          seen /= 9.;
          c = c*(1. - seen.a*.6*near) + min(seen.rgb, vec3(3.))*sheen*near;
        }
        #endif
        float under = max(smoothstep(stage - 120., stage + 30., p.y), away), head = 1. - smoothstep(38., 136., p.y); // 文字の下（送った先では全体）と、見出しの行の下は暗くする
        c *= mix(1., mix(.34, .20, away), under)*mix(1., .30, head);
        float hush = 0.; // 札のまわり
        for (int i = 0; i < 4; i++) hush = max(hush, 1. - smoothstep(0., 18., length(max(abs(p - labels[i].xy) - labels[i].zw, 0.))));
        float most = min(exp2(mix(3., -4.9, smoothstep(.1, .85, max(under, head)))), exp2(mix(3., -3.3, hush))); // 文字と札の下では、明るさに上限を掛ける。暗い所は変えず、照りや金の線だけを抑える
        c *= min(1., most/max(dot(c, LUMA), .0001));
        gl_FragColor = vec4(c + deep*mix(.5, .8, away), 1.); }` })); // 送った先では場面を暗くする分、地の色を足す（どこまで送っても、同じ色が続いて見える）
  m.frustumCulled = false;
  m.renderOrder = -1; // 先に描く。後だと、深さを書かない光（広い区画の光）を塗りつぶす
  return {
    /** power: 部屋の光・edge: 地の色・time: 動きの時刻・pull: 錠が解けた割合・scroll: 最初の画面を過ぎた割合・x: 傾き */
    set({ power, edge, time, pull = 0, scroll = 0, x = 0 }) {
      const up = live.shift();
      if (plate.open) uniforms.pull.value = pull;
      uniforms.time.value = time;
      uniforms.lean.value = x;
      uniforms.away.value = Math.min(1, scroll * 1.6); // 送り始めから暗くする（文字が場面の明るい所へ上がってくる）
      uniforms.at.value.set(place.at[0] - x * 5, place.at[1] - 30 * (1 - Math.exp(-up / 90)));
      if (mirror) { uniforms.near.value = 1 - scroll; if (scroll < 1) mirror.draw(); }
      const breath = 1 + 0.03 * Math.sin(time * 0.7) + 0.02 * Math.sin(time * 1.9);
      const near = spill * (1 - scroll); // ゲージの光は、ゲージと一緒に上へ去る
      uniforms.day.value = light * (0.12 * edge + 0.88 * power * breath) * (1 - scroll * 0.55);
      uniforms.cold.value = (gauges.reduce((sum, g) => sum + g.shine.lit * g.shine.blue, 0) / gauges.length) * near * 1.2;
      uniforms.hot.value = gauges[0].shine.hot * near * 1.6 * breath;
    },
  };
}
