"""財務の材料（設計 4 章）。1 社の財務の一式（`FinancialSnapshot`）から出す純粋関数。

設計 3-4・4 章（docs/specs/2026-12-20-analysis-rebuild-design.md）。
先頭の import は標準ライブラリだけ（Pyodide でも動く）。数は Fraction。
どの材料も、入力が足りない・比率の向きが意味を失うときは None（判定できない）を返す。
ETF（`is_etf=True`）には個別企業の材料を当てない（`CLAUDE.md`）ので、全部 None。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from fractions import Fraction

from src.analysis.judgement import growth, ratio

# 判断 23: 「資産と利益の伸びの差」の利益の基準。
# True なら、今期と前期の両方に償却費があるときだけ「営業利益 + 償却費」で比べ、どちらかに無ければ
# 両方とも営業利益で比べる。False なら、いつも両方とも営業利益で比べる。
# Task 5 の被覆の数え（2026-12-20）で、営業利益の 2 年度がある会社のうち 68.3% で償却費も両年度そろい、
# 50% 以上だったので True（結果の文書の 1 節の②）
USE_DEPRECIATION_BASIS = True


@dataclass(frozen=True)
class QuarterPoint:
    end: date
    value: Fraction


@dataclass(frozen=True)
class DividendSeries:
    """1 つの提出が、1 つのタグ（宣言か支払い）で報告した 1 株あたり配当。

    `current` は今期の側（提出の期末から 11 か月以内に終わる四半期〔qtrs=1〕）、`prior_year` は前年同期の側
    （12〜23 か月前に終わる四半期）。どちらも古い順。`annual` は年の値（qtrs=4）で、期末と 12 か月前・24 か月前の分。
    `ytd_current` は提出の期末で終わる期間（qtrs が最大のもの。10-K なら年の値）、`ytd_prior_year` は
    1 年前の同じ長さの期間の値。
    """

    current: tuple[QuarterPoint, ...] = ()
    prior_year: tuple[QuarterPoint, ...] = ()
    annual: tuple[QuarterPoint, ...] = ()
    ytd_current: Fraction | None = None
    ytd_prior_year: Fraction | None = None


@dataclass(frozen=True)
class FilingDividends:
    """1 つの提出（10-K・10-Q）が報告した 1 株あたり配当（作り直し② A 部 判断 11）。

    後の提出は分割を織り込んで前年の値を直して報告するので、年・四半期の比べは必ず同じ提出の中で行う。
    `current`・`prior_year`・`annual`・`ytd_*` は宣言（`CommonStockDividendsPerShareDeclared`）の値、
    `paid` は支払い（`…CashPaid`）の値（1 つの比べの中で 2 つのタグを混ぜない。監督の裁定 5）。
    `payments_zero` は `PaymentsOfDividends*` の、提出の期末で終わる期間の値（どの qtrs でも）が 0 か
    （0 が 1 つでもあれば True・値があって全部正なら False・値が無ければ None）。
    `spinoff_year` は `StockholdersEquityNoteSpinoffTransaction` の、提出の期末で終わる期間の値（無ければ None）。
    `period_end` は提出の期末（`submission_meta` の報告日。無ければ値の最も新しい期末）。
    """

    accn: str
    accepted: datetime
    form: str
    current: tuple[QuarterPoint, ...] = ()
    prior_year: tuple[QuarterPoint, ...] = ()
    annual: tuple[QuarterPoint, ...] = ()
    ytd_current: Fraction | None = None
    ytd_prior_year: Fraction | None = None
    paid: DividendSeries = DividendSeries()
    period_end: date | None = None
    payments_zero: bool | None = None
    spinoff_year: Fraction | None = None

    @property
    def declared(self) -> DividendSeries:
        return DividendSeries(
            self.current, self.prior_year, self.annual, self.ytd_current, self.ytd_prior_year
        )

    @property
    def report_end(self) -> date | None:
        """提出の期末。`period_end` が無ければ、1 株あたり配当の値の最も新しい期末。"""
        if self.period_end is not None:
            return self.period_end
        ends = [
            p.end
            for series in (self.declared, self.paid)
            for points in (series.current, series.prior_year, series.annual)
            for p in points
        ]
        return max(ends) if ends else None


@dataclass(frozen=True)
class FinancialSnapshot:
    """ある時点（`as_of`）までに受け付けた提出だけから組んだ、1 社の財務の一式。

    四半期の並び（`revenue_q`・`gross_profit_q`）は決算期末の並びが続いている四半期を古い順に最大 8 つ。
    TTM は直近 4 四半期の合計。FY の値は、決算期末の月がグリッドに載る年度の値。
    `total_assets` は最新の四半期末の残高、`total_assets_fy` は最新の年度末、
    `total_assets_prior_fy` はその 1 年前の年度末の残高（資産と利益の伸びの差は後ろ 2 つで比べる）。
    `shares` は表紙の株数（その日の生の株数。時価総額に使う）。`average_shares`・`average_shares_year_ago` は、
    最新の提出 1 つに載っている期中平均の株式数の、今期と前年同期（株式数の増減に使う。片方だけになることは無い）。

    配当の欄（Task 9）: `dividend_filings` は `as_of` までに受け付けた提出ごとの 1 株あたり配当（古い順）。
    `dividends_paid_fy`・`net_income_fy`・`fcf_fy`・`operating_cf_fy` は最新の年度、`operating_cf_prior_fy` は
    その前の年度の値。`debt_fy_end`・`debt_prior_fy_end` は有利子負債（無ければ負債の合計）の最新の年度末と
    その前の年度末の残高（同じタグどうし）。
    """

    as_of: datetime
    is_etf: bool
    revenue_q: tuple[QuarterPoint, ...]
    gross_profit_q: tuple[QuarterPoint, ...]
    revenue_ttm: Fraction | None
    gross_profit_ttm: Fraction | None
    fcf_ttm: Fraction | None
    net_income_ttm: Fraction | None
    total_assets: Fraction | None
    total_assets_prior_fy: Fraction | None
    stockholders_equity: Fraction | None
    shares: Fraction | None
    operating_income_fy: Fraction | None
    operating_income_prior_fy: Fraction | None
    depreciation_fy: Fraction | None
    depreciation_prior_fy: Fraction | None
    average_shares: Fraction | None = None
    average_shares_year_ago: Fraction | None = None
    total_assets_fy: Fraction | None = None
    dividend_filings: tuple[FilingDividends, ...] = ()
    dividends_paid_fy: Fraction | None = None
    net_income_fy: Fraction | None = None
    fcf_fy: Fraction | None = None
    operating_cf_fy: Fraction | None = None
    operating_cf_prior_fy: Fraction | None = None
    debt_fy_end: Fraction | None = None
    debt_prior_fy_end: Fraction | None = None


def _quarter_growth(points: tuple[QuarterPoint, ...]) -> Fraction | None:
    """直近の四半期 ÷ 4 つ前の四半期 − 1。並びは決算期末が続いているので、4 つ前は 1 年前の同じ四半期。"""
    if len(points) < 5:
        return None
    return growth(points[-1].value, points[-5].value)


def revenue_growth(s: FinancialSnapshot) -> Fraction | None:
    """売上の伸び（直近の四半期 ÷ 前年の同じ四半期 − 1）。前年が 0 以下なら None。"""
    if s.is_etf:
        return None
    return _quarter_growth(s.revenue_q)


def prior_revenue_growth(s: FinancialSnapshot) -> Fraction | None:
    """1 つ前の四半期の売上の伸び（前年の同じ四半期との比べ）。四半期が 6 つ無ければ None。"""
    if s.is_etf:
        return None
    return _quarter_growth(s.revenue_q[:-1])


def gross_profit_growth(s: FinancialSnapshot) -> Fraction | None:
    """粗利益の伸び（同上を粗利益で）。前年が 0 以下なら None。"""
    if s.is_etf:
        return None
    return _quarter_growth(s.gross_profit_q)


def gross_profit_to_assets(s: FinancialSnapshot) -> Fraction | None:
    """総資産に対する粗利益（粗利益の直近 4 四半期 ÷ 総資産）。総資産が 0 以下なら None。"""
    if s.is_etf:
        return None
    return ratio(s.gross_profit_ttm, s.total_assets)


def gross_margin(s: FinancialSnapshot) -> Fraction | None:
    """粗利益率（粗利益の直近 4 四半期 ÷ 売上の直近 4 四半期）。売上が 0 以下なら None（設計 3-4）。

    2 つの直近の四半期が同じでなければ None（期の違う合計を割らない）。
    """
    if s.is_etf:
        return None
    if s.revenue_q and s.gross_profit_q and s.revenue_q[-1].end != s.gross_profit_q[-1].end:
        return None
    return ratio(s.gross_profit_ttm, s.revenue_ttm)


def share_change(s: FinancialSnapshot) -> Fraction | None:
    """株式数の増減（期中平均の株式数 ÷ 前年同期 − 1。同じ提出の中の 2 つの値）。前年同期が 0 以下なら None。

    表紙の株数を 1 年前の提出と比べると、間の株式分割が増資に見え、株式併合が増資を隠す。
    同じ提出の中の前年の値は、分割・併合を直して報告される。
    """
    if s.is_etf:
        return None
    return growth(s.average_shares, s.average_shares_year_ago)


def fcf_yield(s: FinancialSnapshot, cap: Fraction | None) -> Fraction | None:
    """FCF 利回り（FCF の直近 4 四半期 ÷ 時価総額）。時価総額が 0 以下なら None。FCF が負なら負の値。"""
    if s.is_etf:
        return None
    return ratio(s.fcf_ttm, cap)


def book_to_market(s: FinancialSnapshot, cap: Fraction | None) -> Fraction | None:
    """簿価時価比（株主資本 ÷ 時価総額）。株主資本が 0 以下、または時価総額が 0 以下なら None（設計 3-4）。"""
    if s.is_etf:
        return None
    equity = s.stockholders_equity
    if equity is None or equity <= 0:
        return None
    return ratio(equity, cap)


def _profit_pair(s: FinancialSnapshot) -> tuple[Fraction | None, Fraction | None]:
    """（今期, 前期）の利益。判断 23 の基準で、今期と前期に同じ基準を当てる。"""
    current, prior = s.operating_income_fy, s.operating_income_prior_fy
    if current is None or prior is None:
        return None, None
    if (
        USE_DEPRECIATION_BASIS
        and s.depreciation_fy is not None
        and s.depreciation_prior_fy is not None
    ):
        return current + s.depreciation_fy, prior + s.depreciation_prior_fy
    return current, prior


def asset_profit_growth_gap(s: FinancialSnapshot) -> Fraction | None:
    """資産と利益の伸びの差（総資産の前年比 − 利益の前年比）。利益の基準は判断 23。

    どちらかの前年比が出せない（前の期が 0 以下・値が無い）なら None。
    """
    if s.is_etf:
        return None
    asset_growth = growth(s.total_assets_fy, s.total_assets_prior_fy)
    current, prior = _profit_pair(s)
    profit_growth = growth(current, prior)
    if asset_growth is None or profit_growth is None:
        return None
    return asset_growth - profit_growth
