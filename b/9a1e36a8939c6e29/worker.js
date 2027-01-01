// Web Worker。Pyodide を読み、アプリ（src/）を動かし、殻からの要求を処理する。
// 殻が `new Worker(blob の URL, {type: "module"})` で作る（Task 0 の結果。計画 Task 5）。
// blob: の Worker の基準の URL は blob: なので、ファイルの場所は `boot` で絶対の URL を受け取る。
//
// 殻 → Worker: {type: "boot", base, test?, snapshot?} /
//   {type: "unlock", ownerGen, passphrase?, prf?, wrapped?, register?: {repo, token, repo3, token3}} / {type: "confirm-open"} /
//   {type: "reload-wrap", id, secret}（再読み込みで使う包んだ鍵を作る。結果は op-result {ok, wrapped}。殻の 37-resume.js）/
//   {type: "new-passphrase", passphrase} / {type: "request", id, method, target, headers, body} /
//   {type: "accept-latest" | "resend-confirmed" | "export-confirmed" | "passkey-remove", id} /
//   {type: "passkey-wrap", id, prf, credentialId} / {type: "reopen"} / {type: "diag-request"} /
//   {type: "refresh"}（前面に戻ったとき。公開データと上書きと株価を取り直す。P3 判断 26）/
//   {type: "set-third", id, repo, token}（置き場③のリポジトリとトークンを登録する。空のリポジトリは③を使わない。結果は op-result。P3 Task 10）/
//   {type: "set-price-key", id, key}（Twelve Data の API キーを登録する。結果は op-result {ok, reason, text}。P3 Task 9）/
//   {type: "pass-review", id}（見送った候補の値動きを取る。結果は op-result {ok}。作り直し② C 部）/
//   {type: "test", op, ...}（一式が test_hooks で、`boot` に test: true があるときだけ。?test=1 の試験の入口）
// Worker → 殻: progress・ready・unlocked {mode}・unlock-failed {reason}・response {keepInput?}・asset-missing・
//   network-error・fatal、P2 の version-mismatch（メモリの DB の版が一式の期待と違う。保存せずに知らせる）・save-status・halted・confirm-latest・need-new-passphrase・unsure-resolved・
//   taken-over・reopened・op-result・export-result、diag（外への通信の件数）・test-result・test-point、
//   スナップショットの snapshot-reading・snapshot-verified（読み戻しの確かめが通った。P3）・snapshot-failed・snapshot-status（P1 の計画 Task 10）、
//   P3 の data-missing（公開データが 1 つも使えない。起動を止める）・data-updated（公開データを替えた・上書きを当てた・判定を保存した）・
//   price-status {kind: fetching | ok | failed | no-key | daily-cap, last: 前回の取引日（YYYY-MM-DD）か null}。
//
// 公開データ（P3。計画 docs/plans/2026-12-12-browser-runtime-p3.md の判断 16・17・24・26、50-market.js）:
// - 一式の根の `data/`（置き場①）から manifest と core を取り、検査を通ってから端末（IndexedDB の market）に置く。
//   ふつうの起動・作る回・読み戻す回の 3 つの経路のどれも、準備ができる前に `loadPublicData` で置く
//
// 個人データ（P2。計画 docs/plans/2026-12-09-browser-runtime-p2.md の Task 7・8）:
// - 置き場②（GitHub の private のリポジトリ）から開き、書き込みのたびに Git Data API で送ってから応答を返す
// - 端末の控え（IndexedDB の device・files）は、最後に確かめた版にしか進めない（不変条件 W1〜W6 は計画の 0-1 節）
//
// メモリのスナップショット（設計 docs/specs/2026-12-06-startup-snapshot-design.md の 4 章）:
// - boot の `snapshot` は殻が決める（{identifier, buildSeq, healthPaths, restore, make}。無ければふつうの起動）。
//   失敗の数え方・片付け・作り直しの判断は殻が持ち、Worker は保存と読み戻しだけを行う
// - 作る回: .so を決まった順で読み込む → ふつうに起動 → 確認用の DB で HEALTH_PATHS を出してハッシュを控える →
//   close_app → 保存してよい条件（Python の save_blockers と、この台本の jsSaveBlockers）が全部空なら保存
// - 読み戻す回: 保存を照合して読み戻す → reseed → ファイルを置く → 健全性の確認 → その日の公開データを置く
//   失敗したら snapshot-failed を返して止まる（殻が Worker を終了し、新しい Worker でふつうに起動する）
//
// ⚠ 合言葉と鍵は、Python の worker_entry だけが持つ。トークンはこの Worker のメモリだけが持つ。
//   HTML・殻への伝言・ログ・IndexedDB の平文の欄に載せない。トークンを送るのはビルドで決めた GITHUB_API の宛先だけ。
// ⚠ 保存までに動く Python は `js` を import しない（JS のオブジェクトへの参照が残ると保存が例外で止まる。設計 4-7）。
"use strict";

const SITE_PACKAGES = "/lib/python3.14/site-packages";
const APP_DIR = "/home/pyodide/app";
const DATA_DIR = "/home/pyodide/data";
// ビルドが埋める定数（P2 Task 6）。GitHub の API の宛先（実行のときに替えられない）と、試験の入口を入れるか
const GITHUB_API = "https://api.github.com";
const TEST_HOOKS = false;

const SNAPSHOT_CACHE = "snapshot-v1";
const SNAPSHOT_LOCK = "snapshot";
const SNAPSHOT_FORMAT = 1;
const MAX_SNAPSHOT_BYTES = 512 * 1024 * 1024; // 読み戻す前の長さの上限（線形メモリは約 75 MiB）
const MAX_META_BYTES = 1024 * 1024;
const GENERATION_HEADER = "x-snapshot-generation";
const CHECK_MARKET = "data/check-market.db";
const CHECK_PERSONAL = "data/check-personal.db";

const encoder = new TextEncoder();
const decoder = new TextDecoder();

// "booting" | "saving" | "ready" | "unlocked"（書ける）| "offline"（控えで開いた。見るだけ）|
// "unsure"（送ったか分からない書き込みがある。見るだけ）| "token"（トークンが無効。見るだけ）|
// "blocked"（置き場の合言葉か、個人データの版が変わった。書けない）| "halted"（止めた）| "closed"（別のタブが取り上げた）
let state = "booting";
let base = "";
let testMode = false;
let py = null;
let helpers = null; // Python の関数（worker_entry の薄い包み）
let M = null; // Emscripten の Module（.so を読み込む preRun で受け取る）
let ownerGen = null; // このタブの持ち主の世代（殻が Web Locks を取って device.owner_gen を進めた値。判断 6）
let unlocking = false;
let queue = Promise.resolve(); // 解錠の後の処理は 1 つずつ（DB と置き場に同時に触れない。判断 17）
const violations = [];
// failTx: 次の名前のトランザクションを 1 度だけ失敗させる。pauseBeforeSend: 次の書き込みで送る前に止まる
// priceGapMs・priceRetryMs: 株価の取得の、系列の間の待ち・429 の待ちを替える（60-prices.js。null は決まった値）
// productionTiming: 指定の無い待ちに本番の値を使う（試験の起動の既定は系列の間 0）。failNextRequest: 次の要求で 1 度だけ例外
const testFlags = {
  stallMs: 0,
  failTx: null,
  pauseBeforeSend: null,
  priceGapMs: null,
  priceRetryMs: null,
  productionTiming: false,
  failNextRequest: false,
};
let releasePause = null;
const receivedRequests = []; // 試験のときだけ、受けた要求を記録する（秘密が要求に入っていないことの試験）
// スナップショットの壊れ方を起こす口（boot の faults。試験のときだけ。計画 Task 11）:
//   make:table-grew（保存の前に関数テーブルを本当に 1 つ伸ばす）・make:so-unrecorded（.so の控えを 1 つ落とす）・
//   make:health-failed（健全性の確認に 404 の画面を足す）・make:js-ref（Python に JS のオブジェクトへの参照を残す）・
//   restore:stall（読み戻しの前に 60 秒止まる）・restore:health（確認用の market の代わりにその日の公開データを置く）
let faults = new Set();
let unlockMessages = 0; // 受けた解錠の伝言の数（準備の途中で Worker を切り替えたときに 1 度だけ渡ることの試験）
let clockOffsetMs = 0; // 試験のときだけ、Python が読む「いまの時刻」をずらす（Date.now を包む）

self.addEventListener("securitypolicyviolation", (event) => {
  violations.push(`${event.effectiveDirective} ${String(event.blockedURI).slice(0, 120)}`);
});

// 取りに行ったファイルの 404・通信の失敗は、殻に知らせて起動をやめる（fatal にしない）
class Handled extends Error {}

// 読み戻しの失敗（設計 4-5 の「失敗と見なすもの」）。殻に snapshot-failed で返す
class SnapshotFailure extends Error {}

const postCounts = {}; // 試験のときだけ、殻に送った伝言を種類ごとに数える（試験の入口 post-count）

function post(message, transfer) {
  if (testMode) postCounts[message.type] = (postCounts[message.type] ?? 0) + 1;
  self.postMessage(message, transfer || []);
}

async function get(path) {
  const url = new URL(path, base).href;
  let response;
  try {
    response = await fetch(url);
  } catch (error) {
    post({ type: "network-error", path });
    throw new Handled(path);
  }
  if (response.status === 404) {
    post({ type: "asset-missing", path });
    throw new Handled(path);
  }
  if (!response.ok) throw new Error(`${path} ${response.status}`);
  return response;
}

const arrayBuffer = async (path) => (await get(path)).arrayBuffer();

async function sha256Hex(bytes) {
  const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
  return Array.from(digest, (b) => b.toString(16).padStart(2, "0")).join("");
}

// ---- Python の包み ----

// worker_entry の薄い包み。JS から渡す値は文字列・数・Uint8Array だけ。
// 戻り値は Python の値のまま返し、JS の側で toJs して proxy を捨てる（`js` も `to_js` も import しない）
const PYTHON_HELPERS = `
import hashlib
import importlib
import json
import sys

importlib.invalidate_caches()
if "${APP_DIR}" not in sys.path:
    sys.path.insert(0, "${APP_DIR}")

from src.browser import market_entry as _market
from src.browser import snapshot as _snapshot
from src.browser import worker_entry


def _shell_configure(data_dir, heads_json, static_prefix):
    worker_entry.configure(
        data_dir=data_dir, expected_heads=json.loads(heads_json), static_prefix=static_prefix
    )


def _shell_reseed():
    _snapshot.reseed()


def _shell_bytes(value):
    return bytes(value.to_py())


# P2 の入口（worker_entry）。失敗は例外にせず、決まった値（"wrong"・空文字・None）で返す
# （例外の文言を JS へ渡さない。合言葉や鍵は例外にも入らないが、境界を狭くする）
def _shell_vault_errors():
    from src.storage import vault_v2

    return (vault_v2.VaultError, vault_v2.VaultFormatError, ValueError, RuntimeError, TypeError)


def _shell_derive(passphrase, salt, kdf_json):
    try:
        worker_entry.derive(str(passphrase), _shell_bytes(salt), str(kdf_json))
    except worker_entry.UnlockError:
        return "wrong"
    return "ok"


def _shell_derive_prf(prf, wrapped):
    try:
        worker_entry.derive_from_prf(_shell_bytes(prf), _shell_bytes(wrapped))
    except worker_entry.UnlockError:
        return "wrong"
    return "ok"


def _shell_wrap_root(prf):
    return memoryview(worker_entry.wrap_root(_shell_bytes(prf)))


def _shell_keep_previous():
    worker_entry.keep_previous_root()


def _shell_forget_previous():
    worker_entry.forget_previous_root()


def _shell_seal_device(plain, purpose):
    return memoryview(worker_entry.seal_device(_shell_bytes(plain), str(purpose)))


def _shell_open_device(blob, purpose, slot):
    try:
        return memoryview(worker_entry.open_device(_shell_bytes(blob), str(purpose), str(slot)))
    except (worker_entry.UnlockError, RuntimeError, ValueError):
        return None


def _shell_peek(blob):
    try:
        return worker_entry.peek(_shell_bytes(blob))
    except _shell_vault_errors():
        return ""


def _shell_verify(blob, slot):
    try:
        return worker_entry.verify_main(_shell_bytes(blob), str(slot))
    except _shell_vault_errors():
        return ""


def _shell_load(blob, chunks_json):
    try:
        return worker_entry.load_version(_shell_bytes(blob), str(chunks_json))
    except _shell_vault_errors():
        return ""


def _shell_build(seq, prev_hash, previous_json):
    return worker_entry.build_version(int(seq), str(prev_hash), str(previous_json))


def _shell_snapshot_db():
    return memoryview(worker_entry.snapshot_db())


def _shell_restore_db(db_bytes):
    worker_entry.restore_db(_shell_bytes(db_bytes))


def _shell_describe(method, path, content_type, body):
    return worker_entry.describe(str(method), str(path), str(content_type), _shell_bytes(body))


def _shell_target_hash(target_key):
    return worker_entry.target_hash(str(target_key))


def _shell_rebind(path, target_key, rebind_json):
    return worker_entry.rebind(str(path), str(target_key), str(rebind_json))


def _shell_decide(policy, change, latest_hash, base_hash, result_hash):
    return worker_entry.decide(str(policy), str(change), str(latest_hash), str(base_hash), str(result_hash))


def _shell_export(files_json):
    return memoryview(worker_entry.export_bundle(str(files_json)))


async def _shell_open_app():
    await worker_entry.open_app()


async def _shell_handle(method, target, headers_json, body, op_id):
    headers = [(str(k), str(v)) for k, v in json.loads(headers_json)]
    status, out_headers, data = await worker_entry.handle(
        method, target, headers, _shell_bytes(body), str(op_id or "")
    )
    return {"status": status, "headers": json.dumps(out_headers), "body": memoryview(data)}


def _shell_notice(title, message):
    return memoryview(worker_entry.render_notice(str(title), str(message)))


# P3 の入口（market_entry）。戻りは JSON の文字列 {"ok": true, "value": …} か {"ok": false, "error": 決まった文言}。
# 公開データ・上書きの検査の失敗は例外にせず、URL・本文・トークンを含まない文言だけを JS へ渡す（不変条件 M6）
def _shell_market(name, *args):
    try:
        return json.dumps({"ok": True, "value": getattr(_market, name)(*args)})
    except (_market.PublicDataError, _market.OverlayError) as error:
        return json.dumps({"ok": False, "error": str(error)})
    except Exception:
        return json.dumps({"ok": False, "error": "想定していない失敗"})


def _shell_check_core(db_gz, manifest):
    return _shell_market("check_core", _shell_bytes(db_gz), _shell_bytes(manifest).decode("utf-8", "replace"))


def _shell_place_core(db_gz, manifest):
    return _shell_market("place_core", _shell_bytes(db_gz), _shell_bytes(manifest).decode("utf-8", "replace"))


def _shell_current_data_id():
    return _market.current_data_id()


def _shell_facts_needed(method, target):
    return _shell_market("facts_needed", str(method), str(target))


def _shell_load_facts_part(part, db_gz, data_id, target):
    return _shell_market("load_facts_part", int(part), _shell_bytes(db_gz), str(data_id), str(target))


def _shell_pick_overlay(manifest):
    return _shell_market("pick_overlay", _shell_bytes(manifest))


def _shell_apply_overlay(data, version_json, source):
    return _shell_market("apply_overlay", _shell_bytes(data), str(version_json), str(source))


def _shell_clear_overlay():
    return _shell_market("clear_overlay")


def _shell_set_guides(data):
    return _shell_market("set_guides", _shell_bytes(data))


def _shell_set_followup(data):
    return _shell_market("set_followup", _shell_bytes(data))


def _shell_set_fetch_state(kind, value):
    return _shell_market("set_fetch_state", str(kind), str(value))


def _shell_data_status(now_iso):
    return _shell_market("data_status", str(now_iso))


# P3 Task 9 の入口（price_entry。株価の取得・さかのぼり・API キー）。戻りは _shell_market と同じ形。
# 起動を遅くしないよう、price_entry は使うときに読み込む（失敗の文言に URL・本文・キーを入れない。M6）
def _shell_price(name, *args):
    from src.browser import price_entry

    try:
        return json.dumps({"ok": True, "value": getattr(price_entry, name)(*args)})
    except price_entry.PriceEntryError as error:
        return json.dumps({"ok": False, "error": str(error)})
    except Exception:
        return json.dumps({"ok": False, "error": "想定していない失敗"})


def _shell_price_plan(now_iso, calls_today):
    return _shell_price("price_plan", str(now_iso), int(calls_today))


def _shell_price_api_key():
    return _shell_price("price_api_key")


def _shell_set_price_key(key):
    return _shell_price("set_price_api_key", str(key))


def _shell_price_key_hash(salt):
    return _shell_price("price_key_hash", _shell_bytes(salt))


def _shell_ingest_series(run_id, symbol, mode, status, body, now_iso):
    return _shell_price(
        "ingest_series", int(run_id), str(symbol), str(mode), int(status), str(body), str(now_iso)
    )


def _shell_pass_review_plan(now_iso, calls_today):
    return _shell_price("pass_review_plan", str(now_iso), int(calls_today))


def _shell_pass_review_ingest(symbol, status, body, now_iso):
    return _shell_price("pass_review_ingest", str(symbol), int(status), str(body), str(now_iso))


def _shell_finish_price_run(run_id, now_iso):
    return _shell_price("finish_price_run", int(run_id), str(now_iso))


def _shell_backfill(now_iso):
    return _shell_price("backfill", str(now_iso))


def _shell_load_prices(sealed):
    # JS の null は、Pyodide の版によって None にも jsnull にもなる。バイト列（JS の値）でなければ「端末の控えなし」
    return _shell_price("load_prices", _shell_bytes(sealed) if hasattr(sealed, "to_py") else None)


def _shell_dump_prices():
    from src.browser import price_entry

    return memoryview(price_entry.dump_prices())


def _shell_describe_internal(kind, key_hash):
    return worker_entry.describe_internal(str(kind), str(key_hash))


def _shell_record_operation(op_id):
    worker_entry.record_operation(str(op_id))


async def _shell_health(paths_json, for_save):
    """健全性の確認の画面を出し、{path: [状態, ハッシュ]} を JSON で返す。

    for_save（作る回）のときは、close_app の後に保存してよい条件と、開いたままのファイルも返す。
    """
    health = {}
    await worker_entry.open_app()
    try:
        for path in json.loads(paths_json):
            status, _headers, body = await worker_entry.handle("GET", path, [], b"")
            text = _snapshot.normalize_for_health(body.decode("utf-8", "replace"))
            health[path] = [status, hashlib.sha256(text.encode("utf-8")).hexdigest()]
    finally:
        await worker_entry.close_app()
    if not for_save:
        return json.dumps({"health": health})
    _snapshot.release_cached_files()
    return json.dumps(
        {"health": health, "blockers": _snapshot.save_blockers(), "open_files": _snapshot.new_open_files()}
    )
`;

const HELPER_NAMES = {
  configure: "_shell_configure",
  reseed: "_shell_reseed",
  openApp: "_shell_open_app",
  handle: "_shell_handle",
  notice: "_shell_notice",
  derive: "_shell_derive",
  deriveFromPrf: "_shell_derive_prf",
  wrapRoot: "_shell_wrap_root",
  keepPrevious: "_shell_keep_previous",
  forgetPrevious: "_shell_forget_previous",
  sealDevice: "_shell_seal_device",
  openDevice: "_shell_open_device",
  peek: "_shell_peek",
  verify: "_shell_verify",
  load: "_shell_load",
  build: "_shell_build",
  snapshotDb: "_shell_snapshot_db",
  restoreDb: "_shell_restore_db",
  describe: "_shell_describe",
  targetHash: "_shell_target_hash",
  rebind: "_shell_rebind",
  decide: "_shell_decide",
  exportBundle: "_shell_export",
  checkCore: "_shell_check_core",
  placeCore: "_shell_place_core",
  currentDataId: "_shell_current_data_id",
  factsNeeded: "_shell_facts_needed",
  loadFactsPart: "_shell_load_facts_part",
  pickOverlay: "_shell_pick_overlay",
  applyOverlay: "_shell_apply_overlay",
  clearOverlay: "_shell_clear_overlay",
  setGuides: "_shell_set_guides",
  setFollowup: "_shell_set_followup",
  setFetchState: "_shell_set_fetch_state",
  dataStatus: "_shell_data_status",
  pricePlan: "_shell_price_plan",
  priceApiKey: "_shell_price_api_key",
  setPriceKey: "_shell_set_price_key",
  priceKeyHash: "_shell_price_key_hash",
  ingestSeries: "_shell_ingest_series",
  finishPriceRun: "_shell_finish_price_run",
  backfill: "_shell_backfill",
  passReviewPlan: "_shell_pass_review_plan",
  passReviewIngest: "_shell_pass_review_ingest",
  loadPrices: "_shell_load_prices",
  dumpPrices: "_shell_dump_prices",
  describeInternal: "_shell_describe_internal",
  recordOperation: "_shell_record_operation",
};


function bindHelpers() {
  const g = py.globals;
  helpers = Object.fromEntries(Object.entries(HELPER_NAMES).map(([key, name]) => [key, g.get(name)]));
}

// 保存の前に、JS が持つ Python の関数への参照を捨てる（保存した後に取り直す）
function releaseHelpers() {
  for (const proxy of Object.values(helpers || {})) proxy?.destroy?.();
  helpers = null;
}

// Python の値（bytes の memoryview・dict）を JS の値にして、proxy を捨てる
function toJsAndDestroy(value, options) {
  if (!value || typeof value.toJs !== "function") return value;
  try {
    return value.toJs(options);
  } finally {
    value.destroy();
  }
}

function copyBytes(view) {
  const copy = new Uint8Array(view.byteLength);
  copy.set(view);
  return copy;
}

// 健全性の確認（作る回と読み戻す回で同じ）。runPythonAsync で動かし、引数は文字列の大域変数で渡す
async function runHealth(paths, forSave) {
  py.globals.set("_shell_health_paths", JSON.stringify(paths));
  try {
    const call = `await _shell_health(_shell_health_paths, ${forSave ? "True" : "False"})`;
    return JSON.parse(await py.runPythonAsync(call));
  } finally {
    py.globals.delete("_shell_health_paths");
  }
}

// ---- 起動 ----

// 作る回と読み戻す回: .so を Python の初期化の前に決まった順で読み込み、番地とテーブルの位置を控える
// （設計 4-1・4-7。P0 の worker_probe.js の手順）
function preloadFactory(indexURL, list, record) {
  return async (settings) => {
    settings.preRun.push((Module) => {
      M = Module;
      for (const entry of list) {
        // 初期化の前のメモリはヒープの終わりから順に取られるので、読み込む直前の _sbrk(0) がそのライブラリの番地
        record.bases.push([entry.path, Module._sbrk(0) >>> 0, Module.wasmTable.length]);
        const localScope = {};
        const dso = { refcount: Infinity, name: entry.path, exports: "loading", global: false };
        Module.LDSO.loadedLibsByName[entry.path] = dso;
        dso.exports = Module.loadWebAssemblyModule(
          entry.bytes,
          { global: false, nodelete: true, allowUndefined: true, loadAsync: false },
          entry.path,
          localScope,
          0,
        );
        Object.assign(localScope, dso.exports);
      }
      record.tableAfterSo = Module.wasmTable.length;
    });
    const factory = (await import(new URL("pyodide.asm.mjs", indexURL).href)).default;
    return factory(settings);
  };
}

function snapshotKey(snapshot) {
  return new URL(`/snapshot/${snapshot.buildSeq}-${snapshot.identifier}.bin`, base).href;
}

async function findSnapshot(snapshot) {
  try {
    const cache = await caches.open(SNAPSHOT_CACHE);
    return (await cache.match(snapshotKey(snapshot))) || null;
  } catch (error) {
    return null;
  }
}

// ファイル（部品・アプリ・DB）を置く。DB は確認用（作る回と読み戻す回）だけ。公開データ（market.db）は
// ふつうの起動でもここでは置かず、準備の最後に `loadPublicData` が Python の `place_core` で置く
function placeFiles(files, { check, restoring = false }) {
  post({ type: "progress", stage: "parts" });
  for (const wheel of files.wheels) py.unpackArchive(wheel, "zip", { extractDir: SITE_PACKAGES });
  post({ type: "progress", stage: "app" });
  py.FS.mkdirTree(APP_DIR);
  py.FS.mkdirTree(DATA_DIR);
  // ブラウザの静的ファイルは b/<build_id>/static/ から直接配るので、app.zip には static を入れない
  // （src/app.py はブラウザのとき /static をつながない）
  py.unpackArchive(files.appZip, "zip", { extractDir: APP_DIR });
  if (check) {
    // restore:health は空の market を置く（表が無いのでスクリーニングの画面が出せず、健全性の確認が落ちる。
    // 確認用の market とその日の公開データは、試験の一式ではどちらも同じ架空データなので、入れ替えでは落ちない）
    const market = restoring && faults.has("restore:health") ? new ArrayBuffer(0) : files.checkMarket;
    py.FS.writeFile(`${DATA_DIR}/market.db`, new Uint8Array(market));
    py.FS.writeFile(`${DATA_DIR}/personal.db`, new Uint8Array(files.checkPersonal));
  }
}

// 確認用の DB を外し、その日の公開データを置く（personal.db は解錠のときに置く）。
// 確認用の market.db は、`place_core` が置く公開データで入れ替わる。公開データが 1 つも使えなければ Handled
async function swapToRealData() {
  py.FS.unlink(`${DATA_DIR}/personal.db`);
  await loadPublicData({ boot: true });
}

function configure(heads) {
  helpers.configure(DATA_DIR, JSON.stringify(heads), new URL("static", base).href);
}

// route: 実際に起動した経路（試験の一式の PC の Python の経路は "bridge"。試験の殻が経路の確かめに使う）
function becomeReady(route = "pyodide") {
  state = "ready";
  post({ type: "ready", route });
}

async function boot(message) {
  base = message.base;
  testMode = TEST_HOOKS && Boolean(message.test);
  const snapshot = message.snapshot || null;
  if (testMode) {
    faults = new Set(Array.isArray(message.faults) ? message.faults.map(String) : []);
    // Pyodide の時刻（clock_gettime の CLOCK_REALTIME）は呼ぶたびに Date.now() を読むので、ここを包めば
    // datetime.now() も date.today() も同じだけ進む（アプリのコードは変えない）
    const realNow = Date.now.bind(Date);
    Date.now = () => realNow() + clockOffsetMs;
  }
  try {
    post({ type: "progress", stage: "pyodide" });
    const asJson = async (path) => (await get(path)).json();
    // import() の失敗は、同じファイルを get で取り直して 404（asset-missing）・通信の失敗（network-error）を殻に知らせる。
    // これが無いと、読み込みの失敗が fatal（アプリが止まりました）として先に届き、版の違いを知らせられない
    const importPyodide = import(new URL("pyodide/pyodide.mjs", base).href).catch(async (error) => {
      await get("pyodide/pyodide.mjs");
      throw error;
    });
    const useSnapshot = Boolean(snapshot && (snapshot.restore || snapshot.make));
    const [pyodideModule, heads, lock, soList] = await Promise.all([
      importPyodide,
      asJson("schema_heads.json"),
      asJson("pyodide/pyodide-lock.json"),
      useSnapshot ? asJson("so/so.json") : null,
    ]);
    // 本体を読む間に、部品・アプリ（とスナップショットの部品）を並行して取る。
    // 公開データ（core）は一式に入れず、準備の最後に `loadPublicData` が根の `data/` から取る（P3 判断 16）
    const fetched = Promise.all([
      Promise.all(Object.values(lock.packages).map((entry) => arrayBuffer(`pyodide/${entry.file_name}`))),
      arrayBuffer("app.zip"),
      useSnapshot ? arrayBuffer(CHECK_MARKET) : null,
      useSnapshot ? arrayBuffer(CHECK_PERSONAL) : null,
      useSnapshot
        ? Promise.all(soList.map(async (entry) => ({ ...entry, bytes: new Uint8Array(await arrayBuffer(entry.url)) })))
        : null,
    ]).then(([wheels, appZip, checkMarket, checkPersonal, so]) => ({
      wheels,
      appZip,
      checkMarket,
      checkPersonal,
      so,
    }));
    fetched.catch(() => {}); // 先に失敗しても、ここでは握りつぶさず下の await で受ける
    const indexURL = new URL("pyodide/", base).href;

    if (useSnapshot && snapshot.restore) {
      const entry = await findSnapshot(snapshot);
      if (entry) {
        await restoreBoot(pyodideModule, indexURL, snapshot, entry, heads, fetched);
        return;
      }
    }
    if (useSnapshot && snapshot.make) {
      await makeBoot(pyodideModule, indexURL, snapshot, heads, fetched);
      return;
    }
    await normalBoot(pyodideModule, indexURL, heads, fetched);
  } catch (error) {
    if (error instanceof Handled) return;
    post({ type: "fatal", message: String((error && (error.stack || error.message)) || error).slice(-1500) });
  }
}

// ふつうの起動（スナップショットなしの一式・失敗が続いた識別子）。直した本体も非公開の機能も使わない
async function normalBoot(pyodideModule, indexURL, heads, fetched) {
  py = await pyodideModule.loadPyodide({ indexURL });
  const files = await fetched;
  // wheel は loadPackage を使わず、自分で site-packages に展開する（スナップショットでも同じ手順を使うため）
  placeFiles(files, { check: false });
  post({ type: "progress", stage: "python" });
  await py.runPythonAsync(PYTHON_HELPERS);
  bindHelpers();
  configure(heads);
  await loadPublicData({ boot: true });
  post({ type: "snapshot-status", status: "none" });
  becomeReady();
}

// ---- 作る回 ----

// 保存してよい条件のうち JS の側で見るもの（計画 Task 10 の Interfaces）
function jsSaveBlockers(record, soList, healthPaths, health) {
  const blockers = [];
  if (M === null || M.wasmTable.length !== record.tableAfterSo) blockers.push("table-grew");
  if (record.bases.length !== soList.length || record.bases.some((row) => row.length !== 3)) {
    blockers.push("so-unrecorded");
  }
  const okHealth =
    health &&
    healthPaths.length > 0 &&
    healthPaths.every((path) => {
      const row = health[path];
      return Array.isArray(row) && row[0] === 200 && /^[0-9a-f]{64}$/.test(String(row[1]));
    });
  if (!okHealth) blockers.push("health-failed");
  return blockers;
}

async function makeBoot(pyodideModule, indexURL, snapshot, heads, fetched) {
  // 進み具合に「更新の後の最初の起動」と出す（設計 4-2）。合言葉は保存が済むか断念するまで受けない（4-3）
  post({ type: "progress", stage: "first-after-update" });
  const files = await fetched;
  const record = { bases: [], tableAfterSo: null };
  py = await pyodideModule.loadPyodide({
    indexURL,
    _makeSnapshot: true,
    createPyodideModule: preloadFactory(indexURL, files.so, record),
  });
  placeFiles(files, { check: true });
  post({ type: "progress", stage: "python" });
  await py.runPythonAsync(PYTHON_HELPERS);
  bindHelpers();
  configure(heads);

  state = "saving";
  post({ type: "progress", stage: "saving" });
  const healthPaths = faults.has("make:health-failed") ? [...snapshot.healthPaths, "/__no_such_page__"] : snapshot.healthPaths;
  if (faults.has("make:js-ref")) {
    await py.runPythonAsync("import js as _shell_js\n_shell_leak = _shell_js.Object.new()");
  }
  let result = null;
  try {
    result = await runHealth(healthPaths, true);
  } catch (error) {
    console.error("健全性の確認の画面を出せません", error);
  }
  if (faults.has("make:table-grew")) M.wasmTable.grow(1);
  if (faults.has("make:so-unrecorded")) record.bases.pop();
  const blockers = [
    ...(result ? result.blockers : []),
    ...jsSaveBlockers(record, files.so, healthPaths, result && result.health),
  ];
  let status = "not-saved";
  let reason = blockers.length ? "blockers" : null;
  if (result && result.open_files.length) console.error("開いたままのファイル", result.open_files.join(" / "));
  if (!blockers.length) {
    try {
      await saveSnapshot(snapshot, record, result.health);
      status = "saved";
    } catch (error) {
      // 保存が例外で止まった（JS への参照が残っていた・空きが足りない など）。失敗には数えず、そのまま使う
      console.error("スナップショットを保存できません", error);
      reason = error && error.name === "QuotaExceededError" ? "quota" : "save-error";
      if (helpers === null) bindHelpers();
    }
  }
  await swapToRealData();
  post({ type: "snapshot-status", status, blockers, reason });
  becomeReady();
}

async function saveSnapshot(snapshot, record, health) {
  // loadPackage を使っていないので空のはず。残っていれば保存に入れない（P0 の手順）
  for (const name of Object.keys(py.loadedPackages)) delete py.loadedPackages[name];
  const handles = Object.fromEntries(
    Object.entries(M.LDSO.loadedLibsByHandle).map(([handle, dso]) => [handle, dso.name]),
  );
  releaseHelpers();
  let memory;
  try {
    memory = py.makeMemorySnapshot();
  } finally {
    bindHelpers();
  }
  const generation = crypto.getRandomValues(new Uint32Array(1))[0];
  const meta = {
    identifier: snapshot.identifier,
    format: SNAPSHOT_FORMAT,
    generation,
    build_seq: snapshot.buildSeq,
    so: record.bases,
    table: record.tableAfterSo,
    handles,
    health,
    length: memory.byteLength,
    sha256: await sha256Hex(memory),
  };
  meta.meta_sha256 = await metaDigest(meta);
  // 本体の始まり（4 + 付帯情報の長さ）を 16 バイトの倍数にそろえる。読み戻す回は本体をコピーせず、
  // 同じ ArrayBuffer の途中から Pyodide に渡すので、Uint32Array で読める位置でなければならない
  const text = JSON.stringify(meta);
  const length = encoder.encode(text).byteLength;
  const metaBytes = encoder.encode(text + " ".repeat((16 - ((4 + length) % 16)) % 16));
  const head = new Uint8Array(4);
  new DataView(head.buffer).setUint32(0, metaBytes.byteLength, true);
  const body = new Blob([head, metaBytes, memory]);
  // Cache.put は本文を読み終えてから 1 つの項目として置き換える（途中の状態の項目は読めない）。
  // 置き換えと古い一式の片付けは、殻の片付けと同じ名前のロックの中で行う（設計 4-4）
  await navigator.locks.request(SNAPSHOT_LOCK, async () => {
    const cache = await caches.open(SNAPSHOT_CACHE);
    await cache.put(
      snapshotKey(snapshot),
      new Response(body, {
        headers: { "content-type": "application/octet-stream", [GENERATION_HEADER]: String(generation) },
      }),
    );
    // 自分より小さい通し番号の保存を消す（古いタブが新しい保存を消すことは無い）
    for (const request of await cache.keys()) {
      const match = /\/snapshot\/(\d+)-[0-9a-f]{64}\.bin$/.exec(new URL(request.url).pathname);
      if (match && Number(match[1]) < snapshot.buildSeq) await cache.delete(request);
    }
  });
}

// 付帯情報の照合値。線形メモリの sha256 だけでは、付帯情報の側（ライブラリの対応表など）が壊れても見つけられない。
// 対応表の値の入れ替えは、名前の欠けの照合では分からないので、付帯情報の全部の項目からこの値を作って照らす（設計 4-7）
function metaDigest(meta) {
  const fields = [
    meta.identifier,
    meta.format,
    meta.generation,
    meta.build_seq,
    meta.so,
    meta.table,
    meta.handles,
    meta.health,
    meta.length,
    meta.sha256,
  ];
  return sha256Hex(encoder.encode(JSON.stringify(fields)));
}

// ---- 読み戻す回 ----

function fail(reason) {
  throw new SnapshotFailure(reason);
}

async function readSnapshot(snapshot, entry) {
  const buffer = await entry.arrayBuffer();
  if (buffer.byteLength < 4) fail("short");
  const metaLength = new DataView(buffer).getUint32(0, true);
  if (metaLength > MAX_META_BYTES || 4 + metaLength > buffer.byteLength || (4 + metaLength) % 16 !== 0) {
    fail("meta-length");
  }
  let meta;
  try {
    meta = JSON.parse(decoder.decode(new Uint8Array(buffer, 4, metaLength)));
  } catch (error) {
    fail("meta-json");
  }
  const memory = new Uint8Array(buffer, 4 + metaLength);
  if (meta.identifier !== snapshot.identifier) fail("identifier");
  if (meta.format !== SNAPSHOT_FORMAT) fail("format");
  if (!Number.isInteger(meta.length) || meta.length > MAX_SNAPSHOT_BYTES || memory.byteLength !== meta.length) {
    fail("length");
  }
  if ((await sha256Hex(memory)) !== meta.sha256) fail("sha256");
  return { meta, memory };
}

async function restoreBoot(pyodideModule, indexURL, snapshot, entry, heads, fetched) {
  const generation = entry.headers.get(GENERATION_HEADER);
  // 殻はこの知らせから時間切れ（20 秒）を数える。失敗したら殻が、この世代の保存を消す
  post({ type: "snapshot-reading", identifier: snapshot.identifier, generation });
  post({ type: "progress", stage: "restore" });
  try {
    const [{ meta, memory }, files] = await Promise.all([readSnapshot(snapshot, entry), fetched]);
    if (faults.has("restore:stall")) {
      // 試験が「保存の本文を読み終えて止まった」ことを待てるように知らせてから止まる
      post({ type: "snapshot-stalled", generation });
      await new Promise((resolve) => setTimeout(resolve, 60_000));
    }
    const record = { bases: [], tableAfterSo: null };
    try {
      py = await pyodideModule.loadPyodide({
        indexURL,
        _loadSnapshot: memory,
        createPyodideModule: preloadFactory(indexURL, files.so, record),
      });
    } catch (error) {
      console.error("読み戻しの例外", error);
      fail("load");
    }
    // .so ごとの番地とテーブルの位置を、作る回の控えと 1 つずつ照合する（設計 4-7）
    if (JSON.stringify(record.bases) !== JSON.stringify(meta.so)) fail("so-bases");
    if (M.wasmTable.length !== meta.table) fail("table");
    // 対応表を戻す前に、付帯情報が作る回に書いたままかを照らす（入れ替えた対応表をそのまま戻さない）
    if (typeof meta.meta_sha256 !== "string" || (await metaDigest(meta)) !== meta.meta_sha256) fail("meta");
    for (const [handle, name] of Object.entries(meta.handles || {})) {
      const dso = M.LDSO.loadedLibsByName[name];
      if (!dso) fail("handles");
      M.LDSO.loadedLibsByHandle[handle] = dso;
    }
    bindHelpers();
    // 要求を 1 つも処理する前に、乱数の種を入れ直す（設計 4-6）
    helpers.reseed();
    placeFiles(files, { check: true, restoring: true });
    // 静的ファイルの前置き（build_id）と、開いているファイルの基準を入れ直す
    configure(heads);
    post({ type: "progress", stage: "health" });
    let result;
    try {
      result = await runHealth(snapshot.healthPaths, false);
    } catch (error) {
      console.error("健全性の確認の例外", error);
      fail("health");
    }
    for (const path of snapshot.healthPaths) {
      const row = result.health[path];
      const expected = meta.health && meta.health[path];
      if (!row || row[0] !== 200 || !expected || row[1] !== expected[1]) fail("health");
    }
    // 読み戻した状態の確かめは通った。ここから先（公開データの取得）は読み戻しの失敗に数えないので、
    // 殻に知らせて準備の時間切れ（20 秒）を止めさせる（P3 Task 10 の裁定 15。取得の失敗は data-missing の経路）
    post({ type: "snapshot-verified", identifier: snapshot.identifier, generation });
    await swapToRealData();
  } catch (error) {
    if (error instanceof Handled) throw error;
    const reason = error instanceof SnapshotFailure ? error.message : "error";
    if (!(error instanceof SnapshotFailure)) console.error("読み戻しに失敗", error);
    post({ type: "snapshot-failed", identifier: snapshot.identifier, generation, reason });
    return;
  }
  post({ type: "snapshot-status", status: "restored" });
  becomeReady();
}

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

const TWELVE_API = "https://api.twelvedata.com";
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
