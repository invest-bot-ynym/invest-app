"""ものさし（値が、基準のどちら側に、どれだけあるか）と 2 本の比べの、表示用の値。

形は `docs/design/2026-12-25-p4-parts.md` の 2-1、マクロは `templates/macros/parts.html`。
名前と基準の文には助詞を入れない（2026-12-25 ynym）。基準の値は `src/analysis/candidates.py` の定数を使い、
ここには書かない。基準の無い値は、良し悪しを見せず、名前と値だけにする。
"""

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from fractions import Fraction

from src.analysis.candidates import (
    MAX_OVER_5_DAYS,
    MAX_OVER_21_DAYS,
    MAX_OVER_SMA,
    MAX_PEAK_5_DAYS,
    MAX_PEAK_21_DAYS,
    MAX_RISE_FROM_LOW,
    MAX_SHARE_INCREASE,
    MIN_DISTANCE_FROM_HIGH,
    MIN_FCF_COVERAGE,
    MIN_GROSS_PROFIT_TO_ASSETS,
    MIN_STREAK_YEARS,
    MULTIBAGGER_MAX_SHARE_INCREASE,
    MULTIBAGGER_MIN_REVENUE_GROWTH,
    PricePosition,
)
from src.analysis.segments import Segment
from src.domain.labels import streak_text
from src.market.holding_materials import CompanyValues, HoldingMaterials, PriceValues
from src.view import format as fmt
from src.view.material_rows import percent_text, times_text

MISSING = "データ不足"
_ZERO = Fraction(0)


class ScaleState(StrEnum):
    OK = "ok"
    BAD = "bad"
    UNKNOWN = "unknown"  # 値が無い
    PLAIN = "plain"  # 基準が無い


@dataclass(frozen=True)
class ScaleView:
    name: str
    value: str
    state: ScaleState = ScaleState.PLAIN
    note: str = ""
    at: int | None = None  # 値の位置（0〜100）
    base_at: int | None = None  # 基準の位置。None なら管を描かない
    base_text: str = ""
    is_words: bool = False  # 値が数字でなく語（黒字・増加 など）


@dataclass(frozen=True)
class PairRowView:
    name: str
    value: str
    at: int | None  # 棒の長さ（0〜100）。None なら棒を描かない
    is_now: bool = False


def position(value: Fraction, low: Fraction, high: Fraction) -> int:
    """`low`〜`high` の中の位置（0〜100）。はみ出す値は端で止める。"""
    if high <= low:
        raise ValueError(f"ものさしの端が逆: {low}〜{high}")
    inside = min(max(value, low), high)
    return round((inside - low) / (high - low) * 100)


class Side(StrEnum):
    """基準の、どちら側が良いか。"""

    AT_LEAST = "以上"
    AT_MOST = "以内"
    ABOVE = "超"
    BELOW = "未満"


def is_good(value: Fraction, base: Fraction, side: Side) -> bool:
    if side is Side.AT_LEAST:
        return value >= base
    if side is Side.AT_MOST:
        return value <= base
    return value > base if side is Side.ABOVE else value < base


def scale(
    name: str,
    value: Fraction | None,
    text: str,
    *,
    base: Fraction,
    base_name: str,
    side: Side,
    low: Fraction,
    high: Fraction,
    note: str = "",
) -> ScaleView:
    """基準のある値。`base_name` は基準の値の文（「10%」「5 年」）。"""
    base_text = f"基準 {base_name}{side}"
    base_at = position(base, low, high)
    if value is None:
        return ScaleView(name, MISSING, ScaleState.UNKNOWN, note, None, base_at, base_text, True)
    state = ScaleState.OK if is_good(value, base, side) else ScaleState.BAD
    return ScaleView(name, text, state, note, position(value, low, high), base_at, base_text)


def plain(name: str, text: str | None, *, note: str = "", is_words: bool = False) -> ScaleView:
    """基準の無い値。"""
    if text is None:
        return ScaleView(name, MISSING, ScaleState.UNKNOWN, note, is_words=True)
    return ScaleView(name, text, note=note, is_words=is_words)


def bars(rows: Sequence[tuple[str, Fraction | None, str, bool]]) -> tuple[PairRowView, ...]:
    """(名前, 値, 値の文, 今の側か) の列を、いちばん大きい値を 100 とする棒にする。

    0 以下の値は長さで比べられないので、棒を描かず、値だけにする。
    """
    most = max((value for _, value, _, _ in rows if value is not None), default=_ZERO)
    return tuple(
        PairRowView(
            name,
            text,
            None if value is None or value <= 0 or most <= 0 else max(2, position(value, _ZERO, most)),
            is_now,
        )
        for name, value, text, is_now in rows
    )


# --- 材料 -------------------------------------------------------------------


def _pct(value: Fraction) -> str:
    """基準の文の %。"""
    sign = fmt.MINUS if value < 0 else ""
    return f"{sign}{abs(int(value * 100))}%"


def _signed(
    name: str,
    value: Fraction | None,
    *,
    base: Fraction,
    side: Side,
    span: tuple[int, int],
    note: str,
    text: str | None = None,
) -> ScaleView:
    """増減を表す % のものさし。`span` は左右の端の %。`text` は、値の文を小数 1 桁の % にしないとき。"""
    shown = _pct(base) if base <= 0 else f"+{_pct(base)}"
    return scale(
        name,
        value,
        percent_text(value, signed=True) if text is None else text,
        base=base,
        base_name=shown,
        side=side,
        low=Fraction(span[0], 100),
        high=Fraction(span[1], 100),
        note=note,
    )


def _from_high(value: Fraction | None, text: str | None = None) -> ScaleView:
    return _signed(
        "高値比",
        value,
        base=MIN_DISTANCE_FROM_HIGH,
        side=Side.AT_LEAST,
        span=(-40, 0),
        note="直近 1 年",
        text=text,
    )


def _from_low(value: Fraction | None, text: str | None = None) -> ScaleView:
    return _signed(
        "安値比",
        value,
        base=MAX_RISE_FROM_LOW,
        side=Side.AT_MOST,
        span=(0, 180),
        note="直近 1 年",
        text=text,
    )


def signed_whole_percent(value: int) -> str:
    """1% 刻みの整数の、符号つきの文。"""
    if value == 0:
        return "0%"
    sign = fmt.MINUS if value < 0 else "+"
    return f"{sign}{abs(value)}%"


def position_scales(found: PricePosition, *, has_lines: bool) -> tuple[ScaleView, ...]:
    """候補の株価の位置。基準の線があるのは rotation だけ（`has_lines`）で、ほかの枠では名前と値だけにする。"""
    rows = []
    for name, value, draw in (
        ("安値比", found.from_low, _from_low),
        ("高値比", found.from_high, _from_high),
    ):
        if value is None:
            continue
        text = signed_whole_percent(value)
        rows.append(
            draw(Fraction(value, 100), text) if has_lines else plain(name, text, note="直近 1 年")
        )
    if found.daily_move is not None:
        move = percent_text(Fraction(found.daily_move, 1000))
        rows.append(plain("1 日の値動き", move, note="20 日平均"))
    return tuple(rows)


def price_scales(price: PriceValues) -> tuple[ScaleView, ...]:
    return (
        _from_high(price.distance_from_high),
        _signed(
            "対 S&P 500", price.excess_return, base=_ZERO, side=Side.ABOVE, span=(-30, 30), note="半年"
        ),
        _signed(
            "50 日平均比",
            price.above_average,
            base=MAX_OVER_SMA,
            side=Side.AT_MOST,
            span=(-25, 50),
            note="株価",
        ),
        _signed(
            "1 か月上昇率",
            price.month_return,
            base=MAX_OVER_21_DAYS,
            side=Side.AT_MOST,
            span=(-30, 60),
            note="21 取引日",
        ),
        _signed(
            "1 週間上昇率",
            price.week_return,
            base=MAX_OVER_5_DAYS,
            side=Side.AT_MOST,
            span=(-20, 30),
            note="5 取引日",
        ),
        _signed(
            "最大 1 か月上昇",
            price.month_peak,
            base=MAX_PEAK_21_DAYS,
            side=Side.AT_MOST,
            span=(0, 80),
            note="過去半年",
        ),
        _signed(
            "最大 1 週間上昇",
            price.week_peak,
            base=MAX_PEAK_5_DAYS,
            side=Side.AT_MOST,
            span=(0, 50),
            note="過去半年",
        ),
        _from_low(price.rise_from_low),
    )


def growth_scales(
    company: CompanyValues, segment: Segment, *, is_undecided: bool = False
) -> tuple[ScaleView, ...]:
    """`is_undecided` は、枠の決まっていない銘柄。売上は、multibagger の線ではなくプラスかどうかで見せる。"""
    multibagger = segment is Segment.MULTIBAGGER
    fast = multibagger and not is_undecided
    share_limit = MULTIBAGGER_MAX_SHARE_INCREASE if multibagger else MAX_SHARE_INCREASE
    rows = [
        _signed(
            "売上成長率",
            company.revenue_growth,
            base=MULTIBAGGER_MIN_REVENUE_GROWTH if fast else _ZERO,
            side=Side.AT_LEAST if fast else Side.ABOVE,
            span=(-50, 50),
            note="前年同期比",
        ),
        _signed(
            "粗利益成長率",
            company.gross_profit_growth,
            base=_ZERO,
            side=Side.ABOVE,
            span=(-50, 50),
            note="前年同期比",
        ),
        scale(
            "粗利益／総資産",
            company.gross_profit_to_assets,
            percent_text(company.gross_profit_to_assets),
            base=MIN_GROSS_PROFIT_TO_ASSETS,
            base_name=_pct(MIN_GROSS_PROFIT_TO_ASSETS),
            side=Side.AT_LEAST,
            low=_ZERO,
            high=Fraction(1, 2),
            note="稼ぐ力",
        ),
        _signed(
            "株式数増減",
            company.share_change,
            base=share_limit,
            side=Side.AT_MOST,
            span=(-10, 20),
            note="1 年",
        ),
    ]
    if multibagger:
        rows += [
            _signed(
                "資産−利益 成長差",
                company.asset_profit_gap,
                base=_ZERO,
                side=Side.BELOW,
                span=(-30, 30),
                note="前年比",
            ),
            plain("粗利益率", _percent_or_none(company.gross_margin), note="売上比"),
        ]
    return tuple(rows)


def _percent_or_none(value: Fraction | None) -> str | None:
    return None if value is None else percent_text(value)


def _choice(value: bool | None, when_true: str, when_false: str) -> str | None:
    if value is None:
        return None
    return when_true if value else when_false


def _loss(value: bool | None) -> ScaleView:
    text = _choice(value, "赤字", "黒字")
    if text is None:
        return plain("純利益", None, note="直近 1 年")
    state = ScaleState.BAD if value else ScaleState.OK
    return ScaleView("純利益", text, state, "直近 1 年", is_words=True)


def dividend_scales(company: CompanyValues, *, with_yield: bool = True) -> tuple[ScaleView, ...]:
    """core の材料。営業現金と負債は、過去のデータで外れが多く合図にしていないので、良し悪しを付けない。"""
    streak = company.dividend_streak_years
    rows = [
        scale(
            "連続増配",
            None if streak is None else Fraction(streak),
            "" if streak is None else streak_text(streak),
            base=Fraction(MIN_STREAK_YEARS),
            base_name=f"{MIN_STREAK_YEARS} 年",
            side=Side.AT_LEAST,
            low=_ZERO,
            high=Fraction(15),
        ),
        scale(
            "現金／配当",
            company.fcf_coverage,
            "" if company.fcf_coverage is None else times_text(company.fcf_coverage),
            base=MIN_FCF_COVERAGE,
            base_name="1 倍",
            side=Side.AT_LEAST,
            low=_ZERO,
            high=Fraction(4),
            note="稼いだ現金",
        ),
        _loss(company.is_loss),
        plain("配当性向", _percent_or_none(company.payout_ratio), note="利益比"),
        plain("営業現金", _choice(company.operating_cf_falling, "減少", "減少なし"), note="前年度比", is_words=True),
        plain("負債", _choice(company.debt_rising, "増加", "増加なし"), note="前年度比", is_words=True),
    ]
    if with_yield:
        rows.append(plain("配当利回り", _percent_or_none(company.dividend_yield), note="直近 1 年"))
    return tuple(rows)


def company_scales(
    materials: HoldingMaterials, registered: Segment | None = None
) -> tuple[ScaleView, ...]:
    """持っていない銘柄の会社の材料。どの枠でも全部の値を並べ、株価の要る値（配当利回り）は入れない。

    売上の線は、multibagger の候補に登録してあるときだけ multibagger の決まりにする。
    """
    if materials.is_etf:
        return ()
    undecided = registered is not Segment.MULTIBAGGER
    return (
        *growth_scales(materials.company, Segment.MULTIBAGGER, is_undecided=undecided),
        *dividend_scales(materials.company, with_yield=False),
    )
