"""Pyodide 314.0.8 の本体と部品を取り、sha256 を照らしてからキャッシュに置く（P0 Task 2。P1 Task 5 で
`tools/browser_p0/` から移した）。

- 部品（wheel）は `pyodide-lock.json` の sha256 と照らす。lock そのものは、2026-12-06 に取得した
  ファイルの sha256（`LOCK_SHA256`）と照らす。
- 本体のファイル（`CORE_SHA256`）は lock に sha256 が無いので、2026-12-06 に取得した値に固定する
  （初回に見た値を信じる形。版を上げるときは取り直して値を書き換える）。
- PyPI の純 Python の wheel（Pyodide に無い部品）は、PyPI の JSON API の sha256 と照らす。
- 照らして合わないものは `ValueError`。キャッシュに残さない。照合の済んだキャッシュは取り直さない。

キャッシュはリポジトリの外（スクラッチパッドの下）に置く。
"""

from __future__ import annotations

import hashlib
import json
import re
import urllib.request
from collections.abc import Callable, Iterable
from pathlib import Path

from tools.build_web.errors import BuildError

# Pyodide 314.0.8 が同梱する C の拡張（と、それに固定する版）。ブラウザの一式は Pyodide の lock の wheel を
# 使うので、`constraints.txt` の版もこれと同じにする（ビルドが照らし、違えば止まる）。上げるときは Pyodide の版と一緒に
PYODIDE_C_EXTENSIONS = {
    "pydantic": "2.12.5",
    "pydantic-core": "2.41.5",
    "cryptography": "47.0.0",
    "cffi": "2.0.0",
    "markupsafe": "3.0.3",
}

CDN_BASE = "https://cdn.jsdelivr.net/pyodide/v314.0.8/full/"
PYPI_JSON = "https://pypi.org/pypi/{name}/{version}/json"
LOCK_NAME = "pyodide-lock.json"
# 2026-12-06 に CDN から取得した値（P0 Task 2）
LOCK_SHA256 = "5dc2fc119108bc148c7457dc86e7675b5c87e1cafd420b9c34c1eaef7b36c010"
CORE_SHA256 = {
    "pyodide.mjs": "1bb8cc14f9405aaa7cd4e00c12edd0a8539de9cc026618d6ee5a9663f367dc70",
    "pyodide.asm.mjs": "22514b8be6980e28a02c8b1d6387ce8dfe666fc4edf8d547cff5dce29ff4d972",
    "pyodide.asm.wasm": "e14d49ceca9b4a0e274ea918f3a898de2d3880b6e5573a6cfe1a2267ecc70329",
    "python_stdlib.zip": "2bd3394a145bfbbe5bbc9d9d6ab9136abbb986c6fef6c142b3a2962227aa5c28",
}

# classic の Worker の importScripts で読む入口（P1 Task 0 の比較だけで使う。本体の一式には入れない）。
# 2026-12-08 に CDN から取得し、jsDelivr の npm の一覧（pyodide@314.0.8）の sha256 と一致を確かめた
# （同じ一覧の pyodide.mjs・pyodide.asm.mjs・pyodide.asm.wasm・python_stdlib.zip も CORE_SHA256 と一致した）
CLASSIC_LOADER_SHA256 = {
    "pyodide.js": "d4e1e0f06c29162eadf0c3f323c746884242b257d1faa94760442a4ac929e9a1",
}
CACHE_ENV = "INVESTMENT_DASHBOARD_PYODIDE_CACHE"

Download = Callable[[str], bytes]

# 純 Python の wheel のファイル名の末尾（py3-none-any・py2.py3-none-any）
_PURE_WHEEL = re.compile(r"-py\d(\.py\d)?-none-any\.whl$")


def default_cache_dir() -> Path:
    """取得物のキャッシュの既定の場所（環境変数 → %LOCALAPPDATA%\\investment-dashboard\\pyodide-cache）。"""
    import os

    override = os.environ.get(CACHE_ENV)
    if override:
        return Path(override)
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        raise RuntimeError(f"LOCALAPPDATA が無い。{CACHE_ENV} でキャッシュの場所を指定する")
    return Path(local) / "investment-dashboard" / "pyodide-cache"


def _http_get(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "investment-dashboard-p0/1.0"})
    with urllib.request.urlopen(request, timeout=60) as response:
        data: bytes = response.read()
        return data


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _normalize(name: str) -> str:
    return name.lower().replace("_", "-")


def _fetch_verified(
    cache_dir: Path, file_name: str, url: str, expected: str, download: Download
) -> Path:
    """キャッシュに照合の済んだものがあればそれを、無ければ取って照らしてから置く。"""
    target = cache_dir / file_name
    if target.is_file() and _sha256(target.read_bytes()) == expected:
        return target
    data = download(url)
    actual = _sha256(data)
    if actual != expected:
        if target.exists():
            target.unlink()  # 壊れたキャッシュを残さない（このモジュールが置いたファイル）
        raise ValueError(f"{file_name} の sha256 が合わない（期待 {expected}・実際 {actual}）")
    cache_dir.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return target


def load_lock(
    cache_dir: Path, *, download: Download = _http_get, lock_sha256: str = LOCK_SHA256
) -> dict:
    path = _fetch_verified(cache_dir, LOCK_NAME, CDN_BASE + LOCK_NAME, lock_sha256, download)
    lock: dict = json.loads(path.read_bytes())
    return lock


def dependency_closure(lock: dict, names: Iterable[str]) -> set[str]:
    """`names` と、lock の `depends` をたどって要る部品の名前の集合。lock に無い名前は KeyError。"""
    packages: dict = lock["packages"]
    seen: set[str] = set()
    stack = [_normalize(n) for n in names]
    while stack:
        name = stack.pop()
        if name in seen:
            continue
        if name not in packages:
            raise KeyError(f"pyodide-lock.json に無い部品: {name}")
        seen.add(name)
        stack.extend(_normalize(d) for d in packages[name].get("depends", []))
    return seen


def fetch_pyodide(
    cache_dir: Path,
    packages: list[str],
    *,
    download: Download = _http_get,
    lock_sha256: str = LOCK_SHA256,
) -> list[Path]:
    """lock を照らしてから読み、`packages` の依存をたどった全部の wheel を照らして置く。"""
    lock = load_lock(cache_dir, download=download, lock_sha256=lock_sha256)
    paths: list[Path] = []
    for name in sorted(dependency_closure(lock, packages)):
        entry = lock["packages"][name]
        paths.append(
            _fetch_verified(
                cache_dir, entry["file_name"], CDN_BASE + entry["file_name"], entry["sha256"], download
            )
        )
    return paths


def fetch_lock_wheels(
    cache_dir: Path, lock: dict, names: Iterable[str], *, download: Download = _http_get
) -> dict[str, Path]:
    """lock の `names`（依存はたどらない）の wheel だけを、lock の sha256 と照らして置く。名前 → パス。"""
    packages: dict = lock["packages"]
    result: dict[str, Path] = {}
    for name in names:
        key = _normalize(name)
        if key not in packages:
            raise BuildError(f"pyodide-lock.json に無い部品: {name}")
        entry = packages[key]
        result[key] = _fetch_verified(
            cache_dir, entry["file_name"], CDN_BASE + entry["file_name"], entry["sha256"], download
        )
    return result


def fetch_core(cache_dir: Path, *, download: Download = _http_get) -> list[Path]:
    """本体のファイル（`CORE_SHA256`）を照らして置く。"""
    return [
        _fetch_verified(cache_dir, name, CDN_BASE + name, sha, download)
        for name, sha in CORE_SHA256.items()
    ]


def fetch_classic_loader(cache_dir: Path, *, download: Download = _http_get) -> Path:
    """classic の Worker 用の入口（`CLASSIC_LOADER_SHA256`）を照らして置く。"""
    ((name, sha),) = CLASSIC_LOADER_SHA256.items()
    return _fetch_verified(cache_dir, name, CDN_BASE + name, sha, download)


def fetch_pypi_wheel(
    cache_dir: Path, name: str, version: str, *, download: Download = _http_get
) -> Path:
    """PyPI の純 Python の wheel（`py3-none-any`・`py2.py3-none-any`）を、JSON API の sha256 と照らして置く。

    純 Python の wheel がその版に 1 つに決まらなければ `BuildError`（別の版や別の wheel に勝手に替えない）。
    """
    meta = json.loads(download(PYPI_JSON.format(name=name, version=version)))
    wheels = [
        u
        for u in meta["urls"]
        if u["packagetype"] == "bdist_wheel" and _PURE_WHEEL.search(u["filename"])
    ]
    if len(wheels) != 1:
        raise BuildError(f"{name}=={version} の純 Python の wheel が 1 つに決まらない（{len(wheels)} 件）")
    wheel = wheels[0]
    return _fetch_verified(
        cache_dir, wheel["filename"], wheel["url"], wheel["digests"]["sha256"], download
    )
