"""次の決算日の入力の画面（rotation の保有だけ。3c-6 設計 9-6 章）。

決算日は、会社が発表した日を自分で入れるだけ（推定は入れない）。
"""

from dataclasses import dataclass
from datetime import date

from src.storage.instruments_repo import StoredInstrument
from src.view import format as fmt
from src.view.inputs import input_path
from src.view.nav import FrameView, Tab


@dataclass(frozen=True)
class EarningsFormView:
    frame: FrameView
    action: str
    cancel_path: str
    value: str  # 欄の初期値（これからの決算日が入っているときだけ）
    settled_text: str | None  # 前に入れた決算日が過ぎているとき
    error_text: str | None  # 直前に送った値が日付として読めなかったとき（保存していない）


def build_earnings_form(
    stored: StoredInstrument, *, saved: date | None, today: date, error: str | None = None
) -> EarningsFormView:
    """`saved` は保存済みの最新の決算日。"""
    back = input_path(stored.ticker)
    ahead = saved is not None and saved >= today
    settled = None
    if saved is not None and not ahead:
        settled = f"{fmt.day_label(saved, today=today)}の決算は終わりました"
    return EarningsFormView(
        frame=FrameView(Tab.SETTINGS, stored.name, back_href=back, ticker=stored.ticker),
        action=f"/holdings/{stored.ticker}/earnings",
        cancel_path=back,
        value=saved.isoformat() if saved is not None and ahead else "",
        settled_text=settled,
        error_text=error,
    )
