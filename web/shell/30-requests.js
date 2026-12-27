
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
  if (response === null || token !== navToken) return; // 作り直した Worker か、後から始めた移動に譲った
  responses.push({ target: current, status: response.status });
  if (response.keepInput) {
    // 当てなかった・送れなかった書き込み。入力を残す画面を出す（判断 21）
    renderKeepInput(String(response.keepInput));
  } else {
    renderResponse(response, current);
    if (method !== "GET") showResult(redirected, anchor);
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

// 書き込みの結果が見える位置へ送る（replaceScreen は一番上に戻す）。転送されたら「#…」の要素の頭、
// 同じ画面が返ったら（入力の誤り・保存の前の確認）最初の「!」の文。どちらも無ければ一番上のまま
function showResult(redirected, anchor) {
  if (redirected) document.getElementById(anchor)?.scrollIntoView({ block: "start" });
  else document.querySelector(".form-field__error")?.scrollIntoView({ block: "center" });
}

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
    return label ? label.textContent.trim() : element?.getAttribute("aria-label") || name;
  };
  const fields = [];
  for (const [name, value] of data) {
    const element = elementOf(name);
    if (element && element.type === "hidden") continue;
    if (element && element.type === "submit") {
      // 値を持つボタン（合図への判断）。name と value は内部の名前なので、ボタンの文字を出す
      const pressed = [...form.elements].find((control) => control.name === name && control.value === value);
      fields.push({ label: "押したボタン", value: pressed?.textContent.trim() || value, file: false, choice: true });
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
