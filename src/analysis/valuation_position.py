"""値段の高さ（PER）が、その会社の過去 3 年のどこにあるか。参考の表示だけに使い、条件にも合図にも使わない。

設計 30 章（docs/specs/2026-12-20-analysis-rebuild-design.md）。先頭の import は標準ライブラリと `src.analysis`
だけ。数は Fraction で計算し、外へ出すのは割合の整数だけ（1 株利益は公開の数字なので、PER を出すと株価に戻る）。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from fractions import Fraction
from math import floor

WINDOW_DAYS = 756  # 比べる期間（約 3 年）の取引日の数
MIN_DAYS = 504  # 数えた日がこれに満たなければ出さない（約 2 年）
MIN_FISCAL_YEARS = 2


@dataclass(frozen=True)
class EpsStep:
    """ある日から後に知られていた、いちばん新しい年度の 1 株利益。"""

    known_on: date  # 提出の受付日（米国東部）。この日の終値から使う
    fiscal_end: date
    eps: Fraction
    # 1 株利益が提出された日の「調整なしの終値 ÷ 分割だけ調整した終値」。その日の足が使えなければ None
    split_ratio: Fraction | None


def _per(close: Fraction, step: EpsStep) -> Fraction | None:
    """`close` は分割だけ調整した終値。比率を掛けて、1 株利益と同じ株数の基準に直してから割る。

    d 日の調整なしの終値を提出の日の基準に直す式（`price_materials.to_eval_basis`）から、d 日の比率が約されて消えた形。
    """
    if step.eps <= 0 or step.split_ratio is None:
        return None
    return close * step.split_ratio / step.eps


def higher_than_share(
    closes: Mapping[date, Fraction], steps: Sequence[EpsStep], *, today: date, past_days: Sequence[date]
) -> int | None:
    """`past_days` のうち、PER が今日より低かった日の割合（1 が 1%。四捨五入）。出せなければ None。

    `closes` は分割だけ調整した終値、`steps` は `known_on` の古い順、`past_days` は今日より前の取引日。
    足の無い日・その日に知られていた 1 株利益が 0 以下か基準を直せない日は数えない。
    """

    def step_on(day: date) -> EpsStep | None:
        return next((step for step in reversed(steps) if step.known_on <= day), None)

    def per_on(day: date) -> tuple[Fraction, date] | None:
        close, step = closes.get(day), step_on(day)
        value = None if close is None or step is None else _per(close, step)
        return None if value is None or step is None else (value, step.fiscal_end)

    now = per_on(today)
    if now is None:
        return None
    past = [found for found in map(per_on, past_days) if found is not None]
    if len(past) < MIN_DAYS or len({end for _, end in past}) < MIN_FISCAL_YEARS:
        return None
    lower = sum(1 for value, _ in past if value < now[0])
    return floor(Fraction(lower * 100, len(past)) + Fraction(1, 2))
