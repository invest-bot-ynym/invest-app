"""Radar Score（設計 7-1章・7-1-2章・7-5章）。

価格データを取得する**前**の第1段フィルター。財務3軸だけで構成する。

⚠ Radar Score では次を使わない（7-1章）:
バリュエーション／Technical Score／戦略固有 Risk／財務 Red Flag の別途減点。
⚠ 財務 Red Flag を Radar Score で二重減点しない。財務健全性などの通常軸へ反映する。
"""

from collections.abc import Sequence
from dataclasses import dataclass

from src.scoring.axis_score import AxisScore
from src.scoring.base_score import BaseScore, compose_base_score
from src.scoring.rounding import round_half_up
from src.scoring.strategy_spec import ScoreKind, ScoreStatus


@dataclass(frozen=True)
class RadarScore:
    """Radar Score の結果。

    ⚠ `base` を捨てない（7-5章「丸め前の値も保存する。表示は整数、
    再現と検証は丸め前」）。
    """

    base: BaseScore
    final: int | None


def compute_radar_score(axes: Sequence[AxisScore]) -> RadarScore:
    """財務3軸から Radar Score を作る。

    ⚠ Risk 減点を受け取らない。Radar Score は Red Flag を使わない（7-1章）。
    ⚠ 0〜100 への丸め込み（7-4章）は不要。3軸とも 0〜100 で、
    ウェイト合計が 1 なので加重和も 0〜100 に収まる。
    範囲検査は入力側が `AxisScore.__post_init__`、出力側が
    `BaseScore.__post_init__`（2026-09-16 に置き場所を一本化した）。
    """
    base = compose_base_score(axes, score_kind=ScoreKind.RADAR)
    if base.status is not ScoreStatus.SCORED or base.value is None:
        return RadarScore(base=base, final=None)
    return RadarScore(base=base, final=round_half_up(base.value))
