
// ---- 再読み込みしても、開いていた画面に戻る（設計 docs/specs/2026-12-05-browser-runtime-redesign.md 5-1「再読み込み」）----
// 元の鍵を、使い捨ての乱数で包む。乱数はタブの保存（sessionStorage）に、包んだ鍵は再読み込みの間だけ Service Worker の
// メモリに置く。片方だけでは開けず、包んだ鍵は端末に書かない。戻った画面が受け取ったら、両方とも消える。
// ⚠ 使うのは再読み込みのときだけ。開き直し・別のタブ・預けたものが消えた後は、今までどおり合言葉か指紋を求める。

const RELOAD_TICKET = "reload-ticket";
const HANDOFF_WAIT_MS = 1500; // 前の画面が預けるのが、新しい画面の問い合わせより遅れることがある
const HANDOFF_REPLY_MS = 300;
// 試験の一式では ?resume=on のときだけ働く（ほかの試験は、再読み込みで解錠の画面が出る前提で書いてある）。
// 本番の一式では TEST_HOOKS が false なので、いつも働く
const RESUME_ON = (!TEST_HOOKS || PARAMS.get("resume") === "on") && "serviceWorker" in navigator;

let swRegistration = null; // 預ける相手（setupOffline が、動き始めたら入れる）
let reloadPass = null; // {id, wrapped}: 次の再読み込みで預けるもの
let resuming = false; // 預けたもので開いている途中（開くか、失敗するまで）
let resumeTop = 0; // 再読み込みの前の、送りの位置

function dropTicket() {
  try {
    sessionStorage.removeItem(RELOAD_TICKET);
  } catch {
    // 使えないタブには、初めから置いていない
  }
}

function readTicket() {
  try {
    const ticket = JSON.parse(sessionStorage.getItem(RELOAD_TICKET));
    return typeof ticket?.id === "string" && typeof ticket.secret === "string" ? ticket : null;
  } catch {
    return null; // 読めなければ、無いのと同じ
  }
}

function forgetReload() {
  reloadPass = null;
  dropTicket();
}

function holdReload({ id, secret, wrapped }) {
  try {
    sessionStorage.setItem(RELOAD_TICKET, JSON.stringify({ id, secret }));
    reloadPass = { id, wrapped };
  } catch {
    forgetReload();
  }
}

// Worker だけを作り直すときも、同じ用意で開く
function reuseReload() {
  const ticket = readTicket();
  if (reloadPass && ticket?.id === reloadPass.id) {
    pendingPrf = fromB64url(ticket.secret).buffer;
    pendingWrapped = reloadPass.wrapped;
  } else forgetReload();
}

// 開くたびに用意を作り直す。前の用意は、替わるまで残す（続けて再読み込みしても、何も求めずに戻れるように）。
// 解錠に失敗したら捨てる（onUnlockFailed）。解錠の画面が出た後は、再読み込みでも開かない
async function prepareReload() {
  if (!RESUME_ON) return;
  const secret = crypto.getRandomValues(new Uint8Array(32));
  const id = toB64url(crypto.getRandomValues(new Uint8Array(16)));
  const copy = secret.slice().buffer;
  const result = await requestOp("reload-wrap", { secret: copy }, [copy]);
  if (!result.ok || workerState !== "unlocked" || closed) return;
  holdReload({ id, secret: toB64url(secret), wrapped: result.wrapped });
}

// 開いた後と、戻る途中と、Worker が止まった後に預ける（どれも用意を持っている間）。
// 送りの位置も一緒に預ける（履歴に置く位置は 0.15 秒遅れ、ここで履歴を書き換えてもブラウザが捨てる）
window.addEventListener("pagehide", () => {
  if (!reloadPass) return;
  const target = swRegistration?.active ?? navigator.serviceWorker.controller; // 起動の途中は、まだ登録を読んでいない
  target?.postMessage({ type: "handoff-put", ...reloadPass, top: resuming ? resumeTop : Math.round(window.scrollY) });
});

function askHandoff(target, id) {
  return new Promise((resolve) => {
    const channel = new MessageChannel();
    const timer = setTimeout(() => resolve(null), HANDOFF_REPLY_MS);
    channel.port1.onmessage = (event) => {
      clearTimeout(timer);
      resolve(event.data?.wrapped ? event.data : null);
    };
    target.postMessage({ type: "handoff-take", id }, [channel.port2]);
  });
}

// 前の画面が預けた {id, secret, wrapped, top} を受け取る。無ければ null。乱数は、使わないときもここで消す
async function takeHandoff() {
  const ticket = readTicket();
  dropTicket();
  if (!RESUME_ON || !ticket) return null;
  if (performance.getEntriesByType("navigation")[0]?.type !== "reload") return null;
  try {
    const until = performance.now() + HANDOFF_WAIT_MS;
    while (performance.now() < until) {
      const registration = await navigator.serviceWorker.getRegistration();
      // この画面を出した Service Worker と、今動いている Service Worker（新しい版に替わる途中では違う）
      for (const target of new Set([navigator.serviceWorker.controller, registration?.active])) {
        const kept = target ? await askHandoff(target, ticket.id) : null;
        if (kept) return { ...ticket, wrapped: kept.wrapped, top: Number(kept.top) || 0 };
      }
      await new Promise((resolve) => setTimeout(resolve, 100));
    }
  } catch (error) {
    console.error("再読み込みの前の状態を受け取れません", error);
  }
  return null;
}

const RELOAD_TONE = "reload-tone"; // 出ている画面のタブの色の名前（秘密ではない）

function rememberTone(tone) {
  try {
    sessionStorage.setItem(RELOAD_TONE, tone);
  } catch {
    // 覚えられないタブでは、待つ間の絵がホームのものになる
  }
}

function lastTone() {
  try {
    const tone = sessionStorage.getItem(RELOAD_TONE);
    return TONES.has(tone) ? tone : "naruhodo";
  } catch {
    return "naruhodo";
  }
}

// 受け取ったもので開く。鍵の画面は見せず、開いていたタブの絵のまま待つ
function resumeWith(handed) {
  resuming = true;
  resumeTop = handed.top;
  holdReload(handed); // 開く前にまた再読み込みしても戻れるように
  pendingPrf = fromB64url(handed.secret).buffer;
  pendingWrapped = handed.wrapped;
  replaceScreen(`<!doctype html><html><head><title>投資の分析</title></head><body>
    <main class="screen" data-tone="${lastTone()}" data-section="resume">
      ${PLACE}
      <div class="sheet sheet--place">${openingBlock("更新しています")}<div class="part">${PROGRESS_LINE}</div></div>
    </main></body></html>`);
  if (workerState === "ready") sendUnlock();
  else pendingUnlock = true;
}
