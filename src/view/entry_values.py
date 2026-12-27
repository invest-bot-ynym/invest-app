"""持っている銘柄の「買った日」「1 株の買値」「買値からの %」の表示値。

ホームのカードと保有の一覧が同じ値を出すので、ここに1つだけ置く。
数値の文字列化は `src.view.format`、記号と色は `src.view.badge` を通す。
色だけで状態を示さない（記号を併記する。`CLAUDE.md`）。
"""

from decimal import ROUND_HALF_UP, Decimal

from src.analysis.segments import Segment
from src.domain.entry import holding_pct_from_entry
from src.domain.types import EntryPriceSource, Holding
from src.view import format as fmt
from src.view.badge import Status, StatusBadge, missing_amount_view
from src.view.sections import RowValueView

# 買値の「参考」の印。約定（実際に買った値段）でない買値に付ける
REFERENCE_MARK = "（参考）"

ENTRY_DATE_MISSING_NOTE = "買った日を入れてください"


def _plain(text: str, *, emphasized: bool = False) -> RowValueView:
    return RowValueView(
        text=text,
        color_token="text-primary",
        screen_reader_label=text,
        emphasized=emphasized,
    )


def _from_badge(badge: StatusBadge) -> RowValueView:
    return RowValueView(
        text=badge.text,
        color_token=badge.color_token,
        screen_reader_label=badge.screen_reader_label,
        emphasized=False,
    )


ENTRY_DATE_SHORT_MISSING = "未入力"


def entry_date_value(
    holding: Holding, *, short_missing: bool = False, labeled: bool = True
) -> RowValueView:
    """買った日。空なら入力を促す文言を、記号つきで出す。

    `short_missing` は一覧の行用（狭い幅で銘柄名を押しつぶさない短い「未入力」）。
    長い文言はホームのカードと不足の一覧だけに残す。`labeled` を偽にすると、
    「買った日」の語を付けない（詳細は行の左に見出しがあるため）。
    """
    prefix = "買った日 " if labeled else ""
    if holding.entry_date is None:
        if short_missing:
            badge = StatusBadge(Status.MISSING, ENTRY_DATE_SHORT_MISSING)
            view = _from_badge(badge)
            if labeled:
                view = RowValueView(
                    text=f"{prefix}{view.text}",
                    color_token=view.color_token,
                    screen_reader_label=f"買った日、{view.screen_reader_label}",
                )
            return view
        return _from_badge(StatusBadge(Status.MISSING, ENTRY_DATE_MISSING_NOTE))
    return _plain(f"{prefix}{fmt.ymd(holding.entry_date)}")


def entry_price_value(holding: Holding, *, labeled: bool = True) -> RowValueView:
    """1 株の買値。出どころが約定でなければ「参考」の印を付ける。"""
    if holding.entry_price is None:
        # 乗換戦略は買値が判定の入力なので欠けとして出す。ほかの枠は任意
        if holding.segment is Segment.ROTATION:
            return _from_badge(StatusBadge(Status.MISSING, "買値未入力"))
        return _from_badge(StatusBadge(Status.UNCHANGED, "買値なし"))
    text = f"{'買値 ' if labeled else ''}{fmt.unit_price(holding.entry_price)}"
    if holding.entry_price_source is not EntryPriceSource.FILL:
        text += REFERENCE_MARK
    return _plain(text)


def detail_entry_rows(holding: Holding) -> tuple[tuple[str, RowValueView], ...]:
    """保有の詳細に出す 3 行（見出しと値）。一覧と同じ値の作り方を使う。"""
    return (
        ("買った日", entry_date_value(holding, short_missing=True, labeled=False)),
        ("1株の買値", entry_price_value(holding, labeled=False)),
        ("買値から", pct_from_entry_value(holding)),
    )


def pct_from_entry_value(holding: Holding, *, emphasized: bool = False) -> RowValueView:
    """買値からの %。株価か買値が無ければ「データ不足」。"""
    pct = holding_pct_from_entry(holding)
    if pct is None:
        view = missing_amount_view()
        return RowValueView(
            text=view.text,
            color_token=view.color_token,
            screen_reader_label=view.screen_reader_label,
            emphasized=False,
        )
    # 表示の丸め（小数第1位）と同じ値で向きを決める。「+0.0%」に ▲ を付けない
    rounded = pct.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    if rounded > 0:
        status = Status.IMPROVED
    elif rounded < 0:
        status = Status.WORSENED
    else:
        status = Status.UNCHANGED
    text_badge = StatusBadge(status, fmt.signed_percent(pct))
    reading_badge = StatusBadge(status, fmt.percent_reading(pct))
    return RowValueView(
        text=text_badge.text,
        color_token=text_badge.color_token,
        screen_reader_label=reading_badge.screen_reader_label,
        emphasized=emphasized,
    )
