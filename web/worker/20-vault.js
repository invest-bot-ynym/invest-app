
// ---- P2: 端末の控え（IndexedDB）----
// 計画 docs/plans/2026-12-09-browser-runtime-p2.md の Task 7・8（判断 6・17〜21、不変条件 W1〜W6）。
// device の record: {format, owner_gen, repo, prices_repo, kdf, salt, tokens_sealed, passkey, confirmed, unsure, price_calls}（平文の欄は秘密でないものだけ。
// prices_repo は置き場③のリポジトリ名で、任意。空文字なら③を使わない。price_calls は {day: UTC の日付, count: その日に Twelve Data へ送った回数}）
// files: パス → {blob_sha, cipher, plain_hash}（最後に確かめた版の一式）
// market（P3）: manifest・core・facts-NN・overlay（50-market.js）。prices（P3 Task 9）: db（端末の鍵で封じた prices.db。60-prices.js）

const DB_NAME = "app-state";
const DB_VERSION = 4; // 3: personal をやめ、device と files を足した／4: market と prices を足した（殻の shell.js と同じ値にする）
const DEVICE_STORE = "device";
const DEVICE_KEY = "record";
const FILES_STORE = "files";
const FAILURES_STORE = "snapshot-failures";
// P3: 公開データと上書きの控え（鍵は manifest・core・facts-NN・overlay）と、株価の DB（鍵は db。封じたバイト列。Task 9 が使う）
const MARKET_STORE = "market";
const PRICES_STORE = "prices";
const OLD_PERSONAL_STORE = "personal"; // P1 の暗号文（架空データだけ）。版 3 への移行で消す

// 書き込みのトランザクションが、この Worker の持ち主の世代と合わなかった（別のタブが取り上げた。判断 6）
class TakenOver extends Error {}

// 止める理由（rollback・fork・corrupt・missing・empty）
class Halt extends Error {
  constructor(reason) {
    super(reason);
    this.reason = reason;
  }
}

function upgradeAppState(db) {
  if (db.objectStoreNames.contains(OLD_PERSONAL_STORE)) db.deleteObjectStore(OLD_PERSONAL_STORE);
  for (const name of [FAILURES_STORE, DEVICE_STORE, FILES_STORE, MARKET_STORE, PRICES_STORE]) {
    if (!db.objectStoreNames.contains(name)) db.createObjectStore(name);
  }
}

function openDb() {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open(DB_NAME, DB_VERSION);
    request.onupgradeneeded = () => upgradeAppState(request.result);
    request.onsuccess = () => {
      const db = request.result;
      db.onversionchange = () => db.close();
      resolve(db);
    };
    request.onerror = () => reject(request.error);
  });
}

async function readRecord() {
  const db = await openDb();
  try {
    return await new Promise((resolve, reject) => {
      const request = db.transaction(DEVICE_STORE, "readonly").objectStore(DEVICE_STORE).get(DEVICE_KEY);
      request.onsuccess = () => resolve(request.result ?? null);
      request.onerror = () => reject(request.error);
    });
  } finally {
    db.close();
  }
}

// 端末の記録と控えの一式を、同じトランザクションで読む
async function readState() {
  const db = await openDb();
  try {
    return await new Promise((resolve, reject) => {
      const tx = db.transaction([DEVICE_STORE, FILES_STORE], "readonly");
      const out = { record: null, files: new Map() };
      const get = tx.objectStore(DEVICE_STORE).get(DEVICE_KEY);
      get.onsuccess = () => {
        out.record = get.result ?? null;
      };
      const cursor = tx.objectStore(FILES_STORE).openCursor();
      cursor.onsuccess = () => {
        const current = cursor.result;
        if (!current) return;
        out.files.set(String(current.key), current.value);
        current.continue();
      };
      tx.oncomplete = () => resolve(out);
      tx.onabort = () => reject(tx.error || new Error("読み取りが取り消された"));
    });
  } finally {
    db.close();
  }
}

// 端末の控えを書くトランザクション。最初に owner_gen が自分の世代と同じことを確かめ、違えば何も書かずに TakenOver（判断 6）。
// change(record) は同期で {record?, files?: Map（一式を置き換える）, market?: Map（鍵 → 値。null は消す。P3）,
// prices?: Map（同じ形。株価の DB の控え。P3 Task 9）} を返す。
// 例外を投げるとトランザクションごと取り消す。
// fault は試験の入口（fail-tx）でこのトランザクションだけを失敗させる名前
async function ownerTx(change, fault = null) {
  const db = await openDb();
  try {
    await new Promise((resolve, reject) => {
      const tx = db.transaction([DEVICE_STORE, FILES_STORE, MARKET_STORE, PRICES_STORE], "readwrite");
      const device = tx.objectStore(DEVICE_STORE);
      const filesStore = tx.objectStore(FILES_STORE);
      const marketStore = tx.objectStore(MARKET_STORE);
      const pricesStore = tx.objectStore(PRICES_STORE);
      let failure = null;
      const get = device.get(DEVICE_KEY);
      get.onsuccess = () => {
        const record = get.result;
        try {
          if (!record || ownerGen === null || record.owner_gen !== ownerGen) throw new TakenOver("持ち主の世代が違う");
          if (fault !== null && testFlags.failTx === fault) {
            testFlags.failTx = null;
            throw new Error(`試験: ${fault} のトランザクションを失敗させる`);
          }
          const result = change(record);
          if (result.record) device.put(result.record, DEVICE_KEY);
          if (result.files) {
            filesStore.clear();
            for (const [path, entry] of result.files) filesStore.put(entry, path);
          }
          for (const [map, store] of [
            [result.market, marketStore],
            [result.prices, pricesStore],
          ]) {
            if (!map) continue;
            for (const [key, value] of map) {
              if (value === null) store.delete(key);
              else store.put(value, key);
            }
          }
        } catch (error) {
          failure = error;
          tx.abort();
        }
      };
      tx.oncomplete = () => resolve();
      tx.onabort = () => reject(failure || tx.error || new Error("端末の控えの書き込みが取り消された"));
    });
  } finally {
    db.close();
  }
}

async function assertOwner() {
  const record = await readRecord();
  if (!record || ownerGen === null || record.owner_gen !== ownerGen) throw new TakenOver("持ち主の世代が違う");
}

// ---- P2: バイト列の変換 ----

function bytesToB64(bytes) {
  let binary = "";
  const step = 0x8000;
  for (let i = 0; i < bytes.length; i += step) binary += String.fromCharCode.apply(null, bytes.subarray(i, i + step));
  return btoa(binary);
}

function b64ToBytes(text) {
  const binary = atob(text);
  const out = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i += 1) out[i] = binary.charCodeAt(i);
  return out;
}

function hexToBytes(hex) {
  const out = new Uint8Array(hex.length / 2);
  for (let i = 0; i < out.length; i += 1) out[i] = parseInt(hex.slice(i * 2, i * 2 + 2), 16);
  return out;
}

const asBytes = (value) => (value instanceof Uint8Array ? value : new Uint8Array(value));

// ---- P2: Python の入口（worker_entry の P2 の関数）----

const py2 = {
  derive: (passphrase, saltHex, kdf) => helpers.derive(passphrase, hexToBytes(saltHex), JSON.stringify(kdf)) === "ok",
  deriveFromPrf: (prf, wrapped) => helpers.deriveFromPrf(asBytes(prf), asBytes(wrapped)) === "ok",
  wrapRoot: (prf) => copyBytes(toJsAndDestroy(helpers.wrapRoot(asBytes(prf)))),
  keepPrevious: () => helpers.keepPrevious(),
  forgetPrevious: () => helpers.forgetPrevious(),
  sealDevice: (plain, purpose) => copyBytes(toJsAndDestroy(helpers.sealDevice(asBytes(plain), purpose))),
  openDevice(blob, purpose, slot) {
    const value = helpers.openDevice(asBytes(blob), purpose, slot);
    return value ? copyBytes(toJsAndDestroy(value)) : null;
  },
  peek(blob) {
    const text = helpers.peek(blob);
    return text ? JSON.parse(text) : null;
  },
  verify(blob, slot) {
    const text = helpers.verify(blob, slot);
    return text ? JSON.parse(text) : null;
  },
  load(main, chunks) {
    const text = helpers.load(main, JSON.stringify(chunks));
    return text ? JSON.parse(text) : null;
  },
  build: (seq, prevHash, previous) => JSON.parse(helpers.build(seq, prevHash, JSON.stringify(previous))),
  snapshotDb: () => copyBytes(toJsAndDestroy(helpers.snapshotDb())),
  restoreDb: (bytes) => helpers.restoreDb(bytes),
  describe(method, path, contentType, body) {
    const text = helpers.describe(method, path, contentType, body);
    return text ? JSON.parse(text) : null;
  },
  targetHash: (key) => helpers.targetHash(key),
  rebind: (path, key, rebind) => helpers.rebind(path, key, JSON.stringify(rebind ?? {})),
  decide: (policy, change, latest, base, result) => helpers.decide(policy, change, latest, base, result),
  exportBundle: (files) => copyBytes(toJsAndDestroy(helpers.exportBundle(JSON.stringify(files)))),
};

let hasPrevious = false; // Python の「前の鍵」の枠に鍵がある（合言葉を変えた後の登録し直しの間だけ。判断 16）

// 今の鍵で開き、開けなければ前の鍵で開く（合言葉を変えた版をまたいで鎖をたどる。判断 16）
function verifyAny(blob) {
  const current = py2.verify(blob, "current");
  if (current) return current;
  return hasPrevious ? py2.verify(blob, "previous") : null;
}

// ---- P2: 置き場②（GitHub の Git Data API）----

const GH_TIMEOUT_MS = 20_000;
const GH_API_VERSION = "2026-03-10";
const REF_PATH = "/git/refs/heads/main";
const MAIN_PATH = "vault/main.enc";
const ARCHIVE_DIR = "vault/archive/";
const MAX_SEND_ATTEMPTS = 3;
const MAX_RESOLVE_ATTEMPTS = 3;
const MAX_HISTORY_PAGES = 1000;
const REPO_RE = /^[A-Za-z0-9][A-Za-z0-9-]{0,38}\/[A-Za-z0-9._-]{1,100}$/;

// {repo, token, pricesRepo, token3}。トークンはこの Worker のメモリだけが持つ（殻・Python・IndexedDB の平文に出さない）。
// pricesRepo・token3 は置き場③（上書き）の分で、どちらか一方でも空なら③は使わない
let session = null;

class GhError extends Error {
  // kind: "transient"（一時の失敗）・"token"（401）・"missing"（見えない）・"nonff"（fast-forward でない）・"rejected"
  constructor(kind, status) {
    super(`GitHub ${kind} ${status}`);
    this.kind = kind;
    this.status = status;
  }
}

const isSha = (value) => typeof value === "string" && /^[0-9a-f]{40}$/.test(value);

// 取得の失敗の分け方（計画 Task 7。どの段でも同じ）
function classifyFailure(response, json) {
  const status = response.status;
  const message = String((json && json.message) || "");
  if (status === 401) return "token";
  if (status === 422) return /not a fast forward/i.test(message) ? "nonff" : "rejected";
  if (status === 429 || status >= 500) return "transient";
  if (status === 403) {
    const limited = response.headers.get("x-ratelimit-remaining") === "0" || /rate limit/i.test(message);
    return limited ? "transient" : "missing";
  }
  if (status === 404) return "missing";
  return "rejected";
}

// GitHub の API を 1 回呼ぶ。宛先はビルドで決めた GITHUB_API の下だけ（判断 12）。時間切れは 20 秒。
// target は {repo, token}（既定は置き場②。置き場③を読むときは③の {repo, token} を渡す。P3 Task 8）
async function gh(method, pathOrUrl, { body = null, raw = false, target = session } = {}) {
  const url = pathOrUrl.startsWith(`${GITHUB_API}/`) ? pathOrUrl : `${GITHUB_API}/repos/${target.repo}${pathOrUrl}`;
  if (!url.startsWith(`${GITHUB_API}/`)) throw new GhError("rejected", 0);
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), GH_TIMEOUT_MS);
  try {
    const headers = {
      Accept: raw ? "application/vnd.github.raw+json" : "application/vnd.github+json",
      "X-GitHub-Api-Version": GH_API_VERSION,
      Authorization: `Bearer ${target.token}`,
    };
    if (body !== null) headers["Content-Type"] = "application/json";
    let response;
    try {
      response = await fetch(url, {
        method,
        headers,
        body: body === null ? undefined : JSON.stringify(body),
        cache: "no-store",
        credentials: "omit",
        redirect: "error",
        signal: controller.signal,
      });
    } catch (error) {
      throw new GhError("transient", 0);
    }
    let json = null;
    let bytes = null;
    try {
      if (raw && response.ok) bytes = new Uint8Array(await response.arrayBuffer());
      else {
        const text = await response.text();
        json = text ? JSON.parse(text) : null;
      }
    } catch (error) {
      if (response.ok) throw new GhError("transient", response.status);
    }
    if (!response.ok) throw new GhError(classifyFailure(response, json), response.status);
    return { status: response.status, json, bytes, headers: response.headers };
  } finally {
    clearTimeout(timer);
  }
}

async function fetchRefSha() {
  const sha = (await gh("GET", "/git/ref/heads/main")).json?.object?.sha;
  if (!isSha(sha)) throw new GhError("rejected", 0);
  return sha;
}

async function fetchTreeOf(commitSha) {
  const sha = (await gh("GET", `/git/commits/${commitSha}`)).json?.tree?.sha;
  if (!isSha(sha)) throw new GhError("rejected", 0);
  return sha;
}

// tree の要素は外からの値。オブジェクトで path が文字列のものだけを残す（null や型の違う要素で落ちない）。
// 再帰なしの tree まで truncated なら一覧を信じられないので、置き場に届かないものとして扱う
async function getTree(sha, recursive) {
  const json = (await gh("GET", `/git/trees/${sha}${recursive ? "?recursive=1" : ""}`)).json;
  if (!json || !Array.isArray(json.tree)) throw new GhError("rejected", 0);
  if (!recursive && json.truncated) throw new GhError("rejected", 0);
  const tree = json.tree.filter((entry) => entry !== null && typeof entry === "object" && typeof entry.path === "string");
  return { ...json, tree };
}

const findEntry = (tree, name, type) => tree.tree.find((entry) => entry.path === name && entry.type === type && isSha(entry.sha));

async function walkTree(sha, prefix, into) {
  for (const entry of (await getTree(sha, false)).tree) {
    if (!isSha(entry.sha)) continue;
    if (entry.type === "blob") into.set(`${prefix}${entry.path}`, entry.sha);
    else if (entry.type === "tree") await walkTree(entry.sha, `${prefix}${entry.path}/`, into);
  }
}

// commit の tree から vault/main.enc と vault/archive/ の下の全ファイルを集める。
// recursive=1 の応答が truncated なら、vault・vault/archive・その下の表ごとの tree を再帰なしで 1 つずつ取る（計画 Task 7）
async function listVault(treeSha) {
  const out = { main: null, chunks: new Map() };
  const whole = await getTree(treeSha, true);
  if (!whole.truncated) {
    for (const entry of whole.tree) {
      if (entry.type !== "blob" || !isSha(entry.sha)) continue;
      if (entry.path === MAIN_PATH) out.main = entry.sha;
      else if (entry.path.startsWith(ARCHIVE_DIR)) out.chunks.set(entry.path, entry.sha);
    }
    return out;
  }
  const vault = findEntry(await getTree(treeSha, false), "vault", "tree");
  if (!vault) return out;
  const vaultTree = await getTree(vault.sha, false);
  const main = findEntry(vaultTree, "main.enc", "blob");
  if (main) out.main = main.sha;
  const archive = findEntry(vaultTree, "archive", "tree");
  if (archive) await walkTree(archive.sha, ARCHIVE_DIR, out.chunks);
  return out;
}

// 鎖をたどるときの、ある commit の vault/main.enc の blob（再帰なしで 2 段だけ取る）
async function mainShaOfTree(treeSha) {
  const vault = findEntry(await getTree(treeSha, false), "vault", "tree");
  if (!vault) return null;
  const main = findEntry(await getTree(vault.sha, false), "main.enc", "blob");
  return main ? main.sha : null;
}

// 控えの一式から、blob の sha → 暗号文（同じものは取りに行かない）
function knownBlobs(files) {
  const known = new Map();
  for (const entry of files.values()) if (isSha(entry.blob_sha)) known.set(entry.blob_sha, asBytes(entry.cipher));
  return known;
}

// git の blob の sha（"blob <長さ>\0" を前に付けた中身の SHA-1）
async function gitBlobSha(bytes) {
  const head = new TextEncoder().encode(`blob ${bytes.length}\0`);
  const whole = new Uint8Array(head.length + bytes.length);
  whole.set(head, 0);
  whole.set(bytes, head.length);
  return [...new Uint8Array(await crypto.subtle.digest("SHA-1", whole))].map((b) => b.toString(16).padStart(2, "0")).join("");
}

// 控えの暗号文は、名前（blob の sha）と中身が合うときだけ使う。端末の控えが壊れていても、置き場から取り直して開ける
async function getBlob(sha, known) {
  const hit = known && known.get(sha);
  if (hit && (await gitBlobSha(hit)) === sha) return hit;
  const bytes = (await gh("GET", `/git/blobs/${sha}`, { raw: true })).bytes;
  if (known) known.set(sha, bytes);
  return bytes;
}

// ある commit の置き場の版（main は取り、peek まで。チャンクは一覧だけ）
async function fetchVersionAt(commitSha, known) {
  const tree = await fetchTreeOf(commitSha);
  const listing = await listVault(tree);
  if (!listing.main) return { commit: commitSha, tree, empty: true };
  const main = await getBlob(listing.main, known);
  return { commit: commitSha, tree, listing, mainSha: listing.main, main, peek: py2.peek(main), empty: false };
}

async function fetchLatest(known) {
  return fetchVersionAt(await fetchRefSha(), known);
}

function nextLink(header) {
  if (!header) return null;
  for (const part of header.split(",")) {
    const match = /<([^>]+)>\s*;\s*rel="next"/.exec(part);
    if (match && match[1].startsWith(`${GITHUB_API}/`)) return match[1];
  }
  return null;
}

// vault/main.enc を変えた commit を、fromCommit から新しい順に（per_page=100・Link の next をたどる）
async function* mainHistory(fromCommit) {
  const first = `/commits?sha=${fromCommit}&path=${encodeURIComponent(MAIN_PATH)}&per_page=100`;
  let url = first;
  for (let page = 1; url && page <= MAX_HISTORY_PAGES; page += 1) {
    const response = await gh("GET", url);
    const items = Array.isArray(response.json) ? response.json : [];
    for (const item of items) {
      if (isSha(item && item.sha) && isSha(item && item.commit && item.commit.tree && item.commit.tree.sha)) {
        yield { commit: item.sha, tree: item.commit.tree.sha };
      }
    }
    const next = nextLink(response.headers.get("link"));
    if (next) url = next;
    else url = items.length >= 100 ? `${first}&page=${page + 1}` : null;
  }
}

// 認証した最新（latestV）から鎖をたどり、通し番号 stopSeq の版のハッシュ（{seq, hash}。認証済みの値）を返す。
// 前のハッシュがつながらない・履歴が途切れる・通し番号の差の数だけたどっても届かなければ null（呼ぶ側が fork にする）。
// 1 つ前の版のハッシュは、認証したヘッダーの前のハッシュそのものなので、その版を取りに行かない
// （控えから送り直した版は、巻き戻された後の ref を親にするので、git の履歴に 1 つ前の版が無い。判断 15）
async function walkChain(latest, latestV, stopSeq, known) {
  if (latestV.seq === stopSeq) return latestV;
  if (latestV.seq < stopSeq) return null;
  if (latestV.seq - 1 === stopSeq) return { seq: stopSeq, hash: latestV.prev_hash };
  let expected = latestV.prev_hash;
  let remaining = latestV.seq - stopSeq;
  for await (const item of mainHistory(latest.commit)) {
    const mainSha = await mainShaOfTree(item.tree);
    if (mainSha === latest.mainSha) continue; // 最新そのもの（vault/main.enc を変えていない commit を含む）
    if (!mainSha) return null;
    const version = verifyAny(await getBlob(mainSha, known));
    if (!version || version.hash !== expected) return null;
    if (version.seq === stopSeq) return version;
    remaining -= 1;
    if (version.seq < stopSeq || remaining <= 0) return null;
    if (version.seq - 1 === stopSeq) return { seq: stopSeq, hash: version.prev_hash };
    expected = version.prev_hash;
  }
  return null;
}

// 控え（または決着した確かめ中の版）との照合（設計 5-4）
async function compareChain(latest, latestV, base, nokey, known) {
  if (!base) return "first";
  if (nokey) return latestV.seq <= base.seq ? "rollback" : "fork-nokey"; // 判断 16（前の鍵なし）
  if (latestV.seq < base.seq) return "rollback";
  if (latestV.seq === base.seq) return latestV.hash === base.hash ? "ok" : "fork";
  const reached = await walkChain(latest, latestV, base.seq, known);
  return reached && reached.hash === base.hash ? "ok" : "fork";
}

// 版の一式（main とチャンク）を開いて personal.db に戻し、控えに置く一式を作る。開けなければ Halt("corrupt")
async function loadVersionFiles(version, known) {
  const chunks = {};
  const files = new Map();
  for (const [path, sha] of version.listing.chunks) {
    const blob = await getBlob(sha, known);
    chunks[path] = bytesToB64(blob);
    files.set(path, { blob_sha: sha, cipher: blob, plain_hash: "" });
  }
  const info = py2.load(version.main, chunks);
  if (!info) throw new Halt("corrupt");
  for (const [path, entry] of files) entry.plain_hash = String(info.chunk_plain_hashes[path] || "");
  files.set(MAIN_PATH, { blob_sha: version.mainSha, cipher: version.main, plain_hash: "" });
  return { info, files };
}

// 端末の控え（files）から personal.db を戻す（通信できないとき・送り直すとき）。開けなければ null
function loadLocal(files) {
  const main = files.get(MAIN_PATH);
  if (!main) return null;
  const chunks = {};
  for (const [path, entry] of files) if (path !== MAIN_PATH) chunks[path] = bytesToB64(asBytes(entry.cipher));
  return py2.load(asBytes(main.cipher), chunks);
}

const confirmedOf = (version, info) => ({
  seq: info.seq,
  hash: info.hash,
  commit: version.commit,
  tree: version.tree,
  saved_at: info.saved_at,
});

function previousChunks(files) {
  const previous = {};
  for (const [path, entry] of files) {
    if (path !== MAIN_PATH) previous[path] = { plain_hash: entry.plain_hash, cipher_b64: bytesToB64(asBytes(entry.cipher)) };
  }
  return previous;
}

// ---- P2: 確かめ中の決着（判断 19）----

// 戻り値: {outcome: "saved" | "not-saved" | "unknown"（一時の失敗）| "token" | "halt", reason?}
async function resolveUnsure(unsure, known) {
  try {
    for (let attempt = 0; attempt < MAX_RESOLVE_ATTEMPTS; attempt += 1) {
      const ref = await fetchRefSha();
      if (ref === unsure.commit_sha) return { outcome: "saved" };
      if (ref === unsure.parent_commit) {
        try {
          await gh("PATCH", REF_PATH, { body: { sha: unsure.commit_sha, force: false } });
          return { outcome: "saved" };
        } catch (error) {
          if (error instanceof GhError && error.kind === "nonff") continue; // その間に ref が動いた。最初から判定し直す
          throw error;
        }
      }
      const latest = await fetchLatest(known);
      if (latest.empty) return { outcome: "halt", reason: "missing" };
      const latestV = latest.peek ? verifyAny(latest.main) : null;
      if (!latestV) return { outcome: "halt", reason: "corrupt" };
      if (latestV.seq < unsure.seq) return { outcome: "not-saved" };
      const reached = await walkChain(latest, latestV, unsure.seq, known);
      if (!reached) return { outcome: "halt", reason: "fork" };
      return { outcome: reached.hash === unsure.main_hash ? "saved" : "not-saved" };
    }
    return { outcome: "unknown" };
  } catch (error) {
    if (!(error instanceof GhError)) throw error;
    if (error.kind === "token") return { outcome: "token" };
    if (error.kind === "missing") return { outcome: "halt", reason: "missing" };
    return { outcome: "unknown" };
  }
}

// 止まる前に、決着した確かめ中を控えへ反映する（保存済みなら作った版まで控えを進める。W4: 作った版は控えの子孫）。
// 作った版を取れない・開けないときは確かめ中のまま残す（次に開いたときにもう一度決着させる）
async function persistResolution(resolved, known) {
  try {
    if (!resolved.saved) {
      await ownerTx((record) => ({ record: { ...record, unsure: null } }));
      return;
    }
    const unsure = resolved.unsure;
    const created = await fetchVersionAt(unsure.commit_sha, known);
    if (created.empty) return;
    const version = verifyAny(created.main);
    if (!version || version.hash !== unsure.main_hash) return;
    const loaded = await loadVersionFiles(created, known);
    await ownerTx((record) => ({
      record: { ...record, confirmed: confirmedOf(created, loaded.info), unsure: null },
      files: loaded.files,
    }));
  } catch (error) {
    if (error instanceof TakenOver) throw error;
    console.error("確かめ中の決着を控えに書けません", error);
  }
}

// ---- P2: 開く手順（openVault）----

let pendingAccept = null; // 「置き場の最新を受け入れる」で使う {latest, extra}（fork のとき。最新は認証済み）
let pendingConfirm = null; // 初めての端末の「この版で開きます」で使う {latest, extra}
let pendingRekey = null; // 合言葉を変えた後の流れで使う {latest}
let haltReason = null;

function haltResult(reason, latestV, record, variant = null) {
  return { kind: "halt", reason, variant, latestV, confirmed: record && record.confirmed ? record.confirmed : null };
}

function fetchFailure(error, record) {
  if (!(error instanceof GhError)) throw error;
  if (error.kind === "token") return { kind: "token" };
  if (error.kind === "missing") return haltResult("missing", null, record);
  return { kind: "offline" };
}

// 置き場②の最新を読み、控えと照らして開く（設計 5-4）。
// opts.skipSaltCheck: 合言葉を変えた後の流れ・登録し直し（salt の違いをここで止めない）
// opts.nokey: 新しい合言葉の鍵しか無い（判断 16。鎖をたどらず通し番号だけで決める）
// opts.extra(): 最後のトランザクションで端末の記録に足す欄（salt・kdf・トークンなど）
async function openVault({ skipSaltCheck = false, nokey = false, extra = null, fault = null } = {}) {
  const { record, files } = await readState();
  const known = knownBlobs(files);
  let latest;
  try {
    latest = await fetchLatest(known);
  } catch (error) {
    return fetchFailure(error, record);
  }
  if (latest.empty) return haltResult(record && record.confirmed ? "missing" : "empty", null, record);
  if (!latest.peek) return haltResult("corrupt", null, record);
  if (!skipSaltCheck && latest.peek.salt !== record.salt) return { kind: "salt-mismatch", latest };
  let latestV = verifyAny(latest.main);
  if (!latestV) return haltResult("corrupt", null, record);

  let base = record.confirmed;
  let resolved = null;
  if (record.unsure) {
    const result = await resolveUnsure(record.unsure, known);
    if (result.outcome === "unknown") return { kind: "unsure-unknown" };
    if (result.outcome === "token") return { kind: "token" };
    if (result.outcome === "halt") return haltResult(result.reason, latestV, record);
    resolved = { unsure: record.unsure, saved: result.outcome === "saved" };
    if (resolved.saved) {
      base = { seq: record.unsure.seq, hash: record.unsure.main_hash, commit: record.unsure.commit_sha };
    }
    try {
      latest = await fetchLatest(known); // 決着で ref を進めたことがあるので取り直す
    } catch (error) {
      return { kind: "unsure-unknown" };
    }
    latestV = latest.empty || !latest.peek ? null : verifyAny(latest.main);
    if (!latestV) {
      await persistResolution(resolved, known);
      return { ...haltResult(latest.empty ? "missing" : "corrupt", null, record), resolved };
    }
  }

  let compared;
  try {
    compared = await compareChain(latest, latestV, base, nokey, known);
  } catch (error) {
    if (!(error instanceof GhError)) throw error;
    if (resolved) return { kind: "unsure-unknown" };
    return fetchFailure(error, record);
  }
  if (compared === "rollback" || compared === "fork" || compared === "fork-nokey") {
    if (resolved) await persistResolution(resolved, known);
    pendingAccept = compared === "rollback" ? null : { latest, extra };
    const reason = compared === "rollback" ? "rollback" : "fork";
    return { ...haltResult(reason, latestV, record, compared === "fork-nokey" ? "nokey" : null), resolved };
  }

  let loaded;
  try {
    loaded = await loadVersionFiles(latest, known);
  } catch (error) {
    if (error instanceof Halt) {
      if (resolved) await persistResolution(resolved, known);
      return { ...haltResult("corrupt", latestV, record), resolved };
    }
    if (!(error instanceof GhError)) throw error;
    return resolved ? { kind: "unsure-unknown" } : fetchFailure(error, record);
  }
  await ownerTx(
    (current) => ({
      record: { ...current, ...(extra ? extra() : {}), confirmed: confirmedOf(latest, loaded.info), unsure: null },
      files: loaded.files,
    }),
    fault,
  );
  return { kind: "open", info: loaded.info, resolved };
}

// ---- P2: 状態の知らせ ----

async function postSaveStatus(kind) {
  const record = await readRecord().catch(() => null);
  const savedAt = record && record.confirmed ? record.confirmed.saved_at : null;
  post({ type: "save-status", kind, saved_at: savedAt });
}

function currentSaveKind() {
  return { offline: "offline", unsure: "unsure", token: "token" }[state] || "saved";
}

function postResolved(resolved) {
  if (resolved && resolved.unsure) {
    post({ type: "unsure-resolved", label: resolved.unsure.label, saved: resolved.saved });
  }
}

function postHalted(result) {
  state = "halted";
  haltReason = result.reason;
  // 書き込みの途中で止まったとき、「送信中」の表示を残さない（止めた画面が理由を示すので、状態の行は消す）
  post({ type: "save-status", kind: "halted", saved_at: null });
  const brief = (value) => (value ? { seq: value.seq, saved_at: value.saved_at } : null);
  post({
    type: "halted",
    reason: result.reason,
    variant: result.variant || null,
    latest: brief(result.latestV),
    confirmed: brief(result.confirmed),
    canAccept: result.reason === "fork" && pendingAccept !== null,
    canResend: (result.reason === "rollback" || result.reason === "corrupt") && Boolean(result.confirmed),
  });
}

function becomeClosed() {
  state = "closed";
  session = null;
  post({ type: "taken-over" });
}

let appOpen = false;

async function ensureAppOpen() {
  if (appOpen) return;
  await helpers.openApp();
  appOpen = true;
}

// 個人データでアプリを開き、端末に封じて置いた株価の DB を、最初の画面の前に置く（P3 Task 9）。
// 済んだ段を殻へ知らせる（解錠の画面の区画が点く。docs/design/2026-12-25-p4-app.md の 5-5）
async function openWithPrices() {
  await ensureAppOpen();
  post({ type: "progress", stage: "vault-open" });
  await loadDevicePrices();
  post({ type: "progress", stage: "prices-open" });
}

// 読み込んだ版の personal の版がこの一式の期待と違う（配布の直後の古い一式・控えに戻した置き場など）。開かずに終える。
// 登録し直しなどでアプリが既に開いているときは、メモリの DB がもう置き換わっているので、書き込みと取り直しも止める
function refuseVersion() {
  session = null;
  post({ type: "unlock-failed", reason: "version" });
  if (!appOpen) return;
  state = "blocked";
  blockText = TEXT.versionMismatch;
  postVersionMismatch();
}

// 開く手順の結果を、Worker の状態と殻への知らせにする
async function finishOpen(result) {
  postResolved(result.resolved);
  switch (result.kind) {
    case "open":
      // info が無いのは控えからの送り直しの後（build_version が版を確かめてから送っている）
      if (result.info && !result.info.expected_head) {
        refuseVersion();
        return;
      }
      await openWithPrices();
      state = "unlocked";
      post({ type: "unlocked", mode: "online" });
      await postSaveStatus("saved");
      triggerRefresh();
      return;
    case "offline":
    case "unsure-unknown":
    case "token": {
      // 控えで開く（見るだけ。W6）。控えが無ければ開けない
      const { files } = await readState();
      const local = files.size === 0 ? null : loadLocal(files);
      if (!local) {
        session = null;
        const reason = result.kind === "token" ? "token-invalid" : "unreachable";
        post({ type: "unlock-failed", reason });
        return;
      }
      if (!local.expected_head) {
        refuseVersion();
        return;
      }
      await openWithPrices();
      state = { offline: "offline", "unsure-unknown": "unsure", token: "token" }[result.kind];
      post({ type: "unlocked", mode: state });
      await postSaveStatus(state);
      triggerRefresh();
      return;
    }
    case "halt":
      postHalted(result);
      return;
    case "salt-mismatch":
      pendingRekey = { latest: result.latest };
      post({ type: "need-new-passphrase" });
      return;
    default:
      throw new Error(`知らない結果: ${result.kind}`);
  }
}
