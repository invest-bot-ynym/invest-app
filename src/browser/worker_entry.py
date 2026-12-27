"""Web Worker（Pyodide）から呼ぶ Python 側の入口。

Worker は `configure` → `derive`（または `derive_from_prf`）→ `load_version` → `open_app` → `handle`（要求のたびに）→
`close_app` の順に呼ぶ（P1 の `unlock`・`seal_personal` は P2 の Task 8 で外した）。
画面の中身は今の Jinja2 のテンプレートが作り、ここは要求を ASGI の `app` へ渡して応答を返すだけ。

P2 の入口（`derive`・`derive_from_prf`・`seal_device`・`load_version`・`build_version`・`snapshot_db` など）は、
形式 2（`vault_v2`）で個人データを置き場②へ送る前後の処理を受け持つ。引数と戻り値は bytes・str・JSON の文字列だけ。

⚠ 合言葉・鍵・トークン・PRF の出力はこのモジュールの外へ出さない（戻り値・例外の文言・環境変数・ログに入れない）。
"""

import base64
import hashlib
import json
import os
import sqlite3
import sys
import zipfile
from contextlib import AsyncExitStack
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from io import BytesIO
from typing import Any, Literal, cast

from sqlalchemy.orm import Session

from src.browser import bridge, operations
from src.browser.runtime import (
    DEFAULT_STATIC_PREFIX,
    RUNTIME_ENV,
    STATIC_PREFIX_ENV,
    install_inline_threadpool,
)
from src.storage import vault_split, vault_v2
from src.storage.config import personal_db_path
from src.storage.engine import build_session_factory
from src.storage.schema_heads import EXPECTED_HEADS_ENV, expected_from_env

_stack: AsyncExitStack | None = None
_app: Any = None
# 秘密（合言葉・鍵・個人データ）を 1 度でも受けたか。受けた Worker はスナップショットを保存しない（設計 4-3）
_secret_received = False


@dataclass(frozen=True)
class _KeySlot:
    """P2 の鍵の枠。元の鍵（root）と、その鍵を作った salt・kdf（版を封じるときにヘッダーへ同じ値を入れる）。"""

    root: bytes
    salt: bytes
    kdf: vault_v2.KdfParams


# P2: 「今の鍵」と「前の鍵」（合言葉を変えた後に、前の合言葉で封じたトークンや版を開くための枠。判断 16）。
# このモジュールの中だけに持つ（外へ返さない）
_current: _KeySlot | None = None
_previous: _KeySlot | None = None

_SALT_LEN = 16
_ROOT_LEN = 32
_PASSKEY_WRAP_PURPOSE = b"invest-dashboard/v2/passkey-wrap"
_DEVICE_PURPOSE_PREFIX = b"invest-dashboard/v2/device/"
_UNLOCK_MESSAGE = "合言葉が違うか、データが壊れています"
_PASSKEY_MESSAGE = "パスキーが違うか、データが壊れています"
_ZIP_DATE = (1980, 1, 1, 0, 0, 0)
_MAIN_PATH = "vault/main.enc"


def mark_secret_received() -> None:
    """秘密を受けたことを記録する（`unlock` が最初に呼ぶ）。以後 `snapshot.save_blockers()` に "secret" が入る。"""
    global _secret_received
    _secret_received = True


def secret_received() -> bool:
    """この Worker が秘密を 1 度でも受けたか。"""
    return _secret_received


def app_is_open() -> bool:
    """`open_app` で lifespan に入ったまま（`close_app` をまだ呼んでいない）か。"""
    return _stack is not None


class UnlockError(Exception):
    """合言葉が違う・暗号文が壊れている。文言は固定で、合言葉を含めない。"""


def configure(
    data_dir: str, expected_heads: dict[str, list[str]], static_prefix: str = DEFAULT_STATIC_PREFIX
) -> None:
    """アプリが読む環境変数を入れ、スレッドへ回さない形にする。`src.app` を import する前に呼ぶ。

    `expected_heads` の鍵は "market" と "personal"（ビルドが `schema_heads.json` に書いた値）。
    `static_prefix` はテンプレートの静的ファイルの参照の前置き（ブラウザの一式は `b/<build_id>/static`）。
    """
    os.environ[STATIC_PREFIX_ENV] = static_prefix
    os.environ["DATABASE_URL"] = f"sqlite:///{data_dir}/market.db"
    os.environ["PERSONAL_DB_PATH"] = f"{data_dir}/personal.db"
    # 株価の DB。A 部では起動のたびに空から作る（端末に封じて置くのは B 部。P3 判断 2）。
    # 表は shared_engine を作るとき（起動の経路）に `ensure_prices_schema` が作る
    os.environ["PRICES_DB_PATH"] = f"{data_dir}/prices.db"
    os.environ[RUNTIME_ENV] = "browser"
    for system, name in EXPECTED_HEADS_ENV.items():
        os.environ[name] = ",".join(expected_heads.get(system, []))
    install_inline_threadpool()
    # テンプレートの静的ファイルの前置きは src.routes.common の import のときに決まる。スナップショットから
    # 読み戻した Worker では、作る回の一式（build_id）の値のまま残っているので、読み込み済みなら入れ直す
    common = sys.modules.get("src.routes.common")
    if common is not None:
        common.templates.env.globals["static_prefix"] = static_prefix
    # アプリを読む前に開いているファイル記述子を控える（保存してよい条件の "open-files" の基準。設計 4-7）
    from src.browser import snapshot

    snapshot.record_fd_baseline()


# ---- P2: 鍵の枠 ----


def _parse_kdf(obj: object) -> vault_v2.KdfParams:
    """JSON の `{"log2n":…, "r":…, "p":…}` を `KdfParams` にする。型・範囲が違えば `ValueError`（`VaultFormatError` を含む）。"""
    if not isinstance(obj, dict):
        raise ValueError("kdf の形が違います")

    def integer(name: str) -> int:
        value = obj.get(name)
        if not isinstance(value, int) or isinstance(value, bool):
            raise ValueError("kdf の値が整数ではありません")
        return value

    kdf = vault_v2.KdfParams(log2n=integer("log2n"), r=integer("r"), p=integer("p"))
    # 受け付ける範囲の検査は vault_v2 が 1 か所に持つ（範囲の外は VaultFormatError）。公開の関数が無いので内部の関数を使う
    vault_v2._check_kdf(kdf)
    return kdf


def derive(passphrase: str, salt: bytes, kdf_json: str) -> None:
    """合言葉から元の鍵を作り、「今の鍵」の枠に持つ。失敗は `UnlockError`（文言は固定で合言葉を含めない）。

    合言葉の正誤に関わらず、最初に秘密を受けた印を付ける（この Worker はもう保存しない）。
    `kdf_json` は main のヘッダーから読んだ `{"log2n":…, "r":…, "p":…}`。範囲の外は復号に進まず失敗にする。
    ここでは合言葉の正誤は分からない（main を開く `load_version` で分かる）。
    """
    mark_secret_received()
    failed = False
    try:
        kdf = _parse_kdf(json.loads(kdf_json))
        if len(salt) != _SALT_LEN:
            raise ValueError("salt は 16 バイトにしてください")
        root = vault_v2.derive_root(passphrase, salt, kdf)
    except (vault_v2.VaultFormatError, ValueError, TypeError):
        # UnicodeEncodeError（合言葉の孤立サロゲート）は ValueError の仲間。その例外は合言葉そのものを持つので、
        # except の外で送出して `__context__` にも残さない（`from None` だけでは `__context__` が残る）
        failed = True
    if failed:
        raise UnlockError(_UNLOCK_MESSAGE) from None
    global _current
    _current = _KeySlot(root=root, salt=bytes(salt), kdf=kdf)


def wrap_root(prf_output: bytes) -> bytes:
    """今の鍵（元の鍵・salt・kdf）を、パスキーの PRF の出力から作った鍵で包む。端末に置く値（判断 4）。

    包む平文は JSON `{"root": <base64>, "salt": <16 進>, "kdf": {…}}` の UTF-8。salt と kdf も一緒に包むので、
    パスキーだけで開いた後も、同じ salt・kdf で版を封じられる。今の鍵が無ければ `RuntimeError`。
    """
    slot = _require_slot("current")
    mark_secret_received()
    plain = json.dumps(
        {"root": base64.b64encode(slot.root).decode("ascii"), "salt": slot.salt.hex(), "kdf": asdict(slot.kdf)},
        sort_keys=True,
    ).encode("utf-8")
    return vault_v2.seal_small(plain, key=vault_v2.wrap_key_from_prf(prf_output), purpose=_PASSKEY_WRAP_PURPOSE)


def derive_from_prf(prf_output: bytes, wrapped_root: bytes) -> None:
    """パスキーの PRF の出力で、包んだ鍵（`wrap_root` の値）を開いて「今の鍵」の枠に持つ。開けなければ `UnlockError`。"""
    mark_secret_received()
    failed = False
    try:
        plain = vault_v2.open_small(
            wrapped_root, key=vault_v2.wrap_key_from_prf(prf_output), purpose=_PASSKEY_WRAP_PURPOSE
        )
        parsed = json.loads(plain.decode("utf-8"))
        root = base64.b64decode(parsed["root"], validate=True)
        salt = bytes.fromhex(parsed["salt"])
        kdf = _parse_kdf(parsed["kdf"])
        if len(root) != _ROOT_LEN or len(salt) != _SALT_LEN:
            raise ValueError("鍵の長さが違います")
    except (vault_v2.VaultError, vault_v2.VaultFormatError, ValueError, TypeError, KeyError):
        # 例外の連鎖に PRF の出力や平文の断片を残さない（`derive` と同じ）
        failed = True
    if failed:
        raise UnlockError(_PASSKEY_MESSAGE) from None
    global _current
    _current = _KeySlot(root=root, salt=salt, kdf=kdf)


def keep_previous_root() -> None:
    """今の鍵を「前の鍵」の枠へ移す（今の鍵は空になる）。

    合言葉を変えた後に登録し直すとき、前の合言葉で開いた鍵を残したまま、新しい合言葉で `derive` するために使う（判断 16）。
    """
    global _current, _previous
    if _current is None:
        raise RuntimeError("今の鍵が無い（derive を先に呼ぶ）")
    _previous, _current = _current, None


def forget_previous_root() -> None:
    """「前の鍵」の枠を空にする。"""
    global _previous
    _previous = None


def _require_slot(slot: str) -> _KeySlot:
    if slot not in ("current", "previous"):
        raise ValueError("slot は current か previous にしてください")
    found = _current if slot == "current" else _previous
    if found is None:
        raise RuntimeError(f"{slot} の鍵が無い（derive を先に呼ぶ）")
    return found


def seal_device(plain: bytes, purpose: str) -> bytes:
    """端末に置く値（トークンなど）を、今の鍵の `device` の鍵で封じる。`purpose` は認証つきデータに入る。"""
    slot = _require_slot("current")
    key = vault_v2.subkey(slot.root, "device")
    return vault_v2.seal_small(plain, key=key, purpose=_DEVICE_PURPOSE_PREFIX + purpose.encode("utf-8"))


def open_device(blob: bytes, purpose: str, slot: str = "current") -> bytes:
    """`seal_device` の値を開く。`slot` は "current"（今の鍵）か "previous"（前の鍵）。開けなければ `UnlockError`。"""
    key = vault_v2.subkey(_require_slot(slot).root, "device")
    failed = False
    try:
        plain = vault_v2.open_small(blob, key=key, purpose=_DEVICE_PURPOSE_PREFIX + purpose.encode("utf-8"))
    except vault_v2.VaultError:
        failed = True
    if failed:
        raise UnlockError(_UNLOCK_MESSAGE) from None
    return plain


# ---- P2: 版の読み取りと組み立て ----


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="milliseconds")


def peek(main_blob: bytes) -> str:
    """main のヘッダーを鍵なしで読んだ値の JSON（認証していない。どの鍵で開くか・何を取りに行くかの判断にだけ使う）。

    `{kind, kdf: {log2n, r, p}, salt, seq, saved_at, prev_hash}`。`salt`・`prev_hash` は 16 進、`saved_at` は UTC の ISO 8601。
    形が違えば `VaultFormatError`。
    """
    peeked = vault_v2.peek_header(main_blob)
    return json.dumps(
        {
            "kind": peeked.kind,
            "kdf": asdict(peeked.kdf),
            "salt": peeked.salt.hex(),
            "seq": peeked.seq,
            "saved_at": _iso(peeked.saved_at),
            "prev_hash": peeked.prev_hash.hex(),
        }
    )


def verify_main(main_blob: bytes, slot: str) -> str:
    """`slot`（"current"・"previous"）の鍵で main を開いて認証するだけ。DB は書かない。

    戻り値は `{seq, saved_at, hash, prev_hash, salt}` の JSON（`hash` は暗号文の sha256）。開けなければ `VaultError`。
    巻き戻しの照合で、間の版を 1 つずつたどるのに使う。
    """
    key = vault_v2.subkey(_require_slot(slot).root, "personal")
    try:
        header, _manifest, _db = vault_v2.open_main(main_blob, key=key)
    except vault_v2.VaultFormatError as error:
        raise vault_v2.VaultError(str(error)) from None
    return json.dumps(
        {
            "seq": header.seq,
            "saved_at": _iso(header.saved_at),
            "hash": vault_v2.cipher_hash(main_blob).hex(),
            "prev_hash": header.prev_hash.hex(),
            "salt": header.salt.hex(),
        }
    )


def _decode_chunks(chunks_json: str) -> dict[str, bytes]:
    """`{パス: base64}` を読む。JSON でない・値が文字列の base64 でない・同じパスが 2 つあれば `VaultError`。"""

    def no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        keys = [key for key, _ in pairs]
        if len(set(keys)) != len(keys):
            raise ValueError("同じパスが 2 つあります")
        return dict(pairs)

    try:
        parsed = json.loads(chunks_json, object_pairs_hook=no_duplicates)
        if not isinstance(parsed, dict):
            raise ValueError("チャンクの形が違います")
        return {path: base64.b64decode(blob, validate=True) for path, blob in parsed.items()}
    except (ValueError, TypeError):
        raise vault_v2.VaultError("チャンクを読めません") from None


def _is_chunk_path(path: str) -> bool:
    """`vault_split.chunk_path` が作る形（`vault/archive/<表>/<YYYY-MM>.enc`。月は 01〜12）か。

    `join_personal` が受けるパスと同じ判定にする（食い違うと、書き出しが受けたパスを読み込みが拒む）。
    """
    return vault_split.is_chunk_path(path)


def load_version(main_blob: bytes, chunks_json: str) -> str:
    """main とチャンクを今の鍵で開き、目録と照らして、戻した DB を `personal.db` に書く。

    `chunks_json` は `{パス: base64}`（置き場の `vault/archive/` の下のファイル全部）。目録のパスの集合と渡されたパスの集合が
    違う（足りない・余分）・sha256 が違う・目録のパスが `chunk_path` の形でない・開けない・戻した結果が壊れている、
    のどれかで `VaultError`（`VaultFormatError` は `VaultError` に包む。失敗のときは `personal.db` を書き換えない）。
    戻り値は `{seq, saved_at, hash, chunk_plain_hashes, applied_ids, expected_head}` の JSON（`hash` は main の暗号文の
    sha256 の 16 進、`chunk_plain_hashes` はチャンクの平文の sha256 の 16 進、`expected_head` は読み込んだ DB の personal の
    版がこの一式の期待と同じか。違っても読み込みは行い、開くかは Worker が決める）。書いた後は共有エンジンを捨てる
    （次の要求で開き直す）。
    """
    key = vault_v2.subkey(_require_slot("current").root, "personal")
    try:
        header, manifest, main_db = vault_v2.open_main(main_blob, key=key)
        ciphers = _decode_chunks(chunks_json)
        if set(manifest.chunks) != set(ciphers):
            raise vault_v2.VaultError("チャンクが目録と合いません")
        plains: dict[str, bytes] = {}
        plain_hashes: dict[str, str] = {}
        for path, blob in ciphers.items():
            if not _is_chunk_path(path):
                raise vault_v2.VaultError("チャンクのパスの形が違います")
            if hashlib.sha256(blob).hexdigest() != manifest.chunks[path]:
                raise vault_v2.VaultError("チャンクが目録と合いません")
            plains[path] = vault_v2.open_chunk(blob, key=key)
            plain_hashes[path] = hashlib.sha256(plains[path]).hexdigest()
        db_bytes = vault_split.join_personal(main_db, plains)
    except vault_v2.VaultFormatError as error:
        raise vault_v2.VaultError(str(error)) from None
    # 番号は書く前に、戻した DB のバイト列から読む（読めない DB で personal.db を置き換えてから失敗しない）
    applied = _applied_ids_of(db_bytes)
    _drop_engine()
    _replace_db_file(db_bytes)
    return json.dumps(
        {
            "seq": header.seq,
            "saved_at": _iso(header.saved_at),
            "hash": vault_v2.cipher_hash(main_blob).hex(),
            "chunk_plain_hashes": plain_hashes,
            "applied_ids": applied,
            "expected_head": _is_expected_personal_head(db_bytes),
        }
    )


def _reusable(blob: bytes, slot: _KeySlot, key: bytes, plain_hash: str) -> bool:
    """前の版の暗号文を、今の鍵の枠でそのまま使い回してよいか。

    同じ salt・kdf で封じたもので、かつ今の鍵で開けて、平文の sha256 が今の DB から分けたチャンクと同じときだけ。
    呼ぶ側が渡す `plain_hash` と、認証していないヘッダーの値だけでは決めない（判断 18。端末の控えが壊れていても、
    目録に合わない暗号文を新しい版へ入れない）。
    """
    try:
        peeked = vault_v2.peek_header(blob)
        if peeked.kind != vault_v2.KIND_CHUNK or peeked.salt != slot.salt or peeked.kdf != slot.kdf:
            return False
        return hashlib.sha256(vault_v2.open_chunk(blob, key=key)).hexdigest() == plain_hash
    except (vault_v2.VaultError, vault_v2.VaultFormatError):
        return False


class PersonalVersionMismatch(Exception):
    """メモリの DB の personal の版が、この一式の期待する版（`schema_heads.json`）と違う（確かめられないときを含む）。

    古い一式を開いたままの端末が、新しい版の置き場へ保存しないための歯止め。文言は固定で、値を含めない。
    """


_PERSONAL_VERSION_MESSAGE = "個人データの版が、このアプリの版と合いません"


def _is_expected_personal_head(db_bytes: bytes) -> bool:
    """DB の `alembic_version_personal` の版の集合が、期待する版（環境変数）と等しいか。

    違うとき・期待が空のとき・版の表を読めないときは False（確かめられないものは、合っていると見なさない）。
    """
    expected = expected_from_env()["personal"]
    if not expected:
        return False
    conn = sqlite3.connect(":memory:")
    try:
        conn.deserialize(db_bytes)
        actual = {str(row[0]) for row in conn.execute("SELECT version_num FROM alembic_version_personal")}
    except (sqlite3.Error, MemoryError):
        return False
    finally:
        conn.close()
    return actual == expected


def _require_expected_personal_head(db_bytes: bytes) -> None:
    """`_is_expected_personal_head` が False なら `PersonalVersionMismatch`（確かめられないものは保存しない）。"""
    if not _is_expected_personal_head(db_bytes):
        raise PersonalVersionMismatch(_PERSONAL_VERSION_MESSAGE)


def build_version(seq: int, prev_hash_hex: str, previous_json: str) -> str:
    """今の `personal.db` を分けて封じ、次の版（main とチャンク）を作る。

    封じる前に、DB の personal の版が一式の期待する版と同じかを確かめ、違えば `PersonalVersionMismatch`（何も封じない）。

    `previous_json` は前の版のチャンクの `{パス: {plain_hash, cipher_b64}}`（空文字は無し）。平文の sha256 が同じで、
    今の鍵の枠と同じ salt・kdf で封じたチャンクは、前の暗号文を使い回す（`unchanged`）。
    分ける月は UTC の今日の月。`prev_hash_hex` は前の main の暗号文の sha256（初版は空文字）。
    戻り値は `{main_b64, hash, saved_at, changed: {パス: base64}, unchanged: [パス], removed: [パス], chunk_plain_hashes}` の
    JSON（`saved_at` は main のヘッダーに入れた保存の日時。UTC の ISO 8601）。
    """
    slot = _require_slot("current")
    key = vault_v2.subkey(slot.root, "personal")
    prev_hash = bytes.fromhex(prev_hash_hex) if prev_hash_hex else bytes(32)
    parsed_previous = json.loads(previous_json) if previous_json else {}
    # 辞書でない（配列・null・数値・文字列）は前の版が無いのと同じ。使い回さず全部封じる
    previous: dict[str, Any] = parsed_previous if isinstance(parsed_previous, dict) else {}
    db_bytes = personal_db_path().read_bytes()
    # 封じる DB と同じバイト列で版を確かめる（古い一式が、新しい版の置き場へ保存しないため）
    _require_expected_personal_head(db_bytes)
    split = vault_split.split_personal(db_bytes, today=datetime.now(UTC).date())
    changed: dict[str, str] = {}
    unchanged: list[str] = []
    cipher_hashes: dict[str, str] = {}
    plain_hashes: dict[str, str] = {}
    for path in sorted(split.chunks):
        plain = split.chunks[path]
        plain_hash = hashlib.sha256(plain).hexdigest()
        plain_hashes[path] = plain_hash
        old = previous.get(path)
        blob: bytes | None = None
        if isinstance(old, dict) and old.get("plain_hash") == plain_hash:
            try:
                candidate = base64.b64decode(str(old.get("cipher_b64", "")), validate=True)
            except ValueError:
                candidate = b""  # 読めない暗号文は使い回さず、封じ直す
            if _reusable(candidate, slot, key, plain_hash):
                blob = candidate
        if blob is None:
            blob = vault_v2.seal_chunk(plain, key=key, kdf=slot.kdf, salt=slot.salt)
            changed[path] = base64.b64encode(blob).decode("ascii")
        else:
            unchanged.append(path)
        cipher_hashes[path] = hashlib.sha256(blob).hexdigest()
    # ヘッダーはミリ秒で持つので、先にミリ秒にそろえる（戻り値の saved_at をヘッダーの値と同じにする）
    now = datetime.now(UTC)
    now = now.replace(microsecond=now.microsecond // 1000 * 1000)
    header = vault_v2.MainHeader(kdf=slot.kdf, salt=slot.salt, seq=seq, saved_at=now, prev_hash=prev_hash)
    main = vault_v2.seal_main(split.main_db, vault_v2.Manifest(chunks=cipher_hashes), key=key, header=header)
    return json.dumps(
        {
            "main_b64": base64.b64encode(main).decode("ascii"),
            "hash": vault_v2.cipher_hash(main).hex(),
            "saved_at": _iso(header.saved_at),
            "changed": changed,
            "unchanged": unchanged,
            "removed": sorted(set(previous) - set(split.chunks)),
            "chunk_plain_hashes": plain_hashes,
        }
    )


# ---- P2: DB の写し ----


def _drop_engine() -> None:
    """DB の共有エンジンを捨てる（`close_app` と同じ手順）。次の要求で開き直される。"""
    from src.storage.deps import shared_engine

    if shared_engine.cache_info().currsize:
        shared_engine().dispose()
    shared_engine.cache_clear()


def _session() -> Session:
    """今のルートの依存（`src/storage/deps.py`）と同じ共有エンジンのセッション。呼び出し側で閉じる。"""
    from src.storage.deps import shared_engine

    return build_session_factory(shared_engine())()


def snapshot_db() -> bytes:
    """今の `personal.db` のバイト列（書き込みの前の写し。判断 20）。"""
    return personal_db_path().read_bytes()


def restore_db(db_bytes: bytes) -> None:
    """`personal.db` を写しで置き換え、共有エンジンを捨てる。貸し出し中の接続があれば `RuntimeError`（何も書き換えない）。"""
    from src.browser import snapshot
    from src.storage.deps import shared_engine

    if shared_engine.cache_info().currsize and snapshot._checked_out(shared_engine()):
        raise RuntimeError("貸し出し中の接続があるため復元できない")
    _drop_engine()
    _replace_db_file(db_bytes)


def _replace_db_file(db_bytes: bytes) -> None:
    """`personal.db` を置き換える。一時ファイルに書き切ってから `os.replace` で入れ替える（途中で失敗しても元の DB が残る）。"""
    path = personal_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".replace-tmp")
    tmp.write_bytes(db_bytes)
    os.replace(tmp, path)


def _applied_ids_of(db_bytes: bytes) -> list[str]:
    """DB のバイト列から操作の番号を読む（`operations.applied_ids` と同じ順）。表が無い・読めなければ `VaultError`。"""
    conn = sqlite3.connect(":memory:")
    try:
        conn.deserialize(db_bytes)
        rows = conn.execute("SELECT op_id FROM applied_operations ORDER BY applied_at, op_id").fetchall()
    except (sqlite3.Error, MemoryError):
        raise vault_v2.VaultError("個人データに操作の番号の表がありません（版が古いか、壊れています）") from None
    finally:
        conn.close()
    return [str(row[0]) for row in rows]


# ---- P2: 書き込みの分類・当て直し・操作の番号 ----


def describe(method: str, path: str, content_type: str, body: bytes) -> str:
    """書き込みの要求の説明（`operations.Described`）の JSON。分類に無ければ空文字。"""
    with _session() as session:
        described = operations.describe(session, method, path, content_type, body)
    return "" if described is None else json.dumps(asdict(described), ensure_ascii=False)


def describe_internal(kind: str, key_hash: str = "") -> str:
    """アプリが起こす書き込み（さかのぼり・API キー。P3）の説明（`operations.Described`）の JSON。分類に無ければ `ValueError`。"""
    return json.dumps(asdict(operations.describe_internal(kind, key_hash=key_hash)), ensure_ascii=False)


def record_operation(op_id: str) -> None:
    """操作の番号を記録して commit する（アプリが起こす書き込みの、送る前の写しに入れる。要求の `handle` と同じ記録）。"""
    with _session() as session:
        operations.record_applied(session, str(op_id))


def target_hash(target_key: str) -> str:
    """対象の中身のハッシュ（無い対象は `"absent"`）。"""
    with _session() as session:
        return operations.target_hash(session, target_key)


def rebind(path: str, target_key: str, rebind_json: str) -> str:
    """宛先を最新の id に書き換えたパス。引けなければ空文字。`ensure_prompt` で行を足したときは commit する。"""
    with _session() as session:
        rebound = operations.rebind(session, path, target_key, json.loads(rebind_json) if rebind_json else {})
        session.commit()
    return "" if rebound is None else rebound


def decide(policy: str, change: str, latest_hash: str, base_hash: str, result_hash: str) -> str:
    """当て直しの判定（"reapply"・"saved"・"conflict"）。"""
    if policy not in ("append", "guarded") or change not in ("create", "edit"):
        raise ValueError("policy か change の値が違います")
    return operations.decide(
        cast(Literal["append", "guarded"], policy),
        cast(Literal["create", "edit"], change),
        latest_hash=latest_hash,
        base_hash=base_hash,
        result_hash=result_hash,
    )


def _applied_ids() -> list[str]:
    with _session() as session:
        return operations.applied_ids(session)


def applied_ids() -> str:
    """記録した操作の番号（記録の古い順）の JSON の配列。"""
    return json.dumps(_applied_ids())


def export_bundle(files_json: str) -> bytes:
    """端末の控え（`{パス: base64}`）を zip（`ZIP_STORED`）にする。同じ入力から同じバイト列ができる（設計 5-5 の書き出し）。"""
    files = json.loads(files_json)
    if not isinstance(files, dict):
        raise ValueError("files_json は {パス: base64} にしてください")
    out = BytesIO()
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_STORED) as archive:
        for path in sorted(files):
            # 置き場のファイルの形（main とチャンク）だけを受ける。`..`・絶対パス・NUL（ZipInfo は NUL で名前を切る）などは入らない
            if path != _MAIN_PATH and not _is_chunk_path(path):
                raise ValueError("安全でないパスは書き出せません")
            value = files[path]
            if not isinstance(value, str):
                raise ValueError("値は base64 の文字列にしてください")
            info = zipfile.ZipInfo(path, date_time=_ZIP_DATE)
            info.compress_type = zipfile.ZIP_STORED
            info.external_attr = 0o644 << 16
            archive.writestr(info, base64.b64decode(value, validate=True))
    return out.getvalue()


async def open_app() -> None:
    """`src.app` を import し、lifespan に入ったままにする（`close_app` で抜ける）。"""
    global _stack, _app
    if _stack is not None:
        raise RuntimeError("アプリは既に開いている（close_app を先に呼ぶ）")
    from src.app import app

    stack = AsyncExitStack()
    try:
        await stack.enter_async_context(app.router.lifespan_context(app))
    except BaseException:
        await stack.aclose()
        raise
    _stack = stack
    _app = app


async def handle(
    method: str, target: str, headers: list[tuple[str, str]], body: bytes, op_id: str = ""
) -> tuple[int, list[tuple[str, str]], bytes]:
    """要求を 1 つ処理して（状態, ヘッダー, 本文）を返す。

    `op_id`（操作の番号。P2）があり、すでに適用済みなら、アプリを呼ばずに 303（`Location` は `/`）を返す。
    アプリの応答が 303 なら、戻る前に操作の番号を記録する（アプリの変更と番号がそろって次の版に入る。判断 17）。
    記録に失敗したら例外にする（Worker はその書き込みを写しに戻す）。
    """
    if _app is None:
        raise RuntimeError("アプリが開いていない（open_app を先に呼ぶ）")
    if op_id:
        with _session() as session:
            applied = operations.is_applied(session, op_id)
        if applied:
            return 303, [("location", "/")], b""
    response = await bridge.call_app(_app, method, target, headers, body)
    if op_id and response.status == 303:
        with _session() as session:
            operations.record_applied(session, op_id)
    return response.status, response.headers, response.body


def render_notice(title: str, message: str) -> bytes:
    """殻と Worker だけが出す知らせの画面（保存できなかった など）を、今の画面と同じ枠（base.html）で描く。

    Worker が自前の HTML を組むと、ボトムナビと画面の枠が無い画面になるため（2026-12-08 の実物の確認）。
    文言は Worker の固定の文で、利用者の入力を含まない（テンプレートの自動エスケープも効く）。
    """
    from src.routes.common import templates
    from src.view.nav import FrameView, Tab

    html = templates.get_template("browser_notice.html").render(
        view={"frame": FrameView(Tab.HOME, title), "title": title, "message": message}
    )
    return html.encode("utf-8")


async def close_app() -> None:
    """lifespan を抜け、DB の共有エンジンを捨てる。"""
    global _stack, _app
    stack, _stack, _app = _stack, None, None
    try:
        if stack is not None:
            await stack.aclose()
    finally:
        _drop_engine()
