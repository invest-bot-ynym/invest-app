"""材料の表の行（作り直し② B 部 Task 11。設計 4 章）。

銘柄の詳細と AI に渡す事実が同じ行を使う。式と書き方を 2 か所に持たない。
"""

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction

from src.analysis.segments import Segment
from src.domain.labels import streak_text
from src.market.holding_materials import HoldingMaterials
from src.market.us_market_time import to_new_york
from src.view import format as fmt

MISSING = "? データ不足"
ETF_NO_COMPANY = "ETF には会社の材料を当てません"
CORE_PRECURSOR_NOTE = "減配の予兆は、過去のデータで外れが多かったので、合図にしていません"
_YIELD_NAME = "配当の利回り"


@dataclass(frozen=True)
class MaterialRow:
    name: str
    value: str
    note: str  # 20 字ほどの説明


def _decimal(value: Fraction) -> Decimal:
    return Decimal(value.numerator) / Decimal(value.denominator)


def percent_text(value: Fraction | None, *, signed: bool = False) -> str:
    """小数第 1 位までの %。`signed` は増減を表す値（+ も付ける）。"""
    if value is None:
        return MISSING
    number = _decimal(value * 100)
    return fmt.signed_percent(number) if signed else fmt.percent(number)


def _times(value: Fraction | None) -> str:
    if value is None:
        return MISSING
    amount = _decimal(value).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    sign = fmt.MINUS if amount < 0 else ""
    return f"{sign}{abs(amount)} 倍"


def _choice(value: bool | None, when_true: str, when_false: str) -> str:
    if value is None:
        return MISSING
    return when_true if value else when_false


def _price_rows(materials: HoldingMaterials) -> list[MaterialRow]:
    price = materials.price
    return [
        MaterialRow(
            "高値からの距離",
            percent_text(price.distance_from_high, signed=True),
            "直近 1 年の高値と今の終値の差",
        ),
        MaterialRow(
            "指数に対する上昇率",
            percent_text(price.excess_return, signed=True),
            "半年の伸びを S&P 500 と比べた差",
        ),
        MaterialRow(
            "上がりすぎ（50 日平均との差）",
            percent_text(price.above_average, signed=True),
            "50 日の平均の値段からの離れ方",
        ),
        MaterialRow(
            "上がりすぎ（直近 21 取引日）",
            percent_text(price.month_return, signed=True),
            "この 1 か月ほどで上がった割合",
        ),
    ]


def _growth_rows(materials: HoldingMaterials, segment: Segment) -> list[MaterialRow]:
    company = materials.company
    rows = [
        MaterialRow(
            "売上の伸び",
            percent_text(company.revenue_growth, signed=True),
            "前の年の同じ四半期との比べ",
        ),
        MaterialRow(
            "粗利益の伸び",
            percent_text(company.gross_profit_growth, signed=True),
            "粗利益を前の年の同じ四半期と比較",
        ),
        MaterialRow(
            "総資産に対する粗利益",
            percent_text(company.gross_profit_to_assets),
            "持っている資産で稼ぐ力",
        ),
        MaterialRow(
            "株式数の増減",
            percent_text(company.share_change, signed=True),
            "1 年前からの株の数の変化",
        ),
    ]
    if segment is Segment.MULTIBAGGER:
        rows += [
            MaterialRow(
                "資産と利益の伸びの差",
                percent_text(company.asset_profit_gap, signed=True),
                "プラスは資産の伸びが利益より大きい",
            ),
            MaterialRow(
                "粗利益率",
                percent_text(company.gross_margin),
                "売上のうち粗利益が占める割合",
            ),
        ]
    return rows


def _core_rows(materials: HoldingMaterials) -> list[MaterialRow]:
    company = materials.company
    streak = company.dividend_streak_years
    return [
        MaterialRow(
            "増配の年数",
            MISSING if streak is None else streak_text(streak),
            "配当が前の年より多かった年の連続",
        ),
        MaterialRow("配当性向", percent_text(company.payout_ratio), "利益のうち配当に回した割合"),
        MaterialRow(
            "FCF で賄えているか",
            _times(company.fcf_coverage),
            "1 倍以上なら手元の現金で払える",
        ),
        MaterialRow(
            "損失",
            _choice(company.is_loss, "損失あり", "損失なし"),
            "直近 4 四半期の利益が赤字か",
        ),
        MaterialRow(
            "営業キャッシュフローの向き",
            # 公開データの真偽値は、同じ額を「減っていない」に含める
            _choice(company.operating_cf_falling, "減った", "減っていない"),
            "本業の現金を前の年度と比べる",
        ),
        MaterialRow(
            "負債の向き",
            _choice(company.debt_rising, "増えた", "増えていない"),
            "負債を前の年度末と比べる",
        ),
        MaterialRow(_YIELD_NAME, percent_text(company.dividend_yield), "直近 1 年の配当 ÷ 終値"),
    ]


def company_rows(materials: HoldingMaterials) -> tuple[MaterialRow, ...]:
    """枠の決まっていない銘柄の会社の材料。株価の要る行（配当の利回り）は入れない。"""
    if materials.is_etf:
        return ()
    core = [row for row in _core_rows(materials) if row.name != _YIELD_NAME]
    return (*_growth_rows(materials, Segment.MULTIBAGGER), *core)


def material_rows(materials: HoldingMaterials, segment: Segment) -> tuple[MaterialRow, ...]:
    """枠ごとの行。ETF は株価の材料だけで、長期保有の ETF は行が無い。"""
    if segment is Segment.CORE:
        return () if materials.is_etf else tuple(_core_rows(materials))
    rows = _price_rows(materials)
    if not materials.is_etf:
        rows += _growth_rows(materials, segment)
    return tuple(rows)


def basis_text(materials: HoldingMaterials) -> str | None:
    """会社の材料がいつの決算のものか。"""
    end, accepted = materials.company.basis_period_end, materials.company.basis_accepted
    if materials.is_etf or end is None or accepted is None:
        return None
    return f"{fmt.ymd(end)} までの決算（{fmt.ymd(to_new_york(accepted).date())} 提出）"
