"""FSDS の `accepted`（受理日時）を ET から naive UTC へ変換する。

設計書 `docs/specs/2026-09-19-fsds-import-design.md` 5節を参照。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

# 丸め精度。⚠ 定数は1箇所だけに置く（設計書 5-2節）
ACCEPTED_ROUNDING = timedelta(seconds=30)

_EASTERN = ZoneInfo("America/New_York")

# sub.txt.accepted の実際の形式（例: "2025-03-20 16:30:00.0"）。設計書 3-3節。
_ACCEPTED_FORMAT = "%Y-%m-%d %H:%M:%S.%f"


def parse_accepted_et(text: str) -> datetime | None:
    """`sub.txt.accepted`（`America/New_York` のローカル時刻・naive）を
    naive UTC へ変換する。解析できなければ `None`。

    ⚠ `timedelta(hours=4)` / `-5` の決め打ちを書かない（設計書 5-2節）。
    `zoneinfo.ZoneInfo("America/New_York")` を付けてから UTC へ変換し、
    `tzinfo` を外す。
    ⚠ `src/market/submissions_import.py:_to_naive_utc` を通さない
    （あの関数は naive を意図的に拒否するので全件 None になる）。
    """
    text = text.strip()
    if not text:
        return None
    try:
        naive_et = datetime.strptime(text, _ACCEPTED_FORMAT)
    except ValueError:
        return None

    # ⚠ 夏時間の境界を `fold` の既定（0）任せにしない（2026-09-21 の
    # Full Review で指摘・実測で確認）。`replace(tzinfo=...)` は
    # **存在しない時刻**も**曖昧な時刻**も黙って受けるので、可用時刻が
    # 最大1時間ずれ、Point-in-time 判定が早すぎたり遅すぎたりする。
    early = naive_et.replace(tzinfo=_EASTERN, fold=0)
    late = naive_et.replace(tzinfo=_EASTERN, fold=1)

    if early.utcoffset() != late.utcoffset():
        # 夏時間**開始**のギャップか、**終了**の曖昧な時刻。
        # 往復して元の壁時計へ戻らなければ、その時刻は存在しない。
        roundtrip = early.astimezone(timezone.utc).astimezone(_EASTERN)
        if roundtrip.replace(tzinfo=None) != naive_et:
            # ⚠ 存在しない時刻は破損データとして1行を捨てる（設計書 5-1節の
            # 「バッチ全体を落とさない。行単位で捨てる」）。⚠ 推測で寄せない
            return None
        # 曖昧な時刻は**遅いほう**（標準時側）を採る。⚠ 早いほうを採ると
        # 可用時刻が1時間早まり、まだ公開されていない値を使う先読みになる
        # （設計書 5-2節が丸めについて要求しているのと同じ保守側の寄せ方）
        #
        # ⚠ `max(early, late)` では選べない。**同じ `tzinfo` を持つ aware
        # datetime 同士を、Python は壁時計で比較して `fold` を無視する**
        # （intra-zone comparison の規則）。壁時計が同一なので両者は等しくなり、
        # `max` は第1引数をそのまま返す。UTC へ変換してから比べる
        return max(
            early.astimezone(timezone.utc), late.astimezone(timezone.utc)
        ).replace(tzinfo=None)
    chosen = early

    return chosen.astimezone(timezone.utc).replace(tzinfo=None)


def available_at(accepted: datetime) -> datetime:
    """Point-in-time 判定に使う可用時刻。

    `accepted` は分への四捨五入なので、実際の受理は `accepted ± 30秒` にある。
    ⚠ 保守側へ寄せて `accepted + 30秒` を返す（設計書 5-2節）。
    ⚠ 保存する値は丸めたまま。可用時刻は判定のときに導出する。
    """
    return accepted + ACCEPTED_ROUNDING


def is_available(accepted: datetime, *, as_of: datetime) -> bool:
    """`as_of` の時点で、この受理日時の行を Point-in-time 判定に使ってよいか。

    `available_at(accepted) <= as_of` で判定する（設計書 5-2節）。
    ⚠ `accepted <= as_of` は書かない。丸めの保守側寄せ（`accepted + 30秒`）を
    経由しない判定は、丸め誤差の分だけ早期に採用してしまう。
    `accepted` / `as_of` はどちらも naive UTC を前提とする。
    """
    if accepted.tzinfo is not None or as_of.tzinfo is not None:
        raise ValueError("accepted と as_of は naive UTC にしてください")
    return available_at(accepted) <= as_of
