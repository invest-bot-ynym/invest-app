
// ---- 要求の処理 ----

// 知らせの画面。今の画面と同じ枠（base.html。ボトムナビ・画面の枠）で Python が描く（worker_entry.render_notice）。
// title と text は Worker の固定の文で、利用者の入力を含まない
function screen(status, title, text) {
  return {
    status,
    headers: [["content-type", "text/html; charset=utf-8"]],
    body: copyBytes(toJsAndDestroy(helpers.notice(title, text))),
  };
}

// 要求には、どんな例外のときも必ず返事を返す（返さないと殻と試験が待ち続ける。e2e の組み直しの設計 5-4）。
// 書き込みの途中の例外は runRequestInner の中で unsure にする（今までどおり）。ここで受けるのは、その外で起きた例外だけ
async function runRequest(message) {
  let replied = false;
  const reply = (result, keepInput = null) => {
    post(
      { type: "response", id: message.id, status: result.status, headers: result.headers, body: result.body, keepInput },
      [result.body.buffer],
    );
    replied = true; // 送れた後に立てる（送るのが例外なら、外側の受けが代わりの 500 を送る）
  };
  try {
    await runRequestInner(message, reply);
  } catch (error) {
    console.error("要求の処理に失敗", error);
    if (replied) return;
    let result;
    try {
      result = screen(500, "処理できませんでした", "アプリでエラーが起きました。もう一度操作してください");
    } catch (screenError) {
      console.error("知らせの画面を出せません", screenError);
      result = {
        status: 500,
        headers: [["content-type", "text/plain; charset=utf-8"]],
        body: encoder.encode("処理できませんでした"),
      };
    }
    reply(result);
  }
}

async function runRequestInner(message, reply) {
  const { method, target, headers, body } = message;
  if (state === "booting" || state === "saving" || state === "ready") {
    reply({ status: 503, headers: [["content-type", "text/plain; charset=utf-8"]], body: encoder.encode("準備中です") });
    return;
  }
  if (testMode) {
    receivedRequests.push({ method, target, headers, body: decoder.decode(body) });
  }
  if (state === "closed") {
    reply(screen(409, "開けません", TEXT.closed));
    return;
  }
  if (state === "halted") {
    reply(screen(409, "止まっています", TEXT.halted));
    return;
  }
  if (testFlags.stallMs > 0) {
    const ms = testFlags.stallMs;
    testFlags.stallMs = 0;
    await new Promise((resolve) => setTimeout(resolve, ms));
  }
  if (testFlags.failNextRequest) {
    // 試験用の操作 fail-next-request: 内側の try の外で 1 度だけ例外を出す（外側の受けで 500 が返ることの試験）
    testFlags.failNextRequest = false;
    throw new Error("試験: 要求の処理の外で失敗");
  }
  const bytes = new Uint8Array(body);
  if (method.toUpperCase() === "GET") {
    // GET /holdings/{ticker}/prompt と …/thesis/prompt も送らない（判断 9）。DB に足したプロンプトは次の書き込みと一緒に送られる
    try {
      // 銘柄の詳細・プロンプトの前に、その銘柄の facts を読み込む（取れなければそのまま出す。P3 判断 17）
      await ensureFacts(method, target);
      const response = await callApp(method, target, headers, bytes);
      screenDb = null; // 今の DB から画面を出したので、前の画面の DB は要らない
      reply(response);
    } catch (error) {
      console.error("要求の処理に失敗", error);
      reply(screen(500, "処理できませんでした", "アプリでエラーが起きました。もう一度操作してください"));
    }
    return;
  }
  let outcome;
  try {
    outcome = await writeRequest(method, target, headers, bytes);
  } catch (error) {
    // 想定していない失敗。送ったか分からないので、書き込みを止めて開き直しで決着させる（W1・W6）
    console.error("書き込みの処理に失敗", error);
    state = "unsure";
    await postSaveStatus("unsure").catch(() => {});
    outcome = keep("保存していません", TEXT.unknown, 500);
  }
  reply(outcome.response, outcome.keepInput || null);
}

// ---- 止めた画面からの入口（判断 14・15。W4 の例外）----

async function acceptLatest(id) {
  const pending = pendingAccept;
  if (state !== "halted" || !pending) {
    post({ type: "op-result", id, ok: false });
    return;
  }
  pendingAccept = null;
  const { record, files } = await readState();
  let loaded;
  try {
    loaded = await loadVersionFiles(pending.latest, knownBlobs(files));
  } catch (error) {
    if (!(error instanceof Halt) && !(error instanceof GhError)) throw error;
    pendingAccept = pending;
    post({ type: "op-result", id, ok: false, reason: error instanceof Halt ? "corrupt" : "unreachable" });
    return;
  }
  await ownerTx(
    (current) => ({
      record: {
        ...current,
        ...(pending.extra ? pending.extra() : {}),
        confirmed: confirmedOf(pending.latest, loaded.info),
        unsure: null,
      },
      files: loaded.files,
    }),
    pending.extra ? "reregister" : null,
  );
  if (record && record.unsure && record.unsure.op_id) {
    post({ type: "unsure-resolved", label: record.unsure.label, saved: loaded.info.applied_ids.includes(record.unsure.op_id) });
  }
  post({ type: "op-result", id, ok: true });
  await finishOpen({ kind: "open", info: loaded.info });
}

// 判断 15: 控えの DB を開き、通し番号は控え＋1、前のハッシュは控えの main で封じ直して、今の ref の上に送る
async function resendConfirmed(id) {
  if (state !== "halted" || (haltReason !== "rollback" && haltReason !== "corrupt")) {
    post({ type: "op-result", id, ok: false });
    return;
  }
  const { record, files } = await readState();
  const confirmed = record && record.confirmed;
  if (!confirmed || !loadLocal(files)) {
    post({ type: "op-result", id, ok: false, reason: "no-local" });
    return;
  }
  let built;
  try {
    built = py2.build(confirmed.seq + 1, confirmed.hash, previousChunks(files));
  } catch (error) {
    if (!isVersionMismatch(error)) throw error;
    // 控えの DB の版が、この一式の期待と違う。封じず、何も送らない（版の歯止め）
    console.error("個人データの版が、このアプリの版と合いません");
    post({ type: "op-result", id, ok: false, reason: "version-mismatch" });
    postVersionMismatch();
    return;
  }
  let ref;
  let staged;
  try {
    ref = await fetchRefSha();
    const refTree = await fetchTreeOf(ref);
    const listing = await listVault(refTree);
    const ours = new Set([...Object.keys(built.changed), ...built.unchanged]);
    const extraRemoved = [...listing.chunks.keys()].filter((path) => !ours.has(path));
    await assertOwner();
    staged = await stageCommit({
      parent: ref,
      baseTree: refTree,
      built,
      files,
      message: `控えからの送り直し 通し番号 ${confirmed.seq + 1}`,
      uploadAll: true,
      extraRemoved,
    });
  } catch (error) {
    if (!(error instanceof GhError)) throw error;
    post({ type: "op-result", id, ok: false, reason: error.kind === "token" ? "token" : "unreachable" });
    return;
  }
  const unsure = {
    op_id: "",
    label: "控えからの送り直し",
    parent_commit: ref,
    commit_sha: staged.commit,
    seq: confirmed.seq + 1,
    main_hash: built.hash,
    at: new Date().toISOString(),
  };
  await ownerTx((current) => ({ record: { ...current, unsure } }));
  const outcome = await patchAndSettle(unsure, staged, confirmed.commit);
  post({ type: "op-result", id, ok: outcome.kind === "ok", reason: outcome.kind });
  if (outcome.kind === "ok") {
    await finishOpen({ kind: "open", info: null });
  } else if (outcome.kind === "nonff") {
    await finishOpen(await openVault());
  } else if (outcome.kind === "unknown") {
    await finishOpen({ kind: "unsure-unknown" });
  }
}

async function exportConfirmed(id) {
  const { files } = await readState();
  const map = {};
  for (const [path, entry] of files) map[path] = bytesToB64(asBytes(entry.cipher));
  if (!map[MAIN_PATH]) {
    post({ type: "export-result", id, ok: false });
    return;
  }
  const bytes = py2.exportBundle(map);
  post({ type: "export-result", id, ok: true, bytes }, [bytes.buffer]);
}

async function passkeyWrap(message) {
  if (!["unlocked", "offline", "unsure", "token"].includes(state)) {
    post({ type: "op-result", id: message.id, ok: false });
    return;
  }
  const wrapped = py2.wrapRoot(message.prf);
  const credentialId = String(message.credentialId || "");
  await ownerTx((record) => ({ record: { ...record, passkey: { credential_id: credentialId, wrapped_root: wrapped } } }));
  post({ type: "op-result", id: message.id, ok: true });
}

// 再読み込みで使う包んだ鍵を作って殻へ返す。端末の記録には書かない（設計 5-1「再読み込み」）
function reloadWrap(message) {
  if (!["unlocked", "offline", "unsure", "token"].includes(state)) {
    post({ type: "op-result", id: message.id, ok: false });
    return;
  }
  post({ type: "op-result", id: message.id, ok: true, wrapped: py2.wrapRoot(message.secret) });
}

async function passkeyRemove(message) {
  try {
    await ownerTx((record) => ({ record: { ...record, passkey: null } }), "passkey-remove");
  } catch (error) {
    // 取り上げられた・記録を書けない: やめられていないことを殻に返す（殻は成功と見せない）
    console.error("パスキーの登録を消せません", error);
    post({ type: "op-result", id: message.id, ok: false });
    if (error instanceof TakenOver) becomeClosed();
    return;
  }
  post({ type: "op-result", id: message.id, ok: true });
}

// 通信が戻った・殻から開き直しを頼まれた（オフライン・確かめ中から）
async function reopen() {
  if (state !== "offline" && state !== "unsure") return;
  const result = await openVault();
  if (result.kind === "open") {
    postResolved(result.resolved);
    if (!result.info.expected_head) {
      refuseVersion(); // 通信できない間に、置き場が別の版に替わっていた
      return;
    }
    state = "unlocked";
    post({ type: "reopened" });
    await postSaveStatus("saved");
  } else if (result.kind === "halt") {
    postResolved(result.resolved);
    postHalted(result);
  }
}

self.addEventListener("online", () => {
  if (state === "offline" || state === "unsure") enqueue(reopen);
});

// ---- 外への通信の観測（?measure=1 の表示と試験が読む）----

function diag() {
  const own = new URL(base).origin;
  const offsite = performance
    .getEntriesByType("resource")
    .filter((entry) => {
      try {
        return new URL(entry.name).origin !== own;
      } catch (error) {
        return true;
      }
    }).length;
  post({ type: "diag", offsite, violations: violations.length });
}

// ---- 試験の入口（boot に test: true があり、一式が test_hooks のときだけ）----

// 試験の操作は、例外のときも必ず返事（testError）を返す。文面は種類と 1 行目だけ（API キーを含みうる本文を出さない。60-prices.js の M6）
async function runTest(message) {
  if (!testMode) return;
  try {
    await runTestInner(message);
  } catch (error) {
    const text = error instanceof Error ? `${error.name}: ${error.message}` : String(error);
    post({ type: "test-result", id: message.id, testError: text.split("\n")[0] });
  }
}

async function runTestInner(message) {
  // @test-hooks-begin
  const extra = testOps.get(message.op);
  if (extra) {
    await extra(message);
    return;
  }
  // @test-hooks-end
  if (message.op === "fail-op") {
    throw new Error("試験: わざと失敗");
  } else if (message.op === "never-reply") {
    // 返事を返さない（試験 1 件の上限と後始末の試験。tests/web/_hang_cases）
  } else if (message.op === "fail-next-request") {
    testFlags.failNextRequest = true;
    post({ type: "test-result", id: message.id });
  } else if (message.op === "fetch") {
    const before = violations.length;
    let ok = false;
    let error = null;
    try {
      await fetch(message.url, { mode: "no-cors" });
      ok = true;
    } catch (e) {
      error = String(e);
    }
    await new Promise((resolve) => setTimeout(resolve, 100)); // 違反の知らせは後から届く
    post({ type: "test-result", id: message.id, ok, error, violations: violations.slice(before) });
  } else if (message.op === "received") {
    post({ type: "test-result", id: message.id, requests: receivedRequests });
  } else if (message.op === "stall") {
    testFlags.stallMs = Number(message.ms) || 0;
  } else if (message.op === "fail-tx") {
    // 次の名前のトランザクション（post-push・reregister）を 1 度だけ失敗させる
    testFlags.failTx = String(message.name);
    post({ type: "test-result", id: message.id });
  } else if (message.op === "pause-before-send") {
    // 次の書き込みで、アプリに反映した後・送る前に止まり、test-point を知らせる（release-pause で進む）
    testFlags.pauseBeforeSend = String(message.name || "before-send");
    post({ type: "test-result", id: message.id });
  } else if (message.op === "release-pause") {
    releasePause?.();
    releasePause = null;
    post({ type: "test-result", id: message.id });
  } else if (message.op === "worker-state") {
    post({ type: "test-result", id: message.id, state, ownerGen });
  } else if (message.op === "unlock-count") {
    post({ type: "test-result", id: message.id, count: unlockMessages });
  } else if (message.op === "try-save") {
    // 保存の入口は "saving" の間だけ開く。秘密を受けた後は Python の条件にも "secret" が入る（設計 4-3・4-7）
    const blockers = py ? JSON.parse(py.runPython("import json\njson.dumps(_snapshot.save_blockers())")) : null;
    post({ type: "test-result", id: message.id, state, refused: state !== "saving", blockers });
  } else if (message.op === "entropy") {
    // 読み戻した Worker ごとに違うはずの値: random.random() と、vault で作った暗号文の salt・nonce
    const text = py.runPython(`
import json, random
from datetime import UTC, datetime
from src.storage import vault
_sealed = vault.seal(b"x", key=bytes(32), salt=vault.new_salt(), header=vault.VaultHeader(counter=0, saved_at=datetime.now(UTC)))
json.dumps({
    "random": random.random(),
    "salt": vault.salt_of(_sealed).hex(),
    "nonce": _sealed[vault._AAD_LEN : vault._AAD_LEN + vault._NONCE_LEN].hex(),
})`);
    post({ type: "test-result", id: message.id, ...JSON.parse(text) });
  } else if (message.op === "random-states") {
    // メモリの中の random.Random の状態のハッシュ（2 回の読み戻しで同じものが残っていないかを試験が比べる。設計 4-6）
    const text = py.runPython(`
import gc, hashlib, json, random
json.dumps(sorted(
    f"{type(o).__module__}.{type(o).__qualname__} {hashlib.sha256(repr(o.getstate()).encode()).hexdigest()}"
    for o in gc.get_objects()
    if isinstance(o, random.Random) and not isinstance(o, random.SystemRandom)
))`);
    post({ type: "test-result", id: message.id, states: JSON.parse(text) });
  } else if (message.op === "break-urandom") {
    // 乱数を取れない状態（os.urandom が例外を出す）。暗号の処理が止まり、暗号文が作られないことの試験
    py.runPython(`
import os
def _shell_no_entropy(n):
    raise OSError("試験: 乱数を取れない")
os.urandom = _shell_no_entropy`);
    post({ type: "test-result", id: message.id });
  } else if (message.op === "today") {
    // Python が読む「今日」（JST）と、そこから決まるアプリの計算（決算日までの取引日の数。決算日は試験が渡す）。
    // 計算は、アプリの関数をこの Worker の Python で呼んで見る
    py.globals.set("_shell_earnings", String(message.earnings));
    const text = py.runPython(`
import json
from datetime import date
from src.domain.clock import today_jst
from src.market.us_market_calendar import trading_days
_today = today_jst()
json.dumps({"today": _today.isoformat(), "trading_days": len(trading_days(_today, date.fromisoformat(_shell_earnings)))})`);
    py.globals.delete("_shell_earnings");
    post({ type: "test-result", id: message.id, ...JSON.parse(text) });
  } else if (message.op === "shift-clock") {
    clockOffsetMs += Number(message.ms) || 0;
    post({ type: "test-result", id: message.id, offset: clockOffsetMs });
  } else {
    await runMarketTest(message); // P3 の公開データ・上書きの確認（50-market.js）
  }
}

// 解錠の後の処理（Python の呼び出し・GitHub との通信）は 1 列に並べる（判断 17）
function enqueue(task) {
  queue = queue
    .then(task)
    .catch((error) => {
      if (error instanceof TakenOver) becomeClosed();
      else console.error(error);
    });
}

// 待ち行列に 1 つの手順を入れ、終わったら結果で解決する（失敗は reject する。TakenOver は enqueue と同じく、このタブを閉じる）。
// 通信の待ちは待ち行列の外で行い、Python に触る所だけをこの形でまとめて入れる（P3 判断 17・Ruling 14）
function enqueueStep(task) {
  return new Promise((resolve, reject) => {
    enqueue(async () => {
      try {
        resolve(await task());
      } catch (error) {
        reject(error);
        if (error instanceof TakenOver) throw error;
      }
    });
  });
}

self.onmessage = (event) => {
  const message = event.data;
  switch (message.type) {
    case "boot":
      boot(message);
      break;
    case "unlock":
      unlockMessages += 1;
      enqueue(() => onUnlock(message));
      break;
    case "confirm-open":
      enqueue(confirmOpen);
      break;
    case "new-passphrase":
      enqueue(() => rekeyContinue(String(message.passphrase ?? "")));
      break;
    case "request":
      enqueue(() => runRequest(message));
      break;
    case "accept-latest":
      enqueue(() => acceptLatest(message.id));
      break;
    case "resend-confirmed":
      enqueue(() => resendConfirmed(message.id));
      break;
    case "export-confirmed":
      enqueue(() => exportConfirmed(message.id));
      break;
    case "passkey-wrap":
      enqueue(() => passkeyWrap(message));
      break;
    case "reload-wrap":
      enqueue(() => reloadWrap(message));
      break;
    case "passkey-remove":
      enqueue(() => passkeyRemove(message));
      break;
    case "reopen":
      enqueue(reopen);
      break;
    case "refresh":
      triggerRefresh();
      break;
    case "set-third":
      enqueue(() => setThird(message));
      break;
    case "set-price-key":
      enqueue(() => setPriceKey(message));
      break;
    case "pass-review":
      passReview(message); // 通信の待ちがあるので、待ち行列には入れない（60-prices.js）
      break;
    case "diag-request":
      diag();
      break;
    case "test":
      runTest(message);
      break;
    default:
      break;
  }
};
