// 画面の <section class="hero"> の DOM を読んで、主役の場面を載せる入口。殻（web/shell/35-scene.js）が呼ぶ。
// 場面が描けない・遅いときは、同じ文字を地の色の上に出す（hero--plain）。暗がりのまま読めない状態を作らない。
const TIMEOUT = 6000; // この時間で描けなければ、文字の表示にする（文字は最初から出ているので、遅い回線でも待てる長さにする）
const SCENES = { gauge: () => import('./gauge_scene.js') }; // create(canvas, opts) が場面の操作を返す

/** 演出を見た記録が無いときの代わり。この画面を開いている間だけ覚える */
function shortMemory() {
  const names = new Set();
  return { has: async (name) => names.has(name), add: async (name) => { names.add(name); } };
}

/**
 * 場面を載せる。描けたら操作の入口を、文字の表示に落ちたら（中止されたときも）null を返す。
 *   signal: 中止されたら、描きかけを捨てて何も付けない
 *   seen: 演出を見た記録 { has(name), add(name) }（どちらも Promise を返す）
 *   onPlain(reason): 文字の表示に落ちたときに 1 回呼ぶ。載せた後に描画の文脈が失われたとき（webglcontextlost）も呼ぶ
 */
export async function mountHero(section, { signal, seen = shortMemory(), onPlain = () => {} } = {}) {
  let scene = null;
  let settled = false;
  const canvas = document.createElement('canvas');
  const page = section.dataset.view === 'rows'; // canvas が頁と一緒に流れる場面
  canvas.className = page ? 'stage stage--page' : 'stage';
  canvas.setAttribute('aria-hidden', 'true');
  let skipButton = null;
  const endPlay = () => { section.classList.remove('is-playing'); skipButton?.remove(); skipButton = null; removeEventListener('keydown', onKey); section.removeEventListener('click', skip); };
  const skip = () => { scene?.skip(); endPlay(); };
  const onKey = (e) => { if (e.key === 'Escape') skip(); };
  const plain = (reason) => {
    if (section.classList.contains('hero--plain')) return;
    endPlay();
    section.dataset.reason = reason;
    section.classList.remove('hero--ready');
    section.classList.add('hero--plain');
    canvas.removeEventListener('webglcontextlost', lost);
    canvas.remove();
    scene?.dispose();
    scene = null;
    onPlain(reason);
  };
  const lost = () => plain('webglcontextlost');

  // three.js の読み込みを待たずに、先に見張りを始める
  let timer = 0;
  const late = new Promise((_, reject) => { timer = setTimeout(() => reject(new Error('timeout')), TIMEOUT); });
  const build = async () => {
    const { create } = await SCENES[section.dataset.scene]();
    const box = page ? section.getBoundingClientRect() : { width: section.closest('.screen').getBoundingClientRect().width, height: innerHeight };
    const made = await create(canvas, { section, width: box.width, height: box.height, pixelRatio: devicePixelRatio, signal });
    if (settled || signal?.aborted) { made.dispose(); return null; }
    return made;
  };

  // 合図が新しく出た後に初めて開いたときだけ、点いてから砕ける（ひびが入る・あふれる）までを流す
  const { play, playKey } = section.dataset;
  let fresh = false;
  const recall = async () => { fresh = play === 'enter' && !!playKey && !(await seen.has(playKey)); };
  const light = () => {
    scene.setLamp(true);
    if (!fresh) return;
    // 砕けた（ひびが入った）瞬間に、判定の語と数値へ光が当たる
    const playing = scene.play(() => { fresh = false; seen.add(playKey); section.classList.replace('is-playing', 'is-struck'); });
    if (!playing) return;
    section.classList.remove('is-struck');
    section.classList.add('is-playing');
    skipButton = document.createElement('button');
    skipButton.type = 'button';
    skipButton.className = 'hero__skip';
    skipButton.textContent = '演出を飛ばす';
    section.append(skipButton);
    section.addEventListener('click', skip);
    addEventListener('keydown', onKey);
    playing.then(endPlay);
  };

  try {
    const [built] = await Promise.race([Promise.all([build(), recall()]), late]);
    if (!built) return null;
    settled = true;
    scene = built;
    canvas.addEventListener('webglcontextlost', lost);
    scene.setLamp(false);
    section.before(canvas);
    section.dataset.drawn = section.querySelector('.hero__head')?.textContent.trim() ?? '';
    await new Promise((r) => { requestAnimationFrame(() => requestAnimationFrame(r)); }); // 暗がりの 1 コマを出してから点ける
    if (!scene) return null;
    const handle = {
      /** 場面が付いている要素（同じ主役のまま画面を取り直すときに、殻がそのまま新しい画面へ移す） */
      nodes: [canvas, section],
      /** 点ける・消す（画面を移るとき） */
      lights(on) { if (!scene) return; if (on) light(); else { endPlay(); scene.setLamp(false); } },
      /** 解錠の進み具合（0〜1） */
      progress: (value) => scene?.progress(value),
      /** 合言葉を打った文字の数 */
      typed: (count) => scene?.typed(count),
      /** 演出を最後まで飛ばす */
      skip,
      /** 決まった時刻の 1 コマを描いて止める（撮影と計測） */
      freeze: (...at) => scene?.freeze(...at),
      /** 場面の中身（撮影と計測） */
      scene: () => scene,
      dispose() {
        endPlay();
        canvas.removeEventListener('webglcontextlost', lost);
        canvas.remove();
        scene?.dispose();
        scene = null;
      },
    };
    if (signal?.aborted) { handle.dispose(); return null; }
    light();
    section.classList.add('hero--ready');
    return handle;
  } catch (error) {
    settled = true;
    if (signal?.aborted) return null;
    plain(error instanceof Error && error.message ? error.message : 'error');
    return null;
  } finally {
    clearTimeout(timer);
  }
}
