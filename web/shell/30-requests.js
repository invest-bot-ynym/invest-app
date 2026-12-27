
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
        ${saveState ? `<p class="part__more" data-section="storage_save">${esc(saveStatusText(saveState))}</p>` : ""}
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
