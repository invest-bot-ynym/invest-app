// 殻。画面の移動（リンク・フォーム）を横取りして Web Worker の中のアプリへ渡し、返ってきた HTML で画面を差し替える。
// 計画: docs/plans/2026-12-08-browser-runtime-p1.md Task 5。
// 画面の場所は URL のハッシュ（#/holdings?…）に持つ（再読み込みで置き場が 404 を返さないようにするため）。
// ⚠ 合言葉は殻のメモリだけが持つ。HTML・Worker への要求・ログには載せない（解錠の伝言にだけ入る）。
// ⚠ トークンと PRF の出力は、入力欄に打たれている間と Worker に送るまでだけ持ち、送ったらすぐ欄と変数を空にする
//   （P2 の計画 docs/plans/2026-12-09-browser-runtime-p2.md の Global Constraints「秘密の境界」・Task 9）。
const BUILD_ID = "7b4b63d9f67775e2";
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
  pyodide: "Python を読み込んでいます",
  parts: "部品を展開しています",
  app: "アプリを用意しています",
  python: "アプリを組み立てています",
  "first-after-update": "更新の後の最初の起動です。少し時間がかかります",
  saving: "更新の後の最初の起動: 次から速く起動する準備をしています",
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
let pendingPrf = null; // 準備の前に取ったパスキーの PRF の出力（同じ）
let needUnlockScreen = false; // 合言葉を持たずに Worker を作り直した（準備ができたら解錠の画面を出す）
let saveState = null; // Worker が最後に知らせた保存の状態 {kind, saved_at}
let priceState = null; // Worker が最後に知らせた株価の状態 {kind, last}（P3）
let lastRefreshAt = 0; // 公開データ・上書き・株価の取り直しを Worker に頼んだ最後の時刻（前面に戻ったときの判断。判断 26）
const REFRESH_AFTER_MS = 30 * 60 * 1000;
let refreshAfterMs = REFRESH_AFTER_MS; // 試験のときだけ縮める
let haltedInfo = null; // Worker が最後に知らせた止めた状態
let queuedNote = null; // 次に画面を出した後に出す知らせ（確かめ中の決着など）
let lastWrite = null; // 書き込みの控え（入力を残す画面のため）{from, fields: [{label, value, file}]}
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
    button.className = "btn shell-notice__button";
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

// ISO 8601 の日時を、この端末の時刻で "YYYY-MM-DD HH:MM" にする（読めなければ "—"）
function formatTime(iso) {
  const moment = new Date(String(iso ?? ""));
  if (Number.isNaN(moment.getTime())) return "—";
  const two = (n) => String(n).padStart(2, "0");
  return `${moment.getFullYear()}-${two(moment.getMonth() + 1)}-${two(moment.getDate())} ${two(moment.getHours())}:${two(moment.getMinutes())}`;
}

const versionText = (version) => (version ? `通し番号 ${version.seq}・${formatTime(version.saved_at)}` : "—");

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
      return `? オフライン（見るだけ）。最新と照らしていない（控えの保存: ${formatTime(status.saved_at)}）`;
    case "halted":
      return ""; // 止めた画面が理由を示すので、状態の行は出さない
    default:
      return "";
  }
}

function setSaveStatus(status) {
  saveState = status;
  const text = status ? saveStatusText(status) : "";
  saveEl.textContent = text;
  saveEl.hidden = !text;
  saveEl.dataset.kind = status ? status.kind : "";
}

// 株価の状態の 1 行（ok は何も出さない）。last は前回の取引日（YYYY-MM-DD）か null
function priceStatusText(status) {
  switch (status.kind) {
    case "fetching":
      return "↻ 株価を取得中…";
    case "failed":
      return status.last ? `! 株価を取得できていません（前回: ${status.last} の取引日）` : "! 株価を取得できていません";
    case "no-key":
      return "? 株価の API キーが未登録です";
    case "daily-cap":
      return "! 本日の取得の上限に達しました";
    default:
      return "";
  }
}

function setPriceStatus(status) {
  priceState = status;
  const text = status ? priceStatusText(status) : "";
  priceEl.textContent = text;
  priceEl.hidden = !text;
  priceEl.dataset.kind = status ? status.kind : "";
}

// 入力の途中か（今の画面のフォームに打った文字・選んだファイル・変えた選択がある、または書き込みを送っている最中）。
// 途中なら、公開データが替わっても画面を取り直さない（打った文字を消さないため）
function inputInProgress() {
  if (submitting || pending.size > 0) return true;
  for (const control of document.querySelectorAll("main input, main textarea, main select")) {
    if (control instanceof HTMLInputElement) {
      if (control.type === "file") {
        if (control.files && control.files.length > 0) return true;
      } else if (control.type === "checkbox" || control.type === "radio") {
        if (control.checked !== control.defaultChecked) return true;
      } else if (control.type !== "hidden" && control.type !== "submit" && control.value !== control.defaultValue) {
        return true;
      }
    } else if (control instanceof HTMLTextAreaElement) {
      if (control.value !== control.defaultValue) return true;
    } else if (control instanceof HTMLSelectElement) {
      if ([...control.options].some((option) => option.selected !== option.defaultSelected)) return true;
    }
  }
  return false;
}

// オフライン用の保存の状態（画面の端の小さな 1 行）。null で消す
function setOffline(text) {
  offlineEl.textContent = text ?? "";
  offlineEl.hidden = text === null;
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
  "a", "article", "button", "dd", "details", "div", "dl", "dt", "fieldset", "form",
  "h1", "h2", "h3", "h4", "header", "input", "label", "legend", "li", "main", "nav", "ol",
  "option", "p", "section", "select", "span", "summary", "table", "tbody", "td", "textarea",
  "th", "thead", "tr", "ul",
  "svg", "title", "desc", "rect", "line", "polyline", "circle", "text",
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

function replaceScreen(html) {
  const doc = new DOMParser().parseFromString(html, "text/html");
  sanitize(doc);
  document.title = doc.title || document.title;
  for (const child of [...document.body.children]) if (child !== overlay) child.remove();
  const nodes = [...doc.body.childNodes].map((node) => document.importNode(node, true));
  for (const link of nodes.flatMap((node) => (node.querySelectorAll ? [...node.querySelectorAll('a[target="_blank"]')] : []))) {
    link.setAttribute("rel", "noopener noreferrer");
  }
  for (const node of nodes) if (node.matches?.('a[target="_blank"]')) node.setAttribute("rel", "noopener noreferrer");
  // prepend(...nodes) は子が多いと引数の展開でスタックが溢れる（chaos-tester の 5 MB の例）ので、断片にまとめて 1 回で足す
  const fragment = document.createDocumentFragment();
  for (const node of nodes) fragment.append(node);
  document.body.prepend(fragment);
  window.scrollTo(0, 0);
}

function esc(text) {
  return text.replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
}

function messageLines(messages) {
  return messages.length
    ? `<div class="unlock__status" data-section="unlock_status">${messages
        .map(
          (m) =>
            `<p class="form-field__error unlock__message" data-section="unlock_message"><span class="sym" aria-hidden="true">!</span><span>${esc(m)}</span></p>`,
        )
        .join("")}</div>`
    : "";
}

// 解錠の画面の枠（P5 で消したサーバーの src/templates/unlock.html と同じ構造・クラス。意匠は変えない）
// progress=false: 先へ進めない画面（端末の記録を開けない）では、起動の進み具合を出さない
function unlockFrame({ title, messages = [], body, section = "unlock", progress = true }) {
  return `<!doctype html><html><head><title>解錠 — investment-dashboard</title></head><body>
    <main class="scroll-area unlock" data-section="${section}">
      <div class="seal seal--lg unlock__seal" aria-hidden="true">封</div>
      <div class="section__head unlock__head${messages.length ? " unlock__head--status" : ""}">
        <p class="section__label" aria-hidden="true">SEALED RECORD</p>
        <div class="section__titles">
          <h1 class="section__title unlock__title">${esc(title)}</h1>
        </div>
        <div class="section__rule" aria-hidden="true"></div>
      </div>
      ${messageLines(messages)}
      ${body}
      ${progress ? `<p class="unlock__saved sub shell-progress" data-section="boot_progress" role="status"></p>` : ""}
    </main></body></html>`;
}

const field = (id, label, { type = "password", autocomplete = "off", value = "", hint = "" } = {}) => `
        <div class="form-field">
          <label class="form-field__label" for="${id}">${esc(label)}</label>
          <input class="form-field__input" id="${id}" name="${id}" type="${type}" autocomplete="${autocomplete}" spellcheck="false" value="${esc(value)}" />
          ${hint ? `<p class="form-field__hint sub">${esc(hint)}</p>` : ""}
        </div>`;

// 合言葉の画面。登録済みの端末は合言葉（とパスキー）、初めての端末・登録し直しはリポジトリとトークンも聞く（Task 9）
function renderUnlock(messages = [], { offerReregister = false } = {}) {
  const register = registerMode || !(deviceInfo && deviceInfo.registered);
  let body;
  if (register) {
    body = `
      <form class="unlock__form" method="post" action="/unlock" data-shell-unlock data-mode="register">
        ${field("repo", "置き場②のリポジトリ（owner/name）", { type: "text", value: deviceInfo ? deviceInfo.repo : "" })}
        ${field("token", "置き場②のトークン")}
        ${field("repo3", "置き場③のリポジトリ（owner/name・任意）", { type: "text", value: deviceInfo ? deviceInfo.pricesRepo : "" })}
        ${field("token3", "置き場③のトークン（任意）")}
        ${field("passphrase", "合言葉", { autocomplete: "current-password" })}
        <button class="btn btn--primary btn--block" type="submit">登録して開く</button>
      </form>
      ${deviceInfo && deviceInfo.registered ? `<button class="btn btn--outline btn--block unlock__alt" type="button" data-shell-action="cancel-register">登録し直すのをやめる</button>` : ""}`;
  } else {
    const passkey = deviceInfo.passkey && "PublicKeyCredential" in window;
    body = `
      <form class="unlock__form" method="post" action="/unlock" data-shell-unlock data-mode="unlock">
        <div class="form-field">
          <label class="form-field__label" for="passphrase">合言葉</label>
          <input class="form-field__input" id="passphrase" name="passphrase" type="password" autocomplete="current-password" autofocus />
        </div>
        <button class="btn btn--primary btn--block" type="submit">解錠する</button>
      </form>
      ${passkey ? `<button class="btn btn--outline btn--block unlock__alt" type="button" data-shell-action="passkey-unlock">指紋で開く</button>` : ""}
      <p class="unlock__version sub" data-section="confirmed_version">この端末が最後に確かめた版: ${esc(versionText(deviceInfo.confirmed))}</p>
      ${offerReregister ? `<button class="btn btn--outline btn--block unlock__alt" type="button" data-shell-action="reregister">この端末を登録し直す</button>` : ""}`;
  }
  replaceScreen(unlockFrame({ title: register ? "この端末を登録します" : "合言葉を入れてください", messages, body }));
  (document.querySelector(register ? "#repo" : "#passphrase") || document.querySelector("#passphrase"))?.focus();
  mark("form");
}

// 解錠の画面の形で、文と操作のボタンだけを出す（確認・止めた状態・別のタブ など）
function renderPanel({ title, lines = [], messages = [], buttons = [], section, progress = true }) {
  const text = lines.map((line) => `<p class="unlock__text" data-section="${section}_text">${esc(line)}</p>`).join("");
  const actions = buttons
    .map(
      ({ label, action, primary = false, disabled = false }) =>
        `<button class="btn ${primary ? "btn--primary" : "btn--outline"} btn--block unlock__alt" type="button" data-shell-action="${action}"${disabled ? " disabled" : ""}>${esc(label)}</button>`,
    )
    .join("");
  replaceScreen(unlockFrame({ title, messages, body: `${text}<div class="unlock__actions">${actions}</div>`, section, progress }));
}

function setProgress(text) {
  const el = document.querySelector('[data-section="boot_progress"]');
  if (el) el.textContent = text;
}

function setUnlockBusy(busy) {
  const form = document.querySelector("[data-shell-unlock]");
  if (!form) return;
  for (const control of form.querySelectorAll("input, button")) control.disabled = busy;
}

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
        setNotice("新しい版があります。再読み込みしてください", [{ label: "再読み込み", onClick: () => location.reload() }]);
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

// 新しい Worker で起動し直す。合言葉を持っていれば、準備ができたら自動で解錠する
// （パスキーで開いた・登録の途中などで合言葉を持たないときは、準備ができたら解錠の画面を出す）
function restartWorker(note = null) {
  if (closed) return;
  const wasUnlocked = workerState === "unlocked";
  stopWorker();
  workerState = "booting";
  restartNote = note;
  pendingUnlock = passphrase !== null;
  needUnlockScreen = passphrase === null && wasUnlocked;
  if (passphrase === null) clearNotice();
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
    transfer.push(pendingPrf);
    pendingPrf = null;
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

// 公開データが替わった（data-updated）。取り直すのは、今の画面が殻の画面でなく、入力の途中でないときだけ
async function onDataUpdated() {
  if (workerState !== "unlocked" || closed || haltedInfo) return;
  if (currentTarget.startsWith("/_shell/")) return; // 殻の画面は公開データを使わない
  if (inputInProgress()) {
    const target = currentTarget;
    setNotice("入力の途中のため、今の画面は取り直していません", [
      { label: "新しいデータがあります（再読み込み）", onClick: () => navigate(target) },
    ]);
    return;
  }
  // 出ていた知らせ（確かめ中の決着など）は、取り直した後も残す。画面は同じ位置のまま
  const note = noticeEl.hidden || noticeEl.querySelector("button") ? null : noticeEl.textContent.replace(/^!/, "");
  const top = window.scrollY;
  await navigate(currentTarget, { note });
  window.scrollTo(0, top);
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
  stopWorker();
  workerState = "booting";
  clearNotice();
  setSaveStatus(null);
  renderPanel({ title: "別のタブに移りました", lines: ["このタブは閉じられました。別のタブで開いています"], section: "closed" });
}

function onWorkerMessage(source, message) {
  if (source !== worker) return;
  switch (message.type) {
    case "progress": {
      // 準備の前に合言葉を送ってあれば、段が進んでも「準備ができたら解錠します」を消さない（起動の遅い端末で上書きされていた）
      const stage = STAGE_LABELS[message.stage] ?? message.stage;
      setProgress(pendingUnlock ? `${stage}。準備ができたら解錠します` : stage);
      break;
    }
    case "ready":
      clearTimeout(bootTimer);
      clearTimeout(restoreTimer);
      restoring = null;
      workerState = "ready";
      mark("ready");
      setProgress("準備ができました");
      if (pendingUnlock && ownerGen !== null) {
        setProgress("解錠しています");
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
      {
        // 作り直した後の知らせ・確かめ中の決着は、開き直した画面が出た後も残す（次の操作の画面で消える）
        const note = restartNote || queuedNote;
        restartNote = null;
        queuedNote = null;
        if (note) setNotice(note);
        else clearNotice();
        navigate(routeFromHash(), { first: true, note });
      }
      readDeviceInfo()
        .then((info) => {
          deviceInfo = info;
        })
        .catch(() => {});
      break;
    case "unlock-failed":
      onUnlockFailed(message.reason);
      break;
    case "confirm-latest":
      // 初めての端末: 置き場の最新を信じるしかないことを、通し番号と日時で見せてから開く（設計 5-4）
      renderPanel({
        title: "この版で開きます",
        lines: [`置き場の最新: ${versionText(message)}。この版で開きます`],
        buttons: [
          { label: "開く", action: "confirm-open", primary: true },
          { label: "やめる", action: "cancel-open" },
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
      setNotice("新しい版があります。再読み込みしてください", [{ label: "再読み込み", onClick: () => location.reload() }]);
      break;
    case "version-mismatch":
      // 保存はしていない（Worker が止めた）。Worker は動かしたまま、新しい一式を読み込む再読み込みを促す
      setNotice("新しい版のアプリがあります。再読み込みしてください", [{ label: "再読み込み", onClick: () => location.reload() }]);
      break;
    case "network-error":
      stopWorker();
      setNotice("通信できません", [{ label: "再試行", onClick: () => restartWorker() }]);
      break;
    case "data-missing":
      // 公開データを取れず、この端末にも前の版が無い（P3 判断 16）。起動を止める
      stopWorker();
      setNotice("公開データを取得できません。通信を確かめてから、もう一度試してください", [
        { label: "再試行", onClick: () => restartWorker() },
      ]);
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
  "wrong-passphrase": "合言葉が違います（合っているときは、置き場の最新が壊れているおそれがあります）",
  // 前の合言葉で封じたトークンを開けない＝合言葉が違うか、PC の道具で合言葉を変えた後（Review Focus 5）
  "token-unopenable": "合言葉が違うか、合言葉が変わりました。変えたときは、前の合言葉で開くと続きを確かめられます",
  "token-invalid": "トークンが無効です。登録し直してください",
  unreachable: "置き場に届きません",
  passkey: "指紋で開けませんでした。合言葉で開いてください",
  "bad-input": "リポジトリ（owner/name）と置き場②のトークンを入れてください（置き場③のリポジトリも owner/name の形です）",
  "not-registered": "この端末はまだ登録されていません",
  unsure: "前回の書き込みが保存されたかを確かめています。通信できるときに開き直してから登録し直してください",
  "not-ready": "準備中です。少し待ってからもう一度送ってください",
  error: "解錠できませんでした。アプリを開けませんでした",
};

function onUnlockFailed(reason) {
  passphrase = null;
  pendingUnlock = false;
  pendingRegister = null;
  pendingPrf = null;
  const text = UNLOCK_FAILED_TEXT[reason] ?? "解錠できませんでした";
  restartNote = null;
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
      <p class="unlock__text" data-section="rekey_text">置き場の版が、この端末と別の合言葉で保存されています（合言葉を変えたか、すり替えのおそれ）。新しい合言葉を入れてください</p>
      <form class="unlock__form" method="post" action="/unlock" data-shell-newpass>
        ${field("new-passphrase", "新しい合言葉", { autocomplete: "new-password" })}
        <button class="btn btn--primary btn--block" type="submit">開く</button>
      </form>`;
  replaceScreen(unlockFrame({ title: "新しい合言葉を入れてください", body, section: "rekey" }));
  document.querySelector("#new-passphrase")?.focus();
}

// 止めた画面の「送り直す」「受け入れる」が失敗したときの文（Worker の op-result の reason）。無い理由は通信の失敗の文
const OP_FAILED_TEXT = {
  token: "トークンが無効です。登録し直してください",
  "no-local": "この端末の控えを開けないため、送り直せません。",
  corrupt: "置き場の最新を開けないため、受け入れられません。",
  "version-mismatch": "新しい版のアプリがあります。再読み込みしてください",
};

const HALT_TEXT = {
  rollback: (info) =>
    `置き場の最新（${versionText(info.latest)}）が、この端末が最後に確かめた版（${versionText(info.confirmed)}）より古くなっています。置き場の履歴が巻き戻されたおそれがあります。`,
  fork: (info) =>
    `${info.variant === "nokey" ? "合言葉を変えた後の版で、この端末の控えからの続きを確かめられません（前の合言葉で開けば確かめられます）。" : ""}置き場の最新が、この端末が最後に確かめた版の続きではありません。分岐か、すり替えのおそれがあります。（置き場: ${versionText(info.latest)}／この端末: ${versionText(info.confirmed)}）`,
  corrupt: () => "置き場の最新を開けません。壊れているか、別の合言葉で保存された版です。",
  missing: () => "置き場が見つかりません。リポジトリの名前と、トークンの範囲を確かめてください。",
  empty: () => "置き場にまだ個人データがありません。PC の道具（python -m tools.personal_vault seal-initial）で最初の版を置いてください。",
};

// 止めた画面（設計 5-4・判断 14・15）
function renderHalted(info, messages = []) {
  const text = (HALT_TEXT[info.reason] ?? (() => "置き場の確認で止めました。"))(info);
  const buttons = [];
  if (info.reason !== "missing" && info.reason !== "empty" && info.confirmed) {
    buttons.push({ label: "端末の控えを書き出す", action: "export" });
  }
  if (info.canResend) buttons.push({ label: "この端末の控えから送り直す", action: "ask-resend" });
  if (info.canAccept) buttons.push({ label: "置き場の最新を受け入れる（この端末の控えを置き換える）", action: "ask-accept" });
  if (info.reason === "missing") buttons.push({ label: "トークンを登録し直す", action: "reregister", primary: true });
  renderPanel({ title: "置き場の確認で止めました", lines: [text], messages, buttons, section: "halted" });
}

function renderConfirm(kind) {
  const info = haltedInfo || {};
  const lines =
    kind === "resend"
      ? [
          `この端末の控え（${versionText(info.confirmed)}）を、新しい版（通し番号 ${info.confirmed ? info.confirmed.seq + 1 : "—"}）として置き場に送ります。`,
          "控えより後の版を見ていた端末は、開くときに止まります（その端末では「置き場の最新を受け入れる」を選んでください）。",
        ]
      : [`置き場の最新（${versionText(info.latest)}）を正しい版として受け入れ、この端末の控えを置き換えます。`];
  renderPanel({
    title: kind === "resend" ? "控えから送り直します" : "置き場の最新を受け入れます",
    lines,
    buttons: [
      { label: "実行する", action: kind === "resend" ? "do-resend" : "do-accept", primary: true },
      { label: "やめる", action: "back-to-halted" },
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
  location.hash = hash;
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

// 移動 1 回分。最後に始めた移動だけが画面に出る（前の応答は捨てる。Worker は最後まで処理する）
async function navigate(target, { method = "GET", headers = [], body = new ArrayBuffer(0), first = false, note = null } = {}) {
  if (workerState !== "unlocked") {
    showNotReady();
    return;
  }
  if (target.split("?", 1)[0].startsWith("/_shell/")) {
    // 殻の画面（Python に渡さない。Task 9）。試験が読む応答の記録には、殻が出した画面として残す
    const shellToken = ++navToken;
    await renderShellPage(target.split("?", 1)[0]);
    if (shellToken !== navToken) return; // 後から始めた移動に譲った
    responses.push({ target: target.split("?", 1)[0], status: 200, shell: true });
    if (note) setNotice(note);
    if (first) mark("home");
    return;
  }
  const token = ++navToken;
  let current = target;
  let response = await sendRequest(method, current, headers, body);
  let redirected = false;
  for (let hops = 0; response && token === navToken; hops += 1) {
    const next = response.status >= 300 && response.status < 400 ? locationOf(response) : null;
    if (next === null) break;
    const internal = resolveInternal(next);
    if (internal === null || hops >= MAX_REDIRECTS) {
      response = { status: 0, headers: [], body: new ArrayBuffer(0), unusable: true };
      break;
    }
    current = internal;
    redirected = true;
    response = await sendRequest("GET", current, [], new ArrayBuffer(0));
  }
  if (response === null || token !== navToken) return; // 作り直した Worker か、後から始めた移動に譲った
  responses.push({ target: current, status: response.status });
  if (response.keepInput) {
    // 当てなかった・送れなかった書き込み。入力を残す画面を出す（判断 21）
    renderKeepInput(String(response.keepInput));
  } else {
    renderResponse(response, current);
  }
  const queued = queuedNote;
  queuedNote = null;
  if ((note || queued) && !response.unusable) setNotice(note || queued);
  if (redirected && !response.unusable) setHash(current);
  if (first) mark("home");
  if (MEASURE && first) post({ type: "diag-request" });
}

function renderResponse(response, target) {
  if (response.unusable || !contentType(response).startsWith("text/html")) {
    setNotice("表示できない応答です");
    return;
  }
  clearNotice();
  replaceScreen(decodeBody(response));
  currentTarget = target;
}
let currentTarget = "/";

function go(target) {
  const hash = `#${target}`;
  if (location.hash === hash) navigate(target);
  else location.hash = hash;
}

window.addEventListener("hashchange", () => {
  if (ignoreHash !== null && location.hash === ignoreHash) {
    ignoreHash = null;
    return;
  }
  ignoreHash = null;
  if (workerState === "unlocked") navigate(routeFromHash());
});

// ---- リンクとフォームの横取り ----

document.addEventListener("click", (event) => {
  if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  const anchor = event.target instanceof Element ? event.target.closest("a[href]") : null;
  if (!anchor || anchor.hasAttribute("target") || anchor.hasAttribute("download")) return;
  const href = anchor.getAttribute("href");
  if (href.startsWith("#")) return;
  const url = new URL(href, location.href);
  if (url.origin !== location.origin || url.pathname.startsWith("/b/")) return;
  event.preventDefault();
  if (workerState !== "unlocked") {
    showNotReady();
    return;
  }
  go(url.pathname + url.search);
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
    setNotice("表示できない応答です");
    return;
  }
  const data = new FormData(form, submitter ?? undefined);
  if (method === "GET") {
    const query = new URLSearchParams([...data].filter(([, value]) => typeof value === "string"));
    go(`${action.split("?", 1)[0]}${query.size ? `?${query}` : ""}`);
    return;
  }
  lastWrite = { from: currentTarget, fields: describeFields(form, data) };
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

// 入力を残す画面のために、送るフォームの文字の欄（見出しと値）とファイルの名前を控える。
// 利用者が打っていない隠しの欄と、空の欄は出さない（打ち直すときに要るのは、打った文字だけ）
function describeFields(form, data) {
  const elementOf = (name) => {
    const control = form.elements.namedItem(name);
    return control instanceof RadioNodeList ? control[0] : control;
  };
  const labelOf = (element, name) => {
    const label = element && element.id ? form.querySelector(`label[for="${CSS.escape(element.id)}"]`) : null;
    return label ? label.textContent.trim() : name;
  };
  const fields = [];
  for (const [name, value] of data) {
    const element = elementOf(name);
    if (element && element.type === "hidden") continue;
    if (element && (element.type === "radio" || element.type === "checkbox")) {
      // 選んだもの（打った文字ではない）。見出しは fieldset の legend、値は選んだ項目のラベルの文字
      const chosen = [...form.querySelectorAll(`input[name="${CSS.escape(name)}"]`)].find((input) => input.value === value);
      const legend = element.closest("fieldset")?.querySelector("legend");
      const label = chosen?.closest("label")?.textContent.trim() || value;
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

// 今の画面のボトムナビを写す（殻の画面からもほかの画面へ移れるように）。今いる画面の印は外す
function currentNavHtml() {
  const nav = document.querySelector("nav.bottom-nav");
  if (!nav) return "";
  const copy = nav.cloneNode(true);
  for (const item of copy.querySelectorAll(".is-current")) {
    item.classList.remove("is-current");
    item.removeAttribute("aria-current");
  }
  return copy.outerHTML;
}

// ボトムナビの項目（表示名, 行き先）。src/view/nav.py の NAV_ITEMS と同じ並びと値にする（tests/test_shell_nav_items.py が照らす）
const SHELL_NAV_ITEMS = [
  ["法廷", "/"],
  ["保有・候補", "/holdings"],
  ["銘柄捜査", "/screening"],
  ["検証記録", "/history"],
  ["資料室", "/settings"],
];

// 殻の画面に付けるボトムナビ。今の画面のものを写す。今の画面に無いとき（開き直したときに URL が殻の画面のままで、
// 合言葉の画面から直接入った）は、上の項目から src/templates/base.html と同じ形で組み立てる（2026-12-20、スマホで
// 「保存と端末」からほかの画面へ移れなかった）。どちらも、ほかの画面と同じく replaceScreen が無害化する
function navHtmlForShell() {
  const here = currentNavHtml();
  if (here) return here;
  const items = SHELL_NAV_ITEMS.map(
    ([label, href]) => `<a class="bottom-nav__item" href="${esc(href)}"><span class="bottom-nav__label">${esc(label)}</span></a>`,
  ).join("");
  return `<nav class="bottom-nav" aria-label="主要な画面">${items}</nav>`;
}

function shellScreen(title, content, nav) {
  return `<!doctype html><html><head><title>${esc(title)} — investment-dashboard</title></head><body>
    <main class="scroll-area">
      <header class="screen-head"><h1 class="screen-head__title">${esc(title)}</h1></header>
      ${content}
    </main>${nav}</body></html>`;
}

// 当てなかった・送れなかった書き込みの画面（判断 21）。送った文字の欄を読み取り専用で並べ、コピーできるようにする
function renderKeepInput(text) {
  const write = lastWrite || { from: currentTarget, fields: [] };
  const rows = write.fields
    .map((entry, index) =>
      entry.file
        ? `<p class="sub keep-input__file" data-section="keep_input_file">${esc(entry.label)}: ${esc(entry.value)}（ファイルはもう一度選んでください）</p>`
        : entry.choice
          ? `<p class="keep-input__choice" data-section="keep_input_choice"><span class="form-field__label">${esc(entry.label)}</span> ${esc(entry.value)}</p>`
          : `<div class="form-field keep-input__field">
            <label class="form-field__label" for="keep-input-${index}">${esc(entry.label)}</label>
            <textarea class="form-field__input keep-input__value" id="keep-input-${index}" readonly rows="${Math.min(12, Math.max(2, entry.value.split("\n").length))}">${esc(entry.value)}</textarea>
            <button class="btn btn--outline keep-input__copy" type="button" data-shell-copy="keep-input-${index}">コピー</button>
          </div>`,
    )
    .join("");
  const content = `
      <section class="section" data-section="keep_input">
        <p class="form-field__error" data-section="keep_input_message"><span class="sym" aria-hidden="true">!</span><span>${esc(text)}</span></p>
        <div class="card">${rows || `<p class="sub">残せる入力はありません。</p>`}</div>
        <p class="note"><a href="${esc(write.from)}" data-section="keep_input_back">元の画面へ戻る</a></p>
      </section>`;
  replaceScreen(shellScreen("保存していません", content, currentNavHtml()));
}

const sectionHead = (title, label) => `
        <div class="section__head">
          <p class="section__label" aria-hidden="true">${esc(label)}</p>
          <div class="section__titles"><h2 class="section__title">${esc(title)}</h2></div>
          <div class="section__rule" aria-hidden="true"></div>
        </div>`;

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
async function renderShellPage(path, messages = []) {
  if (path !== "/_shell/storage") {
    replaceScreen(shellScreen("見つかりません", `<section class="card"><p>この画面はありません。</p><p class="note"><a href="/">ホームへ戻る</a></p></section>`, navHtmlForShell()));
    currentTarget = path;
    return;
  }
  const nav = navHtmlForShell();
  const token = navToken; // 端末の記録を読む間に別の画面へ移ったら、後から描いて上書きしない
  const info = await readDeviceInfo();
  if (token !== navToken) return;
  deviceInfo = info;
  const unsure = deviceInfo.unsure;
  const canPasskey = "PublicKeyCredential" in window;
  const notes = messages
    .map((m) => `<p class="saved-note" role="status" data-section="storage_message">${esc(m)}</p>`)
    .join("");
  const content = `
      ${notes}
      <section class="section" data-section="storage_status">${sectionHead("保存の状態", "STATUS")}
        <div class="card">
          <p data-section="storage_confirmed">最後に確かめた版: ${esc(versionText(deviceInfo.confirmed))}</p>
          ${unsure ? `<p class="form-field__error" data-section="storage_unsure"><span class="sym" aria-hidden="true">?</span><span>確かめ中の書き込み: ${esc(unsure.label)}</span></p>` : ""}
          ${saveState ? `<p class="sub" data-section="storage_save">${esc(saveStatusText(saveState))}</p>` : ""}
        </div>
      </section>
      <section class="section" data-section="storage_backup">${sectionHead("控え", "BACKUP")}
        <div class="card">
          <button class="btn btn--outline btn--block" type="button" data-shell-action="export">端末の控えを書き出す</button>
        </div>
      </section>
      <section class="section" data-section="storage_passkey">${sectionHead("指紋で開く", "PASSKEY")}
        <div class="card">
          ${
            deviceInfo.passkey
              ? `<button class="btn btn--outline btn--block" type="button" data-shell-action="passkey-remove">指紋で開くのをやめる</button>`
              : `<button class="btn btn--outline btn--block" type="button" data-shell-action="passkey-register"${canPasskey ? "" : " disabled"}>指紋で開けるようにする</button>`
          }
        </div>
      </section>
      <section class="section" data-section="storage_device">${sectionHead("この端末の登録", "DEVICE")}
        <div class="card">
          <p class="sub">置き場②: ${esc(deviceInfo.repo || "—")}</p>
          <button class="btn btn--outline btn--block" type="button" data-shell-action="reregister"${unsure ? " disabled" : ""}>トークンを登録し直す</button>
          ${unsure ? `<p class="sub" data-section="storage_reregister_blocked">確かめ中の書き込みがある間は登録し直せません。通信できるときに開き直して、先に決着させてください。</p>` : ""}
        </div>
      </section>
      <section class="section" data-section="storage_repo3">${sectionHead("置き場③", "PRICES REPO")}
        <div class="card">
          ${field("repo3-set", "置き場③のリポジトリ（owner/name。空なら使わない）", { type: "text", value: deviceInfo.pricesRepo })}
          ${field("token3-set", "置き場③のトークン")}
          <button class="btn btn--outline btn--block unlock__alt" type="button" data-shell-action="set-third"${unsure ? " disabled" : ""}>置き場③を登録する</button>
        </div>
      </section>
      <section class="section" data-section="storage_price_key">${sectionHead("株価の API キー", "PRICES")}
        <div class="card">
          ${field("price-key", "Twelve Data の API キー", { autocomplete: "off" })}
          <button class="btn btn--outline btn--block unlock__alt" type="button" data-shell-action="set-price-key">キーを登録する</button>
        </div>
      </section>`;
  const typed = captureTypedFields();
  replaceScreen(shellScreen("保存と端末", content, nav));
  restoreTypedFields(typed);
  currentTarget = path;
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
async function getPrf(credentialId) {
  const assertion = await navigator.credentials.get({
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

async function unlockWithPasskey() {
  if (!deviceInfo || !deviceInfo.passkey || ownerGen === null) return;
  let prf = null;
  try {
    prf = await getPrf(deviceInfo.passkey.credentialId);
  } catch (error) {
    console.error("パスキーで PRF を取れません", error);
  }
  if (!prf) {
    renderUnlock([UNLOCK_FAILED_TEXT.passkey]);
    return;
  }
  passphrase = null;
  pendingRegister = null;
  pendingPrf = prf;
  setUnlockBusy(true);
  if (workerState === "ready") {
    setProgress("解錠しています");
    sendUnlock();
  } else {
    pendingUnlock = true;
    setProgress("準備ができたら解錠します");
  }
}

async function registerPasskey() {
  let message = "指紋で開けるようにしました";
  try {
    const credentialId = await createPasskey();
    const prf = await getPrf(credentialId);
    if (!prf) throw new Error("PRF を取れません");
    const result = await requestOp("passkey-wrap", { prf, credentialId }, [prf]);
    if (!result.ok) throw new Error("端末に保存できません");
  } catch (error) {
    console.error("パスキーを登録できません", error);
    message = "指紋で開けるようにできませんでした";
  }
  await renderShellPage("/_shell/storage", [message]);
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
        ? "置き場③を使わない設定にしました"
        : "置き場③を登録しました"
      : (result && result.text) || "置き場③を登録できませんでした。通信できるときにもう一度試してください";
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
      if (workerState === "unlocked") go(currentTarget === "/_shell/storage" ? "/_shell/storage" : "/settings");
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
        copyButton.textContent = "コピーしました";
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

async function copyPromptScript() {
  // 画面に差し込む script は取り除くので、画面の JS（文書全体への委譲）は殻が 1 度だけ読む
  const script = document.createElement("script");
  script.src = `${BASE}static/js/copy_prompt.js`;
  document.head.append(script);
}

// 個人データを開けるタブは 1 つだけ（判断 6）。取れなければ解錠させずに「別のタブで開いています」を出す
// 端末の記録（app-state）を開けない・読めないときの画面。原因を決めつけず、まず再読み込みを案内する
function renderDeviceError(error) {
  const newer = error && error.name === "VersionError";
  renderPanel({
    title: "この端末の記録を開けません",
    lines: [
      newer
        ? "このアプリの新しい版で開いた記録があります。再読み込みして、新しい版で開いてください。"
        : "この端末の記録を読めませんでした。再読み込みしてください。直らないときは、ブラウザの設定でこのサイトのデータを消してから登録し直してください。消すと、この端末の控えと、確かめ中の書き込みの記録も消えます（置き場②の個人データは消えません）。",
    ],
    buttons: [{ label: "再読み込み", action: "reload", primary: true }],
    section: "device_error",
    progress: false,
  });
  mark("form");
}

async function startPersonal(steal = false) {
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
      lines: ["個人データを開けるのは 1 つのタブだけです。こちらで開くと、前のタブは閉じます。"],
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
  renderUnlock();
  if (workerState === "ready") setProgress("準備ができました");
}

document.addEventListener("click", (event) => {
  const button = event.target instanceof Element ? event.target.closest('button[data-shell-action="take-over"]') : null;
  if (!button) return;
  button.disabled = true;
  startPersonal(true);
});

startPersonal();
copyPromptScript();
renderMeasure();
startWorker();
setupOffline();
