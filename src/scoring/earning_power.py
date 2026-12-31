"""稼ぐ力と借金の、年度ごとの値（純粋関数。設計 docs/specs/2026-12-20-analysis-rebuild-design.md の 29・33 章）。

参考の表示だけに使う。候補の条件にも合図にも使わない。
比率は `Fraction` のまま返し、丸めるのは表示側だけにする。
⚠ 端末（ブラウザ）でも動くので、`analysis_facts` にしか無いタグ（`total_debt` など）は読まない。
端末に配る公開データに、その表が無い。
このパッケージ（src/scoring/）は純粋ロジックだけを置く。HTTP・DB・ファイルを import しない。
"""

from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from fractions import Fraction

from src.scoring.fy_series import fy_values
from src.scoring.normalize import FactsProvider, normalize_balance, select_fy_facts
from src.scoring.tag_selection import SPECS
from src.scoring.values import Available

MAX_YEARS = 4

# 銀行・証券・保険（SIC 6000〜6499）。貸す・預かるお金が事業そのものなので、営業の現金と負債の比率を当てない。
# 不動産と REIT（65・67）は当てる
_FINANCE_SIC2 = range(60, 65)


class DebtKind(StrEnum):
    LONG_TERM = "long_term"  # 会社が報告した長期の負債
    TOTAL = "total"  # 負債の合計（総資産 − 株主資本）。長期の負債を読めない会社だけ


class InterestKind(StrEnum):
    EXPENSE = "expense"  # その年の費用にした利息
    PAID = "paid"  # その年に現金で払った利息。費用の利息を読めない会社だけ


@dataclass(frozen=True)
class EarningYear:
    """1 つの年度の値。`None` は、その年の値が無い。残高（`equity`・`debt`・`inventory`）は年度末のもの。"""

    end: date
    net_income: Fraction | None = None
    revenue: Fraction | None = None
    operating_cash: Fraction | None = None
    equity: Fraction | None = None
    debt: Fraction | None = None
    operating_income: Fraction | None = None
    interest: Fraction | None = None
    inventory: Fraction | None = None

    @property
    def roe(self) -> Fraction | None:
        """純利益 ÷ 年度末の株主資本。株主資本が 0 以下なら、割っても意味が無いので None。"""
        return _over_positive(self.net_income, self.equity)

    @property
    def cash_backing(self) -> Fraction | None:
        """営業の現金 ÷ 純利益。赤字の年は None。"""
        return _over_positive(self.operating_cash, self.net_income)

    @property
    def cash_margin(self) -> Fraction | None:
        """営業の現金 ÷ 売上。"""
        return _over_positive(self.operating_cash, self.revenue)

    @property
    def debt_to_equity(self) -> Fraction | None:
        """負債 ÷ 年度末の株主資本。株主資本が 0 以下なら None。"""
        return _over_positive(self.debt, self.equity)

    @property
    def interest_cover(self) -> Fraction | None:
        """営業利益 ÷ 利息。利息が 0 の年は、割れないので None（利息が無いことは `interest` で見分ける）。"""
        return _over_positive(self.operating_income, self.interest)

    @property
    def inventory_turnover(self) -> Fraction | None:
        """売上 ÷ 年度末の在庫。"""
        return _over_positive(self.revenue, self.inventory)


def _over_positive(top: Fraction | None, bottom: Fraction | None) -> Fraction | None:
    if top is None or bottom is None or bottom <= 0:
        return None
    return top / bottom


@dataclass(frozen=True)
class EarningPower:
    """`years` は古い順で最大 `MAX_YEARS`。純利益の通年の値が 2 つそろわなければ空。

    `debt_kind`・`interest_kind` は、どの年にも共通（年ごとに比べるので、混ぜない）。
    """

    years: tuple[EarningYear, ...] = ()
    is_finance: bool = False
    debt_kind: DebtKind = DebtKind.LONG_TERM
    interest_kind: InterestKind = InterestKind.EXPENSE


def is_finance(sic: int | None) -> bool:
    return sic is not None and sic // 100 in _FINANCE_SIC2


def _balances(
    name: str, provider: FactsProvider, ends: tuple[date, ...], *, as_of: datetime
) -> dict[date, Fraction]:
    found = {}
    for end in ends:
        result = normalize_balance(name, provider, ttm_end=end, as_of=as_of)
        if isinstance(result, Available):
            found[end] = Fraction(result.value.val, result.value.scale)
    return found


def _interest(
    provider: FactsProvider, ends: tuple[date, ...], *, as_of: datetime, fye_month: int
) -> tuple[InterestKind, dict[date, Fraction]]:
    """利息と、その種類。最新の年の値があるタグのうち、いちばん多くの年がそろうもの 1 つを使う。

    会社は途中でタグを替えることがある。優先の順だけで選ぶと、最新の年に値の無い、前のタグに当たる。
    """
    for kind, name in ((InterestKind.EXPENSE, "interest_expense"), (InterestKind.PAID, "interest_paid")):
        spec = SPECS[name]
        found = []
        for tag in spec.tag_priority:
            facts = select_fy_facts(provider, spec, tag, as_of=as_of, fye_month=fye_month)
            values = {fact.end: Fraction(fact.val, fact.scale) for fact in facts if fact.end in ends}
            if ends[-1] in values:
                found.append(values)
        if found:
            return kind, max(found, key=len)  # 同じ数なら、優先の順で先のもの
    return InterestKind.EXPENSE, {}


def earning_power(
    provider: FactsProvider, *, as_of: datetime, fye_month: int | None, sic: int | None
) -> EarningPower:
    """純利益のある年度末を軸に、同じ年度末の値だけを並べる。"""
    finance = is_finance(sic)
    if fye_month is None:
        return EarningPower(is_finance=finance)

    def flows(name: str) -> dict[date, Fraction]:
        _, points = fy_values(name, provider, as_of=as_of, fye_month=fye_month)
        return {point.end: point.value for point in points if point.value is not None}

    net_income = flows("net_income")
    ends = tuple(sorted(net_income))[-MAX_YEARS:]
    if not ends:
        return EarningPower(is_finance=finance)
    revenue, operating_cash = flows("revenue"), flows("operating_cash_flow")
    equity = _balances("stockholders_equity", provider, ends, as_of=as_of)
    kind = DebtKind.LONG_TERM
    debt = _balances("long_term_debt", provider, ends, as_of=as_of)
    if ends[-1] not in debt:  # 最新の年で読めない会社は、どの年も負債の合計で出す
        assets = _balances("total_assets", provider, ends, as_of=as_of)
        total = {end: assets[end] - equity[end] for end in ends if end in assets and end in equity}
        if ends[-1] in total:
            kind, debt = DebtKind.TOTAL, total
    operating_income = flows("operating_income")
    inventory = _balances("inventory", provider, ends, as_of=as_of)
    interest_kind, interest = _interest(provider, ends, as_of=as_of, fye_month=fye_month)
    return EarningPower(
        years=tuple(
            EarningYear(
                end=end,
                net_income=net_income[end],
                revenue=revenue.get(end),
                operating_cash=operating_cash.get(end),
                equity=equity.get(end),
                debt=debt.get(end),
                operating_income=operating_income.get(end),
                interest=interest.get(end),
                inventory=inventory.get(end),
            )
            for end in ends
        ),
        is_finance=finance,
        debt_kind=kind,
        interest_kind=interest_kind,
    )
