
// ---- P3 Task 9: 株価の取得・さかのぼりの保存・API キー ----
// 計画 docs/plans/2026-12-12-browser-runtime-p3.md の判断 11〜14・26、不変条件 M4・M6。
// Python の入口は src/browser/price_entry.py（10-boot.js の `_shell_price_*`。戻りは {ok, value, error}）。
//
// - `refreshPrices`（契機のたびに、50-market.js の refreshAll の最後。判定が変わりうる書き込みの後はこれだけ。解錠したときだけ）:
//   ① price_plan ② 系列を 1 つずつ Twelve Data へ送り、状態コードと本文だけを ingest_series へ ③ 429 は 60 秒待って 3 回まで
//   ④ 送るのは直近 60 秒に 7 回まで（超える分は待つ） ⑤ finish_price_run → 完了したら prices.db を封じて端末に置く
//   ⑥ saveBackfill（取得が要らなくても呼ぶ）
// - `saveBackfill`: 開かなかった日の判定を保存し、置き場②へ送る（P2 の `sendVersion` と同じ結果の分け方。W1〜W6）
// - `setPriceKey`: 殻からの {type: "set-price-key", id, key}。API キーを個人データへ入れて送る
//
// ⚠ 通信の待ち（429 の 60 秒・1 分の枠の空き待ち・Twelve Data への要求）は待ち行列の外で行う。Python に触る所だけを
//   1 つの手順として待ち行列に入れ（priceStep）、手順の最初に、取り始めたときの前提（解錠している・core の版）が
//   今も同じかを確かめて、違えば捨てる。run の確かめ（保有・基準の取引日）は ingest_series の中で毎回効く
// ⚠ API キーを含む URL・応答の本文を console・例外・画面に出さない（M6）。ログに出すのは決まった文言と、例外の名前だけ。
//   キーを送ってよい宛先は TWELVE_API（ビルドで決めた Twelve Data の宛先）だけ

const TWELVE_API = "__TWELVE_API__";
const PRICE_FETCH_TIMEOUT_MS = 20_000;
const PRICE_WINDOW_MS = 60_000; // 直近のこの時間に送るのは
const PRICE_WINDOW_CALLS = 7; // この回数まで（Twelve Data の 1 分 8 回の枠に収める）
const PRICE_WINDOW_POLL_MS = 500; // 枠の空き待ちで、時刻と前提を見直す間隔
const PRICE_RETRY_WAIT_MS = 60_000; // 429 のあと
const PRICE_RETRY_MAX = 3;
const PRICE_WAIT_BUDGET_MS = 180_000; // 429 の待ちの合計がこれを超えるなら切り上げる
const PRICE_MAX_RESTARTS = 2; // 1 回の契機で、保有や取引日が替わって①からやり直す回数
const PRICE_DAILY_CAP = 40; // 1 端末・1 日（UTC）に送ってよい回数
const PRICES_KEY = "db";
const MAX_BACKFILL_BATCHES = 200; // 1 回で 1 銘柄 30 取引日まで。5000 本ぶんの不在でも届く回数
// この Worker の起動ごとの乱数。API キーのハッシュに混ぜる（Worker のメモリだけに持つ。判断 13）
const PRICE_KEY_SALT = crypto.getRandomValues(new Uint8Array(16));

let lastPriceStatus = null; // 殻に最後に知らせた株価の状態（試験の入口 price-last が読む）
const priceSentAt = []; // 直近 60 秒に送った時刻（古い順。Worker のメモリだけに持つ）

// Python の入口を呼ぶ。戻りは {ok, value?, error?}（value は文字列。JSON のものは呼ぶ側が読む）
function pricePy(name, ...args) {
  return JSON.parse(helpers[name](...args));
}

const nowIso = () => new Date(Date.now()).toISOString(); // 試験のときは、Date.now を包んで時刻をずらしてある
const utcDay = () => nowIso().slice(0, 10);
const sleepMs = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

function postPriceStatus(kind, last) {
  lastPriceStatus = { kind, last: last ?? null };
  post({ type: "price-status", kind, last: last ?? null });
}

// ---- 端末の控え ----

async function readSealedPrices() {
  const db = await openDb();
  try {
    const value = await idbResult(db.transaction(PRICES_STORE, "readonly").objectStore(PRICES_STORE).get(PRICES_KEY));
    return value instanceof Uint8Array ? value : null;
  } finally {
    db.close();
  }
}

// 解錠のとき（最初の画面の前）に、端末に封じて置いた株価の DB を `prices.db` に置く。開けない・無ければ空で作る。失敗しても解錠は続ける
let pricesLoaded = false;
async function loadDevicePrices() {
  if (pricesLoaded) return;
  pricesLoaded = true;
  try {
    const sealed = await readSealedPrices().catch(() => null);
    if (!pricePy("loadPrices", sealed).ok) console.error("株価の端末の控えを置けません");
  } catch (error) {
    console.error("株価の端末の控えを置けません", error && error.name);
  }
}

async function storePrices(sealed) {
  try {
    await ownerTx(() => ({ prices: new Map([[PRICES_KEY, sealed]]) }));
  } catch (error) {
    if (error instanceof TakenOver) throw error;
    console.error("株価の DB を端末に置けません", error && error.name); // 置けなくても、この回は取れている
  }
}

// 回数として読めるか（0 以上の整数）。壊れた記録（負の数・小数・数でない値）は、止める側（上限に達した扱い）に倒す
const isValidCallCount = (count) => Number.isInteger(count) && count >= 0;

// 今日（UTC）送った回数（端末の記録 `price_calls`。prices.db とは別なので、prices.db を作り直しても上限は残る）。
// 今日の記録の回数が壊れていれば上限と同じ値を返す（取得を止める。daily-cap）
async function readPriceCalls() {
  const calls = (await readRecord())?.price_calls;
  if (!calls || calls.day !== utcDay()) return 0;
  return isValidCallCount(calls.count) ? calls.count : PRICE_DAILY_CAP;
}

// 送る前に 1 回ぶんを記録する（記録してから送る）。今日の上限を超えるなら、回数が壊れているときも、記録せず false
async function reservePriceCall() {
  let allowed = true;
  await ownerTx((record) => {
    const day = utcDay();
    const current = record.price_calls && record.price_calls.day === day ? record.price_calls.count : 0;
    if (!isValidCallCount(current) || current >= PRICE_DAILY_CAP) {
      allowed = false;
      return {};
    }
    return { record: { ...record, price_calls: { day, count: current + 1 } } };
  });
  return allowed;
}

// ---- 取得（待ち行列の外）と取り込み（待ち行列の中）----

// 取り始めたときの前提（解錠している・core の版）が今も同じか
const pricesReady = (ctx) => state === "unlocked" && appOpen && publicData.dataId === ctx.dataId;

// 前提を確かめてから、Python に触る所を 1 つの手順として待ち行列で行う。前提が変わっていれば何もせず STALE
function priceStep(ctx, task) {
  return enqueueStep(() => (pricesReady(ctx) ? task() : STALE));
}

// Twelve Data へ 1 系列を送る。戻りは {status, body}（状態コード 0 は通信の失敗・時間切れ。本文は空）。
// 例外は種類の名前だけを記録する（URL・キーを出さない）
async function fetchSeries(symbol, mode, outputsize, key) {
  const query =
    `symbol=${encodeURIComponent(symbol)}&interval=1day&outputsize=${Number(outputsize)}` +
    `&adjust=${encodeURIComponent(mode)}&apikey=${encodeURIComponent(key)}`;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), PRICE_FETCH_TIMEOUT_MS);
  try {
    const response = await fetch(`${TWELVE_API}/time_series?${query}`, {
      cache: "no-store",
      credentials: "omit",
      redirect: "error",
      referrerPolicy: "no-referrer",
      signal: controller.signal,
    });
    return { status: response.status, body: await response.text() };
  } catch (error) {
    console.error("株価の取得で通信に失敗", error && error.name);
    return { status: 0, body: "" };
  } finally {
    clearTimeout(timer);
  }
}

// 1 分の枠が空くまで待つ（待ち行列の外）。前提が変わったら待ちをやめる（呼ぶ側が確かめて止める）。
// 試験の起動では、指定が無ければ待たない（price-timing の production で本番の枠にする）
async function waitPriceWindow(ctx) {
  if (testMode && !testFlags.productionTiming) return;
  while (pricesReady(ctx)) {
    const now = Date.now();
    // 60 秒より古い送信と、端末の時計が戻って未来になった送信は数えない
    while (priceSentAt.length && !(now - priceSentAt[0] >= 0 && now - priceSentAt[0] < PRICE_WINDOW_MS)) priceSentAt.shift();
    if (priceSentAt.length < PRICE_WINDOW_CALLS) return;
    await sleepMs(Math.min(priceSentAt[0] + PRICE_WINDOW_MS - now, PRICE_WINDOW_POLL_MS));
  }
}

// 1 系列を、送る前に回数を記録してから送り、取り込む。429 は待って 3 回まで（待ちの合計が 3 分を超えたら切り上げる）。
// 戻り: ok・failed（その系列だけ取れなかった。次へ進む）・stale（①からやり直す）・stop（前提が変わった）・cap（今日の上限）・
// auth（キーが違う）・network（通信できない）・giveup（429 が続く）
// 応答は `ingest(response)`（待ち行列の中で呼ぶ。Python の入口の戻り）に渡す
async function fetchOneSeries(ctx, outputsize, series, key, ingest) {
  const retryWait = testFlags.priceRetryMs ?? PRICE_RETRY_WAIT_MS;
  for (let retries = 0; ; ) {
    // 429 の待ち・1 分の枠の空き待ちのあとは、前提（解錠している・core の版）が今も同じかを、回数を予約する前に確かめる
    await waitPriceWindow(ctx);
    if (!pricesReady(ctx)) return "stop";
    if (!(await reservePriceCall())) return "cap";
    priceSentAt.push(Date.now());
    if (priceSentAt.length > PRICE_WINDOW_CALLS) priceSentAt.shift();
    const response = await fetchSeries(series.symbol, series.mode, outputsize, key);
    const ingested = await priceStep(ctx, () => ingest(response));
    if (ingested === STALE) return "stop";
    const result = ingested.ok ? ingested.value : "failed";
    if (result === "retry") {
      retries += 1;
      if (retries > PRICE_RETRY_MAX || ctx.waitedMs + retryWait > PRICE_WAIT_BUDGET_MS) return "giveup";
      ctx.waitedMs += retryWait;
      await sleepMs(retryWait);
      continue;
    }
    if (result === "failed" && response.status === 0) return "network";
    return result;
  }
}

// 計画（待ち行列の中）。取るときは、API キーも Python から受け取る（この関数の外へは出さない）
function planStep(calls) {
  const planned = pricePy("pricePlan", nowIso(), calls);
  if (!planned.ok) return { ok: false };
  const plan = JSON.parse(planned.value);
  let key = "";
  if (plan.needed && !plan.blocked) {
    const got = pricePy("priceApiKey");
    key = got.ok ? got.value : "";
    if (!key) return { ok: false };
  }
  return { ok: true, plan, key };
}

// 全系列が取れたら run を完了にして、prices.db を封じる（待ち行列の中）
function finishStep(plan) {
  const finished = pricePy("finishPriceRun", plan.run_id, nowIso());
  if (!finished.ok) return { kind: "error" };
  if (finished.value !== "completed") return { kind: finished.value };
  let sealed = null;
  try {
    sealed = copyBytes(toJsAndDestroy(helpers.dumpPrices()));
  } catch (error) {
    console.error("株価の DB を封じられません", error && error.name);
  }
  return { kind: "completed", sealed };
}

// run の系列を 1 つずつ取る（待ちは待ち行列の外）。戻り: completed・failed・stale・stop・cap
async function fetchRun(ctx, plan, key) {
  const gap = testFlags.priceGapMs ?? 0; // 系列の間の待ちは、試験が取得の途中を作るときだけ
  for (const [index, series] of plan.series.entries()) {
    if (index > 0) await sleepMs(gap);
    // 送る本数は系列ごと（値段の高さを出す銘柄だけ長い）。plan.outputsize は判定に使う本数
    const outcome = await fetchOneSeries(ctx, series.outputsize, series, key, (response) =>
      pricePy("ingestSeries", plan.run_id, series.symbol, series.mode, response.status, response.body, nowIso()),
    );
    if (outcome === "ok" || outcome === "failed") continue;
    return outcome === "stale" || outcome === "stop" || outcome === "cap" || outcome === "auth" ? outcome : "failed";
  }
  const finished = await priceStep(ctx, () => finishStep(plan));
  if (finished === STALE) return "stop";
  if (finished.kind === "stale") return "stale";
  if (finished.kind !== "completed") return "failed"; // 取れていない系列が残った（次の契機で続きから）
  if (finished.sealed) await storePrices(finished.sealed);
  return "completed";
}

// ① から ⑥ まで 1 回。戻り: stale（①からやり直す）・stop（前提が変わった）・done
async function priceRound(ctx) {
  const calls = await readPriceCalls();
  const planned = await priceStep(ctx, () => planStep(calls));
  if (planned === STALE) return "stop";
  if (!planned.ok) {
    console.error("株価の計画を作れません");
    postPriceStatus("failed", ctx.last);
    return "stop";
  }
  const { plan, key } = planned;
  ctx.last = plan.last;
  // キーが無い・今日の上限に達している間は、取り直しても同じなので、さかのぼりが stale でも①からやり直さない
  const canFetchAgain = !(plan.needed && plan.blocked);
  if (plan.needed && plan.blocked) {
    postPriceStatus(plan.blocked, plan.last); // no-key・daily-cap
  } else if (plan.needed) {
    postPriceStatus("fetching", plan.last);
    const outcome = await fetchRun(ctx, plan, key);
    if (outcome === "stale") return "stale";
    if (outcome === "stop") return "stop";
    if (outcome === "completed") postPriceStatus("ok", plan.as_of_date);
    else if (outcome === "auth") postPriceStatus("no-key", plan.last); // 401・403: キー未登録と同じ扱いで入れ直しを促す（run は完了にしない）
    else postPriceStatus(outcome === "cap" ? "daily-cap" : "failed", plan.last);
  } else {
    postPriceStatus("ok", plan.last);
  }
  const backfilled = await saveBackfill(ctx);
  return backfilled === "stale" && canFetchAgain ? "stale" : "done";
}

// 契機のたびの株価の取得（50-market.js の refreshAll の最後）。解錠しているときだけ
async function refreshPrices() {
  if (state !== "unlocked" || !appOpen || !publicData.dataId) return;
  const ctx = { dataId: publicData.dataId, waitedMs: 0, last: null };
  try {
    for (let round = 0; round <= PRICE_MAX_RESTARTS; round += 1) {
      if ((await priceRound(ctx)) !== "stale") return;
    }
    postPriceStatus("failed", ctx.last); // 保有や取引日が替わり続けた。次の契機で
  } catch (error) {
    if (error instanceof TakenOver) throw error;
    console.error("株価の取得に失敗", error && error.name);
    postPriceStatus("failed", ctx.last);
  }
}

// ---- 見送った候補の振り返り（作り直し② C 部）----
// 殻の「その後の値動きを取る」を押したときだけ取る。値動きは Python のメモリの中だけに持ち、DB にも端末の控えにも書かない。
// 保有の取得と同じ仕組み（1 分の枠・1 日の上限の記録・429 の待ち）を使い、保有の取得の途中なら終わってから始める

const PASS_NOT_SENT = -1; // passReviewIngest に「今日の上限で送らなかった」を伝える状態コード（price_entry と同じ値）
let passReviewRunning = null; // 走っている振り返りの取得（押し直しは同じものを待つ）

// 計画（待ち行列の中）。取るときは、API キーも Python から受け取る
function passPlanStep(calls) {
  const planned = pricePy("passReviewPlan", nowIso(), calls);
  if (!planned.ok) return { ok: false };
  const plan = JSON.parse(planned.value);
  let key = "";
  if (plan.series.length) {
    const got = pricePy("priceApiKey");
    key = got.ok ? got.value : "";
    if (!key) return { ok: false };
  }
  return { ok: true, plan, key };
}

// 計画 → 1 系列ずつ取得 → 取り込み。1 つ失敗しても残りを続ける（キーが違う・今日の上限では止める）。
// 戻り: 最後まで進めたら true（解錠していない・前提が変わった・計画を作れないときは false）
async function fetchPassReview() {
  if (state !== "unlocked" || !appOpen || !publicData.dataId) return false;
  const ctx = { dataId: publicData.dataId, waitedMs: 0 };
  const calls = await readPriceCalls();
  const planned = await priceStep(ctx, () => passPlanStep(calls));
  if (planned === STALE || !planned.ok) return false;
  const { plan, key } = planned;
  for (const [index, series] of plan.series.entries()) {
    if (index > 0) await sleepMs(testFlags.priceGapMs ?? 0);
    const ingest = (status, body) => pricePy("passReviewIngest", series.symbol, status, body, nowIso());
    const outcome = await fetchOneSeries(ctx, plan.outputsize, series, key, (response) =>
      ingest(response.status, response.body),
    );
    if (outcome === "stop") return false;
    if (outcome === "cap") await priceStep(ctx, () => ingest(PASS_NOT_SENT, ""));
    if (outcome === "cap" || outcome === "auth") break;
  }
  return true;
}

// 株価の取得の契機（triggerRefresh）と同じ列に入れて、同時に走らせない。走っている間に届いた契機は、終わってから回す
async function runPassReview() {
  while (refreshRunning) await refreshDone;
  let done = false;
  refreshRunning = true;
  refreshDone = (async () => {
    try {
      done = await fetchPassReview();
    } catch (error) {
      if (error instanceof TakenOver) {
        if (state !== "closed") becomeClosed();
      } else {
        console.error("見送った候補の値動きの取得に失敗", error && error.name);
      }
    } finally {
      refreshRunning = false;
      const next = refreshAgain;
      refreshAgain = null;
      if (next) triggerRefresh(next);
    }
  })();
  await refreshDone;
  return done;
}

// 殻からの {type: "pass-review", id}。終わったら op-result を返す（殻が画面を取り直す）
async function passReview(message) {
  passReviewRunning ??= runPassReview().finally(() => {
    passReviewRunning = null;
  });
  post({ type: "op-result", id: message.id, ok: await passReviewRunning });
}

// ---- アプリが起こす書き込み（置き場②へ送る。P2 の結果の分け方と同じ。判断 14）----

// 失敗の文（殻に出す。値を含まない）
function writeText(kind) {
  const texts = {
    conflict: TEXT.conflict,
    busy: TEXT.busy,
    token: TEXT.token,
    transient: TEXT.transient,
    "not-saved": TEXT.notSaved,
    unsure: TEXT.unknown,
    "local-failed": TEXT.sealFailed,
    "version-mismatch": TEXT.versionMismatch,
    halted: TEXT.halted,
    closed: TEXT.closed,
    "reopen-failed": TEXT.transient,
    "bad-key": "API キーの形が違います（英数字と - _ の 1〜128 文字）",
  };
  return texts[kind] ?? TEXT.notSaved;
}

// 反映（apply）して、置き場②へ送る。apply() は Python で DB を直し、{kind: "changed" | "unchanged" | "stale" | ...} を返す
// （changed のときだけ送る。failed は写しに戻す）。拒まれたら最新を読み直して、判断 7 で決め、apply をやり直す（MAX_SEND_ATTEMPTS 回まで）。
// 戻り: {kind: ok | unchanged | stale | conflict | busy | token | transient | not-saved | halted | unsure | local-failed |
//   reopen-failed | closed | failed | ...apply の値, ...}。unsure は送ったか分からない（P2 と同じく確かめ中にして次の書き込みを止める。W6）
async function writeInternal({ kind, keyHashBefore = "", apply, latestHash = () => "" }) {
  const described = JSON.parse(helpers.describeInternal(kind, keyHashBefore));
  const opId = crypto.randomUUID();
  const snapshot = py2.snapshotDb();
  sendState.snapshot = snapshot;
  // 反映して、changed なら操作の番号を記録する（送る版に入れる）。反映の失敗は failed
  const applyOnce = async () => {
    try {
      const result = await apply();
      if (result.kind === "changed") helpers.recordOperation(opId);
      return result;
    } catch (error) {
      console.error("内部の書き込みを反映できません", error && error.name);
      return { kind: "failed" };
    }
  };
  let applied = await applyOnce();
  if (applied.kind !== "changed") {
    if (applied.kind === "failed") py2.restoreDb(snapshot);
    return applied;
  }
  try {
    post({ type: "save-status", kind: "sending" });
    // 送る・結果の振り分け・読み直し・当て直しの流れは P2 の書き込みと同じ関数（30-write.js の sendLoop）
    const done = await sendLoop({
      opId,
      label: described.label,
      snapshot,
      decide: () => py2.decide(described.policy, described.change, latestHash(), described.base_hash, ""),
      reapply: async () => {
        applied = await applyOnce();
        return applied.kind === "changed" ? null : { restore: applied.kind === "failed", outcome: applied };
      },
    });
    switch (done.kind) {
      case "ok":
        return { ...applied, kind: "ok", reloaded: done.reloaded };
      case "settle-failed":
      case "unknown":
        return { kind: "unsure", reloaded: done.reloaded }; // 送ったか分からない（確かめ中にした。W6）
      case "reapply-ended":
        return { ...done.outcome, reloaded: done.reloaded };
      default:
        // local-failed・version-mismatch・token・transient・halted・not-saved・conflict・busy・closed・reopen-failed
        return { kind: done.kind, reloaded: done.reloaded };
    }
  } catch (error) {
    // 想定していない失敗: 送ったか分からないので、メモリの DB は送る前の写しに戻し、確かめ中にして開き直しで決着させる（W1・W6）
    console.error("内部の書き込みの送信に失敗", error && error.name);
    try {
      py2.restoreDb(sendState.snapshot);
    } catch (restoreError) {
      console.error("写しに戻せません", restoreError && restoreError.name);
    }
    state = "unsure";
    await postSaveStatus("unsure").catch(() => {});
    return { kind: "unsure" };
  }
}

// さかのぼりを反映する。完了した run の対象が今の保有と違えば stale（反映しない）、保存した日が無ければ unchanged
async function applyBackfill() {
  const result = pricePy("backfill", nowIso());
  if (!result.ok) return { kind: "failed" };
  const summary = JSON.parse(result.value);
  if (summary.stale) return { kind: "stale" };
  if (summary.saved === 0 && summary.replaced === 0) return { kind: "unchanged", more: false };
  return { kind: "changed", more: summary.more === true };
}

// 開かなかった日の判定を保存して置き場②へ送る（判断 14）。1 回で足りなければ（1 銘柄 30 取引日まで）続きを待ち行列に入れ直す。
// 戻り: done・stale（保有が変わった。①からやり直す）・stop（前提が変わった）
async function saveBackfill(ctx) {
  for (let batch = 0; batch < MAX_BACKFILL_BATCHES; batch += 1) {
    const outcome = await priceStep(ctx, () => writeInternal({ kind: "rotation-backfill", apply: applyBackfill }));
    if (outcome === STALE) return "stop";
    if (outcome.kind === "stale") return "stale";
    // 置き場がこの一式と違う版に進んでいた。画面を取り直すと、再読み込みを促す知らせが消えるので、取り直さない
    if (outcome.kind === "version-mismatch") return "stop";
    // 判定を保存した（または、最新を読み直して別の端末の変更が入った）。殻は今の画面を取り直す
    if (outcome.kind === "ok" || outcome.reloaded) post({ type: "data-updated" });
    if (outcome.kind !== "ok" || !outcome.more) return "done";
  }
  return "done";
}

// ---- API キー ----

// 殻からの API キーの登録（待ち行列の中で、1 つの書き込みとして行う）。戻り: writeInternal の結果。
// 拒まれて最新を読み直したら、最新のキーのハッシュが反映の前と同じときだけ当て直し、違えば conflict（別の端末で変更されていました）
async function setPriceKeyCore(key) {
  if (state !== "unlocked") {
    const text = { offline: TEXT.offline, unsure: TEXT.unsure, token: TEXT.token, blocked: blockText }[state] ?? TEXT.halted;
    return { kind: "unavailable", text };
  }
  const hashOf = () => {
    const result = pricePy("priceKeyHash", PRICE_KEY_SALT);
    return result.ok ? result.value : "";
  };
  const before = hashOf();
  if (!before) return { kind: "failed" };
  const apply = async () => {
    if (!pricePy("setPriceKey", key).ok) return { kind: "bad-key" };
    return hashOf() === before ? { kind: "unchanged" } : { kind: "changed" };
  };
  return writeInternal({ kind: "price-api-key", keyHashBefore: before, apply, latestHash: hashOf });
}

async function setPriceKey(message) {
  let outcome;
  try {
    outcome = await setPriceKeyCore(String(message.key ?? ""));
  } catch (error) {
    console.error("API キーを登録できません", error && error.name);
    post({ type: "op-result", id: message.id, ok: false, reason: "failed", text: TEXT.notSaved });
    if (error instanceof TakenOver) becomeClosed();
    return;
  }
  const ok = outcome.kind === "ok" || outcome.kind === "unchanged";
  post({
    type: "op-result",
    id: message.id,
    ok,
    reason: outcome.kind,
    text: ok ? "" : (outcome.text ?? writeText(outcome.kind)),
  });
  afterSetPriceKey(outcome);
}

// キーの登録の後: 最新を読み直した（メモリの DB が別の端末の変更を含む版に替わった）なら、殻は今の画面を取り直す。
// 登録できたら、新しいキーで、すぐ取りに行く。版が違ったときは取り直さない（再読み込みを促す知らせが消えるため）
function afterSetPriceKey(outcome) {
  if (outcome.reloaded && outcome.kind !== "version-mismatch") post({ type: "data-updated" });
  if (outcome.kind === "ok" || outcome.kind === "unchanged") triggerRefresh();
}

// ---- 試験の入口（boot に test: true があり、一式が test_hooks のときだけ。50-market.js の runMarketTest から）----

async function runPricesTest(message, done) {
  if (message.op === "price-timing") {
    // 系列の間の待ちを足す・429 の待ちを短くする（null で元に戻す）。production: true なら、1 分の枠を本番どおりにする
    testFlags.priceGapMs = message.gapMs ?? null;
    testFlags.priceRetryMs = message.retryMs ?? null;
    testFlags.productionTiming = Boolean(message.production);
    done();
  } else if (message.op === "price-key") {
    const outcome = await enqueueStep(() => setPriceKeyCore(String(message.key ?? "")));
    done({ outcome: outcome.kind });
    afterSetPriceKey(outcome);
  } else if (message.op === "post-count") {
    done({ count: postCounts[String(message.kind)] ?? 0 }); // 殻に送った伝言の数（種類ごと。kind に伝言の type を渡す）
  } else if (message.op === "price-last") {
    done({ last: lastPriceStatus });
  } else if (message.op === "price-calls") {
    // 今日（UTC）送った回数を端末の記録に書く（上限の試験）
    await ownerTx((record) => ({ record: { ...record, price_calls: { day: utcDay(), count: Number(message.count) } } }));
    done();
  } else if (message.op === "prices-store") {
    // 端末の控え（IndexedDB の prices）の要約。封じてあること（SQLite の見出しが見えないこと）も見る
    const sealed = await readSealedPrices();
    const head = sealed ? new TextDecoder("latin1").decode(sealed.slice(0, 15)) : "";
    done({ present: sealed !== null, bytes: sealed ? sealed.byteLength : 0, plain: head === "SQLite format 3" });
  } else {
    throw new Error(`知らない試験の操作: ${String(message.op).slice(0, 40)}`); // 40-requests.js の runTest が失敗として返す
  }
}
