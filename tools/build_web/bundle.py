"""配る一式（`site/`）を作る部品。計画: docs/plans/2026-12-08-browser-runtime-p1.md Task 5。

ビルドは 3 段に分ける（`build_id` を含むファイルと、含まないファイルを循環させないため）。

- 段①（`build_stage1`）: `build_id` を含まないファイルを全部作る
  （`app.zip`・`pyodide/`・`data/`・`schema_heads.json`・`static/`）。
- 段②（`compute_build_id`）: 段①の全ファイルと `web/` の原本の全ファイルとビルドの引数から `build_id` を決める。
- 段③（`assemble_site`）: `web/` の原本の置き換えの印を埋めて `site/` に並べ、`sw.js` に配るファイルの一覧を埋める。

`.pyc` は Python 3.14（`.venv-py314`）で作り、時刻を含めない。zip の日時も固定する
（同じ入力から、別の場所で作り直しても同じバイト列になり、`build_id` も同じになる）。
個人データは配る一式に入れない（P2 から置き場②が持つ。計画 docs/plans/2026-12-09-browser-runtime-p2.md 判断 13）。
公開データ（`data/`）も `b/<build_id>/` に入れない（P3 判断 16）。一式の根の `data/` に置き（`place_public_data`）、
`build_id`・Service Worker の `FILES` には入れない。
"""

from __future__ import annotations

import email.parser
import fnmatch
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import uuid
import zipfile
import zlib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name

from tools.build_data import allowlist
from tools.build_web import fake_data, pyodide_fetch
from tools.build_web.errors import BuildError

REPO = Path(__file__).resolve().parents[2]
COMPILE_SCRIPT = Path(__file__).resolve().with_name("compile_tree.py")

# 純 Python の部品（PyPI の `*-none-any.whl` を `constraints.txt` の版で取る）。
# ブラウザの設定で全 GET の画面を開いて読まれた外部の部品と、その依存（結果の文書 2-0）
PURE_PYTHON = (
    "fastapi",
    "starlette",
    "annotated-types",
    "annotated-doc",
    "typing-extensions",
    "typing-inspection",
    "anyio",
    "idna",
    "jinja2",
    "sqlalchemy",
    "python-multipart",
    "pycparser",
    "tzdata",
)

# wheel の依存の環境の印（`Requires-Dist` の `;` 以降）を、Pyodide 314.0.8 の環境で評価する
PYODIDE_ENV = {
    "sys_platform": "emscripten",
    "platform_system": "Emscripten",
    "platform_machine": "wasm32",
    "platform_python_implementation": "CPython",
    "python_version": "3.14",
    "python_full_version": "3.14.2",
    "implementation_name": "cpython",
    "implementation_version": "3.14.2",
    "os_name": "posix",
    "platform_release": "",
    "platform_version": "",
}

# 実行時にファイルが置かれる場所（`.pyc` に書く元のファイル名の前置き）
APP_RUNTIME_DIR = "/app"
SITE_PACKAGES_RUNTIME_DIR = "/lib/python3.14/site-packages"

# zip に書く日時とファイルの属性（作り直しても同じバイト列にする）
ZIP_DATE_TIME = (2026, 1, 1, 0, 0, 0)
_ZIP_FILE_ATTR = 0o644 << 16

SW_NAME = "sw.js"
PUBLIC_DATA_DIR = "data"  # 一式の根に置く公開データ（置き場①の `data/` と同じ形）
INDEX_NAME = "index.html"
BUILD_ID_MARK = "__BUILD_ID__"
BUILD_SEQ_MARK = "__BUILD_SEQ__"
BASE_HEAD_LINKS_MARK = "<!--BASE_HEAD_LINKS-->"
FILES_JSON_MARK = "__FILES_JSON__"
# web/ の JS にだけ埋める、ビルドの引数の印（計画 P2 判断 12・Task 6、P3 判断 25・Task 7）
GITHUB_API_MARK = "__GITHUB_API__"
TWELVE_API_MARK = "__TWELVE_API__"
TEST_HOOKS_MARK = "__TEST_HOOKS__"
DEFAULT_GITHUB_API = "https://api.github.com"
DEFAULT_TWELVE_API = "https://api.twelvedata.com"
# 宛先は JS の文字列に埋めるので、引用符・空白・末尾の `/` を通さない（`https://host[:port][/path]`）
_API_URL_RE = re.compile(r"^https?://[A-Za-z0-9.-]+(?::[0-9]{1,5})?(?:/[A-Za-z0-9._~-]+)*$")
_BUILD_ARG_MARK_RE = re.compile(f"{GITHUB_API_MARK}|{TWELVE_API_MARK}|{TEST_HOOKS_MARK}")

# ---- メモリのスナップショット（スナップショットの設計 4-4・4-8。計画 Task 9）----
ASM_NAME = "pyodide.asm.mjs"
# 復元は「線形メモリへの書き戻し」1 行。書き戻す前に、足りなければメモリを広げる（P0 の snapshot_site から移した）
RESTORE_OLD = "return Module.HEAP8.set(t),l};"
RESTORE_NEW = "return t.length>Module.HEAP8.length&&Module.growMemory(t.length),Module.HEAP8.set(t),l};"
SNAPSHOT_FORMAT = 1
SNAPSHOT_JSON = "snapshot.json"
SO_DIR = "so"
SO_JSON = "so.json"
CHECK_MARKET = "check-market.db"
CHECK_PERSONAL = "check-personal.db"
# 識別子に入れる web/ の原本（殻と Worker の起動の台本。設計 4-4）
SNAPSHOT_WEB_INPUTS = ("shell.js", "worker.js")
# `web/<stem>/` の下の `*.js` を名前の順につないで 1 つの `<name>` として配るもの（1500 行を超えたので部品に分けた）
JOINED_SOURCES = ("shell.js", "worker.js")
# 試験用の部品の名前の終わり（`web/worker/15-py-bridge.test.js` など。試験の一式のときだけつなぐ）
TEST_PART_SUFFIX = ".test.js"
# 試験の一式にだけ残す範囲の印（つないだ shell.js・worker.js の中。1 行にそれだけを書く）
TEST_REGION_BEGIN = "// @test-hooks-begin"
TEST_REGION_END = "// @test-hooks-end"


@dataclass(frozen=True)
class BuildArgs:
    """ビルドの引数のうち、`build_id` に入るもの。"""

    # 今は受けるだけ（スナップショットは B 部で足す）
    no_snapshot: bool = False
    # 架空の personal.db の表ごとの行数の JSON（`tools.browser_p0.fake_personal` の形）。無ければ固定の架空データ
    fake_rows: Path | None = None
    # GitHub の API の宛先（web/worker/ をつないだ worker.js の定数になる。実行のときには替えられない）。e2e のビルドだけ偽の宛先にする
    github_api: str = DEFAULT_GITHUB_API
    # Twelve Data の API の宛先（`__TWELVE_API__`。同じく e2e のビルドだけ偽の宛先にする）
    twelve_api: str = DEFAULT_TWELVE_API
    # 試験の入口（?test=1 とパスキーの差し替え）を入れるか。e2e のビルドだけ True
    test_hooks: bool = False
    # 公開データ: `tools.build_data` の `--out` に渡したフォルダ（中に `data/manifest.json` と `data/<data_id>/`）。
    # 一式の根の `data/` に写す。省くと、株価なしの架空の market から作る。⚠ `build_id` には入れない（毎日変わるため）
    data: Path | None = None


@dataclass(frozen=True)
class Component:
    """同梱した部品 1 つ（報告用）。"""

    name: str
    version: str
    source: str  # "pyodide" か "pypi"
    file_name: str
    size: int  # 配る wheel（.pyc に置き換えた後）の大きさ
    original_size: int


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    return sha256_bytes(path.read_bytes())


# ---- 版の固定（constraints.txt）----

# 版は PEP 440 の文字だけ（`===1.0`・全角・制御文字を版として通さない）
_PIN_LINE = re.compile(r"^([A-Za-z0-9._-]+)==([0-9A-Za-z][0-9A-Za-z.+!_-]*)(\s*;.*)?$")


def load_constraints(path: Path) -> dict[str, str]:
    """`constraints.txt` の「名前==版」を {正規化した名前: 版} にする。`==` でない行は BuildError。"""
    pins: dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8-sig")  # BOM 付きで保存されても読む
    except (OSError, UnicodeDecodeError) as exc:
        raise BuildError(f"{path.name} を UTF-8 で読めない: {exc}") from exc
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        match = _PIN_LINE.match(line)
        if match is None:
            raise BuildError(f"{path.name} に == で固定していない行がある: {line}")
        name = str(canonicalize_name(match.group(1)))
        if name in pins:
            raise BuildError(f"{path.name} に同じ部品が 2 回ある: {name}")
        pins[name] = match.group(2)
    return pins


def check_c_extension_versions(lock: Mapping, pins: Mapping[str, str]) -> None:
    """C の拡張の版が、`PYODIDE_C_EXTENSIONS`・Pyodide の lock・`constraints.txt` で一致していなければ BuildError。"""
    packages = lock["packages"]
    for name, expected in pyodide_fetch.PYODIDE_C_EXTENSIONS.items():
        entry = packages.get(name)
        if entry is None:
            raise BuildError(f"Pyodide の lock に C の拡張 {name} が無い")
        if entry["version"] != expected:
            raise BuildError(
                f"{name} の版が違う（Pyodide の lock は {entry['version']}・固定の表は {expected}）。"
                "Pyodide の版を上げたなら表と constraints.txt を一緒に直す"
            )
        if pins.get(name) != expected:
            raise BuildError(
                f"{name} は Pyodide と同じ {expected} にする（constraints.txt は {pins.get(name)}）"
            )


# ---- zip と .pyc ----


def write_zip(target: Path, entries: Iterable[tuple[str, bytes]]) -> None:
    """日時・属性を固定した zip を書く（エントリは渡された順）。"""
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for name, data in entries:
            info = zipfile.ZipInfo(name, ZIP_DATE_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3
            info.external_attr = _ZIP_FILE_ATTR
            z.writestr(info, data, compresslevel=9)


PY314_ENV = "INVESTMENT_DASHBOARD_PY314"


def _version_of(python: Path) -> str:
    """その Python の版（`3.14` の形）。調べられなければ空の文字列。"""
    return subprocess.run(
        [str(python), "-I", "-c", "import sys; print('%d.%d' % sys.version_info[:2])"],
        capture_output=True, text=True, encoding="utf-8", check=False, timeout=60,
    ).stdout.strip()


def python314() -> Path:
    """`.pyc` を作る Python 3.14。環境変数 `INVESTMENT_DASHBOARD_PY314` があればそれ、無ければビルドを動かしている Python。

    PC の `.venv` も 3.14 にそろえた（2026-12-08 ynym 決定）ので、ふつうはビルドを動かしている Python を使う。
    無い・3.14 でないときは BuildError（版の違う `.pyc` は、ブラウザで読んだときに初めて失敗するため）。
    """
    override = os.environ.get(PY314_ENV)
    candidate = Path(override) if override else Path(sys.executable)
    if not candidate.is_file():
        raise BuildError(f"{candidate} が無い（.pyc は Python 3.14 で作る。{PY314_ENV} で場所を指定できる）")
    version = _version_of(candidate)
    if version != "3.14":
        raise BuildError(
            f"{candidate} は Python {version or '?'}（.pyc は Python 3.14 で作る。{PY314_ENV} で場所を指定できる）"
        )
    return candidate


def compile_tree(root: Path, runtime_prefix: str) -> list[str]:
    """`root` の下の `.py` を `.pyc`（隣）にし、コンパイルできなかったものの相対パスを返す。`.py` は消さない。"""
    result = subprocess.run(
        [str(python314()), "-X", "utf8", "-I", str(COMPILE_SCRIPT), str(root), runtime_prefix],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=900,
    )
    if result.returncode != 0:
        raise BuildError(f".pyc を作る処理が失敗した: {result.stderr.strip()[:500]}")
    return [line[5:] for line in result.stdout.splitlines() if line.startswith("FAIL ")]


def _tree_entries(root: Path) -> list[tuple[str, bytes]]:
    """`root` の下の配るファイル（`.pyc` のある `.py` と `__pycache__` を除く）を、パスの順に。"""
    entries: list[tuple[str, bytes]] = []
    for path in _sorted_files(root):
        if "__pycache__" in path.parts:
            continue
        if path.suffix == ".py" and path.with_suffix(".pyc").is_file():
            continue
        entries.append((path.relative_to(root).as_posix(), path.read_bytes()))
    return entries


# 上付きの数字（COM¹ など）も Windows の予約名
_WINDOWS_RESERVED = re.compile(r"^(con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³])(\..*)?$", re.IGNORECASE)


def check_zip_names(label: str, names: Iterable[str]) -> None:
    """zip の中の名前が、Windows で黙って消えたり上書きされたりしないことを確かめる（予約名・大文字小文字だけ違う名前）。

    Windows では、予約名（`aux.py` など）はデバイスに吸われ、大文字小文字だけ違う名前は同じファイルになるので、
    展開した木が、ブラウザ（Pyodide）で展開される中身と食い違う。
    """
    seen: dict[str, str] = {}
    for name in names:
        # 展開先の外を指す名前（絶対パス・ドライブ名・`..`・`\` 区切り）は、zipfile の展開の安全の処理に任せずに止める
        if name.startswith(("/", "\\")) or "\\" in name or re.match(r"^[A-Za-z]:", name):
            raise BuildError(f"{label} に展開先の外を指す名前がある: {name}")
        if ".." in name.split("/"):
            raise BuildError(f"{label} に展開先の外を指す名前がある: {name}")
        for part in name.strip("/").split("/"):
            if _WINDOWS_RESERVED.match(part):
                raise BuildError(f"{label} に Windows の予約名がある: {name}")
        folded = name.rstrip("/").casefold()
        if folded in seen and seen[folded] != name.rstrip("/"):
            raise BuildError(f"{label} に大文字小文字だけ違う名前がある: {seen[folded]} と {name}")
        seen[folded] = name.rstrip("/")


def _sorted_files(root: Path) -> list[Path]:
    """`root` の下のファイルを、`/` 区切りの相対パスの文字列の順に（OS で並びが変わらないように）。"""
    return sorted((p for p in root.rglob("*") if p.is_file()), key=lambda p: p.relative_to(root).as_posix())


def _joined_parts(web_dir: Path, name: str, *, test_hooks: bool) -> list[Path] | None:
    """`name`（`shell.js` など）が `web/<stem>/` の部品に分かれていれば、その部品を名前の順に返す。平たいファイルなら None。

    名前が `*.test.js` の部品は試験用で、`test_hooks` のときだけ入れる（本番の一式に試験の経路を残さない。
    e2e の組み直しの設計 5-1）。
    平たい `web/<name>` と `web/<stem>/` の両方がある・部品が 1 つも無い・`.js` 以外のファイルや下のフォルダがあるときは BuildError。
    """
    stem = name.rsplit(".", 1)[0]
    folder = web_dir / stem
    if not folder.is_dir():
        return None
    if (web_dir / name).exists():
        raise BuildError(f"web/{name} と web/{stem}/ の両方がある（部品に分けたら平たいファイルは消す）")
    parts: list[Path] = []
    for child in sorted(folder.iterdir(), key=lambda p: p.name):
        if not child.is_file() or child.suffix != ".js":
            raise BuildError(f"web/{stem}/ に .js の部品でないものがある: {child.name}")
        if child.name.endswith(TEST_PART_SUFFIX) and not test_hooks:
            continue
        parts.append(child)
    if not parts:
        raise BuildError(f"web/{stem}/ に .js の部品が無い")
    return parts


def strip_test_regions(text: str, *, test_hooks: bool) -> str:
    """`// @test-hooks-begin` と `// @test-hooks-end` の行で囲んだ範囲を扱う（つないだ `JOINED_SOURCES` に当てる）。

    `test_hooks` が偽（本番）なら印の行と間の行を取り除き、真（試験）なら印の行だけを取り除く。
    印が対になっていない・入れ子になっているときは BuildError。
    """
    out: list[str] = []
    inside = False
    for line in text.splitlines(keepends=True):
        mark = line.strip()
        if mark == TEST_REGION_BEGIN:
            if inside:
                raise BuildError(f"{TEST_REGION_BEGIN} が入れ子になっている")
            inside = True
            continue
        if mark == TEST_REGION_END:
            if not inside:
                raise BuildError(f"{TEST_REGION_END} に対になる {TEST_REGION_BEGIN} が無い")
            inside = False
            continue
        if TEST_REGION_BEGIN in line or TEST_REGION_END in line:
            raise BuildError(f"試験の範囲の印は、1 行にそれだけを書く: {mark[:80]}")
        if inside and not test_hooks:
            continue
        out.append(line)
    if inside:
        raise BuildError(f"{TEST_REGION_BEGIN} に対になる {TEST_REGION_END} が無い")
    return "".join(out)


def read_web_source_bytes(web_dir: Path, name: str, *, test_hooks: bool = False) -> bytes:
    """`web/` の原本 `name` の中身。部品に分かれていれば、名前の順にバイトのままつないだもの（試験用の部品は `test_hooks` のときだけ）。"""
    parts = _joined_parts(web_dir, name, test_hooks=test_hooks)
    if parts is None:
        return (web_dir / name).read_bytes()
    return b"".join(part.read_bytes() for part in parts)


def read_web_source(web_dir: Path, name: str, *, test_hooks: bool = False) -> str:
    """`read_web_source_bytes` を UTF-8 の文字にしたもの（改行は変えない）。"""
    return read_web_source_bytes(web_dir, name, test_hooks=test_hooks).decode("utf-8")


def web_sources(web_dir: Path, *, test_hooks: bool = False) -> list[tuple[str, bytes]]:
    """配る `web/` の原本の（相対パス, 中身）を相対パスの順に。部品に分けた `JOINED_SOURCES` は 1 つにつないだ名前で 1 件。

    部品そのもの（`web/worker/10-boot.js` など）は含めない。試験用の部品（`*.test.js`）は `test_hooks` のときだけつなぐ。
    """
    parts_of = {name: _joined_parts(web_dir, name, test_hooks=test_hooks) for name in JOINED_SOURCES}
    joined_dirs = {name.rsplit(".", 1)[0] + "/" for name, parts in parts_of.items() if parts is not None}
    entries: list[tuple[str, bytes]] = []
    for path in _sorted_files(web_dir):
        relative = path.relative_to(web_dir).as_posix()
        if any(relative.startswith(prefix) for prefix in joined_dirs):
            continue
        entries.append((relative, path.read_bytes()))
    for name, parts in parts_of.items():
        if parts is not None:
            entries.append((name, b"".join(part.read_bytes() for part in parts)))
    return sorted(entries, key=lambda entry: entry[0])


def compiled_key(wheel: Path) -> str:
    """`wheel_to_pyc` の結果を決めるもの全部（wheel の中身と名前・Python・zlib・作り方の台本）からの鍵。"""
    parts = (
        sha256_file(wheel),
        wheel.name,
        sys.version,
        zlib.ZLIB_RUNTIME_VERSION,
        sha256_file(COMPILE_SCRIPT),
        sha256_file(Path(__file__)),
    )
    return sha256_bytes("\n".join(parts).encode("utf-8"))


def _find_compiled(folder: Path, key: str) -> Path | None:
    """取っておいた結果（`<鍵>-<中身の sha256>.whl`）。中身が名前の sha256 と違うもの（壊れたもの）は使わない。"""
    for path in folder.glob(f"{key}-*.whl"):
        if sha256_file(path) == path.stem.removeprefix(f"{key}-"):
            return path
    return None


def _keep_compiled(folder: Path, key: str, built: Path) -> None:
    """結果を取っておく。別の名前で書いてから改名する（同時に動くビルドが、書きかけを読まない）。"""
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{key}-{sha256_file(built)}.whl"
    part = folder / f"{uuid.uuid4().hex}.part"
    shutil.copyfile(built, part)
    try:
        part.replace(target)
    except PermissionError:  # 同じ中身を、別のビルドが読んでいる（Windows は開いているファイルを置き換えられない）
        part.unlink()


def wheel_to_pyc(wheel: Path, out_dir: Path, work: Path, *, compiled_cache: Path | None = None) -> Path:
    """wheel の中身の `.py` を `.pyc` に置き換えた、同じ名前の wheel を `out_dir` に作る（`work` に展開する）。

    コンパイルできないファイルは `.py` のまま入れる（別の版向けの書き方など）。
    `compiled_cache` を渡すと、同じ入力の結果をそこから写す（e2e だけが使う。`build` の説明）。
    別の Python を指す環境変数があるときは使わない（鍵の `sys.version` が、その Python の版ではないため）。
    """
    folder = None if os.environ.get(PY314_ENV) else compiled_cache
    if folder is None:
        return _compile_wheel(wheel, out_dir, work)
    key = compiled_key(wheel)
    kept = _find_compiled(folder, key)
    if kept is not None:
        return Path(shutil.copyfile(kept, out_dir / wheel.name))
    built = _compile_wheel(wheel, out_dir, work)
    _keep_compiled(folder, key, built)
    return built


def _compile_wheel(wheel: Path, out_dir: Path, work: Path) -> Path:
    tree = work / "wheel" / wheel.stem
    with zipfile.ZipFile(wheel) as z:
        check_zip_names(wheel.name, z.namelist())
        z.extractall(tree)
    compile_tree(tree, SITE_PACKAGES_RUNTIME_DIR)
    target = out_dir / wheel.name
    write_zip(target, _tree_entries(tree))
    return target


# ---- wheel の依存の確認 ----


def wheel_metadata(wheel: Path) -> email.message.Message:
    with zipfile.ZipFile(wheel) as z:
        names = [n for n in z.namelist() if n.endswith(".dist-info/METADATA") and n.count("/") == 1]
        if len(names) != 1:
            raise BuildError(f"{wheel.name} の METADATA が 1 つに決まらない（{len(names)} 件）")
        text = z.read(names[0]).decode("utf-8")
    return email.parser.Parser().parsestr(text, headersonly=True)


def wheel_requirements(wheel: Path) -> set[str]:
    """wheel の `Requires-Dist` のうち、extra が無く、Pyodide の環境の印で真になるものの名前（正規化済み）。"""
    names: set[str] = set()
    try:
        lines = wheel_metadata(wheel).get_all("Requires-Dist") or []
    except (OSError, zipfile.BadZipFile, UnicodeDecodeError) as exc:
        raise BuildError(f"{wheel.name} の METADATA を読めない: {exc}") from exc
    for line in lines:
        try:
            requirement = Requirement(line)
        except InvalidRequirement as exc:
            raise BuildError(f"{wheel.name} の Requires-Dist を読めない: {line}") from exc
        # extra を空にして評価する（extra == "xxx" の行は偽になり、外れる）。
        # 新しい packaging の `'x' in extras` などの印は、空の集合として評価する
        environment = {**PYODIDE_ENV, "extra": "", "extras": frozenset(), "dependency_groups": frozenset()}
        try:
            wanted = requirement.marker is None or requirement.marker.evaluate(environment)  # type: ignore[arg-type]
        except Exception as exc:  # noqa: BLE001  未知の印は止める
            raise BuildError(f"{wheel.name} の Requires-Dist の環境の印を評価できない: {line}") from exc
        if wanted:
            names.add(str(canonicalize_name(requirement.name)))
    return names


def check_dependency_closure(wheels: Mapping[str, Path]) -> dict[str, set[str]]:
    """同梱する wheel（正規化した名前 → パス）の依存がすべて同梱の中にあるか。足りなければ BuildError。

    戻り値は、wheel ごとの依存の名前（`depends` に使う）。
    """
    requires = {name: wheel_requirements(wheel) for name, wheel in wheels.items()}
    missing = {
        name: sorted(deps - wheels.keys()) for name, deps in sorted(requires.items()) if deps - wheels.keys()
    }
    if missing:
        raise BuildError("同梱した wheel の依存が足りない: " + json.dumps(missing, ensure_ascii=False))
    return requires


def wheel_imports(wheel: Path) -> list[str]:
    """wheel が置く最上位のパッケージ・モジュール名（lock の `imports` に使う）。"""
    tops: set[str] = set()
    with zipfile.ZipFile(wheel) as z:
        for name in z.namelist():
            head = name.split("/", 1)[0]
            if head.endswith((".dist-info", ".data")):
                continue
            if "/" in name:
                tops.add(head)
            elif head.endswith((".py", ".pyc")):
                tops.add(head.rsplit(".", 1)[0])
            elif head.endswith(".so"):
                tops.add(head.split(".", 1)[0])
    return sorted(tops)


# ---- 段①: pyodide/ ----


def make_pyodide_dir(
    dest: Path,
    work: Path,
    cache: Path,
    *,
    constraints: Path = REPO / "constraints.txt",
    download: pyodide_fetch.Download = pyodide_fetch._http_get,
    compiled_cache: Path | None = None,
) -> tuple[Component, ...]:
    """Pyodide の本体と、同梱する部品（.pyc に置き換えた wheel）と、同梱するものだけの lock を `dest` に作る。"""
    pins = load_constraints(constraints)
    lock = pyodide_fetch.load_lock(cache, download=download)
    check_c_extension_versions(lock, pins)

    dest.mkdir(parents=True)
    for path in pyodide_fetch.fetch_core(cache, download=download):
        shutil.copyfile(path, dest / path.name)

    originals: dict[str, tuple[Path, str, str]] = {}  # 名前 → (取得した wheel, 版, 出どころ)
    for name, path in pyodide_fetch.fetch_lock_wheels(
        cache, lock, pyodide_fetch.PYODIDE_C_EXTENSIONS, download=download
    ).items():
        originals[name] = (path, pyodide_fetch.PYODIDE_C_EXTENSIONS[name], "pyodide")
    for raw_name in PURE_PYTHON:
        name = str(canonicalize_name(raw_name))
        version = pins.get(name)
        if version is None:
            raise BuildError(f"constraints.txt に {raw_name} が無い")
        if name in originals:
            raise BuildError(f"{raw_name} が C の拡張と純 Python の両方に入っている")
        path = pyodide_fetch.fetch_pypi_wheel(cache, name, version, download=download)
        originals[name] = (path, version, "pypi")

    requires = check_dependency_closure({name: path for name, (path, _v, _s) in originals.items()})

    packages: dict[str, dict] = {}
    components: list[Component] = []
    for name in sorted(originals):
        original, version, source = originals[name]
        built = wheel_to_pyc(original, dest, work, compiled_cache=compiled_cache)
        sha = sha256_file(built)
        if source == "pyodide":
            entry = dict(lock["packages"][name])
            lock_depends = {str(canonicalize_name(d)) for d in entry.get("depends", [])}
            entry["depends"] = sorted(requires[name] | (lock_depends & originals.keys()))
        else:
            entry = {
                "name": name,
                "version": version,
                "file_name": built.name,
                "install_dir": "site",
                "package_type": "package",
                "imports": wheel_imports(original),
                "depends": sorted(requires[name]),
                "unvendored_tests": False,
                "tool": {},
            }
        entry["sha256"] = sha
        packages[name] = entry
        components.append(
            Component(name, version, source, built.name, built.stat().st_size, original.stat().st_size)
        )
    pruned = {**lock, "packages": packages}
    (dest / pyodide_fetch.LOCK_NAME).write_text(
        json.dumps(pruned, sort_keys=True, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline=""
    )
    return tuple(components)


# ---- 段①: app.zip・static/・data/ ----


def _ignore_app(directory: str, names: list[str]) -> set[str]:
    ignored = {n for n in names if n == "__pycache__" or n.endswith(".pyc") or fnmatch.fnmatch(n, "*.bak*")}
    if Path(directory).resolve() == (REPO / "src").resolve():
        ignored.add("static")  # static/ は zip に入れず、b/<build_id>/static/ に写す
    return ignored


def make_app_zip(target: Path, work: Path) -> int:
    """`src/` を Python 3.14 で `.pyc` にし、`.py` を含まない `app.zip` を作る。含めたファイルの数を返す。"""
    copy = work / "app"
    shutil.copytree(REPO / "src", copy / "src", ignore=_ignore_app)
    failed = compile_tree(copy, APP_RUNTIME_DIR)
    if failed:
        raise BuildError(f"app の .py をコンパイルできない: {failed}")
    entries = _tree_entries(copy)
    leftover = [name for name, _ in entries if name.endswith(".py")]
    if leftover:
        raise BuildError(f".py が app.zip に残った: {leftover}")
    write_zip(target, entries)
    return len(entries)


_CSS_URL = re.compile(r"""url\((['"]?)/static/""")


def rewrite_css_urls(text: str, depth: int) -> str:
    """CSS の `url("/static/…")` を、その CSS から static の根への相対の参照に直す（`depth` は根からの深さ）。"""
    return _CSS_URL.sub(lambda m: f"url({m.group(1)}{'../' * depth}", text)


def copy_static(dest: Path) -> int:
    """`src/static/` の写しを作る（`.bak` は除く）。CSS の絶対の `/static/` の参照は相対に直す。"""
    source = REPO / "src" / "static"
    count = 0
    for path in _sorted_files(source):
        if "__pycache__" in path.parts or fnmatch.fnmatch(path.name, "*.bak*"):
            continue
        relative = path.relative_to(source)
        target = dest / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        data = path.read_bytes()
        if path.suffix == ".css":
            text = rewrite_css_urls(data.decode("utf-8"), len(relative.parts) - 1)
            if "/static/" in text:
                raise BuildError(f"{relative.as_posix()} に /static/ の絶対の参照が残った")
            data = text.encode("utf-8")
        target.write_bytes(data)
        count += 1
    return count


def make_data(dest: Path, work: Path, args: BuildArgs) -> None:
    """`b/<build_id>/data/` の空のフォルダを作る（確認用の DB は `add_snapshot_parts` が入れる）。`market.db` も個人データ（`personal.enc`）も作らない。

    公開データは一式の根の `data/` に置く（`place_public_data`。P3 判断 16）。個人データは置き場②から来る（P2 判断 13）。
    `args.fake_rows`（架空の personal.db の行数）は、置き場②に載せる個人データを作る側（`fake_data`）の役目になり、
    ここでは使わない（`build_id` には入る）。
    """
    dest.mkdir(parents=True)
    work.mkdir(parents=True, exist_ok=True)


def write_schema_heads(target: Path) -> None:
    """`schema_heads.json`: `{"market": [<market の head>], "personal": [<personal の head>]}`。"""
    market, personal = fake_data.expected_heads()
    target.write_text(
        json.dumps({"market": [market], "personal": [personal]}, sort_keys=True) + "\n", encoding="utf-8", newline=""
    )


def build_stage1(
    dest: Path, work: Path, *, cache: Path, args: BuildArgs, compiled_cache: Path | None = None
) -> tuple[Component, ...]:
    """段①: `build_id` を含まないファイルを `dest` に全部作る。`dest` と `work` はまだ無い（空の）フォルダ。

    スナップショットあり（既定）なら、`add_snapshot_parts` で修正した `pyodide.asm.mjs`・`so/`・確認用の DB も足す。
    """
    dest.mkdir(parents=True)
    work.mkdir(parents=True, exist_ok=True)
    components = make_pyodide_dir(dest / "pyodide", work / "pyodide", cache, compiled_cache=compiled_cache)
    make_app_zip(dest / "app.zip", work / "app-zip")
    copy_static(dest / "static")
    make_data(dest / "data", work / "data", args)
    write_schema_heads(dest / "schema_heads.json")
    if not args.no_snapshot:
        add_snapshot_parts(dest)
    return components


# ---- 段①: スナップショットの部品 ----


def patch_restore(text: str) -> str:
    """`pyodide.asm.mjs` の復元の 1 行を置き換える。場所が 1 か所でなければ止まる（版が変わった合図）。"""
    count = text.count(RESTORE_OLD)
    if count != 1:
        raise BuildError(f"復元の行が {count} か所ある（1 か所のはず）。Pyodide の版を確かめる")
    return text.replace(RESTORE_OLD, RESTORE_NEW)


def extract_shared_libraries(pyodide_dir: Path, out: Path) -> list[dict[str, str]]:
    """同梱の wheel の中の `.so` を `out`（まだ無い）に `00.so` から順に取り出し、`so.json` に読む順の一覧を書く。

    順は wheel の名前 → 中の名前（作る回と読み戻す回で同じ順に読み込み、同じ番地とテーブルの位置に入れるため）。
    一覧の各行は `path`（Pyodide の中のパス）・`url`（置き場の `b/<build_id>/` からの相対）・`sha256`。
    """
    out.mkdir()
    entries: list[dict[str, str]] = []
    for wheel in sorted(pyodide_dir.glob("*.whl")):
        with zipfile.ZipFile(wheel) as archive:
            for name in sorted(n for n in archive.namelist() if n.endswith(".so")):
                data = archive.read(name)
                file_name = f"{len(entries):02d}.so"
                (out / file_name).write_bytes(data)
                entries.append(
                    {
                        "path": f"{SITE_PACKAGES_RUNTIME_DIR}/{name}",
                        "url": f"{SO_DIR}/{file_name}",
                        "sha256": sha256_bytes(data),
                    }
                )
    if not entries:
        raise BuildError("同梱の wheel に .so が 1 つも無い（C の拡張が入っていない）")
    (out / SO_JSON).write_text(json.dumps(entries, indent=1) + "\n", encoding="utf-8", newline="")
    return entries


def add_snapshot_parts(stage1: Path) -> None:
    """段①に、スナップショットの部品を足す（スナップショットの設計 4-1・4-5・4-8）。

    - `pyodide/pyodide.asm.mjs` を、復元の 1 行を直したものに置き換える
    - `so/`: 読み込む `.so` と読む順の一覧
    - `data/check-market.db`（確認用に固定した小さな market。架空データ）・`data/check-personal.db`（空の personal）。
      どちらも head で、作るたびに同じバイト列になる（識別子が作り直しで変わらないように）
    """
    asm = stage1 / "pyodide" / ASM_NAME
    asm.write_text(patch_restore(asm.read_text(encoding="utf-8")), encoding="utf-8", newline="")
    extract_shared_libraries(stage1 / "pyodide", stage1 / SO_DIR)
    fake_data.build_check_market(stage1 / "data" / CHECK_MARKET)
    fake_data.build_check_personal(stage1 / "data" / CHECK_PERSONAL)


def snapshot_inputs(stage1: Path, web_dir: Path, *, test_hooks: bool = False) -> list[tuple[str, str]]:
    """識別子に入れるファイルの（名前, sha256）を名前の順に（スナップショットの設計 4-4）。

    入れる: `app.zip`・`schema_heads.json`・`pyodide/` の全部（修正した本体・標準ライブラリ・部品の wheel・lock）・
    `so/` の全部・確認用の DB 2 つ・殻と Worker の起動の台本（`web/` の原本）。
    入れない: 公開データ（一式の根の `data/`）・個人データの暗号文・`static/`
    （どれも作る回の Python のメモリに入らない）。
    """
    rows: list[tuple[str, str]] = [("app.zip", sha256_file(stage1 / "app.zip"))]
    rows.append(("schema_heads.json", sha256_file(stage1 / "schema_heads.json")))
    for folder in ("pyodide", SO_DIR):
        rows += [(f"{folder}/{rel}", sha) for rel, sha in tree_hashes(stage1 / folder)]
    for name in (CHECK_MARKET, CHECK_PERSONAL):
        rows.append((f"data/{name}", sha256_file(stage1 / "data" / name)))
    for name in SNAPSHOT_WEB_INPUTS:
        rows.append((f"web/{name}", sha256_bytes(read_web_source_bytes(web_dir, name, test_hooks=test_hooks))))
    return sorted(rows)


def snapshot_identifier(stage1: Path, web_dir: Path, *, test_hooks: bool = False) -> str:
    """スナップショットの識別子（入力の全部と保存の形式の版からの sha256。64 桁）。"""
    inputs = snapshot_inputs(stage1, web_dir, test_hooks=test_hooks)
    lines = [f"format\t{SNAPSHOT_FORMAT}"] + [f"{name}\t{sha}" for name, sha in inputs]
    return sha256_bytes("\n".join(lines).encode("utf-8"))


def snapshot_json(identifier: str, build_seq: int, health_paths: Iterable[str]) -> str:
    """`snapshot.json` の中身（`identifier`・`build_seq`・`format`・`health_paths`）。"""
    doc = {
        "identifier": identifier,
        "build_seq": build_seq,
        "format": SNAPSHOT_FORMAT,
        "health_paths": list(health_paths),
    }
    return json.dumps(doc, sort_keys=True, ensure_ascii=False, indent=1) + "\n"


# ---- 段②: build_id ----


def tree_hashes(root: Path) -> list[tuple[str, str]]:
    """`root` の下の全ファイルの（`/` 区切りの相対パス, sha256）を、パスの順に。"""
    return [(path.relative_to(root).as_posix(), sha256_file(path)) for path in _sorted_files(root)]


def compute_build_id(stage1: Path, web_dir: Path, args: BuildArgs) -> str:
    """段①の全ファイル・`web/` の原本の全ファイル・ビルドの引数から `build_id`（sha256 の先頭 16 桁）を決める。

    公開データ（`args.data`・一式の根の `data/`）は入れない（毎日変わる。入れると、毎日一式の版が替わる）。
    """
    lines = [f"stage1\t{rel}\t{sha}" for rel, sha in tree_hashes(stage1)]
    lines += [f"web\t{rel}\t{sha}" for rel, sha in tree_hashes(web_dir)]
    lines.append(f"arg\tno_snapshot\t{int(args.no_snapshot)}")
    lines.append(f"arg\tfake_rows\t{sha256_file(args.fake_rows) if args.fake_rows else ''}")
    lines.append(f"arg\tgithub_api\t{args.github_api}")
    lines.append(f"arg\ttwelve_api\t{args.twelve_api}")
    lines.append(f"arg\ttest_hooks\t{int(args.test_hooks)}")
    return sha256_bytes("\n".join(lines).encode("utf-8"))[:16]


# ---- 段③: web/ の原本の置き換え・site/ に並べる・sw.js の一覧 ----


def check_web_dir(web_dir: Path) -> None:
    """`web/` の原本が揃っているか（殻の `index.html` と `sw.js` が要る）。無ければ BuildError。"""
    if not web_dir.is_dir():
        raise BuildError(f"web/ が無い: {web_dir}")
    for name in (INDEX_NAME, SW_NAME):
        if not (web_dir / name).is_file():
            raise BuildError(f"web/ に {name} が無い: {web_dir}")


def base_head_links(base_html: str, build_id: str) -> str:
    """`base.html` の `<head>` の中の `<link …>` を同じ順で写し、`href` を `b/<build_id>/static/…`（相対）に直す。"""
    head = re.search(r"<head>(.*?)</head>", base_html, re.DOTALL)
    if head is None:
        raise BuildError("base.html に <head> が無い")
    links = re.findall(r"<link\b[^>]*>", head.group(1), re.DOTALL)
    if not links:
        raise BuildError("base.html の <head> に <link> が無い")
    prefix = f"b/{build_id}/static/"
    result: list[str] = []
    for link in links:
        text = " ".join(link.split())
        rewritten = re.sub(r'href="(?:\{\{ static_prefix \}\}|/static)/', f'href="{prefix}', text)
        if f'href="{prefix}' not in rewritten:
            raise BuildError(f"base.html の <link> が static を指していない: {text}")
        result.append(rewritten)
    return "\n    ".join(result)


def _substitute(text: str, build_id: str, build_seq: int) -> str:
    return text.replace(BUILD_ID_MARK, build_id).replace(BUILD_SEQ_MARK, str(build_seq))


def check_build_args(args: BuildArgs) -> None:
    """ビルドの引数のうち、JS に埋める値が安全な形か。違えば BuildError（`build` の最初に呼ぶ）。"""
    for name, value in (("github_api", args.github_api), ("twelve_api", args.twelve_api)):
        if not _API_URL_RE.fullmatch(value):
            raise BuildError(
                f"{name} の形が違う: {value!r}（https://host[:port][/path]。引用符・空白・末尾の / は不可）"
            )
        if _BUILD_ARG_MARK_RE.search(value):
            raise BuildError(f"{name} に置き換えの印が入っている: {value!r}")


def check_public_data_arg(args: BuildArgs) -> None:
    """`args.data` があれば、公開してよいものだけの木かを許可リストで確かめる（`build` の最初に呼ぶ）。違えば BuildError。

    `args.data` は `tools.build_data` の `--out`（中に `data/manifest.json` と `data/<data_id>/`）。
    """
    if args.data is None:
        return
    root = args.data
    if not (root / PUBLIC_DATA_DIR / allowlist.MANIFEST_FILE).is_file():
        raise BuildError(f"{root} に {PUBLIC_DATA_DIR}/{allowlist.MANIFEST_FILE} が無い（tools.build_data の --out のフォルダを渡す）")
    try:
        allowlist.check_public_tree(root)
    except (ValueError, OSError) as exc:
        raise BuildError(f"公開データの検査で止めた: {exc}") from exc


def place_public_data(site: Path, work: Path, args: BuildArgs) -> str:
    """公開データを一式の根の `data/` に置き、その `data_id` を返す。

    `args.data` があればその `data/` を写し、無ければ株価なしの架空の market から作る（`work` の下に作る）。
    どちらも、置いた後の木を許可リストで検査する。`site/data/` はまだ無いこと。
    """
    check_public_data_arg(args)
    source = args.data if args.data is not None else work / "public-data"
    if args.data is None:
        fake_data.build_fake_public_data(source)
    target = site / PUBLIC_DATA_DIR
    shutil.copytree(source / PUBLIC_DATA_DIR, target)
    try:
        allowlist.check_public_tree(site)
    except ValueError as exc:
        raise BuildError(f"置いた公開データの検査で止めた: {exc}") from exc
    manifest = json.loads((target / allowlist.MANIFEST_FILE).read_text(encoding="utf-8"))
    return str(manifest["data_id"])


def _substitute_build_args(text: str, args: BuildArgs, name: str) -> str:
    """`web/` の JS の、ビルドの引数の印（宛先・試験の入口）を 1 回の置き換えで埋める。埋まらずに残れば BuildError。

    1 回の置き換えにするのは、埋めた値の中の文字列を、もう一度置き換えないため。
    """
    values = {
        GITHUB_API_MARK: args.github_api,
        TWELVE_API_MARK: args.twelve_api,
        TEST_HOOKS_MARK: "true" if args.test_hooks else "false",
    }
    result = _BUILD_ARG_MARK_RE.sub(lambda match: values[match.group(0)], text)
    left = _BUILD_ARG_MARK_RE.search(result)
    if left is not None:
        raise BuildError(f"web/{name} に埋まらない印が残った: {left.group(0)}")
    return result


def assemble_site(
    site: Path,
    stage1: Path,
    web_dir: Path,
    *,
    build_id: str,
    build_seq: int,
    base_html: Path = REPO / "src" / "templates" / "base.html",
    extra: Mapping[str, str] | None = None,
    args: BuildArgs = BuildArgs(),
) -> dict[str, str]:
    """段③: `site/`（まだ無い）に、段①の写し・`web/` の原本（印を埋めたもの）・`sw.js` を並べる。

    `web/index.html` と `web/sw.js` は置き場の根、それ以外の `web/` のファイルは `b/<build_id>/` の下へ同じ名前で置く。
    `extra` は `b/<build_id>/` の下に置く文字のファイル（{相対パス: 中身}。`snapshot.json` など、build_id に入れないもの）。
    戻り値は配るファイルの一覧（`sw.js` を除く全ファイルの {パス: sha256}）で、`sw.js` の `__FILES_JSON__` に埋めたものと同じ。
    """
    check_web_dir(web_dir)
    versioned = site / "b" / build_id
    versioned.parent.mkdir(parents=True)
    shutil.copytree(stage1, versioned)
    for relative, text in (extra or {}).items():
        target = versioned / relative
        if target.exists():
            raise BuildError(f"段①に既にある: {relative}")
        target.write_text(text, encoding="utf-8", newline="")

    sw_text = ""
    for relative, data in web_sources(web_dir, test_hooks=args.test_hooks):
        root_level = relative in (INDEX_NAME, SW_NAME)
        target = site / relative if root_level else versioned / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            target.write_bytes(data)
            continue
        if relative in JOINED_SOURCES:
            text = strip_test_regions(text, test_hooks=args.test_hooks)
        text = _substitute(text, build_id, build_seq)
        if relative.endswith(".js"):
            text = _substitute_build_args(text, args, relative)
        if relative == INDEX_NAME:
            if BASE_HEAD_LINKS_MARK not in text:
                raise BuildError(f"web/{INDEX_NAME} に {BASE_HEAD_LINKS_MARK} が無い")
            links = base_head_links(base_html.read_text(encoding="utf-8-sig"), build_id)
            text = text.replace(BASE_HEAD_LINKS_MARK, links)
        if relative == SW_NAME:
            if FILES_JSON_MARK not in text:
                raise BuildError(f"web/{SW_NAME} に {FILES_JSON_MARK} が無い")
            sw_text = text  # 一覧を埋めるのは、ほかのファイルが全部できた後
            continue
        target.write_text(text, encoding="utf-8", newline="")

    files = tree_hashes(site)
    # 根の `data/`（公開データ）は持ち置かない（P3 判断 16）。`build` が後から置くが、先にあっても入れない
    listing = {rel: sha for rel, sha in files if rel != SW_NAME and not rel.startswith(f"{PUBLIC_DATA_DIR}/")}
    payload = json.dumps(listing, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    (site / SW_NAME).write_text(sw_text.replace(FILES_JSON_MARK, payload), encoding="utf-8", newline="")
    return listing
