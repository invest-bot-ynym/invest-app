"""公開データの状態の知らせ（設定とスクリーニングの上に出す。P3 計画 Task 10・判断 20・24）。

材料は `src/browser/market_entry.py` の `data_status`（JSON を辞書にしたもの）。文言は計画の表のとおり。
ブラウザの中でないとき・公開データをまだ置いていないときは何も出さない（今の「価格の最終取得」の表示のまま）。
DB もテンプレートも触らない純粋な組み立て（`build_data_status`）と、材料を取る薄い入口（`current_data_status`）に分ける。
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

from src.browser.runtime import is_browser
from src.domain.clock import today_jst
from src.view import format as fmt

SOURCE_TEXT = "財務データの出典: U.S. Securities and Exchange Commission（EDGAR）"
SOURCE_URL = "https://www.sec.gov/edgar"
_DASH = "—"


@dataclass(frozen=True)
class DataStatusView:
    """知らせ（`_data_status.html`）と、設定の主役の区画が読む値。`notices` は文言を完成させたもの（先頭の記号を含む）。"""

    notices: tuple[str, ...]
    prices_day: date | None = None  # 候補のデータの取引日
    sec_day: date | None = None  # 決算データの最終取り込み日
    quarantined: int = 0  # 検疫中の件数
    old_prices: bool = False  # 候補のデータの更新が遅れている
    old_sec: bool = False  # 決算データ（公開データ）の更新が遅れているか、前の版のまま
    unread: bool = False  # 候補のデータを読めていないか、更新できていない


def _date(value: object) -> date | None:
    try:
        return date.fromisoformat(value[:10]) if isinstance(value, str) else None
    except ValueError:
        return None


def build_data_status(status: Mapping[str, Any], *, today: date | None = None) -> DataStatusView:
    """`data_status` の値から、当てはまる知らせと 3 つの値を作る（表の順）。`today` は、年を付けるかを決める日。"""
    now = today or today_jst()

    def text(day: date | None) -> str:
        return _DASH if day is None else fmt.short_day(day, today=now)

    notices: list[str] = []
    source = status.get("overlay_source")
    error = status.get("overlay_error")
    prices_day = _date(status.get("overlay_trade_date"))
    sec_day = _date(status.get("sec_through"))
    overlay_day = text(prices_day)
    showing = f"（{overlay_day}の値を表示しています）" if source == "device" and prices_day else ""
    if status.get("stale_prices"):
        notices.append(f"! 候補のデータは{overlay_day}の取引日まで（毎日の更新が止まっているか、遅れています）")
    if status.get("old_rules"):
        notices.append("! rotation と multibagger の候補は、前の決まりで選んだものです（次の毎日の更新で、今の決まりに替わります）")
    if status.get("stale_sec"):
        notices.append(f"! 決算データは{text(sec_day)}の提出分まで（毎日の更新が止まっているか、遅れています）")
    if error == "auth":
        notices.append(f"? 候補のデータを読めていません（候補の株価の置き場のトークンを確かめてください）{showing}")
    elif error == "unreachable" and source == "device":
        notices.append(f"? 候補のデータを更新できませんでした（{overlay_day}の値を表示しています）")
    elif error in ("format", "waiting"):
        notices.append(f"? 候補のデータを読めません（更新を待っています）{showing}")
    elif source == "none":
        # 上の 3 つのどれでもない（更新できず表示できる値も無い unreachable を含む）
        notices.append("? 候補のデータをまだ読めていません")
    fallback = status.get("core_state") == "fallback"
    if fallback:
        built = text(_date(status.get("built_at")))
        notices.append(f"! 公開データを更新できませんでした（{built}に作ったものを表示しています）")
    return DataStatusView(
        notices=tuple(notices),
        prices_day=prices_day,
        sec_day=sec_day,
        quarantined=int(status.get("quarantined") or 0),
        old_prices=bool(status.get("stale_prices")),
        old_sec=bool(status.get("stale_sec")) or fallback,
        unread=any(notice.startswith("? ") for notice in notices),
    )


def current_data_status() -> DataStatusView | None:
    """テンプレートが呼ぶ入口。ブラウザの中で、公開データを置いてあるときだけ値を返す（それ以外は None）。"""
    if not is_browser():
        return None
    import json

    from src.browser import market_entry

    try:
        raw = market_entry.data_status(datetime.now(UTC).isoformat())
        return build_data_status(json.loads(raw))
    except market_entry.PublicDataError:
        return None


def quarantine_notice(cik: int | None) -> str | None:
    """銘柄の詳細の知らせ。その銘柄の最新の提出が検疫中のときだけ（ブラウザの中で、公開データがあるとき）。"""
    if cik is None or not is_browser():
        return None
    from src.browser import market_entry

    latest = market_entry.latest_quarantined(cik)
    if latest is None:
        return None
    form, filed = latest
    day = _date(filed)
    shown = "" if day is None else f"・{fmt.short_day(day, today=today_jst())}提出"
    return f"! この銘柄の最新の決算は検査で止まっています（{form}{shown}）"
