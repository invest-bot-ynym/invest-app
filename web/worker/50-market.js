
// ---- P3: 公開データ（置き場①）・facts・上書き（置き場③）----
// 計画 docs/plans/2026-12-12-browser-runtime-p3.md の判断 16・17・24・26、不変条件 M5・M6。
// Python の入口は src/browser/market_entry.py（10-boot.js の `_shell_*` の包み。戻りは {ok, value, error}）。
//
// - `loadPublicData`: 根の `data/manifest.json` と core を取り、検査（sha256・check_core）を通ってから `place_core` で置き、
//   端末（IndexedDB の market）に manifest と core を 1 つのトランザクションで残す。端末の控えは、検査を通った版でしか書き換えない。
//   取れない・検査を通らないときは端末の前の版（core_state: fallback）。それも無ければ殻に data-missing を知らせて止まる
// - `ensureFacts`: 銘柄の詳細・プロンプトの GET の前に、その銘柄の facts の分割 1 つを読み込む（取り始めたときの data_id を渡す）
// - `refreshOverlay`: 置き場③の `commits/main` → その commit の manifest → その commit の上書き（候補の一式。置き場③に置く版は
//   1 つだけ）。当てた上書きは端末の鍵で封じて残す。取れない・形式が違うときは端末の上書きを同じ検査で当てる
// - 契機（判断 26）は `triggerRefresh`: 解錠の後と、殻からの {type: "refresh"}。公開データ → 上書き → 株価（60-prices.js）の順に、
//   1 つの作業（refreshJob）として行う。**通信は待ち行列の外で行い**（待っている間に利用者の要求を止めない）、Python に触る所
//   （check_core・place_core・pick_overlay・apply_overlay・clear_overlay・set_fetch_state・ingest_series など）だけを、
//   まとめて 1 つの手順として待ち行列（enqueueStep）に入れる。手順の最初に、取り始めたときの前提（取り直してよい状態・
//   使っている core の版）が今も同じかを確かめ、違えば何もせずに捨てる（`place_core` が利用者の要求の途中で動かないようにする）。
//   作業が走っている間の契機は 1 つにまとめる（二重に取らない）
// ⚠ URL・応答の本文・トークンを console・例外・画面に出さない（M6）。ログに出すのは決まった文言と、例外の名前・種類だけ。

const MANIFEST_PATH = "data/manifest.json";
const CORE_FILE = "core.db.gz";
const MANIFEST_TIMEOUT_MS = 5_000;
const DATA_FILE_TIMEOUT_MS = 30_000;
const MAX_MANIFEST_BYTES = 4 * 1024 * 1024;
const MAX_VERSION_JSON_BYTES = 4096;
const DATA_ID_RE = /^[0-9a-f]{16}$/;
const SHA256_RE = /^[0-9a-f]{64}$/;
const OVERLAY_FILE_RE = /^overlay-[0-9a-f]{16}\.json\.gz$/;
const FACTS_KEY_RE = /^facts-\d{2}$/;
const REFRESH_STATES = ["unlocked", "offline", "unsure", "token"]; // 公開データ・上書きを取り直してよい状態（アプリが開いている）
// check_core の失敗のうち、版の違い（market_entry の PublicDataVersionError の文言。tests/test_market_entry.py がそろいを確かめる）
const CORE_VERSION_ERROR = "manifest の schema_head が、一式の schema_heads.json と合わない";
// pick_overlay の失敗のうち、置き場③の形式の違い（market_entry の _FORMAT_MESSAGE。同じ試験がそろいを確かめる）
const OVERLAY_FORMAT_ERROR = "上書きの形式が、この一式の読める形式と違う";

// 今使っている core: {dataId, shas}（`shas` は manifest の files の名前 → sha256）。Python の market_entry と同じ版を指す
let publicData = { dataId: "", shas: {} };
// 当てている上書きの印。変わったときだけ殻に data-updated を知らせる（"none" は上書きなし）
let overlayMark = "none";
let pendingFactsRun = null; // 試験の入口（facts-start）が取っている facts の取得

// Python の入口を呼ぶ。戻りは {ok, value?, error?}
function market(name, ...args) {
  return JSON.parse(helpers[name](...args));
}

function setFetchState(kind, value) {
  const result = market("setFetchState", kind, value);
  if (!result.ok) console.error("取得の状態を知らせられません", kind);
}

// ---- 取得（根の data/）----

function siteUrl(path) {
  return new URL(path, new URL("../../", base)).href; // base は <根>/b/<build_id>/
}

// 根の data/ の 1 ファイルを取る。毎回ネットワークへ（manifest は毎日変わり、試験の差し替えも古い応答を拾わないように）。
// 戻り: {ok, status, bytes}（status 0 は通信の失敗・時間切れ）
async function fetchPublic(path, timeoutMs) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const response = await fetch(siteUrl(path), { cache: "no-store", credentials: "omit", signal: controller.signal });
    if (!response.ok) return { ok: false, status: response.status, bytes: null };
    return { ok: true, status: response.status, bytes: new Uint8Array(await response.arrayBuffer()) };
  } catch (error) {
    return { ok: false, status: 0, bytes: null };
  } finally {
    clearTimeout(timer);
  }
}

// manifest から、取り込みの判断に要る欄だけを読む（中身の検査は Python の check_core）。壊れていれば null
function summarizeManifest(bytes) {
  if (!bytes || bytes.byteLength > MAX_MANIFEST_BYTES) return null;
  let body;
  try {
    body = JSON.parse(decoder.decode(bytes));
  } catch (error) {
    return null;
  }
  if (body === null || typeof body !== "object" || Array.isArray(body)) return null;
  const files = body.files;
  if (typeof body.data_id !== "string" || !DATA_ID_RE.test(body.data_id)) return null;
  if (files === null || typeof files !== "object" || Array.isArray(files)) return null;
  const shas = {};
  for (const [name, entry] of Object.entries(files)) {
    if (entry !== null && typeof entry === "object" && typeof entry.sha256 === "string" && SHA256_RE.test(entry.sha256)) {
      shas[name] = entry.sha256;
    }
  }
  return shas[CORE_FILE] ? { dataId: body.data_id, shas } : null;
}

// ---- 端末の控え（IndexedDB の market）----

const idbResult = (request) =>
  new Promise((resolve, reject) => {
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });

async function readMarket(keys) {
  const db = await openDb();
  try {
    const store = db.transaction(MARKET_STORE, "readonly").objectStore(MARKET_STORE);
    const values = await Promise.all(keys.map((key) => idbResult(store.get(key))));
    return new Map(keys.map((key, index) => [key, values[index] ?? null]));
  } finally {
    db.close();
  }
}

async function listMarketKeys() {
  const db = await openDb();
  try {
    return (await idbResult(db.transaction(MARKET_STORE, "readonly").objectStore(MARKET_STORE).getAllKeys())).map(String);
  } finally {
    db.close();
  }
}

// 鍵 → 値（null は消す）を 1 つのトランザクションで書く。解錠の後は持ち主の世代を確かめる（ownerTx。取り上げられていれば TakenOver）。
// 起動の間（まだ解錠していない）は公開データだけを書く（個人データには触れない）
async function writeMarket(entries) {
  if (entries.size === 0) return;
  if (ownerGen !== null) {
    await ownerTx(() => ({ market: entries }));
    return;
  }
  const db = await openDb();
  try {
    await new Promise((resolve, reject) => {
      const tx = db.transaction(MARKET_STORE, "readwrite");
      const store = tx.objectStore(MARKET_STORE);
      for (const [key, value] of entries) {
        if (value === null) store.delete(key);
        else store.put(value, key);
      }
      tx.oncomplete = () => resolve();
      tx.onabort = () => reject(tx.error || new Error("公開データの控えの書き込みが取り消された"));
    });
  } finally {
    db.close();
  }
}

// 端末の公開データの控え。読めない・壊れているときは空として扱う
async function readDevicePublic() {
  const empty = { manifest: null, core: null, summary: null };
  try {
    const stored = await readMarket(["manifest", "core"]);
    const manifest = stored.get("manifest");
    const core = stored.get("core");
    if (!(manifest instanceof Uint8Array) || !(core instanceof Uint8Array)) return empty;
    return { manifest, core, summary: summarizeManifest(manifest) };
  } catch (error) {
    console.error("端末の公開データの控えを読めません", error && error.name);
    return empty;
  }
}

// 新しい manifest の sha256 と合わなくなった facts の控えの鍵（core を替えたときに消す）
async function staleFactsKeys(shas) {
  const keys = (await listMarketKeys()).filter((key) => FACTS_KEY_RE.test(key));
  const stored = await readMarket(keys);
  return keys.filter((key) => {
    const entry = stored.get(key);
    return !entry || entry.sha256 !== shas[`${key}.db.gz`];
  });
}

// 検査を通った版を端末に置く（manifest と core は 1 つのトランザクション）。書けなくても、この回の表示は続ける
async function persistPublic(summary, manifestBytes, core) {
  const entries = new Map([["manifest", manifestBytes]]);
  try {
    if (!core.fromDevice) {
      entries.set("core", core.bytes);
      for (const key of await staleFactsKeys(summary.shas)) entries.set(key, null);
    }
    await writeMarket(entries);
  } catch (error) {
    if (error instanceof TakenOver) throw error;
    console.error("公開データを端末に置けません", error && error.name);
  }
}

// ---- 公開データ（起動のときと契機）----

// 端末の core が同じ版で中身が合うなら使い、無ければ取る。{bytes, fromDevice} / {retry: true}（404・sha256 の不一致）/ {bytes: null}
async function obtainCore(summary, device) {
  const wanted = summary.shas[CORE_FILE];
  if (device.core && device.summary && device.summary.dataId === summary.dataId && (await sha256Hex(device.core)) === wanted) {
    return { bytes: device.core, fromDevice: true };
  }
  const got = await fetchPublic(`data/${summary.dataId}/${CORE_FILE}`, DATA_FILE_TIMEOUT_MS);
  if (!got.ok) return got.status === 404 ? { retry: true } : { bytes: null };
  if ((await sha256Hex(got.bytes)) !== wanted) return { retry: true };
  return { bytes: got.bytes, fromDevice: false };
}

function adoptCore(summary) {
  publicData = { dataId: summary.dataId, shas: summary.shas };
  overlayMark = "none"; // place_core は上書きを外す
}

// 通信の間に前提が変わったので、取った物を捨てた（手順の戻り）
const STALE = Symbol("stale");
// 取った core の版がこの一式と違うので置かなかった（手順の戻り）
const OTHER_VERSION = Symbol("other-version");

// 通信の後の、Python に触る所を 1 つの手順にして行う。起動の間（boot）は要求がまだ無いのでそのまま行う。
// 取り直しの契機では待ち行列に入れ、最初に、取り始めたときの前提（取り直してよい状態・使っている core の版 `startId`）が
// 今も同じかを確かめる。違えば何もせず STALE
function applyStep(boot, startId, task) {
  if (boot) return (async () => task())();
  return enqueueStep(() => (canRefresh() && publicData.dataId === startId ? task() : STALE));
}

// 取った core を検査（check_core）して置く。通らなければ置かず、端末の控えも書き換えない。
// 置けたか（版の違いで置かなかったときは OTHER_VERSION）
function placeFetchedCore(summary, manifestBytes, core) {
  const checked = market("checkCore", core.bytes, manifestBytes);
  if (!checked.ok) {
    console.error("公開データの検査を通りません");
    return checked.error === CORE_VERSION_ERROR ? OTHER_VERSION : false;
  }
  if (!market("placeCore", core.bytes, manifestBytes).ok) return false;
  adoptCore(summary);
  setFetchState("core", "fresh");
  return true;
}

// 公開データを決めて置く。戻りは「core を替えた」（取り直しの契機で、殻に data-updated を知らせる）。
// boot: 起動のとき（まだ何も置いていない）。取れず、端末の控えも無ければ data-missing を知らせて Handled
async function loadPublicData({ boot = false } = {}) {
  const device = await readDevicePublic();
  const startId = publicData.dataId; // 取り始めたときの版（Python の手順の前提）
  let otherVersion = false; // 取れたが、版の違いで置けなかった（data-missing の文を替える）
  // 合わないとき（404・sha256 の不一致）は、1 回だけ manifest から取り直す（取っている間に版が替わったことがある）
  for (let round = 0; round < 2; round += 1) {
    const fetched = await fetchPublic(MANIFEST_PATH, MANIFEST_TIMEOUT_MS);
    if (!fetched.ok) {
      // 市場の版が変わる配布の直後は、版の違う公開データを置き場に残さない（deploy/pages_write.sh）。毎日の処理が作り直すまで 404
      otherVersion = fetched.status === 404;
      break;
    }
    const summary = summarizeManifest(fetched.bytes);
    if (summary === null) break;
    if (!boot && startId === summary.dataId) {
      await applyStep(boot, startId, () => setFetchState("core", "fresh"));
      return false;
    }
    const core = await obtainCore(summary, device);
    if (core.retry) continue;
    if (core.bytes === null) break;
    // 検査（check_core）を通ってから置く。通らなければ端末の控えは書き換えない
    const placed = await applyStep(boot, startId, () => placeFetchedCore(summary, fetched.bytes, core));
    if (placed === STALE) return false;
    otherVersion = placed === OTHER_VERSION;
    if (placed !== true) break;
    await persistPublic(summary, fetched.bytes, core);
    return true;
  }
  const used = await applyStep(boot, startId, () => useDevicePublic(device, boot, otherVersion));
  return used === STALE ? false : used;
}

// 取れなかった・検査を通らなかった。もう使っている版があればそのまま、起動のときは端末の前の版を置く
async function useDevicePublic(device, boot, otherVersion) {
  if (publicData.dataId) {
    setFetchState("core", "fallback");
    return false;
  }
  if (device.summary && (await sha256Hex(device.core)) === device.summary.shas[CORE_FILE]) {
    if (market("checkCore", device.core, device.manifest).ok && market("placeCore", device.core, device.manifest).ok) {
      adoptCore(device.summary);
      setFetchState("core", "fallback");
      return true;
    }
  }
  if (!boot) return false;
  post(otherVersion ? { type: "data-missing", reason: "version" } : { type: "data-missing" });
  throw new Handled("data");
}

function canRefresh() {
  return appOpen && REFRESH_STATES.includes(state);
}

// 待ち行列の中で、公開データを取り直す（新しい core に替えるのは、利用者の要求を処理していない間だけ）
async function refreshPublicData() {
  if (!canRefresh()) return;
  try {
    if (await loadPublicData({ boot: false })) post({ type: "data-updated" });
  } catch (error) {
    if (error instanceof TakenOver) throw error;
    if (!(error instanceof Handled)) console.error("公開データを取り直せません", error && error.name);
  }
}

// ---- facts（銘柄の詳細・プロンプトの前）----

// 分割 `part` から、`target` の画面が使う会社の行を読み込む（空なら全部の会社）。
// 端末の控え（manifest の sha256 と同じもの）を先に使い、無ければ取って控える。読み込めたか
async function loadFacts(part, target = "") {
  const dataId = helpers.currentDataId(); // 取り始める前に控える（読み込む直前に、今の core と同じかを Python が確かめる。M5）
  const name = `facts-${String(part).padStart(2, "0")}.db.gz`;
  const key = name.replace(".db.gz", "");
  const sha = publicData.shas[name];
  if (!dataId || !sha) return false;
  let cached = null;
  try {
    cached = (await readMarket([key])).get(key);
  } catch (error) {
    cached = null;
  }
  if (cached && cached.sha256 === sha && cached.bytes instanceof Uint8Array) {
    if (market("loadFactsPart", part, cached.bytes, dataId, target).ok) return true;
  }
  const got = await fetchPublic(`data/${dataId}/${name}`, DATA_FILE_TIMEOUT_MS);
  if (!got.ok) return false;
  if (!market("loadFactsPart", part, got.bytes, dataId, target).ok) return false; // 取っている間に core が替わった・sha256 が違う
  if (helpers.currentDataId() === dataId) {
    try {
      await writeMarket(new Map([[key, { sha256: sha, bytes: got.bytes }]]));
    } catch (error) {
      console.error("facts を端末に置けません", error && error.name); // 控えられなくても、この回は読み込めている
    }
  }
  return true;
}

// 取れなくても、そのまま画面を出す（財務の推移が `? データ不足` になる）
async function ensureFacts(method, target) {
  if (!publicData.dataId || helpers === null) return;
  let needed;
  try {
    const result = market("factsNeeded", method, target);
    needed = result.ok ? JSON.parse(result.value) : [];
  } catch (error) {
    return;
  }
  for (const part of needed) {
    try {
      await loadFacts(part, target);
    } catch (error) {
      console.error("facts を読み込めません", error && error.name);
    }
  }
}

// ---- 上書き（置き場③）----

// 端末の鍵で封じて残す形: 4 バイト（版の JSON の長さ）＋版の JSON ＋ 本体（gzip）
function packOverlay(versionJson, body) {
  const head = encoder.encode(versionJson);
  const out = new Uint8Array(4 + head.byteLength + body.byteLength);
  new DataView(out.buffer).setUint32(0, head.byteLength, false);
  out.set(head, 4);
  out.set(body, 4 + head.byteLength);
  return out;
}

function unpackOverlay(plain) {
  if (plain.byteLength < 4) return null;
  const length = new DataView(plain.buffer, plain.byteOffset, plain.byteLength).getUint32(0, false);
  if (length > MAX_VERSION_JSON_BYTES || 4 + length > plain.byteLength) return null;
  return { versionJson: decoder.decode(plain.slice(4, 4 + length)), body: plain.slice(4 + length) };
}

// 置き場③を読む相手（登録の画面の任意の欄。どちらか欠ければ使わない）
function thirdTarget() {
  if (!session || !session.token3 || !REPO_RE.test(session.pricesRepo || "")) return null;
  return { repo: session.pricesRepo, token: session.token3 };
}

// 取れなかった理由（M6: 名前だけ）。401・リポジトリが見えない（404・権限）は auth、通信の失敗は unreachable
function overlayProblem(error) {
  if (error instanceof GhError && (error.kind === "token" || error.kind === "missing")) return "auth";
  return "unreachable";
}

// manifest（置き場③）の `file`（本体の名前）。形が違えば null。取りに行く本体を決めるだけ（通信の前に Python に触らないため）。
// manifest の検査は、Python の `pick_overlay` が改めて行う
function overlayFileFor(manifestBytes) {
  try {
    const file = JSON.parse(decoder.decode(manifestBytes))?.file;
    return typeof file === "string" && OVERLAY_FILE_RE.test(file) ? file : null;
  } catch (error) {
    return null;
  }
}

// 同じ commit の、無くてもよいファイル（合図の説明の数字と、答え合わせの集計）。取れなければ null（候補の一式の流れは止めない）
async function fetchExtra(third, commit, name) {
  try {
    return (await gh("GET", `/contents/${name}?ref=${commit}`, { raw: true, target: third })).bytes;
  } catch (error) {
    if (error instanceof TakenOver) throw error;
    return null;
  }
}

// 置き場③の最新の commit を決め、その commit の manifest と本体を取る（通信だけ。Python に触らない）。
// 戻り: {manifest, file, body, guides, followup}。manifest に本体の名前が無ければ manifest のほかは null。途中の 404
// （付け替えで commit が消えた）は commit から 1 回だけ取り直す
async function fetchOverlay(third) {
  for (let attempt = 0; attempt < 2; attempt += 1) {
    const commit = (await gh("GET", "/commits/main", { target: third })).json?.sha;
    if (!isSha(commit)) throw new GhError("rejected", 0);
    try {
      const manifest = (await gh("GET", `/contents/manifest.json?ref=${commit}`, { raw: true, target: third })).bytes;
      const file = overlayFileFor(manifest);
      if (file === null) return { manifest, file: null, body: null, guides: null, followup: null };
      const body = (await gh("GET", `/contents/${file}?ref=${commit}`, { raw: true, target: third })).bytes;
      const guides = await fetchExtra(third, commit, "guides.json");
      return { manifest, file, body, guides, followup: await fetchExtra(third, commit, "followup-summary.json") };
    } catch (error) {
      // 消えた commit は、本物の GitHub では 404（記録した contract では 422 もありうる）で返る
      const gone = error instanceof GhError && (error.kind === "missing" || error.status === 422);
      if (!gone) throw error;
      if (attempt === 1) throw new GhError("rejected", 404); // 取り直しても無い。リポジトリが見えないのとは別
    }
  }
  throw new GhError("rejected", 0);
}

// 端末に封じて置いた上書きを当てる。当てられなければ（前の版のアプリが封じた形も）当ててある一式を外す。
// 戻りは当てた印（無ければ "none"）
async function applyDeviceOverlay() {
  try {
    const stored = (await readMarket(["overlay"])).get("overlay");
    const plain = stored instanceof Uint8Array ? py2.openDevice(stored, "overlay", "current") : null;
    const parts = plain && unpackOverlay(plain);
    if (parts && market("applyOverlay", parts.body, parts.versionJson, "device").ok) {
      return `device:${JSON.parse(parts.versionJson).sha256}`;
    }
  } catch (error) {
    console.error("端末の上書きを当てられません", error && error.name);
  }
  if (!market("clearOverlay").ok) console.error("上書きを外せません");
  return "none";
}

// 端末に置く（封じた形）。控えられなくても、この回は当てている
async function storeOverlay(sealed) {
  try {
    await writeMarket(new Map([["overlay", sealed]]));
  } catch (error) {
    if (error instanceof TakenOver) throw error;
    console.error("上書きを端末に置けません", error && error.name);
  }
}

// 取った上書き（`fetched`。取れなければ null で、理由は `problem`）を検査して当てる。Python に触る所だけを 1 つの手順にしたもの
// （待ち行列の中で行う）。取れなかった理由は overlay_error（出どころの overlay_source とは別）。
// 戻り: {sealed: 端末に置く封じた上書き（当てたときだけ）, changed: 当てた上書きの印が変わった}
async function applyFetchedOverlay(fetched, problem) {
  let mark = null;
  let sealed = null;
  if (fetched?.guides && !market("setGuides", fetched.guides).ok) console.error("合図の説明の数字を読めません");
  if (fetched) {
    // 集計が無ければ空のバイト列を渡し、前に読んだ分を消す（古い集計を今の結果として出さない）
    const followup = market("setFollowup", fetched.followup ?? new Uint8Array());
    if (fetched.followup && !followup.ok) console.error("答え合わせの集計を読めません");
    const picked = market("pickOverlay", fetched.manifest);
    if (!picked.ok) {
      // 置き場③が別の形式（毎日の処理がまだ新しい形で動いていない）か、壊れた manifest
      problem = picked.error === OVERLAY_FORMAT_ERROR ? "format" : "unreachable";
    } else {
      const version = JSON.parse(picked.value);
      if (fetched.body === null || version.file !== fetched.file) {
        problem = "unreachable";
      } else if (market("applyOverlay", fetched.body, picked.value, "fresh").ok) {
        mark = `fresh:${version.sha256}`;
        try {
          sealed = py2.sealDevice(packOverlay(picked.value, fetched.body), "overlay");
        } catch (error) {
          console.error("上書きを封じられません", error && error.name);
        }
      } else {
        problem = "waiting"; // 版の名前は合うが、本体が検査を通らない。直った版が出るのを待つ
      }
    }
  }
  setFetchState("overlay_error", mark === null ? problem : "");
  if (mark === null) mark = await applyDeviceOverlay();
  const changed = mark !== overlayMark;
  overlayMark = mark;
  return { sealed, changed };
}

// 置き場③の上書きを取り直して当てる。通信は待ち行列の外で行い、当てる所だけを待ち行列に入れる
async function refreshOverlay() {
  if (!canRefresh() || !publicData.dataId) return;
  const startId = publicData.dataId;
  const third = thirdTarget();
  let fetched = null;
  let problem = "";
  if (third) {
    try {
      fetched = await fetchOverlay(third);
    } catch (error) {
      if (error instanceof TakenOver) throw error;
      problem = overlayProblem(error);
    }
  }
  const applied = await enqueueStep(() =>
    canRefresh() && publicData.dataId === startId ? applyFetchedOverlay(fetched, problem) : STALE,
  );
  if (applied === STALE) return;
  if (applied.sealed) await storeOverlay(applied.sealed);
  if (applied.changed) post({ type: "data-updated" });
}

// ---- 契機 ----

// 公開データ → 上書き → 株価 の順（上書きは新しい core に合うものを当て、株価は今の保有に対して取るため）
async function refreshAll() {
  await refreshPublicData();
  await refreshOverlay();
  await refreshPrices();
}

let refreshRunning = false;
let refreshAgain = null; // 走っている間に届いた契機の範囲（無ければ null）
let refreshDone = Promise.resolve();

// 解錠の後と、殻からの {type: "refresh"}（scope "all"）。判定が変わりうる書き込みの後は "prices"（公開データと上書きは
// 取り直さず、株価と判定だけ）。作業が走っている間の契機は 1 つにまとめる（終わったらもう 1 回だけ回す。
// どれか 1 つでも "all" なら全部を行う）
function triggerRefresh(scope = "all") {
  if (refreshRunning) {
    if (refreshAgain !== "all") refreshAgain = scope;
    return;
  }
  refreshRunning = true;
  refreshDone = (async () => {
    try {
      let next = scope;
      do {
        refreshAgain = null;
        await (next === "all" ? refreshAll() : refreshPrices());
        next = refreshAgain;
      } while (next);
    } catch (error) {
      // 待ち行列の手順の中の TakenOver は、待ち行列が既に閉じている（二重に知らせない）
      if (error instanceof TakenOver) {
        if (state !== "closed") becomeClosed();
      } else {
        console.error("取り直しに失敗", error && error.name);
      }
    } finally {
      refreshRunning = false;
    }
  })();
}

// 待ち行列と、契機の作業（通信の待ちを含む）が全部終わるまで待つ（試験の入口 queue-idle）
async function untilIdle() {
  for (;;) {
    const waitedQueue = queue;
    const waitedRefresh = refreshDone;
    await waitedQueue;
    await waitedRefresh;
    if (waitedQueue === queue && waitedRefresh === refreshDone && !refreshRunning) return;
  }
}

// ---- 試験の入口（boot に test: true があり、一式が test_hooks のときだけ。40-requests.js の runTest から）----

async function runMarketTest(message) {
  const done = (extra = {}) => post({ type: "test-result", id: message.id, ...extra });
  if (message.op === "market-status") {
    // 画面の知らせの材料（data_status）と、今の core の版
    const status = market("dataStatus", new Date(Date.now()).toISOString());
    done({ dataId: helpers.currentDataId(), status: status.ok ? JSON.parse(status.value) : null, error: status.error ?? null });
  } else if (message.op === "market-store") {
    // 端末の控え（IndexedDB の market）の中身の要約。上書きが封じてあること（平文の欄が見えないこと）も見る
    const stored = await readMarket(await listMarketKeys());
    const summary = {};
    for (const [key, value] of stored) {
      if (value instanceof Uint8Array) summary[key] = { bytes: value.byteLength, gzip: value[0] === 0x1f && value[1] === 0x8b };
      else summary[key] = { sha256: value.sha256, bytes: value.bytes.byteLength };
    }
    const manifest = stored.get("manifest");
    const overlay = stored.get("overlay");
    done({
      summary,
      manifestDataId: manifest ? summarizeManifest(manifest)?.dataId ?? null : null,
      overlayPlain: overlay ? new TextDecoder("latin1").decode(overlay).includes("base_data_id") : null,
    });
  } else if (message.op === "market-parts") {
    // 読み込んだ facts の分割
    done({ parts: JSON.parse(py.runPython("import json\njson.dumps(sorted(_market._state.loaded_parts))")) });
  } else if (message.op === "queue-idle") {
    await untilIdle(); // 待ち行列に入っている作業と、契機の作業（通信の待ちを含む）が終わるまで
    done();
  } else if (message.op === "facts-start") {
    // 待ち行列を通さずに facts を取り始める（取っている間に core が替わる場合の試験。実際は待ち行列が防ぐ）
    pendingFactsRun = loadFacts(Number(message.part)).catch(() => false);
    done();
  } else if (message.op === "facts-result") {
    done({ loaded: await pendingFactsRun });
  } else if (message.op === "swap-core") {
    // 公開データを取り直す（契機の作業とは別に、通信だけを待ち行列の外で行う。置く所は待ち行列を通る）
    done({ changed: await loadPublicData({ boot: false }) });
  } else {
    await runPricesTest(message, done); // P3 Task 9 の株価の確認（60-prices.js）
  }
}
