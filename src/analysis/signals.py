"""持っている銘柄の売りの合図と見直しの合図を、1 日ぶん判定する。

設計 3-3・5-1・5-2・6-1・7-1（docs/specs/2026-12-20-analysis-rebuild-design.md）。
先頭の import は標準ライブラリと src.analysis だけ（Pyodide でも動く）。数は Fraction。

判定の結果の evidence は、画面に出すための値の文字列。比率と金額は小数第 6 位まで。
判定できないときの missing は、足りない入力の名前。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum
from fractions import Fraction

from src.analysis.judgement import Check, Verdict, all_of, any_of
from src.analysis.segments import Segment
from src.analysis.thesis_checks import (
    ThesisNumbers,
    ThesisType,
    break_parts,
    confirm_parts,
    watchable_breaks,
    watchable_confirms,
)

RULES_VERSION = "signals-1"
NO_THESIS = "仮説が未設定"
_STALL_REPORTS = 4  # 停滞は、基準の後の 4 つ目の決算から判定する（設計 11-4）


class SignalKind(StrEnum):
    STOP = "rotation_stop"
    TRAIL = "rotation_trail"
    TIMEOUT = "rotation_timeout"
    DRAWDOWN = "multibagger_drawdown"
    GROWTH_WORSE = "multibagger_growth_worse"
    VTI_LAG = "multibagger_vti_lag"
    THESIS_BROKEN = "multibagger_thesis_broken"
    THESIS_STALLED = "multibagger_thesis_stalled"
    DIVIDEND_CUT = "core_dividend_cut"


SELL_KINDS = frozenset({SignalKind.STOP, SignalKind.TRAIL})
# 株価だけで決まり、開かなかった取引日の分をさかのぼる種別（設計 9 章）
PRICE_KINDS = frozenset(
    {SignalKind.STOP, SignalKind.TRAIL, SignalKind.TIMEOUT, SignalKind.DRAWDOWN}
)

_KINDS_BY_SEGMENT = {
    Segment.ROTATION: (SignalKind.STOP, SignalKind.TRAIL, SignalKind.TIMEOUT),
    Segment.MULTIBAGGER: (
        SignalKind.DRAWDOWN,
        SignalKind.GROWTH_WORSE,
        SignalKind.VTI_LAG,
        SignalKind.THESIS_BROKEN,
        SignalKind.THESIS_STALLED,
    ),
    Segment.CORE: (SignalKind.DIVIDEND_CUT,),
}
# 個別企業の材料に依る種別。ETF には当てない
_COMPANY_KINDS = frozenset(
    {
        SignalKind.GROWTH_WORSE,
        SignalKind.DIVIDEND_CUT,
        SignalKind.THESIS_BROKEN,
        SignalKind.THESIS_STALLED,
    }
)


class SignalState(StrEnum):
    FIRED = "fired"
    CLEAR = "clear"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class Evaluation:
    state: SignalState
    missing: str = ""
    evidence: Mapping[str, str] = field(default_factory=dict)


_STATE_BY_VERDICT = {
    Verdict.MET: SignalState.FIRED,
    Verdict.UNMET: SignalState.CLEAR,
    Verdict.UNKNOWN: SignalState.UNKNOWN,
}


def kinds_for(segment: Segment, *, is_etf: bool) -> tuple[SignalKind, ...]:
    kinds = _KINDS_BY_SEGMENT[segment]
    if is_etf:
        return tuple(k for k in kinds if k not in _COMPANY_KINDS)
    return kinds


def _text(value: Fraction) -> str:
    """小数第 6 位まで（0 から遠い側へ四捨五入）の文字列。float を通さない。"""
    micros = int(abs(value) * 1_000_000 + Fraction(1, 2))
    whole, part = divmod(micros, 1_000_000)
    sign = "-" if value < 0 and micros else ""
    decimals = f"{part:06d}".rstrip("0")
    return f"{sign}{whole}.{decimals}" if decimals else f"{sign}{whole}"


def _below_line(
    close: Fraction, base: Fraction | None, *, pct: int, key: str, name: str
) -> Evaluation:
    """close <= base ×（1 − pct/100）で FIRED。base が無いか 0 以下なら UNKNOWN。"""
    if base is None or base <= 0:
        return Evaluation(SignalState.UNKNOWN, name)
    line = base * (100 - pct) / 100
    state = SignalState.FIRED if close <= line else SignalState.CLEAR
    evidence = {"close": _text(close), key: _text(base), "line": _text(line), "pct": str(pct)}
    return Evaluation(state, evidence=evidence)


def stop_line(close: Fraction, entry_value: Fraction | None, *, pct: int) -> Evaluation:
    """損切りの線。evidence: close・entry_value・line・pct。"""
    return _below_line(close, entry_value, pct=pct, key="entry_value", name="買値")


def trail_line(close: Fraction, high: Fraction | None, *, pct: int) -> Evaluation:
    """利益を守る線。evidence: close・high・line・pct。"""
    return _below_line(close, high, pct=pct, key="high", name="高値")


def drawdown(close: Fraction, high: Fraction | None, *, pct: int) -> Evaluation:
    """高値からの急落。evidence: close・high・line・pct・level（終値 ÷ 高値 − 1）。"""
    result = _below_line(close, high, pct=pct, key="high", name="高値")
    if high is None or result.state is SignalState.UNKNOWN:
        return result
    return Evaluation(result.state, evidence={**result.evidence, "level": _text(close / high - 1)})


def timeout(held_days: int | None, *, limit: int) -> Evaluation:
    """時間切れ。evidence: held_days・limit。"""
    if held_days is None:
        return Evaluation(SignalState.UNKNOWN, "持っている日数")
    state = SignalState.FIRED if held_days >= limit else SignalState.CLEAR
    return Evaluation(state, evidence={"held_days": str(held_days), "limit": str(limit)})


def _over(value: Fraction | None, threshold: Fraction, *, name: str) -> Check:
    """境目ちょうどは当たらない（judgement.at_least と違う）。"""
    if value is None:
        return Check(Verdict.UNKNOWN, name)
    return Check(Verdict.MET if value > threshold else Verdict.UNMET)


def growth_worse(
    gap: Fraction | None, share_change: Fraction | None, *, share_pct: int
) -> Evaluation:
    """育ち方が悪くなった。evidence: gap・share_change（分かるものだけ）・share_pct。"""
    check = any_of(
        [
            _over(gap, Fraction(0), name="資産と利益の伸びの差"),
            _over(share_change, Fraction(share_pct, 100), name="株式数の増減"),
        ]
    )
    evidence = {"share_pct": str(share_pct)}
    if gap is not None:
        evidence["gap"] = _text(gap)
    if share_change is not None:
        evidence["share_change"] = _text(share_change)
    return Evaluation(_STATE_BY_VERDICT[check.verdict], check.reason, evidence)


def vti_lag(checks: Sequence[tuple[date, Fraction | None]], *, times: int) -> Evaluation:
    """長く VTI に負けている。最後の times 回だけを見る。

    evidence: times・check_dates・diffs（見た回を「,」でつなぐ。差が分からない回は空）。
    """
    recent = checks[-times:]
    evidence = {
        "times": str(times),
        "check_dates": ",".join(day.isoformat() for day, _ in recent),
        "diffs": ",".join("" if diff is None else _text(diff) for _, diff in recent),
    }
    if len(checks) < times or any(diff is not None and diff >= 0 for _, diff in recent):
        return Evaluation(SignalState.CLEAR, evidence=evidence)
    if any(diff is None for _, diff in recent):
        return Evaluation(SignalState.UNKNOWN, "VTI との差", evidence)
    return Evaluation(SignalState.FIRED, evidence=evidence)


def dividend_cut_signal(verdict: str, reason: str, *, dps: Fraction | None = None) -> Evaluation:
    """dividend_materials.dividend_cut の判定を合図の状態に直す。

    evidence: 当たったときだけ、今期の四半期の 1 株あたり配当 dps（後で、別の減配かを見分ける）。
    """
    state = _STATE_BY_VERDICT[Verdict(verdict)]
    if state is SignalState.UNKNOWN:
        return Evaluation(state, reason or "配当の値")
    if state is SignalState.FIRED and dps is not None:
        return Evaluation(state, evidence={"dps": _text(dps)})
    return Evaluation(state)


def no_thesis() -> Evaluation:
    """その保有に、採用した仮説が無い。"""
    return Evaluation(SignalState.UNKNOWN, NO_THESIS)


# 基準の値のせいで見張れない印。待っても変わらないことが多いので、欠けとして数えない
_UNWATCHABLE = {"unwatchable": "1"}
# どの仮説で判定したかの印（判定の行と合図の evidence の鍵。値は仮説を採った日時の ISO）
THESIS_MARK = "thesis_at"


def _thesis_evidence(baseline: ThesisNumbers, latest: ThesisNumbers) -> dict[str, str]:
    """仮説の合図の evidence に入れる、今と置いた時の値（分かるものだけ）。"""
    prior = latest.revenue_growths[-2] if len(latest.revenue_growths) > 1 else None
    values = {
        "revenue_growth": latest.revenue_growth,
        "revenue_growth_prior": prior,
        "gross_margin": latest.gross_margin,
        "baseline_gross_margin": baseline.gross_margin,
        "share_change": latest.share_change,
    }
    return {key: _text(value) for key, value in values.items() if value is not None}


def _only_unwatchable(parts: Mapping[str, Check], watchable: frozenset[str]) -> bool:
    """判定できない条件が、どれも置いた時の値のせいで見張れないものか（今の値の欠けは含まない）。"""
    unknown = {key for key, check in parts.items() if check.verdict is Verdict.UNKNOWN}
    return bool(unknown) and not unknown & watchable


def thesis_broken(
    baseline: ThesisNumbers, latest: ThesisNumbers, *, reports: int, values: ThesisType
) -> Evaluation:
    """仮説の崩れ。reports は基準の後に入った決算の数。

    evidence: hits（当たったときだけ。当たった条件を「,」でつなぐ）・今と置いた時の値・型の値。
    待っている間は waiting だけ、見張れる条件が無いときは unwatchable だけ。
    判定できない理由が置いた時の値の側だけのときは、値に unwatchable を添える。
    売上の伸びと株式数は今の値だけで決まるので、置いた時に無くても、後から数字がそろえば判定する。
    """
    watchable = watchable_breaks(baseline)
    parts = break_parts(baseline, latest, values=values)
    if not watchable and all(check.verdict is Verdict.UNKNOWN for check in parts.values()):
        return Evaluation(SignalState.UNKNOWN, "売上の伸び・粗利益率・株式数", _UNWATCHABLE)
    if reports <= 0:
        return Evaluation(SignalState.UNKNOWN, "次の決算", {"waiting": "next"})
    check = any_of(list(parts.values()))
    evidence = {
        **_thesis_evidence(baseline, latest),
        "break_negative_quarters": str(values.break_negative_quarters),
        "break_margin_drop_pt": str(values.break_margin_drop_pt),
        "break_share_increase_pct": str(values.break_share_increase_pct),
    }
    if check.verdict is Verdict.MET:
        evidence["hits"] = ",".join(k for k, c in parts.items() if c.verdict is Verdict.MET)
    elif check.verdict is Verdict.UNKNOWN and _only_unwatchable(parts, watchable):
        evidence.update(_UNWATCHABLE)
    return Evaluation(_STATE_BY_VERDICT[check.verdict], check.reason, evidence)


def thesis_stalled(
    baseline: ThesisNumbers, latest: ThesisNumbers, *, reports: int, values: ThesisType
) -> Evaluation:
    """仮説の停滞（確かめる数字を満たしていない）。

    evidence: hits（当たったときだけ。満たしていない条件を「,」でつなぐ）・今と置いた時の値・型の値。
    待っている間は waiting と reports だけ。置いた時の値の側の理由で判定できないときは unwatchable。
    """
    watchable = watchable_confirms(baseline)
    if not watchable:
        return Evaluation(SignalState.UNKNOWN, "売上の伸び・粗利益率", _UNWATCHABLE)
    if reports < _STALL_REPORTS:
        return Evaluation(
            SignalState.UNKNOWN,
            "4 つ目の決算",
            {"waiting": "fourth", "reports": str(reports)},
        )
    parts = confirm_parts(baseline, latest, values=values)
    check = all_of(list(parts.values()))
    evidence = {
        **_thesis_evidence(baseline, latest),
        "confirm_margin_drop_pt": str(values.confirm_margin_drop_pt),
    }
    if baseline.revenue_growth is not None:
        evidence["baseline_revenue_growth"] = _text(baseline.revenue_growth)
    if check.verdict is Verdict.UNMET:
        evidence["hits"] = ",".join(k for k, c in parts.items() if c.verdict is Verdict.UNMET)
        return Evaluation(SignalState.FIRED, evidence=evidence)
    state = SignalState.CLEAR if check.verdict is Verdict.MET else SignalState.UNKNOWN
    if state is SignalState.UNKNOWN and _only_unwatchable(parts, watchable):
        evidence.update(_UNWATCHABLE)
    return Evaluation(state, check.reason, evidence)


def anniversaries(entry: date, through: date) -> tuple[date, ...]:
    """entry から 1 年ごとの日（through まで）。2 月 29 日が無い年は 2 月 28 日。"""
    found: list[date] = []
    for year in range(entry.year + 1, through.year + 1):
        try:
            day = entry.replace(year=year)
        except ValueError:
            day = date(year, 2, 28)
        if day <= through:
            found.append(day)
    return tuple(found)
