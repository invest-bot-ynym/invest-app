"""その日の設定値を、運用ルールの変更の記録からさかのぼって戻す（作り直し② B 部 判断 12）。

DB もネットワークも触らない純粋な関数。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import fields, replace
from datetime import date, datetime, time, timedelta
from typing import TYPE_CHECKING, Any

from src.domain.types import Settings
from src.market.us_market_time import new_york_offset_hours

if TYPE_CHECKING:  # 型だけ。domain は storage に依存しない
    from src.storage.rule_changes_repo import StoredRuleChange

_CLOSE = time(16, 30)
_SETTING_NAMES = frozenset(item.name for item in fields(Settings))


def close_of(day: date) -> datetime:
    """`day` の取引の引け（米国東部 16:30）を naive UTC で返す。"""
    local = datetime.combine(day, _CLOSE)
    # 夏時間の切り替えは現地の 2 時なので、引けの時刻の差は日付だけで決まる
    offset = new_york_offset_hours(local + timedelta(hours=5))
    return local - timedelta(hours=offset)


def _parse(text: str | None, like: int | bool) -> int | bool:
    """記録の文字列を、今の値 `like` と同じ型にする。読めなければ ValueError。"""
    if text is None:
        raise ValueError("記録に値が無い")
    if isinstance(like, bool):
        if text not in ("true", "false"):
            raise ValueError("記録の値が true・false でない")
        return text == "true"
    return int(text)


def settings_as_of(
    current: Settings, changes: Sequence[StoredRuleChange], *, at: datetime
) -> tuple[Settings, bool]:
    """`at`（naive UTC）の時点の設定値と、戻せたかを返す。戻せなければ `(current, False)`。

    `at` より後の変更を、新しい順に今の値から戻していく。`Settings` に無い項目（昔の名前）と、
    銘柄の変更の行は飛ばす。
    """
    values = current
    later = sorted(
        (c for c in changes if c.occurred_at > at), key=lambda c: c.occurred_at, reverse=True
    )
    for change in later:
        name = change.field.value
        if name not in _SETTING_NAMES or change.instrument_id is not None or change.symbol is not None:
            continue
        value = getattr(values, name)
        try:
            # 記録の後の値が今たどっている値と違えば、記録に抜けがある
            if _parse(change.new_value, value) != value:
                return current, False
            old: dict[str, Any] = {name: _parse(change.old_value, value)}
            values = replace(values, **old)
        except ValueError:  # 読めない値・範囲の外の値
            return current, False
    return values, True
