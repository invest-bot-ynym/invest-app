"""稼ぐ力と借金の、年度ごとの値（純粋関数。設計 docs/specs/2026-12-20-analysis-rebuild-design.md の 29 章）。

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
from src.scoring.normalize import FactsProvider, normalize_balance
from src.scoring.values import Available

MAX_YEARS = 4

# 銀行・証券・保険（SIC 6000〜6499）。貸す・預かるお金が事業そのものなので、営業の現金と負債の比率を当てない。
# 不動産と REIT（65・67）は当てる
_FINANCE_SIC2 = range(60, 65)


class DebtKind(StrEnum):
    LONG_TERM = "long_term"  # 会社が報告した長期の負債
    TOTAL = "total"  # 負債の合計（総資産 − 株主資本）。長期の負債を読めない会社だけ


@dataclass(frozen=True)
class EarningYear:
    """1 つの年度の値。`None` は、その年の値が無い。残高（`equity`・`debt`）は年度末のもの。"""

    end: date
    net_income: Fraction | None = None
    revenue: Fraction | None = None
    operating_cash: Fraction | None = None
    equity: Fraction | None = None
    debt: Fraction | None = None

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


def _over_positive(top: Fraction | None, bottom: Fraction | None) -> Fraction | None:
    if top is None or bottom is None or bottom <= 0:
        return None
    return top / bottom


@dataclass(frozen=True)
class EarningPower:
    """`years` は古い順で最大 `MAX_YEARS`。純利益の通年の値が 2 つそろわなければ空。

    `debt_kind` は、どの年の `debt` にも共通（年ごとに比べるので、混ぜない）。
    """

    years: tuple[EarningYear, ...] = ()
    is_finance: bool = False
    debt_kind: DebtKind = DebtKind.LONG_TERM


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
    return EarningPower(
        years=tuple(
            EarningYear(
                end=end,
                net_income=net_income[end],
                revenue=revenue.get(end),
                operating_cash=operating_cash.get(end),
                equity=equity.get(end),
                debt=debt.get(end),
            )
            for end in ends
        ),
        is_finance=finance,
        debt_kind=kind,
    )
