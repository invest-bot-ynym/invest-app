
// ---- 画面の重ね合わせ・「‹」・送りの位置 ----
// 設計: docs/design/2026-12-25-p4-app.md の 5-3・7 節。
// 履歴の 1 件ごとに {depth, from, top} を持つ: depth は殻の中で何枚目か、from は来た画面、top は送りの位置。

history.scrollRestoration = "manual"; // 位置は、画面を差し替えた後に殻が戻す（ブラウザが先に動かすと、前の画面が跳ねる）

const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");
// @test-hooks-begin
let swapGate = null; // 試験の入口 holdSwap: 重ね合わせの中の差し替えを、試験が放すまで止める
// @test-hooks-end

let crossing = null; // いま重ね合わせている途中の移動

/** 画面を替える。change の中で差し替え、済んだら解決する。使えない所・quiet では、その場で差し替える */
async function swapScreen(change, { quiet = false } = {}) {
  const still = quiet || reducedMotion.matches || document.visibilityState !== "visible" || !document.startViewTransition;
  const run = async () => {
    // @test-hooks-begin
    if (swapGate) await swapGate;
    // @test-hooks-end
    change();
  };
  if (still) {
    await run();
    return;
  }
  const move = document.startViewTransition(run);
  crossing = move;
  move.ready.catch(() => {}); // 次の移動が追い越したときに、重ね合わせだけが取り消される（差し替えは行われる）
  move.finished
    .catch(() => {})
    .then(() => {
      if (crossing === move) crossing = null;
    });
  await move.updateCallbackDone;
}

// 重ね合わせの間は、押した所が下の画面に届かない（押し始めも、指を離した所も、html になる）。また、押している間に画面が差し替わると、
// 押し始めた要素が無くなり、click が親の要素に届くか、まったく出ない。どれも、指を離した所にある物を押したことにする
let press = null; // 押し始めたときの {skipped, node, x, y}。click が届いたら捨てる
const PRESSABLE = "a, button, summary, label, input, select, textarea";
const CLICK_WAIT_MS = 60; // 指を離してから、ブラウザの click を待つ時間
const isLost = (found) => found.skipped || crossing !== null || !found.node.isConnected;

function pressAt(x, y) {
  crossing?.skipTransition(); // 重ねている間は、どこを探しても html しか見つからない
  document.elementFromPoint(x, y)?.closest(PRESSABLE)?.click();
}

document.addEventListener(
  "pointerdown",
  (event) => {
    press = null;
    if (!event.isPrimary || event.button !== 0) return;
    const skipped = crossing !== null && event.target === document.documentElement;
    if (skipped) crossing.skipTransition(); // 押したら、すぐ次の画面を出し切る
    press = { skipped, node: event.target, x: event.clientX, y: event.clientY };
  },
  true,
);
document.addEventListener("pointercancel", () => (press = null), true); // 指で送り始めた
document.addEventListener(
  "pointerup",
  (event) => {
    const mine = press;
    if (mine === null || Math.hypot(event.clientX - mine.x, event.clientY - mine.y) > 10) return;
    setTimeout(() => {
      if (press !== mine || !isLost(mine)) return;
      press = null;
      pressAt(event.clientX, event.clientY);
    }, CLICK_WAIT_MS);
  },
  true,
);
document.addEventListener(
  "click",
  (event) => {
    const mine = press;
    press = null;
    if (mine === null || !isLost(mine)) return;
    if (event.target.closest(PRESSABLE)) return; // 届いている
    event.stopPropagation();
    pressAt(event.clientX, event.clientY);
  },
  true,
);

const entryState = () => (typeof history.state?.depth === "number" ? history.state : { depth: 0, from: null, top: 0 });

/** 履歴の 1 件に、殻の印を付ける（URL は変えない） */
const stampEntry = (state) => history.replaceState(state, "");

/** ハッシュを替えて、履歴を 1 件足す */
function pushHash(hash) {
  rememberScroll();
  const { depth } = entryState();
  const from = routeFromHash();
  location.hash = hash;
  stampEntry({ depth: depth + 1, from, top: 0 });
}

let shownHash = location.hash; // 今出ている画面のハッシュ。移る途中の送りを、次の画面の位置として覚えないために照らす
function rememberScroll() {
  if (location.hash !== shownHash) return;
  const top = Math.round(window.scrollY);
  const state = entryState();
  if (state.top !== top || history.state === null) stampEntry({ ...state, top });
}
let scrollTimer = null;
window.addEventListener(
  "scroll",
  () => {
    clearTimeout(scrollTimer);
    scrollTimer = setTimeout(rememberScroll, 150);
  },
  { passive: true },
);

const pathOf = (target) => target.split("?", 1)[0];

/** 見出しの行の「‹」: 来た画面へ戻る。来た画面が無い・同じ画面か、その下の画面（本文や編集）なら、href へ移る */
function goBack(href) {
  const { from } = entryState();
  const here = pathOf(routeFromHash());
  const usable = typeof from === "string" && pathOf(from) !== here && !pathOf(from).startsWith(`${here === "/" ? "" : here}/`);
  if (usable) history.back();
  else go(href);
}

if (typeof history.state?.depth !== "number") stampEntry({ depth: 0, from: null, top: 0 });

/** 押したタブを、応答を待たずに選んだ見た目にする。移れなかったら pressedBack で戻す */
let pressedFrom = null;
function pressTab(anchor) {
  const menu = anchor.closest(".dock");
  if (!menu && !anchor.matches(".ask")) return;
  const on = [...document.querySelectorAll(".dock > .is-on, .ask.is-on")];
  pressedFrom ??= on;
  for (const item of on) item.classList.remove("is-on");
  anchor.classList.add("is-on");
}
function pressedBack() {
  if (!pressedFrom) return;
  for (const item of document.querySelectorAll(".dock > .is-on, .ask.is-on")) item.classList.remove("is-on");
  for (const item of pressedFrom) item.classList.add("is-on");
  pressedFrom = null;
}
