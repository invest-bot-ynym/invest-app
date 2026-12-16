"""personal.db の暗号化・復号（鍵の導出と封印）。

合言葉から scrypt で鍵を導き、AES-256-GCM で封印する純粋な関数だけを持つ。
保存先（B2）やアプリへの組み込みはここでは扱わない。

ファイルの形:
    形式の版 1 バイト（=1）＋ salt 16 ＋ 通し番号 8（big endian）
    ＋ 保存の日時 8（UNIX ミリ秒、big endian）＋ nonce 12 ＋ 暗号文
先頭 33 バイト（版〜日時）は AAD に入れ、書き換えを認証タグで検出する。
平文は personal.db を gzip（level 6）したもの。

⚠ 合言葉と鍵はディスク・環境変数・ログ・例外の文言に出さない。
"""

import gzip
import os
import unicodedata
import zlib
from dataclasses import dataclass
from datetime import UTC, datetime

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

FORMAT_VERSION = 1

_SALT_LEN = 16
_COUNTER_LEN = 8
_SAVED_AT_LEN = 8
_NONCE_LEN = 12
_KEY_LEN = 32
# AAD に入れる先頭部分: 版 + salt + 通し番号 + 日時
_AAD_LEN = 1 + _SALT_LEN + _COUNTER_LEN + _SAVED_AT_LEN
_MIN_LEN = _AAD_LEN + _NONCE_LEN + 16  # 16 は GCM の認証タグ

_SCRYPT_N = 2**15
_SCRYPT_R = 8
_SCRYPT_P = 1
_GZIP_LEVEL = 6

_ERROR_MESSAGE = "復号できません"


class VaultError(Exception):
    """合言葉違い・改ざん・形式違いをまとめる例外。文言は固定で、合言葉を含めない。"""


@dataclass(frozen=True)
class VaultHeader:
    """封印ファイルの先頭に平文で載る情報（AAD で改ざんを検出する）。"""

    counter: int
    saved_at: datetime  # UTC aware。格納はミリ秒に丸める


def new_salt() -> bytes:
    return os.urandom(_SALT_LEN)


def derive_key(passphrase: str, salt: bytes, *, n: int = _SCRYPT_N) -> bytes:
    # 全角と半角など、見た目が同じ入力で別の鍵にならないよう NFKC にそろえる。
    # 前後の空白は合言葉の一部なので strip しない
    # n は scrypt の強さ。既定は今のまま（暗号文の形式と既定の強さは P2 で直す）。
    # 試験とブラウザの Worker が小さい値を渡せるようにするためだけの引数
    normalized = unicodedata.normalize("NFKC", passphrase)
    kdf = Scrypt(salt=salt, length=_KEY_LEN, n=n, r=_SCRYPT_R, p=_SCRYPT_P)
    return kdf.derive(normalized.encode("utf-8"))


def _pack_head(salt: bytes, header: VaultHeader) -> bytes:
    saved_at = header.saved_at
    if saved_at.tzinfo is None:
        raise ValueError("saved_at は UTC aware の datetime にしてください")
    if not 0 <= header.counter < 2**64:
        raise ValueError("通し番号は 0 以上 2^64 未満にしてください")
    millis = round(saved_at.timestamp() * 1000)
    return (
        bytes([FORMAT_VERSION])
        + salt
        + header.counter.to_bytes(_COUNTER_LEN, "big")
        + millis.to_bytes(_SAVED_AT_LEN, "big")
    )


def seal(db_bytes: bytes, *, key: bytes, salt: bytes, header: VaultHeader) -> bytes:
    if len(salt) != _SALT_LEN:
        raise ValueError("salt は 16 バイトにしてください")
    head = _pack_head(salt, header)
    nonce = os.urandom(_NONCE_LEN)
    plain = gzip.compress(db_bytes, compresslevel=_GZIP_LEVEL)
    return head + nonce + AESGCM(key).encrypt(nonce, plain, head)


def _check_length(blob: bytes) -> None:
    if len(blob) < _MIN_LEN:
        raise VaultError(_ERROR_MESSAGE) from None


def salt_of(blob: bytes) -> bytes:
    _check_length(blob)
    return blob[1 : 1 + _SALT_LEN]


def peek_head(blob: bytes) -> tuple[bytes, int] | None:
    """鍵なしでヘッダーの（salt, 通し番号）を読む。形式が読めなければ None。

    ⚠ 認証はしない（改ざんされた値かもしれない）。開けるかどうかの判定には使わず、
    「復号できなかった版が、復号できた最新の版より新しい可能性があるか」を調べる用にだけ使う。
    """
    if len(blob) < _MIN_LEN or blob[0] != FORMAT_VERSION:
        return None
    counter_start = 1 + _SALT_LEN
    counter = int.from_bytes(blob[counter_start : counter_start + _COUNTER_LEN], "big")
    return blob[1 : 1 + _SALT_LEN], counter


def open_sealed(blob: bytes, *, key: bytes) -> tuple[VaultHeader, bytes]:
    _check_length(blob)
    if blob[0] != FORMAT_VERSION:
        raise VaultError(_ERROR_MESSAGE) from None
    head = blob[:_AAD_LEN]
    nonce = blob[_AAD_LEN : _AAD_LEN + _NONCE_LEN]
    ciphertext = blob[_AAD_LEN + _NONCE_LEN :]
    try:
        plain = AESGCM(key).decrypt(nonce, ciphertext, head)
        db_bytes = gzip.decompress(plain)
    except (InvalidTag, ValueError, OSError, EOFError, zlib.error):
        # 元の例外は鍵や平文の断片を含みうるので、固定文言にして切り離す
        raise VaultError(_ERROR_MESSAGE) from None
    counter_start = 1 + _SALT_LEN
    counter = int.from_bytes(head[counter_start : counter_start + _COUNTER_LEN], "big")
    millis = int.from_bytes(head[counter_start + _COUNTER_LEN :], "big")
    try:
        saved_at = datetime.fromtimestamp(millis / 1000, tz=UTC)
    except (OverflowError, OSError, ValueError):
        # 認証は通っても日時が範囲外の blob は、他の壊れた版と同じ扱いにする
        raise VaultError(_ERROR_MESSAGE) from None
    return VaultHeader(counter=counter, saved_at=saved_at), db_bytes
