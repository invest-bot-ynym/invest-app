"""次に買う候補の条件と、並べる値（枠ごと）。

設計 3-4・5-3・6-3・7-2（docs/specs/2026-12-20-analysis-rebuild-design.md）と、C 部の計画の
判断 1・2・5（docs/plans/2026-12-24-analysis-rebuild-c.md）。
毎日の処理（Actions）とブラウザが同じ関数を呼ぶ。先頭の import は標準ライブラリと
`src.analysis` だけ。数は Fraction。閾値は固定の運用値で、過去のデータでは確かめていない。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from fractions import Fraction
from math import ceil, floor
from typing import Any

from src.analysis.judgement import (
    RANK_LIMIT,
    Check,
    Verdict,
    all_of,
    at_least,
    at_most,
    rank_int,
)
from src.analysis.segments import Segment

# 条件の式か閾値を変えたら上げる（候補の一式と見送りの記録に残る）
CANDIDATES_VERSION = "candidates-3"

# rotation（設計 5-3）
MIN_GROSS_PROFIT_TO_ASSETS = Fraction(1, 10)
MAX_SHARE_INCREASE = Fraction(3, 100)
MIN_DISTANCE_FROM_HIGH = Fraction(-1, 10)
# 急騰した銘柄を外す線（2026-12-27 に ynym の希望で締めた）。買ってすぐ損切りに当たる割合が、過去の日足の前半・後半の
# 両方で全体の 1.4 倍以上になる所に置いた（docs/specs/2026-12-20-analysis-rebuild-design.md の 5-3・25 章）
MAX_OVER_SMA = Fraction(15, 100)
MAX_OVER_21_DAYS = Fraction(15, 100)
MAX_OVER_5_DAYS = Fraction(8, 100)
# 過去半年の間の、21 取引日・5 取引日の上昇率の最大。並べる値（半年前〜1 か月前の上昇率）が、1 回の急騰だけで
# 高くなった銘柄を外す
MAX_PEAK_21_DAYS = Fraction(30, 100)
MAX_PEAK_5_DAYS = Fraction(20, 100)
# 1 年の安値からの上昇。急騰しなくても、じわじわ 2 倍近くまで上がった銘柄を外す（2026-12-31 に ynym の指摘で足した。
# 線の決め方は上の 3 つと同じ。設計 26 章）
MAX_RISE_FROM_LOW = Fraction(90, 100)
# 上の線に近いと印を付ける所。損切りになる割合は線で急に変わらず、手前から少しずつ増える（設計 27 章）
NEAR_RISE_FROM_LOW = Fraction(80, 100)
# multibagger（設計 6-3）
MULTIBAGGER_MAX_SHARE_INCREASE = Fraction(5, 100)
# 売上の伸びの線（前は「プラス」）。手元の試しで、15% 以上の会社だけにすると、8 か月以内に 2 倍に届いた割合が
# 前半・後半の両方で全体よりはっきり高かった（2026-12-31。設計 26 章。当てられるという意味ではない）
MULTIBAGGER_MIN_REVENUE_GROWTH = Fraction(15, 100)
# core（設計 7-2）
MIN_STREAK_YEARS = 5
MIN_FCF_COVERAGE = Fraction(1)
# 1 年でこれより減った株式数は、単位の打ち間違いを疑い「判定できない」にする（計画の判断 5）
SHARE_DROP_LIMIT = Fraction(-1, 2)

_RANK_STEPS = {Segment.ROTATION: Fraction(1, 100), Segment.MULTIBAGGER: Fraction(1, 1000)}
_COVERAGE_STEP = Fraction(1, 10)

NOT_OVEREXTENDED = "not_overextended"


class CandidateState(StrEnum):
    QUALIFIED = "qualified"
    OVEREXTENDED = "overextended"
    UNKNOWN = "unknown"
    REJECTED = "rejected"


@dataclass(frozen=True)
class CompanyFigures:
    """1 社の財務の材料のうち、候補の条件が読むもの。無い値は None。"""

    gross_profit_to_assets: Fraction | None
    share_change: Fraction | None
    revenue_growth: Fraction | None
    gross_profit_growth: Fraction | None
    asset_profit_gap: Fraction | None
    fcf_coverage: Fraction | None
    fcf_positive: bool | None
    dividend_streak_years: int | None
    is_loss: bool | None


def _above_zero(value: Fraction | None, *, name: str) -> Check:
    if value is None:
        return Check(Verdict.UNKNOWN, name)
    return Check(Verdict.MET if value > 0 else Verdict.UNMET)


def _below_zero(value: Fraction | None, *, name: str) -> Check:
    return _above_zero(None if value is None else -value, name=name)


def _is_true(value: bool | None, *, name: str) -> Check:
    if value is None:
        return Check(Verdict.UNKNOWN, name)
    return Check(Verdict.MET if value else Verdict.UNMET)


def _shares(value: Fraction | None, limit: Fraction) -> Check:
    if value is not None and value < SHARE_DROP_LIMIT:
        value = None
    return at_most(value, limit, name="株式数の増減")


def rotation_company_checks(f: CompanyFigures) -> dict[str, Check]:
    """rotation の、株価の要らない条件（業績の質・業績の伸び）。"""
    return {
        "quality": all_of(
            [
                at_least(
                    f.gross_profit_to_assets,
                    MIN_GROSS_PROFIT_TO_ASSETS,
                    name="総資産に対する粗利益",
                ),
                _shares(f.share_change, MAX_SHARE_INCREASE),
            ]
        ),
        "growth": all_of(
            [
                _above_zero(f.revenue_growth, name="売上の伸び"),
                _above_zero(f.gross_profit_growth, name="粗利益の伸び"),
            ]
        ),
    }


def rotation_price_checks(
    *,
    distance: Fraction | None,
    excess: Fraction | None,
    industry: Fraction | None,
    overextension: tuple[Fraction, Fraction, Fraction] | None,
    surge: tuple[Fraction, Fraction] | None,
    rise: Fraction | None,
) -> dict[str, Check]:
    """rotation の、株価の条件（強さ・上がりすぎていない）。

    `industry` が None（同じ業種のほかの銘柄が 3 社未満）なら、業種の強さを数えない（設計 4 章）。
    """
    strength = [
        at_least(distance, MIN_DISTANCE_FROM_HIGH, name="高値からの距離"),
        _above_zero(excess, name="指数に対する上昇率"),
    ]
    if industry is not None:
        strength.append(_above_zero(industry, name="業種の強さ"))
    above, month, week = overextension or (None, None, None)
    month_peak, week_peak = surge or (None, None)
    not_over = all_of(
        [
            at_most(above, MAX_OVER_SMA, name="50 日移動平均からの距離"),
            at_most(month, MAX_OVER_21_DAYS, name="直近 21 取引日の上昇率"),
            at_most(week, MAX_OVER_5_DAYS, name="直近 5 取引日の上昇率"),
            at_most(month_peak, MAX_PEAK_21_DAYS, name="過去半年の 21 取引日の上昇率の最大"),
            at_most(week_peak, MAX_PEAK_5_DAYS, name="過去半年の 5 取引日の上昇率の最大"),
            at_most(rise, MAX_RISE_FROM_LOW, name="1 年の安値からの上昇"),
        ]
    )
    return {"strength": all_of(strength), NOT_OVEREXTENDED: not_over}


@dataclass(frozen=True)
class PricePosition:
    """候補の株価の位置。丸めた整数だけを持ち、値段は持たない（一式に終値を置かない決まり。設計 27 章）。"""

    from_high: int | None = None  # 1 年の高値から。1 が 1%。0 以下
    from_low: int | None = None  # 1 年の安値から。1 が 1%。0 以上
    daily_move: int | None = None  # ふつうの 1 日の値動き。1 が 0.1%。0 以上

    @property
    def is_near_limit(self) -> bool:
        """1 年の安値からの上昇が、上がりすぎの線の手前まで来ている（線を超えたものは数えない）。"""
        rise = self.from_low
        return rise is not None and NEAR_RISE_FROM_LOW <= Fraction(rise, 100) <= MAX_RISE_FROM_LOW


def price_position(
    *, distance: Fraction | None, rise: Fraction | None, move: Fraction | None
) -> PricePosition:
    """高値と安値からの位置は、0 から遠い側の 1% へ丸める。

    四捨五入だと、線を少し超えて外れた +90.4% が「+90%」になり、線の内側に見える。
    """
    return PricePosition(
        from_high=None if distance is None else max(-RANK_LIMIT, floor(distance * 100)),
        from_low=None if rise is None else min(RANK_LIMIT, ceil(rise * 100)),
        daily_move=None if move is None else rank_int(move, step=Fraction(1, 1000)),
    )


def multibagger_checks(f: CompanyFigures) -> dict[str, Check]:
    """multibagger の条件。FCF 利回りがプラスかは、FCF の向きと同じ（時価総額は必ず正）。"""
    return {
        "fcf": _is_true(f.fcf_positive, name="FCF"),
        "shares": _shares(f.share_change, MULTIBAGGER_MAX_SHARE_INCREASE),
        "gap": _below_zero(f.asset_profit_gap, name="資産と利益の伸びの差"),
        "revenue": at_least(f.revenue_growth, MULTIBAGGER_MIN_REVENUE_GROWTH, name="売上の伸び"),
    }


def core_checks(f: CompanyFigures) -> dict[str, Check]:
    """core の条件（増配の年数・損失でない・FCF で賄えている）。"""
    years = None if f.dividend_streak_years is None else Fraction(f.dividend_streak_years)
    return {
        "streak": at_least(years, Fraction(MIN_STREAK_YEARS), name="増配の年数"),
        "no_loss": _is_true(None if f.is_loss is None else not f.is_loss, name="損失"),
        "covered": at_least(f.fcf_coverage, MIN_FCF_COVERAGE, name="FCF で賄えているか"),
    }


def candidate_state(checks: Mapping[str, Check]) -> CandidateState:
    """条件を「かつ」で合わせた状態。上がりすぎだけがそろわないときは OVEREXTENDED。"""
    over = checks.get(NOT_OVEREXTENDED)
    if over is not None and over.verdict is Verdict.UNMET:
        others = [c for key, c in checks.items() if key != NOT_OVEREXTENDED]
        if all_of(others).verdict is Verdict.MET:
            return CandidateState.OVEREXTENDED
    return {
        Verdict.MET: CandidateState.QUALIFIED,
        Verdict.UNMET: CandidateState.REJECTED,
        Verdict.UNKNOWN: CandidateState.UNKNOWN,
    }[all_of(list(checks.values())).verdict]


def rank_value(segment: Segment, value: Fraction | None) -> int | None:
    """並べる値。乗換は指数に対する上昇率（1% 刻み）、育成は FCF 利回り（0.1% 刻み）。"""
    return None if value is None else rank_int(value, step=_RANK_STEPS[segment])


def core_rank(f: CompanyFigures) -> tuple[int | None, int | None]:
    """core の並べる値（増配の年数、FCF で賄えているか〔0.1 刻み〕）。"""
    coverage = f.fcf_coverage
    return (
        f.dividend_streak_years,
        None if coverage is None else rank_int(coverage, step=_COVERAGE_STEP),
    )


def rank_key(symbol: str, *values: int | None) -> tuple[Any, ...]:
    """並べ替えの鍵。値の大きい順（値の無い行は後ろ）、同じなら ticker の順。"""
    return (*((value is None, -(value or 0)) for value in values), symbol)
