"""仮説の型の関数（崩れた条件・確かめる数字）。値の組（`ThesisNumbers`）を受ける純粋関数。

設計 11-1・11-4（docs/specs/2026-12-25-ai-support-rebuild-design.md）。試し T5 と端末で同じものを使う。
先頭の import は標準ライブラリと src.analysis だけ（Pyodide でも動く）。数は Fraction。
型の値は仮のまま（根拠のある値として扱わない）。
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, fields
from datetime import date
from fractions import Fraction

from src.analysis.financial_materials import (
    FinancialSnapshot,
    gross_margin,
    share_change,
)
from src.analysis.judgement import Check, Verdict, all_of, any_of, growth

TYPE_VERSION = 1

_RATIO_PLACES = 6
_RATIO_RE = re.compile(rf"-?[0-9]+\.[0-9]{{{_RATIO_PLACES}}}")


@dataclass(frozen=True)
class ThesisType:
    """型の値（仮のまま）。売上の伸びが「置いた時の半分以上」は値にせず、決まりとして固定する。"""

    break_negative_quarters: int = 2
    break_margin_drop_pt: int = 10
    break_share_increase_pct: int = 10
    confirm_margin_drop_pt: int = 5


@dataclass(frozen=True)
class ThesisNumbers:
    revenue_growths: tuple[Fraction | None, ...]  # 古い順。最後が直近の四半期
    gross_margin: Fraction | None
    share_change: Fraction | None

    @property
    def revenue_growth(self) -> Fraction | None:
        return self.revenue_growths[-1] if self.revenue_growths else None


def numbers_from_snapshot(s: FinancialSnapshot) -> ThesisNumbers:
    points = () if s.is_etf else s.revenue_q
    return ThesisNumbers(
        tuple(growth(points[i].value, points[i - 4].value) for i in range(4, len(points))),
        gross_margin(s),
        share_change(s),
    )


def _revenue_negative(latest: ThesisNumbers, quarters: int) -> Check:
    """直近の `quarters` 四半期の売上の伸び（前年の同じ四半期比）がすべてマイナス。"""
    recent = latest.revenue_growths[-quarters:]
    known = [g for g in recent if g is not None]
    if any(g >= 0 for g in known):
        return Check(Verdict.UNMET)
    if len(recent) == quarters and len(known) == quarters:
        return Check(Verdict.MET)
    return Check(Verdict.UNKNOWN, "売上の伸び")


def _margin_drop(baseline: ThesisNumbers, latest: ThesisNumbers, points: int) -> Check:
    """粗利益率が、置いた時から `points` ポイント以上下がった。"""
    before, after = baseline.gross_margin, latest.gross_margin
    if before is None or after is None:
        return Check(Verdict.UNKNOWN, "粗利益率")
    return Check(Verdict.MET if before - after >= Fraction(points, 100) else Verdict.UNMET)


def _share_increase(latest: ThesisNumbers, percent: int) -> Check:
    """株式数が 1 年で `percent`% を超えて増えた（ちょうどは当たらない）。"""
    change = latest.share_change
    if change is None:
        return Check(Verdict.UNKNOWN, "株式数")
    return Check(Verdict.MET if change > Fraction(percent, 100) else Verdict.UNMET)


def break_parts(
    baseline: ThesisNumbers, latest: ThesisNumbers, *, values: ThesisType
) -> dict[str, Check]:
    return {
        "revenue": _revenue_negative(latest, values.break_negative_quarters),
        "margin": _margin_drop(baseline, latest, values.break_margin_drop_pt),
        "shares": _share_increase(latest, values.break_share_increase_pct),
    }


def confirm_parts(
    baseline: ThesisNumbers, latest: ThesisNumbers, *, values: ThesisType
) -> dict[str, Check]:
    """売上の伸びは置いた時の値の半分以上（置いた時の伸びが 0 以下なら判定できない）。"""
    base_growth, now_growth = baseline.revenue_growth, latest.revenue_growth
    if base_growth is None or base_growth <= 0:
        revenue = Check(Verdict.UNKNOWN, "置いた時の売上の伸び")
    elif now_growth is None:
        revenue = Check(Verdict.UNKNOWN, "売上の伸び")
    else:
        revenue = Check(Verdict.MET if now_growth >= base_growth / 2 else Verdict.UNMET)
    before, after = baseline.gross_margin, latest.gross_margin
    if before is None or after is None:
        margin = Check(Verdict.UNKNOWN, "粗利益率")
    else:
        drop = Fraction(values.confirm_margin_drop_pt, 100)
        margin = Check(Verdict.MET if before - after < drop else Verdict.UNMET)
    return {"revenue": revenue, "margin": margin}


def break_checks(baseline: ThesisNumbers, latest: ThesisNumbers, *, values: ThesisType) -> Check:
    """仮説の「崩れた条件」。3 つのどれかに当たれば MET。

    `baseline` は仮説を置いた時の値、`latest` は判定の日の値。
    """
    return any_of(list(break_parts(baseline, latest, values=values).values()))


def confirm_checks(baseline: ThesisNumbers, latest: ThesisNumbers, *, values: ThesisType) -> Check:
    """仮説の「確かめる数字」。2 つともそろえば MET。"""
    return all_of(list(confirm_parts(baseline, latest, values=values).values()))


def watchable_breaks(baseline: ThesisNumbers) -> frozenset[str]:
    """基準の値がある「崩れた条件」の鍵。"""
    base = {
        "revenue": baseline.revenue_growth,
        "margin": baseline.gross_margin,
        "shares": baseline.share_change,
    }
    return frozenset(key for key, value in base.items() if value is not None)


def watchable_confirms(baseline: ThesisNumbers) -> frozenset[str]:
    """基準の値で見張れる「確かめる数字」の鍵。売上は、置いた時の伸びが 0 より大きいときだけ。"""
    found: set[str] = set()
    if baseline.revenue_growth is not None and baseline.revenue_growth > 0:
        found.add("revenue")
    if baseline.gross_margin is not None:
        found.add("margin")
    return frozenset(found)


def quarters_since(base_end: date, end: date) -> int:
    """基準の決算期末から数えた四半期の数。日数 ÷ 91.3125（= 1461/16）の四捨五入。前の日は 0。"""
    days = max((end - base_end).days, 0)
    return (32 * days + 1461) // 2922


def _ratio_text(value: Fraction | None) -> str | None:
    """小数第 6 位までの文字列。半分は 0 から遠い側へ丸める（`company_materials` と同じ丸め）。"""
    if value is None:
        return None
    scale = 10**_RATIO_PLACES
    scaled = abs(value) * scale
    units = (2 * scaled.numerator + scaled.denominator) // (2 * scaled.denominator)
    sign = "-" if value < 0 and units else ""  # -0.000000 は出さない
    return f"{sign}{units // scale}.{units % scale:0{_RATIO_PLACES}d}"


def _ratio_value(text: object) -> Fraction | None:
    if text is None:
        return None
    if not isinstance(text, str) or _RATIO_RE.fullmatch(text) is None:
        raise ValueError("仮説の基準の値の形が違う")
    return Fraction(text)


def _json_object(text: str) -> dict[str, object]:
    try:
        payload = json.loads(text)
    except RecursionError as error:
        raise ValueError("JSON の入れ子が深すぎる") from error
    if not isinstance(payload, dict):
        raise ValueError("JSON の形が違う")
    return payload


def numbers_to_json(numbers: ThesisNumbers) -> str:
    return json.dumps(
        {
            "revenue_growths": [_ratio_text(g) for g in numbers.revenue_growths],
            "gross_margin": _ratio_text(numbers.gross_margin),
            "share_change": _ratio_text(numbers.share_change),
        }
    )


def numbers_from_json(text: str) -> ThesisNumbers:
    payload = _json_object(text)
    if not {"revenue_growths", "gross_margin", "share_change"} <= payload.keys():
        raise ValueError("仮説の基準の値の鍵が足りない")
    growths = payload["revenue_growths"]
    if not isinstance(growths, list):
        raise ValueError("仮説の基準の値の形が違う")
    return ThesisNumbers(
        tuple(_ratio_value(g) for g in growths),
        _ratio_value(payload["gross_margin"]),
        _ratio_value(payload["share_change"]),
    )


def type_to_json(values: ThesisType) -> str:
    return json.dumps(asdict(values))


def type_from_json(text: str) -> ThesisType:
    payload = _json_object(text)
    if payload.keys() != {f.name for f in fields(ThesisType)}:
        raise ValueError("仮説の型の値の鍵が違う")
    values: dict[str, int] = {}
    for key, value in payload.items():
        if type(value) is not int or value <= 0:  # bool は int の子なので型そのものを見る
            raise ValueError("仮説の型の値が正の整数でない")
        values[key] = value
    return ThesisType(**values)
