// Service Worker。配るファイル一式をオフライン用に Cache Storage へ保存し、同じオリジンの GET に返す。
// 計画: docs/plans/2026-12-08-browser-runtime-p1.md Task 6。
// 印（`__BUILD_ID__`・`__BUILD_SEQ__`・`__FILES_JSON__`）はビルドが埋める（tools/build_web/bundle.py）。
// FILES は `sw.js` 以外の全ファイルの {置き場の根からの相対パス: sha256}。
//
// - install: FILES の全部（wasm を含む）を `cache: "reload"` で取り、sha256 を照らす。1 つでも違えば install を失敗させ、
//   キャッシュを残さない（版の違うファイルが黙って混ざらないようにする）。成功したら `skipWaiting()`
// - `clients.claim()` は呼ばない（P0 で原因を特定できていない動きがあったため）。初回のページは制御の外で動く
// - activate: `app-` で始まるほかの版のキャッシュを消す
// - fetch: 同じオリジンの GET で FILES にあるパスだけキャッシュから返す。無ければネットワークへ
// - message `{type: "status"}`: 自分の版のキャッシュに FILES が全部そろっているかを返す
// ⚠ 秘密は扱わない。データから組み立てたコードを動かさない（取るのは FILES のファイルだけ）。
"use strict";

const BUILD_ID = "__BUILD_ID__";
const BUILD_SEQ = __BUILD_SEQ__;
const FILES = __FILES_JSON__;

const CACHE_PREFIX = "app-";
// BUILD_SEQ も名前に入れる。同じ中身を作り直すと build_id は同じで sw.js（BUILD_SEQ）だけ変わるので、
// 名前が同じだと新しい install が、今動いている版のキャッシュを消してから取り直すことになり、
// 途中で失敗すると通信なしで起動できなくなる。古い版のキャッシュは activate で消す
const CACHE_NAME = `${CACHE_PREFIX}${BUILD_ID}-${BUILD_SEQ}`;
const SCOPE = self.registration.scope; // 末尾は "/"。置き場の根が "/" でなくても（Pages のプロジェクトのサイト）合う
const FETCH_CONCURRENCY = 6;

// 置き場の根からの相対パス → 取る URL（キャッシュの鍵にも同じ URL を使う）
function urlForKey(key) {
  return SCOPE + key.split("/").map(encodeURIComponent).join("/");
}

// 要求の URL → FILES の鍵。同じオリジンの、置き場の下で、FILES にあるものだけ。根（/）は index.html
function keyForRequestUrl(requestUrl) {
  let url;
  try {
    url = new URL(requestUrl);
  } catch (error) {
    return null;
  }
  if (url.origin !== new URL(SCOPE).origin) return null;
  const scopePath = new URL(SCOPE).pathname;
  if (!url.pathname.startsWith(scopePath)) return null;
  let key;
  try {
    key = decodeURIComponent(url.pathname.slice(scopePath.length));
  } catch (error) {
    return null;
  }
  if (key === "") key = "index.html";
  return Object.prototype.hasOwnProperty.call(FILES, key) ? key : null;
}

function toHex(buffer) {
  return [...new Uint8Array(buffer)].map((byte) => byte.toString(16).padStart(2, "0")).join("");
}

async function fetchVerified(cache, key, state) {
  if (state.failed) return;
  const url = urlForKey(key);
  const response = await fetch(url, { cache: "reload" });
  if (!response.ok) throw new Error(`${key} ${response.status}`);
  const buffer = await response.arrayBuffer();
  const digest = toHex(await crypto.subtle.digest("SHA-256", buffer));
  if (digest !== FILES[key]) throw new Error(`${key} の sha256 が一覧と違う`);
  // 保存するのは本文と content-type だけ（wasm の application/wasm・module の text/javascript を保つ）
  const type = response.headers.get("content-type") || "application/octet-stream";
  await cache.put(url, new Response(buffer, { status: 200, headers: { "content-type": type } }));
}

async function cacheAll() {
  await caches.delete(CACHE_NAME); // 前の失敗の残りがあれば捨てる
  const cache = await caches.open(CACHE_NAME);
  const keys = Object.keys(FILES);
  const state = { failed: false };
  let next = 0;
  const run = async () => {
    while (next < keys.length && !state.failed) {
      const key = keys[next];
      next += 1;
      try {
        await fetchVerified(cache, key, state);
      } catch (error) {
        state.failed = true;
        throw error;
      }
    }
  };
  try {
    await Promise.all(Array.from({ length: Math.min(FETCH_CONCURRENCY, keys.length) }, run));
  } catch (error) {
    await caches.delete(CACHE_NAME); // 1 つでも違えば、キャッシュを残さない
    throw error;
  }
}

self.addEventListener("install", (event) => {
  event.waitUntil(cacheAll().then(() => self.skipWaiting()));
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((names) =>
        Promise.all(
          names.filter((name) => name.startsWith(CACHE_PREFIX) && name !== CACHE_NAME).map((name) => caches.delete(name)),
        ),
      ),
  );
});

async function fromCache(key, request) {
  const hit = await caches.match(urlForKey(key), { cacheName: CACHE_NAME }); // 無い名前のキャッシュは作らない
  return hit || fetch(request);
}

self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (request.method !== "GET" || request.headers.has("range")) return;
  const key = keyForRequestUrl(request.url);
  if (key === null) return; // FILES に無いものはキャッシュに入れず、ブラウザの通常の通信に任せる
  event.respondWith(fromCache(key, request));
});

async function offlineReady() {
  if (!(await caches.has(CACHE_NAME))) return false;
  const cache = await caches.open(CACHE_NAME);
  const stored = new Set((await cache.keys()).map((request) => request.url));
  return Object.keys(FILES).every((key) => stored.has(urlForKey(key)));
}

self.addEventListener("message", (event) => {
  const data = event.data;
  if (!data || data.type !== "status") return;
  const target = (event.ports && event.ports[0]) || event.source;
  if (!target) return;
  event.waitUntil(
    offlineReady().then(
      (ready) => target.postMessage({ type: "status", offlineReady: ready, buildId: BUILD_ID }),
      () => target.postMessage({ type: "status", offlineReady: false, buildId: BUILD_ID }),
    ),
  );
});
