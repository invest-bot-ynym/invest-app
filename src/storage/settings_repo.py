"""運用ルールの読み書き。cents との往復はこのモジュールと `src/domain/money.py` が担う。

Decimal → cents（保存時の切り捨て）は `src.domain.money.to_cents` に寄せてある
（`src/domain/rule_changes.py` の記録用変換と同じ関数を使うことで、丸め方向の
食い違いを防ぐ）。cents → Decimal（読み出し時の逆変換）はこのモジュールだけが行う。

updated_at は naive UTC で統一する（SQLite はタイムゾーンを保存しないため、
tz 付きのまま入れると読み戻しで比較が壊れる）。
"""

import re
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy.orm import Session

from src.domain.money import to_cents
from src.domain.rule_changes import settings_rule_changes
from src.domain.types import Settings
from src.storage.models import AppSettings
from src.storage.rule_changes_repo import add_rule_changes

_ROW_ID = 1
_CENTS = Decimal("100")


def load_settings(session: Session) -> Settings:
    """保存済みの運用ルールを返す。行が無ければ既定値（初回は書き込み不要）。"""
    row = session.get(AppSettings, _ROW_ID)
    if row is None:
        return Settings()
    return Settings(
        rotation_limit_per_holding=Decimal(row.rotation_limit_cents) / _CENTS,
        multibagger_limit_per_holding=Decimal(row.multibagger_limit_cents) / _CENTS,
        max_holdings=row.max_holdings,
        protection_ready_pct=row.protection_ready_pct,
        protection_active_pct=row.protection_active_pct,
        protection_trailing_pct=row.protection_trailing_pct,
        earnings_risk_days=row.earnings_risk_days,
    )


def save_settings(
    session: Session, settings: Settings, now: datetime | None = None
) -> None:
    """id=1 に upsert する。now はテストが時刻を差し込むための口。

    naive は UTC とみなす。上限が動いたら記録を積む（設計書 6-1）。
    """
    aware = now or datetime.now(UTC)
    if aware.tzinfo is None:
        # naive は UTC とみなす（ローカル時刻として再解釈しない）
        updated_at = aware
    else:
        updated_at = aware.astimezone(UTC).replace(tzinfo=None)
    # 書き換えるより前に旧値を読む。行が無ければ既定値が旧値になる
    # （load_settings が既定値を返すので、ユーザーは既定で運用していた）
    before = load_settings(session)
    rotation_cents = to_cents(settings.rotation_limit_per_holding)
    multibagger_cents = to_cents(settings.multibagger_limit_per_holding)
    row = session.get(AppSettings, _ROW_ID)
    if row is None:
        session.add(
            AppSettings(
                id=_ROW_ID,
                rotation_limit_cents=rotation_cents,
                multibagger_limit_cents=multibagger_cents,
                max_holdings=settings.max_holdings,
                protection_ready_pct=settings.protection_ready_pct,
                protection_active_pct=settings.protection_active_pct,
                protection_trailing_pct=settings.protection_trailing_pct,
                earnings_risk_days=settings.earnings_risk_days,
                updated_at=updated_at,
            )
        )
    else:
        row.rotation_limit_cents = rotation_cents
        row.multibagger_limit_cents = multibagger_cents
        row.max_holdings = settings.max_holdings
        row.protection_ready_pct = settings.protection_ready_pct
        row.protection_active_pct = settings.protection_active_pct
        row.protection_trailing_pct = settings.protection_trailing_pct
        row.earnings_risk_days = settings.earnings_risk_days
        row.updated_at = updated_at
    add_rule_changes(
        session,
        settings_rule_changes(before, settings),
        occurred_at=updated_at,
    )
    session.commit()


# Twelve Data の API キーに使える文字（英数字と `-`・`_`）と長さ
_API_KEY_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,128}")


def price_api_key(session: Session) -> str:
    """保存済みの Twelve Data の API キー。無ければ空文字。

    ⚠ `load_settings`（Settings の値）にも、ブラウザの書き込みのハッシュ
    （`src/browser/operations.py`）にも入れない。このキーを読むのはこの関数だけ（P3 判断 13）。
    """
    row = session.get(AppSettings, _ROW_ID)
    if row is None or row.twelve_data_api_key is None:
        return ""
    return row.twelve_data_api_key


def set_price_api_key(session: Session, key: str, now: datetime | None = None) -> None:
    """Twelve Data の API キーを保存する。前後の空白は除く。空文字なら消す。

    英数字と `-`・`_` の 1〜128 文字でなければ ValueError（キーの値はメッセージに入れない）。
    運用ルールの行（id=1）が無ければ、既定の運用ルールで作ってからキーを入れる。
    ルールの変更ではないので、`rule_changes` には記録しない。
    """
    cleaned = key.strip()
    if cleaned and _API_KEY_PATTERN.fullmatch(cleaned) is None:
        raise ValueError("API キーは英数字と - _ の 1〜128 文字にしてください")
    value = cleaned or None
    row = session.get(AppSettings, _ROW_ID)
    if row is None:
        if value is None:
            return  # 消す対象が無い
        defaults = Settings()
        aware = now or datetime.now(UTC)
        stamp = aware if aware.tzinfo is None else aware.astimezone(UTC).replace(tzinfo=None)
        session.add(
            AppSettings(
                id=_ROW_ID,
                rotation_limit_cents=to_cents(defaults.rotation_limit_per_holding),
                multibagger_limit_cents=to_cents(defaults.multibagger_limit_per_holding),
                max_holdings=defaults.max_holdings,
                protection_ready_pct=defaults.protection_ready_pct,
                protection_active_pct=defaults.protection_active_pct,
                protection_trailing_pct=defaults.protection_trailing_pct,
                earnings_risk_days=defaults.earnings_risk_days,
                updated_at=stamp,
                twelve_data_api_key=value,
            )
        )
    else:
        row.twelve_data_api_key = value
    session.commit()
