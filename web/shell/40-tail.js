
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
    // @test-hooks-begin
    readyRoutes,
    // @test-hooks-end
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
    // @test-hooks-begin
    stage: (name) => unlockStage(name),
    resetCells() {
      cellsReached = 0;
    },
    // 重ね合わせの中の差し替えを、releaseSwap を呼ぶまで止める（その間に別の画面へ移る試験）
    holdSwap() {
      let release = null;
      swapGate = new Promise((resolve) => {
        release = resolve;
      });
      this.releaseSwap = () => {
        swapGate = null;
        release();
      };
    },
    // @test-hooks-end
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
