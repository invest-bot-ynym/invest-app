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
  const link = document.createElement("a");
  link.href = `${BASE}data/fake-import.csv`;
  // 保存名は取り込みが受け付ける形（DISTRIBUTION_*.csv。src/importer/service.py の FILE_PATTERN）にする。
  // fake-import.csv のまま保存させると、取り込みの画面で名前の検査に断られる（2026-12-09 のスマホの計測で見つけた）
  link.download = "DISTRIBUTION_20260101000000.csv";
  link.textContent = "架空の CSV を保存";
  measureEl.append(link);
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
