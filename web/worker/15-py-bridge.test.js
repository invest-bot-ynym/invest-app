
// ---- 試験の一式だけ: Python の包みを PC の CPython（中継の子プロセス）で動かす経路 ----
// e2e の組み直しの設計 5-1（docs/specs/2026-12-14-e2e-python-bridge-design.md）。計画 docs/plans/2026-12-15-e2e-python-bridge.md Task 7。
// 名前が *.test.js なので、ビルドは試験の一式（test_hooks）のときだけこの部品をつなぐ（tools/build_web/bundle.py）。
// boot の最初に中継へ /__py/mode を問い合わせ、答えが bridge なら Pyodide を起こさず、HELPER_NAMES の包みの呼び出しを
// 同期の XHR で /__py/<run>/<session>/<名前> へ送る。殻・Worker・IndexedDB・Web Locks・画面は本物のまま。

const PY_BRIDGE_MAGIC = "e2e-py-bridge/1";
const PY_BRIDGE_MODE_TIMEOUT_MS = 10_000;
const PY_BRIDGE_CALL_TIMEOUT_MS = 60_000; // 中継は 50 秒で先に失敗を返す（どの呼び出しかが中継の記録に残る）
let pyBridgeRun = null;
let pyBridgeSession = null;

// 中継に経路を問い合わせる。中継の合い言葉・経路の名前・回の番号がそろわなければ、どちらにも切り替えず起動の失敗にする
// （Service Worker の代わりの返事や、別の回の中継を経路と取り違えない）
function pyBridgeRoute(run) {
  const xhr = new XMLHttpRequest();
  xhr.open("GET", new URL("/__py/mode", base).href, false);
  xhr.timeout = PY_BRIDGE_MODE_TIMEOUT_MS;
  try {
    xhr.send();
  } catch (error) {
    throw new Error(`py-bridge: /__py/mode の返事が来ない（${error && error.name}）`);
  }
  if (xhr.status !== 200) throw new Error(`py-bridge: /__py/mode が ${xhr.status}`);
  let answer;
  try {
    answer = JSON.parse(xhr.responseText);
  } catch (error) {
    throw new Error("py-bridge: /__py/mode の返事が JSON でない");
  }
  if (!answer || answer.magic !== PY_BRIDGE_MAGIC) throw new Error("py-bridge: /__py/mode の合い言葉が違う");
  if (answer.route !== "bridge" && answer.route !== "pyodide") throw new Error("py-bridge: /__py/mode の経路が分からない");
  if (typeof run !== "string" || !run || answer.run !== run) throw new Error("py-bridge: /__py/mode の回の番号が違う");
  return answer.route;
}

function pyBridgePack(head, blobs) {
  const raw = encoder.encode(JSON.stringify({ ...head, sizes: blobs.map((blob) => blob.byteLength) }));
  const total = 4 + raw.byteLength + blobs.reduce((sum, blob) => sum + blob.byteLength, 0);
  const out = new Uint8Array(total);
  new DataView(out.buffer).setUint32(0, raw.byteLength);
  out.set(raw, 4);
  let at = 4 + raw.byteLength;
  for (const blob of blobs) {
    out.set(blob, at);
    at += blob.byteLength;
  }
  return out;
}

function pyBridgeUnpack(data) {
  const size = new DataView(data.buffer, data.byteOffset, data.byteLength).getUint32(0);
  const head = JSON.parse(decoder.decode(data.subarray(4, 4 + size)));
  const blobs = [];
  let at = 4 + size;
  for (const length of head.sizes || []) {
    blobs.push(data.slice(at, at + length));
    at += length;
  }
  return { head, blobs };
}

// 包み 1 つの呼び出し。引数は文字列・数・真偽・null（undefined は null）・バイト列だけ。
// 時間切れ・通信の失敗のあと、同じ呼び出しを送り直さない（保存などは、返事が失われた時点で済んだかどうかが分からない）
function pyBridgeCall(name, args) {
  const blobs = [];
  const plain = args.map((arg) => {
    const value = arg instanceof ArrayBuffer ? new Uint8Array(arg) : arg;
    if (ArrayBuffer.isView(value)) {
      blobs.push(new Uint8Array(value.buffer, value.byteOffset, value.byteLength));
      return { $b: blobs.length - 1 };
    }
    if (value === undefined || value === null) return null;
    if (["string", "number", "boolean"].includes(typeof value)) return value;
    throw new TypeError(`py-bridge: ${name} に送れない引数（${typeof value}）`);
  });
  const xhr = new XMLHttpRequest();
  xhr.open("POST", new URL(`/__py/${pyBridgeRun}/${pyBridgeSession}/${name}`, base).href, false);
  xhr.responseType = "arraybuffer";
  xhr.timeout = PY_BRIDGE_CALL_TIMEOUT_MS;
  try {
    xhr.send(pyBridgePack({ args: plain }, blobs));
  } catch (error) {
    throw new Error(`py-bridge: ${name} の返事が来ない（${error && error.name}）`);
  }
  if (xhr.status !== 200) throw new Error(`py-bridge: ${name} が ${xhr.status}`);
  const { head, blobs: out } = pyBridgeUnpack(new Uint8Array(xhr.response));
  switch (head.t) {
    case "none":
      return undefined; // Pyodide も None を undefined で返す
    case "str":
    case "json":
      return head.v;
    case "bytes":
      return out[0];
    case "handle":
      return { status: head.status, headers: head.headers, body: out[0] };
    case "error": {
      // Pyodide の経路で Worker が受ける例外と同じ見え方（名前 PythonError・文面の最後が「種類: 文面」）
      const error = new Error(`${head.type}: ${head.message}`);
      error.name = "PythonError";
      error.type = head.type;
      throw error;
    }
    default:
      throw new Error(`py-bridge: ${name} の返事の形が分からない`);
  }
}

// boot の最初に呼ばれる（10-boot.js の testBootHooks）。経路が pyodide なら false を返し、今の起動に進む
async function pyBridgeBoot(message) {
  pyBridgeRun = typeof message.run === "string" ? message.run : null;
  // 試験が Pyodide を求めたら、中継に問い合わせない（通信を切った試験でも起動できる。経路が求めたものと違えば、
  // 試験の固定が readyRoutes で落とす）
  if (message.route === "pyodide") return false;
  if (pyBridgeRoute(pyBridgeRun) !== "bridge") return false;
  post({ type: "progress", stage: "pyodide" });
  const heads = await (await get("schema_heads.json")).json();
  pyBridgeSession = crypto.randomUUID();
  pyBridgeCall("__new__", []);
  post({ type: "progress", stage: "python" });
  // py は null のまま（Pyodide 本体を直接触る試験用の操作は、Task 2 の形で失敗を返す）
  helpers = Object.fromEntries(
    Object.entries(HELPER_NAMES).map(([key, name]) => [key, (...args) => pyBridgeCall(name, args)]),
  );
  configure(heads);
  await loadPublicData({ boot: true });
  post({ type: "snapshot-status", status: "none" });
  becomeReady("bridge");
  return true;
}

testBootHooks.push(pyBridgeBoot);

// ---- Pyodide の経路で呼ばれた包みを数える（設計 5-5「抜けを機械で確かめる」。計画 Task 8）----
// 包みごとに初めて呼んだとき、包みを呼ぶ前に中継へ同期で報告する。報告が通らなければ包みを呼ばずに失敗にする
// （その試験が落ちて見える。ほかの Worker が同じ名前を報告していても、欠けを見逃さない）
// 通信を切った試験（Service Worker の試験）の間は、報告を控えておき、次に通信できるときに送る。
// 控えたまま Worker が終われば、その包みは「呼ばれていない」側に数えられるだけで、呼ばれたことにはならない
const PY_SEEN_TIMEOUT_MS = 10_000;
const pySeenReported = new Set();
const pySeenPending = new Set();

function pySeenSend(key) {
  const fail = () => new Error(`py-seen の報告に失敗: ${key}`);
  const run = pyBridgeRun;
  if (typeof run !== "string" || !run) throw fail();
  const xhr = new XMLHttpRequest();
  xhr.open("POST", new URL(`/__py-seen/${run}/${key}`, base).href, false);
  xhr.timeout = PY_SEEN_TIMEOUT_MS;
  try {
    xhr.send();
  } catch (error) {
    throw fail();
  }
  if (xhr.status !== 200) throw fail();
  pySeenReported.add(key);
  pySeenPending.delete(key);
}

function pySeenReport(key) {
  if (pySeenReported.has(key)) return;
  if (self.navigator && self.navigator.onLine === false) {
    pySeenPending.add(key);
    return;
  }
  for (const pending of [...pySeenPending]) pySeenSend(pending);
  pySeenSend(key);
}

testHelperWraps.push((bound) =>
  Object.fromEntries(
    Object.entries(bound).map(([key, original]) => {
      const wrapped = (...args) => {
        pySeenReport(key);
        return original(...args);
      };
      wrapped.destroy = () => original?.destroy?.(); // 保存の前に参照を捨てる releaseHelpers がそのまま使える
      return [key, wrapped];
    }),
  ),
);

// 実際に起動した経路を中継に報告する（試験の固定が、ページを閉じた試験・2 台目の端末も含めて、求めた経路と照らす）。
// 通信を切った試験の間は送れないので送らない（その起動は殻の readyRoutes だけで照らす）
testReadyHooks.push((route) => {
  if (self.navigator && self.navigator.onLine === false) return;
  const run = pyBridgeRun;
  const xhr = new XMLHttpRequest();
  xhr.open("POST", new URL(`/__py-ready/${run}/${route}`, base).href, false);
  xhr.timeout = PY_SEEN_TIMEOUT_MS;
  try {
    xhr.send();
  } catch (error) {
    throw new Error(`py-ready の報告に失敗: ${route}`);
  }
  if (xhr.status !== 200) throw new Error(`py-ready の報告に失敗: ${route}`);
});

// 子が返事を返さない呼び出し（中継の上限・試験 1 件の上限と後始末の試験。tests/web/_hang_cases/case_child_hang.py）
testOps.set("py-hang", async (message) => {
  pyBridgeCall("__hang__", []);
  post({ type: "test-result", id: message.id });
});
