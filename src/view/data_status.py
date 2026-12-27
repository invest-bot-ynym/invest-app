"""公開データの状態の知らせ（設定とスクリーニングの上に出す。P3 計画 Task 10・判断 20・24）。

材料は `src/browser/market_entry.py` の `data_status`（JSON を辞書にしたもの）。文言は計画の表のとおり。
ブラウザの中でないとき・公開データをまだ置いていないときは何も出さない（今の「価格の最終取得」の表示のまま）。
DB もテンプレートも触らない純粋な組み立て（`build_data_status`）と、材料を取る薄い入口（`current_data_status`）に分ける。
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from src.browser.runtime import is_browser

SOURCE_TEXT = "財務データの出典: U.S. Securities and Exchange Commission（EDGAR）"
SOURCE_URL = "https://www.sec.gov/edgar"
_DASH = "—"


@dataclass(frozen=True)
class DataStatusView:
    """`_data_status.html` が描く値。`notices` は文言を完成させたもの（先頭の記号を含む）。"""

    notices: tuple[str, ...]
    prices_date_text: str  # 候補のデータの取引日
    sec_date_text: str  # 決算データの最終取り込み日
    quarantined_text: str  # 検疫中の件数


def _day(value: object) -> str:
    return str(value)[:10] if isinstance(value, str) and value else _DASH


def build_data_status(status: Mapping[str, Any]) -> DataStatusView:
    """`data_status` の値から、当てはまる知らせと 3 つの値を作る（表の順）。"""
    notices: list[str] = []
    source = status.get("overlay_source")
    error = status.get("overlay_error")
    overlay_day = _day(status.get("overlay_trade_date"))
    showing = f"（{overlay_day} の値を表示しています）" if source == "device" and overlay_day != _DASH else ""
    if status.get("stale_prices"):
        notices.append(f"! 候補のデータは {overlay_day} の取引日まで（毎日の更新が止まっているか、遅れています）")
    if status.get("stale_sec"):
        notices.append(
            f"! 決算データは {_day(status.get('sec_through'))} の提出分まで（毎日の更新が止まっているか、遅れています）"
        )
    if error == "auth":
        notices.append(f"? 候補のデータを読めていません（置き場③のトークンを確かめてください）{showing}")
    elif error == "unreachable" and source == "device":
        notices.append(f"? 候補のデータを更新できませんでした（{overlay_day} の値を表示しています）")
    elif error in ("format", "waiting"):
        notices.append(f"? 候補のデータを読めません（更新を待っています）{showing}")
    elif source == "none":
        # 上の 3 つのどれでもない（更新できず表示できる値も無い unreachable を含む）
        notices.append("? 候補のデータをまだ読めていません")
    if status.get("core_state") == "fallback":
        notices.append(f"! 公開データを更新できませんでした（{_day(status.get('built_at'))} の版で表示しています）")
    return DataStatusView(
        notices=tuple(notices),
        prices_date_text=overlay_day,
        sec_date_text=_day(status.get("sec_through")),
        quarantined_text=f"{int(status.get('quarantined') or 0)} 件",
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
    return f"! この銘柄の最新の決算は検査で止まっています（{form} {filed}）"
