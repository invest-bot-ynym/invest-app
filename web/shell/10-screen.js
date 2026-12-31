// 殻。画面の移動（リンク・フォーム）を横取りして Web Worker の中のアプリへ渡し、返ってきた HTML で画面を差し替える。
// 計画: docs/plans/2026-12-08-browser-runtime-p1.md Task 5。
// 画面の場所は URL のハッシュ（#/holdings?…）に持つ（再読み込みで置き場が 404 を返さないようにするため）。
// ⚠ 合言葉は殻のメモリだけが持つ。HTML・Worker への要求・ログには載せない（解錠の伝言にだけ入る）。
// ⚠ トークンと PRF の出力は、入力欄に打たれている間と Worker に送るまでだけ持ち、送ったらすぐ欄と変数を空にする
//   （P2 の計画 docs/plans/2026-12-09-browser-runtime-p2.md の Global Constraints「秘密の境界」・Task 9）。
const BUILD_ID = "__BUILD_ID__";
const BASE = new URL(`b/${BUILD_ID}/`, location.href).href;
const PARAMS = new URLSearchParams(location.search);
// ビルドが true / false に埋める。false の一式では ?test=1 を付けても試験の入口は働かない（P2 Task 6）
const TEST_HOOKS = __TEST_HOOKS__;
const TEST = TEST_HOOKS && PARAMS.get("test") === "1";
const MEASURE = PARAMS.get("measure") === "1";

const BOOT_TIMEOUT_MS = 120_000; // ふつうの起動と作る回
let snapshotTimeoutMs = 20_000; // 読み戻す回の準備の時間切れ（スナップショットの設計 4-5。試験のときだけ縮める）
// スナップショットの壊れ方を起こす口（試験のときだけ。worker.js の faults）。?snapfault=make:js-ref,restore:stall
let snapshotFaults = TEST ? (PARAMS.get("snapfault") || "").split(",").filter(Boolean) : [];
const MAX_REDIRECTS = 5;
let requestTimeoutMs = 60_000;

// IndexedDB（worker.js と同じデータベース。版も、版を上げるときの手順も同じにする）
const APP_DB = "app-state";
const APP_DB_VERSION = 4; // 3: personal をやめ、device と files を足した／4: market と prices を足した（P3。worker.js と同じ値）
const OLD_PERSONAL_STORE = "personal";
const MARKET_STORE = "market"; // 公開データと上書きの控え（Worker が読み書きする。殻は作るだけ）
const PRICES_STORE = "prices"; // 株価の DB（封じたバイト列。同上）
const DEVICE_STORE = "device"; // 鍵 "record"。殻が読むのは平文の欄（登録の有無・控えの通し番号と日時・パスキーの id）だけ
const DEVICE_KEY = "record";
const FILES_STORE = "files";
const FAILURES_STORE = "snapshot-failures"; // 鍵は識別子、値は続けて失敗した回数。スナップショットを消しても残す
const ACTIVE_LOCK = "personal-active"; // 個人データを開けるタブは 1 つだけ（判断 6）
const WRITE_TIMEOUT_MS = 300_000; // 書き込みは置き場②への送信を待つので、読むだけの要求より長く待つ
const PRF_INPUT_TEXT = "invest-dashboard/prf/v1";
const MAX_SNAPSHOT_FAILURES = 2;
const SNAPSHOT_CACHE = "snapshot-v1";
const SNAPSHOT_LOCK = "snapshot";
const GENERATION_HEADER = "x-snapshot-generation";

const STAGE_LABELS = {
  pyodide: "アプリを読み込んでいます",
  parts: "部品を用意しています",
  app: "アプリを用意しています",
  python: "アプリを組み立てています",
  "first-after-update": "更新の後の最初の起動は、少し時間がかかります",
  saving: "次から速く開けるように準備しています",
  restore: "前回の状態を読み戻しています",
  health: "読み戻した状態を確かめています",
};

const SNAPSHOT_LABELS = {
  none: "使っていない",
  saved: "保存した",
  "not-saved": "保存しなかった",
  restored: "読み戻した",
  failed: "読み戻しに失敗",
  disabled: "使えていない（続けて失敗）",
};

// ---- 状態 ----

let worker = null;
let workerSource = null; // worker.js の本文（作り直しのたびに取り直さない）
let workerState = "booting"; // "booting" | "ready" | "unlocked"（Worker が知らせた値に従う）
let passphrase = null; // 解錠に使った合言葉（Worker を作り直したときに自動で解錠するため。殻のメモリだけ）
let pendingUnlock = false; // 準備の前に送られた合言葉がある
let restartNote = null; // 作り直して解錠できたら出す知らせ
let requestSeq = 0;
const pending = new Map(); // id → {resolve, timer}
let navToken = 0; // 最後に始めた移動だけが画面に出る
let ignoreHash = null; // 殻自身がハッシュを書いたときの hashchange を読み飛ばす
let bootTimer = null;
let cspViolations = 0;
const marks = {};
const sent = []; // 試験用: 殻が Worker へ送った伝言の type（request は「request GET /path」。秘密は載せない）
const responses = []; // 試験用: 画面に出した応答の {target, status}
// @test-hooks-begin
const readyRoutes = []; // 試験用: Worker が準備できたときに知らせた経路（"pyodide"・"bridge"。Worker を作り直すたびに 1 つ）
// @test-hooks-end
let submitting = false; // フォームの送信を始めてから終わるまで（次の送信を受けない）
let measureEl = null;
let lastDiag = null;
let currentSnapshot = null; // いまの Worker に渡したスナップショットの方針（snapshotPolicy の戻り値）
let restoring = null; // 読み戻し中の {snapshot, generation}（時間切れ・落ちたときの片付けに使う）
let restoreTimer = null;
let restoreExpire = null; // 時間切れのときに呼ぶ処理（試験の入口 expireSnapshotTimeout が、時間を待たずに呼ぶ）
let lastSnapshot = null; // Worker が最後に知らせたスナップショットの状態（計測の表示と試験が読む）
let stalledGeneration = null; // 試験の入口 restore:stall で、本文を読み終えて止まった世代（試験が読む）

// P2: 個人データ
let ownerGen = null; // personal-active を取って device.owner_gen を進めた値（Worker に渡す）
let activeHeld = false;
let closed = false; // 別のタブに取り上げられた
let ignoreSteal = false; // 試験の入口: 取り上げられても Worker を止めない（止まらない Worker が書けないことの試験）
let deviceInfo = null; // {registered, repo, confirmed: {seq, saved_at} | null, passkey: {credentialId} | null, unsure}
let registerMode = false; // 解錠の画面を登録の形で出す（初めての端末・登録し直し）
let pendingRegister = null; // 準備の前に送られた登録の {repo, token, repo3, token3}（Worker に送ったらすぐ空にする）
let pendingPrf = null; // 準備の前に取ったパスキーの PRF の出力（同じ）。再読み込みから戻るときは、使い捨ての乱数
let pendingWrapped = null; // 再読み込みから戻るときの、包んだ鍵（37-resume.js。同じ）
let needUnlockScreen = false; // 合言葉を持たずに Worker を作り直した（準備ができたら解錠の画面を出す）
let saveState = null; // Worker が最後に知らせた保存の状態 {kind, saved_at}
let priceState = null; // Worker が最後に知らせた株価の状態 {kind, last}（P3）
let lastRefreshAt = 0; // 公開データ・上書き・株価の取り直しを Worker に頼んだ最後の時刻（前面に戻ったときの判断。判断 26）
const REFRESH_AFTER_MS = 30 * 60 * 1000;
let refreshAfterMs = REFRESH_AFTER_MS; // 試験のときだけ縮める
let haltedInfo = null; // Worker が最後に知らせた止めた状態
let queuedNote = null; // 次に画面を出した後に出す知らせ（確かめ中の決着など）
let lastWrite = null; // 書き込みの控え（入力を残す画面のため）{from, action, fields: [{label, value, file}], touched: [{name, value, checked}]}
let refill = null; // 「元の画面へ戻る」で、打った字を欄へ戻す控え（lastWrite）。次の画面を出したら捨てる
let opSeq = 0;
const opWaiters = new Map(); // op-result・export-result の id → resolve

const mark = (name) => {
  if (!(name in marks)) marks[name] = Math.round(performance.now());
  renderMeasure();
};

document.addEventListener("securitypolicyviolation", () => {
  cspViolations += 1;
  renderMeasure();
});

// ---- 画面の端の知らせ（殻だけが持つ部品）----

const overlay = document.createElement("div");
overlay.id = "shell-overlay";
overlay.className = "shell-overlay";
const noticeEl = document.createElement("div");
noticeEl.className = "shell-notice";
noticeEl.hidden = true;
noticeEl.setAttribute("role", "status");
const offlineEl = document.createElement("p");
offlineEl.className = "shell-offline";
offlineEl.hidden = true;
offlineEl.setAttribute("role", "status");
// 同じ識別子で続けて失敗し、スナップショットを作らなくなったときの 1 行（スナップショットの設計 4-5）
const snapshotEl = document.createElement("p");
snapshotEl.className = "shell-snapshot";
snapshotEl.hidden = true;
snapshotEl.setAttribute("role", "status");
snapshotEl.setAttribute("data-section", "snapshot_disabled");
// 個人データの保存の状態（P2。Global Constraints の文言。色だけで示さず記号を付ける）
const saveEl = document.createElement("p");
saveEl.className = "shell-save";
saveEl.hidden = true;
saveEl.setAttribute("role", "status");
saveEl.setAttribute("data-section", "save_status");
// 株価の状態（P3。Global Constraints の文言。保存の状態の下に並べる。色だけで示さず記号を付ける）
const priceEl = document.createElement("p");
priceEl.className = "shell-price";
priceEl.hidden = true;
priceEl.setAttribute("role", "status");
priceEl.setAttribute("data-section", "price_status");
overlay.append(noticeEl, saveEl, priceEl, offlineEl, snapshotEl);
document.body.append(overlay);
// 知らせの高さを CSS の変数に書く（shell.css の body の下の余白。CSSOM の書き込みは CSP の style-src に止められない）
new ResizeObserver(() => {
  document.documentElement.style.setProperty("--shell-overlay-height", `${overlay.offsetHeight}px`);
}).observe(overlay);

// 4 秒で見えなくする行（文字は DOM に残す）: 「済んだ」だけを伝えるものと、画面の中に同じ文を出す所があるもの（株価の状態）。
// 人の操作が要るもの・続いていることを、ここだけで伝えるときには使わない
const QUIET_AFTER_MS = 4000;
const quietTimers = new Map();
function showLine(el, text, { quiet = false } = {}) {
  clearTimeout(quietTimers.get(el));
  el.textContent = text;
  el.hidden = !text;
  el.classList.remove("is-quiet");
  if (quiet && text) quietTimers.set(el, setTimeout(() => el.classList.add("is-quiet"), QUIET_AFTER_MS));
}

function setNotice(text, buttons = []) {
  noticeEl.replaceChildren();
  const line = document.createElement("p");
  line.className = "shell-notice__text";
  const sym = document.createElement("span");
  sym.className = "sym";
  sym.setAttribute("aria-hidden", "true");
  sym.textContent = "!";
  const body = document.createElement("span");
  body.textContent = text;
  line.append(sym, body);
  noticeEl.append(line);
  for (const { label, onClick } of buttons) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "glass shell-notice__button";
    button.textContent = label;
    button.addEventListener("click", onClick);
    noticeEl.append(button);
  }
  noticeEl.hidden = false;
}

function clearNotice() {
  noticeEl.hidden = true;
  noticeEl.replaceChildren();
}

// 解錠の前に操作されたときの知らせ。Worker が止まっている間（worker が無い）は、
// 「アプリを再起動」などのボタンを出した知らせを消さない
function showNotReady() {
  if (worker === null) return;
  setNotice("準備中です。しばらくお待ちください");
}

// 今年でなければ年を付けた「M月D日」
const monthDay = (moment) =>
  `${moment.getFullYear() === new Date().getFullYear() ? "" : `${moment.getFullYear()}年`}${moment.getMonth() + 1}月${moment.getDate()}日`;

// ISO 8601 の日時を、この端末の時刻で「12月1日 18:00」にする（読めなければ "—"）
function formatTime(iso) {
  const moment = new Date(String(iso ?? ""));
  if (Number.isNaN(moment.getTime())) return "—";
  const two = (n) => String(n).padStart(2, "0");
  return `${monthDay(moment)} ${two(moment.getHours())}:${two(moment.getMinutes())}`;
}

// YYYY-MM-DD を「12月8日（火）」にする（読めなければそのまま）
function formatDay(day) {
  const moment = new Date(`${day}T00:00:00`);
  if (Number.isNaN(moment.getTime())) return String(day);
  return `${monthDay(moment)}（${"日月火水木金土"[moment.getDay()]}）`;
}

// 保存した版は、番号ではなく保存した時刻で言い分ける
const savedAt = (version) => (version ? formatTime(version.saved_at) : "—");

// 保存の状態の 1 行（Global Constraints の文言のとおり）
function saveStatusText(status) {
  switch (status.kind) {
    case "saved":
      return "✓ 保存済み";
    case "sending":
      return "↑ 送信中…";
    case "unsure":
      return "? 確かめ中（前回の書き込みが保存されたかを確かめています）";
    case "token":
      return "! トークンが無効です。登録し直してください";
    case "offline":
      return `? オフライン（見るだけ）。最新か確かめていません（${formatTime(status.saved_at)} に保存）`;
    case "halted":
      return ""; // 止めた画面が理由を示すので、状態の行は出さない
    default:
      return "";
  }
}

function setSaveStatus(status) {
  saveState = status;
  showLine(saveEl, status ? saveStatusText(status) : "", { quiet: status?.kind === "saved" });
  saveEl.dataset.kind = status ? status.kind : "";
  fillSaveSlot();
}

// 保存の状態を、「保存と端末」の中にも出す（画面を描いた後に状態が届くこともあるので、届くたびに埋める）
function fillSaveSlot() {
  const slot = document.querySelector('main [data-section="storage_save"]');
  if (!slot) return;
  slot.textContent = saveState ? saveStatusText(saveState) : "";
  slot.hidden = !saveState;
}

// 株価の状態の 1 行（ok は何も出さない）。last は前回の取引日（YYYY-MM-DD）か null
function priceStatusText(status) {
  switch (status?.kind) {
    case "fetching":
      return "↻ 株価を取得中…";
    case "failed":
      return status.last ? `! 株価を取得できていません（前回: ${formatDay(status.last)}の取引日）` : "! 株価を取得できていません";
    case "no-key":
      return "? 株価の API キーが未登録か、違います";
    case "daily-cap":
      return "! 本日の取得の上限に達しました";
    default:
      return "";
  }
}

function setPriceStatus(status) {
  priceState = status;
  showLine(priceEl, priceStatusText(status), { quiet: true });
  priceEl.dataset.kind = status ? status.kind : "";
  fillPriceSlot();
}

// 株価の状態を、画面の中の決まった所（ホームの「判定待ち」・詳細の「合図」・システム）にも出す。
// 浮いた札のままにすると、ゲージや送信のボタンに重なり続けるため、続いている状態はこちらで読む
function fillPriceSlot() {
  const text = priceStatusText(priceState);
  for (const slot of document.querySelectorAll("main [data-price-slot]")) {
    slot.textContent = text;
    slot.hidden = !text;
  }
}

// その欄が、画面を出したときから変わっているか（打った・選んだ）
function isTouched(control) {
  if (control instanceof HTMLInputElement) {
    if (control.type === "file") return (control.files?.length ?? 0) > 0;
    if (control.type === "checkbox" || control.type === "radio") return control.checked !== control.defaultChecked;
    return control.type !== "hidden" && control.type !== "submit" && control.value !== control.defaultValue;
  }
  if (control instanceof HTMLTextAreaElement) return control.value !== control.defaultValue;
  if (control instanceof HTMLSelectElement) return [...control.options].some((option) => option.selected !== option.defaultSelected);
  return false;
}

// 入力の途中か（今の画面のフォームに打った文字・選んだファイル・変えた選択がある、または書き込みを送っている最中）。
// 途中なら、公開データが替わっても画面を取り直さない（打った文字を消さないため）
function inputInProgress() {
  if (submitting || pending.size > 0) return true;
  if (document.querySelector('[data-section="keep_input"]')) return true; // 保存できなかった入力を残している画面。取り直すと消える
  return [...document.querySelectorAll("main input, main textarea, main select")].some(isTouched);
}

// オフライン用の保存の状態（画面の端の小さな 1 行）。null で消す
function setOffline(text) {
  showLine(offlineEl, text ?? "", { quiet: text === OFFLINE_READY });
}

// ---- ?measure=1 の計測の表示 ----

function renderMeasure() {
  if (!MEASURE) return;
  if (!measureEl) {
    measureEl = document.createElement("div");
    measureEl.className = "shell-measure";
    measureEl.setAttribute("data-section", "measure");
    overlay.append(measureEl);
  }
  const own = location.origin;
  const pageOffsite = performance
    .getEntriesByType("resource")
    .filter((entry) => {
      try {
        return new URL(entry.name).origin !== own;
      } catch (error) {
        return true;
      }
    }).length;
  const rows = [
    ["合言葉の欄が出た", marks.form],
    ["準備ができた", marks.ready],
    ["解錠した", marks.unlocked],
    ["ホームが出た", marks.home],
    ["最後の移動: 文字が出るまで", marks.moveWords],
    ["最後の移動: 点くまで", marks.moveLit],
  ].map(([label, value]) => `${label}: ${value === undefined ? "—" : `${(value / 1000).toFixed(2)} 秒`}`);
  if (lastSnapshot) {
    const detail = [...(lastSnapshot.blockers || []), lastSnapshot.reason].filter(Boolean).join("・");
    rows.push(`速い起動: ${SNAPSHOT_LABELS[lastSnapshot.status] ?? lastSnapshot.status}${detail ? `（${detail}）` : ""}`);
  }
  rows.push(`外への通信（ページ）: ${pageOffsite} 件・CSP 違反: ${cspViolations} 件`);
  rows.push(
    lastDiag
      ? `外への通信（Worker）: ${lastDiag.offsite} 件・CSP 違反: ${lastDiag.violations} 件`
      : "外への通信（Worker）: —",
  );
  measureEl.replaceChildren(
    ...rows.map((text) => {
      const p = document.createElement("p");
      p.textContent = text;
      return p;
    }),
  );
}

// ---- 取り除き（画面に差し込む HTML）----

const URL_ATTRS = ["href", "src", "srcset", "action", "formaction", "poster", "data", "background", "xlink:href"];

// 残してよい要素。画面の HTML はテンプレート（src/templates）と src/charts/svg.py の SVG だけが作るので、
// そこで使う要素だけにする（tests/test_static_js.py が、テンプレートの要素がすべてここにあることを照らす）。
// meta（refresh で外へ移る）・base・iframe・object・embed・link・style・template・video・svg の animate／set／use
// などは、ここに無いので中身ごと取り除く。SVG の要素名は大文字小文字を区別する（localName のまま比べる）
const ALLOWED_ELEMENTS = new Set([
  "a", "article", "b", "button", "dd", "details", "div", "dl", "dt", "em", "fieldset", "form",
  "h1", "h2", "h3", "h4", "header", "i", "input", "label", "legend", "li", "main", "nav", "ol",
  "option", "p", "section", "select", "small", "span", "summary", "table", "tbody", "td", "textarea",
  "th", "thead", "tr", "ul",
  "svg", "title", "desc", "rect", "line", "polyline", "polygon", "circle", "text",
]);

// 値に関わらず取り除く属性。style は CSP（style-src 'self'）が止めるが url() で通信しうるので先に外す
// （テンプレートは style 属性を使わない＝tests/test_templates_no_inline_style.py）。
// ping・lowsrc・dynsrc は外への要求を出しうる、srcdoc は文書を丸ごと埋め込む
const DROP_ATTRS = new Set(["style", "ping", "lowsrc", "dynsrc", "srcdoc"]);

function isOwnOrigin(value) {
  try {
    const url = new URL(value, location.href);
    return (url.protocol === "http:" || url.protocol === "https:") && url.origin === location.origin;
  } catch (error) {
    return false;
  }
}

// スマホの AI のアプリを開く intent: のリンクで開いてよいアプリ。
// src/ai/services.py の _APP_PACKAGES の値と同じ集合にする（tests/test_static_js.py が照らす）
const INTENT_PACKAGES = new Set(["com.openai.chatgpt"]);
const INTENT_FIELDS = ["scheme", "package", "S.browser_fallback_url"];

// intent://<host><path>#Intent;scheme=https;package=<許可のアプリ>;S.browser_fallback_url=<https の URL>;end の形だけ通す。
// 項目は 3 つだけで、それぞれ 1 回ずつ（別の動作を差し込める項目を許さない）
function isAllowedIntent(value) {
  const match = /^intent:\/\/[A-Za-z0-9.-]+(?:\/[^#\s]*)?#Intent;(.+);end$/.exec(value);
  if (!match) return false;
  const fields = new Map();
  for (const part of match[1].split(";")) {
    const eq = part.indexOf("=");
    if (eq <= 0) return false;
    const key = part.slice(0, eq);
    if (!INTENT_FIELDS.includes(key) || fields.has(key)) return false;
    fields.set(key, part.slice(eq + 1));
  }
  if (fields.size !== INTENT_FIELDS.length) return false;
  if (fields.get("scheme") !== "https") return false;
  if (!INTENT_PACKAGES.has(fields.get("package"))) return false;
  try {
    return new URL(decodeURIComponent(fields.get("S.browser_fallback_url"))).protocol === "https:";
  } catch (error) {
    return false;
  }
}

// body の中の ALLOWED_ELEMENTS に無い要素（script を含む）を中身ごと取り除き、
// すべての on… 属性と DROP_ATTRS を取り除き、URL を持つ属性は自分のオリジンを指すものだけ残す。
// 例外は <a> の href だけで、https: で target="_blank" のものは外を指してよい。
// 同じく target="_blank" の <a> の intent: は、isAllowedIntent を通るものだけ残す。
// srcset は候補が 1 つでも外を指せば属性ごと取り除く。head は画面に差し込まない（title の文字だけ使う）。
// CSP はこの取り除きが漏れたときの 2 段目
export function sanitize(doc) {
  for (const script of [...doc.querySelectorAll("script")]) script.remove();
  // head と body 自身は画面に差し込まないが、取り除いた文書をほかで使っても安全なように消しておく
  for (const element of [...(doc.head?.children ?? [])]) if (element.localName !== "title") element.remove();
  const body = doc.body;
  if (!body) return;
  for (const attribute of [...body.attributes]) body.removeAttribute(attribute.name);
  for (const element of [...body.querySelectorAll("*")]) {
    if (!body.contains(element)) continue; // 先に祖先ごと取り除いた
    if (!ALLOWED_ELEMENTS.has(element.localName)) {
      element.remove();
      continue;
    }
    for (const attribute of [...element.attributes]) {
      const name = attribute.name.toLowerCase();
      if (name.startsWith("on") || DROP_ATTRS.has(name)) {
        element.removeAttribute(attribute.name);
        continue;
      }
      if (!URL_ATTRS.includes(name)) continue;
      const value = attribute.value;
      if (name === "srcset") {
        const candidates = value.split(",").map((part) => part.trim().split(/\s+/)[0]).filter(Boolean);
        if (candidates.some((candidate) => !isOwnOrigin(candidate))) element.removeAttribute(attribute.name);
        continue;
      }
      if (isOwnOrigin(value)) continue;
      const blankAnchor =
        name === "href" && element.localName === "a" && element.getAttribute("target") === "_blank";
      if (blankAnchor && /^intent:/i.test(value.trim())) {
        if (!isAllowedIntent(value)) element.removeAttribute(attribute.name);
        continue;
      }
      const externalLink =
        blankAnchor &&
        (() => {
          try {
            return new URL(value, location.href).protocol === "https:";
          } catch (error) {
            return false;
          }
        })();
      if (!externalLink) element.removeAttribute(attribute.name);
    }
  }
}

// ---- 画面の差し替え ----

// 今の画面の主役の HTML（取り除きの後・場面を載せる前の形）。同じ画面の取り直しで、主役が変わっていないかを比べる
let heroSource = null;

// 画面を差し替える。どの画面もここを通るので、場面の片付けと載せ直し（35-scene.js）もここで行う。
// keepHero（同じ画面の取り直しのときだけ真）: 主役の HTML が前と同じなら、今の主役の要素と描く面を新しい画面へ移し、場面を捨てない
function replaceScreen(html, { keepHero = false } = {}) {
  const doc = new DOMParser().parseFromString(html, "text/html");
  sanitize(doc);
  document.title = doc.title || document.title;
  const source = doc.body?.querySelector(HERO)?.outerHTML ?? null;
  const kept = keepHero && source !== null && source === heroSource ? sceneNodes() : null;
  if (!kept) sceneDrop();
  heroSource = source;
  const nodes = [...doc.body.childNodes].map((node) => document.importNode(node, true));
  for (const link of nodes.flatMap((node) => (node.querySelectorAll ? [...node.querySelectorAll('a[target="_blank"]')] : []))) {
    link.setAttribute("rel", "noopener noreferrer");
  }
  for (const node of nodes) if (node.matches?.('a[target="_blank"]')) node.setAttribute("rel", "noopener noreferrer");
  if (!/Android/i.test(navigator.userAgent)) nodes.forEach(plainIntents);
  // prepend(...nodes) は子が多いと引数の展開でスタックが溢れる（chaos-tester の 5 MB の例）ので、断片にまとめて 1 回で足す
  const fragment = document.createDocumentFragment();
  for (const node of nodes) fragment.append(node);
  if (kept) fragment.querySelector(HERO).replaceWith(...kept);
  for (const child of [...document.body.children]) if (child !== overlay) child.remove();
  document.body.prepend(fragment);
  fillPriceSlot();
  fillSaveSlot();
  window.scrollTo(0, 0);
  sceneShown({ kept: kept !== null });
}

// intent: は Android の Chrome だけが開ける。ほかの端末では、同じ行をブラウザで開く URL に替える（取り除きを通った物だけが来る）
function plainIntents(node) {
  for (const link of node.querySelectorAll?.('a[href^="intent:"]') ?? []) {
    const url = /;S\.browser_fallback_url=([^;]+);/.exec(link.getAttribute("href"));
    if (url) link.setAttribute("href", decodeURIComponent(url[1]));
  }
}

function esc(text) {
  return text.replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
}

function messageLines(messages) {
  return messages.length
    ? `<div class="unlock__status" data-section="unlock_status">${messages
        .map(
          (m) =>
            `<p class="unlock__message" data-section="unlock_message"><span class="sym" aria-hidden="true">!</span><span>${esc(m)}</span></p>`,
        )
        .join("")}</div>`
    : "";
}

const lockPage = (main) => `<!doctype html><html><head><title>解錠 — 投資の分析</title></head><body>${main}</body></html>`;
const PROGRESS_LINE = `<p class="unlock__say" data-section="boot_progress" role="status"></p>`;

// ---- 殻が組み立てる画面の部品（src/templates/macros/parts.html と同じクラス。docs/design/2026-12-25-p4-parts.md）----

const PLACE = `<div class="place" aria-hidden="true"></div>`; // タブの場面の絵（parts.css）
const iconMark = (name) => (name ? `<i class="icon icon--${name}" aria-hidden="true"></i>` : "");
const actInner = (label, line, iconName) =>
  `${iconMark(iconName)}<span class="act__text">${esc(label)}${line ? `<small>${esc(line)}</small>` : ""}</span>`;

// 押せる板（その場で何かする）。line は押すと何が起きるか
const actButton = (label, { action, line = "", iconName = "", disabled = false }) =>
  `<button class="act" type="button" data-shell-action="${action}"${disabled ? " disabled" : ""}>${actInner(label, line, iconName)}</button>`;

// 押せる板（ほかの画面へ行く）
const actLink = (label, href, { iconName = "", section = "" } = {}) =>
  `<a class="act" href="${esc(href)}"${section ? ` data-section="${section}"` : ""}>${actInner(label, "", iconName)}${iconMark("next")}</a>`;

// 画面の題と 1 文
const openingBlock = (title, line = "") =>
  `<div class="opening" data-section="opening"><h1>${esc(title)}</h1>${line ? `<p>${esc(line)}</p>` : ""}</div>`;

// 名前と値の表。rows は [名前, 値, data-section]
const factRows = (rows) =>
  rows.length
    ? `<dl class="facts">${rows
        .map(([name, value, section]) => `<div data-section="${section}"><dt>${esc(name)}</dt><dd>${esc(value)}</dd></div>`)
        .join("")}</dl>`
    : "";

// 合言葉の画面（docs/design/2026-12-23-p4-gauge.md の 3-1）。上に消えたゲージ、下に欄とボタン。
// 進み具合の行は、文が出ても下の要素が動かないよう、いつも同じ高さを取る（unlock.css）
function phrasePage({ messages, extra }) {
  return lockPage(`
    <main class="screen" data-tone="naruhodo" data-section="unlock">
      <section class="hero hero--unlock" data-scene="gauge" data-view="dark" data-play="none">
        <h1 class="hero__head">解錠</h1>
        <form class="unlock unlock__form" method="post" action="/unlock" data-shell-unlock data-mode="unlock" novalidate>
          <label for="passphrase"><span class="keep">合言葉を</span><span class="keep">入れてください</span></label>
          <input id="passphrase" name="passphrase" type="password" autocomplete="current-password" autocapitalize="off" spellcheck="false" enterkeyhint="go" />
          ${messageLines(messages)}
          ${PROGRESS_LINE}
          <button class="more unlock__go" type="submit">開く</button>
        </form>
        ${extra}
      </section>
    </main>`);
}

// 登録・確かめ・止めた画面の枠（場面の絵の上に、題と中身。文字を打つ画面なので、描画は動かさない）。
// progress=false: 先へ進めない画面（端末の記録を開けない）では、起動の進み具合を出さない
function unlockFrame({ title, line = "", messages = [], body, section = "unlock", progress = true }) {
  return lockPage(`
    <main class="screen lock" data-tone="naruhodo" data-section="${section}">
      ${PLACE}
      <div class="sheet sheet--place">
        ${openingBlock(title, line)}
        <div class="part">
          ${messageLines(messages)}
          ${body}
          ${progress ? PROGRESS_LINE : ""}
        </div>
      </div>
    </main>`);
}

const field = (id, label, { type = "password", autocomplete = "off", value = "", hint = "" } = {}) => `
        <div class="write">
          <label for="${id}">${esc(label)}</label>
          <div class="write__box"><input id="${id}" name="${id}" type="${type}" autocomplete="${autocomplete}" spellcheck="false" value="${esc(value)}" /></div>
          ${hint ? `<p class="write__help">${esc(hint)}</p>` : ""}
        </div>`;

// 合言葉の画面。登録済みの端末は合言葉（とパスキー）、初めての端末・登録し直しはリポジトリとトークンも聞く（Task 9）
function renderUnlock(messages = [], { offerReregister = false } = {}) {
  const register = registerMode || !(deviceInfo && deviceInfo.registered);
  unlockReset();
  if (register) {
    const body = `
      <form class="unlock__form" method="post" action="/unlock" data-shell-unlock data-mode="register" novalidate>
        ${field("repo", "あなたのデータの置き場", { type: "text", value: deviceInfo ? deviceInfo.repo : "", hint: "owner/name の形で入れます" })}
        ${field("token", "データの置き場のトークン")}
        ${field("repo3", "候補の株価の置き場", { type: "text", value: deviceInfo ? deviceInfo.pricesRepo : "", hint: "無くても開けます。候補の比較に使います" })}
        ${field("token3", "株価の置き場のトークン")}
        ${field("passphrase", "合言葉", { autocomplete: "current-password" })}
        <button class="main unlock__go" type="submit">登録して開く</button>
      </form>
      ${deviceInfo && deviceInfo.registered ? `<div class="acts">${actButton("登録し直すのをやめる", { action: "cancel-register", iconName: "undo" })}</div>` : ""}`;
    replaceScreen(unlockFrame({ title: "この端末の登録", line: "置き場とトークンを、この端末に覚えさせます", messages, body }));
  } else {
    const passkey = deviceInfo.passkey && "PublicKeyCredential" in window;
    const extra = `
        <div class="unlock__other">
          ${passkey ? `<button class="glass unlock__alt" type="button" data-shell-action="passkey-unlock">指紋で開く</button>` : ""}
          ${offerReregister ? `<button class="glass unlock__alt" type="button" data-shell-action="reregister">この端末を登録し直す</button>` : ""}
          ${deviceInfo.confirmed ? `<p class="unlock__version" data-section="confirmed_version">${esc(formatTime(deviceInfo.confirmed.saved_at))} に保存したもの</p>` : ""}
        </div>`;
    replaceScreen(phrasePage({ messages, extra }));
  }
  // 指紋で開ける端末では、開いてすぐ指紋の確認が出る。文字の盤まで出さない
  const byFinger = !register && deviceInfo.passkey && !messages.length;
  if (!byFinger) (document.querySelector(register ? "#repo" : "#passphrase") || document.querySelector("#passphrase"))?.focus();
  mark("form");
}

// 題と文と操作だけの画面（確認・止めた状態・別のタブ など）。facts は factRows の行。primary は 1 画面に 1 つまで
function renderPanel({ title, lines = [], facts = [], messages = [], buttons = [], section, progress = true }) {
  const text = `<div data-section="${section}_text">${lines.map((line) => `<p class="part__line">${esc(line)}</p>`).join("")}</div>`;
  const actions = buttons
    .map(({ label, action, primary = false, line = "", iconName = "" }) =>
      primary
        ? `<button class="main" type="button" data-shell-action="${action}">${esc(label)}</button>`
        : actButton(label, { action, line, iconName }),
    )
    .join("");
  const body = `${text}${factRows(facts)}<div class="acts">${actions}</div>`;
  replaceScreen(unlockFrame({ title, messages, body, section, progress }));
}

function setProgress(text) {
  const el = document.querySelector('[data-section="boot_progress"]');
  if (el) el.textContent = text;
}

function setUnlockBusy(busy) {
  const form = document.querySelector("[data-shell-unlock]");
  if (!form) return;
  form.classList.toggle("is-busy", busy); // 合言葉の画面では、欄を薄くしてボタンを隠し、区画が点いていくのを見せる
  for (const control of form.querySelectorAll("input, button")) control.disabled = busy;
  if (busy) unlockStarted();
}

// ---- 解錠の進み具合（docs/design/2026-12-25-p4-app.md の 5-5）----

// 段が始まったときに光っている区画の数。終わったと分かった段だけを光らせるので、段の始まりには前の段までの数を置く。
// 通らない段は、次の段が始まった時点で済んだものとして数える
const STAGE_CELLS = {
  pyodide: 0,
  restore: 1,
  parts: 2,
  app: 3,
  health: 4,
  python: 4,
  "first-after-update": 4,
  saving: 5,
  ready: 6,
  "vault-open": 7,
  "prices-open": 8,
  unlocked: 9,
  home: 10,
};
let cellsReached = 0; // 今の起動で済んだ段の、光る数。減らさない
let unlockSent = false; // 合言葉（か指紋）を送った。送るまでは、打った数だけをほのかに点ける

function unlockStage(name) {
  const cells = STAGE_CELLS[name];
  if (cells === undefined || cells <= cellsReached) return;
  cellsReached = cells;
  showCells();
}

// 合言葉の画面を出し直した（合言葉が違った など）。送る前に戻り、済んだ段は「準備ができた」までにする
function unlockReset() {
  unlockSent = false;
  cellsReached = Math.min(cellsReached, STAGE_CELLS.ready);
}

function unlockStarted() {
  unlockSent = true;
  showCells();
}

// 今の場面へ渡す。場面がまだ無ければ、載ったときに 35-scene.js が呼ぶ
function showCells() {
  if (!document.querySelector(".hero--unlock")) return;
  if (unlockSent) sceneHandle()?.progress(cellsReached / 10);
  else sceneHandle()?.typed(document.querySelector("#passphrase")?.value.length ?? 0);
}

document.addEventListener("input", (event) => {
  if (event.target instanceof HTMLInputElement && event.target.id === "passphrase") showCells();
});
