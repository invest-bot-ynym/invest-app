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
const GITHUB_API = "__GITHUB_API__";
const TEST_HOOKS = __TEST_HOOKS__;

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

// @test-hooks-begin
// 試験の一式だけの差し込み口（本番のビルドはこの範囲を取り除く。tools/build_web/bundle.py の strip_test_regions）。
// testBootHooks: boot の最初に呼ぶ（async (message) => boolean。true なら boot はそこで終わる）。
// testHelperWraps: bindHelpers の最後に helpers を包む（(helpers) => helpers）。
// testOps: 試験の操作を足す（名前 → async (message) => void。40-requests.js の runTestInner が先に引く）。
// testReadyHooks: becomeReady で、実際に起動した経路を渡す（(route) => void）。
// どれも試験用の部品（*.test.js）が登録する
const testBootHooks = [];
const testHelperWraps = [];
const testOps = new Map();
const testReadyHooks = [];
// @test-hooks-end

function bindHelpers() {
  const g = py.globals;
  helpers = Object.fromEntries(Object.entries(HELPER_NAMES).map(([key, name]) => [key, g.get(name)]));
  // @test-hooks-begin
  if (testMode) for (const wrap of testHelperWraps) helpers = wrap(helpers);
  // @test-hooks-end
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
  // @test-hooks-begin
  if (testMode) for (const hook of testReadyHooks) hook(route);
  // @test-hooks-end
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
    // @test-hooks-begin
    if (testMode) for (const hook of testBootHooks) if (await hook(message)) return;
    // @test-hooks-end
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
