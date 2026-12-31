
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
  // @test-hooks-begin
  // run: e2e の回の番号（文脈の初期化の台本が window.__e2eRun に置く。Worker が中継の答えと照らす）。
  // route: 試験が求めた経路（ページの初期化の台本が window.__e2eRoute に置く。"pyodide" なら Worker は中継に問い合わせない）
  if (TEST) testBoot.run = typeof window.__e2eRun === "string" ? window.__e2eRun : null;
  if (TEST) testBoot.route = typeof window.__e2eRoute === "string" ? window.__e2eRoute : null;
  // @test-hooks-end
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
      // @test-hooks-begin
      if (TEST) readyRoutes.push(String(message.route ?? "pyodide")); // 試験が、求めた経路で起動したかを確かめる
      // @test-hooks-end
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
