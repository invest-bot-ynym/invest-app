"""Worker から ASGI のアプリを直接呼ぶ入口（HTTP サーバーを通さない）。

P0 の `tools/browser_p0/boot.py` の `call` を、本物の入口として切り出したもの。
要求（メソッド・URL・ヘッダー・本文）を ASGI の scope にして `app` を呼び、応答を集めて返す。
"""

import asyncio
import logging
from dataclasses import dataclass
from urllib.parse import unquote

from starlette.types import ASGIApp, Message, Scope

logger = logging.getLogger(__name__)

# アプリを呼べないとき・アプリが応答を始める前に失敗したときの応答のヘッダー（uvicorn と同じ）
_PLAIN_TEXT_HEADERS = (("content-type", "text/plain; charset=utf-8"),)
# 画面の「別のサイトからの送信を断る」判定（src/request_origin.py）を、ブラウザの要求が通るように合わせる値
_HOST = "app.local"
_ORIGIN = f"https://{_HOST}"
_SAFE_METHODS = frozenset({"GET", "HEAD"})


@dataclass(frozen=True)
class BridgeResponse:
    status: int
    headers: list[tuple[str, str]]
    body: bytes


def _scope_headers(
    method: str, headers: list[tuple[str, str]], body: bytes
) -> list[tuple[bytes, bytes]]:
    pairs = [(name.lower().encode("latin-1"), value.encode("latin-1")) for name, value in headers]
    present = {name for name, _ in pairs}
    if b"host" not in present:
        pairs.append((b"host", _HOST.encode()))
    # GET・HEAD 以外には origin を足す（今の request_origin の判定を変えずに通す）。
    # 呼び出し側が origin を付けていればそれを残す（別のサイトの origin は今までどおり断られる）
    if method.upper() not in _SAFE_METHODS and b"origin" not in present:
        pairs.append((b"origin", _ORIGIN.encode()))
    if body and b"content-length" not in present:
        pairs.append((b"content-length", str(len(body)).encode()))
    return pairs


async def call_app(
    app: ASGIApp,
    method: str,
    target: str,
    headers: list[tuple[str, str]],
    body: bytes,
) -> BridgeResponse:
    """app を 1 回呼んで、状態・ヘッダー・本文を返す。

    scope の host は `app.local`、scheme は `https`。`target` は `/path?query`。
    ⚠ `http.disconnect` は、応答の最後の本文を送り終えるまで返さない。早く返すと
    StreamingResponse が、状態 200 のまま本文の途中で送るのをやめる
    （Starlette 1.3.1 で再現。P0 の `boot.py`）。
    """
    try:
        scope_headers = _scope_headers(method, headers, body)
    except UnicodeEncodeError:
        # latin-1 で表せないヘッダーは HTTP として送れない要求。アプリを呼ばずに断る
        return BridgeResponse(status=400, headers=list(_PLAIN_TEXT_HEADERS), body=b"Bad Request")
    raw_path, _, query = target.partition("?")
    scope: Scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method.upper(),
        "scheme": "https",
        "path": unquote(raw_path),
        "raw_path": raw_path.encode("latin-1", "replace"),
        "query_string": query.encode("latin-1", "replace"),
        "headers": scope_headers,
        "server": (_HOST, 443),
        "client": ("127.0.0.1", 1),
        "root_path": "",
    }

    request_sent = False
    response_started = False
    response_done = asyncio.Event()
    status = 0
    out_headers: list[tuple[str, str]] = []
    chunks: list[bytes] = []

    async def receive() -> Message:
        nonlocal request_sent
        if not request_sent:
            request_sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        await response_done.wait()
        return {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        nonlocal status, response_started
        if message["type"] == "http.response.start":
            response_started = True
            status = message["status"]
            out_headers.extend(
                (key.decode("latin-1").lower(), value.decode("latin-1"))
                for key, value in message.get("headers", [])
            )
        elif message["type"] == "http.response.body":
            chunks.append(message.get("body", b""))
            if not message.get("more_body", False):
                response_done.set()

    try:
        await app(scope, receive, send)
    except Exception:
        # 要求の本文・ヘッダーはログに出さない（合言葉などの秘密が入りうる）
        logger.exception("アプリが例外を出しました: %s %s", method.upper(), raw_path)
        if not response_started:
            # uvicorn と同じ 500
            return BridgeResponse(
                status=500, headers=list(_PLAIN_TEXT_HEADERS), body=b"Internal Server Error"
            )
        # Starlette は 500 を送り終えてから例外を再送出する。応答が完結していればそれを返す。
        # 本文の途中で失敗したときは、送った分を差し替えられないので外へ投げる
        if not response_done.is_set():
            raise
    finally:
        response_done.set()
    return BridgeResponse(status=status, headers=out_headers, body=b"".join(chunks))
