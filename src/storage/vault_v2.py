"""個人データの暗号文の形式 2（鍵の導出と封印）。

形式 1（`vault.py`）は変えずに残し、置き場②（`vault/main.enc` と
`vault/archive/<表>/<YYYY-MM>.enc`）に置く形式をここで定める。
合言葉から scrypt で元の鍵を作り、HKDF で用途別の鍵に分け、AES-256-GCM で封印する。
保存先（GitHub）やアプリへの組み込みはここでは扱わない。

ファイルの形（先頭 69 バイトが認証つきデータ。書き換えを認証タグで検出する）:
    [0]      版（=2）
    [1]      種類（1 = main・2 = チャンク）
    [2]      log2(n)（scrypt の n の 2 を底にした対数）
    [3]      r
    [4]      p
    [5:21]   salt（16）
    [21:29]  通し番号（big endian。チャンクは 0）
    [29:37]  保存の日時（UNIX ミリ秒、big endian）
    [37:69]  1 つ前の main の暗号文の sha256（main の初版とチャンクは 0 埋め）
    続いて nonce（12）、暗号文＋タグ

main の平文は gzip（mtime=0・level 6）の中に
    b"IDV2" ＋ 目録の長さ（4 バイト big endian）＋ 目録の JSON ＋ DB のバイト列
を並べたもの。目録は、チャンクのパス → チャンクの暗号文の sha256（16 進）。

⚠ 合言葉・鍵・PRF の出力はディスク・環境変数・ログ・例外の文言に出さない。
⚠ salt・nonce・鍵の乱数は `os.urandom` から取る（`random` は使わない）。
"""

import gzip
import hashlib
import json
import os
import unicodedata
import zlib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

FORMAT_VERSION = 2

KIND_MAIN = 1
KIND_CHUNK = 2

_SALT_LEN = 16
_NONCE_LEN = 12
_TAG_LEN = 16
_KEY_LEN = 32
_HASH_LEN = 32
# 認証つきデータ: 版 1 + 種類 1 + kdf 3 + salt 16 + 通し番号 8 + 日時 8 + 前のハッシュ 32
_HEAD_LEN = 1 + 1 + 3 + _SALT_LEN + 8 + 8 + _HASH_LEN
_MIN_LEN = _HEAD_LEN + _NONCE_LEN + _TAG_LEN

_LOG2N_MIN = 15
_LOG2N_MAX = 20
_ACCEPTED_R = 8
_ACCEPTED_P = 1

_GZIP_LEVEL = 6
_MAIN_MAGIC = b"IDV2"
_MANIFEST_LEN_BYTES = 4

# 保存の日時として受け付ける範囲（peek は認証しないので、明らかな外れ値だけを形の違いにする）
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_SAVED_AT_MIN = datetime(2020, 1, 1, tzinfo=UTC)
_SAVED_AT_MAX = datetime(2100, 1, 1, tzinfo=UTC)

_HKDF_INFO_PERSONAL = b"invest-dashboard/v2/personal"
_HKDF_INFO_DEVICE = b"invest-dashboard/v2/device"
_HKDF_INFO_PASSKEY_WRAP = b"invest-dashboard/v2/passkey-wrap"

_ERROR_MESSAGE = "復号できません"
_FORMAT_ERROR_MESSAGE = "形式が違います"


class VaultError(Exception):
    """合言葉違い・改ざんなど、復号できないことの例外。文言は固定で、鍵や合言葉を含めない。"""


class VaultFormatError(Exception):
    """暗号文の形が違う（版・種類・kdf・長さ・日時が範囲の外）ことの例外。復号には進まない。"""


@dataclass(frozen=True)
class KdfParams:
    """scrypt の強さ。log2n は n = 2^log2n。形式に載せて、開く側が読んで使う。"""

    log2n: int = 17
    r: int = 8
    p: int = 1


DEFAULT_KDF = KdfParams()


@dataclass(frozen=True)
class Manifest:
    """main に入れる目録。パス → チャンクの暗号文の sha256（16 進）。"""

    chunks: dict[str, str]


@dataclass(frozen=True)
class MainHeader:
    """main の先頭に平文で載る情報（認証つきデータ）。"""

    kdf: KdfParams
    salt: bytes
    seq: int
    saved_at: datetime  # UTC aware。格納はミリ秒に丸める
    prev_hash: bytes  # 1 つ前の main の暗号文の sha256（初版は 32 バイトの 0）


@dataclass(frozen=True)
class PeekedHeader:
    """認証していないヘッダーの値。どの鍵で開くか・何を取りに行くかの判断にだけ使う。"""

    kind: int
    kdf: KdfParams
    salt: bytes
    seq: int
    saved_at: datetime
    prev_hash: bytes


def new_salt() -> bytes:
    return os.urandom(_SALT_LEN)


def _check_kdf(kdf: KdfParams) -> None:
    ok = (
        _LOG2N_MIN <= kdf.log2n <= _LOG2N_MAX
        and kdf.r == _ACCEPTED_R
        and kdf.p == _ACCEPTED_P
    )
    if not ok:
        raise VaultFormatError(_FORMAT_ERROR_MESSAGE)


def derive_root(passphrase: str, salt: bytes, kdf: KdfParams) -> bytes:
    """合言葉から元の鍵（32 バイト）を作る。kdf は `peek_header` で読んだ値を渡す。"""
    _check_kdf(kdf)
    # 全角と半角など、見た目が同じ入力で別の鍵にならないよう NFKC にそろえる。
    # 前後の空白は合言葉の一部なので strip しない（形式 1 と同じ）
    normalized = unicodedata.normalize("NFKC", passphrase)
    scrypt = Scrypt(salt=salt, length=_KEY_LEN, n=2**kdf.log2n, r=kdf.r, p=kdf.p)
    return scrypt.derive(normalized.encode("utf-8"))


def _hkdf(root: bytes, info: bytes) -> bytes:
    return HKDF(
        algorithm=hashes.SHA256(), length=_KEY_LEN, salt=None, info=info
    ).derive(root)


def subkey(root: bytes, purpose: Literal["personal", "device"]) -> bytes:
    """元の鍵から用途別の鍵を作る（personal = 個人データ・device = 端末に置くトークン）。"""
    if purpose == "personal":
        return _hkdf(root, _HKDF_INFO_PERSONAL)
    if purpose == "device":
        return _hkdf(root, _HKDF_INFO_DEVICE)
    raise ValueError("purpose は personal か device にしてください")


def wrap_key_from_prf(prf_output: bytes) -> bytes:
    """パスキーの PRF の出力から、元の鍵を包む鍵（32 バイト）を作る。"""
    if not prf_output:
        raise ValueError("PRF の出力が空です")
    return _hkdf(prf_output, _HKDF_INFO_PASSKEY_WRAP)


def cipher_hash(blob: bytes) -> bytes:
    return hashlib.sha256(blob).digest()


def _to_millis(saved_at: datetime) -> int:
    if saved_at.tzinfo is None:
        raise ValueError("saved_at は UTC aware の datetime にしてください")
    if not _SAVED_AT_MIN <= saved_at < _SAVED_AT_MAX:
        raise ValueError("saved_at は 2020-01-01 以上 2100-01-01 未満にしてください")
    return round((saved_at - _EPOCH) / timedelta(milliseconds=1))


def _pack_head(
    kind: int,
    kdf: KdfParams,
    salt: bytes,
    seq: int,
    saved_at: datetime,
    prev_hash: bytes,
) -> bytes:
    _check_kdf(kdf)
    if len(salt) != _SALT_LEN:
        raise ValueError("salt は 16 バイトにしてください")
    if len(prev_hash) != _HASH_LEN:
        raise ValueError("prev_hash は 32 バイトにしてください")
    if not 0 <= seq < 2**64:
        raise ValueError("通し番号は 0 以上 2^64 未満にしてください")
    millis = _to_millis(saved_at)
    return (
        bytes([FORMAT_VERSION, kind, kdf.log2n, kdf.r, kdf.p])
        + salt
        + seq.to_bytes(8, "big")
        + millis.to_bytes(8, "big")
        + prev_hash
    )


def peek_header(blob: bytes) -> PeekedHeader:
    """鍵なしでヘッダーを読む。形が違えば VaultFormatError。

    ⚠ 認証はしない（改ざんされた値かもしれない）。決めてよいのは、どの鍵で開くか・
    何を取りに行くかだけ。止める・受け入れる・番号を決めるのは、開いて認証した値で行う。
    """
    if len(blob) < _MIN_LEN or blob[0] != FORMAT_VERSION:
        raise VaultFormatError(_FORMAT_ERROR_MESSAGE)
    kind = blob[1]
    if kind not in (KIND_MAIN, KIND_CHUNK):
        raise VaultFormatError(_FORMAT_ERROR_MESSAGE)
    kdf = KdfParams(log2n=blob[2], r=blob[3], p=blob[4])
    _check_kdf(kdf)
    millis = int.from_bytes(blob[29:37], "big")
    try:
        saved_at = _EPOCH + timedelta(milliseconds=millis)
    except OverflowError:
        raise VaultFormatError(_FORMAT_ERROR_MESSAGE) from None
    if not _SAVED_AT_MIN <= saved_at < _SAVED_AT_MAX:
        raise VaultFormatError(_FORMAT_ERROR_MESSAGE)
    return PeekedHeader(
        kind=kind,
        kdf=kdf,
        salt=blob[5:21],
        seq=int.from_bytes(blob[21:29], "big"),
        saved_at=saved_at,
        prev_hash=blob[37:69],
    )


def _encrypt(plain: bytes, key: bytes, head: bytes) -> bytes:
    nonce = os.urandom(_NONCE_LEN)
    return head + nonce + AESGCM(key).encrypt(nonce, plain, head)


def _decrypt(blob: bytes, key: bytes) -> bytes:
    head = blob[:_HEAD_LEN]
    nonce = blob[_HEAD_LEN : _HEAD_LEN + _NONCE_LEN]
    try:
        return AESGCM(key).decrypt(nonce, blob[_HEAD_LEN + _NONCE_LEN :], head)
    except (InvalidTag, ValueError):
        # 元の例外は鍵や平文の断片を含みうるので、固定文言にして切り離す
        raise VaultError(_ERROR_MESSAGE) from None


def _gzip(plain: bytes) -> bytes:
    # mtime=0 で、同じ環境（zlib の実装）の同じ入力から毎回同じバイト列ができるようにする。
    # PC の CPython とブラウザの Pyodide で zlib の実装が違いうるので、暗号文の使い回しの判定は
    # 圧縮後のバイト列ではなく平文のハッシュで行う
    return gzip.compress(plain, compresslevel=_GZIP_LEVEL, mtime=0)


def _gunzip(data: bytes) -> bytes:
    try:
        return gzip.decompress(data)
    except (OSError, EOFError, zlib.error):
        raise VaultError(_ERROR_MESSAGE) from None


def seal_main(
    db_bytes: bytes, manifest: Manifest, *, key: bytes, header: MainHeader
) -> bytes:
    head = _pack_head(
        KIND_MAIN,
        header.kdf,
        header.salt,
        header.seq,
        header.saved_at,
        header.prev_hash,
    )
    manifest_json = json.dumps(
        {"chunks": manifest.chunks},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    plain = (
        _MAIN_MAGIC
        + len(manifest_json).to_bytes(_MANIFEST_LEN_BYTES, "big")
        + manifest_json
        + db_bytes
    )
    return _encrypt(_gzip(plain), key, head)


def _parse_main_plain(plain: bytes) -> tuple[Manifest, bytes]:
    # 認証を通った後の形の違いも、他の壊れた版と同じ「復号できません」にする
    prefix = len(_MAIN_MAGIC) + _MANIFEST_LEN_BYTES
    if len(plain) < prefix or plain[: len(_MAIN_MAGIC)] != _MAIN_MAGIC:
        raise VaultError(_ERROR_MESSAGE)
    manifest_len = int.from_bytes(plain[len(_MAIN_MAGIC) : prefix], "big")
    end = prefix + manifest_len
    if end > len(plain):
        raise VaultError(_ERROR_MESSAGE)
    try:
        parsed = json.loads(plain[prefix:end].decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):  # 深い入れ子の目録は RecursionError
        raise VaultError(_ERROR_MESSAGE) from None
    chunks = parsed.get("chunks") if isinstance(parsed, dict) else None
    if not isinstance(chunks, dict) or not all(
        isinstance(path, str) and isinstance(digest, str)
        for path, digest in chunks.items()
    ):
        raise VaultError(_ERROR_MESSAGE)
    return Manifest(chunks=chunks), plain[end:]


def open_main(blob: bytes, *, key: bytes) -> tuple[MainHeader, Manifest, bytes]:
    peeked = peek_header(blob)
    if peeked.kind != KIND_MAIN:
        raise VaultFormatError(_FORMAT_ERROR_MESSAGE)
    manifest, db_bytes = _parse_main_plain(_gunzip(_decrypt(blob, key)))
    # 認証が通ったので、peek で読んだ値がそのまま正しい値になる
    header = MainHeader(
        kdf=peeked.kdf,
        salt=peeked.salt,
        seq=peeked.seq,
        saved_at=peeked.saved_at,
        prev_hash=peeked.prev_hash,
    )
    return header, manifest, db_bytes


def seal_chunk(plain: bytes, *, key: bytes, kdf: KdfParams, salt: bytes) -> bytes:
    head = _pack_head(
        KIND_CHUNK, kdf, salt, 0, datetime.now(UTC), bytes(_HASH_LEN)
    )
    return _encrypt(_gzip(plain), key, head)


def open_chunk(blob: bytes, *, key: bytes) -> bytes:
    peeked = peek_header(blob)
    if (
        peeked.kind != KIND_CHUNK
        or peeked.seq != 0
        or peeked.prev_hash != bytes(_HASH_LEN)
    ):
        raise VaultFormatError(_FORMAT_ERROR_MESSAGE)
    return _gunzip(_decrypt(blob, key))


def seal_small(plain: bytes, *, key: bytes, purpose: bytes) -> bytes:
    """短い値（端末の記録のトークン・パスキーで包んだ鍵）を封印する。nonce ＋暗号文＋タグ。

    purpose を認証つきデータにするので、別の用途の封印は開けない。
    """
    nonce = os.urandom(_NONCE_LEN)
    return nonce + AESGCM(key).encrypt(nonce, plain, purpose)


def open_small(blob: bytes, *, key: bytes, purpose: bytes) -> bytes:
    if len(blob) < _NONCE_LEN + _TAG_LEN:
        raise VaultError(_ERROR_MESSAGE)
    try:
        return AESGCM(key).decrypt(blob[:_NONCE_LEN], blob[_NONCE_LEN:], purpose)
    except (InvalidTag, ValueError):
        raise VaultError(_ERROR_MESSAGE) from None
