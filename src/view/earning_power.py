"""「稼ぐ力と借金」の表（銘柄の画面の「業績」の中。設計 29・33 章）。参考の表示で、条件にも合図にも使わない。"""

from collections.abc import Callable
from dataclasses import dataclass
from fractions import Fraction

from src.scoring.earning_power import DebtKind, EarningPower, EarningYear, InterestKind
from src.view import format as fmt

MISSING = "?"
LOSS = "赤字"
NO_INTEREST = "なし"
NO_YEARS = "? 通年の決算が 2 期分そろっていません"
FINANCE_NOTE = "銀行・証券・保険は、お金を預かって貸すことが事業なので、ROE だけを出します"
NO_DEBT_NOTE = "? 負債は、決算のデータから読み取れていません。負債が無いという意味ではありません"
TOTAL_DEBT_NOTE = "長期負債を読み取れない会社なので、買掛金なども含む総負債で出しています"
NO_COVER_NOTE = "? 利息の余裕は、利息か営業利益を決算のデータから読み取れないので、出していません"
PAID_INTEREST_NOTE = "費用の利息を読み取れない会社なので、その年に現金で払った利息で出しています"
NO_INVENTORY_NOTE = "在庫の回転は出していません。在庫を持たない会社か、決算のデータから読み取れない会社です"

_LOW_CASH = "{year}年は、営業の現金が純利益より少ない年です"
_CASH_FELL = "{year}年は黒字なのに、営業では現金が減った年です"
_HEAVY_DEBT = "長期負債が株主資本より多いため、ROE が高く出やすい会社です"
_NO_EQUITY = "株主資本が 0 以下なので、ROE {debt}は判定できません"
_LOW_COVER = "{year}年は、営業利益が利息より少ない年です"

_DEBT_NAME = {DebtKind.LONG_TERM: "長期負債", DebtKind.TOTAL: "総負債"}
_INTEREST_NAME = {InterestKind.EXPENSE: "支払利息", InterestKind.PAID: "利息"}  # 現金で払った利息であることは `PAID_INTEREST_NOTE` が書く（式に入れると 360px で折れる）


@dataclass(frozen=True)
class EarningRow:
    name: str
    formula: str
    cells: tuple[str, ...]  # `years` と同じ並び


@dataclass(frozen=True)
class EarningPowerView:
    years: tuple[str, ...]  # 古い順
    rows: tuple[EarningRow, ...]
    cautions: tuple[str, ...]  # 新しい年について言えることだけ
    notes: tuple[str, ...]
    guide: tuple[str, ...]


def _percent(value: Fraction | None) -> str:
    if value is None:
        return MISSING
    whole = round_half_up(value * 100)
    return f"{fmt.MINUS if whole < 0 else ''}{abs(whole):,}%"


def _times(value: Fraction | None, unit: str = "倍") -> str:
    """10 未満は小数第 1 位まで、10 以上は整数。スマホの幅に 4 年分が並ぶよう、100 以上は「99倍超」とだけ書く。"""
    if value is None:
        return MISSING
    tenths = round_half_up(value * 10)
    if tenths == 10 and value < 1:
        tenths = 9  # 1 倍を下回る年の注意と食い違うので、「1.0倍」へ繰り上げない
    sign = fmt.MINUS if tenths < 0 else ""
    if abs(tenths) < 100:
        return f"{sign}{abs(tenths) // 10}.{abs(tenths) % 10}{unit}"
    whole = round_half_up(value)
    return f"99{unit}超" if whole >= 100 else f"{sign}{abs(whole):,}{unit}"


def round_half_up(value: Fraction) -> int:
    """四捨五入（0.5 は 0 から遠い側）。"""
    size = int(abs(value) + Fraction(1, 2))
    return -size if value < 0 else size


def _backing(year: EarningYear) -> str:
    if year.net_income is not None and year.net_income < 0:
        return LOSS
    return _times(year.cash_backing)


def _cover(year: EarningYear) -> str:
    if year.operating_income is None or year.interest is None:
        return MISSING
    if year.operating_income < 0:
        return LOSS
    return NO_INTEREST if year.interest == 0 else _times(year.interest_cover)


@dataclass(frozen=True)
class _Row:
    name: str
    formula: str
    text: Callable[[EarningYear], str]
    guide: str
    hides_when_empty: bool = False  # どの年の値も無ければ、行ごと出さない（理由は `_notes` が書く）


_ROE = _Row(
    "ROE",
    "純利益 ÷ 株主資本",
    lambda y: _percent(y.roe),
    "ROE: 株主資本（株主のお金）で、1 年にどれだけ稼いだか。目安は、どの年も 15% 以上（バフェットの 1987 年の手紙）。"
    "負債が多く株主資本が小さい会社では、ROE が高く出ます",
)
_COVER = _Row(
    "利息の余裕",
    "営業利益 ÷ {interest}",
    _cover,
    "利息の余裕: 営業利益が、1 年の利息の何倍あるか。1 倍を下回ると、本業のもうけだけでは利息を払えません",
    hides_when_empty=True,
)
_TURNOVER = _Row(
    "在庫の回転",
    "売上 ÷ 在庫",
    lambda y: _times(y.inventory_turnover, "回"),
    "在庫の回転: 売上が、年度末の在庫の何倍あるか。年ごとに下がり続けるなら、在庫がたまってきた手がかりです。"
    "業種で大きく違うので、ほかの会社とは比べません",
    hides_when_empty=True,
)
_ROWS: tuple[_Row, ...] = (
    _ROE,
    _Row(
        "利益の現金化",
        "営業の現金 ÷ 純利益",
        _backing,
        "利益の現金化: 営業の現金は、営業で増えたり減ったりした現金の差し引きです。1 倍以上なら、純利益と同じかそれ以上あります",
    ),
    _Row(
        "売上の現金化",
        "営業の現金 ÷ 売上",
        lambda y: _percent(y.cash_margin),
        "売上の現金化: 高いまま続くなら、値下げの競争に強いことの手がかりです",
    ),
    _Row(
        "{debt}",
        "株主資本の何倍か",
        lambda y: _times(y.debt_to_equity),
        "{debt}: 株主資本の何倍あるか。年ごとに増えていないかを見ます",
    ),
    _COVER,
    _TURNOVER,
)


def _shown_rows(power: EarningPower) -> tuple[_Row, ...]:
    if power.is_finance:
        return (_ROE,)
    return tuple(
        row for row in _ROWS if not row.hides_when_empty or any(row.text(year) != MISSING for year in power.years)
    )


def _cautions(power: EarningPower) -> tuple[str, ...]:
    last, is_finance = power.years[-1], power.is_finance
    long_term = not is_finance and power.debt_kind is DebtKind.LONG_TERM
    if last.equity is not None and last.equity <= 0:
        debt = "" if is_finance else f"と{_DEBT_NAME[power.debt_kind]}"  # 金融の会社に負債の行は無い
        found = [_NO_EQUITY.format(debt=debt)]
    elif long_term and last.debt_to_equity is not None and last.debt_to_equity > 1:
        found = [_HEAVY_DEBT]
    else:
        found = []
    if is_finance:
        return tuple(found)
    if last.cash_backing is not None and last.cash_backing < 1:
        text = _CASH_FELL if last.cash_backing < 0 else _LOW_CASH
        found.append(text.format(year=last.end.year))
    if last.interest_cover is not None and last.interest_cover < 1:
        found.append(_LOW_COVER.format(year=last.end.year))
    return tuple(found)


def _notes(power: EarningPower, rows: tuple[_Row, ...]) -> tuple[str, ...]:
    if power.is_finance:
        return (FINANCE_NOTE,)
    notes = []
    if all(year.debt is None for year in power.years):
        notes.append(NO_DEBT_NOTE)
    elif power.debt_kind is DebtKind.TOTAL:
        notes.append(TOTAL_DEBT_NOTE)
    if _COVER not in rows:
        notes.append(NO_COVER_NOTE)
    elif power.interest_kind is InterestKind.PAID:
        notes.append(PAID_INTEREST_NOTE)
    if _TURNOVER not in rows:
        notes.append(NO_INVENTORY_NOTE)
    return tuple(notes)


def build_earning_power(power: EarningPower) -> EarningPowerView:
    if not power.years:
        return EarningPowerView((), (), (), (NO_YEARS,), ())
    rows = _shown_rows(power)
    names = {"debt": _DEBT_NAME[power.debt_kind], "interest": _INTEREST_NAME[power.interest_kind]}
    return EarningPowerView(
        years=tuple(str(year.end.year) for year in power.years),
        rows=tuple(
            EarningRow(
                row.name.format(**names),
                row.formula.format(**names),
                tuple(row.text(year) for year in power.years),
            )
            for row in rows
        ),
        cautions=_cautions(power),
        notes=_notes(power, rows),
        guide=tuple(row.guide.format(**names) for row in rows),
    )
