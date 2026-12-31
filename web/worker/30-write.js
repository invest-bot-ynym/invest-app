
// ---- P2: 解錠と登録 ----

function openTokens(sealed, slot) {
  const plain = py2.openDevice(sealed, "tokens", slot);
  if (!plain) return null;
  try {
    const parsed = JSON.parse(decoder.decode(plain));
    return typeof parsed.token === "string" && parsed.token ? parsed : null;
  } catch (error) {
    return null;
  }
}

// wrapped: 再読み込みから戻るとき、端末の記録の代わりに使う包んだ鍵（prf はそのときの使い捨ての乱数）
async function unlockRegistered({ passphrase = null, prf = null, wrapped = null }) {
  const record = await readRecord();
  if (!record || !record.repo || !record.tokens_sealed) {
    post({ type: "unlock-failed", reason: "not-registered" });
    return;
  }
  if (prf) {
    const sealed = wrapped ?? record.passkey?.wrapped_root;
    if (!sealed || !py2.deriveFromPrf(prf, sealed)) {
      post({ type: "unlock-failed", reason: wrapped ? "resume" : "passkey" });
      return;
    }
  } else if (!py2.derive(passphrase, record.salt, record.kdf)) {
    post({ type: "unlock-failed", reason: "token-unopenable" });
    return;
  }
  const tokens = openTokens(record.tokens_sealed, "current");
  if (!tokens) {
    // 合言葉が違うか、PC の道具で合言葉を変えた後に新しい合言葉を打った（Review Focus 5）
    post({ type: "unlock-failed", reason: wrapped ? "resume" : prf ? "passkey" : "token-unopenable" });
    return;
  }
  session = {
    repo: record.repo,
    token: tokens.token,
    pricesRepo: typeof record.prices_repo === "string" ? record.prices_repo : "",
    token3: typeof tokens.token3 === "string" ? tokens.token3 : "",
  };
  await finishOpen(await openVault());
}

// 初めての端末・登録し直し（リポジトリとトークンを受け取る）
async function registerDevice(passphrase, reg) {
  const repo = String(reg.repo || "").trim();
  const token = String(reg.token || "");
  const pricesRepo = String(reg.repo3 || "").trim(); // 置き場③（任意。空なら使わない）
  const token3 = String(reg.token3 || "");
  if (!REPO_RE.test(repo) || !token || (pricesRepo !== "" && !REPO_RE.test(pricesRepo))) {
    post({ type: "unlock-failed", reason: "bad-input" });
    return;
  }
  session = { repo, token, pricesRepo, token3 };
  const { record, files } = await readState();
  const known = knownBlobs(files);
  let latest;
  try {
    latest = await fetchLatest(known);
  } catch (error) {
    if (!(error instanceof GhError)) throw error;
    if (error.kind === "missing") {
      postHalted(haltResult("missing", null, record));
      return;
    }
    session = null;
    post({ type: "unlock-failed", reason: error.kind === "token" ? "token-invalid" : "unreachable" });
    return;
  }
  if (latest.empty) {
    postHalted(haltResult("empty", null, record));
    return;
  }
  if (!latest.peek) {
    postHalted(haltResult("corrupt", null, record));
    return;
  }
  if (!py2.derive(passphrase, latest.peek.salt, latest.peek.kdf) || !py2.verify(latest.main, "current")) {
    session = null;
    post({ type: "unlock-failed", reason: "wrong-passphrase" });
    return;
  }
  const latestV = py2.verify(latest.main, "current");
  const tokensSealed = py2.sealDevice(encoder.encode(JSON.stringify({ token, token3 })), "tokens");
  const peeked = latest.peek;
  const extra = () => ({
    format: 2,
    repo,
    prices_repo: pricesRepo,
    salt: peeked.salt,
    kdf: peeked.kdf,
    tokens_sealed: tokensSealed,
    passkey: null, // パスキーが包んでいたのは前の元の鍵かもしれないので、登録し直したら消す
  });
  const sameRepo = record && record.repo === repo && record.confirmed;
  if (!sameRepo) {
    pendingConfirm = { latest, extra };
    post({ type: "confirm-latest", seq: latestV.seq, saved_at: latestV.saved_at });
    return;
  }
  const nokey = record.salt !== peeked.salt;
  await finishOpen(await openVault({ skipSaltCheck: true, nokey, extra, fault: "reregister" }));
}

// 殻からの置き場③のリポジトリとトークンの登録（開いた後。P3 Task 10）。{type: "set-third", id, repo, token}。
// 空のリポジトリは「③を使わない」。トークンは登録のときと同じく端末の鍵で封じ、device の record の
// prices_repo と tokens_sealed を 1 つのトランザクションで書く（owner_gen の確認つき）。結果は op-result {ok, reason, text}
async function setThird(message) {
  const id = message.id;
  const fail = (reason, text) => post({ type: "op-result", id, ok: false, reason, text });
  const repo3 = String(message.repo || "").trim();
  const token3 = repo3 === "" ? "" : String(message.token || "");
  if (state !== "unlocked" || !session) {
    fail("unavailable", "今は登録できません。開き直してからもう一度試してください");
    return;
  }
  if (repo3 !== "" && (!REPO_RE.test(repo3) || !token3)) {
    fail("bad-input", "置き場（owner/name）とトークンを入れてください");
    return;
  }
  try {
    const sealed = py2.sealDevice(encoder.encode(JSON.stringify({ token: session.token, token3 })), "tokens");
    await ownerTx((record) => ({ record: { ...record, prices_repo: repo3, tokens_sealed: sealed } }));
  } catch (error) {
    console.error("置き場③を登録できません", error && error.name);
    fail("failed", "株価の置き場を登録できませんでした。開き直してもう一度送ってください");
    if (error instanceof TakenOver) becomeClosed();
    return;
  }
  session = { ...session, pricesRepo: repo3, token3 };
  post({ type: "op-result", id, ok: true, reason: "ok", text: "" });
  triggerRefresh();
}

// 初めての端末で「この版で開きます」を押した（設計 5-4: 控えの無い端末は最新を信じるしかない）
async function confirmOpen() {
  const pending = pendingConfirm;
  pendingConfirm = null;
  if (!pending) return;
  const { files } = await readState();
  let loaded;
  try {
    loaded = await loadVersionFiles(pending.latest, knownBlobs(files));
  } catch (error) {
    if (error instanceof Halt) {
      postHalted(haltResult("corrupt", null, null));
      return;
    }
    if (!(error instanceof GhError)) throw error;
    session = null;
    post({ type: "unlock-failed", reason: error.kind === "token" ? "token-invalid" : "unreachable" });
    return;
  }
  try {
    await ownerTx(
      (record) => ({
        record: { ...record, ...pending.extra(), confirmed: confirmedOf(pending.latest, loaded.info), unsure: null },
        files: loaded.files,
      }),
      "reregister",
    );
  } catch (error) {
    if (error instanceof TakenOver) throw error;
    console.error("端末の登録を書けません", error);
    session = null;
    post({ type: "unlock-failed", reason: "error" });
    return;
  }
  await finishOpen({ kind: "open", info: loaded.info });
}

// 合言葉を変えた後の流れ（Review Focus 5・判断 16・18）: 前の合言葉で開いた鍵を残し、新しい合言葉で最新を認証してから、
// 照合・取得・DB の戻しを済ませ、最後の 1 つのトランザクションで端末の記録（salt・kdf・トークン・控え）と files を書き換える
async function rekeyContinue(passphrase) {
  const pending = pendingRekey;
  pendingRekey = null;
  if (!pending) return;
  const latest = pending.latest;
  py2.keepPrevious();
  hasPrevious = true;
  try {
    const record = await readRecord();
    if (!py2.derive(passphrase, latest.peek.salt, latest.peek.kdf) || !py2.verify(latest.main, "current")) {
      postHalted(haltResult("corrupt", null, record));
      return;
    }
    const tokensPlain = py2.openDevice(record.tokens_sealed, "tokens", "previous");
    if (!tokensPlain) {
      postHalted(haltResult("corrupt", null, record));
      return;
    }
    const tokensSealed = py2.sealDevice(tokensPlain, "tokens");
    const peeked = latest.peek;
    const extra = () => ({ salt: peeked.salt, kdf: peeked.kdf, tokens_sealed: tokensSealed, passkey: null });
    let result;
    try {
      result = await openVault({ skipSaltCheck: true, extra, fault: "reregister" });
    } catch (error) {
      if (error instanceof TakenOver) throw error;
      // 最後のトランザクションが失敗した等。端末の記録は前の鍵の状態のまま（前の合言葉でもう一度始められる）
      console.error("合言葉を変えた後の登録し直しに失敗", error);
      session = null;
      post({ type: "unlock-failed", reason: "error" });
      return;
    }
    await finishOpen(result);
  } finally {
    py2.forgetPrevious();
    hasPrevious = false;
  }
}

// 解錠・登録を受け付ける状態。準備中・保存中は秘密を受けない（設計 4-3。秘密を受けた Worker は保存しない）。
// 登録し直し（トークンの登録し直し）は、開いた後も受ける（確かめ中の間は受けない＝先に決着させる）
function acceptsUnlock(message) {
  if (unlocking) return false;
  if (state === "ready") return true;
  if (state === "halted" && !appOpen) return true; // 開く前に止まった（リポジトリの名前の誤りなど）
  return Boolean(message.register) && ["unlocked", "offline", "token", "blocked", "halted"].includes(state);
}

async function onUnlock(message) {
  if (!acceptsUnlock(message)) {
    post({ type: "unlock-failed", reason: state === "unsure" ? "unsure" : "not-ready" });
    return;
  }
  ownerGen = Number.isInteger(message.ownerGen) ? message.ownerGen : null;
  unlocking = true;
  pendingConfirm = null;
  pendingRekey = null;
  try {
    if (message.register) await registerDevice(String(message.passphrase ?? ""), message.register);
    else if (message.prf) await unlockRegistered({ prf: message.prf, wrapped: message.wrapped ?? null });
    else await unlockRegistered({ passphrase: String(message.passphrase ?? "") });
  } catch (error) {
    if (error instanceof TakenOver) {
      becomeClosed();
      return;
    }
    if (!(error instanceof Handled)) console.error("解錠に失敗", error);
    session = null;
    post({ type: "unlock-failed", reason: "error" });
  } finally {
    unlocking = false;
  }
}

// ---- P2: 書き込みのたびの送信（Task 8）----

const TEXT = {
  offline: "オフラインのため書き込めません（見るだけ）",
  unsure: "前回の書き込みが保存されたかを確かめています。通信できるときに開き直してください",
  excluded: "この操作はブラウザでは使えません",
  conflict: "別の端末で変更されていました。最新を確かめて、もう一度入力してください",
  busy: "ほかの保存と重なって保存できませんでした。もう一度送ってください",
  token: "トークンが無効です。登録し直してください",
  transient: "通信できなかったため保存していません。もう一度送ってください",
  notSaved: "保存できませんでした。もう一度送ってください",
  unknown: "保存できたか確かめられませんでした。通信できるときに開き直してください",
  device: "端末に保存できませんでした",
  sealFailed: "暗号化できなかったため保存していません。もう一度送ってください",
  closed: "このタブは閉じられました。別のタブで開いています",
  halted: "置き場の確認で止まっています。開き直してください",
  versionMismatch: "新しいアプリがあります。再読み込みしてください",
  rekeyed: "置き場は別の合言葉で保存されています。開き直してください",
};

let blockText = ""; // state が "blocked" のときの文言

// py2.build が出した例外が、Python の PersonalVersionMismatch（メモリの DB の personal の版が一式の期待と違う）か。
// Pyodide の PythonError は type に Python の例外の名前を持つ（PC の中継の経路も同じ見え方にしてある）。
// type が無い形でも、文面の最後が「種類: 文面」なので、名前が文面に入っているかも見る
function isVersionMismatch(error) {
  if (!error) return false;
  return error.type === "PersonalVersionMismatch" || String(error.message || "").includes("PersonalVersionMismatch");
}

// 版の歯止めに当たった。殻へ知らせ（再読み込みのボタンつき）、Worker は動かしたまま（読むだけは続けられる）
function postVersionMismatch() {
  post({ type: "version-mismatch" });
}

// 変わったファイルを置き場に置き、commit を作る（ref はまだ動かさない）
async function stageCommit({ parent, baseTree, built, files, message, uploadAll = false, extraRemoved = [] }) {
  const entries = [];
  const newFiles = new Map();
  const postBlob = async (b64) => {
    const sha = (await gh("POST", "/git/blobs", { body: { content: b64, encoding: "base64" } })).json?.sha;
    if (!isSha(sha)) throw new GhError("rejected", 0);
    return sha;
  };
  const blob = (path, sha) => entries.push({ path, mode: "100644", type: "blob", sha });
  const mainSha = await postBlob(built.main_b64);
  blob(MAIN_PATH, mainSha);
  newFiles.set(MAIN_PATH, { blob_sha: mainSha, cipher: b64ToBytes(built.main_b64), plain_hash: "" });
  for (const [path, b64] of Object.entries(built.changed)) {
    const sha = await postBlob(b64);
    blob(path, sha);
    newFiles.set(path, { blob_sha: sha, cipher: b64ToBytes(b64), plain_hash: String(built.chunk_plain_hashes[path] || "") });
  }
  for (const path of built.unchanged) {
    const old = files.get(path);
    let sha = old.blob_sha;
    if (uploadAll) {
      sha = await postBlob(bytesToB64(asBytes(old.cipher)));
      blob(path, sha);
    }
    newFiles.set(path, { ...old, blob_sha: sha, plain_hash: String(built.chunk_plain_hashes[path] || old.plain_hash) });
  }
  for (const path of [...built.removed, ...extraRemoved]) entries.push({ path, mode: "100644", type: "blob", sha: null });
  const tree = (await gh("POST", "/git/trees", { body: { base_tree: baseTree, tree: entries } })).json?.sha;
  if (!isSha(tree)) throw new GhError("rejected", 0);
  const commit = (await gh("POST", "/git/commits", { body: { message, tree, parents: [parent] } })).json?.sha;
  if (!isSha(commit)) throw new GhError("rejected", 0);
  return { tree, commit, files: newFiles, savedAt: built.saved_at };
}

// 送れた版で控えを進める（W4。expectCommit は送る前に読んだ confirmed.commit。違えば取り上げられた）
async function settleSaved(unsure, staged, expectCommit) {
  await ownerTx((record) => {
    if (!record.confirmed || record.confirmed.commit !== expectCommit) throw new TakenOver("控えが動いていた");
    return {
      record: {
        ...record,
        confirmed: {
          seq: unsure.seq,
          hash: unsure.main_hash,
          commit: unsure.commit_sha,
          tree: staged.tree,
          saved_at: staged.savedAt,
        },
        unsure: null,
      },
      files: staged.files,
    };
  }, "post-push");
}

const clearUnsure = () => ownerTx((record) => ({ record: { ...record, unsure: null } }), "clear-unsure");

// PATCH を送り、結果を決める。戻り値の kind: ok・nonff・token・not-saved・unknown
async function patchAndSettle(unsure, staged, expectCommit) {
  try {
    await gh("PATCH", REF_PATH, { body: { sha: unsure.commit_sha, force: false } });
  } catch (error) {
    if (!(error instanceof GhError)) throw error;
    if (error.kind === "nonff" || error.kind === "token") {
      await clearUnsure(); // 拒まれたので届いていない
      return { kind: error.kind };
    }
    // 送った後の失敗（応答が届かない・時間切れなど）: 置き場の状態だけで決着させる（判断 19）
    const result = await resolveUnsure(unsure, null);
    if (result.outcome === "saved") {
      await settleSaved(unsure, staged, expectCommit);
      return { kind: "ok" };
    }
    if (result.outcome === "not-saved") {
      await clearUnsure();
      return { kind: "not-saved" };
    }
    return { kind: "unknown" };
  }
  await settleSaved(unsure, staged, expectCommit);
  return { kind: "ok" };
}

// 今の personal.db を次の版にして送る。戻り値の kind: ok・nonff・token・transient・missing・not-saved・unknown・
// local-failed（封じる・確かめ中を書く、の段で失敗した。置き場の ref は動かしていない）・
// version-mismatch（メモリの DB の版が、この一式の期待と違う。封じず、何も送っていない。再読み込みを促す）・
// settle-failed（置き場には入ったが、控えを書けなかった。確かめ中のまま残す）
async function sendVersion({ opId, label }) {
  const { record, files } = await readState();
  const confirmed = record.confirmed;
  let built;
  try {
    built = py2.build(confirmed.seq + 1, confirmed.hash, previousChunks(files));
  } catch (error) {
    if (isVersionMismatch(error)) {
      console.error("個人データの版が、このアプリの版と合いません");
      return { kind: "version-mismatch" };
    }
    console.error("版を封じられません", error);
    return { kind: "local-failed" };
  }
  let staged;
  try {
    await assertOwner();
    staged = await stageCommit({
      parent: confirmed.commit,
      baseTree: confirmed.tree,
      built,
      files,
      message: `個人データ 通し番号 ${confirmed.seq + 1}`,
    });
  } catch (error) {
    if (!(error instanceof GhError)) throw error;
    return { kind: error.kind === "token" ? "token" : error.kind === "missing" ? "missing" : "transient" };
  }
  const unsure = {
    op_id: opId,
    label,
    parent_commit: confirmed.commit,
    commit_sha: staged.commit,
    seq: confirmed.seq + 1,
    main_hash: built.hash,
    at: new Date().toISOString(),
  };
  // 確かめ中を書き終えてから PATCH を送る（取り上げられたタブはここで止まり、PATCH を送らない。判断 6・19）
  try {
    await ownerTx((current) => ({ record: { ...current, unsure } }));
  } catch (error) {
    if (error instanceof TakenOver) throw error;
    console.error("確かめ中を書けません", error);
    return { kind: "local-failed" };
  }
  try {
    return await patchAndSettle(unsure, staged, confirmed.commit);
  } catch (error) {
    if (error instanceof TakenOver) throw error;
    console.error("端末の控えを更新できません", error);
    return { kind: "settle-failed" };
  }
}

function headerValue(headers, name) {
  const found = (headers || []).find(([key]) => String(key).toLowerCase() === name);
  return found ? String(found[1]) : "";
}

async function callApp(method, target, headers, body, opId = "") {
  const raw = await helpers.handle(method, target, JSON.stringify(headers), body, opId);
  const converted = toJsAndDestroy(raw, { dict_converter: Object.fromEntries });
  return { status: converted.status, headers: JSON.parse(converted.headers), body: copyBytes(converted.body) };
}

const keep = (title, text, status = 409) => ({ response: screen(status, title, text), keepInput: text });

// 開く手順が「開けた」以外で終わった（書き込みの途中の読み直し）。DB は呼ぶ側が写しに戻してある
async function afterReopenFailure(result) {
  switch (result.kind) {
    case "halt":
      postHalted(result);
      return keep("保存していません", TEXT.halted);
    case "token":
      state = "token";
      await postSaveStatus("token");
      return keep("保存していません", TEXT.token);
    case "unsure-unknown":
      state = "unsure";
      await postSaveStatus("unsure");
      return keep("保存していません", TEXT.unknown);
    case "salt-mismatch":
      state = "blocked";
      blockText = TEXT.rekeyed;
      return keep("保存していません", TEXT.rekeyed);
    default:
      return keep("保存していません", TEXT.transient);
  }
}

// 今の画面を出した後に、裏の保存（判定・API キー）が最新を読み直してメモリの DB が替わったときの、替わる前の DB。無ければ null。
// 入力の途中の画面は取り直さない（殻の onDataUpdated）ので、古い画面のフォームが、替わった後の DB に送られてくることがある。
// 次に画面を出したら捨てる（40-requests.js の GET）
let screenDb = null;

// 送られてきた書き込みの対象が、画面を出した後に別の端末で変わっていたか（買い直した・枠を付け替えた・設定を変えた など）
function changedSinceScreen(described) {
  if (screenDb === null || described.policy !== "guarded") return false;
  const now = py2.snapshotDb();
  py2.restoreDb(screenDb);
  try {
    return py2.targetHash(described.target_key) !== described.base_hash;
  } finally {
    py2.restoreDb(now);
  }
}

// 書き込みの要求 1 つ（判断 17 の待ち行列の中で、1 度に 1 つ）。戻り値は {response, keepInput?}
async function writeRequest(method, target, headers, body) {
  if (state === "offline") return { response: screen(409, "保存していません", TEXT.offline) };
  if (state === "unsure") return { response: screen(409, "保存していません", TEXT.unsure) };
  if (state === "token") return keep("保存していません", TEXT.token);
  if (state === "blocked") return keep("保存していません", blockText);
  const path = target.split("?", 1)[0];
  const query = target.slice(path.length);
  const upper = method.toUpperCase();
  const described = py2.describe(upper, path, headerValue(headers, "content-type"), body);
  if (!described) return { response: screen(405, "使えません", TEXT.excluded) };
  if (changedSinceScreen(described)) return keep("保存していません", TEXT.conflict);
  const opId = crypto.randomUUID();
  post({ type: "save-status", kind: "sending" });
  let snapshot = py2.snapshotDb();
  let result;
  try {
    result = await callApp(method, target, headers, body, opId);
  } catch (error) {
    console.error("書き込みの処理に失敗", error);
    py2.restoreDb(snapshot);
    await postSaveStatus(currentSaveKind());
    return { response: screen(500, "保存していません", TEXT.device) };
  }
  if (result.status !== 303) {
    // 入力の検査に落ちた等。送らない（W2）
    py2.restoreDb(snapshot);
    await postSaveStatus(currentSaveKind());
    // 書く先が手元の DB に無い: 画面を出した後に、別の端末の変更（全部売った・削除など）が手元へ入った
    if (result.status === 404) return keep("保存していません", TEXT.conflict);
    return { response: result };
  }
  try {
    return await sendAndJudge({ described, opId, method, target, path, query, headers, body, result, snapshot });
  } catch (error) {
    // 想定していない失敗: 送ったか分からないので、メモリの DB は送る前の写しに戻し（W2）、呼ぶ側が確かめ中にして
    // 開き直しで決着させる（保存済みだった場合も、開き直しで置き場から読み直す）
    try {
      py2.restoreDb(sendState.snapshot);
    } catch (restoreError) {
      console.error("写しに戻せません", restoreError);
    }
    throw error;
  }
}

// 送信と、拒まれたときの読み直し・当て直しの判定（最大 MAX_SEND_ATTEMPTS 回）。写しは sendState.snapshot に持つ
const sendState = { snapshot: null };

// 送信と、結果の振り分けと、拒まれたときの読み直し・当て直しの判定（最大 MAX_SEND_ATTEMPTS 回）を 1 か所に持つ。
// 画面の書き込み（sendAndJudge）とアプリが起こす書き込み（60-prices.js の writeInternal）が、同じこの関数を使う
// （書き込みの安全の決まり W1〜W6 を、片方だけ直す事故にしない）。呼ぶ前に、反映（アプリの変更）と写し（snapshot）を済ませておく。
// 写し・`state`・保存の状態・止めた画面・タブを閉じる所までこの関数が行い、結果の種類だけを返す。
// - snapshot: 反映の前の写し。送れなかったときに戻す（送るたびに sendState.snapshot も持つ）
// - decide(): 読み直した最新の上での当て直しの判定（"reapply"・"saved"・"conflict"。判断 7・8）
// - reapply(): 当て直す（読み直した最新の上で、反映をやり直す）。続けて送るなら null。続けられないなら
//   {restore: 写しに戻すか, outcome: 呼ぶ側へ渡す値}（この関数が保存の状態を saved にして返す）
// - beforeSend(): 送る前に毎回呼ぶ（試験の入口の止め所）
// 戻り: {kind, reloaded, outcome?}。kind は ok・local-failed・version-mismatch（版の歯止め。殻に version-mismatch を知らせ済み）・settle-failed・unknown・token・transient・halted・not-saved・
// conflict・busy・closed・reopen-failed（outcome に afterReopenFailure の値）・reapply-ended（outcome は reapply の値）。
// reloaded は最新を読み直した（メモリの DB が別の端末の変更を含む版に替わった）こと。
// 想定していない例外は投げる（呼ぶ側が sendState.snapshot に戻す）
async function sendLoop({ opId, label, snapshot, decide, reapply, beforeSend = null }) {
  sendState.snapshot = snapshot;
  let reloaded = false;
  const end = (kind, extra = {}) => ({ kind, reloaded, ...extra });
  for (let attempt = 1; ; attempt += 1) {
    if (beforeSend) await beforeSend();
    let outcome;
    try {
      outcome = await sendVersion({ opId, label });
    } catch (error) {
      if (error instanceof TakenOver) {
        py2.restoreDb(snapshot);
        becomeClosed();
        return end("closed");
      }
      throw error;
    }
    switch (outcome.kind) {
      case "local-failed":
        // 何も送っていない（W2）
        py2.restoreDb(snapshot);
        await postSaveStatus("saved");
        return end("local-failed");
      case "version-mismatch":
        // 何も送っていない（W2）。この一式は置き場の版と合わない（古い一式を開いたままか、置き場のほうが新しい）
        py2.restoreDb(snapshot);
        await postSaveStatus("saved");
        postVersionMismatch();
        return end("version-mismatch");
      case "settle-failed":
      case "unknown":
        // settle-failed: 置き場に入ったか分からないまま控えを書けなかった（PATCH が拒まれた後に確かめ中を消せなかった場合もある）。
        // メモリの DB は送る前の写しに戻し（W2）、確かめ中のまま次の書き込みを止めて、開き直しで決着させる
        py2.restoreDb(snapshot);
        state = "unsure";
        await postSaveStatus("unsure");
        return end(outcome.kind);
      case "ok":
        await postSaveStatus("saved");
        return end("ok");
      case "token":
        py2.restoreDb(snapshot);
        state = "token";
        await postSaveStatus("token");
        return end("token");
      case "transient":
        py2.restoreDb(snapshot);
        await postSaveStatus("saved");
        return end("transient");
      case "missing":
        py2.restoreDb(snapshot);
        postHalted(haltResult("missing", null, await readRecord()));
        return end("halted");
      case "not-saved":
        py2.restoreDb(snapshot);
        await postSaveStatus("saved");
        return end("not-saved");
      case "nonff":
        break;
      default:
        throw new Error(`知らない結果: ${outcome.kind}`);
    }
    // fast-forward でなく拒まれた: 最新を読み直し、操作の番号と判断 7 で決める
    let reopened;
    try {
      reopened = await openVault();
    } catch (error) {
      py2.restoreDb(snapshot); // 拒まれた変更をメモリに残さない（W2。想定外の例外でも）
      if (error instanceof TakenOver) {
        becomeClosed();
        return end("closed");
      }
      throw error;
    }
    if (reopened.kind !== "open") {
      py2.restoreDb(snapshot);
      return end("reopen-failed", { outcome: await afterReopenFailure(reopened) });
    }
    reloaded = true;
    if (screenDb === null) screenDb = snapshot;
    postResolved(reopened.resolved);
    if (!reopened.info.expected_head) {
      // 置き場が、この一式と違う版に進んでいた。当て直しの判定（古い列を読む SQL が落ちる）はしない。
      // ⚠ 写し（snapshot）に戻さない: openVault は端末の「最後に確かめた版」を最新へ進め終えている。メモリの DB だけ
      // 古い版に戻すと版の照合を通ってしまい、次の書き込みが古い中身を最新の続きとして送れる。"blocked" は二重の歯止め
      await postSaveStatus("saved");
      state = "blocked";
      blockText = TEXT.versionMismatch;
      postVersionMismatch();
      return end("version-mismatch");
    }
    if (reopened.info.applied_ids.includes(opId)) {
      await postSaveStatus("saved");
      return end("ok");
    }
    const decision = decide();
    if (decision === "saved") {
      await postSaveStatus("saved");
      return end("ok");
    }
    if (decision === "conflict" || attempt >= MAX_SEND_ATTEMPTS) {
      // 当てない（DB は読み直した最新のまま）
      await postSaveStatus("saved");
      return end(decision === "conflict" ? "conflict" : "busy");
    }
    snapshot = py2.snapshotDb();
    sendState.snapshot = snapshot;
    const stopped = await reapply();
    if (stopped) {
      if (stopped.restore) py2.restoreDb(snapshot);
      await postSaveStatus("saved");
      return end("reapply-ended", { outcome: stopped.outcome });
    }
  }
}

// 画面の書き込みの送信（送る・読み直す・当て直すの流れは sendLoop。ここは結果を今の画面の応答にする）
async function sendAndJudge({ described, opId, method, target, path, query, headers, body, result, snapshot }) {
  let resultHash = py2.targetHash(described.target_key);
  const done = await sendLoop({
    opId,
    label: described.label,
    snapshot,
    beforeSend: async () => {
      if (!testFlags.pauseBeforeSend) return;
      const name = testFlags.pauseBeforeSend;
      testFlags.pauseBeforeSend = null;
      post({ type: "test-point", name });
      await new Promise((resolve) => {
        releasePause = resolve;
      });
    },
    decide: () =>
      py2.decide(described.policy, described.change, py2.targetHash(described.target_key), described.base_hash, resultHash),
    reapply: async () => {
      const rebound = py2.rebind(path, described.target_key, described.rebind);
      if (!rebound) return { restore: true, outcome: keep("保存していません", TEXT.conflict) };
      try {
        result = await callApp(method, rebound + query, headers, body, opId);
      } catch (error) {
        console.error("当て直しに失敗", error);
        return { restore: true, outcome: { response: screen(500, "保存していません", TEXT.device) } };
      }
      if (result.status !== 303) return { restore: true, outcome: keep("保存していません", TEXT.conflict) };
      resultHash = py2.targetHash(described.target_key);
      return null;
    },
  });
  switch (done.kind) {
    case "ok":
      // 判定が変わりうる書き込みは、開き直しを待たずに株価の取得と判定を起こす（どれが当たるかは operations.py の ROUTES）。
      // 待たない（この手順が終わった後に、待ち行列の次の手順として動く）
      if (described.judges) triggerRefresh("prices");
      return { response: result };
    case "local-failed":
      return keep("保存していません", TEXT.sealFailed, 500);
    case "version-mismatch":
      return keep("保存していません", TEXT.versionMismatch);
    case "settle-failed":
      return keep("保存を確かめられません", TEXT.unknown, 500);
    case "unknown":
      return keep("保存していません", TEXT.unknown);
    case "token":
      return keep("保存していません", TEXT.token);
    case "transient":
      return keep("保存していません", TEXT.transient);
    case "halted":
      return keep("保存していません", TEXT.halted);
    case "not-saved":
      return keep("保存していません", TEXT.notSaved);
    case "conflict":
      return keep("保存していません", TEXT.conflict);
    case "busy":
      return keep("保存していません", TEXT.busy);
    case "closed":
      return { response: screen(409, "保存していません", TEXT.closed) };
    case "reopen-failed":
    case "reapply-ended":
      return done.outcome;
    default:
      throw new Error(`知らない結果: ${done.kind}`);
  }
}
