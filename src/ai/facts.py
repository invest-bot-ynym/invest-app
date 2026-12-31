"""本文に載せる事実を集める（DB → `HoldingFacts`。作り直し③ 設計 5・6・15 章）。

Python が決めた値だけを集め、AI に計算をさせない。比べる値（差・変化）もここで出して別の事実にする。

⚠ 3 社へ渡る文になる。読むのは公開の値（会社の材料・株価・候補の一式）と設定値だけで、買値・買った日・
判定の記録・4 欄は読まない。合図の状態も、判定の記録ではなく公開の材料から同じ関数で出し直す
（記録の「持ち始めた日の株価を待っている」などから、買った時期が分かるため）。
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.ai.memos import MemoText, one_line
from src.ai.points import Condition, NumberedFact
from src.ai.prompt import DATA_MISSING, Fact, HoldingFacts
from src.analysis.candidates import NOT_OVEREXTENDED, rotation_price_checks
from src.analysis.judgement import Verdict
from src.analysis.segments import Segment
from src.analysis.signals import (
    Evaluation,
    SignalKind,
    SignalState,
    dividend_cut_signal,
    growth_worse,
    thesis_broken,
    thesis_stalled,
)
from src.analysis.thesis_checks import ThesisNumbers, ThesisType, quarters_since
from src.domain.labels import (
    CONDITION_LABEL,
    CONDITION_RULE,
    SEGMENT_CAUTION,
    SEGMENT_CONDITIONS,
    SIGNAL_KIND_LABEL,
    streak_text,
)
from src.domain.types import SecurityKind, Settings
from src.market.analysis_inputs import (
    QUARTER_METRICS,
    QuarterMetric,
    QuarterPair,
    quarter_pairs,
)
from src.market.candidate_list import (
    CandidateDetail,
    SegmentCandidate,
    load_candidate,
)
from src.market.financial_trends import load_company_years
from src.market.holding_materials import (
    PriceValues,
    PublicMaterials,
    filings_covered_from,
    filings_start,
    load_filings,
    load_public_materials,
)
from src.market.price_metric_inputs import load_price_metrics
from src.market.sec_daily.filings_8k import item_labels
from src.market.thesis_inputs import numbers_of
from src.market.us_market_time import to_new_york
from src.scoring.earning_power import DebtKind, EarningPower, EarningYear, InterestKind
from src.scoring.fy_series import FySeries
from src.scoring.values import Available
from src.storage import theses_repo
from src.storage.analysis_repo import has_earlier_answer
from src.storage.candidates_repo import set_trade_date
from src.storage.instruments_repo import StoredInstrument
from src.storage.models import Security
from src.storage.settings_repo import load_settings
from src.view import format as fmt
from src.view.scale import signed_whole_percent
from src.view.screening import check_state_text
from src.view.signal_text import rule_text
from src.view.thesis_lines import break_lines, confirm_lines

# 株価の下げを論点にする境目（公開の値だけで決まる。急落の合図とは別）
PRICE_DROP_THRESHOLD = Fraction(-20, 100)
_MAX_FILINGS = 8
_NOT_IN_SET = "候補の一式に入っていないので分からない"
CONDITIONS_NOTE = (
    "枠の条件に合う会社の株価が指数に勝つとは、過去のデータで試しても確かめられていない"
)

_NO_EQUITY = "株主資本が 0 以下なので出せない"

_QUARTER_NAME: dict[QuarterMetric, str] = {
    "revenue": "売上（四半期）",
    "operating_income": "営業利益（四半期）",
    "net_income": "純利益（四半期）",
}
SIGNAL_FIRED_TEXT = "合図あり"
_SIGNAL_STATE_TEXT = {SignalState.FIRED: SIGNAL_FIRED_TEXT, SignalState.CLEAR: "合図なし"}
# 仮説の合図が決算を待っている間の文（evidence の waiting）
_WAITING_TEXT = {
    "next": "判定待ち（次の決算を待っている）",
    "fourth": "判定待ち（4 つ目の決算を待っている）",
}


def _signal_key(kind: SignalKind) -> str:
    return f"signal:{kind.value}"


def reports_signal(facts: Sequence[NumberedFact], kind: SignalKind) -> bool:
    """保存した本文の事実に、その合図が「合図あり」と載っているか。"""
    key = _signal_key(kind)
    return any(fact.key == key and fact.value == SIGNAL_FIRED_TEXT for fact in facts)


def _security(session: Session, ticker: str) -> Security | None:
    return session.scalars(select(Security).where(Security.symbol == ticker)).first()


def is_etf(session: Session, instrument: StoredInstrument) -> bool:
    """登録か公開データのどちらかが ETF なら ETF（個別企業の論点を当てない）。"""
    security = _security(session, instrument.ticker)
    return instrument.kind is SecurityKind.ETF or (security is not None and security.is_etf)


# ---- 書き方 ----


def _decimal(value: Fraction) -> Decimal:
    return Decimal(value.numerator) / Decimal(value.denominator)


def _percent(value: Fraction | None) -> str:
    """増減や差。+ も付ける。"""
    return DATA_MISSING if value is None else fmt.signed_percent(_decimal(value * 100))


def _gap(value: Fraction | None) -> str:
    """割合どうしの差。割合そのものと取り違えないよう「ポイント」で書く。"""
    return DATA_MISSING if value is None else f"{_percent(value).removesuffix('%')} ポイント"


def _share(value: Fraction | None) -> str:
    """割合。符号は負のときだけ。"""
    return DATA_MISSING if value is None else fmt.percent(_decimal(value * 100))


def _dollars(value: Fraction | None) -> str:
    """1 株あたりの額。"""
    if value is None:
        return DATA_MISSING
    amount = _decimal(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return f"{fmt.MINUS if amount < 0 else ''}{abs(amount):,} ドル"


def _amount(value: Fraction | None) -> str:
    """会社の額。1 億ドル以上は億ドル、小さければ万ドル（回答が使う単位にそろえる）。"""
    if value is None:
        return DATA_MISSING
    unit, name, places = (
        (10**8, "億ドル", Decimal("0.1")) if abs(value) >= 10**8 else (10**4, "万ドル", Decimal(1))
    )
    amount = _decimal(value / unit).quantize(places, rounding=ROUND_HALF_UP)
    return f"{fmt.MINUS if amount < 0 else ''}{abs(amount):,} {name}"


def _times(value: Fraction | None) -> str:
    if value is None:
        return DATA_MISSING
    amount = _decimal(value).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    return f"{fmt.MINUS if amount < 0 else ''}{abs(amount)} 倍"


def _choice(value: bool | None, when_true: str, when_false: str) -> str:
    if value is None:
        return DATA_MISSING
    return when_true if value else when_false


def _ymd(day: date | None) -> str | None:
    return None if day is None else fmt.ymd(day)


# ---- 事実のまとまり ----


def _price_facts(materials: PublicMaterials) -> list[Fact]:
    price, day = materials.price, _ymd(materials.day)
    return [
        Fact(
            "distance_from_high",
            "高値からの距離（終値 ÷ 直近 252 取引日の終値の高値 − 1）",
            _percent(price.distance_from_high),
            day,
        ),
        Fact(
            "excess_return",
            "指数に対する上昇率（126 取引日前から 21 取引日前までの上昇率 − 同じ期間の S&P 500 の上昇率）",
            _gap(price.excess_return),
            day,
        ),
        Fact(
            "above_average",
            "50 日平均との差（終値 ÷ 50 日移動平均 − 1）",
            _percent(price.above_average),
            day,
        ),
        Fact("month_return", "直近 21 取引日の上昇率", _percent(price.month_return), day),
        Fact("week_return", "直近 5 取引日の上昇率", _percent(price.week_return), day),
        Fact("month_peak", "過去半年の間の、21 取引日の上昇率の最大", _percent(price.month_peak), day),
        Fact("week_peak", "過去半年の間の、5 取引日の上昇率の最大", _percent(price.week_peak), day),
        Fact(
            "rise_from_low",
            "安値からの上昇（終値 ÷ 直近 252 取引日の終値の安値 − 1）",
            _percent(price.rise_from_low),
            day,
        ),
    ]


def _drop_facts(materials: PublicMaterials) -> list[Fact]:
    drop, day = materials.drop, _ymd(materials.day)
    if drop is None:
        return []
    since = fmt.ymd(drop.high_date)
    return [
        Fact(
            "price_drop",
            f"高値からの株価の変化（直近 252 取引日の終値の高値をつけた {since} から）",
            _percent(drop.drop),
            day,
        ),
        Fact("spy_change", f"S&P 500 の変化（同じ期間。{since} から）", _percent(drop.spy_change), day),
    ]


def company_facts(materials: PublicMaterials) -> list[Fact]:
    company, row = materials.company, materials.row
    basis = _ymd(company.basis_period_end)
    revenue, gross = company.revenue_growth, company.gross_profit_growth
    streak = company.dividend_streak_years
    dps = None if row is None or row.dps_ttm is None else Fraction(row.dps_ttm)
    change = None if row is None or row.dividend_change is None else Fraction(row.dividend_change)
    values = (
        ("payout_ratio", "配当性向（1 年の配当 ÷ 純利益）", _share(company.payout_ratio)),
        (
            "fcf_coverage",
            "FCF で賄えているか（FCF ÷ 1 年の配当。1 倍以上なら、本業で残る現金で払える）",
            _times(company.fcf_coverage),
        ),
        ("is_loss", "直近 4 四半期の純利益", _choice(company.is_loss, "赤字", "黒字")),
        (
            "dividend_streak",
            "増配の年数（配当が前の年より多かった年の連続）",
            DATA_MISSING if streak is None else streak_text(streak),
        ),
        (
            "dividend_change",
            "1 株あたりの配当の変化（直近の四半期 ÷ 前の年の同じ四半期 − 1）",
            _percent(change),
        ),
        ("dps_ttm", "1 株あたりの配当（直近 4 四半期の合計）", _dollars(dps)),
        ("debt", "負債（前の年度末との比べ）", _choice(company.debt_rising, "増えた", "増えていない")),
        (
            "operating_cf",
            "営業キャッシュフロー（前の年度との比べ）",
            _choice(company.operating_cf_falling, "減った", "減っていない"),
        ),
        ("revenue_growth", "売上の伸び（直近の四半期 ÷ 前の年の同じ四半期 − 1）", _percent(revenue)),
        (
            "gross_profit_growth",
            "粗利益の伸び（直近の四半期 ÷ 前の年の同じ四半期 − 1）",
            _percent(gross),
        ),
        ("gross_margin", "粗利益率（直近 4 四半期の粗利益 ÷ 売上）", _share(company.gross_margin)),
        (
            "margin_move",
            "粗利益の伸び − 売上の伸び（プラスなら、直近の四半期の粗利益率は前の年の同じ四半期より高い）",
            _gap(None if revenue is None or gross is None else gross - revenue),
        ),
        (
            "gross_profit_to_assets",
            "総資産に対する粗利益（直近 4 四半期の粗利益 ÷ 総資産）",
            _share(company.gross_profit_to_assets),
        ),
        (
            "share_change",
            "株式数の増減（平均の株式数 ÷ 前の年の同じ期 − 1。プラスは増えた）",
            _percent(company.share_change),
        ),
        (
            "asset_profit_gap",
            "資産の伸び − 利益の伸び（プラスなら、資産のほうが利益より速く増えた）",
            _gap(company.asset_profit_gap),
        ),
    )
    return [Fact(key, name, value, basis) for key, name, value in values]


def _signal_fact(kind: SignalKind, found: Evaluation, settings: Settings, basis: str | None) -> Fact:
    value = _SIGNAL_STATE_TEXT.get(found.state, f"判定できない（足りない値: {found.missing}）")
    name = f"合図「{SIGNAL_KIND_LABEL[kind]}」（{rule_text(kind, settings)}出る）"
    return Fact(_signal_key(kind), name, value, basis)


def _signal_facts(
    materials: PublicMaterials, segment: Segment, settings: Settings
) -> tuple[list[Fact], bool]:
    """（公開の財務だけで決まる合図, 減配の合図が出ているか）。"""
    company, row = materials.company, materials.row
    basis = _ymd(company.basis_period_end)
    if segment is Segment.MULTIBAGGER:
        found = growth_worse(
            company.asset_profit_gap,
            company.share_change,
            share_pct=settings.multibagger_share_increase_pct,
        )
        return [_signal_fact(SignalKind.GROWTH_WORSE, found, settings, basis)], False
    if segment is Segment.CORE:
        verdict, reason = ("unknown", "") if row is None else (row.dividend_cut, row.dividend_cut_reason)
        found = dividend_cut_signal(verdict, reason or "")
        fact = _signal_fact(SignalKind.DIVIDEND_CUT, found, settings, basis)
        return [fact], found.state is SignalState.FIRED
    return [], False


def watch_texts(
    baseline: ThesisNumbers, now: ThesisNumbers | None, *, values: ThesisType
) -> tuple[str, ...]:
    """仮説で見張る数字の文（確かめること → 崩れの条件）。"""
    return (
        *(f"確かめること: {line.text}" for line in confirm_lines(baseline, now, values=values)),
        *(f"崩れの条件: {line.text}" for line in break_lines(baseline, now, values=values)),
    )


def _thesis_lines(thesis: theses_repo.StoredThesis, materials: PublicMaterials) -> tuple[str, ...]:
    now = None if materials.row is None else numbers_of(materials.row)
    return (
        f"仮説（何が伸びるか）: {one_line(thesis.what_grows)}",
        "見張っている数字は次のとおり（会社全体の数字。決まりの値は仮）",
        *watch_texts(thesis.baseline, now, values=thesis.values),
    )


def _thesis_facts(
    thesis: theses_repo.StoredThesis, materials: PublicMaterials, settings: Settings
) -> list[Fact]:
    """置いた時の値と今との差、仮説の 2 つの合図（設定で止めていれば合図は載せない）。

    合図は判定の記録ではなく、公開の材料と仮説の行から、判定と同じ関数で出し直す。
    """
    row = materials.row
    now = None if row is None else numbers_of(row)
    base_growth, base_margin = thesis.baseline.revenue_growth, thesis.baseline.gross_margin
    growth = None if now is None else now.revenue_growth
    margin = None if now is None else now.gross_margin
    placed, basis = _ymd(thesis.basis_period_end), _ymd(materials.company.basis_period_end)
    facts = [
        Fact("thesis_revenue_growth", "仮説を置いた時の売上の伸び", _percent(base_growth), placed),
        Fact(
            "thesis_revenue_move",
            "今の売上の伸び − 仮説を置いた時の売上の伸び",
            _gap(None if growth is None or base_growth is None else growth - base_growth),
            basis,
        ),
        Fact("thesis_margin", "仮説を置いた時の粗利益率", _share(base_margin), placed),
        Fact(
            "thesis_margin_move",
            "今の粗利益率 − 仮説を置いた時の粗利益率",
            _gap(None if margin is None or base_margin is None else margin - base_margin),
            basis,
        ),
    ]
    if not settings.thesis_signals_enabled:
        return facts
    for kind, judge in (
        (SignalKind.THESIS_BROKEN, thesis_broken),
        (SignalKind.THESIS_STALLED, thesis_stalled),
    ):
        if now is None or row is None:
            found = Evaluation(SignalState.UNKNOWN, "決算のデータ")
        elif row.basis_period_end is None:
            found = Evaluation(SignalState.UNKNOWN, "決算期末")
        else:
            reports = quarters_since(thesis.basis_period_end, row.basis_period_end)
            found = judge(thesis.baseline, now, reports=reports, values=thesis.values)
        fact = _signal_fact(kind, found, settings, basis)
        waiting = found.evidence.get("waiting")
        facts.append(fact if waiting is None else replace(fact, value=_WAITING_TEXT[waiting]))
    return facts


def price_verdicts(price: PriceValues, fcf_yield: Decimal | None = None) -> dict[str, str]:
    """株価の要る条件のうち、この銘柄の株価だけで決まるもの（条件の鍵 → met・unmet・unknown）。

    持っている銘柄は、条件を外れると候補の一式から消えるので、手元の株価で同じ規則に当てる。
    業種の強さは一式にしか無いので、「強さ」は、ほかの 2 つで「そろわない」と決まるときだけ返す。
    """
    over = (
        None
        if price.above_average is None or price.month_return is None or price.week_return is None
        else (price.above_average, price.month_return, price.week_return)
    )
    checks = rotation_price_checks(
        distance=price.distance_from_high,
        excess=price.excess_return,
        industry=None,
        overextension=over,
        surge=None if price.month_peak is None or price.week_peak is None else (price.month_peak, price.week_peak),
        rise=price.rise_from_low,
    )
    found = {NOT_OVEREXTENDED: checks[NOT_OVEREXTENDED].verdict.value}
    if checks["strength"].verdict is Verdict.UNMET:
        found["strength"] = Verdict.UNMET.value
    if fcf_yield is not None:
        found["fcf"] = (Verdict.MET if fcf_yield > 0 else Verdict.UNMET).value
    return found


def segment_item(found: CandidateDetail | None, segment: Segment) -> SegmentCandidate | None:
    return None if found is None else next((s for s in found.segments if s.segment is segment), None)


def condition_facts(
    item: SegmentCandidate | None,
    segment: Segment,
    materials: PublicMaterials,
    own: Mapping[str, str],
) -> list[Fact]:
    """枠の条件の状態。株価の要る条件は、候補の一式に無ければ `own`（手元の株価で決めたもの）を使う。

    基準の日は、一式の取引日・手元の株価の日・会社の材料の期末のうち、その条件を決めたもの。
    """
    period_end = materials.company.basis_period_end
    facts = []
    for key in SEGMENT_CONDITIONS[segment]:
        state = None if item is None else item.checks.get(key)
        day = period_end if item is None or item.trade_date is None else item.trade_date
        if item is not None and state is None:
            state, day = own.get(key), materials.day
        as_of = _ymd(day)
        if state is not None:
            value = check_state_text(key, state).split(" ", 1)[1]  # 先頭の記号を外す
        elif item is None:
            value = DATA_MISSING
        else:
            value = _NOT_IN_SET
        facts.append(
            Fact(
                f"condition:{key}",
                f"枠の条件「{CONDITION_LABEL[key]}」（{CONDITION_RULE[key]}）",
                value,
                as_of,
            )
        )
    return facts


def _filings_fact(session: Session, materials: PublicMaterials, since: date, today: date) -> Fact:
    """`since` より後の 8-K（新しい順）。取得できていない期間があれば、値の終わりに書く。"""
    name = f"会社が出した 8-K（重要な出来事の届け出。{fmt.ymd(since)} より後の、日付と項目）"
    if materials.cik is None or materials.row is None:
        return Fact("filings", name, DATA_MISSING)
    filings = load_filings(session, materials.cik, after=since)
    covered = filings_covered_from(filings_start(materials.row), today)
    shown = [
        f"{fmt.ymd(f.filed)} {'・'.join(item_labels(f.items)) or '項目は分からない'}"
        for f in filings[:_MAX_FILINGS]
    ]
    if len(filings) > _MAX_FILINGS:
        shown.append(f"ほか {len(filings) - _MAX_FILINGS} 件")
    if covered is None:
        shown.append("一覧がそろっているかは分からない" if shown else DATA_MISSING)
    elif not shown:
        shown.append("無し")
    if covered is not None and covered > since:
        shown.append(f"{fmt.ymd(covered)} より前の分は取得できていない")
    return Fact("filings", name, " ／ ".join(shown))


def _quarter_fact(metric: QuarterMetric, pair: QuarterPair | None) -> Fact:
    name = _QUARTER_NAME[metric]
    if pair is None:
        return Fact(f"quarter_{metric}", name, DATA_MISSING)
    change = "出せない（前の年が 0 以下）" if pair.change is None else _percent(pair.change)
    value = (
        f"{fmt.ymd(pair.end)} までの四半期 {_amount(pair.value)}"
        f" ／ 前の年の同じ四半期 {_amount(pair.prior_value)} ／ 変化 {change}"
    )
    return Fact(f"quarter_{metric}", name, value)


def _fy_fact(key: str, name: str, series: FySeries | None, text: Callable[[Fraction | None], str]) -> Fact:
    periods = (
        ()
        if series is None
        else tuple(f"{fmt.fiscal_period(p.end)} {text(p.value)}" for p in reversed(series.points))
    )
    return Fact(key, f"{name}（年度ごと。新しい順）", DATA_MISSING, periods=periods)


def _over_equity(year: EarningYear, text: str) -> str:
    return _NO_EQUITY if year.equity is not None and year.equity <= 0 else text


def _backing(year: EarningYear) -> str:
    if year.net_income is not None and year.net_income <= 0:
        return "赤字の年なので出せない" if year.net_income < 0 else "純利益が 0 なので出せない"
    return _times(year.cash_backing)


def _cover(year: EarningYear) -> str:
    if year.operating_income is not None and year.interest == 0:
        return "利息が無い"
    return _times(year.interest_cover)


_EARNING_LINES: tuple[tuple[str, str, Callable[[EarningYear], str]], ...] = (
    ("fy_roe", "ROE（純利益 ÷ 年度末の株主資本）", lambda y: _over_equity(y, _share(y.roe))),
    ("fy_cash_backing", "営業キャッシュフロー ÷ 純利益", _backing),
    ("fy_cash_margin", "営業キャッシュフロー ÷ 売上", lambda y: _share(y.cash_margin)),
    (
        "fy_debt_to_equity",
        "{debt} ÷ 年度末の株主資本",
        lambda y: _over_equity(y, _times(y.debt_to_equity)),
    ),
    ("fy_interest_cover", "営業利益 ÷ {interest}", _cover),
    ("fy_inventory_turnover", "売上 ÷ 年度末の在庫", lambda y: _times(y.inventory_turnover)),
)
_DEBT_NAME = {
    DebtKind.LONG_TERM: "長期の負債",
    DebtKind.TOTAL: "負債の合計（総資産 − 株主資本。買掛金なども含む）",
}
_INTEREST_NAME = {
    InterestKind.EXPENSE: "支払利息",
    InterestKind.PAID: "その年に現金で払った利息",
}
_NO_INVENTORY = "在庫の値が無い（在庫を持たない会社か、決算のデータから読み取れない会社）"
EARNING_KEYS = frozenset(key for key, _, _ in _EARNING_LINES)


def earning_facts(power: EarningPower) -> list[Fact]:
    """稼ぐ力と借金（年度ごと）。銀行・証券・保険には、ROE のほかを当てない。"""
    facts = []
    for key, name, text in _EARNING_LINES:
        name = name.format(debt=_DEBT_NAME[power.debt_kind], interest=_INTEREST_NAME[power.interest_kind])
        name = f"{name}（年度ごと。新しい順）"
        if power.is_finance and key != "fy_roe":
            facts.append(Fact(key, name, "銀行・証券・保険なので当てはめない"))
            continue
        if key == "fy_inventory_turnover" and power.years and all(y.inventory is None for y in power.years):
            facts.append(Fact(key, name, _NO_INVENTORY))
            continue
        periods = tuple(f"{fmt.fiscal_period(y.end)} {text(y)}" for y in reversed(power.years))
        facts.append(Fact(key, name, DATA_MISSING, periods=periods))
    return facts


def financial_facts(session: Session, materials: PublicMaterials, now: datetime) -> list[Fact]:
    cik = materials.cik
    pairs = {} if cik is None else {p.metric: p for p in quarter_pairs(session, cik=cik, as_of=now)}
    revenue = margin = eps = fcf = None
    earning = EarningPower()
    if cik is not None:
        years = load_company_years(session, cik=cik, as_of=now)
        trends, earning = years.trends, years.earning
        revenue, margin = trends.revenue, trends.operating_margin
        eps, fcf = trends.eps_diluted, trends.fcf
    return [
        *(_quarter_fact(metric, pairs.get(metric)) for metric in QUARTER_METRICS),
        _fy_fact("fy_revenue", "売上", revenue, _amount),
        _fy_fact("fy_margin", "営業利益率（営業利益 ÷ 売上）", margin, _share),
        _fy_fact("fy_eps", "1 株あたりの利益（希薄化後）", eps, _dollars),
        _fy_fact("fy_fcf", "FCF（営業キャッシュフロー − 設備投資）", fcf, _amount),
        *earning_facts(earning),
    ]


def _fcf_yield(session: Session, security: Security | None) -> tuple[Decimal | None, date | None]:
    """公開の財務と株価から出した FCF 利回り（%）と、その株価の日。1 銘柄だけ計算する。"""
    if security is None:
        return None, None
    snapshot = load_price_metrics(session, security_id=security.id)
    datum = snapshot.metrics_for(security.id)["fcf_yield"]
    value = _decimal(datum.value) if isinstance(datum, Available) else None
    return value, snapshot.evaluation_date


def _fcf_yield_fact(value: Decimal | None, day: date | None) -> Fact:
    text = DATA_MISSING if value is None else fmt.signed_percent(value)
    return Fact("fcf_yield", "FCF 利回り（直近 4 四半期の FCF ÷ 時価総額）", text, _ymd(day))


def valuation_facts(found: tuple[date, int | None] | None) -> list[Fact]:
    """値段の高さ（設計 30 章）。`found` は候補の一式の（取引日, 割合）。値が無ければ、事実も論点も出さない。"""
    if found is None or found[1] is None:
        return []
    name = "この 3 年のうち、PER（株価 ÷ 通年の 1 株利益）が基準の日より低かった日の割合（自社の過去との比べ）"
    return [Fact("valuation", name, f"{found[1]}%", _ymd(found[0]))]


# ---- 入口 ----


def period_notes(materials: PublicMaterials) -> tuple[str, ...]:
    """会社の財務がいつの決算の値かの断り書き（分からなければ無し）。"""
    company = materials.company
    if company.basis_period_end is None or company.basis_accepted is None:
        return ()
    filed = fmt.ymd(to_new_york(company.basis_accepted).date())
    return (f"会社の財務は、{fmt.ymd(company.basis_period_end)} までの決算（{filed} 提出）の値",)


def public_name(session: Session, instrument: StoredInstrument) -> str:
    """登録の名前は自由に書ける欄なので、公開データの名前を先に使う。"""
    security = _security(session, instrument.ticker)
    return security.name if security is not None and security.name else instrument.name


def collect_holding_facts(
    session: Session,
    instrument: StoredInstrument,
    *,
    now: datetime,
    memos: Sequence[MemoText] = (),
    valuation: tuple[date, int | None] | None = None,
) -> HoldingFacts:
    """持っている個別株 1 つの事実と、立てる論点の条件。ETF は `ValueError`。`now` は naive UTC。

    `memos` は本文に入れる資料メモ（新しい順。自分の売買の値が無いことは呼ぶ側で確かめてある）。
    `valuation` は値段の高さの（株価の日, 割合）。core のほかは None（`src/routes/prompts.py` の `_valuation`）。
    """
    if is_etf(session, instrument):
        raise ValueError("ETF に個別企業の論点は当てない")
    settings = load_settings(session)
    today = to_new_york(now).date()
    materials = load_public_materials(session, instrument.ticker)
    security = _security(session, instrument.ticker)
    basis_date = materials.day or today
    segment = instrument.segment
    signals, dividend_cut = _signal_facts(materials, segment, settings)
    thesis = None
    if segment is Segment.MULTIBAGGER:
        position_no = theses_repo.thesis_position(instrument)
        thesis = theses_repo.current_thesis(session, instrument.id, position_no)
    if thesis is not None:
        signals += _thesis_facts(thesis, materials, settings)
    fcf_yield, fcf_day = (
        _fcf_yield(session, security) if segment is Segment.MULTIBAGGER else (None, None)
    )

    price_level = valuation_facts(valuation)
    conditions = {Condition.VALUATION} if price_level else set()
    filings_since = []
    period_end = materials.company.basis_period_end
    if dividend_cut:
        conditions.add(Condition.DIVIDEND_CUT)
        if period_end is not None:
            filings_since.append(period_end)
    if materials.drop is not None and materials.drop.drop <= PRICE_DROP_THRESHOLD:
        conditions.add(Condition.PRICE_DROP)
        filings_since.append(materials.drop.high_date)
    if period_end is not None and not has_earlier_answer(
        session,
        instrument_id=instrument.id,
        position_no=instrument.position_no,
        basis_period_end=period_end,
        before=basis_date,
    ):
        conditions.add(Condition.EARNINGS)

    found = load_candidate(
        session, instrument.ticker, today=today, risk_days=settings.earnings_risk_days
    )
    facts = [
        *_price_facts(materials),
        *_drop_facts(materials),
        *company_facts(materials),
        *signals,
        *condition_facts(
            segment_item(found, segment),
            segment,
            materials,
            price_verdicts(materials.price, fcf_yield),
        ),
        *price_level,
        *financial_facts(session, materials, now),
    ]
    if segment is Segment.MULTIBAGGER:
        facts.append(_fcf_yield_fact(fcf_yield, fcf_day))
    if filings_since:
        facts.append(_filings_fact(session, materials, min(filings_since), today))
    return HoldingFacts(
        ticker=instrument.ticker,
        name=public_name(session, instrument),
        basis_date=basis_date,
        segment=segment,
        conditions=frozenset(conditions),
        facts=tuple(facts),
        notes=(CONDITIONS_NOTE, *period_notes(materials)),
        basis_period_end=period_end,
        thesis_lines=() if thesis is None else _thesis_lines(thesis, materials),
        memos=tuple(memos),
        thesis_id=None if thesis is None else thesis.id,
    )


def excess_return_fact(rank: int | None, day: date | None, missing: str = DATA_MISSING) -> Fact:
    """候補の一式と同じ刻みの、指数に対する上昇率。値が無ければ `missing`（理由つきの断り）。"""
    return Fact(
        "excess_return",
        "指数に対する上昇率（126 取引日前から 21 取引日前まで。S&P 500 との差。1 ポイント刻みに丸めた値）",
        missing if rank is None else f"{signed_whole_percent(rank).removesuffix('%')} ポイント",
        _ymd(day),
    )


def _ranked_fact(item: SegmentCandidate | None) -> list[Fact]:
    """候補の一式の並べる値と株価の位置。端末に候補の株価は無いので、株価から決まる値はこれだけ（無い値は行ごと省く）。"""
    if item is None:
        return []
    return [*_rank_fact(item), *_position_facts(item)]


def _position_facts(item: SegmentCandidate) -> list[Fact]:
    """rotation の論点が結ぶ 2 つ。名前の式は、持っている銘柄の事実（`_price_facts`）とそろえる。"""
    if item.segment is not Segment.ROTATION:
        return []
    values = (
        (
            "distance_from_high",
            "高値からの距離（終値 ÷ 直近 252 取引日の終値の高値 − 1。0 から遠い側の 1% に丸めた値）",
            item.position.from_high,
        ),
        (
            "rise_from_low",
            "安値からの上昇（終値 ÷ 直近 252 取引日の終値の安値 − 1。0 から遠い側の 1% に丸めた値）",
            item.position.from_low,
        ),
    )
    return [
        Fact(key, name, signed_whole_percent(value), _ymd(item.trade_date))
        for key, name, value in values
        if value is not None
    ]


def _rank_fact(item: SegmentCandidate) -> list[Fact]:
    if item.rank is None:
        return []
    if item.segment is Segment.ROTATION:
        return [excess_return_fact(item.rank, item.trade_date)]
    text = fmt.signed_percent(Decimal(item.rank) / 10)
    name = "FCF 利回り（直近 4 四半期の FCF ÷ 時価総額。0.1% 刻みに丸めた値）"
    return [Fact("fcf_yield", name, text, _ymd(item.trade_date))]


def collect_candidate_facts(
    session: Session,
    instrument: StoredInstrument,
    *,
    now: datetime,
    memos: Sequence[MemoText] = (),
    valuation: tuple[date, int | None] | None = None,
) -> HoldingFacts:
    """登録してある候補（持っていない個別株）1 つの事実。ETF は `ValueError`。`now` は naive UTC。

    合図の状態・仮説・「新しい決算」と「株価の下げ」の論点は入れない（持っている銘柄を見張るためのもの）。
    `valuation` は `collect_holding_facts` と同じ。
    """
    if is_etf(session, instrument):
        raise ValueError("ETF に個別企業の論点は当てない")
    today = to_new_york(now).date()
    segment = instrument.segment
    materials = load_public_materials(session, instrument.ticker)
    found = load_candidate(
        session, instrument.ticker, today=today, risk_days=load_settings(session).earnings_risk_days
    )
    item = segment_item(found, segment)
    price_level = valuation_facts(valuation)
    caution = SEGMENT_CAUTION[segment]
    notes = period_notes(materials)
    return HoldingFacts(
        ticker=instrument.ticker,
        name=public_name(session, instrument),
        basis_date=set_trade_date(session) or today,
        segment=segment,
        conditions=frozenset({Condition.VALUATION} if price_level else ()),
        facts=(
            *_ranked_fact(item),
            *company_facts(materials),
            *condition_facts(item, segment, materials, {}),
            *price_level,
            *financial_facts(session, materials, now),
        ),
        # rotation の枠の断りは CONDITIONS_NOTE と同じことを言うので、2 度書かない
        notes=notes if segment is Segment.ROTATION else (CONDITIONS_NOTE, *notes),
        basis_period_end=materials.company.basis_period_end,
        memos=tuple(memos),
        is_candidate=True,
        frame_notes=(f"この枠の候補についての断り: {caution}",),
    )
