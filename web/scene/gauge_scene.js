// 暗い空間に浮く心証ゲージの場面。置き方は data-view で選ぶ:
//   close（詳細。1 本を大きく）・rack（ホーム。奥へ並べる）・rows（一覧。行ごとに 1 本）・dark（解錠。消えた 1 本に区画が 1 つずつ点く）
import { THREE, ease, openLive } from './live.js';
import { createGrain } from './gauge_body.js';
import { CALM } from './gauge_break.js';
import { DEPTH, HALF, LONG, RIM, SLANT, createGaugeKit, readGauges } from './gauge_kit.js';
import { addPlate, loadPlate } from './walls.js';

// 演出の時刻（秒）。設計書 5 節の表と同じ
const SELL = { lit: 0.4, drained: 1.1, burst: 1.25, flash: 0.065, shake: 0.3, end: 1.25 + CALM };
const REVIEW = { lit: 0.4, crack: 0.6, cracked: 0.78, settle: 0.8, end: 1.2 };
const OVER = { lit: 0.45, press: 0.4, burst: 1.0, flash: 0.08, shake: 0.12, end: 2.4 };
const limit = (x) => Math.max(0, Math.min(1, x));

const TIP = 0.13; // 上の辺を手前へ倒す角度。ゲージはいつも正面を向くので、縁の上の面を見せて厚みを出す

const unlit = (g) => g.blind && !g.broken && !g.cracked.length; // まだ判定できない
/** ときどき打つ脈（0〜1）。every 秒ごとに立ち上がり、fade 秒で消える */
const pulse = (t, every, fade) => { const k = ((t % every) + every) % every; return (1 - Math.exp(-k / 0.05)) * Math.exp(-k / fade); };
/**
 * 宙に浮いて動き続ける形。様子ごとに変える: ふだんはゆったり（およそ 9 秒で 1 往復）・砕けた後は重く沈み、ときどき身震いする・ひびは脈を打つ・
 * あふれるときは速く、力強く浮き沈みする・判定できないときは静か。長さの違う 2 つの波を足して、同じ揺れの繰り返しに見えないようにする。
 *   turn: 正面を中心にした、左右への向きの揺れ（-1.1〜1.1）・lift: 上下・roll: 傾き・beat: 脈
 */
function motion(g, t) {
  const sway = (a, b) => 0.72 * Math.sin(t * a) + 0.28 * Math.sin(t * b);
  if (g.broken) { const beat = pulse(t + 2, 5.2, 0.34); return { turn: 0.7 * sway(0.52, 0.23), lift: 0.03 * Math.sin(t * 0.6) - 0.02 * beat, roll: 0.016 * beat * Math.sin(t * 44), beat }; }
  if (g.over) { const beat = pulse(t + 1, 3.4, 0.7); return { turn: 1.1 * sway(0.92, 0.41), lift: 0.065 * Math.sin(t * 1.25) + 0.035 * beat, roll: 0.012 * Math.sin(t * 1.9), beat }; }
  if (g.cracked.length) return { turn: 0.85 * sway(0.64, 0.29), lift: 0.035 * Math.sin(t * 0.8), roll: 0, beat: pulse(t + 2, 4.4, 0.5) };
  if (unlit(g)) return { turn: 0.55 * sway(0.45, 0.2), lift: 0.03 * Math.sin(t * 0.5), roll: 0, beat: 0 };
  return { turn: sway(0.72, 0.31), lift: 0.045 * Math.sin(t * 0.9), roll: 0, beat: 0 };
}

/** 映り込みのための部屋: 暗い箱に、光る板を並べる。panels は [x, y, z, 幅, 高さ, 強さ, 色]（どれも原点を向く） */
function studio(panels) {
  const room = new THREE.Scene();
  room.background = new THREE.Color(0x01020a);
  for (const [x, y, z, w, h, power, color] of panels) {
    const m = new THREE.Mesh(new THREE.PlaneGeometry(w, h), new THREE.MeshBasicMaterial({ color: new THREE.Color(color).multiplyScalar(power), side: THREE.DoubleSide }));
    m.position.set(x, y, z);
    m.lookAt(0, 0, 0);
    room.add(m);
  }
  return room;
}

/** 砕けたゲージから立つ火の粉。線の側ほど多く、昇りながら消える（合図なしの画面には何も漂わせない） */
function addEmbers(live, gauge, next, count) {
  const geometry = live.keep(new THREE.BufferGeometry());
  const seeds = Array.from({ length: count }, () => [next(), next(), next(), next()]).flat();
  geometry.setAttribute('position', new THREE.Float32BufferAttribute(new Float32Array(count * 3), 3));
  geometry.setAttribute('seed', new THREE.Float32BufferAttribute(seeds, 4));
  const uniforms = { ratio: live.ratio, power: { value: 0 }, time: { value: 0 } };
  const cloud = new THREE.Points(geometry, live.keep(new THREE.ShaderMaterial({ transparent: true, depthWrite: false, blending: THREE.AdditiveBlending, uniforms,
    vertexShader: `attribute vec4 seed; uniform float ratio, time; varying float a, h;
      void main(){ float life = fract(time*(.1 + seed.x*.2) + seed.w); float sway = sin(time*(.8 + seed.y) + seed.z*20.)*.06;
        vec3 p = vec3((pow(fract(seed.y*17.3 + seed.w*5.1), 1.7) - .5)*${LONG.toFixed(3)} + (seed.y - .5)*life*1.5 - life*.3 + sway, (seed.x - .5)*.9 + life*(.7 + seed.z*1.5), (seed.z - .3)*.9*(.4 + life));
        a = smoothstep(0., .08, life)*pow(1. - life, 1.6); h = 1. - life; vec4 m = modelViewMatrix*vec4(p, 1.); gl_PointSize = ratio*(7. + 9.*seed.y*seed.y)/-m.z; gl_Position = projectionMatrix*m; }`,
    fragmentShader: 'varying float a, h; uniform float power; void main(){ float r = length(gl_PointCoord - .5)*2.; if (r > 1.) discard; gl_FragColor = vec4(mix(vec3(1., .12, .03), vec3(2.6, 1.1, .5), h*h), (1. - r*r)*a*power); }' })));
  cloud.frustumCulled = false;
  gauge.group.add(cloud);
  return { set(t, power) { uniforms.time.value = t; uniforms.power.value = power; cloud.visible = power > 0; } };
}

const above = (el) => el.getBoundingClientRect().top + scrollY; // 頁の上からの距離（px）

/** 名前の左の端（0）・真ん中（0.5）・右の端（1）のどこを、目盛りに合わせるか */
function alignMark(mark, align) {
  ['pin--start', 'pin--mid', 'pin--end'].forEach((name, i) => mark[0].classList.toggle(name, i === align * 2));
  mark[2] = align;
  return mark;
}

/**
 * 1 本のゲージを、ものさしとして読むための目盛り。左の端の真下に線（損切り線など）、右の端の真下に基準（買値・高値）、
 * 今の値段の真上に終値。区画ごとの名前は、その区画の真下（合図の無い区画）か真上（当たった区画）。どれも、縦の目盛りがゲージの縁に触れる。
 * 返すのは [要素, 物の中の位置, 横のそろえ, 上（-1）か下（1）か] の並び
 */
function readMarks(el, gauge) {
  const marks = [];
  const add = (pin, x, align, side) => {
    if (!pin) return;
    pin.classList.add(side < 0 ? 'pin--top' : 'pin--low');
    marks.push(alignMark([pin, new THREE.Vector3(x, side < 0 ? HALF + RIM : -HALF - RIM, DEPTH / 2), align, side], align));
  };
  add(el.querySelector('.pin--line'), -LONG / 2, 0, 1);
  add(el.querySelector('.pin--base'), LONG / 2, 1, 1);
  const now = el.querySelector('.pin--now');
  const at = Number(now?.dataset.at) / 100;
  add(now, (at - 0.5) * LONG + (at > 0 && at < 1 ? SLANT / 2 : 0), 0.5, -1); // 区切りは上へ行くほど右へ傾くので、上の縁ではその分だけ右
  el.querySelectorAll('.pin--cell').forEach((pin) => {
    const side = pin.classList.contains('pin--quiet') ? 1 : -1;
    add(pin, gauge.cell(Number(pin.dataset.cell)).x - (side * SLANT) / 2, 0.5, side);
  });
  return marks;
}

const VIEWS = {
  // 詳細: 1 本が、正面を向いて画面の幅いっぱいに浮く
  close: {
    look: { fov: 46, exposure: 1, bloom: 0.4, split: 0.008, dim: 0 },
    build({ live, kit, models, section }) {
      const gauge = kit.make(models[0]);
      const { group } = gauge;
      live.scene.add(group);
      group.scale.setScalar(0.64);
      let marks = readMarks(models[0].el, gauge);
      let reach = gauge.over ? { '-1': 40, 1: 26 } : gauge.broken ? { '-1': 18, 1: 26 } : { '-1': 12, 1: 12 }; // 目盛りの長さ（px）。炎と、落ちる破片の外まで伸ばす
      const drop = (list) => { for (const [el] of list) el.remove(); marks = marks.filter((mark) => !list.includes(mark)); };
      const words = above(section.querySelector('.edge__word'));
      const room = () => { // ゲージ本体に使える上と下（px）。目盛りと名前の分を除く
        const [up, down] = [-1, 1].map((side) => Math.max(0, ...marks.filter((mark) => mark[3] === side).map(([el]) => el.offsetHeight + reach[side])));
        return { top: up ? 62 + up : 72, bottom: words - (down ? 12 + down : gauge.broken ? 30 : 20) };
      };
      if (room().bottom - room().top < 80) reach = { '-1': 10, 1: 10 }; // 低い画面では、目盛りを縮めてゲージの場所を空ける
      if (room().bottom - room().top < 44) drop(marks.filter(([el]) => el.matches('.pin--now'))); // まだ足りなければ、今の値段（区画と文でも分かる）、残りの順に外す
      if (room().bottom - room().top < 44) drop(marks);
      if (room().bottom - room().top < 44) group.visible = false; // 文だけで画面が埋まるときは、豆粒のゲージを出さない
      const frame = (t, input, shake, wave = null) => {
        const l = ease(input.edge);
        const m = motion(gauge, t);
        group.position.set(0, 0.5 + m.lift, -0.55);
        group.rotation.set(TIP + 0.035 * Math.sin(t * 0.55) + input.scroll * 0.3, 0.17 * (wave ?? m.turn) + input.x * 0.14, m.roll);
        live.camera.position.set(shake[0], 0.5 + input.y * -0.25 + shake[1], 5.5 - (1 - l) * 0.5);
        live.camera.lookAt(shake[0] * 0.4, -0.18, 0);
      };
      let slide = 0;
      const fit = () => {
        slide = live.fit((x) => {
          frame(0, { x, y: 0, scroll: 0, edge: 1 }, [0, 0], x); // 傾けた端と揺れの端が重なっても収まるように測る
          live.camera.updateMatrixWorld();
          return [gauge.box()];
        }, { left: gauge.broken ? 26 : 14, right: live.width - (gauge.over ? 52 : 14), ...room() }, 0.72); // 砕けた破片と、あふれた光の分を空ける
        frame(0, { x: -1, y: 0, scroll: 0, edge: 1 }, [0, 0], -1); // 傾けた端が、いちばん詰まる
        live.camera.updateProjectionMatrix();
        live.camera.updateMatrixWorld();
      };
      const spans = (list) => list.map(([el, at, align]) => { const left = live.place(group, at)[0] - slide - el.offsetWidth * align; return [left, left + el.offsetWidth]; }).sort((a, b) => a[0] - b[0]);
      const crowded = (list) => spans(list).some(([left], i, all) => i > 0 && left < all[i - 1][1] + 8); // 隣どうしの名前が触れるか
      fit();
      for (const side of [-1, 1]) {
        const list = marks.filter((mark) => mark[3] === side);
        if (!crowded(list)) continue;
        const ends = list.map((mark) => mark[2]);
        for (const mark of list) alignMark(mark, 0.5); // 低い画面でゲージが小さいときは、名前を目盛りの真ん中にそろえて、ゲージの外へ張り出させる
        if (crowded(list) || spans(list).some(([left, right]) => left < 8 || right > live.width - 8)) {
          list.forEach((mark, i) => { alignMark(mark, ends[i]); mark[0].classList.add('pin--stack'); }); // 張り出せない長い名前は、値を名前の下へ送る
          if (crowded(list)) drop(list.filter(([el]) => el.matches('.pin--quiet'))); // それでも触れるときは、合図の無い区画の名前を出さない（数は主役の文が言う）
        }
        fit();
      }
      for (const [el, at, align, side] of marks) live.pin(el, group, at, { align, side, reach: reach[side] });
      return { gauges: [gauge], wall: { stage: words, align: true }, calm: unlit(gauge) ? 0.6 : 1, lampAt: gauge, frame };
    },
  },

  // ホーム: 持っている銘柄のゲージが、手前から奥へ少しずつ上にずれて並ぶ。手前がいちばん上の行動の銘柄
  rack: {
    look: { fov: 40, exposure: 1, bloom: 0.4, split: 0.008, dim: 0, dof: { from: 7.4, range: 5, blur: 8 } }, // ぼかすのは奥のゲージだけ（場面のぼけは、絵に入っている）
    build({ live, kit, models, section }) {
      const rack = new THREE.Group();
      live.scene.add(rack);
      const words = above(section.querySelector('.edge__word'));
      const count = Math.max(1, Math.min(4, Math.floor((words - 116) / 30))); // 低い画面では、札が重ならずに並ぶ数だけにする（手前から。残りは下の「持っている銘柄」に出る）
      const shown = models.slice(0, count);
      const gauges = shown.map((model, i) => {
        const gauge = kit.make(model, { splinters: i === 0 ? 46 : 16, cap: HALF - 0.02 });
        const { group } = gauge;
        group.scale.setScalar(0.52);
        group.position.set(0.04 + i * 0.6, 0.26 + i * 0.82, -i * 1.2); // 横のずれは、後ろのゲージの左に札が入る幅
        rack.add(group);
        return gauge;
      });
      gauges.forEach((gauge, i) => { // 札は、左上の角の外に置く。傾けても、後ろのゲージの縁に触れない所で止める
        const behind = gauges[i + 1];
        live.pin(shown[i].el.querySelector('.pin--tag'), gauge.group, new THREE.Vector3(-LONG / 2 - 0.3, HALF + 0.56, DEPTH / 2), { limit: behind && (() => behind.box().left - 7) });
      });
      models.slice(count).forEach(({ el }) => el.remove());
      const frame = (t, input, shake, wave) => { // 奥のゲージほど少し遅れて揺れる（波が、手前から奥へ伝わる）
        const l = ease(input.edge);
        gauges.forEach((g, i) => {
          const m = motion(g, t - i * 0.9);
          g.group.rotation.set(TIP + 0.03 * Math.sin(t * 0.55 - i), 0.14 * (wave ?? m.turn), m.roll);
          g.group.position.y = 0.26 + i * 0.82 + 0.7 * m.lift;
        });
        rack.rotation.set(0, input.x * 0.1 - input.scroll * 0.2, 0);
        live.camera.position.set(shake[0], 0.55 + input.y * -0.2 + shake[1], 6.1 - (1 - l) * 0.5);
        live.camera.lookAt(0, 0.12, 0);
      };
      live.fit((x) => { frame(0, { x, y: 0, scroll: 0, edge: 1 }, [0, 0], x); live.camera.updateMatrixWorld(); return gauges.map((g) => g.box()); },
        { left: gauges[0].broken ? 24 : 12, right: live.width + (count > 1 && section.dataset.size !== 'part' ? 34 : -12), top: (shown[0].el.querySelector('.pin--tag') ? 90 : 78) +(section.dataset.size === 'part' ? 12 : 0), bottom: words - (gauges[0].broken ? 26 : 14) }, 0.6); // 上は、いちばん奥の札の分を空ける。ホームでは、奥のゲージの右端が画面の外へ少し抜けてよい。区画を数えるゲージ（比較・候補）は、全部を中に収める
      return { gauges, wall: { stage: words }, lampAt: gauges[0], frame };
    },
  },

  // 一覧: 行ごとに、その銘柄のゲージを横長に置く。canvas は頁と一緒に流れる
  rows: {
    look: { fov: 22, exposure: 1, bloom: 0.34, split: 0, dim: 0 },
    follow: false,
    kit: { slant: 0.16 },
    build({ live, kit, models, section }) {
      const { camera, width, height } = live;
      const box = section.getBoundingClientRect();
      const z = 6;
      camera.fov = 2 * THREE.MathUtils.radToDeg(Math.atan(Math.tan(THREE.MathUtils.degToRad(11)) * (height / 844)));
      camera.position.set(0, 0, z);
      camera.lookAt(0, 0, 0);
      const unit = (2 * z * Math.tan(THREE.MathUtils.degToRad(camera.fov / 2))) / height; // 1px の大きさ
      const gauges = models.map((model) => {
        const r = model.el.getBoundingClientRect();
        const gauge = kit.make(model, { splinters: 20, cap: HALF - 0.1, climb: 0.1, haze: 0.3 }); // あふれた光は横へ流し、砕けた光はにじませない（上下の行の文字に掛からないように）
        const { group } = gauge;
        const scale = (r.width * unit) / (LONG + 0.86);
        const [x, y] = [(r.left + r.width / 2 - box.left - width / 2) * unit, -(r.top + r.height / 2 - box.top - height / 2) * unit];
        group.scale.set(scale, ((390 * unit) / (LONG + 0.98)) * 0.4 * ((r.height - 11) / 51), scale); // 行の高さに合わせて、低くつぶす（合図のある行は高く、無い行は細い）
        group.position.set(x + 0.006, y, 0);
        group.userData.lean = Math.atan2(y, z); // 頁の上と下の行でも、同じ高さから見た形にする
        live.scene.add(group);
        return gauge;
      });
      return {
        gauges,
        wall: { stage: 0, light: 0.45, spill: 0 }, // どこにも文字が載るので、全体に「文字の下」の明るさの上限を掛ける。ゲージの光も場面には落とさない（絵の中のゲージの場所が、行の場所と合わない）
        calm: 0.4,
        glare: 0.05,
        lampAt: null,
        frame(t, input) {
          gauges.forEach((g, i) => g.group.rotation.set(g.group.userData.lean + TIP, input.x * 0.12 + motion(g, t - i * 0.9).turn * 0.08, 0)); // 読む行が多いので、揺れは詳細の半分ほど
        },
      };
    },
  },

  // アプリのアイコン: 区画 3 つに寄る。左が砕けて朱、右の 2 つが青（演出で最後の区画が砕ける場面から取った形）。
  // 48px まで縮めて使うので、横に広げ、細かい破片を出さない（icon.html から shoot/icon.mjs が撮る）
  icon: {
    look: { fov: 20, exposure: 1, bloom: 0.34, split: 0, dim: 0 },
    kit: { band: 0.15 }, // 縮めても縁だと分かる太さ（細いと、太陽光パネルに見える）
    build({ live, kit, models }) {
      const gauge = kit.make(models[0], { splinters: 14, cap: HALF + 0.2 });
      const { group } = gauge;
      live.scene.add(group);
      group.scale.set(1.5, 1, 1);
      group.position.set(-gauge.cell(1).x * 1.5 + 0.24, 0, 0); // 四角い縁の、左の角が見える位置
      const frame = () => { group.rotation.set(TIP, 0, 0); live.camera.position.set(0, 0, 6); live.camera.lookAt(0, 0, 0); };
      return { gauges: [gauge], wall: { stage: live.height * 2, light: 0.35 }, embers: 0, lampAt: gauge, pose: { lit: 10, since: 0.0255 }, frame }; // 割れが、1 つ目の区画を過ぎたところ
    },
  },

  // 解錠: 消えたゲージが 1 本、正面を向いて浮く。起動の進み具合だけ、区画が点く
  dark: {
    look: { fov: 46, exposure: 1, bloom: 0.4, split: 0.008, dim: 0 },
    build({ live, kit, section }) {
      const gauge = kit.make({ kind: 'margin', state: 'off', lit: 0, cells: [] });
      const { group } = gauge;
      live.scene.add(group);
      group.scale.setScalar(0.56);
      group.position.set(0.02, 0.42, -0.3);
      const frame = (t, input, shake, wave = 0.72 * Math.sin(t * 0.72) + 0.28 * Math.sin(t * 0.31)) => {
        group.rotation.set(TIP, input.x * 0.16 + wave * 0.17, 0);
        live.camera.position.set(0, 0.35 + input.y * -0.25, 5.5 - (1 - ease(input.edge)) * 0.4);
        live.camera.lookAt(0, -0.1, 0);
      };
      live.fit((x) => { frame(0, { x, y: 0, edge: 1 }, null, x); live.camera.updateMatrixWorld(); return [gauge.box()]; },
        { left: 12, right: live.width - 6, top: 60, bottom: above(section.querySelector('.unlock')) - 36 }, 0.62);
      const words = above(section.querySelector('.unlock'));
      group.visible = words > 60 + 36 + 70; // 横向きのスマホのように場所が無いときは、豆粒のようなゲージを出さない
      return { gauges: [gauge], wall: { stage: words }, lampAt: null, calm: 0.7, frame }; // calm: 差す光を弱める
    },
  },
};

export async function create(canvas, { section, width, height, pixelRatio, signal }) {
  signal?.throwIfAborted();
  const view = VIEWS[section.dataset.view];
  const root = section.closest('[data-tone]'); // タブの色は、画面が持つ CSS の変数（tokens.css）から読む
  const color = (name) => getComputedStyle(root).getPropertyValue(name).trim();
  const live = openLive(canvas, { width, height, pixelRatio, hue: color('--tone'), look: view.look, follow: view.follow ?? true });
  try { return await compose(live, view, section, signal, { name: root.dataset.tone, ground: color('--ground') }); } catch (error) { live.dispose(); throw error; } // 途中で失敗・中止しても、描画の資源を残さない
}

async function compose(live, view, section, signal, tone) {
  const models = readGauges(section);
  const { scene } = live;
  const [plate, grain] = await Promise.all([loadPlate(live, tone.name, { locked: section.dataset.view === 'dark' }), createGrain(live)]);
  signal?.throwIfAborted();
  scene.background = new THREE.Color(tone.ground).multiplyScalar(0.05); // 絵の外（ふつうは見えない）
  scene.fog = view.follow === false ? null : new THREE.FogExp2(live.tone(0.012), 0.07); // 奥のゲージは、壁の色に溶ける
  const alert = models.some((m) => m.state === 'sell');
  let glare = 1; // 左の大きな板の強さ。正面に近い置き方では、ガラスの面が灰色に光るので弱める
  const room = (floor) => studio([
    [-5, 3, 2, 0.6, 9, 9 * glare, 0xeaf6ff], [5, 5, 1, 0.5, 8, 7, live.tone(0.55)], [0, 8, 3, 5, 0.6, 6, 0xffffff], [3.5, -1, 5, 0.3, 6, 3 * glare, 0xffffff], [0, -6, 2, 6, 2, ...floor],
  ]);
  const rooms = {}; // 映り込み。合図のあるときは、下からの照り返しが朱になる
  const enter = (name) => { rooms[name] ??= (live.environment(room(name === 'alert' ? [0.9, 0xff3a12] : [0.4, 0x1c5c9c]), 0.02), scene.environment); scene.environment = rooms[name]; };

  const kit = createGaugeKit(live, { ...view.kit, room: plate.room, grain });
  const built = view.build({ live, kit, models, section });
  const { gauges } = built;
  glare = built.glare ?? 1;
  built.frame(0, { x: 0, y: 0, scroll: 0, edge: 1 }, [0, 0]); // 場面の絵は、傾けていないときのカメラに合わせて敷く
  live.camera.updateMatrixWorld();
  if (built.wall.stage) live.quiet(built.wall.stage);
  const wall = addPlate(live, gauges, plate, built.wall);
  const embers = built.lampAt?.broken && built.embers !== 0 ? addEmbers(live, built.lampAt, kit.next, 150) : null;
  const lamp = new THREE.PointLight(0xff4d1f, 0, 6, 1.6); // 砕けた所から漏れる光。合図なしでは使わない（ガラスの面に白い点が映り込む）
  if (built.lampAt?.broken) { lamp.position.copy(built.lampAt.cell(2)).setZ(0.6); built.lampAt.group.add(lamp); lamp.layers.enable(1); }

  const first = gauges[0];
  const kind = first.broken ? 'sell' : first.cracked.length ? 'review' : first.over ? 'over' : null;
  const [END, STRIKE] = { sell: [SELL.end, SELL.burst], review: [REVIEW.end, REVIEW.cracked], over: [OVER.end, OVER.burst] }[kind] ?? [0, 0]; // 終わりと、「見た」と記録する瞬間
  if (kind === 'sell') enter('calm');
  enter(alert ? 'alert' : 'calm'); // 映り込みは先に作っておく。砕ける瞬間に作ると、そのコマだけ遅れる
  await live.prepare();
  signal?.throwIfAborted();
  let clock = null; // 演出の時刻。null は演出なし
  let held = false; // 消えている間は演出の時刻を止める（移る途中で「見た」にしない）
  let mark = null; // 演出を見たと記録する瞬間に 1 回呼ぶ
  let done = null;
  let target = 0; // 解錠の進み具合（0〜1）
  let typed = 0; // 打った文字の数。その数だけ、区画がほのかに点く
  let shown = 0;
  let told = 0; // CSS に伝えた傾き
  let warm = 0; // 点いた区画の明るさ。打っている間は弱く、起動が進むと全部の明るさ
  const aim = () => (target > 0 ? target * 10 : typed);

  /** 演出の途中の、1 本目のゲージの値 */
  const act = (c, t, l) => {
    const glow = Math.min(ease(c / 0.4), l);
    if (kind === 'review') {
      const crack = ease((c - REVIEW.crack) / (REVIEW.cracked - REVIEW.crack));
      return { lit: first.full * ease(c / REVIEW.lit), crack, ember: 1 + 0.9 * (1 - ease((c - REVIEW.settle) / (REVIEW.end - REVIEW.settle))), glow, t, shake: [0, 0], alert: false };
    }
    if (kind === 'over') { // 満ちて、右へ詰まり、縁を越えてあふれる。行き過ぎてから、いつもの量に落ち着く
      const since = c - OVER.burst;
      const kick = since >= 0 && since < OVER.shake ? (1 - since / OVER.shake) ** 2 * 0.03 : 0;
      return {
        lit: first.full * ease(c / OVER.lit), press: since < 0 ? 1.5 * ease((c - OVER.press) / (OVER.burst - OVER.press)) ** 2 : 1 + 0.5 * Math.exp(-since / 0.35),
        over: since < 0 ? 0 : (1 - Math.exp(-since / 0.07)) * (1 + 0.7 * Math.exp(-since / 0.32)), flash: since < 0 ? 0 : Math.exp(-since / OVER.flash) * 1.6,
        glow, t, shake: [Math.sin(since * 190) * kick, Math.cos(since * 230) * kick], alert: false,
      };
    }
    const drain = limit((c - SELL.lit) / (SELL.drained - SELL.lit));
    const open = c >= SELL.burst;
    const since = c - SELL.burst;
    const kick = open && since < SELL.shake ? (1 - since / SELL.shake) ** 2 * 0.05 : 0;
    return {
      lit: open ? 0 : c < SELL.lit ? 10 * ease(c / SELL.lit) : 10 - 9 * drain ** 2.2,
      heat: ease((c - SELL.drained) / 0.07), surge: limit((c - SELL.drained) / (SELL.burst - SELL.drained)), since, // 最後の区画の朱が全部の区画へ走り、その後を追って割れが走る
      flash: open ? Math.max(0, 1 - since / SELL.flash) * 4 : 0, glow, t, shake: [Math.sin(since * 190) * kick, Math.cos(since * 230) * kick], alert: open,
    };
  };
  live.onUpdate((t, input, dt) => {
    if (clock !== null && !held) {
      const before = clock;
      clock = Math.min(END, clock + dt);
      if (before < STRIKE && clock >= STRIKE) { mark?.(); mark = null; }
      if (clock === END) { done?.(); done = null; clock = null; }
    }
    const c = input.clock ?? clock;
    const l = ease(input.lamp);
    const e = ease(input.edge);
    const rest = (g) => ({ lit: g.full * l, heat: l, since: g.broken ? 99 : -1, crack: 1, ember: l, glow: l, t, over: g.over ? l : 0 });
    // 脈に合わせて、砕けた芯・ひび・あふれた光が強まる。演出の途中では、山を過ぎてから少しずつ加える
    const alive = (g, s, k = 1) => { const { beat } = motion(g, t); return { ...s, heat: s.heat * (1 + 0.4 * beat * k), ember: s.ember * (1 + 0.55 * beat * k), ...(g.over ? { over: s.over * (1 + 0.3 * beat * k), press: (s.press ?? s.over) * (1 + 0.25 * beat * k) } : {}) }; };
    const state = c === null ? { ...alive(first, rest(first)), shake: [0, 0], alert } : alive(first, act(c, t, l), ease((c - STRIKE) / (END - STRIKE)) ** 2);
    if (section.dataset.view === 'dark') {
      const k = live.still ? 1 : 1 - Math.exp(-dt * 14); // 動きを減らす端末では、待たずに今の数にする（コマが進まないので、近づけていく形では点かない）
      shown += (aim() - shown) * k;
      warm += ((target > 0 ? 1 : 0.3) - warm) * k;
      Object.assign(state, { lit: shown * l, glow: l * warm });
    }
    first.set({ ...state, ...built.pose });
    for (const g of gauges.slice(1)) g.set(alive(g, rest(g)));
    enter(state.alert ? 'alert' : 'calm');
    lamp.intensity = first.broken ? 2.2 * (state.heat ?? 0) * state.glow + (state.flash ?? 0) * 14 : 0;
    embers?.set(t, state.alert ? l * ease(state.since / 0.4) : 0);
    scene.environmentIntensity = 0.03 + 0.27 * e + 0.7 * l;
    kit.light(0.04 + 0.3 * e + 0.75 * l, state.since > 0 ? (state.heat ?? 0) * state.glow * 0.5 + (state.flash ?? 0) : 0);
    built.frame(t, input, state.shake);
    if (Math.abs(input.x - told) > 0.02) { told = input.x; document.body.style.setProperty('--tilt', told.toFixed(2)); } // メニューの金属の縁の光も、同じ傾きで動かす
    live.camera.updateMatrixWorld(); // 壁の影は、いまのカメラで測ったゲージの位置に落とす
    wall.set({ time: t, pull: target > 0 ? ease(shown / 10) : 0, power: l * (built.calm ?? 1), edge: 0.35 * e + 0.65 * l, scroll: input.scroll, x: input.x });
  }, () => (clock !== null && !held) || Math.abs(aim() - shown) > 0.02);

  return {
    /** 点けるときは、いつも最後の形から始める。演出は続けて play を呼ぶ */
    setLamp(on) { held = !on; if (on) { clock = null; mark = null; } live.setLamp(on); },
    /** 決まった時刻で止める。values.clock を渡したときだけ、演出の途中を描く */
    freeze(at, lamp = 1, values = {}) { clock = null; live.freeze(at, lamp, { clock: undefined, ...values }); },
    progress(value) { target = value; live.setLamp(true); },
    /** 打った文字の数だけ、区画をほのかに点ける（10 で頭打ち。画面の黒丸と同じ数なので、分かることは増えない） */
    typed(count) { typed = Math.min(10, count); live.setLamp(true); },
    /** 解錠の途中の形を、待たずに決める（撮影用。続けて freeze を呼ぶ） */
    pose({ typed: count, progress }) { typed = count; target = progress; shown = aim(); warm = target > 0 ? 1 : 0.3; },
    /** 登場の演出を流す。見たと記録する瞬間に onMark を 1 回呼び、終わったら解決する。流す中身が無ければ false */
    play(onMark) {
      if (!kind || live.still) return false;
      clock = 0;
      mark = onMark;
      return new Promise((resolve) => { done = () => resolve(true); });
    },
    /** 最後のコマへ飛ぶ */
    skip() { if (clock === null) return; mark?.(); mark = null; clock = END - 1e-4; },
    playing: () => clock !== null,
    parts: { live, gauges, models, kind, end: END },
    dispose: live.dispose,
  };
}
