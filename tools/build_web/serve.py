"""配る一式（`site/`）を手元で配信する（P1 Task 5）。

使い方:
    python -m tools.build_web.serve <site> --port 8765

- gzip（`.wasm`・`.mjs`・`.js`・`.json`・`.html`・`.css`・`.svg`・`.csv`・`.db`。wheel と zip は圧縮済みなので外す）
- MIME: `.mjs`・`.js` は text/javascript、`.wasm` は application/wasm
- `Cache-Control`: `index.html`・`sw.js`・`/` は `no-cache`、ほかは `max-age=600`（GitHub Pages に合わせる）
P0 の `tools/browser_p0/measure.py` の配信の形（`_QuietHandler`）を写した。
"""

from __future__ import annotations

import argparse
import functools
import gzip
import http.server
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

CACHE_CONTROL = "max-age=600"
NO_CACHE = "no-cache"
NO_CACHE_NAMES = ("index.html", "sw.js")
GZIP_SUFFIXES = frozenset({".wasm", ".mjs", ".js", ".json", ".html", ".css", ".svg", ".csv", ".db"})
MIME_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json",
    ".wasm": "application/wasm",
    ".svg": "image/svg+xml",
    ".woff2": "font/woff2",
    ".zip": "application/zip",
    ".whl": "application/octet-stream",
    ".csv": "text/csv; charset=utf-8",
    ".db": "application/octet-stream",
    ".enc": "application/octet-stream",
    # 公開データ（`data/<data_id>/*.db.gz`）。中身は gzip した SQLite で、`Content-Encoding` は付けない
    # （ブラウザに解かせず、Worker が sha256 を照らしてから自分で解く。`GZIP_SUFFIXES` にも入れない）
    ".gz": "application/gzip",
}


class _Handler(http.server.SimpleHTTPRequestHandler):
    def guess_type(self, path: str | Path) -> str:
        return MIME_TYPES.get(Path(path).suffix.lower()) or super().guess_type(path)

    def end_headers(self) -> None:
        route = self.path.split("?", 1)[0]
        name = route.rsplit("/", 1)[-1]
        # 根（/）と index.html と sw.js は毎回確かめ直す。配る版の入れ替えがすぐ届くようにする
        no_cache = route.endswith("/") or name in NO_CACHE_NAMES
        self.send_header("Cache-Control", NO_CACHE if no_cache else CACHE_CONTROL)
        super().end_headers()

    def do_GET(self) -> None:
        path = Path(self.translate_path(self.path))
        if path.is_dir() and self.path.split("?", 1)[0].endswith("/") and (path / "index.html").is_file():
            path = path / "index.html"  # 根（/）も index.html として圧縮して返す
        accepts_gzip = "gzip" in self.headers.get("Accept-Encoding", "")
        if not (accepts_gzip and path.is_file() and path.suffix.lower() in GZIP_SUFFIXES):
            super().do_GET()
            return
        stat = path.stat()
        last_modified = self.date_time_string(int(stat.st_mtime))
        if self.headers.get("If-Modified-Since") == last_modified:
            self.send_response(304)
            self.end_headers()
            return
        body = gzip.compress(path.read_bytes(), compresslevel=6)
        self.send_response(200)
        self.send_header("Content-Type", self.guess_type(path))
        self.send_header("Content-Encoding", "gzip")
        self.send_header("Vary", "Accept-Encoding")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Last-Modified", last_modified)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        pass


class _Server(http.server.ThreadingHTTPServer):
    # 待ち行列の既定（5）では、tailscale serve を通すと同時の接続（部品の wheel を並行して取る）があふれ、
    # Windows では受けられなかった接続が拒まれて、スマホには 502 で返る（2026-12-09 に P1 Task 12 で確かめた）
    request_queue_size = 128
    daemon_threads = True


def _make_server(site: Path, port: int) -> http.server.ThreadingHTTPServer:
    handler = functools.partial(_Handler, directory=str(site))
    return _Server(("127.0.0.1", port), handler)


@contextmanager
def serve(site: Path, port: int = 0) -> Iterator[str]:
    """`site` を `http://127.0.0.1:<port>/` で配信する（`port=0` なら空いている番号）。出るときに止める。"""
    server = _make_server(site.resolve(), port)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="配る一式（site/）を手元で配信する")
    parser.add_argument("site", type=Path)
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args(argv)
    if not args.site.is_dir():
        parser.error(f"フォルダが無い: {args.site}")
    server = _make_server(args.site.resolve(), args.port)
    print(f"http://127.0.0.1:{server.server_address[1]}/  （止めるのは Ctrl+C）", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
