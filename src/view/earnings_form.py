"""保有詳細の決算日の入力フォーム（乗換戦略の保有だけ。3c-6 設計 9-6 章）。"""

from dataclasses import dataclass
from datetime import date

from src.view import format as fmt


@dataclass(frozen=True)
class EarningsFormView:
    """決算日の入力フォーム。

    `latest_text` は保存済みの決算日（`earnings_dates` の最新行）があるときだけ。
    `settled_text` はその日付が `as_of` より前（＝決算が済んでいる）ときだけ。
    `error_text` は直前の POST が日付として読めなかったときだけ（保存はしていない）。
    """

    action: str
    latest_text: str | None
    settled_text: str | None
    error_text: str | None


def build_earnings_form(
    ticker: str, *, saved: date | None, as_of: date, error: str | None = None
) -> EarningsFormView:
    """`saved` は保存済みの最新の決算日（これから入力する値ではない）。`as_of` は足が確定しているはずの取引日。"""
    latest_text: str | None = None
    settled_text: str | None = None
    if saved is not None:
        latest_text = f"入力済み: {fmt.ymd(saved)}"
        if saved < as_of:
            settled_text = "決算済み（次回決算日として使わない）"
    return EarningsFormView(
        action=f"/holdings/{ticker}/earnings",
        latest_text=latest_text,
        settled_text=settled_text,
        error_text=error,
    )
