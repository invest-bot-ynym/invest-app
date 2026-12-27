"""配当の材料と、core の見直しの合図（減配・減配の予兆）。設計 3-4・4 章・7-1。

1 社の財務の一式（`FinancialSnapshot`）から出す純粋関数。先頭の import は標準ライブラリだけ（Pyodide でも動く）。
数は Fraction。入力が足りない・見分けられないときは None か UNKNOWN（推測で埋めない）。
ETF（`is_etf=True`）には個別企業の材料を当てないので、全部 None か UNKNOWN。

1 株あたり配当の扱い（作り直し② A 部 判断 11・監督の裁定 3〜5・12）:
- 年・四半期の比べは、**同じ提出の中の今期と前年同期**で行う（後の提出は分割を織り込んで前年を直す）
- 1 つの比べの中で宣言と支払いのタグを混ぜない（宣言の組がそろえば宣言、無ければ支払い）
- 特別配当の疑い: 四半期の規則（`special_quarters`）と年の規則（`special_years`）。疑いのある年は、その年と
  前年・翌年の比べを UNKNOWN にする
- スピンオフの年（その提出の期末で終わる期間の `spinoff_year` が 0 でない）は、その提出の比べを UNKNOWN にする
- 支払いの月の移動の形は `MONTH_SHIFT_MODE` で扱う
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from fractions import Fraction

from src.analysis.financial_materials import (
    DividendSeries,
    FilingDividends,
    FinancialSnapshot,
    QuarterPoint,
)
from src.analysis.judgement import Check, Verdict, all_of, any_of, growth, ratio

__all__ = [
    "MONTH_SHIFT_MODE",
    "FilingDividends",
    "debt_rising",
    "dividend_cut",
    "dividend_streak_years",
    "dividend_yield",
    "fcf_coverage",
    "is_loss",
    "latest_dividend_change",
    "latest_quarter_dividend",
    "month_index",
    "operating_cf_falling",
    "payout_ratio",
    "precursor_checks",
    "precursor_early",
    "precursor_strict",
    "special_quarters",
    "special_years",
]

# 裁定 12: 支払いの月の移動（同じ提出の四半期の値に、0 の期と、他の期の中央値の 2 倍以上の期が隣り合う形）の扱い。
# "annual": その形があるとき、四半期で比べず年の合計で比べる。"unknown": その形の期を UNKNOWN にする。
# Task 5 の被覆の数え（2026-12-20）で疑いの 38 社のうち 3 社を開き、3 社とも宣言の時期のずれ（0 の期の隣に
# 2 期分。年の合計は増えている）だったので "annual"（結果の文書の 1 節の②）
MONTH_SHIFT_MODE = "annual"

_KINDS = ("declared", "paid")
_SPECIAL_RATIO = Fraction(2)  # 特別配当の疑い: 前の 8 四半期の他の値の中央値の 2 倍を「超える」
_SPECIAL_WINDOW = 8
_SPECIAL_MIN_REFERENCE = 4  # 中央値を取る前の四半期の値の数の下限
_SHIFT_RATIO = Fraction(2)  # 月の移動の形: 他の期の中央値の 2 倍「以上」
_PAYING_QUARTERS = 4  # 「払っていた」: 直前の 4 四半期に毎期正の値
# 同じ期間の値を 2 つの提出で比べて「同じ株数の基準」と見る幅。セントの丸めの差は通し、小さな分割（5 対 4 で 20%）は通さない
_BASIS_TOLERANCE = Fraction(1, 20)


def month_index(d: date) -> int:
    """期末を月の番号（年 × 12 + 月）にする。52・53 週の決算で月初の数日に終わる期末は前の月に寄せる。"""
    return d.year * 12 + (d.month if d.day >= 15 else d.month - 1)


def _unknown(reason: str) -> Check:
    return Check(Verdict.UNKNOWN, reason)


def _sorted(filings: Iterable[FilingDividends]) -> list[FilingDividends]:
    return sorted(filings, key=lambda f: (f.accepted, f.accn))


def _series(f: FilingDividends, kind: str) -> DividendSeries:
    return f.declared if kind == "declared" else f.paid


def _quarter_points(series: DividendSeries) -> tuple[QuarterPoint, ...]:
    return (*series.prior_year, *series.current)


def _median(values: Sequence[Fraction]) -> Fraction:
    ordered = sorted(values)
    n = len(ordered)
    mid = n // 2
    return ordered[mid] if n % 2 else (ordered[mid - 1] + ordered[mid]) / 2


def _has_values(f: FilingDividends) -> bool:
    return any(
        points
        for kind in _KINDS
        for points in (
            _series(f, kind).current,
            _series(f, kind).prior_year,
            _series(f, kind).annual,
        )
    )


def _has_spinoff(f: FilingDividends) -> bool:
    return f.spinoff_year is not None and f.spinoff_year != 0


# --- 特別配当の疑い ---------------------------------------------------------------


def special_quarters(
    f: FilingDividends, filings: Sequence[FilingDividends] = ()
) -> frozenset[date]:
    """特別配当の疑いのある四半期の期末（`f` の今期・前年同期の四半期）。

    規則: その四半期の値が、その四半期より前の直近 8 四半期の他の値の中央値の 2 倍を超える。
    規則の入力は、`f` と、`filings` のうち `f` より前に受け付けた提出の四半期の値だけ（後の提出は使わない）。
    前の値が 4 つに満たない・中央値が 0 以下なら判定しない。同じ四半期の値は新しい提出のものを使う。
    2 回分をまとめて宣言する会社（0 の四半期が挟まる）は、払った四半期どうしで比べる。0 を入れた中央値と比べると、
    ふつうの配当が毎回 2 倍を超える。
    """
    earlier = _sorted(g for g in filings if g.accepted < f.accepted)
    flagged: set[date] = set()
    for kind in _KINDS:
        reference: dict[int, Fraction] = {}
        for g in (*earlier, f):
            for p in _quarter_points(_series(g, kind)):
                reference[month_index(p.end)] = p.value
        for p in _quarter_points(_series(f, kind)):
            m = month_index(p.end)
            others = [
                reference[k]
                for k in (m - 3 * i for i in range(1, _SPECIAL_WINDOW + 1))
                if k in reference
            ]
            if len(others) < _SPECIAL_MIN_REFERENCE:
                continue
            if _median(others) <= 0:
                continue
            if p.value > _SPECIAL_RATIO * _median([v for v in others if v > 0]):
                flagged.add(p.end)
    return frozenset(flagged)


def special_years(f: FilingDividends) -> frozenset[date]:
    """特別配当の疑いのある年の期末（裁定 4 の年の規則）。

    `f` の年の値が、同じ提出が報告した前年の値（正の値のとき）の 2 倍を超える年。
    特別の分は 10-K の年の値にだけ入り、後の 10-Q が報告する前年同期の四半期の値には入らない形を見つける。
    """
    flagged: set[date] = set()
    for kind in _KINDS:
        by_month = {month_index(p.end): p for p in _series(f, kind).annual}
        for m, p in by_month.items():
            before = by_month.get(m - 12)
            if before is not None and before.value > 0 and p.value > _SPECIAL_RATIO * before.value:
                flagged.add(p.end)
    return frozenset(flagged)


def _suspect_months(filings: Sequence[FilingDividends]) -> frozenset[int]:
    """特別配当の疑いのある四半期・年の月の番号（`as_of` までに受け付けた提出すべてから）。"""
    months: set[int] = set()
    for g in filings:
        months.update(month_index(e) for e in special_quarters(g, filings))
        months.update(month_index(e) for e in special_years(g))
    return frozenset(months)


# --- 増配の年数 -------------------------------------------------------------------


def _annual_pair(f: FilingDividends) -> tuple[str, QuarterPoint, QuarterPoint] | None:
    """（タグの組、提出の期末の年の値、その 1 年前の年の値）。宣言の組がそろえば宣言、無ければ支払い。"""
    end = f.report_end
    if end is None:
        return None
    m = month_index(end)
    for kind in _KINDS:
        by_month = {month_index(p.end): p for p in _series(f, kind).annual}
        cur, prior = by_month.get(m), by_month.get(m - 12)
        if cur is not None and prior is not None:
            return kind, cur, prior
    return None


def _annual_verdict(f: FilingDividends, suspect: frozenset[int]) -> Verdict:
    """MET: 前年より多い。UNMET: 前年と同じか少ない（据え置きは増配に数えない）。UNKNOWN: 比べられない年。"""
    if _has_spinoff(f):
        return Verdict.UNKNOWN
    pair = _annual_pair(f)
    if pair is None:
        return Verdict.UNKNOWN
    _, cur, prior = pair
    k = month_index(cur.end)
    # その年と前年のどちらかに疑いがあれば、その年の比べも、疑いのある年の翌年の比べも UNKNOWN
    if any(k - 23 <= m <= k for m in suspect):
        return Verdict.UNKNOWN
    return Verdict.MET if cur.value > 0 and cur.value > prior.value else Verdict.UNMET


def dividend_streak_years(s: FinancialSnapshot) -> int | None:
    """増配の年数: 10-K ごとに「その年 > 前年」を同じ提出の中で比べ、最新の 10-K から続く数（判断 11。据え置きの年を
    数えないのは C 部の Ruling 20）。

    比べられない年（値が無い・特別配当の疑い・スピンオフ・10-K が無い年）に当たったら、そこで数えるのを止める
    （減配にも数えない）。配当の値が 1 つも無ければ None。
    """
    if s.is_etf:
        return None
    filings = _sorted(s.dividend_filings)
    if not any(_has_values(f) for f in filings):
        return None
    years: dict[int, FilingDividends] = {}
    for f in filings:  # 同じ年は新しい提出（訂正）で上書きする
        end = f.report_end
        if end is None or not f.form.startswith("10-K"):
            continue
        if f.form != "10-K" and _annual_pair(f) is None:
            continue  # 値の無い訂正（10-K/A）は年の提出に数えない
        years[month_index(end)] = f
    if not years:
        return 0
    suspect = _suspect_months(filings)
    count = 0
    k = max(years)
    while k in years and _annual_verdict(years[k], suspect) is Verdict.MET:
        count += 1
        k -= 12
    return count


# --- 配当性向・FCF で賄えているか・損失・向き ----------------------------------------


def payout_ratio(s: FinancialSnapshot) -> Fraction | None:
    """配当性向（配当の支払い ÷ 純利益。直近の年度）。純利益が 0 以下なら None（設計 3-4）。"""
    if s.is_etf:
        return None
    return ratio(s.dividends_paid_fy, s.net_income_fy)


def fcf_coverage(s: FinancialSnapshot) -> Fraction | None:
    """FCF で賄えているか（FCF ÷ 配当の支払い。直近の年度）。

    配当の支払いが 0 以下か無ければ None（配当を払っていない会社は対象外）。FCF が 0 以下なら
    「1 未満」として Fraction(0) を返す（設計 3-4）。
    """
    if s.is_etf:
        return None
    paid, fcf = s.dividends_paid_fy, s.fcf_fy
    if paid is None or paid <= 0 or fcf is None:
        return None
    if fcf <= 0:
        return Fraction(0)
    return fcf / paid


def is_loss(s: FinancialSnapshot) -> bool | None:
    """損失（直近 4 四半期の純利益が負か）。"""
    if s.is_etf or s.net_income_ttm is None:
        return None
    return s.net_income_ttm < 0


def operating_cf_falling(s: FinancialSnapshot) -> bool | None:
    """営業キャッシュフローの向きがマイナスか（直近の年度 − 前年度の符号。設計 3-4）。"""
    if s.is_etf or s.operating_cf_fy is None or s.operating_cf_prior_fy is None:
        return None
    return s.operating_cf_fy - s.operating_cf_prior_fy < 0


def debt_rising(s: FinancialSnapshot) -> bool | None:
    """負債の向きがプラスか（有利子負債〔無ければ負債の合計〕の、前年度末との差の符号）。"""
    if s.is_etf or s.debt_fy_end is None or s.debt_prior_fy_end is None:
        return None
    return s.debt_fy_end - s.debt_prior_fy_end > 0


# --- 減配の予兆（設計 7-1 の①〜④） -------------------------------------------------


def _from_bool(value: bool | None, name: str) -> Check:
    if value is None:
        return _unknown(name)
    return Check(Verdict.MET if value else Verdict.UNMET)


def precursor_checks(s: FinancialSnapshot) -> tuple[Check, Check, Check, Check]:
    """①損失 ②FCF で賄えているかが 1 未満 ③配当性向が 100% 超 ④営業 CF の向きがマイナスかつ負債の向きがプラス。"""
    coverage, payout = fcf_coverage(s), payout_ratio(s)
    return (
        _from_bool(is_loss(s), "純利益"),
        _from_bool(None if coverage is None else coverage < 1, "FCF で賄えているか"),
        _from_bool(None if payout is None else payout > 1, "配当性向"),
        all_of(
            [
                _from_bool(operating_cf_falling(s), "営業キャッシュフローの向き"),
                _from_bool(debt_rising(s), "負債の向き"),
            ]
        ),
    )


def precursor_early(s: FinancialSnapshot) -> Check:
    """減配の予兆（早めの出し方）: ①〜④のどれか 1 つ。"""
    return any_of(precursor_checks(s))


def precursor_strict(s: FinancialSnapshot) -> Check:
    """減配の予兆（確かな時だけの出し方）: ①〜④のうち 2 つ以上が MET で MET。

    MET が 1 つ以下で、UNKNOWN が MET に変われば 2 つに届くときは UNKNOWN。届かなければ UNMET。
    """
    checks = precursor_checks(s)
    met = sum(c.verdict is Verdict.MET for c in checks)
    unknown = [c for c in checks if c.verdict is Verdict.UNKNOWN]
    if met >= 2:
        return Check(Verdict.MET)
    if met + len(unknown) >= 2:
        return Check(Verdict.UNKNOWN, "、".join(c.reason for c in unknown if c.reason))
    return Check(Verdict.UNMET)


# --- 減配 -------------------------------------------------------------------------


def _reported_periods(f: FilingDividends, kind: str) -> dict[tuple[str, int], Fraction]:
    """その提出が報告した 1 株あたり配当（（四半期か年か, 期末の月の番号）→ 値）。"""
    series = _series(f, kind)
    periods = {("quarter", month_index(p.end)): p.value for p in _quarter_points(series)}
    periods.update({("year", month_index(p.end)): p.value for p in series.annual})
    return periods


def _reported_totals(f: FilingDividends, kind: str) -> dict[tuple[str, int], Fraction]:
    """その提出が報告した、期首から期末までの累計（今期と前年同期）。"""
    if f.report_end is None:
        return {}
    series, month = _series(f, kind), month_index(f.report_end)
    totals = ((month, series.ytd_current), (month - 12, series.ytd_prior_year))
    return {("ytd", m): total for m, total in totals if total is not None}


def _same_share_basis(
    filings: Sequence[FilingDividends], kind: str, used: Sequence[FilingDividends]
) -> bool:
    """`used` の提出の 1 株あたり配当が、同じ株数の基準で書かれているか（間に株式分割が無いか）。

    分割の後の提出は、前の期の値を分割で直して報告する。`used` の一番新しい提出と、一番古い提出までに受け付けた
    提出が、どちらも報告した同じ期間の値を比べる。全部合えば同じ基準。違う値がある・比べられる期間が無いなら、
    確かめられないので False（0 は分割しても 0 のままなので、0 どうしが合うだけでは確かめたことにしない）。
    四半期と年の値が 0 どうしか無いとき（2 回分をまとめて宣言する会社の、払わない四半期）は、期首からの累計で比べる。
    """
    first = min(used, key=lambda f: (f.accepted, f.accn))
    last = max(used, key=lambda f: (f.accepted, f.accn))
    if first.accn == last.accn:
        return True
    for reported in (_reported_periods, _reported_totals):
        original: dict[tuple[str, int], Fraction] = {}
        for g in filings:
            if (g.accepted, g.accn) <= (first.accepted, first.accn):
                original.update(reported(g, kind))
        pairs = [(v, original[k]) for k, v in reported(last, kind).items() if k in original]
        if any(old != 0 for _, old in pairs):
            return all(abs(new - old) <= _BASIS_TOLERANCE * abs(old) for new, old in pairs)
        if any(new != 0 for new, _ in pairs):
            return False
    return False


def _sourced_history(
    filings: Sequence[FilingDividends], kind: str
) -> dict[int, tuple[Fraction, FilingDividends]]:
    """四半期の値と、その値を取った提出を、月の番号ごとに（古い提出から順に重ね、新しい提出の値で上書きする）。

    10-K が四半期の値を持たない第 4 四半期は、年の値 − 第 1〜3 四半期の値で補う。補うのは、3 つがそろい、
    年の値と同じ株数の基準のときだけ（分割をまたぐと、直した年の値から直す前の四半期を引いてしまう）。
    """
    values: dict[int, tuple[Fraction, FilingDividends]] = {}
    annuals: dict[int, tuple[Fraction, FilingDividends]] = {}
    for g in filings:
        series = _series(g, kind)
        for p in _quarter_points(series):
            values[month_index(p.end)] = (p.value, g)
        for p in series.annual:
            annuals[month_index(p.end)] = (p.value, g)
    for k, (total, g) in annuals.items():
        if k in values:
            continue
        parts = [values[m] for m in (k - 3, k - 6, k - 9) if m in values]
        # 0 は分割しても 0 のままなので、0 を取った提出は株数の基準を確かめる対象にしない
        if len(parts) == 3 and _same_share_basis(filings, kind, [g, *(source for v, source in parts if v != 0)]):
            values[k] = (total - sum((v for v, _ in parts), Fraction(0)), g)
    return values


def _quarter_history(filings: Sequence[FilingDividends], kind: str) -> dict[int, Fraction]:
    """`_sourced_history` の値だけ。"""
    return {k: value for k, (value, _) in _sourced_history(filings, kind).items()}


def _merged_history(filings: Sequence[FilingDividends]) -> dict[int, Fraction]:
    values = _quarter_history(filings, "paid")
    values.update(_quarter_history(filings, "declared"))  # 同じ四半期は宣言を先にする
    return values


def _shift_ends(series: DividendSeries) -> frozenset[date]:
    """支払いの月の移動の形（0 の期と、他の期の中央値の 2 倍以上の期が隣り合う）にある期の期末。"""
    points = {month_index(p.end): p for p in _quarter_points(series)}
    ends: set[date] = set()
    for m, p in points.items():
        if p.value != 0:
            continue
        for n in (m - 3, m + 3):
            big = points.get(n)
            if big is None or big.value <= 0:
                continue
            others = [x.value for k, x in points.items() if k not in (m, n)]
            if len(others) < 2:
                continue
            median = _median(others)
            if median > 0 and big.value >= _SHIFT_RATIO * median:
                ends.update((p.end, big.end))
    return frozenset(ends)


@dataclass(frozen=True)
class _Cut:
    """減配の判定と、その判定に使った値。"""

    check: Check
    latest: Fraction | None = None  # 今期の四半期の 1 株あたり配当
    change: Fraction | None = None  # 比べた 2 つの値の変化率（今期 ÷ 前年の同じ期 − 1）


def _compare(this: Fraction, prior: Fraction, *, latest: Fraction | None) -> _Cut:
    return _Cut(Check(Verdict.MET if this < prior else Verdict.UNMET), latest, growth(this, prior))


def _total_compare(series: DividendSeries, *, latest: Fraction) -> _Cut:
    """年の合計で比べる（提出の期末までの累計が両方あればそれ、無ければ同じ数の四半期の合計）。"""
    this, prior = series.ytd_current, series.ytd_prior_year
    if this is None or prior is None:
        if len(series.current) == len(series.prior_year) >= 2:
            this = sum((p.value for p in series.current), Fraction(0))
            prior = sum((p.value for p in series.prior_year), Fraction(0))
        else:
            return _Cut(_unknown("年の配当の合計"), latest)
    return _compare(this, prior, latest=latest)


def _quarter_cut(
    series: DividendSeries, cur: QuarterPoint, prior: QuarterPoint, flagged: frozenset[date]
) -> _Cut:
    if cur.end in flagged or prior.end in flagged:
        return _Cut(_unknown("特別配当の疑い"), cur.value)
    if MONTH_SHIFT_MODE not in ("annual", "unknown"):
        raise ValueError(f"MONTH_SHIFT_MODE は annual か unknown: {MONTH_SHIFT_MODE}")
    shifted = _shift_ends(series)
    if shifted:
        if MONTH_SHIFT_MODE == "annual":
            return _total_compare(series, latest=cur.value)
        if cur.end in shifted or prior.end in shifted:
            return _Cut(_unknown("支払いの月の移動"), cur.value)
    return _compare(cur.value, prior.value, latest=cur.value)


def _pulled_forward(history: dict[int, Fraction], month: int) -> bool:
    """`month` の 1 つ前の四半期に 2 回分を払った形か（その前の 3 四半期の中央値の 2 倍以上。2 つ以上あるときだけ見る）。

    次の四半期の 0 は、払うのをやめたのではなく、支払い（宣言）の月が前へずれただけのことがある。
    `_shift_ends` は 1 つの提出の中だけを見るので、1 つ前の四半期が前の提出にある形は、これで見る。
    """
    before = history.get(month - 3)
    others = [history[m] for m in (month - 6, month - 9, month - 12) if m in history]
    if before is None or len(others) < 2:
        return False
    median = _median(others)
    return median > 0 and before >= _SHIFT_RATIO * median


def _omitted(f: FilingDividends, filings: Sequence[FilingDividends], month: int) -> bool:
    """払っていた配当を払わなかった。

    証拠: その提出が今期の 1 株あたり配当を 0 と報告した、または配当の支払額のタグの今期の値を 0 と報告した。
    払っていた: 直前の 4 四半期に毎期正の値（その提出より前に受け付けた提出と、その提出の値）。
    タグが無いだけでは証拠にしない。1 つ前の四半期に 2 回分を払った形（`_pulled_forward`）も、払わなかったとは言わない。
    """
    zero_now = f.payments_zero is True or any(
        p.value == 0 and month_index(p.end) == month
        for kind in _KINDS
        for p in _series(f, kind).current
    )
    if not zero_now:
        return False
    history = _merged_history([*(g for g in filings if g.accepted < f.accepted), f])
    if _pulled_forward(history, month):
        return False
    return all(history.get(month - 3 * i, Fraction(0)) > 0 for i in range(1, _PAYING_QUARTERS + 1))


def dividend_cut(s: FinancialSnapshot) -> Check:
    """減配（設計 7-1）。MET: 減配。UNMET: 減配でない。UNKNOWN: 見分けられない。

    一番新しい提出の、今期の四半期と前年同期の 1 株あたり配当を同じ提出の中で比べ、下回れば減配。
    前年同期の値が無くても、払っていた配当を払わなかった証拠（`_omitted`）があれば減配。
    四半期の値が無い 10-K は、年の値で比べる（前年を下回れば減配・下回らなければ減配でない。裁定 14）。
    年の合計が前年以上の年の、第 4 四半期だけの減配は見落とす（限界。結果の文書に書く）。
    特別配当の疑い・スピンオフの年・支払いの月の移動（`MONTH_SHIFT_MODE`）は、比べない（UNKNOWN）か年の合計で比べる。
    """
    return _judge_cut(s).check


def latest_dividend_change(s: FinancialSnapshot) -> Fraction | None:
    """減配の判定で比べた 2 つの 1 株あたり配当の変化率（今期の四半期 ÷ 前年の同じ四半期 − 1。半減なら −1/2）。

    前年と比べるので、1 回の減配は最長 4 つの決算で続けて当たる。その間この率は同じなので、別の減配かを
    見分けるのに使う（`signal_events.next_step`）。払わなかった証拠で減配なら −1。10-K の年の値で判定したときは
    第 4 四半期どうしの率（出なければ None。年の値の率は混ぜない）。前年の値が 0・判定できないなら None。
    """
    return _judge_cut(s).change


def latest_quarter_dividend(s: FinancialSnapshot) -> Fraction | None:
    """減配の比べに使った、今期の四半期の 1 株あたり配当（`dividend_cut` と同じ選び方・同じタグ）。

    払わなかった証拠で減配なら 0。年の値で判定したときは、同じタグの「年の値 − 第 1〜3 四半期」（出なければ None）。
    比べられなかったときは、最新の提出が今期の四半期の値を報告していればその値、無ければ None。
    """
    return _judge_cut(s).latest


def _judge_cut(s: FinancialSnapshot) -> _Cut:
    """`dividend_cut` の判定と、その判定に使った値。"""
    if s.is_etf:
        return _Cut(_unknown("ETF"))
    filings = _sorted(s.dividend_filings)
    if not filings:
        return _Cut(_unknown("配当の提出"))
    f = filings[-1]
    end = f.report_end
    if end is None:
        return _Cut(_unknown("提出の期末"))
    month = month_index(end)
    reported = next(
        (p.value for kind in _KINDS for p in _series(f, kind).current if month_index(p.end) == month),
        None,
    )
    if _has_spinoff(f):
        return _Cut(_unknown("スピンオフの年"), reported)
    flagged = special_quarters(f, filings)
    for kind in _KINDS:
        series = _series(f, kind)
        cur = next((p for p in series.current if month_index(p.end) == month), None)
        prior = next((p for p in series.prior_year if month_index(p.end) == month - 12), None)
        if cur is not None and prior is not None:
            if (
                cur.value == 0 < prior.value
                and not _shift_ends(series)
                and _pulled_forward(_quarter_history(filings, kind), month)
            ):
                return _Cut(_unknown("支払いの月の移動"), cur.value)
            return _quarter_cut(series, cur, prior, flagged)
    if _omitted(f, filings, month):
        return _Cut(Check(Verdict.MET), Fraction(0), Fraction(-1))
    pair = _annual_pair(f) if f.form.startswith("10-K") else None
    if pair is not None:
        kind, this_year, last_year = pair
        # 疑いは前の提出からも集める（前年の特別配当は、前年の 10-K でだけ「前の年の 2 倍超」と分かる。裁定 4）
        suspect = _suspect_months(filings)
        if not any(month - 23 <= m <= month for m in suspect):
            # 裁定 14: 両向きに判定する。下回らないときも UNKNOWN にすると、10-K の大半が判定できず、
            # 判定できる事例が減配の側に偏る（T4 の前半の本物で 10-K の 184 回のうち 158 回が UNKNOWN だった）
            verdict = Verdict.MET if this_year.value < last_year.value else Verdict.UNMET
            history = _sourced_history(filings, kind)
            latest, before = history.get(month), history.get(month - 12)
            change = None
            # 第 4 四半期どうしの値は別の提出から来るので、間に株式分割があれば率を出さない
            if latest is not None and before is not None:
                if _same_share_basis(filings, kind, [latest[1], before[1]]):
                    change = growth(latest[0], before[0])
            return _Cut(Check(verdict), None if latest is None else latest[0], change)
    return _Cut(_unknown("四半期の配当"), reported)


# --- 利回り -----------------------------------------------------------------------


def dividend_yield(s: FinancialSnapshot, close: Fraction | None) -> Fraction | None:
    """配当の利回り（直近 4 四半期の 1 株あたり配当の合計 ÷ 終値。設計 4 章）。

    4 四半期は、一番新しい提出の期末から 3 か月ごとに 4 つ。そろわない・最新の提出がその期の値を報告していない・
    特別配当の疑いのある四半期が入る・4 つが同じ株数の基準と確かめられない（分割をまたぐ）・終値が無いか 0 以下なら
    None。宣言の 4 つがそろえば宣言、無ければ支払い。
    """
    if s.is_etf or close is None or close <= 0:
        return None
    filings = _sorted(s.dividend_filings)
    if not filings or filings[-1].report_end is None:
        return None
    month = month_index(filings[-1].report_end)
    months = [month - 3 * i for i in range(4)]
    suspect = {month_index(e) for g in filings for e in special_quarters(g, filings)}
    for kind in _KINDS:
        history = _sourced_history(filings, kind)
        if all(m in history for m in months):
            if any(m in suspect for m in months):
                return None
            sources = [history[m][1] for m in months if history[m][0] != 0]
            if not _same_share_basis(filings, kind, [filings[-1], *sources]):
                return None
            return sum((history[m][0] for m in months), Fraction(0)) / close
    return None
