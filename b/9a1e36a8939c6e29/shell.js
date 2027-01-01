// 殻。画面の移動（リンク・フォーム）を横取りして Web Worker の中のアプリへ渡し、返ってきた HTML で画面を差し替える。
// 計画: docs/plans/2026-12-08-browser-runtime-p1.md Task 5。
// 画面の場所は URL のハッシュ（#/holdings?…）に持つ（再読み込みで置き場が 404 を返さないようにするため）。
// ⚠ 合言葉は殻のメモリだけが持つ。HTML・Worker への要求・ログには載せない（解錠の伝言にだけ入る）。
// ⚠ トークンと PRF の出力は、入力欄に打たれている間と Worker に送るまでだけ持ち、送ったらすぐ欄と変数を空にする
//   （P2 の計画 docs/plans/2026-12-09-browser-runtime-p2.md の Global Constraints「秘密の境界」・Task 9）。
const BUILD_ID = "9a1e36a8939c6e29";
const BASE = new URL(`b/${BUILD_ID}/`, location.href).href;
const PARAMS = new URLSearchParams(location.search);
// ビルドが true / false に埋める。false の一式では ?test=1 を付けても試験の入口は働かない（P2 Task 6）
const TEST_HOOKS = false;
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

// ---- Worker ----

function post(message, transfer) {
  sent.push(message.type === "request" ? `request ${message.method} ${message.target}` : message.type);
  worker.postMessage(message, transfer || []);
}

// ---- スナップショット（失敗の数え方・片付け・作り直しの判断は殻が持つ。保存と読み戻しは Worker）----

function openAppState() {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open(APP_DB, APP_DB_VERSION);
    request.onupgradeneeded = () => {
      // worker.js の upgradeAppState と同じ手順（P1 の personal は架空データだけなので消す。判断 6）
      const db = request.result;
      if (db.objectStoreNames.contains(OLD_PERSONAL_STORE)) db.deleteObjectStore(OLD_PERSONAL_STORE);
      for (const name of [FAILURES_STORE, DEVICE_STORE, FILES_STORE, MARKET_STORE, PRICES_STORE]) {
        if (!db.objectStoreNames.contains(name)) db.createObjectStore(name);
      }
    };
    request.onsuccess = () => {
      const db = request.result;
      db.onversionchange = () => db.close();
      resolve(db);
    };
    request.onerror = () => reject(request.error);
  });
}

// 端末の記録の平文の欄だけを読む（トークンの暗号文・包んだ鍵は読み出さない）
async function readDeviceInfo() {
  const db = await openAppState();
  try {
    const record = await new Promise((resolve, reject) => {
      const request = db.transaction(DEVICE_STORE, "readonly").objectStore(DEVICE_STORE).get(DEVICE_KEY);
      request.onsuccess = () => resolve(request.result ?? null);
      request.onerror = () => reject(request.error);
    });
    const registered = Boolean(record && record.repo && record.tokens_sealed);
    return {
      registered,
      repo: record && typeof record.repo === "string" ? record.repo : "",
      pricesRepo: record && typeof record.prices_repo === "string" ? record.prices_repo : "", // 置き場③（秘密ではない。登録し直しの欄に戻す）
      confirmed: record && record.confirmed ? { seq: record.confirmed.seq, saved_at: record.confirmed.saved_at } : null,
      passkey: record && record.passkey ? { credentialId: String(record.passkey.credential_id) } : null,
      unsure: record && record.unsure ? { label: String(record.unsure.label || "") } : null,
    };
  } finally {
    db.close();
  }
}

// personal-active を取ったタブが、1 つのトランザクションで device.owner_gen を 1 増やし、その値を覚える（判断 6）
async function bumpOwnerGen() {
  const db = await openAppState();
  try {
    return await new Promise((resolve, reject) => {
      const tx = db.transaction(DEVICE_STORE, "readwrite");
      const store = tx.objectStore(DEVICE_STORE);
      let next = 0;
      const get = store.get(DEVICE_KEY);
      get.onsuccess = () => {
        // 記録がオブジェクトでなければ（壊れた記録）、中身を引き継がない。文字列を広げると 1 字ずつの欄が混ざる
        const found = get.result;
        const record = found !== null && typeof found === "object" && !Array.isArray(found) ? found : {};
        next = (Number(record.owner_gen) || 0) + 1;
        store.put({ ...record, owner_gen: next }, DEVICE_KEY);
      };
      tx.oncomplete = () => resolve(next);
      tx.onabort = () => reject(tx.error || new Error("持ち主の世代を書けません"));
    });
  } finally {
    db.close();
  }
}

// personal-active を取る（取れなければ null）。取ったらタブを閉じるまで持つ。取り上げられたら onStolen
function acquireActive(steal) {
  return new Promise((resolve, reject) => {
    navigator.locks
      .request(ACTIVE_LOCK, steal ? { steal: true } : { ifAvailable: true }, async (lock) => {
        if (!lock) {
          resolve(null);
          return;
        }
        try {
          ownerGen = await bumpOwnerGen();
        } catch (error) {
          reject(error);
          return;
        }
        activeHeld = true;
        resolve(ownerGen);
        await new Promise(() => {}); // タブを閉じるまで離さない
      })
      .catch((error) => {
        if (activeHeld) onStolen();
        else reject(error);
      });
  });
}

// snapshot-failures の 1 つの識別子を読む・書く。update は今の回数を受けて次の回数（null で消す）を返す
async function failures(identifier, update = null) {
  const db = await openAppState();
  try {
    return await new Promise((resolve, reject) => {
      const tx = db.transaction(FAILURES_STORE, update ? "readwrite" : "readonly");
      const store = tx.objectStore(FAILURES_STORE);
      let count = 0;
      const request = store.get(identifier);
      request.onsuccess = () => {
        count = Number(request.result) || 0;
        if (!update) return;
        const next = update(count);
        if (next === null) store.delete(identifier);
        else store.put(next, identifier);
        count = next ?? 0;
      };
      tx.oncomplete = () => resolve(count);
      tx.onerror = () => reject(tx.error);
      tx.onabort = () => reject(tx.error || new Error("取り消された"));
    });
  } finally {
    db.close();
  }
}

// いまの一式の snapshot.json と失敗の回数から、Worker に渡す方針を決める。スナップショットなしの一式は null
async function snapshotPolicy(noRestore) {
  let info;
  try {
    // snapshot.json は build_id が同じでも build_seq が変わりうる（同じ中身の作り直し）。HTTP キャッシュの古い版を
    // 読まないように、毎回問い合わせ直す（Service Worker の制御の下では、その版のキャッシュから返る）
    const response = await fetch(`${BASE}snapshot.json`, { cache: "no-cache" });
    if (!response.ok) return null;
    info = await response.json();
  } catch (error) {
    return null;
  }
  if (
    !info ||
    !/^[0-9a-f]{64}$/.test(String(info.identifier)) ||
    !Number.isInteger(info.build_seq) ||
    !Array.isArray(info.health_paths)
  ) {
    return null;
  }
  let count = 0;
  try {
    count = await failures(info.identifier);
  } catch (error) {
    console.error("失敗の記録を読めません", error);
  }
  const usable = count < MAX_SNAPSHOT_FAILURES;
  return {
    identifier: info.identifier,
    buildSeq: info.build_seq,
    healthPaths: info.health_paths.map(String),
    restore: usable && !noRestore,
    make: usable,
    disabled: !usable,
  };
}

function snapshotKeyOf(snapshot) {
  return new URL(`/snapshot/${snapshot.buildSeq}-${snapshot.identifier}.bin`, BASE).href;
}

// 読み戻しに失敗した（Worker の知らせ・時間切れ・落ちた）。Worker を終了し、読んだ世代の保存だけを消し、
// 失敗を 1 つ数えて、新しい Worker でふつうに起動する（スナップショットの設計 4-4・4-5）。
// 打ち終えた合言葉は持ったまま、新しい Worker の「準備ができた」の後に 1 度だけ渡す
async function onSnapshotFailed(snapshot, generation, reason) {
  console.error(`スナップショットの読み戻しに失敗: ${reason}`);
  stopWorker();
  workerState = "booting";
  pendingUnlock = pendingUnlock || passphrase !== null;
  lastSnapshot = { status: "failed", reason };
  renderMeasure();
  try {
    await navigator.locks.request(SNAPSHOT_LOCK, async () => {
      const cache = await caches.open(SNAPSHOT_CACHE);
      const key = snapshotKeyOf(snapshot);
      const hit = await cache.match(key);
      // 同じ一式の別のタブが作り直した新しい保存は消さない
      if (hit && hit.headers.get(GENERATION_HEADER) === String(generation)) await cache.delete(key);
    });
  } catch (error) {
    console.error("失敗した保存を片付けられません", error);
  }
  try {
    await failures(snapshot.identifier, (count) => count + 1);
  } catch (error) {
    console.error("失敗を記録できません", error);
  }
  startWorker({ noRestore: true });
}

async function startWorker({ noRestore = false } = {}) {
  if (workerSource === null) {
    try {
      const response = await fetch(`${BASE}worker.js`);
      if (response.status === 404) {
        setNotice("新しいアプリがあります。再読み込みしてください", [{ label: "再読み込み", onClick: () => location.reload() }]);
        return;
      }
      workerSource = await response.text();
    } catch (error) {
      setNotice("通信できません", [{ label: "再試行", onClick: () => restartWorker() }]);
      return;
    }
  }
  workerState = "booting";
  const snapshot = await snapshotPolicy(noRestore);
  if (worker !== null) return; // 方針を決める間に、別の経路で Worker が作られた
  cellsReached = 0; // 解錠の進み具合を、新しい Worker の段から数え直す
  showCells();
  currentSnapshot = snapshot;
  snapshotEl.textContent = "速い起動を使えていない";
  snapshotEl.hidden = !(snapshot && snapshot.disabled);
  if (snapshot && snapshot.disabled) lastSnapshot = { status: "disabled" };
  const blobUrl = URL.createObjectURL(new Blob([workerSource], { type: "text/javascript" }));
  const created = new Worker(blobUrl, { type: "module" });
  worker = created;
  created.addEventListener("message", (event) => onWorkerMessage(created, event.data));
  created.addEventListener("error", (event) => {
    if (created !== worker) return;
    if (restoring) onSnapshotFailed(restoring.snapshot, restoring.generation, "crash");
    else onWorkerDown(`Worker のエラー: ${event.message || ""}`);
  });
  created.addEventListener("messageerror", () => {
    if (created !== worker) return;
    // 読み戻しの途中なら、落ちたときと同じ戻り道（世代の片付け・失敗の記録・ふつうの起動）に入る
    if (restoring) onSnapshotFailed(restoring.snapshot, restoring.generation, "messageerror");
    else onWorkerDown("Worker の伝言を読めません");
  });
  const { disabled: _disabled, ...bootSnapshot } = snapshot ?? {};
  const testBoot = TEST ? { faults: snapshotFaults } : {};
  post({
    type: "boot",
    base: BASE,
    test: TEST,
    snapshot: snapshot ? bootSnapshot : null,
    ...testBoot,
  });
  clearTimeout(bootTimer);
  bootTimer = setTimeout(() => {
    if (created === worker && workerState === "booting") onWorkerDown("起動に時間がかかっています");
  }, BOOT_TIMEOUT_MS);
}

function stopWorker() {
  clearTimeout(bootTimer);
  clearTimeout(restoreTimer);
  restoring = null;
  if (worker) worker.terminate();
  worker = null;
  setPriceStatus(null); // 新しい Worker が知らせ直す（古い状態を残さない）
  for (const [, entry] of pending) {
    clearTimeout(entry.timer);
    entry.resolve(null);
  }
  pending.clear();
}

// Worker が止まった・落ちた。「アプリを再起動」を出す（手動）
function onWorkerDown(reason) {
  console.error(reason);
  stopWorker();
  workerState = "booting";
  pendingUnlock = false;
  setNotice("アプリが止まりました", [{ label: "アプリを再起動", onClick: () => restartWorker() }]);
}

// 新しい Worker で起動し直す。合言葉か、まだ送っていない指紋の確認か、再読み込みの用意（37-resume.js）を持っていれば、
// 準備ができたら自動で解錠する（どれも無ければ、解錠の画面を出す。もう出ていれば、打った文字を残してそのままにする）
function restartWorker(note = null) {
  if (closed) return;
  stopWorker();
  workerState = "booting";
  restartNote = note;
  if (passphrase === null && pendingPrf === null) reuseReload();
  pendingUnlock = passphrase !== null || pendingPrf !== null;
  needUnlockScreen =
    !pendingUnlock && ownerGen !== null && deviceInfo !== null && !document.querySelector("[data-shell-unlock]");
  if (!pendingUnlock) clearNotice();
  else setNotice("再起動しています。しばらくお待ちください");
  startWorker();
}

// 解錠の伝言を送る。登録のトークンとパスキーの PRF の出力は、送ったらすぐ殻の変数から消す
function sendUnlock() {
  pendingUnlock = false;
  const message = { type: "unlock", ownerGen, passphrase };
  const transfer = [];
  if (pendingRegister) {
    message.register = pendingRegister;
    pendingRegister = null;
  }
  if (pendingPrf) {
    message.prf = pendingPrf;
    message.passphrase = null;
    message.wrapped = pendingWrapped;
    transfer.push(pendingPrf);
    pendingPrf = null;
    pendingWrapped = null;
  }
  post(message, transfer);
}

// Worker に頼んで結果（op-result・export-result）を待つ
function requestOp(type, fields = {}, transfer = []) {
  return new Promise((resolve) => {
    if (worker === null) {
      resolve({ ok: false, reason: "no-worker" });
      return;
    }
    const id = ++opSeq;
    opWaiters.set(id, resolve);
    post({ type, id, ...fields }, transfer);
  });
}

// 入力の途中なので、打った文字を残して、取り直しのボタンを出す
function offerRefresh() {
  const target = currentTarget;
  setNotice("入力中なので、画面はそのままです", [
    { label: "新しいデータで開き直す", onClick: () => navigate(target) },
  ]);
}

// 公開データが替わった（data-updated）。取り直すのは、今の画面が殻の画面でなく、入力の途中でないときだけ
async function onDataUpdated() {
  if (workerState !== "unlocked" || closed || haltedInfo) return;
  if (moving > 0) {
    refreshLater = true;
    return;
  }
  if (currentTarget.startsWith("/_shell/")) return; // 殻の画面は公開データを使わない
  if (inputInProgress()) {
    offerRefresh();
    return;
  }
  // 出ていた知らせ（確かめ中の決着など）は、取り直した後も残す。画面は同じ位置のまま
  const note = noticeEl.hidden || noticeEl.querySelector("button") ? null : noticeEl.textContent.replace(/^!/, "");
  await navigate(currentTarget, { note, refresh: true });
}

function onStolen() {
  activeHeld = false;
  if (ignoreSteal) return;
  becomeClosed();
}

function becomeClosed() {
  closed = true;
  passphrase = null;
  pendingRegister = null;
  pendingPrf = null;
  pendingWrapped = null;
  forgetReload();
  stopWorker();
  workerState = "booting";
  clearNotice();
  setSaveStatus(null);
  renderPanel({ title: "別のタブに移りました", lines: ["このタブは閉じられました。", "別のタブで開いています。"], section: "closed" });
}

function onWorkerMessage(source, message) {
  if (source !== worker) return;
  switch (message.type) {
    case "progress": {
      unlockStage(message.stage);
      if (!(message.stage in STAGE_LABELS)) break; // 解錠の途中の段（vault-open・prices-open）は、区画だけで見せる
      // 準備の前に合言葉を送ってあれば、段が進んでも「準備ができたら解錠します」を消さない（起動の遅い端末で上書きされていた）
      const stage = STAGE_LABELS[message.stage];
      setProgress(pendingUnlock && !resuming ? `${stage}。準備ができたら解錠します` : stage);
      break;
    }
    case "ready":
      clearTimeout(bootTimer);
      clearTimeout(restoreTimer);
      restoring = null;
      workerState = "ready";
      mark("ready");
      unlockStage("ready");
      setProgress("準備ができました");
      if (pendingUnlock && ownerGen !== null) {
        setProgress(resuming ? "画面を開いています" : "解錠しています");
        sendUnlock();
      } else if (needUnlockScreen) {
        needUnlockScreen = false;
        renderUnlock();
        setProgress("準備ができました");
      }
      break;
    case "unlocked":
      workerState = "unlocked";
      lastRefreshAt = Date.now(); // 解錠の後に Worker が取り直す（判断 26）
      registerMode = false;
      haltedInfo = null;
      mark("unlocked");
      unlockStage("unlocked");
      {
        // 作り直した後の知らせ・確かめ中の決着は、開き直した画面が出た後も残す（次の操作の画面で消える）
        const note = restartNote || queuedNote;
        restartNote = null;
        queuedNote = null;
        if (note) setNotice(note);
        else clearNotice();
        const opened = navigate(routeFromHash(), { first: true, note, top: resuming ? resumeTop : 0 });
        resuming = false;
        readDeviceInfo()
          .then(async (info) => {
            deviceInfo = info;
            await opened; // 画面を出すと知らせが消えるので、出た後にする
            await prepareReload();
            await offerPasskey();
          })
          .catch(() => {});
      }
      break;
    case "unlock-failed":
      onUnlockFailed(message.reason);
      break;
    case "confirm-latest":
      // 初めての端末: 置き場の最新を信じるしかないことを、保存した日時で見せてから開く（設計 5-4）
      renderPanel({
        title: "開くデータの確認",
        lines: ["置き場にある、いちばん新しいデータを開きます。"],
        facts: [["保存した日時", savedAt(message), "version_latest"]],
        buttons: [
          { label: "開く", action: "confirm-open", primary: true },
          { label: "やめる", action: "cancel-open", iconName: "undo" },
        ],
        section: "confirm_latest",
      });
      break;
    case "need-new-passphrase":
      renderNewPassphrase();
      break;
    case "save-status":
      setSaveStatus({ kind: String(message.kind), saved_at: message.saved_at ?? null });
      break;
    case "halted":
      haltedInfo = message;
      renderHalted(message);
      break;
    case "unsure-resolved": {
      const label = String(message.label || "書き込み");
      const note = message.saved
        ? `前回の書き込み（${label}）は保存されていました`
        : `前回の書き込み（${label}）は保存されていません。もう一度入力してください`;
      queuedNote = note;
      setNotice(note);
      break;
    }
    case "taken-over":
      if (!ignoreSteal) becomeClosed();
      break;
    case "reopened":
      if (workerState === "unlocked") navigate(currentTarget);
      break;
    case "op-result":
    case "export-result":
      opWaiters.get(message.id)?.(message);
      opWaiters.delete(message.id);
      break;
    case "test-point":
      testPoints.push(String(message.name));
      break;
    case "response": {
      const entry = pending.get(message.id);
      if (!entry) break;
      clearTimeout(entry.timer);
      pending.delete(message.id);
      entry.resolve(message);
      break;
    }
    case "asset-missing":
      stopWorker();
      setNotice("新しいアプリがあります。再読み込みしてください", [{ label: "再読み込み", onClick: () => location.reload() }]);
      break;
    case "version-mismatch":
      // 保存はしていない（Worker が止めた）。Worker は動かしたまま、新しい一式を読み込む再読み込みを促す
      setNotice("新しいアプリがあります。再読み込みしてください", [{ label: "再読み込み", onClick: () => location.reload() }]);
      break;
    case "network-error":
      stopWorker();
      setNotice("通信できません", [{ label: "再試行", onClick: () => restartWorker() }]);
      break;
    case "data-missing":
      // 公開データを取れず、この端末にも前の版が無い（P3 判断 16）。起動を止める。
      // 版の違いは通信の問題ではない（配布の後、毎日の処理が公開データを作り直すまで続く）
      stopWorker();
      setNotice(
        message.reason === "version"
          ? "新しいアプリ用のデータを作っています。2 時間ほど後で、もう一度試してください"
          : "データを取得できません。通信を確かめて、もう一度試してください",
        [{ label: "再試行", onClick: () => restartWorker() }],
      );
      break;
    case "data-updated":
      // 公開データを替えた・上書きを当てた・判定を保存した。入力の途中でなければ今の画面を取り直し、
      // 途中なら打った文字を残して、取り直しのボタンを出す
      onDataUpdated();
      break;
    case "price-status":
      // 株価の状態 {kind: fetching | ok | failed | no-key | daily-cap, last}。画面の端に出す（ok は何も出さない）
      setPriceStatus({ kind: String(message.kind), last: typeof message.last === "string" ? message.last : null });
      break;
    case "fatal":
      onWorkerDown(`Worker の致命的なエラー: ${message.message}`);
      break;
    case "snapshot-reading":
      // ここから準備の時間切れを数える（読み戻しの途中で止まった Worker を使い続けない）
      if (!currentSnapshot || message.identifier !== currentSnapshot.identifier) break;
      restoring = { snapshot: currentSnapshot, generation: message.generation };
      clearTimeout(restoreTimer);
      restoreExpire = () => {
        if (source === worker && restoring) onSnapshotFailed(restoring.snapshot, restoring.generation, "timeout");
      };
      restoreTimer = setTimeout(restoreExpire, snapshotTimeoutMs);
      break;
    case "snapshot-verified":
      // 読み戻した状態の確かめが通った。ここから先の公開データの取得は読み戻しの失敗に数えないので、時間切れを止める
      // （取得できなければ data-missing の経路。裁定 15）
      if (
        restoring &&
        currentSnapshot &&
        message.identifier === currentSnapshot.identifier &&
        String(message.generation) === String(restoring.generation)
      ) {
        clearTimeout(restoreTimer);
        restoring = null;
      }
      break;
    case "snapshot-stalled":
      // 試験の入口 restore:stall のときだけ届く（保存の本文を読み終えて止まった）
      stalledGeneration = message.generation;
      break;
    case "snapshot-failed":
      if (currentSnapshot && message.identifier === currentSnapshot.identifier) {
        onSnapshotFailed(currentSnapshot, message.generation, message.reason);
      }
      break;
    case "snapshot-status":
      // 続けて失敗して止めたときは、ふつうの起動の Worker が知らせる「使っていない」で上書きしない
      // （計測の表示を画面の端の「速い起動を使えていない」とそろえる）
      if (message.status === "none" && currentSnapshot && currentSnapshot.disabled) {
        lastSnapshot = { status: "disabled" };
      } else {
        lastSnapshot = { status: message.status, blockers: message.blockers, reason: message.reason };
      }
      // 読み戻しと健全性の確認が通ったら、続けて失敗した回数を 0 に戻す
      if (message.status === "restored" && currentSnapshot) {
        failures(currentSnapshot.identifier, () => null).catch((error) => console.error(error));
      }
      renderMeasure();
      break;
    case "diag":
      lastDiag = message;
      renderMeasure();
      break;
    case "test-result":
      testWaiters.get(message.id)?.(message);
      testWaiters.delete(message.id);
      break;
    default:
      break;
  }
}

const UNLOCK_FAILED_TEXT = {
  // 登録のときだけ出る。認証つきの暗号では、合言葉の違いと置き場の最新の破損を見分けられない
  "wrong-passphrase": "合言葉が違います。合っていれば、置き場のデータが壊れたおそれがあります",
  // 前の合言葉で封じたトークンを開けない＝合言葉が違うか、PC の道具で合言葉を変えた後（Review Focus 5）
  "token-unopenable": "合言葉が違うか、変わりました。変えた後は、前の合言葉で確かめられます",
  "token-invalid": "トークンが無効です。登録し直してください",
  unreachable: "置き場に届きません。通信を確かめてください",
  passkey: "指紋で開けませんでした。合言葉で開いてください",
  "bad-input": "置き場は owner/name の形で、トークンも入れてください",
  "not-registered": "この端末はまだ登録されていません",
  unsure: "前回の保存を確かめ中です。通信できるときに開き直してください",
  "not-ready": "準備中です。少し待ってからもう一度送ってください",
  error: "アプリを開けませんでした。もう一度送ってください",
  // 配布の直後の 1 回目の再読み込みは、サービスワーカーが古い一式を出す。もう 1 回で新しい一式になる
  version: "アプリとデータが合いません。2 回まで再読み込みしてください",
};

function onUnlockFailed(reason) {
  passphrase = null;
  pendingUnlock = false;
  pendingRegister = null;
  pendingPrf = null;
  pendingWrapped = null;
  resuming = false;
  if (workerState !== "unlocked") forgetReload(); // 解錠の画面を出した後は、再読み込みでも開かない
  restartNote = null;
  if (reason === "resume") {
    // 再読み込みの前の状態では開けなかった。何も言わず、ふつうに開いたときと同じ画面にする
    renderUnlock();
    setProgress("準備ができました");
    unlockWithPasskey({ atStart: true });
    return;
  }
  const text = UNLOCK_FAILED_TEXT[reason] ?? "解錠できませんでした";
  if (reason === "version") setNotice(text, [{ label: "再読み込み", onClick: () => location.reload() }]);
  if (workerState === "unlocked") {
    // 開いた後の登録し直しの失敗。画面は登録の形のまま
    renderUnlock([text]);
    return;
  }
  if (reason === "token-invalid") registerMode = true;
  if (reason === "passkey") registerMode = false;
  renderUnlock([text], { offerReregister: reason === "token-unopenable" });
  if (workerState === "ready") setProgress("準備ができました");
}

// 合言葉を変えた後の流れ（Review Focus 5・判断 16）: 前の合言葉でトークンは開けたが、置き場の版の salt が違う
function renderNewPassphrase() {
  const body = `
      <p class="part__line" data-section="rekey_text">置き場のデータは、別の合言葉で保存されています。合言葉を変えたか、すり替えのおそれがあります。</p>
      <form class="unlock__form" method="post" action="/unlock" data-shell-newpass>
        ${field("new-passphrase", "新しい合言葉", { autocomplete: "new-password" })}
        <button class="main unlock__go" type="submit">開く</button>
      </form>`;
  replaceScreen(unlockFrame({ title: "新しい合言葉を入れてください", body, section: "rekey" }));
  document.querySelector("#new-passphrase")?.focus();
}

// 止めた画面の「送り直す」「受け入れる」が失敗したときの文（Worker の op-result の reason）。無い理由は通信の失敗の文
const OP_FAILED_TEXT = {
  token: "トークンが無効です。登録し直してください",
  "no-local": "この端末の控えを開けないため、送り直せません。",
  corrupt: "置き場の最新を開けないため、受け入れられません。",
  "version-mismatch": "新しいアプリがあります。再読み込みしてください",
};

// 置き場と端末の食い違いは、保存した日時で言い分ける
const versionRows = (info) => [
  ["置き場の最新", savedAt(info.latest), "version_latest"],
  ["この端末で確かめた", savedAt(info.confirmed), "version_device"],
];

// 止めた理由ごとの {lines: 文, facts: 表}
const HALT_TEXT = {
  rollback: (info) => ({
    lines: ["置き場のデータが、この端末で見たものより古くなっています。", "置き場が巻き戻されたおそれがあります。"],
    facts: versionRows(info),
  }),
  fork: (info) => ({
    lines: [
      ...(info.variant === "nokey"
        ? ["合言葉を変えた後のため、この端末の控えからの続きを確かめられません。", "前の合言葉で開けば確かめられます。"]
        : []),
      "置き場の最新が、この端末で見たものの続きではありません。",
      "分岐か、すり替えのおそれがあります。",
    ],
    facts: versionRows(info),
  }),
  corrupt: () => ({ lines: ["置き場の最新を開けません。", "壊れているか、別の合言葉で保存されています。"] }),
  missing: () => ({ lines: ["置き場が見つかりません。", "置き場の名前と、トークンの範囲を確かめてください。"] }),
  empty: () => ({
    lines: ["置き場にまだデータがありません。", "PC の道具で、最初のデータを置いてください。", "python -m tools.personal_vault seal-initial"],
  }),
};

// 止めた画面（設計 5-4・判断 14・15）
function renderHalted(info, messages = []) {
  const { lines, facts } = (HALT_TEXT[info.reason] ?? (() => ({ lines: ["置き場の確認で止めました。"] })))(info);
  const buttons = [];
  if (info.reason !== "missing" && info.reason !== "empty" && info.confirmed) {
    buttons.push({ label: "端末の控えを書き出す", action: "export", line: "この端末のデータをファイルにします", iconName: "save" });
  }
  if (info.canResend) {
    buttons.push({ label: "この端末の控えから送り直す", action: "ask-resend", line: "次の画面で確かめてから送ります", iconName: "undo" });
  }
  if (info.canAccept) {
    buttons.push({ label: "置き場の最新を受け入れる", action: "ask-accept", line: "この端末の控えを置き換えます", iconName: "done" });
  }
  if (info.reason === "missing") buttons.push({ label: "トークンを登録し直す", action: "reregister", primary: true });
  renderPanel({ title: "置き場の確認で止めました", lines, facts, messages, buttons, section: "halted" });
}

function renderConfirm(kind) {
  const info = haltedInfo || {};
  const resend = kind === "resend";
  renderPanel({
    title: resend ? "控えから送り直します" : "置き場の最新を受け入れます",
    lines: resend
      ? [
          "この端末の控えを、置き場に送ります。",
          "控えより後のデータを見た端末は、開くときに止まります。",
          "その端末では「置き場の最新を受け入れる」を選んでください。",
        ]
      : ["置き場の最新を、正しいものとして受け入れます。", "この端末の控えは置き換わります。"],
    facts: resend ? [["送る控え", savedAt(info.confirmed), "version_device"]] : [["置き場の最新", savedAt(info.latest), "version_latest"]],
    buttons: [
      { label: "実行する", action: resend ? "do-resend" : "do-accept", primary: true },
      { label: "やめる", action: "back-to-halted", iconName: "undo" },
    ],
    section: "halt_confirm",
  });
}

// ---- 要求 ----

function sendRequest(method, target, headers, body) {
  return new Promise((resolve) => {
    const id = ++requestSeq;
    // 書き込みは置き場②への送信（と、ぶつかったときの読み直し）を待つので長く待つ
    const limit = method.toUpperCase() === "GET" ? requestTimeoutMs : Math.max(requestTimeoutMs, WRITE_TIMEOUT_MS);
    const timer = setTimeout(() => onRequestTimeout(id), limit);
    pending.set(id, { resolve, timer });
    post({ type: "request", id, method, target, headers, body }, [body]);
  });
}

// 止まった Python の処理を外から取り消す手段が無いので、Worker ごと作り直して合言葉で解錠し直す
function onRequestTimeout(id) {
  if (!pending.has(id)) return;
  restartWorker("時間がかかりすぎたので再起動しました。もう一度操作してください");
}

function routeFromHash() {
  const hash = location.hash;
  return hash.startsWith("#/") ? hash.slice(1) : "/";
}

function setHash(target) {
  const hash = `#${target}`;
  if (location.hash === hash || (target === "/" && location.hash === "")) return;
  pushHash(hash);
  // 日本語などは書き込むとパーセント符号に変わるので、書いた後の値を覚える（hashchange はこの後に届く）
  ignoreHash = location.hash;
}

function resolveInternal(value) {
  const url = new URL(value, location.origin);
  return url.origin === location.origin ? url.pathname + url.search : null;
}

function decodeBody(response) {
  return new TextDecoder().decode(response.body);
}

function contentType(response) {
  const found = response.headers.find(([name]) => name.toLowerCase() === "content-type");
  return found ? found[1].toLowerCase() : "";
}

function locationOf(response) {
  const found = response.headers.find(([name]) => name.toLowerCase() === "location");
  return found ? found[1] : null;
}

let moving = 0; // 移っている途中の数（取り直しは数えない）
let refreshLater = false; // 移っている途中に公開データが替わった。移り終えてから取り直す（途中で取り直すと、移る先が捨てられる）

/** 画面を移る（引数は moveTo と同じ）。画面を替えたら true を返す */
async function navigate(target, options = {}) {
  if (options.refresh) return moveTo(target, options);
  moving += 1;
  try {
    return await moveTo(target, options);
  } finally {
    moving -= 1;
    if (moving === 0 && refreshLater) {
      refreshLater = false;
      setTimeout(onDataUpdated); // 送ったフォームの後始末（submitting）が済んでから
    }
  }
}

// 移動 1 回分。最後に始めた移動だけが画面に出る（前の応答は捨てる。Worker は最後まで処理する）。
// 差し替えは次のコマになるので（36-moves.js の swapScreen）、差し替える瞬間と、その後の始末の前に、まだ最後の移動かを確かめる。
//   refresh: 同じ画面の取り直し。重ね合わせず、変わっていない主役は場面ごと残し、送りの位置もそのままにする
//   stay: 同じ画面の中身の選び直し（図の期間・候補の枠・記録の銘柄）。見え方は refresh と同じにする
//   top: 差し替えた後の送りの位置（履歴を戻ったときに、離れたときの位置を渡す）
async function moveTo(
  target,
  { method = "GET", headers = [], body = new ArrayBuffer(0), first = false, note = null, refresh = false, stay = false, top = 0 } = {},
) {
  const still = refresh || stay;
  if (workerState !== "unlocked") {
    showNotReady();
    return false;
  }
  if (!still) {
    sceneFall();
    moveStart = performance.now();
  }
  if (pathOf(target).startsWith("/_shell/")) {
    // 殻の画面（Python に渡さない。Task 9）。試験が読む応答の記録には、殻が出した画面として残す
    const shellToken = ++navToken;
    const drawn = await renderShellPage(pathOf(target), [], { move: true, top });
    if (!drawn || shellToken !== navToken) return false; // 後から始めた移動に譲った
    moveDone();
    responses.push({ target: pathOf(target), status: 200, shell: true });
    if (note) setNotice(note);
    if (first) mark("home");
    return true;
  }
  const token = ++navToken;
  let current = target;
  let response = await sendRequest(method, current, headers, body);
  let redirected = false;
  let anchor = ""; // 転送先の「#…」（要素の id）。URL の欄は画面の行き先に使うので、位置合わせにだけ使う
  for (let hops = 0; response && token === navToken; hops += 1) {
    const next = response.status >= 300 && response.status < 400 ? locationOf(response) : null;
    if (next === null) break;
    const internal = resolveInternal(next);
    if (internal === null || hops >= MAX_REDIRECTS) {
      response = { status: 0, headers: [], body: new ArrayBuffer(0), unusable: true };
      break;
    }
    current = internal;
    anchor = new URL(next, location.origin).hash.slice(1);
    redirected = true;
    response = await sendRequest("GET", current, [], new ArrayBuffer(0));
  }
  if (token !== navToken) return false; // 後から始めた移動に譲った
  if (response === null) {
    moveFailed(); // Worker を作り直した。画面は前のまま
    return false;
  }
  if (!response.keepInput && (response.unusable || !contentType(response).startsWith("text/html"))) {
    responses.push({ target: current, status: response.status });
    setNotice("画面を表示できませんでした。もう一度押してください");
    moveFailed();
    return false;
  }
  if (first) unlockStage("home");
  let drawn = false;
  let typing = false; // 取り直しを待つ間に打ち始めた
  await swapScreen(
    () => {
      if (token !== navToken) return;
      if (refresh && inputInProgress()) {
        typing = true;
        return;
      }
      const place = window.scrollY;
      const write = refill;
      refill = null;
      if (response.keepInput) {
        // 当てなかった・送れなかった書き込み。入力を残す画面を出す（判断 21）
        renderKeepInput(String(response.keepInput));
      } else {
        clearNotice();
        replaceScreen(decodeBody(response), { keepHero: still });
        currentTarget = current;
        if (method !== "GET") showResult(redirected, anchor);
        else if (still || top) window.scrollTo(0, still ? place : top);
        if (write && refillForm(write)) setNotice("打った内容を欄に戻しました。確かめてから保存してください");
      }
      drawn = true;
    },
    { quiet: still },
  );
  if (token !== navToken) return false;
  if (typing) offerRefresh();
  if (!drawn) return false;
  moveDone();
  responses.push({ target: current, status: response.status });
  const queued = queuedNote;
  queuedNote = null;
  if (note || queued) setNotice(note || queued);
  if (redirected) setHash(current);
  shownHash = location.hash;
  if (first) mark("home");
  if (MEASURE && first) post({ type: "diag-request" });
  return true;
}
let currentTarget = "/";

// 移り終えた: 押したタブの控えを捨て、「移ってから文字が出るまで」を測る（?measure=1）
function moveDone() {
  pressedFrom = null;
  shownHash = location.hash;
  if (moveStart !== null) marks.moveWords = Math.round(performance.now() - moveStart);
  if (!document.querySelector(HERO)) moveStart = null; // 場面の無い画面では、点くのを待たない
  renderMeasure();
}

// 移れなかった: 区画を点け直し、押したタブを戻す
function moveFailed() {
  moveStart = null;
  sceneBack();
  pressedBack();
}

// 書き込みの結果が見える位置へ送る（replaceScreen は一番上に戻す）。転送されたら「#…」の要素の頭、
// 同じ画面が返ったら（入力の誤り・保存の前の確認）最初の「!」の文。どちらも無ければ一番上のまま
function showResult(redirected, anchor) {
  if (redirected) document.getElementById(anchor)?.scrollIntoView({ block: "start" });
  else document.querySelector(".wrong, .form-field__error")?.scrollIntoView({ block: "center" });
}

let staying = false; // 次の移動は、同じ画面の中身の選び直し（hashchange を挟むので、ここに控える）
function go(target, { stay = false } = {}) {
  const hash = `#${target}`;
  if (location.hash === hash) {
    navigate(target, { stay });
    return;
  }
  staying = stay;
  pushHash(hash);
}

window.addEventListener("hashchange", () => {
  if (ignoreHash !== null && location.hash === ignoreHash) {
    ignoreHash = null;
    return;
  }
  ignoreHash = null;
  if (typeof history.state?.depth !== "number") stampEntry({ depth: 1, from: null, top: 0 }); // 殻を通さずに替わった（URL の欄に打った）
  const stay = staying;
  staying = false;
  if (workerState === "unlocked") navigate(routeFromHash(), { stay, top: entryState().top });
});

// ---- リンクとフォームの横取り ----

document.addEventListener("click", (event) => {
  if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  const anchor = event.target instanceof Element ? event.target.closest("a[href]") : null;
  if (!anchor || anchor.hasAttribute("target") || anchor.hasAttribute("download")) return;
  const href = anchor.getAttribute("href");
  if (href.startsWith("#")) {
    // 画面の中の移動。ハッシュは画面の行き先に使うので、書き換えると「行き先なし＝ホーム」になる
    event.preventDefault();
    document.getElementById(href.slice(1))?.scrollIntoView({ block: "start" });
    return;
  }
  const url = new URL(href, location.href);
  if (url.origin !== location.origin || url.pathname.startsWith("/b/")) return;
  event.preventDefault();
  if (workerState !== "unlocked") {
    showNotReady();
    return;
  }
  pressTab(anchor);
  if (anchor.matches('[data-section="keep_input_back"]')) refill = lastWrite;
  if (anchor.matches(".topbar__back")) goBack(url.pathname + url.search);
  else go(url.pathname + url.search, { stay: anchor.closest(".pick, .tags") !== null && url.pathname === pathOf(currentTarget) });
});

document.addEventListener("submit", (event) => {
  const form = event.target;
  if (!(form instanceof HTMLFormElement)) return;
  event.preventDefault();
  if (form.hasAttribute("data-shell-unlock")) {
    submitUnlock(form);
    return;
  }
  if (form.hasAttribute("data-shell-newpass")) {
    // 合言葉を変えた後の新しい合言葉。欄から取ったらすぐ空にして Worker に送る
    const value = takeValue(form, "#new-passphrase");
    passphrase = value;
    setFormBusy(form, true);
    post({ type: "new-passphrase", passphrase: value });
    return;
  }
  if (workerState !== "unlocked") {
    showNotReady();
    return;
  }
  if (submitting || pending.size > 0) return; // 要求は 1 度に 1 つ。応答が返るまで次の送信を受けない
  submitForm(form, event.submitter);
});

function setFormBusy(form, busy) {
  for (const control of form.querySelectorAll("button, input[type=submit]")) control.disabled = busy;
}

async function submitForm(form, submitter) {
  const method = (form.getAttribute("method") || "get").toUpperCase();
  const action = resolveInternal(form.getAttribute("action") || currentTarget);
  if (action === null) {
    setNotice("画面を表示できませんでした。もう一度押してください");
    return;
  }
  const data = new FormData(form, submitter ?? undefined);
  if (method === "GET") {
    const query = new URLSearchParams([...data].filter(([, value]) => typeof value === "string"));
    go(`${action.split("?", 1)[0]}${query.size ? `?${query}` : ""}`);
    return;
  }
  const again = document.querySelector("main .wrong") !== null; // 断られて出し直した画面。前に打った字が、初めの値として入っている
  lastWrite = {
    from: currentTarget,
    action,
    fields: describeFields(form, data),
    touched: [...form.elements]
      .filter((control) => control.name && control.type !== "file" && (again || isTouched(control)))
      .map(({ name, value, checked }) => ({ name, value, checked })),
  };
  // 次の送信を、本文を作る前から受けない（本文の作成は非同期なので、その間の 2 回目を止める）
  submitting = true;
  setFormBusy(form, true);
  try {
    // 本文のバイト列と content-type は Request に作らせる（multipart の境界や文字コードを自分で組まない）。
    // ブラウザがフォームを送るときと同じく、enctype が multipart のフォームだけ multipart、それ以外は urlencoded
    // （Worker の書き込みの分類が、新しい銘柄の本文を urlencoded として読むため。src/browser/operations.py）
    const multipart = form.enctype === "multipart/form-data";
    const payload = multipart
      ? data
      : new URLSearchParams([...data].filter(([, value]) => typeof value === "string"));
    const request = new Request(new URL(action, location.origin), { method: "POST", body: payload });
    const body = await request.arrayBuffer();
    const headers = [["content-type", request.headers.get("content-type") ?? ""]];
    await navigate(action, { method: "POST", headers, body });
  } finally {
    submitting = false;
    if (form.isConnected) setFormBusy(form, false);
  }
}

// 保存できなかった画面から元の画面へ戻ったとき、変えてあった欄だけを、同じ送り先のフォームへ戻す。
// 変えていない欄には触れない（ほかの端末で変わった値を、古い値で上書きしない）。戻した欄があれば true
function refillForm(write) {
  const form = [...document.querySelectorAll("main form")].find(
    (item) => resolveInternal(item.getAttribute("action") || currentTarget) === write.action,
  );
  let filled = false;
  for (const { name, value, checked } of form ? write.touched : []) {
    const group = [...form.elements].filter((control) => control.name === name && control.type !== "hidden");
    const control = group.find((item) => item.type === "radio" || item.type === "checkbox")
      ? group.find((item) => item.value === value)
      : group[0];
    if (!control) continue;
    if (control.type === "radio" || control.type === "checkbox") control.checked = checked;
    else control.value = value;
    filled = true;
  }
  return filled;
}

// 入力を残す画面のために、送るフォームの文字の欄（見出しと値）とファイルの名前を控える。
// 利用者が打っていない隠しの欄と、空の欄は出さない（打ち直すときに要るのは、打った文字だけ）
function describeFields(form, data) {
  const elementOf = (name) => {
    const control = form.elements.namedItem(name);
    return control instanceof RadioNodeList ? control[0] : control;
  };
  const labelOf = (element, name) => {
    const label = element && element.id ? form.querySelector(`label[for="${CSS.escape(element.id)}"]`) : null;
    return label ? label.textContent.trim() : element?.getAttribute("aria-label") || name;
  };
  const fields = [];
  for (const [name, value] of data) {
    const element = elementOf(name);
    if (element && element.type === "hidden") continue;
    if (element && element.type === "submit") {
      // 値を持つボタン（合図への判断）。name と value は内部の名前なので、ボタンの文字を出す
      const pressed = [...form.elements].find((control) => control.name === name && control.value === value);
      // 押せる板（.act）は、2 行目の説明を除いた名前だけ
      const text = pressed?.querySelector(".act__text")?.firstChild?.textContent ?? pressed?.textContent;
      fields.push({ label: "押したボタン", value: text?.trim() || value, file: false, choice: true });
      continue;
    }
    if (element instanceof HTMLSelectElement && value !== "") {
      const option = [...element.options].find((item) => item.value === value);
      fields.push({ label: labelOf(element, name), value: option?.textContent.trim() || value, file: false, choice: true });
      continue;
    }
    if (element && (element.type === "radio" || element.type === "checkbox")) {
      // 選んだもの（打った文字ではない）。見出しは fieldset の legend、値は選んだ項目のラベルの文字
      const chosen = [...form.querySelectorAll(`input[name="${CSS.escape(name)}"]`)].find((input) => input.value === value);
      const legend = element.closest("fieldset")?.querySelector("legend");
      // 選ぶ行（.choice）は、2 行目の説明を除いた名前だけ
      const row = chosen?.closest("label");
      const label = (row?.querySelector("b") ?? row)?.textContent.trim() || value;
      fields.push({ label: legend ? legend.textContent.trim() : name, value: label, file: false, choice: true });
      continue;
    }
    if (typeof value === "string") {
      if (value === "") continue;
      fields.push({ label: labelOf(element, name), value, file: false });
    } else if (value.name) {
      fields.push({ label: labelOf(element, name), value: value.name, file: true });
    }
  }
  return fields;
}

function takeValue(form, selector) {
  const input = form.querySelector(selector);
  const value = input ? input.value : "";
  if (input) input.value = "";
  return value;
}

function submitUnlock(form) {
  if (closed || ownerGen === null) return;
  const value = takeValue(form, "#passphrase");
  if (form.dataset.mode === "register") {
    // 秘密の境界: トークンは欄から取ったらすぐ欄を空にし、Worker に送ったらすぐ変数も空にする
    pendingRegister = {
      repo: takeValue(form, "#repo").trim(),
      token: takeValue(form, "#token").trim(),
      repo3: takeValue(form, "#repo3").trim(),
      token3: takeValue(form, "#token3").trim(),
    };
  } else {
    pendingRegister = null;
  }
  pendingPrf = null;
  pendingWrapped = null;
  passphrase = value;
  // 開いた後の登録し直し（トークンの登録し直し）は、準備ができた Worker にそのまま送る
  if (workerState === "ready" || (form.dataset.mode === "register" && workerState === "unlocked")) {
    setProgress("解錠しています");
    setUnlockBusy(true);
    sendUnlock();
  } else {
    // 準備の前に送られた。準備ができたら 1 度だけ解錠する
    pendingUnlock = true;
    setProgress("準備ができたら解錠します");
    setUnlockBusy(true);
  }
}

// ---- P2: 殻が出す画面（入力を残す画面・保存と端末）----

// 下のメニューの項目（表示名, 行き先）。src/view/nav.py の NAV_ITEMS と同じ並びと値にする（tests/test_shell_nav_items.py が照らす）
const SHELL_NAV_ITEMS = [
  ["ホーム", "/"],
  ["銘柄", "/holdings"],
  ["候補", "/screening"],
  ["記録", "/history"],
  ["入力", "/settings"],
];

// 殻の画面の枠。見出しの行と下のメニューは src/templates/base.html と同じ形で、いつも自分で組み立てる
// （2026-12-20、今の画面のものを写す形では、開き直したときに「保存と端末」からほかの画面へ移れなかった）。
//   here: 点けておくメニューの行き先・tone: タブの色・back: 「‹」の行き先
function shellScreen(title, content, { here = "/settings", tone = "odoroki", back = null, line = "" } = {}) {
  const items = SHELL_NAV_ITEMS.map(
    ([label, href]) => `<a${href === here ? ' class="is-on" aria-current="page"' : ""} href="${esc(href)}">${esc(label)}</a>`,
  ).join("");
  return `<!doctype html><html><head><title>${esc(title)} — 投資の分析</title></head><body>
    <main class="screen shell" data-tone="${esc(tone)}">
      ${PLACE}
      <header class="topbar">
        ${back ? `<a class="topbar__back" href="${esc(back)}" aria-label="戻る">‹</a>` : ""}
        <p class="topbar__title"><span class="topbar__name">${esc(title)}</span></p>
      </header>
      <div class="sheet sheet--place">${openingBlock(title, line)}${content}</div>
      <nav class="dock" aria-label="主要な画面">${items}</nav>
      <a class="ask" href="/ask">AI 解説</a>
    </main></body></html>`;
}

// 当てなかった・送れなかった書き込みの画面（判断 21）。送った文字の欄を読み取り専用で並べ、コピーできるようにする
function renderKeepInput(text) {
  const write = lastWrite || { from: currentTarget, fields: [] };
  const rows = write.fields
    .map((entry, index) =>
      entry.file
        ? `<p class="part__more keep-input__file" data-section="keep_input_file">${esc(entry.label)}: ${esc(entry.value)}（ファイルはもう一度選んでください）</p>`
        : entry.choice
          ? `<p class="part__line keep-input__choice" data-section="keep_input_choice"><span class="keep-input__name">${esc(entry.label)}</span> ${esc(entry.value)}</p>`
          : `<div class="write keep-input__field">
            <label for="keep-input-${index}">${esc(entry.label)}</label>
            <textarea class="keep-input__value" id="keep-input-${index}" readonly rows="${Math.min(12, Math.max(2, entry.value.split("\n").length))}">${esc(entry.value)}</textarea>
            <button class="act keep-input__copy" type="button" data-shell-copy="keep-input-${index}">${actInner("コピー", "", "copy")}</button>
          </div>`,
    )
    .join("");
  const content = `
      <section class="part" data-section="keep_input">
        <p class="wrong" data-section="keep_input_message" role="alert"><span aria-hidden="true">!</span><span>${esc(text)}</span></p>
        ${rows || `<p class="part__more">残せる入力はありません。</p>`}
        <div class="acts">${actLink("元の画面へ戻る", write.from, { iconName: "undo", section: "keep_input_back" })}</div>
      </section>`;
  // タブの色と点いたメニューは、書き込みを送った画面のまま
  const here = document.querySelector(".dock > .is-on")?.getAttribute("href") ?? null;
  replaceScreen(shellScreen("保存していません", content, { here, tone: document.body.dataset.tone ?? "odoroki" }));
}

const partTitle = (title) => `<h2 class="part__title">${esc(title)}</h2>`;

// 「保存と端末」の入力欄。描き直しで消えないよう、3 つの欄の入力中の値は、置き換えの直前に控え、直後に戻す。
// 送った欄（API キー・③のトークン）は送った時点で空にしてあるので、描き直しの時点の値は全部、送った後に打ち込まれたもの。
// 送った秘密は欄にも変数にも残っていないので、戻らない。控えは描き直しの間だけ変数に持ち、どこにも残さない
const STORAGE_INPUT_IDS = ["repo3-set", "token3-set", "price-key"];

function captureTypedFields() {
  const typed = [];
  for (const id of STORAGE_INPUT_IDS) {
    const input = document.getElementById(id);
    if (input instanceof HTMLInputElement) typed.push([id, input.value]);
  }
  return typed;
}

function restoreTypedFields(typed) {
  for (const [id, value] of typed) {
    const input = document.getElementById(id);
    if (input instanceof HTMLInputElement) input.value = value;
  }
}

// /_shell/storage（保存と端末）。見出しの順は計画 Task 9 のとおり
//   move: 画面を移ってきた（重ね合わせて差し替え、送りの位置を top にする）。省くと、同じ画面の描き直し。描いたら true を返す
async function renderShellPage(path, messages = [], { move = false, top = 0 } = {}) {
  const token = navToken; // 端末の記録を読む間・差し替えを待つ間に別の画面へ移ったら、後から描いて上書きしない
  let drawn = false;
  const show = (html) =>
    swapScreen(
      () => {
        if (token !== navToken) return;
        const typed = captureTypedFields();
        replaceScreen(html);
        restoreTypedFields(typed);
        if (top) window.scrollTo(0, top);
        currentTarget = path;
        drawn = true;
      },
      { quiet: !move },
    );
  if (path !== "/_shell/storage") {
    const home = `<div class="part"><div class="acts">${actLink("ホームへ戻る", "/", { iconName: "undo" })}</div></div>`;
    await show(shellScreen("開けません", home, { here: null, line: "この画面はありません" }));
    return drawn;
  }
  const info = await readDeviceInfo();
  if (token !== navToken) return false;
  deviceInfo = info;
  const unsure = deviceInfo.unsure;
  const canPasskey = "PublicKeyCredential" in window;
  const notes = messages
    .map((m) => `<p class="saved" role="status" data-section="storage_message">${esc(m)}</p>`)
    .join("");
  const passkey = deviceInfo.passkey
    ? actButton("指紋で開くのをやめる", { action: "passkey-remove", line: "次からは合言葉で開きます", iconName: "finger" })
    : actButton("指紋で開けるようにする", {
        action: "passkey-register",
        line: "次から合言葉を打たずに開けます",
        iconName: "finger",
        disabled: !canPasskey,
      });
  const reregister = actButton("トークンを登録し直す", {
    action: "reregister",
    line: "置き場とトークンを入れ直します",
    iconName: "key",
    disabled: Boolean(unsure),
  });
  const content = `
      ${notes}
      <section class="part" data-section="storage_status">${partTitle("保存")}
        ${factRows([["最後の保存", savedAt(deviceInfo.confirmed), "storage_confirmed"]])}
        <p class="part__more" data-section="storage_save"></p>
        ${unsure ? `<p class="wrong" data-section="storage_unsure"><span aria-hidden="true">?</span><span>確かめ中の書き込み: ${esc(unsure.label)}</span></p>` : ""}
      </section>
      <section class="part" data-section="storage_backup">${partTitle("控え")}
        <div class="acts">${actButton("端末の控えを書き出す", { action: "export", line: "この端末のデータをファイルにします", iconName: "save" })}</div>
      </section>
      <section class="part" data-section="storage_passkey">${partTitle("指紋")}
        <div class="acts">${passkey}</div>
      </section>
      <section class="part" data-section="storage_device">${partTitle("この端末")}
        <p class="part__more">あなたのデータの置き場: ${esc(deviceInfo.repo || "—")}</p>
        ${unsure ? `<p class="part__more" data-section="storage_reregister_blocked">確かめ中の書き込みがある間は、登録し直せません。通信できるときに開き直してください。</p>` : ""}
        <details class="open"><summary>登録をやり直す</summary><div class="acts">${reregister}</div></details>
      </section>
      <section class="part" data-section="storage_repo3">${partTitle("候補の株価の置き場")}
        ${field("repo3-set", "置き場（owner/name。空なら使わない）", { type: "text", value: deviceInfo.pricesRepo })}
        ${field("token3-set", "置き場のトークン")}
        <div class="acts">${actButton("株価の置き場を登録する", { action: "set-third", line: "候補の比較に使います", iconName: "link", disabled: Boolean(unsure) })}</div>
      </section>
      <section class="part" data-section="storage_price_key">${partTitle("株価の API キー")}
        ${field("price-key", "Twelve Data の API キー", { autocomplete: "off" })}
        <div class="acts">${actButton("キーを登録する", { action: "set-price-key", line: "株価の取得に使います", iconName: "key" })}</div>
      </section>`;
  await show(shellScreen("保存と端末", content, { back: "/system", line: "保存の様子と、この端末の鍵です" }));
  return drawn;
}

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

// ---- 画面の重ね合わせ・「‹」・送りの位置 ----
// 設計: docs/design/2026-12-25-p4-app.md の 5-3・7 節。
// 履歴の 1 件ごとに {depth, from, top} を持つ: depth は殻の中で何枚目か、from は来た画面、top は送りの位置。

history.scrollRestoration = "manual"; // 位置は、画面を差し替えた後に殻が戻す（ブラウザが先に動かすと、前の画面が跳ねる）

const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");

let crossing = null; // いま重ね合わせている途中の移動

/** 画面を替える。change の中で差し替え、済んだら解決する。使えない所・quiet では、その場で差し替える */
async function swapScreen(change, { quiet = false } = {}) {
  const still = quiet || reducedMotion.matches || document.visibilityState !== "visible" || !document.startViewTransition;
  const run = async () => {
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

// ---- P2: パスキー（WebAuthn の PRF 拡張。判断 4）----

function toB64url(buffer) {
  return btoa(String.fromCharCode(...new Uint8Array(buffer))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

function fromB64url(text) {
  const padded = text.replace(/-/g, "+").replace(/_/g, "/") + "===".slice((text.length + 3) % 4);
  return Uint8Array.from(atob(padded), (c) => c.charCodeAt(0));
}

const prfInput = async () => new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(PRF_INPUT_TEXT)));

// 登録したパスキーで PRF の出力（32 バイト）を取る。取れなければ null
async function getPrf(credentialId, signal) {
  const assertion = await navigator.credentials.get({
    signal,
    publicKey: {
      rpId: location.hostname,
      challenge: crypto.getRandomValues(new Uint8Array(32)),
      allowCredentials: [{ type: "public-key", id: fromB64url(credentialId) }],
      userVerification: "required",
      extensions: { prf: { eval: { first: await prfInput() } } },
    },
  });
  const first = assertion && assertion.getClientExtensionResults().prf?.results?.first;
  if (!first || first.byteLength !== 32) return null;
  return new Uint8Array(first).slice().buffer;
}

async function createPasskey() {
  const credential = await navigator.credentials.create({
    publicKey: {
      rp: { id: location.hostname, name: "investment-dashboard" },
      user: { id: crypto.getRandomValues(new Uint8Array(16)), name: "investment-dashboard", displayName: "investment-dashboard" },
      challenge: crypto.getRandomValues(new Uint8Array(32)),
      pubKeyCredParams: [
        { type: "public-key", alg: -7 },
        { type: "public-key", alg: -257 },
      ],
      authenticatorSelection: { residentKey: "required", userVerification: "required" },
      extensions: { prf: {} },
    },
  });
  return toB64url(credential.rawId);
}

let passkeyAsk = null; // 指紋の確認を出している間の AbortController（同時に 2 つは出せない）

// atStart: 開いてすぐ、押さなくても出す確認。やめたとき・出せないときは何も言わず、合言葉の画面のままにする
async function unlockWithPasskey({ atStart = false } = {}) {
  if (!deviceInfo || !deviceInfo.passkey || ownerGen === null) return;
  passkeyAsk?.abort();
  const ask = new AbortController();
  passkeyAsk = ask;
  let prf = null;
  try {
    prf = await getPrf(deviceInfo.passkey.credentialId, ask.signal);
  } catch (error) {
    if (!ask.signal.aborted && !atStart) console.error("パスキーで PRF を取れません", error);
  }
  if (passkeyAsk !== ask) return; // 後から出した確認に譲った
  passkeyAsk = null;
  if (pendingUnlock || unlockSent) return; // 待つ間に、合言葉で開き始めた
  if (!prf) {
    if (atStart) return;
    renderUnlock([UNLOCK_FAILED_TEXT.passkey]);
    return;
  }
  passphrase = null;
  pendingRegister = null;
  pendingPrf = prf;
  pendingWrapped = null;
  setUnlockBusy(true);
  if (workerState === "ready") {
    setProgress("解錠しています");
    sendUnlock();
  } else {
    pendingUnlock = true;
    setProgress("準備ができたら解錠します");
  }
}

// 登録して、結果の文を返す
async function enrollPasskey() {
  try {
    const credentialId = await createPasskey();
    const prf = await getPrf(credentialId);
    if (!prf) throw new Error("PRF を取れません");
    const result = await requestOp("passkey-wrap", { prf, credentialId }, [prf]);
    if (!result.ok) throw new Error("端末に保存できません");
    return "指紋で開けるようにしました";
  } catch (error) {
    console.error("パスキーを登録できません", error);
    return "指紋で開けるようにできませんでした";
  }
}

async function registerPasskey() {
  await renderShellPage("/_shell/storage", [await enrollPasskey()]);
}

const PASSKEY_LATER = "passkey-later"; // 「今はしない」を押した端末の印（秘密ではない）

let passkeyOffered = false; // 開いてから、もう勧めた（アプリを再起動した後に、また出さない）

// 合言葉で開いた後、指紋で開く形を勧める。指紋の無い端末・「今はしない」を押した端末・ほかの知らせがあるときは出さない
async function offerPasskey() {
  if (passkeyOffered || !deviceInfo?.registered || deviceInfo.passkey || !("PublicKeyCredential" in window)) return;
  try {
    if (localStorage.getItem(PASSKEY_LATER)) return;
    if (!(await PublicKeyCredential.isUserVerifyingPlatformAuthenticatorAvailable())) return;
  } catch {
    return;
  }
  if (workerState !== "unlocked" || !noticeEl.hidden) return;
  passkeyOffered = true;
  setNotice("次から、合言葉を打たずに指紋で開けます", [
    {
      label: "指紋で開けるようにする",
      onClick: async () => {
        for (const button of noticeEl.querySelectorAll("button")) button.disabled = true;
        const message = await enrollPasskey();
        deviceInfo = await readDeviceInfo();
        setNotice(deviceInfo.passkey ? message : `${message}。「入力」→「システム」→「保存と端末」から、後でもできます`);
      },
    },
    {
      label: "今はしない",
      onClick: () => {
        clearNotice();
        refusePasskeyOffer();
      },
    },
  ]);
}

function refusePasskeyOffer() {
  try {
    localStorage.setItem(PASSKEY_LATER, "1");
  } catch {
    // 覚えられない端末では、次に開いたときにまた出る
  }
}

// ---- P2: 控えの書き出し ----

function exportFileName() {
  const now = new Date();
  const two = (n) => String(n).padStart(2, "0");
  return `vault-backup-${now.getFullYear()}${two(now.getMonth() + 1)}${two(now.getDate())}-${two(now.getHours())}${two(now.getMinutes())}.zip`;
}

async function exportConfirmed() {
  const result = await requestOp("export-confirmed");
  if (!result.ok || !result.bytes) {
    setNotice("控えを書き出せませんでした");
    return;
  }
  const url = URL.createObjectURL(new Blob([result.bytes], { type: "application/zip" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = exportFileName();
  link.hidden = true;
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 60_000);
}

// ---- P3: Twelve Data の API キー ----

// 秘密の境界: キーは欄から取ったらすぐ欄を空にし、Worker に送ったらすぐ変数も空にする（返事を待たない）。
// 画面・コンソール・URL には出さない（返事の文は Worker が作る固定の日本語で、キーを含まない）
async function submitPriceKey(button) {
  const input = document.querySelector("#price-key");
  let key = input ? input.value.trim() : "";
  if (input) input.value = "";
  if (key === "") {
    await renderShellPage("/_shell/storage", ["API キーを入れてください"]);
    return;
  }
  button.disabled = true;
  const reply = requestOp("set-price-key", { key });
  key = "";
  const result = await reply;
  const message = result && result.ok ? "API キーを登録しました" : (result && result.text) || "API キーを登録できませんでした。通信できるときにもう一度試してください";
  if (currentTarget === "/_shell/storage") await renderShellPage("/_shell/storage", [message]);
  else setNotice(message);
}

// 見送った候補の値動き（成績の画面）。取得は Worker が行い、値は Python のメモリの中だけに持つ。
// 終わったら、まだ成績の画面にいれば、同じ位置のまま取り直して結果を出す
async function submitPassReview(button) {
  button.disabled = true;
  (button.querySelector(".act__text") ?? button).textContent = "値動きを取っています";
  const result = await requestOp("pass-review");
  if (currentTarget !== "/performance") return;
  await navigate(currentTarget, {
    note: result && result.ok ? null : "値動きを取れませんでした。通信できるときにもう一度試してください",
    refresh: true,
  });
}

// 置き場③のリポジトリとトークンの登録。トークンは欄から取ったらすぐ欄を空にし、送ったらすぐ変数も空にする（返事を待たない）
async function submitThird(button) {
  const repoInput = document.querySelector("#repo3-set");
  const repo = repoInput ? repoInput.value.trim() : "";
  const tokenInput = document.querySelector("#token3-set");
  let token = tokenInput ? tokenInput.value.trim() : "";
  if (tokenInput) tokenInput.value = "";
  button.disabled = true;
  const reply = requestOp("set-third", { repo, token });
  token = "";
  const result = await reply;
  const message =
    result && result.ok
      ? repo === ""
        ? "候補の株価の置き場を使わないようにしました"
        : "候補の株価の置き場を登録しました"
      : (result && result.text) || "株価の置き場を登録できませんでした。通信できるときにもう一度試してください";
  if (currentTarget === "/_shell/storage") await renderShellPage("/_shell/storage", [message]);
  else setNotice(message);
}

// ---- P2: 殻の画面のボタン ----

async function onShellAction(action, button) {
  switch (action) {
    case "reload":
      location.reload();
      return;
    case "confirm-open":
      button.disabled = true;
      post({ type: "confirm-open" });
      return;
    case "cancel-open":
      renderUnlock();
      if (workerState === "ready") setProgress("準備ができました");
      return;
    case "reregister":
      registerMode = true;
      renderUnlock();
      if (workerState === "ready") setProgress("準備ができました");
      return;
    case "cancel-register":
      registerMode = false;
      if (workerState === "unlocked") go(currentTarget === "/_shell/storage" ? "/_shell/storage" : "/system");
      else renderUnlock();
      return;
    case "passkey-unlock":
      await unlockWithPasskey();
      return;
    case "passkey-register":
      button.disabled = true;
      await registerPasskey();
      return;
    case "passkey-remove":
      button.disabled = true;
      {
        const result = await requestOp("passkey-remove");
        if (result && result.ok) refusePasskeyOffer(); // 自分でやめた端末に、また勧めない
        await renderShellPage("/_shell/storage", [
          result && result.ok ? "指紋で開くのをやめました" : "指紋で開くのをやめられませんでした。開き直してからもう一度試してください",
        ]);
      }
      return;
    case "export":
      await exportConfirmed();
      return;
    case "set-price-key":
      await submitPriceKey(button);
      return;
    case "pass-review":
      await submitPassReview(button);
      return;
    case "set-third":
      await submitThird(button);
      return;
    case "ask-resend":
      renderConfirm("resend");
      return;
    case "ask-accept":
      renderConfirm("accept");
      return;
    case "back-to-halted":
      if (haltedInfo) renderHalted(haltedInfo);
      return;
    case "do-resend":
    case "do-accept": {
      button.disabled = true;
      const result = await requestOp(action === "do-resend" ? "resend-confirmed" : "accept-latest");
      if (!result.ok && haltedInfo) {
        const text =
          OP_FAILED_TEXT[result.reason] || "実行できませんでした。通信できるときにもう一度試してください";
        renderHalted(haltedInfo, [text]);
      }
      return;
    }
    default:
      return;
  }
}

document.addEventListener("click", (event) => {
  const target = event.target instanceof Element ? event.target : null;
  const actionButton = target && target.closest("button[data-shell-action]");
  if (actionButton) {
    event.preventDefault();
    if (!actionButton.disabled) onShellAction(actionButton.dataset.shellAction, actionButton);
    return;
  }
  const copyButton = target && target.closest("button[data-shell-copy]");
  if (copyButton) {
    event.preventDefault();
    const area = document.getElementById(copyButton.dataset.shellCopy);
    if (!area) return;
    area.select();
    navigator.clipboard?.writeText(area.value).then(
      () => {
        (copyButton.querySelector(".act__text") ?? copyButton).textContent = "コピーしました";
      },
      () => {},
    );
  }
});

// ---- 試験の入口（?test=1 のときだけ）----

const testWaiters = new Map();
const testPoints = [];
if (TEST) {
  let testSeq = 0;
  // Worker に試験の操作を送り、返事を待つ。Worker が testError を返したら reject する（Playwright の evaluate が例外になる）
  const askWorker = (message, pick = (result) => result) =>
    new Promise((resolve, reject) => {
      const id = ++testSeq;
      testWaiters.set(id, (result) => (result.testError ? reject(new Error(result.testError)) : resolve(pick(result))));
      post({ ...message, type: "test", id });
    });
  window.__shellTest = {
    sent,
    responses,
    marks,
    // Worker から fetch させる（外への通信の対照の試験）。結果は {ok, error, violations}
    workerFetch(url) {
      return askWorker({ op: "fetch", url });
    },
    // Worker が受けた要求（method・target・headers・本文の文字）。秘密が要求に入っていないことの試験が読む
    workerReceived() {
      return askWorker({ op: "received" }, (result) => result.requests);
    },
    killWorker() {
      onWorkerDown("試験: Worker を止める");
    },
    setRequestTimeout(ms) {
      requestTimeoutMs = ms;
    },
    stallNextRequest(ms) {
      post({ type: "test", op: "stall", ms });
    },
    state: () => workerState,
    // P2: 持ち主の世代・保存の状態・止めた状態・Worker が知らせた試験の地点（pause-before-send など）
    ownerGen: () => ownerGen,
    saveStatus: () => saveState,
    halted: () => haltedInfo,
    testPoints: () => [...testPoints],
    closed: () => closed,
    // 取り上げられても Worker を止めない（止まらない Worker が書けないことの試験。判断 6）
    ignoreSteal(on = true) {
      ignoreSteal = Boolean(on);
    },
    // 端末の記録の平文の欄（試験が控えの変化を読む）。トークンの暗号文の中身は読まない
    deviceInfo: () => readDeviceInfo(),
    // 端末の記録をそのまま（試験が「書き換わっていない」ことを比べる。暗号文は長さだけにする）
    deviceRecord: async () => {
      const db = await openAppState();
      try {
        const record = await new Promise((resolve, reject) => {
          const request = db.transaction(DEVICE_STORE, "readonly").objectStore(DEVICE_STORE).get(DEVICE_KEY);
          request.onsuccess = () => resolve(request.result ?? null);
          request.onerror = () => reject(request.error);
        });
        if (!record) return null;
        const size = (value) => (value ? value.byteLength : 0);
        return {
          ...record,
          tokens_sealed: size(record.tokens_sealed),
          passkey: record.passkey ? { credential_id: record.passkey.credential_id, wrapped: size(record.passkey.wrapped_root) } : null,
        };
      } finally {
        db.close();
      }
    },
    // 控えの一式の {パス: blob の sha}
    deviceFiles: async () => {
      const db = await openAppState();
      try {
        return await new Promise((resolve, reject) => {
          const out = {};
          const cursor = db.transaction(FILES_STORE, "readonly").objectStore(FILES_STORE).openCursor();
          cursor.onsuccess = () => {
            const current = cursor.result;
            if (!current) {
              resolve(out);
              return;
            }
            out[current.key] = current.value.blob_sha;
            current.continue();
          };
          cursor.onerror = () => reject(cursor.error);
        });
      } finally {
        db.close();
      }
    },
    // 殻の変数に秘密が残っていないか（合言葉は P1 の例外として持つので数えない）
    heldSecrets: () => ({ register: pendingRegister !== null, prf: pendingPrf !== null }),
    lastWrite: () => lastWrite,
    // 再読み込み（37-resume.js）: 用意が済んだか・次の再読み込みで預けない（Service Worker が止まったのと同じ）
    reloadReady: () => reloadPass !== null && swRegistration !== null,
    skipHandoff() {
      reloadPass = null;
    },
    snapshotStatus: () => lastSnapshot,
    // いまの Worker に渡したスナップショットの方針（{identifier, buildSeq, healthPaths, restore, make, disabled}）
    snapshotInfo: () => currentSnapshot,
    // 次に作る Worker から効く壊れ方（worker.js の faults）
    setFaults(list) {
      snapshotFaults = list.map(String);
    },
    setSnapshotTimeout(ms) {
      snapshotTimeoutMs = ms;
    },
    // 数えている読み戻しの時間切れを、時間を待たずに今起こす（起こす時期を試験が決める）。数えていなければ false
    expireSnapshotTimeout() {
      if (!restoring || !restoreExpire) return false;
      clearTimeout(restoreTimer);
      restoreExpire();
      return true;
    },
    // 殻の「準備ができるまで送らない」を通さずに、解錠の伝言を Worker へ直接送る（Worker の側で拒むことの試験）
    rawUnlock(value) {
      post({ type: "unlock", passphrase: value });
    },
    // 前面に戻ったときの伝言を Worker へ送る（公開データと上書きの取り直し）
    refresh() {
      post({ type: "refresh" });
    },
    // 前面に戻ったときの取り直しの間隔（既定は 30 分）を縮める・前の確認の時刻を動かす（試験のとき）
    setRefreshAfter(ms) {
      refreshAfterMs = ms;
    },
    setLastRefreshAt(ms) {
      lastRefreshAt = ms;
    },
    priceStatus: () => priceState,
    // Worker からの伝言を殻が受けたことにする（price-status の文言・data-updated の取り直しを、Worker の状態に頼らず確かめる）
    injectWorkerMessage(message) {
      if (worker) onWorkerMessage(worker, message);
    },
    // Worker の試験の操作（unlock-count・try-save・entropy・random-states・break-urandom・shift-clock、P3 の market-*・queue-idle・facts-*・swap-core）。結果を返す
    workerOp(op, args = {}) {
      return askWorker({ ...args, op });
    },
    // いまの一式の識別子で続けて失敗した回数（IndexedDB の snapshot-failures）
    failureCount: () => (currentSnapshot ? failures(currentSnapshot.identifier) : Promise.resolve(null)),
    // 場面（35-scene.js・36-moves.js）: 今の場面の操作・描けない端末とみなしたか・解錠で光らせた区画の数
    scene: () => sceneHandle(),
    sceneless: () => sceneless,
    cells: () => ({ reached: cellsReached, sent: unlockSent }),
    // 読み戻し中に Worker が知らせた世代（snapshot-reading を受けてから準備ができるまで。無ければ null）
    restoringGeneration: () => (restoring ? restoring.generation : null),
    // restore:stall の Worker が、保存の本文を読み終えて止まった世代（まだなら null）
    stalledGeneration: () => stalledGeneration,
    // 応答を待っている要求の数（取り消した要求の応答も、届けば 0 に戻る）
    pendingCount: () => pending.size,
  };
}

// ---- Service Worker（オフライン用の保存）----

const OFFLINE_SAVING = "オフライン用の保存中";
const OFFLINE_READY = "オフラインで使えます";
const OFFLINE_FAILED = "オフライン用に保存できませんでした";
const STATUS_POLL_MS = 1000;
const STATUS_POLL_MAX = 60;

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

// Service Worker に {type: "status"} を送り、返事（{type: "status", offlineReady, buildId}）を待つ。
// 返事が無ければ null（Service Worker が無い・10 秒来ない）
function askStatus(registration) {
  return new Promise((resolve) => {
    const worker = registration.active;
    if (!worker) {
      resolve(null);
      return;
    }
    const channel = new MessageChannel();
    const timer = setTimeout(() => resolve(null), 10_000);
    channel.port1.onmessage = (event) => {
      clearTimeout(timer);
      resolve(event.data);
    };
    worker.postMessage({ type: "status" }, [channel.port2]);
  });
}

// 保存の途中で install が失敗した（照合が合わない・取れないファイルがある）。使える Service Worker が無いときだけ知らせる
function watchInstall(registration) {
  const watch = (worker) => {
    if (!worker) return;
    const check = () => {
      if (worker.state === "redundant" && !registration.active) setOffline(OFFLINE_FAILED);
    };
    worker.addEventListener("statechange", check);
    check();
  };
  watch(registration.installing ?? registration.waiting ?? registration.active);
  registration.addEventListener("updatefound", () => watch(registration.installing));
}

async function setupOffline() {
  if (!("serviceWorker" in navigator)) return;
  setOffline(OFFLINE_SAVING);
  let registration;
  try {
    registration = await navigator.serviceWorker.register("sw.js");
  } catch (error) {
    console.error("Service Worker を登録できません", error);
    setOffline(OFFLINE_FAILED);
    return;
  }
  watchInstall(registration);
  // install が終わって有効になるまで ready は返らない。その後に、全ファイルの保存がそろったかを聞く
  // （そろっていない・別の版の返事のときは、終わってから聞き直す）
  const ready = await navigator.serviceWorker.ready;
  swRegistration = ready; // 再読み込みのときに預ける相手（37-resume.js）
  for (let attempt = 0; attempt < STATUS_POLL_MAX; attempt += 1) {
    const status = await askStatus(ready);
    if (status && status.type === "status" && status.buildId === BUILD_ID && status.offlineReady) {
      setOffline(OFFLINE_READY);
      return;
    }
    await sleep(STATUS_POLL_MS);
  }
  setOffline(null); // 保存の状態を確かめられなかった（古い版のタブなど）
}

// ---- 前面に戻ったとき（P3 判断 26）----

// 前の確認から 30 分以上たっていれば、公開データと上書きと株価の取り直しを Worker に頼む
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState !== "visible" || workerState !== "unlocked" || closed) return;
  if (Date.now() - lastRefreshAt < refreshAfterMs) return;
  lastRefreshAt = Date.now();
  post({ type: "refresh" });
});

// ---- 起動 ----

function loadScreenScripts() {
  // 画面に差し込む script は取り除くので、画面の JS（文書全体への委譲）は殻が 1 度だけ読む
  for (const name of ["copy_prompt.js", "paste_answer.js"]) {
    const script = document.createElement("script");
    script.src = `${BASE}static/js/${name}`;
    document.head.append(script);
  }
}

// 個人データを開けるタブは 1 つだけ（判断 6）。取れなければ解錠させずに「別のタブで開いています」を出す
// 端末の記録（app-state）を開けない・読めないときの画面。原因を決めつけず、まず再読み込みを案内する
function renderDeviceError(error) {
  const newer = error && error.name === "VersionError";
  renderPanel({
    title: "この端末の記録を開けません",
    lines: newer
      ? ["新しいアプリで開いた記録があります。", "再読み込みして、新しいアプリで開いてください。"]
      : [
          "この端末の記録を読めませんでした。再読み込みしてください。",
          "直らなければ、ブラウザの設定でこのサイトのデータを消します。",
          "消した後は、この端末を登録し直してください。",
          "この端末の控えと、確かめ中の記録も消えます。",
          "置き場にあるあなたのデータは消えません。",
        ],
    buttons: [{ label: "再読み込み", action: "reload", primary: true }],
    section: "device_error",
    progress: false,
  });
  mark("form");
}

async function startPersonal(steal = false) {
  const taking = steal ? null : takeHandoff(); // 再読み込みの前の画面が預けたもの（37-resume.js）
  let gen = null;
  try {
    gen = await acquireActive(steal);
  } catch (error) {
    // 端末の記録（app-state）を開けない。別のタブのせいではないので、そう見せない
    console.error("personal-active を取れません", error);
    renderDeviceError(error);
    return;
  }
  if (gen === null) {
    renderPanel({
      title: "別のタブで開いています",
      lines: ["開けるタブは 1 つだけです。", "こちらで開くと、前のタブは閉じます。"],
      buttons: [{ label: "こちらで開く", action: "take-over", primary: true }],
      section: "other_tab",
    });
    mark("form");
    return;
  }
  try {
    deviceInfo = await readDeviceInfo();
  } catch (error) {
    // 読めないのを「未登録」と見なすと、登録の画面へ進んでしまう。止めて原因を示す
    console.error("端末の記録を読めません", error);
    renderDeviceError(error);
    return;
  }
  const handed = deviceInfo.registered ? await taking : null;
  if (closed) return; // 待つ間に、別のタブに移った
  if (handed) {
    resumeWith(handed);
    return;
  }
  renderUnlock();
  if (workerState === "ready") setProgress("準備ができました");
  await unlockWithPasskey({ atStart: true });
}

document.addEventListener("click", (event) => {
  const button = event.target instanceof Element ? event.target.closest('button[data-shell-action="take-over"]') : null;
  if (!button) return;
  button.disabled = true;
  startPersonal(true);
});

startPersonal();
loadScreenScripts();
renderMeasure();
startWorker();
setupOffline();
