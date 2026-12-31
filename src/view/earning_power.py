"""「稼ぐ力と借金」の表（銘柄の画面の「業績」の中。設計 29 章）。参考の表示で、条件にも合図にも使わない。"""

from collections.abc import Callable
from dataclasses import dataclass
from fractions import Fraction

from src.scoring.earning_power import DebtKind, EarningPower, EarningYear
from src.view import format as fmt

MISSING = "?"
LOSS = "赤字"
NO_YEARS = "? 通年の決算が 2 期分そろっていません"
FINANCE_NOTE = "銀行・証券・保険は、お金を預かって貸すことが事業なので、ROE だけを出します"
NO_DEBT_NOTE = "? 負債は、決算のデータから読み取れていません。負債が無いという意味ではありません"
TOTAL_DEBT_NOTE = "長期負債を読み取れない会社なので、買掛金なども含む総負債で出しています"

_LOW_CASH = "{year}年は、営業の現金が純利益より少ない年です"
_CASH_FELL = "{year}年は黒字なのに、営業では現金が減った年です"
_HEAVY_DEBT = "長期負債が株主資本より多いため、ROE が高く出やすい会社です"
_NO_EQUITY = "株主資本が 0 以下なので、ROE {debt}は判定できません"

_GUIDE = (
    "ROE: 株主資本（株主のお金）で、1 年にどれだけ稼いだか。目安は、どの年も 15% 以上（バフェットの 1987 年の手紙）。"
    "負債が多く株主資本が小さい会社では、ROE が高く出ます",
    "利益の現金化: 営業の現金は、営業で増えたり減ったりした現金の差し引きです。1 倍以上なら、純利益と同じかそれ以上あります",
    "売上の現金化: 高いまま続くなら、値下げの競争に強いことの手がかりです",
    "{debt}: 株主資本の何倍あるか。年ごとに増えていないかを見ます",
)
_DEBT_NAME = {DebtKind.LONG_TERM: "長期負債", DebtKind.TOTAL: "総負債"}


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


def _times(value: Fraction | None) -> str:
    if value is None:
        return MISSING
    tenths = round_half_up(value * 10)
    return f"{fmt.MINUS if tenths < 0 else ''}{abs(tenths) // 10:,}.{abs(tenths) % 10}倍"


def round_half_up(value: Fraction) -> int:
    """四捨五入（0.5 は 0 から遠い側）。"""
    size = int(abs(value) + Fraction(1, 2))
    return -size if value < 0 else size


def _backing(year: EarningYear) -> str:
    if year.net_income is not None and year.net_income < 0:
        return LOSS
    return _times(year.cash_backing)


_ROWS: tuple[tuple[str, str, Callable[[EarningYear], str]], ...] = (
    ("ROE", "純利益 ÷ 株主資本", lambda y: _percent(y.roe)),
    ("利益の現金化", "営業の現金 ÷ 純利益", _backing),
    ("売上の現金化", "営業の現金 ÷ 売上", lambda y: _percent(y.cash_margin)),
    ("{debt}", "株主資本の何倍か", lambda y: _times(y.debt_to_equity)),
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
    if not is_finance and last.cash_backing is not None and last.cash_backing < 1:
        text = _CASH_FELL if last.cash_backing < 0 else _LOW_CASH
        found.append(text.format(year=last.end.year))
    return tuple(found)


def build_earning_power(power: EarningPower) -> EarningPowerView:
    if not power.years:
        return EarningPowerView((), (), (), (NO_YEARS,), ())
    count = 1 if power.is_finance else len(_ROWS)
    notes = []
    if power.is_finance:
        notes.append(FINANCE_NOTE)
    elif all(year.debt is None for year in power.years):
        notes.append(NO_DEBT_NOTE)
    elif power.debt_kind is DebtKind.TOTAL:
        notes.append(TOTAL_DEBT_NOTE)
    debt = _DEBT_NAME[power.debt_kind]
    return EarningPowerView(
        years=tuple(str(year.end.year) for year in power.years),
        rows=tuple(
            EarningRow(name.format(debt=debt), formula, tuple(text(year) for year in power.years))
            for name, formula, text in _ROWS[:count]
        ),
        cautions=_cautions(power),
        notes=tuple(notes),
        guide=tuple(text.format(debt=debt) for text in _GUIDE[:count]),
    )
