
// ---- 場面（主役のゲージと株価の図。web/scene/）とのつなぎ ----
// 計画: docs/plans/2026-12-25-p4-app-a.md Task 5。設計: docs/design/2026-12-25-p4-app.md の 5 節。
// 文字は場面を待たずに出る。場面が描けなくても、同じ文と操作が全部残る。

const HERO = ".hero[data-scene]";
const TONES = new Set(["naruhodo", "mitsurugi", "chihiro", "mayoi", "odoroki", "kokone"]); // 画面のタブの色（src/view/nav.py の Tab）
// 試験の一式では、?scene=on のときだけ載せる（画面なしのブラウザは絵を CPU で描くので、全部の試験で動かすと時間切れになる）。
// 本番の一式では TEST_HOOKS が false なので、この引数は働かない
const SCENES_ON = !TEST_HOOKS || PARAMS.get("scene") === "on";
// 次の画面でもう一度試す理由。ほか（WebGL が無い・絵か three.js を読めない）は、その端末では描けないとみなし、以後は作らない
const RETRY_REASONS = new Set(["timeout", "webglcontextlost"]);

let sceneNow = null; // 今の画面の場面 {section, controller, handle, width}
let chartOff = null; // 株価の図の後始末
let sceneless = false; // この端末では場面を描けない
let moveStart = null; // 最後に画面を移り始めた時刻（?measure=1 の表示）

const sceneHandle = () => sceneNow?.handle ?? null;

/** 取り直しで新しい画面へ移す要素（描く面と主役）。文字の表示に落ちて、次に試す価値があるときは、作り直させる（null） */
function sceneNodes() {
  if (!sceneNow || (sceneNow.section.classList.contains("hero--plain") && !sceneless)) return null;
  return sceneNow.handle ? sceneNow.handle.nodes : [sceneNow.section];
}

/** 今の場面を中止して捨てる */
function sceneDrop() {
  const old = sceneNow;
  sceneNow = null;
  if (!old) return;
  old.controller.abort();
  old.handle?.dispose();
}

/** 移る操作の瞬間: 区画を消し始める。待たない */
const sceneFall = () => sceneHandle()?.lights(false);
/** 移れなかった: 点け直す */
const sceneBack = () => sceneHandle()?.lights(true);

/** 画面を差し込んだ後に replaceScreen が呼ぶ。タブの色を <body> に写し、場面と図を載せる */
function sceneShown({ kept = false } = {}) {
  const tone = document.querySelector("main[data-tone]")?.dataset.tone;
  if (TONES.has(tone)) {
    document.body.dataset.tone = tone;
    if (workerState === "unlocked") rememberTone(tone); // 再読み込みを待つ間の絵（37-resume.js）
  } else delete document.body.dataset.tone;
  markScrolled();
  mountChart();
  if (kept) return;
  const section = document.querySelector(HERO);
  if (!section) return;
  if (!SCENES_ON || sceneless) section.classList.add("hero--plain");
  else mountScene(section);
}

async function mountScene(section) {
  const current = { section, controller: new AbortController(), handle: null, width: innerWidth };
  sceneNow = current;
  const { signal } = current.controller;
  const onPlain = (reason) => {
    if (!RETRY_REASONS.has(reason)) sceneless = true;
    current.handle = null;
  };
  try {
    const { mountHero } = await import(`${BASE}scene/hero.js`);
    if (signal.aborted) return;
    const handle = await mountHero(section, { signal, seen: playedStore, onPlain });
    if (!handle) return;
    if (signal.aborted) {
      handle.dispose();
      return;
    }
    current.handle = handle;
    showCells();
    if (moveStart !== null) {
      marks.moveLit = Math.round(performance.now() - moveStart);
      moveStart = null;
      renderMeasure();
    }
  } catch (error) {
    if (signal.aborted) return;
    console.error("場面を読み込めません", error);
    section.classList.add("hero--plain");
    onPlain("module");
  }
}

async function mountChart() {
  chartOff?.();
  chartOff = null;
  const chart = document.querySelector(".chart[data-closes]");
  if (!chart) return;
  try {
    const { liveChart } = await import(`${BASE}scene/chart.js`);
    if (chart.isConnected) chartOff = liveChart(chart); // 読み込む間に別の画面へ移った図には、何も付けない
  } catch (error) {
    console.error("図の操作を読み込めません", error); // 図と数値の表は、このままでも読める
  }
}

// 端末を回して幅が変わった: 置き場所の計算が合わなくなるので、同じ主役で場面を作り直す
// （高さだけが変わるのは、ブラウザの帯の出入りなので作り直さない）
let resizeTimer = null;
window.addEventListener("resize", () => {
  clearTimeout(resizeTimer);
  resizeTimer = setTimeout(() => {
    if (!sceneNow || sceneNow.width === innerWidth || sceneNow.section.classList.contains("hero--plain")) return;
    const { section } = sceneNow;
    sceneDrop();
    section.classList.remove("hero--ready");
    mountScene(section);
  }, 200);
});

// 送ったとき: 見出しの行の下に地を敷く（is-scrolled）・判定の語が隠れたら、見出しの行に出す（is-past）
function markScrolled() {
  const word = document.querySelector(".edge__word");
  document.body.classList.toggle("is-scrolled", window.scrollY > 24);
  document.body.classList.toggle("is-past", Boolean(word) && word.getBoundingClientRect().bottom < 52);
}
window.addEventListener("scroll", markScrolled, { passive: true });

// ---- 演出を見た記録（設計 5-4）----
// 名前（銘柄の記号を含む）は、そのままでは残さない。取り出せない鍵で作った HMAC だけを、この端末の device の表に置く。
// 鍵を作れない・記録を読めないときは、この画面を開いている間だけメモリで覚える

const PLAYED_KEY = "played"; // device の表の鍵。値は {key: CryptoKey, names: string[]}
const PLAYED_MAX = 100;
const playedHere = new Set(); // この画面を開いている間に見た名前（メモリだけ）

function usablePlayed(record) {
  return Boolean(
    record &&
      record.key instanceof CryptoKey &&
      !record.key.extractable &&
      record.key.algorithm.name === "HMAC" &&
      record.key.usages.includes("sign") &&
      Array.isArray(record.names) &&
      record.names.every((name) => typeof name === "string" && /^[0-9a-f]{64}$/.test(name)),
  );
}

async function devicePlayed(mode, work) {
  const db = await openAppState();
  try {
    return await new Promise((resolve, reject) => {
      const tx = db.transaction(DEVICE_STORE, mode);
      const request = work(tx.objectStore(DEVICE_STORE));
      tx.oncomplete = () => resolve(request.result ?? null);
      tx.onabort = () => reject(tx.error || new Error("取り消された"));
    });
  } finally {
    db.close();
  }
}

async function readPlayed() {
  const record = await devicePlayed("readonly", (store) => store.get(PLAYED_KEY));
  return usablePlayed(record) ? record : null; // 壊れた記録は使わない。次に見たときに、新しい鍵で作り直す
}

async function playedDigest(key, name) {
  const mac = await crypto.subtle.sign("HMAC", key, new TextEncoder().encode(name));
  return [...new Uint8Array(mac)].map((byte) => byte.toString(16).padStart(2, "0")).join("");
}

const playedStore = {
  async has(name) {
    if (playedHere.has(name)) return true;
    try {
      const record = await readPlayed();
      return record !== null && record.names.includes(await playedDigest(record.key, name));
    } catch (error) {
      return false; // もう一度流れるだけ
    }
  },
  async add(name) {
    playedHere.add(name);
    try {
      const record = (await readPlayed()) ?? {
        key: await crypto.subtle.generateKey({ name: "HMAC", hash: "SHA-256" }, false, ["sign"]),
        names: [],
      };
      const digest = await playedDigest(record.key, name);
      const names = [...record.names.filter((known) => known !== digest), digest].slice(-PLAYED_MAX);
      await devicePlayed("readwrite", (store) => store.put({ key: record.key, names }, PLAYED_KEY));
    } catch (error) {
      console.error("演出を見た記録を残せません", error && error.name); // 名前（銘柄の記号）は出さない
    }
  },
};
